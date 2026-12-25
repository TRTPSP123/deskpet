# -*- coding: utf-8 -*-
"""小桌养成接口（K656）：状态、照料、签到、成就、装扮铺与周记。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..core.safe import log_exc
from ..tasks import pet_care

router = APIRouter()


class CareActionIn(BaseModel):
    action: str = ""


class CareItemIn(BaseModel):
    item_id: str = ""


def _fail(where: str, exc: Exception) -> dict:
    log_exc("pet_care_api." + where, exc)
    return {"ok": False, "error": "读取养成数据失败：%s" % type(exc).__name__}


@router.get("/api/care/state")
def care_state() -> dict:
    try:
        return pet_care.state_snapshot()
    except Exception as exc:  # noqa: BLE001
        return _fail("state", exc)


@router.get("/api/care/overview")
def care_overview() -> dict:
    try:
        return pet_care.overview()
    except Exception as exc:  # noqa: BLE001
        return _fail("overview", exc)


@router.post("/api/care/action")
def care_action(req: CareActionIn) -> dict:
    try:
        return pet_care.perform_action(req.action)
    except Exception as exc:  # noqa: BLE001
        return _fail("action", exc)


@router.post("/api/care/checkin")
def care_checkin() -> dict:
    try:
        return pet_care.checkin()
    except Exception as exc:  # noqa: BLE001
        return _fail("checkin", exc)


@router.post("/api/care/shop/buy")
def care_buy(req: CareItemIn) -> dict:
    try:
        return pet_care.buy_item(req.item_id)
    except Exception as exc:  # noqa: BLE001
        return _fail("buy", exc)


@router.post("/api/care/equip")
def care_equip(req: CareItemIn) -> dict:
    try:
        return pet_care.equip_item(req.item_id)
    except Exception as exc:  # noqa: BLE001
        return _fail("equip", exc)