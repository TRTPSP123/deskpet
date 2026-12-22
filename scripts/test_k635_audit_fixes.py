# -*- coding: utf-8 -*-
"""K635 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k635_audit_fixes.py
输出：eval/autonomy/k635_audit_fixes.json
"""
from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import wave
import zipfile
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k635-test-"))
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
    from app.api import features as features_api
    from app.api import memory as memory_api
    from app.core import billing as billing_mod
    from app.core import memwatch as memwatch_mod
    from app.core import moment_gen as mg_mod
    from app.core import persona_core as pc_mod
    from app.core import persona_version as pv_mod
    from app.core import quota as quota_mod
    from app.core import stage as stage_mod
    from app.memory import deletion as deletion_mod
    from app.memory import dream as dream_mod
    from app.memory import forgetting as forgetting_mod
    from app.memory import ledger as ledger_mod
    from app.memory import m1_claims as m1_mod
    from app.memory import pending as pending_mod
    from app.memory import privacy as privacy_mod
    from app.memory import store as store_mod
    from app.memory import user_profile as profile_mod
    from app.safety import frequency as freq_mod
    from app.tools import doc_parse
    from app.voice import asr as asr_mod
    from app.voice import bubble as bubble_mod
    from app.voice import tts as tts_mod

    db.get_root_conn()
    conn = db.get_conn()

    for k, v in {
        "ui.focus_auto": "0", "ui.focus_until": "0", "etiquette.enabled": "0",
        "grace.away": "", "memory.redact_pii": "1",
    }.items():
        settings_store.set(k, v)

    def dmsg(sid: str, seq: int, role: str, content: str, ts_ms: int,
             status: str = "normal") -> str:
        mid = f"m_{sid}_{seq}"
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time, status) "
            "VALUES(?,?,?,?,?,?,?)", (mid, sid, seq, role, content, ts_ms, status))
        return mid

    today = datetime.datetime.now().date()
    today_ms = int(datetime.datetime.combine(today, datetime.time(0, 1)).timestamp() * 1000)
    yday_ms = int(datetime.datetime.combine(today - datetime.timedelta(days=1),
                                            datetime.time(12)).timestamp() * 1000)

    # ============================================================
    # R01 forgetting.forget_episode：probe 里的 LIKE 通配符误删无关摘要/候选
    # ============================================================
    s1 = "s_k635_r01"
    store_mod.create_session(s1)
    now1 = int(time.time() * 1000)
    conn.execute("INSERT INTO episodes(id, session_id, what, status, created_at) "
                 "VALUES('ep_a1', ?, '100%', 'active', ?)", (s1, now1))
    conn.execute("INSERT INTO episodes(id, session_id, what, status, created_at) "
                 "VALUES('ep_b1', ?, '预算100元', 'active', ?)", (s1, now1))
    conn.execute("INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, status, created_at) "
                 "VALUES('sum_b1', ?, 1, 1, '预算100元买菜', 'm9', 'active', ?)", (s1, now1))
    conn.execute("INSERT INTO memory_candidates(id, session_id, kind, text, status, created_at) "
                 "VALUES('cand_b1', ?, 'fact', '预算100元', 'pending', ?)", (s1, now1))
    conn.commit()
    res1 = forgetting_mod.forget_episode(conn, "ep_a1", probe_text="100%", now=now1)
    remain1 = {
        "ep_b": conn.execute("SELECT COUNT(*) c FROM episodes WHERE id='ep_b1'").fetchone()["c"],
        "sum_b": conn.execute("SELECT COUNT(*) c FROM summaries WHERE id='sum_b1'").fetchone()["c"],
        "cand_b": conn.execute("SELECT COUNT(*) c FROM memory_candidates WHERE id='cand_b1'").fetchone()["c"],
        "ep_a": conn.execute("SELECT COUNT(*) c FROM episodes WHERE id='ep_a1'").fetchone()["c"],
    }
    ck("R01_forgetting_like_wildcard_escaped",
       res1.get("ok") is True and res1.get("residual_count") == 0
       and res1.get("verified") is True
       and remain1 == {"ep_b": 1, "sum_b": 1, "cand_b": 1, "ep_a": 0},
       {"res": {k: res1.get(k) for k in ("ok", "affected", "residual_count", "verified")},
        "remain": remain1})

    # ============================================================
    # R02 forgetting.forget_episode：source_ids=JSON 多 id 时血缘派生/情绪未删
    # ============================================================
    s2 = "s_k635_r02"
    store_mod.create_session(s2)
    now2 = int(time.time() * 1000)
    conn.execute("INSERT INTO episodes(id, session_id, what, source_ids, status, created_at) "
                 "VALUES('ep_multi', ?, '原始事件', ?, 'active', ?)",
                 (s2, json.dumps(["msg_m1", "msg_m2"]), now2))
    conn.execute("INSERT INTO memory_lineage(id, parent_type, parent_id, child_type, child_id, created_at) "
                 "VALUES('lin1', 'message', 'msg_m1', 'candidate', 'cand_m1', ?)", (now2,))
    conn.execute("INSERT INTO memory_lineage(id, parent_type, parent_id, child_type, child_id, created_at) "
                 "VALUES('lin2', 'message', 'msg_m2', 'summary', 'sum_m2', ?)", (now2,))
    conn.execute("INSERT INTO memory_candidates(id, session_id, kind, text, source_msg_id, status, created_at) "
                 "VALUES('cand_m1', ?, 'fact', '派生候选一段', 'msg_m1', 'pending', ?)", (s2, now2))
    conn.execute("INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, status, created_at) "
                 "VALUES('sum_m2', ?, 1, 1, '派生摘要一段', 'msg_m2', 'active', ?)", (s2, now2))
    conn.execute("INSERT INTO emotion_memory(id, emotion, source_msg_id, created_at) "
                 "VALUES('emo_m1', '开心', 'msg_m1', ?)", (now2,))
    conn.execute("INSERT INTO emotion_memory(id, emotion, source_msg_id, created_at) "
                 "VALUES('emo_m2', '开心', 'msg_m2', ?)", (now2,))
    conn.commit()
    res2 = forgetting_mod.forget_episode(conn, "ep_multi", probe_text="原始事件", now=now2)
    remain2 = {
        "cand": conn.execute("SELECT COUNT(*) c FROM memory_candidates WHERE id='cand_m1'").fetchone()["c"],
        "sum": conn.execute("SELECT COUNT(*) c FROM summaries WHERE id='sum_m2'").fetchone()["c"],
        "emo": conn.execute("SELECT COUNT(*) c FROM emotion_memory WHERE id IN ('emo_m1','emo_m2')").fetchone()["c"],
    }
    ck("R02_forgetting_multi_source_ids_lineage_deleted",
       res2.get("ok") is True and res2.get("verified") is True
       and remain2 == {"cand": 0, "sum": 0, "emo": 0},
       {"res": {k: res2.get(k) for k in ("ok", "verified", "residual_count", "deleted")},
        "remain": remain2})

    # ============================================================
    # R03 m1_claims.ingest_user_claim：用户说「忘了%吧」LIKE 通配清空全部 claim/画像
    # ============================================================
    s3 = "s_k635_r03"
    store_mod.create_session(s3)
    m1_mod.add_claim(conn, content="张三", kind="semantic_fact", source_type="user_stated",
                     topic_key="name", permission="use_implicit")
    m1_mod.add_claim(conn, content="住在合肥", kind="semantic_fact", source_type="user_stated",
                     topic_key="city", permission="use_implicit")
    m1_mod.add_claim(conn, content="喜欢猫", kind="preference", source_type="user_stated",
                     topic_key="pref_like:猫", permission="use_implicit")
    profile_mod._upsert("A2", "常驻地", "合肥", 2, 0.95, "我住在合肥", 1)
    before3 = conn.execute("SELECT COUNT(*) c FROM memory_claims WHERE status='active'").fetchone()["c"]
    res3 = m1_mod.ingest_user_claim(conn, s3, "msg_r03", "忘了%吧", now_ms=now1)
    after3_claims = conn.execute("SELECT COUNT(*) c FROM memory_claims WHERE status='active'").fetchone()["c"]
    after3_profiles = conn.execute(
        "SELECT COUNT(*) c FROM user_profile WHERE status='active' AND value='合肥'").fetchone()["c"]
    ck("R03_m1_forget_like_wildcard_escaped",
       before3 == 3 and after3_claims == 3 and after3_profiles == 1 and not res3.get("deleted"),
       {"before": before3, "after": after3_claims, "profiles": after3_profiles,
        "deleted": res3.get("deleted")})

    # ============================================================
    # R04 dream.recall_by_clue：空线索/「%」线索匹配全表并错误重新激活冷记忆
    # ============================================================
    s4 = "s_k635_r04"
    store_mod.create_session(s4)
    dmsg(s4, 1, "user", "聊到电影《星际》", today_ms)
    conn.execute("INSERT INTO episodes(id, session_id, what, salience, status, zone, created_at) "
                 "VALUES('ep_cold1', ?, '电影讨论', 0.8, 'active', 'cold', ?)", (s4, today_ms))
    conn.execute("INSERT INTO episodes(id, session_id, what, salience, status, zone, created_at) "
                 "VALUES('ep_cold2', ?, '另一段冷记忆', 0.8, 'active', 'cold', ?)", (s4, today_ms))
    conn.commit()
    res4a = dream_mod.recall_by_clue(s4, "")
    res4b = dream_mod.recall_by_clue(s4, "%")
    zones4 = {
        r["id"]: r["zone"] for r in conn.execute(
            "SELECT id, zone FROM episodes WHERE id IN ('ep_cold1','ep_cold2')").fetchall()
    }
    ck("R04_dream_empty_and_wildcard_clue_safe",
       res4a.get("hit") is False and res4a.get("messages") == [] and res4a.get("episodes") == []
       and res4b.get("hit") is False and res4b.get("messages") == [] and res4b.get("episodes") == []
       and zones4 == {"ep_cold1": "cold", "ep_cold2": "cold"},
       {"empty": res4a, "pct": res4b, "zones": zones4})

    # ============================================================
    # R05 deletion.preview_delete：关键词含 % / _ 时列出全部无关消息
    # ============================================================
    s5 = "s_k635_r05"
    store_mod.create_session(s5)
    dmsg(s5, 1, "user", "今天天气不错", today_ms)
    dmsg(s5, 2, "user", "折扣50%", today_ms)
    dmsg(s5, 3, "user", "变量a_b", today_ms)
    conn.commit()
    pct5 = deletion_mod.preview_delete(s5, "删除%")
    und5 = deletion_mod.preview_delete(s5, "删除_")
    ck("R05_delete_preview_like_wildcard_escaped",
       pct5.get("count") == 1 and [x["seq"] for x in pct5.get("items", [])] == [2]
       and und5.get("count") == 1 and [x["seq"] for x in und5.get("items", [])] == [3],
       {"pct": [x["seq"] for x in pct5.get("items", [])],
        "underscore": [x["seq"] for x in und5.get("items", [])]})

    # ============================================================
    # R06 privacy.redact：中文紧邻密钥/Bearer/邮箱时词边界失效不脱敏
    # ============================================================
    raw6 = "我的api_key=abcdefgh123456，用Bearer abcdefghijklmnop，密钥sk-abcdefghijklmnopqrst，邮箱someone@example.com"
    out6 = privacy_mod.redact(raw6, enabled=True)
    ck("R06_privacy_redacts_ascii_secrets_next_to_chinese",
       "abcdefgh123456" not in out6 and "abcdefghijklmnop" not in out6
       and "sk-abcdefghijklmnopqrst" not in out6 and "someone@example.com" not in out6
       and "[REDACTED:secret]" in out6 and "[REDACTED:bearer]" in out6
       and "[REDACTED:api_key]" in out6 and "[REDACTED:email]" in out6
       and privacy_mod.redact("我的爱好是读书", enabled=True) == "我的爱好是读书",
       {"out": out6})

    # ============================================================
    # R07 pending.retry：两个并发 retry 同时捞到同一条并重复调用 generator
    # ============================================================
    conn.execute("DELETE FROM pending_thoughts")
    conn.commit()
    pending_mod.add("s_pending_r07", "2026-12-22", parts=["想一想"], due_at=1)
    calls7: list[int] = []
    lock7 = threading.Lock()

    def gen7(session_id, day, parts):
        with lock7:
            calls7.append(1)
        time.sleep(0.15)
        return {"summary": "想通了"}

    outs7: list[dict] = []
    go7 = threading.Event()

    def work7():
        go7.wait()
        outs7.append(pending_mod.retry(now=1000, limit=5, generator=gen7))

    ts7 = [threading.Thread(target=work7, daemon=True) for _ in range(2)]
    for t in ts7:
        t.start()
    go7.set()
    for t in ts7:
        t.join(timeout=3.0)
    ck("R07_pending_retry_single_claim_under_concurrency",
       len(calls7) == 1 and sum(int(x.get("done") or 0) for x in outs7) == 1
       and all(not t.is_alive() for t in ts7),
       {"calls": len(calls7), "outs": outs7})

    # ============================================================
    # R08 billing.is_peak_hour：naive 本地时间被当 UTC，DeepSeek 峰谷价错 8 小时
    # ============================================================
    utc_peak8 = datetime.datetime(2026, 12, 22, 2, 0, tzinfo=datetime.timezone.utc)  # 周二 UTC 02:00 = 北京 10:00
    local_naive8 = utc_peak8.astimezone().replace(tzinfo=None)
    peak8 = billing_mod.is_peak_hour(local_naive8)
    price8 = billing_mod.price_of("deepseek-flash", local_naive8)
    utc_off8 = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=datetime.timezone.utc)  # 北京 20:00 空闲
    local_off8 = utc_off8.astimezone().replace(tzinfo=None)
    off8 = billing_mod.is_peak_hour(local_off8)
    ck("R08_billing_naive_local_datetime_peak_hour",
       peak8 is True and off8 is False
       and tuple(price8) == tuple(billing_mod.PRICES_PEAK["deepseek-flash"]),
       {"local_peak": str(local_naive8), "peak": peak8, "off": off8, "price": price8})

    # ============================================================
    # R09 quota：每日 100 轮额度把软删/静音用户消息也算进去
    # ============================================================
    s9d, s9n = "s_k635_r09_del", "s_k635_r09_normal"
    store_mod.create_session(s9d)
    store_mod.create_session(s9n)
    for i in range(100):
        dmsg(s9d, i + 1, "user", f"旧消息{i}", today_ms, status="deleted")
        dmsg(s9n, i + 1, "user", f"正常消息{i}", today_ms, status="normal")
    conn.commit()
    q9 = (quota_mod.check_quota(s9d), quota_mod.quota_remaining(s9d),
          quota_mod.check_quota(s9n), quota_mod.quota_remaining(s9n))
    ck("R09_quota_counts_only_normal_messages",
       q9 == (True, 100, False, 0), {"quota": q9})

    # ============================================================
    # R10 frequency.can_fire：今日主动上限把已删/静音 proactive 消息算进去
    # ============================================================
    s10d, s10n = "s_k635_r10_del", "s_k635_r10_normal"
    store_mod.create_session(s10d)
    store_mod.create_session(s10n)
    for i in range(3):
        dmsg(s10d, i + 1, "proactive", f"旧主动{i}", today_ms, status="deleted")
        dmsg(s10n, i + 1, "proactive", f"正常主动{i}", today_ms, status="normal")
    conn.commit()
    with mock.patch.object(freq_mod, "is_quiet_time", lambda *a, **k: False), \
            mock.patch("app.api.features.focus_on", lambda: False), \
            mock.patch("app.safety.foreground.fullscreen_active", lambda: False), \
            mock.patch("app.core.context_etiquette.allows", lambda *a, **k: True), \
            mock.patch("app.core.forgiving_absence.allows", lambda *a, **k: True), \
            mock.patch("app.core.quiet_spell.allows", lambda *a, **k: True):
        f10d = freq_mod.can_fire(s10d, "k635_rule_d", daily_limit=3)
        f10n = freq_mod.can_fire(s10n, "k635_rule_n", daily_limit=3)
    ck("R10_frequency_daily_count_only_normal", f10d is True and f10n is False,
       {"deleted_session": f10d, "normal_session": f10n})

    # ============================================================
    # R11 stage：关系阶段统计把已删/静音用户消息算进对话条数与天数
    # ============================================================
    s11 = "s_k635_r11"
    store_mod.create_session(s11)
    seq11 = 0
    for days_ago in (0, 1, 2):
        day_ms = int(datetime.datetime.combine(today - datetime.timedelta(days=days_ago),
                                               datetime.time(12)).timestamp() * 1000)
        for j in range(10):
            seq11 += 1
            dmsg(s11, seq11, "user", f"已删消息{seq11}", day_ms + j * 1000, status="deleted")
    conn.commit()
    st11 = stage_mod.evaluate(s11)
    stage11 = stage_mod.current(s11)
    ck("R11_stage_stats_ignore_deleted_messages",
       st11.get("changed") is False and stage11 == "stranger"
       and st11.get("stats", {}).get("msgs") == 0 and st11.get("stats", {}).get("days") == 0,
       {"eval": st11, "stage": stage11})

    # ============================================================
    # R12 api.memory.diary_gaps：只有已删/静音消息的一天仍被列为「有对话缺日记」
    # ============================================================
    s12 = "s_k635_r12"
    store_mod.create_session(s12)
    for i in range(20):
        dmsg(s12, i + 1, "user", f"今天已删{i}", today_ms + i * 1000, status="deleted")
        dmsg(s12, i + 21, "user", f"昨天正常{i}", yday_ms + i * 1000, status="normal")
    conn.commit()
    gaps12 = memory_api.diary_gaps(days=14)
    gapdays12 = {x["day"]: x["messages"] for x in gaps12.get("gaps", [])}
    expected_today12 = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE role='user' AND status='normal' "
        "AND date(time/1000,'unixepoch','localtime')=?", (today.isoformat(),)
    ).fetchone()["c"]
    ck("R12_diary_gaps_ignore_deleted_messages",
       gapdays12.get(today.isoformat()) == expected_today12
       and gapdays12.get((today - datetime.timedelta(days=1)).isoformat()) == 20,
       {"gaps": gaps12.get("gaps"), "expected_today_normal": expected_today12,
        "today": today.isoformat()})

    # ============================================================
    # R13 api.features call state：过期通话未清理，start/heartbeat 续用旧会话
    # ============================================================
    now13 = int(time.time() * 1000)
    old13 = now13 - 60000
    features_api._CALL.update(active=True, started_at=old13, last_seen=now13 - 20000,
                              session_id="old-call")
    start13 = features_api.set_call_state(features_api.CallStateIn(action="start", session_id="new-call"))
    features_api._CALL.update(active=True, started_at=old13, last_seen=now13 - 20000,
                              session_id="old-call-2")
    hb13 = features_api.set_call_state(features_api.CallStateIn(action="heartbeat", session_id="new-call-2"))
    features_api._CALL.update(active=False, started_at=0, last_seen=0, session_id="")
    ck("R13_call_state_expired_reset_on_start_and_heartbeat",
       start13.get("active") is True and start13.get("session_id") == "new-call"
       and int(start13.get("started_at") or 0) >= now13 - 500
       and int(start13.get("elapsed_ms") or 0) < 1000
       and hb13.get("active") is False and hb13.get("session_id") == "",
       {"start": start13, "heartbeat": hb13})

    # ============================================================
    # R14 api.features focus_session_status：到点写日志无锁，并发轮询重复写 focus_log
    # ============================================================
    now14 = int(time.time() * 1000)
    state14 = {"minutes": 25, "started_at": now14 - 2000000, "until": now14 - 1000,
               "done_pending": False, "closed": False}
    logs14: list[dict] = []
    lock14 = threading.Lock()

    def fake_load14():
        snap = dict(state14)
        time.sleep(0.05)
        return snap

    def fake_save14(d):
        state14.clear()
        state14.update(d)
        return True

    def fake_log14(s, now_ms):
        with lock14:
            logs14.append({"s": dict(s), "now": now_ms})

    outs14: list[dict] = []
    go14 = threading.Event()

    def work14():
        go14.wait()
        outs14.append(features_api.focus_session_status())

    with mock.patch.object(features_api, "_load_session", fake_load14), \
            mock.patch.object(features_api, "_save_session", fake_save14), \
            mock.patch.object(features_api, "_log_focus_done", fake_log14):
        ts14 = [threading.Thread(target=work14, daemon=True) for _ in range(2)]
        for t in ts14:
            t.start()
        go14.set()
        for t in ts14:
            t.join(timeout=3.0)
    ck("R14_focus_session_done_logged_once_under_concurrency",
       len(logs14) == 1 and state14.get("done_pending") is True
       and len(outs14) == 2 and all(x.get("done_pending") for x in outs14),
       {"logs": len(logs14), "done_pending": state14.get("done_pending"), "outs": outs14})

    # ============================================================
    # R15 voice.bubble.make：mark_voice 抛错/未命中后留下孤儿 mp3
    # ============================================================
    vdir15 = Path(bubble_mod.clip_dir())
    before15 = {p.name for p in vdir15.glob("*.mp3")}
    fake_audio15 = b"ID3" + b"\x00" * 120
    with mock.patch.object(tts_mod, "synthesize", lambda text, emotion="calm": fake_audio15), \
            mock.patch.object(bubble_mod.store, "mark_voice", side_effect=RuntimeError("db locked")):
        r15a = bubble_mod.make("s_k635_r15", 1, "你好", "calm")
    after_a15 = {p.name for p in vdir15.glob("*.mp3")}
    with mock.patch.object(tts_mod, "synthesize", lambda text, emotion="calm": fake_audio15), \
            mock.patch.object(bubble_mod.store, "mark_voice", lambda *a, **k: False):
        r15b = bubble_mod.make("s_k635_r15", 2, "你好呀", "calm")
    after_b15 = {p.name for p in vdir15.glob("*.mp3")}
    ck("R15_voice_bubble_cleans_orphan_on_mark_failure",
       r15a == ("", 0) and r15b == ("", 0) and after_a15 == before15 and after_b15 == before15,
       {"exc": r15a, "false": r15b, "added_a": sorted(after_a15 - before15),
        "added_b": sorted(after_b15 - before15)})

    # ============================================================
    # R16 voice.asr.transcribe：ws.recv 无超时，服务端不回包永久挂住
    # ============================================================
    class FakeWs16:
        def __init__(self):
            self.closed = False

        async def send(self, _data):
            return None

        async def recv(self):
            await asyncio.sleep(30)
            return b""

        async def close(self):
            self.closed = True

    buf16 = io.BytesIO()
    with wave.open(buf16, "wb") as w16:
        w16.setnchannels(1)
        w16.setsampwidth(2)
        w16.setframerate(16000)
        w16.writeframes(b"\x00\x00" * 160)
    wav16 = buf16.getvalue()
    fake_ws16 = FakeWs16()

    async def fake_connect16(_url, **_kw):
        return fake_ws16

    async def run16():
        with mock.patch.object(asr_mod.websockets, "connect", fake_connect16), \
                mock.patch.object(asr_mod, "RECV_TIMEOUT_S", 0.08, create=True):
            try:
                return await asyncio.wait_for(asr_mod.transcribe(wav16, api_key="k"), timeout=0.6)
            except Exception as exc:  # noqa: BLE001
                return "ERR:" + type(exc).__name__

    t0_16 = time.time()
    res16 = asyncio.run(run16())
    elapsed16 = round(time.time() - t0_16, 2)
    ck("R16_asr_recv_timeout_returns_none",
       res16 is None and elapsed16 < 0.6 and fake_ws16.closed is True,
       {"res": res16, "elapsed": elapsed16, "closed": fake_ws16.closed})

    # ============================================================
    # R17 memwatch：stop 后再次 start，_stop 未清导致新线程立即退出
    # ============================================================
    memwatch_mod.stop()
    if memwatch_mod._thread is not None:
        memwatch_mod._thread.join(timeout=1.0)
    memwatch_mod.start(TMP / "k635_mem.log", interval_s=60)
    time.sleep(0.12)
    alive17 = bool(memwatch_mod._thread is not None and memwatch_mod._thread.is_alive())
    memwatch_mod.stop()
    if memwatch_mod._thread is not None:
        memwatch_mod._thread.join(timeout=1.0)
    ck("R17_memwatch_restart_after_stop", alive17 is True, {"alive": alive17})

    # ============================================================
    # R18 persona_version.rollback_to：非法历史值写坏 persona core；且需原子写
    # ============================================================
    p18 = pc_mod.path()
    orig18 = p18.read_text(encoding="utf-8") if p18.exists() else None
    badRet18 = None
    after18_ok = False
    after18 = None
    okRet18 = None
    try:
        cur18 = pc_mod.ensure()
        conn.execute(
            "INSERT INTO memory_versions(id, memory_type, memory_id, old_value, new_value, reason, status, created_at) "
            "VALUES('vbad_k635', 'persona', 'core', ?, '{}', 'bad history', 'applied', ?)",
            ("[1,2,3]", now1))
        conn.commit()
        try:
            badRet18 = pv_mod.rollback_to("vbad_k635")
        except Exception as exc:  # noqa: BLE001
            badRet18 = "ERR:" + type(exc).__name__
        pc_mod.reset_for_test()
        after18_ok = True
        try:
            after18 = pc_mod.ensure()
        except Exception as exc:  # noqa: BLE001
            after18_ok = False
            after18 = {"err": type(exc).__name__}
        # 恢复原始 persona，再验证合法历史仍能正常回滚
        if orig18 is not None:
            p18.write_text(orig18, encoding="utf-8")
        pc_mod.reset_for_test()
        conn.execute(
            "INSERT INTO memory_versions(id, memory_type, memory_id, old_value, new_value, reason, status, created_at) "
            "VALUES('vok_k635', 'persona', 'core', ?, ?, 'valid history', 'applied', ?)",
            (json.dumps(cur18, ensure_ascii=False), json.dumps({**cur18, "base_text": "改过"}, ensure_ascii=False), now1))
        conn.commit()
        try:
            okRet18 = pv_mod.rollback_to("vok_k635")
        except Exception as exc:  # noqa: BLE001
            okRet18 = "ERR:" + type(exc).__name__
    finally:
        if orig18 is not None:
            p18.write_text(orig18, encoding="utf-8")
        pc_mod.reset_for_test()
    ck("R18_persona_rollback_rejects_invalid_history_structure",
       badRet18 is None and after18_ok is True and isinstance(after18, dict)
       and okRet18 == cur18,
       {"bad_ret": badRet18, "after_ok": after18_ok,
        "after": {k: after18.get(k) for k in ("base", "base_text")} if isinstance(after18, dict) else after18,
        "valid_ret_ok": okRet18 == cur18})

    # ============================================================
    # R19 doc_parse 实体解码错位：纯文本被 unescape、pptx 被双重 unescape、docx 直读未解码
    # ============================================================
    txt19 = doc_parse.parse("note.txt", b"A&amp;B")
    dx19 = io.BytesIO()
    with zipfile.ZipFile(dx19, "w") as z:
        z.writestr("word/document.xml",
                   "<w:document><w:body><w:p><w:r><w:t>A &lt; B &amp; C</w:t></w:r></w:p></w:body></w:document>")
    docx19 = doc_parse.parse("a.docx", dx19.getvalue())
    px19 = io.BytesIO()
    with zipfile.ZipFile(px19, "w") as z:
        z.writestr("ppt/slides/slide1.xml",
                   "<p:sld><a:t>A &amp;lt; B</a:t></p:sld>")
    pptx19 = doc_parse.parse("a.pptx", px19.getvalue())
    ck("R19_doc_parse_entity_decode_once_and_text_verbatim",
       txt19.get("text") == "A&amp;B" and docx19.get("text") == "A < B & C"
       and pptx19.get("text") == "A &lt; B",
       {"txt": txt19.get("text"), "docx": docx19.get("text"), "pptx": pptx19.get("text")})

    # ============================================================
    # R20 moment_gen._gate：素材里只要有任意数字，正文编造别的数字也能过闸
    # ============================================================
    gate_bad = mg_mod._gate("今天花了999元买书", {"text": "每天3点睡觉"})
    gate_ok_src = mg_mod._gate("每天3点睡觉确实不错", {"text": "每天3点睡觉"})
    gate_ok_nodigit = mg_mod._gate("今天睡得挺早的", {"text": "每天3点睡觉"})
    ck("R20_moment_gate_checks_every_number",
       gate_bad is False and gate_ok_src is True and gate_ok_nodigit is True,
       {"fabricated_999": gate_bad, "same_3": gate_ok_src, "no_digit": gate_ok_nodigit})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k635_audit_fixes", "passed": passed, "total": total,
           "all_ok": passed == total, "results": RESULTS}
    ev = ROOT / "eval" / "autonomy" / "k635_audit_fixes.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} PASS -> {ev}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())