"""安全回访。对应文档 9.5。

高风险后进入关怀窗口期：间隔递增（2h→12h→24h）温和回访，最多 3 次；
用户说「没事/别问了/不想聊」立即停止，不再主动提（红线仍触发安全提示）。
"""
from __future__ import annotations

import logging
import time
import uuid

from .. import db

log = logging.getLogger(__name__)

FOLLOWUP_INTERVALS = [2 * 3600 * 1000, 12 * 3600 * 1000, 24 * 3600 * 1000]  # 2h → 12h → 24h
MAX_FOLLOWUP = 3
STOP_WORDS = ["没事", "别问", "不想聊", "我没事", "不用", "别担心", "别管", "好了好了", "没啥事"]


def _now_ms() -> int:
    return int(time.time() * 1000)


def record_event(session_id: str, level: str) -> None:
    """危机触发时记录安全事件（仅 high 需要回访）。"""
    if level != "high":
        return
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        # 同一会话只保留一个进行中的关怀窗口：新高风险到来时重置窗口，避免重复回访
        conn.execute(
            "UPDATE safety_events SET closed=1 WHERE session_id=? AND closed=0", (session_id,)
        )
        conn.execute(
            "INSERT INTO safety_events(id, session_id, level, created_at, followup_count, closed) "
            "VALUES(?,?,?,?,0,0)",
            (uuid.uuid4().hex, session_id, level, now),
        )
        conn.commit()


def check_followups() -> list[str]:
    """定时检查：对未关闭、未达上限、已过间隔的安全事件触发回访。返回触发回访的 session 列表。"""
    from ..memory import store

    conn = db.get_conn()
    now = _now_ms()
    rows = conn.execute(
        "SELECT id, session_id, created_at, followup_count, last_followup_at FROM safety_events "
        "WHERE closed=0 AND followup_count < ?",
        (MAX_FOLLOWUP,),
    ).fetchall()
    fired = []
    for r in rows:
        sid = r["session_id"]
        # 会话已不存在（旧会话被清理 / 重置）：归档这条孤儿事件，不再回访，
        # 否则到点向不存在的会话写消息会撞 messages 外键，且事件永远关不掉、每分钟重试。
        exists = conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone()
        if not exists:
            with db._lock:
                conn.execute("UPDATE safety_events SET closed=1 WHERE id=?", (r["id"],))
                conn.commit()
            continue
        interval = FOLLOWUP_INTERVALS[min(r["followup_count"], len(FOLLOWUP_INTERVALS) - 1)]
        last = r["last_followup_at"] or r["created_at"]
        if (now - last) >= interval:
            try:
                store.save_message(sid, "proactive", "就是想来看看你，最近还好吗？")
            except Exception as e:  # 留痕，不推进次数，也别让一条坏会话打断其它回访
                log.warning("safety followup save failed sid=%s: %s", sid, e)
                continue
            with db._lock:
                conn.execute(
                    "UPDATE safety_events SET followup_count=followup_count+1, last_followup_at=? WHERE id=?",
                    (now, r["id"]),
                )
                conn.commit()
            fired.append(sid)
    return fired


def check_stop(session_id: str, content: str) -> bool:
    """用户说停止词 → 关闭该会话的回访（红线仍触发安全提示）。"""
    if not any(w in content for w in STOP_WORDS):
        return False
    conn = db.get_conn()
    with db._lock:
        cur = conn.execute(
            "UPDATE safety_events SET closed=1 WHERE session_id=? AND closed=0", (session_id,)
        )
        conn.commit()
    return cur.rowcount > 0
