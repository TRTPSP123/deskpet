"""K330 后端验证：手动闲聊不被小票劫持 / 重复请教拦截 / accepted_waiting 口径 / 处置并发 CAS。

运行：python scripts/test_k330_polish.py
输出：eval/autonomy/k330_backend.json
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k330-"))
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


def wait_for(fn, timeout_s: float = 3.0):
    end = time.time() + timeout_s
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(0.03)
    return last


def main() -> int:
    from app.assistant import autonomy, lead as lead_mod
    from app import db, settings_store as s

    s.set("assistant.enabled", "1")
    s.set("assistant.lead", "workbuddy")
    s.set("assistant.autonomy_enabled", "1")
    s.set("assistant.autonomy_lead_chat", "1")
    s.set("assistant.autonomy_daily", "2")
    s.set("assistant.timeout_s", "10")
    s.set("ui.focus_auto", "0")

    hc = sqlite3.connect(str(HUB_DB))
    hc.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    hc.commit()
    hc.close()

    conn = db.get_conn()
    autonomy._ensure(conn)
    noon = int(_dt.datetime(2026, 12, 20, 10, 0, 0).timestamp() * 1000)
    day = autonomy.day_key(noon)

    def new_session(sid: str, last_active: int = 0) -> None:
        la = int(last_active or (noon - 3600 * 1000))
        conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                     (sid, la - 60000, la, "active"))
        conn.commit()

    def add_ticket(tid: str, sid: str, tday: str, status: str = "accepted", *,
                   lead_sent: int = 0, updated: int = 0, created: int = 0) -> None:
        created = int(created or updated or (noon - 60000))
        updated = int(updated or created)
        conn.execute(
            "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, suggestion, "
            "status, created_at, updated_at, decided_at, lead_sent_at, announced_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, sid, tday, '["想起：旧事"]',
             json.dumps([{"kind": "recall", "kind_label": "回忆", "text": "旧事 e1"}], ensure_ascii=False),
             f"想把这张票({tid})接着放在心里", "不用马上处理。", status, created, updated,
             0 if status == "pending" else updated, lead_sent, created))
        conn.commit()

    def add_chat(cid: str, sid: str, cday: str, kind: str, status: str, *,
                 ticket_id: str = "", error: str = "", reply: str = "", created: int = 0,
                 updated: int = 0) -> None:
        created = int(created or (noon - 60000))
        updated = int(updated or created)
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
            "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, sid, cday, kind, ticket_id, "workbuddy", "小布", status,
             "旧提示", reply, error, created, updated))
        conn.commit()

    calls: list[dict] = []

    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        calls.append({"session_id": session_id, "lane": lane, "internal": internal, "content": content[:240]})
        txt = "小布：先记下来，别急着做。"
        return {"ok": True, "reply": txt, "reply_text": txt}

    orig_reply = lead_mod.generate_reply
    orig_row_dict = autonomy._ticket_row_to_dict
    lead_mod.generate_reply = fake_reply
    try:
        # ---------- A1 手动「问问小布」(无 kind) 不被已收下未请教的小票劫持 ----------
        sid_a = "sid_k330_a"
        new_session(sid_a, noon - 3600 * 1000)
        add_ticket("tk_a1", sid_a, day, "accepted", lead_sent=0, updated=noon - 60 * 1000)
        n0 = len(calls)
        r_a1 = autonomy.chat_with_lead(sid_a, manual=True, blocking=True, now_ms=noon, kind="")
        c_a1 = r_a1.get("chat") or {}
        row_a1 = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_a1'").fetchone()
        a1_ok = (
            r_a1.get("ok") is True and r_a1.get("kind") == "chat"
            and c_a1.get("status") == "ok" and not c_a1.get("ticket_id")
            and len(calls) == n0 + 1
            and "翻自己的手帐" in calls[-1]["content"] and "翻今天的小票" not in calls[-1]["content"]
            and row_a1 is not None and int(row_a1["lead_sent_at"] or 0) == 0
        )
        ck("A1_manual_chat_not_hijacked_by_untried_ticket", a1_ok, {
            "kind": r_a1.get("kind"), "chat_ticket": c_a1.get("ticket_id"),
            "lead_sent_at": int(row_a1["lead_sent_at"] or 0) if row_a1 else -1,
            "last_call": calls[-1]["content"] if calls else "",
        })

        # ---------- A1b 手动闲聊之后，自动路径仍能补问那张已收下的小票 ----------
        n1 = len(calls)
        r_a1b = autonomy.chat_with_lead(sid_a, manual=False, blocking=True, now_ms=noon + 1000, kind="")
        c_a1b = r_a1b.get("chat") or {}
        row_a1b = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_a1'").fetchone()
        a1b_ok = (
            r_a1b.get("ok") is True and r_a1b.get("kind") == "note"
            and c_a1b.get("status") == "ok" and c_a1b.get("ticket_id") == "tk_a1"
            and len(calls) == n1 + 1
            and "翻今天的小票" in calls[-1]["content"]
            and row_a1b is not None and int(row_a1b["lead_sent_at"] or 0) > 0
        )
        ck("A1b_auto_note_still_asks_after_manual_chat", a1b_ok, {
            "kind": r_a1b.get("kind"), "chat": {k: c_a1b.get(k) for k in ("status", "ticket_id")},
            "calls_delta": len(calls) - n1,
            "last_call": calls[-1]["content"] if calls else "",
        })

        # ---------- B1 同一张票已有成功 note → 手动重试不再重复问总管 ----------
        sid_b = "sid_k330_b"
        new_session(sid_b, noon - 3600 * 1000)
        add_ticket("tk_b1", sid_b, day, "accepted", lead_sent=noon - 1000, updated=noon - 2000, created=noon - 3000)
        add_chat("chat_b1_ok", sid_b, day, "note", "ok", ticket_id="tk_b1", reply="小布：上次已经给过建议。",
                 created=noon - 1000)
        n2 = len(calls)
        cnt_b0 = int(conn.execute("SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=?", (sid_b,)).fetchone()[0])
        r_b1 = autonomy.chat_with_lead(sid_b, manual=True, blocking=True, now_ms=noon,
                                       kind="note", ticket_id="tk_b1")
        cnt_b1 = int(conn.execute("SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=?", (sid_b,)).fetchone()[0])
        b1_ok = (
            r_b1.get("ok") is True and r_b1.get("skipped") == "ticket_already_tried"
            and len(calls) == n2 and cnt_b1 == cnt_b0
        )
        ck("B1_manual_note_retry_blocked_when_ok_exists", b1_ok, {
            "res": r_b1, "calls_delta": len(calls) - n2, "chat_count_before": cnt_b0, "after": cnt_b1,
        })

        # ---------- B2 已有成功 note 但票 lead_sent_at 丢了(0) → 拦截并自愈，不重复问 ----------
        sid_b2 = "sid_k330_b2"
        new_session(sid_b2, noon - 3600 * 1000)
        add_ticket("tk_b2", sid_b2, day, "accepted", lead_sent=0, updated=noon - 2000, created=noon - 3000)
        add_chat("chat_b2_ok", sid_b2, day, "note", "ok", ticket_id="tk_b2", reply="小布：建议还在。",
                 created=noon - 3000, updated=noon - 2500)
        n3 = len(calls)
        r_b2 = autonomy.chat_with_lead(sid_b2, manual=True, blocking=True, now_ms=noon,
                                       kind="note", ticket_id="tk_b2")
        row_b2 = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_b2'").fetchone()
        b2_ok = (
            r_b2.get("ok") is True and r_b2.get("skipped") == "ticket_already_tried"
            and len(calls) == n3
            and row_b2 is not None and int(row_b2["lead_sent_at"] or 0) == noon - 2500
        )
        ck("B2_manual_note_self_heals_sent_at_when_ok_exists", b2_ok, {
            "res": r_b2, "calls_delta": len(calls) - n3,
            "lead_sent_at": int(row_b2["lead_sent_at"] or 0) if row_b2 else -1,
        })

        # ---------- C1 accepted_waiting 只数自动路径真正还会请教的票；overview 带 lead_timeout_s ----------
        sid_c = "sid_k330_c"
        new_session(sid_c, noon - 3600 * 1000)
        day_m1 = autonomy.day_key(noon - 24 * 3600 * 1000)
        day_m2 = autonomy.day_key(noon - 48 * 3600 * 1000)
        day_m3 = autonomy.day_key(noon - 72 * 3600 * 1000)
        day_m4 = autonomy.day_key(noon - 96 * 3600 * 1000)
        add_ticket("tk_c_old_fail", sid_c, day_m4, "accepted", lead_sent=0, updated=noon - 20000)
        add_chat("chat_c_old_fail", sid_c, day_m4, "note", "failed", ticket_id="tk_c_old_fail",
                 error="timeout", created=noon - 19000)
        add_ticket("tk_c_new", sid_c, day_m3, "accepted", lead_sent=0, updated=noon - 10000)
        add_ticket("tk_c_interrupted", sid_c, day_m2, "accepted", lead_sent=0, updated=noon - 9000)
        add_chat("chat_c_interrupted", sid_c, day_m2, "note", "failed", ticket_id="tk_c_interrupted",
                 error="interrupted", created=noon - 8000)
        add_ticket("tk_c_done", sid_c, day_m1, "accepted", lead_sent=noon - 5000, updated=noon - 5000)
        add_chat("chat_c_done", sid_c, day_m1, "note", "ok", ticket_id="tk_c_done",
                 reply="小布：给过建议。", created=noon - 5000)
        add_ticket("tk_c_pending", sid_c, day, "pending", updated=noon - 4000)
        ov_c = autonomy.overview(sid_c, now_ms=noon)
        c1_ok = (
            ov_c.get("counts", {}).get("accepted_waiting") == 2
            and ov_c.get("lead_timeout_s") == 10
        )
        ck("C1_overview_waiting_count_and_timeout", c1_ok, {
            "accepted_waiting": ov_c.get("counts", {}).get("accepted_waiting"),
            "lead_timeout_s": ov_c.get("lead_timeout_s"),
        })

        # ---------- D1 并发处置 accept/reject：只有一个成功，另一个 already_decided ----------
        sid_d = "sid_k330_d"
        new_session(sid_d, noon - 3600 * 1000)
        add_ticket("tk_d1", sid_d, day, "snoozed", updated=noon - 5000)

        def run_concurrent(tid: str, specs: list[tuple[str, str]], sid: str):
            barrier = threading.Barrier(len(specs))
            lock = threading.Lock()
            seen = {"n": 0}

            def wrapped(row):
                with lock:
                    seen["n"] += 1
                    idx = seen["n"]
                if idx <= len(specs):
                    try:
                        barrier.wait(timeout=3.0)
                    except Exception:
                        pass
                return orig_row_dict(row)

            autonomy._ticket_row_to_dict = wrapped
            out: dict[str, dict] = {}

            def worker(key: str, dec: str):
                try:
                    out[key] = autonomy.decide_ticket(tid, dec, sid, now_ms=noon)
                except Exception as exc:  # noqa: BLE001
                    out[key] = {"ok": False, "error": f"exc:{type(exc).__name__}:{exc}"}

            ths = [threading.Thread(target=worker, args=(k, d)) for k, d in specs]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=8.0)
            autonomy._ticket_row_to_dict = orig_row_dict
            return out

        n4 = len(calls)
        res_d1 = run_concurrent("tk_d1", [("a", "accept"), ("r", "reject")], sid_d)
        oks_d1 = [k for k, v in res_d1.items() if v.get("ok")]
        bad_d1 = [k for k, v in res_d1.items() if not v.get("ok")]
        row_d1 = conn.execute("SELECT status FROM autonomy_tickets WHERE id='tk_d1'").fetchone()
        final_d1 = str(row_d1["status"]) if row_d1 else ""
        expected_final = "accepted" if "a" in oks_d1 else "rejected"
        if final_d1 == "accepted":
            wait_for(lambda: conn.execute(
                "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=? AND kind='note' "
                "AND ticket_id='tk_d1' AND status='ok'", (sid_d,)).fetchone()[0] == 1, 3.0)
        note_cnt_d1 = int(conn.execute(
            "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=? AND kind='note' AND ticket_id='tk_d1'",
            (sid_d,)).fetchone()[0])
        d1_ok = (
            len(oks_d1) == 1 and len(bad_d1) == 1 and res_d1[bad_d1[0]].get("error") == "already_decided"
            and final_d1 == expected_final
            and note_cnt_d1 == (1 if final_d1 == "accepted" else 0)
            and (len(calls) - n4) == (1 if final_d1 == "accepted" else 0)
        )
        ck("D1_concurrent_accept_reject_single_winner", d1_ok, {
            "res": res_d1, "final": final_d1, "note_count": note_cnt_d1, "calls_delta": len(calls) - n4,
        })

        # ---------- D2 并发两次 accept：幂等返回，不重复提问 ----------
        sid_d2 = "sid_k330_d2"
        new_session(sid_d2, noon - 3600 * 1000)
        add_ticket("tk_d2", sid_d2, day, "snoozed", updated=noon - 5000)
        n5 = len(calls)
        res_d2 = run_concurrent("tk_d2", [("a1", "accept"), ("a2", "accept")], sid_d2)
        wait_for(lambda: conn.execute(
            "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=? AND kind='note' "
            "AND ticket_id='tk_d2' AND status='ok'", (sid_d2,)).fetchone()[0] == 1, 3.0)
        note_cnt_d2 = int(conn.execute(
            "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=? AND kind='note' AND ticket_id='tk_d2'",
            (sid_d2,)).fetchone()[0])
        unchanged_cnt = sum(1 for v in res_d2.values() if v.get("ok") and v.get("unchanged"))
        d2_ok = (
            all(v.get("ok") for v in res_d2.values()) and unchanged_cnt == 1
            and note_cnt_d2 == 1 and (len(calls) - n5) == 1
        )
        ck("D2_concurrent_double_accept_idempotent_single_chat", d2_ok, {
            "res": res_d2, "unchanged": unchanged_cnt, "note_count": note_cnt_d2,
            "calls_delta": len(calls) - n5,
        })
    finally:
        lead_mod.generate_reply = orig_reply
        autonomy._ticket_row_to_dict = orig_row_dict

    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k330_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())