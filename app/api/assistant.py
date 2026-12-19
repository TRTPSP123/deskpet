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


@router.get("/api/assistant/models")
def assistant_models(platform: str = "", refresh: bool = False) -> dict:
    """K313：实时列出各工作台可用模型/推理强度（带 5 分钟缓存），供前端/调试查询。"""
    try:
        res = hub_bridge.model_catalog(platform, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "bad_platform", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail={
            "code": "model_catalog_failed", "message": f"{type(exc).__name__}: {exc}"}) from exc
    res["lead"] = {"name": lead.lead_name(), "model": lead.lead_model(), "effort": lead.lead_effort()}
    res["configured"] = lead.platform_model_defaults()
    return res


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


def _sse(payload: dict, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return prefix + "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _replay_start_id(request: Request) -> int | None:
    """断线重放起点：?after=<id> 优先，其次标准 SSE Last-Event-ID 头。"""
    raw = request.query_params.get("after")
    if raw is None or str(raw).strip() == "":
        raw = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = int(str(raw).strip())
    except Exception:
        return None
    return val if val >= 0 else None


@router.get("/api/assistant/events")
async def assistant_events(request: Request):
    replay_from = _replay_start_id(request)
    default_start = await asyncio.to_thread(hub_bridge.max_event_id)
    start_id = replay_from if replay_from is not None else default_start

    async def _gen():
        nonlocal start_id, default_start
        async def _hello():
            return {
                "type": "hello",
                "enabled": lead.is_enabled(),
                "lead": lead.lead_name(),
                "lead_model": lead.lead_model(),
                "lead_effort": lead.lead_effort(),
                "platform_models": lead.platform_model_defaults(),
                "available": lead.check_available(),
                "hub_db": str(lead.hub_db_path()),
                "approvals": await asyncio.to_thread(hub_bridge.list_pending_approvals),
                "replayed_from": replay_from,
            }
        yield _sse(await _hello())
        last_ping = time.time()
        while True:
            if await request.is_disconnected():
                break
            rows = await asyncio.to_thread(hub_bridge.fetch_events_after, start_id, 100)
            for row in rows:
                eid = int(row.get("event_id") or 0)
                start_id = max(start_id, eid)
                yield _sse(row, eid if eid > 0 else None)
            if time.time() - last_ping >= 12:
                yield ": ping\n\n"
                last_ping = time.time()
            await asyncio.sleep(0.7)

    return StreamingResponse(
        _gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )