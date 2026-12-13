"""天气接口（21.2）：设城市 / 看当前天气。

城市存在 settings 表，不写 config.yaml，避免改用户配置文件。
是否注入对话还受两层控制：config.weather.enabled 与 feature_toggles 的 weather 开关。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..config import config
from ..tools import weather as weather_tool

router = APIRouter()


class CityIn(BaseModel):
    city: str


@router.get("/api/weather")
def get_weather() -> dict:
    city = weather_tool.get_city()
    data = weather_tool.get_current() if city else None
    return {
        "enabled": bool(config.weather_enabled),
        "city": city,
        "line": weather_tool.weather_line() if city else "",
        "data": data,
    }


@router.post("/api/weather")
def set_city(req: CityIn) -> dict:
    res = weather_tool.set_city(req.city)
    if not res["ok"]:
        return {"ok": False, "error": res.get("error", "设置失败"), "city": res["city"]}
    loc = res["resolved"] or {}
    note = ""
    if loc.get("matched") and loc["matched"] != res["city"].strip():
        note = f"已按「{loc['name']}」查。县/区一级暂不支持，自动落到所属市。"
    return {
        "ok": True,
        "city": res["city"],
        "resolved": res["resolved"],
        "note": note,
        "line": weather_tool.weather_line() if res["city"] else "",
    }
