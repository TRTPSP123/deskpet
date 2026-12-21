"""角色社交 API（K570+）：汇总 / 手动活动 / 自动开关 / 清空动态 / 重置。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..core import social

router = APIRouter(prefix="/api/social", tags=["social"])

_ALLOWED_ACTIONS = {"", "dm_chat", "moments_interact", "travel_together"}


class TickIn(BaseModel):
    force: bool = True
    action: str = Field("", max_length=32)


class AutoIn(BaseModel):
    enabled: bool = True


@router.get("")
def social_summary() -> dict:
    try:
        return social.summary()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)[:120]}")


@router.post("/tick")
def social_tick(req: TickIn | None = None) -> dict:
    req = req or TickIn()
    act = str(req.action or "").strip()
    if act not in _ALLOWED_ACTIONS:
        raise HTTPException(status_code=400, detail="不认识的社交动作")
    try:
        out = social.tick(force=bool(req.force), action=act or None)
        return {"ok": True, **out}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {str(e)[:120]}")


@router.post("/auto")
def social_auto(req: AutoIn) -> dict:
    enabled = social.set_auto_enabled(bool(req.enabled))
    return {"ok": True, "auto_enabled": enabled}


@router.post("/clear-events")
def social_clear_events() -> dict:
    social.clear_events()
    return {"ok": True}


@router.post("/reset")
def social_reset() -> dict:
    social.reset_social()
    return {"ok": True}