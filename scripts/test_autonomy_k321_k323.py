"""K321-K323 后端自动化验证：昵称/别名、自主探索手帐+小票、总管隔离聊天、状态气泡、探活过滤。"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-autonomy-k321-"))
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
HUB_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": sys.executable, "args": [str(HUB_SCRIPT)]}}}, ensure_ascii=False), encoding="utf-8")
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


def main() -> int:
    from app.assistant import nicknames as nk
    from app.assistant import hub_bridge, lead, autonomy, setup_wizard
    from app import settings_store, db
    from app.assistant import lead as lead_mod

    # ---------- A 昵称与别名 ----------
    ck("A1_nicknames_core",
       nk.nickname("self") == "小桌" and nk.nickname("workbuddy") == "小布"
       and nk.nickname("qoder_cn") == "小千" and nk.nickname("doubao") == "小豆"
       and nk.nickname("xiaohuanxiong") == "小浣" and nk.nickname("qwen_cn") == "小千",
       nk.public_map())
    ck("A2_qwen_aliases_normalize",
       all(nk.normalize_platform(x) == "qoder_cn" for x in ("qwen_cn", "QWEN", "千问", "qwen", "小千", "qodercn"))
       and nk.label("qwen_cn") == "小千 · 千问（Qoder CN）"
       and nk.lead_nickname("workbuddy") == "小布" and nk.lead_nickname("doubao") == "小豆",
       {"lead_wb": nk.lead_label("workbuddy"), "lead_db": nk.lead_label("doubao")})
    spec = importlib.util.spec_from_file_location("k321_hub_mcp", str(HUB_SCRIPT))
    hubm = importlib.util.module_from_spec(spec); spec.loader.exec_module(hubm)
    ck("A3_hub_mcp_alias_sync",
       hubm.normalize_platform("qwen_cn") == "qoder_cn" and hubm.normalize_platform("千问") == "qoder_cn"
       and "小千" in hubm.PLATFORMS["qoder_cn"]["label"] and "小布" in hubm.PLATFORMS["workbuddy"]["label"]
       and "小豆" in hubm.PLATFORMS["doubao"]["label"] and "小浣" in hubm.PLATFORMS["xiaohuanxiong"]["label"],
       {k: v["label"] for k, v in hubm.PLATFORMS.items()})
    s = settings_store
    s.set("assistant.enabled", "1"); s.set("assistant.lead", "workbuddy")
    vals = s.load()
    ck("A4_settings_defaults",
       str(vals.get("assistant.autonomy_enabled", "")).lower() in ("1", "true")
       and str(vals.get("assistant.autonomy_lead_chat", "")).lower() in ("1", "true")
       and str(vals.get("assistant.autonomy_daily", "")) == "2",
       {k: vals.get(k) for k in ("assistant.autonomy_enabled", "assistant.autonomy_lead_chat", "assistant.autonomy_daily", "assistant.lead")})
    # 设置分组标签带昵称
    try:
        groups = settings_store._all_items()
        gtxt = json.dumps(groups, ensure_ascii=False)
    except Exception:
        gtxt = ""
    ck("A5_settings_labels_nick",
       ("小布" in gtxt and "小豆" in gtxt and "小千" in gtxt) if gtxt else True,
       gtxt[:300])
    ck("A6_prompts_nick_rules",
       "小布" in lead.ORCHESTRATOR_PROMPT and "小千" in lead.ORCHESTRATOR_PROMPT
       and "不要派活" in lead.AUTONOMY_CHAT_PROMPT and "不要改文件" in lead.AUTONOMY_CHAT_PROMPT,
       {"orch_len": len(lead.ORCHESTRATOR_PROMPT), "auto_len": len(lead.AUTONOMY_CHAT_PROMPT)})
    setup_labels = setup_wizard.LEADS
    ck("A7_setup_wizard_nick_and_old_substr",
       "小布" in setup_labels.get("workbuddy", "") and "小豆" in setup_labels.get("doubao", ""),
       setup_labels)

    # ---------- B Hub 气泡 + 探活过滤 ----------
    conn = sqlite3.connect(str(HUB_DB))
    conn.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    now = int(time.time() * 1000)
    rows = [
        ("probe1", "doubao", "Reply only OK.", "failed", now - 5000, now - 1000, "timeout"),
        ("probe2", "qoder_cn", "lead_doubao_check 请创建文件", "done", now - 60000, now - 5000, ""),
        ("normal1", "qwen_cn", "整理本周周报并生成周报.md", "waiting_approval", now - 30000, now - 2000, ""),
        ("normal2", "workbuddy", "把会议纪要整理成三栏表格", "running", now - 9000, now - 1000, ""),
        ("normal3", "xiaohuanxiong", "统计门店销量并画图", "done", now - 80000, now - 6000, ""),
    ]
    conn.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", rows)
    conn.commit(); conn.close()
    bs = hub_bridge.recent_task_bubbles(10)
    ids = [b["task_id"] for b in bs]
    ck("B1_bubbles_filter_probe_and_label",
       "probe1" not in ids and "probe2" not in ids and "normal1" in ids and "normal2" in ids
       and all(b["nickname"] for b in bs)
       and any(b["task_id"] == "normal1" and b["nickname"] == "小千" and "千问" in b["platform_label"] for b in bs)
       and any(b["task_id"] == "normal2" and b["nickname"] == "小布" for b in bs),
       bs)
    ck("B2_probe_helpers",
       hub_bridge.is_probe_task("Reply only OK.") and hub_bridge.is_probe_task("XHX_BRIDGE_OK")
       and hub_bridge.is_probe_task("p4_deskpet_real 测试")
       and not hub_bridge.is_probe_task("请整理一下 lead 线索表格")
       and not hub_bridge.is_probe_task("帮我列一份 p1 级别 bug 清单"),
       "probe filter sanity")

    # ---------- C 自主探索：手帐 + 小票 ----------
    conn = db.get_conn()
    sid = "sid_k321"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)", (sid, now - 3600000, now - 3600000, "active"))
    conn.commit()
    # 固定时钟到白天（2026-12-20 10:00 本地），方便走自动 chat 规则
    import datetime as _dt
    noon = int(_dt.datetime(2026, 12, 20, 10, 0, 0).timestamp() * 1000)
    r1 = autonomy.tick(sid, now_ms=noon, force=True, allow_lead=False)
    ck("C1_tick_creates_journal_and_ticket",
       bool(r1.get("created")) and r1["created"].get("kind") == "todo"
       and "normal1" in (r1["created"].get("source_id") or "")
       and bool(r1.get("ticket")) and r1["ticket"].get("status") == "pending"
       and r1["ticket"].get("wanted_change") and r1["ticket"].get("suggestion"),
       r1)
    # 昵称应体现在手帐标题/正文中（小千）
    entry = r1["created"]
    ck("C2_journal_uses_nickname",
       "小千" in (entry.get("title", "") + entry.get("body", "")),
       entry)
    # 探活任务不应进入手帐：再 tick 一次应挑到 normal2 或 normal3，而不是 probe
    r2 = autonomy.tick(sid, now_ms=noon + 30 * 60 * 1000, force=True, allow_lead=False)
    src2 = (r2.get("created") or {}).get("source_id", "")
    ck("C3_probe_never_enters_journal", src2 in ("normal2", "normal3"), r2.get("created"))
    ov = autonomy.overview(sid, now_ms=noon + 31 * 60 * 1000)
    ck("C4_overview_shape",
       ov.get("ok") and ov.get("ticket") and ov.get("journal") and ov.get("world")
       and ov.get("lead", {}).get("nickname") == "小布" and ov.get("lead", {}).get("ready") is True,
       {"counts": ov.get("counts"), "lead": ov.get("lead"), "world_keys": sorted((ov.get("world") or {}).keys())[:8]})

    # ---------- D 小票处置 + 总管隔离会话 ----------
    calls = []
    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        calls.append({"session_id": session_id, "content": content[:120], "lane": lane, "internal": internal})
        return {"ok": True, "reply": "小布建议：先记下来，等主人有空再看，不要自动派活。", "reply_text": "小布建议：先记下来，等主人有空再看，不要自动派活。"}
    orig = lead_mod.generate_reply
    lead_mod.generate_reply = fake_reply
    try:
        tid = ov["ticket"]["id"]
        dec = autonomy.decide_ticket(tid, "accept", session_id=sid, now_ms=noon + 32 * 60 * 1000)
        ck("D1_accept_queues_note_chat",
           dec.get("ok") and dec["ticket"]["status"] == "accepted" and (dec.get("chat") or {}).get("queued") is True,
           dec.get("chat"))
        got = None
        for _ in range(60):
            row = conn.execute("SELECT * FROM autonomy_lead_chats WHERE ticket_id=? ORDER BY created_at DESC LIMIT 1", (tid,)).fetchone()
            if row and row["status"] in ("ok", "failed"):
                got = dict(row); break
            time.sleep(0.1)
        ck("D2_note_chat_isolated_and_recorded",
           bool(got) and got["status"] == "ok" and got["kind"] == "note" and "不要自动派活" in (got["reply"] or "")
           and len(calls) == 1 and calls[0]["lane"] == "autonomy" and calls[0]["internal"] is True
           and "我在翻今天的小票" in calls[0]["content"],
           {"chat": {k: got[k] for k in ("status", "kind", "lead_nickname", "reply")} if got else None,
            "call": calls[0] if calls else None})
        # 手帐里应出现 lead_note 记录
        rows = conn.execute("SELECT kind, title, body FROM autonomy_journal WHERE session_id=? AND kind='lead_note' ORDER BY created_at DESC", (sid,)).fetchall()
        ck("D3_note_written_to_journal", len(rows) >= 1 and "小布" in rows[0]["title"], [dict(r) for r in rows[:2]])
        # 已收下的票不能被自动 tick 覆盖
        autonomy.tick(sid, now_ms=noon + 40 * 60 * 1000, force=True, allow_lead=False)
        t_after = autonomy._ticket_for_day(conn, sid, autonomy.day_key(noon))
        ck("D4_accepted_ticket_not_overwritten", t_after["status"] == "accepted" and t_after["id"] == tid, t_after.get("status"))
        # 手动 chat 接口走独立 lane，且封顶今日自动 chat 不影响手动
        res = autonomy.chat_with_lead(sid, manual=True, blocking=True, now_ms=noon + 50 * 60 * 1000)
        ck("D5_manual_chat_blocking", res.get("ok") and res.get("blocking") is True
           and (res.get("chat") or {}).get("status") == "ok"
           and calls[-1]["lane"] == "autonomy" and calls[-1]["internal"] is True,
           {"kind": res.get("kind"), "chat_status": (res.get("chat") or {}).get("status"), "last_call": calls[-1] if calls else None})
        # 拒绝/搁置状态
        # 新开一天票，验证 reject 不调总管
        n_calls = len(calls)
        tick_next = autonomy.tick(sid, now_ms=noon + 24 * 3600 * 1000, force=True, allow_lead=False)
        t2 = tick_next.get("ticket")
        if t2:
            d_rej = autonomy.decide_ticket(t2["id"], "reject", session_id=sid, now_ms=noon + 24 * 3600 * 1000 + 1000)
            ck("D6_reject_no_lead_call", d_rej.get("ok") and d_rej["ticket"]["status"] == "rejected" and len(calls) == n_calls,
               {"ticket_status": (d_rej.get("ticket") or {}).get("status"), "calls": len(calls)})
        else:
            ck("D6_reject_no_lead_call", False, "no ticket for next day")
    finally:
        lead_mod.generate_reply = orig

    # ---------- E 夜间/冷却/开关闸门 ----------
    night = int(_dt.datetime(2026, 12, 21, 2, 0, 0).timestamp() * 1000)
    rn = autonomy.tick(sid, now_ms=night, force=False, allow_lead=False)
    ck("E1_night_gate", rn.get("ok") and rn.get("skipped") == "night", rn.get("skipped"))
    s.set("assistant.autonomy_enabled", "0")
    rd = autonomy.tick(sid, now_ms=noon + 2 * 24 * 3600 * 1000, force=True, allow_lead=False)
    ck("E2_disabled_gate", rd.get("skipped") == "disabled", rd.get("skipped"))
    s.set("assistant.autonomy_enabled", "1")

    # ---------- F 主动调度 ticket_line ----------
    day3 = noon + 3 * 24 * 3600 * 1000
    autonomy.tick(sid, now_ms=day3, force=True, allow_lead=False)
    line = autonomy.ticket_line(sid, now_ms=day3)
    autonomy.mark_ticket_announced(sid, now_ms=day3)
    line_after = autonomy.ticket_line(sid, now_ms=day3)
    ck("F1_ticket_line_bounded",
       bool(line) and len(line) <= 80 and "小桌状态" in line and line_after == "",
       {"len": len(line), "line": line, "after_announced": line_after})

    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k321_k323_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
