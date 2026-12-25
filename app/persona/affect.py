"""情绪 2.0：主回复顺带 affect JSON → 本地校验 → 持久化状态 → 下一轮情绪提示词。

设计依据：`小桌记忆系统3.0改良设计-20261217.md` 第 4.2 节（用户定调：
主模型逐句理解，自动补进情绪提示词；本地只做校验/封顶/衰减，不喂原始数值给模型）。
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from .. import db
from . import emotion_fsm

DEFAULT_KEY = "default"
HALF_LIFE_MS = 12 * 3600 * 1000  # 情绪偏离按 12h 半衰期回基线（读取时计算）

CORE_EMOTIONS = ("joy", "warm", "calm", "low", "anxious", "irritated", "hurt", "excited")
EMO_ALIASES = {
    "happy": "joy", "happiness": "joy", "开心": "joy", "高兴": "joy", "快乐": "joy",
    "喜欢": "warm", "感动": "warm", "暖": "warm", "亲昵": "warm",
    "平静": "calm", "neutral": "calm", "neutrality": "calm", "安心": "calm",
    "sad": "low", "sadness": "low", "难过": "low", "低落": "low", "伤心": "low", "委屈": "low", "疲惫": "low",
    "anxiety": "anxious", "nervous": "anxious", "焦虑": "anxious", "担心": "anxious", "紧张": "anxious", "害怕": "anxious",
    "angry": "irritated", "anger": "irritated", "生气": "irritated", "恼火": "irritated", "烦": "irritated",
    "受伤": "hurt", "心寒": "hurt", "失望": "hurt",
    "兴奋": "excited", "激动": "excited", "期待": "excited",
}
EMO_CN = {
    "joy": "开心", "warm": "暖意", "calm": "平静", "low": "低落",
    "anxious": "焦虑", "irritated": "窝火", "hurt": "受伤", "excited": "兴奋",
}
EMO_GUIDE = {
    "joy": "可以跟着轻快一点，但别抢话、别刷屏感叹号",
    "warm": "语气暖一点，接住这份亲近，但别过度渲染",
    "calm": "平稳自然，正常接话",
    "low": "慢一点、先接住情绪，不急着讲道理或打鸡血",
    "anxious": "把语气放轻、给稳定感，不催不逼",
    "irritated": "先承认他窝火有道理，不反驳不说教",
    "hurt": "先认下他的难受，不急着辩解或转移话题",
    "excited": "可以一起高兴，但别刷屏、别把话抢完",
}
CRISIS_GUIDE = "刚才的话里有危机信号：退出角色化与玩笑，先认真接住，再给可信的求助建议。"

_AFFECT_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```\s*$", re.S | re.I)
_JOKE_RE = re.compile(r"(?:开玩笑|开个玩笑|玩笑|逗你(?:呢|玩)?|逗你的|骗你的|骗你玩|不是真的)")
_SHIFT_ALIASES = {
    "normal": "", "": "", "none": "",
    "joke": "joke", "prank": "joke", "kidding": "joke", "tease": "joke",
    "reveal": "reveal", "reversal": "reveal", "reverse": "reveal", "twist": "reveal",
}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def current_temperament() -> str:
    """从当前说话风格/角色取情绪底色；读不到时回 balanced，不让异常影响聊天。"""
    try:
        from .. import settings_store
        mode = str(settings_store.get("persona.style_mode", "balanced") or "balanced").strip().lower()
        return mode if mode in emotion_fsm.TEMPERAMENTS else "balanced"
    except Exception:
        return "balanced"


def _norm_emotion(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    low = s.lower()
    if low in CORE_EMOTIONS:
        return low
    if s in CORE_EMOTIONS:
        return s
    if low in EMO_ALIASES:
        return EMO_ALIASES[low]
    if s in EMO_ALIASES:
        return EMO_ALIASES[s]
    return None


def extract_affect_block(raw: str) -> tuple[str, dict | None]:
    """从主回复尾部抓受控 affect JSON 块并从可见正文剥离。

    只有“尾部是合法 JSON 且含 affect/emotion”才会剥离；解析失败原样返回，
    绝不吞掉用户可见正文。
    """
    text = str(raw or "")
    stripped = text.rstrip()
    candidates: list[tuple[int, str]] = []

    m = _AFFECT_JSON_RE.search(stripped)
    if m:
        candidates.append((m.start(), m.group(1)))

    if stripped.endswith("}") and not candidates:
        depth = 0
        in_str = False
        esc = False
        open_idx = -1
        for i in range(len(stripped) - 1, -1, -1):
            ch = stripped[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "}":
                depth += 1
            elif ch == "{":
                depth -= 1
                if depth == 0:
                    open_idx = i
                    break
        if open_idx >= 0:
            candidates.append((open_idx, stripped[open_idx:]))

    for start, blob in candidates:
        try:
            obj = json.loads(blob)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        affect = obj.get("affect") if isinstance(obj.get("affect"), dict) else None
        if affect is None and ("emotion" in obj or "intensity" in obj):
            affect = obj
        if not isinstance(affect, dict):
            continue
        clean = stripped[:start].rstrip()
        return clean, affect
    return text, None


def _locate(span: str, *haystacks: str) -> bool:
    s = str(span or "").strip()
    if len(s) < 2:
        return False
    return any(s in (h or "") for h in haystacks if h)


def validate_affect(affect: dict, user_text: str, assistant_prev: str = "") -> dict | None:
    """校验大模型标注；不合法返回 None。"""
    if not isinstance(affect, dict):
        return None
    label = _norm_emotion(affect.get("emotion") or affect.get("label"))
    if not label:
        return None
    try:
        confidence = _clamp(affect.get("confidence", 0.7), 0.0, 1.0)
        intensity = _clamp(affect.get("intensity", 0.5), 0.0, 1.0)
        valence = _clamp(affect.get("valence", 0.0), -1.0, 1.0)
        arousal = _clamp(affect.get("arousal", 0.35), 0.0, 1.0)
        dominance = _clamp(affect.get("dominance", 0.5), 0.0, 1.0)
    except (TypeError, ValueError):
        return None

    cause = str(affect.get("cause_span") or "").strip()
    # 原因必须能在当前用户原话（或助手上一轮）里定位，否则只丢原因保留标签
    if cause and not _locate(cause, user_text, assistant_prev):
        cause = ""

    # 反转标记：主模型标 shift= joke/reveal 优先；模型没标时只对明确玩笑短句兜底
    raw_shift = str(affect.get("shift") or affect.get("event_kind") or "").strip().lower()
    shift = _SHIFT_ALIASES.get(raw_shift, "")
    if not shift and user_text and _JOKE_RE.search(user_text):
        shift = "joke"

    rdelta_raw = affect.get("relationship_delta") if isinstance(affect.get("relationship_delta"), dict) else {}
    rdelta = {
        k: round(_clamp(rdelta_raw.get(k, 0.0), -0.1, 0.1), 3)
        for k in ("warmth", "trust", "tension")
    }
    return {
        "emotion": label,
        "intensity": round(intensity, 3),
        "cause_span": cause,
        "valence": round(valence, 3),
        "arousal": round(arousal, 3),
        "dominance": round(dominance, 3),
        "relationship_delta": rdelta,
        "crisis": bool(affect.get("crisis")),
        "confidence": round(confidence, 3),
        "shift": shift,
    }


# ── 持久化状态 ────────────────────────────────────────────
def _ensure_row(conn, key: str, now: int, *, commit: bool = True) -> dict:
    row = conn.execute("SELECT * FROM affect_state WHERE id=?", (key,)).fetchone()
    if row:
        return dict(row)
    conn.execute(
        "INSERT INTO affect_state(id, valence, arousal, dominance, emotions_json, emotion_guide, "
        "baseline_valence, baseline_arousal, baseline_dominance, confidence, source, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, 0.1, 0.35, 0.5, "{}", "", 0.1, 0.35, 0.5, 0.5, "baseline", now),
    )
    if commit:
        conn.commit()
    return dict(conn.execute("SELECT * FROM affect_state WHERE id=?", (key,)).fetchone())


def _decayed_values(row: dict, now: int) -> dict:
    # K648：updated_at=0 是合法起点，不能被 `or now` 当成缺失值（会误判成刚更新、完全不衰减）
    raw_updated = row.get("updated_at")
    try:
        updated = int(raw_updated) if raw_updated is not None else int(now)
    except (TypeError, ValueError):
        updated = int(now)
    elapsed = max(0, now - updated)
    k = 0.5 ** (elapsed / HALF_LIFE_MS) if elapsed else 1.0
    return {
        "valence": float(row.get("baseline_valence", 0.1)) + (float(row.get("valence", 0.1)) - float(row.get("baseline_valence", 0.1))) * k,
        "arousal": float(row.get("baseline_arousal", 0.35)) + (float(row.get("arousal", 0.35)) - float(row.get("baseline_arousal", 0.35))) * k,
        "dominance": float(row.get("baseline_dominance", 0.5)) + (float(row.get("dominance", 0.5)) - float(row.get("baseline_dominance", 0.5))) * k,
    }


def get_state(key: str = DEFAULT_KEY, now: int | None = None, temperament: str | None = None) -> dict:
    """读取当前状态（读取时按经过时间向角色底色衰减）。"""
    # K648：now=0 / 0.0 是合法回放时间戳，不能用 `now or _now_ms()` 吞成当前时间
    now = int(now) if now is not None else _now_ms()
    temp = temperament or current_temperament()
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM affect_state WHERE id=?", (key,)).fetchone()
    if not row:
        return {}
    cur = dict(row)
    cur.update({k: round(v, 4) for k, v in _decayed_values(cur, now).items()})
    try:
        cur["emotions"] = json.loads(cur.get("emotions_json") or "{}")
    except Exception:
        cur["emotions"] = {}
    fsm_dec, _ = emotion_fsm.decay(emotion_fsm.from_row(cur), now, temperament=temp)
    cur["fsm"] = emotion_fsm.summary(fsm_dec, now, temperament=temp)
    cur["fsm_state"] = fsm_dec.get("state", "calm")
    cur["fsm_intensity"] = round(float(fsm_dec.get("intensity", 0.0) or 0.0), 4)
    cur["temperament"] = cur["fsm"].get("temperament")
    return cur


def _log_transition(conn, user_key: str, session_id: str, trs: list[dict] | dict | None,
                    affect: dict, event_id: str, now: int) -> None:
    if not trs:
        return
    items = trs if isinstance(trs, list) else [trs]
    for tr in items:
        if not tr:
            continue
        conn.execute(
            "INSERT INTO emotion_transitions(id, user_key, session_id, from_state, to_state, "
            "reason, intensity, trigger_emotion, cause_span, event_id, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, user_key, session_id or "",
                tr.get("from_state", ""), tr.get("to_state", "calm"), tr.get("reason", ""),
                round(float(tr.get("intensity", 0.0) or 0.0), 4),
                affect.get("emotion", ""), str(affect.get("cause_span", "") or "")[:200],
                event_id or "", now,
            ),
        )


def _status_line(vals: dict, emotions: dict) -> str:
    top = max(emotions, key=emotions.get) if emotions else ""
    if top and emotions.get(top, 0) >= 0.25:
        label = EMO_CN.get(top, top)
        return f"当前状态：整体偏{label}，按这个基调回应，但别把情绪说得比事实还重。"
    if vals["valence"] < -0.15:
        return "当前状态：整体略偏沉，先稳住、少开玩笑。"
    if vals["valence"] > 0.25:
        return "当前状态：整体偏轻松，可以自然接话。"
    return "当前状态：整体平稳，按平常语气回应。"


def _roll_guide(old_guide: str, sentence: str, status: str) -> str:
    summaries: list[str] = []
    for line in (old_guide or "").splitlines():
        line = line.strip()
        if line.startswith("- "):
            summaries.append(line[2:].strip())
    summaries.append(sentence)
    summaries = summaries[-3:]
    return "\n".join(["- " + s for s in summaries] + [status])


def _guide_sentence(affect: dict) -> str:
    emo = affect["emotion"]
    intensity = float(affect["intensity"])
    level = "很强烈" if intensity >= 0.75 else ("比较明显" if intensity >= 0.45 else "有一点")
    cause = affect.get("cause_span") or ""
    reason = f"，因为你刚说「{cause}」" if cause else ""
    return (
        f"刚才这句话里听出{EMO_CN[emo]}{level}{reason}；"
        f"接下来{EMO_GUIDE[emo]}。"
    )


def _log_event(conn, affect: dict, *, user_key: str, session_id: str, message_id: str,
               event_memory_id: str, trigger_text: str, source: str,
               now: int | None = None) -> str:
    eid = uuid.uuid4().hex
    src_kind = ("model_inferred" if source == "llm"
                else "rule_inferred" if source in ("rule", "local") else "user_stated")
    conn.execute(
        "INSERT INTO affect_events(id, session_id, message_id, event_memory_id, trigger_text, "
        "cause_span, emotion, intensity, valence, arousal, dominance, appraisal_json, "
        "relationship_delta_json, confidence, source, source_kind, crisis, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            eid, session_id, message_id, event_memory_id, trigger_text[:200],
            affect.get("cause_span", ""), affect["emotion"], affect["intensity"],
            affect["valence"], affect["arousal"], affect["dominance"],
            json.dumps({**(affect.get("appraisals") or {}),
                        **({"shift": affect.get("shift", "")} if affect.get("shift") else {})},
                       ensure_ascii=False),
            json.dumps(affect.get("relationship_delta") or {}, ensure_ascii=False),
            affect["confidence"], source, src_kind,
            1 if affect.get("crisis") else 0,
            int(now if now is not None else _now_ms()),
        ),
    )
    return eid


def _write_fsm(conn, user_key: str, fsm: dict) -> None:
    """把 FSM 全部列按当前 schema 写回，新增列无需到处手写 SQL。"""
    cols = emotion_fsm.to_columns(fsm)
    assign = ", ".join(f"{k}=?" for k in cols)
    conn.execute(f"UPDATE affect_state SET {assign} WHERE id=?", (*cols.values(), user_key))


def apply_affect(user_key: str, affect: dict, *, session_id: str = "", message_id: str = "",
                 event_memory_id: str = "", user_text: str = "", now: int | None = None,
                 temperament: str | None = None, source: str = "llm",
                 commit: bool = True) -> dict:
    """把已校验的 affect 应用到持久状态，并滚动情绪提示词。

    commit=False 供外层事务（如情绪反馈/经历闭环）统一提交或回滚，避免中途提前落库。
    """
    now = int(now) if now is not None else _now_ms()
    temp = temperament or current_temperament()
    conn = db.get_conn()
    if affect["confidence"] < 0.55:
        _log_event(conn, affect, user_key=user_key, session_id=session_id, message_id=message_id,
                   event_memory_id=event_memory_id, trigger_text=user_text, source=source, now=now)
        if commit:
            conn.commit()
        return {"applied": False, "reason": "low_confidence", "crisis": False}

    with db._lock:
        row = _ensure_row(conn, user_key, now, commit=commit)
        vals = _decayed_values(row, now)
        eid = _log_event(conn, affect, user_key=user_key, session_id=session_id,
                         message_id=message_id, event_memory_id=event_memory_id,
                         trigger_text=user_text, source=source, now=now)
        fsm = emotion_fsm.from_row(row)

        if affect.get("crisis"):
            # 危机短路：不改情绪数值、不进玩笑/角色化，只留安全提示
            new_fsm, fsm_tr = emotion_fsm.step(
                fsm, affect["emotion"], float(affect.get("intensity", 0.0) or 0.0),
                confidence=float(affect.get("confidence", 1.0) or 0.0), now=now,
                crisis=True, event_id=eid, cause_span=affect.get("cause_span", ""),
                temperament=temp, shift=str(affect.get("shift", "") or ""),
            )
            conn.execute(
                "UPDATE affect_state SET emotion_guide=?, confidence=?, source='crisis', "
                "cause_event_id=?, updated_at=?, last_llm_at=? WHERE id=?",
                (CRISIS_GUIDE, affect["confidence"], eid, now, now, user_key),
            )
            _write_fsm(conn, user_key, new_fsm)
            _log_transition(conn, user_key, session_id, fsm_tr, affect, eid, now)
            if commit:
                conn.commit()
            return {"applied": True, "crisis": True, "event_id": eid, "guide": CRISIS_GUIDE,
                    "fsm": emotion_fsm.summary(new_fsm, now, temperament=temp), "fsm_transitions": fsm_tr,
                    "fsm_transition": fsm_tr[-1] if fsm_tr else None, "temperament": temp}

        # 单轮每维变化封顶 ±0.15
        new_vals = {}
        for dim, lo, hi in (("valence", -1.0, 1.0), ("arousal", 0.0, 1.0), ("dominance", 0.0, 1.0)):
            delta = _clamp(float(affect[dim]) - vals[dim], -0.15, 0.15)
            new_vals[dim] = _clamp(vals[dim] + delta, lo, hi)

        try:
            old_emotions = json.loads(row.get("emotions_json") or "{}")
        except Exception:
            old_emotions = {}
        emotions = {k: float(v) * 0.5 for k, v in old_emotions.items() if float(v) * 0.5 > 0.05}
        label = affect["emotion"]
        emotions[label] = max(emotions.get(label, 0.0), float(affect["intensity"]))
        top_emotions = dict(sorted(emotions.items(), key=lambda kv: kv[1], reverse=True)[:3])

        sentence = _guide_sentence(affect)
        guide = _roll_guide(row.get("emotion_guide") or "", sentence, _status_line(new_vals, top_emotions))
        new_fsm, fsm_tr = emotion_fsm.step(
            fsm, label, float(affect.get("intensity", 0.0) or 0.0),
            confidence=float(affect.get("confidence", 1.0) or 0.0), now=now,
            event_id=eid, cause_span=affect.get("cause_span", ""),
            temperament=temp, shift=str(affect.get("shift", "") or ""),
        )
        conn.execute(
            "UPDATE affect_state SET valence=?, arousal=?, dominance=?, emotions_json=?, "
            "emotion_guide=?, confidence=?, source='llm', cause_event_id=?, updated_at=?, "
            "last_llm_at=? WHERE id=?",
            (
                round(new_vals["valence"], 4), round(new_vals["arousal"], 4),
                round(new_vals["dominance"], 4),
                json.dumps(top_emotions, ensure_ascii=False), guide,
                affect["confidence"], eid, now, now, user_key,
            ),
        )
        _write_fsm(conn, user_key, new_fsm)
        _log_transition(conn, user_key, session_id, fsm_tr, affect, eid, now)
        # M1：affect 只写 delta 到状态核（world_state 唯一真源，挂 cause_event_id）
        try:
            from ..core import world_state as _ws
            _ws.apply_delta(conn, {
                "valence": round(new_vals["valence"] - vals["valence"], 4),
                "arousal": round(new_vals["arousal"] - vals["arousal"], 4),
            }, cause_event_id=eid, cause_type="affect_event", at_ms=now, commit=commit)
        except Exception as _exc:
            _log_exc('affect.world_delta', _exc)

        # 关系台账：只按小步增量夹紧，永不展示数值
        rd = affect.get("relationship_delta") or {}
        if any(abs(float(rd.get(k, 0) or 0)) > 1e-6 for k in ("warmth", "trust", "tension")):
            led = conn.execute(
                "SELECT * FROM relationship_ledger WHERE person='user' AND topic='general'"
            ).fetchone()
            if led:
                warmth = _clamp(float(led["warmth"]) + float(rd.get("warmth", 0) or 0), 0.0, 1.0)
                trust = _clamp(float(led["trust"]) + float(rd.get("trust", 0) or 0), 0.0, 1.0)
                tension = _clamp(float(led["tension"]) + float(rd.get("tension", 0) or 0), 0.0, 1.0)
                conn.execute(
                    "UPDATE relationship_ledger SET warmth=?, trust=?, tension=?, "
                    "evidence_event_id=?, updated_at=? WHERE id=?",
                    (warmth, trust, tension, eid, now, led["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO relationship_ledger(id, person, topic, warmth, trust, tension, "
                    "evidence_event_id, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex, "user", "general",
                        _clamp(0.5 + float(rd.get("warmth", 0) or 0), 0.0, 1.0),
                        _clamp(0.5 + float(rd.get("trust", 0) or 0), 0.0, 1.0),
                        _clamp(0.0 + float(rd.get("tension", 0) or 0), 0.0, 1.0),
                        eid, now,
                    ),
                )
        if commit:
            conn.commit()
    return {"applied": True, "crisis": False, "event_id": eid, "guide": guide,
            "state": {k: round(v, 4) for k, v in new_vals.items()},
            "fsm": emotion_fsm.summary(new_fsm, now, temperament=temp), "fsm_transitions": fsm_tr,
            "fsm_transition": fsm_tr[-1] if fsm_tr else None, "temperament": temp}


def apply_reply(user_key: str, user_text: str, raw_reply: str, *, session_id: str = "",
                message_id: str = "", prev_assistant: str = "", now: int | None = None) -> dict:
    """回复后处理：剥离尾部 affect JSON → 校验 → 应用；主正文原样返回。"""
    clean, raw_affect = extract_affect_block(raw_reply)
    if raw_affect is None:
        return {"reply": clean, "affect": None, "applied": False, "crisis": False, "reason": "no_affect"}
    affect = validate_affect(raw_affect, user_text, prev_assistant)
    if affect is None:
        return {"reply": clean, "affect": None, "applied": False, "crisis": False, "reason": "invalid_affect"}
    res = apply_affect(user_key, affect, session_id=session_id, message_id=message_id,
                       user_text=user_text, now=now)
    return {"reply": clean, "affect": affect, **res}


def prompt_fragment(user_key: str = DEFAULT_KEY, now: int | None = None,
                    temperament: str | None = None) -> str:
    """给下一轮系统提示用的自然语言情绪提示词；无状态返回空串。"""
    st = get_state(user_key, now=now, temperament=temperament)
    guide = str(st.get("emotion_guide") or "").strip()
    if not guide:
        return ""
    out = "【本轮情绪提示（来自上一句的理解，自动累积）】\n" + guide
    fsm = st.get("fsm") or {}
    if fsm.get("prompt"):
        out += "\n" + str(fsm["prompt"])
    return out


# ── 本地兜底与主模型标注指令（2026-12-17 审计接线）────────────────
# 线上主链路修复：reply.generate_reply 过去从未调用 apply_reply/apply_affect，
# 导致状态机与情绪提示词在真实聊天里永不更新。这里补上：
#   1) 主模型回复按指令附带受控 affect JSON → apply_reply（首选，语义理解）；
#   2) 模型没按格式输出时，用本地规则兜底（含玩笑反转），保证链路不断。
_LOCAL_DIMS = {
    "joy": (0.60, 0.60, 0.60), "warm": (0.50, 0.35, 0.55), "calm": (0.0, 0.20, 0.50),
    "low": (-0.55, 0.20, 0.30), "anxious": (-0.30, 0.65, 0.30),
    "irritated": (-0.40, 0.70, 0.50), "hurt": (-0.55, 0.30, 0.25),
    "excited": (0.70, 0.80, 0.60),
}
# 本地兜底也小幅记关系：只有明显正/负情绪才动，宁小勿大（模型有合法 JSON 时以模型为准）
_LOCAL_REL = {
    "joy": {"warmth": 0.02, "trust": 0.01, "tension": 0.0},
    "excited": {"warmth": 0.02, "trust": 0.01, "tension": 0.0},
    "warm": {"warmth": 0.03, "trust": 0.03, "tension": 0.0},
    "hurt": {"warmth": -0.01, "trust": -0.02, "tension": 0.02},
    "irritated": {"warmth": -0.02, "trust": -0.01, "tension": 0.04},
}

AFFECT_INSTRUCTION = (
    "\n\n【情绪标注（隐藏给程序读，不是给用户看）】"
    "在回复正文全部写完后，另起一行输出一个 json 代码块，格式固定为："
    '{"affect":{"emotion":"joy|warm|calm|low|anxious|irritated|hurt|excited",'
    '"intensity":0到1,"confidence":0到1,"cause_span":"用户原话中能逐字找到的触发短语",'
    '"valence":-1到1,"arousal":0到1,"dominance":0到1,'
    '"shift":"normal|joke|reveal","crisis":false,'
    '"relationship_delta":{"warmth":0,"trust":0,"tension":0}}}。'
    "你只需依据用户这句话的真实情绪标注：开心/兴奋→joy/excited，被暖到→warm，"
    "难过/失落/累→low，不安/害怕/担心→anxious，生气/窝火→irritated，受委屈/心寒→hurt，"
    "平静或听不出明显情绪→calm（低强度、低置信）。"
    "relationship_delta 只在用户这句话直接关系到你们的关系时给小幅变化"
    "（每项 -0.1 到 0.1）：被陪伴/道谢/说信任→warmth 或 trust 给 0.02 到 0.08；"
    "明确疏远/不信任→负数；争执/冒犯→tension 给 0.02 到 0.08。"
    "普通闲聊、普通好消息（如考上、吃到好吃的）三项都给 0，不要每轮硬凑关系变化。"
    "如果用户是在开玩笑/反转（比如先说伤心的事，又说“骗你的/开玩笑的”），shift 填 joke 或 reveal，"
    "emotion 填反转后的真实情绪。cause_span 必须从用户原话里原样截取，不能自己改写。"
    "这个代码块会被程序自动剥离，用户看不到；不要在正文里提到标注这件事。"
)


def annotation_instruction() -> str:
    """给主模型的受控标注指令；不含用户数据。"""
    return AFFECT_INSTRUCTION


def local_affect(text: str, label: str = "", intensity: float = 0.0) -> dict | None:
    """主模型没给合法 affect 时的本地兜底；返回可过 validate_affect 的原始 dict。"""
    t = str(text or "")
    m = _JOKE_RE.search(t)
    if m:
        v, a, d = _LOCAL_DIMS["joy"]
        return {
            "emotion": "joy", "intensity": 0.72, "confidence": 0.80,
            "valence": v, "arousal": a, "dominance": d,
            "cause_span": m.group(0), "shift": "joke", "crisis": False,
            "relationship_delta": {"warmth": 0.02, "trust": 0.02, "tension": -0.01},
        }
    try:
        inten = float(intensity or 0.0)
    except (TypeError, ValueError):
        inten = 0.0
    emo = _norm_emotion(label)
    if not emo or inten <= 0.0:
        return None
    v, a, d = _LOCAL_DIMS.get(emo, _LOCAL_DIMS["calm"])
    return {
        "emotion": emo, "intensity": max(0.4, min(1.0, inten)), "confidence": 0.62,
        "valence": v, "arousal": a, "dominance": d,
        "cause_span": t.strip()[:40], "shift": "normal", "crisis": False,
        "relationship_delta": dict(_LOCAL_REL.get(emo, {"warmth": 0.0, "trust": 0.0, "tension": 0.0})),
    }


def apply_local_text(user_key: str, text: str, label: str = "", intensity: float = 0.0,
                     *, session_id: str = "", message_id: str = "", now: int | None = None) -> dict:
    """本地兜底应用：校验后写入状态机，返回与 apply_affect 相同形状的结果。"""
    raw = local_affect(text, label, intensity)
    if raw is None:
        return {"applied": False, "reason": "no_signal", "crisis": False}
    affect = validate_affect(raw, text)
    if affect is None:
        return {"applied": False, "reason": "invalid_local", "crisis": False}
    res = apply_affect(user_key, affect, session_id=session_id, message_id=message_id,
                       user_text=text, now=now, source="rule")
    return {**res, "affect": affect}

def reset_state(user_key: str = DEFAULT_KEY) -> None:
    conn = db.get_conn()
    with db._lock:
        conn.execute("DELETE FROM affect_state WHERE id=?", (user_key,))
        conn.execute("DELETE FROM emotion_transitions WHERE user_key=?", (user_key,))
        conn.commit()