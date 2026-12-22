"""主对话会话（桌面 + 私聊通道共用）。

2026-12-02 用户反馈：飞书 / QQ 官方机器人私聊的消息没有进「聊天记录」。
原因是通道各自建了 `feishu-…` / `qq-…` 会话，桌面聊天记录只读主会话。

这里统一：私聊当主人自己，直接写主会话；群聊仍是外来者，留在通道会话。
主会话由桌面端创建 / 接回时绑定，通道拿不到绑定时退到最近一个非通道会话。
"""
from __future__ import annotations

import uuid

from .. import db, settings_store

MAIN_KEY = "chat.main_session"
_CHANNEL_PREFIXES = ("qq-", "feishu-", "onebot-", "channel-")


def is_channel_session(session_id: str) -> bool:
    return any((session_id or "").startswith(p) for p in _CHANNEL_PREFIXES)


def bind(session_id: str) -> str:
    """把一个已存在的会话设为主对话（桌面新建/接回时调用）。"""
    sid = (session_id or "").strip()
    if not sid or is_channel_session(sid):
        return ""
    from ..memory import store

    if not store.session_exists(sid):
        return ""
    settings_store.set(MAIN_KEY, sid)
    return sid


def latest_owner_session() -> str:
    """最近一个不是通道会话、且有过消息的 active 会话。"""
    conn = db.get_conn()
    row = conn.execute(
        "SELECT s.id, MAX(m.time) AS last_at FROM sessions s "
        "JOIN messages m ON m.session_id = s.id AND m.status='normal' "
        "WHERE s.status='active' "
        "AND s.id NOT LIKE 'qq-%' AND s.id NOT LIKE 'feishu-%' "
        "AND s.id NOT LIKE 'onebot-%' AND s.id NOT LIKE 'channel-%' "
        "GROUP BY s.id ORDER BY last_at DESC LIMIT 1"
    ).fetchone()
    return str(row["id"]) if row else ""


def current() -> str:
    """当前主对话；没有就接最近的旧主会话，再没有才新建。"""
    sid = str(settings_store.get(MAIN_KEY, "") or "").strip()
    from ..memory import store

    if sid and not is_channel_session(sid) and store.session_exists(sid):
        return sid
    sid = latest_owner_session()
    if sid:
        bind(sid)
        return sid
    sid = uuid.uuid4().hex
    store.create_session(sid, "default")
    bind(sid)
    return sid
