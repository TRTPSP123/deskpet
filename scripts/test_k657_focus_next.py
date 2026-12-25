# -*- coding: utf-8 -*-
"""K657 专注舱：后端单测（状态机/暂停续跑/提前收尾/循环/小纸条/心得/周报/并发幂等/脏数据）。

运行：python -X utf8 scripts/test_k657_focus_next.py
输出：eval/autonomy/k657_focus_next.json
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k657-focus-"))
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

from app import db  # noqa: E402
from app.tasks import focus_timer as ft  # noqa: E402
from app.tasks import pet_care as pc  # noqa: E402
from app.api import focus_timer as focus_api  # noqa: E402
from app.api import features  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def ts(y: int, mo: int, d: int, h: int = 12, mi: int = 0) -> int:
    return int(datetime.datetime(y, mo, d, h, mi, 0).timestamp() * 1000)


def fresh_db(tag: str) -> None:
    d = TMP / "appdata" / f"data-{tag}"
    d.mkdir(parents=True, exist_ok=True)
    app_cfg.data_dir = d
    app_cfg.db_path = d / "deskpet.db"
    db.close_conn()
    pc._reset_tables_cache_for_test()
    ft._reset_tables_cache_for_test()


def sql_exec(sql: str, params=()) -> None:
    conn = db.get_conn()
    conn.execute(sql, params)
    conn.commit()


def focus_log_lines(tag: str) -> list[dict]:
    p = TMP / "appdata" / f"data-{tag}" / "focus_log.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            out.append({"_raw": line})
    return out


T0 = ts(2026, 12, 23, 12, 0)      # 周三
MIN = 60 * 1000


def section_init() -> None:
    fresh_db("init")
    ov = ft.overview(T0)
    stt = ov.get("state") or {}
    ck("初始总览可用且空闲", ov.get("ok") is True and ov.get("settled") is False
       and stt.get("status") == "idle" and stt.get("phase") == "focus"
       and stt.get("phase_label") == "专注" and stt.get("next_phase") == "focus", stt)
    ck("默认时长 25 分钟", stt.get("planned_sec") == 1500 and stt.get("left_sec") == 1500
       and stt.get("progress") == 0 and stt.get("cycle") == 0 and stt.get("cycle_target") == 4, stt)
    ck("默认偏好完整", ov.get("prefs") == {"focus_min": 25, "short_break_min": 5, "long_break_min": 15,
       "long_break_every": 4, "auto_next": 0, "sound_on": 1, "daily_goal_min": 100}, ov.get("prefs"))
    today = ov.get("today") or {}
    ck("今日统计初始为 0，目标 100", today.get("day") == "2026-12-23" and today.get("focus_min") == 0
       and today.get("sessions") == 0 and today.get("goal_min") == 100 and today.get("goal_pct") == 0
       and today.get("goal_left_min") == 100 and today.get("goal_met") is False, today)
    wk = ov.get("week") or {}
    days = wk.get("days") or []
    ck("周统计 7 天且今天是周三", len(days) == 7 and days[0]["day"] == "2026-12-17"
       and days[-1]["day"] == "2026-12-23" and days[-1]["weekday"] == "周三"
       and days[-1]["is_today"] is True and days[0]["weekday"] == "周四", [d["day"] for d in days])
    ck("周统计初始无记录", wk.get("total_min") == 0 and wk.get("active_days") == 0
       and wk.get("goal_days") == 0 and wk.get("best_day") is None, wk)
    ck("近期/小纸条/事件/累计初始为空", ov.get("recent") == [] and ov.get("notes") == []
       and ov.get("last_event") is None and ov.get("all_time") == {"sessions": 0, "minutes": 0, "days": 0}, ov.get("all_time"))
    snap = ft.timer_snapshot(T0)
    ck("轻量快照可用且空闲", snap.get("ok") is True and snap.get("status") == "idle"
       and snap.get("left_sec") == 1500 and snap.get("last_event") is None and snap.get("today_goal_min") == 100, snap)


def section_prefs() -> None:
    fresh_db("prefs")
    r = ft.update_prefs({"focus_min": 999, "short_break_min": 0, "long_break_min": 999,
                         "long_break_every": 1, "daily_goal_min": 5, "auto_next": "yes", "sound_on": "off"}, T0)
    p = r.get("prefs") or {}
    ck("偏好越界自动夹紧 + 布尔字符串识别", r.get("ok") is True and p.get("focus_min") == 180
       and p.get("short_break_min") == 1 and p.get("long_break_min") == 120
       and p.get("long_break_every") == 2 and p.get("daily_goal_min") == 10
       and p.get("auto_next") == 1 and p.get("sound_on") == 0, p)
    r2 = ft.update_prefs({"focus_min": 30, "short_break_min": 6, "long_break_min": 20,
                          "long_break_every": 4, "daily_goal_min": 120, "auto_next": False, "sound_on": True}, T0 + 1000)
    p2 = r2.get("prefs") or {}
    ck("偏好正常保存", r2.get("ok") is True and p2 == {"focus_min": 30, "short_break_min": 6, "long_break_min": 20,
       "long_break_every": 4, "auto_next": 0, "sound_on": 1, "daily_goal_min": 120}, p2)
    ck("偏好改动后空闲显示按新时长", r2["state"]["planned_sec"] == 1800 and r2["state"]["left_sec"] == 1800, r2["state"])
    r3 = ft.update_prefs({"focus_min": "abc"}, T0 + 2000)
    ck("偏好非法字符串拒绝且不改原值", r3.get("ok") is False and r3.get("code") == "bad_pref"
       and r3["prefs"]["focus_min"] == 30, r3.get("code"))
    r4 = ft.update_prefs({"focus_min": True}, T0 + 3000)
    ck("偏好布尔值不当数字接受", r4.get("ok") is False and r4.get("code") == "bad_pref" and r4["prefs"]["focus_min"] == 30)
    r5 = ft.update_prefs({"unknown_key": 1, "short_break_min": "7"}, T0 + 4000)
    ck("未知字段忽略、数字字符串可转", r5.get("ok") is True and r5["prefs"]["short_break_min"] == 7
       and "unknown_key" not in r5["prefs"], r5.get("prefs"))
    db.close_conn()
    ov = ft.overview(T0 + 5000)
    ck("偏好落库、重连后仍在", ov["prefs"]["focus_min"] == 30 and ov["prefs"]["daily_goal_min"] == 120
       and ov["state"]["planned_sec"] == 1800, ov["prefs"])
    ck("非字典 patch 不崩", ft.update_prefs(None, T0 + 6000).get("ok") is True)


def section_start_pause_resume() -> None:
    fresh_db("run")
    raw_task = "写周报\n\t第二行" + "啊" * 80
    r = ft.start(task=raw_task, now_ms=T0)
    stt = r.get("state") or {}
    ck("默认开始专注 25 分钟", r.get("ok") is True and r.get("started") is True
       and stt.get("status") == "running" and stt.get("phase") == "focus"
       and stt.get("planned_sec") == 1500 and stt.get("left_sec") == 1500
       and stt.get("ends_at") == T0 + 25 * MIN and stt.get("started_at") == T0, stt)
    task60 = stt.get("task", "")
    ck("任务名清洗换行/制表并截断 60 字", "\n" not in task60 and "\t" not in task60
       and len(task60) == 60, len(task60))
    r_busy = ft.start(phase="short_break", minutes=5, now_ms=T0 + 1000)
    ck("进行中再开会忙拒绝", r_busy.get("ok") is False and r_busy.get("code") == "busy"
       and r_busy["state"]["phase"] == "focus" and r_busy["state"]["left_sec"] == 1499, r_busy.get("code"))
    ov1 = ft.overview(T0 + 10 * MIN + 200)
    stt = ov1["state"]
    ck("10 分 0.2 秒后剩 900 秒（向上取整）", stt["left_sec"] == 900 and stt["elapsed_sec"] == 600
       and abs(stt["progress"] - 0.4) < 0.001, stt)
    p = ft.pause(T0 + 10 * MIN)
    ck("暂停中保留剩余秒数和进度", p.get("ok") is True and p["state"]["status"] == "paused"
       and p["state"]["left_sec"] == 900 and p["state"]["ends_at"] == 0
       and p["state"]["progress"] == 0.4 and p["state"]["started_at"] == T0, p["state"])
    p2 = ft.pause(T0 + 11 * MIN)
    ck("重复暂停幂等", p2.get("ok") is True and p2.get("already") is True and p2["state"]["left_sec"] == 900)
    ov_paused = ft.overview(T0 + 70 * MIN)
    ck("暂停 1 小时不会到点结算", ov_paused["state"]["status"] == "paused" and ov_paused["settled"] is False
       and ov_paused["last_event"] is None and ov_paused["today"]["focus_min"] == 0, ov_paused["state"])
    rs = ft.resume(T0 + 70 * MIN)
    ck("继续后从剩余 900 秒接着走", rs.get("ok") is True and rs["state"]["status"] == "running"
       and rs["state"]["left_sec"] == 900 and rs["state"]["ends_at"] == T0 + 85 * MIN
       and rs["state"]["started_at"] == T0, rs["state"])
    rs2 = ft.resume(T0 + 71 * MIN)
    ck("运行中重复继续幂等", rs2.get("ok") is True and rs2.get("already") is True)
    ov_mid = ft.overview(T0 + 80 * MIN)
    ck("续跑 10 分钟后剩 300 秒", ov_mid["state"]["left_sec"] == 300 and ov_mid["state"]["elapsed_sec"] == 1200, ov_mid["state"])
    ov_done = ft.overview(T0 + 85 * MIN)
    stt = ov_done["state"]
    ev = ov_done.get("last_event") or {}
    ck("到点结算：回到空闲并推荐短休息", ov_done.get("settled") is True and stt["status"] == "idle"
       and stt["phase"] == "short_break" and stt["next_phase"] == "short_break"
       and stt["next_minutes"] == 5 and stt["cycle"] == 1 and stt["left_sec"] == 300, stt)
    ck("完成事件字段完整", ev.get("type") == "phase_done" and ev.get("phase") == "focus"
       and ev.get("minutes") == 25 and ev.get("credited_minutes") == 25 and ev.get("coins") == 18
       and ev.get("exp") == 30 and ev.get("task") == task60
       and ev.get("auto_started") is False and ev.get("next_phase") == "short_break"
       and ev.get("late_sec") == 0 and ev.get("notes_open") == 0 and "专注完了" in ev.get("message", ""), ev)
    ck("今日统计 25 分钟 1 次", ov_done["today"]["focus_min"] == 25 and ov_done["today"]["sessions"] == 1
       and ov_done["today"]["ended_early"] == 0 and ov_done["today"]["goal_pct"] == 25
       and ov_done["today"]["goal_left_min"] == 75, ov_done["today"])
    rec = (ov_done.get("recent") or [{}])[0]
    ck("近期记录含任务/时长/奖励", rec.get("kind") == "focus" and rec.get("status") == "completed"
       and rec.get("minutes") == 25 and rec.get("planned_min") == 25 and rec.get("actual_min") == 25
       and rec.get("coins") == 18 and rec.get("exp") == 30 and rec.get("task") == task60
       and rec.get("day") == "2026-12-23", rec)
    ck("累计统计 1 次 25 分钟 1 天", ov_done["all_time"] == {"sessions": 1, "minutes": 25, "days": 1}, ov_done["all_time"])
    care = pc.state_snapshot(T0 + 85 * MIN)
    care_ov = pc.overview(T0 + 85 * MIN)
    ck("养成收到金币和经验（含首次专注成就奖励）", care["coins"] == 58 and care["exp"] == 45, {"coins": care["coins"], "exp": care["exp"]})
    ck("养成总览今日专注 25 分钟", care_ov["today"]["focus_minutes"] == 25 and care_ov["today"]["focus_sessions"] == 1,
       care_ov["today"])
    logs = focus_log_lines("run")
    ck("focus_log 兼容旧格式且只写 1 行", len(logs) == 1 and logs[0].get("minutes") == 25
       and logs[0].get("started_at") == T0 and logs[0].get("finished_at") == T0 + 85 * MIN
       and logs[0].get("source") == "focus_timer" and len(logs[0].get("at", "")) == 19, logs)
    ov_again = ft.overview(T0 + 86 * MIN)
    ck("再次轮询不重复结算/发奖", ov_again["settled"] is False and ov_again["last_event"]["id"] == ev["id"]
       and ov_again["today"]["focus_min"] == 25 and pc.state_snapshot(T0 + 86 * MIN)["coins"] == 58
       and len(focus_log_lines("run")) == 1, ov_again.get("settled"))
    e = ft.end_timer(T0 + 86 * MIN)
    ck("空闲时收尾返回 not_running", e.get("ok") is False and e.get("code") == "not_running")
    p3 = ft.pause(T0 + 86 * MIN)
    ck("空闲时暂停返回 not_running", p3.get("ok") is False and p3.get("code") == "not_running")
    rs3 = ft.resume(T0 + 86 * MIN)
    ck("空闲时继续返回 not_paused", rs3.get("ok") is False and rs3.get("code") == "not_paused")


def section_validation() -> None:
    fresh_db("val")
    for bad in (-5, 0, "abc", True, [], {}):
        r = ft.start(minutes=bad, now_ms=T0)
        ck(f"非法时长 {bad!r} 拒绝", r.get("ok") is False and r.get("code") == "bad_minutes"
           and r["state"]["status"] == "idle", (r.get("ok"), r.get("code")))
    r = ft.start(phase="weird", minutes=999, now_ms=T0)
    ck("未知阶段回落 focus、时长上限 180", r.get("ok") is True and r["state"]["phase"] == "focus"
       and r["state"]["planned_sec"] == 10800, r["state"])
    ft.end_timer(T0 + 1000)
    r2 = ft.start(phase="short_break", minutes=999, now_ms=T0 + 2 * MIN)
    ck("短休息上限 60 分钟", r2.get("ok") is True and r2["state"]["phase"] == "short_break"
       and r2["state"]["planned_sec"] == 3600, r2["state"])
    ft.end_timer(T0 + 3 * MIN)
    r3 = ft.start(phase="long_break", minutes=999, now_ms=T0 + 4 * MIN)
    ck("长休息上限 120 分钟", r3.get("ok") is True and r3["state"]["phase"] == "long_break"
       and r3["state"]["planned_sec"] == 7200, r3["state"])
    ft.end_timer(T0 + 5 * MIN)
    r4 = ft.start(minutes="5", task="x" * 100 + "\x00\x07", now_ms=T0 + 6 * MIN)
    ck("数字字符串时长可用、控制字符清理", r4.get("ok") is True and r4["state"]["planned_sec"] == 300
       and len(r4["state"]["task"]) == 60 and "\x00" not in r4["state"]["task"], len(r4["state"]["task"]))


def section_auto_cycle() -> None:
    fresh_db("cycle")
    ft.update_prefs({"focus_min": 1, "short_break_min": 1, "long_break_min": 2,
                     "long_break_every": 2, "auto_next": 1}, T0)
    r = ft.start(phase="focus", minutes=1, task="写周报", now_ms=T0)
    ck("循环测试开始 1 分钟", r.get("ok") is True and r["state"]["ends_at"] == T0 + 60000, r["state"])
    o1 = ft.overview(T0 + 60000)
    ev = o1["last_event"]
    ck("第 1 轮完成自动进入短休息", o1["settled"] is True and o1["state"]["status"] == "running"
       and o1["state"]["phase"] == "short_break" and o1["state"]["planned_sec"] == 60
       and o1["state"]["ends_at"] == T0 + 120000 and o1["state"]["task"] == "写周报"
       and o1["state"]["cycle"] == 1 and ev["auto_started"] is True and ev["next_phase"] == "short_break"
       and ev["next_minutes"] == 1 and ev["task"] == "写周报", {"state": o1["state"], "ev": ev})
    o2 = ft.overview(T0 + 90000)
    ck("短休息中途不自动切段", o2["settled"] is False and o2["state"]["phase"] == "short_break"
       and o2["state"]["left_sec"] == 30, o2["state"])
    o3 = ft.overview(T0 + 120000)
    ev = o3["last_event"]
    ck("短休息结束自动开下一轮专注，任务清空", o3["settled"] is True and o3["state"]["status"] == "running"
       and o3["state"]["phase"] == "focus" and o3["state"]["task"] == "" and o3["state"]["cycle"] == 1
       and o3["state"]["ends_at"] == T0 + 180000 and ev["phase"] == "short_break"
       and ev["auto_started"] is True and ev["next_phase"] == "focus" and ev["minutes"] == 0, {"state": o3["state"], "ev": ev})
    o4 = ft.overview(T0 + 180000)
    ev = o4["last_event"]
    ck("第 2 轮完成自动进入长休息", o4["state"]["status"] == "running" and o4["state"]["phase"] == "long_break"
       and o4["state"]["planned_sec"] == 120 and o4["state"]["ends_at"] == T0 + 300000
       and o4["state"]["cycle"] == 2 and ev["next_phase"] == "long_break"
       and ev["next_minutes"] == 2 and ev["auto_started"] is True, {"state": o4["state"], "ev": ev})
    o5 = ft.overview(T0 + 300000)
    ev = o5["last_event"]
    ck("长休息结束清零循环并自动开新专注", o5["state"]["status"] == "running" and o5["state"]["phase"] == "focus"
       and o5["state"]["cycle"] == 0 and o5["state"]["ends_at"] == T0 + 360000
       and ev["phase"] == "long_break" and ev["auto_started"] is True and ev["next_phase"] == "focus", o5["state"])
    late = T0 + 60 * MIN
    o6 = ft.overview(late)
    ev = o6["last_event"]
    ck("离线很久只结算当前一轮并立即开休息，不连环补算", o6["settled"] is True
       and o6["state"]["phase"] == "short_break" and o6["state"]["ends_at"] == late + 60000
       and ev["phase"] == "focus" and ev["late_sec"] == (late - (T0 + 360000)) // 1000
       and ev["auto_started"] is True, {"state": o6["state"], "late_sec": ev.get("late_sec")})
    ck("3 轮完整专注累计与今日统计", o6["all_time"]["sessions"] == 3 and o6["all_time"]["minutes"] == 3
       and o6["today"]["focus_min"] == 3 and o6["today"]["sessions"] == 3, o6["all_time"])
    ck("每轮专注各写一条 focus_log", len(focus_log_lines("cycle")) == 3, len(focus_log_lines("cycle")))
    care = pc.state_snapshot(late)
    ck("3 轮各发一次养成奖励（首次含成就奖励）", care["coins"] == 20 + 8 * 3 + 20 and care["exp"] == 15 * 3 + 15,
       {"coins": care["coins"], "exp": care["exp"]})
    ck("breaks 也记进近期记录", len(o6["recent"]) >= 5 and any(r["kind"] == "short_break" for r in o6["recent"])
       and any(r["kind"] == "long_break" for r in o6["recent"]), [(r["kind"], r["status"]) for r in o6["recent"]])


def section_early_end() -> None:
    fresh_db("early")
    ft.start(phase="focus", minutes=25, task="看文档", now_ms=T0)
    r = ft.end_timer(T0 + 299 * 1000)
    ev = r["last_event"]
    ck("不满 5 分钟提前收尾不记时长", r.get("ok") is True and r.get("settled") is False
       and r.get("credited_minutes") == 0 and r["state"]["status"] == "idle"
       and r["state"]["phase"] == "focus" and ev["type"] == "early_end"
       and ev["minutes"] == 0 and ev["coins"] == 0 and "不到 5 分钟" in ev["message"], ev)
    rec = r["recent"][0]
    ck("不满 5 分钟记录为提前收尾且无奖励", rec["status"] == "ended_early" and rec["minutes"] == 0
       and rec["actual_min"] == 4 and rec["coins"] == 0 and r["today"]["focus_min"] == 0
       and pc.state_snapshot(T0 + 299000)["coins"] == 20, rec)
    t1 = T0 + 3600000
    ft.start(phase="focus", minutes=25, task="写方案", now_ms=t1)
    r2 = ft.end_timer(t1 + 600 * 1000)
    ev = r2["last_event"]
    ck("满 10 分钟提前收尾按一半记 5 分钟", r2.get("ok") is True and r2.get("credited_minutes") == 5
       and ev["type"] == "early_end" and ev["minutes"] == 5 and ev["actual_sec"] == 600
       and ev["coins"] == 10 and ev["exp"] == 18 and "按一半折算记了 5 分钟" in ev["message"], ev)
    rec = r2["recent"][0]
    ck("提前收尾记录时长与奖励", rec["status"] == "ended_early" and rec["minutes"] == 5
       and rec["actual_min"] == 10 and rec["planned_min"] == 25 and rec["coins"] == 10
       and rec["exp"] == 18 and rec["task"] == "写方案", rec)
    ck("提前收尾计入今日统计与养成", r2["today"]["focus_min"] == 5 and r2["today"]["ended_early"] == 2
       and r2["today"]["sessions"] == 0 and pc.state_snapshot(t1 + 600000)["coins"] == 50
       and pc.overview(t1 + 600000)["today"]["focus_minutes"] == 5, r2["today"])
    logs = focus_log_lines("early")
    ck("提前收尾写 focus_log 1 行 5 分钟", len(logs) == 1 and logs[0]["minutes"] == 5
       and logs[0]["started_at"] == t1, logs)
    ck("提前收尾不计入 all_time 完成次数", r2["all_time"]["sessions"] == 0)
    t2 = T0 + 2 * 3600000
    ft.start(phase="focus", minutes=25, now_ms=t2)
    ft.pause(t2 + 8 * 60 * 1000)
    ovp = ft.overview(t2 + 60 * 60 * 1000)
    ck("暂停很久仍在暂停", ovp["state"]["status"] == "paused" and ovp["state"]["left_sec"] == 17 * 60, ovp["state"])
    r3 = ft.end_timer(t2 + 60 * 60 * 1000)
    ck("暂停状态收尾按实际 8 分钟折半记 4 分钟", r3.get("ok") is True and r3.get("credited_minutes") == 4
       and r3["recent"][0]["actual_min"] == 8 and r3["recent"][0]["minutes"] == 4
       and r3["recent"][0]["coins"] == 8 and r3["recent"][0]["exp"] == 15, r3["recent"][0])
    ck("三次提前收尾养成金币累计（含首次成就奖励）", pc.state_snapshot(t2 + 3600000)["coins"] == 58,
       pc.state_snapshot(t2 + 3600000)["coins"])


def section_break_rules() -> None:
    fresh_db("break")
    r = ft.start(phase="short_break", minutes=5, now_ms=T0)
    ck("手动短休息 5 分钟", r.get("ok") is True and r["state"]["planned_sec"] == 300
       and r["state"]["task"] == "", r["state"])
    o = ft.overview(T0 + 5 * MIN)
    ev = o["last_event"]
    ck("短休息完成回专注，不发专注奖励", o["settled"] is True and o["state"]["status"] == "idle"
       and o["state"]["phase"] == "focus" and ev["phase"] == "short_break"
       and ev["auto_started"] is False and o["today"]["focus_min"] == 0
       and o["all_time"]["sessions"] == 0 and pc.state_snapshot(T0 + 5 * MIN)["coins"] == 20
       and len(focus_log_lines("break")) == 0, {"state": o["state"], "ev": ev})
    ck("短休息完成后近期记录 1 条休息", len(o["recent"]) == 1 and o["recent"][0]["kind"] == "short_break"
       and o["recent"][0]["minutes"] == 0, o["recent"])
    sql_exec("UPDATE focus_timer_state SET cycle=3 WHERE id=1")
    ft.start(phase="long_break", minutes=10, now_ms=T0 + 10 * MIN)
    r2 = ft.end_timer(T0 + 13 * MIN)
    ck("长休息提前收尾会把循环清零", r2.get("ok") is True and r2["state"]["cycle"] == 0
       and r2["state"]["phase"] == "focus" and r2["last_event"]["type"] == "break_ended"
       and "长休息先到这儿" in r2["last_event"]["message"], {"cycle": r2["state"]["cycle"], "ev": r2["last_event"]})
    sql_exec("UPDATE focus_timer_state SET cycle=2 WHERE id=1")
    ft.start(phase="short_break", minutes=10, now_ms=T0 + 20 * MIN)
    r3 = ft.end_timer(T0 + 21 * MIN)
    ck("短休息提前收尾保留循环计数", r3.get("ok") is True and r3["state"]["cycle"] == 2
       and r3["last_event"]["type"] == "break_ended" and r3["last_event"]["credited_minutes"] == 0, r3["state"])
    o2 = ft.overview(T0 + 22 * MIN)
    ck("休息类记录不发金币、不计今日专注", pc.state_snapshot(T0 + 22 * MIN)["coins"] == 20
       and o2["today"]["focus_min"] == 0 and len(focus_log_lines("break")) == 0, o2["today"])


def section_notes() -> None:
    fresh_db("notes")
    r0 = ft.add_note("   ", T0)
    ck("空白小纸条拒绝", r0.get("ok") is False and r0.get("code") == "empty")
    raw = "想到要回邮件\n还有 买猫粮\t" + "\x07" + "喵" * 250
    r = ft.add_note(raw, T0)
    notes = r.get("notes") or []
    ck("小纸条写入、清洗换行并截断 200 字", r.get("ok") is True and r.get("note_id", 0) > 0
       and len(notes) == 1 and len(notes[0]["text"]) == 200 and "\n" not in notes[0]["text"]
       and "\t" not in notes[0]["text"] and "\x07" not in notes[0]["text"]
       and "想到要回邮件 还有 买猫粮" in notes[0]["text"], notes)
    ft.start(phase="focus", minutes=25, task="写方案", now_ms=T0 + 1000)
    r2 = ft.add_note("给设计师发消息", T0 + 5 * MIN)
    nn = r2["notes"][0]
    ck("专注时小纸条绑定当前任务和开始时间", nn["task"] == "写方案" and nn["session_started_at"] == T0 + 1000
       and nn["text"] == "给设计师发消息", nn)
    nid = nn["id"]
    r3 = ft.done_note(nid, T0 + 6 * MIN)
    ck("划掉小纸条后从待看列表移除", r3.get("ok") is True and all(x["id"] != nid for x in r3["notes"])
       and len(r3["notes"]) == 1, [x["id"] for x in r3["notes"]])
    r4 = ft.done_note(nid, T0 + 7 * MIN)
    ck("重复划掉幂等", r4.get("ok") is True)
    ck("划掉不存在的小纸条返回 not_found", ft.done_note(999999, T0 + 7 * MIN).get("code") == "not_found")
    ck("非法小纸条 id 返回 bad_id", ft.done_note("abc", T0 + 7 * MIN).get("code") == "bad_id"
       and ft.done_note(0, T0 + 7 * MIN).get("code") == "bad_id")
    r5 = ft.end_timer(T0 + 8 * MIN)
    ck("收尾事件带未看小纸条数量", r5["last_event"]["notes_open"] == 1, r5["last_event"])

    fresh_db("notes_ev")
    ft.start(phase="focus", minutes=1, task="整理", now_ms=T0)
    ft.add_note("查一下接口文档", T0 + 10000)
    ft.add_note("回电话", T0 + 20000)
    o = ft.overview(T0 + 60 * 1000)
    ev = o["last_event"]
    ck("专注到点事件提示攒了 2 张小纸条", ev["notes_open"] == 2 and "2 张小纸条" in ev["message"], ev)
    ck("小纸条留到休息时仍可看", len(o["notes"]) == 2 and o["state"]["status"] == "idle"
       and o["state"]["phase"] == "short_break", o["state"])

    fresh_db("notes_full")
    now = T0
    conn = ft._conn()
    for i in range(50):
        conn.execute("INSERT INTO focus_notes(session_started_at, task, text, created_at, done, done_at) VALUES(0,'',?,?,0,0)",
                     ("旧纸条 %d" % i, now + i))
    conn.commit()
    rfull = ft.add_note("第 51 张", now + 1000)
    ck("待看小纸条上限 50 张并提示先划掉", rfull.get("ok") is False and rfull.get("code") == "too_many"
       and len(rfull.get("notes") or []) == 30, rfull.get("code"))


def section_session_note() -> None:
    fresh_db("snote")
    ck("没有专注记录时写心得返回 not_found",
       ft.save_session_note("心得", now_ms=T0).get("code") == "not_found")
    ft.start(phase="focus", minutes=25, task="任务A", now_ms=T0)
    oa = ft.overview(T0 + 25 * MIN)
    sid_a = oa["last_event"]["session_id"]
    ft.start(phase="focus", minutes=25, task="任务B", now_ms=T0 + 40 * MIN)
    ob = ft.overview(T0 + 65 * MIN)
    sid_b = ob["last_event"]["session_id"]
    ck("两段专注记录 id 不同", sid_a > 0 and sid_b > 0 and sid_a != sid_b, (sid_a, sid_b))
    r1 = ft.save_session_note("A 这轮挺顺，没被消息打断。", sid_a, T0 + 66 * MIN)
    ck("指定 session 写心得成功", r1.get("ok") is True and r1.get("session_id") == sid_a
       and r1["recent"][1]["note"] == "A 这轮挺顺，没被消息打断。", [x.get("note") for x in r1["recent"]])
    r2 = ft.save_session_note("B 有点卡，下次先拆小一点。", None, T0 + 67 * MIN)
    ck("不指定 session 默认给最近一次专注写心得", r2.get("ok") is True and r2.get("session_id") == sid_b
       and r2["recent"][0]["id"] == sid_b and "下次先拆小" in r2["recent"][0]["note"], r2.get("session_id"))
    r3 = ft.save_session_note("覆盖 A 的心得", sid_a, T0 + 68 * MIN)
    a_row = next(x for x in r3["recent"] if x["id"] == sid_a)
    ck("同一段心得可以改", r3.get("ok") is True and a_row["note"] == "覆盖 A 的心得", a_row["note"])
    ck("心得空白拒绝", ft.save_session_note("   ", sid_a, T0 + 69 * MIN).get("code") == "empty")
    ck("心得不存在的 session 返回 not_found",
       ft.save_session_note("x", 999999, T0 + 69 * MIN).get("code") == "not_found")
    longtxt = "心得" * 150
    r4 = ft.save_session_note(longtxt, sid_a, T0 + 70 * MIN)
    a_row = next(x for x in r4["recent"] if x["id"] == sid_a)
    ck("心得截断 200 字并清理控制字符", len(a_row["note"]) == 200 and "\x00" not in a_row["note"], len(a_row["note"]))
    r5 = ft.save_session_note("休息记录不能写心得", None, T0 + 70 * MIN)
    ck("有休息记录时仍只挑 focus 记录", r5.get("ok") is True and r5.get("session_id") == sid_b, r5.get("session_id"))


def section_week_stats() -> None:
    fresh_db("week")
    # 12-21 周一 30 分钟，12-22 周二 50 分钟，12-23 周三 100 分钟
    d2 = T0 - 2 * 86400 * 1000
    ft.start(phase="focus", minutes=30, task="周一", now_ms=d2 - 60 * MIN)
    ft.overview(d2 - 30 * MIN)
    d1 = T0 - 86400 * 1000
    ft.start(phase="focus", minutes=50, task="周二", now_ms=d1 - 60 * MIN)
    ft.overview(d1 - 10 * MIN)
    ft.start(phase="focus", minutes=100, task="周三", now_ms=T0 - 2 * 60 * MIN)
    o = ft.overview(T0)
    wk = o["week"]
    days = {d["day"]: d for d in wk["days"]}
    ck("近 7 天按天汇总正确", days["2026-12-21"]["focus_min"] == 30 and days["2026-12-22"]["focus_min"] == 50
       and days["2026-12-23"]["focus_min"] == 100 and days["2026-12-20"]["focus_min"] == 0, {k: v["focus_min"] for k, v in days.items()})
    ck("周统计合计/活跃/达标/最佳", wk["total_min"] == 180 and wk["active_days"] == 3
       and wk["goal_days"] == 1 and wk["goal_min"] == 100
       and wk["best_day"]["day"] == "2026-12-23" and wk["best_day"]["focus_min"] == 100, wk.get("best_day"))
    ck("今日达标 100%", o["today"]["focus_min"] == 100 and o["today"]["goal_pct"] == 100
       and o["today"]["goal_met"] is True and o["today"]["goal_left_min"] == 0, o["today"])
    ft.update_prefs({"daily_goal_min": 60}, T0 + 1000)
    o2 = ft.overview(T0 + 1000)
    ck("目标改为 60 后今天仍达标、周达标 1 天", o2["today"]["goal_min"] == 60
       and o2["today"]["goal_pct"] == 100 and o2["week"]["goal_days"] == 1
       and o2["week"]["goal_min"] == 60, o2["today"])
    ft.update_prefs({"daily_goal_min": 120}, T0 + 2000)
    o3 = ft.overview(T0 + 2000)
    ck("目标改为 120 后今天 83% 未达标", o3["today"]["goal_min"] == 120
       and o3["today"]["goal_pct"] == 83 and o3["today"]["goal_met"] is False
       and o3["today"]["goal_left_min"] == 20 and o3["week"]["goal_days"] == 0, o3["today"])
    d7 = T0 - 7 * 86400 * 1000
    ft.start(phase="focus", minutes=20, task="上周", now_ms=d7 - 60 * MIN)
    ft.overview(d7 - 40 * MIN)
    o4 = ft.overview(T0 + 3000)
    ck("7 天外的专注不进本周但进累计", o4["week"]["total_min"] == 180
       and o4["week"]["active_days"] == 3 and o4["all_time"]["sessions"] == 4
       and o4["all_time"]["minutes"] == 200 and o4["all_time"]["days"] == 4, o4["all_time"])


def section_dirty_and_rollback() -> None:
    fresh_db("dirty")
    ft.start(phase="focus", minutes=10, task="回滚", now_ms=T0)
    back = ft.overview(T0 - 60000)
    ck("系统时间回拨不会提前结算/负数", back["settled"] is False and back["state"]["status"] == "running"
       and back["state"]["left_sec"] == 600 and back["state"]["elapsed_sec"] == 0, back["state"])
    o = ft.overview(T0 + 10 * MIN)
    ck("时间恢复后正常结算一次", o["settled"] is True and o["state"]["status"] == "idle"
       and o["today"]["focus_min"] == 10 and len(focus_log_lines("dirty")) == 1, o["state"])

    sql_exec("UPDATE focus_timer_state SET status='weird', phase='nope', started_at=-5, run_started_at=-1, "
             "ends_at=123, remaining_sec=-10, planned_sec='abc', cycle='x', event_seq=-3, "
             "last_event_json='{bad', task=123 WHERE id=1")
    d1 = ft.overview(T0 + 20 * MIN)
    ck("脏状态行自动修复为空闲专注", d1.get("ok") is True and d1["state"]["status"] == "idle"
       and d1["state"]["phase"] == "focus" and d1["state"]["cycle"] == 0
       and d1["state"]["event_seq"] == 0 and d1["last_event"] is None
       and d1["state"]["planned_sec"] == 1500, d1["state"])
    sql_exec("UPDATE focus_timer_state SET last_event_json='[1,2]' WHERE id=1")
    ck("last_event 非对象当空处理", ft.overview(T0 + 21 * MIN).get("last_event") is None)

    t2 = T0 + 30 * MIN
    ft.start(phase="focus", minutes=10, task="脏截止时间", now_ms=t2)
    sql_exec("UPDATE focus_timer_state SET ends_at=? WHERE id=1", (t2 + 999999999,))
    d2 = ft.overview(t2 + 1000)
    ck("被写大的截止时间拉回本段上限", d2["state"]["left_sec"] == 599
       and d2["state"]["ends_at"] == t2 + 600000, d2["state"])
    sql_exec("UPDATE focus_timer_state SET run_started_at=0, ends_at=0 WHERE id=1")
    d3 = ft.overview(t2 + 2000)
    ck("运行中缺 run_started_at/ends_at 自动补齐", d3["state"]["status"] == "running"
       and d3["state"]["left_sec"] == 598 and d3["state"]["ends_at"] == t2 + 600000, d3["state"])
    ft.end_timer(t2 + 3000)

    sql_exec("UPDATE focus_prefs SET focus_min='oops', short_break_min=999, long_break_min=-5, "
             "long_break_every=1, auto_next='yes', sound_on='', daily_goal_min='bad' WHERE id=1")
    d4 = ft.overview(t2 + 4000)
    p = d4["prefs"]
    ck("脏偏好行逐项回落/夹紧", p["focus_min"] == 25 and p["short_break_min"] == 60
       and p["long_break_min"] == 1 and p["long_break_every"] == 2
       and p["auto_next"] == 1 and p["sound_on"] == 0 and p["daily_goal_min"] == 100, p)

    conn = db.get_conn()
    conn.execute("INSERT OR IGNORE INTO focus_sessions(kind, started_at, ended_at, planned_sec, actual_sec, task, "
                 "status, minutes, coins, exp, note, created_at) VALUES('focus', 1, 0, 'bad', 'x', 123, 'completed', "
                 "'abc', 'c', 'e', 'n', 0)")
    conn.commit()
    d5 = ft.overview(t2 + 5000)
    bad = [r for r in d5["recent"] if r["started_at"] == 1]
    ck("脏专注记录不拖垮统计与列表", d5.get("ok") is True and len(bad) == 1
       and bad[0]["minutes"] == 0 and bad[0]["coins"] == 0 and bad[0]["task"] == "123"
       and bad[0]["status"] == "completed", bad)


def section_concurrency() -> None:
    fresh_db("conc")
    ft.start(phase="focus", minutes=1, task="并发", now_ms=T0)
    n = 12
    barrier = threading.Barrier(n)
    res: list[dict] = []
    lock = threading.Lock()

    def worker():
        try:
            barrier.wait(timeout=5)
            r = ft.overview(T0 + 61000)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": str(exc)}
        with lock:
            res.append(r)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    ck("12 线程并发轮询全部返回 ok", len(res) == n and all(r.get("ok") is True for r in res),
       [(r.get("ok"), r.get("error")) for r in res[:3]])
    ck("并发结算只真正落库一次", sum(1 for r in res if r.get("settled") is True) == 1,
       [r.get("settled") for r in res])
    o = ft.overview(T0 + 62000)
    ev = o["last_event"]
    conn = db.get_conn()
    rows = conn.execute("SELECT COUNT(*) AS c FROM focus_sessions WHERE kind='focus' AND started_at=?", (T0,)).fetchone()
    care_log = conn.execute("SELECT COUNT(*) AS c FROM pet_care_log WHERE kind='focus'").fetchone()
    ck("并发后仅 1 条专注记录/1 条养成记录/1 条日志", int(rows["c"]) == 1 and int(care_log["c"]) == 1
       and len(focus_log_lines("conc")) == 1 and o["state"]["event_seq"] == 1 and ev.get("coins") == 8
       and ev.get("exp") == 15, {"rows": int(rows["c"]), "care": int(care_log["c"]), "ev": ev})
    ck("并发后养成金币只加一次（含首次成就奖励）", pc.state_snapshot(T0 + 62000)["coins"] == 48,
       pc.state_snapshot(T0 + 62000)["coins"])
    # 模拟崩溃：奖励和记录已写，但状态没来得及保存，再次结算不能双发
    sql_exec("UPDATE focus_timer_state SET status='running', phase='focus', started_at=?, run_started_at=?, "
             "ends_at=?, remaining_sec=60, planned_sec=60, task='dup', cycle=0, event_seq=0, "
             "last_event_json='' WHERE id=1", (T0, T0, T0 + 60000))
    o2 = ft.overview(T0 + 63000)
    rows2 = conn.execute("SELECT COUNT(*) AS c FROM focus_sessions WHERE kind='focus' AND started_at=?", (T0,)).fetchone()
    care2 = conn.execute("SELECT COUNT(*) AS c FROM pet_care_log WHERE kind='focus'").fetchone()
    ck("崩溃重放不重复插记录/不发第二份奖励/不重复写日志", o2["settled"] is True
       and int(rows2["c"]) == 1 and int(care2["c"]) == 1 and len(focus_log_lines("conc")) == 1
       and pc.state_snapshot(T0 + 63000)["coins"] == 48
       and o2["last_event"]["coins"] == 0 and o2["last_event"]["exp"] == 0
       and o2["state"]["event_seq"] == 1, {"rows": int(rows2["c"]), "care": int(care2["c"]),
                                                "ev": o2["last_event"]})
    ck("重放后今日时长仍只算 1 分钟", o2["today"]["focus_min"] == 1, o2["today"])


def section_log_dirty() -> None:
    fresh_db("logdirty")
    p = TMP / "appdata" / "data-logdirty" / "focus_log.jsonl"
    p.write_text("not json\n{\"started_at\": \"x\"}\n\n", "utf-8")
    ft.start(phase="focus", minutes=1, task="坏日志", now_ms=T0)
    o = ft.overview(T0 + 60000)
    lines = p.read_text("utf-8").splitlines()
    last = json.loads(lines[-1])
    ck("focus_log 有坏行时仍能正常结算追加", o["settled"] is True and len(lines) == 4
       and last["started_at"] == T0 and last["minutes"] == 1 and last["source"] == "focus_timer", lines)
    with open(p, "a", encoding="utf-8") as f:
        f.write("garbage line\n{broken\n")
    t1 = T0 + 10 * MIN
    ft.start(phase="focus", minutes=1, task="坏日志2", now_ms=t1)
    o2 = ft.overview(t1 + 60000)
    ck("坏行之后继续扫描到已有 started_at 不错判", o2["settled"] is True
       and o2["last_event"]["coins"] == 8 and len(focus_log_lines("logdirty")) >= 5, o2["last_event"])


def section_gate() -> None:
    fresh_db("gate")
    real_now = int(time.time() * 1000)
    ft.start(phase="focus", minutes=1, task="别打扰闸门", now_ms=real_now)
    u1 = features.focus_until()
    ck("专注舱专注中走别打扰闸门", u1 > real_now + 30000, u1 - real_now)
    ft.pause(real_now + 10000)
    ck("暂停后不再别打扰", features.focus_until() == 0, features.focus_until())
    ft.resume(real_now + 20000)
    ck("继续后恢复别打扰", features.focus_until() > real_now + 30000)
    ft.end_timer(real_now + 25000)
    ck("收尾后解放别打扰", features.focus_until() == 0)
    ft.start(phase="focus", minutes=1, task="自动休息", auto_next=True, now_ms=real_now + 30000)
    o = ft.overview(real_now + 95000)
    ck("专注完成自动进休息时不算专注闸门", o["state"]["phase"] == "short_break"
       and o["state"]["status"] == "running" and features.focus_until() == 0, o["state"])
    ft.end_timer(real_now + 96000)
    r = features.set_focus(features.FocusIn(minutes=2))
    ck("旧手动别打扰仍可用", r.get("ok") is True and r.get("on") is True and features.focus_until() > real_now)
    r0 = features.set_focus(features.FocusIn(minutes=0))
    ck("旧手动别打扰可关闭", r0.get("on") is False and features.focus_until() == 0)


def section_api() -> None:
    fresh_db("api")
    g = focus_api.get_focus_timer()
    ck("GET /api/focus/timer 形状", g.get("ok") is True and "state" in g and "prefs" in g
       and "week" in g and "notes" in g, list(g.keys())[:10])
    r = focus_api.post_focus_prefs({"focus_min": 25, "daily_goal_min": 50})
    ck("POST /api/focus/prefs 正常", r.get("ok") is True and r["prefs"]["daily_goal_min"] == 50)
    rb = focus_api.post_focus_prefs({"focus_min": "abc"})
    ck("POST /api/focus/prefs 非法拒绝", rb.get("ok") is False and rb.get("code") == "bad_pref")
    rs = focus_api.post_focus_timer_start({"phase": "focus", "minutes": 1, "task": "接口测试"})
    ck("POST /api/focus/timer/start 开始", rs.get("ok") is True and rs["state"]["status"] == "running"
       and rs["state"]["task"] == "接口测试", rs.get("state"))
    rb2 = focus_api.post_focus_timer_start({"minutes": 5})
    ck("进行中重复开始忙拒绝", rb2.get("ok") is False and rb2.get("code") == "busy")
    sn = focus_api.get_focus_timer_snapshot()
    ck("GET /api/focus/timer/snapshot 进行中", sn.get("ok") is True and sn.get("status") == "running"
       and sn.get("phase") == "focus" and sn.get("task") == "接口测试", sn)
    rp = focus_api.post_focus_timer_pause({})
    ck("POST pause 暂停", rp.get("ok") is True and rp["state"]["status"] == "paused")
    rr = focus_api.post_focus_timer_resume({})
    ck("POST resume 继续", rr.get("ok") is True and rr["state"]["status"] == "running")
    rn = focus_api.post_focus_note({"text": "接口纸条"})
    nid = rn.get("note_id")
    ck("POST /api/focus/notes 写入", rn.get("ok") is True and isinstance(nid, int) and nid > 0
       and any(x["text"] == "接口纸条" for x in rn["notes"]), rn.get("notes"))
    rnd = focus_api.post_focus_note_done(nid)
    ck("POST /api/focus/notes/{id}/done 划掉", rnd.get("ok") is True
       and all(x["id"] != nid for x in rnd.get("notes", [])), rnd.get("notes"))
    rb_note = focus_api.post_focus_note({"text": "  "})
    ck("POST /api/focus/notes 空白拒绝", rb_note.get("ok") is False and rb_note.get("code") == "empty")
    re = focus_api.post_focus_timer_end({})
    ck("POST end 提前收尾", re.get("ok") is True and re["state"]["status"] == "idle", re.get("message"))
    real_now = int(time.time() * 1000)
    focus_api.post_focus_timer_start({"phase": "focus", "minutes": 1, "task": "接口完成"})
    start_real = ft.overview(real_now)["state"]["started_at"]
    o = ft.overview(start_real + 61000)
    ck("接口开始的一轮可由后台结算", o["settled"] is True and o["last_event"]["phase"] == "focus"
       and o["last_event"]["minutes"] == 1, o.get("last_event"))
    rsn = focus_api.post_focus_session_note({"text": "接口心得", "session_id": o["last_event"]["session_id"]})
    ck("POST /api/focus/sessions/note 保存心得", rsn.get("ok") is True
       and rsn["recent"][0]["note"] == "接口心得", rsn.get("message"))
    # 带额外字段/空 body 不崩
    ck("空 body 暂停/继续/收尾不崩", focus_api.post_focus_timer_pause({}).get("code") == "not_running"
       and focus_api.post_focus_timer_resume({}).get("code") == "not_paused"
       and focus_api.post_focus_timer_end({}).get("code") == "not_running")


def main() -> int:
    try:
        section_init()
        section_prefs()
        section_start_pause_resume()
        section_validation()
        section_auto_cycle()
        section_early_end()
        section_break_rules()
        section_notes()
        section_session_note()
        section_week_stats()
        section_dirty_and_rollback()
        section_concurrency()
        section_log_dirty()
        section_gate()
        section_api()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k657_focus_next", "passed": passed, "failed": failed, "total": len(RESULTS), "results": RESULTS}
    (OUT / "k657_focus_next.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK657 focus next: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())