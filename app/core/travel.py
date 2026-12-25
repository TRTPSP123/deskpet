"""旅行期怎么说话（2026-12-01 用户定）。

口径（用户原话的意思）：
- 不是只谈旅行，也不是拒绝对话——**日常对话打底，旅行话题当料**；
- 只谈旅行会变成"旅游播报"，听两句就腻；彻底正常又浪费了"它人在外地"；
- 主动开口要少而准：一天 1-2 条，从不催、不打卡、不汇报进度。

这个模块只负责"今天它是不是出门了、去哪儿了"，以及给提示词的那段文字。
频率控制仍走原来的主动消息闸门。
"""
from __future__ import annotations

import math
from typing import Optional


def _truthy(v, default: bool = True) -> bool:
    """开关值统一解释；None/坏值回退 default，数值 0/0.0 与 "0.0" 均为关。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return default
        return float(v) != 0.0
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", "0.0", ""):
        return False
    try:
        f = float(s)
        if math.isfinite(f):
            return f != 0.0
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def enabled() -> bool:
    """用户是否允许它出门旅行（信箱顶栏和设置里同一个开关）。默认开。"""
    try:
        from .. import settings_store

        return _truthy(settings_store.get("travel.enabled", True), default=True)
    except Exception:  # noqa: BLE001
        return True


def today_trip(session_id: str = "") -> Optional[dict]:
    """今天有没有出门旅行；有就返回那一条（含地点、在干什么、几点出的门）。"""
    try:
        from ..memory import activity

        rows = activity.list_day(session_id) or []
        if not isinstance(rows, (list, tuple)):
            return None
        trips = [r for r in rows
                 if isinstance(r, dict) and str(r.get("kind") or "").strip().lower() == "travel"]
        if not trips:
            return None
        return trips[-1]        # 一天可能去两处，取最近那条
    except Exception:  # noqa: BLE001
        return None


def _hour_of(r: dict) -> str:
    try:
        if not isinstance(r, dict):
            return ""
        raw = r.get("ts")
        if raw is None or raw == "":
            raw = r.get("time")
        if isinstance(raw, bool) or raw is None or raw == "":
            return ""
        f = float(raw)
        if not math.isfinite(f) or f <= 0:
            return ""
        # 兼容秒/毫秒/微秒时间戳；超大值循环降到秒
        while f > 1e12:
            f /= 1000.0
        from datetime import datetime
        h = datetime.fromtimestamp(f).hour
        return f"{h} 点"
    except Exception:  # noqa: BLE001
        return ""


def trip_line(session_id: str = "", for_proactive: bool = False) -> str:
    """拼给模型看的那段。for_proactive=True 时更强调"主动开口的规矩"。"""
    t = today_trip(session_id)
    if not t:
        return ""
    place = str(t.get("title") or "").strip()
    detail = str(t.get("detail") or "").strip()
    if len(place) > 60:
        place = place[:59] + "…"
    if len(detail) > 300:
        detail = detail[:299] + "…"
    if not place:
        return ""
    head = f"\n【今天你出门了】去了{place}"
    hh = _hour_of(t)
    if hh:
        head += f"（{hh}出的门）"
    head += "。"
    if detail:
        head += f"当时是这样：{detail}\n"
    else:
        head += "\n"
    if for_proactive:
        return head + (
            "这一句可以就近讲这件小事——走累了、吃到什么、躲雨、路上那点没意思的念头，"
            "但**不是播报行程**：不念景点介绍、不说「今天去了哪几个地方」、不列清单。\n"
            "今天最多再主动开口一条，说完就收；"
            "**绝不催**：不许问「你怎么没回我」、不许提明信片收到没有、不许说「第几天了」。\n"
        )
    return head + (
        "你人在外面，但说话还是平时的样子，别切换成导游腔。"
        "他问起今天，就挑一件具体的小事讲两句；他没问、在聊别的（工作、家里、娃），"
        "照常答，别硬拗回旅行。不用汇报行程，也不用提明信片。\n"
    )
