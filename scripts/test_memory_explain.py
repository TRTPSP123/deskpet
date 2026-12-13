"""召回解释回归测试：诊断字段存在、正常提示词不被 debug 污染。"""
from __future__ import annotations

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ExplainTests(unittest.TestCase):
    def setUp(self) -> None:
        from app import config as config_mod
        from app import db

        self.tmp = Path(tempfile.mkdtemp(prefix="dp-why-"))
        config_mod.config.data_dir = self.tmp
        config_mod.config.db_path = self.tmp / "deskpet.db"
        db._inited = False
        self.db = db

    def test_debug_has_reasons(self) -> None:
        from app.memory import retrieve, store

        store.create_session("s-why")
        m = store.save_message(
            "s-why", "user", "我下周三要去上海出差，记得带相机。",
            client_msg_id="m-why-1",
        )
        store.save_message("s-why", "assistant", "好，我记住了。", client_msg_id="m-why-2")
        conn = self.db.get_conn()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "s-why", "user", 1, "我下周三要去上海出差，记得带相机。",
             m["message_id"], 0.9, "出行", 1),
        )
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "s-why", 1, 2, "用户下周三去上海出差。", m["message_id"], 1),
        )
        conn.execute(
            "INSERT INTO profile_cards(id, type, key, value, confidence, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "domain", "工作", "3", 0.8, 1, 1),
        )
        conn.commit()

        normal = retrieve.retrieve_context("s-why", "上海出差")
        self.assertNotIn("debug", normal)
        dbg = retrieve.retrieve_context("s-why", "上海出差", explain=True)
        self.assertIn("debug", dbg)
        d = dbg["debug"]
        self.assertTrue(d.get("windows"))
        self.assertTrue(any("上海" in x.get("content", "") or "上海" in x.get("what", "")
                            for x in (d.get("windows") or []) + (d.get("episodes") or [])))
        self.assertTrue(any(x.get("why") for x in (d.get("windows") or [])))
        self.assertTrue(any(x.get("why") for x in (d.get("episodes") or [])))
        self.assertIn("episode_trace", d)

        block = __import__("app.core.context", fromlist=["context"])._build_memory_block(dbg)
        self.assertIn("上海", block)
        self.assertNotIn("episode_trace", block)
        self.assertNotIn("keyword_hits", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)
