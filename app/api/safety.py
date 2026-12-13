"""安全相关的小接口（2026-11-21 起）：监护人暂停开关。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..core import guardian

router = APIRouter()


class PauseIn(BaseModel):
    paused: bool


@router.get("/api/safety/guardian")
def get_guardian() -> dict:
    return {"paused": guardian.is_paused(), "note": guardian.note()}


@router.post("/api/safety/guardian")
def set_guardian(req: PauseIn) -> dict:
    paused = guardian.set_paused(bool(req.paused))
    return {"ok": True, "paused": paused, "note": guardian.note()}
