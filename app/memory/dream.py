"""遗忘 + 线索召回。对应文档 7.7/20.11。

- 线索召回：用户给具体线索时，查 hot + cold（冷区也能捞回），命中则重新激活；
- 做梦：V2 彻底不实现（连召回一起标 V3+），dreams 表仅留 DDL、无写入无召回。
"""
from __future__ import annotations

import time

from .. import db


def _now_ms() -> int:
    return int(time.time() * 1000)


def _like(s: str) -> str:
    raw = str(s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{raw}%"


def recall_by_clue(session_id: str, clue: str) -> dict:
    """线索召回：给关键词/实体线索，查原文与情节（hot+cold），命中即重新激活。"""
    clue_s = str(clue or "").strip()
    if not clue_s:
        return {"messages": [], "episodes": [], "hit": False}
    conn = db.get_conn()
    now = _now_ms()
    pat = _like(clue_s)
    msgs = conn.execute(
        "SELECT seq, role, content FROM messages "
        "WHERE session_id=? AND status='normal' AND content LIKE ? ESCAPE '\\' ORDER BY seq DESC LIMIT 5",
        (session_id, pat),
    ).fetchall()
    # 线索召回查 hot+cold，冷区记忆也能被线索捞回
    # rowid 才是可靠主键：episodes.id 建表时没设成 INTEGER PRIMARY KEY，插入后是 NULL
    eps = conn.execute(
        "SELECT rowid AS rid, what, salience, zone FROM episodes "
        "WHERE session_id=? AND status='active' AND zone IN ('hot','cold') AND what LIKE ? ESCAPE '\\' "
        "ORDER BY salience DESC LIMIT 3",
        (session_id, pat),
    ).fetchall()
    # 命中后重新激活：提取强度回 1.0、zone 回 hot、记录访问时间
    if eps:
        with db._lock:
            for r in eps:
                conn.execute(
                    "UPDATE episodes SET extraction_strength=1.0, zone='hot', last_accessed_at=? "
                    "WHERE rowid=?",
                    (now, r["rid"]),
                )
            conn.commit()
    return {
        "messages": [dict(r) for r in msgs],
        "episodes": [{"id": r["rid"], "what": r["what"], "salience": r["salience"],
                      "zone": r["zone"]} for r in eps],
        "hit": bool(msgs or eps),
    }
