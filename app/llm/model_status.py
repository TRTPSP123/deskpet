"""每个服务商的连通状态（设置面板模型列表后面的小圆点用）。

- 没配 key / 最近调用失败 → 灰；配了 key 且没被标过失败 → 亮。
- 只有「失败」是持久的：一旦某家用着用着欠费/key 失效，就一直灰着，
  直到用户重新填 key 走 /api/models/check 验证通过，或者那家真的成功回了一次话。
- 这里只存内存，重启后回到「有 key 就先亮」；真失效会在下一次对话失败时立刻标灰。
"""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_states: dict[str, dict] = {}      # provider -> {ok: bool|None, checked_at, reason}


def state(provider: str) -> dict:
    with _lock:
        return dict(_states.get(str(provider)) or {"ok": None, "checked_at": 0.0, "reason": ""})


def mark_up(provider: str) -> None:
    with _lock:
        _states[str(provider)] = {"ok": True, "checked_at": time.time(), "reason": ""}


def mark_down(provider: str, reason: str = "") -> None:
    with _lock:
        _states[str(provider)] = {"ok": False, "checked_at": time.time(), "reason": str(reason)[:140]}


def reset(provider: str | None = None) -> None:
    """换 key / 重新配置时清掉旧结论。"""
    with _lock:
        if provider is None:
            _states.clear()
        else:
            _states.pop(str(provider), None)
