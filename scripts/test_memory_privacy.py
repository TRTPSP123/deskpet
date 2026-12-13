"""PII 脱敏的回归测试：正则 + 消息 FTS 落库。

跑法：
  E:\\2026-11-16-19-34-31\\.venv-build\\Scripts\\python.exe -X utf8 scripts\\test_memory_privacy.py
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class RedactTests(unittest.TestCase):
    def test_phone_email(self) -> None:
        from app.memory import privacy

        got = privacy.redact("电话 13812345678，邮箱 test@example.com", enabled=True)
        self.assertIn("[REDACTED:phone]", got)
        self.assertIn("[REDACTED:email]", got)
        self.assertNotIn("13812345678", got)
        self.assertNotIn("test@example.com", got)

    def test_keys_and_password(self) -> None:
        from app.memory import privacy

        raw = "key: sk-abcdefghijklmnopqrstuvwxyz123456 密码是abc12345"
        got = privacy.redact(raw, enabled=True)
        self.assertIn("[REDACTED:api_key]", got)
        self.assertIn("[REDACTED:secret]", got)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", got)
        self.assertNotIn("abc12345", got)

    def test_private_key_block(self) -> None:
        from app.memory import privacy

        raw = "-----BEGIN PRIVATE KEY-----\nMIIE...\n-----END PRIVATE KEY-----"
        got = privacy.redact(raw, enabled=True)
        self.assertEqual(got, "[REDACTED:private_key]")

    def test_valid_id_but_not_order_number(self) -> None:
        from app.memory import privacy

        self.assertIn("[REDACTED:id_card]", privacy.redact("身份证 11010519491231002X", enabled=True))
        order = "订单号 202612131234567890"
        self.assertEqual(privacy.redact(order, enabled=True), order)

    def test_normal_text_untouched(self) -> None:
        from app.memory import privacy

        raw = "唐小禾喜欢桂花乌龙，不喜欢香菜。"
        self.assertEqual(privacy.redact(raw, enabled=True), raw)

    def test_off_switch(self) -> None:
        from app.memory import privacy

        raw = "电话 13812345678"
        self.assertEqual(privacy.redact(raw, enabled=False), raw)


class StoreFtsTests(unittest.TestCase):
    def test_fts_redacted_messages_raw(self) -> None:
        from app import config as config_mod
        from app import db
        from app.memory import store

        tmp = Path(tempfile.mkdtemp(prefix="dp-privacy-"))
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = tmp / "deskpet.db"
        db._inited = False
        try:
            store.create_session("s-privacy")
            raw = "我的电话 13812345678，key: sk-abcdefghijklmnopqrstuvwxyz123456，喜欢桂花乌龙。"
            store.save_message("s-privacy", "user", raw, client_msg_id="m-privacy")
            conn = db.get_conn()
            msg = conn.execute("SELECT content FROM messages WHERE client_msg_id='m-privacy'").fetchone()
            fts = conn.execute(
                "SELECT search_text FROM messages_fts WHERE message_id="
                "(SELECT id FROM messages WHERE client_msg_id='m-privacy')"
            ).fetchone()
            self.assertEqual(msg["content"], raw)  # 原文保留
            self.assertIn("REDACTED", fts["search_text"])
            self.assertNotIn("13812345678", fts["search_text"])
            self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", fts["search_text"])
        finally:
            try:
                db.close_conn()
            except Exception:
                pass


class DirectEntryTests(unittest.TestCase):
    def setUp(self) -> None:
        from app import config as config_mod
        from app import db

        self.tmp = Path(tempfile.mkdtemp(prefix="dp-direct-"))
        config_mod.config.data_dir = self.tmp
        config_mod.config.db_path = self.tmp / "deskpet.db"
        db._inited = False
        self.db = db

    def tearDown(self) -> None:
        try:
            self.db.close_conn()
        except Exception:
            pass

    def test_episode_direct_call_redacts(self) -> None:
        from app.memory import episode, store

        store.create_session("s-direct")
        raw = "记住我的电话 13812345678，我叫阿美。"
        self.assertTrue(episode.extract_episode("s-direct", "m1", raw, 0.9, pinned=True))
        row = self.db.get_conn().execute(
            "SELECT what FROM episodes WHERE session_id='s-direct' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        self.assertIn("REDACTED", row["what"])
        self.assertNotIn("13812345678", row["what"])

    def test_user_profile_direct_call_redacts(self) -> None:
        from app.memory import store, user_profile

        store.create_session("s-direct-profile")
        raw = "我叫阿美，电话 13812345678。"
        user_profile.extract("s-direct-profile", raw, source_seq=1, allow_model=False)
        rows = self.db.get_conn().execute(
            "SELECT value FROM user_profile WHERE status='active'"
        ).fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertNotIn("13812345678", r["value"] or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
