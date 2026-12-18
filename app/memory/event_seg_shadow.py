# -*- coding: utf-8 -*-
"""D4 事件分段影子并行（线上旁路）。

设计原则（按 v0.2 口径，不碰主动、不改回复）：
- 只读：读同会话最近消息，切成"一件事"，做一次事件检索；
- 只写：结果写进 `event_seg_shadow` 表，供以后对照；
- 不影响回复：跑在后台线程里，任何异常都吞掉，绝不让聊天失败；
- 可关：设置项 `ui.event_seg_shadow`（默认开），关掉完全不跑。
"""
from __future__ import annotations

import sqlite3
import threading
import time

from .. import config
from ..core.safe import log_exc as _log_exc

_LOCK = threading.Lock()
_LAST_RUN: dict[str, float] = {}
MIN_INTERVAL_S = 5.0
MAX_MESSAGES = 200
TOP = 3
MAX_CHARS = 220


def _truthy(v, default: bool = True) -> bool:
    """设置里存的是字符串 "1"/"0"（或测试直接 set 的 "True"/"False"），bool("0") 是 True，必须显式折算。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def enabled() -> bool:
    try:
        from ..settings_store import get as get_setting
        return _truthy(get_setting("ui.event_seg_shadow", True), True)
    except Exception:  # noqa: BLE001
        return False


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(str(config.config.db_path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def record_once(session_id: str, query: str) -> dict | None:
    """跑一次影子对照并落盘；返回落盘摘要（失败返回 None）。"""
    from . import event_seg as es

    q = (query or "").strip()
    if not q or not session_id:
        return None

    with _LOCK:
        now = time.time()
        if now - _LAST_RUN.get(session_id, 0.0) < MIN_INTERVAL_S:
            return None
        _LAST_RUN[session_id] = now

    con = _conn()
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS event_seg_shadow ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, "
            "turn_seq INTEGER NOT NULL, query TEXT NOT NULL, "
            "events_seen INTEGER NOT NULL DEFAULT 0, picked_ids TEXT, "
            "chars INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0, "
            "latency_ms INTEGER NOT NULL DEFAULT 0, baseline_ids TEXT, "
            "overlap INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)")
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_event_shadow_turn "
            "ON event_seg_shadow(session_id, turn_seq)")

        rows = [dict(r) for r in con.execute(
            "SELECT id, seq, role, content, time FROM messages "
            "WHERE session_id=? AND status='normal' ORDER BY seq DESC LIMIT ?",
            (session_id, MAX_MESSAGES)).fetchall()]
        if len(rows) < 4:
            return None
        rows.sort(key=lambda m: int(m["seq"] or 0))
        turn_seq = int(rows[-1]["seq"])
        # 当前这句本身不进候选：影子回答的是"过去记住了什么"
        past = [m for m in rows if int(m["seq"] or 0) < turn_seq]

        t0 = time.perf_counter()
        events = es.segment_events(past, max_messages=MAX_MESSAGES, gap_minutes=30)
        got = es.retrieve_events(events, q, top=TOP, max_chars=MAX_CHARS)
        ctx = "；".join((g.get("summary") or "") for g in got)[:MAX_CHARS]
        latency = int((time.perf_counter() - t0) * 1000)

        picked = [g["id"] for g in got]
        ranges = [(int(g["seq_start"]), int(g["seq_end"])) for g in got]

        # 与现有 episodes 的原始消息区间求重叠，用来事后比"两条链路是不是找到同一件事"
        base_ids: list[str] = []
        try:
            from . import retrieve as rt
            eps = rt.recall_episodes(session_id, q, top=5, depth="shallow")
            base_ids = [str(e.get("id") or "") for e in eps if e.get("id")]
            bseqs: list[int] = []
            for e in eps:
                for mid in (e.get("source_ids") or "").split(","):
                    mid = mid.strip()
                    if not mid:
                        continue
                    r = con.execute("SELECT seq FROM messages WHERE id=?", (mid,)).fetchone()
                    if r:
                        bseqs.append(int(r["seq"]))
            overlap = sum(1 for s in bseqs if any(lo <= s <= hi for lo, hi in ranges))
        except Exception:  # noqa: BLE001
            overlap = 0

        from ..core import tokenizer
        tokens = len([w for w in tokenizer.tokenize(ctx).split() if w.strip()])
        con.execute(
            "INSERT OR IGNORE INTO event_seg_shadow (session_id, turn_seq, query, "
            "events_seen, picked_ids, chars, tokens, latency_ms, baseline_ids, "
            "overlap, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, turn_seq, q[:200], len(events), ",".join(picked),
             len(ctx), tokens, latency, ",".join(base_ids[:5]), overlap,
             int(time.time() * 1000)))
        con.commit()
        return {"turn_seq": turn_seq, "events": len(events), "picked": picked,
                "chars": len(ctx), "tokens": tokens, "latency_ms": latency,
                "overlap": overlap}
    finally:
        con.close()


def record_async(session_id: str, query: str) -> None:
    """后台跑，回复不等它。"""
    if not enabled():
        return

    def _run() -> None:
        try:
            record_once(session_id, query)
        except Exception as exc:  # noqa: BLE001
            _log_exc("event_seg_shadow", exc)

    threading.Thread(target=_run, name="event-seg-shadow", daemon=True).start()


def stats(limit_sessions: int = 20) -> dict:
    """给验收/自检用：影子记录的聚合情况。"""
    con = _conn()
    try:
        total = con.execute("SELECT COUNT(*) FROM event_seg_shadow").fetchone()[0]
        by_ov = con.execute(
            "SELECT SUM(CASE WHEN overlap>0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN overlap=0 THEN 1 ELSE 0 END) FROM event_seg_shadow").fetchone()
        avg = con.execute(
            "SELECT AVG(tokens), AVG(latency_ms), AVG(events_seen) FROM event_seg_shadow").fetchone()
        rows = [dict(r) for r in con.execute(
            "SELECT session_id, turn_seq, picked_ids, tokens, latency_ms, overlap "
            "FROM event_seg_shadow ORDER BY id DESC LIMIT ?", (limit_sessions,)).fetchall()]
        return {"rows": total, "overlap_gt0": by_ov[0] or 0, "overlap_0": by_ov[1] or 0,
                "avg_tokens": round(avg[0] or 0.0, 1),
                "avg_latency_ms": round(avg[1] or 0.0, 1),
                "avg_events": round(avg[2] or 0.0, 1), "recent": rows}
    finally:
        con.close()
