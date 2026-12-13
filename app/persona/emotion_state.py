"""情绪惯性 + 过渡。对应文档 8.3。

当前情绪带短时衰减（1~3 轮）；不同情绪切换降半档并给过渡句；
禁止同轮硬切。桌宠短期情绪为进程内态，不持久化。
"""
from __future__ import annotations

import threading

_state: dict[str, dict] = {}
_lock = threading.Lock()


def update_emotion(session_id: str, detected: str, intensity: float) -> tuple[str, str]:
    """更新会话情绪状态，返回 (当前情绪, 过渡提示)。"""
    with _lock:
        cur = _state.get(session_id)
        if cur is None:
            _state[session_id] = {"emotion": detected, "intensity": intensity, "rounds": 2}
            return detected, ""
        prev = cur["emotion"]
        if detected == prev:
            cur["rounds"] = max(0, cur["rounds"] - 1)
            cur["intensity"] = max(0.2, cur["intensity"] - 0.25)
            return prev, ""
        # 不同情绪：降半档过渡
        new_intensity = max(0.3, intensity * 0.5)
        cur["emotion"] = detected
        cur["intensity"] = new_intensity
        cur["rounds"] = 2
        transition = f"情绪从「{prev}」过渡到「{detected}」，语气降半档、自然衔接，不要生硬切换"
        return detected, transition


def current_emotion(session_id: str) -> str:
    cur = _state.get(session_id)
    return cur["emotion"] if cur else "calm"


def current_intensity(session_id: str) -> float:
    """当前情绪强度 0~1（2026-11-27）：传给前端驱动表情幅度/速度。
    没有记录返回 0.0（平静），异常一律兜底，别让前端拿不到字段。"""
    try:
        cur = _state.get(session_id)
        return float(cur["intensity"]) if cur else 0.0
    except Exception:
        return 0.0


def emotion_guide(emotion: str) -> str:
    """情绪 → 语气指导（注入提示词）。"""
    guides = {
        "happy": "语气轻快、有元气，但不刷屏感叹号",
        "calm": "语气平稳、自然",
        "low": "降速、收敛玩笑，先接住情绪，不强行打鸡血",
        "anxious": "语气放轻、给稳定感，不催不逼",
        "angry": "先接住情绪、承认对方有理由生气，不反驳不说教",
    }
    return guides.get(emotion, guides["calm"])
