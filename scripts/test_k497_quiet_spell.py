# -*- coding: utf-8 -*-
"""K497–K516 后端验证：安静一会儿（30/60/120 分钟、挂起不丢提醒、自动结算/提前结束、四路门禁）。

运行：python -X utf8 scripts/test_k497_quiet_spell.py
输出：eval/autonomy/k497_quiet_spell_backend.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k497-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
MIN = 60 * 1000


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
    from app.core import forgiving_absence as fa
    from app.core import gentle_reminders as gr
    from app.core import quiet_spell as qs
    from app.safety import foreground as fg
    from app.safety import frequency as freq
    from app.tasks import presence_state as ps

    for k, v in {
        "ui.focus_auto": "0", "ui.focus_until": "0", "ui.focus_manual": "0",
        "proactive.quiet_respect": "0", "etiquette.enabled": "1", "etiquette.rules": "",
        "guardian.paused": "0", "assistant.enabled": "0", "assistant.autonomy_enabled": "1",
        "assistant.autonomy_lead_chat": "1", "grace.away": "", "quiet.spell": "",
    }.items():
        s.set(k, v)
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            s.set(f"reminder.{k}_{suf}", "0")

    t0 = int(time.mktime((2026, 12, 21, 10, 0, 0, 0, 0, -1)) * 1000)
    now_real = int(time.time() * 1000)
    free_ctx = lambda: {"exe": "explorer.exe", "cls": "", "fullscreen": False,
                        "reason": "not-fullscreen", "self": False}
    orig_fg_ctx = fg.context

    # B1 路由
    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("B1_routes_registered",
       {"/api/pet/quiet", "/api/pet/quiet/start", "/api/pet/quiet/stop"}.issubset(paths),
       sorted(p for p in paths if "quiet" in p))

    # B2 默认快照
    qs.reset_for_test()
    snap = qs.snapshot(now_ms=t0)
    expect_keys = {"ok", "phase", "active", "ended", "minutes", "started_at", "until", "until_text",
                   "remaining_ms", "remaining_text", "ended_at", "ended_minutes", "quiet_label",
                   "normal_line", "active_line", "active_sub", "ended_line", "limits_note",
                   "options", "option_items", "updated_at"}
    ck("B2_normal_snapshot_shape",
       snap.get("ok") is True and snap.get("phase") == "normal" and snap.get("active") is False
       and snap.get("ended") is False and snap.get("minutes") == 0 and snap.get("until") == 0
       and snap.get("until_text") == "" and snap.get("options") == [30, 60, 120]
       and [x["minutes"] for x in snap.get("option_items", [])] == [30, 60, 120]
       and [x["label"] for x in snap.get("option_items", [])] == ["安静 30 分", "安静 1 时", "安静 2 时"]
       and set(snap.keys()) == expect_keys
       and "不冒泡" in snap.get("normal_line", "") and "不催你" in snap.get("normal_line", "")
       and "本机" in snap.get("limits_note", "") and "不隐藏桌宠" in snap.get("limits_note", ""),
       snap)

    # B3 非法时长拒绝且状态不变
    bad = []
    for v in (0, 15, 45, 121, -30, 60.0, 30.5, True, False, None, "", "30x", "060", " 30 ", [30]):
        try:
            qs.start(v, now_ms=t0)
            bad.append((repr(v), "accepted"))
        except ValueError:
            pass
    after_bad = qs.snapshot(now_ms=t0 + 1000)
    ck("B3_invalid_minutes_rejected_state_unchanged",
       not bad and after_bad.get("phase") == "normal" and s.get("quiet.spell", "") == "",
       {"accepted_bad": bad, "state": s.get("quiet.spell", "")})

    # B4 开始 60 分钟
    st60 = qs.start(60, now_ms=t0)
    until60 = t0 + 60 * MIN
    ck("B4_start_60_minutes",
       st60.get("phase") == "quiet" and st60.get("active") is True and st60.get("ended") is False
       and st60.get("minutes") == 60 and st60.get("started_at") == t0 and st60.get("until") == until60
       and st60.get("until_text") == "11:00" and st60.get("remaining_ms") == 60 * MIN
       and st60.get("remaining_text") == "还有 1 小时" and st60.get("quiet_label") == "安静 1 小时"
       and "不冒泡" in st60.get("active_line", "") and "不走开" in st60.get("active_line", "")
       and "到点自己恢复" in st60.get("active_sub", ""), st60)

    # B5 30 / 120 分钟与跨午夜文案
    st30 = qs.start("30", now_ms=t0)
    st120 = qs.start(120, now_ms=t0)
    t23 = int(time.mktime((2026, 12, 21, 23, 0, 0, 0, 0, -1)) * 1000)
    late = qs.start(120, now_ms=t23)
    ck("B5_duration_30_120_and_cross_midnight",
       st30.get("minutes") == 30 and st30.get("until") == t0 + 30 * MIN
       and st30.get("quiet_label") == "安静 30 分钟" and st30.get("remaining_text") == "还有 30 分钟"
       and st120.get("minutes") == 120 and st120.get("until") == t0 + 120 * MIN
       and st120.get("until_text") == "12:00" and st120.get("quiet_label") == "安静 2 小时"
       and st120.get("remaining_text") == "还有 2 小时"
       and late.get("until_text") == "明天 01:00" and late.get("minutes") == 120,
       {"st30": st30.get("until_text"), "st120": st120.get("until_text"), "late": late.get("until_text")})

    # B6 通道门禁
    qs.start(60, now_ms=t0)
    auto_ch = ("proactive", "auto", "greet", "tick")
    auto_ok = {c: qs.allows(c, now_ms=t0 + 1000) for c in auto_ch}
    manual_ok = {c: qs.allows(c, now_ms=t0 + 1000) for c in qs.MANUAL_CHANNELS}
    ck("B6_channel_gate_auto_blocked_manual_allowed",
       not any(auto_ok.values()) and all(manual_ok.values())
       and qs.suppresses("proactive", now_ms=t0 + 1000) is True
       and qs.suppresses("manual", now_ms=t0 + 1000) is False
       and qs.quiet_reason(now_ms=t0 + 1000) == "quiet_spell",
       {"auto": auto_ok, "manual": manual_ok})

    # B7 倒计时与 brief
    s_mid = qs.snapshot(now_ms=t0 + 5 * MIN)
    qs.start(120, now_ms=t0)
    s_65 = qs.snapshot(now_ms=t0 + 55 * MIN)
    b_65 = qs.brief(now_ms=t0 + 55 * MIN)
    ck("B7_countdown_and_brief",
       s_mid.get("remaining_text") == "还有 55 分钟" and s_mid.get("minutes") == 60
       and s_65.get("remaining_text") == "还有 1 小时 5 分钟"
       and b_65 == {"phase": "quiet", "active": True, "minutes": 120, "until": t0 + 120 * MIN,
                    "until_text": "12:00"},
       {"s_mid": s_mid.get("remaining_text"), "s65": s_65.get("remaining_text"), "brief": b_65})

    # B8 到期前 1ms 仍安静
    until120 = t0 + 120 * MIN
    s_before = qs.snapshot(now_ms=until120 - 1)
    ck("B8_before_until_still_active",
       s_before.get("active") is True and s_before.get("phase") == "quiet"
       and s_before.get("remaining_ms") == 1 and s_before.get("remaining_text") == "还有 1 分钟",
       s_before)

    # B9 到期自动结算为刚结束
    s_due = qs.snapshot(now_ms=until120)
    ck("B9_auto_settle_at_until_ended",
       s_due.get("phase") == "ended" and s_due.get("ended") is True and s_due.get("active") is False
       and s_due.get("until") == 0 and s_due.get("minutes") == 0
       and s_due.get("ended_at") == until120 and s_due.get("ended_minutes") == 120
       and "安静结束" in s_due.get("ended_line", "") and "没攒提醒" in s_due.get("ended_line", "")
       and qs.allows("proactive", now_ms=until120) is True
       and qs.suppresses("proactive", now_ms=until120) is False
       and qs.quiet_reason(now_ms=until120) == "", s_due)

    # B10 刚结束窗口 5 分钟，超过回日常
    s_edge = qs.snapshot(now_ms=until120 + qs.ENDED_WINDOW_MS)
    s_over = qs.snapshot(now_ms=until120 + qs.ENDED_WINDOW_MS + 1)
    ck("B10_ended_window_5min_then_normal",
       s_edge.get("phase") == "ended" and s_edge.get("ended") is True
       and s_over.get("phase") == "normal" and s_over.get("ended") is False
       and s_over.get("ended_at") == 0 and s_over.get("ended_minutes") == 0,
       {"edge": s_edge.get("phase"), "over": s_over.get("phase")})

    # B11 提前结束 + 幂等
    qs.start(60, now_ms=t0)
    stop1 = qs.stop(now_ms=t0 + 10 * MIN)
    stop2 = qs.stop(now_ms=t0 + 12 * MIN)
    ck("B11_stop_early_ended_and_idempotent",
       stop1.get("phase") == "ended" and stop1.get("ended_at") == t0 + 10 * MIN
       and stop1.get("ended_minutes") == 60 and stop1.get("until") == 0
       and stop2.get("phase") == "ended" and stop2.get("ended_at") == stop1.get("ended_at")
       and stop2.get("ended_minutes") == 60 and qs.allows("proactive", now_ms=t0 + 12 * MIN) is True,
       {"stop1": stop1.get("phase"), "stop2_ended_at": stop2.get("ended_at")})

    # B12 日常态 stop 幂等不伪造结束
    qs.reset_for_test()
    noop = qs.stop(now_ms=t0)
    ck("B12_stop_normal_noop",
       noop.get("phase") == "normal" and noop.get("ended_at") == 0
       and noop.get("ended_minutes") == 0 and s.get("quiet.spell", "") == "", noop)

    # B13 安静中再点按时长重新计时；刚结束后再开清掉旧 ended
    qs.start(30, now_ms=t0)
    again = qs.start(120, now_ms=t0 + 5 * MIN)
    qs.stop(now_ms=t0 + 6 * MIN)
    fresh = qs.start(30, now_ms=t0 + 7 * MIN)
    ck("B13_restart_replaces_and_clears_ended",
       again.get("started_at") == t0 + 5 * MIN and again.get("minutes") == 120
       and again.get("until") == t0 + 125 * MIN
       and fresh.get("phase") == "quiet" and fresh.get("minutes") == 30
       and fresh.get("ended_at") == 0 and fresh.get("ended_minutes") == 0,
       {"again": again.get("until"), "fresh": fresh.get("ended_at")})

    # B14 损坏/半截状态失败安全
    bad_cases = [
        "{bad", "[]", json.dumps({"until": t0 + 60 * MIN, "minutes": 15, "started_at": t0}),
        json.dumps({"until": t0, "minutes": 60, "started_at": t0}),
        json.dumps({"until": t0 + 60 * MIN, "minutes": 60, "started_at": 0}),
        json.dumps({"ended_at": t0, "ended_minutes": 0}),
        json.dumps({"ended_at": "xxx", "ended_minutes": 60}),
    ]
    bad_results = []
    for raw in bad_cases:
        qs.reset_for_test()
        s.set(qs.KEY, raw)
        sn = qs.snapshot(now_ms=t0 + 1)
        bad_results.append((raw[:30], sn.get("phase"), sn.get("active"), sn.get("ended")))
    ck("B14_corrupt_state_fail_safe",
       all(r[1] == "normal" and r[2] is False and r[3] is False for r in bad_results), bad_results)

    # B15 提醒挂起不丢：安静前已到点的喝水提醒，安静中不冒，结束后只补冒一次
    qs.reset_for_test()
    for k, v in {"reminder.water_on": "1", "reminder.water_minutes": "60",
                 "reminder.water_pending": "0", "reminder.water_snooze_until": "0",
                 "reminder.water_next_at": str(t0 - 1), "reminder.water_last_done_at": "111",
                 "reminder.stand_on": "0"}.items():
        s.set(k, v)
    with mock.patch.object(fg, "context", free_ctx):
        qs.start(60, now_ms=t0)
        st0 = gr.status(now_ms=t0)
        st_quiet = gr.status(now_ms=t0 + 10 * MIN)
        st_after = gr.status(now_ms=t0 + 60 * MIN + 500)
        st_after2 = gr.status(now_ms=t0 + 61 * MIN)
        ack = gr.ack("water", now_ms=t0 + 62 * MIN)
    w0 = [x for x in st0["items"] if x["kind"] == "water"][0]
    wq = [x for x in st_quiet["items"] if x["kind"] == "water"][0]
    wa = [x for x in st_after["items"] if x["kind"] == "water"][0]
    wa2 = [x for x in st_after2["items"] if x["kind"] == "water"][0]
    wack = [x for x in ack["items"] if x["kind"] == "water"][0]
    ck("B15_reminder_waits_then_fires_once_after_quiet",
       st0.get("quiet") == "quiet_spell" and st0.get("reminders") == []
       and w0.get("pending") is True and w0.get("suppressed") == "quiet_spell" and w0.get("due") is False
       and st_quiet.get("quiet") == "quiet_spell" and st_quiet.get("reminders") == []
       and wq.get("pending") is True and wq.get("suppressed") == "quiet_spell" and wq.get("due") is False
       and st_after.get("quiet") == "" and len(st_after.get("reminders", [])) == 1
       and st_after["reminders"][0]["kind"] == "water"
       and wa.get("pending") is True and wa.get("due") is True and wa.get("suppressed") == ""
       and wack.get("pending") is False and wack.get("due") is False
       and wack.get("next_at") == t0 + 62 * MIN + 60 * MIN,
       {"st0": w0, "quiet": wq, "after": wa, "after2_due": wa2.get("due"), "ack": wack})

    # B16 开始安静不重置提醒时间表；安静中到点只推进一次 next_at，结束不重复补冒
    qs.reset_for_test()
    for k, v in {"reminder.water_on": "1", "reminder.water_minutes": "60",
                 "reminder.water_pending": "0", "reminder.water_snooze_until": "0",
                 "reminder.water_next_at": str(t0 + 10 * MIN), "reminder.stand_on": "0"}.items():
        s.set(k, v)
    with mock.patch.object(fg, "context", free_ctx):
        qs.start(30, now_ms=t0)
        next_after_start = int(str(s.get("reminder.water_next_at", "0")))
        pending_after_start = str(s.get("reminder.water_pending", "0"))
        st_mid = gr.status(now_ms=t0 + 11 * MIN)
        st_end1 = gr.status(now_ms=t0 + 30 * MIN + 500)
        st_end2 = gr.status(now_ms=t0 + 31 * MIN)
    wm = [x for x in st_mid["items"] if x["kind"] == "water"][0]
    ck("B16_start_quiet_keeps_schedule_and_no_duplicate_after",
       next_after_start == t0 + 10 * MIN and pending_after_start == "0"
       and st_mid.get("quiet") == "quiet_spell" and wm.get("pending") is True
       and wm.get("next_at") == t0 + 11 * MIN + 60 * MIN and st_mid.get("reminders") == []
       and len(st_end1.get("reminders", [])) == 1 and len(st_end2.get("reminders", [])) == 1
       and st_end2["reminders"][0]["kind"] == "water",
       {"next_after_start": next_after_start, "mid": wm, "ends": [len(st_end1.get("reminders", [])), len(st_end2.get("reminders", []))]})

    # B17 主动消息频率：安静中 can_fire=False，提前结束 True
    qs.reset_for_test()
    orig_quiet = freq.is_quiet_time
    orig_now_qs = qs._now_ms
    freq.is_quiet_time = lambda *a, **k: False
    qs._now_ms = lambda: now_real
    try:
        with mock.patch.object(fg, "context", free_ctx):
            qs.start(30, now_ms=now_real)
            fire_quiet = freq.can_fire("sid_k497", "greet", cooldown_hours=0, daily_limit=99)
            qs.stop(now_ms=now_real + 1000)
            fire_back = freq.can_fire("sid_k497", "greet", cooldown_hours=0, daily_limit=99)
    finally:
        freq.is_quiet_time = orig_quiet
        qs._now_ms = orig_now_qs
    ck("B17_frequency_gate_blocks_quiet_allows_back",
       fire_quiet is False and fire_back is True, {"quiet": fire_quiet, "back": fire_back})

    # B18 自主探索：gate 字段、自动 tick 跳过 quiet_spell、手动 force 不受拦
    qs.reset_for_test()
    conn = db.get_conn()
    sid = "sid_k497"
    conn.execute("INSERT OR REPLACE INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid, now_real - 3600000, now_real - 3600000, "active"))
    conn.commit()
    with mock.patch.object(fg, "context", free_ctx):
        qs.start(30, now_ms=now_real)
        g_on = autonomy._gate_state(conn, now_real + 500)
        r_skip = autonomy.tick(sid, now_ms=now_real + 1000, force=False, allow_lead=False)
        g_force = autonomy._gate_state(conn, now_real + 1500)
        r_force = autonomy.tick(sid, now_ms=now_real + 2000, force=True, allow_lead=False)
        qs.stop(now_ms=now_real + 3000)
        g_back = autonomy._gate_state(conn, now_real + 3500)
    ck("B18_autonomy_gate_and_tick_skip",
       g_on.get("quiet_spell") is True and g_on.get("quiet_spell_reason") == "quiet_spell"
       and g_on.get("quiet") is True
       and r_skip.get("skipped") == "quiet_spell" and r_skip.get("created") is None
       and g_force.get("quiet_spell") is True
       and r_force.get("skipped") != "quiet_spell"
       and g_back.get("quiet_spell") is False and g_back.get("quiet_spell_reason") == ""
       and g_back.get("quiet") is False,
       {"gate_on": g_on, "skip": r_skip.get("skipped"), "force": r_force.get("skipped"),
        "gate_back": g_back})

    # B19 chat_with_lead 自动路径跳过
    qs.reset_for_test()
    orig_lead = autonomy._lead_ready
    autonomy._lead_ready = lambda: ("lead_x", "小布", "")
    try:
        with mock.patch.object(fg, "context", free_ctx):
            qs.start(30, now_ms=now_real)
            c_auto = autonomy.chat_with_lead(sid, manual=False, blocking=False, now_ms=now_real + 1000)
    finally:
        autonomy._lead_ready = orig_lead
    ck("B19_chat_with_lead_auto_skips_quiet_spell",
       c_auto.get("ok") is True and c_auto.get("skipped") == "quiet_spell", c_auto)

    # B20 在场状态：quiet_spell 优先普通安静/手动别打扰，不触发回来问候；专注仍最高
    qs.reset_for_test()
    orig_idle = ps.idle_seconds
    orig_sess = feat.focus_session_status
    orig_manual = feat.manual_focus_on
    noon_tm = time.struct_time((2026, 12, 21, 12, 0, 0, 0, 0, -1))
    qs._now_ms = lambda: now_real
    try:
        ps.idle_seconds = lambda: 0
        feat.focus_session_status = lambda: {"on": False}
        feat.manual_focus_on = lambda: False
        with mock.patch.object(fg, "context", free_ctx):
            st = qs.start(30, now_ms=now_real)
            with mock.patch.object(ps.time, "localtime", return_value=noon_tm):
                with mock.patch.object(ps.time, "monotonic", return_value=1000.0):
                    p_on = ps.snapshot()
                    feat.manual_focus_on = lambda: True
                    p_manual = ps.snapshot()
                    feat.focus_session_status = lambda: {"on": True, "left_min": 20}
                    p_focus = ps.snapshot()
                    feat.focus_session_status = lambda: {"on": False}
                    feat.manual_focus_on = lambda: False
                    qs.stop(now_ms=now_real + 1000)
                    p_back = ps.snapshot()
    finally:
        ps.idle_seconds = orig_idle
        feat.focus_session_status = orig_sess
        feat.manual_focus_on = orig_manual
        qs._now_ms = orig_now_qs
    ck("B20_presence_quiet_spell_priority_no_greet",
       p_on.get("state") == "quiet_spell" and p_on.get("quiet_spell") is True
       and p_on.get("greet") is False and "你说先安静一会儿" in p_on.get("label", "")
       and bool(p_on.get("quiet_until_text"))
       and ("到 %s 再出声" % p_on.get("quiet_until_text")) in p_on.get("label", "")
       and p_manual.get("state") == "quiet_spell"
       and p_focus.get("state") == "focus"
       and p_back.get("state") in ("active", "back") and p_back.get("quiet_spell") is False,
       {"on": p_on, "manual": p_manual.get("state"), "focus": p_focus.get("state"),
        "back": p_back.get("state"), "until": st.get("until_text")})

    # B21 pet_action：返回先安静一会儿与剩余/原因；结束后不再返回
    qs.reset_for_test()
    orig_sess2 = feat.focus_session_status
    feat.focus_session_status = lambda: {"on": False}
    qs._now_ms = lambda: now_real
    try:
        with mock.patch.object(fg, "context", free_ctx):
            qs.start(60, now_ms=now_real)
            act_on = feat.pet_action()
            qs.stop(now_ms=now_real + 1000)
            act_off = feat.pet_action()
    finally:
        feat.focus_session_status = orig_sess2
        qs._now_ms = orig_now_qs
    ck("B21_pet_action_quiet_spell_and_back",
       act_on.get("id") == "quiet_spell" and act_on.get("name") == "先安静一会儿"
       and "再出声" in act_on.get("why", "") and "不冒泡" in act_on.get("why", "")
       and "急事点它还在" in act_on.get("why", "") and act_on.get("emotion") == "calm"
       and act_off.get("id") != "quiet_spell",
       {"on": act_on, "off": act_off})

    # B22 API：GET、start、非法 400、stop
    qs.reset_for_test()
    orig_fa_now = fa._now_ms
    fa._now_ms = lambda: t0
    qs._now_ms = lambda: t0
    code400 = 0
    try:
        api0 = feat.pet_quiet()
        api_on = feat.pet_quiet_start(feat.QuietStartIn(minutes=60))
        api_get = feat.pet_quiet()
        try:
            feat.pet_quiet_start(feat.QuietStartIn(minutes=45))
        except HTTPException as exc:
            code400 = int(exc.status_code)
        api_still = feat.pet_quiet()
        api_stop = feat.pet_quiet_stop()
    finally:
        fa._now_ms = orig_fa_now
        qs._now_ms = orig_now_qs
    ck("B22_api_get_start_400_stop",
       api0.get("phase") == "normal" and api_on.get("phase") == "quiet"
       and api_on.get("minutes") == 60 and api_get.get("active") is True
       and code400 == 400 and api_still.get("active") is True and api_still.get("minutes") == 60
       and api_stop.get("phase") == "ended" and api_stop.get("ended_minutes") == 60,
       {"code400": code400, "on": api_on.get("phase"), "still": api_still.get("minutes"),
        "stop": api_stop.get("phase")})

    # B23 API：小假期中开始安静返回 409 且不改状态
    qs.reset_for_test()
    fa.reset_for_test()
    fa._now_ms = lambda: t0
    qs._now_ms = lambda: t0
    code409 = 0
    try:
        fa.start(1, now_ms=t0)
        try:
            feat.pet_quiet_start(feat.QuietStartIn(minutes=30))
        except HTTPException as exc:
            code409 = int(exc.status_code)
        snap_after = feat.pet_quiet()
        fa.end_early(now_ms=t0 + 1000)
    finally:
        fa._now_ms = orig_fa_now
        qs._now_ms = orig_now_qs
    ck("B23_api_grace_away_blocks_quiet_409",
       code409 == 409 and snap_after.get("phase") == "normal" and snap_after.get("active") is False
       and s.get("quiet.spell", "") == "", {"code409": code409, "snap": snap_after.get("phase")})

    # B24 API 异常安全回退
    qs.reset_for_test()
    with mock.patch.object(qs, "snapshot", side_effect=RuntimeError("boom")):
        api_err = feat.pet_quiet()
    with mock.patch.object(qs, "start", side_effect=RuntimeError("boom")):
        api_start_err = feat.pet_quiet_start(feat.QuietStartIn(minutes=30))
    with mock.patch.object(qs, "stop", side_effect=RuntimeError("boom")):
        api_stop_err = feat.pet_quiet_stop()
    ck("B24_api_exception_safe_fallback",
       api_err.get("ok") is False and api_err.get("phase") == "normal"
       and api_err.get("options") == [30, 60, 120] and api_err.get("error") == "RuntimeError"
       and api_start_err.get("ok") is False and api_start_err.get("error") == "RuntimeError"
       and api_stop_err.get("ok") is False,
       {"get": api_err.get("phase"), "start": api_start_err.get("error"), "stop": api_stop_err.get("error")})

    # B25 安静开始/结束不碰小假期状态
    qs.reset_for_test()
    fa.reset_for_test()
    fa.start(3, now_ms=t0)
    fa_state_before = str(s.get("grace.away", ""))
    fa.end_early(now_ms=t0 + 1000)
    fa_state_free = str(s.get("grace.away", ""))
    qs.start(30, now_ms=t0)
    qs.stop(now_ms=t0 + 1000)
    fa_state_after = str(s.get("grace.away", ""))
    ck("B25_quiet_does_not_touch_grace_state",
       fa_state_before != "" and fa_state_free == fa_state_after
       and fa.snapshot(now_ms=t0 + 2000).get("phase") == "returned",
       {"before": fa_state_before[:60], "after": fa_state_after[:60]})

    # B26 本地边界静态：模块不联网、不调模型、无新表 SQL
    src = (ROOT / "app" / "core" / "quiet_spell.py").read_text(encoding="utf-8")
    ck("B26_local_only_static",
       all(x not in src for x in ("requests", "urllib", "httpx", "sqlite", "CREATE TABLE", "openai", "llm"))
       and "settings_store" in src and "quiet.spell" in src,
       "local-only")

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out = {"ok": passed == total, "total": total, "passed": passed, "results": RESULTS}
    (ROOT / "eval" / "autonomy" / "k497_quiet_spell_backend.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY %d/%d" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
