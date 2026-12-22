"""群聊 API（K517–K536）：用户 + 多个角色，以及角色与角色直接对话。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..core import group_chat

router = APIRouter(prefix="/api/groups", tags=["groups"])


class GroupIn(BaseModel):
    name: str = Field("", max_length=60)
    member_ids: list[str] = Field(default_factory=list)


class SendIn(BaseModel):
    content: str = Field("", max_length=4000)
    reply_to: int = 0


class AutoIn(BaseModel):
    turns: int = 2
    starter_id: str = ""
    hint: str = Field("", max_length=200)


class SyncActionIn(BaseModel):
    action: str = "jump"
    member_ids: list[str] = Field(default_factory=list)


@router.post("/{gid}/sync-action")
def group_sync_action(gid: str, req: SyncActionIn) -> dict:
    """K640：窗内同屏同步动作（jump/wave），不跨桌面、不写聊天记录。"""
    try:
        return {"ok": True, **group_chat.sync_action(gid, req.action, req.member_ids)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("")
def list_groups() -> dict:
    return {"ok": True, "groups": group_chat.list_groups()}


@router.post("")
def create_group(req: GroupIn) -> dict:
    try:
        g = group_chat.create_group(req.name, req.member_ids)
        return {"ok": True, "group": g}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{gid}")
def get_group(gid: str) -> dict:
    g = group_chat.get_group(gid)
    if g is None:
        raise HTTPException(status_code=404, detail="这个群不存在了")
    return {"ok": True, "group": g}


@router.delete("/{gid}")
def delete_group(gid: str) -> dict:
    ok = group_chat.delete_group(gid)
    if not ok:
        raise HTTPException(status_code=404, detail="这个群不存在了")
    return {"ok": True}


@router.post("/{gid}/messages")
def send_group_message(gid: str, req: SendIn) -> dict:
    try:
        out = group_chat.user_send(gid, req.content, reply_to=req.reply_to)
        return {"ok": True, **out}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{gid}/auto")
def auto_group_chat(gid: str, req: AutoIn) -> dict:
    try:
        out = group_chat.auto_chat(gid, turns=req.turns, starter_id=req.starter_id, hint=req.hint)
        return {"ok": True, **out}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{gid}/memorize")
def memorize_group_chat(gid: str) -> dict:
    """把还没记过的群聊分别记进每位角色自己的群聊印象（各自目录，互不共享）。"""
    try:
        out = group_chat.memorize(gid)
        return {"ok": True, **out}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))