# -*- coding: utf-8 -*-
"""想不通就先挂着：pending_thoughts + 夜间重试。

对应 `整合版\\17` §七「想几天」：深想没结论时不硬编，挂一条 pending，
夜里重试（最多 3 次、跨 3 天）；有结论就落成 thoughts(tier=deep)，没结论就标 stuck 并写明卡在哪。

设计红线：**只写派生层，不碰底本；不因为"想不出来"编一个结论。**
"""
from __future__ import annotations

import json
import threading
import time
import uuid

from .. import db

MAX_TRIES = 3
RETRY_GAP_MS = 24 * 3600 * 1000
_RETRY_LOCK = threading.RLock()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _ensure() -> None:
    c = db.get_conn()
    c.execute("""CREATE TABLE IF NOT EXISTS pending_thoughts (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        day TEXT NOT NULL,
        subject_type TEXT DEFAULT '',
        subject_ref TEXT DEFAULT '',
        parts TEXT DEFAULT '',
        tries INTEGER DEFAULT 0,
        due_at INTEGER,
        status TEXT DEFAULT 'pending',
        created_at INTEGER NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pending_due ON pending_thoughts(status, due_at)")
    c.commit()


def add(session_id: str, day: str, subject_type: str = "", subject_ref: str = "",
        parts: list | None = None, due_at: int | None = None) -> str:
    _ensure()
    pid = uuid.uuid4().hex
    conn = db.get_conn()
    with db._lock:
        conn.execute(
            "INSERT INTO pending_thoughts(id, session_id, day, subject_type, subject_ref, parts, "
            "tries, due_at, status, created_at) VALUES(?,?,?,?,?,?,0,?, 'pending', ?)",
            (pid, session_id, day, subject_type, subject_ref,
             json.dumps(parts or [], ensure_ascii=False),
             due_at or _now_ms() + RETRY_GAP_MS, _now_ms()),
        )
        conn.commit()
    return pid


def due(now: int | None = None, limit: int = 5) -> list[dict]:
    _ensure()
    now = now or _now_ms()
    rows = db.get_conn().execute(
        "SELECT * FROM pending_thoughts WHERE status='pending' AND (due_at IS NULL OR due_at<=?) "
        "ORDER BY due_at ASC LIMIT ?", (now, limit)).fetchall()
    return [dict(r) for r in rows]


def retry(now: int | None = None, limit: int = 3, generator=None) -> dict:
    """夜里跑一次：对到期的那几条各试一次。

    `generator(session_id, day, parts)` 返回 dict（想出来了）或 None（还没想通）。
    串行化「选到期行 → 调 generator → 落状态」整段，避免并发 retry 重复想同一条。
    """
    with _RETRY_LOCK:
        return _retry_locked(now=now, limit=limit, generator=generator)


def _retry_locked(now: int | None = None, limit: int = 3, generator=None) -> dict:
    now = now or _now_ms()
    if generator is None:
        def generator(session_id, day, parts):  # noqa: ANN001
            try:
                from . import thoughts
                return thoughts.make_deep(session_id, day, force=True)
            except Exception:
                return None

    done, stuck, again = 0, 0, 0
    for row in due(now, limit):
        try:
            parts = json.loads(row.get("parts") or "[]")
        except Exception:
            parts = []
        tries = int(row.get("tries") or 0) + 1
        try:
            got = generator(row["session_id"], row["day"], parts)
        except Exception:
            got = None
        conn = db.get_conn()
        with db._lock:
            if got:
                conn.execute("UPDATE pending_thoughts SET status='done', tries=? WHERE id=?",
                             (tries, row["id"]))
                done += 1
            elif tries >= MAX_TRIES:
                conn.execute("UPDATE pending_thoughts SET status='stuck', tries=? WHERE id=?",
                             (tries, row["id"]))
                stuck += 1
            else:
                conn.execute("UPDATE pending_thoughts SET tries=?, due_at=? WHERE id=?",
                             (tries, now + RETRY_GAP_MS, row["id"]))
                again += 1
            conn.commit()
    return {"done": done, "stuck": stuck, "again": again}


def list_all(status: str = "pending", limit: int = 50) -> list[dict]:
    _ensure()
    rows = db.get_conn().execute(
        "SELECT * FROM pending_thoughts WHERE status=? ORDER BY created_at DESC LIMIT ?",
        (status, limit)).fetchall()
    return [dict(r) for r in rows]
