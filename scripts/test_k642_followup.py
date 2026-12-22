# -*- coding: utf-8 -*-
"""K642 继续完善（K640/K641 三轮补漏）机器验收。

覆盖：
- F01–F04：情绪反馈 exact source_ids 精确关联（m1 不误伤 m10；兼容 msg: 前缀）、幂等/唯一索引、非法 kind 400
- M23：旧摘要 source_ids 带 msg: 前缀/JSON 数组也能回看原话且不重复压
- M24–M25：待压缩 >30 条时 preview 透明给出 shown_count/more_count，首轮只压前 30，剩余 5 条下一批
- W08：memory.html 展示分页透明提示

运行：python -X utf8 scripts/test_k642_followup.py
输出：eval/autonomy/k642_followup.json
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k642-test-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
app_cfg.llm_provider = "mock"
app_cfg.llm_active = ""

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:280] if detail != "" else ""), flush=True)


def _msg(conn, sid, mid, seq, content, ts):
    conn.execute(
        "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
        (mid, sid, seq, "user", content, ts + seq, "normal"),
    )


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db
    from app.persona import emotion_loop
    from app.memory import summarize
    import app.main as main_mod

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45003))
    now = int(time.time() * 1000)

    # ---------- F：情绪反馈精确关联 + 幂等/唯一约束 ----------
    try:
        sid_f = "sess-k642-fb"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_f, now, now))
        # 两条情节：ep-hit 来源含 msg:m1；ep-trap 来源只含 m10（m1 是它的子串，旧 LIKE 会误伤）
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-hit", sid_f, "小桌", now, "记得 m1 这件事", '["msg:m1","m2"]', 0.50, 0.60, "active", now),
        )
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-trap", sid_f, "小桌", now, "这是 m10 的事", '["m10"]', 0.50, 0.60, "active", now),
        )
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-comma", sid_f, "小桌", now, "逗号写法", "m1,m9", 0.50, 0.60, "active", now),
        )
        conn.commit()
        r1 = client.post("/api/pet/emotion/feedback", json={"kind": "up", "session_id": sid_f, "message_id": "m1"})
        d1 = r1.json()
        rows = {x["id"]: x for x in conn.execute("SELECT id, salience, confidence FROM episodes WHERE id IN ('ep-hit','ep-trap','ep-comma')").fetchall()}
        hit_ok = abs(float(rows["ep-hit"]["salience"]) - 0.55) < 0.001 and abs(float(rows["ep-hit"]["confidence"]) - 0.63) < 0.001
        trap_ok = abs(float(rows["ep-trap"]["salience"]) - 0.50) < 0.001 and abs(float(rows["ep-trap"]["confidence"]) - 0.60) < 0.001
        comma_ok = abs(float(rows["ep-comma"]["salience"]) - 0.55) < 0.001 and abs(float(rows["ep-comma"]["confidence"]) - 0.63) < 0.001
        ck("F01_feedback_exact_episode_match",
           r1.status_code == 200 and d1.get("ok") and hit_ok and trap_ok and comma_ok,
           {"status": r1.status_code, "hit": [rows["ep-hit"]["salience"], rows["ep-hit"]["confidence"]],
            "trap": [rows["ep-trap"]["salience"], rows["ep-trap"]["confidence"]],
            "comma": [rows["ep-comma"]["salience"], rows["ep-comma"]["confidence"]]})
        # 幂等：同一条消息同一种反馈只落一行，第二次返回 duplicate
        r2 = client.post("/api/pet/emotion/feedback", json={"kind": "up", "session_id": sid_f, "message_id": "m1"})
        d2 = r2.json()
        cnt = conn.execute("SELECT COUNT(*) c FROM emotion_feedback WHERE message_id='m1' AND kind='up'").fetchone()["c"]
        ck("F02_feedback_idempotent_and_unique", r2.status_code == 200 and d2.get("duplicate") is True and cnt == 1,
           {"duplicate": d2.get("duplicate"), "rows": cnt})
        try:
            conn.execute("INSERT INTO emotion_feedback(id, session_id, message_id, kind, note, effect_json, created_at) VALUES(?,?,?,?,?,?,?)",
                         ("dup-raw", sid_f, "m1", "up", "", "{}", now))
            conn.commit()
            uniq_blocked = False
        except sqlite3.IntegrityError:
            conn.rollback()
            uniq_blocked = True
        ck("F03_feedback_unique_index_blocks_duplicate_raw", uniq_blocked, {"blocked": uniq_blocked})
        r4 = client.post("/api/pet/emotion/feedback", json={"kind": "nope", "session_id": sid_f, "message_id": "m1"})
        ck("F04_feedback_invalid_kind_400", r4.status_code == 400, {"status": r4.status_code})
    except Exception as exc:  # noqa: BLE001
        ck("F_exception", False, repr(exc))

    # ---------- M：旧 source_ids 兼容 + >30 透明提示 ----------
    try:
        sid_o = "sess-k642-legacy"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_o, now, now))
        for i in (1, 2, 3):
            _msg(conn, sid_o, f"old-{i}", i, f"旧原话第{i}句", now)
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at) VALUES(?,?,?,?,?,?,?)",
            ("sum-k642-old", sid_o, 1, 2, "旧摘要带 msg 前缀", '["msg:old-1", "old-2"]', now),
        )
        conn.commit()
        src = summarize.sources("sum-k642-old")
        got = {x["id"]: x for x in src.get("items") or []}
        pv_old = summarize.preview(sid_o)
        ck("M23_legacy_msg_prefix_sources_and_no_repress",
           got.get("old-1", {}).get("status") == "normal" and got.get("old-2", {}).get("status") == "normal" and
           got.get("old-1", {}).get("content") == "旧原话第1句" and [x["id"] for x in pv_old["will_compress"]] == ["old-3"],
           {"ids": list(got), "statuses": [got.get(k, {}).get("status") for k in ("old-1", "old-2")],
            "pending": [x["id"] for x in pv_old["will_compress"]]})

        sid_b = "sess-k642-big"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_b, now, now))
        for i in range(1, 36):
            _msg(conn, sid_b, f"big-{i}", i, f"第{i}句需要压缩的原话", now)
        conn.commit()
        pv = summarize.preview(sid_b)
        first_ids = [x["id"] for x in pv["will_compress"]]
        ck("M24_preview_35_shows_30_more_5",
           pv.get("pending_count") == 35 and len(first_ids) == 30 and pv.get("shown_count") == 30 and
           pv.get("more_count") == 5 and "第1句" in (pv.get("draft_summary") or ""),
           {"pending": pv.get("pending_count"), "shown": len(first_ids), "more": pv.get("more_count"),
            "draft_has_1": "第1句" in (pv.get("draft_summary") or "")})
        out1 = summarize.compress(sid_b, message_ids=first_ids, use_llm=False)
        pv2 = summarize.preview(sid_b)
        ck("M25_after_first_batch_remaining_5_shown",
           out1.get("ok") and out1.get("source_count") == 30 and pv2.get("pending_count") == 5 and
           len(pv2.get("will_compress") or []) == 5 and pv2.get("more_count") == 0,
           {"compressed": out1.get("source_count"), "pending2": pv2.get("pending_count"), "more2": pv2.get("more_count")})
        # K642：use_llm=True 但本机没配 Key，不能用聊天兜底句冒充摘要
        from app.llm import client as llm_client
        rows_demo = [{"role": "user", "content": "下周三要交材料"}, {"role": "assistant", "content": "记下了"}]
        sm_local, gen_local = summarize._make_summary(rows_demo, use_llm=True)
        ck("M26_llm_summary_no_key_uses_local_not_chat_fallback",
           gen_local == "local" and "下周三要交材料" in sm_local and not summarize._looks_like_chat_fallback(sm_local),
           {"gen": gen_local, "summary": sm_local[:120]})
        with mock.patch.object(llm_client, "chat", return_value="- 下周三要交材料"):
            sm_llm, gen_llm = summarize._make_summary(rows_demo, use_llm=True)
        with mock.patch.object(llm_client, "chat", return_value="我在的，你刚说「x」。（本地兜底）"):
            sm_guard, gen_guard = summarize._make_summary(rows_demo, use_llm=True)
        ck("M27_llm_summary_real_used_and_fallback_guard",
           gen_llm == "llm" and "下周三要交材料" in sm_llm and gen_guard == "local" and "本地兜底" not in sm_guard,
           {"gen_llm": gen_llm, "gen_guard": gen_guard})
        html = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
        ck("W08_memory_ui_shows_pagination_hint",
           "more_count" in html and "界面一次只列前" in html and "当前列出前" in html, "pagination text present")
    except Exception as exc:  # noqa: BLE001
        ck("M_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "k642_followup.json"
    out.write_text(json.dumps({"suite": "K642-followup", "passed": passed, "failed": failed,
                               "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK642-followup: {passed}/{len(RESULTS)} passed, {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())