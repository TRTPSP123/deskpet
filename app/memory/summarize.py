"""摘要生成：每 N 条消息 LLM 总结，保留 source_ids 指向原文。

对应文档 7.5。高重要度记忆（pinned episode）不参与压缩。
"""
from __future__ import annotations

import json
import re
import time
import uuid

from .. import db
from . import privacy

SUMMARY_EVERY = 5  # 每 5 条消息触发一次摘要


def _split_source_ids(raw: str) -> set[str]:
    s = (raw or "").strip()
    if not s:
        return set()
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return {str(x).strip() for x in arr if str(x).strip()}
        except Exception:  # noqa: BLE001
            pass
    return {x.strip().strip("\"'") for x in re.split(r"[,;\s]+", s) if x.strip()}


def _now_ms() -> int:
    return int(time.time() * 1000)


def maybe_summarize(session_id: str) -> dict | None:
    """若上次摘要后有 >=SUMMARY_EVERY 条新消息，则生成摘要并落库；否则返回 None。"""
    conn = db.get_conn()
    last = conn.execute(
        "SELECT MAX(to_seq) m FROM summaries WHERE session_id=? AND status='active'",
        (session_id,),
    ).fetchone()
    last_seq = last["m"] or 0
    rows = conn.execute(
        "SELECT id, seq, role, content FROM messages "
        "WHERE session_id=? AND seq>? AND status='normal' ORDER BY seq ASC",
        (session_id, last_seq),
    ).fetchall()

    # 排除 pinned episode 覆盖的原文（高重要度不压缩）
    pinned_ids: set[str] = set()
    for r in conn.execute(
        "SELECT source_ids FROM episodes WHERE session_id=? AND salience>=1.0", (session_id,)
    ).fetchall():
        pinned_ids |= _split_source_ids(r["source_ids"])
    rows = [r for r in rows if r["id"] not in pinned_ids]
    if len(rows) < SUMMARY_EVERY:
        return None

    from ..llm import client

    lines = []
    source_ids = []
    for r in rows:
        lines.append(f"{r['role']}: {privacy.redact(r['content'] or '')}")
        source_ids.append(r["id"])
    transcript = "\n".join(lines)
    prompt = [
        {
            "role": "system",
            "content": "你是记忆摘要器。把对话浓缩成要点，只保留关键事实、明确约定、未完成事项、重要情绪。不编造、不扩写。",
        },
        {
            "role": "user",
            "content": transcript + "\n\n请用中文输出 3~8 条简洁要点。",
        },
    ]
    summary = privacy.redact(client.chat(prompt) or "")

    from_seq = rows[0]["seq"]
    to_seq = rows[-1]["seq"]
    with db._lock:
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex,
                session_id,
                from_seq,
                to_seq,
                summary,
                ",".join(source_ids),
                _now_ms(),
            ),
        )
        conn.commit()
    return {"from_seq": from_seq, "to_seq": to_seq, "summary": summary}
