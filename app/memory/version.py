"""冲突消解 + 纠错版本化。对应文档 7.6/7.9。

- 冲突消解：新事实替代旧事实，旧条目不删，写 valid_until + superseded_by，移出当前有效池。
- 纠错版本化：用户纠正 → 写 memory_versions，旧记忆 deprecated，支持回滚。
"""
from __future__ import annotations

import time
import uuid

from .. import db


def _now_ms() -> int:
    return int(time.time() * 1000)


def supersede(memory_type: str, memory_id: str, new_memory_id: str) -> None:
    """旧记忆被新记忆替代：写 valid_until + superseded_by，旧条目不删。"""
    conn = db.get_conn()
    now = _now_ms()
    table = _table_for(memory_type)
    if table is None:
        return
    with db._lock:
        conn.execute(
            f"UPDATE {table} SET valid_until=?, superseded_by=?, status='superseded' WHERE id=?",
            (now, new_memory_id, memory_id),
        )
        conn.commit()


def correct_memory(memory_type: str, memory_id: str, old_value: str, new_value: str, reason: str = "") -> None:
    """用户纠错：写 memory_versions，旧记忆 deprecated。"""
    conn = db.get_conn()
    now = _now_ms()
    table = _table_for(memory_type)
    with db._lock:
        if table is not None:
            conn.execute(
                f"UPDATE {table} SET status='deprecated' WHERE id=?",
                (memory_id,),
            )
        conn.execute(
            "INSERT INTO memory_versions(id, memory_type, memory_id, old_value, new_value, reason, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, memory_type, memory_id, old_value, new_value, reason, "applied", now),
        )
        conn.commit()


def rollback(memory_type: str, memory_id: str) -> None:
    """回滚：把记忆恢复为上一版本（status='rolled_back' 记为回滚记录）。"""
    conn = db.get_conn()
    now = _now_ms()
    table = _table_for(memory_type)
    with db._lock:
        if table is not None:
            conn.execute(f"UPDATE {table} SET status='active' WHERE id=?", (memory_id,))
        conn.execute(
            "INSERT INTO memory_versions(id, memory_type, memory_id, old_value, new_value, reason, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, memory_type, memory_id, "", "", "rollback", "rolled_back", now),
        )
        conn.commit()


def _table_for(memory_type: str) -> str | None:
    # 只留真表：原来写的 profile_cards / emotion_memory / preference_cards
    # 在库里根本没有，等于整条纠错链永远是空转（2026-11-22 核对 schema 后修正）
    mapping = {
        "episode": "episodes",
        "profile": "user_profile",
    }
    return mapping.get(memory_type)


def log_change(memory_type: str, memory_id: str, old_value: str, new_value: str,
               reason: str = "") -> str:
    """只记一笔（不动记忆本身），返回版本 id。给"手动修正"留审计线索。"""
    conn = db.get_conn()
    vid = uuid.uuid4().hex
    with db._lock:
        conn.execute(
            "INSERT INTO memory_versions(id, memory_type, memory_id, old_value, new_value, reason, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (vid, memory_type, str(memory_id), old_value, new_value, reason, "applied", _now_ms()),
        )
        conn.commit()
    return vid


def rollback_version(vid: str) -> dict:
    """撤销某一次修正：把它改过的记忆恢复 active，并把这条版本标成 rolled_back。"""
    conn = db.get_conn()
    with db._lock:
        row = conn.execute(
            "SELECT memory_type, memory_id, status FROM memory_versions WHERE id=?", (vid,)
        ).fetchone()
        if row is None:
            return {"ok": False, "reason": "not_found"}
        mtype, mid, st = row["memory_type"], row["memory_id"], row["status"]
        if st == "rolled_back":
            return {"ok": True, "already": True, "memory_type": mtype, "memory_id": mid}
        table = _table_for(mtype)
        if table is None:
            return {"ok": False, "reason": "unknown_type"}
        if table == "episodes":
            cur = conn.execute(
                "UPDATE episodes SET status='active', valid_until=NULL, superseded_by=NULL WHERE id=?",
                (mid,),
            )
        else:
            cur = conn.execute(
                f"UPDATE {table} SET status='active', updated_at=? WHERE id=?", (_now_ms(), mid)
            )
        if cur.rowcount == 0:
            return {"ok": False, "reason": "memory_not_found"}
        conn.execute("UPDATE memory_versions SET status='rolled_back' WHERE id=?", (vid,))
        conn.commit()
    return {"ok": True, "memory_type": mtype, "memory_id": mid, "vid": vid}
