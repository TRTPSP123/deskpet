# -*- coding: utf-8 -*-
"""在场状态机（2.1.23，2026-12-16）：只回答"人在不在电脑前"，不读屏幕、不读窗口标题、不读按键内容。

Windows 用 GetLastInputInfo 拿「距上次键鼠输入多少秒」——和屏保判定同一来源的系统空闲时间，
只知道"有没有动过鼠标/键盘"，不知道你按了什么。再叠加已有的四个闸门（专注陪伴 / 别打扰 /
全屏 / 深夜），合成一个状态给界面与动作表用：

    focus   陪你专注中（番茄钟）
    quiet   你开了别打扰，或前台全屏
    sleep   深夜（23:00–07:00）
    away    离开 ≥ 10 分钟 → 它打个盹
    back    刚回来（只亮 25 秒，一次离开只问候一次，30 分钟冷却）
    idle    人在，但手停了 2 分钟以上 → 它可以自己找点小动作
    active  人在用电脑

纯只读：不写库、不联网。非 Windows / 拿不到空闲时间时一律返回 active —— 等于没这功能，绝不误判"离开"。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

AWAY_SEC = 600          # 10 分钟没有任何键鼠输入 → 算离开
IDLE_SEC = 120          # 2 分钟没动 → 算"停下来了"
BACK_HOLD = 25.0        # 回来后 "back" 状态亮多久
GREET_COOLDOWN = 1800.0  # 回来问候的冷却：30 分钟里最多问候一次
SLEEP_HOURS = (23, 7)   # 与 tasks/action.py 的 SLEEP_HOURS 保持一致

_lock = threading.Lock()
_idle_cache = {"at": 0.0, "value": None}
_TTL = 2.0

_ST = {
    "away": False,      # 上一拍是不是 away
    "since": 0.0,       # 当前状态从什么时候开始（monotonic）
    "last_state": "",
    "back_until": 0.0,
    "greeted_at": 0.0,
    "pending_greet": False,
}

LABELS = {
    "focus": "陪你专注中",
    "quiet": "安静中",
    "sleep": "深夜，它睡着了",
    "away": "你离开了，它打个盹",
    "away_holiday": "你出门了，它自己待会儿",
    "quiet_spell": "你说先安静一会儿",
    "back": "你回来啦",
    "idle": "你停了手，它自己待会儿",
    "active": "你在，它醒着",
}


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_ulong)]


def _probe_idle_windows() -> float | None:
    """距上次键鼠输入的秒数；拿不到返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        li = _LASTINPUTINFO()
        li.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(li)):
            return None
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        tick = int(kernel32.GetTickCount64())
        # dwTime 是 32 位毫秒计数，会回绕；取低 32 位对齐
        elapsed_ms = (tick & 0xFFFFFFFF) - int(li.dwTime)
        if elapsed_ms < 0:
            elapsed_ms += 0x100000000
        return max(0.0, elapsed_ms / 1000.0)
    except Exception:
        return None


def idle_seconds() -> float | None:
    """系统空闲秒数（带 2 秒缓存）。非 Windows 返回 None。"""
    now = time.monotonic()
    with _lock:
        if now - _idle_cache["at"] < _TTL and _idle_cache["value"] is not None:
            return _idle_cache["value"]
    val = _probe_idle_windows()
    with _lock:
        _idle_cache["at"] = now
        _idle_cache["value"] = val
    return val


def _minute_left(until_ms: int) -> int:
    import math
    return max(0, int(math.ceil((until_ms - int(time.time() * 1000)) / 60000.0)))


def snapshot() -> dict:
    """当前在场状态。每次调用推进一次状态机（幂等，可以 15 秒轮询）。"""
    from ..api import features as _feat
    from .. import settings_store

    now = time.monotonic()
    wall = time.localtime()
    hour = wall.tm_hour

    pomo = None
    try:
        pomo = _feat.focus_session_status()
    except Exception:
        pomo = None
    # 专注入口已合并到专注舱：番茄钟「专注」阶段进行中，同样算在场状态 focus
    # （原「陪你专注」能力保留在 /api/focus/session 兼容旧调用，界面不再单开入口）。
    if not (pomo and pomo.get("on")):
        try:
            from . import focus_timer as _focus_timer
            snap = _focus_timer.timer_snapshot()
            if (snap and snap.get("ok") and snap.get("status") == "running"
                    and snap.get("phase") == "focus" and int(snap.get("left_sec") or 0) > 0):
                now_ms = int(snap.get("server_now") or int(time.time() * 1000))
                left = int(snap.get("left_sec") or 0)
                pomo = {
                    "on": True,
                    "minutes": max(1, int(round(int(snap.get("planned_sec") or left * 1000) / 60000.0))),
                    "until": now_ms + left * 1000,
                    "left_sec": left,
                    "done_pending": False,
                    "source": "focus_timer",
                }
        except Exception:
            pass
    quit_manual = False
    try:
        quit_manual = _feat.manual_focus_on()
    except Exception:
        quit_manual = False
    fullscreen = False
    try:
        auto = str(settings_store.get("ui.focus_auto", True)).strip().lower()
        if auto not in ("0", "false", "off", "no", "none", ""):
            from ..safety.foreground import fullscreen_active
            fullscreen = bool(fullscreen_active())
    except Exception:
        fullscreen = False
    etiquette_quiet = False
    etiquette_reason = ""
    try:
        # K437–K456：开会/写东西等场合按「场合礼仪」进入安静，不触发回来问候
        from ..core import context_etiquette
        etiquette_reason = str(context_etiquette.quiet_reason() or "")
        etiquette_quiet = bool(etiquette_reason)
    except Exception:
        etiquette_quiet = False
    grace_away = False
    grace_until_text = ""
    try:
        # K457–K476：不记仇的小假期——你出门了，它自己待着；不催账、不触发回来问候
        from ..core import forgiving_absence
        _gb = forgiving_absence.brief()
        grace_away = bool(_gb.get("active"))
        grace_until_text = str(_gb.get("until_text") or "")
    except Exception:
        grace_away = False
    quiet_spell_on = False
    quiet_until_text = ""
    try:
        # K497–K516：安静一会儿——用户主动点的定时勿扰，不触发回来问候
        from ..core import quiet_spell as _quiet_spell
        _qb = _quiet_spell.brief()
        quiet_spell_on = bool(_qb.get("active"))
        quiet_until_text = str(_qb.get("until_text") or "")
    except Exception:
        quiet_spell_on = False

    idle = idle_seconds()

    # —— 优先级：专注陪伴 > 小假期 > 别打扰/全屏/场合礼仪 > 深夜 > 离开/回来 > 闲/在用 ——
    greet = False
    state = "active"
    if pomo and pomo.get("on"):
        state = "focus"
    elif grace_away:
        state = "away_holiday"
    elif quiet_spell_on:
        state = "quiet_spell"
    elif quit_manual or fullscreen or etiquette_quiet:
        state = "quiet"
    elif hour >= SLEEP_HOURS[0] or hour < SLEEP_HOURS[1]:
        state = "sleep"
    elif idle is None:
        state = "active"          # 非 Windows：不知道就不猜
    else:
        with _lock:
            was_away = _ST["away"]
            if idle >= AWAY_SEC:
                _ST["away"] = True
                state = "away"
            else:
                if was_away:
                    _ST["away"] = False
                    _ST["back_until"] = now + BACK_HOLD
                    if now - _ST["greeted_at"] >= GREET_COOLDOWN or _ST["greeted_at"] <= 0:
                        _ST["greeted_at"] = now
                        _ST["pending_greet"] = True
                if now < _ST["back_until"]:
                    state = "back"
                    if _ST["pending_greet"]:
                        greet = True
                        _ST["pending_greet"] = False
                elif idle >= IDLE_SEC:
                    state = "idle"
                else:
                    state = "active"

    with _lock:
        if _ST["last_state"] != state:
            _ST["last_state"] = state
            _ST["since"] = now
        since_sec = int(now - _ST["since"])

    label = LABELS.get(state, "")
    if state == "quiet":
        if quit_manual:
            label = "安静中（别打扰）"
        elif fullscreen:
            label = "安静中（全屏）"
        elif etiquette_reason == "etiquette_meeting":
            label = "安静中（开会）"
        elif etiquette_reason == "etiquette_work":
            label = "安静中（工作时）"
        elif etiquette_reason.startswith("etiquette_"):
            label = "安静中（场合礼仪）"
        else:
            label = "安静中"
    if state == "focus" and pomo:
        label = "专注中 · 还剩 %d 分钟" % _minute_left(int(pomo.get("until") or 0))
    if state == "sleep":
        label = "深夜了，它先睡"
    if state == "away_holiday":
        label = "你出门了，它自己待会儿" + ((" · 到 %s 回来" % grace_until_text) if grace_until_text else "")
    if state == "quiet_spell":
        label = "你说先安静一会儿" + ((" · 到 %s 再出声" % quiet_until_text) if quiet_until_text else "")

    out = {
        "state": state,
        "label": label,
        "greet": bool(greet),
        "since_sec": since_sec,
        "idle_sec": None if idle is None else int(idle),
        "fullscreen": bool(fullscreen),
        "manual_quiet": bool(quit_manual),
        "hour": hour,
        "grace_away": bool(grace_away),
        "grace_until_text": grace_until_text,
        "quiet_spell": bool(quiet_spell_on),
        "quiet_until_text": quiet_until_text,
    }
    if pomo and pomo.get("on"):
        out["pomodoro"] = {
            "minutes": pomo.get("minutes"),
            "until": pomo.get("until"),
            "left_sec": pomo.get("left_sec"),
            "left_min": pomo.get("left_min"),
        }
    return out


def reset_for_test() -> None:
    """测试用：清内存态。"""
    with _lock:
        _ST.update({"away": False, "since": 0.0, "last_state": "", "back_until": 0.0,
                    "greeted_at": 0.0, "pending_greet": False})