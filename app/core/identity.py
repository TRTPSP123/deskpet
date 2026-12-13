"""本地身份：这一对「你 ↔ 它」。

对应《关系松绑与显式约束表》第 3.3 节：熟悉感和约束表不是"它"的全局属性，
是**这一对关系**的属性。换用户或换宠物 = 回冷启动基线。

两个码都是本地随机生成的，不联网、不绑手机号、不取设备指纹。
头像和名字只是展示标签，改了 ID 不变——ID 生成后不可改，改了就是新建一对关系。
"""
from __future__ import annotations

import uuid

from .. import settings_store

USER_KEY = "identity.user_id"
PET_KEY = "identity.pet_id"


def _ensure() -> tuple[str, str]:
    uid = (settings_store.get(USER_KEY, "") or "").strip()
    if not uid:
        uid = uuid.uuid4().hex
        settings_store.set(USER_KEY, uid)
    pid = (settings_store.get(PET_KEY, "") or "").strip()
    if not pid:
        pid = uuid.uuid4().hex
        settings_store.set(PET_KEY, pid)
    return uid, pid


def current() -> tuple[str, str]:
    """当前这一对 (用户ID, 宠物ID)。"""
    try:
        return _ensure()
    except Exception:
        return ("", "")


def reset_pet() -> tuple[str, str]:
    """换一条"鱼"：新宠物不认旧人，约束表跟着换作用域。"""
    settings_store.set(PET_KEY, uuid.uuid4().hex)
    return current()
