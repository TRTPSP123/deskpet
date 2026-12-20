"""K331 后端验证：工作台状态胶囊 + 轻提醒（喝水/起身）状态机与设置默认值。

运行：python scripts/test_k331_research.py
输出：eval/autonomy/k331_backend.json
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k331-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-ws"),
    "WORKBENCH_HUB_BOARD_DIR": str(TMP / "boards"),
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-ws"),
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:320] if detail != "" else ""), flush=True)


def main() -> int:
    from app import settings_store as s
    from app.assistant import hub_bridge
    from app.core import gentle_reminders as gr
    from app.api import features as feat

    # 测试环境：关掉全屏自动安静/深夜，时间用固定毫秒（白天）。
    s.set("ui.focus_auto", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("ui.focus_until", "0")
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            s.set(f"reminder.{k}_{suf}", "0")

    # ---------- A 设置 schema ----------
    schema = s.schema_payload()
    groups = {g["group"]: g for g in schema.get("groups", [])}
    g_rem = groups.get("轻提醒") or {}
    keys = [it.get("key") for it in g_rem.get("items", [])]
    vals = s.load()
    ck("A1_settings_schema_defaults",
       keys == ["reminder.water_on", "reminder.water_minutes", "reminder.stand_on", "reminder.stand_minutes"]
       and str(vals.get("reminder.water_on")).lower() in ("0", "false")
       and str(vals.get("reminder.stand_on")).lower() in ("0", "false")
       and str(vals.get("reminder.water_minutes")) == "60"
       and str(vals.get("reminder.stand_minutes")) == "60",
       {"keys": keys, "values": {k: vals.get(k) for k in keys}})
    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A2_routes_registered",
       {"/api/pet/work-status", "/api/pet/reminders/status",
        "/api/pet/reminders/ack", "/api/pet/reminders/snooze"}.issubset(paths),
       sorted(p for p in paths if "pet/" in p))

    # ---------- B 轻提醒状态机 ----------
    t0 = int(time.mktime((2026, 12, 20, 10, 0, 0, 0, 0, -1)) * 1000)
    d0 = gr.status(now_ms=t0)
    ck("B1_default_off_silent",
       d0.get("ok") and not d0["enabled"]["water"] and not d0["enabled"]["stand"]
       and d0["reminders"] == [] and all(it["next_at"] == 0 for it in d0["items"]),
       d0)

    s.set("reminder.water_on", "1")
    s.set("reminder.water_minutes", "60")
    st = gr.status(now_ms=t0)
    ck("B2_enable_sets_first_due_after_interval",
       st["enabled"]["water"] and st["reminders"] == [] and st["items"][0]["next_at"] == t0 + 60 * 60000,
       st["items"][0])
    st = gr.status(now_ms=t0 + 60 * 60000 - 1)
    before = st["reminders"] == []
    st = gr.status(now_ms=t0 + 60 * 60000)
    due = len(st["reminders"]) == 1 and st["reminders"][0]["kind"] == "water" \
        and st["reminders"][0]["cta"] == "喝过了" and "喝" in st["reminders"][0]["text"] \
        and st["reminders"][0]["done"]
    ck("B3_due_exactly_at_interval", before and due, st["reminders"])
    # 未点 ack 时反复轮询只给同一张，不刷屏；next_at 已推进到下一轮
    st2 = gr.status(now_ms=t0 + 60 * 60000 + 5000)
    ck("B4_due_does_not_stack",
       len(st2["reminders"]) == 1 and st2["items"][0]["next_at"] == t0 + 120 * 60000
       and st2["items"][0]["pending"] is True,
       st2["items"][0])

    # snooze 10 分钟：先收起，10 分钟后回来
    sn = gr.snooze("water", 10, now_ms=t0 + 60 * 60000 + 5000)
    st_sn = gr.status(now_ms=t0 + 60 * 60000 + 6 * 60000)
    still = st_sn["reminders"] == [] and st_sn["items"][0]["suppressed"] == "snoozed"
    st_back = gr.status(now_ms=t0 + 60 * 60000 + 15 * 60000)
    back = len(st_back["reminders"]) == 1 and st_back["reminders"][0]["kind"] == "water"
    ck("B5_snooze_10_then_back",
       sn["reminders"] == [] and still and back,
       {"snooze": sn["items"][0], "mid": st_sn["items"][0], "back": st_back["reminders"]})
    # ack：清 pending，从点的那一刻重新计时
    ack_at = t0 + 60 * 60000 + 15 * 60000
    ak = gr.ack("water", now_ms=ack_at)
    st_early = gr.status(now_ms=ack_at + 60 * 60000 - 1)
    st_next = gr.status(now_ms=ack_at + 60 * 60000)
    ck("B6_ack_restarts_timer",
       ak["reminders"] == [] and ak["items"][0]["last_done_at"] == ack_at
       and ak["items"][0]["next_at"] == ack_at + 60 * 60000
       and st_early["reminders"] == [] and len(st_next["reminders"]) == 1
       and st_next["reminders"][0]["kind"] == "water",
       {"ack": ak["items"][0], "next": st_next["reminders"]})

    # 手动「别打扰」压住，结束之后补冒一次
    s.set("reminder.stand_on", "1")
    s.set("reminder.stand_minutes", "30")
    base = t0 + 10 * 3600 * 1000
    gr.ack("water", now_ms=base)
    gr.ack("stand", now_ms=base)
    s.set("reminder.stand_on", "1")
    s.set("ui.focus_until", str(base + 45 * 60000 + 1000))
    st_q = gr.status(now_ms=base + 30 * 60000)
    q_ok = st_q["reminders"] == [] and st_q["quiet"] == "focus" \
        and any(it["kind"] == "stand" and it["pending"] and it["suppressed"] == "focus" for it in st_q["items"])
    s.set("ui.focus_until", "0")
    st_after = gr.status(now_ms=base + 45 * 60000 + 5000)
    after_ok = any(r["kind"] == "stand" for r in st_after["reminders"])
    ck("B7_quiet_suppresses_then_releases", q_ok and after_ok,
       {"quiet": st_q.get("quiet"), "items": st_q["items"], "after": st_after["reminders"]})

    # 关掉再打开：不补旧提醒，从现在重新计时
    gr.ack("stand", now_ms=base + 45 * 60000 + 5000)   # 清掉 B7 的起身提醒，B8 只看喝水
    s.set("reminder.water_on", "0")
    off = gr.status(now_ms=base + 50 * 60000)
    s.set("reminder.water_on", "1")
    s.set("reminder.water_minutes", "45")
    re_on = gr.status(now_ms=base + 60 * 60000)
    ck("B8_disable_resets_and_clamp",
       off["reminders"] == [] and off["items"][0]["pending"] is False
       and off["items"][0]["next_at"] == 0 and re_on["reminders"] == []
       and re_on["intervals"]["water"] == 45
       and gr._interval("water") == 45,
       {"off": off["items"][0], "reon": re_on["items"][0]})

    # ---------- C 工作台状态胶囊 ----------
    s.set("assistant.enabled", "0")
    ws_off = hub_bridge.work_status(now_ms=base)
    ck("C1_assistant_off_hides_pill",
       ws_off["enabled"] is False and ws_off["state"] == "off" and ws_off["label"] == "",
       ws_off)
    s.set("assistant.enabled", "1")
    ws_idle = hub_bridge.work_status(now_ms=base)
    ck("C2_enabled_no_tasks_idle",
       ws_idle["enabled"] is True and ws_idle["state"] == "idle" and ws_idle["title"] == "",
       ws_idle)

    hc = sqlite3.connect(str(HUB_DB))
    hc.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    now = base
    rows = [
        ("probe", "qoder_cn", "lead_qoder_check 只回复 ok", "running", now - 10000, now - 1000, ""),
        ("t_run", "qoder_cn", "把本周会议纪要整理成三栏表格并生成 markdown 文件", "running", now - 8000, now - 2000, ""),
        ("t_done_old", "xiaohuanxiong", "上个月的旧任务标题", "done", now - 3600000, now - 30 * 60000, ""),
        ("t_done_new", "workbuddy", "整理本周周报", "done", now - 20000, now - 5 * 60000, ""),
    ]
    hc.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", rows)
    hc.commit()
    ws = hub_bridge.work_status(now_ms=now)
    ck("C3_running_priority_and_nickname",
       ws["state"] == "working" and ws["task_id"] == "t_run" and ws["nickname"] == "小千"
       and ws["label"] == "小千正在干活" and len(ws["title"]) <= 37
       and "markdown" in ws["title"],
       ws)

    hc.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
               ("t_wait", "doubao", "要不要把旧图删掉", "waiting_approval", now - 1000, now - 500, ""))
    hc.commit()
    ws = hub_bridge.work_status(now_ms=now)
    ck("C4_waiting_beats_running",
       ws["state"] == "waiting" and ws["task_id"] == "t_wait" and ws["nickname"] == "小豆"
       and ws["label"] == "小豆等你点一下"
       and ws.get("waiting_count") == 1 and ws.get("working_count") == 1,
       ws)
    hc.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
               ("t_wait2", "qoder_cn", "另一件等你确认的事", "waiting_approval", now - 900, now - 400, ""))
    hc.commit()
    ws = hub_bridge.work_status(now_ms=now)
    ck("C4b_work_counts_waiting_and_working",
       ws["state"] == "waiting" and ws.get("waiting_count") == 2 and ws.get("working_count") == 1
       and len(ws.get("active_items") or []) == 3
       and {x.get("task_id") for x in (ws.get("active_items") or [])} == {"t_wait", "t_wait2", "t_run"},
       {"waiting_count": ws.get("waiting_count"), "working_count": ws.get("working_count"),
        "active_items": ws.get("active_items"), "ws": ws})
    hc.execute("UPDATE tasks SET status='cancelled', updated_at=? WHERE id IN ('t_run','t_wait2')", (now - 800,))
    hc.execute("UPDATE tasks SET status='done', updated_at=? WHERE id='t_wait'", (now - 1000,))
    hc.commit()
    ws = hub_bridge.work_status(now_ms=now)
    ck("C5_fresh_done_shows_then_expires",
       ws["state"] == "done" and ws["task_id"] == "t_wait" and ws["label"] == "小豆刚忙完"
       and hub_bridge.work_status(now_ms=now + 11 * 60000)["state"] == "idle",
       {"now": ws, "later": hub_bridge.work_status(now_ms=now + 11 * 60000)})
    hc.execute("UPDATE tasks SET status='failed', updated_at=?, error='boom' WHERE id='t_wait'", (now - 1000,))
    hc.commit()
    ws = hub_bridge.work_status(now_ms=now)
    ck("C6_fresh_failed_shows_then_expires",
       ws["state"] == "failed" and ws["task_id"] == "t_wait" and ws["label"] == "小豆这次没干成"
       and "error" not in ws
       and hub_bridge.work_status(now_ms=now + 31 * 60000)["state"] == "idle",
       {"now": ws, "later": hub_bridge.work_status(now_ms=now + 31 * 60000)})
    hc.close()

    passed = sum(1 for r in RESULTS if r["ok"])
    out = Path(ROOT) / "eval" / "autonomy" / "k331_backend.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"suite": "k331_backend", "passed": passed,
                               "total": len(RESULTS), "results": RESULTS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY %d/%d" % (passed, len(RESULTS)), flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
