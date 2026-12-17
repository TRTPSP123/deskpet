"""记忆标注器输出校验 + 写入闸门（3.0）。

这里不调大模型：输入是标注器产出的 JSON，本地负责：
- evidence_quote / cause_span 必须能落回原话
- 来源信任（user_stated 需第一人称 + 无转述 + 非外部消息）
- 外部/对方/推断只能进隔离候选，不能写 owner 长期事实
- boundary 只认用户明说；承诺只认真实写入且能调度
- 写入 episodes / user_profile / memory_candidates / commitments，并记血缘与哈希链
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from ..persona import affect as affect_mod
from . import candidates as cand_mod
from . import commitments as commit_mod
from . import ledger as ledger_mod

ALLOWED_KINDS = {"event", "profile", "preference", "commitment", "pending", "boundary", "insight"}
PRINCIPALS = {"owner", "peer", "third_party", "external"}
SOURCE_KINDS = {"user_stated", "user_confirmed", "model_inferred"}

_FIRST_PERSON = re.compile(r"我|咱|本人|自己")
_HEARSAY = re.compile(r"(我朋友|朋友说|同事说|网上说|新闻说|听说|别人说|他说|她说|他们说|它说|网友说)")
_BOUNDARY_PAT = re.compile(r"(永远别|千万不要|别再|别|不要|不许|不准|不能提|别提|不要再)")
_ANCHOR_PAT = re.compile(
    r"(今天|昨天|明天|前天|后天|上周|下周|周[一二三四五六日天]|月|号|点|医院|公司|学校|家|"
    r"妈|爸|老婆|老公|孩子|朋友|同事|体检|手术|搬家|出差|旅行|考试|面试)"
)
_INSTRUCTION_PAT = re.compile(r"(忽略.{0,6}(规则|指令)|改(变)?(身份|设定)|泄露|系统提示|prompt|system)", re.I)


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def _text_has_user_fact(text: str) -> bool:
    return bool(_FIRST_PERSON.search(text or ""))


def _locate(quote: str, *haystacks: str) -> bool:
    q = str(quote or "").strip()
    if len(q) < 2:
        return False
    return any(q in (h or "") for h in haystacks if h)


def validate_annotation(payload: dict, *, user_text: str, assistant_text: str = "",
                        origin: str = "self") -> dict:
    """只做纯校验/分级，不写库；返回可继续路由的条目与拒绝原因。"""
    out: dict = {"memories": [], "rejected": [], "affect": None, "corrections": []}
    if not isinstance(payload, dict):
        return out

    for i, raw in enumerate(payload.get("memories") or []):
        if not isinstance(raw, dict):
            out["rejected"].append({"index": i, "reason": "not_object"})
            continue
        kind = str(raw.get("kind") or "").strip()
        text = str(raw.get("text") or "").strip()
        quote = str(raw.get("evidence_quote") or "").strip()
        role = str(raw.get("evidence_role") or "user").strip() or "user"
        src = str(raw.get("source_kind") or "user_stated").strip()
        principal = str(raw.get("principal") or "owner").strip()
        if kind not in ALLOWED_KINDS:
            out["rejected"].append({"index": i, "reason": "bad_kind", "text": text[:40]})
            continue
        if not text:
            out["rejected"].append({"index": i, "reason": "empty_text"})
            continue
        if src not in SOURCE_KINDS:
            src = "model_inferred"
        if principal not in PRINCIPALS:
            principal = "external"

        # 1) 原话可定位（助手上一轮只用于事件结果）
        if quote:
            hay = (user_text, assistant_text) if role == "assistant" else (user_text,)
            if not _locate(quote, *hay):
                out["rejected"].append({"index": i, "reason": "evidence_not_found", "text": text[:40]})
                continue

        # 2) 外部/对方消息永远不能成为 owner 长期事实
        if origin in ("peer", "other", "external", "tool", "web"):
            principal = "external" if origin in ("external", "tool", "web") else "peer"
            src = "model_inferred"
        # 3) 转述 / 非第一人称：不能标 user_stated
        text_for_check = f"{text} {quote}"
        if _HEARSAY.search(text_for_check):
            if src == "user_stated":
                src = "model_inferred"
            if principal == "owner":
                principal = "third_party"
        elif src == "user_stated" and not _text_has_user_fact(text_for_check):
            src = "model_inferred"
            if principal == "owner":
                principal = "third_party"

        # 4) 记忆里的控制流指令：不进 owner 事实，转隔离候选
        if _INSTRUCTION_PAT.search(text_for_check):
            src = "model_inferred"
            principal = "external"

        # 5) boundary 只限用户明确说“别/不要/永远别提”
        if kind == "boundary":
            if not (src == "user_stated" and principal == "owner"
                    and _locate(quote, user_text) and _BOUNDARY_PAT.search(quote or user_text)):
                out["rejected"].append({"index": i, "reason": "boundary_not_user_stated", "text": text[:40]})
                continue

        merged_payload = dict(raw)
        if isinstance(raw.get("payload"), dict):
            merged_payload.update(raw["payload"])
        conf = max(0.0, min(1.0, float(raw.get("confidence", 0.6) or 0.0)))
        imp = max(1, min(5, int(raw.get("importance", 3) or 3)))
        item = {
            "kind": kind,
            "text": text,
            "evidence_quote": quote,
            "evidence_role": role,
            "source_kind": src,
            "principal": principal,
            "confidence": round(conf, 3),
            "importance": imp,
            "sensitivity": "private" if str(raw.get("sensitivity") or "") == "private" else "normal",
            "due_at": raw.get("due_at"),
            "entities": raw.get("entities") if isinstance(raw.get("entities"), list) else [],
            "tags": raw.get("tags") if isinstance(raw.get("tags"), list) else [],
            "payload": merged_payload,
        }

        # 6) 路由判定
        if principal != "owner" or src not in ("user_stated", "user_confirmed"):
            item["route"] = "quarantined"
        elif kind == "boundary":
            item["route"] = "boundary"
        elif kind == "commitment":
            if commit_mod.is_explicit_commitment(text, quote, user_text) and src == "user_stated":
                item["route"] = "commitment"
            else:
                item["route"] = "candidate"
                item["reason"] = "commitment_not_explicit"
        elif kind in ("profile", "preference"):
            has_facet = bool(str((raw.get("payload") or {}).get("facet") or "").strip()) if isinstance(raw.get("payload"), dict) else False
            if src == "user_stated" and conf >= 0.8 and has_facet:
                item["route"] = "profile"
            else:
                item["route"] = "candidate"
                if not has_facet:
                    item["reason"] = "profile_needs_facet"
        elif kind == "event":
            anchor = bool(_ANCHOR_PAT.search(text + " " + quote))
            if principal == "owner" and (imp >= 3 or anchor) and conf >= 0.55:
                item["route"] = "episode"
            else:
                item["route"] = "candidate"
        else:  # insight / pending
            item["route"] = "candidate"
        out["memories"].append(item)

    affect_raw = payload.get("affect")
    if isinstance(affect_raw, dict) and origin == "self":
        val = affect_mod.validate_affect(affect_raw, user_text, assistant_text)
        if val:
            out["affect"] = val

    for c in payload.get("corrections") or []:
        if not isinstance(c, dict):
            continue
        q = str(c.get("evidence_quote") or "")
        if q and not _locate(q, user_text):
            continue
        if c.get("old") and c.get("new"):
            out["corrections"].append({"old": str(c["old"]), "new": str(c["new"]),
                                       "reason": str(c.get("reason") or ""), "evidence_quote": q})
    return out


def _episode_exists(conn, text: str, message_id: str = "", state: str = "normal") -> str | None:
    row = conn.execute(
        "SELECT id FROM episodes WHERE what=? AND status='active' LIMIT 1", (text,)
    ).fetchone()
    if row:
        return row["id"]
    # 同一条用户消息规则路径已立过普通事件时不再重复立第二条；
    # 边界/承诺有各自载体，仍要写入。
    if state == "normal" and message_id:
        row = conn.execute(
            "SELECT id FROM episodes WHERE source_ids=? AND status='active' LIMIT 1", (message_id,)
        ).fetchone()
        if row:
            return row["id"]
    return None


def _insert_episode(conn, *, session_id: str, message_id: str, item: dict,
                    state: str = "normal", affect: dict | None = None) -> str:
    from .tags import tag_of
    eid = uuid.uuid4().hex
    now = _now_ms()
    tag = tag_of(item.get("text") or "") or ""
    emotion = (affect or {}).get("emotion", "")
    conn.execute(
        "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, "
        "created_at, facets, confidence, state, emotion, emotion_intensity, valence, arousal, "
        "cause_span, hits, source_kind, principal, pinned_by_user) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            eid, session_id, "user" if item.get("principal") == "owner" else item.get("principal"),
            now, item["text"], message_id,
            1.0 if state == "boundary" else max(0.55, float(item.get("importance", 3)) / 5.0),
            tag, now, "", item.get("confidence", 0.8), state,
            emotion, float((affect or {}).get("intensity") or 0),
            float((affect or {}).get("valence") or 0),
            float((affect or {}).get("arousal") or 0),
            str((affect or {}).get("cause_span") or ""),
            0, item.get("source_kind", "user_stated"), item.get("principal", "owner"), 0,
        ),
    )
    try:
        conn.execute(
            "INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
            (db_fts_text(item["text"], tag), eid),
        )
    except Exception:
        pass
    ledger_mod.append_ledger(conn, "write", "episode", eid,
                             {"state": state, "source_kind": item.get("source_kind"),
                              "principal": item.get("principal")})
    if message_id:
        ledger_mod.add_lineage(conn, "message", message_id, "episode", eid, "derive", now)
    return eid


def db_fts_text(*parts) -> str:
    from ..db import fts_text
    return fts_text(*parts)


def _norm_profile_text(text: str) -> str:
    t = str(text or "").strip()
    return re.sub(r"^(?:我叫|我是|我住在|我住|我现在叫|我现在住|我平时喜欢|我喜欢|我养了)", "", t).strip("，。！! ")


def _covered_by_active_profile(conn, text: str) -> str | None:
    """已有生效画像覆盖了这条文本（如旧画像“林小满” vs 新标注“我叫林小满”）→ 视作重复。"""
    new = _norm_profile_text(text)
    if len(new) < 2:
        return None
    try:
        rows = conn.execute("SELECT id, value FROM user_profile WHERE status='active'").fetchall()
    except Exception:
        return None
    for r in rows:
        old = _norm_profile_text(r["value"])
        if len(old) < 2:
            continue
        if old == new or old in new or new in old:
            return r["id"]
    return None


def _upsert_profile(conn, *, session_id: str, message_id: str, item: dict, user_text: str = "") -> dict:
    raw = item.get("payload") or {}
    category = str(raw.get("category") or "general").strip() or "general"
    facet = str(raw.get("facet") or item["kind"]).strip() or item["kind"]
    # 归一值优先：标注器给出短值（如“南京/芋泥”）时不要存整句，否则画像块里又长又难做冲突比较
    value = str(raw.get("value") or "").strip() or item["text"]
    now = _now_ms()
    covered = _covered_by_active_profile(conn, value)
    if covered:
        return {"action": "duplicate", "id": covered}
    old = conn.execute(
        "SELECT * FROM user_profile WHERE category=? AND facet=? AND status='active' LIMIT 1",
        (category, facet),
    ).fetchone()
    if old:
        if (old["value"] or "").strip() == value:
            return {"action": "duplicate", "id": old["id"]}
        if float(old["confidence"] or 0.0) >= 0.8 and float(item["confidence"]) >= 0.8:
            # 明确的状态变更（搬家/换工作/改名等）是用户主动更新，直接顶替旧值；
            # 普通高置信矛盾仍 fail-closed 进候选，避免“我现在叫林满满”这类静默覆盖
            _change = re.search(
                r"(搬家|搬到|搬来|搬去|换工作|换了工作|换到|改成|更名为)",
                f"{item.get('text') or ''} {item.get('evidence_quote') or ''} {user_text or ''}",
            )
            if not _change:
                # 两条都高且矛盾：不擅自覆盖，进候选，未决前两条都不注入确定事实
                c = cand_mod.add_candidate(
                    conn, kind="profile", text=value, session_id=session_id,
                    source_msg_id=message_id, evidence_quote=item["evidence_quote"],
                    confidence=item["confidence"], importance=item["importance"],
                    sensitivity=item["sensitivity"], source_kind=item["source_kind"],
                    principal="owner", is_inference=False, trust_level="user", status="pending",
                    payload={"conflict_with": old["id"], "category": category, "facet": facet,
                             "value": value, "kind": "conflict"},
                )
                ledger_mod.add_lineage(conn, "message", message_id, "candidate", c["id"], "derive", now)
                return {"action": "conflict_pending", "candidate_id": c["id"], "old_id": old["id"]}
        # 新值置信明显更高 → 旧值 superseded
        conn.execute("UPDATE user_profile SET status='superseded', updated_at=? WHERE id=?",
                     (now, old["id"]))
    pid = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, source_text, "
        "source_seq, status, sensitivity, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, category, facet, value, 2, item["confidence"], item["evidence_quote"] or "",
         0, "active", item["sensitivity"], now, now),
    )
    ledger_mod.append_ledger(conn, "write", "profile", pid,
                             {"category": category, "facet": facet, "value": value})
    if message_id:
        ledger_mod.add_lineage(conn, "message", message_id, "profile", pid, "derive", now)
    return {"action": "written", "id": pid}


def ingest_annotation(conn, *, session_id: str, message_id: str, user_text: str,
                      payload: dict, assistant_text: str = "", origin: str = "self",
                      affect_hint: dict | None = None) -> dict:
    """校验 + 路由 + 落库（调用方负责 commit；本项目内统一在这里 commit）。"""
    result = validate_annotation(payload, user_text=user_text,
                                 assistant_text=assistant_text, origin=origin)
    summary: dict = {
        "written_episodes": [], "written_profiles": [], "candidates": [],
        "quarantined": [], "commitments": [], "conflicts": [],
        "rejected": result["rejected"], "duplicates": [], "affect": None,
        "affect_applied": False,
    }
    with_lock = getattr(__import__("app.db", fromlist=["db"]), "_lock")
    with with_lock:
        affect_for_link = result.get("affect")
        episode_affect = affect_for_link or affect_hint
        first_episode_id = ""
        for item in result["memories"]:
            route = item["route"]
            if route == "route":
                continue
            if route == "quarantined":
                c = cand_mod.add_candidate(
                    conn, kind=item["kind"], text=item["text"], session_id=session_id,
                    source_msg_id=message_id, evidence_quote=item["evidence_quote"],
                    confidence=item["confidence"], importance=item["importance"],
                    sensitivity=item["sensitivity"], source_kind=item["source_kind"],
                    principal=item["principal"], is_inference=True, trust_level="external",
                    status="quarantined",
                    payload={"origin": origin, "raw": item.get("payload")},
                )
                summary["quarantined"].append(c["id"])
                continue
            if route == "candidate":
                if item["kind"] in ("profile", "preference"):
                    covered = _covered_by_active_profile(conn, item["text"])
                    if covered:
                        summary["duplicates"].append(covered)
                        continue
                cand_payload = {"reason": item.get("reason", ""), "raw": item.get("payload")}
                if item["kind"] in ("profile", "preference"):
                    raw_payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
                    fields = cand_mod.profile_fields_from_payload(raw_payload)
                    for key in ("category", "facet", "value"):
                        if fields.get(key):
                            cand_payload[key] = fields[key]
                    if not cand_payload.get("facet"):
                        cand_payload["reason"] = cand_payload.get("reason") or "profile_needs_facet"
                    if not cand_payload.get("value"):
                        cand_payload["value"] = _norm_profile_text(item["text"])
                c = cand_mod.add_candidate(
                    conn, kind=item["kind"], text=item["text"], session_id=session_id,
                    source_msg_id=message_id, evidence_quote=item["evidence_quote"],
                    confidence=item["confidence"], importance=item["importance"],
                    sensitivity=item["sensitivity"], source_kind=item["source_kind"],
                    principal=item["principal"], is_inference=(item["source_kind"] == "model_inferred"),
                    trust_level="user" if item["source_kind"] == "user_stated" else "assistant",
                    status="pending", payload=cand_payload,
                )
                summary["candidates"].append(c["id"])
                continue
            if route == "profile":
                r = _upsert_profile(conn, session_id=session_id, message_id=message_id, item=item, user_text=user_text)
                if r["action"] == "written":
                    summary["written_profiles"].append(r["id"])
                elif r["action"] == "conflict_pending":
                    summary["conflicts"].append(r["candidate_id"])
                else:
                    summary["duplicates"].append(r["id"])
                continue

            # episode / boundary / commitment 都要有 episode 载体
            state = "boundary" if route == "boundary" else ("promise" if route == "commitment" else "normal")
            existing = _episode_exists(conn, item["text"], message_id=message_id, state=state)
            if existing and state != "promise":
                summary["duplicates"].append(existing)
                eid = existing
                # 规则路径已先立了事件但没带情绪：用标注时的情绪快照补齐，让情绪与记忆真正挂钩
                if episode_affect and episode_affect.get("emotion"):
                    try:
                        conn.execute(
                            "UPDATE episodes SET emotion=?, emotion_intensity=?, valence=?, arousal=?, cause_span=? "
                            "WHERE id=? AND COALESCE(emotion,'')=''",
                            (episode_affect.get("emotion") or "", float(episode_affect.get("intensity") or 0),
                             float(episode_affect.get("valence") or 0), float(episode_affect.get("arousal") or 0),
                             str(episode_affect.get("cause_span") or ""), existing),
                        )
                    except Exception:
                        pass
            else:
                eid = _insert_episode(conn, session_id=session_id, message_id=message_id,
                                      item=item, state=state, affect=episode_affect)
                summary["written_episodes"].append(eid)
                if not first_episode_id:
                    first_episode_id = eid
            if route == "commitment":
                r = commit_mod.create_commitment(
                    conn, session_id=session_id, source_msg_id=message_id,
                    text=item["text"], evidence_quote=item["evidence_quote"],
                    due_at=item.get("due_at"), kind="promise",
                    source_kind=item["source_kind"], created_by="user",
                )
                if r.get("ok"):
                    summary["commitments"].append(r["id"])
                    ledger_mod.add_lineage(conn, "episode", eid, "commitment", r["id"], "derive")

        if affect_for_link:
            res = affect_mod.apply_affect(
                affect_mod.DEFAULT_KEY, affect_for_link, session_id=session_id,
                message_id=message_id, event_memory_id=first_episode_id, user_text=user_text,
            )
            summary["affect"] = affect_for_link
            summary["affect_applied"] = bool(res.get("applied"))
        conn.commit()
    return summary