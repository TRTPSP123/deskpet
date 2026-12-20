"""K328 后端验证：小票探索条目查询/取消任务文案/显式小票重试校验/孤儿恢复锁原子性。

运行：python scripts/test_k328_polish.py
输出：eval/autonomy/k328_backend.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k328-"))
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
    from app.api import autonomy as api_autonomy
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
    hc.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", (
        "t_cancel", "workbuddy", "整理旧合同并归档", "cancelled",
        now_real - 60000, now_real - 3000, ""))
    hc.commit()
    hc.close()

    conn = db.get_conn()
    autonomy._ensure(conn)
    sid = "sid_k328"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid, now_real - 3600000, now_real - 3600000, "active"))
    conn.commit()
    noon = int(_dt.datetime(2026, 12, 20, 10, 0, 0).timestamp() * 1000)
    day = autonomy.day_key(noon)

    # ---------- D1 小票直接查探索条目：9 条更新的总管回话挤不掉 4 条探索手帐 ----------
    sid_tkt = "sid_k328_tkt"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_tkt, noon - 3 * 3600 * 1000, noon - 2 * 3600 * 1000, "active"))
    conn.commit()
    t0 = noon - 2 * 3600 * 1000
    explore = [
        ("promise", "约定：周末一起收拾书架", "翻到一条还没闭环的约定：「周末一起收拾书架」。", "commitment", "c1", "约定 c1"),
        ("todo", "做完了：小布《把会议纪要整理成三栏表格》", "任务板上，小布 · WorkBuddy 的《把会议纪要整理成三栏表格》已经完成。", "task", "toy1", "任务 toy1 · 完成"),
        ("idea", "一个想法：把照片按年份归档", "手帐里还躺着个想法：把照片按年份归档。", "thought", "th1", "想法 th1"),
        ("recall", "想起：去年一起看过的展", "翻到一条旧事：去年一起看过的展。", "episode", "e1", "旧事 e1"),
    ]
    for i, (kind, title, body, src_type, src_id, ev) in enumerate(explore):
        autonomy._insert_journal(conn, sid_tkt, day, kind, title, body, src_type, src_id, ev,
                                 t0 + i * 1000, origin="auto")
    for i in range(9):
        autonomy._insert_journal(conn, sid_tkt, day, "lead_chat", f"{i} 小布回我了",
                                 "可以先记下来，不用急着做。", "lead_chat", f"leadchat:old{i}",
                                 "总管 小布 · workbuddy", t0 + 10000 + i * 1000, origin="auto")
    tk = autonomy.ensure_ticket(sid_tkt, now_ms=t0 + 30000, force=True)
    d1_looked = (tk or {}).get("looked_at") or []
    d1_kinds = [e.get("kind") for e in ((tk or {}).get("evidence") or [])]
    d1_ok = (
        bool(tk)
        and tk.get("wanted_change") == "想把这条旧事接着放在心里，别彻底忘了"
        and len(d1_looked) == 4
        and d1_looked[0] == "想起：去年一起看过的展"
        and all("小布回我了" not in x for x in d1_looked)
        and all(k in autonomy._EXPLORE_KINDS for k in d1_kinds)
    )
    ck("D1_ticket_explore_entries_not_crowded_by_lead_chat", d1_ok, {
        "wanted": (tk or {}).get("wanted_change"),
        "looked_at": d1_looked,
        "evidence_kinds": d1_kinds,
    })

    # ---------- D2 已搁置/取消的任务不再被小票写成「已经做完」 ----------
    r_cancel = autonomy.tick(sid, now_ms=noon, force=True, allow_lead=False)
    created = r_cancel.get("created") or {}
    t_cancel = r_cancel.get("ticket") or {}
    d2_ok = (
        created.get("source_id") == "t_cancel"
        and created.get("kind") == "todo"
        and "现在是「搁置」" in (created.get("body") or "")
        and t_cancel.get("wanted_change") == "想记着任务板上那件还没收尾的事"
        and "已经做完" not in (t_cancel.get("wanted_change") or "")
        and "重新安排或放下" in (t_cancel.get("suggestion") or "")
    )
    ck("D2_cancelled_task_ticket_not_mislabeled_done", d2_ok, {
        "created": {"source": created.get("source_id"), "body": created.get("body")},
        "ticket": {"wanted_change": t_cancel.get("wanted_change"), "suggestion": t_cancel.get("suggestion")},
    })

    # ---------- D3 显式小票重试：只允许 accepted；失败后可手动再问一次并落小票 ----------
    sid_note = "sid_k328_note"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_note, noon - 3 * 3600 * 1000, noon - 3600 * 1000, "active"))
    conn.execute(
        "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, suggestion, "
        "status, created_at, updated_at, decided_at, lead_sent_at, announced_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("tk_note1", sid_note, day, '["想起：旧事"]',
         json.dumps([{"kind": "recall", "kind_label": "回忆", "text": "旧事 e1"}], ensure_ascii=False),
         "想把这条旧事接着放在心里，别彻底忘了", "不用马上处理。", "pending",
         noon - 2000, noon - 2000, 0, 0, 0))
    conn.commit()

    calls: list[dict] = []

    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        calls.append({"session_id": session_id, "lane": lane, "internal": internal, "content": content[:200]})
        return {"ok": True, "reply": "小布：先把旧事记在手帐里，别急着做。", "reply_text": "小布：先把旧事记在手帐里，别急着做。"}

    orig_reply = lead_mod.generate_reply
    lead_mod.generate_reply = fake_reply
    try:
        n0 = len(calls)
        r_pending = autonomy.chat_with_lead(sid_note, manual=True, blocking=True, now_ms=noon,
                                            kind="note", ticket_id="tk_note1")
        r_missing = autonomy.chat_with_lead(sid_note, manual=True, blocking=True, now_ms=noon,
                                            kind="note", ticket_id="tk_nope")
        conn.execute("UPDATE autonomy_tickets SET status='rejected' WHERE id='tk_note1'")
        conn.commit()
        r_rejected = autonomy.chat_with_lead(sid_note, manual=True, blocking=True, now_ms=noon,
                                             kind="note", ticket_id="tk_note1")
        n_after_guards = len(calls)
        conn.execute("UPDATE autonomy_tickets SET status='accepted', decided_at=? WHERE id='tk_note1'", (noon,))
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
            "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("chat_prev_fail", sid_note, day, "note", "tk_note1", "workbuddy", "小布", "failed",
             "旧小票提示", "", "timeout", noon - 1000, noon - 1000))
        conn.commit()
        # API 模型走手动重试（blocking=True 便于断言）
        req = api_autonomy.AutonomyChatIn(session_id=sid_note, blocking=True, kind="note", ticket_id="tk_note1")
        r_retry = api_autonomy.autonomy_chat(req)
        tk_row = conn.execute("SELECT lead_sent_at, status FROM autonomy_tickets WHERE id='tk_note1'").fetchone()
        chat_retry = r_retry.get("chat") or {}
        d3a_ok = (
            r_pending.get("ok") is False and r_pending.get("error") == "ticket_not_accepted"
            and r_missing.get("ok") is False and r_missing.get("error") == "ticket_not_found"
            and r_rejected.get("ok") is False and r_rejected.get("error") == "ticket_not_accepted"
            and n_after_guards == n0
        )
        ck("D3a_explicit_note_rejects_unsent_or_missing_ticket", d3a_ok, {
            "pending": r_pending, "missing": r_missing, "rejected": r_rejected, "calls": n_after_guards - n0,
        })
        d3b_ok = (
            r_retry.get("ok") is True and r_retry.get("kind") == "note"
            and chat_retry.get("status") == "ok" and chat_retry.get("ticket_id") == "tk_note1"
            and chat_retry.get("kind") == "note" and "先把旧事记在手帐里" in (chat_retry.get("reply") or "")
            and len(calls) == n0 + 1 and calls[-1]["lane"] == "autonomy" and calls[-1]["internal"] is True
            and "我在翻今天的小票" in calls[-1]["content"]
            and tk_row is not None and int(tk_row["lead_sent_at"] or 0) > 0 and tk_row["status"] == "accepted"
        )
        ck("D3b_api_manual_note_retry_after_failure_succeeds", d3b_ok, {
            "kind": r_retry.get("kind"), "chat": chat_retry, "lead_sent_at": int(tk_row["lead_sent_at"]) if tk_row else 0,
            "calls": len(calls) - n0,
        })
    finally:
        lead_mod.generate_reply = orig_reply

    # ---------- D4 孤儿 pending 恢复：检查 inflight 与 UPDATE 必须在同一把锁内 ----------
    sid_guard = "sid_k328_guard"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid_guard, noon - 3 * 3600 * 1000, noon - 3600 * 1000, "active"))
    conn.execute(
        "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
        "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("orphan_guard", sid_guard, day, "chat", "", "workbuddy", "小布", "pending",
         "旧提示", "", "", noon - 500, noon - 500))
    conn.commit()

    class ConnSpy:
        def __init__(self, real):
            self.real = real
            self.locked_on_update = None

        def execute(self, sql, *args, **kwargs):
            if "UPDATE autonomy_lead_chats" in str(sql):
                self.locked_on_update = bool(autonomy._LEAD_GUARD.locked())
            return self.real.execute(sql, *args, **kwargs)

        def commit(self):
            return self.real.commit()

        def rollback(self):
            return self.real.rollback()

    spy = ConnSpy(conn)
    recovered = autonomy._recover_orphan_pending(spy, sid_guard, noon)
    row_g = conn.execute("SELECT status, error FROM autonomy_lead_chats WHERE id='orphan_guard'").fetchone()
    d4_ok = (
        recovered == 1 and spy.locked_on_update is True
        and row_g is not None and row_g["status"] == "failed" and row_g["error"] == "interrupted"
    )
    ck("D4_orphan_recovery_update_inside_lead_guard", d4_ok, {
        "recovered": recovered, "locked_on_update": spy.locked_on_update,
        "row": dict(row_g) if row_g else None,
    })

    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k328_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())