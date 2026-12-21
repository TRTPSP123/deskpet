"""K437–K456 后端验证：场合感礼仪（开会/全屏让路、写东西安静、四路门禁统一）。

运行：python -X utf8 scripts/test_k437_etiquette.py
输出：eval/autonomy/k437_etiquette_backend.json
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k437-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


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
    from app.core import gentle_reminders as gr
    from app.safety import foreground as fg
    from app.safety import frequency as freq
    from app.tasks import presence_state as ps

    # 清掉旧开关：不启用自动全屏/深夜/手动专注，避免干扰
    for k, v in {
        "ui.focus_auto": "0", "ui.focus_until": "0", "proactive.quiet_respect": "0",
        "etiquette.enabled": "1", "etiquette.rules": "", "guardian.paused": "0",
        "assistant.enabled": "0", "assistant.autonomy_enabled": "0",
    }.items():
        s.set(k, v)
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            s.set(f"reminder.{k}_{suf}", "0")

    # A1 路由
    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_routes_registered",
       {"/api/pet/etiquette", "/api/pet/etiquette/rule"}.issubset(paths),
       sorted(p for p in paths if "etiquette" in p))

    # A2 日常默认：四规则、隐私文案、失败安全
    free = eti.snapshot(probe={"exe": "explorer.exe"})
    rule_map = {r["scene"]: r["mode"] for r in free.get("rules", [])}
    ck("A2_free_default_rules",
       free.get("ok") and free.get("enabled") is True and free.get("scene") == "free"
       and free.get("scene_label") == "日常" and free.get("mode") == "free"
       and free.get("hide") is False and free.get("quiet") is False
       and rule_map == {"meeting": "yield", "fullscreen": "yield", "work": "quiet", "free": "free"}
       and "不读标题和内容" in free.get("privacy", "")
       and "自动让路" in free.get("limits_note", "")
       and eti.snapshot(probe=None).get("ok") is True,
       {k: free.get(k) for k in ("scene", "mode", "hide", "quiet", "reason", "privacy")})

    # A3 窗口化会议（不要求全屏）
    meet = eti.snapshot(probe={"exe": "Zoom.exe", "fullscreen": False})
    ck("A3_windowed_meeting_detected",
       meet.get("scene") == "meeting" and meet.get("scene_label") == "开会"
       and meet.get("mode") == "yield" and meet.get("mode_label") == "先让路"
       and meet.get("hide") is True and meet.get("quiet") is True
       and "开会" in meet.get("reason", "")
       and all(meet.get("suppress", {}).values()), meet)

    # A4 会议优先于全屏
    mf = eti.snapshot(probe={"exe": "wemeetapp.exe", "fullscreen": True})
    ck("A4_meeting_wins_over_fullscreen", mf.get("scene") == "meeting", mf.get("scene"))

    # A5 全屏
    fs = eti.snapshot(probe={"exe": "chrome.exe", "fullscreen": True})
    ck("A5_fullscreen_yield",
       fs.get("scene") == "fullscreen" and fs.get("scene_label") == "全屏看东西"
       and fs.get("mode") == "yield" and fs.get("hide") is True, fs)

    # A6 写文档/干活：安静但不隐藏
    wk = eti.snapshot(probe={"exe": "WINWORD.EXE", "fullscreen": False})
    ck("A6_work_quiet_not_hide",
       wk.get("scene") == "work" and wk.get("scene_label") == "写文档 / 干活"
       and wk.get("mode") == "quiet" and wk.get("mode_label") == "安静陪着"
       and wk.get("hide") is False and wk.get("quiet") is True
       and "写东西" in wk.get("reason", ""), wk)

    # A7 其他/未知/自身/空探针都回 free
    cases = [{"exe": "WeChat.exe"}, {"exe": "unknown.exe"}, {"exe": ""}, {},
             {"exe": "DeskPet.exe", "self": True, "fullscreen": False},
             {"exe": "zoom.exe", "self": True, "fullscreen": True}]
    got = [eti.snapshot(probe=c)["scene"] for c in cases]
    ck("A7_unknown_and_self_are_free", got == ["free"] * len(cases), got)

    # A8 路径归一化 / 大小写
    p = eti.snapshot(probe={"exe": r"C:\Program Files\Zoom\bin\Zoom.exe", "fullscreen": False})
    p2 = eti.snapshot(probe={"exe": "C:/Apps/Microsoft VS Code/Code.exe", "fullscreen": False})
    ck("A8_exe_path_normalized",
       p.get("scene") == "meeting" and p2.get("scene") == "work",
       {"meeting": p.get("scene"), "work": p2.get("scene")})

    # A9 隐私：快照里没有原始 exe/class 字段或值
    raw = json.dumps(meet, ensure_ascii=False)
    bad_keys = []
    for k in ("exe", "cls", "title", "window_title"):
        if re.search(r'"%s"\s*:' % k, raw):
            bad_keys.append(k)
    ck("A9_snapshot_never_leaks_raw_process",
       not bad_keys and "zoom" not in raw.lower() and "wemeet" not in raw.lower(),
       {"bad_keys": bad_keys})

    # A10 改规则：会议→安静陪着（不隐藏），持久化
    r1 = eti.set_rule("meeting", "quiet")
    m1 = eti.snapshot(probe={"exe": "Zoom.exe"})
    persisted = json.loads(s.get("etiquette.rules", "{}") or "{}")
    ck("A10_rule_meeting_to_quiet_persists",
       r1.get("ok") is True and persisted.get("meeting") == "quiet"
       and m1.get("scene") == "meeting" and m1.get("mode") == "quiet"
       and m1.get("hide") is False and m1.get("quiet") is True,
       {"persisted": persisted, "mode": m1.get("mode"), "hide": m1.get("hide")})
    eti.set_rule("meeting", "yield")

    # A11 改规则：工作→照常陪着
    eti.set_rule("work", "free")
    w1 = eti.snapshot(probe={"exe": "Code.exe"})
    ck("A11_rule_work_to_free",
       w1.get("mode") == "free" and w1.get("hide") is False and w1.get("quiet") is False
       and w1.get("suppress", {}).get("proactive") is False,
       {"mode": w1.get("mode"), "quiet": w1.get("quiet")})
    eti.set_rule("work", "quiet")

    # A12 非法输入拒绝，旧规则保持不变
    bad = []
    for sc, md in (("meeting", "silent"), ("nope", "quiet"), ("", ""), ("Work", "YIELD")):
        try:
            eti.set_rule(sc, md)
            bad.append((sc, md, "accepted"))
        except ValueError:
            pass
    rules_now = eti._load_rules()
    ck("A12_invalid_rule_rejected",
       len(bad) == 0 and rules_now == eti.DEFAULT_RULES, {"accepted_bad": bad, "rules": rules_now})

    # A13 关闭总开关：失败安全，全部照常
    s.set("etiquette.enabled", "0")
    off = eti.snapshot(probe={"exe": "Zoom.exe"})
    off_ok = (off.get("enabled") is False and off.get("mode") == "free"
              and off.get("hide") is False and off.get("quiet") is False
              and eti.allows("proactive", probe={"exe": "Zoom.exe"}) is True
              and eti.quiet_reason(probe={"exe": "Zoom.exe"}) == ""
              and "关闭" in off.get("reason", ""))
    s.set("etiquette.enabled", "1")
    ck("A13_disabled_is_fail_safe_free", off_ok, off)

    # A14 通道门禁：自动通道全拒，手动/卡片永远放行
    auto_ok = {ch: eti.allows(ch, probe={"exe": "Zoom.exe"}) for ch in eti.AUTO_CHANNELS}
    manual_ok = {ch: eti.allows(ch, probe={"exe": "Zoom.exe"}) for ch in ("manual", "card", "open")}
    free_ok = eti.allows("proactive", probe={"exe": "explorer.exe"})
    ck("A14_channel_gate_auto_blocked_manual_allowed",
       not any(auto_ok.values()) and all(manual_ok.values()) and free_ok is True,
       {"auto": auto_ok, "manual": manual_ok, "free": free_ok})

    # A15 quiet_reason 精确到场合
    qr = [eti.quiet_reason(probe=p) for p in
          ({"exe": "Zoom.exe"}, {"exe": "Code.exe"}, {"exe": "chrome.exe", "fullscreen": True},
           {"exe": "explorer.exe"})]
    ck("A15_quiet_reason_exact",
       qr == ["etiquette_meeting", "etiquette_work", "etiquette_fullscreen", ""], qr)

    # A16 API 函数：GET 形状 + POST 规则生效 + 非法 400
    got_api = feat.pet_etiquette()
    set_api = feat.pet_etiquette_rule(feat.EtiquetteRuleIn(scene="meeting", mode="quiet"))
    code400 = 0
    try:
        feat.pet_etiquette_rule(feat.EtiquetteRuleIn(scene="meeting", mode="bad"))
    except HTTPException as exc:
        code400 = int(exc.status_code)
    again = feat.pet_etiquette_rule(feat.EtiquetteRuleIn(scene="meeting", mode="yield"))
    ck("A16_api_get_post_shape",
       got_api.get("ok") is True and isinstance(got_api.get("rules"), list)
       and set_api.get("ok") is True and code400 == 400 and again.get("ok") is True,
       {"code400": code400, "keys": sorted(got_api.keys())[:12]})

    # A17 轻提醒：会议时挂起不弹，离开会议后补冒
    t0 = int(time.mktime((2026, 12, 21, 10, 0, 0, 0, 0, -1)) * 1000)
    s.set("reminder.water_on", "1")
    s.set("reminder.water_minutes", "60")
    s.set("reminder.water_pending", "0")
    s.set("reminder.water_next_at", str(t0 + 60 * 60000))
    orig_ctx = fg.context
    fg.context = lambda: {"exe": "Zoom.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
    try:
        st_meet = gr.status(now_ms=t0 + 60 * 60000)
        fg.context = lambda: {"exe": "explorer.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        st_free = gr.status(now_ms=t0 + 60 * 60000 + 1000)
    finally:
        fg.context = orig_ctx
    wm = [x for x in st_meet.get("items", []) if x["kind"] == "water"][0]
    wf = [x for x in st_free.get("items", []) if x["kind"] == "water"][0]
    ck("A17_reminders_suppressed_then_released",
       st_meet.get("quiet") == "etiquette_meeting" and st_meet.get("reminders") == []
       and wm.get("pending") is True and wm.get("suppressed") == "etiquette_meeting"
       and st_free.get("quiet") == "" and len(st_free.get("reminders", [])) == 1
       and st_free["reminders"][0]["kind"] == "water" and wf.get("due") is True,
       {"during": wm, "after": st_free.get("reminders")})

    # A18 主动消息频率：会议时 can_fire=False，日常=True
    conn = db.get_conn()
    orig_quiet = freq.is_quiet_time
    orig_ctx = fg.context
    freq.is_quiet_time = lambda *a, **k: False
    try:
        fg.context = lambda: {"exe": "Zoom.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        fire_meet = freq.can_fire("sid_k437", "greet", cooldown_hours=1, daily_limit=99)
        fg.context = lambda: {"exe": "explorer.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        fire_free = freq.can_fire("sid_k437", "greet", cooldown_hours=1, daily_limit=99)
    finally:
        freq.is_quiet_time = orig_quiet
        fg.context = orig_ctx
    ck("A18_frequency_gate_meeting_blocks_free_allows",
       fire_meet is False and fire_free is True, {"meeting": fire_meet, "free": fire_free})

    # A19 在场状态：会议时直接 quiet，不触发回来问候
    orig_idle = ps.idle_seconds
    orig_ctx = fg.context
    ps.idle_seconds = lambda: 0
    try:
        fg.context = lambda: {"exe": "Zoom.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        ps_st = ps.snapshot()
    finally:
        ps.idle_seconds = orig_idle
        fg.context = orig_ctx
    ck("A19_presence_enters_quiet_on_meeting",
       ps_st.get("state") == "quiet" and ps_st.get("greet") is False, ps_st)

    # A20 自主探索 gate：会议被拦截，日常放行
    orig_ctx = fg.context
    now = t0 + 2 * 3600 * 1000
    try:
        fg.context = lambda: {"exe": "Zoom.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        g_meet = autonomy._gate_state(conn, now)
        fg.context = lambda: {"exe": "explorer.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
        g_free = autonomy._gate_state(conn, now)
    finally:
        fg.context = orig_ctx
    ck("A20_autonomy_gate_meeting_blocks",
       g_meet.get("etiquette") is True and g_meet.get("etiquette_reason") == "etiquette_meeting"
       and g_meet.get("quiet") is True
       and g_free.get("etiquette") is False and g_free.get("quiet") is False,
       {"meet": g_meet, "free": g_free})

    # A21 pet_action：会议时返回「它先让路了」与场合原因
    orig_ctx = fg.context
    orig_sess = feat.focus_session_status
    feat.focus_session_status = lambda: {"on": False}
    fg.context = lambda: {"exe": "Zoom.exe", "cls": "", "fullscreen": False, "reason": "not-fullscreen", "self": False}
    try:
        act = feat.pet_action()
    finally:
        fg.context = orig_ctx
        feat.focus_session_status = orig_sess
    ck("A21_pet_action_reflects_yield",
       act.get("id") == "quiet" and act.get("name") == "它先让路了"
       and "开会" in (act.get("why") or ""), act)

    # A22 无 LLM/网络/数据库写入依赖（静态边界）
    src = (ROOT / "app" / "core" / "context_etiquette.py").read_text(encoding="utf-8")
    fsrc = (ROOT / "app" / "safety" / "foreground.py").read_text(encoding="utf-8")
    bad_imports = [k for k in ("import requests", "import httpx", "import urllib", "import socket",
                               "openai", "sqlite3", "execute(", "connect(")
                   if k in src]
    ck("A22_no_llm_network_db_and_no_window_title",
       not bad_imports and "GetWindowText" not in fsrc
       and "GetWindowText" not in src and "QueryFullProcessImageNameW" in fsrc,
       {"bad_imports": bad_imports})

    # A23 settings schema 新增开关且默认 True
    schema = s.schema_payload()
    flat = {it.get("key"): it for g in schema.get("groups", []) for it in g.get("items", [])}
    item = flat.get("etiquette.enabled") or {}
    ck("A23_settings_schema_has_etiquette_switch",
       item.get("type") == "switch" and item.get("default") is True
       and "不读标题和内容" in (item.get("desc") or ""),
       item)

    # A24 规则快照稳定、无原始观测记录落盘
    s1 = eti.snapshot(now_ms=1000, probe={"exe": "WINWORD.EXE"})
    s2 = eti.snapshot(now_ms=1000, probe={"exe": "WINWORD.EXE"})
    raw_settings = json.dumps(s.load(), ensure_ascii=False, default=str)
    ck("A24_snapshot_stable_no_observation_history",
       s1 == s2 and "WINWORD" not in raw_settings.upper()
       and "ZOOM.EXE" not in raw_settings.upper(),
       {"stable": s1 == s2})

    passed = sum(1 for r in RESULTS if r["ok"])
    out = {
        "suite": "K437-K456 场合感礼仪 后端",
        "generated_at": int(time.time() * 1000),
        "total": len(RESULTS),
        "passed": passed,
        "all_ok": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k437_etiquette_backend.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} PASS -> {out_path}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())