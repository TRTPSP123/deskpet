# -*- coding: utf-8 -*-
"""情绪演出层 v0（世界模型 v0.5）：高反差触发、反转更有戏、同话题只翻一次、单轮戏剧上限、最近未用动作袋。

内层情绪状态机仍负责连续性与时间惯性；本模块只决定“这一轮要不要给明显的表演”与“先给哪个方向”，
不修改内层 FSM 状态，不绕安全通道。所有状态由调用方传入/传出，纯函数、可离线验。
"""
from __future__ import annotations

import random
import threading
from typing import Iterable

_SESSION_STATE: dict[str, dict] = {}
_SESSION_LOCK = threading.Lock()

DRAMA_RANK = ["hurt", "irritated", "anxious", "excited", "low", "joy", "warm", "calm"]
NEGATIVE = {"low", "hurt", "irritated", "anxious"}
POSITIVE = {"joy", "warm", "excited", "happy"}
STRONG_REVERSAL_REASONS = {"joke", "reveal", "reappraisal", "shock"}
STRONG_TRIGGER_REASONS = STRONG_REVERSAL_REASONS | {"acute"}


def choose_recent_unused(pool: Iterable[str], history: list[str] | None = None,
                         recent_k: int = 10, rng=None,
                         prefer: Iterable[str] | None = None) -> str | None:
    """最近 k 次没用过的优先；全被用过时选“最久没用”的那个，绝不纯随机重复。"""
    items = [str(x) for x in pool if str(x)]
    if not items:
        return None
    hist = [str(x) for x in (history or [])]
    recent = set(hist[-max(1, int(recent_k)):]) if recent_k > 0 else set()
    fresh = [x for x in items if x not in recent]
    if fresh:
        candidates = fresh
    else:
        # 全部在最近窗口里：按最近一次出现位置从旧到新排
        def _last_seen(x: str) -> int:
            for i in range(len(hist) - 1, -1, -1):
                if hist[i] == x:
                    return i
            return -1

        oldest = min(_last_seen(x) for x in items)
        candidates = [x for x in items if _last_seen(x) == oldest]
    if prefer:
        pref = [str(x) for x in prefer]
        for p in pref:
            if p in candidates:
                return p
    if rng is not None:
        return rng.choice(candidates)
    return candidates[0]


class ActionBag:
    """有记忆的动作/台词袋：每次 pick 后把结果记进 history。"""

    def __init__(self, pool: Iterable[str], recent_k: int = 10, rng=None):
        self.pool = [str(x) for x in pool if str(x)]
        self.recent_k = max(1, int(recent_k))
        self.history: list[str] = []
        self.rng = rng

    def pick(self, prefer: Iterable[str] | None = None) -> str | None:
        x = choose_recent_unused(self.pool, self.history, self.recent_k,
                                 rng=self.rng, prefer=prefer)
        if x is not None:
            self.history.append(x)
        return x

    def diversity(self, window: int = 10) -> dict:
        tail = self.history[-window:]
        if not tail:
            return {"distinct": 0, "repeats": 0}
        repeats = len(tail) - len(set(tail))
        return {"distinct": len(set(tail)), "repeats": repeats}


def _polarity(state: str) -> int:
    s = str(state or "").lower()
    if s in NEGATIVE:
        return -1
    if s in POSITIVE:
        return 1
    return 0


def _dramatic_order(candidates: Iterable[str] | None) -> list[str]:
    cands = [str(x) for x in (candidates or []) if str(x)]
    if not cands:
        return []
    ranked = [s for s in DRAMA_RANK if s in cands]
    rest = [s for s in cands if s not in ranked]
    return ranked + rest


def decide(state: dict | None, *, prev_state: str = "calm", prev_intensity: float = 0.0,
           curr_state: str = "calm", curr_intensity: float = 0.0, reason: str = "",
           topic_id: str = "", candidates: Iterable[str] | None = None) -> dict:
    """返回这一轮演出决策，并原地更新传入的 state（可 JSON 持久化）。

    state 字段：last_turn_strong(bool), topic_flips({topic_id:int}), strong_count(int)
    """
    st = state if isinstance(state, dict) else {}
    st.setdefault("last_turn_strong", False)
    st.setdefault("topic_flips", {})
    st.setdefault("strong_count", 0)
    reason = str(reason or "").strip().lower()
    prev_s = str(prev_state or "calm").lower()
    curr_s = str(curr_state or "calm").lower()
    prev_i = max(0.0, min(1.0, float(prev_intensity or 0.0)))
    curr_i = max(0.0, min(1.0, float(curr_intensity or 0.0)))
    prev_pol, curr_pol = _polarity(prev_s), _polarity(curr_s)
    polarity_switch = prev_pol != 0 and curr_pol != 0 and prev_pol != curr_pol
    reversal = reason in STRONG_REVERSAL_REASONS or polarity_switch

    high_contrast = (
        reason in STRONG_TRIGGER_REASONS
        or abs(curr_i - prev_i) >= 0.6
        or (prev_s == "calm" and curr_i >= 0.75)
        or (polarity_switch and curr_i >= 0.6)
    )
    strong = bool(high_contrast)
    mode = "high_contrast" if strong else "normal"
    why: list[str] = []
    if reason in STRONG_TRIGGER_REASONS:
        why.append("强触发:" + reason)
    if abs(curr_i - prev_i) >= 0.6:
        why.append("强度跳变")
    if prev_s == "calm" and curr_i >= 0.75:
        why.append("从平静到强情绪")
    if polarity_switch:
        why.append("极性反转")

    topic_key = str(topic_id or "").strip()
    flips = st.get("topic_flips") if isinstance(st.get("topic_flips"), dict) else {}
    if strong and topic_key and int(flips.get(topic_key, 0) or 0) >= 1:
        strong = False
        mode = "same_topic_once"
        why.append("同话题只翻一次")
    # 连续强反转上限只压“非反转”的连续强戏剧；真正的玩笑/真相反转允许在上一轮强情绪后
    # 立刻翻一次（否则用户说“开玩笑的”那一轮反而被规则吞掉），同话题仍只翻一次。
    if strong and bool(st.get("last_turn_strong")) and not reversal:
        strong = False
        mode = "consecutive_cap"
        why.append("单轮戏剧上限:不连续两轮非反转强表演")

    preferred: list[str] = []
    if strong:
        if reversal:
            ranked = _dramatic_order(candidates)
            if reason == "joke":
                # 被逗了一下：先给“有点恼/好笑”的方向，别把玩笑反成“受伤”
                pref = [x for x in ("irritated", "excited", "joy", "warm", "calm", "low", "hurt") if x in ranked]
                preferred = pref + [x for x in ranked if x not in pref]
            else:
                preferred = ranked or [x for x in DRAMA_RANK if x != curr_s][:3]
        else:
            cands = [str(x) for x in (candidates or []) if str(x)]
            preferred = ([curr_s] if curr_s in cands or not cands else [curr_s]) + [
                x for x in cands if x != curr_s
            ]
    else:
        preferred = [curr_s]

    if strong and topic_key:
        flips[topic_key] = int(flips.get(topic_key, 0) or 0) + 1
    st["topic_flips"] = flips
    st["last_turn_strong"] = bool(strong)
    if strong:
        st["strong_count"] = int(st.get("strong_count", 0) or 0) + 1

    settle_after_sec = 0
    if strong:
        settle_after_sec = 45 if reversal else 90

    return {
        "strong": bool(strong),
        "mode": mode,
        "reason": reason,
        "reversal": bool(reversal),
        "preferred_states": preferred,
        "preferred_state": preferred[0] if preferred else curr_s,
        "settle_after_sec": settle_after_sec,
        "topic_id": topic_key,
        "why": why,
        "state": st,
    }


def reset_session(state: dict | None) -> dict:
    return {"last_turn_strong": False, "topic_flips": {}, "strong_count": 0}


def new_rng(seed: int | None = None):
    return random.Random(seed) if seed is not None else random.Random()


def decide_for_session(session_id: str, **kwargs) -> dict:
    """按会话维护演出状态（进程内）；重启后从零开始，不落库。"""
    key = str(session_id or "")
    with _SESSION_LOCK:
        st = _SESSION_STATE.setdefault(key, reset_session(None))
        return decide(st, **kwargs)


def reset_sessions() -> None:
    with _SESSION_LOCK:
        _SESSION_STATE.clear()


def session_state(session_id: str) -> dict:
    with _SESSION_LOCK:
        return dict(_SESSION_STATE.get(str(session_id or "")) or reset_session(None))