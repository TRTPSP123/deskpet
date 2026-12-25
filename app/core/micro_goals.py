# -*- coding: utf-8 -*-
"""D2 / E2 微型目标与自己的小生活（M2-Prep 影子版，0 LLM、0 主动消息）。

- 每天 2 个确定性小目标（模板轮换，不调模型）；只在 world_state tick 时推进。
- 进步受精力/休息约束；完成给 competence/autonomy 小幅正向增量，过期未完成温和记为
  abandoned（小幅降 competence，不做惩罚、不写 relationship_ledger）。
- 只影响状态核、窗口表达字段与日记素材；**不发送任何主动消息，不向用户派任务**。
"""
from __future__ import annotations

import math
import time
import uuid
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
_TEMPLATES = [
    ("看看窗边有没有新东西", "look_around", 18),
    ("把面前的小角落理一理", "breathe", 18),
    ("认真伸几个懒腰", "yawn", 16),
    ("安静坐一会儿，听一会儿风扇声", "sit", 18),
    ("在窗口边来回走两圈", "peek", 16),
    ("慢慢眨几次眼，发会儿呆", "breathe", 16),
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def day_key(now_ms: int | None = None) -> str:
    ts = (now_ms if now_ms is not None else _now_ms()) / 1000.0
    return datetime.fromtimestamp(ts, _TZ).strftime("%Y-%m-%d")


def _num(value, default: float) -> float:
    if value is None or value == "":
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out if math.isfinite(out) else float(default)


def _int_safe(value, default: int) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            out = float(value)
        except (TypeError, ValueError):
            return int(default)
        return int(out) if math.isfinite(out) else int(default)


def _ensure_table(conn) -> None:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS micro_goals ("
            "id TEXT PRIMARY KEY, day_key TEXT NOT NULL, title TEXT NOT NULL, "
            "action TEXT DEFAULT 'breathe', source TEXT DEFAULT 'template', "
            "status TEXT DEFAULT 'open', progress_ticks INTEGER DEFAULT 0, "
            "target_ticks INTEGER DEFAULT 20, created_at INTEGER NOT NULL, "
            "updated_at INTEGER NOT NULL, finished_at INTEGER)"
        )
    except Exception:
        pass


def goal_rows(conn, day: str | None = None) -> list[dict]:
    _ensure_table(conn)
    d = (str(day).strip() if day is not None else "") or day_key()
    return [dict(r) for r in conn.execute(
        "SELECT * FROM micro_goals WHERE day_key=? ORDER BY created_at, id", (d,)).fetchall()]


def current(conn, now_ms: int | None = None) -> dict | None:
    """给表达层/回放用的当前小目标（只读，不触发 tick）。"""
    try:
        rows = goal_rows(conn, day_key(now_ms))
        if not rows:
            return None
        # 优先展示未完成的那条；都完成就展示最后完成的一条
        open_rows = [r for r in rows if r.get("status") == "open"]
        r = open_rows[0] if open_rows else rows[-1]
        target = max(1, _int_safe(r.get("target_ticks"), 20))
        prog = max(0, _int_safe(r.get("progress_ticks"), 0))
        return {
            "id": r["id"], "title": r["title"], "action": r["action"],
            "status": r["status"],
            "progress": round(max(0.0, min(1.0, prog / float(target))), 2),
        }
    except Exception:
        return None


def _apply(conn, delta: dict, cause: str, now: int) -> None:
    try:
        from . import world_state as ws
        ws.apply_delta(conn, delta, cause_event_id=cause, cause_type="micro_goal", at_ms=now)
    except Exception:
        pass


def ensure_day(conn, now: int | None = None) -> dict:
    """日切：旧日未完成目标温和 abandoned；新的一天生成 2 个模板目标。"""
    _ensure_table(conn)
    now = int(now if now is not None else _now_ms())
    d = day_key(now)
    abandoned = 0
    try:
        stale = conn.execute(
            "SELECT id FROM micro_goals WHERE day_key < ? AND status='open'", (d,)).fetchall()
        if stale:
            with db._lock:
                for r in stale:
                    conn.execute(
                        "UPDATE micro_goals SET status='abandoned', updated_at=? WHERE id=?",
                        (now, r["id"]))
                conn.commit()
            abandoned = len(stale)
            _apply(conn, {"competence": -0.01 * min(abandoned, 2)},
                   f"micro_goal:abandon:{d}:{abandoned}", now)
    except Exception:
        pass
    existing = goal_rows(conn, d)
    created = 0
    if not existing:
        seed = sum(ord(c) for c in d) % len(_TEMPLATES)
        picks = [_TEMPLATES[(seed + i) % len(_TEMPLATES)] for i in range(2)]
        with db._lock:
            # 锁内再确认一次：两个线程同时跨日时，后进来的不能重复发自主感、
            # 也不能把 created 谎报成 2（INSERT OR IGNORE 实际插了 0 行）。
            fresh = conn.execute(
                "SELECT 1 FROM micro_goals WHERE day_key=? LIMIT 1", (d,)).fetchone()
            if not fresh:
                for idx, (title, action, target) in enumerate(picks):
                    gid = f"goal_{d.replace('-', '')}_{idx}"
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO micro_goals(id, day_key, title, action, source, status, "
                        "progress_ticks, target_ticks, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (gid, d, title, action, "template", "open", 0, int(target), now, now))
                    created += max(0, int(cur.rowcount or 0))
                conn.commit()
        if created:
            # 自主感：今天这两件小事是它自己挑的（仅状态核小增量，不通知用户）
            _apply(conn, {"autonomy": 0.02}, f"micro_goal:new:{d}", now)
    return {"day": d, "created": created, "abandoned": abandoned}


def advance(conn, now: int | None = None, state: dict | None = None) -> dict:
    """每个 world tick 调一次：按精力/休息推进小目标，完成给正向增量。"""
    _ensure_table(conn)
    now = int(now if now is not None else _now_ms())
    dayinfo = ensure_day(conn, now)
    try:
        from . import world_state as ws
        st = state or ws.ensure_state(conn, now)
    except Exception:
        st = state or {}
    energy = _num(st.get("energy"), 0.78)
    rest = _num(st.get("rest"), 0.35)
    done = 0
    if energy >= 0.22 and rest < 0.80:
        d = dayinfo["day"]
        rows = [r for r in goal_rows(conn, d) if r.get("status") == "open"]
        with db._lock:
            for r in rows:
                prog = int(r.get("progress_ticks") or 0) + 1
                target = max(1, int(r.get("target_ticks") or 20))
                if prog >= target:
                    conn.execute(
                        "UPDATE micro_goals SET progress_ticks=?, status='done', updated_at=?, "
                        "finished_at=? WHERE id=?", (prog, now, now, r["id"]))
                    done += 1
                else:
                    conn.execute(
                        "UPDATE micro_goals SET progress_ticks=?, updated_at=? WHERE id=?",
                        (prog, now, r["id"]))
            conn.commit()
    if done:
        # 完成给 competence 小幅上升；幅度受控，不影响 mood 阈值
        _apply(conn, {"competence": 0.03 * done, "autonomy": 0.01 * done},
               f"micro_goal:done:{dayinfo['day']}:{done}", now)
    return {"day": dayinfo["day"], "done": done}


def material_for_diary(day: str | None = None) -> list[str]:
    """给日记素材用的一行：只描述它自己今天想做的小事，不向用户提要求。"""
    try:
        conn = db.get_conn()
        rows = goal_rows(conn, day or day_key())
        out = []
        for r in rows[:2]:
            target = max(1, _int_safe(r.get("target_ticks"), 20))
            prog = max(0, _int_safe(r.get("progress_ticks"), 0))
            pct = int(min(100, round(100.0 * prog / target)))
            if r.get("status") == "done":
                tail = "做完了"
            elif r.get("status") == "abandoned":
                tail = "没做完，算了"
            else:
                tail = f"做了个开头（{pct}%）"
            out.append(f"你自己今天想做的一件小事：{r['title']}，{tail}")
        return out
    except Exception:
        return []


NUDGE_COOLDOWN_MS = 3 * 60 * 1000
NUDGE_KEY = "ui.micro_life_nudge_at"


def stats_for_day(conn, day: str | None = None) -> dict:
    d = (str(day).strip() if day is not None else "") or day_key()
    rows = goal_rows(conn, d)
    done = sum(1 for r in rows if r.get("status") == "done")
    abandoned = sum(1 for r in rows if r.get("status") == "abandoned")
    open_n = sum(1 for r in rows if r.get("status") == "open")
    total = len(rows)
    return {
        "day": d,
        "total": total,
        "done": done,
        "abandoned": abandoned,
        "open": open_n,
        "other": max(0, total - done - abandoned - open_n),
    }


def day_snapshot(conn, now_ms: int | None = None, *, ensure: bool = True) -> dict:
    """K357：给桌宠小窗「今天的小事」卡片用的只读日快照（不调模型、不发消息）。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    d = day_key(now)
    _ensure_table(conn)
    if ensure:
        try:
            ensure_day(conn, now)
        except Exception:
            pass
    rows = goal_rows(conn, d)
    goals = []
    for r in rows:
        target = max(1, _int_safe(r.get("target_ticks"), 20))
        prog = max(0, min(target, _int_safe(r.get("progress_ticks"), 0)))
        status = str(r.get("status") or "open")
        if status == "done":
            pct = 100
            state_text = "做完啦"
        elif status == "abandoned":
            pct = int(round(100.0 * prog / target))
            state_text = "没做完，算了"
        else:
            pct = int(round(100.0 * prog / target))
            state_text = "做了个开头（%d%%）" % pct
        goals.append({
            "id": r["id"], "title": r["title"], "action": r.get("action") or "breathe",
            "status": status, "status_text": state_text,
            "progress_ticks": prog, "target_ticks": target,
            "progress_pct": pct, "done": status == "done",
        })
    return {"day": d, "goals": goals, "stats": stats_for_day(conn, d)}


def cooldown_state(now_ms: int | None = None) -> dict:
    now = int(now_ms if now_ms is not None else _now_ms())
    try:
        from .. import settings_store
        last = int(float(settings_store.get(NUDGE_KEY, "0") or 0))
    except Exception:
        last = 0
    if last < 0:
        last = 0
    until = last + NUDGE_COOLDOWN_MS if last else 0
    left = max(0, until - now) if until else 0
    return {"cooldown_until": until if left > 0 else 0,
            "cooldown_left_sec": int(math.ceil(left / 1000.0)) if left > 0 else 0}


def nudge(conn, now_ms: int | None = None) -> dict:
    """K357：用户点「陪它做一小步」——把今天开放的小目标各推进 1 tick。

    约束：3 分钟冷却；精力太低/太需要休息时不硬推（返回 tired，不写惩罚）；
    只写 micro_goals + world_state 小增量，不发任何主动消息、不向用户派任务。
    """
    now = int(now_ms if now_ms is not None else _now_ms())
    cd = cooldown_state(now)
    if cd["cooldown_left_sec"] > 0:
        return {"nudged": False, "reason": "cooldown", "advanced": 0, "done": 0, **cd}
    try:
        ensure_day(conn, now)
    except Exception:
        pass
    try:
        from . import world_state as ws
        st = ws.ensure_state(conn, now)
    except Exception:
        st = {}
    energy = _num(st.get("energy"), 0.78)
    rest = _num(st.get("rest"), 0.35)
    if energy < 0.22 or rest >= 0.80:
        return {"nudged": False, "reason": "tired", "advanced": 0, "done": 0,
                "cooldown_until": 0, "cooldown_left_sec": 0}
    d = day_key(now)
    all_rows = goal_rows(conn, d)
    rows = [r for r in all_rows if r.get("status") == "open"]
    if not rows:
        has_abandoned = any(r.get("status") == "abandoned" for r in all_rows)
        return {"nudged": False, "reason": "closed" if has_abandoned else "all_done",
                "advanced": 0, "done": 0, "cooldown_until": 0, "cooldown_left_sec": 0}
    finished = 0
    with db._lock:
        for r in rows:
            prog = int(r.get("progress_ticks") or 0) + 1
            target = max(1, int(r.get("target_ticks") or 20))
            if prog >= target:
                conn.execute(
                    "UPDATE micro_goals SET progress_ticks=?, status='done', updated_at=?, "
                    "finished_at=? WHERE id=?", (prog, now, now, r["id"]))
                finished += 1
            else:
                conn.execute(
                    "UPDATE micro_goals SET progress_ticks=?, updated_at=? WHERE id=?",
                    (prog, now, r["id"]))
        conn.commit()
    if finished:
        _apply(conn, {"competence": 0.03 * finished, "autonomy": 0.01 * finished},
               f"micro_goal:nudge_done:{d}:{finished}", now)
    try:
        from .. import settings_store
        settings_store.set(NUDGE_KEY, str(now))
    except Exception:
        pass
    until = now + NUDGE_COOLDOWN_MS
    return {"nudged": True, "reason": "ok", "advanced": len(rows), "done": finished,
            "cooldown_until": until, "cooldown_left_sec": int(NUDGE_COOLDOWN_MS / 1000)}