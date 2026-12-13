"""召回诊断接口的 API 回归：本机可查、手机拒绝、返回 why。"""
from __future__ import annotations

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class WhyApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from app import config as config_mod
        from app import db

        self.tmp = Path(tempfile.mkdtemp(prefix="dp-why-api-"))
        config_mod.config.data_dir = self.tmp
        config_mod.config.db_path = self.tmp / "deskpet.db"
        db._inited = False
        self.db = db

    def test_local_ok_remote_403(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import memory as memory_api
        from app.memory import store

        store.create_session("s-api-why")
        m = store.save_message("s-api-why", "user", "我下周三要去上海出差。", client_msg_id="m-api-1")
        conn = self.db.get_conn()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "s-api-why", "user", 1, "我下周三要去上海出差。",
             m["message_id"], 0.9, "出行", 1),
        )
        conn.commit()

        app = FastAPI()
        app.include_router(memory_api.router)
        local = TestClient(app, client=("127.0.0.1", 12345))
        r = local.get("/api/memory/why", params={"q": "上海出差", "session_id": "s-api-why"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["query"], "上海出差")
        self.assertIn("debug", body)
        self.assertTrue(body["debug"].get("windows") or body["debug"].get("episodes"))

        remote = TestClient(app, client=("192.168.1.50", 12345))
        r2 = remote.get("/api/memory/why", params={"q": "上海出差", "session_id": "s-api-why"})
        self.assertEqual(r2.status_code, 403, r2.text)

        r3 = local.get("/api/memory/why", params={"q": "上", "session_id": "s-api-why"})
        self.assertIn("error", r3.json())


if __name__ == "__main__":
    unittest.main(verbosity=2)
