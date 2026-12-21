# -*- coding: utf-8 -*-
"""K628 群聊超 60 条记记忆丢消息 + 社交活动并发重复 + 群聊页等待期切群回弹回归。

运行：python -X utf8 scripts/test_k628_group_social_fixes.py
输出：eval/autonomy/k628_group_social_fixes.json
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k628-"))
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

_EXT_WEB = TMP / "appdata" / "web"
_EXT_WEB.mkdir(parents=True, exist_ok=True)
for _f in ("index.html", "app.js"):
    (_EXT_WEB / _f).write_text(
        "<!doctype html><title>test</title>" if _f.endswith(".html") else "", encoding="utf-8"
    )
for _f in ("group.html", "shell.html", "social.html", "mini.html", "overlay.html"):
    shutil.copy2(ROOT / "web" / _f, _EXT_WEB / _f)

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def expect_raises(fn, exc_types=(Exception,)) -> tuple[bool, str]:
    try:
        fn()
        return False, "no exception"
    except exc_types as e:
        return True, f"{type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001
        return False, f"unexpected {type(e).__name__}: {e}"


def _insert_msgs(conn, gid: str, start: int, count: int, sender_char_id: str = "user") -> list[int]:
    now = int(time.time() * 1000)
    ids: list[int] = []
    for i in range(start, start + count):
        role = "user" if i % 2 else "character"
        cur = conn.execute(
            "INSERT INTO group_messages(group_id, sender_type, sender_id, sender_name, content, created_at, meta) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                gid, role,
                "user" if role == "user" else sender_char_id,
                "用户" if role == "user" else "甲",
                f"第{i}条消息", now + i, "{}",
            ),
        )
        ids.append(int(cur.lastrowid))
    conn.commit()
    return ids


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.core import characters as ch
    from app.core import group_chat as gc
    from app.core import social
    from app.llm import client as llm_client
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-test-k628")
    db.get_root_conn()
    ch.ensure()
    client = TestClient(fastapi_app, raise_server_exceptions=False)

    a = ch.create_character("甲")
    b = ch.create_character("乙")
    a_id, b_id = a["id"], b["id"]

    # ============================================================
    # A. 群聊记记忆：超过 60 条不丢消息，水位按批推进
    # ============================================================
    g1 = gc.create_group("长群一", [a_id, b_id])["id"]
    conn = gc._conn()
    ids1 = _insert_msgs(conn, g1, 1, 75, a_id)
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        r1 = gc.memorize(g1)
        mem_a_1 = ch.group_memories(a_id, limit=0)
        mem_b_1 = ch.group_memories(b_id, limit=0)
        ck(
            "A01_memorize_gt60_first_batch_oldest_60",
            len(r1.get("memories") or []) == 2
            and r1.get("batch_count") == 60
            and r1.get("remaining") == 15
            and "还有 15 条" in str(r1.get("skipped") or "")
            and int(gc.get_group(g1).get("memory_upto") or 0) == ids1[59]
            and len(mem_a_1) == 1 and len(mem_b_1) == 1
            and int(mem_a_1[0].get("last_msg_id") or 0) == ids1[59]
            and int(mem_a_1[0].get("message_count") or 0) == 60
            and "第60条消息" in mem_a_1[0]["text"] and "第75条消息" not in mem_a_1[0]["text"],
            {
                "batch_count": r1.get("batch_count"), "remaining": r1.get("remaining"),
                "skipped": r1.get("skipped"), "upto": gc.get_group(g1).get("memory_upto"),
                "expect_upto": ids1[59], "mem_a": mem_a_1,
            },
        )
        r2 = gc.memorize(g1)
        mem_a_2 = ch.group_memories(a_id, limit=0)
        mem_b_2 = ch.group_memories(b_id, limit=0)
        ck(
            "A02_memorize_gt60_second_batch_finishes_exact_watermark",
            len(r2.get("memories") or []) == 2
            and r2.get("batch_count") == 15
            and r2.get("remaining") == 0
            and r2.get("skipped") == ""
            and int(gc.get_group(g1).get("memory_upto") or 0) == ids1[-1]
            and len(mem_a_2) == 2 and len(mem_b_2) == 2
            and int(mem_a_2[-1].get("last_msg_id") or 0) == ids1[-1]
            and int(mem_a_2[-1].get("message_count") or 0) == 15
            and "第75条消息" in mem_a_2[-1]["text"],
            {
                "batch_count": r2.get("batch_count"), "remaining": r2.get("remaining"),
                "upto": gc.get_group(g1).get("memory_upto"), "expect_upto": ids1[-1],
                "mem_a_n": len(mem_a_2), "last": mem_a_2[-1] if mem_a_2 else None,
            },
        )
        r3 = gc.memorize(g1)
        ck(
            "A03_memorize_no_new_messages_skips",
            len(r3.get("memories") or []) == 0
            and r3.get("remaining") == 0
            and "没有新消息" in str(r3.get("skipped") or "")
            and len(ch.group_memories(a_id, limit=0)) == 2
            and len(ch.group_memories(b_id, limit=0)) == 2,
            {"skipped": r3.get("skipped"), "remaining": r3.get("remaining")},
        )

    # A04：等模型期间新到一条消息，水位只落到本批末尾，新消息留给下一批
    g2 = gc.create_group("长群二", [a_id, b_id])["id"]
    ids2 = _insert_msgs(conn, g2, 1, 65, a_id)
    inserted_late: list[int] = []
    calls = {"n": 0}

    def slow_mem(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # 模拟在第一位角色等模型时，群里又来了第 66 条新消息
            c2 = gc._conn()
            cur = c2.execute(
                "INSERT INTO group_messages(group_id, sender_type, sender_id, sender_name, content, created_at, meta) "
                "VALUES(?,?,?,?,?,?,?)",
                (g2, "user", "user", "用户", "第66条新消息", int(time.time() * 1000) + 99999, "{}"),
            )
            c2.commit()
            inserted_late.append(int(cur.lastrowid))
        return "记下这批印象"

    with mock.patch.object(gc, "_memory_reply", side_effect=slow_mem):
        r4 = gc.memorize(g2)
    up4 = int(gc.get_group(g2).get("memory_upto") or 0)
    ck(
        "A04_memorize_message_arrives_mid_batch_not_skipped",
        len(inserted_late) == 1
        and r4.get("batch_count") == 60
        and r4.get("remaining") == 6
        and up4 == ids2[59]
        and int(ch.group_memories(a_id, limit=0)[-1].get("last_msg_id") or 0) == ids2[59],
        {"batch_count": r4.get("batch_count"), "remaining": r4.get("remaining"),
         "upto": up4, "expect_upto": ids2[59], "late_id": inserted_late},
    )
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        r5 = gc.memorize(g2)
    ck(
        "A05_memorize_next_batch_includes_late_message",
        r5.get("batch_count") == 6 and r5.get("remaining") == 0
        and int(gc.get_group(g2).get("memory_upto") or 0) == inserted_late[0]
        and int(ch.group_memories(a_id, limit=0)[-1].get("message_count") or 0) == 6
        and "第66条新消息" in ch.group_memories(a_id, limit=0)[-1]["text"],
        {"batch_count": r5.get("batch_count"), "remaining": r5.get("remaining"),
         "upto": gc.get_group(g2).get("memory_upto"), "late_id": inserted_late,
         "last": ch.group_memories(a_id, limit=0)[-1]},
    )

    # ============================================================
    # B. 社交 tick 单飞：并发只跑一轮，异常后锁释放
    # ============================================================
    social.reset_social()
    ev0 = len(social.list_events(200, "dm_chat"))
    msg0 = len(social.list_messages(200))
    entered = threading.Event()

    def slow_chat(*_args, **_kwargs):
        entered.set()
        time.sleep(0.5)
        return "嗯，我听着"

    out: dict = {}
    with mock.patch.object(llm_client, "chat", side_effect=slow_chat):
        t1 = threading.Thread(
            target=lambda: out.setdefault(
                "t1", social.tick(force=True, action="dm_chat", rng=random.Random(1))
            )
        )
        t1.start()
        got_in = entered.wait(4)
        out["t2"] = social.tick(force=True, action="dm_chat", rng=random.Random(2))
        t1.join(15)
    ev1 = len(social.list_events(200, "dm_chat"))
    msg1 = len(social.list_messages(200))
    t1res, t2res = out.get("t1") or {}, out.get("t2") or {}
    ck(
        "B01_tick_concurrent_only_one_runs",
        got_in
        and t1res.get("done") is True
        and t2res.get("done") is False
        and "正在活动" in str(t2res.get("skipped") or "")
        and t2res.get("forced") is True
        and ev1 - ev0 == 1 and msg1 - msg0 == 2,
        {"t1": {k: t1res.get(k) for k in ("done", "action", "actor_name", "partner_name")},
         "t2": t2res, "events_delta": ev1 - ev0, "messages_delta": msg1 - msg0},
    )
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        t3 = social.tick(force=True, action="dm_chat", rng=random.Random(3))
    ck(
        "B02_tick_after_concurrent_finish_runs_again",
        t3.get("done") is True and len(social.list_events(200, "dm_chat")) - ev1 == 1,
        {"done": t3.get("done"), "skipped": t3.get("skipped")},
    )
    ev2 = len(social.list_events(200, "dm_chat"))
    with mock.patch.object(social, "_dm_lines", side_effect=RuntimeError("boom")):
        ok_raise, msg_raise = expect_raises(
            lambda: social.tick(force=True, action="dm_chat", rng=random.Random(4)), RuntimeError
        )
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        t4 = social.tick(force=True, action="dm_chat", rng=random.Random(5))
    ck(
        "B03_tick_lock_released_after_exception",
        ok_raise and "boom" in msg_raise and t4.get("done") is True
        and len(social.list_events(200, "dm_chat")) - ev2 == 1,
        {"raised": [ok_raise, msg_raise], "after": {k: t4.get(k) for k in ("done", "skipped")}},
    )

    # B04：锁被占用时 API 返回 200 + ok + done=false，而不是 500 或挂起
    social._tick_guard.acquire()
    try:
        rapi = client.post("/api/social/tick", json={"force": True, "action": "dm_chat"})
    finally:
        social._tick_guard.release()
    dapi = rapi.json() if rapi.headers.get("content-type", "").startswith("application/json") else {}
    ck(
        "B04_tick_api_reports_busy_skip",
        rapi.status_code == 200 and dapi.get("ok") is True and dapi.get("done") is False
        and "正在活动" in str(dapi.get("skipped") or ""),
        {"status": rapi.status_code, "body": dapi},
    )

    out_path = ROOT / "eval" / "autonomy" / "k628_group_social_fixes.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K628 群聊记忆批次/社交 tick 单飞",
        "passed": passed,
        "total": len(RESULTS),
        "all_pass": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT {passed}/{len(RESULTS)} PASS -> {out_path}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())