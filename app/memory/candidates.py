"""候选记忆（低置信 / 模型推断 / 外部隔离 / 未决冲突）的读写。"""
from __future__ import annotations

import json
import uuid

from . import ledger as ledger_mod


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def add_candidate(conn, *, kind: str, text: str, session_id: str = "", source_msg_id: str = "",
                  evidence_quote: str = "", confidence: float = 0.5, importance: int = 3,
                  sensitivity: str = "normal", source_kind: str = "model_inferred",
                  principal: str = "owner", is_inference: bool = True,
                  trust_level: str | None = None, lineage: list | None = None,
                  payload: dict | None = None, status: str = "pending") -> dict:
    text = str(text or "").strip()
    if not text:
        return {"id": "", "created": False, "reason": "empty"}
    if trust_level is None:
        trust_level = "external" if principal in ("external", "peer", "third_party") else (
            "assistant" if is_inference else "user"
        )
    # 幂等：同一 text + 状态不重复写
    row = conn.execute(
        "SELECT id FROM memory_candidates WHERE text=? AND status=? LIMIT 1", (text, status)
    ).fetchone()
    if row:
        return {"id": row["id"], "created": False, "status": status}
    cid = uuid.uuid4().hex
    now = _now_ms()
    conn.execute(
        "INSERT INTO memory_candidates(id, session_id, source_msg_id, kind, text, evidence_quote, "
        "confidence, importance, sensitivity, source_kind, principal, is_inference, trust_level, "
        "lineage_json, payload, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            cid, session_id, source_msg_id, kind, text, evidence_quote,
            float(confidence), int(importance), sensitivity, source_kind, principal,
            1 if is_inference else 0, trust_level,
            json.dumps(lineage or [], ensure_ascii=False),
            json.dumps(payload or {}, ensure_ascii=False), status, now,
        ),
    )
    ledger_mod.append_ledger(conn, "write", "candidate", cid,
                             {"kind": kind, "principal": principal, "status": status})
    return {"id": cid, "created": True, "status": status}


def list_candidates(conn, *, status: str | None = None, kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM memory_candidates WHERE 1=1"
    args: list = []
    if status:
        sql += " AND status=?"
        args.append(status)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY created_at DESC"
    return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def resolve_conflict(conn, candidate_id: str, choose: str) -> dict:
    """显式解决画像冲突：choose='new' 新值生效；'old' 保留旧值。"""
    if choose not in ("new", "old"):
        return {"ok": False, "reason": "bad_choice"}
    row = conn.execute("SELECT * FROM memory_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not row:
        return {"ok": False, "reason": "not_found"}
    if (row["kind"] != "profile") or row["status"] != "pending":
        return {"ok": False, "reason": "not_pending_profile_conflict"}
    try:
        payload = json.loads(row["payload"] or "{}")
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    old_id = payload.get("conflict_with") or ""
    now = _now_ms()
    if choose == "new":
        fields = profile_fields_from_payload(payload)
        category = str(fields.get("category") or "").strip()
        facet = str(fields.get("facet") or "").strip()
        value = str(fields.get("value") or row["text"] or "").strip()
        if not (category and facet and value):
            return {"ok": False, "reason": "missing_fields"}
        if old_id:
            conn.execute(
                "UPDATE user_profile SET status='superseded', updated_at=? WHERE id=?",
                (now, old_id),
            )
        conn.execute(
            "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, "
            "source_text, source_seq, status, sensitivity, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, category, facet, value, 2,
                float(row["confidence"] or 0.8), row["evidence_quote"] or "", 0,
                "active", row["sensitivity"] or "normal", now, now,
            ),
        )
        status = "approved"
    else:
        status = "rejected"
    conn.execute(
        "UPDATE memory_candidates SET status=?, decided_at=? WHERE id=?",
        (status, now, candidate_id),
    )
    ledger_mod.append_ledger(conn, "update", "candidate", candidate_id,
                             {"resolution": status, "choose": choose})
    conn.commit()
    return {"ok": True, "status": status, "old_id": old_id}


def expire_stale_candidates(conn, now_ms: int | None = None, *, days: int = 30) -> dict:
    """自维护：长期未确认的待定候选自动过期，避免等待室越堆越多（PreCoMem 式 PROFILE 等待室）。"""
    now = int(now_ms or _now_ms())
    cutoff = now - int(days) * 86400 * 1000
    rows = conn.execute(
        "SELECT id FROM memory_candidates WHERE status='pending' AND created_at < ?", (cutoff,)
    ).fetchall()
    ids = [r["id"] for r in rows]
    if ids:
        conn.executemany(
            "UPDATE memory_candidates SET status='expired', decided_at=? WHERE id=?",
            [(now, i) for i in ids],
        )
        for cid in ids:
            ledger_mod.append_ledger(conn, "update", "candidate", cid, {"resolution": "expired"})
        conn.commit()
    return {"expired": len(ids), "days": int(days)}


def _parse_json_obj(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def profile_fields_from_payload(payload) -> dict:
    """兼容新旧候选 payload，提取 category/facet/value。

    旧版标注器把模型给出的 facet 藏在 payload.raw / payload.raw.payload 里，
    确认时只看顶层字段会误判成“没 facet”，导致点确认永远失败。
    """
    layers: list[dict] = []
    queue = [payload]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, str):
            cur = _parse_json_obj(cur)
        if not isinstance(cur, dict) or any(cur is x for x in layers):
            continue
        layers.append(cur)
        for key in ("raw", "payload"):
            nxt = cur.get(key)
            if isinstance(nxt, (dict, str)):
                queue.append(nxt)
    out: dict[str, str] = {}
    for key in ("category", "facet", "value"):
        for layer in layers:
            v = layer.get(key)
            if isinstance(v, str) and v.strip():
                out[key] = v.strip()
                break
    return out


def _materialize_candidate(conn, row, payload: dict, now: int) -> dict:
    """用户点确认后把候选真正写进记忆/承诺，而不只是把候选状态改成 approved。"""
    kind = str(row["kind"] or "").strip()
    if kind in ("profile", "preference"):
        fields = profile_fields_from_payload(payload)
        category = str(fields.get("category") or "").strip()
        facet = str(fields.get("facet") or "").strip()
        value = str(fields.get("value") or row["text"] or "").strip()
        if not facet:
            return {"ok": False, "reason": "profile_needs_facet"}
        if not category:
            category = "preference" if kind == "preference" else "general"
        if not value:
            return {"ok": False, "reason": "empty_value"}
        old_id = str(payload.get("conflict_with") or "")
        if old_id:
            conn.execute(
                "UPDATE user_profile SET status='superseded', updated_at=? WHERE id=?",
                (now, old_id),
            )
        conn.execute(
            "UPDATE user_profile SET status='superseded', updated_at=? "
            "WHERE status='active' AND category=? AND facet=? AND value<>?",
            (now, category, facet, value),
        )
        pid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, "
            "source_text, source_seq, status, sensitivity, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid, category, facet, value, 2,
                max(0.8, float(row["confidence"] or 0.8)), row["evidence_quote"] or "",
                0, "active", row["sensitivity"] or "normal", now, now,
            ),
        )
        return {"ok": True, "materialized_kind": "profile", "materialized_id": pid}

    from . import annotator as _ann
    from . import commitments as _commit

    text = str(row["text"] or "").strip()
    if not text:
        return {"ok": False, "reason": "empty_value"}
    state = "boundary" if kind == "boundary" else ("promise" if kind == "commitment" else "normal")
    existing = conn.execute(
        "SELECT id FROM episodes WHERE what=? AND status='active' LIMIT 1", (text,)
    ).fetchone()
    if existing:
        eid = existing["id"]
    else:
        item = {
            "text": text,
            "principal": str(row["principal"] or "owner"),
            "importance": int(row["importance"] or 3),
            "confidence": max(0.8, float(row["confidence"] or 0.8)),
            "source_kind": "user_confirmed",
        }
        eid = _ann._insert_episode(
            conn, session_id=str(row["session_id"] or ""),
            message_id=str(row["source_msg_id"] or ""), item=item,
            state=state, affect=None,
        )
    result = {"ok": True, "materialized_kind": "episode", "materialized_id": eid}
    if kind == "commitment":
        raw = _parse_json_obj(payload.get("raw"))
        due_at = raw.get("due_at") if raw.get("due_at") is not None else payload.get("due_at")
        r = _commit.create_commitment(
            conn, session_id=str(row["session_id"] or ""),
            source_msg_id=str(row["source_msg_id"] or ""), text=text,
            evidence_quote=str(row["evidence_quote"] or ""), due_at=due_at,
            kind="promise", source_kind="user_stated", created_by="user",
        )
        if r.get("ok"):
            result["commitment_id"] = r.get("id")
    return result


def resolve_candidate(conn, candidate_id: str, action: str, *,
                      facet: str = "", category: str = "", value: str = "") -> dict:
    """用户确认/否认待定候选：确认时真正落到画像/情节/承诺；缺 facet 需用户补填。"""
    row = conn.execute("SELECT * FROM memory_candidates WHERE id=?", (candidate_id,)).fetchone()
    if not row:
        return {"ok": False, "reason": "not_found"}
    if (row["status"] or "") != "pending":
        return {"ok": False, "reason": "not_pending"}
    act = str(action or "").strip().lower()
    now = _now_ms()
    extra: dict = {}
    if act in ("approve", "approved", "confirm", "yes"):
        payload = _parse_json_obj(row["payload"])
        fields = profile_fields_from_payload(payload)
        for key, val in (("category", category), ("facet", facet), ("value", value)):
            if str(val or "").strip():
                fields[key] = str(val).strip()
        payload_for_approve = dict(payload)
        payload_for_approve.update(fields)
        mat = _materialize_candidate(conn, row, payload_for_approve, now)
        if not mat.get("ok"):
            return mat
        status = "approved"
        extra = {k: v for k, v in mat.items() if k != "ok"}
    elif act in ("reject", "rejected", "deny", "no"):
        status = "rejected"
    else:
        return {"ok": False, "reason": "bad_action"}
    conn.execute(
        "UPDATE memory_candidates SET status=?, decided_at=? WHERE id=?",
        (status, now, candidate_id),
    )
    ledger_mod.append_ledger(conn, "update", "candidate", candidate_id,
                             {"resolution": status, "by": "user", **extra})
    conn.commit()
    return {"ok": True, "id": candidate_id, "status": status, **extra}
