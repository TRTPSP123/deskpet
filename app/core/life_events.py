# -*- coding: utf-8 -*-
"""K674 生活事件供给：每天给强自主角色 1~2 条“今天真能说出口的自的事儿”。

来源全部是本地可验证的既有数据，不调模型、不联网、不编经历：
- 今天的小目标（micro_goals）：做了多少、做完没、是不是算了；
- 今天的小仪式（rituals）：这会儿到点没、做过没；
- 今天出门（activity_log kind=travel）：去了哪、干了啥；
- 最近带回来的小纪念品（souvenirs，3 天内）；
- 日历档（calendar）：今天是什么日子（节日/生日）；
- 它自己今天的状态（world_state + micro_life 的今日偏好）：不依赖前面几张表，
  新库/空库也能说一句“今天有点困，想看看窗外”，有状态记录可核。

输出每条带 source / evidence / kind，前端和主动层可追溯。只读，除 micro_goals 日切外不写库。
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
_MAX_TS_MS = 253402300799999  # 9999-12-31 23:59:59.999 UTC，超出 datetime 会 OSError
_MOOD_TEXT = {
    "calm": "挺平静", "happy": "挺开心", "excited": "有点兴奋",
    "down": "有点低落", "tired": "有点困", "angry": "有点炸毛",
}


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is None or isinstance(now_ms, bool):
        return int(time.time() * 1000)
    try:
        v = int(now_ms)
    except (TypeError, ValueError, OverflowError):
        return int(time.time() * 1000)
    if v < 0 or v > _MAX_TS_MS:
        return int(time.time() * 1000)
    return v


def _day(now: int) -> str:
    try:
        v = int(now)
        if v < 0 or v > _MAX_TS_MS:
            raise ValueError("timestamp out of range")
        return datetime.fromtimestamp(v / 1000.0, _TZ).strftime("%Y-%m-%d")
    except Exception:
        return time.strftime("%Y-%m-%d", time.localtime())


def _goal_candidates(conn, now: int) -> list[dict]:
    out: list[dict] = []
    try:
        from . import micro_goals as _mg
        snap = _mg.day_snapshot(conn, now, ensure=True)
    except Exception:
        return out
    if not isinstance(snap, dict):
        return out
    goals = snap.get("goals")
    if not isinstance(goals, (list, tuple)):
        goals = []
    day = str(snap.get("day") or _day(now))
    for g in goals:
        # K677：单条坏数据只跳过该条，不连累同源其它目标
        try:
            if not isinstance(g, dict):
                continue
            title = str(g.get("title") or "").strip()
            if not title:
                continue
            st = str(g.get("status") or "open")
            raw_pct = g.get("progress_pct")
            if isinstance(raw_pct, bool):
                continue
            if raw_pct is None or raw_pct == "":
                pct = 0
            else:
                pct = int(raw_pct)
            pct = max(0, min(100, pct))
            if st == "done":
                text = f"今天那件「{title}」做完了"
                kind, pri = "goal_done", 9
            elif st == "abandoned":
                text = f"今天原本想做「{title}」，后来算了"
                kind, pri = "goal_abandoned", 4
            else:
                text = f"今天想做的「{title}」做了 {pct}%，还没弄完"
                kind, pri = "goal_open", 10
            out.append({
                "id": f"{day}:{kind}:{g.get('id', '')}",
                "kind": kind, "text": text, "priority": pri,
                "source": "micro_goals", "evidence": {"id": g.get("id"), "status": st, "pct": pct},
                "verifiable": True, "day": day,
            })
        except Exception:
            continue
    return out


def _ritual_candidates(conn, now: int) -> list[dict]:
    out: list[dict] = []
    try:
        from . import rituals as _r
        st = _r.today_status(conn, now)
    except Exception:
        return out
    day = str(st.get("day") or _day(now))
    for f in (st.get("fired") or []):
        label = str(f.get("label") or "").strip()
        if label:
            out.append({
                "id": f"{day}:ritual_done:{f.get('id', '')}",
                "kind": "ritual_done", "text": f"今天的「{label}」已经做过了",
                "priority": 5, "source": "rituals",
                "evidence": {"id": f.get("id"), "hm": f.get("hm", "")},
                "verifiable": True, "day": day,
            })
    nxt = st.get("next") or {}
    if nxt and nxt.get("state") == "now" and not nxt.get("tomorrow"):
        label = str(nxt.get("label") or "").strip()
        if label:
            out.append({
                "id": f"{day}:ritual_now:{nxt.get('id', '')}",
                "kind": "ritual_now", "text": f"这会儿正好是「{label}」的点",
                "priority": 6, "source": "rituals",
                "evidence": {"id": nxt.get("id"), "time": nxt.get("time", "")},
                "verifiable": True, "day": day,
            })
    return out


def _trip_candidate(session_id: str, now: int) -> list[dict]:
    try:
        from . import travel as _travel
        t = _travel.today_trip(session_id or "")
    except Exception:
        return []
    if not t:
        return []
    place = str(t.get("title") or "").strip()
    if not place:
        return []
    detail = str(t.get("detail") or "").strip()
    text = f"今天出门去了{place[:24]}"
    if detail:
        text += "，" + detail[:28].rstrip("。")
    return [{
        "id": f"{_day(now)}:trip:{t.get('id', place[:8])}",
        "kind": "trip_today", "text": text, "priority": 7,
        "source": "activity_log", "evidence": {"id": t.get("id"), "kind": "travel"},
        "verifiable": True, "day": _day(now),
    }]


def _souvenir_candidate(now: int) -> list[dict]:
    try:
        from . import souvenirs as _sv
        items = (_sv.list_items(5) or {}).get("items") or []
    except Exception:
        return []
    if not isinstance(items, (list, tuple)):
        return []
    # K677：逐条校验（坏日期跳过该条；过旧的过滤后继续看下一条），不再只看 items[0]
    for it in items:
        try:
            if not isinstance(it, dict):
                continue
            raw_created = it.get("created_at")
            if raw_created is None or raw_created == "":
                created = 0
            else:
                if isinstance(raw_created, bool):
                    continue
                created = int(raw_created)
                if created < 0 or created > _MAX_TS_MS:
                    continue
            if created and now - created > 3 * 24 * 3600 * 1000:
                continue
            name = str(it.get("name") or "").strip()
            if not name:
                continue
            place = str(it.get("place") or "").strip()
            text = f"桌上还放着上次从{place[:10]}带回来的{name}" if place else f"桌上还放着上次带回来的{name}"
            return [{
                "id": f"{_day(created or now)}:souvenir:{it.get('id', '')}",
                "kind": "souvenir_recent", "text": text, "priority": 8,
                "source": "souvenirs", "evidence": {"id": it.get("id"), "day": it.get("day", "")},
                "verifiable": True, "day": _day(now),
            }]
        except Exception:
            continue
    return []


def _calendar_candidate(now: int) -> list[dict]:
    try:
        from . import calendar as _cal
        info = _cal.of(now)
    except Exception:
        return []
    if not info:
        return []
    name = str(info.get("name") or "").strip()
    if not name:
        return []
    return [{
        "id": f"{_day(now)}:calendar:{info.get('key', name)}",
        "kind": "calendar", "text": f"今天是{name}", "priority": 3,
        "source": "calendar", "evidence": {"key": info.get("key", "")},
        "verifiable": True, "day": _day(now),
    }]


def _state_candidate(conn, now: int) -> list[dict]:
    """它自己今天的状态（兜底来源，不靠用户数据或前几张表）。

    world_state 每只桌宠都有；micro_life 的“今日偏好”是按日期确定轮换的既有字段。
    只说状态和偏好，不编去过哪、做过什么；evidence 里带 mood/energy 可核。
    """
    try:
        from . import world_state as _ws
        st = _ws.ensure_state(conn, now)
    except Exception:
        return []
    if not isinstance(st, dict):
        return []
    raw_label = str(st.get("mood_label") or "calm").strip().lower()
    label = raw_label if raw_label in _MOOD_TEXT else "calm"
    mood = _MOOD_TEXT.get(label, "挺平静")
    # K677：NaN / inf / 布尔都不算有效精力，回退默认 0.78；数值再夹到 [0, 1]
    try:
        raw_e = st.get("energy")
        if raw_e is None or raw_e == "" or isinstance(raw_e, bool):
            energy = 0.78
        else:
            ev = float(raw_e)
            energy = round(max(0.0, min(1.0, ev)), 2) if math.isfinite(ev) else 0.78
    except (TypeError, ValueError, OverflowError):
        energy = 0.78
    pref = ""
    try:
        from .micro_life import _preference_for
        pref = str(_preference_for(_day(now)) or "").strip()
    except Exception:
        pref = ""
    if pref.startswith("今天"):
        pref = pref[2:]
    text = f"今天{mood}" + (f"，{pref}" if pref else "")
    day = _day(now)
    return [{
        "id": f"{day}:own_state:{label}",
        "kind": "own_state",
        "text": text,
        "priority": 2,
        "source": "world_state",
        "evidence": {"mood": label, "energy": energy, "preference": pref},
        "verifiable": True,
        "day": day,
    }]


def candidates(conn=None, now_ms: int | None = None, session_id: str = "") -> list[dict]:
    """返回今天的全部候选（已按优先级排序）。任何一路失败都跳过，不炸主链。"""
    if conn is None:
        conn = db.get_conn()
    now = _now_ms(now_ms)
    items: list[dict] = []
    for fn in (
        lambda: _goal_candidates(conn, now),
        lambda: _souvenir_candidate(now),
        lambda: _trip_candidate(session_id, now),
        lambda: _ritual_candidates(conn, now),
        lambda: _calendar_candidate(now),
        lambda: _state_candidate(conn, now),
    ):
        try:
            items.extend(fn() or [])
        except Exception:
            continue
    # 去重（同 id 只留一条），按优先级降序、id 稳定排序
    seen = set()
    uniq = []
    for it in items:
        i = str(it.get("id") or "")
        if i and i in seen:
            continue
        if i:
            seen.add(i)
        uniq.append(it)
    uniq.sort(key=lambda x: (-int(x.get("priority") or 0), str(x.get("id") or "")))
    return uniq


def supply(conn=None, now_ms: int | None = None, session_id: str = "", limit: int = 2) -> dict:
    """每天 1~2 条候选；同 kind 尽量不重复。返回可给前端/主动层/测试的结构。"""
    now = _now_ms(now_ms)
    all_items = candidates(conn, now, session_id=session_id)
    # K677：布尔/None/坏字符串按默认 2；其余数值（含 0、负数）夹到 [1, 2]
    if limit is None or isinstance(limit, bool):
        k = 2
    else:
        try:
            k = max(1, min(2, int(limit)))
        except (TypeError, ValueError, OverflowError):
            k = 2
    picked: list[dict] = []
    kinds: set[str] = set()
    for it in all_items:
        if len(picked) >= k:
            break
        kind = str(it.get("kind") or "")
        if kind in kinds:
            continue
        kinds.add(kind)
        picked.append(it)
    if len(picked) < k:
        for it in all_items:
            if len(picked) >= k:
                break
            if it not in picked:
                picked.append(it)
    return {
        "ok": True, "day": _day(now), "now": now,
        "count": len(picked), "items": picked,
        "candidates_total": len(all_items),
        "note": "只从本地已有记录和今日状态里挑，不编没发生的事。",
    }


def prompt_block(conn=None, now_ms: int | None = None, session_id: str = "", limit: int = 2) -> str:
    """给主动开口/对话用的短块；没素材就返回空串，不占提示词。"""
    try:
        s = supply(conn, now_ms, session_id=session_id, limit=limit)
    except Exception:
        return ""
    items = s.get("items") or []
    if not items:
        return ""
    lines = "\n".join("- " + str(x.get("text") or "") for x in items)
    return (
        "\n【今天你自己的事（真的，不想提就不提）】\n" + lines +
        "\n这些是系统里实际记着的；没发生的别编，也别借这些去查对方在干嘛。"
    )