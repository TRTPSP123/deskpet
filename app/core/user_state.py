# -*- coding: utf-8 -*-
"""统一用户状态快照（世界模型 v0.5 / 6 维，只读、带置信度与证据）。

给回复层、主动层、姿态卡共用，避免各模块各算各的口径。
原则：
- 没观测到的维度保持 null / confidence=0，不猜；
- 每个派生维度带 `evidence_ids` 与 `confidence`，可回指消息/事件/设置来源；
- 只读，不写库、不调模型。
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime

from .. import db as _dbmod

_TONE_MAP = {
    "joy": "happy", "excited": "happy", "warm": "happy", "happy": "happy",
    "low": "low", "hurt": "low", "sad": "low",
    "anxious": "anxious", "irritated": "angry", "angry": "angry", "calm": "calm",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_int(value, default=None):
    if isinstance(value, bool) or value is None or value == "":
        return default
    try:
        f = float(value)
        if not math.isfinite(f):
            return default
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return default


def _finite_float(value, default=None):
    if isinstance(value, bool) or value is None or value == "":
        return default
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def _clamp01(value, default: float = 0.0) -> float:
    f = _finite_float(value, default)
    return max(0.0, min(1.0, float(f)))


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _safe_now(now_ms) -> int:
    if now_ms is None or isinstance(now_ms, bool):
        return _now_ms()
    f = _finite_float(now_ms, None)
    return int(f) if f is not None else _now_ms()


def _time_bucket(hour: int) -> str:
    h = _safe_int(hour, None)
    if h is None or not (0 <= h < 24):
        return "late_night"
    if 5 <= h < 11:
        return "morning"
    if 11 <= h < 17:
        return "afternoon"
    if 17 <= h < 23:
        return "evening"
    return "late_night"


def _dim(value, confidence: float, evidence_ids: list[str], now: int, **extra) -> dict:
    if isinstance(evidence_ids, str):
        raw_ev = [evidence_ids]
    elif evidence_ids is None:
        raw_ev = []
    else:
        try:
            raw_ev = list(evidence_ids)
        except TypeError:
            raw_ev = []
    ev = []
    for x in raw_ev:
        if x is None:
            continue
        sx = str(x).strip()
        if sx:
            ev.append(sx)
    out = {
        "value": value,
        "confidence": round(_clamp01(confidence, 0.0), 3),
        "evidence_ids": ev,
        "last_updated": now,
    }
    out.update(extra)
    return out


def _presence_from_db(conn, session_id: str, now: int, hour: int) -> str:
    if hour >= 23 or hour < 7:
        return "sleep"
    row = conn.execute(
        "SELECT time FROM messages WHERE session_id=? AND role='user' AND time<=? "
        "ORDER BY time DESC LIMIT 1",
        (session_id, now),
    ).fetchone()
    if not row:
        return "idle"
    gap_min = (now - int(row["time"])) / 60000.0
    return "active" if gap_min <= 20 else "idle"


def _character_base(conn, now: int) -> dict:
    try:
        from .. import settings_store
        from ..persona import affect as _affect
        from ..persona import emotion_fsm as _fsm

        mode = str(settings_store.get("persona.style_mode", "balanced") or "balanced").strip().lower()
        temp = _affect.current_temperament()
        spec = _fsm.TEMPERAMENTS.get(mode, _fsm.TEMPERAMENTS.get("balanced", {}))
        if mode in ("cautious", "timid"):
            cid = "careful"
        elif mode in ("balanced",):
            cid = "quiet"
        else:
            cid = "playful"
        val = {
            "id": cid,
            "temperament": mode,
            "label": spec.get("label", ""),
            "emotion_fsm": spec.get("base_state", "calm"),
            "intensity": float(spec.get("base_intensity", 0.0) or 0.0),
        }
        return _dim(val, 0.8, ["settings:persona.style_mode"], now)
    except Exception:
        return _dim({"id": "quiet", "temperament": "balanced", "label": "平稳",
                     "emotion_fsm": "calm", "intensity": 0.0}, 0.4, [], now)


def _recent_3_tone(conn, session_id: str, now: int) -> dict:
    rows = conn.execute(
        "SELECT id, time FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "AND time<=? ORDER BY time DESC LIMIT 3",
        (session_id, now),
    ).fetchall()
    msg_ids = [str(r["id"]) for r in rows]
    if not msg_ids:
        return _dim({"label": None, "base_state": None}, 0.0, [], now)
    marks = ",".join("?" for _ in msg_ids)
    evs = conn.execute(
        f"SELECT id, message_id, emotion, intensity, confidence, created_at FROM affect_events "
        f"WHERE message_id IN ({marks}) ORDER BY created_at DESC LIMIT 3",
        msg_ids,
    ).fetchall()
    if evs:
        labels = [_TONE_MAP.get(str(e["emotion"] or "").lower(), str(e["emotion"] or "").lower())
                  for e in evs if e["emotion"]]
        counts: dict[str, int] = {}
        for x in labels:
            counts[x] = counts.get(x, 0) + 1
        label = max(counts, key=counts.get) if counts else None
        confs = [float(e["confidence"] or 0.6) for e in evs]
        return _dim(
            {"label": label, "counts": counts,
             "emotions": [str(e["emotion"]) for e in evs if e["emotion"]]},
            sum(confs) / len(confs) if confs else 0.5,
            [str(e["id"]) for e in evs] + msg_ids, now,
        )
    row = conn.execute(
        "SELECT fsm_state, fsm_intensity, fsm_valence FROM affect_state WHERE id='default'"
    ).fetchone()
    if row and row["fsm_state"]:
        label = _TONE_MAP.get(str(row["fsm_state"]).lower(), "calm")
        return _dim({"label": label, "base_state": row["fsm_state"]},
                    max(0.3, min(0.8, 0.4 + abs(float(row["fsm_intensity"] or 0.0)))),
                    msg_ids + ["affect_state:default"], now)
    return _dim({"label": None, "base_state": None}, 0.0, msg_ids, now)


def _scene(presence: dict, last_user_ms: int | None, now: int) -> dict:
    st = str(presence.get("state") or "active")
    if st == "sleep":
        scene = "late_night"
    elif st == "focus":
        scene = "focus"
    elif st == "quiet":
        scene = "quiet"
    elif st in ("away",):
        scene = "quiet"
    elif _safe_int(last_user_ms, None) is not None and now - _safe_int(last_user_ms, 0) <= 10 * 60 * 1000:
        scene = "chat"
    else:
        scene = "work"
    return _dim(scene, 0.85 if st not in ("idle", "active") else 0.75,
                ["presence:" + st], now, presence=st)


def _relationship_warmth(conn, session_id: str, now: int) -> dict:
    """关系温度：优先用情绪标注累积的 relationship_ledger；没有台账才退回熟悉度档位（6 档→0..1）。"""
    try:
        row = conn.execute(
            "SELECT id, warmth FROM relationship_ledger ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if row and row["warmth"] is not None:
            val = _finite_float(row["warmth"], None)
            if val is not None:
                val = max(0.0, min(1.0, val))
                return _dim(round(val, 3), 0.8, ["relationship:" + str(row["id"])], now,
                            source="relationship_ledger")
    except Exception:
        pass
    try:
        # M1：全局关系档是唯一归属，先读它（跨会话不再回落）
        prof = get_relationship_profile(conn)
        if prof:
            lvl = max(0.0, min(1.0, float(prof.get("familiarity_level") or 0) / 5.0))
            return _dim(round(lvl, 3), 0.55, ["relationship_profile:global"], now,
                        source="relationship_profile")
    except Exception:
        pass
    try:
        row = conn.execute(
            "SELECT id, to_level, day FROM familiarity_log ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if row:
            # LEVELS 共 6 档（0..5），不是 5 档；按最高档 5 归一化
            lvl = max(0.0, min(1.0, float(row["to_level"] or 0) / 5.0))
            return _dim(round(lvl, 3), 0.5, ["familiarity:" + str(row["id"])], now,
                        source="familiarity_log")
    except Exception:
        pass
    return _dim(None, 0.0, [], now)


def _boundaries(conn, session_id: str, presence_state: str, text: str = "", now: int = 0) -> dict:
    rows = []
    try:
        try:
            from . import identity
            uid, pid = identity.current()
        except Exception:
            uid, pid = "", ""
        # K630：constraints 按 (user_id, pet_id) 隔离，换宠物后旧宠物的「别提…」
        # 不能继续套到新宠物身上；空 user/pet 的旧数据行按兼容口径保留。
        rows = conn.execute(
            "SELECT id, kind, raw, value FROM constraints WHERE status='active' "
            "AND ((COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=?) "
            "     OR (COALESCE(user_id,'')='' AND COALESCE(pet_id,'')=''))",
            (uid or "", pid or ""),
        ).fetchall()
    except Exception:
        try:
            rows = conn.execute(
                "SELECT id, kind, raw, value FROM constraints WHERE status='active'"
            ).fetchall()
        except Exception:
            rows = []
    relevant = []
    for r in rows:
        raw = str(r["raw"] or "")
        kind = str(r["kind"] or "")
        # banned_word 只是用词替换（如「不要说了」），不等于「这个话题永远别提」，
        # 不能当成 dont_mention 一刀切拦掉所有主动开口。
        if kind in ("topic", "no_mention", "dont_mention") or any(
            w in raw for w in ("别提", "不要提", "别再提", "别聊", "不许提")
        ):
            relevant.append(dict(r))
    user_stopped = False
    try:
        from . import intents as _intents
        if text:
            user_stopped = bool(_intents.is_stop_command(text) or _intents.is_stop_boundary(text))
            j = _intents.judge(text) or {}
            if j.get("forget"):
                # 「别提…」类指令优先视为边界：本轮别追这个话头
                relevant.append({"id": "current_forget", "raw": text, "kind": "dont_mention"})
                if "别提" in text or "不要提" in text or "别再提" in text:
                    user_stopped = True
    except Exception:
        user_stopped = False
    quiet_mode = presence_state in ("quiet", "focus", "sleep")
    val = {
        "dont_mention": bool(relevant),
        "stopped_topic_ids": [str(r["id"]) for r in relevant],
        "quiet_mode": quiet_mode,
        "user_stopped": user_stopped,
    }
    ev = [str(r["id"]) for r in relevant]
    if quiet_mode:
        ev.append("presence:" + presence_state)
    if user_stopped:
        ev.append("text:current")
    conf = 0.9 if (relevant or user_stopped) else 0.6
    return _dim(val, conf, ev, now)


def build_snapshot(conn=None, session_id: str = "", *, query: str = "", text: str = "",
                   now_ms: int | None = None, presence: dict | None = None) -> dict:
    """构建统一 6 维用户状态快照（只读）。

    维度：time / recent_3_tone / character_base / scene / relationship_warmth / boundaries。
    没数据时保持 value=None、confidence=0、evidence_ids=[]。
    """
    if conn is None:
        from .. import db
        conn = db.get_conn()
    now = _safe_now(now_ms)
    dt = datetime.fromtimestamp(now / 1000)
    hour = dt.hour
    if not isinstance(presence, dict):
        st = _presence_from_db(conn, session_id, now, hour)
        presence = {"state": st, "hour": hour}
    last_user = conn.execute(
        "SELECT id, time, content FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "AND time<=? ORDER BY time DESC LIMIT 1",
        (session_id, now),
    ).fetchone()
    last_user_ms = _safe_int(last_user["time"], None) if last_user else None
    effective_text = text or (str(last_user["content"] or "") if last_user else "")
    since_sec = int(max(0, now - last_user_ms) / 1000) if last_user_ms is not None else None
    time_dim = _dim(_time_bucket(hour), 1.0,
                    [str(last_user["id"])] if last_user else ["clock"], now,
                    since_last_user_msg_sec=since_sec, hour=hour)
    return {
        "generated_at": now,
        "time": time_dim,
        "time_bucket": time_dim["value"],
        "since_last_user_msg_sec": since_sec,
        "recent_3_tone": _recent_3_tone(conn, session_id, now),
        "character_base": _character_base(conn, now),
        "scene": _scene(presence, last_user_ms, now),
        "relationship_warmth": _relationship_warmth(conn, session_id, now),
        "boundaries": _boundaries(conn, session_id, str(presence.get("state") or "active"), effective_text, now),
    }


def prompt_block(snapshot: dict) -> str:
    """把 6 维快照压成给主模型的一小段自然语言（不暴露数值/证据 ID，不读心）。"""
    if not isinstance(snapshot, dict):
        return ""
    lines: list[str] = []
    scene_d = _as_dict(snapshot.get("scene"))
    scene = scene_d.get("value") or ""
    scene_cn = {"late_night": "深夜", "quiet": "他在安静陪着你", "focus": "他在专注",
                "chat": "正在聊", "work": "在工作/学习", "active": "平常在线"}.get(str(scene), "")
    tone = _as_dict(snapshot.get("recent_3_tone"))
    tv = _as_dict(tone.get("value"))
    label = str(tv.get("label") or "") if _clamp01(tone.get("confidence"), 0.0) >= 0.3 else ""
    tone_cn = {"happy": "开心", "low": "低落", "angry": "生气", "anxious": "担心",
               "calm": "平静", "tired": "累"}.get(label, "")
    base = _as_dict(_as_dict(snapshot.get("character_base")).get("value"))
    base_cn = str(base.get("label") or "")
    bits = []
    if scene_cn:
        bits.append(f"此刻场景：{scene_cn}")
    if tone_cn:
        bits.append(f"他最近几句话偏{tone_cn}")
    if base_cn:
        bits.append(f"你的角色底色偏「{base_cn}」，表现幅度按这个底色来，别突然变成另一个人")
    if bits:
        lines.append("【状态参考】" + "；".join(bits) + "。")
    rw = _as_dict(snapshot.get("relationship_warmth"))
    rw_val = _finite_float(rw.get("value"), None)
    if rw_val is not None and _clamp01(rw.get("confidence"), 0.0) >= 0.4:
        v = max(0.0, min(1.0, rw_val))
        lines.append("【关系】" + ("你们已经很熟了，不用客套。" if v >= 0.7
                                   else "你们相处自然。" if v >= 0.45 else "还在慢慢熟起来，别太自来熟。"))
    b = _as_dict(_as_dict(snapshot.get("boundaries")).get("value"))
    bl = []
    if b.get("dont_mention"):
        bl.append("有他之前说过别再提的话题，这轮绕着走、别追问")
    if b.get("user_stopped"):
        bl.append("他刚叫停过，这轮别追着说")
    if b.get("quiet_mode"):
        bl.append("他现在想安静/专注，别主动打扰")
    if bl:
        lines.append("【边界】" + "；".join(bl) + "。")
    return "\n".join(lines)


def global_dimensional_depth(conn=None) -> int:
    """全局共享历史厚度：所有会话的本人正常消息 + 共同事件×5（M1 跨会话修复）。

    换宠物由调用方用 (user_id, pet_id) 做关系档隔离；桌宠本体只有一份全局聊天库。
    """
    if conn is None:
        from .. import db
        conn = db.get_conn()
    try:
        turns = conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE role='user' AND status='normal'"
        ).fetchone()["c"]
    except Exception:
        turns = 0
    try:
        events = conn.execute("SELECT COUNT(*) c FROM episodes").fetchone()["c"]
    except Exception:
        events = 0
    return int(turns + events * 5)


def get_relationship_profile(conn=None, uid: str | None = None, pid: str | None = None) -> dict | None:
    if conn is None:
        from .. import db
        conn = db.get_conn()
    if uid is None or pid is None:
        try:
            from . import identity
            uid, pid = identity.current()
        except Exception:
            uid, pid = "", ""
    try:
        row = conn.execute(
            "SELECT * FROM relationship_profile WHERE user_id=? AND pet_id=?",
            (uid or "", pid or ""),
        ).fetchone()
    except Exception:
        row = None
    return dict(row) if row else None


def ensure_relationship_profile(conn=None, uid: str | None = None, pid: str | None = None,
                               seed_level: int = 0, seed_day: str = "") -> dict:
    """唯一归属：全局关系档由 user_state 持有；familiarity 只读它。老库从 familiarity_log 迁移一次。"""
    if conn is None:
        conn = _dbmod.get_conn()
    if uid is None or pid is None:
        try:
            from . import identity
            uid, pid = identity.current()
        except Exception:
            uid, pid = "", ""
    prof = get_relationship_profile(conn, uid, pid)
    if prof:
        return prof
    # 老数据迁移：优先沿用 familiarity_log 最新档级，厚度按全局历史重算并落盘
    lv, day = int(seed_level or 0), seed_day or ""
    if not lv:
        try:
            row = conn.execute(
                "SELECT to_level, day FROM familiarity_log "
                "WHERE COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=? "
                "ORDER BY created_at DESC LIMIT 1", (uid or "", pid or ""),
            ).fetchone()
            if row:
                lv, day = int(row["to_level"] or 0), str(row["day"] or "")
        except Exception:
            pass
    depth = global_dimensional_depth(conn)
    now = _now_ms()
    with _dbmod._lock:
        conn.execute(
            "INSERT OR IGNORE INTO relationship_profile(user_id, pet_id, familiarity_level, "
            "familiarity_depth, last_eval_day, updated_at, source) VALUES(?,?,?,?,?,?,?)",
            (uid or "", pid or "", max(0, min(5, lv)), depth, day, now, "global_messages_v1"),
        )
        conn.commit()
    return get_relationship_profile(conn, uid, pid) or {
        "user_id": uid or "", "pet_id": pid or "", "familiarity_level": lv,
        "familiarity_depth": depth, "last_eval_day": day, "updated_at": now,
    }


def save_relationship_profile(conn, uid: str, pid: str, level: int, depth: int,
                              day: str) -> None:
    now = _now_ms()
    lvl = max(0, min(5, _safe_int(level, 0)))
    dep = max(0, _safe_int(depth, 0))
    day_s = "" if day is None else str(day)
    with _dbmod._lock:
        conn.execute(
            "INSERT INTO relationship_profile(user_id, pet_id, familiarity_level, familiarity_depth, "
            "last_eval_day, updated_at, source) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id, pet_id) DO UPDATE SET familiarity_level=excluded.familiarity_level, "
            "familiarity_depth=excluded.familiarity_depth, last_eval_day=excluded.last_eval_day, "
            "updated_at=excluded.updated_at",
            (uid or "", pid or "", lvl, dep, day_s, now, "global_messages_v1"),
        )
        conn.commit()


def compact(snapshot: dict) -> dict:
    """给审计日志/主动闸门用的紧凑版：只留各维 value/confidence/evidence_ids。"""
    out = {}
    for k in ("time", "recent_3_tone", "character_base", "scene", "relationship_warmth", "boundaries"):
        d = snapshot.get(k) or {}
        out[k] = {
            "value": d.get("value"),
            "confidence": d.get("confidence"),
            "evidence_ids": (d.get("evidence_ids") or [])[:3],
        }
    out["since_last_user_msg_sec"] = snapshot.get("since_last_user_msg_sec")
    return out