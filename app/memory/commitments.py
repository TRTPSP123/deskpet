"""承诺 / 未闭环：显式建、显式结、只提醒一次；空口承诺不得说“我会提醒你”。"""
from __future__ import annotations

import math
import re
import uuid

from . import ledger as ledger_mod

# 显式承诺/约定线索（用户请对方提醒、答应、说好、约好等），和"具体要做的事"合起来才算
_COMMIT_CUE = re.compile(r"提醒我|叫我|记得|别忘了|别忘|答应|说好|保证|约好|到时候")
_PLAN_TIME = (
    r"(?:明天|后天|大后天|下周|这周|本周|周末|月底|年底|月初|周[一二三四五六日天]|"
    r"今晚|明早|\d{1,2}\s*[点号])"
)
_PLAN_ACTION = re.compile(
    r"(?:我|我们|咱们)[^，。？！]{0,8}" + _PLAN_TIME
    + r"[^，。？！]{0,10}(?:要|得|去|来|给|交|做|完成|发|买|复查|面试)"
)


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def is_explicit_commitment(text: str, evidence_quote: str = "", user_text: str = "") -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    eq = str(evidence_quote or "").strip()
    ut = str(user_text or "")
    if eq and ut and eq not in ut:
        return False
    for s in (t, eq):
        if s and (_COMMIT_CUE.search(s) or _PLAN_ACTION.search(s)):
            return True
    return False


def create_commitment(conn, *, session_id: str, source_msg_id: str, text: str,
                      evidence_quote: str = "", due_at: int | None = None,
                      kind: str = "promise", source_kind: str = "user_stated",
                      created_by: str = "user") -> dict:
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "reason": "empty"}
    if source_kind != "user_stated" or created_by != "user":
        return {"ok": False, "reason": "not_user_stated"}
    if due_at is not None:
        if isinstance(due_at, bool) or not isinstance(due_at, (int, float)):
            return {"ok": False, "reason": "bad_due"}
        try:
            due_f = float(due_at)
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "reason": "bad_due"}
        if not math.isfinite(due_f) or due_f < 0:
            return {"ok": False, "reason": "bad_due"}
        due_at = int(due_f)
    row = conn.execute(
        "SELECT id FROM commitments WHERE session_id=? AND text=? AND status='open' LIMIT 1",
        (session_id, text),
    ).fetchone()
    if row:
        return {"ok": True, "id": row["id"], "created": False}
    cid = uuid.uuid4().hex
    now = _now_ms()
    conn.execute(
        "INSERT INTO commitments(id, session_id, source_msg_id, text, kind, who_from, who_to, "
        "due_at, status, evidence_quote, source_kind, created_by, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            cid, session_id, source_msg_id, text, kind, "user", "pet", due_at, "open",
            evidence_quote, source_kind, created_by, now, now,
        ),
    )
    ledger_mod.append_ledger(conn, "write", "commitment", cid,
                             {"text": text, "due_at": due_at, "kind": kind})
    return {"ok": True, "id": cid, "created": True}


def can_reply_reminder(conn, session_id: str, *, scheduler_ok: bool) -> bool:
    """只有真实写入承诺表 + 调度器可用，才允许回复“我会提醒你”。"""
    if not scheduler_ok:
        return False
    row = conn.execute(
        "SELECT 1 FROM commitments WHERE session_id=? AND status='open' "
        "AND created_by='user' AND due_at IS NOT NULL LIMIT 1",
        (session_id,),
    ).fetchone()
    return bool(row)


def claim_due_reminders(conn, now: int | None = None) -> list[dict]:
    """到期的 open 承诺只提醒一次（写 reminded_at）。"""
    now = now if now is not None else _now_ms()
    rows = conn.execute(
        "SELECT * FROM commitments WHERE status='open' AND due_at IS NOT NULL "
        "AND due_at<=? AND reminded_at IS NULL ORDER BY due_at ASC",
        (now,),
    ).fetchall()
    out = [dict(r) for r in rows]
    for r in out:
        conn.execute("UPDATE commitments SET reminded_at=?, updated_at=? WHERE id=?",
                     (now, now, r["id"]))
        r["reminded_at"] = now
        r["updated_at"] = now
        ledger_mod.append_ledger(conn, "update", "commitment", r["id"],
                                 {"reminded_at": now, "action": "remind_once"})
    return out


def resolve_commitment(conn, commitment_id: str, *, status: str = "kept",
                       evidence: str = "") -> dict:
    if status not in ("kept", "missed", "cancelled", "archived"):
        return {"ok": False, "reason": "bad_status"}
    row = conn.execute("SELECT * FROM commitments WHERE id=?", (commitment_id,)).fetchone()
    if not row:
        return {"ok": False, "reason": "not_found"}
    if row["status"] != "open":
        return {"ok": False, "reason": "not_open"}
    now = _now_ms()
    conn.execute(
        "UPDATE commitments SET status=?, resolution_evidence=?, resolved_at=?, updated_at=? WHERE id=?",
        (status, evidence, now, now, commitment_id),
    )
    ledger_mod.append_ledger(conn, "update", "commitment", commitment_id,
                             {"status": status, "resolution_evidence": evidence})
    return {"ok": True, "status": status}