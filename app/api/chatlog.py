"""统一聊天记录（底本）。

2026-12-02：飞书 / QQ 官方机器人私聊原来各写各的通道会话，聊天记录页只读
桌面主会话，用户就看不到。这里把「主对话 + 飞书 + QQ」按时间合成一本底本；
以后私聊还会直接写主会话，群聊仍单独留在通道会话里。
"""
from __future__ import annotations

import time

from fastapi import APIRouter
from fastapi import Query

from .. import db, settings_store
from ..core import main_session

router = APIRouter()

MAX_LIMIT = 300


def _sources() -> list[dict]:
    """当前底本包含的会话；主对话 + 近期有本人发言的其它会话 + 配置里的通道。

    2026-12-03：手机端用了另一个 session，聊天记录只读主对话就看不到当天
    手机上的文字和语音。这里把最近 48 小时内有本人发言的 active 会话也并进来，
    不再只认主对话；通道会话仍按配置单独加入。
    """
    out: list[dict] = []
    seen: set[str] = set()

    def add(sid: str, channel: str, label: str) -> None:
        sid = (sid or "").strip()
        if not sid or sid in seen:
            return
        try:
            from ..memory import store
            if not store.session_exists(sid):
                return
        except Exception:
            return
        seen.add(sid)
        out.append({"id": sid, "channel": channel, "label": label})

    def add_recent_owner_sessions(main_sid: str) -> None:
        cutoff = int(time.time() * 1000) - 48 * 60 * 60 * 1000
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT s.id AS sid, MAX(m.time) AS last_at "
            "FROM sessions s JOIN messages m ON m.session_id=s.id "
            "WHERE s.status='active' AND m.time>=? "
            "AND EXISTS (SELECT 1 FROM messages u WHERE u.session_id=s.id "
            "            AND u.role='user' AND u.time>=?) "
            "GROUP BY s.id ORDER BY last_at DESC LIMIT 6",
            (cutoff, cutoff),
        ).fetchall()
        for row in rows:
            sid = str(row["sid"] or "")
            if not sid or sid == main_sid or main_session.is_channel_session(sid):
                continue
            add(sid, "other", "其他会话")

    main_sid = main_session.current()
    add(main_sid, "main", "桌面")
    add_recent_owner_sessions(main_sid)
    add(str(settings_store.get("channel.feishu_session", "") or ""), "feishu", "飞书")
    add(str(settings_store.get("channel.qq_session", "") or ""), "qq", "QQ 机器人")
    add(str(settings_store.get("qq.bot_session", "") or ""), "qqbot", "QQ 小号")
    return out


@router.get("/api/chatlog/messages")
def chatlog_messages(
    limit: int = 120,
    before_ts: int = 0,
    before_id: str = "",
    q: str = "",
) -> dict:
    """把主对话和通道会话合成一页，按真实时间排序（不是按各自 seq）。

    `before_ts/before_id` 是往上翻的游标：同一毫秒可能有多条，用 id 兜底。
    """
    limit = max(1, min(int(limit or 120), MAX_LIMIT))
    sources = _sources()
    if not sources:
        return {"messages": [], "has_more": False, "sources": []}
    ids = [s["id"] for s in sources]
    labels = {s["id"]: s for s in sources}
    ph = ",".join("?" for _ in ids)
    conn = db.get_conn()

    fields = ("m.id, m.session_id, m.seq, m.role, m.content, m.content_type, "
              "m.input_mode, m.time, m.source, m.audio, m.audio_ms, m.speaker, m.origin, m.bracket")
    base = (f"SELECT {fields} FROM messages m JOIN sessions s ON s.id=m.session_id "
            f"WHERE m.session_id IN ({ph}) AND m.status='normal'")

    q = (q or "").strip()
    if q:
        rows = conn.execute(
            base + " AND m.content LIKE ? ORDER BY m.time ASC, m.id ASC LIMIT ?",
            (*ids, "%" + q + "%", limit),
        ).fetchall()
        out = [dict(r) for r in rows]
        has_more = len(out) >= limit
    else:
        where = base
        args: list = list(ids)
        if before_ts and int(before_ts) > 0:
            where += " AND (m.time < ? OR (m.time = ? AND m.id < ?))"
            args += [int(before_ts), int(before_ts), before_id or ""]
        rows = conn.execute(
            where + " ORDER BY m.time DESC, m.id DESC LIMIT ?",
            (*args, limit + 1),
        ).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        out = [dict(r) for r in reversed(rows)]

    for m in out:
        src = labels.get(str(m.get("session_id") or ""), {})
        m["channel"] = src.get("channel", "")
        m["channel_label"] = src.get("label", "")
    return {"messages": out, "has_more": bool(has_more), "sources": sources}


@router.get("/api/chatlog/sources")
def chatlog_sources() -> dict:
    sources = _sources()
    conn = db.get_conn()
    for s in sources:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MAX(time) AS last_at FROM messages "
            "WHERE session_id=? AND status='normal'", (s["id"],)
        ).fetchone()
        s["messages"] = int(row["n"] or 0) if row else 0
        s["last_at"] = int(row["last_at"] or 0) if row else 0
    return {"sources": sources}
