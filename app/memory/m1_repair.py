# -*- coding: utf-8 -*-
"""D1 / E1 关系修复闭环（M2-Prep，影子审计 + 提示约束，不碰主动、不写惩罚）。

- `classify()`：确定性识别这一句是不是纠正/叫停，0 LLM；危机语句不拦（交给安全层）。
- `log_trigger()`：只记 kind/status 标签，不落原始敏感文本（审计最小化）。
- `prompt_block()`：只在当轮系统提示里追加一段“先具体修复、再回到当下”的约束；
  不生成回复、不额外调用模型，也不主动发消息。
- `mark_resolved()`：回复经 M1 guard 后回填状态，方便验收“触发→注入→回复”闭环。
"""
from __future__ import annotations

import re
import time
import uuid

from .. import db

_CRISIS_RE = re.compile(r"不想活|活不下去|自杀|轻生|结束(?:自己|生命)|伤害自己|割腕|跳楼|想死|活着没意思")
_CORRECTION_RE = re.compile(
    r"(?:你|刚才|刚刚)?(?:记错|记岔|搞错|弄错|理解错|听错|说错)了?"
    r"|不是(?:这样|这个意思|我说的那样)"
    r"|我不是(?:这个意思|那样说|这么说的)"
    r"|不对[，,：:\s]*(?:我|这|应该|你)"
    r"|你(?:刚才|刚刚)?说错了"
)
_BOUNDARY_RE = re.compile(
    r"别说了|别问了?|别追问?|别追了|别催了?|别烦我|别再提|别提(?:了|这个)?"
    r"|不想聊(?:这个|了)?|让我自己待|想安静|安静(?:一)?会|先停(?:一下)?|停(?:一下|吧)|到此为止"
)


def classify(text: str, ingest_result: dict | None = None) -> str:
    """返回 'correction' | 'boundary' | ''。危机语句不判修复，交给安全层。"""
    t = str(text or "").strip()
    if not t or _CRISIS_RE.search(t):
        return ""
    if re.search(r"别说了|让我自己待|想安静|安静一会儿|不想聊", t):
        return "boundary"
    if ingest_result and ingest_result.get("corrected"):
        return "correction"
    if _CORRECTION_RE.search(t):
        return "correction"
    if _BOUNDARY_RE.search(t) or (ingest_result and "*" in (ingest_result.get("locks") or [])):
        return "boundary"
    return ""


def log_trigger(conn, session_id: str, message_id: str, text: str,
                ingest_result: dict | None = None, now_ms: int | None = None) -> dict | None:
    """记录一次触发（幂等：同一 message_id 不重复记）。只写标签，不写原文。"""
    kind = classify(text, ingest_result)
    if not kind:
        return None
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if message_id:
        old = conn.execute(
            "SELECT id, kind, status, created_at FROM repair_log WHERE message_id=? LIMIT 1",
            (message_id,),
        ).fetchone()
        if old:
            return dict(old)
    rid = "repair_" + uuid.uuid4().hex[:14]
    with db._lock:
        conn.execute(
            "INSERT INTO repair_log(id, session_id, message_id, kind, topic_key, status, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (rid, session_id, message_id or "", kind, "", "pending", now),
        )
        conn.commit()
    return {"id": rid, "kind": kind, "status": "pending", "created_at": now}


def _latest_pending(conn, session_id: str, now_ms: int, window_ms: int = 120_000) -> str:
    try:
        row = conn.execute(
            "SELECT kind, created_at FROM repair_log WHERE session_id=? AND status='pending' "
            "ORDER BY created_at DESC LIMIT 1", (session_id,),
        ).fetchone()
        if row and now_ms - int(row["created_at"] or 0) <= window_ms:
            return str(row["kind"] or "")
    except Exception:
        pass
    return ""


def prompt_block(conn, session_id: str, text: str, now_ms: int | None = None) -> str:
    """当轮修复约束。优先看本轮文本 + ingest 日志；没有就完全安静，不改变旧逻辑。"""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    kind = classify(text) or _latest_pending(conn, session_id, now)
    if kind == "correction":
        return (
            "\n\n【这一轮先把刚才那一下修好】用户指出你记错了/说错了。"
            "先具体承认并落到改过来的新信息上（例如“刚才是我记岔了，是X，不是Y”），"
            "只说这一下；不要泛泛道歉，不要解释系统/模型，不要再重复旧值；"
            "不卖惨、不索取原谅、不写长篇。修完这一句就自然回到当下。"
        )
    if kind == "boundary":
        return (
            "\n\n【这一轮先尊重边界】用户刚叫停或划了边界。"
            "只简短答应并停下来（例如“好，不提了。”“好，不追问了。”），"
            "不追问原因、不解释、不卖惨、不说“我很难过/你是不是不要我了”，不索取原谅；"
            "这一轮不主动扩展话题，等用户愿意再说。"
        )
    return ""


def mark_resolved(conn, session_id: str, *, blocked: bool = False,
                  now_ms: int | None = None) -> int:
    """回复已生成（且过了 M1 guard）后回填最近一条 pending；返回更新行数。"""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    status = "blocked" if blocked else "replied"
    try:
        row = conn.execute(
            "SELECT id FROM repair_log WHERE session_id=? AND status='pending' "
            "ORDER BY created_at DESC LIMIT 1", (session_id,),
        ).fetchone()
        if not row:
            return 0
        with db._lock:
            conn.execute(
                "UPDATE repair_log SET status=?, resolved_at=? WHERE id=?",
                (status, now, row["id"]),
            )
            conn.commit()
        return 1
    except Exception:
        return 0