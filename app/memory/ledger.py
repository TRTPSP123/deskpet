"""记忆哈希链账本与血缘的底层工具（3.0）。"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def _sha(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def append_ledger(conn, event_type: str, target_type: str, target_id: str,
                  payload: Any = None, now: int | None = None) -> dict:
    """追加一条哈希链记录：hash = sha256(prev_hash | payload_hash | event | target | ts)。"""
    now = now if now is not None else _now_ms()
    payload_s = json.dumps(payload if payload is not None else {}, ensure_ascii=False, sort_keys=True)
    payload_hash = _sha(payload_s)
    prev = conn.execute("SELECT hash FROM memory_ledger ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = prev["hash"] if prev else ""
    raw = f"{prev_hash}|{payload_hash}|{event_type}|{target_type}|{target_id}|{now}"
    h = _sha(raw)
    cur = conn.execute(
        "INSERT INTO memory_ledger(event_type, target_type, target_id, payload_hash, prev_hash, hash, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (event_type, target_type, target_id, payload_hash, prev_hash, h, now),
    )
    return {"seq": cur.lastrowid, "event_type": event_type, "target_type": target_type,
            "target_id": target_id, "payload_hash": payload_hash, "prev_hash": prev_hash, "hash": h}


def verify_ledger(conn) -> dict:
    """校验哈希链连续性；返回 {ok, count, broken_seq}。"""
    rows = conn.execute("SELECT * FROM memory_ledger ORDER BY seq ASC").fetchall()
    prev = ""
    for r in rows:
        raw = f"{prev}|{r['payload_hash']}|{r['event_type']}|{r['target_type']}|{r['target_id']}|{r['created_at']}"
        if _sha(raw) != r["hash"] or r["prev_hash"] != prev:
            return {"ok": False, "count": len(rows), "broken_seq": r["seq"]}
        prev = r["hash"]
    return {"ok": True, "count": len(rows), "broken_seq": None}


def add_lineage(conn, parent_type: str, parent_id: str, child_type: str, child_id: str,
                transform: str = "derive", now: int | None = None) -> str:
    lid = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO memory_lineage(id, parent_type, parent_id, child_type, child_id, transform, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (lid, parent_type, parent_id, child_type, child_id, transform,
         now if now is not None else _now_ms()),
    )
    return lid


def descendants(conn, parent_type: str, parent_id: str) -> list[dict]:
    """BFS 沿血缘找所有派生节点（含父子两个方向之外的子方向）；防环。"""
    seen: set[tuple[str, str]] = {(parent_type, parent_id)}
    out: list[dict] = []
    queue = [(parent_type, parent_id)]
    while queue:
        pt, pid = queue.pop(0)
        rows = conn.execute(
            "SELECT parent_type, parent_id, child_type, child_id, transform FROM memory_lineage "
            "WHERE parent_type=? AND parent_id=?",
            (pt, pid),
        ).fetchall()
        for r in rows:
            key = (r["child_type"], r["child_id"])
            if key in seen:
                continue
            seen.add(key)
            rec = dict(r)
            out.append(rec)
            queue.append(key)
    return out