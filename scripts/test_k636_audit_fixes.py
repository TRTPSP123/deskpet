# -*- coding: utf-8 -*-
"""K636 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k636_audit_fixes.py
输出：eval/autonomy/k636_audit_fixes.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k636-test-"))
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
    from fastapi import HTTPException
    from app import db, settings_store
    from app.api import chatlog as chatlog_api
    from app.api import memory as memory_api
    from app.api import session as session_api
    from app.core import main_session
    from app.core import slot as slot_mod
    from app.memory import activity as activity_mod
    from app.memory import anchor as anchor_mod
    from app.memory import chapters as chapters_mod
    from app.memory import diary as diary_mod
    from app.memory import policy as policy_mod
    from app.memory import profile_diff as diff_mod
    from app.memory import reindex as reindex_mod
    from app.memory import store as store_mod
    from app.memory import teaching as teaching_mod
    from app.memory import thoughts as thoughts_mod
    from app.memory import threads as threads_mod
    from app.memory import topics as topics_mod
    from app.memory import user_profile as profile_mod
    from app.tasks import decision_gate as gate_mod
    from app.tasks import proactive as proactive_mod
    from app.tasks import proactive_reason as reason_mod

    db.get_root_conn()
    conn = db.get_conn()
    now_ms = int(time.time() * 1000)

    def dmsg(sid: str, seq: int, role: str, content: str, ts_ms: int,
             status: str = "normal") -> str:
        mid = f"k636_{sid}_{seq}"
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time, status) "
            "VALUES(?,?,?,?,?,?,?)", (mid, sid, seq, role, content, ts_ms, status))
        return mid

    def safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return ("__ERR__", f"{type(exc).__name__}: {exc}")

    # ============================================================
    # R01 core.slot.observe：无标签闲聊被累加进同标签依据，1 条相关+1 条闲聊就成假设
    # ============================================================
    slot_mod.reset()
    r01a = safe(slot_mod.observe, "s_k636_r01", "嗯嗯", now=1_000)
    r01b = safe(slot_mod.observe, "s_k636_r01", "今天加班好累", now=2_000)
    r01c = safe(slot_mod.observe, "s_k636_r01", "领导又让加班", now=3_000)
    ck("R01_slot_untagged_message_not_evidence",
       r01a is None and r01b is None and isinstance(r01c, dict) and r01c.get("count") == 2
       and r01c.get("tag") == "工作",
       {"a": r01a, "b": r01b, "c": r01c})

    # ============================================================
    # R02 memory.topics：过期冷话题读取不失效 + 软删助手消息仍被当成上一条话题
    # ============================================================
    old_topics_raw = settings_store.get(topics_mod.KEY, "")
    try:
        settings_store.set(topics_mod.KEY, "")
        topics_mod.mark_cold("电影")
        stale_ts = int(time.time() * 1000) - 4 * 24 * 3600 * 1000
        settings_store.set(topics_mod.KEY, json.dumps({"电影": {"s": -1, "ts": stale_ts}}, ensure_ascii=False))
        r02_cold = topics_mod.is_cold("电影")
        r02_list = topics_mod.cold_topics()

        s02 = "s_k636_r02"
        store_mod.create_session(s02)
        dmsg(s02, 1, "assistant", "我们聊聊电影吧", 1_000, "normal")
        dmsg(s02, 2, "assistant", "我们聊聊游戏吧", 2_000, "deleted")
        conn.commit()
        r02_prev = topics_mod._last_assistant_text(s02)
        ck("R02_topics_ttl_read_and_deleted_assistant",
           r02_cold is False and r02_list == [] and r02_prev == "我们聊聊电影吧",
           {"is_cold": r02_cold, "cold_list": r02_list, "prev": r02_prev})
    finally:
        settings_store.set(topics_mod.KEY, old_topics_raw)

    # ============================================================
    # R03 memory.anchor：「走了八千步」被判成人生节点/强锚
    # ============================================================
    r03 = {
        "anchor_steps": anchor_mod.has_anchor("今天走了八千步"),
        "strong_steps": anchor_mod.has_strong_anchor("今天走了八千步"),
        "anchor_passed": anchor_mod.has_anchor("我爷爷上周走了"),
        "strong_passed": anchor_mod.has_strong_anchor("我爷爷上周走了"),
    }
    ck("R03_anchor_walk_steps_not_life_event",
       r03["anchor_steps"] is False and r03["strong_steps"] is False
       and r03["anchor_passed"] is True and r03["strong_passed"] is True,
       r03)

    # ============================================================
    # R04 memory.chapters.detect：短词「最近」压住「最近几天」，误判为问具体对象
    # ============================================================
    r04a = safe(chapters_mod.detect, "最近几天怎么样")
    r04b = safe(chapters_mod.detect, "最近几天都在忙什么")
    r04c = safe(chapters_mod.detect, "最近怎么样")
    ok04 = (
        isinstance(r04a, tuple) and r04a[0] == "最近几天" and abs((now_ms - r04a[1]) / 86400_000 - 7) < 0.1
        and isinstance(r04b, tuple) and r04b[0] == "最近几天"
        and isinstance(r04c, tuple) and r04c[0] == "最近"
    )
    ck("R04_chapters_longest_range_word", ok04, {"a": r04a, "b": r04b, "c": r04c})

    # ============================================================
    # R05 memory.diary._samples：忽略 session_id，把别的会话原话写进本篇日记素材
    # ============================================================
    s05a, s05b = "s_k636_r05a", "s_k636_r05b"
    store_mod.create_session(s05a)
    store_mod.create_session(s05b)
    day05 = "2026-12-20"
    _, st05, _ = diary_mod._day_bounds(day05)
    dmsg(s05a, 1, "user", "这是会话A自己的私密原话", st05 + 3600_000)
    dmsg(s05b, 2, "user", "这是会话B不该泄露的原话", st05 + 7200_000)
    conn.commit()
    smp_a = diary_mod._samples(s05a, st05, st05 + 86_400_000)
    smp_b = diary_mod._samples(s05b, st05, st05 + 86_400_000)
    ck("R05_diary_samples_filter_session",
       smp_a == ["这是会话A自己的私密原话"]
       and smp_b == ["这是会话B不该泄露的原话"],
       {"a": smp_a, "b": smp_b})

    # ============================================================
    # R06 memory.thoughts + diary：想法跨会话串读并互相阻塞（_has_deep/of_day/as_material）
    # ============================================================
    s06a, s06b = "s_k636_r06a", "s_k636_r06b"
    store_mod.create_session(s06a)
    store_mod.create_session(s06b)
    thoughts_mod.ensure()
    day06 = "2026-12-20"
    thoughts_mod._save({
        "id": "th_k636_r06a", "session_id": s06a, "day": day06, "tier": "deep",
        "subject_type": "event", "subject_ref": "ep6", "spine": {"起因": "A的起因", "过程": "A的过程", "落点": "A的落点"},
        "landing": "conclusion", "extras": [], "feeling": "", "conclusion": "A的结论",
        "basis": ["ep6"], "created_at": now_ms,
    })
    r06_of_b = safe(thoughts_mod.of_day, day06, session_id=s06b)
    r06_mat_b = safe(thoughts_mod.as_material, day06, session_id=s06b)
    r06_has_b = safe(thoughts_mod._has_deep, day06, s06b)
    r06_has_a = safe(thoughts_mod._has_deep, day06, s06a)
    # 给 s06b 冻结一篇已有日记，build 返回的 thoughts 不应带上 s06a 的想法
    dmsg(s06b, 1, "user", "会话B当天说了一句话记录", st05 + 3600_000)
    conn.execute(
        "INSERT INTO diaries(session_id, day, title, title_src, text, model, source_ids, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (s06b, day06, "一笔", "rule", "今天没什么特别的事，记一笔。", "rule", "[]", now_ms))
    conn.commit()
    r06_build_b = safe(diary_mod.build, s06b, day06)
    r06_thoughts_b = r06_build_b.get("thoughts") if isinstance(r06_build_b, dict) else r06_build_b
    ck("R06_thoughts_session_isolation",
       r06_of_b == [] and r06_mat_b == [] and r06_has_b is False and r06_has_a is True
       and r06_thoughts_b == [],
       {"of_b": r06_of_b, "mat_b": r06_mat_b, "has_b": r06_has_b, "has_a": r06_has_a,
        "build_thoughts_b": r06_thoughts_b})

    # ============================================================
    # R07 memory.policy.build_injection：边界/置顶记忆在查询非空且零词法命中时被过滤
    # ============================================================
    s07 = "s_k636_r07"
    store_mod.create_session(s07)
    t07 = now_ms
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, when_time, salience, confidence, status, state, "
        "source_kind, principal, pinned_by_user, tag, hits, created_at) "
        "VALUES('ep_k636_boundary', ?, '永远别提前任', ?, 1.0, 0.9, 'active', 'boundary', "
        "'user_stated', 'owner', 0, '边界', 0, ?)", (s07, t07, t07))
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, when_time, salience, confidence, status, state, "
        "source_kind, principal, pinned_by_user, tag, hits, created_at) "
        "VALUES('ep_k636_pinned', ?, '最喜欢的颜色是蓝色', ?, 0.9, 0.9, 'active', 'normal', "
        "'user_stated', 'owner', 1, '偏好', 0, ?)", (s07, t07, t07))
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, when_time, salience, confidence, status, state, "
        "source_kind, principal, pinned_by_user, tag, hits, created_at) "
        "VALUES('ep_k636_plain', ?, '昨天买了牛奶', ?, 0.5, 0.6, 'active', 'normal', "
        "'user_stated', 'owner', 0, '购物', 0, ?)", (s07, t07, t07))
    conn.commit()
    inj07 = safe(policy_mod.build_injection, conn, session_id=s07, query="周末想去哪里玩", max_chars=1200)
    ids07 = [x.get("id") for x in inj07.get("injected", [])] if isinstance(inj07, dict) else []
    ck("R07_policy_boundary_pinned_always_injected",
       isinstance(inj07, dict) and "ep_k636_boundary" in ids07 and "ep_k636_pinned" in ids07
       and "ep_k636_plain" not in ids07,
       {"ids": ids07, "err": inj07 if not isinstance(inj07, dict) else None})

    # ============================================================
    # R08 memory.profile_diff.detect：否定句/疑问句被记成慢变量变化
    # ============================================================
    negs08 = ["我还没辞职", "我没离婚", "我不想离婚", "我该不该辞职"]
    d08 = [safe(diff_mod.detect, x) for x in negs08]
    pos08 = safe(diff_mod.detect, "我辞职了")
    conn.execute("DELETE FROM profile_changes WHERE source_text LIKE '我还没辞职%' OR source_text LIKE '我没离婚%' "
                 "OR source_text LIKE '我不想离婚%' OR source_text LIKE '我该不该辞职%'")
    conn.commit()
    rec08 = [safe(diff_mod.record, x) for x in negs08]
    cnt08 = conn.execute(
        "SELECT COUNT(*) c FROM profile_changes WHERE source_text IN (?,?,?,?)", tuple(negs08)
    ).fetchone()["c"]
    ck("R08_profile_diff_ignores_negation_and_question",
       all(x is None for x in d08) and pos08 == ("工作", "我辞职了")
       and all(x is None for x in rec08) and cnt08 == 0,
       {"detect": d08, "pos": pos08, "record": rec08, "rows": cnt08})

    # ============================================================
    # R09 memory.user_profile._extract_by_rules：第三方年龄/常驻地误抽成用户画像
    # ============================================================
    def facets09(text: str):
        return [(c, f, v) for c, f, v, _ in profile_mod._extract_by_rules(text)]

    f09_friend = facets09("我朋友今年28岁")
    f09_he_age = facets09("他今年30岁")
    f09_he_city = facets09("他在杭州工作")
    f09_me_age = facets09("我今年28岁")
    f09_me_city = facets09("我在杭州工作")
    ck("R09_user_profile_third_party_not_extracted",
       not any(f == "年龄段" for _, f, _ in f09_friend)
       and not any(f == "年龄段" for _, f, _ in f09_he_age)
       and not any(f == "常驻地" for _, f, _ in f09_he_city)
       and ("A1", "年龄段", "28") in f09_me_age
       and ("A2", "常驻地", "杭州") in f09_me_city,
       {"friend": f09_friend, "he_age": f09_he_age, "he_city": f09_he_city,
        "me_age": f09_me_age, "me_city": f09_me_city})

    # ============================================================
    # R10 tasks.proactive：软删消息仍占全局日上限/小时上限/冷却/重复/未读串/情境
    # ============================================================
    base10 = proactive_mod._today_proactive_total()
    s10 = "s_k636_r10"
    store_mod.create_session(s10)
    t10_now = int(time.time() * 1000)
    t10_user_old = t10_now - 40 * 60 * 1000
    dmsg(s10, 1, "user", "正常用户旧消息", t10_user_old, "normal")
    dmsg(s10, 2, "user", "被删掉的用户最近消息", t10_now - 60 * 1000, "deleted")
    dmsg(s10, 3, "proactive", "被删掉的最近主动", t10_now - 10 * 1000, "deleted")
    for i in range(5):
        dmsg(s10, 10 + i, "proactive", f"今日被删主动{i}", t10_now - (20 + i) * 1000, "deleted")
    conn.commit()
    r10_total = proactive_mod._today_proactive_total()
    r10_last_user = proactive_mod._last_user_ms(s10)
    r10_hour = proactive_mod._hour_used(s10, t10_now)
    r10_streak = proactive_mod._ignored_streak(s10)
    r10_dup = proactive_mod._too_soon_or_repeat(s10, "早上好")
    # due_interval：3 条今日被删主动不应占满每日额度
    conn.execute(
        "INSERT OR REPLACE INTO feature_toggles(key,enabled,label,description_on,description_off,updated_at) "
        "VALUES('proactive_interval',1,'x','','',?)", (t10_now,))
    s10i = "s_k636_r10i"
    store_mod.create_session(s10i)
    for i in range(3):
        dmsg(s10i, 20 + i, "proactive", f"定时被删{i}", t10_now - (30 + i) * 1000, "deleted")
    conn.commit()
    r10_interval = safe(proactive_mod._due_interval, s10i, datetime.datetime.now())
    # due_contextual：被删主动消息不应压制未完成事件
    s10c = "s_k636_r10c"
    store_mod.create_session(s10c)
    what10 = "明天要去医院复查膝盖"
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, unfinished, when_time, salience, status, created_at) "
        "VALUES('ep_k636_r10c', ?, ?, 1, ?, 0.8, 'active', ?)",
        (s10c, what10, t10_now - 12 * 3600 * 1000, t10_now))
    dmsg(s10c, 30, "proactive", "提醒：" + what10, t10_now - 2 * 3600 * 1000, "deleted")
    conn.commit()
    r10_ctx = safe(proactive_mod._due_contextual, s10c, datetime.datetime.now(), True)
    ck("R10_proactive_deleted_messages_ignored",
       r10_total == base10 and r10_last_user == t10_user_old and r10_hour == 0
       and r10_streak == 0 and r10_dup == "" and r10_interval is True
       and isinstance(r10_ctx, dict) and r10_ctx.get("id") == "ep_k636_r10c",
       {"total": [base10, r10_total], "last_user": [t10_user_old, r10_last_user],
        "hour": r10_hour, "streak": r10_streak, "dup": r10_dup,
        "interval": r10_interval, "ctx": r10_ctx})

    # ============================================================
    # R11 tasks.decision_gate：特征读取漏 status='normal'，已删消息让 presence/预算/串失真
    # ============================================================
    s11 = "s_k636_r11"
    store_mod.create_session(s11)
    base_dt = datetime.datetime.combine(datetime.date.today(), datetime.time(10, 0))
    t11 = int(base_dt.timestamp() * 1000)
    dmsg(s11, 1, "user", "正常的旧用户消息", t11 - 180 * 60 * 1000, "normal")
    dmsg(s11, 2, "proactive", "正常的旧主动消息", t11 - 240 * 60 * 1000, "normal")
    dmsg(s11, 3, "proactive", "被删的主动消息", t11 - 2 * 60 * 1000, "deleted")
    dmsg(s11, 4, "user", "被删的用户消息", t11 - 5 * 60 * 1000, "deleted")
    conn.commit()
    f11 = safe(gate_mod.features_from_db, conn, s11, "thought", now_ms=t11)
    if isinstance(f11, dict):
        r11 = {
            "presence": gate_mod._presence_for(conn, s11, t11, 10),
            "streak": gate_mod._ignored_streak(conn, s11, t11),
            "today": gate_mod._today_count(conn, s11, t11),
            "f_presence": f11.get("presence"), "f_streak": f11.get("ignored_streak"),
            "f_today": f11.get("today_count"), "f_minutes": f11.get("minutes_since_last"),
            "f_receptive": f11.get("receptive"),
        }
    else:
        r11 = {"err": f11}
    ck("R11_decision_gate_deleted_messages_ignored",
       r11.get("presence") == "idle" and r11.get("streak") == 0 and r11.get("today") == 1
       and r11.get("f_presence") == "idle" and r11.get("f_streak") == 0
       and r11.get("f_today") == 1 and r11.get("f_minutes") == 240.0
       and r11.get("f_receptive") is False,
       r11)

    # ============================================================
    # R12 tasks.proactive_reason：LIKE 通配符误抑制 + contextual 漏 status='normal'
    # ============================================================
    s12a = "s_k636_r12a"
    store_mod.create_session(s12a)
    dmsg(s12a, 1, "proactive", "预算超100", t10_now - 3600 * 1000, "normal")
    conn.commit()
    r12_mention = safe(reason_mod._mentioned_recently, conn, s12a, "预算_100%", t10_now)
    # 软删的主动消息不应压制 contextual
    s12d = "s_k636_r12d"
    store_mod.create_session(s12d)
    what12 = "100%通过考核"
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, unfinished, when_time, salience, status, created_at) "
        "VALUES('ep_k636_r12d', ?, ?, 1, ?, 0.8, 'active', ?)",
        (s12d, what12, t10_now - 12 * 3600 * 1000, t10_now))
    dmsg(s12d, 1, "proactive", what12, t10_now - 2 * 3600 * 1000, "deleted")
    conn.commit()
    r12_ctx_del = safe(reason_mod.contextual_card, conn, s12d, t10_now)
    # 含 _ 和 % 的 key 不应因 LIKE 通配符命中无关正常主动
    s12w = "s_k636_r12w"
    store_mod.create_session(s12w)
    what12w = "预算_100%超支了"
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, unfinished, when_time, salience, status, created_at) "
        "VALUES('ep_k636_r12w', ?, ?, 1, ?, 0.8, 'active', ?)",
        (s12w, what12w, t10_now - 12 * 3600 * 1000, t10_now))
    dmsg(s12w, 1, "proactive", "预算超100超支了", t10_now - 2 * 3600 * 1000, "normal")
    conn.commit()
    r12_ctx_wild = safe(reason_mod.contextual_card, conn, s12w, t10_now)
    ck("R12_proactive_reason_like_escape_and_status",
       r12_mention is False
       and isinstance(r12_ctx_del, dict) and r12_ctx_del.get("kind") == "contextual_followup"
       and isinstance(r12_ctx_wild, dict) and r12_ctx_wild.get("kind") == "contextual_followup",
       {"mention": r12_mention, "del_ctx": r12_ctx_del, "wild_ctx": r12_ctx_wild})

    # ============================================================
    # R13 api.memory.stats_tags：三档冷区 frozen 被算进 hot
    # ============================================================
    s13 = "s_k636_r13"
    store_mod.create_session(s13)
    for i, z in enumerate(("hot", "cold", "frozen", "frozen")):
        conn.execute(
            "INSERT INTO episodes(id, session_id, what, tag, zone, status, created_at) "
            "VALUES(?,?,?,?,?,'active',?)",
            (f"ep_k636_r13_{i}", s13, f"冻结测试{i}", "K636冻结", z, now_ms))
    conn.commit()
    st13 = safe(memory_api.stats_tags)
    item13 = next((x for x in st13.get("items", []) if x.get("tag") == "K636冻结"), {}) if isinstance(st13, dict) else {}
    ck("R13_stats_tags_frozen_bucket",
       item13.get("count") == 4 and item13.get("hot") == 1 and item13.get("cold") == 1
       and item13.get("frozen") == 2,
       {"item": item13, "err": st13 if not isinstance(st13, dict) else None})

    # ============================================================
    # R14 api.memory.get_message：软删消息仍可按 id 读出原话
    # ============================================================
    s14 = "s_k636_r14"
    store_mod.create_session(s14)
    mid14_del = dmsg(s14, 1, "user", "这句已经删掉了", now_ms, "deleted")
    mid14_ok = dmsg(s14, 2, "user", "这句还留着", now_ms, "normal")
    conn.commit()
    try:
        r14_del = memory_api.get_message(mid14_del)
        code14 = 200
    except HTTPException as exc:
        r14_del, code14 = None, exc.status_code
    except Exception as exc:  # noqa: BLE001
        r14_del, code14 = None, f"ERR:{type(exc).__name__}"
    r14_ok = safe(memory_api.get_message, mid14_ok)
    ck("R14_get_message_hides_deleted",
       code14 == 404 and r14_del is None
       and isinstance(r14_ok, dict) and r14_ok.get("content") == "这句还留着",
       {"code": code14, "ok": r14_ok})

    # ============================================================
    # R15 memory.activity._commit_self_memory：标题 LIKE 未转义，含 %/_ 的片名误判重复
    # ============================================================
    s15 = "s_k636_r15"
    store_mod.create_session(s15)
    conn.execute(
        "INSERT INTO episodes(id, session_id, who, what, when_time, status, created_at) "
        "VALUES('ep_k636_r15_old', ?, 'self_activity', '我今天看了剧超100部', ?, 'active', ?)",
        (s15, now_ms, now_ms))
    conn.commit()
    activity_mod._commit_self_memory(s15, {
        "kind": "tv", "title": "剧_100%", "detail": "简介。正片", "time": now_ms, "feeling": "",
    })
    cnt15_1 = conn.execute(
        "SELECT COUNT(*) c FROM episodes WHERE session_id=? AND who='self_activity'", (s15,)
    ).fetchone()["c"]
    activity_mod._commit_self_memory(s15, {
        "kind": "tv", "title": "剧_100%", "detail": "简介。正片", "time": now_ms, "feeling": "",
    })
    cnt15_2 = conn.execute(
        "SELECT COUNT(*) c FROM episodes WHERE session_id=? AND who='self_activity'", (s15,)
    ).fetchone()["c"]
    ck("R15_activity_title_like_escaped",
       cnt15_1 == 2 and cnt15_2 == 2,
       {"after_first": cnt15_1, "after_second": cnt15_2})

    # ============================================================
    # R16 memory.reindex.run：中途异常不回滚，旧 active 情节全被置 superseded
    # ============================================================
    s16 = "s_k636_r16"
    store_mod.create_session(s16)
    dmsg(s16, 1, "user", "这是重建底本的一句话", now_ms)
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, when_time, salience, status, created_at) "
        "VALUES('ep_k636_r16_old', ?, '重建前旧情节', ?, 0.8, 'active', ?)",
        (s16, now_ms, now_ms))
    conn.commit()
    with mock.patch.object(reindex_mod, "_episode_candidates", side_effect=RuntimeError("boom")):
        try:
            res16 = reindex_mod.run(scopes=("episodes",))
        except Exception as exc:  # noqa: BLE001
            res16 = {"ok": False, "raised": f"{type(exc).__name__}: {exc}"}
    old16 = conn.execute("SELECT status FROM episodes WHERE id='ep_k636_r16_old'").fetchone()
    run16 = conn.execute(
        "SELECT status FROM reindex_runs WHERE scopes LIKE '%episodes%' ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    old16_status = old16["status"] if old16 else "MISSING"
    run16_status = run16["status"] if run16 else "MISSING"
    ck("R16_reindex_failure_rolls_back_atomically",
       isinstance(res16, dict) and res16.get("ok") is False and "boom" in str(res16.get("error"))
       and "raised" not in res16
       and old16_status == "active" and run16_status in ("rolled_back", "failed"),
       {"res": res16, "old_status": old16_status, "run_status": run16_status})

    # ============================================================
    # R17 memory.teaching._append_rule：本地闸门异常时 fail-open 仍写入规则
    # ============================================================
    old_rules17 = settings_store.get("persona.speaking_rules", "")
    settings_store.set("persona.speaking_rules", "")
    try:
        with mock.patch("app.core.gate.check", side_effect=RuntimeError("gate down")):
            r17_ok = teaching_mod._append_rule("以后说话简短一点")
        after17 = settings_store.get("persona.speaking_rules", "") or ""
        ck("R17_teaching_gate_failure_fail_closed",
           r17_ok is False and after17 == "",
           {"ok": r17_ok, "rules": after17})
    finally:
        settings_store.set("persona.speaking_rules", old_rules17)

    # ============================================================
    # R18 api.chatlog._sources：软删消息仍能让旧会话进入聊天记录来源
    # ============================================================
    s18main, s18other, s18good = "s_k636_r18main", "s_k636_r18other", "s_k636_r18good"
    for s in (s18main, s18other, s18good):
        store_mod.create_session(s)
    dmsg(s18other, 1, "user", "被删的用户消息", now_ms - 3600 * 1000, "deleted")
    dmsg(s18other, 2, "assistant", "被删的助手消息", now_ms - 1800 * 1000, "deleted")
    dmsg(s18good, 1, "user", "正常的其他会话消息", now_ms - 3600 * 1000, "normal")
    conn.commit()
    with mock.patch.object(main_session, "current", return_value=s18main), \
            mock.patch.object(main_session, "is_channel_session", return_value=False):
        src18 = safe(chatlog_api._sources)
    ids18 = [x.get("id") for x in src18] if isinstance(src18, list) else []
    ck("R18_chatlog_sources_ignore_deleted_messages",
       isinstance(src18, list) and s18good in ids18 and s18other not in ids18,
       {"ids": ids18, "err": src18 if not isinstance(src18, list) else None})

    # ============================================================
    # R19 api.session current/latest：MAX(time) 含软删消息，last_at 落在已删消息上
    # ============================================================
    s19 = "s_k636_r19"
    store_mod.create_session(s19)
    t19_old = now_ms - 10_000
    t19_del = now_ms - 1_000
    dmsg(s19, 1, "user", "正常旧消息", t19_old, "normal")
    dmsg(s19, 2, "user", "即将被删的新消息", t19_del, "deleted")
    conn.commit()
    with mock.patch.object(main_session, "current", return_value=s19), \
            mock.patch.object(main_session, "latest_owner_session", return_value=s19):
        cur19 = safe(session_api.current_session)
        lat19 = safe(session_api.latest_session)
    ck("R19_session_last_at_ignores_deleted",
       isinstance(cur19, dict) and cur19.get("last_at") == t19_old
       and isinstance(lat19, dict) and lat19.get("last_at") == t19_old,
       {"current": cur19, "latest": lat19})

    # ============================================================
    # R20 memory.threads.ensure_fresh：fingerprint 未使用，新增情节 24 小时内不进线
    # ============================================================
    threads_mod.ensure_table(conn)
    conn.execute("DELETE FROM episodes")
    conn.execute("DELETE FROM episode_threads")
    conn.execute("DELETE FROM memory_threads")
    conn.commit()
    settings_store.set("threads.fingerprint", "")
    s20 = "s_k636_r20"
    store_mod.create_session(s20)

    def add_ep20(eid: str, what: str, ts: int):
        conn.execute(
            "INSERT INTO episodes(id, session_id, what, when_time, salience, tag, status, created_at) "
            "VALUES(?,?,?,?,?,?, 'active', ?)", (eid, s20, what, ts, 0.8, "出行", ts))

    add_ep20("ep_k636_t1", "周六去爬了黄山看了日出", now_ms - 3 * 3600 * 1000)
    add_ep20("ep_k636_t2", "周日又去爬了黄山看了云海", now_ms - 2 * 3600 * 1000)
    conn.commit()
    threads_mod.rebuild()
    m20_before = threads_mod.lookup(["ep_k636_t1", "ep_k636_t2"])
    add_ep20("ep_k636_t3", "周一还是去爬了黄山看了晚霞", now_ms - 1 * 3600 * 1000)
    add_ep20("ep_k636_t4", "周二再去爬了黄山看了松树", now_ms - 30 * 60 * 1000)
    conn.commit()
    threads_mod._last_check = 0
    m20_after = safe(threads_mod.lookup, ["ep_k636_t3", "ep_k636_t4"])
    ck("R20_threads_refresh_on_fingerprint_change",
       len(m20_before) == 2 and isinstance(m20_after, dict)
       and "ep_k636_t3" in m20_after and "ep_k636_t4" in m20_after
       and "ep_k636_t3" in m20_after,
       {"before": list(m20_before.keys()), "after": list(m20_after.keys()) if isinstance(m20_after, dict) else m20_after})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k636_audit_fixes", "passed": passed, "total": total,
           "all_ok": passed == total, "results": RESULTS}
    ev = ROOT / "eval" / "autonomy" / "k636_audit_fixes.json"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} PASS -> {ev}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())