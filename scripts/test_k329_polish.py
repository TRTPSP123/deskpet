"""K329 后端验证：自动补问选票/探索跳过仍可找总管/当前票对话不丢/无素材提示。

运行：python scripts/test_k329_polish.py
输出：eval/autonomy/k329_backend.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k329-"))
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
    s.set("ui.focus_auto", "0")

    now_real = int(time.time() * 1000)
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
    day_prev = autonomy.day_key(noon - 24 * 3600 * 1000)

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
                 ticket_id: str = "", error: str = "", reply: str = "", created: int = 0) -> None:
        created = int(created or (noon - 60000))
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
            "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, sid, cday, kind, ticket_id, "workbuddy", "小布", status,
             "旧提示", reply, error, created, created))
        conn.commit()

    calls: list[dict] = []

    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        calls.append({"session_id": session_id, "lane": lane, "internal": internal, "content": content[:200]})
        return {"ok": True, "reply": "小布：先记下来，别急着做。", "reply_text": "小布：先记下来，别急着做。"}

    orig_reply = lead_mod.generate_reply
    lead_mod.generate_reply = fake_reply
    try:
        # ---------- E1 自动补问跳过已失败旧票，改问更新的已收下小票 ----------
        sid_e1 = "sid_k329_e1"
        new_session(sid_e1, noon - 3600 * 1000)
        add_ticket("tk_e1_old", sid_e1, day_prev, updated=noon - 2 * 3600 * 1000)
        add_chat("chat_e1_old_fail", sid_e1, day_prev, "note", "failed",
                 ticket_id="tk_e1_old", error="timeout", created=noon - 90 * 60 * 1000)
        add_ticket("tk_e1_new", sid_e1, day, updated=noon - 10 * 60 * 1000)
        n0 = len(calls)
        r_e1 = autonomy.chat_with_lead(sid_e1, manual=False, blocking=True, now_ms=noon, kind="")
        c_e1 = r_e1.get("chat") or {}
        old_e1 = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_e1_old'").fetchone()
        new_e1 = conn.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_e1_new'").fetchone()
        e1_ok = (
            r_e1.get("ok") is True and r_e1.get("kind") == "note"
            and c_e1.get("status") == "ok" and c_e1.get("ticket_id") == "tk_e1_new"
            and old_e1 is not None and int(old_e1["lead_sent_at"] or 0) == 0
            and new_e1 is not None and int(new_e1["lead_sent_at"] or 0) > 0
            and len(calls) == n0 + 1 and "我在翻今天的小票" in calls[-1]["content"]
        )
        ck("E1_auto_note_skips_tried_old_ticket_and_picks_newer", e1_ok, {
            "kind": r_e1.get("kind"), "chat": {k: c_e1.get(k) for k in ("status", "ticket_id", "reply")},
            "old_sent": int(old_e1["lead_sent_at"] or 0) if old_e1 else -1,
            "new_sent": int(new_e1["lead_sent_at"] or 0) if new_e1 else -1,
            "calls": len(calls) - n0,
        })

        # ---------- E2a 自动探索到每日上限，仍可在后台自动向总管补问已收下小票 ----------
        sid_e2a = "sid_k329_e2a"
        new_session(sid_e2a, noon - 3600 * 1000)
        for i in range(2):
            autonomy._insert_journal(conn, sid_e2a, day, "promise", f"约定：旧事{i}",
                                     f"翻到一条还没闭环的约定：「旧事{i}」。", "commitment", f"c_e2a_{i}",
                                     f"约定 c_e2a_{i}", noon - 50 * 60 * 1000 + i * 1000, origin="auto")
        add_ticket("tk_e2a", sid_e2a, day, updated=noon - 5 * 60 * 1000)
        r_e2a = autonomy.tick(sid_e2a, now_ms=noon, force=False, allow_lead=True)
        sent_e2a = wait_for(lambda: conn.execute(
            "SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_e2a'").fetchone()["lead_sent_at"])
        calls_e2a = [c for c in calls if "tk_e2a" in (c.get("content") or "") or "这张票(tk_e2a)" in (c.get("content") or "")]
        auto_cnt_e2a = autonomy._journal_count_today(conn, sid_e2a, day, origin="auto")
        chat_e2a = r_e2a.get("chat") or {}
        e2a_ok = (
            r_e2a.get("ok") is True and r_e2a.get("skipped") == "daily_cap"
            and r_e2a.get("created") is None
            and chat_e2a.get("ok") is True and chat_e2a.get("kind") == "note" and chat_e2a.get("queued") is True
            and int(sent_e2a or 0) > 0 and auto_cnt_e2a == 2
            and len(calls_e2a) >= 1 and calls_e2a[-1]["lane"] == "autonomy" and calls_e2a[-1]["internal"] is True
        )
        ck("E2a_tick_daily_cap_still_asks_lead_for_accepted_ticket", e2a_ok, {
            "skipped": r_e2a.get("skipped"), "created": r_e2a.get("created"),
            "chat": {k: chat_e2a.get(k) for k in ("ok", "kind", "queued", "chat_id")},
            "lead_sent_at": int(sent_e2a or 0), "auto_journal": auto_cnt_e2a, "calls": len(calls_e2a),
        })

        # ---------- E2b 自动探索冷却中，仍可后台自动补问已收下小票 ----------
        sid_e2b = "sid_k329_e2b"
        new_session(sid_e2b, noon - 3600 * 1000)
        autonomy._insert_journal(conn, sid_e2b, day, "idea", "一个想法：把照片归档",
                                 "手帐里还躺着个想法：把照片归档。", "thought", "th_e2b",
                                 "想法 th_e2b", noon - 5 * 60 * 1000, origin="auto")
        add_ticket("tk_e2b", sid_e2b, day, updated=noon - 2 * 60 * 1000)
        r_e2b = autonomy.tick(sid_e2b, now_ms=noon, force=False, allow_lead=True)
        sent_e2b = wait_for(lambda: conn.execute(
            "SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_e2b'").fetchone()["lead_sent_at"])
        chat_e2b = r_e2b.get("chat") or {}
        auto_cnt_e2b = autonomy._journal_count_today(conn, sid_e2b, day, origin="auto")
        e2b_ok = (
            r_e2b.get("skipped") == "cooldown" and r_e2b.get("created") is None
            and chat_e2b.get("ok") is True and chat_e2b.get("kind") == "note" and chat_e2b.get("queued") is True
            and int(sent_e2b or 0) > 0 and auto_cnt_e2b == 1
        )
        ck("E2b_tick_cooldown_still_asks_lead_for_accepted_ticket", e2b_ok, {
            "skipped": r_e2b.get("skipped"), "created": r_e2b.get("created"),
            "chat": {k: chat_e2b.get(k) for k in ("ok", "kind", "queued", "chat_id")},
            "lead_sent_at": int(sent_e2b or 0), "auto_journal": auto_cnt_e2b,
        })

        # ---------- E3 当前小票的请教记录不被后续闲聊挤出 overview ----------
        sid_e3 = "sid_k329_e3"
        new_session(sid_e3, noon - 3600 * 1000)
        add_ticket("tk_e3", sid_e3, day, updated=noon - 10 * 60 * 1000)
        add_chat("chat_e3_note", sid_e3, day, "note", "failed", ticket_id="tk_e3",
                 error="timeout", created=noon - 8 * 60 * 1000)
        for i in range(5):
            add_chat(f"chat_e3_fill{i}", sid_e3, day, "chat", "ok",
                     reply=f"小布：闲聊{i}", created=noon - 7 * 60 * 1000 + i * 1000)
        ov_e3 = autonomy.overview(sid_e3, now_ms=noon)
        tc_e3 = ov_e3.get("ticket_chat")
        ids_e3 = [c.get("id") for c in (ov_e3.get("lead_chats") or [])]
        e3_ok = (
            isinstance(tc_e3, dict) and tc_e3.get("id") == "chat_e3_note"
            and tc_e3.get("ticket_id") == "tk_e3" and tc_e3.get("status") == "failed"
            and tc_e3.get("error") == "timeout"
            and len(ids_e3) == 4 and "chat_e3_note" not in ids_e3
        )
        ck("E3_overview_keeps_current_ticket_chat_outside_recent4", e3_ok, {
            "ticket_chat": {k: (tc_e3 or {}).get(k) for k in ("id", "ticket_id", "status", "error")}
            if isinstance(tc_e3, dict) else None,
            "recent_ids": ids_e3,
        })

        # ---------- E4 没素材且自身状态已记过：跳过原因应为 already_seen ----------
        sid_e4 = "sid_k329_e4"
        new_session(sid_e4, noon - 3600 * 1000)
        r_e4a = autonomy.tick(sid_e4, now_ms=noon, force=True, allow_lead=False)
        r_e4b = autonomy.tick(sid_e4, now_ms=noon + 1000, force=True, allow_lead=False)
        e4_ok = (
            (r_e4a.get("created") or {}).get("kind") == "observe"
            and r_e4b.get("created") is None and r_e4b.get("skipped") == "already_seen"
        )
        ck("E4_self_observe_repeat_reports_already_seen", e4_ok, {
            "first": {"kind": (r_e4a.get("created") or {}).get("kind"), "skipped": r_e4a.get("skipped")},
            "second": {"created": r_e4b.get("created"), "skipped": r_e4b.get("skipped")},
        })

        # ---------- E5 只有已失败旧票时，自动路径退回普通闲聊闸门而不是卡在 ticket_already_tried ----------
        sid_e5 = "sid_k329_e5"
        new_session(sid_e5, noon - 3600 * 1000)
        add_ticket("tk_e5", sid_e5, day_prev, updated=noon - 2 * 3600 * 1000)
        add_chat("chat_e5_fail", sid_e5, day_prev, "note", "failed", ticket_id="tk_e5",
                 error="timeout", created=noon - 90 * 60 * 1000)
        n5 = len(calls)
        s.set("assistant.autonomy_lead_chat", "0")
        try:
            r_e5 = autonomy.chat_with_lead(sid_e5, manual=False, blocking=True, now_ms=noon, kind="")
        finally:
            s.set("assistant.autonomy_lead_chat", "1")
        e5_ok = (
            r_e5.get("ok") is True and r_e5.get("skipped") == "lead_chat_disabled"
            and len(calls) == n5
        )
        ck("E5_auto_falls_back_to_chat_when_only_tried_ticket", e5_ok, {
            "result": r_e5, "calls": len(calls) - n5,
        })
    finally:
        lead_mod.generate_reply = orig_reply

    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k329_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())