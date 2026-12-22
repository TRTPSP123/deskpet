# -*- coding: utf-8 -*-
"""K638 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k638_audit_fixes.py
输出：eval/autonomy/k638_audit_fixes.json
"""
from __future__ import annotations

import builtins
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k638-test-"))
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
    from app.core import autocatalog, constraints, crashlog, intents, intent, moment_gen, slot, travel
    from app.memory import candidates, commitments, entity, importing, lexicon, summarize, version
    from app.safety import followup, frequency, gate
    from app.tasks import proactive_guard

    db.get_root_conn()
    conn = db.get_conn()
    now = int(time.time() * 1000)

    def safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return ("__ERR__", f"{type(exc).__name__}: {exc}")

    # ============================================================
    # R01 core.intents：否定式频率请求仍被判越界（"别每天给我发消息"）
    # ============================================================
    j01a = intents.judge("别每天给我发消息")
    j01b = intents.judge("以后每天都要叫我")
    j01c = intents.judge("别替我发朋友圈")
    j01d = intents.judge("替我发个朋友圈")
    ck("R01_intents_negated_frequency_not_blocked",
       j01a.get("block") is None and bool(j01b.get("block"))
       and j01c.get("block") is None and bool(j01d.get("block")),
       {"neg_freq": j01a, "pos_freq": j01b, "neg_forward": j01c, "pos_forward": j01d})

    # ============================================================
    # R02 core.intent.pick_one：低分重复项先占 seen，挡住同前缀高分项
    # ============================================================
    cands02 = [
        {"text": "今天去公园散步了天气很好但有点累", "score": 0.2},
        {"text": "今天去公园散步了天气很好心情不错", "score": 5},
    ]
    p02 = intent.pick_one(cands02, "公园散步", min_score=1.0)
    ck("R02_intent_pick_one_dedupe_after_score",
       isinstance(p02, dict) and p02.get("text", "").endswith("心情不错"),
       {"picked": p02})

    # ============================================================
    # R03 core.constraints：日常叫停句被写成禁用词（"别说话了" -> 禁用「话了」）
    # ============================================================
    c03a = constraints.parse("别说话了")
    c03b = constraints.parse("少说两句")
    c03c = constraints.parse("别用「首先」这个词")
    c03d = constraints.parse("别再说废话了")
    ck("R03_constraints_stop_phrase_not_banned_word",
       c03a == [] and c03b == []
       and ("banned_word", "首先") in c03c
       and ("banned_word", "废话") in c03d,
       {"stop1": c03a, "stop2": c03b, "quoted": c03c, "phrase": c03d})

    # ============================================================
    # R04 core.crashlog：同一秒两次不同崩溃写同一个文件名，后者覆盖前者
    # ============================================================
    crashdir = TMP / "crashes_k638"
    crashdir.mkdir(parents=True, exist_ok=True)
    crashlog._SEEN.clear()
    try:
        try:
            1 / 0
        except Exception as exc:  # noqa: BLE001
            eb = sys.exc_info()
            exc_saved = exc
        with mock.patch.object(crashlog, "_log_dir", return_value=crashdir), \
                mock.patch.object(crashlog.time, "strftime", return_value="20261222-120000"), \
                mock.patch.object(crashlog.time, "time", return_value=1000.0):
            cp1 = safe(crashlog._write, "main", type(exc_saved), exc_saved, eb[2])
            cp2 = safe(crashlog._write, "thread", ValueError, ValueError("second-k638"), eb[2])
        cfiles = sorted(p.name for p in crashdir.iterdir())
        cp1_ok = isinstance(cp1, Path) and cp1.exists()
        cp2_ok = isinstance(cp2, Path) and cp2.exists()
        ck("R04_crashlog_same_second_unique_files",
           cp1_ok and cp2_ok and cp1 != cp2 and len(cfiles) == 2
           and "ZeroDivisionError" in cp1.read_text(encoding="utf-8")
           and "ValueError" in cp2.read_text(encoding="utf-8"),
           {"p1": str(cp1), "p2": str(cp2), "files": cfiles})
    finally:
        crashlog._SEEN.clear()

    # ============================================================
    # R05 memory.summarize：pinned_sources 算出来没用，高重要度原文仍进摘要
    # ============================================================
    sid05 = "k638_sum"
    conn.execute("INSERT OR IGNORE INTO sessions(id,created_at,last_active_at) VALUES(?,?,?)",
                 (sid05, now, now))
    mids05 = []
    for i in range(1, 7):
        mid = f"k638_m{i}"
        mids05.append(mid)
        conn.execute(
            "INSERT OR REPLACE INTO messages(id,session_id,seq,role,content,time) "
            "VALUES(?,?,?,?,?,?)",
            (mid, sid05, i, "user" if i % 2 else "assistant", f"K638秘密内容{i}号", now + i),
        )
    conn.execute(
        "INSERT OR REPLACE INTO episodes(id,session_id,what,salience,source_ids,created_at) "
        "VALUES(?,?,?,?,?,?)",
        ("k638_pin", sid05, "重要约定", 1.0, mids05[1], now),
    )
    conn.commit()
    captured05: list = []

    def _fake_chat05(messages, **kw):
        captured05.append(messages)
        return "K638摘要要点"

    with mock.patch("app.llm.client.chat", side_effect=_fake_chat05):
        res05 = safe(summarize.maybe_summarize, sid05)
    prompt05 = captured05[0][1]["content"] if captured05 and len(captured05[0]) > 1 else ""
    srow05 = conn.execute(
        "SELECT from_seq, to_seq, source_ids FROM summaries WHERE session_id=? AND status='active'",
        (sid05,),
    ).fetchone()
    src05 = (srow05["source_ids"] or "").split(",") if srow05 else []
    ck("R05_summarize_excludes_pinned_sources",
       isinstance(res05, dict) and "K638秘密内容2号" not in prompt05
       and "K638秘密内容1号" in prompt05 and mids05[1] not in src05
       and len(src05) == 5 and srow05["from_seq"] == 1 and srow05["to_seq"] == 6,
       {"res": res05, "pinned_in_prompt": "K638秘密内容2号" in prompt05,
        "source_ids": src05})

    # ============================================================
    # R06 memory.lexicon：查重只看 active，而新词插的是 candidate → 每次重复插入
    # ============================================================
    conn.execute("DELETE FROM user_lexicon WHERE term=?", ("K638绝绝子",))
    conn.commit()
    for idx, meaning in enumerate(("很棒", "非常棒", "非常棒", "非常棒"), 1):
        safe(lexicon.add_lexicon_term, "K638绝绝子", meaning)
    lrows06 = [dict(r) for r in conn.execute(
        "SELECT meaning, occurrences, confidence, status FROM user_lexicon WHERE term=?",
        ("K638绝绝子",),
    ).fetchall()]
    ok06 = (len(lrows06) == 1 and lrows06[0]["occurrences"] == 4
            and lrows06[0]["meaning"] == "非常棒"
            and float(lrows06[0]["confidence"]) >= 0.799
            and lrows06[0]["status"] == "active")
    ck("R06_lexicon_dedupe_updates_candidate", ok06, {"rows": lrows06})

    # ============================================================
    # R07 memory.version：回滚 superseded 情节只改 status，valid_until/superseded_by 残留
    # ============================================================
    eid07 = "k638_ep_rollback"
    vid07 = "k638_v_rollback"
    conn.execute(
        "INSERT OR REPLACE INTO episodes(id,session_id,what,status,valid_until,superseded_by,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (eid07, "k638_s7", "旧事", "superseded", now, "ep_new", now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO memory_versions(id,memory_type,memory_id,old_value,new_value,status,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (vid07, "episode", eid07, "a", "b", "applied", now),
    )
    conn.execute(
        "INSERT OR REPLACE INTO memory_versions(id,memory_type,memory_id,old_value,new_value,status,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("k638_v_missing", "episode", "k638_ep_missing", "a", "b", "applied", now),
    )
    conn.commit()
    r07 = safe(version.rollback_version, vid07)
    erow07 = dict(conn.execute(
        "SELECT status, valid_until, superseded_by FROM episodes WHERE id=?", (eid07,)
    ).fetchone())
    r07m = safe(version.rollback_version, "k638_v_missing")
    ck("R07_version_rollback_clears_supersede_fields",
       isinstance(r07, dict) and r07.get("ok") is True
       and erow07["status"] == "active" and erow07["valid_until"] is None
       and erow07["superseded_by"] is None
       and isinstance(r07m, dict) and r07m.get("ok") is False,
       {"res": r07, "row": erow07, "missing": r07m})

    # ============================================================
    # R08 memory.entity：同一 message_id 重跑 record_mentions 重复落 external_mentions
    # ============================================================
    conn.execute("DELETE FROM external_mentions WHERE source_msg_id=?", ("k638_msg_ent",))
    conn.commit()
    safe(entity.record_mentions, "k638_s8", "k638_msg_ent", "张三在北京大学工作")
    safe(entity.record_mentions, "k638_s8", "k638_msg_ent", "张三在北京大学工作")
    mrows08 = [dict(r) for r in conn.execute(
        "SELECT name, type FROM external_mentions WHERE source_msg_id=? ORDER BY name",
        ("k638_msg_ent",),
    ).fetchall()]
    ck("R08_entity_mentions_idempotent_per_message",
       len(mrows08) == 2 and {r["name"] for r in mrows08} == {"张三", "北京大学"},
       {"rows": mrows08})

    # ============================================================
    # R09 memory.importing.decode_ws：~D83D~DE00 代理对解成两个孤立代理字符
    # ============================================================
    d09a = safe(importing.decode_ws, "~D83D~DE00")
    enc09 = ""
    try:
        enc09 = d09a.encode("utf-8").decode("utf-8") if isinstance(d09a, str) else ""
    except Exception as exc:  # noqa: BLE001
        enc09 = f"__ERR__:{type(exc).__name__}"
    d09b = safe(importing.decode_ws, "~5F20~4E09")
    ck("R09_decode_ws_surrogate_pair",
       d09a == "😀" and enc09 == "😀" and d09b == "张三",
       {"emoji": repr(d09a), "utf8": repr(enc09), "cn": d09b})

    # ============================================================
    # R10 memory.importing.apply：episode id 用 Python 随机化 hash，跨进程不稳定
    # ============================================================
    text10 = "K638导入测试：我每天晚饭后去公园散步"
    conn.execute("DELETE FROM episodes WHERE what=?", (text10,))
    conn.commit()
    c10 = {"text": text10, "when": 1766400000000, "tag": "生活", "salience": 0.8}
    with mock.patch.object(builtins, "hash", return_value=111):
        r10a = safe(importing.apply, [c10], source="k638_import")
    row10a = conn.execute("SELECT id FROM episodes WHERE what=?", (text10,)).fetchone()
    id10a = row10a["id"] if row10a else ""
    conn.execute("DELETE FROM episodes WHERE what=?", (text10,))
    conn.commit()
    with mock.patch.object(builtins, "hash", return_value=222):
        r10b = safe(importing.apply, [c10], source="k638_import")
    row10b = conn.execute("SELECT id FROM episodes WHERE what=?", (text10,)).fetchone()
    id10b = row10b["id"] if row10b else ""
    r10c = safe(importing.apply, [c10], source="k638_import")
    ck("R10_importing_apply_deterministic_id",
       id10a == id10b and bool(re.fullmatch(r"im[0-9a-f]{13}", id10a or ""))
       and r10a == (1, 0) and r10b == (1, 0) and r10c == (0, 1),
       {"id_a": id10a, "id_b": id10b, "runs": [r10a, r10b, r10c]})

    # ============================================================
    # R11 memory.commitments：裸时间词（"明天会下雨吗"）也被当显式承诺
    # ============================================================
    q11a = safe(commitments.is_explicit_commitment, "明天会下雨吗")
    q11b = safe(commitments.is_explicit_commitment, "记得明天提醒我交材料")
    q11c = safe(commitments.is_explicit_commitment, "我明天下午三点要去医院复查")
    q11d = safe(commitments.is_explicit_commitment, "回头我请你喝奶茶")
    ck("R11_commitment_requires_cue_not_bare_time",
       q11a is False and q11b is True and q11c is True and q11d is False,
       {"weather": q11a, "remind": q11b, "plan": q11c, "empty_promise": q11d})

    # ============================================================
    # R12 memory.candidates.resolve_conflict：不校验 choose / 缺字段仍标 approved
    # ============================================================
    old12 = "k638_old_profile"
    conn.execute("DELETE FROM user_profile WHERE id=? OR source_text LIKE 'K638候选%'", (old12,))
    conn.execute(
        "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,source_text,source_seq,"
        "status,sensitivity,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (old12, "identity", "city", "上海", 2, 0.9, "K638旧值", 0, "active", "normal", now, now),
    )
    conn.commit()
    c12a = safe(candidates.add_candidate, conn, kind="profile", text="K638候选A",
                payload={"conflict_with": old12, "category": "identity", "facet": "city",
                         "value": "北京"}, status="pending")
    c12b = safe(candidates.add_candidate, conn, kind="profile", text="K638候选B",
                payload={"conflict_with": old12, "category": "", "facet": "", "value": ""},
                status="pending")
    c12c = safe(candidates.add_candidate, conn, kind="profile", text="K638候选C",
                payload={"conflict_with": old12, "category": "identity", "facet": "city",
                         "value": "北京"}, status="pending")
    cid12a = c12a.get("id", "") if isinstance(c12a, dict) else ""
    cid12b = c12b.get("id", "") if isinstance(c12b, dict) else ""
    cid12c = c12c.get("id", "") if isinstance(c12c, dict) else ""
    bad_choice12 = safe(candidates.resolve_conflict, conn, cid12a, "banana")
    missing12 = safe(candidates.resolve_conflict, conn, cid12b, "new")
    st12a = conn.execute("SELECT status FROM memory_candidates WHERE id=?", (cid12a,)).fetchone()["status"]
    st12b = conn.execute("SELECT status FROM memory_candidates WHERE id=?", (cid12b,)).fetchone()["status"]
    old_still12 = conn.execute("SELECT status FROM user_profile WHERE id=?", (old12,)).fetchone()["status"]
    good12 = safe(candidates.resolve_conflict, conn, cid12c, "new")
    old12_after = conn.execute("SELECT status FROM user_profile WHERE id=?", (old12,)).fetchone()["status"]
    new12_active = conn.execute(
        "SELECT value FROM user_profile WHERE category='identity' AND facet='city' AND status='active'"
    ).fetchall()
    ck("R12_resolve_conflict_validates_choice_and_fields",
       isinstance(bad_choice12, dict) and bad_choice12.get("ok") is False and st12a == "pending"
       and isinstance(missing12, dict) and missing12.get("ok") is False and st12b == "pending"
       and old_still12 == "active"
       and isinstance(good12, dict) and good12.get("ok") is True
       and old12_after == "superseded"
       and any(r["value"] == "北京" for r in new12_active),
       {"bad_choice": bad_choice12, "missing": missing12, "states": [st12a, st12b, old_still12],
        "good": good12, "old_after": old12_after, "active": [r["value"] for r in new12_active]})

    # ============================================================
    # R13 core.travel._hour_of：没有时间戳按 0 解析成 "8 点出的门"
    # ============================================================
    h13a = safe(travel._hour_of, {"title": "公园"})
    ts13 = int(datetime.datetime(2026, 12, 22, 9, 0, 0).timestamp() * 1000)
    h13b = safe(travel._hour_of, {"ts": ts13})
    ck("R13_travel_missing_ts_no_fake_hour",
       h13a == "" and h13b == "9 点",
       {"missing": h13a, "valid": h13b})

    # ============================================================
    # R14 core.slot.observe：同一句话重复喂刷新最后时间，30 分钟窗口被无限续命
    # ============================================================
    slot.reset()
    sid14 = "k638_slot"
    t14 = 1_800_000
    o14a = safe(slot.observe, sid14, "加班好累", now=t14)
    o14b = safe(slot.observe, sid14, "今天又加班好累", now=t14 + 1000)
    dup14 = safe(slot.observe, sid14, "今天又加班好累", now=t14 + 1000 + 29 * 60 * 1000)
    still14 = safe(slot.get, sid14, now=t14 + 1000 + 29 * 60 * 1000)
    expired14 = safe(slot.get, sid14, now=t14 + 1000 + 31 * 60 * 1000)
    slot.reset()
    ck("R14_slot_duplicate_feed_does_not_extend_window",
       isinstance(o14b, dict) and isinstance(dup14, dict) and isinstance(still14, dict)
       and expired14 is None,
       {"second": o14b, "dup": dup14, "at29m": still14, "at31m": expired14})

    # ============================================================
    # R15 safety.frequency.can_fire：规则 enabled=0 被当不存在，仍返回可触发
    # ============================================================
    conn.execute("DELETE FROM proactive_rules WHERE type=?", ("k638_disabled_rule",))
    conn.execute(
        "INSERT INTO proactive_rules(id,type,condition,cooldown_sec,daily_limit,enabled,last_fired_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("k638_pr1", "k638_disabled_rule", "", 86400, 3, 0, None),
    )
    conn.execute("DELETE FROM messages WHERE session_id=?", ("k638-freq",))
    conn.commit()
    with mock.patch.object(frequency, "is_quiet_time", return_value=False), \
            mock.patch("app.api.features.focus_on", return_value=False), \
            mock.patch("app.core.context_etiquette.allows", return_value=True), \
            mock.patch("app.core.forgiving_absence.allows", return_value=True), \
            mock.patch("app.core.quiet_spell.allows", return_value=True), \
            mock.patch("app.safety.foreground.fullscreen_active", return_value=False):
        f15a = safe(frequency.can_fire, "k638-freq", "k638_disabled_rule", 24, 3)
        conn.execute("UPDATE proactive_rules SET enabled=1, last_fired_at=? WHERE id=?", (now, "k638_pr1"))
        conn.commit()
        f15b = safe(frequency.can_fire, "k638-freq", "k638_disabled_rule", 24, 3)
        conn.execute("UPDATE proactive_rules SET last_fired_at=0 WHERE id=?", ("k638_pr1",))
        conn.commit()
        f15c = safe(frequency.can_fire, "k638-freq", "k638_disabled_rule", 24, 3)
    ck("R15_frequency_disabled_rule_blocks",
       f15a is False and f15b is False and f15c is True,
       {"disabled": f15a, "cooling": f15b, "ready": f15c})

    # ============================================================
    # R16 safety.followup：同一会话连续两次 high 事件留下两条 open，回访会重复发
    # ============================================================
    sid16 = "k638_fu"
    conn.execute("DELETE FROM safety_events WHERE session_id=?", (sid16,))
    conn.commit()
    safe(followup.record_event, sid16, "high")
    safe(followup.record_event, sid16, "high")
    fu16 = conn.execute(
        "SELECT COUNT(*) c FROM safety_events WHERE session_id=? AND closed=0", (sid16,)
    ).fetchone()["c"]
    fu16_closed = conn.execute(
        "SELECT COUNT(*) c FROM safety_events WHERE session_id=? AND closed=1", (sid16,)
    ).fetchone()["c"]
    ck("R16_followup_single_open_window_per_session",
       fu16 == 1 and fu16_closed == 1,
       {"open": fu16, "closed": fu16_closed})

    # ============================================================
    # R17 safety.gate.crisis_reply：未知级别（none）兜底成 high 危机话术
    # ============================================================
    g17a = safe(gate.crisis_reply, "none")
    g17b = safe(gate.crisis_reply, "")
    g17c = safe(gate.crisis_reply, "high")
    g17d = safe(gate.crisis_reply, "low")
    ck("R17_crisis_reply_unknown_level_empty",
       g17a == "" and g17b == ""
       and g17c == gate.CRISIS_REPLY["high"] and g17d == gate.CRISIS_REPLY["low"],
       {"none": repr(g17a), "empty": repr(g17b), "high_ok": g17c == gate.CRISIS_REPLY["high"]})

    # ============================================================
    # R18 core.autocatalog：三源全失败仍盖 ok=true 戳，7 天周期直接跳过重试
    # ============================================================
    with mock.patch.object(autocatalog, "_get", side_effect=RuntimeError("offline-k638")) as mget:
        r18a = safe(autocatalog.refresh, force=True)
        r18b = safe(autocatalog.refresh, force=False)
        calls18 = mget.call_count
    st18 = safe(autocatalog.status)
    ck("R18_autocatalog_failure_not_ok_stamp",
       isinstance(r18a, dict) and all(isinstance(v, str) and ("失败" in v or "异常" in v or "没解析" in v)
                                      for v in r18a.values())
       and isinstance(st18, dict) and st18.get("ok") is False
       and isinstance(r18b, dict) and r18b.get("skipped") is not True
       and calls18 == 6,
       {"first": r18a, "second": r18b, "status": st18, "calls": calls18})

    # ============================================================
    # R19 tasks.proactive_guard：低信息模板按子串匹配，误杀带具体内容的长句
    # ============================================================
    g19a = safe(proactive_guard.validate_text, "我在呢，你忙你的，我先把明天的材料整理好")
    g19b = safe(proactive_guard.validate_text, "我在呢，你忙你的。")
    g19c = safe(proactive_guard.validate_text, "早上好呀，今天有什么安排吗")
    g19d = safe(proactive_guard.validate_text, "估计你在忙。刚才那句我先记着了，等你有空接着聊。")
    ck("R19_proactive_guard_template_exact_match",
       g19a == [] and "空洞模板问候" in g19b and "空洞模板问候" in g19c
       and "空洞模板问候" in g19d,
       {"concrete": g19a, "exact_old": g19b, "exact_morning": g19c, "generic_tail": g19d})

    # ============================================================
    # R20 core.moment_gen._gate：数字闸门用子串（99 in 199），编造 99 元也能过
    # ============================================================
    m20a = safe(moment_gen._gate, "今天花了99元买了本书", {"text": "今天买了199元的东西"})
    m20b = safe(moment_gen._gate, "今天买了199元的东西真划算", {"text": "今天买了199元的东西"})
    ck("R20_moment_gate_numeric_token_exact",
       m20a is False and m20b is True,
       {"fake_99_vs_199": m20a, "same_199": m20b})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k638_audit_fixes", "passed": passed, "total": total,
           "all_ok": passed == total, "results": RESULTS}
    ev = ROOT / "eval" / "autonomy" / "k638_audit_fixes.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} PASS -> {ev}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())