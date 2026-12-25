"""K640：情绪闭环（经历 → 情绪 → 行为 → 用户反馈 → 记忆/情绪修正）。

已有 affect/emotion_fsm 负责「用户这句话 → 情绪状态 → 下一轮语气」。
这里补上调研日报（CTEM, CHI '26）强调的闭环另外两段：
1. 经历驱动情绪：旅行带回纪念品、写完日记等具体经历，也会小幅更新情绪状态与提示词；
2. 用户反馈修正：用户对回复点👍/👎/说错了，既更新情绪，也修正关联情节的显著度/置信度
   （不硬删，避免误伤；观点纠正仍走原有 memory 修正接口）。

所有写入都在本地 SQLite；表格懒初始化，失败一律不影响聊天主流程。
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
import uuid

from .. import db
from ..core.safe import log_exc as _log_exc
from ..memory import privacy

_TABLE_READY: set[str] = set()
DEFAULT_KEY = "default"
FEEDBACK_KINDS = ("up", "down", "correct")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _conn():
    conn = db.get_conn()
    key = str(getattr(conn, "database", "") or id(conn))
    if key in _TABLE_READY:
        return conn
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS emotion_feedback (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL DEFAULT '',
            message_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            effect_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_emotion_feedback_msg ON emotion_feedback(message_id, kind);
        CREATE TABLE IF NOT EXISTS emotion_experiences (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            ref_id TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            emotion TEXT NOT NULL DEFAULT 'warm',
            intensity REAL NOT NULL DEFAULT 0.35,
            effect_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_emotion_exp_ref
            ON emotion_experiences(kind, ref_id) WHERE ref_id != '';
        """
    )
    # K642：同一条消息同一种反馈在库里只允许一行（并发双击也不落两条）。
    # 老库若有重复先留最早一条，再建部分唯一索引。
    try:
        conn.execute(
            "DELETE FROM emotion_feedback WHERE message_id != '' AND rowid NOT IN ("
            "SELECT MIN(rowid) FROM emotion_feedback WHERE message_id != '' "
            "GROUP BY message_id, kind)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_emotion_feedback_msg_kind "
            "ON emotion_feedback(message_id, kind) WHERE message_id != ''"
        )
    except Exception as exc:  # noqa: BLE001
        _log_exc("emotion_loop.unique_index", exc)
    conn.commit()
    _TABLE_READY.add(key)
    return conn


def _safe_intensity(raw) -> float:
    """K645：非法/NaN 强度回退 0.35，并夹紧到 0.2~0.8，保证落库值与真正生效值一致。"""
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.35
    if not math.isfinite(val):
        return 0.35
    return max(0.2, min(0.8, val))


def _dump_effect(effect: dict, limit: int) -> str:
    """K646：超长 effect 不再按字符硬截断成非法 JSON；保留关键字段并标注 truncated。"""
    try:
        raw = json.dumps(effect if isinstance(effect, dict) else {}, ensure_ascii=False)
    except Exception:
        raw = "{}"
    if len(raw) <= limit:
        return raw
    src = effect if isinstance(effect, dict) else {}
    aff = src.get("affect")
    if isinstance(aff, dict):
        compact_aff = {
            "applied": bool(aff.get("applied")),
            "reason": str(aff.get("reason") or "")[:200],
            "crisis": bool(aff.get("crisis")),
            "event_id": str(aff.get("event_id") or "")[:120],
        }
    else:
        compact_aff = aff if isinstance(aff, (str, int, float, bool, type(None))) else None
    compact_mem = []
    mem = src.get("memories")
    if isinstance(mem, list):
        for item in mem[:20]:
            if isinstance(item, dict):
                compact_mem.append({
                    k: item.get(k) for k in (
                        "id", "salience_before", "salience_after",
                        "confidence_before", "confidence_after",
                    ) if k in item
                })
            else:
                compact_mem.append(str(item)[:80])
    compact = {
        "truncated": True,
        "affect": compact_aff,
        "memories": compact_mem,
        "note": str(src.get("note") or "")[:200],
    }
    out = json.dumps(compact, ensure_ascii=False)
    if len(out) <= limit:
        return out
    compact["memories"] = []
    compact["note"] = compact["note"][:60]
    out = json.dumps(compact, ensure_ascii=False)
    if len(out) <= limit:
        return out
    compact = {
        "truncated": True,
        "affect": {"applied": bool(compact_aff.get("applied")) if isinstance(compact_aff, dict) else False},
    }
    return json.dumps(compact, ensure_ascii=False)


def _apply(emotion: str, intensity: float, valence: float, arousal: float,
           dominance: float, relationship: dict, text: str, *, session_id: str,
           message_id: str, source: str, now: int | None = None,
           commit: bool = True) -> dict:
    from . import affect as _affect
    raw = {
        "emotion": emotion,
        "intensity": float(intensity),
        "confidence": 0.82,
        "valence": float(valence),
        "arousal": float(arousal),
        "dominance": float(dominance),
        "cause_span": text[:40],
        "shift": "",
        "crisis": False,
        "relationship_delta": relationship or {},
    }
    aff = _affect.validate_affect(raw, text)
    if aff is None:
        return {"applied": False, "reason": "invalid_affect"}
    return _affect.apply_affect(
        DEFAULT_KEY, aff, session_id=session_id, message_id=message_id,
        user_text=text, source=source, now=now, commit=commit,
    )


def _episode_message_ids(raw: str) -> set[str]:
    """K642：把 episodes.source_ids 拆成裸消息 id 集合（兼容 JSON 数组 / 逗号 / msg: 前缀）。"""
    try:
        from ..memory.deletion import _split_source_ids, _norm_message_token
        return {_norm_message_token(t) for t in _split_source_ids(raw or "") if _norm_message_token(t)}
    except Exception:
        return {t.strip().strip("\"'[]") for t in str(raw or "").replace(";", ",").split(",") if t.strip()}


def _linked_episodes(conn, message_id: str) -> list:
    """K642 修复：原用 source_ids LIKE '%id%'，消息 id 互为子串（m1 与 m10）时会改错情节；
    改为拆出 token 后精确比对。"""
    try:
        from ..memory.deletion import _norm_message_token
        target = _norm_message_token(message_id)
    except Exception:
        target = str(message_id or "").strip()
    if not target:
        return []
    try:
        rows = conn.execute(
            "SELECT id, salience, confidence, source_ids FROM episodes "
            "WHERE status='active' AND COALESCE(source_ids,'') != ''"
        ).fetchall()
        return [r for r in rows if target in _episode_message_ids(r["source_ids"] or "")]
    except Exception:
        return []


def _adjust_linked_episodes(conn, message_id: str, *, sal_mul: float, sal_add: float,
                            conf_mul: float, conf_add: float, now: int | None = None,
                            commit: bool = True) -> list[dict]:
    rows = _linked_episodes(conn, message_id)
    out = []
    access_ts = int(now if now is not None else _now_ms())
    with db._lock:
        for r in rows:
            old_s = float(r["salience"] or 0.0)
            old_c = float(r["confidence"] or 0.0)
            new_s = max(0.05, min(1.0, old_s * sal_mul + sal_add))
            new_c = max(0.05, min(1.0, old_c * conf_mul + conf_add))
            conn.execute(
                "UPDATE episodes SET salience=?, confidence=?, last_accessed_at=? WHERE id=?",
                (round(new_s, 4), round(new_c, 4), access_ts, r["id"]),
            )
            out.append({"id": r["id"], "salience_before": round(old_s, 4),
                        "salience_after": round(new_s, 4),
                        "confidence_before": round(old_c, 4),
                        "confidence_after": round(new_c, 4)})
        if rows and commit:
            conn.commit()
    return out


def submit_feedback(kind: str, *, session_id: str = "", message_id: str = "",
                    note: str = "", now: int | None = None) -> dict:
    """用户反馈 → 情绪调整 + 关联记忆权重修正。kind: up / down / correct。"""
    kind = str(kind or "").strip().lower()
    if kind not in FEEDBACK_KINDS:
        raise ValueError("kind 只能是 up / down / correct")
    note = privacy.redact_clip(str(note or "").strip(), 120)
    message_id = str(message_id or "").strip()
    ts = int(now if now is not None else _now_ms())
    # K643：整段串行化（db._lock 是 RLock）——并发连点时只有一个请求能完成
    # 「检查→改情绪→改情节→落库」，后到的直接看到已有反馈返回 duplicate，
    # 不会把情绪和情节权重偷偷叠两次。
    with db._lock:
        return _submit_feedback_locked(kind, session_id=session_id, message_id=message_id,
                                       note=note, ts=ts)


def _submit_feedback_locked(kind: str, *, session_id: str, message_id: str,
                            note: str, ts: int) -> dict:
    conn = _conn()

    # 幂等：同一条消息同一种反馈只生效一次，防连点把情绪和权重叠歪
    if message_id:
        row = conn.execute(
            "SELECT * FROM emotion_feedback WHERE message_id=? AND kind=? LIMIT 1",
            (message_id, kind),
        ).fetchone()
        if row:
            return {"ok": True, "duplicate": True, "kind": kind, "message_id": message_id,
                    "effect": _public_effect(row["effect_json"]),
                    "emotion": _current_emotion(now=ts)}

    if kind == "up":
        text = note or "用户觉得刚才回得好"
        apply_args = ("warm", 0.45, 0.55, 0.35, 0.50,
                      {"warmth": 0.04, "trust": 0.03, "tension": 0.0})
        mem_args = (1.0, 0.05, 1.0, 0.03)
    elif kind == "down":
        text = note or "用户觉得刚才回得不对"
        apply_args = ("low", 0.38, -0.35, 0.30, 0.35,
                      {"warmth": 0.0, "trust": -0.02, "tension": 0.01})
        mem_args = (0.82, 0.0, 0.75, 0.0)
    else:
        text = note or "用户纠正说刚才记错了"
        apply_args = ("calm", 0.32, 0.05, 0.20, 0.55,
                      {"warmth": 0.0, "trust": 0.0, "tension": -0.01})
        mem_args = (0.72, 0.0, 0.62, 0.0)

    fid = uuid.uuid4().hex
    # K646：先把反馈占位行写进库，成功后才改情绪/情节；INSERT 失败不会留下副作用。
    with db._lock:
        try:
            conn.execute(
                "INSERT INTO emotion_feedback(id, session_id, message_id, kind, note, effect_json, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (fid, session_id, message_id, kind, note, "{}", ts),
            )
            res = _apply(*apply_args, text, session_id=session_id, message_id=message_id,
                         source="feedback", now=ts, commit=False)
            mem = _adjust_linked_episodes(conn, message_id, sal_mul=mem_args[0], sal_add=mem_args[1],
                                          conf_mul=mem_args[2], conf_add=mem_args[3], now=ts,
                                          commit=False)
            effect = {"affect": res, "memories": mem, "note": note}
            conn.execute(
                "UPDATE emotion_feedback SET effect_json=? WHERE id=?",
                (_dump_effect(effect, 8000), fid),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # 并发连点：另一个请求已先落库，返回已有结果，不再抛 500 也不落重复行
            conn.rollback()
            row = conn.execute(
                "SELECT * FROM emotion_feedback WHERE message_id=? AND kind=? LIMIT 1",
                (message_id, kind),
            ).fetchone()
            if row:
                return {"ok": True, "duplicate": True, "kind": kind, "message_id": message_id,
                        "effect": _public_effect(row["effect_json"]), "emotion": _current_emotion(now=ts)}
            raise
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
    return {"ok": True, "duplicate": False, "id": fid, "kind": kind,
            "message_id": message_id, "effect": effect, "emotion": _current_emotion(now=ts)}


def record_experience(kind: str, ref_id: str, summary: str, *,
                      emotion: str = "warm", intensity: float = 0.35,
                      now: int | None = None) -> dict:
    """具体经历小幅回写情绪；同 (kind, ref_id) 幂等。"""
    # K648：纯空白 kind 不能落成空串；超过 32 字的长 kind 截前 32 字会撞车，
    # 改为保留可读前缀 + 稳定哈希后缀，既不超过列宽约定又能区分不同长 kind。
    raw_kind = str(kind).strip() if kind is not None else ""
    if not raw_kind:
        kind = "event"
    elif len(raw_kind) <= 32:
        kind = raw_kind
    else:
        digest = hashlib.sha256(raw_kind.encode("utf-8")).hexdigest()[:8]
        kind = raw_kind[:23] + "#" + digest
    raw_ref = str(ref_id or "").strip()
    # K647：长 ref_id 不再按前 80 字截断（不同后缀会撞成重复），改用稳定哈希
    ref_id = raw_ref if len(raw_ref) <= 80 else hashlib.sha256(raw_ref.encode("utf-8")).hexdigest()
    summary = privacy.redact_clip(str(summary or "").strip(), 160)
    ts = int(now if now is not None else _now_ms())
    # K643：同 submit_feedback，整段串行化，防并发写同 (kind, ref_id) 时情绪叠两次。
    with db._lock:
        return _record_experience_locked(kind, ref_id, summary, emotion=emotion,
                                         intensity=intensity, ts=ts)


def _record_experience_locked(kind: str, ref_id: str, summary: str, *,
                              emotion: str, intensity: float, ts: int) -> dict:
    conn = _conn()
    if ref_id:
        row = conn.execute(
            "SELECT * FROM emotion_experiences WHERE kind=? AND ref_id=? LIMIT 1", (kind, ref_id)
        ).fetchone()
        if row:
            return {"ok": True, "duplicate": True, "id": row["id"],
                    "emotion": _current_emotion(now=ts)}
    emo = emotion if emotion in ("joy", "warm", "calm", "low", "anxious", "irritated", "hurt", "excited") else "warm"
    dims = {
        "joy": (0.50, 0.55, 0.45, 0.55), "warm": (0.42, 0.40, 0.35, 0.55),
        "calm": (0.20, 0.05, 0.20, 0.55), "excited": (0.62, 0.70, 0.65, 0.60),
        "low": (-0.30, 0.25, 0.30, 0.35), "anxious": (-0.20, 0.50, 0.28, 0.35),
        "irritated": (-0.30, 0.60, 0.45, 0.45), "hurt": (-0.35, 0.25, 0.25, 0.30),
    }[emo]
    val, aro, dom = dims[0], dims[1], dims[2]
    rel = {"warmth": 0.02, "trust": 0.01, "tension": 0.0} if emo in ("joy", "warm", "excited") else {}
    # K645：先夹紧/容错，真正生效的值与落库值用同一个 used
    used = _safe_intensity(intensity)
    eid = uuid.uuid4().hex
    with db._lock:
        try:
            # K646：先落经历占位行，成功后才应用情绪；INSERT 失败情绪不变。
            conn.execute(
                "INSERT INTO emotion_experiences(id, kind, ref_id, summary, emotion, intensity, effect_json, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (eid, kind, ref_id, summary, emo, used, "{}", ts),
            )
            res = _apply(emo, used, val, aro, dom, rel,
                         summary or "今天有件小事", session_id="", message_id="",
                         source="experience", now=ts, commit=False)
            effect = {"affect": res}
            conn.execute(
                "UPDATE emotion_experiences SET effect_json=? WHERE id=?",
                (_dump_effect(effect, 4000), eid),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            # 只有确实已有同 (kind, ref_id) 的行才叫 duplicate；其他约束错误如实返回失败
            row = None
            if ref_id:
                row = conn.execute(
                    "SELECT * FROM emotion_experiences WHERE kind=? AND ref_id=? LIMIT 1",
                    (kind, ref_id),
                ).fetchone()
            if row:
                return {"ok": True, "duplicate": True, "id": row["id"],
                        "emotion": _current_emotion(now=ts)}
            _log_exc("emotion_loop.experience_insert", exc)
            return {"ok": False, "duplicate": False, "error": "insert_failed",
                    "emotion": _current_emotion(now=ts)}
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:
                pass
            _log_exc("emotion_loop.experience_insert", exc)
            return {"ok": False, "duplicate": False, "error": "insert_failed",
                    "emotion": _current_emotion(now=ts)}
    return {"ok": True, "duplicate": False, "id": eid, "effect": effect,
            "emotion": _current_emotion(now=ts)}


def _safe_json(raw):
    try:
        return json.loads(raw or "{}")
    except Exception:
        return {}


def _redact_obj(value):
    """K648：effect 里可能嵌着旧版本落库的原话/触发片段，递归脱敏后再对外返回。"""
    if isinstance(value, dict):
        return {str(k): _redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    if isinstance(value, str):
        return privacy.redact(value)
    return value


def _public_effect(raw) -> dict:
    """对外返回 effect：坏 JSON / 非对象统一回 {}，对象内所有字符串递归脱敏。"""
    eff = _safe_json(raw)
    if not isinstance(eff, dict):
        return {}
    return _redact_obj(eff)


def _current_emotion(now: int | None = None) -> dict:
    try:
        from . import affect as _affect
        st = _affect.get_state(DEFAULT_KEY, now=now) or {}
        fsm = st.get("fsm") or {}
        # K640 修复：emotion_fsm.summary() 返回 effective/state，不是 current/emotion；
        # 原来取错键导致反馈接口和历史接口里的当前情绪一直是空串。
        return {"emotion": fsm.get("effective") or fsm.get("state") or "",
                "label": fsm.get("label") or "", "intensity": fsm.get("intensity") or 0.0,
                "raw": st}
    except Exception:
        return {}


def history(limit: int = 20) -> dict:
    """最近反馈 + 经历，以及当前情绪状态（本地只读）。"""
    limit = 20 if limit is None else int(limit)
    limit = max(1, min(limit, 100))
    conn = _conn()
    items: list[dict] = []
    try:
        frows = conn.execute(
            "SELECT id, session_id, message_id, kind, note, effect_json, created_at "
            "FROM emotion_feedback ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        for r in frows:
            eff = _public_effect(r["effect_json"])
            items.append({"type": "feedback", "id": r["id"], "session_id": r["session_id"],
                          "message_id": r["message_id"], "kind": r["kind"],
                          "note": privacy.redact(r["note"] or ""),
                          "effect": eff, "created_at": r["created_at"]})
        erows = conn.execute(
            "SELECT id, kind, ref_id, summary, emotion, intensity, created_at "
            "FROM emotion_experiences ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        for r in erows:
            items.append({"type": "experience", "id": r["id"], "kind": r["kind"],
                          "ref_id": r["ref_id"], "summary": privacy.redact(r["summary"] or ""),
                          "emotion": r["emotion"], "intensity": r["intensity"],
                          "created_at": r["created_at"]})
    except Exception as exc:
        _log_exc("emotion_loop.history", exc)
    items.sort(key=lambda x: int(x.get("created_at") or 0), reverse=True)
    counts = {"feedback": 0, "experience": 0, "up": 0, "down": 0, "correct": 0}
    try:
        for r in conn.execute("SELECT kind, COUNT(*) c FROM emotion_feedback GROUP BY kind"):
            counts[r["kind"]] = int(r["c"])
            counts["feedback"] += int(r["c"])
        row = conn.execute("SELECT COUNT(*) c FROM emotion_experiences").fetchone()
        counts["experience"] = int(row["c"]) if row else 0
    except Exception:
        pass
    return {"ok": True, "items": items[:limit], "counts": counts,
            "emotion": _current_emotion()}