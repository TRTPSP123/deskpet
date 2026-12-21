"""角色自主社交 · 后台调度（K570+）。

每 3 分钟看一眼：只有用户在忙/刚聊过、或者不是自动开关打开时都不会动作；
真正做不做还由 social.tick 的空闲门控、全局冷却、随机跳过决定。
测试/开发环境（DESKPET_DEV=1）不自动跑，避免干扰用例与烧模型 token。
"""
from __future__ import annotations

import os
import threading

from ..core.safe import log_exc as _log_exc

_stop = threading.Event()
_thread: threading.Thread | None = None
BEAT_SEC = 180
FIRST_DELAY_SEC = 90


def _loop() -> None:
    if _stop.wait(FIRST_DELAY_SEC):
        return
    if os.environ.get("DESKPET_DEV") == "1":
        return
    while not _stop.is_set():
        try:
            from ..core import social

            social.tick(force=False)
        except Exception as _e:  # noqa: BLE001
            _log_exc("social.loop", _e)
        _stop.wait(BEAT_SEC)


def start_scheduler() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="social")
    _thread.start()


def stop_scheduler() -> None:
    _stop.set()