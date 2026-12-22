# -*- coding: utf-8 -*-
"""K634 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k634_audit_fixes.py
输出：eval/autonomy/k634_audit_fixes.json
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k634-test-"))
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

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:320] if detail != "" else ""), flush=True)


def main() -> int:
    from app import db, settings_store
    from app.assistant import acp_client as acp_mod
    from app.assistant import hub_bridge
    from app.assistant import lead
    from app.assistant import setup_wizard
    from app.assistant import task_memory
    from app.api import assistant as assistant_api
    from app.core import backup as backup_mod
    from app.core import curiosity_walk as cw
    from app.core import forgiving_absence as fa
    from app.core import gentle_reminders as gr
    from app.core import micro_goals as mg
    from app.core import report as report_mod
    from app.core import world_state as ws
    from app.safety import foreground as foreground_mod
    from app.tasks import presence_state as ps
    from app.api import features as features_api
    from app.core import context_etiquette as eti
    from app.core import quiet_spell as qs

    db.get_root_conn()
    conn = db.get_conn()

    # 清理提醒/专注/礼仪状态，避免机器当前前台窗口影响测试
    for k, v in {
        "ui.focus_auto": "0", "ui.focus_until": "0", "ui.focus_manual": "0",
        "proactive.quiet_respect": "0", "etiquette.enabled": "0", "etiquette.rules": "",
        "guardian.paused": "0", "grace.away": "", "assistant.enabled": "0",
        "assistant.setup.armed": "", "assistant.setup.attached": "",
        "ui.micro_life_nudge_at": "0",
        "backup.keep_recent": "10", "backup.keep_days": "7", "backup.prune_min": "30",
    }.items():
        settings_store.set(k, v)
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            settings_store.set(f"reminder.{k}_{suf}", "0")
    fa.reset_for_test()

    # ============================================================
    # R01 acp_client._decide_permission：拒绝态无 reject 选项时不得误选 options[0] 放行
    # ============================================================
    c1 = acp_mod.AcpClient("node", str(TMP))
    allowed1, chosen1, ev1 = c1._decide_permission({
        "toolCall": {"toolCallId": "t1", "title": "run some shell", "kind": "execute"},
        "options": [{"optionId": "allow-only", "kind": "allow_once"}],
    })
    allowed1b, chosen1b, _ = c1._decide_permission({
        "toolCall": {"toolCallId": "t2", "title": "run some shell"},
        "options": [{"optionId": "rej-1", "kind": "reject_once"}],
    })
    c1.allowed_tool_names = ["workbench_hub / list_workbenches"]
    allowed1c, chosen1c, _ = c1._decide_permission({
        "toolCall": {"toolCallId": "t3", "title": "workbench_hub / list_workbenches"},
        "options": [{"optionId": "allow-1", "kind": "allow_once"}],
    })
    ck("R01_acp_denied_no_allow_fallback",
       allowed1 is False and chosen1 == "" and ev1.get("allowed") is False
       and allowed1b is False and chosen1b == "rej-1"
       and allowed1c is True and chosen1c == "allow-1",
       {"deny_allow_only": [allowed1, chosen1, ev1], "deny_reject": [allowed1b, chosen1b],
        "allow_known": [allowed1c, chosen1c]})

    # ============================================================
    # R02 acp_client.permission_events：跨 prompt / session load 累积不清理
    # ============================================================
    c2 = acp_mod.AcpClient("node", str(TMP))

    def fake_req2(method, params, timeout=None):
        if method == "session/load":
            c2._texts.extend(["旧历史"])
            return {}
        c2._texts.append("好的")
        c2.permission_events.append({"title": "fresh", "allowed": True})
        return {"stopReason": "end_turn"}

    c2._request = fake_req2
    c2.permission_events.append({"title": "stale", "allowed": False})
    out2 = c2.prompt("s2", "hi")
    c2.permission_events.append({"title": "stale2", "allowed": False})
    c2.load_session("s2", [])
    ck("R02_acp_permission_events_scoped_to_prompt",
       out2["permission_events"] == [{"title": "fresh", "allowed": True}]
       and c2.permission_events == [],
       {"prompt": out2["permission_events"], "after_load": c2.permission_events})

    # ============================================================
    # R03 setup_wizard.complete：成功后旧 nonce 未失效，可重放
    # ============================================================
    orig_probe = setup_wizard._probe_login
    orig_avail = setup_wizard.lead_mod.check_available
    try:
        setup_wizard._probe_login = lambda which: {"state": "ok", "ok": True, "detail": "ok", "checked_at": time.time()}
        setup_wizard.lead_mod.check_available = lambda which="": {"ok": True, "missing": []}
        setup_wizard._set_internal(setup_wizard._NONCE_PREFIX + "workbuddy", "nonce-ok-1")
        r3a = setup_wizard.complete("workbuddy", "nonce-ok-1")
        r3b = setup_wizard.complete("workbuddy", "nonce-ok-1")
        setup_wizard._set_internal(setup_wizard._NONCE_PREFIX + "workbuddy", "")
    finally:
        setup_wizard._probe_login = orig_probe
        setup_wizard.lead_mod.check_available = orig_avail
    ck("R03_setup_nonce_single_use",
       r3a.get("verified") is True and r3b.get("verified") is False
       and r3b.get("error") == "nonce_mismatch"
       and setup_wizard._get_internal(setup_wizard._NONCE_PREFIX + "workbuddy", "") == "",
       {"first": r3a, "second": r3b})

    # ============================================================
    # R04 setup_wizard._probe_login：WorkBuddy 未登录/错误 JSON 且退出码 0 被当成登录有效
    # ============================================================
    orig_avail = lead.check_available
    orig_env = lead.build_cli_env
    orig_ws = lead.workspace_path
    orig_node = lead.node_exe
    orig_entry = lead.workbuddy_entry
    _ws4 = TMP / "k634_ws"
    _ws4.mkdir(parents=True, exist_ok=True)
    try:
        lead.check_available = lambda which="": {"ok": True, "missing": []}
        lead.build_cli_env = lambda: {}
        lead.workspace_path = lambda: _ws4
        lead.node_exe = lambda: "node.exe"
        lead.workbuddy_entry = lambda: "wb.js"
        outs4 = [
            "Not logged in. Please sign in.",
            json.dumps({"type": "result", "is_error": True, "result": "auth failed"}, ensure_ascii=False),
        ]
        res4 = []
        for txt in outs4:
            with mock.patch.object(setup_wizard.subprocess, "run",
                                   return_value=types.SimpleNamespace(returncode=0, stdout=txt, stderr="")):
                res4.append(setup_wizard._probe_login("workbuddy"))
        with mock.patch.object(setup_wizard.subprocess, "run",
                               return_value=types.SimpleNamespace(returncode=0,
                                                                  stdout="429 rate limit exceeded", stderr="")):
            res4_limit = setup_wizard._probe_login("workbuddy")
    finally:
        lead.check_available = orig_avail
        lead.build_cli_env = orig_env
        lead.workspace_path = orig_ws
        lead.node_exe = orig_node
        lead.workbuddy_entry = orig_entry
    ck("R04_workbuddy_probe_rejects_logged_out_zero_exit",
       all(x.get("ok") is False and x.get("state") == "failed" for x in res4)
       and res4_limit.get("ok") is True,
       {"fails": res4, "limit_ok": res4_limit})

    # ============================================================
    # R05 hub_bridge._mark_worker_failed：SQL 异常时连接未关闭/未回滚
    # ============================================================
    class FakeHubConn5:
        def __init__(self):
            self.closed = False
            self.rolled = False
            self.committed = False

        def execute(self, sql, args=()):
            if str(sql).lstrip().upper().startswith("UPDATE"):
                raise RuntimeError("database is locked")
            return types.SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled = True

        def close(self):
            self.closed = True

    f5 = FakeHubConn5()
    with mock.patch.object(hub_bridge.sqlite3, "connect", return_value=f5), \
            mock.patch.object(hub_bridge, "_refresh_boards", lambda: None):
        hub_bridge._mark_worker_failed(str(TMP / "fake_hub.db"), "task-1", "boom")
    ck("R05_hub_mark_failed_closes_and_rolls_back",
       f5.closed is True and f5.rolled is True and f5.committed is False,
       {"closed": f5.closed, "rolled": f5.rolled, "committed": f5.committed})

    # ============================================================
    # R06 hub_bridge.fetch_events_after：limit 负数/0 未收敛（LIMIT -1 全量、0 无结果）
    # ============================================================
    hubdb6 = TMP / "k634_hub_events.db"
    c6 = sqlite3.connect(str(hubdb6))
    c6.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, cwd TEXT, "
               "status TEXT, requires_approval INTEGER)")
    c6.execute("CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, "
               "type TEXT, detail TEXT, at INTEGER)")
    c6.execute("INSERT INTO tasks(id,platform,prompt,cwd,status,requires_approval) "
               "VALUES('t1','x','p','c','done',0)")
    c6.executemany("INSERT INTO events(task_id,type,detail,at) VALUES('t1','x',?,?)",
                   [(f"d{i}", 1000 + i) for i in range(505)])
    c6.commit()
    c6.close()
    with mock.patch.object(hub_bridge, "_db_path", lambda: hubdb6):
        e_neg = hub_bridge.fetch_events_after(0, -1)
        e_zero = hub_bridge.fetch_events_after(0, 0)
        e_big = hub_bridge.fetch_events_after(0, 99999)
        e_after = hub_bridge.fetch_events_after(500, 10)
    ck("R06_hub_events_limit_clamped",
       len(e_neg) == 1 and len(e_zero) == 1 and len(e_big) == 500
       and e_neg[0].get("event_id") == 1 and len(e_after) == 5 and e_after[0].get("event_id") == 501,
       {"neg": len(e_neg), "zero": len(e_zero), "big": len(e_big), "after": len(e_after)})

    # ============================================================
    # R07 assistant events：重放 ID 大于当前最大 ID 时永不推进（库重建/清空场景）
    # ============================================================
    sid7 = [assistant_api._resolve_start_id(None, 42),
            assistant_api._resolve_start_id(10, 42),
            assistant_api._resolve_start_id(500, 10),
            assistant_api._resolve_start_id(500, 0)]
    ck("R07_assistant_stale_replay_id_clamped",
       sid7 == [42, 10, 10, 0],
       {"cases": sid7})

    # ============================================================
    # R08 lead.set_remote_session：LIKE 前缀通配符误删别的会话映射
    # ============================================================
    lead.set_remote_session("axb", "workbuddy", "remote-other")
    lead.set_remote_session("a_b", "workbuddy", "remote-target")
    lead.set_remote_session("p123x", "workbuddy", "remote-pct-other")
    lead.set_remote_session("p%x", "workbuddy", "remote-pct-target")
    ck("R08_lead_session_prefix_no_like_wildcard",
       lead.get_remote_session("axb", "workbuddy") == "remote-other"
       and lead.get_remote_session("a_b", "workbuddy") == "remote-target"
       and lead.get_remote_session("p123x", "workbuddy") == "remote-pct-other"
       and lead.get_remote_session("p%x", "workbuddy") == "remote-pct-target",
       {"axb": lead.get_remote_session("axb", "workbuddy"),
        "a_b": lead.get_remote_session("a_b", "workbuddy"),
        "p123x": lead.get_remote_session("p123x", "workbuddy"),
        "p%x": lead.get_remote_session("p%x", "workbuddy")})

    # ============================================================
    # R09 lead.set_remote_session：INSERT 失败时未回滚 DELETE 事务
    # ============================================================
    class FakeLeadConn9:
        def __init__(self):
            self.rolled = False
            self.committed = False

        def execute(self, sql, args=()):
            s = str(sql).lstrip().upper()
            if s.startswith("INSERT"):
                raise RuntimeError("constraint failed")
            return types.SimpleNamespace(fetchone=lambda: None)

        def rollback(self):
            self.rolled = True

        def commit(self):
            self.committed = True

    f9 = FakeLeadConn9()
    orig_get_conn = lead.db.get_conn
    try:
        lead.db.get_conn = lambda: f9
        lead.set_remote_session("rk9", "workbuddy", "remote-9")
    finally:
        lead.db.get_conn = orig_get_conn
    ck("R09_lead_set_session_rolls_back_on_failure",
       f9.rolled is True and f9.committed is False,
       {"rolled": f9.rolled, "committed": f9.committed})

    # ============================================================
    # R10 lead._parse_cli_result：result 为 null 时回复变成字符串 "None"
    # ============================================================
    p10 = lead._parse_cli_result(
        json.dumps({"type": "result", "subtype": "success", "session_id": "s10",
                    "result": None, "is_error": False}), "", 0)
    p10b = lead._parse_cli_result(
        json.dumps({"type": "result", "subtype": "success", "session_id": "s10b",
                    "result": {"content": None}, "is_error": False}), "", 0)
    ck("R10_lead_parse_null_result_not_None_string",
       p10["reply"] == "" and p10b["reply"] == "" and p10["session_id"] == "s10",
       {"null": p10, "content_null": p10b})

    # ============================================================
    # R11 forgiving_absence ↔ gentle_reminders：ABBA 锁倒置死锁
    # ============================================================
    t11 = 1893456000000  # 2030-01-01 08:00 +08
    fa.reset_for_test()
    box11: dict = {}
    done11 = threading.Event()

    def worker11():
        try:
            box11["start"] = fa.start(1, now_ms=t11)
        except Exception as exc:  # noqa: BLE001
            box11["err"] = repr(exc)
        finally:
            done11.set()

    with gr.LOCK:
        th11 = threading.Thread(target=worker11, daemon=True)
        th11.start()
        time.sleep(0.30)  # 让 start 线程持/等锁进入关键路径
        bbox11: dict = {}
        tb11 = threading.Thread(
            target=lambda: bbox11.update(brief=fa.brief(now_ms=t11 + 1000)), daemon=True)
        tb11.start()
        tb11.join(timeout=1.5)
        deadlocked11 = tb11.is_alive()
    th11.join(timeout=2.0)
    done11.wait(timeout=2.0)
    fa.reset_for_test()
    ck("R11_grace_reminders_no_lock_inversion_deadlock",
       (not deadlocked11) and ("err" not in box11) and done11.is_set()
       and box11.get("start", {}).get("active") is True
       and bbox11.get("brief", {}).get("active") is True,
       {"deadlocked": deadlocked11, "box": {k: v for k, v in box11.items() if k != "start"},
        "brief": bbox11})

    # ============================================================
    # R12 gentle_reminders.snooze：未到点/未挂起时错误地提前造出 pending
    # ============================================================
    t12 = 1893542400000  # 2030-01-02 08:00 +08
    gr.reset_for_grace(now_ms=t12)
    for k in gr.KINDS:
        settings_store.set(f"reminder.{k}_on", "0")
    settings_store.set("reminder.water_on", "1")
    settings_store.set("reminder.water_minutes", "60")
    settings_store.set("reminder.water_pending", "0")
    settings_store.set("reminder.water_snooze_until", "0")
    settings_store.set("reminder.water_next_at", str(t12 + 60 * 60000))
    sn12 = gr.snooze("water", 10, now_ms=t12)
    st12_early = gr.status(now_ms=t12 + 10 * 60000 + 1)
    # 已 pending 的正常 snooze 仍工作
    settings_store.set("reminder.water_pending", "1")
    settings_store.set("reminder.water_next_at", str(t12))
    settings_store.set("reminder.water_snooze_until", "0")
    sn12b = gr.snooze("water", 10, now_ms=t12 + 60 * 60000 + 1)
    item12 = [x for x in sn12.get("items", []) if x.get("kind") == "water"][0]
    item12b = [x for x in st12_early.get("items", []) if x.get("kind") == "water"][0]
    ck("R12_snooze_requires_existing_pending",
       item12.get("pending") is False and int(item12.get("snooze_until") or 0) == 0
       and st12_early.get("reminders") == []
       and item12b.get("pending") is False
       and int(item12b.get("next_at") or 0) == t12 + 60 * 60000
       and any(x.get("suppressed") == "snoozed"
               for x in sn12b.get("items", []) if x.get("kind") == "water"),
       {"snap": item12, "early_status": item12b, "normal_snooze": sn12b.get("items", [])})

    # ============================================================
    # R13 world_state.choose_behavior：状态 0.0 被 or 默认值吞掉
    # ============================================================
    beh13 = ws.choose_behavior({"energy": 0.0, "valence": 0.0, "arousal": 0.0,
                                "social": 0.0, "rest": 0.0, "curiosity": 0.0})
    beh13b = ws.choose_behavior({})
    ck("R13_world_state_zero_values_preserved",
       beh13.get("action") == "rest" and beh13.get("expression") == "困倦"
       and beh13b.get("action") == "breathe",
       {"zero_state": beh13, "missing_state": beh13b})

    # ============================================================
    # R14 micro_goals.advance / nudge：精力 0.0 被当成 0.78 仍推进目标
    # ============================================================
    t14 = 1893628800000  # 2030-01-03 08:00 +08
    ws.ensure_state(conn, t14)
    mg.ensure_day(conn, t14)
    rows14_before = mg.goal_rows(conn, mg.day_key(t14))
    adv14 = mg.advance(conn, t14, state={"energy": 0.0, "rest": 0.0})
    rows14_after = mg.goal_rows(conn, mg.day_key(t14))
    prog14_after = sum(int(r.get("progress_ticks") or 0) for r in rows14_after)
    t14b = 1893715200000  # 2030-01-04 08:00 +08
    ws.ensure_state(conn, t14b)
    mg.ensure_day(conn, t14b)
    ws.apply_delta(conn, {"energy": -1.0}, cause_event_id="k634:zero_energy", at_ms=t14b)
    energy14 = float(ws.ensure_state(conn, t14b).get("energy") or 0.0)
    settings_store.set(mg.NUDGE_KEY, "0")
    nud14 = mg.nudge(conn, t14b)
    ck("R14_micro_goals_zero_energy_blocks_progress",
       len(rows14_before) > 0 and prog14_after == 0 and adv14.get("done") == 0
       and abs(energy14) < 1e-9 and nud14.get("nudged") is False
       and nud14.get("reason") == "tired"
       and int(float(settings_store.get(mg.NUDGE_KEY, "0") or 0)) == 0,
       {"before": len(rows14_before), "progress": prog14_after, "adv": adv14,
        "energy": energy14, "nudge": nud14})

    # ============================================================
    # R15 curiosity_walk.walk：精力 0.0 被当成 0.78 绕过 tired 门禁
    # ============================================================
    t15 = 1893801600000  # 2030-01-05 08:00 +08
    settings_store.set(cw.WALK_KEY, "0")
    fake_st15 = {"energy": 0.0, "rest": 0.0, "curiosity": 0.0, "competence": 0.0,
                 "autonomy": 0.0, "mood_label": "calm"}
    orig_es = ws.ensure_state
    orig_ad = ws.apply_delta
    try:
        ws.ensure_state = lambda c=None, n=None: dict(fake_st15)
        ws.apply_delta = lambda *a, **k: {}
        w15 = cw.walk(conn, t15)
    finally:
        ws.ensure_state = orig_es
        ws.apply_delta = orig_ad
    res15 = w15.get("result") or {}
    ck("R15_curiosity_walk_zero_energy_tired",
       res15.get("walked") is False and res15.get("reason") == "tired"
       and w15.get("snapshot", {}).get("mood", {}).get("energy") == 0.0,
       {"result": res15, "mood": w15.get("snapshot", {}).get("mood")})

    # ============================================================
    # R16 presence_state.snapshot：场合礼仪导致的安静被标成「全屏」
    # ============================================================
    t16_wall = time.struct_time((2026, 12, 22, 14, 0, 0, 1, 356, 0))
    orig_localtime = ps.time.localtime
    orig_idle = ps.idle_seconds
    try:
        ps.reset_for_test()
        ps.time.localtime = lambda *a: t16_wall
        ps.idle_seconds = lambda: 0.0
        with mock.patch.object(features_api, "focus_session_status", lambda: None), \
                mock.patch.object(features_api, "manual_focus_on", lambda: False), \
                mock.patch.object(foreground_mod, "fullscreen_active", lambda: False), \
                mock.patch.object(eti, "quiet_reason", lambda *a, **k: "etiquette_meeting"), \
                mock.patch.object(fa, "brief", lambda *a, **k: {"active": False, "until_text": ""}), \
                mock.patch.object(qs, "brief", lambda *a, **k: {"active": False, "until_text": ""}):
            st16 = ps.snapshot()
    finally:
        ps.time.localtime = orig_localtime
        ps.idle_seconds = orig_idle
        ps.reset_for_test()
    ck("R16_presence_etiquette_quiet_label",
       st16.get("state") == "quiet" and st16.get("label") == "安静中（开会）"
       and st16.get("greet") is False,
       {"state": st16.get("state"), "label": st16.get("label"), "greet": st16.get("greet")})

    # ============================================================
    # R17 report.build_report：月报/年报标题与隐私说明仍写「周报」
    # ============================================================
    r17m = report_mod.build_report("month", 0)
    r17y = report_mod.build_report("year", 0)
    r17w = report_mod.build_report("week", 0)
    ck("R17_report_period_title_kind",
       "月报" in r17m.get("title", "") and "周报" not in r17m.get("title", "")
       and "月报" in r17m.get("privacy_note", "")
       and "年报" in r17y.get("title", "") and "周报" not in r17y.get("title", "")
       and "年报" in r17y.get("privacy_note", "")
       and r17w.get("title", "").endswith("周报")
       and r17m.get("copy_text", "").splitlines()[0] == r17m.get("title"),
       {"month": [r17m.get("title"), r17m.get("privacy_note")],
        "year": [r17y.get("title"), r17y.get("privacy_note")],
        "week": r17w.get("title")})

    # ============================================================
    # R18 backup.snapshot_data：同一秒内重复快照写到同一目录，覆盖旧快照
    # ============================================================
    orig_data_dir, orig_db_path = app_cfg.data_dir, app_cfg.db_path
    bk_case = TMP / "k634_backup_case"
    bk_data = bk_case / "data"
    bk_data.mkdir(parents=True, exist_ok=True)
    bk_live_db = bk_data / "deskpet.db"
    app_cfg.data_dir = bk_data
    app_cfg.db_path = bk_live_db

    def write_marker(path: Path, val: str) -> None:
        c = sqlite3.connect(str(path))
        c.execute("CREATE TABLE IF NOT EXISTS marker(v TEXT)")
        c.execute("DELETE FROM marker")
        c.execute("INSERT INTO marker(v) VALUES(?)", (val,))
        c.commit()
        c.close()

    def read_marker(path: Path) -> str:
        c = sqlite3.connect(str(path))
        try:
            return str(c.execute("SELECT v FROM marker LIMIT 1").fetchone()[0])
        finally:
            c.close()

    try:
        write_marker(bk_live_db, "first")
        with mock.patch.object(backup_mod.time, "strftime", lambda *a: "20261222_120000"):
            s18a = Path(backup_mod.snapshot_data("dupfixed"))
            write_marker(bk_live_db, "second")
            s18b = Path(backup_mod.snapshot_data("dupfixed"))
        m18a = read_marker(s18a / "deskpet.db")
        m18b = read_marker(s18b / "deskpet.db")
        snap_re_ok = bool(backup_mod._SNAP_RE.match(s18b.name))
        pa18 = backup_mod.prune_all(dry_run=True, root=bk_case / "backup")
    finally:
        app_cfg.data_dir, app_cfg.db_path = orig_data_dir, orig_db_path
    ck("R18_backup_same_second_snapshot_unique",
       s18a != s18b and s18a.is_dir() and s18b.is_dir()
       and m18a == "first" and m18b == "second" and snap_re_ok
       and "dupfixed" in pa18,
       {"a": s18a.name, "b": s18b.name, "markers": [m18a, m18b],
        "regex_ok": snap_re_ok, "prune_all_keys": list(pa18)})

    # ============================================================
    # R19 backup.prune：rmtree 失败仍计数 deleted/freed，虚报已清理
    # ============================================================
    root19 = TMP / "k634_backup_prune"
    root19.mkdir(parents=True, exist_ok=True)
    for i in range(35):
        d = root19 / f"rfix_202612{(i % 28) + 1:02d}_{i:06d}"
        d.mkdir()
        (d / "f.bin").write_bytes(b"x" * 10)
        ts = 1766000000 + i * 10
        os.utime(d, (ts, ts))
    with mock.patch("shutil.rmtree", lambda *a, **k: None):
        pr19 = backup_mod.prune("rfix", dry_run=False, root=root19)
    remain19 = len([d for d in root19.iterdir() if d.is_dir()])
    ck("R19_backup_prune_failed_rmtree_not_counted_deleted",
       pr19.get("deleted") == 0 and pr19.get("freed") == 0
       and pr19.get("failed") == 25 and remain19 == 35,
       {"prune": pr19, "remain": remain19})

    # ============================================================
    # R20 task_memory.sync_task_ledger：部分插入失败未回滚且无串行锁
    # ============================================================
    class FakeTaskConn20:
        def __init__(self):
            self.inserts = 0
            self.locked_flags: list[bool] = []
            self.rolled = False
            self.committed = False

        def execute(self, sql, args=()):
            s = str(sql).lstrip().upper()
            if s.startswith("INSERT"):
                self.inserts += 1
                self.locked_flags.append(bool(db._lock._is_owned()))
                if self.inserts == 2:
                    raise RuntimeError("disk full")
            return types.SimpleNamespace(fetchone=lambda: None)

        def exec_driver_sql(self, *a, **k):
            return types.SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled = True

    f20 = FakeTaskConn20()
    rows20 = [
        {"thread_id": "th1", "platform": "x", "title": "任务一", "status": "working",
         "status_label": "", "created_at": 1000, "updated_at": 2000},
        {"thread_id": "th2", "platform": "x", "title": "任务二", "status": "done",
         "status_label": "", "created_at": 1000, "updated_at": 2000},
    ]
    orig_task_rows = hub_bridge.task_board_rows
    orig_db_get_conn = db.get_conn
    try:
        hub_bridge.task_board_rows = lambda *a, **k: rows20
        db.get_conn = lambda: f20
        res20 = task_memory.sync_task_ledger()
    finally:
        hub_bridge.task_board_rows = orig_task_rows
        db.get_conn = orig_db_get_conn
    ck("R20_task_ledger_sync_locked_and_rollback",
       res20 == 0 and f20.inserts == 2 and f20.rolled is True
       and f20.committed is False and f20.locked_flags == [True, True],
       {"res": res20, "inserts": f20.inserts, "locked": f20.locked_flags,
        "rolled": f20.rolled, "committed": f20.committed})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k634_audit_fixes", "passed": passed, "total": total,
           "all_ok": passed == total, "results": RESULTS}
    ev = ROOT / "eval" / "autonomy" / "k634_audit_fixes.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} PASS -> {ev}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())