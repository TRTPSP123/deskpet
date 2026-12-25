# -*- coding: utf-8 -*-
"""K377–K380：小桌「自己的小时间 · 小发现」（D2 小生活 / D5 可读有限性，0 LLM、0 主动消息）。

- 桌宠每天可以自己在桌边/手边转一圈，带回来一条本地确定性「小发现」，夹进自己的小本；
- 每天最多 3 次、两次之间 5 分钟冷却；精力太低或太需要休息时温和拒绝，不硬推；
- 只在本地写 `curiosity_walks` 与状态核小增量，不联网、不写对话、不弹通知、不编外面的大事。
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
WALK_COOLDOWN_MS = 5 * 60 * 1000
DAILY_CAP = 3
WALK_KEY = "ui.curiosity_walk_at"
LIMITS_NOTE = "它只在桌边和手边转一转，不联网、不编外面的大事。"
_MOOD_TEXT = {
    "calm": "平静", "happy": "开心", "excited": "兴奋",
    "down": "低落", "tired": "困倦", "angry": "有点炸毛",
}
_EXPR_KEY = {
    "calm": "calm", "happy": "happy", "excited": "happy",
    "down": "low", "tired": "tired", "angry": "angry",
}

# 每条 = (标题, 小发现正文, 动作建议, 来源类别)；都是桌边/手边的小观察与小念头，不假装知道窗外实况。
DISCOVERIES = [
    ("慢半拍的光", "它发现：下午的光比上午慢半拍，适合把动作也放慢一点。", "peek", "桌边观察"),
    ("给自己留一小块空", "它把桌角理出一小块空地，发现空着的地方也会让人松一口气。", "breathe", "小实验"),
    ("不急着接话", "它试着把一句想说的话在心里多放了三秒，发现不说出来也不会少什么。", "sit", "小念头"),
    ("眨眼也会休息", "它慢慢眨了几次眼，发现眼睛松下来的时候，脑子也跟着慢了一点。", "breathe", "小实验"),
    ("窗边的一步", "它在窗边来回走了两圈，没看见什么大事，但脚步比刚才轻。", "look_around", "桌边观察"),
    ("名字里的颜色", "它念了一遍自己的名字，觉得今天这个名字像一杯温温的牛奶。", "write", "小念头"),
    ("安静也有形状", "它安静坐了一会儿，发现安静不是空的，像一块刚好能坐下的垫子。", "sit", "小念头"),
    ("把待办翻个面", "它把今天的小事翻到背面看了看，发现没做完的那面也没那么吓人。", "bored", "小念头"),
    ("伸懒腰的时机", "它试了试在累之前先伸个懒腰，发现身体比想象中好说话。", "yawn", "小实验"),
    ("一个小小的开始", "它只做了开头，没有催自己做完；发现开始本身也算数。", "breathe", "桌边观察"),
    ("发呆的用处", "它对着同一个地方发了会儿呆，回来时脑子里少了一点杂音。", "idle", "小念头"),
    ("桌面上的路", "它沿着桌边走了半圈，给每天看惯的地方换了个顺序。", "peek", "小实验"),
    ("把声音调小", "它把周围的动静在心里调小一格，发现自己的呼吸声就出来了。", "sit", "小念头"),
    ("先看一眼再靠近", "它先远远看了一会儿，再慢慢靠近，发现不着急也没错过什么。", "look_around", "桌边观察"),
    ("写下一行就够", "它写下短短一行，没打算写成大道理，纸面反而清爽了。", "write", "小实验"),
    ("不跟昨天比较", "它把今天和昨天分开放，发现今天有今天自己的样子。", "idle", "小念头"),
    ("转身看一看", "它转过身看了看平时背对的方向，发现那里也有一小块光。", "peek", "桌边观察"),
    ("慢慢呼吸三次", "它数了三次呼吸，什么也没想；数完觉得肩膀低了一点。", "breathe", "小实验"),
    ("把问题放在手边", "它没有急着回答一个问题，只是把它放在手边，等它自己长出答案。", "breathe", "小念头"),
    ("小步也算走路", "它只往前挪了一小步，发现路并没有要求一次走完。", "look_around", "小念头"),
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_now(now_ms) -> int:
    """非法/布尔/NaN/Inf 时钟回退当前时间；保留合法 0。"""
    if now_ms is not None and not isinstance(now_ms, bool):
        try:
            f = float(now_ms)
            if math.isfinite(f):
                return int(f)
        except (TypeError, ValueError, OverflowError):
            pass
    return _now_ms()


def _safe_int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None or value == "":
        return int(default)
    try:
        f = float(value)
        if not math.isfinite(f):
            return int(default)
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _valid_day(day) -> str:
    try:
        raw = str(day or "").strip()
        d = datetime.strptime(raw, "%Y-%m-%d")
        return d.strftime("%Y-%m-%d") if d.strftime("%Y-%m-%d") == raw else ""
    except Exception:
        return ""


def day_key(now_ms: int | None = None) -> str:
    now = _safe_now(now_ms)
    return datetime.fromtimestamp(now / 1000.0, _TZ).strftime("%Y-%m-%d")


def _hm(ts_ms: int) -> str:
    try:
        ts = _safe_int(ts_ms, 0)
        if ts <= 0:
            return ""
        return datetime.fromtimestamp(ts / 1000.0, _TZ).strftime("%H:%M")
    except Exception:
        return ""


def _day_short(day: str) -> str:
    try:
        raw = str(day or "").strip()
        d = datetime.strptime(raw, "%Y-%m-%d")
        return f"{d.month}月{d.day}日"
    except Exception:
        return ""


def _num(value, default: float) -> float:
    if isinstance(value, bool) or value is None or value == "":
        return float(default)
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    return f if math.isfinite(f) else float(default)


def _ensure_table(conn) -> None:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS curiosity_walks ("
            "id TEXT PRIMARY KEY, day_key TEXT NOT NULL, seq INTEGER NOT NULL, "
            "title TEXT NOT NULL, detail TEXT NOT NULL, action TEXT DEFAULT 'look_around', "
            "source TEXT DEFAULT '桌边观察', created_at INTEGER NOT NULL)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_curiosity_walks_day "
            "ON curiosity_walks(day_key, seq)"
        )
    except Exception:
        pass


def _row_payload(r) -> dict:
    row = dict(r)
    day = str(row.get("day_key") or "")
    created = _safe_int(row.get("created_at"), 0)
    return {
        "id": str(row.get("id") or ""),
        "day": day,
        "day_short": _day_short(day),
        "seq": _safe_int(row.get("seq"), 0),
        "title": row.get("title") or "",
        "detail": row.get("detail") or "",
        "action": row.get("action") or "look_around",
        "source": row.get("source") or "桌边观察",
        "created_at": created,
        "hm": _hm(created) if created > 0 else "",
    }


def day_rows(conn, day: str | None = None) -> list[dict]:
    _ensure_table(conn)
    d = _valid_day(day) if day is not None else ""
    if not d:
        d = day_key()
    rows = conn.execute(
        "SELECT * FROM curiosity_walks WHERE day_key=? ORDER BY seq ASC, created_at ASC",
        (d,)).fetchall()
    return [_row_payload(r) for r in rows]


def recent_rows(conn, before_day: str | None = None, limit: int = 3) -> list[dict]:
    """回看小本：默认取今天之前的最近几条（不含今天）。"""
    _ensure_table(conn)
    d = _valid_day(before_day) if before_day is not None else ""
    if not d:
        d = day_key()
    n = _safe_int(limit, 3) if limit is not None and not isinstance(limit, bool) else 3
    n = max(1, min(n, 50))
    rows = conn.execute(
        "SELECT * FROM curiosity_walks WHERE day_key < ? "
        "ORDER BY created_at DESC, seq DESC LIMIT ?",
        (d, n)).fetchall()
    return [_row_payload(r) for r in rows]


def cooldown_state(now_ms: int | None = None) -> dict:
    now = _safe_now(now_ms)
    try:
        from .. import settings_store
        last = _safe_int(settings_store.get(WALK_KEY, "0"), 0)
    except Exception:
        last = 0
    until = last + WALK_COOLDOWN_MS if last > 0 else 0
    left = max(0, until - now) if until else 0
    # 未来时间戳/坏时间只保留一个完整冷却窗，不无限期卡死
    left = min(left, WALK_COOLDOWN_MS)
    return {
        "cooldown_until": now + left if left > 0 else 0,
        "cooldown_left_sec": int((left + 999) // 1000) if left > 0 else 0,
    }


def _mood_snapshot(conn, now: int) -> dict:
    try:
        from . import world_state as _ws
        st = _ws.ensure_state(conn, now)
    except Exception:
        st = {}
    label = str(st.get("mood_label") or "calm")
    return {
        "mood_label": label,
        "mood_text": _MOOD_TEXT.get(label, "平静"),
        "expression": _EXPR_KEY.get(label, "calm"),
        "energy": round(max(0.0, min(1.0, _num(st.get("energy"), 0.78))), 2),
        "rest": round(max(0.0, min(1.0, _num(st.get("rest"), 0.35))), 2),
        "curiosity": round(max(0.0, min(1.0, _num(st.get("curiosity"), 0.55))), 2),
        "competence": round(max(0.0, min(1.0, _num(st.get("competence"), 0.5))), 2),
        "autonomy": round(max(0.0, min(1.0, _num(st.get("autonomy"), 0.5))), 2),
    }


def snapshot(conn=None, now_ms: int | None = None) -> dict:
    """K378：只读快照（不插入、不推进 tick、不调模型）。"""
    if conn is None:
        conn = db.get_conn()
    now = _safe_now(now_ms)
    day = day_key(now)
    try:
        items = day_rows(conn, day)
    except Exception:
        items = []
    try:
        recent = recent_rows(conn, day, 3)
    except Exception:
        recent = []
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0] or 0)
        days = int(conn.execute("SELECT COUNT(DISTINCT day_key) FROM curiosity_walks").fetchone()[0] or 0)
    except Exception:
        total, days = len(items), (1 if items else 0)
    count = len(items)
    return {
        "ok": True,
        "day": day,
        "now": now,
        "today": {
            "count": count,
            "cap": DAILY_CAP,
            "left": max(0, DAILY_CAP - count),
            "latest": items[-1] if items else None,
            "items": items,
        },
        "recent": recent,
        "stats": {"total": total, "days": days, "today_count": count, "cap": DAILY_CAP},
        "cooldown": cooldown_state(now),
        "mood": _mood_snapshot(conn, now),
        "limits_note": LIMITS_NOTE,
        "updated_at": now,
    }


def _pick_template(day: str, used_titles: set[str]) -> tuple[str, str, str, str]:
    n = len(DISCOVERIES)
    seed = sum(ord(c) for c in str(day or "")) % n
    try:
        used = set(used_titles or [])
    except TypeError:
        used = set()
    for i in range(n):
        t = DISCOVERIES[(seed + i) % n]
        if t[0] not in used:
            return t
    return DISCOVERIES[seed]


def _line_for(reason: str, res: dict) -> str:
    if reason == "ok":
        return "它转了一圈，带回来一个小发现。"
    if reason == "cooldown":
        left_sec = max(0, _safe_int((res or {}).get("cooldown_left_sec"), 0))
        mins = max(1, (left_sec + 59) // 60)
        return f"它刚转过一圈，过 {mins} 分钟再去转转吧。"
    if reason == "tired":
        return "它有点累了，先让它歇会儿。"
    if reason == "full":
        return f"今天已经转了 {DAILY_CAP} 圈，明天再让它去转转吧。"
    return "它现在没动，等会儿再试试。"


def walk(conn=None, now_ms: int | None = None) -> dict:
    """K379：让它自己转一圈，带回一条小发现并夹进小本。

    约束：5 分钟冷却；每天最多 3 次；精力 < 0.24 或 rest >= 0.80 时温和拒绝；
    只写 curiosity_walks + world_state 小增量 + 冷却时间，不发任何主动消息、不写对话。
    """
    if conn is None:
        conn = db.get_conn()
    now = _safe_now(now_ms)
    day = day_key(now)
    cd = cooldown_state(now)
    if cd["cooldown_left_sec"] > 0:
        try:
            cur_count = len(day_rows(conn, day))
        except Exception:
            cur_count = 0
        res = {"walked": False, "reason": "cooldown", "discovery": None,
               "today_count": cur_count, "cap": DAILY_CAP, **cd}
        return {"ok": True, "result": res, "snapshot": snapshot(conn, now), "line": _line_for("cooldown", res)}
    try:
        from . import world_state as ws
        st = ws.ensure_state(conn, now)
    except Exception:
        st = {}
    energy = _num(st.get("energy"), 0.78)
    rest = _num(st.get("rest"), 0.35)
    if energy < 0.24 or rest >= 0.80:
        res = {"walked": False, "reason": "tired", "discovery": None,
               "today_count": len(day_rows(conn, day)), "cap": DAILY_CAP,
               "cooldown_until": 0, "cooldown_left_sec": 0}
        return {"ok": True, "result": res, "snapshot": snapshot(conn, now), "line": _line_for("tired", res)}
    items = day_rows(conn, day)
    if len(items) >= DAILY_CAP:
        res = {"walked": False, "reason": "full", "discovery": None,
               "today_count": len(items), "cap": DAILY_CAP,
               "cooldown_until": 0, "cooldown_left_sec": 0}
        return {"ok": True, "result": res, "snapshot": snapshot(conn, now), "line": _line_for("full", res)}
    title, detail, action, source = _pick_template(day, {x["title"] for x in items})
    used_ids = {x.get("id") for x in items}
    max_seq = max((_safe_int(x.get("seq"), 0) for x in items), default=0)
    seq = max_seq + 1
    wid = f"walk_{day.replace('-', '')}_{seq:02d}"
    while wid in used_ids:
        seq += 1
        wid = f"walk_{day.replace('-', '')}_{seq:02d}"
    with db._lock:
        conn.execute(
            "INSERT OR REPLACE INTO curiosity_walks(id, day_key, seq, title, detail, action, source, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (wid, day, seq, title, detail, action, source, now))
        conn.commit()
    discovery = {
        "id": wid, "day": day, "day_short": _day_short(day), "seq": seq,
        "title": title, "detail": detail, "action": action, "source": source,
        "created_at": now, "hm": _hm(now),
    }
    # 探索满足一点好奇，也让它更自主、更能干一点；幅度很小，不改变既有情绪阈值。
    try:
        from . import world_state as ws
        ws.apply_delta(conn, {"curiosity": -0.05, "autonomy": 0.025, "competence": 0.015,
                              "valence": 0.02, "arousal": 0.01},
                       cause_event_id=f"curiosity:walk:{day}:{seq}",
                       cause_type="curiosity_walk", at_ms=now)
    except Exception:
        pass
    try:
        from .. import settings_store
        settings_store.set(WALK_KEY, str(now))
    except Exception:
        pass
    until = now + WALK_COOLDOWN_MS
    res = {"walked": True, "reason": "ok", "discovery": discovery,
           "today_count": len(items) + 1, "cap": DAILY_CAP,
           "cooldown_until": until, "cooldown_left_sec": int(WALK_COOLDOWN_MS / 1000)}
    return {"ok": True, "result": res, "snapshot": snapshot(conn, now), "line": _line_for("ok", res)}