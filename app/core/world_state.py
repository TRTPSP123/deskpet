# -*- coding: utf-8 -*-
"""P1 状态核（M1 影子并行，表达层可见，无 LLM 也能活）。

- 唯一真源：world_state（id='default'）。其他模块只通过 apply_delta 写增量。
- 确定性脚手架：3 分钟 tick + 启动补算（上限 24h，超限回基线并记日志）。
- 每次变化都挂 cause_event_id（环境 tick 用 noise:<bucket>，只限幅度）。
- 每个状态量都有可观测消费方：energy→动作/表情，valence→情绪/气泡，arousal→节奏，
  social/rest/curiosity→环境行为池；无 LLM 时仍给出动作+表情+短句。
- 时钟接口：生产用系统时钟；回放可调用 set_virtual_now(ms) 强制虚拟时钟。
"""
from __future__ import annotations

import json
import math
import time
import uuid

from .. import db
from .m1 import BASELINE_G

TICK_SECONDS = 180
MAX_CATCHUP_SECONDS = 24 * 3600
ACTION_LOCK_MS = 3000

_VIRTUAL_NOW: int | None = None


def set_virtual_now(now_ms: int | None) -> None:
    """测试/加速回放用虚拟时钟；传 None 恢复系统时钟。"""
    global _VIRTUAL_NOW
    _VIRTUAL_NOW = int(now_ms) if now_ms is not None else None


def now_ms() -> int:
    return int(_VIRTUAL_NOW if _VIRTUAL_NOW is not None else time.time() * 1000)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _num(value, default: float) -> float:
    """只对 None/空串/坏值取默认；真实 0.0 不能当缺省值替换掉，NaN/Inf 也按坏值处理。"""
    if value is None or value == "":
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out if math.isfinite(out) else float(default)


def _baseline() -> dict:
    try:
        from .m1 import _meta_get  # noqa: F401
    except Exception:
        pass
    return dict(BASELINE_G)


def ensure_state(conn=None, now: int | None = None, *, commit: bool = True) -> dict:
    if conn is None:
        conn = db.get_conn()
    now = int(now if now is not None else now_ms())
    row = conn.execute("SELECT * FROM world_state WHERE id='default'").fetchone()
    if row:
        return dict(row)
    b = _baseline()
    with db._lock:
        conn.execute(
            "INSERT OR IGNORE INTO world_state(id, energy, valence, arousal, social, rest, curiosity, "
            "competence, autonomy, mood_label, mood_intensity, baseline_json, tick_count, last_tick_at, "
            "cause_event_id, cause_type, version, mode, updated_at) VALUES('default',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (b["energy"], b["valence"], b["arousal"], b["social"], b["rest"], b["curiosity"],
             float(b.get("competence", 0.5)), float(b.get("autonomy", 0.5)),
             b["mood_label"], b["mood_intensity"], json.dumps(b, ensure_ascii=False),
             0, now, "init", "init", "world-v0.2", "shadow", now),
        )
        if commit:
            conn.commit()
    return dict(conn.execute("SELECT * FROM world_state WHERE id='default'").fetchone())


def _mood(v: float, a: float, e: float, current: str) -> str:
    """带非对称滞回的 mood：进入与离开用不同阈值，阈值附近不抖振。"""
    if v < -0.28:
        raw = "down"
    elif e < 0.20:
        raw = "tired"
    elif v > 0.38 and a > 0.58:
        raw = "excited"
    elif v > 0.22:
        raw = "happy"
    else:
        raw = "calm"
    if raw == current:
        return current
    # 离开当前 mood 需要比进入阈值再走一段（滞回带）
    if current == "calm" and raw == "happy" and v < 0.25:
        return current
    if current == "happy" and raw == "calm" and v > 0.14:
        return current
    if current == "down" and raw == "calm" and v < -0.20:
        return current
    if current == "calm" and raw == "down" and v > -0.31:
        return current
    if current == "excited" and raw == "happy" and a > 0.50:
        return current
    if current == "happy" and raw == "excited" and (v < 0.42 or a < 0.62):
        return current
    if current == "tired" and raw == "calm" and e < 0.27:
        return current
    if current == "calm" and raw == "tired" and e > 0.17:
        return current
    return raw


def _step(state: dict, steps: int) -> dict:
    s = {k: float(state.get(k) or 0) for k in
         ("energy", "valence", "arousal", "social", "rest", "curiosity", "competence", "autonomy")}
    b = _baseline()
    mood = str(state.get("mood_label") or "calm")
    for _ in range(max(0, int(steps))):
        resting = s["rest"] >= max(0.55, s["social"])
        s["energy"] += (0.004 if resting else -0.003) + (b["energy"] - s["energy"]) * 0.01
        s["social"] += 0.0035 * (1 - s["social"])
        s["rest"] += (0.0025 if resting else -0.002) * (1 - s["rest"])
        s["curiosity"] += 0.0028 * (1 - s["curiosity"])
        s["competence"] += (0.5 - s["competence"]) * 0.004
        s["autonomy"] += (0.5 - s["autonomy"]) * 0.004
        s["valence"] += (b["valence"] - s["valence"]) * 0.035
        s["arousal"] += (b["arousal"] - s["arousal"]) * 0.05
        s["energy"] = _clamp(s["energy"], 0.0, 1.0)
        s["valence"] = _clamp(s["valence"], -1.0, 1.0)
        s["arousal"] = _clamp(s["arousal"], 0.0, 1.0)
        s["social"] = _clamp(s["social"], 0.0, 1.0)
        s["rest"] = _clamp(s["rest"], 0.0, 1.0)
        s["curiosity"] = _clamp(s["curiosity"], 0.0, 1.0)
        s["competence"] = _clamp(s["competence"], 0.0, 1.0)
        s["autonomy"] = _clamp(s["autonomy"], 0.0, 1.0)
        mood = _mood(s["valence"], s["arousal"], s["energy"], mood)
    s["mood_label"] = mood
    s["mood_intensity"] = round(max(0.05, min(1.0, 0.2 + abs(s["valence"]) * 0.6 +
                                              abs(_num(state.get("arousal"), 0.35) - 0.35) * 0.5)), 3)
    return s


def _write(conn, before: dict, after: dict, *, tick_at: int, cause_event_id: str,
           cause_type: str, mode: str = "shadow", commit: bool = True) -> dict:
    now = tick_at
    deltas = {}
    for k in ("energy", "valence", "arousal", "social", "rest", "curiosity",
              "competence", "autonomy", "mood_label"):
        if k == "mood_label":
            if str(before.get(k)) != str(after.get(k)):
                deltas[k] = [before.get(k), after.get(k)]
        else:
            dv = round(float(after.get(k) or 0) - float(before.get(k) or 0), 4)
            if abs(dv) > 1e-9:
                deltas[k] = dv
    with db._lock:
        conn.execute(
            "UPDATE world_state SET energy=?, valence=?, arousal=?, social=?, rest=?, curiosity=?, "
            "competence=?, autonomy=?, mood_label=?, mood_intensity=?, tick_count=COALESCE(tick_count,0)+?, "
            "last_tick_at=?, cause_event_id=?, cause_type=?, updated_at=? WHERE id='default'",
            (after["energy"], after["valence"], after["arousal"], after["social"], after["rest"],
             after["curiosity"], after.get("competence", before.get("competence", 0.5)),
             after.get("autonomy", before.get("autonomy", 0.5)),
             after["mood_label"], after.get("mood_intensity", 0.3),
             1, tick_at, cause_event_id, cause_type, now),
        )
        conn.execute(
            "INSERT INTO world_ticks(id, tick_at, cause_event_id, cause_type, before_json, after_json, "
            "deltas_json, mode, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, tick_at, cause_event_id, cause_type,
             json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
             json.dumps(deltas, ensure_ascii=False), mode, now),
        )
        if commit:
            conn.commit()
    return dict(conn.execute("SELECT * FROM world_state WHERE id='default'").fetchone())


def tick(conn=None, at_ms: int | None = None, *, cause_event_id: str = "",
         cause_type: str = "noise", force: bool = False) -> dict:
    """推进状态核。返回 {state, stepped, reset_to_baseline, cause_event_id}。

    幂等：同一时刻重复调用 steps=0 不改状态；tick_count 只在有步长时 +1。
    """
    if conn is None:
        conn = db.get_conn()
    now = int(at_ms if at_ms is not None else now_ms())
    state = ensure_state(conn, now)
    # K648：last_tick_at=0 是合法起点（回放/测试），不能被 `or now` 当成缺失值跳过补算
    last_raw = state.get("last_tick_at")
    try:
        last = int(last_raw) if last_raw is not None else now
    except (TypeError, ValueError):
        last = now
    elapsed = max(0, now - last)
    if not force and elapsed < TICK_SECONDS * 1000:
        return {"state": state, "stepped": 0, "reset_to_baseline": False, "cause_event_id": ""}
    reset = False
    if elapsed > MAX_CATCHUP_SECONDS * 1000:
        # 补算上限写死：超限回基线并记日志（不一次跑几百万步）
        b = _baseline()
        after = dict(state)
        after.update(b)
        after["mood_intensity"] = b["mood_intensity"]
        reset = True
        steps = 0
    else:
        steps = max(1, int(elapsed // (TICK_SECONDS * 1000)))
        after = _step(state, steps)
    cid = cause_event_id or f"noise:{now // (TICK_SECONDS * 1000)}"
    written = _write(conn, state, after, tick_at=now, cause_event_id=cid,
                     cause_type=cause_type, mode=str(state.get("mode") or "shadow"))
    # D2 / E2：微型目标影子推进（0 LLM；只写状态核/日记素材/表达字段，不发主动消息）
    try:
        from . import micro_goals as _mg
        _mg.advance(conn, now, state=written)
        fresh = conn.execute("SELECT * FROM world_state WHERE id='default'").fetchone()
        if fresh:
            written = dict(fresh)
    except Exception:
        pass
    return {"state": written, "stepped": steps, "reset_to_baseline": reset, "cause_event_id": cid}


def apply_delta(conn=None, delta: dict | None = None, *, cause_event_id: str = "",
                cause_type: str = "affect_event", at_ms: int | None = None,
                commit: bool = True) -> dict:
    """其他模块只写 delta：读当前状态→加增量→夹紧→留痕。必须带 cause_event_id。"""
    if conn is None:
        conn = db.get_conn()
    now = int(at_ms if at_ms is not None else now_ms())
    state = ensure_state(conn, now, commit=commit)
    delta = delta or {}
    after = dict(state)
    for k, dv in delta.items():
        if k in ("energy", "valence", "arousal", "social", "rest", "curiosity", "competence", "autonomy"):
            after[k] = _clamp(float(state.get(k) or 0) + float(dv), -1.0 if k == "valence" else 0.0, 1.0)
    after["mood_label"] = _mood(after["valence"], after["arousal"], after["energy"],
                                str(state.get("mood_label") or "calm"))
    cid = cause_event_id or f"delta:{now}"
    written = _write(conn, state, after, tick_at=now, cause_event_id=cid,
                     cause_type=cause_type, mode=str(state.get("mode") or "shadow"), commit=commit)
    return {"state": written, "cause_event_id": cid, "delta": delta}


# ------------------------- 表达层（无 LLM 也可见） -------------------------

def expression_state(conn=None, at_ms: int | None = None) -> dict:
    """给 UI 的可观测表达：状态→动作/表情/短句。无 LLM、断网、API 全关都能返回。"""
    if conn is None:
        conn = db.get_conn()
    now = int(at_ms if at_ms is not None else now_ms())
    t = tick(conn, now)
    st = t["state"]
    beh = choose_behavior(st)
    st.update(beh)
    st["stepped"] = t.get("stepped", 0)
    st["reset_to_baseline"] = t.get("reset_to_baseline", False)
    st["cause_event_id"] = t.get("cause_event_id") or st.get("cause_event_id") or ""
    st["llm_required"] = False
    # D2 / E2：只读附上今天的小目标（表达/回放可见；不发主动消息）
    try:
        from . import micro_goals as _mg
        st["micro_goal"] = _mg.current(conn, now)
    except Exception:
        st["micro_goal"] = None
    return st


def choose_behavior(state: dict) -> dict:
    """无 LLM 环境行为池：确定性映射，不依赖网络；动作锁最短 3 秒保持不变。"""
    e = _num(state.get("energy"), 0.78)
    v = _num(state.get("valence"), 0.05)
    a = _num(state.get("arousal"), 0.35)
    social = _num(state.get("social"), 0.45)
    rest = _num(state.get("rest"), 0.35)
    cur = _num(state.get("curiosity"), 0.55)
    if e < 0.25:
        return {"action": "rest", "expression": "困倦", "text": "我有点困，先眯一会儿…", "duration_ms": 3200}
    if rest >= 0.72:
        return {"action": "yawn", "expression": "放松", "text": "安静待一会儿也挺好。", "duration_ms": 3000}
    if social >= 0.72:
        return {"action": "peek", "expression": "期待", "text": "你回来啦，我在这儿。", "duration_ms": 3000}
    if cur >= 0.72:
        return {"action": "look_around", "expression": "好奇", "text": "有什么新东西吗？", "duration_ms": 3000}
    if v >= 0.28:
        return {"action": "bounce", "expression": "开心" if a < 0.6 else "兴奋", "text": "今天还不错。", "duration_ms": 3000}
    if v <= -0.28:
        return {"action": "sit", "expression": "低落", "text": "我安静陪你一会儿。", "duration_ms": 3200}
    return {"action": "breathe", "expression": "平静", "text": "", "duration_ms": 3000}


def action_lock_ok(last_action_at_ms: int | None, now: int | None = None) -> bool:
    """动作锁：同一动作至少播满 duration（默认 3000ms），未满不切下一个。"""
    now_i = int(now if now is not None else now_ms())
    # K648：0 是合法时间戳（回放起点），只有 None/空串才算“从未动作过”
    if last_action_at_ms is None or last_action_at_ms == "":
        return True
    try:
        last_i = int(last_action_at_ms)
    except (TypeError, ValueError):
        return True
    return (now_i - last_i) >= ACTION_LOCK_MS


def prompt_line(conn=None) -> str:
    """状态核→表达层可见：注入一行状态参考（影子期只作用表达与日志，不隐藏）。"""
    try:
        st = expression_state(conn)
        mg = st.get("micro_goal") or {}
        goal_line = ""
        if mg and mg.get("title"):
            goal_line = (f" 它自己今天想做的一件小事是「{mg.get('title')}」"
                         f"（只是自己的小目标，不想提就不提；别催用户、别把没做完说成用户的问题）。")
        line = (f"\n[状态参考·仅用于表达，不说数值] 精力约{int(float(st.get('energy', 0.8)) * 100)}%，"
                f"情绪偏{st.get('expression', '平静')}（{st.get('mood_label', 'calm')}），"
                f"此刻自然动作倾向「{st.get('action', 'breathe')}」。{goal_line}"
                "如果没有合适的话可以不说话，别为了表演而表演。")
        return line
    except Exception:
        return ""


def replay_ticks(start_ms: int, end_ms: int, conn=None) -> dict:
    """加速回放：同一套 tick 逻辑按虚拟时钟重放（确定性），用于 48h/7 天验证。"""
    if conn is None:
        conn = db.get_conn()
    old = _VIRTUAL_NOW
    try:
        ensure_state(conn, start_ms)
        cur = start_ms
        n = 0
        while cur < end_ms:
            cur = min(end_ms, cur + TICK_SECONDS * 1000)
            r = tick(conn, cur)
            n += 1 if r.get("stepped") else 0
        return {"ticks": n, "state": dict(conn.execute(
            "SELECT * FROM world_state WHERE id='default'").fetchone())}
    finally:
        set_virtual_now(old)