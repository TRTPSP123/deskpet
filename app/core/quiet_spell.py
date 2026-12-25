# -*- coding: utf-8 -*-
"""K497–K516 安静一会儿（Quiet Spell）。

- 纯本地、确定性、0 LLM、0 联网、0 新表：只在 settings_store 的 `quiet.spell`
  里存一个开始时间、到期时间与所选分钟数。
- 用户主动点 30 分钟 / 1 小时 / 2 小时：期间自动通道（主动消息、自主探索、自动气泡、
  自动提醒）全部挂起；但**不隐藏桌宠、不丢提醒**——喝水/起身提醒只是挂起等你，
  安静结束后最多各补冒一次，不重置计时、不记欠账。
- 到点自动结算，并留 5 分钟的「刚结束」可见确认（安静结束啦，刚才没攒提醒），
  然后自动回日常，不需要手动清理；也可以提前结束。
- 失败安全：状态缺失/损坏一律按日常处理；不读屏幕、不记录用户做了什么、不调模型。
"""
from __future__ import annotations

import json
import math
import threading
import time

from .. import settings_store

QUIET_MINUTES = (30, 60, 120)
ENDED_WINDOW_MS = 5 * 60 * 1000
KEY = "quiet.spell"
MANUAL_CHANNELS = ("manual", "card", "open")
LOCK = threading.RLock()

NORMAL_LINE = "先忙你的。点一下，它安静一会儿，不冒泡、不催你。"
ACTIVE_LINE = "它先安静一会儿：不冒泡、不提醒，也不走开。"
ACTIVE_SUB = "到点自己恢复；急事点它、叫它，都还在。"
ENDED_LINE = "安静结束啦。刚才没攒提醒，接着照常就好。"
LIMITS_NOTE = "只在本机记一个到期时间；不隐藏桌宠、不读屏、不联网、不调模型。"
OPTION_ITEMS = (
    {"minutes": 30, "label": "安静 30 分", "short": "30 分钟"},
    {"minutes": 60, "label": "安静 1 时", "short": "1 小时"},
    {"minutes": 120, "label": "安静 2 时", "short": "2 小时"},
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _empty() -> dict:
    return {"started_at": 0, "until": 0, "minutes": 0, "ended_at": 0, "ended_minutes": 0}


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
        if out["minutes"] not in QUIET_MINUTES:
            out["minutes"] = 0
        if out["ended_minutes"] not in QUIET_MINUTES:
            out["ended_minutes"] = 0
        # 损坏/半截状态按日常处理：缺开始时间、分钟数非法、到期<=开始 都不算有效安静；
        # K649/B14：缺失或 0 开始时间（半截写入）仍按损坏处理；bool/负数/NaN 也拒绝。
        if out["until"] > 0 and (out["minutes"] <= 0 or not started_ok
                                 or out["until"] <= out["started_at"]):
            out["until"] = 0
            out["minutes"] = 0
            out["started_at"] = 0
        # 一次只能有一段：正在安静时忽略旧的 ended 记录
        if out["until"] > 0:
            out["ended_at"] = 0
            out["ended_minutes"] = 0
        if out["ended_at"] > 0 and out["ended_minutes"] <= 0:
            out["ended_at"] = 0
        return out
    except Exception:
        return _empty()


def _save(data: dict) -> None:
    settings_store.set(KEY, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _fmt_until(ms: int, now: int) -> str:
    """到期时刻：今天内显示 HH:MM，跨到明天/更远带日期。"""
    try:
        tgt = time.localtime(float(ms) / 1000.0)
        cur = time.localtime(float(now) / 1000.0)
        hm = "%02d:%02d" % (tgt.tm_hour, tgt.tm_min)
        if (tgt.tm_year, tgt.tm_yday) == (cur.tm_year, cur.tm_yday):
            return hm
        # 明天（按本地日期差判断）
        cur_day = time.mktime((cur.tm_year, cur.tm_mon, cur.tm_mday, 0, 0, 0, 0, 0, -1))
        tgt_day = time.mktime((tgt.tm_year, tgt.tm_mon, tgt.tm_mday, 0, 0, 0, 0, 0, -1))
        days = int(round((tgt_day - cur_day) / 86400.0))
        if days == 1:
            return "明天 " + hm
        return "%d月%d日 %s" % (tgt.tm_mon, tgt.tm_mday, hm)
    except Exception:
        return ""


def _remaining_text(remaining_ms: int) -> str:
    if remaining_ms <= 0:
        return ""
    total_min = max(1, int((remaining_ms + 59999) // 60000))
    hours, mins = divmod(total_min, 60)
    if hours > 0:
        return "还有 %d 小时%s" % (hours, (" %d 分钟" % mins) if mins else "")
    return "还有 %d 分钟" % total_min


def _settle(now: int) -> tuple[dict, bool]:
    """到期自动结算：只写本地状态，不碰提醒（提醒在安静结束后自然补冒）。"""
    data = _load()
    changed = False
    if data["until"] > 0 and now >= data["until"]:
        data["ended_at"] = int(data["until"])
        data["ended_minutes"] = int(data["minutes"])
        data["until"] = 0
        data["started_at"] = 0
        data["minutes"] = 0
        _save(data)
        changed = True
    if data["ended_at"] > 0 and now - data["ended_at"] > ENDED_WINDOW_MS:
        data["ended_at"] = 0
        data["ended_minutes"] = 0
        _save(data)
        changed = True
    return data, changed


def _phase(data: dict, now: int) -> str:
    if data["until"] > 0 and data["until"] > now:
        return "quiet"
    if data["ended_at"] > 0 and 0 <= now - data["ended_at"] <= ENDED_WINDOW_MS:
        return "ended"
    return "normal"


def _snapshot_from(data: dict, now: int) -> dict:
    phase = _phase(data, now)
    active = phase == "quiet"
    ended = phase == "ended"
    until = int(data["until"]) if active else 0
    remaining = max(0, until - now) if active else 0
    until_text = _fmt_until(until, now) if active else ""
    cur_label = ""
    if active:
        cur_label = "安静 %s" % (
            "30 分钟" if data["minutes"] == 30 else ("1 小时" if data["minutes"] == 60 else "2 小时"))
    return {
        "ok": True,
        "phase": phase,
        "active": active,
        "ended": ended,
        "minutes": int(data["minutes"]) if active else 0,
        "started_at": int(data["started_at"]) if active else 0,
        "until": until,
        "until_text": until_text,
        "remaining_ms": remaining,
        "remaining_text": _remaining_text(remaining) if active else "",
        "ended_at": int(data["ended_at"]) if ended else 0,
        "ended_minutes": int(data["ended_minutes"]) if ended else 0,
        "quiet_label": cur_label,
        "normal_line": NORMAL_LINE,
        "active_line": ACTIVE_LINE,
        "active_sub": ACTIVE_SUB,
        "ended_line": ENDED_LINE,
        "limits_note": LIMITS_NOTE,
        "options": list(QUIET_MINUTES),
        "option_items": [dict(x) for x in OPTION_ITEMS],
        "updated_at": now,
    }


def snapshot(now_ms: int | None = None) -> dict:
    """当前安静快照；到期自动结算（幂等）。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        data, _ = _settle(now)
        return _snapshot_from(data, now)


def brief(now_ms: int | None = None) -> dict:
    """给其他模块的简短状态。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        data, _ = _settle(now)
        phase = _phase(data, now)
        active = phase == "quiet"
        until = int(data["until"]) if active else 0
        return {"phase": phase, "active": active,
                "minutes": int(data["minutes"]) if active else 0,
                "until": until,
                "until_text": _fmt_until(until, now) if active else ""}


def _validate_minutes(minutes) -> int:
    if isinstance(minutes, bool) or not isinstance(minutes, (int, str)):
        raise ValueError("minutes must be one of 30, 60, 120")
    raw = str(minutes)
    s = raw.strip()
    if s != raw:
        raise ValueError("minutes must be one of 30, 60, 120")
    try:
        m = int(s)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("minutes must be one of 30, 60, 120") from exc
    if m not in QUIET_MINUTES or s != str(m):
        raise ValueError("minutes must be one of 30, 60, 120")
    return m


def start(minutes, now_ms: int | None = None) -> dict:
    """开始安静一段时间；正在安静时重复点会按新时长重新计时。不动提醒时间表。"""
    m = _validate_minutes(minutes)
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        _settle(now)
        data = _empty()
        data["started_at"] = now
        data["until"] = now + m * 60000
        data["minutes"] = m
        _save(data)
        return _snapshot_from(data, now)


def stop(now_ms: int | None = None) -> dict:
    """提前结束：进入 5 分钟「刚结束」确认；不在安静里时幂等返回当前状态。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        data, _ = _settle(now)
        if _phase(data, now) == "quiet":
            data["ended_at"] = now
            data["ended_minutes"] = int(data["minutes"])
            data["until"] = 0
            data["started_at"] = 0
            data["minutes"] = 0
            _save(data)
        return _snapshot_from(data, now)


def allows(channel: str = "proactive", now_ms: int | None = None) -> bool:
    """安静中自动通道全拒；manual/card/open 永远放行。"""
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
    """统一安静原因：安静中 → quiet_spell，其余空串；顺带处理到期结算。"""
    try:
        return "quiet_spell" if brief(now_ms).get("active") else ""
    except Exception:
        return ""


def reset_for_test() -> None:
    """测试用：清空本地状态（不触碰其他设置）。"""
    with LOCK:
        try:
            settings_store.set(KEY, "")
        except Exception:
            pass