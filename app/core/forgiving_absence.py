# -*- coding: utf-8 -*-
"""K457–K476 不记仇的小假期（Forgiving Absence）。

- 纯本地、确定性、0 LLM、0 联网、0 新表：只在 settings_store 的 `grace.away` 里存一个到期时间与天数。
- 用户主动点 1 / 3 / 7 天小假期：期间自动通道全部挂起，开始与结束时都重置喝水/起身提醒，
  不攒提醒、不追着补、回来不立刻弹旧提醒。
- 到点自动结算或提前回来：24 小时内显示一次「欢迎回来」，说明没攒提醒也没记欠账；
  之后自动回到日常，不需要用户手动清理。
- 失败安全：状态缺失/损坏一律按日常处理；不读屏幕、不记录用户去了哪、不调模型。
"""
from __future__ import annotations

import json
import math
import threading
import time

from .. import settings_store

AWAY_DAYS = (1, 3, 7)
DAY_MS = 24 * 3600 * 1000
WELCOME_WINDOW_MS = 24 * 3600 * 1000
KEY = "grace.away"
MANUAL_CHANNELS = ("manual", "card", "open")
LOCK = threading.RLock()

NORMAL_LINE = "你出门几天，它不攒提醒、不追着补，回来也不用道歉。"
AWAY_LINE = "这几天它自己待着：不攒提醒，也不追着补小事。"
AWAY_SUB = "回来那天不用补，今天照常就行。"
RETURNED_LINE = "这几天它没攒提醒，也没记欠账；今天从零开始就好。"
WELCOME_LINE = "欢迎回来。这几天它没攒提醒，也没记欠账，今天从零开始就好。"
LIMITS_NOTE = "小假期只在本地记一个到期时间，不联网、不调模型。"
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _empty() -> dict:
    return {"started_at": 0, "until": 0, "days": 0, "returned_at": 0, "returned_days": 0}


def _int(v, default: int = 0) -> int:
    if isinstance(v, bool):
        return int(default)
    try:
        return int(v)
    except Exception:
        return int(default)


def _valid_nonneg_number(v) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(f) and f >= 0


def _load() -> dict:
    """从本地设置读状态，损坏/缺字段按日常处理。"""
    try:
        raw = settings_store.get(KEY, "")
        if isinstance(raw, dict):
            data = raw
        else:
            data = json.loads(str(raw or "{}"))
        if not isinstance(data, dict):
            return _empty()
        out = _empty()
        started_ok = (_valid_nonneg_number(data.get("started_at"))
                      and _int(data.get("started_at"), 0) > 0)
        for k in out:
            out[k] = max(0, _int(data.get(k), 0))
        if out["days"] not in AWAY_DAYS:
            out["days"] = 0
        if out["returned_days"] not in AWAY_DAYS:
            out["returned_days"] = 0
        # 损坏/半截状态按日常处理：缺开始时间、天数非法、到期<=开始 都不算有效假期；
        # K649/B14：缺失或 0 开始时间（半截写入）仍按损坏处理；bool/负数/NaN 也拒绝。
        if out["until"] > 0 and (out["days"] <= 0 or not started_ok
                                 or out["until"] <= out["started_at"]):
            out["until"] = 0
            out["days"] = 0
            out["started_at"] = 0
        # 正在假期中时清掉上一轮遗留的欢迎字段，保持状态单一
        if out["until"] > 0:
            out["returned_at"] = 0
            out["returned_days"] = 0
        if out["returned_at"] > 0 and out["returned_days"] <= 0:
            out["returned_at"] = 0
        return out
    except Exception:
        return _empty()


def _save(data: dict) -> None:
    settings_store.set(KEY, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _fmt_until(ms: int) -> str:
    try:
        lt = time.localtime(float(ms) / 1000.0)
        return "%d月%d日 %s" % (lt.tm_mon, lt.tm_mday, _WEEKDAYS[lt.tm_wday])
    except Exception:
        return ""


def _remaining_text(remaining_ms: int) -> str:
    if remaining_ms <= 0:
        return ""
    total_min = max(1, int((remaining_ms + 59999) // 60000))
    days, rem = divmod(total_min, 1440)
    hours = rem // 60
    if days > 0:
        return "还有 %d 天%s" % (days, (" %d 小时" % hours) if hours else "")
    if hours > 0:
        return "还有 %d 小时" % hours
    return "不到 1 小时"


def _reset_reminders(now: int) -> None:
    """提醒时间表清零（失败安全；不反向依赖提醒模块的初始化）。"""
    try:
        from . import gentle_reminders
        gentle_reminders.reset_for_grace(now)
    except Exception:
        pass


def _settle(now: int) -> tuple[dict, bool, bool]:
    """结算到期/欢迎窗口；返回 (state, changed, need_reset_reminders)。幂等。

    不在 LOCK 内调用 _reset_reminders：gentle_reminders.status 会持有提醒锁再读本模块，
    若本模块持锁反向拿提醒锁会形成 ABBA 死锁，所以由调用方释放 LOCK 后再重置。
    """
    data = _load()
    changed = False
    need_reset = False
    if data["until"] > 0 and now >= data["until"]:
        data["returned_at"] = now
        data["returned_days"] = data["days"]
        data["until"] = 0
        data["started_at"] = 0
        data["days"] = 0
        _save(data)
        need_reset = True
        changed = True
    if data["returned_at"] > 0 and now - data["returned_at"] > WELCOME_WINDOW_MS:
        data["returned_at"] = 0
        data["returned_days"] = 0
        _save(data)
        changed = True
    return data, changed, need_reset


def _phase(data: dict, now: int) -> str:
    if data["until"] > 0 and data["until"] > now:
        return "away"
    if data["returned_at"] > 0 and 0 <= now - data["returned_at"] <= WELCOME_WINDOW_MS:
        return "returned"
    return "normal"


def _snapshot_from(data: dict, now: int) -> dict:
    phase = _phase(data, now)
    away = phase == "away"
    returned = phase == "returned"
    until = int(data["until"]) if away else 0
    remaining = max(0, until - now) if away else 0
    until_text = _fmt_until(until) if away else ""
    return {
        "ok": True,
        "phase": phase,
        "active": away,
        "away": away,
        "welcome": returned,
        "days": int(data["days"]) if away else 0,
        "started_at": int(data["started_at"]) if away else 0,
        "until": until,
        "until_text": until_text,
        "remaining_ms": remaining,
        "remaining_text": _remaining_text(remaining) if away else "",
        "returned_at": int(data["returned_at"]) if returned else 0,
        "returned_days": int(data["returned_days"]) if returned else 0,
        "normal_line": NORMAL_LINE,
        "away_line": AWAY_LINE,
        "away_sub": AWAY_SUB,
        "returned_line": RETURNED_LINE,
        "welcome_line": WELCOME_LINE if returned else "",
        "limits_note": LIMITS_NOTE,
        "options": list(AWAY_DAYS),
        "updated_at": now,
    }


def snapshot(now_ms: int | None = None) -> dict:
    """当前小假期快照；到期自动结算（幂等、只写本地到期状态并重置提醒时间表）。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        data, _, need_reset = _settle(now)
    if need_reset:
        _reset_reminders(now)
    return _snapshot_from(data, now)


def brief(now_ms: int | None = None) -> dict:
    """给其他模块的简短状态（不含文案与选项）。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        data, _, need_reset = _settle(now)
        phase = _phase(data, now)
        out = {"phase": phase, "active": phase == "away", "welcome": phase == "returned",
               "until": int(data["until"]) if phase == "away" else 0,
               "until_text": _fmt_until(int(data["until"])) if phase == "away" else ""}
    if need_reset:
        _reset_reminders(now)
    return out


def _validate_days(days) -> int:
    if isinstance(days, bool) or not isinstance(days, (int, str)):
        raise ValueError("days must be one of 1, 3, 7")
    s = str(days).strip()
    try:
        d = int(s)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("days must be one of 1, 3, 7") from exc
    if d not in AWAY_DAYS or s != str(d):
        raise ValueError("days must be one of 1, 3, 7")
    return d


def start(days, now_ms: int | None = None) -> dict:
    """开始 1 / 3 / 7 天小假期：立刻清空提醒挂起与旧时间表，不让旧提醒跟到假期/回来。"""
    d = _validate_days(days)
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        _settle(now)
        data = _empty()
        data["started_at"] = now
        data["until"] = now + d * DAY_MS
        data["days"] = d
        _save(data)
    _reset_reminders(now)
    return _snapshot_from(data, now)


def end_early(now_ms: int | None = None) -> dict:
    """提前回来：与到期结算同一路径，不补旧提醒；不在假期里时幂等返回当前状态。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    need_reset = False
    with LOCK:
        data, _, need_reset = _settle(now)
        phase = _phase(data, now)
        if phase == "away":
            data["returned_at"] = now
            data["returned_days"] = data["days"]
            data["until"] = 0
            data["started_at"] = 0
            data["days"] = 0
            _save(data)
            need_reset = True
            phase = "returned"
    if need_reset:
        _reset_reminders(now)
    return _snapshot_from(data, now)


def allows(channel: str = "proactive", now_ms: int | None = None) -> bool:
    """小假期中自动通道全拒；manual/card/open 永远放行。"""
    ch = str(channel or "").strip().lower()
    if ch in MANUAL_CHANNELS:
        return True
    try:
        return not brief(now_ms).get("active")
    except Exception:
        return True


def suppresses(channel: str = "proactive", now_ms: int | None = None) -> bool:
    return not allows(channel, now_ms=now_ms)


def quiet_reason(now_ms: int | None = None) -> str:
    """给小假期统一安静原因：away → grace_away，其余空串；顺带处理到期结算。"""
    try:
        return "grace_away" if brief(now_ms).get("active") else ""
    except Exception:
        return ""


def reset_for_test() -> None:
    """测试用：清空本地状态（不触碰其他设置）。"""
    with LOCK:
        try:
            settings_store.set(KEY, "")
        except Exception:
            pass