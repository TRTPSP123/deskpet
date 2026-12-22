"""章节层（L4，2026-11-28）：按"时间范围"把线再压一句话。

线程层解决的是"同一话题的十件事"；章节层解决的是"这段时间我过得怎么样"
——用户问"最近怎么样""今年都干了什么"，不应该靠碰运气命中某条情节，
而应该直接给出这一段的**计数 + 主线 + 零星**。

做法：不建额外表、不做批处理，查询时现算（几百到几千条 episodes 是毫秒级）。
时间范围从问句里认，认不出就不给，宁缺勿滥。
"""
from __future__ import annotations

import datetime as _dt
import re
import time

from .. import db

# 时间词 → 范围（"日"为单位；month/year 单独处理）
_RANGE_WORDS = {
    "最近": 30, "这阵子": 30, "这段时间": 30, "这几天": 7, "最近几天": 7,
    "这周": 7, "本周": 7, "这一周": 7, "上周": 14, "上一周": 14,
    "这个月": 31, "本月": 31, "这月": 31, "上个月": 62, "上月": 62,
    "今年": 366, "这半年": 180, "半年来": 180, "今年来": 366,
    "去年": 731, "上一年": 731,
}
# 只有"在问这段时间"才给章节摘要；"我最近膝盖疼"是陈述，不该给
_ASK_WORDS = ("怎么样", "如何", "在忙", "忙什么", "忙啥", "干什么", "干了", "做了什么", "做了什么",
              "发生", "近况", "过得", "有啥", "有什么", "都在", "都干", "总结", "回顾")
# 判"是不是在问这段时间"时，这些字不算话题（"最近我都在忙什么"只剩这些）
_TOPIC_FILLER = set("我你他她它们的了吗呢啊呀吧都在这那个些点有没有和与还也又就才很太"
                    "啥什么怎样如何过得近况发生总结回顾忙干做事情")


def _now() -> int:
    return int(time.time() * 1000)


def detect(query: str) -> tuple[str, int, int] | None:
    """认时间范围：返回 (标签, 起点ms, 终点ms)；不是在问这段时间就 None。"""
    q = (query or "").strip()
    if not q or not any(w in q for w in _ASK_WORDS):
        return None
    matches = [w for w in _RANGE_WORDS if w in q]
    if not matches:
        return None
    # 最长词优先：「最近几天」不能被更短的「最近」抢走，否则剩余实义字会误判。
    range_word = max(matches, key=len)
    days = _RANGE_WORDS[range_word]
    if not days:
        return None
    # "我爸最近身体怎么样" 里的"最近"只是修饰身体，不是在问"这段时间过得怎么样"。
    # 把时间词、问句词、虚词都去掉，如果还剩 ≥2 个实义字（身体/工作/膝盖），
    # 说明问的是具体对象，交给普通检索，不要拿章节摘要糊过去。
    rest = q.replace(range_word, "")
    for w in _ASK_WORDS:
        rest = rest.replace(w, "")
    rest = "".join(ch for ch in rest if ch not in _TOPIC_FILLER)
    if len(rest) >= 2:
        return None
    now = _now()
    # "上个月/去年/上周"要落在上一段，不是"往前推 N 天"（那样会把本月也算进去）
    if "上个月" in q or "上月" in q:
        first = _dt.date.today().replace(day=1)
        end = first - _dt.timedelta(days=1)
        start = end.replace(day=1)
        return ("上个月", _ms(start), _ms(end) + 86400_000 - 1)
    if "上周" in q or "上一周" in q:
        today = _dt.date.today()
        monday = today - _dt.timedelta(days=today.weekday())
        end = monday - _dt.timedelta(days=1)
        start = end - _dt.timedelta(days=6)
        return ("上周", _ms(start), _ms(end) + 86400_000 - 1)
    if "去年" in q or "上一年" in q:
        y = _dt.date.today().year - 1
        return ("去年", _ms(_dt.date(y, 1, 1)), _ms(_dt.date(y, 12, 31)) + 86400_000 - 1)
    if "今年" in q or "今年来" in q:
        # "今年"要落在 1 月 1 日，不是"往前推 366 天"（那会跨到去年 11 月）
        y = _dt.date.today().year
        return ("今年", _ms(_dt.date(y, 1, 1)), now)
    if "这半年" in q or "半年来" in q:
        return ("这半年", now - 180 * 86400_000, now)
    return (range_word or "最近", now - days * 86400_000, now)


def _ms(d: _dt.date) -> int:
    return int(_dt.datetime(d.year, d.month, d.day).timestamp() * 1000)


def _fmt(ms: int) -> str:
    d = _dt.date.fromtimestamp(ms / 1000)
    if d.year == _dt.date.today().year:
        return f"{d.month}月{d.day}日"
    return f"{d.year}年{d.month}月{d.day}日"


def range_summary(start: int, end: int, label: str = "", query: str = "") -> dict | None:
    """把落在 [start,end] 的情节压成一句：共几件、主线是哪几条线、零星几件。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT e.id, e.what, e.tag, e.salience, e.when_time, t.label AS tlabel, t.size AS tsize "
        "FROM episodes e LEFT JOIN episode_threads et ON et.episode_id=e.id "
        "LEFT JOIN memory_threads t ON t.id=et.thread_id AND t.status='active' "
        "WHERE e.status='active' AND e.when_time>=? AND e.when_time<=? "
        "ORDER BY e.salience DESC, e.when_time DESC",
        (start, end),
    ).fetchall()
    if not rows:
        return None
    total = len(rows)
    lines: dict[str, int] = {}
    examples: dict[str, str] = {}
    singles: list[str] = []
    for r in rows:
        lab = re.sub(r"（\d+）$", "", (r["tlabel"] or "").strip())
        if lab:
            # "家庭" 和 "家庭（2）" 在章节里算同一条主线，别列成两个
            lines[lab] = lines.get(lab, 0) + 1
            what = (r["what"] or "").strip("。 ")
            if lab not in examples and 4 < len(what) <= 18:
                examples[lab] = what
        else:
            what = (r["what"] or "").strip("。 ")
            for _p in ("但", "但是", "不过", "说实话", "其实", "然后", "所以", "因为",
                       "而且", "后来", "那天", "今天", "当时", "还有"):
                if what.startswith(_p) and len(what) > len(_p) + 4:
                    what = what[len(_p):].lstrip("，, ")
            # 只挑有分量的零星事件；"记住啊，别老问我吃了吗"这种不是事件
            if (what and len(singles) < 2 and 6 < len(what) <= 22
                    and float(r["salience"] or 0) >= 0.5
                    and not what.startswith(("记住", "别老", "你理解错", "我刚说"))):
                singles.append(what)
    top = sorted(lines.items(), key=lambda kv: -kv[1])
    # "最近在忙什么"：先给工作/副业相关的线，再给其它主线
    if "忙" in (query or ""):
        pref = ("工作", "副业", "项目", "客户", "加班", "升职", "忙")
        top.sort(key=lambda kv: (0 if any(p in kv[0] for p in pref) else 1, -kv[1]))
    top = top[:3]
    if "忙" in (query or ""):
        singles = []       # 问"忙什么"时别被家里/身体的零星句带跑
    parts = []
    for i, (lab, n) in enumerate(top):
        ex = examples.get(lab) if ("忙" in (query or "") and i == 0) else ""
        parts.append(f"{lab}（{n} 件" + (f"：{ex}" if ex else "") + "）")
    body = "、".join(parts)
    if singles:
        body += ("；另有 " + "、".join(singles)) if body else "、".join(singles)
    head = f"{label or '这段时间'}（{_fmt(start)}–{_fmt(end)}）"
    text = f"{head}共记下 {total} 件" + (f"：{body}" if body else "") + "。"
    if len(text) > 190:
        text = text[:189] + "…"
    return {"text": text, "total": total, "start": start, "end": end}


def recall_chapter(query: str) -> dict | None:
    """问句在问某段时间 → 给一条章节摘要；否则 None。"""
    got = detect(query)
    if not got:
        return None
    label, start, end = got
    try:
        item = range_summary(start, end, label, query)
    except Exception:
        return None
    if not item:
        return None
    return {
        "id": f"chapter:{start}-{end}",
        "what": item["text"],
        "tag": "章节",
        "salience": 1.0,
        "when_time": end,
        "is_chapter": True,
        "chapter_total": item["total"],
    }


def stats() -> dict:
    """给人看的：最近 6 个月各几条。"""
    conn = db.get_conn()
    now = _now()
    out = []
    for i in range(6):
        d = _dt.date.today().replace(day=1)
        # 往前推 i 个月
        y, m = d.year, d.month - i
        while m <= 0:
            y, m = y - 1, m + 12
        start = _ms(_dt.date(y, m, 1))
        end = _ms(_dt.date(y + (m == 12), (m % 12) + 1, 1)) - 1
        n = conn.execute(
            "SELECT COUNT(*) FROM episodes WHERE status='active' AND when_time>=? AND when_time<=?",
            (start, end)).fetchone()[0]
        out.append({"period": f"{y}-{m:02d}", "count": n})
        if start > now:
            break
    return {"months": out}
