"""宠物角色 API（K517–K536）：列表 / 创建 / 切换 / 改名 / 模型覆盖 / 删除。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..core import characters

router = APIRouter(prefix="/api/characters", tags=["characters"])


class CreateIn(BaseModel):
    name: str = Field("", max_length=40)
    petpack_id: str = Field("", max_length=120)
    llm_active: str = Field("", max_length=160)
    description: str = Field("", max_length=160)
    activate: bool = True


class UpdateIn(BaseModel):
    name: str | None = None
    petpack_id: str | None = None
    llm_active: str | None = None
    description: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_conn_clear: bool = False


def _err(e: Exception) -> HTTPException:
    if isinstance(e, characters.CharacterError):
        return HTTPException(status_code=400, detail=str(e))
    return HTTPException(status_code=400, detail=f"{type(e).__name__}: {str(e)[:100]}")


@router.get("")
def list_characters() -> dict:
    return {
        "ok": True,
        "active": characters.active_item(),
        "items": characters.list_items(),
        "note": "每个角色独立数据目录；模型连接全局共用，可给单个角色指定不同模型。",
    }


@router.post("")
def create_character(req: CreateIn) -> dict:
    try:
        item = characters.create_character(
            req.name, petpack_id=req.petpack_id, llm_active=req.llm_active,
            description=req.description, activate=bool(req.activate),
        )
        return {"ok": True, "character": item, "active": characters.active_item()}
    except Exception as e:  # noqa: BLE001
        raise _err(e)


@router.post("/{cid}/activate")
def activate_character(cid: str) -> dict:
    try:
        item = characters.switch_to(cid)
        return {"ok": True, "character": item, "active": characters.active_item()}
    except Exception as e:  # noqa: BLE001
        raise _err(e)


@router.patch("/{cid}")
def update_character(cid: str, req: UpdateIn) -> dict:
    try:
        item = characters.update_character(
            cid, name=req.name, petpack_id=req.petpack_id,
            llm_active=req.llm_active, description=req.description,
            llm_api_key=req.llm_api_key, llm_base_url=req.llm_base_url,
            llm_conn_clear=bool(req.llm_conn_clear),
        )
        return {"ok": True, "character": item, "active": characters.active_item()}
    except Exception as e:  # noqa: BLE001
        raise _err(e)


@router.delete("/{cid}")
def delete_character(cid: str) -> dict:
    try:
        out = characters.delete_character(cid)
        return {"ok": True, **out, "active": characters.active_item()}
    except Exception as e:  # noqa: BLE001
        raise _err(e)