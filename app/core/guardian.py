"""监护人暂停（安全闸门 0.4，比其它所有闸门都靠前）。

一句话：**按了暂停，它就不说话了**——不回、不主动、不记忆、不自我状态。
只留一条提示，告诉你"暂停着，点恢复就能继续"。

为什么单列一个开关：
- 家长/监护人需要一个"立刻闭嘴"的手闸，而不是去关一堆功能；
- 它必须比一切自动逻辑更靠前，不能被"主动问候""自状态"绕过去。

作用域：本机这一对（(user_id, pet_id) 的 settings 键），不联网、不上报。
"""
from __future__ import annotations

from .. import settings_store

KEY = "safety.guardian_paused"

PAUSED_NOTE = "小桌现在被暂停了（监护人设置）。点设置里的「恢复」就能继续聊。"


def is_paused() -> bool:
    """字符串坑：settings 里存的是 '1'/'0'，别用 bool() 直接判。"""
    try:
        raw = settings_store.get(KEY, "0")
    except Exception:
        return False
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def set_paused(on: bool) -> bool:
    settings_store.set(KEY, "1" if on else "0")
    return is_paused()


def note() -> str:
    return PAUSED_NOTE
