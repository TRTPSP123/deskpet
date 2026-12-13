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
            "SELECT id, occurrences FROM user_lexicon WHERE term=? AND status='active'", (term,)
        ).fetchone()
        if row:
            occ = int(row["occurrences"]) + 1
            conn.execute(
                "UPDATE user_lexicon SET occurrences=?, confidence=MIN(1.0, confidence+0.1), updated_at=? WHERE id=?",
                (occ, now, row["id"]),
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
