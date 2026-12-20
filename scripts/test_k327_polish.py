"""K327 后端验证：自主探索细节（自动冷却/任务状态推进/小票锚点/遗留 pending 恢复）。

运行：python scripts/test_k327_polish.py
输出：eval/autonomy/k327_backend.json
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k327-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-20"
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-ws"),
    "WORKBENCH_HUB_BOARD_DIR": str(TMP / "boards"),
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-ws"),
}.items():
    os.environ[_k] = _v
HUB_CFG.write_text(
    json.dumps({"mcpServers": {"workbench_hub": {"command": sys.executable, "args": [str(HUB_SCRIPT)]}}},
               ensure_ascii=False), encoding="utf-8")
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:320] if detail != "" else ""), flush=True)


def main() -> int:
    from app.assistant import autonomy, lead as lead_mod
    from app import db, settings_store as s

    s.set("assistant.enabled", "1")
    s.set("assistant.lead", "workbuddy")
    s.set("assistant.autonomy_enabled", "1")
    s.set("assistant.autonomy_lead_chat", "1")
    s.set("assistant.autonomy_daily", "3")
    s.set("ui.focus_auto", "0")

    now_real = int(time.time() * 1000)
    hc = sqlite3.connect(str(HUB_DB))
    hc.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    hc.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", [
        ("t1", "qoder_cn", "整理本周周报", "waiting_approval", now_real - 30000, now_real - 2000, ""),
        ("t2", "workbuddy", "把会议纪要整理成三栏表格", "running", now_real - 20000, now_real - 1000, ""),
        ("t3", "xiaohuanxiong", "统计门店销量并画图", "done", now_real - 80000, now_real - 6000, ""),
    ])
    hc.commit()
    hc.close()

    conn = db.get_conn()
    sid = "sid_k327"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid, now_real - 3600000, now_real - 3600000, "active"))
    conn.commit()
    noon = int(_dt.datetime(2026, 12, 20, 10, 0, 0).timestamp() * 1000)

    # ---------- C1 手动不重置自动探索冷却 ----------
    r_a1 = autonomy.tick(sid, now_ms=noon, force=False, allow_lead=False)
    r_m1 = autonomy.tick(sid, now_ms=noon + 5 * 60 * 1000, force=True, allow_lead=False)
    r_early = autonomy.tick(sid, now_ms=noon + 10 * 60 * 1000, force=False, allow_lead=False)
    r_a2 = autonomy.tick(sid, now_ms=noon + 21 * 60 * 1000, force=False, allow_lead=False)
    c1_ok = (
        (r_a1.get("created") or {}).get("source_id") == "t1"
        and r_a1["created"].get("origin") == "auto"
        and (r_m1.get("created") or {}).get("source_id") == "t2"
        and r_m1["created"].get("origin") == "manual"
        and r_early.get("skipped") == "cooldown"
        and (r_a2.get("created") or {}).get("source_id") == "t3"
        and r_a2["created"].get("origin") == "auto"
        and autonomy._last_explore_at(conn, sid, origin="auto") == noon + 21 * 60 * 1000
        and autonomy._last_explore_at(conn, sid, origin="manual") == noon + 5 * 60 * 1000
    )
    ck("C1_manual_tick_does_not_reset_auto_cooldown", c1_ok, {
        "a1": (r_a1.get("created") or {}).get("source_id"),
        "manual": (r_m1.get("created") or {}).get("source_id"),
        "early_skip": r_early.get("skipped"),
        "a2": (r_a2.get("created") or {}).get("source_id"),
        "a2_origin": (r_a2.get("created") or {}).get("origin"),
    })

    # ---------- C2 任务状态推进可再记一次（进行中 → 已完成），同状态不重复 ----------
    hc = sqlite3.connect(str(HUB_DB))
    hc.execute("UPDATE tasks SET status='done', updated_at=? WHERE id='t2'", (now_real + 5000,))
    hc.commit()
    hc.close()
    r_done = autonomy.tick(sid, now_ms=noon + 22 * 60 * 1000, force=True, allow_lead=False)
    r_again = autonomy.tick(sid, now_ms=noon + 23 * 60 * 1000, force=True, allow_lead=False)
    r_again2 = autonomy.tick(sid, now_ms=noon + 24 * 60 * 1000, force=True, allow_lead=False)
    done_created = r_done.get("created") or {}
    t2_rows = conn.execute(
        "SELECT title, body, evidence FROM autonomy_journal WHERE session_id=? AND source_type='task' "
        "AND source_id='t2' ORDER BY created_at ASC", (sid,)).fetchall()
    c2_ok = (
        done_created.get("source_id") == "t2"
        and done_created.get("kind") == "todo"
        and "已经完成" in (done_created.get("body") or "")
        and done_created.get("evidence") == "任务 t2 · 完成"
        and (r_again.get("created") or {}).get("source_id") != "t2"
        and (r_again2.get("created") or {}).get("source_id") != "t2"
        and len(t2_rows) == 2
    )
    ck("C2_task_status_transition_journaled_once", c2_ok, {
        "created": {"source": done_created.get("source_id"), "evidence": done_created.get("evidence"),
                    "title": done_created.get("title")},
        "again_skip": r_again.get("skipped"),
        "again2_skip": r_again2.get("skipped"),
        "t2_rows": [dict(r) for r in t2_rows],
    })

    # ---------- C3 小票锚定探索条目，不被总管回话顶掉 ----------
    sid_tkt = "sid_k327_tkt"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_tkt, noon - 3 * 3600 * 1000, noon - 2 * 3600 * 1000, "active"))
    conn.commit()
    t0 = noon - 2 * 3600 * 1000
    autonomy._insert_journal(conn, sid_tkt, autonomy.day_key(t0), "recall", "想起：旧事",
                             "翻到一条旧事：去年一起看过的展。", "episode", "e1", "旧事 e1", t0, origin="auto")
    autonomy._insert_journal(conn, sid_tkt, autonomy.day_key(t0), "lead_chat", "小布回我了",
                             "可以先记下来，不用急着做。", "lead_chat", "leadchat:1", "总管 小布 · workbuddy",
                             t0 + 1000, origin="auto")
    tk = autonomy.ensure_ticket(sid_tkt, now_ms=noon, force=True)
    c3_ok = (
        bool(tk)
        and tk.get("wanted_change") == "想把这条旧事接着放在心里，别彻底忘了"
        and tk.get("looked_at") == ["想起：旧事"]
        and [e.get("kind") for e in (tk.get("evidence") or [])] == ["recall"]
    )
    ck("C3_ticket_anchor_ignores_lead_chat_entries", c3_ok, {
        "wanted": (tk or {}).get("wanted_change"),
        "looked_at": (tk or {}).get("looked_at"),
        "evidence": (tk or {}).get("evidence"),
    })

    # ---------- C4 遗留 pending：本进程无在跑 job → overview / chat 立即标 interrupted ----------
    sid_orphan = "sid_k327_orphan"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_orphan, noon - 3 * 3600 * 1000, noon - 3600 * 1000, "active"))
    conn.commit()
    day = autonomy.day_key(noon)
    conn.execute(
        "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
        "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("orphan1", sid_orphan, day, "chat", "", "workbuddy", "小布", "pending", "旧提示", "", "", noon - 1000, noon - 1000))
    conn.commit()
    ov_orphan = autonomy.overview(sid_orphan, now_ms=noon)
    row_orphan = conn.execute("SELECT status, error FROM autonomy_lead_chats WHERE id='orphan1'").fetchone()
    c4a_ok = (
        (ov_orphan.get("lead_chat") or {}).get("status") == "failed"
        and (ov_orphan.get("lead_chat") or {}).get("error") == "interrupted"
        and row_orphan is not None and row_orphan["status"] == "failed" and row_orphan["error"] == "interrupted"
    )
    ck("C4a_overview_recovers_orphan_pending", c4a_ok, {
        "lead_chat": ov_orphan.get("lead_chat"),
        "db": dict(row_orphan) if row_orphan else None,
    })

    # 正在本进程跑的 pending 不得被误标
    sid_live = "sid_k327_live"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_live, noon - 3 * 3600 * 1000, noon - 3600 * 1000, "active"))
    conn.execute(
        "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
        "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("live1", sid_live, day, "chat", "", "workbuddy", "小布", "pending", "新提示", "", "", noon - 500, noon - 500))
    conn.commit()
    autonomy._LEAD_INFLIGHT.add(sid_live)
    try:
        ov_live = autonomy.overview(sid_live, now_ms=noon)
    finally:
        autonomy._LEAD_INFLIGHT.discard(sid_live)
    live_row = conn.execute("SELECT status, error FROM autonomy_lead_chats WHERE id='live1'").fetchone()
    ck("C4b_active_pending_not_marked_interrupted",
       (ov_live.get("lead_chat") or {}).get("status") == "pending"
       and live_row is not None and live_row["status"] == "pending" and not live_row["error"],
       {"lead_chat_status": (ov_live.get("lead_chat") or {}).get("status"),
        "db": dict(live_row) if live_row else None})

    # 手动提问遇到遗留 pending：不返回 busy，标旧记录 interrupted 并开新的
    calls: list[dict] = []

    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        calls.append({"session_id": session_id, "lane": lane, "internal": internal, "content": content[:120]})
        return {"ok": True, "reply": "小布：先记下来，别急着动手。", "reply_text": "小布：先记下来，别急着动手。"}

    orig_reply = lead_mod.generate_reply
    lead_mod.generate_reply = fake_reply
    try:
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
            "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("orphan2", sid_orphan, day, "chat", "", "workbuddy", "小布", "pending", "旧提示2", "", "",
             noon + 500, noon + 500))
        conn.commit()
        res = autonomy.chat_with_lead(sid_orphan, manual=True, blocking=True, now_ms=noon + 1000)
        old2 = conn.execute("SELECT status, error FROM autonomy_lead_chats WHERE id='orphan2'").fetchone()
        new_chat = res.get("chat") or {}
        c4c_ok = (
            res.get("ok") is True and res.get("blocking") is True
            and new_chat.get("status") == "ok" and "先记下来" in (new_chat.get("reply") or "")
            and old2 is not None and old2["status"] == "failed" and old2["error"] == "interrupted"
            and len(calls) == 1 and calls[0]["lane"] == "autonomy" and calls[0]["internal"] is True
        )
        ck("C4c_manual_chat_recovers_orphan_and_creates_new", c4c_ok, {
            "res": {"ok": res.get("ok"), "chat": new_chat},
            "old2": dict(old2) if old2 else None,
            "calls": calls,
        })

        # ---------- C5 收下的小票上次被中断 → 不占今日名额、自动补问一次 ----------
        sid_auto = "sid_k327_auto"
        conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                     (sid_auto, noon - 3 * 3600 * 1000, noon - 3600 * 1000, "active"))
        conn.execute(
            "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, suggestion, "
            "status, created_at, updated_at, decided_at, lead_sent_at, announced_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("tk_auto1", sid_auto, day, '["想起：旧事"]', "[]", "想把这条旧事记牢",
             "不用马上处理", "accepted", noon - 2000, noon - 2000, noon - 2000, 0, 0))
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
            "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("chat_int1", sid_auto, day, "note", "tk_auto1", "workbuddy", "小布", "failed",
             "旧小票提示", "", "interrupted", noon - 1500, noon - 1500))
        conn.commit()
        pre_has = autonomy._has_chat_for_ticket(conn, sid_auto, "tk_auto1")
        n_before = len(calls)
        res2 = autonomy.chat_with_lead(sid_auto, manual=False, blocking=True, now_ms=noon)
        tk_row = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_auto1'").fetchone()
        c5_ok = (
            pre_has is False
            and res2.get("ok") is True and res2.get("kind") == "note"
            and (res2.get("chat") or {}).get("status") == "ok"
            and len(calls) == n_before + 1 and calls[-1]["session_id"] == sid_auto
            and tk_row is not None and int(tk_row["lead_sent_at"] or 0) > 0
        )
        ck("C5_interrupted_note_not_counted_and_auto_retry_works", c5_ok, {
            "pre_has": pre_has, "kind": res2.get("kind"), "chat": res2.get("chat"),
            "lead_sent_at": int(tk_row["lead_sent_at"]) if tk_row else 0,
            "calls": len(calls),
        })
    finally:
        lead_mod.generate_reply = orig_reply

    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k327_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())