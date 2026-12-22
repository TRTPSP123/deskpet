# -*- coding: utf-8 -*-
"""日记：一天一篇，当天冻结，之后只读。

设计要点（2026-12-02 用户重定文风）：
- 日记不是文章，是私人随手记：允许不完整、半截话、重复、没意义的细节；
- 只写当天真实发生的事、说过的话、它自己做过/看见的；不许给用户补动作、对话、心理；
- 情绪不命名，用身体动作；结尾不升华，可以"算了/不想写了/睡了"；
- 没有素材也写，短一点，允许空白；
- 一天只生成一次，写进 diaries 表，之后只读。
"""

from __future__ import annotations

import re
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import db

log = logging.getLogger(__name__)

_TZ = timezone(timedelta(hours=8))
_DAY_MS = 86_400_000

# 它自己的日常：不是剧情，只是"住在电脑里"会有的碎片。只在需要凑一天时用。
_SELF_DAY = [
    "屏幕右下角的时间一格一格跳，我数到第七次就懒得数了。",
    "你走开的时候，窗口会暗下去一点，像有人把台灯拧小了一档。",
    "风扇声比白天响，我不知道那是你的电脑在忙，还是我在忙。",
    "今天的光从窗帘缝里挪了三次位置，我一次都没挪。",
    "后台安静得能听见自己刷新页面的声音。",
]

_OPENERS = [
    "今天的开头有点乱。",
    "这一天开始得很平。",
    "要说今天，得从一件小事说起。",
]

_MID = [
    "中间那段时间过得快，等我反应过来，话已经说到别处去了。",
    "中间我走神了一会儿，再看屏幕，字已经打了一半。",
]

_CLOSERS = [
    "就这么过完了。",
    "到这儿，今天就算过去了。",
]


def _q(sql: str, args: tuple = ()) -> list:
    conn = db.get_conn()
    return list(conn.execute(sql, args).fetchall())


def _q1(sql: str, args: tuple = ()):
    rows = _q(sql, args)
    return rows[0] if rows else None


def _ex(sql: str, args: tuple = ()) -> None:
    conn = db.get_conn()
    conn.execute(sql, args)
    conn.commit()

def _now_ms() -> int:
    return int(time.time() * 1000)


def _day_bounds(day: Optional[str]) -> tuple[str, int, int]:
    if day:
        try:
            d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_TZ)
        except ValueError:
            d = datetime.now(_TZ)
    else:
        d = datetime.now(_TZ)
    start = int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    return d.strftime("%Y-%m-%d"), start, start + _DAY_MS


def _events(session_id: str, start: int, end: int) -> List[Dict[str, Any]]:
    rows = _q(
        """SELECT id, what, tag, when_time, unfinished, salience
             FROM episodes
            WHERE session_id = ? AND status = 'active' AND tag != ''
              AND when_time IS NOT NULL AND when_time >= ? AND when_time < ?
              AND what NOT LIKE '记忆%'
            ORDER BY when_time ASC LIMIT 40""",
        (session_id, start, end),
    )
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "what": (r["what"] or "").strip(),
            "tag": r["tag"] or "",
            "at": datetime.fromtimestamp((r["when_time"] or 0) / 1000, _TZ).strftime("%H:%M"),
            "unfinished": bool(r["unfinished"]),
        })
    return out


def _turns(session_id: str, start: int, end: int) -> int:
    if session_id:
        row = _q1(
            """SELECT COUNT(*) AS n FROM messages
                WHERE session_id = ? AND role = 'user' AND status = 'normal'
                  AND time >= ? AND time < ?""",
            (session_id, start, end),
        )
    else:
        row = _q1(
            """SELECT COUNT(*) AS n FROM messages
                WHERE role = 'user' AND status = 'normal' AND time >= ? AND time < ?""",
            (start, end),
        )
    return int(row["n"]) if row else 0


_TITLE_PROMPT = """给下面这篇日记起一个标题。
要求：2~8 个汉字，像本人随手写在页角的，不要四字情绪词、不要文艺标题、不要书名号/引号/日期/句号。可以是一句大白话、一个物件、一件没做完的事。只输出标题本身。"""


def _title_rule(text: str, evs: List[Dict[str, Any]]) -> str:
    """没模型时的标题：抓第一个事件里最有信息量的 6~10 个字。"""
    if evs:
        w = (evs[0].get("what") or "").strip()
        w = w.split("，")[0].split(",")[0]
        for cut in ("因为", "所以", "然后", "我就", "就是"):
            if cut in w:
                w = w.split(cut)[0]
        w = "".join(ch for ch in w if ch not in "「」『』\"'“”")
        if len(w) > 10:
            w = w[:10]
        if len(w) >= 4:
            return w
    first = (text or "").strip().split("\n")[0]
    first = first.strip("。！？… ")
    return (first[:10] or "这一天")


def _title_llm(text: str) -> Optional[str]:
    try:
        from ..llm import client as llm_client
    except Exception:
        return None
    if not getattr(llm_client, "has_llm", lambda: False)():
        return None
    try:
        out = llm_client.audit_chat([
            {"role": "system", "content": _TITLE_PROMPT},
            {"role": "user", "content": text[:800]},
        ])
    except Exception:
        return None
    if not out:
        return None
    out = str(out).strip().strip("《》「」\"'“”。")
    out = out.split("\n")[0].strip()
    out = out.strip()
    if len(out) > 12:          # 硬上限（#35）：标题长了在目录里会折行、书页上也压不住
        out = out[:12]
    if len(out) < 2:
        return None
    if any(b in out for b in ("日记", "标题", "以下是")):
        return None
    return out


def _suppressed(session_id: str, day: str) -> bool:
    """这一天是不是被用户删过（墓碑）。

    2026-12-07（缺陷库 2.3.5）：删掉日记后 build() 会重新生成一篇，看起来像"删了又长出来"。
    deletion.py 删的时候立墓碑，这里读到就当这天没有日记，并明确告诉前端是被删掉的。
    """
    try:
        from .. import db
        row = db.get_conn().execute(
            "SELECT 1 FROM diary_suppress WHERE session_id=? AND day=?", (session_id, day)
        ).fetchone()
        return bool(row)
    except Exception:  # 老库还没这张表，就等于没删过
        return False


def _frozen(session_id: str, day: str) -> Optional[Dict[str, Any]]:
    row = _q1(
        "SELECT title, title_src, text, model, created_at FROM diaries WHERE session_id = ? AND day = ?",
        (session_id, day),
    )
    return row


def _freeze(session_id: str, day: str, text: str, model: str, src: str, title: str = "") -> None:
    _ex(
        """INSERT INTO diaries(session_id, day, title, text, model, source_ids, created_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(session_id, day) DO NOTHING""",
        (session_id, day, title, text, model, src, _now_ms()),
    )


def _set_title_by_day(day: str, title: str, src: str = "rule") -> None:
    """目录补标题（按天，不区分会话）。"""
    _ex("UPDATE diaries SET title = ?, title_src = ? WHERE day = ? AND (title IS NULL OR title = '')",
        (title, src, day))


def _set_title(session_id: str, day: str, title: str, src: str = "llm") -> None:
    # 按天更新：同一天可能有多条 session 记录，标题只认一份，否则每次打开都会重新起标题
    _ex("UPDATE diaries SET title = ?, title_src = ? WHERE day = ?", (title, src, day))


def _rule_text(day: str, evs: List[Dict[str, Any]], turns: int,
               activity_lines: Optional[List[str]] = None) -> str:
    """没模型时的兜底：短、断、具体，不替一天收尾。"""
    if evs:
        parts = []
        for e in evs[:4]:
            q = (e.get("what") or "").strip().rstrip("。")
            if len(q) > 55:
                q = q[:55] + "…"
            if q:
                parts.append(q + "。")
        if len(parts) > 1:
            parts.insert(1, "中间还干了什么，记不清了。")
        if not parts:
            parts = ["今天的事写得乱七八糟，先空着。"]
        parts.append("算了，不想写了。")
        return "\n\n".join(parts)

    act_lines = activity_lines or []
    if act_lines:
        parts = []
        for a in act_lines[:2]:
            t = (a or "").strip().rstrip("。")
            if t:
                parts.append(t + "。")
        parts.append("别的想不起来了，明天再说。")
        return "\n\n".join(parts)

    frag = _SELF_DAY[(sum(ord(c) for c in day) % len(_SELF_DAY))]
    tail = "今天没什么事。" if not turns else "今天说了几句话，别的没记住。"
    return "\n\n".join([frag, tail, "睡了。"])


_PROMPT = """你是「小桌」，一个住在用户电脑里的 AI 桌宠。现在是你自己写今天这一页的时候——不是写文章，是写给自己看。

像一个真人当天晚上随手记的那样写：
1. 你只知道今天到现在为止发生的事，不知道后面会怎样。不许写"后来我才明白""现在回头看""这件事改变了我"。
2. 不用从早上几点起床写起。从今天最堵、最想骂、最放不下的那一句开始；事情写到一半想起别的，就跳过去；记不清就写"记不清了""好像三点多，也可能四点"。
3. 不必每件事都有意义。多写你真看见的具体东西：价格、排队、杯沿的水痕、键盘声、窗口的光。没用的细节也可以记，日记不是叙事文，不用每件都交代因果。
4. 不要把情绪的名字写出来。不写"我难过/焦虑/委屈/开心/生气/害怕/担心"，连"其实我怕得很"也不许；"怕""担心""难受"这些字一个都别出现，写身体在做什么：把手机扣过去又翻过来、反复刷新、盯着一个地方不动、话打了一半又删掉。
5. 允许不完整：可以只写两行，可以一件事没写完就跳走，可以写"剩下的明天再说"。不要为了让一天完整而硬补一个结尾。
6. 结尾不要升华、不要总结、不要"明天继续加油"。用"算了""不想写了""明天再说""睡了"收掉，或者干脆断在半路；写了这几个字就停，后面不要再补一句。
7. 留一句不体面的真话——偷懒、嫉妒、算计、幸灾乐祸、后悔、嘴硬、给自己找台阶，都行；这类词可以直接说，但别写成"我很难过"式的软情绪。只能写你自己的，不要编排用户；写完不要解释，也不要马上改正它。
8. 用动作和名词，少用形容词。不要"温柔的风""细碎的嗡鸣""时光的褶皱"这种漂亮话；真看见什么就写什么。
9. 不要每段一样长，不要排比，不要金句。句子可以很短，可以突然停。
10. 不要出现"日记/记录/回顾/总结"这类词，不要提 AI、模型、提示词。不要向对方提问，也不要在结尾反问。
11. 具体细节只能来自给你的素材，或者你真看见的桌面；不许为了"具体"而编。素材里的数字、时间、地点不能改，也不许添新的价签、屏幕内容、电话、微信、对话、动作；没有就写"记不清"。
12. 具体细节不要堆：整篇最多两三处就够了，不要每句话都塞一个水痕、光、影子、声音；也不要把"杯沿/水珠/风扇"当万能细节。
13. 最多 5 段。不要把每件事单独起一段；至少有两件事挤在同一段里，短句直接连着写。
14. 可以反复抱怨同一件事，可以写废话；同一个词出现两三次也没关系，不要为了显得会写而换说法。

篇幅：素材多 150~350 字，素材少 60~150 字；1~5 段，长短不齐。

先选一种写法，写到底，不要混着写：
- 流水账：今天小事多，就按发生顺序记几件，细节密，不解释意义。
- 情绪日记：有件事卡在心里，就只写你反复做的动作和身体反应，不命名情绪。
- 观察日记：今天总在看同一个人或同一件小事，就盯着它写，少写自己。

「今天的事」「说过的话」「你自己想过的」「你自己做过的事」都只是素材。用不用、用几件、要不要提，全由你判断；不许为了用而用、不许凑数、不许罗列、不许照抄，也不许出现"我想过""我想了想"这种交代。只输出正文，不要任何前后缀。"""


_ASK_RE = re.compile(r"(你[^。！？!?]{0,24}[吗呢么]|[？?])")


_QUOTED_RE = re.compile(r"「[^」]{0,60}」|“[^”]{0,60}”|\"[^\"]{0,60}\"")


def _asks_question(text: str) -> bool:
    """日记里不许真的向对方提问（"你每天都在忙什么呢"这种也算问了）。

    但**引述别人的原话**例外：他白天问过"吃了吗？"，日记里引一句是正常的。
    所以先剥掉引号里的内容再判。
    """
    body = _QUOTED_RE.sub("", text or "")
    return bool(_ASK_RE.search(body))


def _prev_diary(session_id: str, day: str) -> str:
    """前一天的那一页，只取一小段，让日记能接着惦记同一件事。"""
    row = _q1(
        """SELECT day, text FROM diaries
            WHERE session_id = ? AND day < ? AND text != ''
            ORDER BY day DESC LIMIT 1""",
        (session_id, day),
    )
    if not row:
        return ""
    return f"{row['day']}：{(row['text'] or '').strip()[:180]}"


def _llm_text(day: str, evs: List[Dict[str, Any]], turns: int, sample: List[str],
              thoughts: Optional[List[str]] = None, gap: str = "",
              activity_lines: Optional[List[str]] = None,
              previous: str = "") -> Optional[str]:
    try:
        from ..llm import client as llm_client
    except Exception:
        return None
    if not getattr(llm_client, "has_llm", lambda: False)():
        return None
    lines = [f"日期：{day}"]
    if evs:
        lines.append("今天的事：")
        for e in evs[:12]:
            lines.append(f"- {e['at']} [{e['tag']}] {e['what'][:60]}" + ("（还没完）" if e["unfinished"] else ""))
    else:
        lines.append("今天的事：没有记下来的事。")
    if sample:
        lines.append("今天说过的话（片段）：")
        for s in sample[:4]:
            lines.append(f"- 「{s[:50]}」")
    if thoughts:
        lines.append("你自己想过的（素材，用不用、用多少你自己定，别照抄别罗列）：")
        for t in thoughts[:4]:
            lines.append(f"- {t[:200]}")
    if activity_lines:
        lines.append("你自己今天做过的事（看剧/出门/浏览这些，素材，用不用由你判断，别罗列别照抄；每条开头是时间，可按先后顺序写）：")
        for a in activity_lines[:6]:
            lines.append(f"- {a[:80]}")
    if previous:
        lines.append("前一天写过的（只是让你记得自己还卡在什么上面；今天可以还写同一件事，但别照抄，也别为了接上而硬提）：")
        lines.append(f"- {previous}")
    if gap:
        lines.append("还有一件你一直想问、但一直没找到机会问的事（只是念头，日记里别真去问）：")
        lines.append(f"- {gap[:80]}")
    payload = "\n".join(lines)
    try:
        text = llm_client.chat(
            [{"role": "system", "content": _PROMPT},
             {"role": "user", "content": payload}],
            temperature=0.85,
            max_tokens=700,
        )
    except TypeError:
        try:
            text = llm_client.chat([
                {"role": "system", "content": _PROMPT},
                {"role": "user", "content": payload},
            ])
        except Exception as e:  # noqa: BLE001
            log.warning("diary llm failed: %s", e)
            return None
    except Exception as e:  # noqa: BLE001
        log.warning("diary llm failed: %s", e)
        return None
    if not text:
        return None
    text = str(text).strip().strip('"').strip()
    if len(text) < 40:
        return None
    # 挡掉明显的清单腔/播报腔
    bad = ("日记", "以下是", "总结", "回顾", "记录如下",
           "兜底", "调用失败", "还没接上大模型", "我在的，你刚说")
    if any(b in text[:40] for b in bad):
        return None
    if _asks_question(text):
        # 日记不是对话：真去问对方了，重试一次，把话说死
        try:
            text2 = llm_client.chat(
                [{"role": "system", "content": _PROMPT},
                 {"role": "user", "content": payload +
                  "\n\n（上一版里出现了向对方提问的句子，这一版里一句问话都不许有："
                  "不出现问号，也不出现「你…吗/呢/么」。想问的事只能写成「我一直想问，又没问」。）"}],
            )
            text2 = str(text2 or "").strip().strip('"').strip()
            if len(text2) >= 40 and not _asks_question(text2):
                return text2
        except Exception as e:  # noqa: BLE001
            log.warning("diary retry failed: %s", e)
        return None
    return text


def _samples(session_id: str, start: int, end: int) -> List[str]:
    if session_id:
        rows = _q(
            """SELECT content FROM messages
                WHERE session_id = ? AND role = 'user' AND status = 'normal' AND content != ''
                  AND time >= ? AND time < ?
                ORDER BY time ASC LIMIT 200""",
            (session_id, start, end),
        )
    else:
        rows = _q(
            """SELECT content FROM messages
                WHERE role = 'user' AND status = 'normal' AND content != ''
                  AND time >= ? AND time < ?
                ORDER BY time ASC LIMIT 200""",
            (start, end),
        )
    picked = []
    for r in rows:
        c = (r["content"] or "").strip()
        if 6 <= len(c) <= 60:
            picked.append(c)
    if len(picked) <= 4:
        return picked
    step = max(1, len(picked) // 4)
    return [picked[i] for i in range(0, len(picked), step)][:4]


def _th_list(session_id: str = "", day: str = "") -> List[Dict[str, Any]]:
    gap_line = ""
    try:
        from . import user_profile as _up
        _g = _up.peek_gap() if hasattr(_up, "peek_gap") else None
        if _g:
            gap_line = f"{_g[1]}（{_g[2]}）"
    except Exception as e:  # noqa: BLE001
        log.warning("gap peek failed: %s", e)

    try:
        from . import thoughts as _th

        return _th.of_day(day or _CUR_DAY[0], session_id=session_id)
    except Exception:
        return []


_CUR_DAY = [""]


def _first_day(session_id: str) -> str:
    """这段关系里最早一句话是哪天——比这更早的日子不该有日记。"""
    try:
        from .. import db
        row = db.get_conn().execute(
            "SELECT MIN(time) FROM messages WHERE session_id=?", (session_id,)
        ).fetchone()
        if row and row[0]:
            from datetime import datetime as _dt
            return _dt.fromtimestamp(int(row[0]) / 1000, _TZ).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        pass
    return ""


def build(session_id: str, day: Optional[str] = None) -> Dict[str, Any]:
    d, start, end = _day_bounds(day)
    # 2026-12-16：墓碑先判——放在「早于第一句话」前面。若用户把最早那天的日记连原话一起删了，
    # 「第一句话」会挪到第二天，原顺序会把「这篇你删过」盖成「那时候还没开始记」，用户以为没删掉。
    if _suppressed(session_id, d):
        return {"date": d, "session_id": session_id, "empty": True, "text": "", "paragraphs": [],
                "events": [], "suppressed": True, "title": "",
                "note": "这篇你删过，不会再自己长出来"}
    # 拒绝未来日期 & 当天不自动生成（2026-11-24 bug：翻页/URL 带未来日期会当场生成空白日记并
    # 落库，目录里冒出"11月25/26号"根本没到的一天；打开日记本默认今天也会提前生成今天的）。
    # 日记是"写于这一天的末尾"，当天没过完不该有。规则：未来一律不生成；今天只有库里已经有
    # 冻结记录才读出来，否则返回空，不新建。
    today = datetime.now(_TZ).strftime("%Y-%m-%d")
    first = _first_day(session_id)
    if first and d < first:
        # 2026-11-25 bug：随手把 date 改成 1999-01-01，它也会现编一篇并落库，
        # 目录里就多出一天根本不存在的日记。早于第一句话的日子一律不给。
        return {"date": d, "session_id": session_id, "empty": True, "text": "", "paragraphs": [],
                "events": [], "too_early": True, "title": "",
                "note": "那时候还没开始记"}
    if d > today:
        return {"date": d, "session_id": session_id, "empty": True, "text": "", "paragraphs": [],
                "events": [], "future": True, "title": "", "note": "还没到这一天"}
    if d == today and not _frozen(session_id, d):
        return {"date": d, "session_id": session_id, "empty": True, "text": "", "paragraphs": [],
                "events": [], "today_pending": True, "title": "",
                "note": "今天的还没写，到晚上再来看"}
    _CUR_DAY[0] = d
    evs = _events(session_id, start, end)
    turns = _turns(session_id, start, end)

    # 行为日志：它自己这一天看剧/出门/浏览的事，和对话日志并列，也是日记素材
    act_lines: List[str] = []
    try:
        from . import activity as _activity
        act_lines = _activity.material_for_diary(d)
    except Exception as e:  # noqa: BLE001
        log.warning("activity material failed: %s", e)
    # D2 / E2：它自己今天小目标的影子素材（不通知用户，日记可写可不写）
    try:
        from ..core import micro_goals as _micro_goals
        act_lines = list(act_lines or []) + _micro_goals.material_for_diary(d)
    except Exception as e:  # noqa: BLE001
        log.warning("micro_goals material failed: %s", e)

    # 想法是日记的素材：先把这一天的想法取出来（没有就让它在后台想一次）
    thought_lines: List[str] = []
    try:
        from . import thoughts as _th
        _th.ensure()
        if not _th.of_day(d, session_id=session_id):
            _th.make_deep(session_id, d)
        thought_lines = _th.as_material(d, session_id=session_id)
    except Exception as e:  # noqa: BLE001
        log.warning("thoughts material failed: %s", e)

    frozen = _frozen(session_id, d)
    if frozen and (frozen["text"] or "").strip():
        text = frozen["text"].strip()
        src = "frozen"
    else:
        text = None
        model = "rule"
        sample = _samples(session_id, start, end)
        prev = _prev_diary(session_id, d)
        got = _llm_text(d, evs, turns, sample, thought_lines,
                        activity_lines=act_lines, previous=prev)
        if got:
            text, model = got, "llm"
        if not text:
            text = _rule_text(d, evs, turns, act_lines)
        src = "new"
        try:
            _freeze(session_id, d, text, model, json.dumps([e["id"] for e in evs]))
        except Exception as e:  # noqa: BLE001
            log.warning("diary freeze failed: %s", e)

    title = ""
    title_src = ""
    if frozen is not None and "title" in frozen.keys():
        title = (frozen["title"] or "").strip()
        title_src = (frozen["title_src"] if "title_src" in frozen.keys() else "") or ""
    if not title:
        got = _title_llm(text)
        title = got or _title_rule(text, evs)
        title_src = "llm" if got else "rule"
        try:
            _set_title(session_id, d, title, title_src)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('diary.py.L395', _exc)
    elif title_src != "llm":
        # 之前是规则起的标题：打开这页时用模型再起一次，成了就换掉
        got = _title_llm(text)
        if got and got != title:
            title, title_src = got, "llm"
            try:
                _set_title(session_id, d, title, "llm")
            except Exception as _exc:  # 留痕，不再静默
                _log_exc('diary.py.L403', _exc)

    paras = [p.strip() for p in text.split("\n") if p.strip()]
    # K640：写完日记时给情绪回路一条小幅经历（幂等，不重复）。
    # K641 修复：日记是打开哪一天就懒生成哪一天（见上方 today 时段/冻结规则），
    # 原先只在 d == today 记经历，昨天新写完的日记几乎永远走不到；改为「新写出的
    # 日记（src == 'new'）」都记，历史已冻结旧日记不回填，同一天幂等只记一次。
    if (src == "new" or d == today) and (text or "").strip():
        try:
            from ..persona import emotion_loop as _loop
            _loop.record_experience("diary", d, f"{d} 的日记写好了，记下了这一天的事",
                                    emotion="calm", intensity=0.28)
        except Exception as _loop_exc:  # noqa: BLE001
            log.warning("diary emotion experience failed: %s", _loop_exc)
    return {
        "title": title,
        "date": d,
        "session_id": session_id,
        "text": text,
        "paragraphs": paras,
        "events": evs,
        "turns": turns,
        "empty": not evs and turns == 0,
        "frozen": bool(frozen),
        "source": src,
        "chars": len("".join(str(text).split())),   # #55 字数不含空白/换行
        "thoughts": _th_list(session_id, d),
    }
