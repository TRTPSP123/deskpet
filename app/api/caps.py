"""能力授权接口（A 栏，2026-11-21）。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..core import caps

router = APIRouter()


class StateIn(BaseModel):
    key: str
    state: str


@router.get("/api/caps")
def list_caps() -> dict:
    return {"items": caps.all_states(), "states": list(caps.STATES)}


@router.post("/api/caps")
def set_cap(req: StateIn) -> dict:
    try:
        s = caps.set_state(req.key, req.state)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "key": req.key, "state": s}


@router.get("/api/caps/audit")
def cap_audit(limit: int = 50) -> dict:
    return {"items": caps.audit(limit)}
