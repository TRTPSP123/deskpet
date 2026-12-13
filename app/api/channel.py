"""聊天通道接口（设置页用）。

GET  /api/channel/status   当前选的是哪条、连上没有、为什么
POST /api/channel/probe    拿现在填的凭证去平台验一次（不连消息、不发消息）
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional

from ..core.safe import log_exc as _log_exc

router = APIRouter()


class ProbeIn(BaseModel):
    mode: Optional[str] = None


@router.get("/api/channel/status")
def channel_status() -> dict:
    try:
        from ..tasks import channel
        return {"ok": True, **channel.status()}
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel_api.status", _exc)
        return {"ok": False, "mode": "off", "connected": False, "detail": "状态读不出来", "options": []}


@router.post("/api/channel/probe")
def channel_probe(req: ProbeIn | None = None) -> dict:
    try:
        from ..tasks import channel
        return {"ok": True, **channel.probe((req.mode if req else None) or None)}
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel_api.probe", _exc)
        return {"ok": False, "message": f"探测失败：{type(_exc).__name__}"}
