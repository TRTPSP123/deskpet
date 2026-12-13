"""seq 分配：服务端唯一发号方，单调递增。

对应文档 6.3/6.4：所有消息由本地服务分配 seq；客户端只记确认位点。
第 1 周按服务端到达顺序发号（单端为主）；client_ts 仅作记录，
多端按 client_ts 排序在后续周引入。
"""
from __future__ import annotations

from .. import db


def next_seq(session_id: str) -> int:
    """为指定会话分配下一个 seq（原子递增）。"""
    conn = db.get_conn()
    with db._lock:
        cur = conn.execute(
            "SELECT next_seq FROM message_seq WHERE session_id=?", (session_id,)
        )
        row = cur.fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO message_seq(session_id, next_seq) VALUES(?, 2)",
                (session_id,),
            )
            conn.commit()
            return 1
        seq = row["next_seq"]
        conn.execute(
            "UPDATE message_seq SET next_seq=? WHERE session_id=?",
            (seq + 1, session_id),
        )
        conn.commit()
        return seq


def latest_seq(session_id: str) -> int:
    """当前已分配的最大 seq（无消息则 0）。"""
    conn = db.get_conn()
    cur = conn.execute(
        "SELECT MAX(seq) AS m FROM messages WHERE session_id=?", (session_id,)
    )
    row = cur.fetchone()
    return row["m"] if row and row["m"] is not None else 0
