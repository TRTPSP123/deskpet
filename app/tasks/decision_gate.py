"""主动开口薄闸门（世界模型 v0.5，影子可回放）。

顺序对应研究报告第三节：
安全回访（仍尊重安静/专注/离开/睡眠硬场域，但不被预算/冷却/忽略拦）
→ 场域硬拦截（focus/quiet/away/sleep/深夜）
→ 用户边界（别提/叫停）
→ 事件条件（到期窗口/接话 receptive/同话题重复）
→ 冷却 90 秒 → 日预算 3 → 被忽略降频 → 分数门槛 70。
每次评估无论放行还是沉默都写 `proactive_decision_audit`（features + score + reasons + posture_card）。
"""
from __future__ import annotations

import json
import time
import uuid

THRESHOLD = 70.0
# 2026-12-18 修：这里原为 COOLDOWN_MIN = 90，但 features["minutes_since_last"] 的单位是「分钟」，
# 直接比较等于 90 分钟冷却（与报告/设计口径的 90 秒差 60 倍）。改为显式秒，比较时乘 60。
COOLDOWN_SEC = 90
DAY_BUDGET = 3
IGNORED_LIMIT = 2
_ACTIVE_TRIGGERS = ("contextual", "contextual_followup", "nudge", "thought", "out_switch", "followup")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except Exception:
        return float(default)


def _int(v, default=0) -> int:
    try:
        return int(float(v))
    except Exception:
        return int(default)


def score_of(s: dict) -> float:
    return round(
        100.0 * (0.4 * (_num(s.get("importance"), 5) / 10.0)
                 + 0.3 * max(0.0, min(1.0, _num(s.get("memory_recency"), 0.5)))
                 + 0.3 * max(0.0, min(1.0, _num(s.get("confidence"), 0.8)))),
        2,
    )


def _result(speak: bool, score: float, reasons: list[str], action: str) -> dict:
    return {"allow": bool(speak), "speak": bool(speak), "score": score,
            "reasons": reasons, "reason": (reasons[0] if reasons else action),
            "action": action}


def evaluate(s: dict, *, threshold: float = THRESHOLD,
             use_cooldown: bool = True, use_budget: bool = True,
             use_ignored: bool = True, use_dont_mention: bool = True,
             use_hard_scene: bool = True, use_receptive: bool = True,
             use_repeat: bool = True, use_due_window: bool = True,
             use_reason: bool = True, use_text_guard: bool = True,
             day_budget: int = DAY_BUDGET) -> dict:
    """纯函数薄闸门；输入 features，输出 allow/reasons/score。"""
    reasons: list[str] = []
    score = score_of(s)
    presence = str(s.get("presence") or "active")
    hour = _int(s.get("hour"), 15)
    trigger = str(s.get("trigger") or s.get("rule_type") or "thought")
    late_night = bool(s.get("late_night")) or hour >= 23 or hour < 7
    safety = bool(s.get("safety")) or trigger in ("safety", "safety_followup")

    if safety:
        # M2（2026-12-19）：叫停/拒绝 24h 内即时生效，安全回访也不能绕（用户边界优先于安全覆盖）
        if use_dont_mention and s.get("user_stopped"):
            reasons.append("用户叫停/收尾")
            return _result(False, score, reasons, "safety_blocked")
        if use_hard_scene and presence in ("quiet", "focus", "away", "sleep"):
            reasons.append("场域拦截:" + presence)
            return _result(False, score, reasons, "safety_blocked")
        return _result(True, score, reasons, "safety_override")

    if use_hard_scene:
        if presence in ("quiet", "focus", "away", "sleep"):
            reasons.append("场域拦截:" + presence)
        if bool(s.get("fullscreen")) and "场域拦截:quiet" not in reasons:
            reasons.append("场域拦截:fullscreen")
        if late_night and "场域拦截:sleep" not in reasons:
            reasons.append("深夜")
    if use_dont_mention and s.get("dont_mention"):
        reasons.append("用户说过别提")
    if use_dont_mention and s.get("user_stopped"):
        reasons.append("用户叫停/收尾")
    if use_due_window and s.get("due_ok") is False:
        reasons.append("不在到期窗口")
    if use_receptive and (trigger == "contextual" or trigger in _ACTIVE_TRIGGERS) and s.get("receptive") is False:
        reasons.append("对方没在等回应")
    if use_repeat and s.get("topic_repeated"):
        reasons.append("同一话题近期提过")
    # M2（2026-12-19）：无具体理由的空洞模板问候 / 愧疚依赖话术一律拦。
    # 文本守卫只对显式提供 text 或 has_concrete_reason=False 的特征生效，不打扰旧回放。
    if use_reason and s.get("has_concrete_reason") is False and "空洞模板问候" not in reasons:
        reasons.append("空洞模板问候")
    if use_text_guard and s.get("text"):
        try:
            from . import proactive_guard as _pg
            for _vr in _pg.validate_text(str(s.get("text") or ""), s):
                if _vr not in reasons:
                    reasons.append(_vr)
        except Exception:
            pass
    if use_cooldown and s.get("minutes_since_last") is not None and _num(s.get("minutes_since_last")) * 60.0 < COOLDOWN_SEC:
        reasons.append("冷却中")
    if use_budget and _int(s.get("today_count")) >= _int(day_budget, DAY_BUDGET):
        reasons.append("今日预算用完")
    if use_ignored and _int(s.get("ignored_streak")) >= IGNORED_LIMIT and _num(s.get("importance"), 5) < 9.5:
        reasons.append("连续没被接住，降频")
    if score < threshold:
        reasons.append("分数不足:%.1f<%.0f" % (score, threshold))
    return _result(not reasons, score, reasons, "pass" if not reasons else "blocked")


def posture_card(s: dict, result: dict) -> str:
    """5+1 张姿态卡 v0 的确定性落点（先写死，跑真实反馈后再改）。"""
    if not result.get("allow"):
        if result.get("action") == "safety_blocked":
            return "别打扰"
        return "安静陪着"
    trigger = str(s.get("trigger") or s.get("rule_type") or "")
    if s.get("safety") or trigger in ("safety", "safety_followup"):
        return "安全回访"
    if s.get("correction") or s.get("contradiction"):
        return "其实在说别的"
    if s.get("ask_opinion"):
        return "征求看法"
    if s.get("ignored_streak") is not None and _int(s.get("ignored_streak")) >= IGNORED_LIMIT:
        return "收尾"
    if trigger in ("due_event", "anniversary", "greeting", "reunion", "contextual") or s.get("receptive"):
        return "继续聊"
    return "继续聊"


def record_decision(conn, *, session_id: str, rule_type: str, features: dict,
                    now_ms: int | None = None, shadow: bool = True,
                    threshold: float = THRESHOLD, extra: dict | None = None) -> dict:
    """评估并写审计；返回评估结果。用于影子回放与线上影子日志。"""
    now = int(now_ms or _now_ms())
    f = dict(features or {})
    if extra:
        f.update(extra)
    f.setdefault("hour", time.localtime(now / 1000).tm_hour)
    res = evaluate(f, threshold=threshold)
    card = posture_card(f, res)
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, "
        "posture_card, shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (uuid.uuid4().hex, session_id, rule_type, 1 if res["allow"] else 0,
         res["reason"], float(res["score"]), card, 1 if shadow else 0,
         json.dumps(f, ensure_ascii=False, sort_keys=True),
         json.dumps(res["reasons"], ensure_ascii=False), now),
    )
    return {**res, "posture_card": card, "features": f}


def _presence_for(conn, session_id: str, now_ms: int, hour: int) -> str:
    if hour >= 23 or hour < 7:
        return "sleep"
    row = conn.execute(
        "SELECT time FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "AND time<=? ORDER BY time DESC LIMIT 1",
        (session_id, now_ms),
    ).fetchone()
    if not row:
        return "idle"
    gap_min = (now_ms - int(row["time"])) / 60000.0
    if gap_min <= 20:
        return "active"
    return "idle"


def _ignored_streak(conn, session_id: str, before_ms: int | None = None) -> int:
    if before_ms is None:
        rows = conn.execute(
            "SELECT role FROM messages WHERE session_id=? AND status='normal' ORDER BY time DESC LIMIT 20",
            (session_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT role FROM messages WHERE session_id=? AND status='normal' AND time<? "
            "ORDER BY time DESC LIMIT 20",
            (session_id, int(before_ms)),
        ).fetchall()
    n = 0
    for r in rows:
        if r["role"] == "user":
            break
        if r["role"] == "proactive":
            n += 1
    return n


def _today_count(conn, session_id: str, now_ms: int) -> int:
    import datetime as _dt

    now_dt = _dt.datetime.fromtimestamp(now_ms / 1000)
    start = _dt.datetime.combine(now_dt.date(), _dt.time.min).timestamp() * 1000
    row = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
        "AND time>=? AND time<=?",
        (session_id, int(start), now_ms),
    ).fetchone()
    return int(row["c"] or 0)


def features_from_db(conn, session_id: str, rule_type: str = "thought", text: str = "",
                     now_ms: int | None = None, *, receptive: bool | None = None,
                     candidate: dict | None = None) -> dict:
    """从现有库重建影子特征；只读，不调模型。缺失字段用保守默认值。

    K298：candidate 为结构化由头卡（proactive_reason）；提供时 has_concrete_reason
    直接由候选卡的 specific 决定，并把候选摘要写进审计 features_json。
    """
    now = int(now_ms or _now_ms())
    hour = time.localtime(now / 1000).tm_hour
    presence = _presence_for(conn, session_id, now, hour)
    last_pro = conn.execute(
        "SELECT time FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
        "AND time<? ORDER BY time DESC LIMIT 1",
        (session_id, now),
    ).fetchone()
    last_user = conn.execute(
        "SELECT id, time, content FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "AND time<=? ORDER BY time DESC LIMIT 1",
        (session_id, now),
    ).fetchone()
    minutes_since_last = 9999.0
    if last_pro:
        minutes_since_last = max(0.0, (now - int(last_pro["time"])) / 60000.0)
    user_recent = bool(last_user and (now - int(last_user["time"])) <= 20 * 60 * 1000)
    trigger_map = {
        "event_due": "due_event", "due_event": "due_event",
        "anniversary": "anniversary", "daily_time": "greeting", "idle": "reunion",
        "safety_followup": "safety", "contextual_followup": "contextual",
        "two_hour_reminder": "contextual", "thought": "thought", "recall": "recall",
        # 2026-12-19 M2 校准：旧线上 context_tag（fact/nudge/new_topic 等）之前没进映射，
        # 落入默认 importance=5，真实回放全卡在 69.5<70。这里按「有具体由头」给分：
        "nudge": "nudge", "out_switch": "out_switch", "followup_1": "followup",
        "new_topic": "new_topic", "fact": "contextual", "selfstate": "selfstate",
    }
    trigger = trigger_map.get(rule_type, rule_type or "thought")
    importance_map = {
        "safety": 10, "due_event": 9, "anniversary": 8, "recall": 8,
        "thought": 7, "reunion": 7, "greeting": 6, "contextual": 6,
        "nudge": 7, "out_switch": 6, "followup": 6, "new_topic": 6, "selfstate": 6,
    }
    recency = 0.8 if user_recent else 0.4
    feats = {
        "presence": presence, "hour": hour, "trigger": trigger, "importance": importance_map.get(trigger, 5),
        "memory_recency": recency, "confidence": 0.85,
        "minutes_since_last": round(minutes_since_last, 1),
        "today_count": _today_count(conn, session_id, now),
        "ignored_streak": _ignored_streak(conn, session_id, now),
        "dont_mention": False, "user_stopped": False,
        "due_ok": True,
        "receptive": bool(user_recent if receptive is None else receptive),
        "topic_repeated": False,
        "safety": trigger == "safety",
        "fullscreen": False,
        "text_len": len(str(text or "")),
    }
    # K298：结构化由头优先：有候选卡时，由头是否具体只看候选卡（不再靠文本猜）
    if candidate is not None:
        try:
            from . import proactive_reason as _pr
            feats["has_concrete_reason"] = bool(candidate.get("specific"))
            feats["reason_candidate"] = _pr.compact(candidate)
        except Exception:
            feats["has_concrete_reason"] = bool(candidate.get("specific"))
            feats["reason_candidate"] = dict(candidate)
    else:
        # 有具体由头：带实际内容（非裸问候）或本身是到期/纪念/安全类触发（旧路径兼容）
        try:
            from . import proactive_guard as _pg
            _t = str(text or "").strip()
            _vr = _pg.validate_text(_t) if _t else []
            _has_text = bool(_t) and ("空洞模板问候" not in _vr)
            _is_candidate = trigger in ("due_event", "anniversary", "safety", "contextual", "nudge",
                                        "out_switch", "followup", "thought", "recall", "selfstate", "new_topic")
            feats["has_concrete_reason"] = bool((_has_text or (not _t and _is_candidate)))
        except Exception:
            feats["has_concrete_reason"] = bool(str(text or "").strip())
    # 统一 6 维用户状态快照（只读）：边界/关系/情绪基调一并进影子审计
    try:
        from ..core import user_state as _us
        snap = _us.build_snapshot(conn, session_id,
                                  text=str(last_user["content"] or "") if last_user else "",
                                  now_ms=now, presence={"state": presence, "hour": hour})
        b = ((snap.get("boundaries") or {}).get("value") or {})
        feats["dont_mention"] = bool(b.get("dont_mention") or feats["dont_mention"])
        feats["user_stopped"] = bool(b.get("user_stopped") or feats["user_stopped"])
        feats["user_state"] = _us.compact(snap)
    except Exception:
        pass
    return feats


def log_shadow_fire(conn, session_id: str, rule_type: str, text: str, now_ms: int | None = None,
                    candidate: dict | None = None) -> dict:
    """线上影子日志：只评估 + 落审计，绝不改变本次主动是否发出。异常由调用方吞掉。"""
    feats = features_from_db(conn, session_id, rule_type, text, now_ms, candidate=candidate)
    res = record_decision(conn, session_id=session_id, rule_type=rule_type,
                          features=feats, now_ms=now_ms, shadow=True)
    try:
        conn.commit()
    except Exception:
        pass
    return res