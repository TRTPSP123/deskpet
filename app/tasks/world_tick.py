# -*- coding: utf-8 -*-
"""P1 状态核后台 tick：3 分钟一次，纯确定性 0 LLM；启动立刻补算一次（上限写死在 world_state）。"""
from __future__ import annotations

import asyncio

from ..core import world_state as ws

_task: asyncio.Task | None = None


async def _loop() -> None:
    while True:
        try:
            await asyncio.to_thread(ws.tick)
        except Exception:
            pass
        await asyncio.sleep(ws.TICK_SECONDS)


def start_scheduler() -> None:
    global _task
    if _task and not _task.done():
        return
    try:
        loop = asyncio.get_running_loop()
        _task = loop.create_task(_loop())
    except RuntimeError:
        pass