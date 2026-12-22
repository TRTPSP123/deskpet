# -*- coding: utf-8 -*-
"""K637 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k637_audit_fixes.py
输出：eval/autonomy/k637_audit_fixes.json
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k637-test-"))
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
app_cfg.weather_city = ""
app_cfg.weather_cache_minutes = 30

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
    from app.api import onboarding
    from app.core import gentle_reminders, main_session, m1, persona_core
    from app.core import safe as safe_mod
    from app.llm import client, fitness
    from app.memory import store as store_mod
    from app.persona import emotion, emotion_fsm
    from app.tasks import presence_state, pursuit
    from app.tools import weather

    db.get_root_conn()
    conn = db.get_conn()
    now = time.time()
    now_ms = int(now * 1000)

    def safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return ("__ERR__", f"{type(exc).__name__}: {exc}")

    # ============================================================
    # R01 emotion：否定句被反判（“我不开心”判 happy，“我不累/没生气”仍判负面）
    # ============================================================
    e01a = emotion.detect_emotion("我不开心")
    e01b = emotion.detect_emotion("我不累")
    e01c = emotion.detect_emotion("我没生气")
    e01d = emotion.detect_emotion("今天很开心")
    ck("R01_emotion_negation",
       e01a[0] == "low" and e01a[1] > 0
       and e01b == ("calm", 0.0) and e01c == ("calm", 0.0)
       and e01d[0] == "happy",
       {"not_happy": e01a, "not_tired": e01b, "not_angry": e01c, "happy": e01d})

    # ============================================================
    # R02 emotion.self_relevance：子串嵌套重复计分（“我们家”算 3 个自我词）
    # ============================================================
    s02a = emotion.self_relevance("我妈今天来了")
    s02b = emotion.self_relevance("我老婆和我一起")
    s02c = emotion.self_relevance("我们家今天吃饺子")
    ck("R02_self_relevance_non_overlap",
       abs(s02a - 0.5) < 1e-6 and abs(s02b - 0.65) < 1e-6 and abs(s02c - 0.5) < 1e-6,
       {"mom": s02a, "wife_and_me": s02b, "our_home": s02c})

    # ============================================================
    # R03 emotion：关键词/程度副词重叠重复计分（“好开心”“超级开心”虚高）
    # ============================================================
    base_i = emotion.detect_emotion("开心")[1]
    e03a = emotion.detect_emotion("好开心")[1]
    e03b = emotion.detect_emotion("超级开心")[1]
    e03c = emotion.detect_emotion("很开心")[1]
    ck("R03_emotion_overlap_no_double_score",
       abs(e03a - base_i) < 1e-6 and abs(e03b - e03c) < 1e-6 and e03b > e03c - 0.001,
       {"base": base_i, "hao": e03a, "chaoji": e03b, "hen": e03c})

    # ============================================================
    # R04 emotion_fsm：arousal=0.0 被 or 0.3 吞掉，读写/摘要都变 0.3
    # ============================================================
    fst = emotion_fsm.from_row({
        "fsm_state": "calm", "fsm_target": "low", "fsm_intensity": 0.3,
        "fsm_route": json.dumps(["calm", "low"]), "fsm_route_pos": 0.5,
        "fsm_valence": 0.0, "fsm_arousal": 0.0,
    })
    fcol = emotion_fsm.to_columns({"state": "calm", "arousal": 0.0, "valence": 0.0})
    fsum = emotion_fsm.summary(fst, now=int(time.time() * 1000) + 1000)
    ck("R04_emotion_fsm_zero_arousal_preserved",
       fst.get("arousal") == 0.0 and fcol.get("fsm_arousal") == 0.0
       and fsum.get("arousal") == 0.0,
       {"from_row": fst.get("arousal"), "col": fcol.get("fsm_arousal"),
        "summary": fsum.get("arousal")})

    # ============================================================
    # R05 pursuit.avoid_block：过期话题仍被塞进“别再问”块
    # ============================================================
    old_topics = settings_store.get(pursuit.TOPIC_KEY, "[]")
    try:
        settings_store.set(pursuit.TOPIC_KEY, json.dumps([
            {"k": "过期话题", "t": now_ms - 13 * 3600 * 1000, "text": "过期话题"},
            {"k": "新鲜话题", "t": now_ms - 1000, "text": "新鲜话题"},
        ], ensure_ascii=False))
        ab05 = pursuit.avoid_block()
        ck("R05_pursuit_avoid_block_ttl",
           "过期话题" not in ab05 and "新鲜话题" in ab05, {"avoid": ab05})
    finally:
        settings_store.set(pursuit.TOPIC_KEY, old_topics)

    # ============================================================
    # R06 fitness.stale：缓存超过 7 天 get 返回 None，但 stale 仍说“不旧”
    # ============================================================
    fit_key = "llm.models_fitness.deepseek"
    old_fit = settings_store.get(fit_key, "")
    try:
        settings_store.set(fit_key, json.dumps({"ts": now - 8 * 86400, "models": []}))
        expired_get = fitness.get("deepseek")
        expired_stale = fitness.stale("deepseek")
        settings_store.set(fit_key, json.dumps({"ts": now, "models": []}))
        fresh_stale = fitness.stale("deepseek")
        ck("R06_fitness_stale_ttl",
           expired_get is None and expired_stale is True and fresh_stale is False,
           {"expired_get": expired_get, "expired_stale": expired_stale, "fresh_stale": fresh_stale})
    finally:
        settings_store.set(fit_key, old_fit)

    # ============================================================
    # R07 fitness._candidates：内置清单 >=12 时上限失效（qwen 14 个全测）
    # ============================================================
    class _RespR07:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"id": f"extra-chat-{i}"} for i in range(10)]}

    qwen_fallback = list(onboarding._BY_ID["qwen"]["models"])
    with mock.patch.object(fitness.httpx, "get", return_value=_RespR07()):
        cands07 = fitness._candidates("qwen", "k", "https://mock.example/v1", qwen_fallback)
    ck("R07_fitness_candidate_cap",
       len(cands07) <= fitness.MAX_CANDIDATES
       and len(cands07) == fitness.MAX_CANDIDATES
       and cands07[:2] == qwen_fallback[:2],
       {"count": len(cands07), "first": cands07[:3], "cap": fitness.MAX_CANDIDATES})

    # ============================================================
    # R08 onboarding.discover_models：体检仍传内置清单，刚发现的模型不进体检
    # ============================================================
    class _RespR08:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"id": "qwen-custom-chat"}, {"id": "qwen-tts"}]}

    captured08: dict = {}
    with mock.patch.object(onboarding.httpx, "get", return_value=_RespR08()), \
            mock.patch.object(onboarding.fitness, "run_async",
                              side_effect=lambda *a, **kw: captured08.setdefault("args", a)):
        res08 = safe(onboarding.discover_models, onboarding.DiscoverIn(
            provider="qwen", api_key="sk-k637-test-123456", base_url="https://mock.example/v1"))
    ids08 = captured08.get("args", (None, None, None, None))[3] if captured08.get("args") else None
    ck("R08_discover_passes_discovered_ids_to_fitness",
       isinstance(res08, dict) and res08.get("ok") is True
       and isinstance(ids08, list) and "qwen-custom-chat" in ids08 and "qwen-tts" not in ids08,
       {"res": res08, "fitness_fallback": ids08})

    # ============================================================
    # R09 onboarding.test_llm：硬编码 temperature=0，Kimi K 系列必 400
    # ============================================================
    class _RespR09:
        def __init__(self, sc, text=""):
            self.status_code = sc
            self.text = text

    captured09: dict = {}

    def _fake_post09(url, headers=None, json=None, timeout=None):
        captured09["json"] = dict(json or {})
        if "temperature" in (json or {}):
            return _RespR09(400, '{"error":"temperature is fixed to 1.0"}')
        return _RespR09(200, "{}")

    with mock.patch.object(onboarding.httpx, "post", side_effect=_fake_post09):
        res09 = onboarding.test_llm(onboarding.TestIn(
            provider="kimi", api_key="sk-k637-kimi-123456", model="kimi-k3"))
    p09 = captured09.get("json") or {}
    ck("R09_onboarding_test_kimi_payload",
       res09.get("ok") is True and "temperature" not in p09 and p09.get("max_tokens") == 128,
       {"res": res09, "payload": p09})

    # ============================================================
    # R10 onboarding._prov_ctx：key 只在当前模型/环境解析里，体检拿到空 key
    # ============================================================
    settings_store.set("llm.api_key.deepseek", "")
    settings_store.set("llm.base_url.deepseek", "")
    fake_cur10 = {"key": "deepseek:deepseek-flash", "provider": "deepseek",
                  "api_key": "sk-env-deepseek-123456", "base_url": "https://env.deepseek.example/v1"}
    with mock.patch.object(onboarding.client, "current_model", return_value=fake_cur10):
        k10, b10 = onboarding._prov_ctx(onboarding._BY_ID["deepseek"])
    ck("R10_prov_ctx_fallback_current_model",
       k10 == "sk-env-deepseek-123456" and b10.rstrip("/") == "https://env.deepseek.example/v1",
       {"key": k10, "base": b10})

    # ============================================================
    # R11 weather.get_current(force=True)：force 参数被完全忽略
    # ============================================================
    w_cache_save = dict(weather._cache)
    w_file_save = weather._cache_file
    try:
        weather._cache.update({
            "data": {"city": "合肥", "desc": "晴", "temp": 20, "feels": 20,
                     "humidity": 50, "wind": 5, "at": int(now)},
            "at": now, "fail_until": 0.0, "fails": 0, "warned": False,
        })
        calls11 = []
        with mock.patch.object(weather, "_refresh_async", side_effect=lambda: calls11.append(1)):
            d11a = weather.get_current(force=False)
            n_normal = len(calls11)
            d11b = weather.get_current(force=True)
            n_forced = len(calls11)
        ck("R11_weather_force_refresh",
           bool(d11a) and bool(d11b) and n_normal == 0 and n_forced == 1,
           {"normal_calls": n_normal, "force_calls": n_forced})
    finally:
        weather._cache.clear()
        weather._cache.update(w_cache_save)
        weather._cache_file = w_file_save

    # ============================================================
    # R12 weather.name_candidates：自治区+市被“区”规则误拒成空列表
    # ============================================================
    c12a = weather.name_candidates("内蒙古自治区呼和浩特市")
    c12b = weather.name_candidates("广西壮族自治区南宁市")
    ck("R12_weather_autonomous_region_city",
       "内蒙古自治区呼和浩特市" in c12a and "呼和浩特市" in c12a and "呼和浩特" in c12a
       and "广西壮族自治区南宁市" in c12b and "南宁" in c12b,
       {"neimenggu": c12a, "guangxi": c12b})

    # ============================================================
    # R13 weather._load_disk_cache：未来/缺字段缓存照单全收，weather_line 崩溃
    # ============================================================
    w_cache_save13 = dict(weather._cache)
    w_file_save13 = weather._cache_file
    try:
        wpath = TMP / "weather_cache_case.json"
        weather._cache_file = wpath
        weather._cache.update({"at": 0.0, "data": None, "fail_until": 0.0, "fails": 0, "warned": False})
        wpath.write_text(json.dumps({"at": time.time() + 999999, "city": "X"}), encoding="utf-8")
        with mock.patch.object(weather, "_refresh_async", lambda: None):
            weather._load_disk_cache()
            bad_loaded = weather._cache["data"]
            bad_line = safe(weather.weather_line)
        weather._cache.update({"at": 0.0, "data": None, "fail_until": 0.0, "fails": 0, "warned": False})
        wpath.write_text(json.dumps({
            "at": time.time(), "city": "合肥", "desc": "晴", "temp": 20,
            "feels": 21, "humidity": 50, "wind": 5,
        }, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(weather, "_refresh_async", lambda: None):
            weather._load_disk_cache()
            good_loaded = weather._cache["data"]
            good_line = safe(weather.weather_line)
        ck("R13_weather_disk_cache_validation",
           bad_loaded is None and bad_line == "" and isinstance(good_loaded, dict)
           and isinstance(good_line, str) and "合肥现在晴，20℃" in good_line,
           {"bad_loaded": bad_loaded, "bad_line": bad_line,
            "good_loaded": bool(good_loaded), "good_line": good_line})
    finally:
        weather._cache.clear()
        weather._cache.update(w_cache_save13)
        weather._cache_file = w_file_save13

    # ============================================================
    # R14 client.current_model：停用名替换后 key 未更新、siliconflow 仍留旧 provider
    # ============================================================
    settings_store.set("llm.api_key.deepseek", "sk-deepseek-k637-123456")
    settings_store.set("llm.base_url.deepseek", "")
    cur14a = safe(client.current_model, None, "deepseek:deepseek-chat")
    cur14b = safe(client.current_model, None, "siliconflow:deepseek-ai/DeepSeek-V3")
    ok14a = isinstance(cur14a, dict) and cur14a.get("key") == "deepseek:deepseek-flash" \
        and cur14a.get("model") == "deepseek-flash" and cur14a.get("api_key") == "sk-deepseek-k637-123456"
    ok14b = isinstance(cur14b, dict) and cur14b.get("key") == "deepseek:deepseek-flash" \
        and cur14b.get("api_key") == "sk-deepseek-k637-123456" and cur14b.get("ready") is True
    ck("R14_client_retired_model_normalization", ok14a and ok14b,
       {"deepseek_chat": cur14a, "siliconflow": cur14b})

    # ============================================================
    # R15 m1：预算上限设成 0 被 or DEFAULT 吞掉，仍放行 300 次
    # ============================================================
    m15: dict = {}
    try:
        rec15 = m1.set_budget_limit(calls=0, tokens=0)
        m15["set"] = rec15
        try:
            m1.consume_llm_call(1, 0)
            m15["blocked"] = False
        except m1.BudgetExceeded as exc:
            m15["blocked"] = True
            m15["err"] = str(exc)
        m15["status"] = m1.budget_status().get("limit_calls")
        ck("R15_m1_zero_budget_limit",
           m15["blocked"] is True and m15["status"] == 0,
           m15)
    finally:
        try:
            m1.set_budget_limit(calls=300, tokens=150000, allow_raise=True)
        except Exception:
            pass

    # ============================================================
    # R16 safe.mask_secrets：risk-assessment / task-1234567 被误打码
    # ============================================================
    plain16 = "risk-assessment and task-1234567 and ask-me-anything"
    masked16 = safe_mod.mask_secrets(plain16)
    secret16 = safe_mod.mask_secrets("key sk-abcdef123456 end")
    ck("R16_mask_secrets_boundary",
       masked16 == plain16 and "sk-***" in secret16 and "abcdef" not in secret16,
       {"plain": masked16, "secret": secret16})

    # ============================================================
    # R17 presence_state / gentle_reminders：ui.focus_auto="no" 仍按开启
    # ============================================================
    old_auto17 = settings_store.get("ui.focus_auto", None)
    old_until17 = settings_store.get("ui.focus_until", None)
    old_night17 = settings_store.get("proactive.quiet_respect", None)
    try:
        settings_store.set("ui.focus_auto", "no")
        settings_store.set("ui.focus_until", "0")
        settings_store.set("proactive.quiet_respect", "0")

        def _patches17():
            return [
                mock.patch("app.api.features.focus_session_status", return_value={"on": False}),
                mock.patch("app.api.features.manual_focus_on", return_value=False),
                mock.patch("app.core.context_etiquette.quiet_reason", return_value=""),
                mock.patch("app.core.forgiving_absence.brief", return_value={"active": False}),
                mock.patch("app.core.forgiving_absence.quiet_reason", return_value=""),
                mock.patch("app.core.quiet_spell.brief", return_value={"active": False}),
                mock.patch("app.core.quiet_spell.quiet_reason", return_value=""),
                mock.patch("app.tasks.presence_state.idle_seconds", return_value=0.0),
                mock.patch("app.safety.foreground.fullscreen_active", return_value=True),
            ]

        with _patches17()[0], _patches17()[1], _patches17()[2], _patches17()[3], \
                _patches17()[4], _patches17()[5], _patches17()[6], _patches17()[7], _patches17()[8]:
            presence_state.reset_for_test()
            snap_no = presence_state.snapshot()
            noon = int(datetime.datetime(2026, 12, 22, 14, 0).timestamp() * 1000)
            q_no = gentle_reminders._quiet_reason(noon)

        settings_store.set("ui.focus_auto", "yes")
        with _patches17()[0], _patches17()[1], _patches17()[2], _patches17()[3], \
                _patches17()[4], _patches17()[5], _patches17()[6], _patches17()[7], _patches17()[8]:
            presence_state.reset_for_test()
            snap_yes = presence_state.snapshot()
            q_yes = gentle_reminders._quiet_reason(noon)
        ck("R17_focus_auto_no_parsing",
           snap_no.get("fullscreen") is False and q_no == ""
           and snap_yes.get("fullscreen") is True and q_yes == "fullscreen",
           {"no": {"fullscreen": snap_no.get("fullscreen"), "quiet": q_no},
            "yes": {"fullscreen": snap_yes.get("fullscreen"), "quiet": q_yes}})
    finally:
        for _k, _v in (("ui.focus_auto", old_auto17), ("ui.focus_until", old_until17),
                       ("proactive.quiet_respect", old_night17)):
            if _v is not None:
                settings_store.set(_k, _v)

    # ============================================================
    # R18 main_session.latest_owner_session：只含软删消息的新会话被当成最近会话
    # ============================================================
    sid18a, sid18b = "s_k637_ms_a", "s_k637_ms_b"
    store_mod.create_session(sid18a)
    store_mod.create_session(sid18b)
    conn.execute("DELETE FROM messages WHERE session_id IN (?,?)", (sid18a, sid18b))
    conn.execute(
        "INSERT INTO messages(id, session_id, seq, role, content, time, status) "
        "VALUES(?,?,?,?,?,?,?)", ("k637_ms_1", sid18a, 1, "user", "正常旧消息", 1000, "normal"))
    conn.execute(
        "INSERT INTO messages(id, session_id, seq, role, content, time, status) "
        "VALUES(?,?,?,?,?,?,?)", ("k637_ms_2", sid18b, 1, "user", "已删新消息", 2000, "deleted"))
    conn.commit()
    latest18 = main_session.latest_owner_session()
    ck("R18_main_session_ignores_deleted_only_session",
       latest18 == sid18a, {"latest": latest18, "expect": sid18a})

    # ============================================================
    # R19 persona_core：core.json 损坏/非法 base 直接抛错或空底色，不恢复
    # ============================================================
    old_data_dir19 = app_cfg.data_dir
    try:
        app_cfg.data_dir = TMP / "pc_data_k637"
        (app_cfg.data_dir / "persona").mkdir(parents=True, exist_ok=True)
        persona_core.reset_for_test()
        ppath = persona_core.path()
        ppath.write_text("{bad json", encoding="utf-8")
        res19a = safe(persona_core.ensure)
        valid_keys = {b["key"] for b in persona_core.BASES}
        ok19a = isinstance(res19a, dict) and res19a.get("base") in valid_keys \
            and bool(res19a.get("base_text"))
        try:
            on_disk = json.loads(ppath.read_text(encoding="utf-8"))
        except Exception:
            on_disk = None
        ok19a = ok19a and isinstance(on_disk, dict)
        # 非法 base 但其余字段有效：保留原 fears，base 回退到合法底色
        persona_core.reset_for_test()
        ppath.write_text(json.dumps({
            "version": 1, "base": "nonsense", "base_text": "",
            "fears": ["原来的怕"], "likes": ["原来的喜欢"], "cares": ["原来的在意"],
        }, ensure_ascii=False), encoding="utf-8")
        res19b = safe(persona_core.ensure)
        ok19b = isinstance(res19b, dict) and res19b.get("base") in valid_keys \
            and bool(res19b.get("base_text")) and res19b.get("fears") == ["原来的怕"]
        ck("R19_persona_core_corrupt_recovery", ok19a and ok19b,
           {"bad_json": res19a if not isinstance(res19a, dict) else "dict",
            "invalid_base": res19b if not isinstance(res19b, dict) else
            {"base": res19b.get("base"), "base_text": res19b.get("base_text"),
             "fears": res19b.get("fears")}})
    finally:
        app_cfg.data_dir = old_data_dir19
        persona_core.reset_for_test()

    # ============================================================
    # R20 onboarding.discover_models：空 base_url 用默认地址探测，却保留旧覆盖地址
    # ============================================================
    settings_store.set("llm.base_url.kimi", "https://old.example/v1")

    class _RespR20:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"id": "kimi-k3"}]}

    captured20 = {}

    def _fake_get20(url, **kw):
        captured20["url"] = url
        return _RespR20()

    with mock.patch.object(onboarding.httpx, "get", side_effect=_fake_get20), \
            mock.patch.object(onboarding.fitness, "run_async", lambda *a, **kw: None):
        res20 = safe(onboarding.discover_models, onboarding.DiscoverIn(
            provider="kimi", api_key="sk-k637-kimi-123456", base_url=""))
    base20 = settings_store.get("llm.base_url.kimi", "")
    ck("R20_discover_persists_effective_base_url",
       isinstance(res20, dict) and res20.get("ok") is True
       and base20.rstrip("/") == "https://api.moonshot.cn/v1",
       {"res": res20, "saved_base": base20, "probed_url": captured20.get("url")})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k637_audit_fixes", "passed": passed, "total": total,
           "all_ok": passed == total, "results": RESULTS}
    ev = ROOT / "eval" / "autonomy" / "k637_audit_fixes.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} PASS -> {ev}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())