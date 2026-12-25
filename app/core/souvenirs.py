"""K640：出门带回小纪念品（DoroPet v0.3.0 思路，不搞数值喂养）。

旅行结束（activity.current 发现已过 duration）时按 trip id 幂等结算：
- 生成一个具体的小东西（叶子/石子/贝壳/书签…），不重复；
- 写 souvenirs 表，供「带回来的小东西」页面与 Markdown 导出查看；
- 自动发一条朋友圈（source_type='souvenir'），并进入当天日记素材；
- 给情绪状态一个很小的暖意回写（emotion_loop.record_experience）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone

from .. import db
from ..core.safe import log_exc as _log_exc

_TABLE_READY: set[str] = set()
_TZ = timezone(timedelta(hours=8))


def _day_from_ts(ts: int | None) -> str:
    # K646：0/缺失时间戳不是 1970-01-01，返回空串让调用方继续回退到 now
    try:
        if ts is None or isinstance(ts, bool):
            return ""
        val = int(ts)
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val / 1000, _TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""

_TEMPLATES = {
    "water": [
        ("一枚小贝壳", "在岸边捡的，边上磨得挺圆。"),
        ("一块磨圆的玻璃石", "被水冲得发白，对着光看有点透。"),
        ("一小截漂木", "不知道从哪儿漂来的，拿在手里很轻。"),
    ],
    "mountain": [
        ("一小块溪石", "在路边溪沟里挑的，凉凉的。"),
        ("一片压平的叶子", "夹在书里带回来的，叶脉还很清楚。"),
        ("一根灰羽毛", "在树下捡的，不知道是什么鸟掉的。"),
    ],
    "old": [
        ("一枚旧书签", "小摊上买的，上面印着当地的老房子。"),
        ("一张手绘明信片", "盖了个歪歪的章，没舍得寄出去。"),
        ("一小袋麦芽糖", "路上含了一颗，剩下的带回来了。"),
    ],
    "park": [
        ("一枚松果", "树底下捡的，鳞片还张着。"),
        ("一片好看的落叶", "颜色黄得不均匀，夹在本子里了。"),
        ("一张门票存根", "撕口有点毛，字还看得清。"),
    ],
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _conn():
    conn = db.get_conn()
    key = str(getattr(conn, "database", "") or id(conn))
    if key in _TABLE_READY:
        return conn
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS souvenirs(
            id TEXT PRIMARY KEY,
            trip_id TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            place TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            day TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_souvenirs_day ON souvenirs(day, created_at);
        """
    )
    conn.commit()
    _TABLE_READY.add(key)
    return conn


def _clean_text(raw, limit: int, fallback: str = "") -> str:
    """折叠换行/多余空白并限长；空值回退到 fallback。"""
    if limit <= 0:
        return fallback
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s:
        return fallback
    if len(s) > limit:
        s = s[:max(0, limit - 1)].rstrip() + "…"
    return s


def _pick_template(place: str, detail: str, trip_id: str) -> tuple[str, str]:
    text = f"{place} {detail}"
    if any(k in text for k in ("湖", "海", "江", "河", "岸", "岛", "瀑", "泉", "溪")):
        group = "water"
    elif any(k in text for k in ("山", "岭", "林", "园", "谷", "原", "漠")):
        group = "mountain"
    elif any(k in text for k in ("街", "巷", "古城", "镇", "寺", "庙", "宫", "塔", "桥")):
        group = "old"
    else:
        group = "park"
    opts = _TEMPLATES[group]
    idx = int(hashlib.md5(str(trip_id or place).encode("utf-8")).hexdigest()[:8], 16) % len(opts)
    return opts[idx]


def _row_public(r) -> dict:
    return {"id": r["id"], "trip_id": r["trip_id"], "name": r["name"],
            "place": r["place"], "note": r["note"], "day": r["day"],
            "created_at": int(r["created_at"] or 0)}


def settle_trip(trip: dict, *, now: int | None = None) -> dict:
    """旅行回来结算纪念品；同一 trip_id 幂等。"""
    # K643：整段串行化（db._lock 是 RLock），并发轮询不会重复发朋友圈/写经历；
    # 若上次只写进纪念品就中断了，下一次调用会补齐缺的朋友圈与情绪经历。
    with db._lock:
        return _settle_trip_locked(trip, now=now)


def _settle_trip_locked(trip: dict, *, now: int | None = None) -> dict:
    trip = trip if isinstance(trip, dict) else {}
    trip_id = str(trip.get("id") or "").strip()
    if not trip_id:
        return {"ok": False, "error": "missing_trip_id"}
    conn = _conn()
    row = conn.execute("SELECT * FROM souvenirs WHERE trip_id=?", (trip_id,)).fetchone()
    duplicate = row is not None
    if row:
        sid = row["id"]
        name, place, note, day = row["name"], row["place"], row["note"], row["day"]
        ts = int(row["created_at"] or 0)
    else:
        place = _clean_text(trip.get("title"), 80, "外面")
        detail = str(trip.get("detail") or "")[:500]
        name, note = _pick_template(place, detail, trip_id)
        ts = int(now if now is not None else _now_ms())
        # K645：trip 没带 day 时按东八区日期兜底，避免纪念品永远进不了当天日记
        day = str(trip.get("day") or "").strip() or _day_from_ts(ts)
        sid = uuid.uuid4().hex[:16]
        try:
            conn.execute(
                "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (sid, trip_id, name, place, note, day, ts),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            row = conn.execute("SELECT * FROM souvenirs WHERE trip_id=?", (trip_id,)).fetchone()
            if not row:
                return {"ok": False, "error": "settle_conflict"}
            sid = row["id"]
            name, place, note, day = row["name"], row["place"], row["note"], row["day"]
            ts = int(row["created_at"] or 0)
            duplicate = True

    # K645：老纪念品行 day 为空时自愈回填，保证日记素材查得到
    if not (day or "").strip():
        fill = (str(trip.get("day") or "").strip()
                or _day_from_ts(ts) or _day_from_ts(now if now is not None else _now_ms()))
        if fill:
            day = fill
            try:
                conn.execute(
                    "UPDATE souvenirs SET day=? WHERE id=? AND COALESCE(day,'')=''", (day, sid)
                )
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                _log_exc("souvenirs.backfill_day", exc)

    moment_id = 0
    content = f"今天去了{place}，带回来一个小东西：{name}。{note}现在摆在桌角。"
    ref = json.dumps({"type": "souvenir", "ref": {"souvenir_id": sid, "trip_id": trip_id}},
                     ensure_ascii=False, sort_keys=True)
    try:
        exists = conn.execute(
            "SELECT id FROM moments WHERE source_type='souvenir' AND source_ref=? LIMIT 1", (ref,)
        ).fetchone()
        if not exists:
            cur = conn.execute(
                "INSERT INTO moments(content, sticker, mood, source_type, source_ref, time_slot, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (content, None, "happy", "souvenir", ref, "", ts),
            )
            conn.commit()
            moment_id = int(cur.lastrowid or 0)
        else:
            moment_id = int(exists["id"] or 0)
    except Exception as exc:  # 朋友圈失败不影响纪念品落库
        _log_exc("souvenirs.moment", exc)

    try:
        from ..persona import emotion_loop as _loop
        _loop.record_experience("souvenir", sid, f"从{place}回来，带回了一个{name}",
                                emotion="warm", intensity=0.42, now=ts)
    except Exception as exc:
        _log_exc("souvenirs.emotion_loop", exc)

    return {"ok": True, "duplicate": duplicate, "id": sid, "trip_id": trip_id,
            "name": name, "place": place, "note": note, "day": day,
            "created_at": ts, "moment_id": moment_id, "moment_content": content}


def list_items(limit: int = 50) -> dict:
    if limit is None or isinstance(limit, bool):
        limit = 50
    else:
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            limit = 50
    limit = max(1, min(limit, 200))
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM souvenirs ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return {"ok": True, "items": [_row_public(r) for r in rows], "count": len(rows)}


def material_for_diary(day: str) -> list[str]:
    """给日记素材：当天带回的小东西，一句话。"""
    day = str(day or "").strip()
    if not day:
        return []
    try:
        conn = _conn()
        rows = conn.execute(
            "SELECT name, place, note FROM souvenirs WHERE day=? ORDER BY created_at ASC",
            (day,),
        ).fetchall()
        out = []
        for r in rows:
            note = str(r["note"] or "").strip().rstrip("。；;，, ")
            note = note or "就摆在桌角"
            place = str(r["place"] or "").strip() or "外面"
            name = str(r["name"] or "").strip() or "小东西"
            out.append(f"从{place}回来，带了一个{name}——{note}。")
        return out
    except Exception:
        return []