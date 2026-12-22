# -*- coding: utf-8 -*-
"""行为状态接口（2026-11-29）。

- GET  /api/activity?session_id=  当前行为状态 + 今日行为日志
- POST /api/activity/inner        记一条内心嘀咕（只进状态栏/日记素材，不进对话回复）
- POST /api/activity/pick         手动触发挑一个空闲行为（定时调度 / 调试用）
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional

from ..memory import activity

router = APIRouter()


class InnerIn(BaseModel):
    session_id: str = ""
    thought: str


@router.get("/api/activity")
def get_activity(session_id: str = "") -> dict:
    # 桌宠只有一条生活流：不按聊天会话分。前端传什么 session_id 都不影响。
    session_id = ""
    # 今日还没有空闲行为、又不在聊天/睡觉：兜底挑一个，让状态栏和日记有实在内容
    cur = activity.current(session_id)
    # K646：出行中/刚带纪念品回来不自动挑新行为，避免把“回来了”的提示顶掉
    if cur["kind"] not in ("chat", "sleep", "travel") and not cur.get("returned"):
        today = activity.list_day(session_id)
        if not any(a["kind"] in activity.IDLE_KINDS for a in today):
            try:
                activity.pick_idle(session_id)
                cur = activity.current(session_id)
            except Exception:
                pass
    return {"current": cur, "today": activity.list_day(session_id)}


@router.post("/api/activity/inner")
def post_inner(req: InnerIn) -> dict:
    thought = (req.thought or "").strip()
    if not thought:
        return {"ok": False, "error": "empty"}
    if len(thought) > 2000:
        return {"ok": False, "error": "thought 太长（上限 2000 字）"}
    # K647：桌宠只有一条生活流，嘀咕统一落到空会话；传了聊天 session_id 也不能写到别的流里
    rec = activity.record("", "chat", detail="在和你聊天",
                          feeling=thought, source="inner")
    return {"ok": True, "record": rec}


@router.post("/api/activity/pick")
def post_pick(session_id: str = "") -> dict:
    # K646：正在外面时不接受手动换行程，免得把进行中的出行记录遮掉
    cur = activity.current("")
    if cur.get("kind") == "travel":
        return {"ok": False, "error": "正在外面，先不换行程", "current": cur, "record": None}
    rec = activity.pick_idle("")  # 单一生活流
    return {"ok": True, "record": rec}


@router.get("/api/pet/souvenirs")
def get_souvenirs(limit: int = 50) -> dict:
    """K640：旅行带回来的小纪念品列表（只读）。"""
    from ..core import souvenirs
    try:
        return souvenirs.list_items(limit)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "items": [], "count": 0}
