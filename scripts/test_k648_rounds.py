# -*- coding: utf-8 -*-
"""K648 连续 200 轮审计机器验收（记忆/情绪/状态/动作/隐私边界）。

200 条检查覆盖：
- S1 记忆压缩列表：未知/空/异常 status 计数不漏、other_count、分页与 API；
- S2 摘要来源回看：300 条上限的总数/截断元数据、缺失/软删占位与脱敏；
- S3 情绪经历：kind 空白归一化、超长 kind 稳定哈希防碰撞、幂等与隐私回归；
- S4 情绪反馈：重复反馈/历史接口的 effect 深度脱敏、坏 JSON 容错与副作用幂等；
- S5 情绪状态：get_state(now=0)/0.0/"0"/负值的衰减时间口径；
- S6 状态核：last_tick_at=0 补算、超限回基线、_num NaN/Inf、动作锁 0 时间戳；
- S7 临时表情：非字符串 name、秒数溢出/非法与 API 400/200；
- S8 隐私脱敏：GitHub fine-grained PAT 等平台密钥、误伤边界与占位符截断。

运行：python -X utf8 scripts/test_k648_rounds.py
输出：eval/autonomy/k648_rounds.json（可用 K648_ROUNDS_OUT 指定路径）
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k648-test-"))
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

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""), flush=True)


def run_group(label: str, expected: int, fn) -> None:
    start = len(RESULTS)
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        print(f"GROUP-ERROR {label}: {exc!r}", flush=True)
    emitted = len(RESULTS) - start
    if emitted > expected:
        print(f"GROUP-OVER {label}: emitted {emitted} > {expected}", flush=True)
    while len(RESULTS) - start < expected:
        idx = len(RESULTS) - start + 1
        ck(f"{label}_PAD_{idx}", False, "group aborted before completing checks")


def wipe(conn) -> None:
    for t in (
        "activity_log", "souvenirs", "messages", "summaries", "episodes",
        "emotion_feedback", "emotion_experiences", "affect_state", "affect_events",
        "emotion_transitions", "relationship_ledger", "world_ticks", "world_state",
        "sessions",
    ):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    conn.commit()


def add_session(conn, sid: str, now: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
        (sid, now, now, "active"),
    )
    conn.commit()


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db, settings_store
    from app.memory import summarize, privacy
    from app.persona import emotion_loop, affect
    from app.core import world_state as ws
    from app.tasks import action as action_mod
    import app.main as main_mod

    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45008))
    now = int(time.time() * 1000)
    settings_store.set("memory.redact_pii", "1")
    try:
        emotion_loop._conn()
    except Exception:
        pass

    # ============================================================
    # S1 记忆压缩列表：未知 status 计数不漏（25）
    # ============================================================
    def s1():
        wipe(conn)
        sid = "s-k648-list"
        add_session(conn, sid, now)
        rows = [
            ("a1", "active"), ("a2", "active"), ("r1", "reverted"),
            ("n1", "needs_rebuild"), ("d1", "deprecated"),
            ("w1", "weird"), ("w2", "archived"), ("u1", None), ("e1", ""),
        ]
        for i, (rid, st) in enumerate(rows, 1):
            conn.execute(
                "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (rid, sid, i, i, f"摘要{rid}", "", now + i, st),
            )
        conn.commit()
        lc = summarize.list_compressions(sid)
        ck("S1_01_ok", bool(lc.get("ok")))
        ck("S1_02_active_count", lc.get("active_count") == 3, lc.get("active_count"))
        ck("S1_03_reverted_count", lc.get("reverted_count") == 1, lc.get("reverted_count"))
        ck("S1_04_needs_rebuild_count", lc.get("needs_rebuild_count") == 1, lc.get("needs_rebuild_count"))
        ck("S1_05_deprecated_count", lc.get("deprecated_count") == 1, lc.get("deprecated_count"))
        ck("S1_06_other_count_present", "other_count" in lc, sorted(lc.keys()))
        ck("S1_07_other_count_value", lc.get("other_count") == 3, lc.get("other_count"))
        ck("S1_08_total_count_all", lc.get("total_count") == 9, lc.get("total_count"))
        known_plus_other = sum(int(lc.get(k) or 0) for k in (
            "active_count", "reverted_count", "needs_rebuild_count", "deprecated_count", "other_count"))
        ck("S1_09_total_equals_sum", lc.get("total_count") == known_plus_other,
           {"total": lc.get("total_count"), "sum": known_plus_other})
        ck("S1_10_count_items_limit50", lc.get("count") == 9 and len(lc.get("items") or []) == 9, lc.get("count"))
        l2 = summarize.list_compressions(sid, limit=2)
        ck("S1_11_limit2_count", l2.get("count") == 2, l2.get("count"))
        ck("S1_12_limit2_total_full", l2.get("total_count") == 9, l2.get("total_count"))
        ck("S1_13_limit2_other_full", l2.get("other_count") == 3, l2.get("other_count"))
        ck("S1_14_limit2_active_full", l2.get("active_count") == 3, l2.get("active_count"))
        l0 = summarize.list_compressions(sid, limit=0)
        ck("S1_15_limit0_one_item", l0.get("count") == 1 and len(l0.get("items") or []) == 1, l0.get("count"))
        ck("S1_16_limit0_total_full", l0.get("total_count") == 9, l0.get("total_count"))
        byid = {x["id"]: x for x in lc.get("items") or []}
        ck("S1_17_weird_label_fallback", byid.get("w1", {}).get("status_label") == "weird",
           byid.get("w1", {}).get("status_label"))
        ck("S1_18_archived_label_fallback", byid.get("w2", {}).get("status_label") == "archived",
           byid.get("w2", {}).get("status_label"))
        ck("S1_19_empty_status_norm_active",
           byid.get("e1", {}).get("status") == "active" and byid.get("e1", {}).get("status_label") == "生效中",
           byid.get("e1", {}).get("status"))
        ck("S1_20_weird_not_reverted", byid.get("w1", {}).get("reverted") is False)
        ck("S1_21_reverted_flag_true", byid.get("r1", {}).get("reverted") is True)
        ck("S1_22_null_status_norm_active", byid.get("u1", {}).get("status") == "active",
           byid.get("u1", {}).get("status"))
        empty = summarize.list_compressions("s-k648-no-such-session")
        ck("S1_23_empty_other_zero", empty.get("other_count") == 0 and empty.get("total_count") == 0,
           {"other": empty.get("other_count"), "total": empty.get("total_count")})
        ck("S1_24_empty_count_zero", empty.get("count") == 0 and len(empty.get("items") or []) == 0)
        api = client.get("/api/memory/compression/list", params={"session_id": sid, "limit": 2})
        aj = api.json() if api.status_code == 200 else {}
        ck("S1_25_api_counts",
           api.status_code == 200 and aj.get("other_count") == 3 and aj.get("total_count") == 9 and aj.get("count") == 2,
           {"status": api.status_code, "other": aj.get("other_count"), "total": aj.get("total_count")})

    run_group("S1", 25, s1)

    # ============================================================
    # S2 摘要来源回看：截断元数据（25）
    # ============================================================
    def s2():
        wipe(conn)
        sid = "s-k648-src"
        add_session(conn, sid, now)
        sm1_250 = [f"sm{i}" for i in range(1, 251)]
        misses = ["miss1", "miss2", "miss3", "miss4", "miss5"]
        sm251_305 = [f"sm{i}" for i in range(251, 306)]
        all_ids = sm1_250 + misses + sm251_305
        # 305 条真实消息，单次提交
        for i in range(1, 306):
            status = "deleted" if i == 7 else "normal"
            conn.execute(
                "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                (f"sm{i}", sid, i, "user" if i % 2 else "assistant",
                 f"第{i}句原话 电话13812345678", now + i, status),
            )
        summaries = [
            ("s-trunc", ",".join(all_ids)),
            ("s-exact300", ",".join(all_ids[:300])),
            ("s-299", ",".join(f"sm{i}" for i in range(1, 300))),
            ("s-301", ",".join(f"sm{i}" for i in range(1, 302))),
            ("s-empty", ""),
        ]
        for i, (sid2, ids_raw) in enumerate(summaries, 1):
            conn.execute(
                "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (sid2, sid, 1, 310, f"摘要{sid2}", ids_raw, now + i, "active"),
            )
        conn.commit()
        src = summarize.sources("s-trunc")
        items = src.get("items") or []
        ck("S2_01_count_capped_300", src.get("count") == 300, src.get("count"))
        ck("S2_02_total_count_310", src.get("total_count") == 310, src.get("total_count"))
        ck("S2_03_truncated_true", src.get("truncated") is True, src.get("truncated"))
        ck("S2_04_returned_count_300", src.get("returned_count") == 300, src.get("returned_count"))
        ck("S2_05_len_items_300", len(items) == 300, len(items))
        ck("S2_06_first_id_sm1", items and items[0].get("id") == "sm1")
        ck("S2_07_last_id_sm295", len(items) == 300 and items[299].get("id") == "sm295",
           items[299].get("id") if len(items) == 300 else "")
        miss_item = items[250] if len(items) > 250 else {}
        ck("S2_08_missing_index_250", miss_item.get("id") == "miss1", miss_item.get("id"))
        ck("S2_09_missing_status", miss_item.get("status") == "missing", miss_item.get("status"))
        ck("S2_10_missing_placeholder", "已删除" in str(miss_item.get("content") or ""))
        del_item = items[6] if len(items) > 6 else {}
        ck("S2_11_deleted_status", del_item.get("status") == "deleted", del_item.get("status"))
        ck("S2_12_deleted_placeholder", "已删除" in str(del_item.get("content") or ""))
        blob = json.dumps(items, ensure_ascii=False)
        ck("S2_13_no_raw_phone_in_page", "13812345678" not in blob)
        ck("S2_14_normal_redacted_placeholder", "[REDACTED:phone]" in str((items[0] if items else {}).get("content")))
        ex = summarize.sources("s-exact300")
        ck("S2_15_exact300_not_truncated", ex.get("truncated") is False, ex.get("truncated"))
        ck("S2_16_exact300_total_300", ex.get("total_count") == 300, ex.get("total_count"))
        ck("S2_17_exact300_count_300", ex.get("count") == 300, ex.get("count"))
        ck("S2_18_exact300_returned_300", ex.get("returned_count") == 300, ex.get("returned_count"))
        s299 = summarize.sources("s-299")
        ck("S2_19_299_total", s299.get("total_count") == 299, s299.get("total_count"))
        ck("S2_20_299_not_truncated", s299.get("truncated") is False, s299.get("truncated"))
        s301 = summarize.sources("s-301")
        ck("S2_21_301_truncated", s301.get("truncated") is True, s301.get("truncated"))
        ck("S2_22_301_total", s301.get("total_count") == 301, s301.get("total_count"))
        ck("S2_23_301_count_300", s301.get("count") == 300, s301.get("count"))
        empty = summarize.sources("s-empty")
        ck("S2_24_empty_meta",
           empty.get("count") == 0 and empty.get("total_count") == 0
           and empty.get("returned_count") == 0 and empty.get("truncated") is False,
           empty)
        api = client.get("/api/memory/compression/s-trunc/sources")
        aj = api.json() if api.status_code == 200 else {}
        ck("S2_25_api_trunc_meta",
           api.status_code == 200 and aj.get("total_count") == 310 and aj.get("truncated") is True
           and aj.get("count") == 300,
           {"status": api.status_code, "total": aj.get("total_count"), "truncated": aj.get("truncated")})

    run_group("S2", 25, s2)

    # ============================================================
    # S3 经历 kind 归一化与超长哈希防碰撞（30）
    # ============================================================
    def s3():
        wipe(conn)
        long33 = "a" * 33
        long32b = "a" * 32 + "b"
        long64 = "z" * 64
        r1 = emotion_loop.record_experience("   ", "r1", "电话13812345678 很开心", now=now + 1)
        ck("S3_01_blank_kind_accepted", r1.get("ok") and r1.get("duplicate") is False, r1.get("duplicate"))
        row_r1 = conn.execute("SELECT kind, summary FROM emotion_experiences WHERE ref_id='r1'").fetchone()
        ck("S3_02_blank_kind_stored_event", row_r1 and row_r1["kind"] == "event",
           row_r1["kind"] if row_r1 else None)
        r_empty = emotion_loop.record_experience("", "r1", "重复", now=now + 2)
        ck("S3_03_empty_kind_dup_same_id", r_empty.get("duplicate") is True and r_empty.get("id") == r1.get("id"),
           r_empty.get("id"))
        r_none = emotion_loop.record_experience(None, "r1", "重复", now=now + 3)
        ck("S3_04_none_kind_dup_same_id", r_none.get("duplicate") is True and r_none.get("id") == r1.get("id"),
           r_none.get("id"))
        r_tabs = emotion_loop.record_experience("\t\n ", "r1", "重复", now=now + 4)
        ck("S3_05_tabs_kind_dup_same_id", r_tabs.get("duplicate") is True and r_tabs.get("id") == r1.get("id"),
           r_tabs.get("id"))
        cnt_r1 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE ref_id='r1'").fetchone()["c"]
        ck("S3_06_r1_single_row", cnt_r1 == 1, cnt_r1)
        rd = emotion_loop.record_experience("  diary  ", "d1", "写日记", now=now + 5)
        k_d = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='d1'").fetchone()["kind"]
        ck("S3_07_trimmed_kind_stored", rd.get("ok") and k_d == "diary", k_d)
        rd2 = emotion_loop.record_experience("diary", "d1", "重复", now=now + 6)
        ck("S3_08_trimmed_dup", rd2.get("duplicate") is True and rd2.get("id") == rd.get("id"))
        k32 = "k" * 32
        r32a = emotion_loop.record_experience(k32, "s32a", "32位", now=now + 7)
        k32_stored = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='s32a'").fetchone()["kind"]
        ck("S3_09_exact32_preserved", r32a.get("ok") and k32_stored == k32, k32_stored)
        r32b = emotion_loop.record_experience(k32, "s32b", "32位另一条", now=now + 8)
        ck("S3_10_exact32_second_ref_new",
           r32b.get("ok") and r32b.get("duplicate") is False and r32b.get("id") != r32a.get("id"),
           r32b.get("duplicate"))
        cnt32 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind=?", (k32,)).fetchone()["c"]
        ck("S3_11_exact32_two_rows", cnt32 == 2, cnt32)
        rl1 = emotion_loop.record_experience(long33, "l1", "长 kind 1", now=now + 9)
        ck("S3_12_long33_new", rl1.get("ok") and rl1.get("duplicate") is False, rl1.get("duplicate"))
        kl1 = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='l1'").fetchone()["kind"]
        ck("S3_13_long33_len_le32", len(kl1) <= 32, len(kl1))
        ck("S3_14_long33_not_old_trunc", kl1 != "a" * 32, kl1)
        ck("S3_15_long33_has_hash_sep", "#" in kl1, kl1)
        ck("S3_16_long33_prefix_kept", kl1.startswith("a" * 10), kl1)
        rl2 = emotion_loop.record_experience(long32b, "l2", "长 kind 2", now=now + 10)
        ck("S3_17_long32b_new", rl2.get("ok") and rl2.get("duplicate") is False, rl2.get("duplicate"))
        kl2 = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='l2'").fetchone()["kind"]
        ck("S3_18_long_kinds_distinct", kl1 != kl2, {"k1": kl1, "k2": kl2})
        ck("S3_19_long32b_len_le32", len(kl2) <= 32, len(kl2))
        rl2dup = emotion_loop.record_experience(long32b, "l2", "重复", now=now + 11)
        ck("S3_20_long32b_dup", rl2dup.get("duplicate") is True and rl2dup.get("id") == rl2.get("id"))
        rl2new = emotion_loop.record_experience(long32b, "l3", "另一条", now=now + 12)
        ck("S3_21_long32b_other_ref_new",
           rl2new.get("ok") and rl2new.get("duplicate") is False and rl2new.get("id") != rl2.get("id"))
        r64a = emotion_loop.record_experience(long64, "l64a", "长64", now=now + 13)
        kl64 = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='l64a'").fetchone()["kind"]
        ck("S3_22_long64_len_le32", r64a.get("ok") and len(kl64) <= 32, len(kl64))
        r64b = emotion_loop.record_experience(long64, "l64a", "重复", now=now + 14)
        ck("S3_23_long64_dup", r64b.get("duplicate") is True and r64b.get("id") == r64a.get("id"))
        ck("S3_24_long64_has_hash_sep", "#" in kl64, kl64)
        rl3 = emotion_loop.record_experience("  " + long33 + "  ", "l1", "带空格重复", now=now + 15)
        ck("S3_25_long33_padded_dup", rl3.get("duplicate") is True and rl3.get("id") == rl1.get("id"),
           rl3.get("id"))
        kl3 = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='l1'").fetchone()["kind"]
        ck("S3_26_long33_padded_same_kind", kl3 == kl1, {"k3": kl3, "k1": kl1})
        rb30 = emotion_loop.record_experience("  " + "b" * 30 + "  ", "b30", "短 kind", now=now + 16)
        kb30 = conn.execute("SELECT kind FROM emotion_experiences WHERE ref_id='b30'").fetchone()["kind"]
        ck("S3_27_trimmed_b30", rb30.get("ok") and kb30 == "b" * 30, len(kb30))
        ck("S3_28_summary_phone_redacted",
           row_r1 is not None and "13812345678" not in str(row_r1["summary"])
           and "[REDACTED:phone]" in str(row_r1["summary"]),
           row_r1["summary"] if row_r1 else None)
        ref_long = "ref-" + "x" * 120
        ra = emotion_loop.record_experience("diary", ref_long, "长 ref A", now=now + 17)
        ref_stored = conn.execute("SELECT ref_id FROM emotion_experiences WHERE id=?", (ra.get("id"),)).fetchone()
        ck("S3_29_long_ref_hashed_64",
           ra.get("ok") and ref_stored is not None and len(ref_stored["ref_id"]) == 64,
           len(ref_stored["ref_id"]) if ref_stored else 0)
        hist = emotion_loop.history(limit=100)
        ck("S3_30_history_event_kind",
           any(x.get("type") == "experience" and x.get("kind") == "event"
               and "13812345678" not in str(x.get("summary") or "")
               for x in hist.get("items") or []),
           [x.get("kind") for x in hist.get("items") or [] if x.get("type") == "experience"][:10])

    run_group("S3", 30, s3)

    # ============================================================
    # S4 反馈重复/历史 effect 深度脱敏（25）
    # ============================================================
    def s4():
        wipe(conn)
        raw_eff = {
            "note": "旧反馈电话13812345678",
            "affect": {
                "cause_span": "用户说电话13812345678",
                "nested": {"list": ["邮件old@example.com", {"api": "token=abcdefgh12345678"}]},
            },
            "misc": 123,
        }
        conn.execute(
            "INSERT INTO emotion_feedback(id, session_id, message_id, kind, note, effect_json, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("old-fb", "s-k648-fb", "old1", "up", "电话13812345678",
             json.dumps(raw_eff, ensure_ascii=False), now),
        )
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-k648-old", "s-k648-fb", "小桌", now, "旧情节", json.dumps(["old1"]), 0.5, 0.6, "active", now),
        )
        conn.execute(
            "INSERT INTO emotion_feedback(id, session_id, message_id, kind, note, effect_json, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("bad-fb", "s-k648-fb", "bad1", "down", "", "{bad", now + 1),
        )
        conn.commit()
        dup = emotion_loop.submit_feedback("up", session_id="s-k648-fb", message_id="old1",
                                           note="重复反馈带电话13900001111", now=now + 2)
        eff = dup.get("effect") if isinstance(dup.get("effect"), dict) else {}
        ck("S4_01_dup_ok", dup.get("ok") is True)
        ck("S4_02_dup_flag", dup.get("duplicate") is True, dup.get("duplicate"))
        ep = conn.execute("SELECT salience FROM episodes WHERE id='ep-k648-old'").fetchone()
        ck("S4_03_dup_no_episode_side_effect", ep and abs(float(ep["salience"]) - 0.5) < 1e-9,
           ep["salience"] if ep else None)
        note = str(eff.get("note") or "")
        ck("S4_04_dup_note_no_raw_phone", "13812345678" not in note, note)
        ck("S4_05_dup_note_redacted", "[REDACTED:phone]" in note, note)
        aff = eff.get("affect") if isinstance(eff.get("affect"), dict) else {}
        cause = str(aff.get("cause_span") or "")
        ck("S4_06_dup_cause_no_raw_phone", "13812345678" not in cause, cause)
        ck("S4_07_dup_cause_redacted", "[REDACTED:phone]" in cause, cause)
        nested = aff.get("nested") if isinstance(aff.get("nested"), dict) else {}
        lst = nested.get("list") if isinstance(nested.get("list"), list) else []
        email_val = str(lst[0]) if lst else ""
        ck("S4_08_dup_nested_email_no_raw", "old@example.com" not in email_val, email_val)
        ck("S4_09_dup_nested_email_redacted", "[REDACTED:email]" in email_val, email_val)
        api_val = str((lst[1] or {}).get("api") or "") if len(lst) > 1 and isinstance(lst[1], dict) else ""
        ck("S4_10_dup_nested_secret_no_raw", "abcdefgh12345678" not in api_val, api_val)
        blob = json.dumps(eff, ensure_ascii=False)
        ck("S4_11_dup_effect_no_pii_blob",
           all(x not in blob for x in ("13812345678", "old@example.com", "abcdefgh12345678")), blob[:300])
        ck("S4_12_dup_misc_int_preserved", eff.get("misc") == 123, eff.get("misc"))
        ck("S4_13_dup_emotion_present", isinstance(dup.get("emotion"), dict))
        cnt = conn.execute(
            "SELECT COUNT(*) c FROM emotion_feedback WHERE message_id='old1' AND kind='up'").fetchone()["c"]
        ck("S4_14_dup_single_row", cnt == 1, cnt)
        bad = emotion_loop.submit_feedback("down", message_id="bad1", now=now + 3)
        ck("S4_15_badjson_dup_ok", bad.get("ok") is True and bad.get("duplicate") is True)
        ck("S4_16_badjson_effect_empty_dict", bad.get("effect") == {}, bad.get("effect"))
        new1 = emotion_loop.submit_feedback("up", message_id="new1", note="电话13812345678 很棒", now=now + 4)
        neff = new1.get("effect") if isinstance(new1.get("effect"), dict) else {}
        ck("S4_17_new_feedback_ok", new1.get("ok") is True and new1.get("duplicate") is False)
        nn = str(neff.get("note") or "")
        ck("S4_18_new_note_no_raw_phone", "13812345678" not in nn and "[REDACTED:phone]" in nn, nn)
        ck("S4_19_new_returned_note_redacted", nn == "电话[REDACTED:phone] 很棒", nn)
        new2 = emotion_loop.submit_feedback("up", message_id="new1", note="再点", now=now + 5)
        n2eff = new2.get("effect") if isinstance(new2.get("effect"), dict) else {}
        ck("S4_20_new_dup_flag", new2.get("ok") is True and new2.get("duplicate") is True)
        ck("S4_21_new_dup_note_matches", n2eff.get("note") == neff.get("note"),
           {"first": neff.get("note"), "dup": n2eff.get("note")})
        hist = emotion_loop.history(limit=50)
        old_item = next((x for x in hist.get("items") or [] if x.get("id") == "old-fb"), {})
        hnote = str(old_item.get("note") or "")
        ck("S4_22_history_old_note_redacted",
           "13812345678" not in hnote and "[REDACTED:phone]" in hnote, hnote)
        h_eff = old_item.get("effect") if isinstance(old_item.get("effect"), dict) else {}
        ck("S4_23_history_old_effect_note_redacted",
           "13812345678" not in str(h_eff.get("note") or "")
           and "[REDACTED:phone]" in str(h_eff.get("note") or ""),
           h_eff.get("note"))
        h_blob = json.dumps(old_item, ensure_ascii=False)
        ck("S4_24_history_old_item_no_pii",
           all(x not in h_blob for x in ("13812345678", "old@example.com", "abcdefgh12345678")),
           h_blob[:300])
        api = client.get("/api/pet/emotion/loop", params={"limit": 50})
        ck("S4_25_api_loop_no_pii",
           api.status_code == 200
           and all(x not in api.text for x in ("13812345678", "old@example.com", "abcdefgh12345678"))
           and "[REDACTED:phone]" in api.text,
           {"status": api.status_code, "has_phone": "13812345678" in api.text})

    run_group("S4", 25, s4)

    # ============================================================
    # S5 get_state(now=0) 衰减时间口径（20）
    # ============================================================
    def s5():
        wipe(conn)
        conn.execute(
            "INSERT OR REPLACE INTO affect_state(id, valence, arousal, dominance, emotions_json, "
            "emotion_guide, baseline_valence, baseline_arousal, baseline_dominance, confidence, source, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("default", 0.9, 0.9, 0.9, '{"joy": 0.8}', "测试引导", 0.1, 0.35, 0.5, 0.8, "llm", 0),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM affect_state WHERE id='default'").fetchone()
        st0 = affect.get_state("default", now=0, temperament="balanced")
        ck("S5_01_state_returned", bool(st0) and st0.get("id") == "default")
        ck("S5_02_now0_valence_no_decay", st0.get("valence") == 0.9, st0.get("valence"))
        ck("S5_03_now0_arousal_no_decay", st0.get("arousal") == 0.9, st0.get("arousal"))
        ck("S5_04_now0_dominance_no_decay", st0.get("dominance") == 0.9, st0.get("dominance"))
        ck("S5_05_now0_guide_preserved", st0.get("emotion_guide") == "测试引导", st0.get("emotion_guide"))
        ck("S5_06_now0_updated_at_preserved", st0.get("updated_at") == 0, st0.get("updated_at"))
        st1 = affect.get_state("default", now=1, temperament="balanced")
        ck("S5_07_now1_valence_near_full", abs(float(st1.get("valence") or 0) - 0.9) < 0.001,
           st1.get("valence"))
        st_neg = affect.get_state("default", now=-5, temperament="balanced")
        ck("S5_08_now_neg_clamped_no_decay", st_neg.get("valence") == 0.9, st_neg.get("valence"))
        stf = affect.get_state("default", now=0.0, temperament="balanced")
        ck("S5_09_now_float0_no_decay", stf.get("valence") == 0.9, stf.get("valence"))
        try:
            sts = affect.get_state("default", now="0", temperament="balanced")
            serr = ""
        except Exception as exc:  # noqa: BLE001
            sts = {}
            serr = type(exc).__name__
        ck("S5_10_now_str0_no_decay",
           serr == "" and sts.get("valence") == 0.9, {"err": serr, "valence": sts.get("valence")})
        st_none = affect.get_state("default", now=None, temperament="balanced")
        ck("S5_11_now_none_decays_to_baseline", float(st_none.get("valence") or 1) < 0.5,
           st_none.get("valence"))
        manual = round(affect._decayed_values(dict(row), 0)["valence"], 4)
        ck("S5_12_now0_matches_manual_decay", abs(float(st0.get("valence") or 0) - manual) < 1e-9,
           {"state": st0.get("valence"), "manual": manual})
        ck("S5_13_now0_fsm_dict", isinstance(st0.get("fsm"), dict) and bool(st0.get("fsm")))
        ck("S5_14_now0_fsm_intensity_finite",
           isinstance(st0.get("fsm_intensity"), (int, float)) and math.isfinite(float(st0["fsm_intensity"])),
           st0.get("fsm_intensity"))
        temp = st0.get("temperament")
        ck("S5_15_now0_temperament", isinstance(temp, dict) and temp.get("key") == "balanced", temp)
        frag0 = affect.prompt_fragment("default", now=0, temperament="balanced")
        ck("S5_16_prompt_fragment_guide", "测试引导" in frag0, frag0[:80])
        ck("S5_17_prompt_fragment_header", "本轮情绪提示" in frag0, frag0[:80])
        cur = emotion_loop._current_emotion(now=0)
        raw = cur.get("raw") if isinstance(cur.get("raw"), dict) else {}
        ck("S5_18_current_emotion_raw_valence", raw.get("valence") == 0.9, raw.get("valence"))
        ck("S5_19_current_emotion_raw_arousal", raw.get("arousal") == 0.9, raw.get("arousal"))
        ck("S5_20_now0_fsm_state_nonempty", isinstance(st0.get("fsm_state"), str) and bool(st0.get("fsm_state")),
           st0.get("fsm_state"))

    run_group("S5", 20, s5)

    # ============================================================
    # S6 状态核：last_tick_at=0 / catch-up / NaN / action lock（30）
    # ============================================================
    def s6():
        wipe(conn)
        ck("S6_01_num_none_default", ws._num(None, 0.5) == 0.5)
        ck("S6_02_num_empty_default", ws._num("", 0.5) == 0.5)
        ck("S6_03_num_zero_preserved", ws._num(0, 0.5) == 0.0, ws._num(0, 0.5))
        ck("S6_04_num_float_str", abs(ws._num("0.25", 0.5) - 0.25) < 1e-12)
        ck("S6_05_num_nan_object_default", ws._num(float("nan"), 0.5) == 0.5, ws._num(float("nan"), 0.5))
        ck("S6_06_num_inf_default", ws._num(float("inf"), 0.5) == 0.5, ws._num(float("inf"), 0.5))
        ck("S6_07_num_neginf_default", ws._num(float("-inf"), 0.5) == 0.5, ws._num(float("-inf"), 0.5))
        ck("S6_08_num_nan_str_default", ws._num("NaN", 0.5) == 0.5, ws._num("NaN", 0.5))
        ck("S6_09_num_inf_str_default", ws._num("inf", 0.5) == 0.5, ws._num("inf", 0.5))
        ck("S6_10_num_infinity_str_default", ws._num("Infinity", 0.5) == 0.5, ws._num("Infinity", 0.5))
        ck("S6_11_num_bad_str_default", ws._num("abc", 0.5) == 0.5)
        ck("S6_12_num_blank_str_default", ws._num("   ", 0.5) == 0.5)

        def put_row(last_tick, energy=0.9, tick_count=0):
            conn.execute(
                "INSERT OR REPLACE INTO world_state(id, energy, valence, arousal, social, rest, curiosity, "
                "competence, autonomy, mood_label, mood_intensity, baseline_json, tick_count, last_tick_at, "
                "cause_event_id, cause_type, version, mode, updated_at) "
                "VALUES('default',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (energy, 0.2, 0.35, 0.45, 0.35, 0.55, 0.5, 0.5, "calm", 0.3, "{}",
                 tick_count, last_tick, "", "init", "world-v0.2", "shadow", last_tick),
            )
            conn.commit()

        # 预置当天小目标，避免首次 tick 的“新建小目标 autonomy delta”额外写一条 world_ticks，
        # 影响对本次 tick 的 tick_count / 日志条数断言（该联动由旧回归覆盖）。
        from app.core import micro_goals as mg
        mg._ensure_table(conn)
        mg.ensure_day(conn, 3_600_000)
        conn.execute("DELETE FROM world_ticks")
        conn.commit()
        put_row(0)
        t = ws.tick(conn, at_ms=3_600_000)
        ck("S6_13_tick_zero_last_catches_up", t.get("stepped") == 20, t.get("stepped"))
        st = t.get("state") or {}
        ck("S6_14_tick_last_tick_at_updated", st.get("last_tick_at") == 3_600_000, st.get("last_tick_at"))
        ck("S6_15_tick_count_incremented", st.get("tick_count") == 1, st.get("tick_count"))
        ck("S6_16_tick_energy_changed", abs(float(st.get("energy") or 0) - 0.9) > 1e-6, st.get("energy"))
        ck("S6_17_tick_not_reset", t.get("reset_to_baseline") is False)
        tick_rows = conn.execute("SELECT COUNT(*) c FROM world_ticks").fetchone()["c"]
        ck("S6_18_tick_logged", tick_rows == 1, tick_rows)
        put_row(0, energy=0.77, tick_count=0)
        t0 = ws.tick(conn, at_ms=0)
        ck("S6_19_tick_at_zero_no_step", t0.get("stepped") == 0 and (t0.get("state") or {}).get("last_tick_at") == 0,
           {"stepped": t0.get("stepped"), "last": (t0.get("state") or {}).get("last_tick_at")})
        put_row(0, energy=0.2, tick_count=0)
        tr = ws.tick(conn, at_ms=ws.MAX_CATCHUP_SECONDS * 1000 + 1)
        ck("S6_20_tick_reset_true", tr.get("reset_to_baseline") is True, tr.get("reset_to_baseline"))
        ck("S6_21_tick_reset_steps_zero", tr.get("stepped") == 0, tr.get("stepped"))
        rst = tr.get("state") or {}
        ck("S6_22_tick_reset_energy_baseline", abs(float(rst.get("energy") or 0) - 0.78) < 1e-6,
           rst.get("energy"))
        ck("S6_23_action_lock_none_true", ws.action_lock_ok(None, now=0) is True)
        ck("S6_24_action_lock_zero_locked_at0", ws.action_lock_ok(0, now=0) is False,
           ws.action_lock_ok(0, now=0))
        ck("S6_25_action_lock_zero_locked_1", ws.action_lock_ok(0, now=1) is False)
        ck("S6_26_action_lock_zero_locked_2999", ws.action_lock_ok(0, now=2999) is False)
        ck("S6_27_action_lock_zero_unlocked_3000", ws.action_lock_ok(0, now=3000) is True)
        from app.memory import activity as _activity_mod
        from app.core import rituals as _rituals_mod
        fake_travel = {"kind": "travel", "label": "出门走走", "title": "测试目的地",
                       "detail": "出门在外。", "feeling": "", "away_minutes": 0, "duration_min": 90}
        fake_ritual = {"id": "ritual_morning_peek", "ritual_id": "ritual_morning_peek",
                       "action_id": "peek", "name": "早晨探头", "label": "早晨探头",
                       "why": "测试仪式", "state": "peek", "anim": "peek"}
        with mock.patch.object(_activity_mod, "current", return_value=fake_travel), \
                mock.patch.object(_rituals_mod, "current", return_value=fake_ritual):
            ra = client.get("/api/pet/action")
        rj = ra.json() if ra.status_code == 200 else {}
        ck("S6_28_travel_beats_daily_ritual",
           ra.status_code == 200 and rj.get("id") == "travel" and rj.get("state") == "travel"
           and not rj.get("ritual"),
           {"status": ra.status_code, "id": rj.get("id"), "state": rj.get("state"),
            "ritual": rj.get("ritual")})
        ck("S6_29_action_lock_small_ts_locked", ws.action_lock_ok(1000, now=3500) is False)
        ck("S6_30_action_lock_small_ts_unlocked", ws.action_lock_ok(1000, now=4000) is True)

    run_group("S6", 30, s6)

    # ============================================================
    # S7 临时表情：非字符串 name / 秒数溢出 / API（20）
    # ============================================================
    def s7():
        def exc_of(fn):
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                return type(exc).__name__
            return ""

        r0 = action_mod.set_temp_emotion(None)
        ck("S7_01_none_clears", r0.get("name") == "", r0)
        r00 = action_mod.set_temp_emotion("")
        ck("S7_02_empty_clears", r00.get("name") == "")
        ck("S7_03_int_raises_valueerror", exc_of(lambda: action_mod.set_temp_emotion(123)) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion(123)))
        ck("S7_04_list_raises_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion(["happy"])) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion(["happy"])))
        ck("S7_05_dict_raises_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion({"name": "happy"})) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion({"name": "happy"})))
        ck("S7_06_object_raises_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion(object())) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion(object())))
        ck("S7_07_bool_raises_valueerror", exc_of(lambda: action_mod.set_temp_emotion(True)) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion(True)))
        ru = action_mod.set_temp_emotion("HAPPY", 60)
        ck("S7_08_uppercase_accepted", ru.get("name") == "happy", ru)
        rp = action_mod.set_temp_emotion("  calm  ", 60)
        ck("S7_09_padded_accepted", rp.get("name") == "calm", rp)
        ck("S7_10_invalid_str_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("sad")) == "ValueError")
        ck("S7_11_seconds_bool_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("happy", True)) == "ValueError")
        ck("S7_12_seconds_list_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("happy", [1])) == "ValueError")
        ck("S7_13_seconds_str_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("happy", "abc")) == "ValueError")
        ck("S7_14_seconds_nan_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("happy", float("nan"))) == "ValueError")
        ck("S7_15_seconds_inf_valueerror",
           exc_of(lambda: action_mod.set_temp_emotion("happy", float("inf"))) == "ValueError",
           exc_of(lambda: action_mod.set_temp_emotion("happy", float("inf"))))
        rlo = action_mod.set_temp_emotion("happy", -100)
        ck("S7_16_seconds_negative_clamp_30", 28 <= int(rlo.get("seconds_left") or 0) <= 31, rlo)
        rhi = action_mod.set_temp_emotion("calm", 99999)
        ck("S7_17_seconds_high_clamp_3600", 3598 <= int(rhi.get("seconds_left") or 0) <= 3601, rhi)
        rbad = client.post("/api/pet/emotion", json={"name": "sad"})
        ck("S7_18_api_bad_name_400", rbad.status_code == 400, rbad.status_code)
        rok = client.post("/api/pet/emotion", json={"name": "happy", "seconds": 60})
        ck("S7_19_api_valid_200", rok.status_code == 200 and rok.json().get("name") == "happy",
           {"status": rok.status_code, "body": rok.json() if rok.status_code == 200 else None})
        rclr = client.post("/api/pet/emotion", json={"name": ""})
        ck("S7_20_api_clear_200", rclr.status_code == 200 and rclr.json().get("name") == "",
           rclr.json() if rclr.status_code == 200 else rclr.status_code)

    run_group("S7", 20, s7)

    # ============================================================
    # S8 隐私脱敏：平台密钥模式与误伤边界（25）
    # ============================================================
    def s8():
        def red(token: str) -> str:
            return privacy.redact("前缀 " + token + " 后缀")

        def hid(token: str) -> bool:
            out = red(token)
            return token not in out and "[REDACTED" in out

        def kept(token: str) -> bool:
            out = red(token)
            return token in out and "[REDACTED" not in out

        t_pat = "github_pat_11AA22bb33CC44dd55EE66ff"
        t_pat_us = "github_pat_11AB_CDEF_ghij_klmnop_QRSTUV"
        ck("S8_01_github_pat_redacted", hid(t_pat), red(t_pat))
        ck("S8_02_github_pat_underscore_redacted", hid(t_pat_us), red(t_pat_us))
        ck("S8_03_github_pat_short_kept", kept("github_pat_abc"), red("github_pat_abc"))
        t_gl = "glpat-abcdefghij1234567890"
        ck("S8_04_gitlab_pat_redacted", hid(t_gl), red(t_gl))
        ck("S8_05_gitlab_pat_short_kept", kept("glpat-short"), red("glpat-short"))
        t_google = "AIza" + "A" * 35
        ck("S8_06_google_api_key_redacted", hid(t_google), red(t_google))
        ck("S8_07_google_api_key_short_kept", kept("AIzaShort"), red("AIzaShort"))
        t_live = "sk_live_" + "a1b2c3d4e5f6g7h8i9j0"
        ck("S8_08_stripe_sk_live_redacted", hid(t_live), red(t_live))
        ck("S8_09_stripe_rk_live_redacted", hid("rk_live_" + "a1b2c3d4e5f6g7h8i9j0"))
        ck("S8_10_stripe_sk_test_redacted", hid("sk_test_" + "a1b2c3d4e5f6g7h8i9j0"))
        ck("S8_11_whsec_redacted", hid("whsec_" + "a1b2c3d4e5f6g7h8i9j0"))
        ck("S8_12_hf_token_redacted", hid("hf_" + "a1b2c3d4e5f6g7h8i9j0"))
        ck("S8_13_npm_token_redacted", hid("npm_" + "a1b2c3d4e5f6g7h8i9j0"))
        ck("S8_14_xapp_token_redacted", hid("xapp-1-A1B2C3D4E5F6G7H8-1234567890"))
        ck("S8_15_classic_ghp_still_redacted", hid("ghp_" + "A" * 24))
        ck("S8_16_sk_proj_still_redacted", hid("sk-proj-" + "A" * 24))
        ck("S8_17_aws_akia_still_redacted", hid("AKIA" + "ABCDEFGHIJKLMNOP"))
        tok_cn = "我的令牌" + t_pat + "结束"
        ck("S8_18_chinese_adjacent_redacted",
           t_pat not in privacy.redact(tok_cn) and "[REDACTED:api_key]" in privacy.redact(tok_cn),
           privacy.redact(tok_cn))
        two = "第一个 " + t_gl + " 第二个 hf_a1b2c3d4e5f6g7h8i9j0 结束"
        out_two = privacy.redact(two)
        ck("S8_19_two_keys_both_redacted",
           t_gl not in out_two and "hf_a1b2c3d4e5f6g7h8i9j0" not in out_two, out_two)
        ck("S8_20_normal_sentence_kept",
           kept("请把 github 的 token 说明发我，今天任务很多") is True
           and privacy.redact("请把 github 的 token 说明发我，今天任务很多") == "请把 github 的 token 说明发我，今天任务很多")
        ck("S8_21_normal_long_snake_kept",
           privacy.redact("my_task_is_to_help_friends_and_family") == "my_task_is_to_help_friends_and_family")
        b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        ck("S8_22_normal_base64_kept", privacy.redact(b64) == b64)
        clipped = privacy.redact_clip("前缀" + t_pat + "后缀", 8)
        ck("S8_23_clip_no_broken_placeholder", clipped == "前缀…" and "[" not in clipped, clipped)
        combo = privacy.redact("电话13812345678 邮箱a@b.com")
        ck("S8_24_phone_email_regression",
           "13812345678" not in combo and "a@b.com" not in combo
           and "[REDACTED:phone]" in combo and "[REDACTED:email]" in combo, combo)
        kv = privacy.redact("token=abcdefgh12345678")
        ck("S8_25_secret_kv_regression",
           "abcdefgh12345678" not in kv and "[REDACTED:secret]" in kv, kv)

    run_group("S8", 25, s8)

    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    out_path = Path(os.environ.get("K648_ROUNDS_OUT") or (ROOT / "eval" / "autonomy" / "k648_rounds.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "suite": "K648-200",
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K648 TOTAL {passed}/{total}")
    return 0 if passed == total and total == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())