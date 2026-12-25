# -*- coding: utf-8 -*-
"""专注舱（K657）：番茄钟循环、暂停/续跑、提前收尾折算、小纸条、心得与周统计。

对照 2026-12 竞品调研（BitBuddy / PomodoPet / FocusPet / Companion / Move Your Mouse /
LaiLai / 麻糬宠物 / 喵在桌面 / PomoPet / Mofu / Finch / Cat's Study）后的本地取舍：
- 纯本地 SQLite，跟着当前角色库走，不联网、不接大模型、不读屏幕内容；
- 专注 → 短休/长休（每 N 轮一次长休）完整状态机，支持暂停/继续/提前收尾；
- 提前收尾不惩罚，真实专注满 5 分钟就按一半折算时长并照常发养成奖励；
- 到点结算幂等（唯一索引 + 养成 event_key + focus_log 去重），轮询/并发不会双发；
- 桌面关掉窗口后由 Electron 后台轮询 `/api/focus/timer` 到点通知，状态存库不丢；
- 不记断签、不做排名、不制造负罪感；专注小纸条与一句心得都是可选的。

所有函数都接受 now_ms 方便回归测试；默认取服务器本地时间。
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
import time

from .. import db
from ..core.safe import log_exc

_LOCK = threading.RLock()
_ENSURED: set[str] = set()

PHASES = ("focus", "short_break", "long_break")
PHASE_LABEL = {"focus": "专注", "short_break": "短休息", "long_break": "长休息"}
STATUS_LABEL = {"idle": "待开始", "running": "进行中", "paused": "已暂停"}
WEEKDAY_LABEL = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

DEFAULT_PREFS = {
    "focus_min": 25,
    "short_break_min": 5,
    "long_break_min": 15,
    "long_break_every": 4,
    "auto_next": 0,
    "sound_on": 1,
    "daily_goal_min": 100,
}
PREF_LIMITS = {
    "focus_min": (1, 180),
    "short_break_min": (1, 60),
    "long_break_min": (1, 120),
    "long_break_every": (2, 8),
    "daily_goal_min": (10, 600),
}
EARLY_MIN_SEC = 300        # 满 5 分钟提前收尾才折算
MAX_TASK_LEN = 60
MAX_NOTE_LEN = 200
MAX_NOTES_OPEN = 50


# ───────────────────────── 小工具 ─────────────────────────
def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is None:
        return int(time.time() * 1000)
    try:
        return int(now_ms)
    except Exception:
        return int(time.time() * 1000)


def day_of(ms: int | None = None) -> str:
    ts = _now_ms(ms) / 1000.0
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _day_start_ms(day: str) -> int:
    d = _dt.datetime.strptime(day, "%Y-%m-%d")
    return int(d.timestamp() * 1000)


def _shift_day(day: str, delta_days: int) -> str:
    d = _dt.datetime.strptime(day, "%Y-%m-%d").date()
    return (d + _dt.timedelta(days=delta_days)).isoformat()


def _to_int(v, default: int) -> int:
    if isinstance(v, bool):
        return default
    try:
        if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
            return default
        if isinstance(v, str) and not v.strip():
            return default
        return int(float(v))
    except Exception:
        return default


def _to_bool_int(v, default: int = 0) -> int:
    if v is None:
        return default
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return 1 if v else 0
    s = str(v).strip().lower()
    if s in ("1", "true", "on", "yes", "y"):
        return 1
    if s in ("0", "false", "off", "no", "n", ""):
        return 0
    return default


def _clean_text(v, limit: int) -> str:
    if v is None:
        return ""
    s = str(v).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    out = []
    for ch in s:
        if ch.isprintable():
            out.append(ch)
    return "".join(out).strip()[:limit]


def _clamp_int(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


def _pref_minutes(prefs: dict, phase: str) -> int:
    if phase == "short_break":
        return int(prefs["short_break_min"])
    if phase == "long_break":
        return int(prefs["long_break_min"])
    return int(prefs["focus_min"])


# ───────────────────────── 建表 / 连接 ─────────────────────────
def _ensure_tables(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS focus_timer_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            status TEXT NOT NULL DEFAULT 'idle',
            phase TEXT NOT NULL DEFAULT 'focus',
            started_at INTEGER NOT NULL DEFAULT 0,
            run_started_at INTEGER NOT NULL DEFAULT 0,
            ends_at INTEGER NOT NULL DEFAULT 0,
            remaining_sec INTEGER NOT NULL DEFAULT 0,
            planned_sec INTEGER NOT NULL DEFAULT 0,
            task TEXT NOT NULL DEFAULT '',
            cycle INTEGER NOT NULL DEFAULT 0,
            event_seq INTEGER NOT NULL DEFAULT 0,
            last_event_json TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS focus_prefs (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            focus_min INTEGER NOT NULL DEFAULT 25,
            short_break_min INTEGER NOT NULL DEFAULT 5,
            long_break_min INTEGER NOT NULL DEFAULT 15,
            long_break_every INTEGER NOT NULL DEFAULT 4,
            auto_next INTEGER NOT NULL DEFAULT 0,
            sound_on INTEGER NOT NULL DEFAULT 1,
            daily_goal_min INTEGER NOT NULL DEFAULT 100,
            updated_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS focus_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'focus',
            started_at INTEGER NOT NULL DEFAULT 0,
            ended_at INTEGER NOT NULL DEFAULT 0,
            planned_sec INTEGER NOT NULL DEFAULT 0,
            actual_sec INTEGER NOT NULL DEFAULT 0,
            task TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'completed',
            minutes INTEGER NOT NULL DEFAULT 0,
            coins INTEGER NOT NULL DEFAULT 0,
            exp INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_focus_sessions_unique
            ON focus_sessions(kind, started_at);
        CREATE INDEX IF NOT EXISTS idx_focus_sessions_end ON focus_sessions(ended_at);
        CREATE TABLE IF NOT EXISTS focus_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_started_at INTEGER NOT NULL DEFAULT 0,
            task TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0,
            done_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_focus_notes_open ON focus_notes(done, id);
        """
    )


def _conn():
    conn = db.get_conn()
    key = "%s:%s" % (getattr(conn, "database", ""), id(conn))
    if key not in _ENSURED:
        with _LOCK:
            if key not in _ENSURED:
                _ensure_tables(conn)
                try:
                    conn.commit()
                except Exception:
                    pass
                _ENSURED.add(key)
    return conn


def _reset_tables_cache_for_test() -> None:
    with _LOCK:
        _ENSURED.clear()


# ───────────────────────── 偏好 / 状态读写 ─────────────────────────
def _load_prefs(conn, now: int) -> dict:
    conn.execute(
        "INSERT OR IGNORE INTO focus_prefs(id, focus_min, short_break_min, long_break_min, "
        "long_break_every, auto_next, sound_on, daily_goal_min, updated_at) "
        "VALUES(1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (DEFAULT_PREFS["focus_min"], DEFAULT_PREFS["short_break_min"],
         DEFAULT_PREFS["long_break_min"], DEFAULT_PREFS["long_break_every"],
         DEFAULT_PREFS["auto_next"], DEFAULT_PREFS["sound_on"],
         DEFAULT_PREFS["daily_goal_min"], now),
    )
    row = conn.execute("SELECT * FROM focus_prefs WHERE id=1").fetchone()
    p = dict(DEFAULT_PREFS)
    if row is not None:
        for k in PREF_LIMITS:
            lo, hi = PREF_LIMITS[k]
            p[k] = _clamp_int(_to_int(row[k], DEFAULT_PREFS[k]), lo, hi)
        for k in ("auto_next", "sound_on"):
            p[k] = _to_bool_int(row[k], DEFAULT_PREFS[k])
    return p


def _load_state(conn, now: int) -> dict:
    conn.execute(
        "INSERT OR IGNORE INTO focus_timer_state(id, status, phase, updated_at) VALUES(1, 'idle', 'focus', ?)",
        (now,),
    )
    row = conn.execute("SELECT * FROM focus_timer_state WHERE id=1").fetchone()
    st = {
        "status": "idle", "phase": "focus", "started_at": 0, "run_started_at": 0,
        "ends_at": 0, "remaining_sec": 0, "planned_sec": 0, "task": "",
        "cycle": 0, "event_seq": 0, "last_event_json": "", "updated_at": now,
    }
    dirty = False
    if row is not None:
        status = str(row["status"] or "idle")
        if status not in STATUS_LABEL:
            status = "idle"
            dirty = True
        phase = str(row["phase"] or "focus")
        if phase not in PHASES:
            phase = "focus"
            dirty = True
        st.update({
            "status": status,
            "phase": phase,
            "started_at": max(0, _to_int(row["started_at"], 0)),
            "run_started_at": max(0, _to_int(row["run_started_at"], 0)),
            "ends_at": max(0, _to_int(row["ends_at"], 0)),
            "remaining_sec": max(0, _to_int(row["remaining_sec"], 0)),
            "planned_sec": max(0, _to_int(row["planned_sec"], 0)),
            "task": _clean_text(row["task"], MAX_TASK_LEN),
            "cycle": max(0, _to_int(row["cycle"], 0)),
            "event_seq": max(0, _to_int(row["event_seq"], 0)),
            "last_event_json": str(row["last_event_json"] or ""),
            "updated_at": max(0, _to_int(row["updated_at"], now)),
        })
    if st["status"] == "running":
        if st["planned_sec"] <= 0:
            st["planned_sec"] = 1500
            dirty = True
        if st["started_at"] <= 0:
            st["started_at"] = now
            dirty = True
        if st["run_started_at"] <= 0:
            st["run_started_at"] = st["started_at"]
            dirty = True
        if st["remaining_sec"] <= 0 or st["remaining_sec"] > st["planned_sec"]:
            st["remaining_sec"] = st["planned_sec"]
            dirty = True
        max_end = st["run_started_at"] + st["remaining_sec"] * 1000
        if st["ends_at"] <= st["run_started_at"]:
            st["ends_at"] = st["run_started_at"] + max(1, st["remaining_sec"]) * 1000
            dirty = True
        elif st["ends_at"] > max_end + 2000:
            # 脏数据或系统时间异常写大了：拉回本段应有的截止时间，避免永久卡进行中
            st["ends_at"] = max_end
            dirty = True
    elif st["status"] == "paused":
        if st["planned_sec"] <= 0:
            st["planned_sec"] = 1500
            dirty = True
        if st["started_at"] <= 0:
            st["started_at"] = now
            dirty = True
        if st["remaining_sec"] <= 0 or st["remaining_sec"] > st["planned_sec"]:
            st["remaining_sec"] = max(1, st["planned_sec"])
            dirty = True
        st["ends_at"] = 0
        st["run_started_at"] = 0
    else:
        if st["ends_at"] or st["run_started_at"] or st["remaining_sec"] or st["started_at"] or st["planned_sec"]:
            st["ends_at"] = 0
            st["run_started_at"] = 0
            st["remaining_sec"] = 0
            st["started_at"] = 0
            st["planned_sec"] = 0
            dirty = True
    if dirty:
        _save_state(conn, st, now)
    return st


def _save_state(conn, st: dict, now: int) -> None:
    st["updated_at"] = now
    conn.execute(
        "UPDATE focus_timer_state SET status=?, phase=?, started_at=?, run_started_at=?, "
        "ends_at=?, remaining_sec=?, planned_sec=?, task=?, cycle=?, event_seq=?, "
        "last_event_json=?, updated_at=? WHERE id=1",
        (st["status"], st["phase"], int(st["started_at"]), int(st["run_started_at"]),
         int(st["ends_at"]), int(st["remaining_sec"]), int(st["planned_sec"]),
         st["task"], int(st["cycle"]), int(st["event_seq"]),
         st["last_event_json"], now),
    )


def _save_prefs(conn, prefs: dict, now: int) -> None:
    conn.execute(
        "UPDATE focus_prefs SET focus_min=?, short_break_min=?, long_break_min=?, "
        "long_break_every=?, auto_next=?, sound_on=?, daily_goal_min=?, updated_at=? WHERE id=1",
        (prefs["focus_min"], prefs["short_break_min"], prefs["long_break_min"],
         prefs["long_break_every"], int(prefs["auto_next"]), int(prefs["sound_on"]),
         prefs["daily_goal_min"], now),
    )


# ───────────────────────── 结算 / 奖励 ─────────────────────────
def _log_has_focus_started(started_at: int) -> bool:
    """focus_log.jsonl 是否已经记过同一 started_at（防崩溃恢复后重复追加）。"""
    try:
        from ..config import config
        p = config.data_dir / "focus_log.jsonl"
        if not p.exists():
            return False
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[-400:]
        for line in reversed(lines):
            try:
                rec = json.loads(line)
                if _to_int(rec.get("started_at"), 0) == int(started_at):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _credit_focus(minutes: int, started_at: int, now_ms: int) -> dict:
    """记一条 focus_log（与旧 /api/focus/session 同格式）并给小桌养成发奖励。

    复用 pet_care.award_focus（按 started_at 幂等），重复调用不会双发金币。
    """
    minutes = _clamp_int(_to_int(minutes, 0), 1, 180)
    out = {"coins": 0, "exp": 0, "unlocked": [], "already": False}
    try:
        if not _log_has_focus_started(started_at):
            from ..config import config
            p = config.data_dir / "focus_log.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            rec = {
                "minutes": minutes,
                "started_at": int(started_at),
                "finished_at": int(now_ms),
                "at": _dt.datetime.fromtimestamp(now_ms / 1000.0).strftime("%Y-%m-%d %H:%M:%S"),
                "source": "focus_timer",
            }
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as _exc:
        log_exc("focus_timer.write_log", _exc)
    try:
        from . import pet_care as _pet_care
        r = _pet_care.award_focus(minutes, int(now_ms), started_at=int(started_at)) or {}
        out["already"] = bool(r.get("already"))
        rw = r.get("reward") or {}
        out["coins"] = max(0, _to_int(rw.get("coins"), 0))
        out["exp"] = max(0, _to_int(rw.get("exp"), 0))
        unlocked = r.get("unlocked") or []
        out["unlocked"] = unlocked if isinstance(unlocked, list) else []
    except Exception as _exc:
        log_exc("focus_timer.award_focus", _exc)
    return out


def _insert_session(conn, *, kind: str, started_at: int, ended_at: int, planned_sec: int,
                    actual_sec: int, task: str, status: str, minutes: int,
                    coins: int, exp: int, now: int) -> int:
    conn.execute(
        "INSERT OR IGNORE INTO focus_sessions(kind, started_at, ended_at, planned_sec, "
        "actual_sec, task, status, minutes, coins, exp, note, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
        (kind, int(started_at), int(ended_at), int(planned_sec), int(actual_sec),
         _clean_text(task, MAX_TASK_LEN), status, int(minutes), int(coins), int(exp), int(now)),
    )
    row = conn.execute(
        "SELECT id FROM focus_sessions WHERE kind=? AND started_at=?",
        (kind, int(started_at)),
    ).fetchone()
    if row is None:
        return 0
    if coins or exp:
        conn.execute("UPDATE focus_sessions SET coins=?, exp=? WHERE id=?",
                     (int(coins), int(exp), int(row["id"])))
    return int(row["id"])


def _begin_phase(st: dict, phase: str, minutes: int, task: str, now: int) -> None:
    planned_sec = max(1, int(minutes)) * 60
    st["status"] = "running"
    st["phase"] = phase
    st["started_at"] = now
    st["run_started_at"] = now
    st["ends_at"] = now + planned_sec * 1000
    st["remaining_sec"] = planned_sec
    st["planned_sec"] = planned_sec
    st["task"] = _clean_text(task, MAX_TASK_LEN)


def _next_event_seq(st: dict) -> int:
    n = _to_int(st.get("event_seq"), 0) + 1
    st["event_seq"] = n
    return n


def _open_notes_count(conn) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM focus_notes WHERE done=0").fetchone()
    return int(row["c"] if row else 0)


def _go_idle(st: dict, next_phase: str) -> None:
    st["status"] = "idle"
    st["phase"] = next_phase
    st["started_at"] = 0
    st["run_started_at"] = 0
    st["ends_at"] = 0
    st["remaining_sec"] = 0
    st["planned_sec"] = 0
    st["task"] = ""


def _settle_locked(conn, prefs: dict, st: dict, now: int) -> bool:
    """进行中的一段自然到点：落库、发奖励、按设置决定自动下一段。只结算一次。"""
    if st["status"] != "running":
        return False
    if now < int(st["ends_at"]):
        return False
    phase = st["phase"]
    started_at = int(st["started_at"])
    planned_sec = max(1, int(st["planned_sec"]))
    scheduled_end = int(st["ends_at"])
    orig_task = st["task"]
    ended_at = max(started_at, min(scheduled_end, now))
    minutes = max(1, planned_sec // 60) if phase == "focus" else 0
    reward = {"coins": 0, "exp": 0, "unlocked": [], "already": False}
    if phase == "focus":
        reward = _credit_focus(minutes, started_at, now)
    sid = _insert_session(
        conn, kind=phase, started_at=started_at, ended_at=ended_at, planned_sec=planned_sec,
        actual_sec=planned_sec, task=orig_task, status="completed", minutes=minutes,
        coins=reward["coins"], exp=reward["exp"], now=now,
    )
    cycle = max(0, _to_int(st["cycle"], 0))
    every = max(2, int(prefs["long_break_every"]))
    if phase == "focus":
        cycle = min(every, cycle + 1)
        next_phase = "long_break" if cycle >= every else "short_break"
    else:
        if phase == "long_break":
            cycle = 0
        next_phase = "focus"
    st["cycle"] = cycle
    next_min = _pref_minutes(prefs, next_phase)
    auto_next = bool(prefs.get("auto_next"))
    started_next = False
    if auto_next:
        # 自动下一段从「现在」起算，不把离线错过的时段连环补发
        _begin_phase(st, next_phase, next_min, orig_task if next_phase != "focus" else "", now)
        started_next = True
    else:
        _go_idle(st, next_phase)
    notes_open = _open_notes_count(conn)
    if phase == "focus":
        extra = ""
        if reward["coins"] or reward["exp"]:
            extra = " 养成收到啦：+%d 金币 +%d 经验。" % (reward["coins"], reward["exp"])
        if started_next:
            tail = " 现在自动开始%s %d 分钟。" % (PHASE_LABEL[next_phase], next_min)
        else:
            tail = " 起来走两步、喝口水吧。"
        message = "这一轮专注完了，记了 %d 分钟。%s%s" % (minutes, extra, tail)
    else:
        if started_next:
            tail = " 新一段专注已经开始，%d 分钟。" % next_min
        else:
            tail = " 缓过来了就再开一轮。"
        message = "%s结束。%s" % (PHASE_LABEL[phase], tail)
    if notes_open:
        message += " 专注时攒了 %d 张小纸条，休息时翻翻看。" % notes_open
    event = {
        "id": _next_event_seq(st),
        "type": "phase_done",
        "phase": phase,
        "phase_label": PHASE_LABEL[phase],
        "at": now,
        "scheduled_end": scheduled_end,
        "late_sec": max(0, (now - scheduled_end) // 1000),
        "session_id": sid,
        "task": orig_task if phase == "focus" else "",
        "minutes": minutes,
        "credited_minutes": minutes,
        "actual_sec": planned_sec,
        "coins": reward["coins"],
        "exp": reward["exp"],
        "unlocked": reward["unlocked"],
        "next_phase": next_phase,
        "next_minutes": next_min,
        "auto_started": started_next,
        "notes_open": notes_open,
        "message": message,
    }
    st["last_event_json"] = json.dumps(event, ensure_ascii=False)
    _save_state(conn, st, now)
    try:
        conn.commit()
    except Exception as _exc:
        log_exc("focus_timer.commit_settle", _exc)
    return True


# ───────────────────────── 统计 / 视图 ─────────────────────────
def _today_stats(conn, prefs: dict, now: int) -> dict:
    day = day_of(now)
    start = _day_start_ms(day)
    end = start + 86400 * 1000
    rows = conn.execute(
        "SELECT minutes, status, task FROM focus_sessions WHERE kind='focus' AND ended_at>=? AND ended_at<?",
        (start, end),
    ).fetchall()
    focus_min = 0
    completed = 0
    early = 0
    for r in rows:
        focus_min += max(0, _to_int(r["minutes"], 0))
        if str(r["status"]) == "completed":
            completed += 1
        elif str(r["status"]) == "ended_early":
            early += 1
    goal = max(10, _to_int(prefs.get("daily_goal_min"), 100))
    pct = min(100, int(round(focus_min * 100.0 / goal))) if goal > 0 else 0
    return {
        "day": day,
        "focus_min": focus_min,
        "sessions": completed,
        "ended_early": early,
        "goal_min": goal,
        "goal_left_min": max(0, goal - focus_min),
        "goal_pct": pct,
        "goal_met": focus_min >= goal,
    }


def _week_stats(conn, prefs: dict, now: int) -> dict:
    today = day_of(now)
    start_day = _shift_day(today, -6)
    start_ms = _day_start_ms(start_day)
    end_ms = _day_start_ms(today) + 86400 * 1000
    rows = conn.execute(
        "SELECT minutes, status, ended_at FROM focus_sessions WHERE kind='focus' AND ended_at>=? AND ended_at<?",
        (start_ms, end_ms),
    ).fetchall()
    by_day: dict[str, dict] = {}
    for i in range(7):
        d = _shift_day(start_day, i)
        wd = _dt.datetime.strptime(d, "%Y-%m-%d").date().weekday()
        by_day[d] = {"day": d, "weekday": WEEKDAY_LABEL[wd], "is_today": d == today,
                     "focus_min": 0, "sessions": 0, "goal_met": False}
    for r in rows:
        d = day_of(_to_int(r["ended_at"], 0))
        if d in by_day:
            by_day[d]["focus_min"] += max(0, _to_int(r["minutes"], 0))
            if str(r["status"]) == "completed":
                by_day[d]["sessions"] += 1
    goal = max(10, _to_int(prefs.get("daily_goal_min"), 100))
    days = [by_day[_shift_day(start_day, i)] for i in range(7)]
    for d in days:
        d["goal_met"] = d["focus_min"] >= goal
    total = sum(d["focus_min"] for d in days)
    best = max(days, key=lambda d: d["focus_min"]) if days else None
    return {
        "days": days,
        "goal_min": goal,
        "total_min": total,
        "active_days": sum(1 for d in days if d["focus_min"] > 0),
        "goal_days": sum(1 for d in days if d["goal_met"]),
        "best_day": (dict(best) if best and best["focus_min"] > 0 else None),
    }


def _recent_sessions(conn, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        "SELECT id, kind, started_at, ended_at, planned_sec, actual_sec, task, status, "
        "minutes, coins, exp, note FROM focus_sessions "
        "ORDER BY COALESCE(ended_at, started_at) DESC, id DESC LIMIT ?",
        (max(1, min(50, int(limit))),),
    ).fetchall()
    out = []
    for r in rows:
        kind = str(r["kind"] or "focus")
        stt = str(r["status"] or "completed")
        ended = _to_int(r["ended_at"], 0)
        out.append({
            "id": int(r["id"]),
            "kind": kind,
            "kind_label": PHASE_LABEL.get(kind, kind),
            "started_at": _to_int(r["started_at"], 0),
            "ended_at": ended,
            "day": day_of(ended) if ended else "",
            "planned_min": max(0, _to_int(r["planned_sec"], 0) // 60),
            "actual_min": max(0, _to_int(r["actual_sec"], 0) // 60),
            "task": str(r["task"] or ""),
            "status": stt,
            "status_label": "完成" if stt == "completed" else ("提前收尾" if stt == "ended_early" else stt),
            "minutes": max(0, _to_int(r["minutes"], 0)),
            "coins": max(0, _to_int(r["coins"], 0)),
            "exp": max(0, _to_int(r["exp"], 0)),
            "note": str(r["note"] or ""),
        })
    return out


def _all_time(conn) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS c, COALESCE(SUM(minutes), 0) AS m, "
        "COUNT(DISTINCT date(ended_at/1000, 'unixepoch', 'localtime')) AS d "
        "FROM focus_sessions WHERE kind='focus' AND status='completed'"
    ).fetchone()
    return {
        "sessions": int(row["c"] if row else 0),
        "minutes": int(row["m"] if row else 0),
        "days": int(row["d"] if row else 0),
    }


def _notes_view(conn, limit: int = 30) -> list[dict]:
    rows = conn.execute(
        "SELECT id, session_started_at, task, text, created_at, done, done_at "
        "FROM focus_notes WHERE done=0 ORDER BY id DESC LIMIT ?",
        (max(1, min(100, int(limit))),),
    ).fetchall()
    out = []
    for r in rows:
        created = _to_int(r["created_at"], 0)
        out.append({
            "id": int(r["id"]),
            "session_started_at": _to_int(r["session_started_at"], 0),
            "task": str(r["task"] or ""),
            "text": str(r["text"] or ""),
            "created_at": created,
            "created_day": day_of(created) if created else "",
            "done": bool(r["done"]),
            "done_at": _to_int(r["done_at"], 0),
        })
    return out


def _state_view(st: dict, prefs: dict, now: int, today: dict) -> dict:
    status = st["status"]
    phase = st["phase"]
    if status == "idle":
        planned_sec = _pref_minutes(prefs, phase) * 60
        left_sec = planned_sec
        elapsed_sec = 0
        started_at = 0
        ends_at = 0
        run_started_at = 0
    elif status == "running":
        planned_sec = max(1, int(st["planned_sec"]))
        raw_left = int(st["ends_at"]) - now
        left_sec = max(0, min(planned_sec, (raw_left + 999) // 1000))
        elapsed_sec = max(0, planned_sec - left_sec)
        started_at = int(st["started_at"])
        ends_at = int(st["ends_at"])
        run_started_at = int(st["run_started_at"])
    else:  # paused
        planned_sec = max(1, int(st["planned_sec"]))
        left_sec = max(0, min(planned_sec, int(st["remaining_sec"])))
        elapsed_sec = max(0, planned_sec - left_sec)
        started_at = int(st["started_at"])
        ends_at = 0
        run_started_at = 0
    next_phase = phase if status != "idle" else phase
    every = max(2, int(prefs["long_break_every"]))
    cycle = max(0, int(st["cycle"]))
    return {
        "status": status,
        "status_label": STATUS_LABEL[status],
        "phase": phase,
        "phase_label": PHASE_LABEL[phase],
        "next_phase": next_phase,
        "next_phase_label": PHASE_LABEL[next_phase],
        "next_minutes": _pref_minutes(prefs, next_phase),
        "started_at": started_at,
        "run_started_at": run_started_at,
        "ends_at": ends_at,
        "remaining_sec": left_sec,
        "left_sec": left_sec,
        "elapsed_sec": elapsed_sec,
        "planned_sec": planned_sec,
        "progress": round(elapsed_sec / float(planned_sec), 4) if planned_sec else 0.0,
        "task": st["task"],
        "cycle": cycle,
        "cycle_target": every,
        "today_focus_min": today["focus_min"],
        "today_goal_min": today["goal_min"],
        "today_goal_pct": today["goal_pct"],
        "event_seq": int(st["event_seq"]),
    }


def _last_event(st: dict) -> dict | None:
    raw = st.get("last_event_json") or ""
    if not raw:
        return None
    try:
        d = json.loads(raw)
        if not isinstance(d, dict):
            return None
        if "id" not in d:
            d["id"] = int(st.get("event_seq") or 0)
        return d
    except Exception:
        return None


def _payload_locked(conn, prefs: dict, st: dict, now: int) -> dict:
    today = _today_stats(conn, prefs, now)
    return {
        "state": _state_view(st, prefs, now, today),
        "prefs": dict(prefs),
        "today": today,
        "week": _week_stats(conn, prefs, now),
        "recent": _recent_sessions(conn),
        "notes": _notes_view(conn),
        "last_event": _last_event(st),
        "all_time": _all_time(conn),
        "server_now": now,
    }


def _load_all(conn, now: int):
    prefs = _load_prefs(conn, now)
    st = _load_state(conn, now)
    try:
        # _load_prefs/_load_state 首次会 INSERT 默认行、修正脏行，及时落盘避免悬空事务
        conn.commit()
    except Exception:
        pass
    return prefs, st


def _overview_locked(conn, now: int, *, settle: bool = True) -> dict:
    prefs, st = _load_all(conn, now)
    changed = False
    if settle:
        changed = _settle_locked(conn, prefs, st, now)
    payload = _payload_locked(conn, prefs, st, now)
    payload["settled"] = bool(changed)
    return payload


# ───────────────────────── 对外能力 ─────────────────────────
def overview(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        try:
            payload = _overview_locked(conn, now)
            return {"ok": True, **payload}
        except Exception as exc:
            log_exc("focus_timer.overview", exc)
            return {"ok": False, "code": "db_error", "error": "读取专注舱状态失败，稍后再试。"}


def start(phase: str | None = None, minutes=None, task: str = "", auto_next=None,
          now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            _settle_locked(conn, prefs, st, now)
            if st["status"] in ("running", "paused"):
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "busy",
                        "error": "现在正在%s中，先暂停或收尾再开新的一段。" % PHASE_LABEL[st["phase"]],
                        **payload}
            target = str(phase or "").strip()
            if target not in PHASES:
                target = st["phase"] if st["phase"] in PHASES else "focus"
            if minutes is None or minutes == "":
                mins = _pref_minutes(prefs, target)
            else:
                mins = _to_int(minutes, -1)
                if mins <= 0:
                    payload = _payload_locked(conn, prefs, st, now)
                    return {"ok": False, "code": "bad_minutes",
                            "error": "时长要在 1 到 180 分钟之间。", **payload}
                hi = 180 if target == "focus" else (60 if target == "short_break" else 120)
                mins = _clamp_int(mins, 1, hi)
            if auto_next is not None:
                prefs["auto_next"] = _to_bool_int(auto_next, int(prefs["auto_next"]))
                _save_prefs(conn, prefs, now)
            _begin_phase(st, target, mins, task, now)
            _save_state(conn, st, now)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "started": True, "message": "%s开始，%d 分钟。" % (PHASE_LABEL[target], mins),
                    **payload}
        except Exception as exc:
            log_exc("focus_timer.start", exc)
            return {"ok": False, "code": "db_error", "error": "开始专注失败，稍后再试。"}


def pause(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            _settle_locked(conn, prefs, st, now)
            if st["status"] == "idle":
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "not_running", "error": "现在没有正在进行的专注或休息。", **payload}
            if st["status"] == "paused":
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": True, "already": True, "message": "已经暂停着了。", **payload}
            planned_sec = max(1, int(st["planned_sec"]))
            raw_left = int(st["ends_at"]) - now
            left = max(0, min(planned_sec, (raw_left + 999) // 1000))
            st["status"] = "paused"
            st["remaining_sec"] = max(0, left)
            st["run_started_at"] = 0
            st["ends_at"] = 0
            _save_state(conn, st, now)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "message": "先暂停一下，回来接着走。", **payload}
        except Exception as exc:
            log_exc("focus_timer.pause", exc)
            return {"ok": False, "code": "db_error", "error": "暂停失败，稍后再试。"}


def resume(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            _settle_locked(conn, prefs, st, now)
            if st["status"] == "running":
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": True, "already": True, "message": "还在进行中。", **payload}
            if st["status"] != "paused":
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "not_paused", "error": "没有暂停中的专注。", **payload}
            planned_sec = max(1, int(st["planned_sec"]))
            left = _clamp_int(int(st["remaining_sec"]), 1, planned_sec)
            st["status"] = "running"
            st["remaining_sec"] = left
            st["run_started_at"] = now
            st["ends_at"] = now + left * 1000
            _save_state(conn, st, now)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "message": "接着来。", **payload}
        except Exception as exc:
            log_exc("focus_timer.resume", exc)
            return {"ok": False, "code": "db_error", "error": "继续失败，稍后再试。"}


def end_timer(now_ms: int | None = None) -> dict:
    """提前收尾（专注或休息）：真实专注满 5 分钟按一半折算时长并发奖励，不惩罚。"""
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            settled = _settle_locked(conn, prefs, st, now)
            if settled:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": True, "settled": True,
                        "message": "刚好到点了，已经按完成结算。", **payload}
            if st["status"] == "idle":
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "not_running", "error": "现在没有正在进行的专注或休息。", **payload}
            phase = st["phase"]
            planned_sec = max(1, int(st["planned_sec"]))
            if st["status"] == "running":
                raw_left = int(st["ends_at"]) - now
                left = max(0, min(planned_sec, (raw_left + 999) // 1000))
            else:
                left = max(0, min(planned_sec, int(st["remaining_sec"])))
            actual_sec = max(0, planned_sec - left)
            started_at = int(st["started_at"])
            task = st["task"]
            reward = {"coins": 0, "exp": 0, "unlocked": [], "already": False}
            credited = 0
            if phase == "focus":
                if actual_sec >= EARLY_MIN_SEC:
                    credited = max(1, actual_sec // 120)   # 实际时长的一半，向下取整，最少 1 分钟
                    reward = _credit_focus(credited, started_at, now)
                    message = "提前收尾：实际专注 %d 分钟，按一半折算记了 %d 分钟。" % (
                        actual_sec // 60, credited)
                    if reward["coins"] or reward["exp"]:
                        message += " 养成收到：+%d 金币 +%d 经验。" % (reward["coins"], reward["exp"])
                else:
                    message = "这次不到 5 分钟，不记时长，也不扣任何东西。"
                next_phase = "focus"   # 没完整完成，不推进长休计数
            else:
                if phase == "long_break":
                    st["cycle"] = 0
                next_phase = "focus"
                message = "%s先到这儿，随时可以开始下一轮。" % PHASE_LABEL[phase]
            sid = _insert_session(
                conn, kind=phase, started_at=started_at, ended_at=now, planned_sec=planned_sec,
                actual_sec=actual_sec, task=task, status="ended_early", minutes=credited,
                coins=reward["coins"], exp=reward["exp"], now=now,
            )
            _go_idle(st, next_phase)
            event = {
                "id": _next_event_seq(st),
                "type": "early_end" if phase == "focus" else "break_ended",
                "phase": phase,
                "phase_label": PHASE_LABEL[phase],
                "at": now,
                "session_id": sid,
                "task": task if phase == "focus" else "",
                "minutes": credited,
                "credited_minutes": credited,
                "actual_sec": actual_sec,
                "coins": reward["coins"],
                "exp": reward["exp"],
                "unlocked": reward["unlocked"],
                "next_phase": next_phase,
                "next_minutes": _pref_minutes(prefs, next_phase),
                "auto_started": False,
                "notes_open": _open_notes_count(conn),
                "message": message,
            }
            st["last_event_json"] = json.dumps(event, ensure_ascii=False)
            _save_state(conn, st, now)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "settled": False, "credited_minutes": credited,
                    "message": message, **payload}
        except Exception as exc:
            log_exc("focus_timer.end", exc)
            return {"ok": False, "code": "db_error", "error": "收尾失败，稍后再试。"}


def update_prefs(patch: dict | None = None, now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    patch = patch if isinstance(patch, dict) else {}
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            for k, (lo, hi) in PREF_LIMITS.items():
                if k in patch and patch[k] is not None:
                    v = _to_int(patch[k], -999999)
                    if v == -999999:
                        payload = _payload_locked(conn, prefs, st, now)
                        return {"ok": False, "code": "bad_pref", "error": "设置里有不合法的数字。", **payload}
                    prefs[k] = _clamp_int(v, lo, hi)
            for k in ("auto_next", "sound_on"):
                if k in patch and patch[k] is not None:
                    prefs[k] = _to_bool_int(patch[k], int(prefs[k]))
            _save_prefs(conn, prefs, now)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "message": "设置已保存，从下一段开始生效。", **payload}
        except Exception as exc:
            log_exc("focus_timer.update_prefs", exc)
            return {"ok": False, "code": "db_error", "error": "保存设置失败，稍后再试。"}


def add_note(text: str, now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    clean = _clean_text(text, MAX_NOTE_LEN)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            _settle_locked(conn, prefs, st, now)
            if not clean:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "empty", "error": "写点什么再收起来吧。", **payload}
            open_count = _open_notes_count(conn)
            if open_count >= MAX_NOTES_OPEN:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "too_many",
                        "error": "小纸条攒到 %d 张了，先去休息时划掉几张。" % MAX_NOTES_OPEN, **payload}
            task = st["task"] if st["status"] in ("running", "paused") else ""
            started = int(st["started_at"]) if st["phase"] == "focus" else 0
            cur = conn.execute(
                "INSERT INTO focus_notes(session_started_at, task, text, created_at, done, done_at) "
                "VALUES(?, ?, ?, ?, 0, 0)",
                (started, task, clean, now),
            )
            nid = int(cur.lastrowid or 0)
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "note_id": nid, "message": "收好了，休息时拿给你看。", **payload}
        except Exception as exc:
            log_exc("focus_timer.add_note", exc)
            return {"ok": False, "code": "db_error", "error": "小纸条没存上，稍后再试。"}


def done_note(note_id, now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    nid = _to_int(note_id, 0)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            if nid <= 0:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "bad_id", "error": "没有这张小纸条。", **payload}
            row = conn.execute("SELECT id, done FROM focus_notes WHERE id=?", (nid,)).fetchone()
            if row is None:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "not_found", "error": "这张小纸条已经不在列表里了。", **payload}
            if not int(row["done"] or 0):
                conn.execute("UPDATE focus_notes SET done=1, done_at=? WHERE id=?", (now, nid))
                conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "note_id": nid, "message": "划掉了。", **payload}
        except Exception as exc:
            log_exc("focus_timer.done_note", exc)
            return {"ok": False, "code": "db_error", "error": "操作失败，稍后再试。"}


def save_session_note(text: str, session_id=None, now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    clean = _clean_text(text, MAX_NOTE_LEN)
    sid = _to_int(session_id, 0)
    with _LOCK:
        conn = _conn()
        try:
            prefs, st = _load_all(conn, now)
            _settle_locked(conn, prefs, st, now)
            if not clean:
                payload = _payload_locked(conn, prefs, st, now)
                return {"ok": False, "code": "empty", "error": "写一句再保存吧，不写也没关系。", **payload}
            row = None
            if sid > 0:
                row = conn.execute(
                    "SELECT id FROM focus_sessions WHERE id=? AND kind='focus'", (sid,)).fetchone()
                if row is None:
                    payload = _payload_locked(conn, prefs, st, now)
                    return {"ok": False, "code": "not_found", "error": "没找到这次专注记录。", **payload}
            else:
                row = conn.execute(
                    "SELECT id FROM focus_sessions WHERE kind='focus' AND status IN ('completed','ended_early') "
                    "ORDER BY COALESCE(ended_at, created_at) DESC, id DESC LIMIT 1").fetchone()
                if row is None:
                    payload = _payload_locked(conn, prefs, st, now)
                    return {"ok": False, "code": "not_found", "error": "还没有可以写心得的专注记录。", **payload}
                sid = int(row["id"])
            conn.execute("UPDATE focus_sessions SET note=? WHERE id=?", (clean, sid))
            conn.commit()
            payload = _payload_locked(conn, prefs, st, now)
            return {"ok": True, "session_id": sid, "message": "这句心得存好了。", **payload}
        except Exception as exc:
            log_exc("focus_timer.save_session_note", exc)
            return {"ok": False, "code": "db_error", "error": "心得没存上，稍后再试。"}


def active_focus_until(now_ms: int | None = None) -> int:
    """进行中的专注阶段截止时间（ms）；休息/暂停/空闲返回 0。给 features.focus_until 用。"""
    now = _now_ms(now_ms)
    try:
        with _LOCK:
            conn = _conn()
            prefs, st = _load_all(conn, now)
            if st["status"] == "running" and st["phase"] == "focus":
                return max(0, int(st["ends_at"]))
    except Exception:
        pass
    return 0


def timer_snapshot(now_ms: int | None = None) -> dict:
    """给 Electron 后台通知轮询的轻量快照（包含 event_seq / 当前剩余 / 是否暂停）。"""
    now = _now_ms(now_ms)
    try:
        with _LOCK:
            conn = _conn()
            payload = _overview_locked(conn, now)
            stt = payload["state"]
            ev = payload.get("last_event") or {}
            return {
                "ok": True,
                "status": stt["status"],
                "phase": stt["phase"],
                "phase_label": stt["phase_label"],
                "left_sec": stt["left_sec"],
                "planned_sec": stt["planned_sec"],
                "ends_at": stt["ends_at"],
                "task": stt["task"],
                "event_seq": stt["event_seq"],
                "last_event": ev or None,
                "today_focus_min": stt["today_focus_min"],
                "today_goal_min": stt["today_goal_min"],
                "sound_on": int(payload.get("prefs", {}).get("sound_on", 1) or 0),
                "server_now": now,
                "settled": bool(payload.get("settled")),
            }
    except Exception as exc:
        log_exc("focus_timer.snapshot", exc)
        return {"ok": False, "code": "db_error", "error": "读取专注状态失败。"}