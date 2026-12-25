# -*- coding: utf-8 -*-
"""K674 成长接口：关系里程碑时间线 + 今天的生活事件候选。"""
from __future__ import annotations

from fastapi import APIRouter

from .. import db
from ..core import life_events, milestones

router = APIRouter()

_BACKFILL_KEY = "growth.milestones_backfilled:v1"


def _ensure_backfill(conn) -> None:
    try:
        from ..core import marks
        if marks.get(_BACKFILL_KEY):
            return
        res = milestones.backfill(conn)
        marks.set_once(_BACKFILL_KEY, str(res.get("total", 0)))
    except Exception:
        pass


@router.get("/api/growth/milestones")
def get_milestones(session_id: str = "", limit: int = 50) -> dict:
    conn = db.get_conn()
    _ensure_backfill(conn)
    items = milestones.list_milestones(conn, session_id=session_id, limit=limit)
    return {"ok": True, "count": len(items), "items": items,
            "note": "只记真实发生过的事；不做好感度数值，不计分。"}


@router.get("/api/growth/life-events")
def get_life_events(session_id: str = "", limit: int = 2) -> dict:
    return life_events.supply(db.get_conn(), session_id=session_id, limit=limit)