# -*- coding: utf-8 -*-
"""K674 记忆出处：把“这一轮为什么提起这件事”钉到具体那条回复上。

来源：policy.build_injection() 的 injected 明细（id/type/text/scores）+ audit_id。
- 回复生成后保存到 memory_provenance 表，前端“为什么提这个”按钮按 message_id 查；
- 区分“你告诉我的 / 我猜的 / 聊过的一件事 / 我记下的你的情况”，不混为一谈；
- 每条带时间与许可（可自然使用/需谨慎/已锁定不改），并告诉用户能去哪改/删；
- 查不到/已删就返回空，不糊弄。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
_DDL = """
CREATE TABLE IF NOT EXISTS memory_provenance(
  message_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL DEFAULT '',
  audit_id TEXT NOT NULL DEFAULT '',
  items_json TEXT NOT NULL DEFAULT '[]',
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_memprov_session ON memory_provenance(session_id, created_at);
"""
_MAX_TS_MS = 253402300799999


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is None or isinstance(now_ms, bool):
        return int(time.time() * 1000)
    try:
        v = int(now_ms)
        if v < 0 or v > _MAX_TS_MS:
            raise ValueError("timestamp out of range")
        return v
    except (TypeError, ValueError, OverflowError):
        return int(time.time() * 1000)


def _safe_ts(value, fallback: int) -> int:
    """K677：库存字段可能坏成字符串/布尔，安全转毫秒时间戳，非法回退 fallback。"""
    if value is None or value == "" or isinstance(value, bool):
        return int(fallback or 0)
    try:
        v = int(value)
        if v <= 0 or v > _MAX_TS_MS:
            return int(fallback or 0)
        return v
    except (TypeError, ValueError, OverflowError):
        return int(fallback or 0)


def _conn(conn=None):
    c = conn if conn is not None else db.get_conn()
    # K677：不用 id(c) 记忆建表状态（连接关闭后 id 会被复用，曾跳过建表）
    try:
        exists = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_provenance'"
        ).fetchone()
    except Exception:
        exists = None
    if not exists:
        with db._lock:
            c.executescript(_DDL)
            c.commit()
    return c


def _fmt_time(ms) -> str:
    try:
        v = int(ms or 0)
        if v <= 0:
            return ""
        return datetime.fromtimestamp(v / 1000.0, _TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _claim_info(conn, cid: str) -> dict:
    try:
        from . import m1_claims
        c = m1_claims.get_claim(conn, str(cid))
    except Exception:
        c = None
    return c or {}


def _episode_info(conn, eid: str) -> dict:
    try:
        row = conn.execute(
            "SELECT what, when_time, created_at, tag, source_ids FROM episodes WHERE id=?",
            (str(eid),),
        ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


def _schema_info(conn, sid: str) -> dict:
    try:
        row = conn.execute(
            "SELECT statement, confidence, source_kind, updated_at, evidence_ids_json, status "
            "FROM memory_schemas WHERE id=?", (str(sid),),
        ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


def _intent_info(conn, iid: str) -> dict:
    try:
        row = conn.execute(
            "SELECT statement, confidence, source_kind, updated_at, due_at, expires_at, "
            "evidence_ids_json, status FROM memory_intents WHERE id=?", (str(iid),),
        ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


def _profile_info(conn, pid: str) -> dict:
    try:
        row = conn.execute(
            "SELECT value, category, facet, source_text, confidence, updated_at "
            "FROM user_profile WHERE id=?", (str(pid),),
        ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


def _redact_clip(value, limit: int = 80) -> str:
    """原话只露一小段，先脱敏再截断；任何异常都返回空串。"""
    try:
        from . import privacy
        return privacy.redact_clip(str(value or ""), int(limit))
    except Exception:
        try:
            return str(value or "")[:int(limit)]
        except Exception:
            return ""


def _message_text(conn, mid: str, limit: int = 80) -> str:
    """按 evidence_msg_id 找用户当时那句原话（只用于“为什么提这个”）。"""
    if not mid:
        return ""
    try:
        row = conn.execute(
            "SELECT content FROM messages WHERE id=? LIMIT 1", (str(mid),)
        ).fetchone()
        if not row:
            return ""
        return _redact_clip(row["content"], limit)
    except Exception:
        return ""


def _parse_ids(raw) -> list[str]:
    """evidence_ids_json / source_ids 既可能是列表 JSON，也可能是单个 id 字符串。"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()][:8]
    s = str(raw).strip()
    if not s:
        return []
    try:
        v = json.loads(s)
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()][:8]
        if isinstance(v, str) and v.strip():
            return [v.strip()]
    except Exception:
        pass
    return [x.strip() for x in s.replace(";", ",").split(",") if x.strip()][:8]


def _evidence_quote(conn, raw, limit: int = 80) -> str:
    """从证据 id 里找一句原话：先按消息 id，再按往事/claim id；找不到返回空。"""
    for eid in _parse_ids(raw):
        t = _message_text(conn, eid, limit)
        if t:
            return t
        try:
            row = conn.execute("SELECT what FROM episodes WHERE id=? LIMIT 1", (eid,)).fetchone()
            if row and str(row["what"] or "").strip():
                return _redact_clip(row["what"], limit)
        except Exception:
            pass
        ci = _claim_info(conn, eid)
        if ci and str(ci.get("content") or "").strip():
            return _redact_clip(ci.get("content"), limit)
    return ""


def enrich(conn, session_id: str, injected: list[dict] | None,
           audit_id: str = "", default_ts: int | None = None) -> list[dict]:
    """把 policy 的 injected 明细补成前端能直接读的出处条目。"""
    out: list[dict] = []
    if not isinstance(injected, (list, tuple)):
        return out
    ts0 = _now_ms(default_ts)
    for raw in injected[:16]:
        if not isinstance(raw, dict):
            continue
        typ = str(raw.get("type") or raw.get("kind") or "memory").lower()
        rid = str(raw.get("id") or "")
        text = str(raw.get("text") or "").strip()
        source_kind = "memory"
        source_label = "记忆里的一条"
        ts = ts0
        permission = "可自然使用"
        editable = False
        editable_hint = "可在“它记得的你”里查看"
        extra: dict = {}
        if "claim" in typ:
            ci = _claim_info(conn, rid)
            if ci:
                if not text:
                    text = str(ci.get("content") or "").strip()
                src_type = str(ci.get("source_type") or "")
                if src_type == "user_stated":
                    source_kind, source_label = "user_stated", "你告诉我的"
                elif src_type == "user_corrected":
                    source_kind, source_label = "user_corrected", "你纠正过的"
                elif src_type == "system_rule":
                    source_kind, source_label = "system_rule", "约定规则"
                else:
                    source_kind, source_label = "model_inferred", "我猜的"
                ts = _safe_ts(ci.get("updated_at"), ts0)
                perm = str(ci.get("permission") or "")
                if src_type == "system_rule" or perm == "locked":
                    permission = "已锁定不改"
                elif perm == "ask":
                    permission = "需谨慎"
                else:
                    permission = "可自然使用"
                editable = True
                editable_hint = "可在“它记得的你”里改或删"
                src = _message_text(conn, str(ci.get("evidence_msg_id") or ""))
                extra = {"claim_id": rid, "status": ci.get("status", ""), "source_text": src}
            # 查不到库记录时保持普通记忆标签（不冒充“我猜的”，也不给编辑入口）
        elif typ in ("episode", "boundary", "event"):
            ei = _episode_info(conn, rid)
            source_kind = "episode"
            source_label = "聊过的一件事"
            raw_wt = ei.get("when_time")
            if raw_wt is not None and str(raw_wt).strip() != "":
                ts = _safe_ts(raw_wt, ts0)
            else:
                ts = _safe_ts(ei.get("created_at"), ts0)
            if not text and ei.get("what"):
                text = str(ei.get("what"))
            src = _evidence_quote(conn, ei.get("source_ids"))
            extra = {"tag": ei.get("tag", "")}
            if src:
                extra["source_text"] = src
        elif typ in ("profile", "user_profile"):
            pi = _profile_info(conn, rid)
            source_kind = "profile"
            source_label = "我记下的你的情况"
            ts = _safe_ts(pi.get("updated_at"), ts0)
            confidence = pi.get("confidence")
            low_conf = False
            if confidence is not None and not isinstance(confidence, bool):
                try:
                    low_conf = float(confidence) < 0.7
                except (TypeError, ValueError, OverflowError):
                    low_conf = False
            if low_conf:
                source_kind, source_label = "model_inferred", "我猜的"
            if not text and pi.get("value"):
                text = str(pi.get("value"))
            editable = True
            editable_hint = "可在“它记得的你”里核对或删"
            src = _redact_clip(pi.get("source_text"), 80)
            if src:
                extra = {"source_text": src}
        elif typ == "schema":
            si = _schema_info(conn, rid)
            source_kind, source_label = "schema", "我总结出的长期规律"
            ts = _safe_ts(si.get("updated_at"), ts0)
            if not text and si.get("statement"):
                text = str(si.get("statement"))
            editable_hint = "来自长期聊天归纳，可在“它记得的你”里查看"
            src = _evidence_quote(conn, si.get("evidence_ids_json"))
            if src:
                extra = {"source_text": src}
        elif typ == "intent":
            ii = _intent_info(conn, rid)
            source_kind, source_label = "intent", "我记下的近期打算"
            ts = _safe_ts(ii.get("updated_at"), ts0)
            if not text and ii.get("statement"):
                text = str(ii.get("statement"))
            editable_hint = "来自近期聊天，过期会自动撤下"
            src = _evidence_quote(conn, ii.get("evidence_ids_json"))
            if src:
                extra = {"source_text": src}
                if ii.get("due_at"):
                    extra["due_text"] = _fmt_time(ii.get("due_at"))
        elif typ in ("window", "summary", "daily_summary"):
            source_kind, source_label = "summary", "以前的聊天"
            editable_hint = "来自你的聊天记录"
        if not text:
            continue
        out.append({
            "id": rid, "type": typ, "text": text[:320],
            "source_kind": source_kind, "source_label": source_label,
            "time": int(ts or 0), "time_text": _fmt_time(ts),
            "permission": permission, "editable": editable,
            "editable_hint": editable_hint, "audit_id": str(audit_id or ""),
            **extra,
        })
    return out


def save(conn, message_id: str, session_id: str, items: list[dict],
         audit_id: str = "", now_ms: int | None = None) -> bool:
    if not str(message_id or "").strip() or not isinstance(items, (list, tuple)) or not items:
        return False
    try:
        c = _conn(conn)
        ts = _now_ms(now_ms)
        try:
            payload = json.dumps(items[:16], ensure_ascii=False, default=str)[:24000]
        except Exception:
            payload = "[]"
        with db._lock:
            c.execute(
                "INSERT OR REPLACE INTO memory_provenance(message_id, session_id, audit_id, items_json, created_at) "
                "VALUES(?,?,?,?,?)",
                (str(message_id), str(session_id or ""), str(audit_id or ""),
                 payload, ts),
            )
            c.commit()
        return True
    except Exception:
        return False


def _row(r) -> dict:
    try:
        items = json.loads(r["items_json"] or "[]")
    except Exception:
        items = []
    return {
        "message_id": r["message_id"], "session_id": r["session_id"],
        "audit_id": r["audit_id"], "items": items, "count": len(items),
        "created_at": int(r["created_at"] or 0),
    }


def get(conn, message_id: str) -> dict | None:
    if not message_id:
        return None
    try:
        c = _conn(conn)
        r = c.execute(
            "SELECT * FROM memory_provenance WHERE message_id=?", (str(message_id),)
        ).fetchone()
        return _row(r) if r else None
    except Exception:
        return None


def recent(conn, session_id: str = "", limit: int = 10) -> list[dict]:
    try:
        c = _conn(conn)
        k = 10 if limit is None or isinstance(limit, bool) else max(1, min(50, int(limit)))
        if session_id:
            rows = c.execute(
                "SELECT * FROM memory_provenance WHERE session_id=? ORDER BY created_at DESC LIMIT ?",
                (str(session_id), k),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM memory_provenance ORDER BY created_at DESC LIMIT ?", (k,)
            ).fetchall()
        return [_row(r) for r in rows]
    except Exception:
        return []