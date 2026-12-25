"""K322 桌宠自主探索 API：手帐、每日小票、和总管聊两句（只给建议，不自动动手）。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..assistant import autonomy, self_explore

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


# ---------- K694 自主探索 v2：缺口/问题/兴趣驱动，真联网+来源+反馈闭环 ----------
class ExploreRunIn(BaseModel):
    session_id: str = ""
    topic: str = ""
    manual: bool = True


class ExploreFeedbackIn(BaseModel):
    run_id: str
    feedback: str
    note: str = ""
    session_id: str = ""


class ExploreConfigIn(BaseModel):
    session_id: str = ""
    enabled: bool | None = None
    web_enabled: bool | None = None
    daily: int | None = None
    interval_min: int | None = None
    quiet_start: int | None = None
    quiet_end: int | None = None
    interests: list[str] | None = None


@router.get("/api/autonomy/explore/overview")
def autonomy_explore_overview(session_id: str = "") -> dict:
    if session_id:
        return self_explore.overview(session_id)
    return self_explore.overview(autonomy.resolve_session(""))


@router.post("/api/autonomy/explore/run")
def autonomy_explore_run(req: ExploreRunIn) -> dict:
    sid = req.session_id or autonomy.resolve_session("")
    return self_explore.explore(sid, manual=True, topic_hint=req.topic, force=True)


@router.post("/api/autonomy/explore/feedback")
def autonomy_explore_feedback(req: ExploreFeedbackIn) -> dict:
    return self_explore.feedback(req.run_id, req.feedback, session_id=req.session_id, note=req.note)


@router.post("/api/autonomy/explore/config")
def autonomy_explore_config(req: ExploreConfigIn) -> dict:
    from .. import settings_store
    updates = {}
    if req.enabled is not None:
        updates["assistant.explore_enabled"] = "1" if req.enabled else "0"
    if req.web_enabled is not None:
        updates["assistant.explore_web"] = "1" if req.web_enabled else "0"
    if req.daily is not None:
        updates["assistant.explore_daily"] = str(max(1, min(5, int(req.daily))))
    if req.interval_min is not None:
        updates["assistant.explore_interval_min"] = str(max(30, min(1440, int(req.interval_min))))
    if req.quiet_start is not None:
        updates["assistant.explore_quiet_start"] = str(max(0, min(23, int(req.quiet_start))))
    if req.quiet_end is not None:
        updates["assistant.explore_quiet_end"] = str(max(0, min(23, int(req.quiet_end))))
    if req.interests is not None:
        import json as _json
        updates["assistant.explore_interests"] = _json.dumps(
            [str(x).strip() for x in req.interests if str(x).strip()][:12], ensure_ascii=False)
    for k, v in updates.items():
        try:
            settings_store.set(k, v)
        except Exception:
            pass
    sid = req.session_id or autonomy.resolve_session("")
    return self_explore.overview(sid)