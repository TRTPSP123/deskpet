# -*- coding: utf-8 -*-
"""小桌朋友圈 · 定时发布调度。复用 proactive.py 的 daemon 线程模式。

早中晚窗口随机发 3~5 条；用户正在聊天时不插发；深夜不发。
调试模式（feature_toggles['moments.debug']）把窗口缩到分钟级，方便快速看完整流程。
"""
from __future__ import annotations

import random
import threading
import time

from .. import db
from ..core.safe import log_exc as _log_exc
from ..core import moment_gen

_stop = threading.Event()
_thread: threading.Thread | None = None

WINDOWS = {"morning": (7, 9), "noon": (12, 14), "evening": (19, 22)}
BEAT_SEC = 600          # 正常每 10 分钟检查一次
DEBUG_BEAT_SEC = 20     # 调试模式每 20 秒


def _toggle(key: str) -> bool:
    row = db.get_conn().execute("SELECT enabled FROM feature_toggles WHERE key=?", (key,)).fetchone()
    return bool(row and row["enabled"])


def _slot_now(debug: bool) -> str | None:
    t = time.localtime()
    if debug:
        # 调试：每 2 分钟轮换一个时段，凑够 3 条就停
        return random.choice(list(WINDOWS))
    h = t.tm_hour
    for name, (a, b) in WINDOWS.items():
        if a <= h < b:
            return name
    return None


def _user_busy() -> bool:
    """最近 2 分钟有用户消息 → 正在聊天，不插发。"""
    lo = int(time.time() * 1000) - 120_000
    try:
        row = db.get_conn().execute(
            "SELECT 1 FROM messages WHERE role='user' AND time>? LIMIT 1", (lo,)).fetchone()
        return bool(row)
    except Exception as _e:
        _log_exc("moments.busy", _e)
        return False


def _loop() -> None:
    day_target = None
    last_day = -1
    while not _stop.is_set():
        try:
            if not _toggle("moments"):
                _stop.wait(BEAT_SEC)
                continue
            debug = _toggle("moments.debug")
            today = time.localtime().tm_yday
            if today != last_day:
                day_target = random.randint(3, 5)  # 每天 3~5 条
                last_day = today
            slot = _slot_now(debug)
            counts = moment_gen.count_today()
            if slot and counts["count"] < (day_target or 3) and counts["by_slot"].get(slot, 0) < 2:
                if debug or not _user_busy():
                    moment_gen.generate_moment(slot=slot, debug=debug)
            _stop.wait(DEBUG_BEAT_SEC if debug else BEAT_SEC)
        except Exception as _e:
            _log_exc("moments.loop", _e)
            _stop.wait(60)


def start_scheduler() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="moments")
    _thread.start()
