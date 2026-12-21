"""记忆存储：消息落库 + FTS5 索引（第 1 周基础层）。

对应文档 7.1「原文层全量归档」：消息即原文，先落库不删；
摘要/情节/画像等异步抽取在后续周接入。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid

from .. import db
from ..core import idempotency
from ..core import seq as seq_mod
from ..core import tokenizer
from . import privacy


def _now_ms() -> int:
    return int(time.time() * 1000)


def create_session(session_id: str, persona_id: str = "default") -> str:
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        conn.execute(
            "INSERT OR IGNORE INTO sessions(id, created_at, last_active_at, persona_id) "
            "VALUES(?,?,?,?)",
            (session_id, now, now, persona_id),
        )
        conn.commit()
    return session_id


def session_exists(session_id: str) -> bool:
    conn = db.get_conn()
    cur = conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,))
    return cur.fetchone() is not None


_audio_cols_ready = False


def _ensure_audio_cols(conn) -> None:
    """语音消息要挂音频文件（2026-12-01）：给老库补两列。

    不能只靠进程级 once 标记：设置里“切换数据目录”会 close_conn 后打开另一座库
    （测试也会切临时库），新库同样可能缺列。这里按连接内实际列集合判断，幂等且很轻。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if {"audio", "audio_ms", "speaker", "bracket", "attachments"}.issubset(cols):
        return
    for col in ("audio TEXT", "audio_ms INTEGER", "speaker TEXT", "bracket TEXT DEFAULT ''",
                "attachments TEXT DEFAULT ''"):
        try:
            conn.execute("ALTER TABLE messages ADD COLUMN " + col)
        except Exception:
            pass


def _attachments_of(raw) -> list:
    """把 messages.attachments 的 JSON 文本转回列表；老消息/坏数据回退空列表。"""
    if isinstance(raw, list):
        return raw
    try:
        data = json.loads(raw or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _with_attachments(rows: list[dict]) -> list[dict]:
    for row in rows:
        row["attachments"] = _attachments_of(row.get("attachments"))
    return rows


def save_message(
    session_id: str,
    role: str,
    content: str,
    *,
    client_msg_id: str | None = None,
    client_id: str | None = None,
    client_ts: int | None = None,
    input_mode: str = "text",
    content_type: str = "text",
    source: str = "",
    origin: str = "self",
    context_tag: str = "",
    audio: str = "",
    audio_ms: int = 0,
    speaker: str = "",
    bracket: str = "",
    attachments: list[dict] | None = None,
) -> dict:
    """保存一条消息，返回 {message_id, seq}。

    - 用户消息按 client_msg_id 幂等：已存在则返回原结果；
    - seq 由服务端分配，单调递增；
    - 同步写入 FTS5（jieba 预分词）。
    """
    conn = db.get_conn()
    _ensure_audio_cols(conn)

    # 幂等去重（仅用户消息有 client_msg_id）：已处理过则返回原结果，不重复写入
    if role == "user":
        existing = idempotency.find_existing(conn, client_msg_id)
        if existing:
            existing["duplicate"] = True
            return existing

    with db._lock:
        # 幂等检查放进锁内再查一次：两个同 client_msg_id 请求并发时，
        # 锁外预检可能都看不到对方，后进来的不能靠唯一索引报错收场。
        if role == "user":
            existing = idempotency.find_existing(conn, client_msg_id)
            if existing:
                existing["duplicate"] = True
                return existing
        # 2026-12-05：phone/proactive 两个线程同时写时撞过
        # "UNIQUE constraint failed: messages.session_id, messages.seq"。
        # 原因是失败的那次写留了个没回滚的事务，后面 next_seq 的 SELECT 一直在旧快照上，
        # 于是反复拿到同一个 seq。这里显式重试：失败就 rollback，重新发号再插。
        for _try in range(5):
            message_id = uuid.uuid4().hex
            s = seq_mod.next_seq(session_id)
            now = _now_ms()
            try:
                conn.execute(
                    "INSERT INTO messages(id, session_id, seq, role, content, content_type, "
                    "input_mode, client_msg_id, client_id, client_ts, time, source, origin, context_tag, audio, audio_ms, speaker, bracket, attachments) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (message_id, session_id, s, role, content, content_type,
                     input_mode, client_msg_id, client_id, client_ts, now, source, origin, context_tag,
                     audio or "", int(audio_ms or 0), speaker or "", bracket or "",
                     json.dumps(attachments or [], ensure_ascii=False)),
                )
                conn.execute(
                    "UPDATE sessions SET last_active_at=? WHERE id=?", (now, session_id)
                )
                conn.execute(
                    "INSERT INTO messages_fts(search_text, message_id) VALUES(?,?)",
                    (tokenizer.tokenize(privacy.redact(content)), message_id),
                )
                conn.commit()
                break
            except sqlite3.IntegrityError:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 - 回滚失败也要往下重试
                    pass
                if role == "user":
                    existing = idempotency.find_existing(conn, client_msg_id)
                    if existing:
                        existing["duplicate"] = True
                        return existing
                if _try == 4:
                    raise
    return {"message_id": message_id, "seq": s, "time": now, "duplicate": False}


def mute_recent(session_id: str, count: int = 3) -> int:
    """把最近几条用户消息标成 muted（2026-11-19，B 组「别记这个」）。

    不是删——原文照旧留着（append-only 是这套东西的地基），只是不再进记忆、
    不再被检索到。以后他主动问起，还能翻出来。
    """
    conn = db.get_conn()
    with db._lock:
        rows = conn.execute(
            "SELECT id FROM messages WHERE session_id=? AND role='user' AND status='normal' "
            "ORDER BY seq DESC LIMIT ?", (session_id, count)
        ).fetchall()
        for r in rows:
            conn.execute("UPDATE messages SET status='muted' WHERE id=?", (r["id"],))
        conn.commit()
    return len(rows)


def find_reply_after(session_id: str, user_seq: int) -> dict | None:
    """找某条用户消息之后的第一条桌宠回复（幂等重发时返回原结果用）。"""
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    cur = conn.execute(
        "SELECT id, seq, role, content, content_type, audio, audio_ms, time, source, bracket FROM messages "
        "WHERE session_id=? AND seq>? AND role='assistant' AND status='normal' "
        "ORDER BY seq ASC LIMIT 1",
        (session_id, user_seq),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return dict(row)


def get_messages(session_id: str, after_seq: int = 0, limit: int = 100) -> list[dict]:
    """增量拉取 seq > after_seq 的消息（断线恢复用）。

    limit 有硬上限 200（#42）：翻历史是分页翻的，一次要 5000 条只会把内存和渲染一起拖死。
    传 0 或负数按 1 处理，别让它变成"LIMIT -1 = 全表"。
    """
    if limit is None or limit <= 0:
        limit = 1
    limit = min(int(limit), 200)
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    cur = conn.execute(
        "SELECT id, seq, role, content, content_type, input_mode, time, source, audio, audio_ms, speaker, bracket, attachments FROM messages "
        "WHERE session_id=? AND seq>? AND status='normal' ORDER BY seq ASC LIMIT ?",
        (session_id, after_seq, limit),
    )
    return _with_attachments([dict(r) for r in cur.fetchall()])


def get_recent_messages(session_id: str, limit: int = 200) -> list[dict]:
    """开机首屏用：取**最后** N 条，而不是最早 N 条。

    get_messages 是 seq 升序 + LIMIT，一个会话攒过 200 条以后，
    首屏拉到的全是很早以前的话，最新那几句反而看不到（2026-12-01 用户反馈）。
    这里倒序取再翻回来，保证首屏永远落在最近这一段。
    """
    if limit is None or limit <= 0:
        limit = 1
    limit = min(int(limit), 200)
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    cur = conn.execute(
        "SELECT id, seq, role, content, content_type, input_mode, time, source, audio, audio_ms, speaker, bracket, attachments FROM messages "
        "WHERE session_id=? AND status='normal' ORDER BY seq DESC LIMIT ?",
        (session_id, limit),
    )
    return _with_attachments([dict(r) for r in reversed(cur.fetchall())])


def get_messages_before(session_id: str, before_seq: int, limit: int = 100) -> list[dict]:
    """往前翻一页：取 seq < before_seq 的最后 limit 条，按时间升序返回（2026-12-01 主人要求）。"""
    if limit is None or limit <= 0:
        limit = 1
    limit = min(int(limit), 200)
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    cur = conn.execute(
        "SELECT id, seq, role, content, content_type, input_mode, time, source, audio, audio_ms, speaker, bracket, attachments FROM messages "
        "WHERE session_id=? AND seq<? AND status='normal' ORDER BY seq DESC LIMIT ?",
        (session_id, int(before_seq), limit),
    )
    return _with_attachments([dict(r) for r in reversed(cur.fetchall())])


def search_messages(session_id: str, q: str, limit: int = 200) -> list[dict]:
    """在底本里按关键词翻（只搜内容，不看角色），仍是时间升序。"""
    q = (q or "").strip()
    if not q:
        return []
    # K630：负数会触发 SQLite LIMIT -1（整表），与其它读取接口统一夹到 1..400。
    limit = max(1, min(int(limit or 200), 400))
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    cur = conn.execute(
        "SELECT id, seq, role, content, content_type, input_mode, time, source, audio, audio_ms, speaker, attachments FROM messages "
        "WHERE session_id=? AND status='normal' AND content LIKE ? ESCAPE '\\' ORDER BY seq ASC LIMIT ?",
        (session_id, "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", limit),
    )
    return _with_attachments([dict(r) for r in cur.fetchall()])


def attach_audio(session_id: str, seq: int, name: str, ms: int = 0) -> bool:
    """把一段语音挂到某条消息上（生成回复的语音、或补做一条历史语音）。"""
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    with db._lock:
        cur = conn.execute(
            "UPDATE messages SET audio=?, audio_ms=? WHERE session_id=? AND seq=?",
            (name or "", int(ms or 0), session_id, int(seq)),
        )
        conn.commit()
    return cur.rowcount > 0


def mark_voice(session_id: str, seq: int, name: str, ms: int = 0) -> bool:
    """把这条消息标成"语音消息"并挂上音频（它自己回的语音，前端按语音气泡画）。"""
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    with db._lock:
        cur = conn.execute(
            "UPDATE messages SET content_type='voice', audio=?, audio_ms=? "
            "WHERE session_id=? AND seq=?",
            (name or "", int(ms or 0), session_id, int(seq)),
        )
        conn.commit()
    return cur.rowcount > 0


def get_message(session_id: str, seq: int) -> dict | None:
    conn = db.get_conn()
    _ensure_audio_cols(conn)
    row = conn.execute(
        "SELECT id, seq, role, content, content_type, time, source, audio, audio_ms, speaker FROM messages "
        "WHERE session_id=? AND seq=?",
        (session_id, int(seq)),
    ).fetchone()
    return dict(row) if row else None
