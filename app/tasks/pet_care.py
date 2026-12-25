# -*- coding: utf-8 -*-
"""小桌养成系统（K656）：照料、签到、成就、装扮与周记。

设计口径（对照 2026-12 竞品调研：桌面伴侣的养成/签到/成就/装扮/专注联动）：
- 纯本地、跟着当前角色库走（SQLite），不联网、不接大模型；
- 「不记仇」：离线衰减有上限、有保底，不会饿坏/离家出走；
- 每个动作都有冷却与每日上限，重复点不刷数值；
- 专注陪伴完成自动发奖励，与既有 /api/focus/session 打通。

所有时间判断函数都接受 now_ms 方便回归；默认取服务器本地时间（东八区机器）。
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

STAT_KEYS = ("fullness", "mood", "cleanliness", "energy")
STAT_LABELS = {"fullness": "饱食", "mood": "心情", "cleanliness": "清洁", "energy": "精力"}
STAT_ICONS = {"fullness": "🍚", "mood": "💗", "cleanliness": "🫧", "energy": "⚡"}
STAT_FLOOR = {"fullness": 32.0, "mood": 28.0, "cleanliness": 35.0, "energy": 24.0}
# 每小时自然变化（能量会自己慢慢回来；离线最多按 72 小时算，不记仇）
HOURLY_DELTA = {"fullness": -6.0, "mood": -3.5, "cleanliness": -4.0, "energy": 2.5}
OFFLINE_CAP_HOURS = 72.0
DEFAULT_STATE = {"fullness": 78.0, "mood": 76.0, "cleanliness": 82.0, "energy": 80.0, "affection": 1}

ACTIONS: dict[str, dict] = {
    "feed": {
        "label": "喂点好吃的", "icon": "🍘", "cooldown": 1200, "daily_cap": 8,
        "effects": {"fullness": 20.0, "mood": 4.0}, "affection": 0, "coins": 2, "exp": 6,
        "full_reject": ("fullness", 95.0, "它现在吃得饱饱的，过会儿再喂吧。"),
        "done": "小桌吃得很香，尾巴都翘起来了。",
    },
    "pat": {
        "label": "摸摸头", "icon": "🤚", "cooldown": 8, "daily_cap": 60,
        "effects": {"mood": 6.0}, "affection": 1, "coins": 1, "exp": 3,
        "done": "小桌眯起眼睛蹭了蹭你的手。",
    },
    "bath": {
        "label": "擦擦脸", "icon": "🫧", "cooldown": 1800, "daily_cap": 4,
        "effects": {"cleanliness": 30.0, "mood": 2.0}, "affection": 0, "coins": 2, "exp": 8,
        "full_reject": ("cleanliness", 95.0, "它现在干干净净的，不用再擦啦。"),
        "done": "擦干净了，小桌闻起来像晒过太阳的被子。",
    },
    "play": {
        "label": "陪它玩一会儿", "icon": "🧶", "cooldown": 600, "daily_cap": 10,
        "effects": {"mood": 12.0, "fullness": -7.0, "energy": -8.0}, "affection": 1,
        "coins": 3, "exp": 10,
        "requires": {"fullness": 40.0, "energy": 30.0},
        "weak_reject": ("energy", 30.0, "它有点累了，先让它歇一会儿吧。"),
        "done": "你俩玩了一小会儿，小桌开心得转了个圈。",
    },
    "sleep": {
        "label": "哄它睡一会儿", "icon": "😴", "cooldown": 900, "daily_cap": 6,
        "effects": {"energy": 26.0, "mood": 3.0}, "affection": 0, "coins": 1, "exp": 4,
        "full_reject": ("energy", 95.0, "它现在精神得很，还不想睡。"),
        "done": "小桌缩成一团打了个小呼噜，醒来精神多了。",
    },
}

# 等级曲线：到 10 级封顶；每级一个称号
LEVEL_THRESHOLDS = [0, 60, 160, 320, 560, 900, 1360, 1960, 2720, 3640]
LEVEL_TITLES = [
    "刚见面", "有点熟了", "搭子", "老伙计", "贴心搭子",
    "默契搭子", "老朋友", "离不开的小桌", "镇宅小桌", "传说中的小桌",
]

# 装扮 / 小物（金币购买，一次只能戴一件；前端用 inline SVG 画）
ITEMS: list[dict] = [
    {"id": "leaf", "name": "小叶芽", "desc": "头顶冒一小片新叶子，看着就很有精神。", "price": 50, "slot": "head"},
    {"id": "scarf", "name": "红围巾", "desc": "天冷的时候给它围上，暖乎乎的。", "price": 60, "slot": "neck"},
    {"id": "bow", "name": "粉色蝴蝶结", "desc": "小小一只，别在耳朵旁边。", "price": 80, "slot": "head"},
    {"id": "bell", "name": "小铃铛", "desc": "走两步就叮当响。", "price": 90, "slot": "neck"},
    {"id": "glasses", "name": "圆框眼镜", "desc": "戴上以后像个小先生。", "price": 100, "slot": "face"},
    {"id": "star_pin", "name": "星星发卡", "desc": "一闪一闪的小星星。", "price": 120, "slot": "head"},
    {"id": "moon", "name": "月亮徽章", "desc": "别在胸口的小月牙。", "price": 140, "slot": "chest"},
    {"id": "crown", "name": "小皇冠", "desc": "给今天的小桌加冕。", "price": 160, "slot": "head"},
]
ITEM_BY_ID = {x["id"]: x for x in ITEMS}

# 成就：条件用本地日志计数/连续签到/累计专注/等级/购买数量判定
ACHIEVEMENTS: list[dict] = [
    {"id": "first_pat", "name": "第一次摸摸", "desc": "摸摸小桌的头一次。", "icon": "🤚", "coins": 10, "exp": 8, "kind": "pat", "target": 1},
    {"id": "first_feed", "name": "开饭啦", "desc": "第一次喂小桌吃东西。", "icon": "🍘", "coins": 10, "exp": 8, "kind": "feed", "target": 1},
    {"id": "first_bath", "name": "清清爽爽", "desc": "第一次给小桌擦脸。", "icon": "🫧", "coins": 12, "exp": 10, "kind": "bath", "target": 1},
    {"id": "first_play", "name": "一起玩", "desc": "第一次陪小桌玩。", "icon": "🧶", "coins": 12, "exp": 10, "kind": "play", "target": 1},
    {"id": "feed_10", "name": "投喂小能手", "desc": "累计喂食 10 次。", "icon": "🍚", "coins": 30, "exp": 20, "kind": "feed", "target": 10},
    {"id": "pat_20", "name": "摸头专业户", "desc": "累计摸头 20 次。", "icon": "💗", "coins": 30, "exp": 20, "kind": "pat", "target": 20},
    {"id": "checkin_3", "name": "连续三天", "desc": "连续签到 3 天。", "icon": "📅", "coins": 30, "exp": 25, "kind": "checkin_streak", "target": 3},
    {"id": "checkin_7", "name": "一周都在", "desc": "连续签到 7 天。", "icon": "🗓️", "coins": 60, "exp": 40, "kind": "checkin_streak", "target": 7},
    {"id": "focus_1", "name": "安静陪你", "desc": "完整走完 1 次专注陪伴。", "icon": "⏱️", "coins": 20, "exp": 15, "kind": "focus_count", "target": 1},
    {"id": "focus_60", "name": "专注一小时", "desc": "累计专注陪伴满 60 分钟。", "icon": "🎯", "coins": 50, "exp": 35, "kind": "focus_minutes", "target": 60},
    {"id": "level_3", "name": "混熟了", "desc": "小桌升到 3 级。", "icon": "⭐", "coins": 40, "exp": 0, "kind": "level", "target": 3},
    {"id": "collector_2", "name": "小衣橱", "desc": "在装扮铺买下 2 件小物。", "icon": "🎀", "coins": 40, "exp": 25, "kind": "items", "target": 2},
]
ACH_BY_ID = {x["id"]: x for x in ACHIEVEMENTS}

_KIND_LABELS = {
    "feed": "喂食", "pat": "摸头", "bath": "擦脸", "play": "陪玩", "sleep": "哄睡",
    "focus": "专注陪伴", "checkin": "签到", "buy": "买小物", "equip": "换装", "achievement": "成就奖励",
}


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is None:
        return int(time.time() * 1000)
    try:
        v = int(now_ms)
    except Exception:
        return int(time.time() * 1000)
    return v


def day_of(ms: int | None = None) -> str:
    ts = _now_ms(ms) / 1000.0
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _day_start_ms(day: str) -> int:
    d = _dt.datetime.strptime(day, "%Y-%m-%d")
    return int(d.timestamp() * 1000)


def _shift_day(day: str, delta_days: int) -> str:
    d = _dt.datetime.strptime(day, "%Y-%m-%d").date()
    return (d + _dt.timedelta(days=delta_days)).isoformat()


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def _float(v, default: float) -> float:
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except Exception:
        return default


def _int(v, default: int) -> int:
    try:
        return int(float(v))
    except Exception:
        return default


def level_info(exp: int) -> dict:
    xp = max(0, _int(exp, 0))
    idx = 0
    for i, base in enumerate(LEVEL_THRESHOLDS):
        if xp >= base:
            idx = i
        else:
            break
    level = idx + 1
    cur_base = LEVEL_THRESHOLDS[idx]
    next_at = LEVEL_THRESHOLDS[idx + 1] if idx + 1 < len(LEVEL_THRESHOLDS) else None
    if next_at is None:
        to_next = 0
        progress = 1.0
    else:
        span = max(1, next_at - cur_base)
        to_next = max(0, next_at - xp)
        progress = round(max(0.0, min(1.0, (xp - cur_base) / span)), 4)
    return {
        "level": level,
        "title": LEVEL_TITLES[min(level - 1, len(LEVEL_TITLES) - 1)],
        "exp": xp,
        "cur_base": cur_base,
        "next_at": next_at,
        "to_next": to_next,
        "progress": progress,
        "max_level": len(LEVEL_THRESHOLDS),
    }


def _ensure_tables(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pet_care_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            fullness REAL NOT NULL DEFAULT 78,
            mood REAL NOT NULL DEFAULT 76,
            cleanliness REAL NOT NULL DEFAULT 82,
            energy REAL NOT NULL DEFAULT 80,
            affection INTEGER NOT NULL DEFAULT 1,
            exp INTEGER NOT NULL DEFAULT 0,
            coins INTEGER NOT NULL DEFAULT 20,
            equipped TEXT NOT NULL DEFAULT '',
            last_decay_ms INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS pet_care_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL DEFAULT '',
            delta_json TEXT NOT NULL DEFAULT '{}',
            note TEXT NOT NULL DEFAULT '',
            event_key TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_pet_care_log_day ON pet_care_log(day, kind);
        CREATE INDEX IF NOT EXISTS idx_pet_care_log_time ON pet_care_log(created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_pet_care_log_key
            ON pet_care_log(event_key) WHERE event_key <> '';
        CREATE TABLE IF NOT EXISTS pet_checkins (
            day TEXT PRIMARY KEY,
            streak INTEGER NOT NULL DEFAULT 1,
            reward_coins INTEGER NOT NULL DEFAULT 0,
            reward_exp INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS pet_care_items (
            item_id TEXT PRIMARY KEY,
            bought_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS pet_achievements (
            ach_id TEXT PRIMARY KEY,
            unlocked_at INTEGER NOT NULL DEFAULT 0
        );
        """
    )


def _conn():
    conn = db.get_conn()
    key = "%s:%s" % (getattr(conn, "database", ""), id(conn))
    if key not in _ENSURED:
        with _LOCK:
            if key not in _ENSURED:
                _ensure_tables(conn)
                conn.commit()
                _ENSURED.add(key)
    return conn


def _reset_tables_cache_for_test() -> None:
    """测试换库时清掉建表缓存（正常流程跟着 db._inited_paths 走，一般不用调）。"""
    with _LOCK:
        _ENSURED.clear()


def _load_state(conn, now: int) -> dict:
    row = conn.execute("SELECT * FROM pet_care_state WHERE id=1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO pet_care_state(id, fullness, mood, cleanliness, energy, affection, exp, coins, equipped, last_decay_ms, created_at, updated_at) "
            "VALUES(1,?,?,?,?,?,?,?,?,?,?,?)",
            (DEFAULT_STATE["fullness"], DEFAULT_STATE["mood"], DEFAULT_STATE["cleanliness"],
             DEFAULT_STATE["energy"], DEFAULT_STATE["affection"], 0, 20, "", now, now, now),
        )
        # K669 顺手修：GET /api/care/state 在空库首次读取时会插入初始行，之前没提交，
        # 会把线程连接上的写事务一直挂着（其他进程/测试写同一个库就报 database is locked）。
        conn.commit()
        row = conn.execute("SELECT * FROM pet_care_state WHERE id=1").fetchone()
    return _row_to_state(row, now)


def _row_to_state(row, now: int) -> dict:
    d = dict(row)
    st = {
        "fullness": _clamp(_float(d.get("fullness"), DEFAULT_STATE["fullness"]), STAT_FLOOR["fullness"], 100.0),
        "mood": _clamp(_float(d.get("mood"), DEFAULT_STATE["mood"]), STAT_FLOOR["mood"], 100.0),
        "cleanliness": _clamp(_float(d.get("cleanliness"), DEFAULT_STATE["cleanliness"]), STAT_FLOOR["cleanliness"], 100.0),
        "energy": _clamp(_float(d.get("energy"), DEFAULT_STATE["energy"]), STAT_FLOOR["energy"], 100.0),
        "affection": max(0, min(100, _int(d.get("affection"), 1))),
        "exp": max(0, _int(d.get("exp"), 0)),
        "coins": max(0, _int(d.get("coins"), 0)),
        "equipped": str(d.get("equipped") or "") if str(d.get("equipped") or "") in ITEM_BY_ID else "",
        "last_decay_ms": _int(d.get("last_decay_ms"), now),
        "created_at": _int(d.get("created_at"), now),
        "updated_at": _int(d.get("updated_at"), now),
    }
    return _apply_decay(st, now)


def _apply_decay(st: dict, now: int) -> dict:
    last = _int(st.get("last_decay_ms"), now)
    if last <= 0:
        st["last_decay_ms"] = now
        return st
    elapsed_ms = max(0, now - last)
    if elapsed_ms <= 0:
        return st
    hours = min(OFFLINE_CAP_HOURS, elapsed_ms / 3600000.0)
    for k in STAT_KEYS:
        val = _float(st.get(k), DEFAULT_STATE[k]) + HOURLY_DELTA[k] * hours
        st[k] = round(_clamp(val, STAT_FLOOR[k], 100.0), 2)
    st["last_decay_ms"] = now
    return st


def _save_state(conn, st: dict, now: int) -> None:
    st["updated_at"] = now
    conn.execute(
        "UPDATE pet_care_state SET fullness=?, mood=?, cleanliness=?, energy=?, affection=?, exp=?, coins=?, equipped=?, last_decay_ms=?, updated_at=? WHERE id=1",
        (st["fullness"], st["mood"], st["cleanliness"], st["energy"], st["affection"],
         st["exp"], st["coins"], st["equipped"], st["last_decay_ms"], now),
    )


def _log_event(conn, kind: str, now: int, *, delta: dict | None = None, note: str = "",
               day: str | None = None, event_key: str = "") -> bool:
    try:
        conn.execute(
            "INSERT INTO pet_care_log(kind, day, delta_json, note, event_key, created_at) VALUES(?,?,?,?,?,?)",
            (kind, day or day_of(now), json.dumps(delta or {}, ensure_ascii=False), note or "", event_key or "", now),
        )
        return True
    except Exception as exc:
        # event_key 冲突 = 同一事件重复上报，幂等跳过
        if "UNIQUE" in str(exc).upper():
            return False
        raise


def _count_kind(conn, kind: str, until_ms: int | None = None, since_day: str | None = None) -> int:
    sql = "SELECT COUNT(*) AS c FROM pet_care_log WHERE kind=?"
    args: list = [kind]
    if until_ms is not None:
        sql += " AND created_at<=?"
        args.append(int(until_ms))
    if since_day:
        sql += " AND day>=?"
        args.append(since_day)
    try:
        row = conn.execute(sql, args).fetchone()
        return int(row["c"] if row else 0)
    except Exception:
        return 0


def _today_count(conn, kind: str, day: str) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM pet_care_log WHERE kind=? AND day=?", (kind, day)).fetchone()
    return int(row["c"] if row else 0)


def _last_event_at(conn, kind: str) -> int:
    row = conn.execute("SELECT MAX(created_at) AS t FROM pet_care_log WHERE kind=?", (kind,)).fetchone()
    return _int(row["t"], 0) if row else 0


def _max_streak(conn) -> int:
    row = conn.execute("SELECT COALESCE(MAX(streak),0) AS s FROM pet_checkins").fetchone()
    return _int(row["s"], 0) if row else 0


def _today_checkin(conn, day: str) -> dict | None:
    row = conn.execute("SELECT * FROM pet_checkins WHERE day=?", (day,)).fetchone()
    if not row:
        return None
    d = dict(row)
    return {
        "day": d.get("day"),
        "streak": _int(d.get("streak"), 1),
        "reward_coins": _int(d.get("reward_coins"), 0),
        "reward_exp": _int(d.get("reward_exp"), 0),
        "created_at": _int(d.get("created_at"), 0),
    }


def _focus_stats(conn) -> tuple[int, int]:
    rows = conn.execute("SELECT delta_json FROM pet_care_log WHERE kind='focus'").fetchall()
    cnt, minutes = 0, 0
    for r in rows:
        cnt += 1
        try:
            d = json.loads(r["delta_json"] or "{}")
            minutes += max(0, _int(d.get("minutes"), 0))
        except Exception:
            pass
    return cnt, minutes


def _item_count(conn) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM pet_care_items").fetchone()
    return int(row["c"] if row else 0)


def _ach_progress(conn, st: dict, a: dict) -> tuple[int, int]:
    kind = a.get("kind")
    target = max(1, _int(a.get("target"), 1))
    if kind in ACTIONS:
        cur = _count_kind(conn, kind)
    elif kind == "checkin_streak":
        cur = _max_streak(conn)
    elif kind == "focus_count":
        cur = _focus_stats(conn)[0]
    elif kind == "focus_minutes":
        cur = _focus_stats(conn)[1]
    elif kind == "level":
        cur = level_info(st.get("exp", 0))["level"]
    elif kind == "items":
        cur = _item_count(conn)
    else:
        cur = 0
    return min(cur, target), target


def _evaluate_achievements(conn, st: dict, now: int) -> list[dict]:
    """检查并自动解锁成就（奖励直接进金币/经验，最多两轮处理等级类连锁）。"""
    newly: list[dict] = []
    for _pass in range(2):
        unlocked_rows = {r["ach_id"] for r in conn.execute("SELECT ach_id FROM pet_achievements").fetchall()}
        progressed = False
        for a in ACHIEVEMENTS:
            if a["id"] in unlocked_rows:
                continue
            cur, target = _ach_progress(conn, st, a)
            if cur < target:
                continue
            conn.execute("INSERT OR IGNORE INTO pet_achievements(ach_id, unlocked_at) VALUES(?,?)", (a["id"], now))
            rc = _int(a.get("coins"), 0)
            re = _int(a.get("exp"), 0)
            st["coins"] = max(0, _int(st.get("coins"), 0) + rc)
            before = level_info(st.get("exp", 0))["level"]
            st["exp"] = max(0, _int(st.get("exp"), 0) + re)
            after = level_info(st.get("exp", 0))["level"]
            _log_event(conn, "achievement", now, delta={"coins": rc, "exp": re, "ach": a["id"]},
                       note=a["name"], event_key="ach:" + a["id"])
            item = {"id": a["id"], "name": a["name"], "desc": a["desc"], "icon": a.get("icon", "🏅"),
                    "coins": rc, "exp": re, "level_gained": max(0, after - before)}
            newly.append(item)
            progressed = True
        if not progressed:
            break
    return newly


def _snapshot(st: dict, now: int) -> dict:
    lv = level_info(st.get("exp", 0))
    vals = {k: round(float(st[k]), 1) for k in STAT_KEYS}
    lowest_key = min(STAT_KEYS, key=lambda k: vals[k])
    lowest = vals[lowest_key]
    if lowest < 40:
        mood_label = "有点蔫，想让你陪陪"
    elif lowest < 60:
        mood_label = "还凑合，等你来照顾"
    elif lowest < 80:
        mood_label = "挺自在的"
    else:
        mood_label = "精神很好"
    tip_map = {
        "fullness": "小桌肚子有点空，喂它吃点东西吧。",
        "cleanliness": "该擦擦脸啦，擦完清清爽爽的。",
        "energy": "它有点困了，哄它睡一会儿吧。",
        "mood": "摸摸它的头，它就高兴了。",
    }
    tip = tip_map.get(lowest_key, "今天状态不错，陪它做点什么都行。") if lowest < 60 else "今天状态不错，陪它做点什么都行。"
    return {
        "fullness": vals["fullness"],
        "mood": vals["mood"],
        "cleanliness": vals["cleanliness"],
        "energy": vals["energy"],
        "affection": int(st.get("affection", 0)),
        "exp": int(st.get("exp", 0)),
        "coins": int(st.get("coins", 0)),
        "equipped": str(st.get("equipped") or ""),
        "level": lv["level"],
        "title": lv["title"],
        "level_info": lv,
        "mood_label": mood_label,
        "tip": tip,
        "lowest_stat": lowest_key,
        "stats": [{"key": k, "label": STAT_LABELS[k], "icon": STAT_ICONS[k], "value": vals[k]} for k in STAT_KEYS],
        "updated_at": int(now),
        "not_guilt": True,
    }


def _weak_reason(aid: str, stat_key: str) -> str:
    if aid == "play" and stat_key == "fullness":
        return "小桌肚子空空的，先喂点东西再玩吧。"
    if aid == "play" and stat_key == "energy":
        return "它有点累了，先让它歇一会儿吧。"
    return "它现在不太方便做这个，先缓一缓。"


def _action_meta(conn, st: dict, now: int, day: str) -> list[dict]:
    out = []
    for aid, cfg in ACTIONS.items():
        last = _last_event_at(conn, aid)
        cd_left = max(0, int(cfg["cooldown"]) - max(0, int((now - last) / 1000))) if last else 0
        used = _today_count(conn, aid, day)
        left_today = max(0, int(cfg["daily_cap"]) - used)
        reason = ""
        code = ""
        if left_today <= 0:
            code, reason = "daily_cap", "今天已经做满 %d 次啦，明天再来。" % int(cfg["daily_cap"])
        elif cd_left > 0:
            code, reason = "cooldown", "刚做完，%d 秒后再来。" % cd_left
        else:
            fr = cfg.get("full_reject")
            if fr and st.get(fr[0], 0) >= fr[1]:
                code, reason = "full", fr[2]
            else:
                eq = cfg.get("requires") or {}
                for k, need in eq.items():
                    if st.get(k, 0) < need:
                        code, reason = "weak", _weak_reason(aid, k)
                        break
        out.append({
            "id": aid, "label": cfg["label"], "icon": cfg["icon"],
            "cooldown_sec": int(cfg["cooldown"]), "cooldown_left": cd_left,
            "daily_cap": int(cfg["daily_cap"]), "used_today": used, "left_today": left_today,
            "enabled": not code, "code": code, "reason": reason,
            "coins": int(cfg.get("coins", 0)), "exp": int(cfg.get("exp", 0)),
        })
    return out


def _checkin_view(conn, day: str) -> dict:
    today = _today_checkin(conn, day)
    streak = _int(today["streak"], 0) if today else 0
    if not today:
        y = _today_checkin(conn, _shift_day(day, -1))
        streak = _int(y["streak"], 0) if y else 0
    return {
        "today_done": bool(today),
        "streak": streak,
        "last_day": today["day"] if today else "",
        "today_reward": {"coins": today["reward_coins"], "exp": today["reward_exp"]} if today else {},
    }


def _state_payload(conn, now: int) -> dict:
    st = _load_state(conn, now)
    day = day_of(now)
    snap = _snapshot(st, now)
    return {
        "state": st,
        "view": snap,
        "actions": _action_meta(conn, st, now, day),
        "checkin": _checkin_view(conn, day),
        "day": day,
    }


def _resp_payload(conn, now: int) -> dict:
    p = _state_payload(conn, now)
    return {"state": p["view"], "actions": p["actions"], "checkin": p["checkin"]}


def state_snapshot(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        p = _state_payload(conn, now)
        # K669：只读接口不把写事务挂在线程连接上（首次读空库可能刚初始化过状态行）
        conn.commit()
        return {"ok": True, **p["view"], "actions": p["actions"], "checkin": p["checkin"],
                "day": p["day"], "server_now": now}


def _apply_effects(st: dict, effects: dict) -> dict:
    applied = {}
    for k, dv in effects.items():
        if k not in STAT_KEYS:
            continue
        before = float(st.get(k, 0.0))
        after = round(_clamp(before + float(dv), STAT_FLOOR[k], 100.0), 2)
        st[k] = after
        applied[k] = round(after - before, 2)
    return applied


def perform_action(action: str, now_ms: int | None = None) -> dict:
    aid = str(action or "").strip()
    now = _now_ms(now_ms)
    day = day_of(now)
    if aid not in ACTIONS:
        return {"ok": False, "code": "bad_action", "error": "不认识这个动作。"}
    cfg = ACTIONS[aid]
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        # 先提交衰减后的基数，避免冷却拒绝时丢失衰减
        _save_state(conn, st, now)
        last = _last_event_at(conn, aid)
        if last and now - last < int(cfg["cooldown"]) * 1000:
            left = max(1, int(cfg["cooldown"]) - int((now - last) / 1000))
            conn.commit()
            return {"ok": False, "code": "cooldown", "retry_after_sec": left,
                    "error": "刚做完，%d 秒后再来。" % left, **_resp_payload(conn, now)}
        if _today_count(conn, aid, day) >= int(cfg["daily_cap"]):
            conn.commit()
            return {"ok": False, "code": "daily_cap",
                    "error": "今天已经做满 %d 次啦，明天再来。" % int(cfg["daily_cap"]),
                    **_resp_payload(conn, now)}
        fr = cfg.get("full_reject")
        if fr and st.get(fr[0], 0) >= fr[1]:
            conn.commit()
            return {"ok": False, "code": "full", "error": fr[2], **_resp_payload(conn, now)}
        for k, need in (cfg.get("requires") or {}).items():
            if st.get(k, 0) < need:
                msg = _weak_reason(aid, k)
                conn.commit()
                return {"ok": False, "code": "weak", "error": msg, **_resp_payload(conn, now)}
        applied = _apply_effects(st, cfg.get("effects") or {})
        if cfg.get("affection"):
            st["affection"] = max(0, min(100, int(st.get("affection", 0)) + int(cfg["affection"])))
        coins = int(cfg.get("coins") or 0)
        exp = int(cfg.get("exp") or 0)
        before_lv = level_info(st.get("exp", 0))["level"]
        st["coins"] = max(0, int(st.get("coins", 0)) + coins)
        st["exp"] = max(0, int(st.get("exp", 0)) + exp)
        after_lv = level_info(st.get("exp", 0))["level"]
        _log_event(conn, aid, now, delta={"stats": applied, "coins": coins, "exp": exp,
                                           "affection": int(cfg.get("affection") or 0)},
                   note=cfg.get("done", ""))
        unlocked = _evaluate_achievements(conn, st, now)
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        return {
            "ok": True, "action": aid, "label": cfg["label"], "icon": cfg["icon"],
            "message": cfg.get("done", ""), "effects": applied,
            "coins": coins, "exp": exp, "level_up": max(0, after_lv - before_lv),
            "unlocked": unlocked, "state": payload["view"], "actions": payload["actions"],
            "checkin": payload["checkin"], "day": day,
        }


def checkin(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    day = day_of(now)
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        existing = _today_checkin(conn, day)
        if existing:
            payload = _state_payload(conn, now)
            return {"ok": True, "already": True, "day": day, "streak": existing["streak"],
                    "reward": {"coins": 0, "exp": 0}, "message": "今天已经签过啦。",
                    "unlocked": [], "state": payload["view"], "actions": payload["actions"],
                    "checkin": payload["checkin"]}
        y = _today_checkin(conn, _shift_day(day, -1))
        streak = (_int(y["streak"], 0) + 1) if y else 1
        coins = 6 + min(streak, 7) * 2
        exp = 8 + min(streak, 7) * 3
        conn.execute("INSERT INTO pet_checkins(day, streak, reward_coins, reward_exp, created_at) VALUES(?,?,?,?,?)",
                     (day, streak, coins, exp, now))
        before_lv = level_info(st.get("exp", 0))["level"]
        st["coins"] = max(0, int(st.get("coins", 0)) + coins)
        st["exp"] = max(0, int(st.get("exp", 0)) + exp)
        after_lv = level_info(st.get("exp", 0))["level"]
        _log_event(conn, "checkin", now, delta={"coins": coins, "exp": exp, "streak": streak}, note="每日签到")
        unlocked = _evaluate_achievements(conn, st, now)
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        return {"ok": True, "already": False, "day": day, "streak": streak,
                "reward": {"coins": coins, "exp": exp},
                "message": "签到成功，连续 %d 天。" % streak,
                "level_up": max(0, after_lv - before_lv), "unlocked": unlocked,
                "state": payload["view"], "actions": payload["actions"], "checkin": payload["checkin"]}


def award_focus(minutes: int, now_ms: int | None = None, started_at: int = 0) -> dict:
    """专注陪伴完整走完时由 focus_session_status 调用；按 started_at 幂等。"""
    mins = max(1, min(180, _int(minutes, 0)))
    now = _now_ms(now_ms)
    key = "focus:%s" % (_int(started_at, 0) or now)
    coins = 8 + (mins // 5) * 2
    exp = 15 + (mins // 5) * 3
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        inserted = _log_event(conn, "focus", now, delta={"minutes": mins, "coins": coins, "exp": exp},
                              note="专注陪伴 %d 分钟" % mins, event_key=key)
        if not inserted:
            payload = _state_payload(conn, now)
            return {"ok": True, "already": True, "minutes": mins, "reward": {"coins": 0, "exp": 0},
                    "unlocked": [], "state": payload["view"]}
        st["mood"] = round(_clamp(float(st["mood"]) + 8.0, STAT_FLOOR["mood"], 100.0), 2)
        st["fullness"] = round(_clamp(float(st["fullness"]) - 4.0, STAT_FLOOR["fullness"], 100.0), 2)
        st["coins"] = int(st["coins"]) + coins
        st["exp"] = int(st["exp"]) + exp
        unlocked = _evaluate_achievements(conn, st, now)
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        return {"ok": True, "already": False, "minutes": mins, "reward": {"coins": coins, "exp": exp},
                "unlocked": unlocked, "state": payload["view"]}


def buy_item(item_id: str, now_ms: int | None = None) -> dict:
    iid = str(item_id or "").strip()
    now = _now_ms(now_ms)
    if iid not in ITEM_BY_ID:
        return {"ok": False, "code": "bad_item", "error": "没有这件小物。"}
    item = ITEM_BY_ID[iid]
    price = int(item["price"])
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        owned = {r["item_id"] for r in conn.execute("SELECT item_id FROM pet_care_items").fetchall()}
        if iid in owned:
            payload = _state_payload(conn, now)
            return {"ok": False, "code": "owned", "error": "这件小物已经买过啦。", "state": payload["view"]}
        if int(st["coins"]) < price:
            payload = _state_payload(conn, now)
            return {"ok": False, "code": "not_enough_coins",
                    "error": "金币还差 %d 枚，多陪陪小桌、签签到就攒够啦。" % (price - int(st["coins"])),
                    "state": payload["view"]}
        st["coins"] = int(st["coins"]) - price
        conn.execute("INSERT INTO pet_care_items(item_id, bought_at) VALUES(?,?)", (iid, now))
        _log_event(conn, "buy", now, delta={"coins": -price, "item": iid}, note="买下「%s」" % item["name"])
        unlocked = _evaluate_achievements(conn, st, now)
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        return {"ok": True, "item_id": iid, "item": item, "message": "买下「%s」啦，去衣橱换上吧。" % item["name"],
                "unlocked": unlocked, "state": payload["view"]}


def equip_item(item_id: str, now_ms: int | None = None) -> dict:
    iid = str(item_id or "").strip()
    now = _now_ms(now_ms)
    if iid and iid not in ITEM_BY_ID:
        return {"ok": False, "code": "bad_item", "error": "没有这件小物。"}
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        owned = {r["item_id"] for r in conn.execute("SELECT item_id FROM pet_care_items").fetchall()}
        if iid and iid not in owned:
            return {"ok": False, "code": "not_owned", "error": "还没买这件小物，先去装扮铺看看。"}
        old = str(st.get("equipped") or "")
        st["equipped"] = iid
        if old != iid:
            _log_event(conn, "equip", now, delta={"from": old, "to": iid},
                       note=("换上「%s」" % ITEM_BY_ID[iid]["name"]) if iid else "摘下小物")
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        msg = ("换上「%s」啦。" % ITEM_BY_ID[iid]["name"]) if iid else "把小物摘下来啦。"
        return {"ok": True, "equipped": iid, "message": msg, "state": payload["view"]}


def _achievement_view(conn, st: dict) -> list[dict]:
    unlocked = {r["ach_id"]: _int(r["unlocked_at"], 0) for r in conn.execute("SELECT ach_id, unlocked_at FROM pet_achievements").fetchall()}
    out = []
    for a in ACHIEVEMENTS:
        cur, target = _ach_progress(conn, st, a)
        out.append({
            "id": a["id"], "name": a["name"], "desc": a["desc"], "icon": a.get("icon", "🏅"),
            "coins": _int(a.get("coins"), 0), "exp": _int(a.get("exp"), 0),
            "unlocked": a["id"] in unlocked, "unlocked_at": unlocked.get(a["id"], 0),
            "progress": {"current": cur, "target": target},
        })
    return out


def _items_view(conn, st: dict) -> list[dict]:
    owned = {r["item_id"]: _int(r["bought_at"], 0) for r in conn.execute("SELECT item_id, bought_at FROM pet_care_items").fetchall()}
    out = []
    for it in ITEMS:
        out.append({
            "id": it["id"], "name": it["name"], "desc": it["desc"], "price": int(it["price"]),
            "slot": it.get("slot", ""), "owned": it["id"] in owned,
            "equipped": st.get("equipped") == it["id"], "bought_at": owned.get(it["id"], 0),
        })
    return out


def _week_view(conn, now: int) -> dict:
    today = day_of(now)
    start_day = _shift_day(today, -6)
    rows = conn.execute(
        "SELECT kind, delta_json FROM pet_care_log WHERE day>=? AND day<=? AND kind IN ('feed','pat','bath','play','sleep','focus','checkin','achievement')",
        (start_day, today),
    ).fetchall()
    counts = {k: 0 for k in ("feed", "pat", "bath", "play", "sleep", "checkin", "achievement")}
    focus_count, focus_minutes, coins, exp = 0, 0, 0, 0
    for r in rows:
        k = r["kind"]
        try:
            d = json.loads(r["delta_json"] or "{}")
        except Exception:
            d = {}
        if k in counts:
            counts[k] += 1
        if k == "focus":
            focus_count += 1
            focus_minutes += max(0, _int(d.get("minutes"), 0))
        c = _int(d.get("coins"), 0)
        e = _int(d.get("exp"), 0)
        if c > 0:
            coins += c
        if e > 0:
            exp += e
    if focus_count or counts["feed"] or counts["pat"] or counts["bath"] or counts["play"] or counts["sleep"] or counts["checkin"]:
        parts = []
        if counts["feed"]:
            parts.append("喂了 %d 次" % counts["feed"])
        if counts["pat"]:
            parts.append("摸了摸 %d 下" % counts["pat"])
        if counts["bath"]:
            parts.append("擦了 %d 次脸" % counts["bath"])
        if counts["play"]:
            parts.append("陪玩 %d 次" % counts["play"])
        if focus_minutes:
            parts.append("一起专注了 %d 分钟" % focus_minutes)
        if counts["checkin"]:
            parts.append("签到 %d 天" % counts["checkin"])
        sentence = "这周你" + "、".join(parts) + "。它都记着呢，但不会跟你算账。"
    else:
        sentence = "这周还没怎么碰它，没事，它一直在桌边等你。"
    return {
        "start_day": start_day, "end_day": today, "days": 7,
        "actions": counts, "focus_sessions": focus_count, "focus_minutes": focus_minutes,
        "coins_earned": coins, "exp_earned": exp, "sentence": sentence,
    }


def _recent_view(conn, limit: int = 12) -> list[dict]:
    rows = conn.execute(
        "SELECT kind, day, delta_json, note, created_at FROM pet_care_log ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, min(50, int(limit))),),
    ).fetchall()
    out = []
    for r in rows:
        k = r["kind"]
        ts = _int(r["created_at"], 0)
        try:
            t = _dt.datetime.fromtimestamp(ts / 1000.0).strftime("%m-%d %H:%M")
        except Exception:
            t = ""
        out.append({
            "kind": k, "label": _KIND_LABELS.get(k, k), "note": str(r["note"] or ""),
            "day": str(r["day"] or ""), "at": ts, "time": t,
        })
    return out


def overview(now_ms: int | None = None) -> dict:
    now = _now_ms(now_ms)
    with _LOCK:
        conn = _conn()
        st = _load_state(conn, now)
        _save_state(conn, st, now)
        conn.commit()
        payload = _state_payload(conn, now)
        day = day_of(now)
        today_actions = {k: _today_count(conn, k, day) for k in ACTIONS}
        today_focus = conn.execute(
            "SELECT delta_json FROM pet_care_log WHERE kind='focus' AND day=?", (day,)
        ).fetchall()
        today_focus_min = 0
        for _r in today_focus:
            try:
                today_focus_min += max(0, _int(json.loads(_r["delta_json"] or "{}").get("minutes", 0), 0))
            except Exception:
                pass
        return {
            "ok": True,
            **payload["view"],
            "actions": payload["actions"],
            "checkin": payload["checkin"],
            "achievements": _achievement_view(conn, st),
            "items": _items_view(conn, st),
            "week": _week_view(conn, now),
            "today": {"day": day, "actions": today_actions, "focus_sessions": len(today_focus),
                      "focus_minutes": today_focus_min},
            "recent": _recent_view(conn, 12),
            "server_now": now,
        }