# -*- coding: utf-8 -*-
"""K397–K416：桌宠「小本」——把每天桌边发生过的小事收成一页。

只读聚合 micro_goals / ritual_log / curiosity_walks，加一个本地「折角」标记
（daybook_marks）；0 LLM、0 联网、0 主动消息、不写对话、不推进 tick、不改旧表。

- snapshot(): 某一页（默认今天）的小事、小仪式、小发现、当天小偏好与一句小记，
  以及有记录的日子列表、前一天/后一天导航。
- set_bookmark(): 给某页折角 / 展平折角，幂等，只写 daybook_marks。
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from .. import db
from . import rituals as _rituals

_TZ = timezone(timedelta(hours=8))
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
LIMITS_NOTE = "小本只记桌边发生过的小事，不联网，也不替谁下结论。"
_GOAL_STATUS_TEXT = {
    "open": "还在手边",
    "done": "做完了",
    "abandoned": "先放一边",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_int(value, default: int = 0) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            out = float(value)
        except (TypeError, ValueError):
            return int(default)
        return int(out) if math.isfinite(out) else int(default)


def _flag(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        try:
            f = float(value)
            return math.isfinite(f) and f != 0 if math.isfinite(f) else default
        except (TypeError, ValueError, OverflowError):
            return default
    s = str(value if value is not None else "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", "none", ""):
        return False
    return default


def today_key(now_ms: int | None = None) -> str:
    ts = (now_ms if now_ms is not None else _now_ms()) / 1000.0
    return datetime.fromtimestamp(ts, _TZ).strftime("%Y-%m-%d")


def _hm(ts_ms: int) -> str:
    try:
        return datetime.fromtimestamp(int(ts_ms) / 1000.0, _TZ).strftime("%H:%M")
    except Exception:
        return ""


def _day_short(day: str) -> str:
    try:
        d = datetime.strptime(str(day or ""), "%Y-%m-%d")
        return f"{d.month}月{d.day}日"
    except Exception:
        return str(day or "")


def _weekday(day: str) -> str:
    try:
        d = datetime.strptime(str(day or ""), "%Y-%m-%d")
        return _WEEKDAYS[d.weekday()]
    except Exception:
        return ""


def valid_day(day) -> str:
    """只接受严格的 YYYY-MM-DD；不合法返回空串。"""
    s = str(day or "").strip()
    if len(s) != 10:
        return ""
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
    except Exception:
        return ""
    return d.strftime("%Y-%m-%d") if d.strftime("%Y-%m-%d") == s else ""


def _table_exists(conn, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return bool(row)
    except Exception:
        return False


def _ensure_marks(conn) -> None:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS daybook_marks ("
            "day_key TEXT PRIMARY KEY, created_at INTEGER NOT NULL)"
        )
    except Exception:
        pass


def _query(conn, sql: str, args: tuple = ()) -> list:
    try:
        return list(conn.execute(sql, args).fetchall())
    except Exception:
        return []


def _goals_for(conn, day: str) -> list[dict]:
    if not _table_exists(conn, "micro_goals"):
        return []
    rows = _query(
        conn,
        "SELECT id, title, action, status, progress_ticks, target_ticks "
        "FROM micro_goals WHERE day_key=? ORDER BY created_at ASC, id ASC",
        (day,),
    )
    out = []
    for r in rows:
        row = dict(r)
        status = str(row.get("status") or "open").strip() or "open"
        if status not in _GOAL_STATUS_TEXT:
            status = "open"
        out.append({
            "id": row.get("id") or "",
            "title": row.get("title") or "",
            "action": row.get("action") or "breathe",
            "status": status,
            "status_text": _GOAL_STATUS_TEXT[status],
            "progress_ticks": max(0, _safe_int(row.get("progress_ticks"), 0)),
            "target_ticks": max(0, _safe_int(row.get("target_ticks"), 0)),
        })
    return out


def _rituals_for(conn, day: str) -> list[dict]:
    if not _table_exists(conn, "ritual_log"):
        return []
    rows = _query(
        conn,
        "SELECT ritual_id, fired_at FROM ritual_log WHERE day_key=? ORDER BY fired_at ASC",
        (day,),
    )
    labels = {str(r["id"]): str(r["label"]) for r in _rituals.RITUALS}
    out = []
    for r in rows:
        row = dict(r)
        rid = str(row.get("ritual_id") or "")
        ts = max(0, _safe_int(row.get("fired_at"), 0))
        out.append({
            "id": rid,
            "label": labels.get(rid, rid),
            "hm": _hm(ts) if ts > 0 else "",
            "fired_at": ts,
        })
    return out


def _discoveries_for(conn, day: str) -> list[dict]:
    if not _table_exists(conn, "curiosity_walks"):
        return []
    rows = _query(
        conn,
        "SELECT id, seq, title, detail, action, source, created_at FROM curiosity_walks "
        "WHERE day_key=? ORDER BY seq ASC, created_at ASC",
        (day,),
    )
    out = []
    for r in rows:
        row = dict(r)
        created = max(0, _safe_int(row.get("created_at"), 0))
        out.append({
            "id": row.get("id") or "",
            "seq": max(0, _safe_int(row.get("seq"), 0)),
            "title": row.get("title") or "小发现",
            "detail": row.get("detail") or "",
            "action": row.get("action") or "look_around",
            "source": row.get("source") or "桌边观察",
            "hm": _hm(created) if created > 0 else "",
            "created_at": created,
        })
    return out


def _is_bookmarked(conn, day: str) -> bool:
    if not _table_exists(conn, "daybook_marks"):
        return False
    return bool(_query(conn, "SELECT day_key FROM daybook_marks WHERE day_key=? LIMIT 1", (day,)))


def available_days(conn, today: str) -> list[str]:
    """有记录的日子 + 今天（有折角的日子也算），倒序，供翻页导航。"""
    cut = valid_day(today) or today_key()
    days = {cut}
    for table in ("micro_goals", "ritual_log", "curiosity_walks", "daybook_marks"):
        if not _table_exists(conn, table):
            continue
        for r in _query(
            conn,
            f"SELECT DISTINCT day_key FROM {table} WHERE day_key <= ? "
            "AND day_key GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'",
            (cut,),
        ):
            d = valid_day(r[0] if not isinstance(r, dict) else r.get("day_key"))
            if d:
                days.add(d)
    return sorted(days, reverse=True)


def _note_for(is_today: bool, stats: dict, discoveries: list[dict]) -> str:
    """确定性的小日子一句话：只陈述当天真实记录，不评价、不催、不卖惨。"""
    lead = "今天" if is_today else "那天"
    parts: list[str] = []
    done = int(stats.get("goals_done") or 0)
    open_n = int(stats.get("goals_open") or 0)
    aband = int(stats.get("goals_abandoned") or 0)
    if done and open_n:
        parts.append(f"做完了 {done} 件小事，还有 {open_n} 件留在手边")
    elif done and aband:
        parts.append(f"做完了 {done} 件小事，另有 {aband} 件先放到了一边")
    elif done:
        parts.append(f"做完了 {done} 件小事")
    elif open_n:
        parts.append(f"把 {open_n} 件小事放在手边，慢慢做着")
    elif aband:
        parts.append(f"有 {aband} 件小事先放到了一边")
    walks = int(stats.get("walks_count") or 0)
    if walks:
        if discoveries:
            title = discoveries[-1].get("title") or "小发现"
            parts.append(f"在桌边转了 {walks} 圈，带回《{title}》")
        else:
            parts.append(f"在桌边转了 {walks} 圈")
    rituals = int(stats.get("rituals_done") or 0)
    if rituals:
        parts.append(f"照面了 {rituals} 个小仪式")
    if not parts:
        return f"{lead}它没走远，安安静静待着，也算一天。"
    return f"{lead}它" + "，".join(parts) + "。"


def _entry(conn, day: str, today: str) -> dict:
    goals = _goals_for(conn, day)
    rituals = _rituals_for(conn, day)
    discoveries = _discoveries_for(conn, day)
    stats = {
        "goals_total": len(goals),
        "goals_done": sum(1 for g in goals if g["status"] == "done"),
        "goals_abandoned": sum(1 for g in goals if g["status"] == "abandoned"),
        "goals_open": sum(1 for g in goals if g["status"] == "open"),
        "rituals_done": len(rituals),
        "walks_count": len(discoveries),
        "has_any": bool(goals or rituals or discoveries),
    }
    is_today = day == today
    preference = ""
    try:
        from . import micro_life
        preference = micro_life._preference_for(day)
    except Exception:
        preference = ""
    return {
        "day": day,
        "day_short": _day_short(day),
        "weekday": _weekday(day),
        "is_today": is_today,
        "summary": stats,
        "goals": goals,
        "rituals": rituals,
        "discoveries": discoveries,
        "preference": preference,
        "note": _note_for(is_today, stats, discoveries),
        "bookmarked": _is_bookmarked(conn, day),
    }


def snapshot(conn=None, now_ms: int | None = None, day: str | None = None) -> dict:
    """某一页小本（只读，不插入、不推进 tick、不写状态）。"""
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else _now_ms())
    today = today_key(now)
    req = valid_day(day)
    if not req or req > today:
        req = today
    days = available_days(conn, today)
    prev_day = next((d for d in days if d < req), "")
    next_day = next((d for d in reversed(days) if d > req), "")
    return {
        "ok": True,
        "day": req,
        "now": now,
        "is_today": req == today,
        "entry": _entry(conn, req, today),
        "days": days,
        "days_count": len(days),
        "prev_day": prev_day,
        "next_day": next_day,
        "limits_note": LIMITS_NOTE,
        "updated_at": now,
    }


def set_bookmark(conn=None, now_ms: int | None = None, day: str = "", on: bool = True) -> dict:
    """给某一页折角 / 展平折角（幂等，只写 daybook_marks）。"""
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else _now_ms())
    today = today_key(now)
    d = valid_day(day)
    if not d or d > today:
        raise ValueError("bad_day")
    _ensure_marks(conn)
    flag = _flag(on, default=True)
    with db._lock:
        if flag:
            conn.execute(
                "INSERT OR IGNORE INTO daybook_marks(day_key, created_at) VALUES(?,?)",
                (d, now),
            )
        else:
            conn.execute("DELETE FROM daybook_marks WHERE day_key=?", (d,))
        conn.commit()
    snap = snapshot(conn, now, d)
    return {
        "ok": True,
        "day": d,
        "bookmarked": flag,
        "snapshot": snap,
        "line": "给这页折了个角。" if flag else "折角展平了。",
    }