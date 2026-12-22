"""外部信息提及留存 + 实体卡（V2 最简版）。

对应文档 11.5：所有提过的外部信息至少留元数据；用 jieba 词性提取专名。
"""
from __future__ import annotations

import time
import uuid

from .. import db


def _now_ms() -> int:
    return int(time.time() * 1000)


def record_mentions(session_id: str, message_id: str, content: str) -> None:
    """用 jieba 词性标注提取专名（人名/地名/机构/专名），留元数据。"""
    try:
        import jieba.posseg as pseg
    except ImportError:
        return
    content = str(content or "")
    if not content.strip():
        return
    conn = db.get_conn()
    now = _now_ms()
    seen: set[str] = set()
    with db._lock:
        for w, flag in pseg.cut(content):
            if flag in ("nr", "nz", "nt", "ns") and len(w.strip()) > 1:
                name = w.strip()
                if name in seen:
                    continue
                seen.add(name)
                exists = conn.execute(
                    "SELECT 1 FROM external_mentions WHERE source_msg_id=? AND name=? LIMIT 1",
                    (message_id, name),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    "INSERT INTO external_mentions(id, name, type, mentioned_at, source_msg_id, detail_level, created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, name, flag, now, message_id, "meta", now),
                )
        conn.commit()
