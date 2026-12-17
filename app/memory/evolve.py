"""记忆 3+2 夜间整理：把 FACT/RAW 里的稳定规律与前瞻打算整理成 SCHEMA / INTENT。

设计口径（`桌宠世界模型-深度研究探索报告-20261217.md` 第三节）：
- 只读 RAW/FACT/SUMMARY，派生结论只写 `memory_schemas` / `memory_intents` 与审计；
- 每条结论必须带可回指的证据 id（episode/message），没有证据不生效；
- 显式自述（user_stated）1 条证据即可；隐式推断至少 2 条同类证据，否则进候选等待室；
- 显式纠正 1 次即改并保留 `supersedes` 链；隐式冲突要 2 次同类反馈才改；
- intent 过期自动降级为普通 episode，不丢；
- 同一天重复跑幂等；同一结论重复归纳只合并证据，不重复建行。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta

from . import candidates as candidates_mod
from . import ledger as ledger_mod

# —— 规则词表：v0 先确定性规则，避免夜间任务依赖外部模型稳定性 ——
_FUTURE_TIME_WORDS = (
    "明天", "后天", "下周", "这周", "周末", "下个月", "待会", "等会",
    "一会儿", "晚点", "回头", "今晚", "明天早上", "下周三", "下周一",
    "下周二", "下周四", "下周五", "下周六", "下周日",
)
_FUTURE_ACTION_WORDS = (
    "面试", "考试", "复查", "医院", "截止", "deadline", "答辩", "开会",
    "汇报", "约会", "体检", "交稿", "出差", "搬家", "旅行", "报名",
    "缴费", "还款", "生日", "婚礼", "计划", "打算", "准备", "约好",
)
_PATTERN_WORDS = (
    "每天", "每周", "每次", "总是", "一直", "从来", "习惯", "通常",
    "一般", "不喜欢", "喜欢", "讨厌", "害怕", "过敏", "受不了",
    "不爱吃", "爱吃", "不喝", "早起",
)
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _clean_statement(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t.strip("，。！？!?…~ ")


def _norm_statement(text: str) -> str:
    t = _clean_statement(text).lower()
    t = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", t)
    t = re.sub(r"^我", "", t)
    t = re.sub(r"(了|呀|啊|呢|吧|哈|嘛|哦)+$", "", t)
    return t


def _dedup_key(prefix: str, text: str) -> str:
    return prefix + ":" + _sha(_norm_statement(text))[:24]


def _json_ids(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x)]
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x) for x in val if str(x)]
    except Exception:
        pass
    return []


def _merge_ids(old: list[str], new: list[str]) -> list[str]:
    out: list[str] = []
    for x in list(old or []) + list(new or []):
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _strip_evidence_prefix(eid: str) -> tuple[str, str]:
    s = str(eid or "").strip()
    if s.startswith("episode:"):
        return "episode", s.split(":", 1)[1]
    if s.startswith("msg:"):
        return "message", s.split(":", 1)[1]
    if s.startswith("message:"):
        return "message", s.split(":", 1)[1]
    # 裸 id 优先按 episode 查，再按 message 查
    return "", s


def evidence_exists(conn, eid: str) -> bool:
    kind, raw = _strip_evidence_prefix(eid)
    if not raw:
        return False
    if kind in ("episode", ""):
        row = conn.execute("SELECT 1 FROM episodes WHERE id=? LIMIT 1", (raw,)).fetchone()
        if row:
            return True
    if kind in ("message", ""):
        row = conn.execute("SELECT 1 FROM messages WHERE id=? LIMIT 1", (raw,)).fetchone()
        if row:
            return True
    return False


def _valid_evidence(conn, evidence_ids: list[str]) -> list[str]:
    return [e for e in _merge_ids([], evidence_ids) if evidence_exists(conn, e)]


def _looks_pattern(text: str) -> bool:
    t = str(text or "")
    return any(w in t for w in _PATTERN_WORDS)


def _looks_future(text: str) -> bool:
    t = str(text or "")
    if not t or _looks_pattern(t):
        return False
    if not any(w in t for w in _FUTURE_TIME_WORDS):
        return False
    if len(t) < 5:
        return False
    if any(w in t for w in _FUTURE_ACTION_WORDS):
        return True
    return ("我" in t and any(w in t for w in ("要", "得", "会", "打算", "准备", "计划", "约")))


def parse_due_at(text: str, base_ms: int) -> int | None:
    """把常见中文相对时间解析成毫秒时间戳；解析不到返回 None。"""
    t = str(text or "")
    try:
        base = datetime.fromtimestamp(int(base_ms) / 1000)
    except Exception:
        base = datetime.now()
    target: datetime | None = None
    if "下周三" in t or re.search(r"下周[一二三四五六日天]", t):
        m = re.search(r"下周([一二三四五六日天])", t)
        wd = _WEEKDAY.get(m.group(1), 2) if m else 2
        days_to_next_monday = 7 - base.weekday()
        target = (base + timedelta(days=days_to_next_monday + wd)).replace(
            hour=20, minute=0, second=0, microsecond=0)
    elif "下周" in t:
        target = (base + timedelta(days=(7 - base.weekday()))).replace(
            hour=20, minute=0, second=0, microsecond=0)
    elif "周末" in t:
        days_to_sat = (5 - base.weekday()) % 7
        if days_to_sat == 0 and base.hour >= 20:
            days_to_sat = 7
        target = (base + timedelta(days=days_to_sat)).replace(
            hour=10, minute=0, second=0, microsecond=0)
    elif "后天" in t:
        target = (base + timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    elif "明天" in t:
        target = (base + timedelta(days=1)).replace(hour=20, minute=0, second=0, microsecond=0)
    elif "今晚" in t:
        target = base.replace(hour=22, minute=0, second=0, microsecond=0)
        if target <= base:
            target = base + timedelta(hours=2)
    elif "今天" in t:
        target = base.replace(hour=22, minute=0, second=0, microsecond=0)
        if target <= base:
            target = base + timedelta(hours=2)
    elif any(w in t for w in ("待会", "等会", "一会儿", "晚点")):
        target = base + timedelta(hours=2)
    elif "这周" in t:
        target = base + timedelta(days=2)
    elif "下个月" in t:
        target = base + timedelta(days=30)
    if target is None:
        return None
    return int(target.timestamp() * 1000)


def _add_candidate(conn, *, kind: str, text: str, evidence_ids: list[str], confidence: float,
                   payload: dict, session_id: str = "", source_msg_id: str = "") -> dict:
    ev = _merge_ids([], evidence_ids)
    text = _clean_statement(text)
    if not text:
        return {"created": False, "id": "", "reason": "empty"}
    row = conn.execute(
        "SELECT id, payload FROM memory_candidates WHERE kind=? AND text=? AND status='pending' LIMIT 1",
        (kind, text),
    ).fetchone()
    p = dict(payload or {})
    p["evidence_ids"] = ev
    if row:
        try:
            old_p = json.loads(row["payload"] or "{}")
        except Exception:
            old_p = {}
        merged = _merge_ids(_json_ids(old_p.get("evidence_ids")), ev)
        old_p.update(p)
        old_p["evidence_ids"] = merged
        conn.execute(
            "UPDATE memory_candidates SET payload=?, confidence=MAX(confidence, ?) WHERE id=?",
            (json.dumps(old_p, ensure_ascii=False), float(confidence), row["id"]),
        )
        return {"id": row["id"], "created": False, "merged_evidence": merged}
    res = candidates_mod.add_candidate(
        conn, kind=kind, text=text, session_id=session_id, source_msg_id=source_msg_id,
        evidence_quote=(ev[0] if ev else ""), confidence=confidence, importance=4,
        source_kind="model_inferred", principal="owner", is_inference=True,
        payload=p, status="pending",
    )
    return res


def _add_schema(conn, *, statement: str, evidence_ids: list[str], kind: str = "pattern",
                source_kind: str = "model_inferred", explicit: bool = False,
                confidence: float | None = None, now: int, stats: dict,
                session_id: str = "", source_msg_id: str = "") -> dict:
    statement = _clean_statement(statement)
    if len(statement) < 4:
        return {"ok": False, "reason": "too_short"}
    ev = _valid_evidence(conn, evidence_ids)
    dedup = _dedup_key("schema", statement)
    rows = conn.execute(
        "SELECT * FROM memory_schemas WHERE dedup_key=? ORDER BY updated_at DESC, rowid DESC",
        (dedup,),
    ).fetchall()
    if rows:
        latest = rows[0]
        if latest["status"] == "active":
            merged = _merge_ids(_json_ids(latest["evidence_ids_json"]), ev)
            conf = max(float(latest["confidence"] or 0.5),
                       float(confidence if confidence is not None else (0.85 if explicit else 0.6)))
            conn.execute(
                "UPDATE memory_schemas SET evidence_ids_json=?, confidence=?, updated_at=?, "
                "last_verified_at=? WHERE id=?",
                (json.dumps(merged, ensure_ascii=False), conf, now, now, latest["id"]),
            )
            stats["schemas_updated"] = stats.get("schemas_updated", 0) + 1
            return {"ok": True, "id": latest["id"], "status": "active", "updated": True}
        if any(r["status"] == "superseded" for r in rows):
            # 已被显式纠正/推翻的旧结论，夜间整理不能凭旧原话复活
            stats["schemas_skipped_superseded"] = stats.get("schemas_skipped_superseded", 0) + 1
            return {"ok": False, "reason": "superseded_exists"}
    need = 1 if explicit else 2
    if len(ev) < need:
        res = _add_candidate(
            conn, kind="schema", text=statement, evidence_ids=ev, confidence=0.55,
            payload={"reason": "insufficient_evidence", "need": need, "got": len(ev)},
            session_id=session_id, source_msg_id=source_msg_id,
        )
        stats["candidates_created"] = stats.get("candidates_created", 0) + 1
        return {"ok": True, "status": "candidate", **res}
    sid = uuid.uuid4().hex
    conf = float(confidence if confidence is not None else (0.85 if explicit else 0.6))
    conn.execute(
        "INSERT INTO memory_schemas(id, dedup_key, kind, statement, evidence_ids_json, confidence, "
        "status, supersedes, source_kind, sensitivity, created_at, updated_at, last_verified_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, dedup, kind, statement, json.dumps(ev, ensure_ascii=False), conf,
         "active", "", "user_stated" if explicit else source_kind, "normal", now, now, now),
    )
    ledger_mod.append_ledger(conn, "write", "schema", sid,
                             {"statement": statement, "evidence_ids": ev, "confidence": conf})
    stats["schemas_created"] = stats.get("schemas_created", 0) + 1
    return {"ok": True, "id": sid, "status": "active", "created": True}


def correct_schema(conn, schema_id: str, new_statement: str, evidence_ids: list[str], *,
                   explicit: bool = True, now_ms: int | None = None) -> dict:
    """纠正已有 schema。

    - explicit=True：用户明确改口，1 条证据即生效，旧行 superseded 留链；
    - explicit=False：隐式冲突进候选等待室，累计至少 2 条独立证据才自动改写。
    """
    now = int(now_ms or _now_ms())
    old = conn.execute("SELECT * FROM memory_schemas WHERE id=?", (schema_id,)).fetchone()
    if not old:
        return {"ok": False, "reason": "not_found"}
    if old["status"] != "active":
        return {"ok": False, "reason": "not_active", "status": old["status"]}
    new_statement = _clean_statement(new_statement)
    ev = _valid_evidence(conn, evidence_ids)
    if len(new_statement) < 4 or not ev:
        return {"ok": False, "reason": "invalid_statement_or_evidence"}

    if not explicit:
        row = conn.execute(
            "SELECT id, payload, text FROM memory_candidates WHERE kind='schema' AND status='pending' "
            "ORDER BY created_at DESC"
        ).fetchall()
        hit = None
        merged_old: list[str] = []
        for r in row:
            try:
                p = json.loads(r["payload"] or "{}")
            except Exception:
                p = {}
            if p.get("conflict_with") == schema_id:
                hit = r
                merged_old = _json_ids(p.get("evidence_ids"))
                break
        merged = _merge_ids(merged_old, ev)
        payload = {"action": "supersede", "conflict_with": schema_id,
                   "evidence_ids": merged, "implicit_feedback_count": len(merged)}
        cand = _add_candidate(conn, kind="schema", text=new_statement, evidence_ids=ev,
                              confidence=0.6, payload=payload)
        if len(merged) < 2:
            conn.commit()
            return {"ok": True, "status": "candidate_pending", "candidate_id": cand.get("id"),
                    "evidence_count": len(merged), "need": 2}
        # 累计到 2 条同类反馈，自动判为可靠纠正
        if hit:
            conn.execute(
                "UPDATE memory_candidates SET status='approved', decided_at=? WHERE id=?",
                (now, hit["id"]),
            )
        explicit = True

    # 落新版本 + 旧版本 supersede
    new_dedup = _dedup_key("schema", new_statement)
    existing = conn.execute(
        "SELECT * FROM memory_schemas WHERE dedup_key=? AND status='active' LIMIT 1",
        (new_dedup,),
    ).fetchone()
    if existing:
        new_id = existing["id"]
        conn.execute(
            "UPDATE memory_schemas SET supersedes=COALESCE(NULLIF(supersedes,''), ?), updated_at=? WHERE id=?",
            (schema_id, now, new_id),
        )
        new_status = "active"
    else:
        new_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO memory_schemas(id, dedup_key, kind, statement, evidence_ids_json, confidence, "
            "status, supersedes, source_kind, sensitivity, created_at, updated_at, last_verified_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id, new_dedup, old["kind"], new_statement,
             json.dumps(ev, ensure_ascii=False), 0.95 if explicit else 0.8,
             "active", schema_id, "user_stated" if explicit else "model_inferred",
             old["sensitivity"] or "normal", now, now, now),
        )
        new_status = "active"
    conn.execute(
        "UPDATE memory_schemas SET status='superseded', updated_at=? WHERE id=?",
        (now, schema_id),
    )
    ledger_mod.append_ledger(conn, "update", "schema", schema_id,
                             {"superseded_by": new_id, "explicit": bool(explicit)})
    ledger_mod.add_lineage(conn, "schema", schema_id, "schema", new_id, "supersede", now)
    conn.commit()
    return {"ok": True, "status": "superseded" if new_status == "active" else new_status,
            "old_id": schema_id, "new_id": new_id}


def _add_intent(conn, *, statement: str, evidence_ids: list[str], due_at: int | None,
                expires_at: int | None, source_kind: str = "model_inferred",
                explicit: bool = False, confidence: float | None = None, now: int,
                stats: dict, session_id: str = "", source_msg_id: str = "") -> dict:
    statement = _clean_statement(statement)
    if len(statement) < 4:
        return {"ok": False, "reason": "too_short"}
    ev = _valid_evidence(conn, evidence_ids)
    dedup = _dedup_key("intent", statement + "|" + str(int(due_at or 0) // 86400000))
    rows = conn.execute(
        "SELECT * FROM memory_intents WHERE dedup_key=? ORDER BY updated_at DESC, rowid DESC",
        (dedup,),
    ).fetchall()
    if rows:
        latest = rows[0]
        if latest["status"] == "active":
            merged = _merge_ids(_json_ids(latest["evidence_ids_json"]), ev)
            conn.execute(
                "UPDATE memory_intents SET evidence_ids_json=?, confidence=MAX(confidence, ?), "
                "expires_at=COALESCE(?, expires_at), updated_at=? WHERE id=?",
                (json.dumps(merged, ensure_ascii=False),
                 float(confidence if confidence is not None else (0.8 if explicit else 0.6)),
                 expires_at, now, latest["id"]),
            )
            stats["intents_updated"] = stats.get("intents_updated", 0) + 1
            return {"ok": True, "id": latest["id"], "status": "active", "updated": True}
        if latest["status"] in ("demoted", "expired"):
            stats["intents_skipped_old"] = stats.get("intents_skipped_old", 0) + 1
            return {"ok": False, "reason": "old_intent_exists"}
    need = 1 if explicit else 2
    if len(ev) < need:
        res = _add_candidate(conn, kind="intent", text=statement, evidence_ids=ev,
                             confidence=0.55, payload={"reason": "insufficient_evidence",
                                                       "due_at": due_at, "need": need},
                             session_id=session_id, source_msg_id=source_msg_id)
        stats["candidates_created"] = stats.get("candidates_created", 0) + 1
        return {"ok": True, "status": "candidate", **res}
    iid = uuid.uuid4().hex
    conf = float(confidence if confidence is not None else (0.8 if explicit else 0.6))
    conn.execute(
        "INSERT INTO memory_intents(id, dedup_key, statement, evidence_ids_json, confidence, status, "
        "due_at, expires_at, supersedes, source_kind, sensitivity, demoted_to_episode_id, "
        "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, dedup, statement, json.dumps(ev, ensure_ascii=False), conf, "active",
         due_at, expires_at, "", "user_stated" if explicit else source_kind, "normal", "",
         now, now),
    )
    ledger_mod.append_ledger(conn, "write", "intent", iid,
                             {"statement": statement, "evidence_ids": ev, "due_at": due_at})
    stats["intents_created"] = stats.get("intents_created", 0) + 1
    return {"ok": True, "id": iid, "status": "active", "created": True}


def _demote_intent_to_episode(conn, row, now: int) -> str:
    """过期 intent 降级为普通 episode（不丢），返回 episode id。"""
    from . import annotator

    statement = _clean_statement(row["statement"])
    what = statement if statement.startswith("曾") else "曾计划：" + statement
    ev = _json_ids(row["evidence_ids_json"])
    eid = annotator._insert_episode(
        conn, session_id="", message_id=(ev[0] if ev and not str(ev[0]).startswith(("msg:", "episode:")) else ""),
        item={"text": what, "principal": "owner", "importance": 3, "confidence": 0.6,
              "source_kind": "derived"},
        state="normal", affect=None,
    )
    # 把原始证据补进 source_ids，保证降级后还能回指
    try:
        conn.execute("UPDATE episodes SET source_ids=? WHERE id=?",
                     (json.dumps(ev, ensure_ascii=False), eid))
    except Exception:
        pass
    conn.execute(
        "UPDATE memory_intents SET status='demoted', demoted_to_episode_id=?, updated_at=? WHERE id=?",
        (eid, now, row["id"]),
    )
    ledger_mod.append_ledger(conn, "update", "intent", row["id"],
                             {"status": "demoted", "episode_id": eid})
    ledger_mod.add_lineage(conn, "intent", row["id"], "episode", eid, "demote", now)
    return eid


def expire_intents(conn, *, now_ms: int | None = None, stats: dict | None = None) -> int:
    now = int(now_ms or _now_ms())
    stats = stats if stats is not None else {}
    rows = conn.execute(
        "SELECT * FROM memory_intents WHERE status='active' AND ("
        "(expires_at IS NOT NULL AND expires_at > 0 AND expires_at <= ?) OR "
        "(expires_at IS NULL AND due_at IS NOT NULL AND due_at > 0 AND due_at <= ?))",
        (now, now),
    ).fetchall()
    n = 0
    for row in rows:
        _demote_intent_to_episode(conn, row, now)
        n += 1
    stats["intents_demoted"] = stats.get("intents_demoted", 0) + n
    return n


def _derive_from_episodes(conn, now: int, stats: dict) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(episodes)").fetchall()}
    state_expr = "COALESCE(state,'normal')" if "state" in cols else "'normal'"
    src_expr = "COALESCE(source_kind,'user_stated')" if "source_kind" in cols else "'user_stated'"
    principal_expr = "COALESCE(principal,'owner')" if "principal" in cols else "'owner'"
    rows = conn.execute(
        f"SELECT id, session_id, what, when_time, created_at, source_ids, confidence, "
        f"{state_expr} AS state, {src_expr} AS source_kind, {principal_expr} AS principal "
        "FROM episodes WHERE status='active' ORDER BY COALESCE(when_time, created_at) DESC LIMIT 500"
    ).fetchall()
    episodes = [dict(r) for r in rows]

    # 1) 前瞻意图：有明确未来时间词 + 事情信号 / 打算表达
    for ep in episodes:
        if ep["state"] in ("archived", "boundary"):
            continue
        if ep["principal"] != "owner":
            continue
        if ep["source_kind"] == "model_inferred":
            continue
        text = _clean_statement(ep["what"])
        if len(text) < 5 or not _looks_future(text):
            continue
        base_ms = int(ep["when_time"] or ep["created_at"] or now)
        due_at = parse_due_at(text, base_ms)
        expires_at = (due_at + 2 * 86400 * 1000) if due_at else (base_ms + 7 * 86400 * 1000)
        if expires_at <= now:
            # 已经过去的“未来”不再建成新 intent，留给普通 episode
            continue
        _add_intent(
            conn, statement=text, evidence_ids=["episode:" + str(ep["id"])],
            due_at=due_at, expires_at=expires_at,
            source_kind="user_stated", explicit=True, confidence=0.82, now=now, stats=stats,
            session_id=str(ep["session_id"] or ""),
            source_msg_id=str(ep["source_ids"] or "").split(",")[0][:64],
        )

    # 2) 稳定规律：显式习惯词 1 条生效；普通重复表述 >=2 条才算隐式规律
    grouped: dict[str, list[dict]] = {}
    for ep in episodes:
        if ep["state"] in ("archived", "boundary") or ep["principal"] != "owner":
            continue
        if ep["source_kind"] == "model_inferred":
            continue
        text = _clean_statement(ep["what"])
        if len(text) < 4:
            continue
        key = _norm_statement(text)
        if not key:
            continue
        grouped.setdefault(key, []).append(ep)
    for key, eps in grouped.items():
        texts = [_clean_statement(e["what"]) for e in eps]
        explicit = any(_looks_pattern(t) for t in texts)
        if not explicit and len({str(e["id"]) for e in eps}) < 2:
            continue
        # 用最新一条表述作为结论文本，优先用带显式词的
        chosen = next((t for t in texts if _looks_pattern(t)), texts[0])
        ev = ["episode:" + str(e["id"]) for e in eps if e.get("id")]
        _add_schema(
            conn, statement=chosen, evidence_ids=ev, kind="pattern",
            source_kind="user_stated" if explicit else "model_inferred",
            explicit=explicit, confidence=0.82 if explicit else 0.6, now=now, stats=stats,
            session_id=str(eps[0].get("session_id") or ""),
        )


def _derive_from_commitments(conn, now: int, stats: dict) -> None:
    try:
        rows = conn.execute(
            "SELECT id, session_id, source_msg_id, text, due_at, created_at FROM commitments "
            "WHERE status='open' ORDER BY created_at DESC LIMIT 200"
        ).fetchall()
    except Exception:
        return
    for r in rows:
        text = _clean_statement(r["text"])
        if len(text) < 4:
            continue
        ev = []
        if r["source_msg_id"]:
            ev = ["msg:" + str(r["source_msg_id"])]
        if not ev:
            continue
        due_at = int(r["due_at"]) if r["due_at"] else parse_due_at(text, int(r["created_at"] or now))
        expires_at = (due_at + 2 * 86400 * 1000) if due_at else int(r["created_at"] or now) + 7 * 86400 * 1000
        _add_intent(
            conn, statement=text, evidence_ids=ev, due_at=due_at, expires_at=expires_at,
            source_kind="user_stated", explicit=True, confidence=0.85, now=now, stats=stats,
            session_id=str(r["session_id"] or ""), source_msg_id=str(r["source_msg_id"] or ""),
        )


def run_evolve(conn, *, now_ms: int | None = None, day_key: str | None = None,
               force: bool = False) -> dict:
    """夜间整理入口：幂等、可重跑，返回统计。"""
    now = int(now_ms or _now_ms())
    day_key = day_key or datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d")
    if not force:
        prev = conn.execute(
            "SELECT stats_json, finished_at FROM memory_evolve_runs WHERE day_key=? AND status='done' "
            "ORDER BY finished_at DESC LIMIT 1",
            (day_key,),
        ).fetchone()
        if prev:
            try:
                stats = json.loads(prev["stats_json"] or "{}")
            except Exception:
                stats = {}
            stats["idempotent_replay"] = True
            stats["day_key"] = day_key
            stats["finished_at"] = prev["finished_at"]
            return stats

    stats: dict = {"day_key": day_key, "idempotent_replay": False}
    expire_intents(conn, now_ms=now, stats=stats)
    _derive_from_commitments(conn, now, stats)
    _derive_from_episodes(conn, now, stats)

    run_id = "run:" + day_key
    conn.execute(
        "INSERT INTO memory_evolve_runs(id, day_key, status, stats_json, created_at, finished_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status='done', stats_json=excluded.stats_json, "
        "finished_at=excluded.finished_at",
        (run_id, day_key, "done", json.dumps(stats, ensure_ascii=False), now, now),
    )
    ledger_mod.append_ledger(conn, "evolve", "memory", day_key, stats, now=now)
    conn.commit()
    return stats


def forget_evidence(conn, evidence_ids: list[str], *, now_ms: int | None = None) -> dict:
    """删除原文时同步清掉派生 schema/intent 的失效证据指针。

    - 证据被清空的派生结论自动 status='expired'（不再注入）；
    - 只改派生表，不碰 RAW/FACT 本体。
    """
    now = int(now_ms or _now_ms())
    targets = set(str(x) for x in evidence_ids if x)
    if not targets:
        return {"schemas_expired": 0, "intents_expired": 0}
    out = {"schemas_expired": 0, "intents_expired": 0}
    for table, key in (("memory_schemas", "schemas_expired"), ("memory_intents", "intents_expired")):
        rows = conn.execute(f"SELECT id, evidence_ids_json FROM {table} WHERE status='active'").fetchall()
        for r in rows:
            old = _json_ids(r["evidence_ids_json"])
            keep = [x for x in old if x not in targets and _strip_evidence_prefix(x)[1] not in targets]
            if len(keep) == len(old):
                continue
            if keep:
                conn.execute(f"UPDATE {table} SET evidence_ids_json=?, updated_at=? WHERE id=?",
                             (json.dumps(keep, ensure_ascii=False), now, r["id"]))
            else:
                conn.execute(f"UPDATE {table} SET status='expired', updated_at=? WHERE id=?",
                             (now, r["id"]))
                out[key] += 1
    if out["schemas_expired"] or out["intents_expired"]:
        ledger_mod.append_ledger(conn, "update", "memory", "forget_evidence", out, now=now)
    return out


# —— 夜间调度：每天凌晨后跑一次（幂等，重启不会重复写） ——
_SCHED_STARTED = False


def _default_hour() -> int:
    try:
        from .. import settings_store
        return max(0, min(23, int(settings_store.get("memory.evolve.hour", 3))))
    except Exception:
        return 3


def start_scheduler() -> None:
    global _SCHED_STARTED
    if _SCHED_STARTED:
        return
    _SCHED_STARTED = True
    import threading

    def _loop() -> None:
        from .. import db
        from ..core.safe import log_exc as _log_exc

        time.sleep(20)
        while True:
            try:
                now = datetime.now()
                if now.hour >= _default_hour():
                    day_key = now.strftime("%Y-%m-%d")
                    conn = db.get_conn()
                    row = conn.execute(
                        "SELECT 1 FROM memory_evolve_runs WHERE day_key=? AND status='done' LIMIT 1",
                        (day_key,),
                    ).fetchone()
                    if not row:
                        run_evolve(conn, now_ms=int(time.time() * 1000), day_key=day_key)
            except Exception as _exc:  # noqa: BLE001
                _log_exc("memory.evolve.scheduler", _exc)
            time.sleep(600)

    t = threading.Thread(target=_loop, name="memory-evolve", daemon=True)
    t.start()