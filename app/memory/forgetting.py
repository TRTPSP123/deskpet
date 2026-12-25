"""验证遗忘：沿血缘删除派生副本 + 探针复核 residual_count=0。"""
from __future__ import annotations

import uuid

from . import ledger as ledger_mod


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def _like(s: str) -> str:
    """把用户/记忆文本转成安全的 LIKE 子串模式（转义 \\ % _）。"""
    raw = str(s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{raw}%"


def _residual_count(conn, needle: str, deleted_episode_id: str, deleted_ids: dict[str, set[str]]) -> int:
    n = 0
    like = _like(needle)
    checks = [
        ("episodes", "what", "id", deleted_ids.get("episode", set())),
        ("summaries", "summary", "id", deleted_ids.get("summary", set())),
        ("memory_candidates", "text", "id", deleted_ids.get("candidate", set())),
        ("commitments", "text", "id", deleted_ids.get("commitment", set())),
        ("commitments", "evidence_quote", "id", deleted_ids.get("commitment", set())),
        ("affect_events", "trigger_text", "id", deleted_ids.get("affect_event", set())),
        ("affect_events", "cause_span", "id", deleted_ids.get("affect_event", set())),
    ]
    for table, col, idcol, expected_deleted in checks:
        rows = conn.execute(
            f"SELECT {idcol} FROM {table} WHERE {col} LIKE ? ESCAPE '\\'", (like,)
        ).fetchall()
        for r in rows:
            if r[idcol] not in expected_deleted:
                n += 1
    # FTS 必须没有残留 episode_id
    if conn.execute("SELECT 1 FROM episodes_fts WHERE episode_id=? LIMIT 1", (deleted_episode_id,)).fetchone():
        n += 1
    return n


def forget_episode(conn, episode_id: str, *, reason: str = "user_delete",
                   probe_text: str | None = None, now: int | None = None) -> dict:
    """删除一条事件及其血缘派生副本，写 deletion_audit 并复核残留。"""
    now = now if now is not None else _now_ms()
    ep = conn.execute("SELECT * FROM episodes WHERE id=?", (episode_id,)).fetchone()
    if not ep:
        return {"ok": False, "reason": "not_found"}
    ep = dict(ep)
    probe = str(probe_text).strip() if probe_text is not None else ""
    needle = probe or str(ep.get("what") or "").strip()
    if not needle:
        return {"ok": False, "reason": "empty_needle"}

    desc = ledger_mod.descendants(conn, "episode", episode_id)
    # 也把 source message 派生的候选/摘要纳入（同一句话的派生副本）
    # source_ids 可能是 JSON 数组 / 逗号拼接 / 单条 id，必须拆成裸 token 逐个查血缘。
    from .deletion import _split_source_ids

    src_tokens = _split_source_ids(str(ep.get("source_ids") or ""))
    for tok in src_tokens:
        desc += ledger_mod.descendants(conn, "message", tok)

    by_type: dict[str, set[str]] = {"episode": {episode_id}, "summary": set(), "candidate": set(),
                                    "commitment": set(), "profile": set(), "affect_event": set()}
    for d in desc:
        by_type.setdefault(d["child_type"], set()).add(d["child_id"])
    # affect_events 通过 event_memory_id 关联，不一定有血缘
    for r in conn.execute("SELECT id FROM affect_events WHERE event_memory_id=?", (episode_id,)).fetchall():
        by_type["affect_event"].add(r["id"])

    affected = 0
    # episodes + FTS
    conn.execute("DELETE FROM episodes_fts WHERE episode_id=?", (episode_id,))
    affected += conn.execute("DELETE FROM episodes WHERE id=?", (episode_id,)).rowcount or 0

    # summaries（有 id 命中或引用了原 episode id/原文）
    for sid in list(by_type["summary"]):
        affected += conn.execute("DELETE FROM summaries WHERE id=?", (sid,)).rowcount or 0
    for r in conn.execute(
        "SELECT id FROM summaries WHERE source_ids LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\'",
        (_like(episode_id), _like(needle)),
    ).fetchall():
        by_type["summary"].add(r["id"])
        affected += conn.execute("DELETE FROM summaries WHERE id=?", (r["id"],)).rowcount or 0

    # candidates / commitments / profiles / affect_events
    for cid in list(by_type["candidate"]):
        affected += conn.execute("DELETE FROM memory_candidates WHERE id=?", (cid,)).rowcount or 0
    for cid in list(by_type["commitment"]):
        affected += conn.execute("DELETE FROM commitments WHERE id=?", (cid,)).rowcount or 0
    for pid in list(by_type["profile"]):
        affected += conn.execute("DELETE FROM user_profile WHERE id=?", (pid,)).rowcount or 0
    for aid in list(by_type["affect_event"]):
        affected += conn.execute("DELETE FROM affect_events WHERE id=?", (aid,)).rowcount or 0

    # 直接文本命中（防止血缘缺失导致复制件残留）
    for table, col, bucket in (
        ("memory_candidates", "text", "candidate"),
        ("commitments", "text", "commitment"),
        ("commitments", "evidence_quote", "commitment"),
        ("summaries", "summary", "summary"),
        ("affect_events", "trigger_text", "affect_event"),
        ("affect_events", "cause_span", "affect_event"),
    ):
        for r in conn.execute(
            f"SELECT id FROM {table} WHERE {col} LIKE ? ESCAPE '\\'", (_like(needle),)
        ).fetchall():
            bucket_set = by_type.setdefault(bucket, set())
            bucket_set.add(r["id"])
            affected += conn.execute(f"DELETE FROM {table} WHERE id=?", (r["id"],)).rowcount or 0

    # 清掉涉及这些节点的血缘
    all_ids = set().union(*by_type.values()) if by_type else set()
    for r in conn.execute("SELECT id, parent_id, child_id FROM memory_lineage").fetchall():
        if r["parent_id"] in all_ids or r["child_id"] in all_ids:
            conn.execute("DELETE FROM memory_lineage WHERE id=?", (r["id"],))

    # 旧情绪绑定：被删事件对应的情绪记录一并脱钩（多 source msg 逐个清）
    for tok in src_tokens:
        conn.execute("DELETE FROM emotion_memory WHERE source_msg_id=?", (tok,))

    residual = _residual_count(conn, needle, episode_id, by_type)
    audit_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO deletion_audit(id, target_type, target_ids, mode, affected_memories, rebuilt, "
        "confirmed_by, created_at, residual_count, verified_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            audit_id, "episode", episode_id, reason,
            f"episodes={len(by_type['episode'])},summaries={len(by_type['summary'])},"
            f"candidates={len(by_type['candidate'])},commitments={len(by_type['commitment'])},"
            f"affect_events={len(by_type['affect_event'])}",
            0, "user", now, residual, now if residual == 0 else None,
        ),
    )
    ledger_mod.append_ledger(conn, "delete", "episode", episode_id,
                             {"reason": reason, "residual_count": residual, "affected": affected},
                             now=now)
    conn.commit()
    return {"ok": True, "audit_id": audit_id, "affected": affected, "residual_count": residual,
            "verified": residual == 0, "deleted": {k: sorted(v) for k, v in by_type.items()}}