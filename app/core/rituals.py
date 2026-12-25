# -*- coding: utf-8 -*-
"""D3 每日小仪式（窗口内、单次、可预期；0 LLM / 0 主动消息 / 0 气泡）。

- 3 个固定时段小仪式（早/下午/晚），每个窗口 15 分钟，命中后当天只触发一次；
- 触发后维持 12 秒（前端 6 秒轮询能看到同一动作），之后自动回到常规动作；
- 受 `ui.rituals` 设置开关、world_state 精力下限与既有的“安静/别打扰/全屏”闸门约束；
- 不产生消息、不写对话、不调用模型。
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
ACTIVE_MS = 12_000
WINDOW_MIN = 15

RITUALS = [
    {"id": "morning_peek", "start_min": 8 * 60 + 30, "action_id": "idle",
     "label": "早上照个面", "why": "每日小仪式·早上"},
    {"id": "afternoon_stretch", "start_min": 15 * 60, "action_id": "bored",
     "label": "下午伸个懒腰", "why": "每日小仪式·下午"},
    {"id": "night_winddown", "start_min": 22 * 60 + 30, "action_id": "write",
     "label": "夜里收个尾", "why": "每日小仪式·晚上"},
]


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


def enabled() -> bool:
    try:
        from .. import settings_store as _ss
        v = _ss.get("ui.rituals", True)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            f = float(v)
            return math.isfinite(f) and f != 0
        s = str(v if v is not None else "none").strip().lower()
        if s in ("", "0", "false", "off", "no", "none"):
            return False
        if s in ("1", "true", "on", "yes"):
            return True
        try:
            f = float(s)
        except ValueError:
            return True
        return math.isfinite(f) and f != 0
    except Exception:
        return True


def _day_and_minute(now_ms: int) -> tuple[str, int]:
    dt = datetime.fromtimestamp(now_ms / 1000.0, _TZ)
    return dt.strftime("%Y-%m-%d"), dt.hour * 60 + dt.minute


def _ensure_table(conn) -> None:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ritual_log ("
            "day_key TEXT NOT NULL, ritual_id TEXT NOT NULL, fired_at INTEGER NOT NULL, "
            "PRIMARY KEY(day_key, ritual_id))")
    except Exception:
        pass


def _payload(r: dict) -> dict:
    aid = r["action_id"]
    return {
        "id": "ritual_" + r["id"], "ritual_id": r["id"],
        "name": r["label"], "label": r["label"], "why": r["why"],
        "action_id": aid, "state": aid, "anim": aid,
        "ritual": True,
    }


def _hm(start_min: int) -> str:
    h, m = divmod(int(start_min), 60)
    return f"{h:02d}:{m:02d}"


def today_status(conn=None, now_ms: int | None = None) -> dict:
    """K358：只读的今日小仪式状态（给「今天的小事」卡片看，不触发、不写日志）。

    返回 enabled / slots（done|now|upcoming|missed）/ next（下一个或明天第一个）/
    fired（今天已触发的时间）。全部空也安全。
    """
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    day, minute = _day_and_minute(now)
    fired_map: dict[str, int] = {}
    try:
        _ensure_table(conn)
        rows = conn.execute(
            "SELECT ritual_id, fired_at FROM ritual_log WHERE day_key=?", (day,)).fetchall()
        for r in rows:
            try:
                fired_map[str(r["ritual_id"])] = max(0, _safe_int(r["fired_at"], 0))
            except Exception:
                continue
    except Exception:
        fired_map = {}
    slots = []
    for r in RITUALS:
        start = int(r["start_min"])
        rid = str(r["id"])
        fired_at = int(fired_map.get(rid) or 0)
        if fired_at > 0:
            state = "done"
        elif start <= minute < start + WINDOW_MIN:
            state = "now"
        elif minute < start:
            state = "upcoming"
        else:
            state = "missed"
        slots.append({
            "id": rid, "label": r["label"], "time": _hm(start),
            "start_min": start, "action_id": r["action_id"], "state": state,
            "fired_at": fired_at, "fired_hm": _hm_from_ms(fired_at) if fired_at else "",
        })
    next_slot = None
    for s in slots:
        if s["state"] in ("now", "upcoming"):
            next_slot = s
            break
    next_tomorrow = False
    if next_slot is None and slots:
        next_slot = slots[0]
        next_tomorrow = True
    fired = [{"id": s["id"], "label": s["label"], "hm": s["fired_hm"]}
             for s in slots if s["fired_at"] > 0]
    return {
        "enabled": enabled(), "day": day, "minute": minute,
        "slots": slots, "fired": fired,
        "next": ({**next_slot, "tomorrow": next_tomorrow} if next_slot else None),
    }


def _hm_from_ms(ts_ms: int) -> str:
    try:
        dt = datetime.fromtimestamp(int(ts_ms) / 1000.0, _TZ)
        return dt.strftime("%H:%M")
    except Exception:
        return ""


def current(conn=None, now_ms: int | None = None) -> dict | None:
    """返回当前窗口内应触发/正在维持的小仪式；没有就返回 None（完全安静）。"""
    if not enabled():
        return None
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    day, minute = _day_and_minute(now)
    slot = None
    for r in RITUALS:
        start = int(r["start_min"])
        if start <= minute < start + WINDOW_MIN:
            slot = r
            break
    if slot is None:
        return None
    # 状态核 consumes：精力太低时不演，避免“没电还蹦跶”
    try:
        from . import world_state as _ws
        st = _ws.ensure_state(conn, now)
        if float(st.get("energy") or 0.0) < 0.15:
            return None
    except Exception:
        pass
    _ensure_table(conn)
    try:
        row = conn.execute(
            "SELECT fired_at FROM ritual_log WHERE day_key=? AND ritual_id=?",
            (day, slot["id"])).fetchone()
    except Exception:
        return None
    if row is not None:
        fired = _safe_int(row["fired_at"], 0)
        # K649：fired_at=0 是坏记录，按“没触发过”重新落时间；时钟小回拨仍维持同一次仪式
        if fired > 0:
            if 0 <= now - fired <= ACTIVE_MS or 0 < fired - now <= ACTIVE_MS:
                return _payload(slot)
            return None
    try:
        with db._lock:
            if row is None:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
                    (day, slot["id"], now))
                if int(cur.rowcount or 0) <= 0:
                    row2 = conn.execute(
                        "SELECT fired_at FROM ritual_log WHERE day_key=? AND ritual_id=?",
                        (day, slot["id"])).fetchone()
                    fired2 = _safe_int(row2["fired_at"], 0) if row2 is not None else 0
                    conn.commit()
                    if fired2 > 0 and abs(now - fired2) <= ACTIVE_MS:
                        return _payload(slot)
                    return None
            else:
                cur = conn.execute(
                    "UPDATE ritual_log SET fired_at=? WHERE day_key=? AND ritual_id=? AND COALESCE(fired_at,0)<=0",
                    (now, day, slot["id"]))
                if int(cur.rowcount or 0) <= 0:
                    conn.rollback()
                    return None
            conn.commit()
    except Exception:
        return None
    return _payload(slot)
