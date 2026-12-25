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
import math
import time
import uuid

THRESHOLD = 70.0
# 2026-12-18 修：这里原为 COOLDOWN_MIN = 90，但 features["minutes_since_last"] 的单位是「分钟」，
# 直接比较等于 90 分钟冷却（与报告/设计口径的 90 秒差 60 倍）。改为显式秒，比较时乘 60。
COOLDOWN_SEC = 90
DAY_BUDGET = 3
IGNORED_LIMIT = 2
_ACTIVE_TRIGGERS = ("contextual", "contextual_followup", "nudge", "thought", "out_switch", "followup")

# K653（SIMPL 主动时机启示）：先给「此刻是什么场景」起个人能听懂的名字，再解释闸门放行/拒绝。
# 原型不是额外门槛，只做确定性归类并写进审计，方便回看「为什么这时开口/没开口」。
SCENE_PROTOTYPE_LABELS = {
    "safety_return": "安全回访",
    "boundary_quiet": "用户边界静默",
    "fullscreen_focus": "全屏专注",
    "work_focus": "专注工作",
    "quiet_rest": "安静休息",
    "away_paused": "人不在",
    "late_night_calm": "深夜静默",
    "due_followup": "到期/纪念跟进",
    "active_chat": "正在聊",
    "idle_reunion": "空闲搭话",
    "gentle_default": "日常陪伴",
}

REASON_HUMAN = {
    "场域拦截:quiet": "安静场域，不打扰",
    "场域拦截:focus": "正在专注，不打扰",
    "场域拦截:away": "人不在，先等等",
    "场域拦截:sleep": "在休息，不打扰",
    "场域拦截:fullscreen": "全屏中，不打扰",
    "深夜": "深夜了，保持安静",
    "用户说过别提": "用户明确说过别提",
    "用户叫停/收尾": "用户叫停过，不主动开口",
    "不在到期窗口": "还没到该提醒的时间窗",
    "对方没在等回应": "对方现在没在等回应",
    "同一话题近期提过": "同一话题近期已经提过",
    "空洞模板问候": "只有空泛问候，没有具体由头",
    "冷却中": "距上次主动开口不到 90 秒",
    "今日预算用完": "今天主动开口次数已达上限",
    "连续没被接住，降频": "连续两次没被接住，自动降频",
}


def _reason_human(reason: str) -> str:
    r = str(reason or "")
    if r in REASON_HUMAN:
        return REASON_HUMAN[r]
    if r.startswith("分数不足:"):
        return "综合分数不足（" + r.split(":", 1)[1] + "）"
    if r.startswith("愧疚依赖话术:"):
        return "话术越界：" + r.split(":", 1)[1]
    if r.startswith("主动消息过长:"):
        return "主动消息太长（" + r.split(":", 1)[1] + "）"
    return r


def scene_prototype(s: dict) -> dict:
    """把当前特征归到一个可命名的情境原型（只解释现状，不改变放行结果）。"""
    s = s or {}
    if not s:
        return {"id": "gentle_default", "label": SCENE_PROTOTYPE_LABELS["gentle_default"],
                "why": "缺少场景特征，按日常陪伴兜底"}
    trigger = str(s.get("trigger") or s.get("rule_type") or "thought")
    presence = str(s.get("presence") or "active")
    hour = _int(s.get("hour"), 15)
    safety = bool(s.get("safety")) or trigger in ("safety", "safety_followup")
    late_night = bool(s.get("late_night")) or hour >= 23 or hour < 7

    if safety:
        pid, why = "safety_return", "安全/回访触发，优先确认对方状态"
    elif s.get("user_stopped") or s.get("dont_mention"):
        pid, why = "boundary_quiet", "用户说过别提或已叫停"
    elif bool(s.get("fullscreen")):
        pid, why = "fullscreen_focus", "当前处于全屏，避免盖住内容"
    elif presence == "focus":
        pid, why = "work_focus", "当前在专注工作"
    elif presence == "quiet":
        pid, why = "quiet_rest", "当前要求安静陪着"
    elif presence == "away":
        pid, why = "away_paused", "人暂时离开"
    elif late_night or presence == "sleep":
        pid, why = "late_night_calm", "深夜/休息时段"
    elif trigger in ("due_event", "anniversary"):
        pid, why = "due_followup", "到期提醒或纪念日由头"
    elif bool(s.get("receptive")):
        pid, why = "active_chat", "对方正在聊或刚给过可接的话头"
    elif s.get("receptive") is not False and trigger in (
            "contextual", "contextual_followup", "nudge", "out_switch", "followup",
            "greeting", "new_topic", "selfstate", "thought"):
        pid, why = "active_chat", "当前有可接的话题/状态由头"
    elif presence == "idle" or trigger in ("reunion", "recall"):
        pid, why = "idle_reunion", "对方空闲了一阵，适合轻轻搭一句"
    else:
        pid, why = "gentle_default", "没有特别场域信号，按日常陪伴处理"
    return {"id": pid, "label": SCENE_PROTOTYPE_LABELS.get(pid, pid), "why": why}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _num(v, default=0.0) -> float:
    """K655：坏值/布尔/NaN/±Inf 一律走缺省值，避免分值变成 nan/inf。"""
    if isinstance(v, bool):
        return float(default)
    try:
        x = float(v)
    except Exception:
        return float(default)
    if not math.isfinite(x):
        return float(default)
    return x


def _int(v, default=0) -> int:
    if isinstance(v, bool):
        return int(default)
    try:
        x = float(v)
    except Exception:
        return int(default)
    if not math.isfinite(x):
        return int(default)
    return int(x)


def _flag(v) -> bool:
    """把审计表里的 allow/shadow 兼容成布尔（SQLite 0/1、bool、'0'/'true' 等）。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0 and math.isfinite(float(v))
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return False


def _score_feature_ok(v) -> bool:
    if isinstance(v, bool) or v is None:
        return False
    try:
        return math.isfinite(float(v))
    except Exception:
        return False


def score_of(s: dict) -> float:
    if not isinstance(s, dict):
        s = {}
    return round(
        100.0 * (0.4 * (_num(s.get("importance"), 5) / 10.0)
                 + 0.3 * max(0.0, min(1.0, _num(s.get("memory_recency"), 0.5)))
                 + 0.3 * max(0.0, min(1.0, _num(s.get("confidence"), 0.8)))),
        2,
    )


def score_parts(s: dict) -> dict:
    """K654/K655：把 0–100 的分数拆成三项可解释贡献（重要度 40% / 近期度 30% / 把握 30%）。"""
    if not isinstance(s, dict):
        s = {}
    imp = 0.4 * (_num(s.get("importance"), 5) / 10.0) * 100.0
    rec = 0.3 * max(0.0, min(1.0, _num(s.get("memory_recency"), 0.5))) * 100.0
    conf = 0.3 * max(0.0, min(1.0, _num(s.get("confidence"), 0.8))) * 100.0
    return {
        "importance": round(imp, 2),
        "memory_recency": round(rec, 2),
        "confidence": round(conf, 2),
        "total": round(imp + rec + conf, 2),
    }


def _result(speak: bool, score: float, reasons: list[str], action: str,
            s: dict | None = None) -> dict:
    out = {"allow": bool(speak), "speak": bool(speak), "score": score,
           "reasons": reasons, "reason": (reasons[0] if reasons else action),
           "action": action}
    if s is not None:
        out["scene_prototype"] = scene_prototype(s)
        out["score_parts"] = score_parts(s)
    return out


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
            return _result(False, score, reasons, "safety_blocked", s)
        if use_hard_scene and presence in ("quiet", "focus", "away", "sleep"):
            reasons.append("场域拦截:" + presence)
            return _result(False, score, reasons, "safety_blocked", s)
        return _result(True, score, reasons, "safety_override", s)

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
    return _result(not reasons, score, reasons, "pass" if not reasons else "blocked", s)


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
    scene = res.get("scene_prototype") or scene_prototype(f)
    # K653：把可命名场景写进审计特征，旧行没有这三个键时读取端会现算补齐。
    f["scene_prototype"] = scene.get("id", "")
    f["scene_prototype_label"] = scene.get("label", "")
    f["scene_prototype_why"] = scene.get("why", "")
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, "
        "posture_card, shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (uuid.uuid4().hex, session_id, rule_type, 1 if res["allow"] else 0,
         res["reason"], float(res["score"]), card, 1 if shadow else 0,
         json.dumps(f, ensure_ascii=False, sort_keys=True),
         json.dumps(res["reasons"], ensure_ascii=False), now),
    )
    return {**res, "scene_prototype": scene, "posture_card": card, "features": f}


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


def _safe_json(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        val = json.loads(str(raw))
    except Exception:
        return default
    return val if isinstance(val, type(default)) else default


def _row_val(row, key: str, default=None):
    try:
        return row[key]
    except Exception:
        pass
    try:
        return row.get(key, default)
    except Exception:
        return default


def explain_audit_row(row) -> dict:
    """把一条 proactive_decision_audit 行翻译成可回看的结构化记录 + 一句大白话解释。"""
    feats_raw = _safe_json(_row_val(row, "features_json"), {})
    feats = feats_raw if isinstance(feats_raw, dict) else {}
    reasons_raw = _safe_json(_row_val(row, "reasons_json"), [])
    if isinstance(reasons_raw, list):
        reasons = [str(x) for x in reasons_raw if x is not None and not isinstance(x, (dict, list))]
    else:
        reasons = []
    allow = _flag(_row_val(row, "allow", 0))
    score = _num(_row_val(row, "score", 0.0), 0.0)
    pid = str(feats.get("scene_prototype") or "")
    label = str(feats.get("scene_prototype_label") or "")
    why = str(feats.get("scene_prototype_why") or "")
    if not pid or not label or pid not in SCENE_PROTOTYPE_LABELS:
        sc = scene_prototype(feats)
        pid, label, why = sc["id"], sc["label"], sc["why"]
    elif not why:
        why = scene_prototype(feats).get("why", "")
    posture = str(_row_val(row, "posture_card", "") or "")
    shadow = _flag(_row_val(row, "shadow", 0))
    human_reasons = [_reason_human(x) for x in reasons]
    reason_text = "；".join(human_reasons) if human_reasons else "所有闸门通过"
    decision_text = "放行" if allow else "沉默"
    tail = "（影子评估，未影响真实发送）" if shadow else ""
    explanation = (
        "场景：%s（%s）；结论：%s；原因：%s；分数 %.1f；姿态：%s%s"
        % (label, why, decision_text, reason_text, score, posture or "无", tail)
    )
    parts = None
    if feats and all(k in feats for k in ("importance", "memory_recency", "confidence")):
        if all(_score_feature_ok(feats.get(k)) for k in ("importance", "memory_recency", "confidence")):
            parts = score_parts(feats)
    return {
        "id": str(_row_val(row, "id", "") or ""),
        "session_id": str(_row_val(row, "session_id", "") or ""),
        "rule_type": str(_row_val(row, "rule_type", "") or ""),
        "created_at": _int(_row_val(row, "created_at", 0), 0),
        "allow": allow,
        "reason": str(_row_val(row, "reason", "") or ""),
        "reasons": reasons,
        "human_reasons": human_reasons,
        "score": round(score, 2),
        "score_parts": parts,
        "posture_card": posture,
        "shadow": shadow,
        "scene_prototype": pid,
        "scene_label": label,
        "scene_why": why,
        "explanation": explanation,
        "features": feats,
    }


def audit_summary(items: list[dict]) -> dict:
    """汇总当前返回审计：放行/沉默/影子条数与场景分布（坏条目跳过、坏时间不计）。"""
    rows = [x for x in (items or []) if isinstance(x, dict)]
    allow = sum(1 for x in rows if _flag(x.get("allow")))
    shadow = sum(1 for x in rows if _flag(x.get("shadow")))
    by_scene: dict[str, dict] = {}
    for x in rows:
        pid = str(x.get("scene_prototype") or "gentle_default")
        label = str(x.get("scene_label") or SCENE_PROTOTYPE_LABELS.get(pid) or pid)
        ent = by_scene.setdefault(pid, {"id": pid, "label": label, "count": 0})
        ent["count"] += 1
    scenes = sorted(by_scene.values(), key=lambda e: (-e["count"], e["id"]))
    times = [_int(x.get("created_at"), 0) for x in rows]
    times = [t for t in times if t > 0]
    return {
        "total": len(rows),
        "allow": allow,
        "deny": len(rows) - allow,
        "shadow": shadow,
        "scenes": scenes,
        "last_at": max(times) if times else 0,
    }


def _page_limit(limit) -> int:
    if isinstance(limit, bool):
        return 50
    try:
        n = int(limit)
    except Exception:
        n = 50
    return max(1, min(200, n))


def _page_offset(offset) -> int:
    if isinstance(offset, bool):
        return 0
    try:
        o = int(offset)
    except Exception:
        o = 0
    return max(0, min(1000000, o))


def list_recent_page(conn, *, limit: int = 50, offset: int = 0, session_id: str = "") -> dict:
    """K655：分页读取主动开口审计（新→旧），返回 items/limit/offset/has_more；DB 错误向上抛给 API。"""
    n = _page_limit(limit)
    off = _page_offset(offset)
    sid = str(session_id or "").strip()
    sql = (
        "SELECT id, session_id, rule_type, allow, reason, score, posture_card, shadow, "
        "features_json, reasons_json, created_at FROM proactive_decision_audit "
    )
    if sid:
        rows = conn.execute(
            sql + "WHERE session_id=? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (sid, n + 1, off),
        ).fetchall()
    else:
        rows = conn.execute(
            sql + "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (n + 1, off),
        ).fetchall()
    has_more = len(rows) > n
    rows = rows[:n]
    return {"items": [explain_audit_row(r) for r in rows], "limit": n, "offset": off, "has_more": has_more}


def list_recent(conn, *, limit: int = 50, offset: int = 0, session_id: str = "") -> list[dict]:
    """读最近的主动开口决策审计（新→旧）；坏 JSON/缺字段不炸，limit 夹在 1..200，DB 异常返回空列表。"""
    try:
        return list_recent_page(conn, limit=limit, offset=offset, session_id=session_id)["items"]
    except Exception:
        return []