"""K331 轻提醒：喝水 / 起身走两步。

- 本地确定性状态机，默认关；不调模型、不联网、不弹系统通知、不响铃。
- 懒触发：只在轮询 `status()` 时推进定时，不跑后台线程；桌宠没开着时不会攒一堆提醒，
  开窗后最多补提醒一次。
- ack：点「喝过了 / 起来走过了」，从现在重新计时。
- snooze：点「等会儿」，默认 10 分钟后再冒泡（原间隔不重置）。
- 免打扰/专注、全屏自动安静、深夜（跟随「深夜和清晨不主动打扰」开关）只挂起不打断。
"""
from __future__ import annotations

import math
import threading
import time

from .. import settings_store

KINDS = ("water", "stand")
SNOOZE_DEFAULT_MIN = 10
SNOOZE_MAX_MIN = 60
LOCK = threading.RLock()

META = {
    "water": {
        "icon": "💧",
        "title": "喝口水",
        "text": "忙了这么久，先喝两口水再继续吧。",
        "cta": "喝过了",
        "done": "喝过啦，继续加油。",
        "default_min": 60,
    },
    "stand": {
        "icon": "🌿",
        "title": "起来走两步",
        "text": "坐得有点久啦，站起来伸个懒腰吧。",
        "cta": "起来走过了",
        "done": "起来活动过就好。",
        "default_min": 60,
    },
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _truthy(v, default: bool = False) -> bool:
    """容错布尔：数值 0/0.0 与明确 false 词为假；坏值/None 回退 default。"""
    if isinstance(v, bool):
        return v
    if v is None:
        return bool(default)
    if isinstance(v, (int, float)):
        f = float(v)
        return math.isfinite(f) and f != 0 if math.isfinite(f) else bool(default)
    s = str(v).strip().lower()
    if s in ("", "0", "false", "off", "no", "none"):
        return False
    if s in ("1", "true", "on", "yes"):
        return True
    try:
        f = float(s)
    except ValueError:
        return bool(default)
    return math.isfinite(f) and f != 0 if math.isfinite(f) else bool(default)


def _int(v, default: int = 0) -> int:
    try:
        return int(float(str(v if v is not None else "").strip() or default))
    except Exception:
        return int(default)


def _norm_kind(kind: str) -> str:
    k = str(kind or "").strip().lower()
    if k not in KINDS:
        raise ValueError("kind must be water or stand")
    return k


def _interval(kind: str) -> int:
    raw = _int(settings_store.get(f"reminder.{kind}_minutes", META[kind]["default_min"]),
               META[kind]["default_min"])
    return max(30, min(240, raw))


def _key(kind: str, suffix: str) -> str:
    return f"reminder.{kind}_{suffix}"


def _quiet_reason(now_ms: int) -> str:
    """返回安静原因：focus / fullscreen / night；空串表示可以冒泡。"""
    try:
        until = _int(settings_store.get("ui.focus_until", "0"))
        if until > now_ms:
            return "focus"
    except Exception:
        pass
    try:
        auto = _truthy(settings_store.get("ui.focus_auto", True), default=True)
        if auto:
            from ..safety.foreground import fullscreen_active
            if fullscreen_active():
                return "fullscreen"
    except Exception:
        pass
    try:
        # K437–K456：场合感礼仪（开会/全屏让路、写东西安静陪着）——挂起不丢，离开场合后照常补冒
        from . import context_etiquette
        er = context_etiquette.quiet_reason()
        if er:
            return er
    except Exception:
        pass
    try:
        # K457–K476：不记仇的小假期——期间不冒提醒，开始时已清空待冒，结束也不补旧提醒
        from . import forgiving_absence
        gr = forgiving_absence.quiet_reason(now_ms)
        if gr:
            return gr
    except Exception:
        pass
    try:
        # K497–K516：安静一会儿——期间只挂起不丢，安静结束后最多各补冒一次
        from . import quiet_spell
        qr = quiet_spell.quiet_reason(now_ms)
        if qr:
            return qr
    except Exception:
        pass
    try:
        if _truthy(settings_store.get("proactive.quiet_respect", True), default=True):
            hour = time.localtime(now_ms / 1000.0).tm_hour
            if hour >= 23 or hour < 6:
                return "night"
    except Exception:
        pass
    return ""


def _tick_kind(kind: str, now_ms: int) -> dict:
    enabled = _truthy(settings_store.get(f"reminder.{kind}_on", False))
    minutes = _interval(kind)
    next_at = _int(settings_store.get(_key(kind, "next_at"), "0"))
    pending = _truthy(settings_store.get(_key(kind, "pending"), False))
    snooze_until = _int(settings_store.get(_key(kind, "snooze_until"), "0"))
    last_done = _int(settings_store.get(_key(kind, "last_done_at"), "0"))
    if not enabled:
        # 关掉时把内部定时清干净：下次再打开从现在重新计时，不补旧提醒。
        if pending or next_at or snooze_until:
            settings_store.set(_key(kind, "pending"), "0")
            settings_store.set(_key(kind, "snooze_until"), "0")
            settings_store.set(_key(kind, "next_at"), "0")
        return {"kind": kind, "enabled": False, "minutes": minutes, "pending": False,
                "due": False, "suppressed": "", "next_at": 0, "snooze_until": 0,
                "last_done_at": last_done}
    if next_at <= 0:
        next_at = now_ms + minutes * 60000
        settings_store.set(_key(kind, "next_at"), str(next_at))
    if pending and snooze_until and snooze_until <= now_ms:
        snooze_until = 0
        settings_store.set(_key(kind, "snooze_until"), "0")
    if now_ms >= next_at and not pending:
        pending = True
        settings_store.set(_key(kind, "pending"), "1")
        next_at = now_ms + minutes * 60000
        settings_store.set(_key(kind, "next_at"), str(next_at))
    return {"kind": kind, "enabled": True, "minutes": minutes, "pending": bool(pending),
            "due": False, "suppressed": "", "next_at": next_at,
            "snooze_until": snooze_until, "last_done_at": last_done}


def _status_locked(now_ms: int) -> dict:
    quiet = _quiet_reason(now_ms)
    items: list[dict] = []
    reminders: list[dict] = []
    for kind in KINDS:
        st = _tick_kind(kind, now_ms)
        suppressed = ""
        if st["enabled"] and st["pending"]:
            if st["snooze_until"] > now_ms:
                suppressed = "snoozed"
            elif quiet:
                suppressed = quiet
        st["suppressed"] = suppressed
        st["due"] = bool(st["enabled"] and st["pending"] and not suppressed)
        items.append(st)
        if st["due"]:
            meta = META[kind]
            reminders.append({"kind": kind, "icon": meta["icon"], "title": meta["title"],
                              "text": meta["text"], "cta": meta["cta"], "done": meta["done"],
                              "minutes": st["minutes"], "next_at": st["next_at"]})
    return {"ok": True,
            "enabled": {st["kind"]: st["enabled"] for st in items},
            "intervals": {st["kind"]: st["minutes"] for st in items},
            "quiet": quiet,
            "reminders": reminders,
            "items": items}


def status(now_ms: int | None = None) -> dict:
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        return _status_locked(now)


def ack(kind: str, now_ms: int | None = None) -> dict:
    """点「喝过了 / 起来走过了」：清 pending，从现在重新计时。"""
    k = _norm_kind(kind)
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        minutes = _interval(k)
        settings_store.set(_key(k, "pending"), "0")
        settings_store.set(_key(k, "snooze_until"), "0")
        settings_store.set(_key(k, "last_done_at"), str(now))
        settings_store.set(_key(k, "next_at"), str(now + minutes * 60000))
        return _status_locked(now)


def snooze(kind: str, minutes: int = SNOOZE_DEFAULT_MIN, now_ms: int | None = None) -> dict:
    """点「等会儿」：挂起指定分钟后再冒泡；默认 10 分钟，范围 1–60。"""
    k = _norm_kind(kind)
    now = int(now_ms if now_ms is not None else _now_ms())
    try:
        if isinstance(minutes, bool):
            raise ValueError("bool")
        mins = int(minutes)
    except Exception:
        mins = SNOOZE_DEFAULT_MIN
    mins = max(1, min(SNOOZE_MAX_MIN, mins))
    with LOCK:
        if _truthy(settings_store.get(f"reminder.{k}_on", False)):
            # 只在已经到点挂起（pending=1）时顺延；提醒还没到点时 snooze 不能提前造一条 pending
            if _truthy(settings_store.get(_key(k, "pending"), False)):
                settings_store.set(_key(k, "snooze_until"), str(now + mins * 60000))
        return _status_locked(now)


def reset_for_grace(now_ms: int | None = None) -> dict:
    """K457–K476：小假期开始/结束时清零提醒时间表。

    清 pending / snooze_until / next_at，保留 last_done_at；不删开关和间隔。
    下次 status() 会按现在重新计时，不会补弹几天前的旧提醒。
    """
    now = int(now_ms if now_ms is not None else _now_ms())
    with LOCK:
        for kind in KINDS:
            settings_store.set(_key(kind, "pending"), "0")
            settings_store.set(_key(kind, "snooze_until"), "0")
            settings_store.set(_key(kind, "next_at"), "0")
    return {"ok": True, "reset": list(KINDS), "at": now}
