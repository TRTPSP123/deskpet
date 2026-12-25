# -*- coding: utf-8 -*-
"""K357/K358：桌宠小窗「今天的小事」聚合层（D2 自己的小生活 + D3 共同节奏）。

0 LLM、0 主动消息、0 联网；只读状态核/小目标/今日小仪式/专注陪伴，返回给小窗卡片。
- snapshot(): 今日 2 件小事 + 此刻状态 + 今日小仪式 + 专注陪伴 + 今天的小偏好
- nudge(): 用户主动点「陪它做一小步」时推进 1 tick（3 分钟冷却、精力太低不硬推）
- 所有数据来自本地确定性模块，不写对话、不弹气泡、不打扰。
"""
from __future__ import annotations

import math
import time

from .. import db
from . import micro_goals as _mg
from . import rituals as _rituals
from . import world_state as _ws

_TZ_OFFSET_MS = 8 * 3600 * 1000
_PREFERENCES = [
    "今天有点偏爱靠窗的亮光",
    "今天更愿意慢慢来，不急着一下子做完",
    "今天想多听两句，再开口",
    "今天偏爱安静一点的声音",
    "今天喜欢把小角落理得整整齐齐",
    "今天想多看看窗外，发一会儿呆",
]
_MOOD_TEXT = {
    "calm": "平静", "happy": "开心", "excited": "兴奋",
    "down": "低落", "tired": "困倦", "angry": "有点炸毛",
}
_EXPR_KEY = {
    "calm": "calm", "happy": "happy", "excited": "happy",
    "down": "low", "tired": "tired", "angry": "angry",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _focus_status() -> dict:
    try:
        from ..api import features as _features
        st = _features.focus_session_status()
        return {
            "on": bool(st.get("on")),
            "minutes": int(st.get("minutes") or 0),
            "left_sec": int(st.get("left_sec") or 0),
            "left_min": int(st.get("left_min") or 0),
            "done_pending": bool(st.get("done_pending")),
            "until": int(st.get("until") or 0),
        }
    except Exception:
        return {"on": False, "minutes": 0, "left_sec": 0, "left_min": 0,
                "done_pending": False, "until": 0}


def _preference_for(day: str) -> str:
    seed = sum(ord(c) for c in str(day or ""))
    return _PREFERENCES[seed % len(_PREFERENCES)]


def _num(value, default: float) -> float:
    """K631：只对 None/空串/坏值取默认，真实 0 不能被 `or` 当成缺省值替换掉。"""
    if value is None or value == "":
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out if math.isfinite(out) else float(default)


def _mood_snapshot(conn, now: int) -> dict:
    try:
        st = _ws.ensure_state(conn, now)
    except Exception:
        st = {}
    label = str(st.get("mood_label") or "calm")
    return {
        "mood_label": label,
        "mood_text": _MOOD_TEXT.get(label, "平静"),
        "expression": _EXPR_KEY.get(label, "calm"),
        "energy": round(max(0.0, min(1.0, _num(st.get("energy"), 0.78))), 2),
        "valence": round(max(-1.0, min(1.0, _num(st.get("valence"), 0.0))), 2),
        "arousal": round(max(0.0, min(1.0, _num(st.get("arousal"), 0.35))), 2),
        "curiosity": round(max(0.0, min(1.0, _num(st.get("curiosity"), 0.55))), 2),
        "competence": round(max(0.0, min(1.0, _num(st.get("competence"), 0.5))), 2),
        "autonomy": round(max(0.0, min(1.0, _num(st.get("autonomy"), 0.5))), 2),
    }


def snapshot(conn=None, now_ms: int | None = None) -> dict:
    """今日生活快照：只读/只做幂等的日目标生成，不推进 tick、不调模型。"""
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else _now_ms())
    dayinfo = _mg.day_snapshot(conn, now, ensure=True)
    cd = _mg.cooldown_state(now)
    return {
        "ok": True,
        "day": dayinfo["day"],
        "now": now,
        "goals": dayinfo["goals"],
        "stats": dayinfo["stats"],
        "mood": _mood_snapshot(conn, now),
        "ritual": _rituals.today_status(conn, now),
        "focus": _focus_status(),
        "nudge": cd,
        "preference": _preference_for(dayinfo["day"]),
        "limits_note": "不确定的事它会先问你；不会的事它会直接说不会。",
        "updated_at": now,
    }


def nudge(conn=None, now_ms: int | None = None) -> dict:
    """陪它做一小步：返回 {ok, result, snapshot}。"""
    if conn is None:
        conn = db.get_conn()
    now = int(now_ms if now_ms is not None else _now_ms())
    res = _mg.nudge(conn, now)
    snap = snapshot(conn, now)
    out = {"ok": True, "result": res, "snapshot": snap}
    if res.get("nudged"):
        out["line"] = "小桌记下了：你陪它做了一小步。"
    elif res.get("reason") == "cooldown":
        out["line"] = f"它刚往前走了一小步，过 {max(1, int(res.get('cooldown_left_sec') or 0) // 60 + 1)} 分钟再陪它吧。"
    elif res.get("reason") == "tired":
        out["line"] = "它现在有点累，先让它歇会儿。"
    elif res.get("reason") == "all_done":
        out["line"] = "今天的两件小事都做完啦。"
    elif res.get("reason") == "closed":
        out["line"] = "今天的小事先放到一边啦。"
    else:
        out["line"] = "它现在没动，等会儿再试试。"
    return out