"""K322 桌宠自主探索 API：手帐、每日小票、和总管聊两句（只给建议，不自动动手）。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..assistant import autonomy

router = APIRouter()


class TicketDecisionIn(BaseModel):
    decision: str
    session_id: str = ""


class AutonomyTickIn(BaseModel):
    session_id: str = ""
    allow_lead: bool = False


class AutonomyChatIn(BaseModel):
    session_id: str = ""
    blocking: bool = False
    kind: str = ""
    ticket_id: str = ""


@router.get("/api/autonomy/overview")
def autonomy_overview(session_id: str = "") -> dict:
    return autonomy.overview(session_id)


@router.post("/api/autonomy/tick")
def autonomy_tick(req: AutonomyTickIn) -> dict:
    """手动让小桌「自己转转」：立刻翻一次手帐并刷新小票（用户点按钮，绕过时段/冷却）。"""
    return autonomy.tick(req.session_id, force=True, allow_lead=bool(req.allow_lead))


@router.post("/api/autonomy/ticket/{ticket_id}/decide")
def autonomy_decide(ticket_id: str, req: TicketDecisionIn) -> dict:
    return autonomy.decide_ticket(ticket_id, req.decision, session_id=req.session_id)


@router.post("/api/autonomy/chat")
def autonomy_chat(req: AutonomyChatIn) -> dict:
    """用户手动点「问问总管」/「再问一次小票」：走独立会话，只聊天给建议。"""
    return autonomy.chat_with_lead(req.session_id, manual=True, blocking=bool(req.blocking),
                                   kind=req.kind, ticket_id=req.ticket_id)