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
    nickname: str = Field("", max_length=24)
    age_stage: str = Field("", max_length=12)
    age: str = Field("", max_length=12)
    gender: str = Field("", max_length=12)
    pronoun: str = Field("", max_length=12)
    self_call: str = Field("", max_length=24)
    call_user: str = Field("", max_length=24)
    address_style: str = Field("", max_length=16)
    aliases: list[str] = Field(default_factory=list)
    personality: dict | None = None


class UpdateIn(BaseModel):
    name: str | None = None
    petpack_id: str | None = None
    llm_active: str | None = None
    description: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_conn_clear: bool = False
    nickname: str | None = None
    age_stage: str | None = None
    age: str | None = None
    gender: str | None = None
    pronoun: str | None = None
    self_call: str | None = None
    call_user: str | None = None
    address_style: str | None = None
    aliases: list[str] | None = None
    personality: dict | None = None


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
        # K680：关系作者须知（只读 5 条，照 CHI 2027 relationship authoring）
        "author_notes": characters.author_notes(),
    }


@router.get("/{cid}")
def get_character(cid: str) -> dict:
    """K680：角色详情只读附带 5 条「关系作者须知」。"""
    try:
        return {
            "ok": True,
            "character": characters.get_item(cid),
            "author_notes": characters.author_notes(),
        }
    except characters.CharacterError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise _err(e)


@router.post("")
def create_character(req: CreateIn) -> dict:
    try:
        item = characters.create_character(
            req.name, petpack_id=req.petpack_id, llm_active=req.llm_active,
            description=req.description, activate=bool(req.activate),
            nickname=req.nickname, age_stage=req.age_stage, age=req.age,
            gender=req.gender, pronoun=req.pronoun, self_call=req.self_call,
            call_user=req.call_user, address_style=req.address_style,
            aliases=req.aliases, personality=req.personality,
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
            nickname=req.nickname, age_stage=req.age_stage, age=req.age,
            gender=req.gender, pronoun=req.pronoun, self_call=req.self_call,
            call_user=req.call_user, address_style=req.address_style,
            aliases=req.aliases, personality=req.personality,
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