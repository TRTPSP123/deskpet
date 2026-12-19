"""AI 工作台总管 API：状态、只读 SSE 遥测、桌宠端确定性审批。"""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..assistant import hub_bridge, lead

router = APIRouter()


class ApprovalIn(BaseModel):
    decision: str
    note: str = ""


@router.get("/api/assistant/status")
def assistant_status(session_id: str = "") -> dict:
    st = lead.status(session_id)
    st["pending_approvals"] = hub_bridge.list_pending_approvals()
    return st


@router.get("/api/assistant/approvals")
def assistant_approvals() -> dict:
    return {"approvals": hub_bridge.list_pending_approvals()}


@router.post("/api/assistant/approvals/{task_id}")
def assistant_decide_approval(task_id: str, req: ApprovalIn) -> dict:
    try:
        return hub_bridge.decide_approval(task_id, req.decision, req.note or "")
    except hub_bridge.ApprovalError as exc:
        status = 404 if exc.code == "task_not_found" else 409 if exc.code in (
            "not_waiting_approval", "bad_decision", "missing_task_id") else 500
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail={"code": "internal_error", "message": str(exc)}) from exc


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


@router.get("/api/assistant/events")
async def assistant_events(request: Request):
    last_id = await asyncio.to_thread(hub_bridge.max_event_id)

    async def _gen():
        nonlocal last_id
        async def _hello():
            return {
                "type": "hello",
                "enabled": lead.is_enabled(),
                "lead": lead.lead_name(),
                "available": lead.check_available(),
                "hub_db": str(lead.hub_db_path()),
                "approvals": await asyncio.to_thread(hub_bridge.list_pending_approvals),
            }
        yield _sse(await _hello())
        last_ping = time.time()
        while True:
            if await request.is_disconnected():
                break
            rows = await asyncio.to_thread(hub_bridge.fetch_events_after, last_id, 100)
            for row in rows:
                last_id = max(last_id, int(row.get("event_id") or 0))
                yield _sse(row)
            if time.time() - last_ping >= 12:
                yield ": ping\n\n"
                last_ping = time.time()
            await asyncio.sleep(0.7)

    return StreamingResponse(
        _gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )