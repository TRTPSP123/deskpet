# -*- coding: utf-8 -*-
"""D3 每日小仪式（窗口内、单次、可预期；0 LLM / 0 主动消息 / 0 气泡）。

- 3 个固定时段小仪式（早/下午/晚），每个窗口 15 分钟，命中后当天只触发一次；
- 触发后维持 12 秒（前端 6 秒轮询能看到同一动作），之后自动回到常规动作；
- 受 `ui.rituals` 设置开关、world_state 精力下限与既有的“安静/别打扰/全屏”闸门约束；
- 不产生消息、不写对话、不调用模型。
"""
from __future__ import annotations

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


def enabled() -> bool:
    try:
        from .. import settings_store as _ss
        v = _ss.get("ui.rituals", True)
        if isinstance(v, bool):
            return v
        return str(v if v is not None else "1").strip().lower() not in ("0", "false", "off", "no", "none", "")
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
    row = conn.execute(
        "SELECT fired_at FROM ritual_log WHERE day_key=? AND ritual_id=?",
        (day, slot["id"])).fetchone()
    if row is not None:
        fired = int(row["fired_at"] or 0)
        if 0 <= now - fired <= ACTIVE_MS:
            return _payload(slot)
        return None
    try:
        with db._lock:
            conn.execute(
                "INSERT OR IGNORE INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
                (day, slot["id"], now))
            conn.commit()
    except Exception:
        return None
    return _payload(slot)