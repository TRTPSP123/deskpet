"""个人词典 + 意图纠错。对应文档 11.7。

个人词典：未知词用户解释后写入，多次验证升权；意图纠错：第一次理解错记录，下次注入提示。
"""
from __future__ import annotations

import time
import uuid

from .. import db


def _now_ms() -> int:
    return int(time.time() * 1000)


def add_lexicon_term(term: str, meaning: str, source_ids: str = "") -> None:
    """新增/更新个人词典词条。"""
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        row = conn.execute(
            "SELECT id, occurrences, confidence, status, meaning, source_ids FROM user_lexicon "
            "WHERE term=? AND status IN ('candidate','active') "
            "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1",
            (term,),
        ).fetchone()
        if row:
            occ = int(row["occurrences"] or 0) + 1
            conf = round(min(1.0, float(row["confidence"] or 0.5) + 0.1), 3)
            new_status = "active" if (row["status"] == "active" or conf >= 0.8) else "candidate"
            new_meaning = (meaning or "").strip() or row["meaning"]
            new_sources = (source_ids or "").strip() or (row["source_ids"] or "")
            conn.execute(
                "UPDATE user_lexicon SET occurrences=?, confidence=?, status=?, meaning=?, "
                "source_ids=?, updated_at=? WHERE id=?",
                (occ, conf, new_status, new_meaning, new_sources, now, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO user_lexicon(id, term, meaning, source_ids, occurrences, confidence, status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, term, meaning, source_ids, 1, 0.5, "candidate", now, now),
            )
        conn.commit()


def add_intent_correction(user_phrase: str, misunderstood_as: str, corrected_to: str) -> None:
    """记录一次意图纠错。"""
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        row = conn.execute(
            "SELECT id, occurrences FROM intent_corrections WHERE user_phrase=? AND status='active'",
            (user_phrase,),
        ).fetchone()
        if row:
            occ = int(row["occurrences"]) + 1
            conn.execute(
                "UPDATE intent_corrections SET occurrences=?, corrected_to=?, updated_at=? WHERE id=?",
                (occ, corrected_to, now, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO intent_corrections(id, user_phrase, misunderstood_as, corrected_to, occurrences, confidence, status, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, user_phrase, misunderstood_as, corrected_to, 1, 0.5, "active", now),
            )
        conn.commit()
