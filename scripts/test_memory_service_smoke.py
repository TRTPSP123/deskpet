"""服务级冒烟：主应用起来后，设置开关、召回诊断接口在真实路由上可用。"""
from __future__ import annotations

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="dp-service-smoke-"))


class ServiceSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app import config as config_mod
        from app import db

        config_mod.config.data_dir = TMP
        config_mod.config.db_path = TMP / "deskpet.db"
        db._inited = False
        from fastapi.testclient import TestClient
        from app.main import app

        cls.client = TestClient(app, client=("127.0.0.1", 12345))
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.client.__exit__(None, None, None)
        except Exception:
            pass

    def test_settings_has_redact_switch(self) -> None:
        r = self.client.get("/api/settings")
        self.assertEqual(r.status_code, 200, r.text)
        text = r.text
        self.assertIn("memory.redact_pii", text)
        self.assertIn("记忆脱敏", text)

    def test_toggle_redact(self) -> None:
        r = self.client.post("/api/settings", json={"patch": {"memory.redact_pii": False}})
        self.assertEqual(r.status_code, 200, r.text)
        got = self.client.get("/api/settings").json()
        self.assertFalse(got.get("values", {}).get("memory.redact_pii", True))
        self.client.post("/api/settings", json={"patch": {"memory.redact_pii": True}})

    def test_why_endpoint(self) -> None:
        from app.memory import store

        store.create_session("s-smoke")
        m = store.save_message("s-smoke", "user", "我下周三要去上海出差。", client_msg_id="m-smoke")
        conn = __import__("app.db", fromlist=["db"]).get_conn()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "s-smoke", "user", 1, "我下周三要去上海出差。",
             m["message_id"], 0.9, "出行", 1),
        )
        conn.commit()
        r = self.client.get("/api/memory/why", params={"q": "上海出差", "session_id": "s-smoke"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertIn("debug", body)
        self.assertTrue(body["debug"].get("windows") or body["debug"].get("episodes"))

    def test_pipeline_redacts(self) -> None:
        from app.memory import pipeline, store

        store.create_session("s-pipe")
        raw = "我下周三要去上海出差，电话 13812345678。"
        m = store.save_message("s-pipe", "user", raw, client_msg_id="m-pipe")
        pipeline.process_user_message("s-pipe", m["message_id"], raw)
        conn = __import__("app.db", fromlist=["db"]).get_conn()
        rows = conn.execute(
            "SELECT what FROM episodes WHERE session_id='s-pipe' AND status='active'"
        ).fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertNotIn("13812345678", r["what"] or "")
            self.assertIn("REDACTED", r["what"] or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
