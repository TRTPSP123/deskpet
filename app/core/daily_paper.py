"""K683 桌宠早报 / 晚报：AI 管家每日固定任务。

- 早报：今日外部资讯（优先用桌宠热点站已入库的当天热点；不足时尝试公开热榜）+ 今日计划 + 昨日结转 + 账目摘要。
- 晚报：当天实际大事件（完成/进行中/未完成/突发，来自用户主动报的日程）+ 计划对照 + 今日账目 + 明天留意。
- 文案：有桌宠大模型时交给模型润色成报纸口吻（不许编造事实）；没模型或失败时用本地确定性排版，保证永远有可读成稿。
- 定时：后台线程每分钟调用 maybe_tick()，到点生成一次并写进主会话；也可用对话「看早报/看晚报/生成早报」手动触发。
"""
from __future__ import annotations

import datetime
import json
import re
import time

from .. import db, settings_store
from . import daily_planner, hot_topics, money_book

PAPER_KINDS = ("morning", "evening")
KIND_LABELS = {"morning": "早报", "evening": "晚报"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daily_papers (
            day TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            content_json TEXT DEFAULT '{}',
            source TEXT DEFAULT 'local',
            generated_at INTEGER NOT NULL,
            delivered INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, kind)
        )"""
    )
    conn.commit()


def valid_day(day: str = "") -> str:
    s = (day or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            datetime.date.fromisoformat(s)
            return s
        except ValueError:
            pass
    return datetime.date.today().isoformat()


def _weekday(day: str) -> str:
    try:
        return WEEKDAYS[datetime.date.fromisoformat(day).weekday()]
    except Exception:
        return ""


def _sched_cfg() -> dict:
    auto = True
    try:
        auto = settings_store.get_bool("butler.paper.auto", True)
    except Exception:
        pass
    m = str(settings_store.get("butler.paper.morning_time", "08:00") or "08:00")
    e = str(settings_store.get("butler.paper.evening_time", "21:00") or "21:00")
    if not re.fullmatch(r"\d{2}:\d{2}", m):
        m = "08:00"
    if not re.fullmatch(r"\d{2}:\d{2}", e):
        e = "21:00"
    return {"auto": auto, "morning_time": m, "evening_time": e}


def collect_news(limit: int = 6) -> dict:
    """收当天资讯。优先本地热点包（离线可用），没有时尝试公开热榜；失败就如实说没有。"""
    items = []
    source = ""
    try:
        pack = hot_topics.load_pack()
        if isinstance(pack, dict) and pack.get("items"):
            source = "桌宠热点站 · %s" % (pack.get("pack_date") or pack.get("run_date") or "")
            for it in pack["items"][:limit]:
                facts = it.get("facts") or []
                detail = ""
                if isinstance(facts, list) and facts:
                    detail = str(facts[0])
                elif it.get("summary"):
                    detail = str(it.get("summary"))
                items.append({"title": str(it.get("title") or "").strip(),
                              "detail": detail[:180],
                              "url": str(it.get("url") or it.get("link") or it.get("source_url") or ""),
                              "category": str(it.get("category_label") or "")})
    except Exception:
        items = []
    if not items:
        try:
            from ..tools import webinfo
            hot = webinfo.weibo_hot(min(limit, 10))
            if hot:
                source = "微博公开热榜"
                for h in hot[:limit]:
                    s = str(h).strip()
                    if s:
                        items.append({"title": s[:80], "detail": "", "url": "", "category": "热榜"})
        except Exception:
            items = []
    items = [x for x in items if x.get("title")]
    return {"ok": bool(items), "source": source, "items": items}


def _fmt_money(cents: int) -> str:
    return "%.2f" % (int(cents) / 100.0)


def _yesterday(day: str) -> str:
    try:
        return (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    except Exception:
        return day


def _morning_content(day: str, news: dict) -> tuple[str, dict]:
    sched = daily_planner.summarize(day)
    c = sched["counts"]
    money = money_book.summary(day=day)
    yday = _yesterday(day)
    y_open = []
    if yday != day:
        ys = daily_planner.summarize(yday)
        y_open = [p["title"] for p in ys["plan_items"] if p["effective_status"] == "planned"]
        y_open += [a["title"] for a in ys["actual_items"] if a["status"] in ("ongoing", "pending")]
    title = "桌宠早报 · %s %s" % (day, _weekday(day))
    lines = ["【%s】" % title, ""]
    lines.append("一、今日要闻")
    if news.get("items"):
        for i, it in enumerate(news["items"][:6], 1):
            line = "%d. %s" % (i, it["title"])
            if it.get("detail"):
                line += " —— %s" % it["detail"]
            lines.append(line)
        if news.get("source"):
            lines.append("（来源：%s）" % news["source"])
    else:
        lines.append("今天暂时没抓到达标的外部资讯，先不硬凑。")
    lines.append("")
    lines.append("二、今日计划")
    if sched["plan_items"]:
        for p in sched["plan_items"]:
            lines.append("- %s%s" % (p["title"], "（已完成）" if p["effective_status"] == "done" else ""))
        lines.append("共 %d 项，已完成 %d 项。" % (c["planned_total"], c["planned_done"]))
    else:
        lines.append("今天还没写计划，不写也没关系；想安排就说「今天计划：…」。")
    if y_open:
        lines.append("")
        lines.append("三、昨日未收尾")
        for t in y_open[:8]:
            lines.append("- %s" % t)
    idx = "四" if y_open else "三"
    lines.append("")
    lines.append("%s、小账本" % idx)
    if money["entry_count"]:
        lines.append("今日支出 %.2f 元，收入 %.2f 元。" % (money["expense"], money["income"]))
    else:
        lines.append("今日还没记账。")
    agenda_lines = []
    agenda_info = {}
    try:
        from . import reminders as _reminders
        agenda_info = _reminders.agenda_for_day(day)
        if agenda_info.get("events") or agenda_info.get("reminders"):
            ag_text = _reminders.agenda_text(day)
            agenda_lines = ag_text.splitlines()[1:] if ag_text else []
            if agenda_lines:
                lines.append("")
                lines.append("另、日历与提醒")
                lines.extend(agenda_lines)
    except Exception:
        agenda_lines = []
        agenda_info = {}
    content = {"day": day, "kind": "morning", "news": news, "schedule": sched,
               "yesterday_open": y_open, "money": money}
    if agenda_lines:
        content["agenda"] = agenda_info
    return title, "\n".join(lines), content


def _evening_content(day: str, news: dict) -> tuple[str, dict, str]:
    sched = daily_planner.summarize(day)
    c = sched["counts"]
    money = money_book.summary(day=day)
    acts = sched["actual_items"]
    groups = {
        "done": [a["title"] for a in acts if a["status"] == "done"],
        "ongoing": [a["title"] for a in acts if a["status"] == "ongoing"],
        "pending": [a["title"] for a in acts if a["status"] == "pending"],
        "unexpected": [a["title"] for a in acts if a["status"] == "unexpected"],
    }
    title = "桌宠晚报 · %s %s" % (day, _weekday(day))
    lines = ["【%s】" % title, "", "一、今天的大事件"]
    any_act = bool(acts)
    if any_act:
        for key, label in (("done", "已完成"), ("ongoing", "进行中"), ("pending", "未完成"), ("unexpected", "突发")):
            if groups[key]:
                lines.append("%s（%d）：" % (label, len(groups[key])))
                for t in groups[key]:
                    lines.append("  - %s" % t)
    else:
        lines.append("今天还没记到实际发生的事。跟我说一句「今天完成了…」我就能补进晚报。")
    lines.append("")
    lines.append("二、计划对照")
    if sched["plan_items"]:
        lines.append("计划 %d 项，完成 %d 项，还开着 %d 项。" % (c["planned_total"], c["planned_done"], c["planned_open"]))
        for p in sched["plan_items"]:
            mark = "✓" if p["effective_status"] == "done" else ("✗" if p["effective_status"] == "cancelled" else "○")
            lines.append("  %s %s" % (mark, p["title"]))
    else:
        lines.append("今天没有预先写计划。")
    lines.append("")
    lines.append("三、今日账目")
    if money["entry_count"]:
        lines.append("支出 %.2f 元，收入 %.2f 元，结余 %.2f 元。" % (money["expense"], money["income"], money["net"]))
        for cat in money["by_category"][:5]:
            lines.append("  - %s %.2f 元" % (cat["category"], cat["amount"]))
    else:
        lines.append("今天还没记账。")
    lines.append("")
    lines.append("四、明天留意")
    carry = groups["ongoing"] + groups["pending"] + [
        p["title"] for p in sched["plan_items"] if p["effective_status"] == "planned"
    ]
    seen = []
    for t in carry:
        if t not in seen:
            seen.append(t)
    if seen:
        for t in seen[:8]:
            lines.append("- %s" % t)
    else:
        lines.append("没有挂着的未收尾事项。")
    if news.get("items"):
        lines.append("")
        lines.append("五、今天值得记住的外部大事")
        for i, it in enumerate(news["items"][:3], 1):
            lines.append("%d. %s" % (i, it["title"]))
    content = {"day": day, "kind": "evening", "news": news, "schedule": sched, "money": money,
               "groups": groups, "carry_over": seen[:8]}
    summary = "完成 %d · 进行中 %d · 未完成 %d · 突发 %d" % (
        c["actual_done"], c["actual_ongoing"], c["actual_pending"], c["actual_unexpected"])
    return title, "\n".join(lines), content | {"headline": summary}


def _llm_polish(kind: str, title: str, draft: str, llm_writer=None) -> str:
    if llm_writer:
        try:
            out = llm_writer(kind, title, draft)
            if out and len(out.strip()) >= 20:
                return out.strip()
        except Exception:
            return draft
        return draft
    try:
        from ..llm import client
        if not client.has_llm():
            return draft
        prompt = (
            "你是桌面宠物小桌。请把下面这份%s素材整理成一份像报纸一样干净、易读的中文%s。\n"
            "硬规则：只使用素材里已有的事实、数字和链接，不许编造；外部资讯不能写成你的亲身经历；"
            "保留【%s】标题；分节清楚，用短句；总长不超过 900 字。\n\n%s"
        ) % (KIND_LABELS.get(kind, "简报"), KIND_LABELS.get(kind, "简报"), title, draft)
        out = client.chat([
            {"role": "system", "content": "你是务实、克制的中文简报编辑，不编造、不煽情。"},
            {"role": "user", "content": prompt},
        ], max_tokens=900)
        out = (out or "").strip()
        if len(out) >= 30:
            return out
    except Exception:
        pass
    return draft


def generate_paper(kind: str, day: str = "", force: bool = False, use_llm: bool = True,
                   llm_writer=None, news_provider=None) -> dict:
    kind = (kind or "").strip().lower()
    alias = {"早报": "morning", "晨报": "morning", "新闻简报": "morning", "morning": "morning",
             "晚报": "evening", "晚版": "evening", "evening": "evening"}
    kind = alias.get(kind, kind)
    if kind not in PAPER_KINDS:
        return {"ok": False, "error": "只支持早报(morning)或晚报(evening)"}
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    if not force:
        old = _row_to_paper(conn.execute("SELECT * FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone())
        if old:
            return {**old, "ok": True, "reused": True}
    news = news_provider(limit=6) if news_provider else collect_news(limit=6)
    if kind == "morning":
        title, draft, content = _morning_content(day, news)
    else:
        title, draft, content = _evening_content(day, news)
    text = _llm_polish(kind, title, draft, llm_writer) if use_llm or llm_writer else draft
    source = "llm+local" if text != draft else "local"
    ts = int(time.time() * 1000)
    with db._lock:
        conn.execute(
            "INSERT INTO daily_papers(day,kind,title,text,content_json,source,generated_at,delivered) VALUES(?,?,?,?,?,?,?,0) "
            "ON CONFLICT(day,kind) DO UPDATE SET title=excluded.title,text=excluded.text,content_json=excluded.content_json,"
            "source=excluded.source,generated_at=excluded.generated_at",
            (day, kind, title, text, json.dumps(content, ensure_ascii=False), source, ts),
        )
        conn.commit()
    return {"ok": True, "reused": False, "day": day, "kind": kind, "title": title, "text": text,
            "content": content, "source": source, "generated_at": ts, "delivered": False}


def _row_to_paper(row) -> dict | None:
    if not row:
        return None
    try:
        content = json.loads(row["content_json"] or "{}")
    except Exception:
        content = {}
    return {"day": row["day"], "kind": row["kind"], "title": row["title"], "text": row["text"],
            "content": content, "source": row["source"], "generated_at": int(row["generated_at"]),
            "delivered": bool(row["delivered"])}


def get_paper(kind: str, day: str = "") -> dict | None:
    kind = {"早报": "morning", "晨报": "morning", "晚报": "evening"}.get((kind or "").strip(), kind)
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    return _row_to_paper(conn.execute("SELECT * FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone())


def list_papers(day: str = "", limit: int = 14) -> list[dict]:
    conn = db.get_conn()
    _ensure(conn)
    if day:
        rows = conn.execute("SELECT * FROM daily_papers WHERE day=? ORDER BY kind", (valid_day(day),)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM daily_papers ORDER BY day DESC, kind LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [p for p in (_row_to_paper(r) for r in rows) if p]


def deliver_paper(paper: dict, session_id: str = "") -> dict:
    """写进主会话（或指定会话）；同一天同一份只自动投递一次。"""
    if not paper or not paper.get("ok", True):
        return {"ok": False, "error": "没有可投递的报纸"}
    day, kind = paper["day"], paper["kind"]
    conn = db.get_conn()
    _ensure(conn)
    row = conn.execute("SELECT delivered FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone()
    if row and int(row["delivered"]) and not session_id:
        return {"ok": True, "skipped": True, "reason": "already_delivered", "day": day, "kind": kind}
    try:
        from ..core import main_session
        from ..memory import store
        sid = session_id or main_session.current()
        saved = store.save_message(sid, "assistant", paper["text"], source="daily_paper")
        with db._lock:
            conn.execute("UPDATE daily_papers SET delivered=1 WHERE day=? AND kind=?", (day, kind))
            conn.commit()
        # 在线端实时冒泡；主循环未绑定时 push_message 自己静默跳过，由前端轮询兜底
        try:
            from .. import ws as _ws
            _ws.push_message(sid, {
                "type": "message", "seq": saved.get("seq"), "message_id": saved.get("message_id", ""),
                "role": "assistant", "content": paper["text"], "content_type": "text",
                "time": saved.get("time"), "source": "daily_paper",
            })
        except Exception:
            pass
        return {"ok": True, "skipped": False, "session_id": sid, "seq": saved.get("seq"), "day": day, "kind": kind}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "day": day, "kind": kind}


def maybe_tick(now: datetime.datetime | None = None) -> dict:
    """后台线程每分钟调用。到点且当天没生成过 → 生成并投递一次。"""
    now = now or datetime.datetime.now()
    cfg = _sched_cfg()
    out = {"ok": True, "generated": [], "auto": cfg["auto"]}
    if not cfg["auto"]:
        return out
    day = now.date().isoformat()
    hm = now.strftime("%H:%M")
    for kind, key, window in (("morning", "morning_time", (5, 12)), ("evening", "evening_time", (18, 24))):
        if not (window[0] <= now.hour < window[1]):
            continue
        if hm < cfg[key]:
            continue
        old = get_paper(kind, day)
        if old and old.get("delivered"):
            continue
        paper = old if old else generate_paper(kind, day, use_llm=True)
        if not paper.get("ok", True):
            continue
        res = deliver_paper(paper)
        out["generated"].append({"day": day, "kind": kind, "title": paper.get("title", ""),
                                 "delivery": res, "reused": bool(old)})
    return out