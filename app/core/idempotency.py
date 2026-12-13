"""client_msg_id 幂等去重。

对应文档 6.3：客户端生成 client_msg_id，服务端去重写入；
补发不重复（唯一索引 idx_messages_client 兜底）。
"""
from __future__ import annotations

import sqlite3


def find_existing(conn: sqlite3.Connection, client_msg_id: str) -> dict | None:
    """按 client_msg_id 查是否已落库；命中返回已分配结果。"""
    if not client_msg_id:
        return None
    cur = conn.execute(
        "SELECT id, seq, time FROM messages WHERE client_msg_id=?", (client_msg_id,)
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {"message_id": row["id"], "seq": row["seq"], "time": row["time"]}
