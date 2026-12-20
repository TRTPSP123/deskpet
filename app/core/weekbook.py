# -*- coding: utf-8 -*-
"""K417–K436：桌宠「它的一周」——把小本最近七天收成一页小历。

只读聚合 `app.core.daybook` 的每天一页（再来自 micro_goals / ritual_log /
curiosity_walks / daybook_marks），0 LLM、0 联网、0 主动消息、不写对话、
不建表、不写行、不推进 tick、不改旧表。

- snapshot(): 默认看以今天结尾的最近 7 天；也可指定过去某天为结尾，
  支持上一周 / 下一周；输出 7 天小历、汇总、确定性一句周记与
  「最想留下的一页」（优先最近折角页，否则本周记得最多的一页）。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .. import db
from . import daybook as _daybook

_TZ = timezone(timedelta(hours=8))
WINDOW_DAYS = 7
WEEK_LIMITS_NOTE = "一周小历只把最近七天的小本收在一起，不排名，也不催你。"
_WEEKDAY_SHORT = ("一", "二", "三", "四", "五", "六", "日")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _parse_day(day: str) -> datetime | None:
    d = _daybook.valid_day(day)
    if not d:
        return None
    return datetime.strptime(d, "%Y-%m-%d")


def _add_days(day: str, delta: int) -> str:
    d = _parse_day(day)
    if not d:
        return ""
    return (d + timedelta(days=delta)).strftime("%Y-%m-%d")


def _range_text(start: str, end: str) -> str:
    return f"{_daybook._day_short(start)} – {_daybook._day_short(end)}"


def _weekday_short(day: str) -> str:
    try:
        d = datetime.strptime(str(day or ""), "%Y-%m-%d")
        return _WEEKDAY_SHORT[d.weekday()]
    except Exception:
        return ""


def _day_score(entry: dict) -> int:
    s = entry.get("summary") or {}
    return (int(s.get("walks_count") or 0) * 3
            + int(s.get("goals_done") or 0) * 2
            + int(s.get("goals_abandoned") or 0)
            + int(s.get("rituals_done") or 0) * 2
            + (1 if entry.get("goals") else 0)
            + (2 if entry.get("bookmarked") else 0))


def _summary_for(totals: dict) -> str:
    done = int(totals.get("goals_done") or 0)
    open_n = int(totals.get("goals_open") or 0)
    aband = int(totals.get("goals_abandoned") or 0)
    walks = int(totals.get("walks_count") or 0)
    rituals = int(totals.get("rituals_done") or 0)
    bms = int(totals.get("bookmarked_days") or 0)
    parts: list[str] = []
    if done and open_n:
        parts.append(f"做完了 {done} 件小事，还有 {open_n} 件留在手边")
    elif done and aband:
        parts.append(f"做完了 {done} 件小事，另有 {aband} 件先放到了一边")
    elif done:
        parts.append(f"做完了 {done} 件小事")
    elif open_n:
        parts.append(f"手边放着 {open_n} 件小事，慢慢做着")
    elif aband:
        parts.append(f"有 {aband} 件小事先放到了一边")
    if walks:
        parts.append(f"在桌边转了 {walks} 圈，带回 {walks} 个小发现")
    if rituals:
        parts.append(f"照面了 {rituals} 个小仪式")
    if bms:
        parts.append(f"给 {bms} 页折了角")
    if not parts:
        return "这一周的小本还是空白的，安安静静也算一周。"
    return "这一周它" + "，".join(parts) + "。"


def snapshot(conn=None, now_ms: int | None = None, end: str | None = None) -> dict:
    """最近七天的一页小历（只读，不插入、不写行、不推进 tick）。"""
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else _now_ms())
    today = _daybook.today_key(now)
    req = _daybook.valid_day(end)
    if not req or req > today:
        req = today
    end_day = req
    start_day = _add_days(end_day, -(WINDOW_DAYS - 1))
    avail = _daybook.available_days(conn, today)
    has_older = any(d < start_day for d in avail)

    days_out: list[dict] = []
    totals = {
        "goals_total": 0,
        "goals_done": 0,
        "goals_abandoned": 0,
        "goals_open": 0,
        "rituals_done": 0,
        "walks_count": 0,
        "days_with_records": 0,
        "bookmarked_days": 0,
        "active_days": 0,
    }
    for i in range(WINDOW_DAYS):
        day = _add_days(start_day, i)
        entry = _daybook._entry(conn, day, today) if day <= today else {}
        sm = entry.get("summary") or {}
        has_any = bool(sm.get("has_any"))
        bookmarked = bool(entry.get("bookmarked"))
        has_mark = bool(has_any or bookmarked)
        if has_any:
            totals["days_with_records"] += 1
        if bookmarked:
            totals["bookmarked_days"] += 1
        if has_mark:
            totals["active_days"] += 1
        for k in ("goals_total", "goals_done", "goals_abandoned", "goals_open",
                  "rituals_done", "walks_count"):
            totals[k] += int(sm.get(k) or 0)
        days_out.append({
            "day": day,
            "day_short": _daybook._day_short(day),
            "day_num": day[-2:] if len(day) == 10 else "",
            "weekday_short": _weekday_short(day),
            "weekday": _daybook._weekday(day),
            "is_today": day == today,
            "goals_total": int(sm.get("goals_total") or 0),
            "goals_done": int(sm.get("goals_done") or 0),
            "goals_open": int(sm.get("goals_open") or 0),
            "rituals_done": int(sm.get("rituals_done") or 0),
            "walks_count": int(sm.get("walks_count") or 0),
            "has_any": has_any,
            "bookmarked": bookmarked,
            "has_mark": has_mark,
            "note": entry.get("note") or "",
            "_score": _day_score(entry) if entry else 0,
        })

    highlight = None
    bms = [d for d in days_out if d.get("bookmarked")]
    if bms:
        top = bms[-1]
        highlight = {
            "day": top["day"], "day_short": top["day_short"], "weekday": top["weekday"],
            "reason": "你给它折过角。", "note": top.get("note") or "",
        }
    else:
        marked = [d for d in days_out if d.get("has_any")]
        if marked:
            top = max(marked, key=lambda d: (d.get("_score") or 0, d["day"]))
            highlight = {
                "day": top["day"], "day_short": top["day_short"], "weekday": top["weekday"],
                "reason": "这一周记得最多的一页。", "note": top.get("note") or "",
            }
    for d in days_out:
        d.pop("_score", None)

    has_any = totals["active_days"] > 0
    summary = _summary_for(totals)
    next_end = ""
    if end_day < today:
        cand = _add_days(end_day, WINDOW_DAYS)
        next_end = today if cand > today else cand
    return {
        "ok": True,
        "now": now,
        "today": today,
        "end_day": end_day,
        "start_day": start_day,
        "is_current": end_day == today,
        "range_text": _range_text(start_day, end_day),
        "days": days_out,
        "totals": totals,
        "has_any": has_any,
        "summary": summary,
        "highlight": highlight,
        "prev_end": _add_days(start_day, -1) if has_older else "",
        "next_end": next_end,
        "limits_note": WEEK_LIMITS_NOTE,
        "updated_at": now,
    }