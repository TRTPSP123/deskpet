"""对话情绪状态机（曲线版）：把每句话的情绪判断，变成沿闭环情绪曲线、按时间递进的状态。

设计口径（2026-12-17 用户补充）：
- 情绪不是瞬间跳变，而是**曲线递进**：下一句话判断当前该“上升 / 下降 / 转向”，
  本地状态机沿闭环曲线一步步移动，中途自然经过中间情绪；
- 八个状态首尾相接形成闭环：
      calm 平静 → warm 亲近 → joy 开心 → excited 兴奋 →
      anxious 不安 → irritated 窝火 → hurt 受伤 → low 低落 → calm 平静
  任意状态到任意状态走闭环最短路；
- 例：开心(joy) → 伤心(low) 走 joy → warm → calm → low；
      开心(joy) → 不安(anxious) 走 joy → excited → anxious；
- **变化需要时间（反神经质）**：
  1) 移动速度按“经过的秒数”累计（每秒约 0.006~0.016 个锚点 × 心情格速度），
     单轮最多前进 0.45 个锚点，所以不会一句话就跳很远；
  2) 处于非平静状态时，至少停留 25 秒（胆小/谨慎更长）才允许切到另一个状态；
  3) 长时间不聊按 3 小时半衰期（× 心情格沉降系数）回落，回到角色底色；
- **角色底色（temperament）**：
  每个角色有自己的情绪基调，不是同一套“平静”：
  - lively 活泼：底色 warm，反应更快、更外显，开心/亲近来得快；
  - cautious 谨慎：底色 calm，反应偏慢、克制、先观察，负面信号更当真；
  - timid 胆小：底色 calm，容易被惊动但退得慢，负面敏感、正面来得慢；
  - balanced 平稳 / witty 机灵 / silly 呆萌 / spicy 有脾气 也各有底色与反应系数；
  底色影响：初始状态、回落的归处、输入强度的敏感度、移动速度、停留/衰减时间。
- **大起大落快车道（事件驱动，不是随机抽风）**：
  1) 普通话语永远走上面的时间曲线；没有明确事件，一句话再重也不会瞬间跳状态；
  2) 同时满足「强度≥0.85 + 置信度≥0.80 + 能定位到原因原话 + 目标状态不同」时，
     允许走急性冲击快车道：沿闭环路线一口气走到目标态，记录 reason=acute；
  3) 模型在 affect 里标了 `shift=joke/reveal`（如“哎呀，这是个玩笑”）时，
     允许走反转快车道（reason=reappraisal）：前一段情绪的原因被推翻，
     可以直接从伤心转到开心/窝火等新目标；
  4) 大跳之后进入 90 秒（反转 45 秒）缓冲：期间普通话语不能马上把它拉回去，
     防止“一会这样一会那样”；缓冲结束再按正常曲线回落。
- 弱信号/低置信不建立新目标；危机立即回 calm + 30 分钟保护期，退出角色化走安全提示；
- 本模块只做纯函数状态转移，不碰数据库；持久化在 `app/persona/affect.py`。
"""
from __future__ import annotations

import json
from typing import Any

RING: tuple[str, ...] = (
    "calm", "warm", "joy", "excited", "anxious", "irritated", "hurt", "low",
)
STATES: tuple[str, ...] = RING
POSITIVE = frozenset({"calm", "warm", "joy", "excited"})
NEGATIVE = frozenset({"anxious", "irritated", "hurt", "low"})

STATE_CN = {
    "calm": "平静",
    "warm": "亲近",
    "joy": "开心",
    "excited": "兴奋",
    "anxious": "不安",
    "irritated": "窝火",
    "hurt": "受伤",
    "low": "低落",
}

# 锚点的连续坐标（valence -1~1, arousal 0~1），按闭环顺序排列
ANCHORS: dict[str, tuple[float, float]] = {
    "calm": (0.05, 0.30),
    "warm": (0.45, 0.32),
    "joy": (0.68, 0.52),
    "excited": (0.78, 0.86),
    "anxious": (-0.38, 0.82),
    "irritated": (-0.62, 0.78),
    "hurt": (-0.68, 0.46),
    "low": (-0.56, 0.20),
}

GUIDANCE = {
    "calm": "平稳自然，按平常语气接话",
    "warm": "语气暖一点，接住这份亲近，但别过度渲染",
    "joy": "可以跟着轻快一点，但别抢话、别刷屏感叹号",
    "excited": "可以一起高兴，但别刷屏、别把话抢完",
    "anxious": "把语气放轻、给稳定感，不催不逼",
    "irritated": "先承认他窝火有道理，不反驳不说教",
    "hurt": "先认下他的难受，不急着辩解或转移话题",
    "low": "慢一点，先接住，不急着讲道理或打鸡血",
}

COMPAT_LABEL = {
    "calm": "calm",
    "warm": "happy", "joy": "happy", "excited": "happy",
    "low": "low", "hurt": "low",
    "anxious": "anxious",
    "irritated": "angry",
}

# ── 角色情绪底色（temperament） ────────────────────────────
# base_state / base_intensity：平时待在哪、带多少底噪
# reactivity：对情绪强度的整体接收倍数
# positivity / negativity：对正/负情绪的选择性敏感
# speed：沿情绪曲线移动的速度倍数
# settle：停留/衰减的时间倍数（越大越慢、越不容易大起大落）
# express：提示词里的外显程度建议（只影响语气提示，不直接改数值）
TEMPERAMENTS: dict[str, dict] = {
    "balanced": {
        "label": "平稳", "base_state": "calm", "base_intensity": 0.0,
        "reactivity": 1.0, "positivity": 1.0, "negativity": 1.0,
        "speed": 1.0, "settle": 1.0, "express": 1.0,
        "note": "情绪底色平静，来得不快不慢，起伏有数",
    },
    "lively": {
        "label": "活泼", "base_state": "warm", "base_intensity": 0.16,
        "reactivity": 1.12, "positivity": 1.12, "negativity": 0.78,
        "speed": 1.18, "settle": 0.9, "express": 1.15,
        "note": "底色偏暖偏活泼，开心和亲近来得快，情绪写在脸上但不记仇",
    },
    "cautious": {
        "label": "谨慎", "base_state": "calm", "base_intensity": 0.0,
        "reactivity": 0.92, "positivity": 0.85, "negativity": 1.12,
        "speed": 0.82, "settle": 1.15, "express": 0.82,
        "note": "底色安静克制，先观察再靠近，不轻易外露，负面信号更当真",
    },
    "timid": {
        "label": "胆小", "base_state": "calm", "base_intensity": 0.0,
        "reactivity": 1.22, "positivity": 0.80, "negativity": 1.22,
        "speed": 0.90, "settle": 1.40, "express": 0.85,
        "note": "底色安静易惊，一点风吹草动就起伏，退回去却比别人慢",
    },
    "witty": {
        "label": "机灵", "base_state": "warm", "base_intensity": 0.12,
        "reactivity": 1.08, "positivity": 1.08, "negativity": 1.0,
        "speed": 1.12, "settle": 0.95, "express": 1.12,
        "note": "底色偏亲近机敏，情绪反应利落，嘴上快但心里有数",
    },
    "silly": {
        "label": "呆萌", "base_state": "warm", "base_intensity": 0.16,
        "reactivity": 1.05, "positivity": 1.10, "negativity": 0.90,
        "speed": 0.95, "settle": 1.05, "express": 1.05,
        "note": "底色偏暖偏慢热，开心和亲近是常态，负面情绪不常挂脸上",
    },
    "spicy": {
        "label": "有脾气", "base_state": "calm", "base_intensity": 0.05,
        "reactivity": 1.15, "positivity": 0.92, "negativity": 1.18,
        "speed": 1.08, "settle": 1.10, "express": 1.10,
        "note": "底色偏冷静但有棱角，好恶分明，被冒犯时窝火来得直接",
    },
}

FSM_HALF_LIFE_MS = 3 * 3600 * 1000
CRISIS_MS = 30 * 60 * 1000

ENTER_MIN = 0.45
MIN_CONFIDENCE = 0.55
DECAY_FLOOR = 0.18
MAX_INT_STEP = 0.20
MAX_STEP = 0.45                # 单轮最多前进 0.45 个锚点，不会一句话跳一个状态
MIN_DWELL_MS = 25 * 1000       # 非底色状态最短停留 25 秒（× 心情格 settle），期间不切到别的状态
RATE_BASE = 0.006              # 每秒最少前进（锚点/秒）
RATE_GAIN = 0.010              # 每秒随强度增加（intensity=1 时 0.016/秒）
REINFORCE_BONUS = 0.04
ACUTE_INTENSITY = 0.85         # 急性冲击：原始强度门槛
ACUTE_CONFIDENCE = 0.80        # 急性冲击：置信度门槛
ACUTE_REVERSAL_INTENSITY = 0.92     # 缓冲期内再翻面需要更强
ACUTE_REVERSAL_CONFIDENCE = 0.85
POST_SHOCK_MS = 90 * 1000      # 急性冲击后的缓冲期
REAPPRAISAL_LOCK_MS = 45 * 1000  # 玩笑/真相反转后的缓冲期

FSM_COLUMNS = (
    ("fsm_state", "TEXT DEFAULT 'calm'"),
    ("fsm_intensity", "REAL DEFAULT 0.0"),
    ("fsm_since", "INTEGER DEFAULT 0"),
    ("fsm_prev", "TEXT DEFAULT ''"),
    ("fsm_candidate", "TEXT DEFAULT ''"),
    ("fsm_candidate_hits", "INTEGER DEFAULT 0"),
    ("fsm_candidate_intensity", "REAL DEFAULT 0.0"),
    ("fsm_last_event_at", "INTEGER DEFAULT 0"),
    ("fsm_crisis_until", "INTEGER DEFAULT 0"),
    ("fsm_transitions", "INTEGER DEFAULT 0"),
    ("fsm_target", "TEXT DEFAULT 'calm'"),
    ("fsm_route", "TEXT DEFAULT '[]'"),
    ("fsm_route_pos", "REAL DEFAULT 0.0"),
    ("fsm_direction", "TEXT DEFAULT 'steady'"),
    ("fsm_valence", "REAL DEFAULT 0.05"),
    ("fsm_arousal", "REAL DEFAULT 0.30"),
    ("fsm_acute_until", "INTEGER DEFAULT 0"),
)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _idx(state: str) -> int:
    try:
        return RING.index(state)
    except ValueError:
        return 0


def get_temperament(spec: Any = None) -> dict:
    """把模式名 / 字典 / None 规整成一份完整的心情格配置。"""
    base = dict(TEMPERAMENTS["balanced"])
    if isinstance(spec, dict):
        base.update({k: v for k, v in spec.items() if v is not None})
        if base.get("base_state") not in STATES:
            base["base_state"] = "calm"
        for k in ("base_intensity", "reactivity", "positivity", "negativity", "speed", "settle", "express"):
            try:
                base[k] = float(base.get(k, 1.0 if k != "base_intensity" else 0.0))
            except (TypeError, ValueError):
                base[k] = 0.0 if k == "base_intensity" else 1.0
        base["base_intensity"] = _clamp(base["base_intensity"], 0.0, 0.5)
        base["reactivity"] = _clamp(base["reactivity"], 0.5, 1.6)
        base["positivity"] = _clamp(base["positivity"], 0.5, 1.6)
        base["negativity"] = _clamp(base["negativity"], 0.5, 1.6)
        base["speed"] = _clamp(base["speed"], 0.5, 1.8)
        base["settle"] = _clamp(base["settle"], 0.6, 2.0)
        base["express"] = _clamp(base["express"], 0.5, 1.5)
        base.setdefault("label", "自定义")
        base.setdefault("note", "自定义情绪底色")
        return base
    key = str(spec or "balanced").strip().lower()
    if key in TEMPERAMENTS:
        out = dict(TEMPERAMENTS[key])
        out["key"] = key
        return out
    out = dict(TEMPERAMENTS["balanced"])
    out["key"] = "balanced"
    return out


def initial_state(now: int = 0, temperament: Any = None) -> dict:
    t = get_temperament(temperament)
    base = t["base_state"]
    return {
        "state": base,
        "intensity": float(t["base_intensity"]),
        "since": int(now or 0),
        "prev": "",
        "candidate": "",
        "candidate_hits": 0,
        "candidate_intensity": 0.0,
        "last_event_at": int(now or 0),
        "crisis_until": 0,
        "acute_until": 0,
        "transitions": 0,
        "target": base,
        "route": [base],
        "route_pos": 0.0,
        "direction": "steady",
        "valence": ANCHORS[base][0],
        "arousal": ANCHORS[base][1],
    }


def from_row(row: Any) -> dict:
    """从 affect_state 行（dict 或 sqlite Row）还原状态；缺列给默认值。"""
    try:
        d = dict(row)
    except Exception:
        d = {}

    def _get(key: str, default: Any = None) -> Any:
        return d.get(key, default)

    st = initial_state(int(_get("fsm_since", 0) or 0))
    state = str(_get("fsm_state", "calm") or "calm")
    st["state"] = state if state in STATES else "calm"
    st["intensity"] = _clamp(_get("fsm_intensity", 0.0) or 0.0, 0.0, 1.0)
    st["prev"] = str(_get("fsm_prev", "") or "")
    cand = str(_get("fsm_candidate", "") or "")
    st["candidate"] = cand if cand in STATES else ""
    st["candidate_hits"] = int(_get("fsm_candidate_hits", 0) or 0)
    st["candidate_intensity"] = _clamp(_get("fsm_candidate_intensity", 0.0) or 0.0, 0.0, 1.0)
    st["last_event_at"] = int(_get("fsm_last_event_at", 0) or 0)
    st["crisis_until"] = int(_get("fsm_crisis_until", 0) or 0)
    st["acute_until"] = int(_get("fsm_acute_until", 0) or 0)
    st["transitions"] = int(_get("fsm_transitions", 0) or 0)

    target = str(_get("fsm_target", st["state"]) or st["state"])
    st["target"] = target if target in STATES else st["state"]
    try:
        route = json.loads(_get("fsm_route", "[]") or "[]")
        if not isinstance(route, list):
            route = []
        route = [s for s in route if s in STATES]
    except Exception:
        route = []
    st["route"] = route or [st["state"]]
    st["route_pos"] = _clamp(_get("fsm_route_pos", 0.0) or 0.0, 0.0, max(0, len(st["route"]) - 1))
    direction = str(_get("fsm_direction", "steady") or "steady")
    st["direction"] = direction if direction in ("rising", "falling", "shifting", "steady", "shock") else "steady"
    if st["route"] == [st["state"]] and st["route_pos"] <= 0.0:
        st["valence"], st["arousal"] = ANCHORS.get(st["state"], ANCHORS["calm"])
    else:
        v_raw = _get("fsm_valence", ANCHORS[st["state"]][0])
        a_raw = _get("fsm_arousal", ANCHORS[st["state"]][1])
        st["valence"] = _clamp(0.0 if v_raw is None else float(v_raw), -1.0, 1.0)
        st["arousal"] = _clamp(0.0 if a_raw is None else float(a_raw), 0.0, 1.0)
    return st


def to_columns(st: dict) -> dict:
    """状态 → affect_state 列字典（给 UPDATE 用）。"""
    return {
        "fsm_state": st.get("state", "calm"),
        "fsm_intensity": round(float(st.get("intensity", 0.0) or 0.0), 4),
        "fsm_since": int(st.get("since", 0) or 0),
        "fsm_prev": str(st.get("prev", "") or ""),
        "fsm_candidate": str(st.get("candidate", "") or ""),
        "fsm_candidate_hits": int(st.get("candidate_hits", 0) or 0),
        "fsm_candidate_intensity": round(float(st.get("candidate_intensity", 0.0) or 0.0), 4),
        "fsm_last_event_at": int(st.get("last_event_at", 0) or 0),
        "fsm_crisis_until": int(st.get("crisis_until", 0) or 0),
        "fsm_transitions": int(st.get("transitions", 0) or 0),
        "fsm_target": str(st.get("target", "calm") or "calm"),
        "fsm_route": json.dumps(st.get("route") or ["calm"], ensure_ascii=False),
        "fsm_route_pos": round(float(st.get("route_pos", 0.0) or 0.0), 4),
        "fsm_direction": str(st.get("direction", "steady") or "steady"),
        "fsm_valence": round(0.0 if st.get("valence") is None else float(st.get("valence")), 4),
        "fsm_arousal": round(float(ANCHORS["calm"][1]) if st.get("arousal") is None
                             else float(st.get("arousal")), 4),
        "fsm_acute_until": int(st.get("acute_until", 0) or 0),
    }


def _transition(old: str, new: str, reason: str, intensity: float, **extra: Any) -> dict:
    tr = {
        "from_state": old,
        "to_state": new,
        "reason": reason,
        "intensity": round(float(intensity or 0.0), 3),
    }
    tr.update(extra)
    return tr


def route_between(start: str, target: str) -> list[str]:
    """闭环最短路：返回含起终点的状态列表。"""
    if start == target:
        return [start]
    a, b = _idx(start), _idx(target)
    fwd = (b - a) % len(RING)
    back = (a - b) % len(RING)
    step = 1 if fwd <= back else -1
    hops = fwd if step == 1 else back
    return [RING[(a + step * k) % len(RING)] for k in range(hops + 1)]


def _catmull(p0: float, p1: float, p2: float, p3: float, t: float) -> float:
    return 0.5 * (
        (2 * p1)
        + (-p0 + p2) * t
        + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t * t
        + (-p0 + 3 * p1 - 3 * p2 + p3) * t * t * t
    )


def sample_curve(route: list[str], pos: float) -> tuple[float, float]:
    """沿 route（闭环上连续的一段）读连续 valence/arousal，Catmull-Rom 平滑。"""
    if not route:
        return ANCHORS["calm"]
    hops = len(route) - 1
    if hops <= 0:
        return ANCHORS.get(route[0], ANCHORS["calm"])
    pos = _clamp(pos, 0.0, float(hops))
    seg = min(hops - 1, int(pos))
    t = pos - seg
    start_idx = _idx(route[0])
    if hops > 1:
        direction = 1 if ((_idx(route[1]) - start_idx) % len(RING)) == 1 else -1
    else:
        diff = (_idx(route[-1]) - start_idx) % len(RING)
        direction = 1 if diff == 1 else -1
    i0 = _idx(route[seg])
    p0 = ANCHORS[RING[(i0 - direction) % len(RING)]]
    p1 = ANCHORS[route[seg]]
    p2 = ANCHORS[route[seg + 1]]
    p3 = ANCHORS[RING[(_idx(route[seg + 1]) + direction) % len(RING)]]
    v = _catmull(p0[0], p1[0], p2[0], p3[0], t)
    a = _catmull(p0[1], p1[1], p2[1], p3[1], t)
    return round(_clamp(v, -1.0, 1.0), 4), round(_clamp(a, 0.0, 1.0), 4)


def _move_intensity(cur: float, target: float) -> float:
    delta = _clamp(target - cur, -MAX_INT_STEP, MAX_INT_STEP)
    return round(_clamp(cur + delta, 0.0, 1.0), 4)


def _direction_of(target: str, cur_state: str, cur_int: float, target_int: float) -> str:
    if target == cur_state:
        if target_int > cur_int + 0.05:
            return "rising"
        if target_int < cur_int - 0.05:
            return "falling"
        return "steady"
    if target_int > cur_int + 0.08:
        return "rising"
    if target_int < cur_int - 0.08:
        return "falling"
    return "shifting"


def _reset_baseline(st: dict, t: dict) -> None:
    base = t["base_state"]
    st["state"] = base
    st["target"] = base
    st["route"] = [base]
    st["route_pos"] = 0.0
    st["intensity"] = float(t["base_intensity"])
    st["valence"], st["arousal"] = ANCHORS[base]
    st["acute_until"] = 0


def _reset_calm(st: dict) -> None:
    st["state"] = "calm"
    st["target"] = "calm"
    st["route"] = ["calm"]
    st["route_pos"] = 0.0
    st["intensity"] = 0.0
    st["valence"], st["arousal"] = ANCHORS["calm"]
    st["acute_until"] = 0


def _decay_inplace(st: dict, now: int, t: dict | None = None) -> dict | None:
    """按经过时间衰减；回到底色时返回一条过渡记录。"""
    t = t or get_temperament(None)
    base = t["base_state"]
    base_int = float(t["base_intensity"])
    crisis_until = int(st.get("crisis_until", 0) or 0)
    if crisis_until:
        if now < crisis_until:
            _reset_calm(st)
            return None
        st["crisis_until"] = 0
        _reset_baseline(st, t)
        st["prev"] = ""
        st["since"] = now
        st["last_event_at"] = now
        st["direction"] = "falling"
        st["transitions"] = int(st.get("transitions", 0) or 0) + 1
        return _transition("crisis", base, "crisis_expired", base_int)

    if st.get("acute_until") and now >= int(st.get("acute_until", 0) or 0):
        st["acute_until"] = 0

    state = st.get("state", base)
    if state == base and float(st.get("intensity", 0.0) or 0.0) <= base_int + 0.02:
        st["intensity"] = base_int
        st["acute_until"] = 0
        return None
    last = int(st.get("last_event_at", 0) or st.get("since", 0) or now)
    elapsed = max(0, now - last)
    if elapsed <= 0:
        return None
    half = FSM_HALF_LIFE_MS * max(0.6, float(t.get("settle", 1.0) or 1.0))
    k = 0.5 ** (elapsed / half)
    cur_int = float(st.get("intensity", 0.0) or 0.0)
    new_int = base_int + (cur_int - base_int) * k
    if state == base:
        # 已在底色：强度只回到底噪，不切状态
        st["intensity"] = round(max(base_int, new_int), 4)
        return None
    if new_int < max(DECAY_FLOOR, base_int + 0.05):
        old = state
        _reset_baseline(st, t)
        st["prev"] = old
        st["since"] = now
        st["last_event_at"] = now
        st["direction"] = "falling"
        st["transitions"] = int(st.get("transitions", 0) or 0) + 1
        return _transition(old, base, "decay", new_int)
    st["intensity"] = round(new_int, 4)
    return None


def decay(state: dict, now: int, temperament: Any = None) -> tuple[dict, dict | None]:
    """纯函数版衰减：返回 (新状态, 过渡或 None)。"""
    t = get_temperament(temperament)
    st = dict(state or initial_state(now, t))
    tr = _decay_inplace(st, now, t)
    return st, tr


def step(state: dict, emotion: str, intensity: float, confidence: float = 1.0,
         now: int = 0, crisis: bool = False, event_id: str = "",
         cause_span: str = "", temperament: Any = None,
         shift: str = "") -> tuple[dict, list[dict]]:
    """纯函数一步转移：按经过时间沿闭环曲线前进，并给出上升/下降/转向判断。

    `shift`: 由 affect 标注的事件类型（`joke`/`reveal` 表示前一段原因被玩笑/真相推翻，
    可走反转快车道；空或其他值按普通/急性冲击处理）。

    返回 `(新状态, 过渡记录列表)`；过渡记录在状态标签真正变化/危机/衰减时产生。
    """
    t = get_temperament(temperament)
    base = t["base_state"]
    base_int = float(t["base_intensity"])
    st = dict(state or initial_state(now, t))
    now = int(now or 0)
    trs: list[dict] = []
    decay_tr = _decay_inplace(st, now, t)
    if decay_tr:
        trs.append(decay_tr)
    old_state = st.get("state", "calm")

    if crisis:
        had_crisis = bool(int(st.get("crisis_until", 0) or 0) > now)
        _reset_calm(st)
        st["prev"] = old_state if old_state != "calm" else st.get("prev", "")
        st["since"] = now
        st["last_event_at"] = now
        st["direction"] = "falling"
        st["crisis_until"] = now + CRISIS_MS
        if had_crisis and old_state == "calm":
            return st, trs
        st["transitions"] = int(st.get("transitions", 0) or 0) + 1
        trs.append(_transition(old_state, "calm", "crisis_override", 0.0,
                               event_id=event_id, cause_span=cause_span))
        return st, trs

    if confidence < MIN_CONFIDENCE or emotion not in STATES:
        return st, trs

    raw_int = _clamp(intensity, 0.0, 1.0)

    # 角色底色选择性敏感：正/负向情绪按心情格放大或缩小
    if emotion in POSITIVE and emotion != "calm":
        adj = raw_int * float(t["reactivity"]) * float(t["positivity"])
    elif emotion in NEGATIVE:
        adj = raw_int * float(t["reactivity"]) * float(t["negativity"])
    else:
        adj = raw_int * float(t["reactivity"])
    adj = _clamp(adj, 0.0, 1.0)

    cur_state = st.get("state", "calm")
    cur_int = float(st.get("intensity", 0.0) or 0.0)
    cur_target = st.get("target", cur_state)
    last_event = int(st.get("last_event_at", 0) or 0)
    dt_s = max(0.0, (now - last_event) / 1000.0) if last_event else 30.0
    st["last_event_at"] = now

    # 弱信号：不建立新目标，只记录方向
    if adj < ENTER_MIN and emotion != "calm":
        st["direction"] = _direction_of(emotion, cur_state, cur_int, adj)
        return st, trs

    # calm 对角色意味着“回到自己的底色”
    req_state = base if emotion == "calm" else emotion
    if emotion == "calm":
        target_int = max(base_int, raw_int * 0.25)
    else:
        target_int = adj
    new_target = req_state if req_state != cur_state else cur_state
    st["direction"] = _direction_of(new_target, cur_state, cur_int, target_int)

    shift_norm = str(shift or "").strip().lower()
    is_reappraisal = shift_norm in ("joke", "reveal", "reversal")
    acute_active_before = bool(int(st.get("acute_until", 0) or 0) > now)
    strong_event = bool(
        raw_int >= ACUTE_INTENSITY and confidence >= ACUTE_CONFIDENCE
        and bool(str(cause_span or "").strip()) and new_target != cur_state
    )
    if acute_active_before and strong_event:
        # 缓冲期内再翻面，需要更明确的强信号，防来回横跳
        strong_event = bool(raw_int >= ACUTE_REVERSAL_INTENSITY
                            and confidence >= ACUTE_REVERSAL_CONFIDENCE)
    acute = bool(new_target != cur_state and (is_reappraisal or strong_event))

    # 大起大落后的缓冲期：普通话语不能立刻把它拉回去，只轻轻改强度和方向
    if acute_active_before and not acute and new_target != cur_state:
        st["direction"] = _direction_of(new_target, cur_state, cur_int, target_int)
        st["intensity"] = _move_intensity(cur_int, target_int)
        st["target"] = new_target
        return st, trs

    # 与旧路线同目标：继续沿旧路线走，不重置进度；快车道总是重新走最短路
    same_route = bool(
        (not acute) and st.get("route") and new_target == cur_target
        and new_target != cur_state and st.get("route")[-1] == new_target
        and len(st.get("route") or []) > 1
    )

    if acute:
        route = route_between(cur_state, new_target)
        base_pos = 0.0
    elif same_route:
        route = list(st.get("route") or [cur_state])
        base_pos = float(st.get("route_pos", 0.0) or 0.0)
    elif new_target == cur_state:
        route = [cur_state]
        base_pos = 0.0
    else:
        route = route_between(cur_state, new_target)
        base_pos = 0.0

    hops = len(route) - 1

    # 快车道：沿闭环路线直接走到目标，再进入缓冲期
    if acute and hops > 0:
        new_int = round(target_int, 4)
        lock = REAPPRAISAL_LOCK_MS if is_reappraisal else POST_SHOCK_MS
        st["state"] = new_target
        st["target"] = new_target
        st["route"] = [new_target]
        st["route_pos"] = 0.0
        st["intensity"] = new_int
        st["valence"], st["arousal"] = ANCHORS.get(new_target, ANCHORS["calm"])
        st["direction"] = "shock"
        st["acute_until"] = now + lock
        st["prev"] = old_state
        st["since"] = now
        st["transitions"] = int(st.get("transitions", 0) or 0) + 1
        trs.append(_transition(
            old_state, new_target,
            "reappraisal" if is_reappraisal else "acute",
            new_int, event_id=event_id, cause_span=cause_span,
            direction="shock", target=new_target, route=route,
            route_pos=float(hops), shift=shift_norm,
        ))
        return st, trs

    new_int = _move_intensity(cur_int, target_int)
    if new_target == cur_state and cur_state != "calm":
        if target_int >= cur_int:
            new_int = round(min(1.0, max(new_int, cur_int) + REINFORCE_BONUS), 4)
    elif cur_state == base and new_target == base:
        new_int = round(max(base_int, min(1.0, new_int)), 4) if base != "calm" else base_int

    if hops <= 0:
        st["state"] = cur_state
        st["target"] = new_target
        st["route"] = [cur_state]
        st["route_pos"] = 0.0
        st["intensity"] = base_int if cur_state == "calm" else new_int
        st["valence"], st["arousal"] = ANCHORS.get(cur_state, ANCHORS["calm"])
        return st, trs

    # 时间驱动：每秒按强度速率 × 心情格速度前进，单轮封顶 MAX_STEP
    rate = (RATE_BASE + RATE_GAIN * max(target_int, 0.0)) * float(t["speed"])
    advance = min(MAX_STEP, dt_s * rate)
    if advance <= 0:
        advance = min(MAX_STEP, 1.0 * rate)
    pos = _clamp(base_pos + advance, 0.0, float(hops))

    # 反神经质：非底色状态在最短停留时间内不切到另一个状态，只允许沿曲线靠到边界前
    dwell_ms = MIN_DWELL_MS * float(t["settle"])
    dwell_left = dwell_ms - max(0, now - int(st.get("since", 0) or 0))
    if old_state != base and dwell_left > 0:
        cur_idx_round = int(base_pos + 0.5)
        boundary = cur_idx_round + 0.49
        pos = min(pos, boundary)
    # 从底色出发的第一段也至少用两拍的时间：单次移动不超过 0.45
    if old_state == base and pos > 0.45 and dt_s < 1.0:
        pos = 0.45

    label_idx = min(hops, int(pos + 0.5))
    new_state = route[label_idx]
    v, a = sample_curve(route, pos)
    st["target"] = new_target
    st["route"] = route
    st["route_pos"] = round(pos, 4)
    st["valence"] = v
    st["arousal"] = a
    st["intensity"] = new_int

    if pos >= hops:
        st["state"] = new_target
        st["route"] = [new_target]
        st["route_pos"] = 0.0
        st["valence"], st["arousal"] = ANCHORS.get(new_target, ANCHORS["calm"])
    else:
        st["state"] = new_state

    if st["state"] != old_state:
        st["prev"] = old_state
        st["since"] = now
        st["transitions"] = int(st.get("transitions", 0) or 0) + 1
        trs.append(_transition(old_state, st["state"], "curve_step", st["intensity"],
                               event_id=event_id, cause_span=cause_span,
                               direction=st["direction"], target=new_target,
                               route=route, route_pos=st["route_pos"]))
    return st, trs


def _age_text(since: int, now: int) -> str:
    if not since or since <= 0:
        return "刚进入"
    sec = max(0, (now - since) // 1000)
    if sec < 60:
        return "刚进入"
    if sec < 3600:
        return f"已持续 {sec // 60} 分钟"
    if sec < 86400:
        return f"已持续 {sec // 3600} 小时"
    return f"已持续 {sec // 86400} 天"


def intensity_word(state: str, intensity: float, base_state: str = "calm",
                   base_intensity: float = 0.0) -> str:
    if state == base_state and intensity <= base_intensity + 0.03:
        return "角色底色"
    if state == "calm":
        return "平稳"
    if intensity >= 0.60:
        return "很强烈"
    if intensity >= 0.35:
        return "比较明显"
    return "一点点"


_TREND_TEXT = {
    "rising": "这句话让情绪在往上走：可以跟着接住，但别拱火、别把强度一下推满。",
    "falling": "这句话让情绪在往下落/往平稳走：顺着台阶慢慢收，别突然跳回轻松。",
    "shifting": "情绪正在换方向：别一下跳过去，用中间的状态自然过渡。",
    "steady": "情绪强度基本平稳，保持当前基调即可。",
    "shock": "刚才的事把情绪猛地推到了另一边：先承认这个反应，但说完就稳住，别连着翻来翻去。",
}


def summary(state: dict, now: int = 0, temperament: Any = None) -> dict:
    """给接口 / 提示词用的可读摘要。"""
    t = get_temperament(temperament)
    base = t["base_state"]
    base_int = float(t["base_intensity"])
    st = dict(state or initial_state(now, t))
    crisis = bool(int(st.get("crisis_until", 0) or 0) > now)
    acute_active = bool((not crisis) and int(st.get("acute_until", 0) or 0) > now)
    eff = "crisis" if crisis else st.get("state", base)
    if eff not in STATES and eff != "crisis":
        eff = base
    direction = st.get("direction", "steady")
    temper_line = f"角色情绪底色：{t['label']}（{t['note']}）。"
    if crisis:
        prompt = ("【情绪状态机 · 安全保护】刚刚有危机信号：这一轮退出角色化与玩笑，"
                  "先认真接住，再给可信的求助建议。")
        label = "安全保护"
        guidance = "退出角色化，先接住人，再给可信求助建议"
        word = "需要认真对待"
    else:
        label = STATE_CN.get(eff, eff)
        intensity_word_v = intensity_word(eff, float(st.get("intensity", 0.0) or 0.0), base, base_int)
        word = intensity_word_v
        guidance = GUIDANCE.get(eff, GUIDANCE["calm"])
        trend = _TREND_TEXT.get(direction, _TREND_TEXT["steady"])
        target = st.get("target", eff)
        route = st.get("route") or [eff]
        if acute_active and not (eff == base and float(st.get("intensity", 0.0) or 0.0) <= base_int + 0.03):
            prompt = (
                f"【情绪状态机 · 急性冲击后缓冲】{label}（{intensity_word_v}，"
                f"{_age_text(int(st.get('since', 0) or 0), now)}）。{temper_line}"
                "刚才发生了突然的反转或大事，这一轮先按这个基调接住，不要还停在上一段情绪里，"
                f"也别马上又跳回去；缓冲结束后再按正常曲线慢慢回落。语气上：{guidance}。{trend} "
                "这是对话此刻的情绪气候，不是给用户贴诊断。"
            )
        elif eff == base and float(st.get("intensity", 0.0) or 0.0) <= base_int + 0.03:
            prompt = (
                f"【情绪状态机 · 当前基调】{STATE_CN.get(base, base)}（角色底色，{t['label']}）。"
                f"{temper_line}按自己的底色自然接话，不用刻意演情绪："
                f"{GUIDANCE.get(base, GUIDANCE['calm'])}。"
            )
        else:
            tag = "曲线过渡中" if (len(route) > 1 and st.get("route_pos", 0) > 0) else "当前基调"
            prompt = (
                f"【情绪状态机 · {tag}】{label} → 目标 {STATE_CN.get(target, target)}"
                f"（{intensity_word_v}，{_age_text(int(st.get('since', 0) or 0), now)}）。"
                f"{temper_line}语气上：{guidance}。{trend} 这是对话此刻的情绪气候，不是给用户贴诊断；"
                "如果对方已经平稳，就自然回到自己的底色，不要自己加戏或把情绪说得比事实重。"
            )
    return {
        "effective": eff,
        "state": st.get("state", base),
        "target": st.get("target", st.get("state", base)),
        "direction": direction,
        "route": st.get("route") or [st.get("state", base)],
        "route_pos": round(float(st.get("route_pos", 0.0) or 0.0), 3),
        "valence": round(0.0 if st.get("valence") is None else float(st.get("valence")), 3),
        "arousal": round(float(ANCHORS[base][1]) if st.get("arousal") is None
                          else float(st.get("arousal")), 3),
        "label": label,
        "compat_label": COMPAT_LABEL.get(eff, "calm") if eff != "crisis" else "calm",
        "intensity": round(float(st.get("intensity", 0.0) or 0.0), 3),
        "intensity_word": word,
        "since": int(st.get("since", 0) or 0),
        "prev": st.get("prev", ""),
        "crisis_until": int(st.get("crisis_until", 0) or 0),
        "transitions": int(st.get("transitions", 0) or 0),
        "acute": acute_active,
        "acute_until": int(st.get("acute_until", 0) or 0),
        "guidance": guidance,
        "prompt": prompt,
        "temperament": {
            "key": t.get("key", ""),
            "label": t["label"],
            "base_state": base,
            "base_intensity": base_int,
            "speed": t["speed"],
            "settle": t["settle"],
            "note": t["note"],
        },
    }