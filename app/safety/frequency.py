"""主动消息频率治理。对应文档 11.1。"""
from __future__ import annotations

import datetime
import time


def _now_ms() -> int:
    return int(time.time() * 1000)


def is_quiet_time(now: datetime.datetime | None = None) -> bool:
    """静默时段 23:00–08:00 不主动。"""
    now = now or datetime.datetime.now()
    return now.hour >= 23 or now.hour < 8


def can_fire(session_id: str, rule_type: str, cooldown_hours: int = 24, daily_limit: int = 3) -> bool:
    """检查某类主动消息能否触发（冷却 + 每日上限）。"""
    from .. import db

    conn = db.get_conn()
    if is_quiet_time():
        return False
    # 「别打扰」开着就不主动说话（用户自己按的，优先于一切频率规则）
    try:
        from ..api.features import focus_on
        if focus_on():
            return False
    except Exception:
        pass
    # 全屏（看视频/开会/游戏）自动安静：只判断窗口是否铺满屏幕，不读内容
    try:
        from .. import settings_store
        auto = settings_store.get("ui.focus_auto", True)
        if str(auto).strip().lower() not in ("0", "false", "off", "none", ""):
            from .foreground import fullscreen_active
            if fullscreen_active():
                return False
    except Exception:
        pass
    # K437–K456：场合感礼仪统一门禁（开会/全屏让路、写东西安静）
    try:
        from ..core import context_etiquette
        if not context_etiquette.allows("proactive"):
            return False
    except Exception:
        pass
    # K457–K476：不记仇的小假期——期间不发自动主动消息，也不攒到回来补发
    try:
        from ..core import forgiving_absence
        if not forgiving_absence.allows("proactive"):
            return False
    except Exception:
        pass
    # K497–K516：安静一会儿——用户主动点的定时勿扰，期间不发自动主动消息
    try:
        from ..core import quiet_spell
        if not quiet_spell.allows("proactive"):
            return False
    except Exception:
        pass
    # 今日主动总数
    today_start = int(datetime.datetime.combine(datetime.date.today(), datetime.time.min).timestamp() * 1000)
    n_today = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive' "
        "AND status='normal' AND time>=?",
        (session_id, today_start),
    ).fetchone()["c"]
    if n_today >= daily_limit:
        return False
    # 同类冷却；规则被显式停用（enabled=0）时不允许触发
    row = conn.execute(
        "SELECT enabled, last_fired_at FROM proactive_rules WHERE type=? "
        "ORDER BY enabled DESC LIMIT 1", (rule_type,)
    ).fetchone()
    if row and not int(row["enabled"] or 0):
        return False
    if row and row["last_fired_at"]:
        if (_now_ms() - row["last_fired_at"]) < cooldown_hours * 3600 * 1000:
            return False
    return True


def mark_fired(rule_type: str) -> None:
    from .. import db

    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        row = conn.execute("SELECT id FROM proactive_rules WHERE type=?", (rule_type,)).fetchone()
        if row:
            conn.execute("UPDATE proactive_rules SET last_fired_at=? WHERE type=?", (now, rule_type))
        else:
            conn.execute(
                "INSERT INTO proactive_rules(id, type, condition, cooldown_sec, daily_limit, enabled, last_fired_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (__import__("uuid").uuid4().hex, rule_type, "", 86400, 3, 1, now),
            )
        conn.commit()
