# -*- coding: utf-8 -*-
"""K457–K476 后端验证：不记仇的小假期（1/3/7 天、挂起自动通道、不攒提醒、自动结算/提前回来、四路门禁）。

运行：python -X utf8 scripts/test_k457_forgiving_absence.py
输出：eval/autonomy/k457_forgiving_absence_backend.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k457-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
DAY = 24 * 3600 * 1000


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:360] if detail != "" else ""), flush=True)


def main() -> int:
    from fastapi import HTTPException
    from app import db
    from app import settings_store as s
    from app.api import features as feat
    from app.assistant import autonomy
    from app.core import context_etiquette as eti
    from app.core import forgiving_absence as fa
    from app.core import gentle_reminders as gr
    from app.safety import foreground as fg
    from app.safety import frequency as freq
    from app.tasks import presence_state as ps

    for k, v in {
        "ui.focus_auto": "0", "ui.focus_until": "0", "ui.focus_manual": "0",
        "proactive.quiet_respect": "0", "etiquette.enabled": "1", "etiquette.rules": "",
        "guardian.paused": "0", "assistant.enabled": "0", "assistant.autonomy_enabled": "1",
        "assistant.autonomy_lead_chat": "1", "grace.away": "",
    }.items():
        s.set(k, v)
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            s.set(f"reminder.{k}_{suf}", "0")

    t0 = int(time.mktime((2026, 12, 21, 10, 0, 0, 0, 0, -1)) * 1000)
    now_real = int(time.time() * 1000)
    free_ctx = lambda: {"exe": "explorer.exe", "cls": "", "fullscreen": False,
                        "reason": "not-fullscreen", "self": False}
    orig_ctx = fg.context

    # A1 路由
    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_routes_registered",
       {"/api/pet/grace", "/api/pet/grace/away", "/api/pet/grace/back"}.issubset(paths),
       sorted(p for p in paths if "grace" in p))

    # A2 默认快照：日常、选项 1/3/7、文案齐全、失败安全读取
    snap = fa.snapshot(now_ms=t0)
    keys_expected = {"ok", "phase", "active", "away", "welcome", "days", "started_at", "until",
                     "until_text", "remaining_ms", "remaining_text", "returned_at", "returned_days",
                     "normal_line", "away_line", "away_sub", "returned_line", "welcome_line",
                     "limits_note", "options", "updated_at"}
    ck("A2_normal_snapshot_shape",
       snap.get("ok") is True and snap.get("phase") == "normal" and snap.get("active") is False
       and snap.get("away") is False and snap.get("welcome") is False and snap.get("days") == 0
       and snap.get("until") == 0 and snap.get("until_text") == ""
       and snap.get("options") == [1, 3, 7] and set(snap.keys()) == keys_expected
       and "不攒提醒" in snap.get("normal_line", "") and "不会" not in snap.get("normal_line", "")
       and "本地" in snap.get("limits_note", ""), snap)

    # A3 非法天数拒绝，状态不变
    bad = []
    for v in (0, 2, 8, -1, 2.5, True, None, "", "3x", "03", " 2 "):
        try:
            fa.start(v, now_ms=t0)
            bad.append((repr(v), "accepted"))
        except ValueError:
            pass
    after_bad = fa.snapshot(now_ms=t0 + 1000)
    ck("A3_invalid_days_rejected_state_unchanged",
       not bad and after_bad.get("phase") == "normal" and s.get("grace.away", "") == "",
       {"accepted_bad": bad, "state": s.get("grace.away", "")})

    # A4 开始 3 天：时刻、文案、剩余时间
    st3 = fa.start(3, now_ms=t0)
    until3 = t0 + 3 * DAY
    ck("A4_start_3_days",
       st3.get("phase") == "away" and st3.get("active") is True and st3.get("away") is True
       and st3.get("days") == 3 and st3.get("started_at") == t0 and st3.get("until") == until3
       and st3.get("remaining_ms") == 3 * DAY and st3.get("remaining_text") == "还有 3 天"
       and len(st3.get("until_text", "")) >= 6 and "月" in st3.get("until_text", "")
       and "不攒提醒" in st3.get("away_line", "")
       and "不用补" in st3.get("away_sub", "") and st3.get("welcome_line") == "",
       st3)

    # A5 通道门禁：自动拒，手动/卡片/打开永远放行，quiet_reason 统一
    auto_ch = ("proactive", "auto", "greet", "tick")
    auto_ok = {c: fa.allows(c, now_ms=t0 + 1000) for c in auto_ch}
    manual_ok = {c: fa.allows(c, now_ms=t0 + 1000) for c in fa.MANUAL_CHANNELS}
    ck("A5_channel_gate_auto_blocked_manual_allowed",
       not any(auto_ok.values()) and all(manual_ok.values())
       and fa.suppresses("proactive", now_ms=t0 + 1000) is True
       and fa.suppresses("manual", now_ms=t0 + 1000) is False
       and fa.quiet_reason(now_ms=t0 + 1000) == "grace_away",
       {"auto": auto_ok, "manual": manual_ok})

    # A6 假期中快照稳定、剩余时间随时长变化
    s2 = fa.snapshot(now_ms=t0 + 3600 * 1000)
    b2 = fa.brief(now_ms=t0 + 3600 * 1000)
    ck("A6_away_persists_and_counts_down",
       s2.get("phase") == "away" and s2.get("days") == 3 and s2.get("until") == until3
       and s2.get("remaining_ms") == until3 - (t0 + 3600 * 1000)
       and s2.get("remaining_text") == "还有 2 天 23 小时"
       and b2 == {"phase": "away", "active": True, "welcome": False, "until": until3,
                  "until_text": s2.get("until_text")}, {"snap": s2, "brief": b2})

    # A7 到期前 1ms 仍在假期
    s_before = fa.snapshot(now_ms=until3 - 1)
    ck("A7_before_until_still_away",
       s_before.get("phase") == "away" and s_before.get("active") is True
       and s_before.get("remaining_ms") == 1 and s_before.get("remaining_text") == "不到 1 小时",
       s_before)

    # A8 到期自动结算：进入欢迎回来，不补旧提醒
    s_due = fa.snapshot(now_ms=until3)
    ck("A8_auto_settle_at_until",
       s_due.get("phase") == "returned" and s_due.get("welcome") is True
       and s_due.get("away") is False and s_due.get("active") is False
       and s_due.get("until") == 0 and s_due.get("days") == 0
       and s_due.get("returned_at") == until3 and s_due.get("returned_days") == 3
       and "欢迎回来" in s_due.get("welcome_line", "")
       and "没记欠账" in s_due.get("welcome_line", "")
       and "从零开始" in s_due.get("returned_line", "")
       and fa.allows("proactive", now_ms=until3) is True,
       s_due)

    # A9 欢迎窗口 24h：边界内仍在，超过 1ms 回日常
    s_edge = fa.snapshot(now_ms=until3 + 24 * 3600 * 1000)
    s_over = fa.snapshot(now_ms=until3 + 24 * 3600 * 1000 + 1)
    ck("A9_welcome_window_24h_then_normal",
       s_edge.get("phase") == "returned" and s_edge.get("welcome") is True
       and s_over.get("phase") == "normal" and s_over.get("welcome") is False
       and s_over.get("returned_at") == 0 and s_over.get("returned_days") == 0
       and s_over.get("welcome_line") == "", {"edge": s_edge.get("phase"), "over": s_over})

    # A10 提前回来：欢迎文案 + 幂等
    fa.start(7, now_ms=t0)
    back1 = fa.end_early(now_ms=t0 + 2 * 3600 * 1000)
    back2 = fa.end_early(now_ms=t0 + 5 * 3600 * 1000)
    ck("A10_end_early_returned_and_idempotent",
       back1.get("phase") == "returned" and back1.get("returned_at") == t0 + 2 * 3600 * 1000
       and back1.get("returned_days") == 7 and back1.get("until") == 0
       and back2.get("phase") == "returned" and back2.get("returned_at") == back1.get("returned_at")
       and back2.get("returned_days") == 7, {"back1": back1, "back2": back2})

    # A11 日常状态提前回来：幂等、不伪造欢迎
    fa.reset_for_test()
    noop = fa.end_early(now_ms=t0)
    ck("A11_end_early_normal_noop",
       noop.get("phase") == "normal" and noop.get("returned_at") == 0
       and noop.get("welcome_line") == "" and s.get("grace.away", "") == "", noop)

    # A12 欢迎期内再开新假期：清掉旧 returned，按新天数重新算
    fa.start(1, now_ms=t0)
    fa.end_early(now_ms=t0 + 1000)
    again = fa.start("3", now_ms=t0 + 2000)
    ck("A12_start_after_returned_resets",
       again.get("phase") == "away" and again.get("days") == 3
       and again.get("started_at") == t0 + 2000 and again.get("until") == t0 + 2000 + 3 * DAY
       and again.get("returned_at") == 0 and again.get("returned_days") == 0,
       again)

    # A13 开始假期重置提醒：清 pending/snooze/next_at，保留 last_done_at 与开关
    fa.reset_for_test()
    for k, v in {"reminder.water_on": "1", "reminder.water_minutes": "60",
                 "reminder.water_pending": "1", "reminder.water_snooze_until": str(t0 + 999999),
                 "reminder.water_next_at": str(t0 - 100000), "reminder.water_last_done_at": "1234567",
                 "reminder.stand_on": "1", "reminder.stand_pending": "1",
                 "reminder.stand_snooze_until": str(t0 + 888888),
                 "reminder.stand_next_at": str(t0 - 200000)}.items():
        s.set(k, v)
    with mock.patch.object(fg, "context", free_ctx):
        st_away = fa.start(3, now_ms=t0)
        rem_vals = {k: str(s.get(f"reminder.{k}", "")) for k in (
            "water_pending", "water_snooze_until", "water_next_at", "water_last_done_at",
            "water_on", "water_minutes", "stand_pending", "stand_snooze_until", "stand_next_at",
            "stand_on")}
    ck("A13_start_resets_reminder_schedule",
       st_away.get("phase") == "away"
       and rem_vals["water_pending"] == "0" and rem_vals["water_snooze_until"] == "0"
       and rem_vals["water_next_at"] == "0" and rem_vals["water_last_done_at"] == "1234567"
       and rem_vals["water_on"] == "1" and rem_vals["water_minutes"] == "60"
       and rem_vals["stand_pending"] == "0" and rem_vals["stand_snooze_until"] == "0"
       and rem_vals["stand_next_at"] == "0" and rem_vals["stand_on"] == "1", rem_vals)

    # A14 假期中提醒安静 grace_away；回来当天从零开始，不补旧提醒
    with mock.patch.object(fg, "context", free_ctx):
        st_mid = gr.status(now_ms=t0 + 24 * 3600 * 1000)
        t_ret = t0 + 3 * DAY
        st_ret = gr.status(now_ms=t_ret + 1000)
        st_ret2 = gr.status(now_ms=t_ret + 2000)
    wmid = [x for x in st_mid.get("items", []) if x["kind"] == "water"][0]
    wret = [x for x in st_ret.get("items", []) if x["kind"] == "water"][0]
    sret = [x for x in st_ret.get("items", []) if x["kind"] == "stand"][0]
    ck("A14_reminders_quiet_during_away_then_fresh_after",
       st_mid.get("quiet") == "grace_away" and st_mid.get("reminders") == []
       and wmid.get("pending") is False and wmid.get("due") is False
       and st_ret.get("quiet") == "" and st_ret.get("reminders") == []
       and wret.get("pending") is False and wret.get("due") is False
       and wret.get("next_at") == t_ret + 1000 + 60 * 60000
       and sret.get("pending") is False and sret.get("due") is False
       and sret.get("next_at", 0) > t_ret
       and st_ret2.get("reminders") == [],
       {"mid": {"quiet": st_mid.get("quiet"), "w": wmid}, "ret": {"quiet": st_ret.get("quiet"), "w": wret}})

    # A15 提前回来也清提醒时间表（在假期里手动挂起/延后过，回来不补）
    fa.reset_for_test()
    for k, v in {"reminder.water_on": "1", "reminder.water_minutes": "60",
                 "reminder.water_pending": "1", "reminder.water_snooze_until": str(t0 + 777777),
                 "reminder.water_next_at": str(t0 - 50000)}.items():
        s.set(k, v)
    with mock.patch.object(fg, "context", free_ctx):
        fa.start(7, now_ms=t0)
        # 模拟假期中手工操作留下的挂起
        s.set("reminder.water_pending", "1")
        s.set("reminder.water_snooze_until", str(t0 + 777777))
        s.set("reminder.water_next_at", str(t0 - 50000))
        b = fa.end_early(now_ms=t0 + 3600 * 1000)
        vals = {k: str(s.get(f"reminder.water_{k}", "")) for k in ("pending", "snooze_until", "next_at")}
        st_ = gr.status(now_ms=t0 + 3600 * 1000 + 1000)
    ck("A15_end_early_resets_reminder_schedule",
       b.get("phase") == "returned" and vals == {"pending": "0", "snooze_until": "0", "next_at": "0"}
       and st_.get("quiet") == "" and st_.get("reminders") == [],
       {"vals": vals, "reminders": st_.get("reminders")})

    # A16 主动消息频率：假期中 can_fire=False，回来 True
    fa.reset_for_test()
    orig_quiet = freq.is_quiet_time
    freq.is_quiet_time = lambda *a, **k: False
    try:
        with mock.patch.object(fg, "context", free_ctx):
            fa.start(1, now_ms=now_real)
            fire_away = freq.can_fire("sid_k457", "greet", cooldown_hours=0, daily_limit=99)
            fa.end_early(now_ms=now_real + 1000)
            fire_back = freq.can_fire("sid_k457", "greet", cooldown_hours=0, daily_limit=99)
    finally:
        freq.is_quiet_time = orig_quiet
    ck("A16_frequency_gate_blocks_away_allows_back",
       fire_away is False and fire_back is True, {"away": fire_away, "back": fire_back})

    # A17 自主探索：gate 字段、自动 tick 跳过 grace_away、手动 force 不受拦
    fa.reset_for_test()
    conn = db.get_conn()
    sid = "sid_k457"
    conn.execute("INSERT OR REPLACE INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid, now_real - 3600000, now_real - 3600000, "active"))
    conn.commit()
    with mock.patch.object(fg, "context", free_ctx):
        fa.start(3, now_ms=now_real)
        g_away = autonomy._gate_state(conn, now_real + 500)
        r_skip = autonomy.tick(sid, now_ms=now_real + 1000, force=False, allow_lead=False)
        g_force = autonomy._gate_state(conn, now_real + 1500)
        r_force = autonomy.tick(sid, now_ms=now_real + 2000, force=True, allow_lead=False)
        fa.end_early(now_ms=now_real + 3000)
        g_back = autonomy._gate_state(conn, now_real + 3500)
    ck("A17_autonomy_gate_and_tick_skip",
       g_away.get("grace") is True and g_away.get("grace_reason") == "grace_away"
       and g_away.get("quiet") is True
       and r_skip.get("skipped") == "grace_away" and r_skip.get("created") is None
       and g_force.get("grace") is True
       and r_force.get("skipped") != "grace_away"
       and g_back.get("grace") is False and g_back.get("grace_reason") == ""
       and g_back.get("quiet") is False,
       {"gate_away": g_away, "skip": r_skip.get("skipped"), "force": r_force.get("skipped"),
        "gate_back": g_back})

    # A18 chat_with_lead：自动路径假期中跳过；手动不受影响（走到手动分支即非 skipped）
    fa.reset_for_test()
    orig_lead = autonomy._lead_ready
    autonomy._lead_ready = lambda: ("lead_x", "小布", "")
    try:
        with mock.patch.object(fg, "context", free_ctx):
            fa.start(1, now_ms=now_real)
            c_auto = autonomy.chat_with_lead(sid, manual=False, blocking=False, now_ms=now_real + 1000)
    finally:
        autonomy._lead_ready = orig_lead
    ck("A18_chat_with_lead_auto_skips_grace",
       c_auto.get("ok") is True and c_auto.get("skipped") == "grace_away",
       c_auto)

    # A19 在场状态：away_holiday 优先于普通安静/全屏，不触发回来问候；专注仍最高优先
    fa.reset_for_test()
    orig_idle = ps.idle_seconds
    orig_sess = feat.focus_session_status
    orig_manual = feat.manual_focus_on
    noon_tm = time.struct_time((2026, 12, 21, 12, 0, 0, 0, 0, -1))
    try:
        ps.idle_seconds = lambda: 0
        feat.focus_session_status = lambda: {"on": False}
        feat.manual_focus_on = lambda: False
        with mock.patch.object(fg, "context", free_ctx):
            fa.start(3, now_ms=now_real)
            with mock.patch.object(ps.time, "localtime", return_value=noon_tm):
                with mock.patch.object(ps.time, "monotonic", return_value=1000.0):
                    p_away = ps.snapshot()
                    feat.manual_focus_on = lambda: True
                    p_manual = ps.snapshot()
                    feat.focus_session_status = lambda: {"on": True, "left_min": 20}
                    p_focus = ps.snapshot()
                    feat.focus_session_status = lambda: {"on": False}
                    feat.manual_focus_on = lambda: False
                    fa.end_early(now_ms=now_real + 1000)
                    p_back = ps.snapshot()
    finally:
        ps.idle_seconds = orig_idle
        feat.focus_session_status = orig_sess
        feat.manual_focus_on = orig_manual
    ck("A19_presence_away_holiday_priority_no_greet",
       p_away.get("state") == "away_holiday" and p_away.get("grace_away") is True
       and p_away.get("greet") is False and "你出门了" in p_away.get("label", "")
       and p_away.get("grace_until_text") and "到" in p_away.get("label", "")
       and p_manual.get("state") == "away_holiday"
       and p_focus.get("state") == "focus"
       and p_back.get("state") in ("active", "back") and p_back.get("grace_away") is False,
       {"away": p_away, "manual": p_manual.get("state"), "focus": p_focus.get("state"),
        "back": p_back.get("state")})

    # A20 pet_action：假期中优先返回 away，说明不攒提醒不记欠账；回来后不再返回 away
    fa.reset_for_test()
    orig_sess2 = feat.focus_session_status
    feat.focus_session_status = lambda: {"on": False}
    try:
        with mock.patch.object(fg, "context", free_ctx):
            fa.start(3, now_ms=now_real)
            act_away = feat.pet_action()
            fa.end_early(now_ms=now_real + 1000)
            act_back = feat.pet_action()
    finally:
        feat.focus_session_status = orig_sess2
    ck("A20_pet_action_away_and_back",
       act_away.get("id") == "away" and act_away.get("name") == "它自己在待着"
       and "小假期中" in act_away.get("why", "") and "不攒提醒" in act_away.get("why", "")
       and "不记欠账" in act_away.get("why", "") and act_away.get("emotion") == "calm"
       and act_back.get("id") != "away",
       {"away": act_away, "back": act_back})

    # A21 API 函数：GET、POST away、非法 400、POST back
    fa.reset_for_test()
    orig_now = fa._now_ms
    fa._now_ms = lambda: t0
    code400 = 0
    try:
        api0 = feat.pet_grace()
        api_away = feat.pet_grace_away(feat.GraceAwayIn(days=3))
        api_get = feat.pet_grace()
        try:
            feat.pet_grace_away(feat.GraceAwayIn(days=2))
        except HTTPException as exc:
            code400 = int(exc.status_code)
        api_back = feat.pet_grace_back()
    finally:
        fa._now_ms = orig_now
    ck("A21_api_get_post_shape_and_400",
       api0.get("phase") == "normal" and api_away.get("ok") is True
       and api_away.get("phase") == "away" and api_get.get("phase") == "away"
       and api_get.get("days") == 3 and code400 == 400
       and api_back.get("phase") == "returned" and api_back.get("returned_days") == 3,
       {"code400": code400, "away": api_away.get("phase"), "back": api_back.get("phase")})

    # A22 损坏/半截状态失败安全：按日常处理，不抛错、不卡死
    bad_cases = [
        "{bad",
        "[]",
        json.dumps({"until": t0 + DAY, "days": 2, "started_at": t0}),
        json.dumps({"until": t0, "days": 3, "started_at": t0}),
        json.dumps({"until": t0 + DAY, "days": 3, "started_at": t0 + 2 * DAY}),
        json.dumps({"returned_at": t0, "returned_days": 0}),
        json.dumps({"until": -5, "days": 3, "started_at": t0}),
    ]
    phases = []
    for raw in bad_cases:
        s.set("grace.away", raw)
        phases.append(fa.snapshot(now_ms=t0 + 1000).get("phase"))
    fa.reset_for_test()
    ck("A22_corrupt_state_fails_safe_normal",
       phases == ["normal"] * len(bad_cases), dict(zip([str(x)[:40] for x in bad_cases], phases)))

    # A23 隐私与静态边界：不联网/不调模型/不读屏幕标题/不存位置历史，只存一个到期状态
    src = (ROOT / "app" / "core" / "forgiving_absence.py").read_text(encoding="utf-8")
    bad_imports = [k for k in ("import requests", "import httpx", "import urllib", "import socket",
                               "openai", "sqlite3", "execute(", "connect(", "GetWindowText",
                               "psutil", "win32gui", "location", "visited", "history", "geo")
                   if k.lower() in src.lower()]
    fa.reset_for_test()
    fa.start(3, now_ms=t0)
    raw_state = str(s.get("grace.away", ""))
    snap_json = json.dumps(fa.snapshot(now_ms=t0 + 1000), ensure_ascii=False)
    leak_keys = [k for k in ('"exe"', '"cls"', '"title"', '"window', '"location"', '"history"',
                             '"ip"', '"geo"') if k in snap_json]
    ck("A23_privacy_and_static_boundaries",
       not bad_imports and not leak_keys and len(raw_state) < 200
       and raw_state.startswith("{") and "grace_away" in src,
       {"bad": bad_imports, "leak": leak_keys, "raw": raw_state[:160]})

    # A24 幂等与确定性：同一 now 重复快照一致、重复 start 不漂移、reset_for_grace 返回值与保留项
    fa.reset_for_test()
    a1 = fa.start(1, now_ms=t0)
    a2 = fa.start(1, now_ms=t0)
    raw_once = s.get("grace.away", "")
    snap_x = fa.snapshot(now_ms=t0 + 12345)
    snap_y = fa.snapshot(now_ms=t0 + 12345)
    s.set("reminder.water_last_done_at", "999999")
    s.set("reminder.water_pending", "1")
    rz = gr.reset_for_grace(t0 + 500)
    ck("A24_idempotent_snapshot_and_reset_for_grace",
       a1 == a2 and raw_once == s.get("grace.away", "") and snap_x == snap_y
       and rz == {"ok": True, "reset": ["water", "stand"], "at": t0 + 500}
       and str(s.get("reminder.water_pending", "")) == "0"
       and str(s.get("reminder.water_snooze_until", "")) == "0"
       and str(s.get("reminder.water_next_at", "")) == "0"
       and str(s.get("reminder.water_last_done_at", "")) == "999999",
       {"a_equal": a1 == a2, "snap_equal": snap_x == snap_y, "reset": rz})

    fa.reset_for_test()
    passed = sum(1 for r in RESULTS if r["ok"])
    out = {
        "suite": "K457-K476 不记仇的小假期 后端",
        "generated_at": int(time.time() * 1000),
        "total": len(RESULTS),
        "passed": passed,
        "all_ok": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k457_forgiving_absence_backend.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nK457 backend: %d/%d passed -> %s" % (passed, len(RESULTS), out_path))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())