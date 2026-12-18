# -*- coding: utf-8 -*-
"""D4 影子并行 端到端：走真实 `generate_reply` 链路，只把模型返回打成固定值。

验的是"真的接上了"：
1. 调 `generate_reply` → 回复正常返回，没被影子拖慢/搞挂；
2. 回复返回后，`event_seg_shadow` 里出现这一轮的新行；
3. 这行记录的 turn_seq 等于这一轮用户消息的 seq；
4. 回复正文里不含事件摘要（影子没漏进正文）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@contextmanager
def temp_db(prefix: str = "dp-d4e2e-"):
    from app import config as config_mod
    from app import db
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = tmp / "deskpet.db"
        db._inited = False
        yield tmp
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False


TURNS = [
    "我想换个工作，纠结要不要去杭州",
    "主要是工资差挺多，能多三成",
    "你帮我算一下，到手能剩多少",
    "对了，我妈最近身体不太好",
    "就是老毛病，血压高",
    "我打算下个月回去一趟",
]


def main() -> int:
    out: dict = {"checks": {}, "verdict": "fail"}
    with temp_db():
        from app import db
        from app.memory import store
        from app.settings_store import set as set_setting

        con = db.get_conn()
        sid = "sess-d4-e2e"
        now = int(time.time() * 1000)
        con.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES (?,?,?)",
                    (sid, now, now))
        con.commit()
        for i, t in enumerate(TURNS):
            store.save_message(sid, "user", t)
            con = db.get_conn()
            con.execute("UPDATE messages SET time=? WHERE seq=(SELECT MAX(seq) FROM messages)",
                        (now + i * 120 * 1000,))
            con.commit()

        set_setting("ui.event_seg_shadow", True)

        # 关联网检索（纯本地，避免外网噪声和慢）
        from app.core import context as context_mod
        saved_web = getattr(context_mod, "_webinfo_block", None)
        context_mod._webinfo_block = lambda *a, **k: ("", "")

        # 打桩模型：任何 chat 调用都返回固定短句
        import app.llm.client as client_mod
        orig_chat = client_mod.chat

        def fake_chat(messages, max_tokens=512):  # noqa: ANN001
            return "嗯，我在，你说。"

        client_mod.chat = fake_chat
        try:
            from app.llm import reply as reply_mod
            before = db.get_conn().execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='event_seg_shadow'").fetchone()[0]
            t0 = time.perf_counter()
            result = reply_mod.generate_reply(sid, "我妈身体那件事后来怎么说的？")
            wall = int((time.perf_counter() - t0) * 1000)
            time.sleep(1.5)  # 等后台线程落盘
            con = db.get_conn()
            rows = con.execute(
                "SELECT * FROM event_seg_shadow WHERE session_id=? ORDER BY id DESC LIMIT 1",
                (sid,)).fetchall()
            last_user = con.execute(
                "SELECT seq FROM messages WHERE session_id=? AND role='user' "
                "ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()

            out["checks"]["table_created"] = {"ok": int(before) == 1, "before": int(before)}
            out["checks"]["reply_ok"] = {"ok": bool(result.get("reply")),
                                         "reply": (result.get("reply") or "")[:60]}
            out["checks"]["shadow_row"] = {"ok": len(rows) == 1, "rows": len(rows)}
            if rows:
                r = rows[0]
                out["checks"]["turn_seq_match"] = {
                    "ok": int(r["turn_seq"]) == int(last_user["seq"]),
                    "shadow": int(r["turn_seq"]), "last_user": int(last_user["seq"])}
                out["checks"]["content_ok"] = {
                    "ok": bool(r["picked_ids"]) and int(r["tokens"]) > 0
                          and int(r["events_seen"]) > 0,
                    "picked": r["picked_ids"], "tokens": int(r["tokens"]),
                    "events_seen": int(r["events_seen"]),
                    "latency_ms": int(r["latency_ms"]), "overlap": int(r["overlap"])}
            else:
                out["checks"]["turn_seq_match"] = {"ok": False, "why": "no row"}
                out["checks"]["content_ok"] = {"ok": False, "why": "no row"}
            out["checks"]["not_leaked"] = {
                "ok": "ev-0" not in (result.get("reply") or ""),
                "wall_ms": wall}
        finally:
            client_mod.chat = orig_chat
            if saved_web is not None:
                context_mod._webinfo_block = saved_web
            else:
                try:
                    del context_mod._webinfo_block
                except Exception:  # noqa: BLE001
                    pass

    out["verdict"] = "pass" if all(v.get("ok") for v in out["checks"].values()) else "fail"
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_shadow_e2e_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({"verdict": out["verdict"], "checks": out["checks"],
                      "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0 if out["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())