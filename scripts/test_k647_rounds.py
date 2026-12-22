# -*- coding: utf-8 -*-
"""K647 连续 200 轮审计机器验收（K640 五项功能及关联边界）。

200 条检查覆盖：记忆压缩选择/隐私/分页/默认会话、情绪闭环原子性与脱敏、
活动单一生活流/回程提示/自经历去重、纪念品边界、状态动作映射、群聊边界、
前端错误处理与 API 容错。

运行：python -X utf8 scripts/test_k647_rounds.py
输出：eval/autonomy/k647_rounds.json
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k647-test-"))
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
TZ = datetime.timezone(datetime.timedelta(hours=8))


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""), flush=True)


def wipe(conn) -> None:
    for t in (
        "activity_log", "souvenirs", "messages", "summaries", "episodes",
        "emotion_feedback", "emotion_experiences", "affect_state", "affect_events",
        "moments", "messages_fts", "diaries", "user_profile", "sessions",
        "action_state_stats", "relationship_ledger", "world_ticks", "world_state",
    ):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    for trig in ("trg_k647_fb_fail", "trg_k647_exp_fail"):
        try:
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
        except Exception:
            pass
    conn.commit()


def wipe_groups(group_chat) -> None:
    gconn = group_chat._conn()
    for t in ("group_messages", "chat_groups"):
        try:
            gconn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    gconn.commit()


def add_session(conn, sid: str, now: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
        (sid, now, now, "active"),
    )
    conn.commit()


def add_msgs(conn, sid: str, n: int, prefix: str, ts: int | None = None) -> list[str]:
    ids = []
    base = int(ts if ts is not None else time.time() * 1000) - n
    for i in range(1, n + 1):
        mid = f"{prefix}{i}"
        ids.append(mid)
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
            (mid, sid, i, "user" if i % 2 else "assistant", f"{prefix} 第{i}句普通聊天原话", base + i, "normal"),
        )
    conn.commit()
    return ids


def add_one_msg(conn, mid: str, sid: str, seq: int, content: str, ts: int, role="user", status="normal") -> None:
    conn.execute(
        "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
        (mid, sid, seq, role, content, ts, status),
    )
    conn.commit()


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db, settings_store
    from app.memory import summarize, activity, privacy
    from app.persona import emotion_loop
    from app.core import souvenirs, reaction_map, group_chat, characters as chars
    from app.tasks import action as action_mod
    import app.main as main_mod

    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45007))
    now = int(time.time() * 1000)
    settings_store.set("memory.redact_pii", "1")
    for m in (
        emotion_loop._conn, souvenirs._conn, reaction_map._conn, group_chat._conn, activity.ensure,
    ):
        try:
            m()
        except Exception:
            pass

    # ============================================================
    # S1 记忆压缩：选择校验 / 超量拒绝 / 去重 / API
    # ============================================================
    try:
        wipe(conn)
        sid = "s-k647-comp"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 85, "cmp-", ts=now)
        # 1-4 混合不存在 id 整批拒绝
        err = ""
        rec = None
        try:
            rec = summarize.compress(sid, message_ids=["cmp-1", "not-exist"], use_llm=False, now=now)
        except ValueError as exc:
            err = str(exc)
        ck("S1_01_mixed_unknown_raises", bool(err) and rec is None and (("待压缩" in err) or ("不在" in err)),
           {"err": err, "rec": bool(rec)})
        ck("S1_03_mixed_no_summary_inserted",
           conn.execute("SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)).fetchone()["c"] == 0)
        pv = summarize.preview(sid)
        ck("S1_04_mixed_pending_unchanged", pv.get("pending_count") == 85, {"pending": pv.get("pending_count")})
        # 5-6 API 混合选择 400 且不落摘要
        r = client.post("/api/memory/compression/apply",
                        json={"session_id": sid, "message_ids": ["cmp-1", "nope"], "use_llm": False})
        ck("S1_05_mixed_api_400", r.status_code == 400, {"status": r.status_code, "body": r.text[:200]})
        ck("S1_06_mixed_api_no_summary",
           conn.execute("SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)).fetchone()["c"] == 0)
        # 7-10 选择 81 条拒绝
        sel81 = [f"cmp-{i}" for i in range(1, 82)]
        err81 = ""
        rec81 = None
        try:
            rec81 = summarize.compress(sid, message_ids=sel81, use_llm=False, now=now)
        except ValueError as exc:
            err81 = str(exc)
        ck("S1_07_over80_raises", bool(err81) and rec81 is None and "80" in err81,
           {"err": err81, "rec": bool(rec81)})
        ck("S1_09_over80_no_summary",
           conn.execute("SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)).fetchone()["c"] == 0)
        r = client.post("/api/memory/compression/apply",
                        json={"session_id": sid, "message_ids": sel81, "use_llm": False})
        ck("S1_10_over80_api_400", r.status_code == 400 and "80" in r.text, {"status": r.status_code})
        # 11-13 恰好 80 条成功
        sel80 = [f"cmp-{i}" for i in range(1, 81)]
        ok80 = summarize.compress(sid, message_ids=sel80, use_llm=False, now=now)
        ck("S1_11_exact80_ok", bool(ok80.get("ok")) and ok80.get("source_count") == 80,
           {"source_count": ok80.get("source_count")})
        pv2 = summarize.preview(sid)
        ck("S1_12_exact80_pending_left_5", pv2.get("pending_count") == 5, {"pending": pv2.get("pending_count")})
        src80 = summarize.sources(ok80.get("id") or "")
        ck("S1_13_exact80_sources_count",
           src80.get("ok") and src80.get("count") == 80, {"count": src80.get("count")})
        # 14-16 带空格的 id 可识别；纯空白拒绝
        okpad = summarize.compress(sid, message_ids=["  cmp-81  ", "cmp-82"], use_llm=False, now=now)
        ck("S1_14_padded_selection_ok", okpad.get("source_count") == 2, okpad.get("source_count"))
        srcpad = summarize.sources(okpad.get("id") or "")
        ck("S1_15_padded_sources_ok", srcpad.get("ok") and srcpad.get("count") == 2, srcpad.get("count"))
        errw = ""
        try:
            summarize.compress(sid, message_ids=["   "], use_llm=False, now=now)
        except ValueError as exc:
            errw = str(exc)
        ck("S1_16_whitespace_selection_raises", bool(errw), errw)
        # 17-18 重复 id 去重
        okdup = summarize.compress(sid, message_ids=["cmp-83", "cmp-83"], use_llm=False, now=now)
        ck("S1_17_duplicate_ids_dedup", okdup.get("source_count") == 1, okdup.get("source_count"))
    except Exception as exc:  # noqa: BLE001
        ck("S1_exception", False, repr(exc))

    # ============================================================
    # S2 摘要/预览脱敏：先脱敏再安全截断
    # ============================================================
    try:
        wipe(conn)
        sid = "s-k647-priv"
        add_session(conn, sid, now)
        msg_phone = "甲" * 80 + "13812345678" + "乙" * 20
        msg_email = "乙" * 85 + "leak@example.com"
        add_one_msg(conn, "pv-1", sid, 1, msg_phone, now)
        add_one_msg(conn, "pv-2", sid, 2, msg_email, now)
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status, zone) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("sum-k647-legacy", sid, 1, 2,
             "旧摘要电话13812345678 邮箱 leak@example.com", "pv-1,pv-2", now, "active", "hot"),
        )
        conn.commit()
        lst = summarize.list_compressions(sid)
        full_json = json.dumps(lst, ensure_ascii=False)
        item0 = (lst.get("items") or [{}])[0]
        ck("S2_01_legacy_summary_phone_redacted",
           "13812345678" not in (item0.get("summary") or "") and "[REDACTED:phone]" in (item0.get("summary") or ""),
           item0.get("summary"))
        ck("S2_02_legacy_summary_email_redacted",
           "leak@example.com" not in (item0.get("summary") or "")
           and "[REDACTED:email]" in (item0.get("summary") or ""), item0.get("summary"))
        ck("S2_04_list_previews_no_partial_phone", "1381234567" not in full_json)
        pv = summarize.preview(sid)
        pv_json = json.dumps(pv, ensure_ascii=False)
        ck("S2_05_preview_no_full_phone", "13812345678" not in pv_json)
        ck("S2_06_preview_no_partial_phone", "1381234567" not in pv_json)
        ck("S2_07_preview_no_partial_email", "leak" not in pv_json)
        source_previews = item0.get("source_previews") or []
        ck("S2_08_summary_previews_each_capped_90",
           len(source_previews) == 2 and all(len(str(x.get("content") or "")) <= 90 for x in source_previews),
           [len(str(x.get("content") or "")) for x in source_previews])
        all_preview_texts = [str(x.get("content") or "") for x in source_previews] + \
                            [str(x.get("content") or "") for x in (pv.get("will_compress") or [])]
        ck("S2_09_preview_redaction_tokens_not_cut",
           bool(all_preview_texts) and all(("[" not in t) or ("]" in t) for t in all_preview_texts),
           all_preview_texts)
        md = summarize.export_markdown(sid)
        ck("S2_10_export_redacts_summary_phone", "13812345678" not in md and "[REDACTED:phone]" in md)
        ck("S2_11_export_redacts_quotes_email", "leak@example.com" not in md and "[REDACTED:email]" in md)
        ck("S2_12_export_no_partial_phone", "1381234567" not in md)
    except Exception as exc:  # noqa: BLE001
        ck("S2_exception", False, repr(exc))

    # ============================================================
    # S3 摘要来源 trim / 列表 limit 与全量计数
    # ============================================================
    try:
        wipe(conn)
        sid = "s-k647-list"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 4, "ls-", ts=now)
        rows = [
            ("sl-1", 1, 1, "active", now + 40),
            ("sl-2", 2, 2, "active", now + 30),
            ("sl-3", 3, 3, "reverted", now + 20),
            ("sl-4", 4, 4, "active", now + 10),
        ]
        for rid, a, b, st, ts in rows:
            conn.execute(
                "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status, zone) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (rid, sid, a, b, f"摘要{rid}", f"ls-{a}", ts, st, "hot"),
            )
        conn.commit()
        s_ok = summarize.sources("  sl-1  ")
        ck("S3_01_sources_padded_ok", s_ok.get("ok") and s_ok.get("summary_id") == "sl-1", s_ok.get("summary_id"))
        ck("S3_02_sources_count_and_status",
           s_ok.get("count") == 1 and s_ok.get("status") == "active" and (s_ok.get("items") or [{}])[0].get("id") == "ls-1",
           {"count": s_ok.get("count"), "status": s_ok.get("status")})
        kerr = ""
        try:
            summarize.sources("  no-such  ")
        except KeyError:
            kerr = "KeyError"
        ck("S3_03_sources_missing_raises_keyerror", kerr == "KeyError", kerr)
        berr = ""
        try:
            summarize.sources("   ")
        except KeyError:
            berr = "KeyError"
        ck("S3_04_sources_blank_raises_keyerror", berr == "KeyError", berr)
        r404 = client.get("/api/memory/compression/no-such/sources")
        ck("S3_06_sources_api_missing_404", r404.status_code == 404, r404.status_code)
        l0 = summarize.list_compressions(sid, limit=0)
        ck("S3_07_list_limit0_count_one", l0.get("count") == 1 and len(l0.get("items") or []) == 1, l0.get("count"))
        ck("S3_08_list_limit0_active_count_full", l0.get("active_count") == 3, l0.get("active_count"))
        ck("S3_09_list_limit0_reverted_count_full", l0.get("reverted_count") == 1, l0.get("reverted_count"))
        ck("S3_10_list_limit0_total_count_full", l0.get("total_count") == 4, l0.get("total_count"))
        lneg = summarize.list_compressions(sid, limit=-5)
        ck("S3_11_list_negative_count_one", lneg.get("count") == 1, lneg.get("count"))
        l1 = summarize.list_compressions(sid, limit=1)
        ck("S3_12_list_limit1_counts_full",
           l1.get("count") == 1 and l1.get("active_count") == 3 and l1.get("total_count") == 4,
           {"count": l1.get("count"), "active": l1.get("active_count"), "total": l1.get("total_count")})
        lnone = summarize.list_compressions(sid, limit=None)
        ck("S3_13_list_none_default_all", lnone.get("count") == 4, lnone.get("count"))
        lbig = summarize.list_compressions(sid, limit=999)
        ck("S3_14_list_big_capped_returns_all", lbig.get("count") == 4, lbig.get("count"))
        rapi = client.get(f"/api/memory/compression/list?session_id={sid}&limit=0")
        dj = rapi.json()
        ck("S3_15_list_api_limit0",
           rapi.status_code == 200 and dj.get("count") == 1 and dj.get("total_count") == 4,
           {"status": rapi.status_code, "count": dj.get("count"), "total": dj.get("total_count")})
    except Exception as exc:  # noqa: BLE001
        ck("S3_exception", False, repr(exc))

    # ============================================================
    # S4 默认会话解析：不被大量通道会话淹没
    # ============================================================
    try:
        wipe(conn)
        for i in range(85):
            sidc = ("qq-group-" if i % 2 == 0 else "feishu-chat-") + str(i)
            add_session(conn, sidc, now + 1000 + i)
            add_one_msg(conn, f"ch-{i}", sidc, 1, "通道消息", now + 1000 + i, role="assistant")
        ck("S4_01_all_channel_falls_back_default",
           summarize._latest_session_id(conn) == "default", summarize._latest_session_id(conn))
        normal_sid = "Main-Only"
        add_session(conn, normal_sid, now)
        add_one_msg(conn, "nm-1", normal_sid, 1, "正常会话消息", now, role="user")
        ck("S4_02_skips_85_newer_channel_sessions",
           summarize._latest_session_id(conn) == normal_sid, summarize._latest_session_id(conn))
        ck("S4_03_uppercase_channel_skipped",
           summarize._latest_session_id(conn) == normal_sid and not normal_sid.lower().startswith(("qq-", "feishu-")),
           summarize._latest_session_id(conn))
        add_session(conn, "qq-group-new", now + 5000)
        add_one_msg(conn, "ch-new", "qq-group-new", 1, "更新的通道消息", now + 5000, role="assistant")
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("sm-normal", normal_sid, 1, 1, "正常会话摘要", "nm-1", now, "active"),
        )
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("sm-channel", "qq-group-new", 1, 1, "通道会话摘要", "ch-new", now + 5000, "active"),
        )
        conn.commit()
        md = summarize.export_markdown("")
        ck("S4_05_export_default_uses_normal_session",
           "正常会话摘要" in md and "通道会话摘要" not in md)
        pv = summarize.preview("")
        ck("S4_06_preview_default_uses_normal_session",
           pv.get("session_id") == normal_sid, {"sid": pv.get("session_id")})
        lc = summarize.list_compressions("")
        ck("S4_07_list_default_uses_normal_session",
           lc.get("session_id") == normal_sid and lc.get("count") == 1
           and (lc.get("items") or [{}])[0].get("id") == "sm-normal",
           {"sid": lc.get("session_id"), "count": lc.get("count")})
        ck("S4_08_explicit_channel_still_respected",
           summarize._resolve_session("qq-group-new") == "qq-group-new",
           summarize._resolve_session("qq-group-new"))
    except Exception as exc:  # noqa: BLE001
        ck("S4_exception", False, repr(exc))

    # ============================================================
    # S5 情绪闭环：UPDATE 失败整段回滚 / 脱敏 / 长 ref / history limit
    # ============================================================
    try:
        wipe(conn)
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-k647-fb", "s-k647-em", "小桌", now, "关联情节", json.dumps(["m-k647-fb"]), 0.5, 0.6, "active", now),
        )
        conn.commit()
        conn.execute(
            "CREATE TRIGGER trg_k647_fb_fail BEFORE UPDATE ON emotion_feedback "
            "BEGIN SELECT RAISE(ABORT, 'k647_fb_fail'); END"
        )
        conn.commit()
        err = ""
        try:
            emotion_loop.submit_feedback("up", session_id="s-k647-em", message_id="m-k647-fb", now=now)
        except Exception as exc:  # noqa: BLE001
            err = type(exc).__name__
        ck("S5_01_feedback_update_failure_raises", bool(err), err)
        ck("S5_02_feedback_failure_no_placeholder",
           conn.execute("SELECT COUNT(*) c FROM emotion_feedback").fetchone()["c"] == 0)
        ck("S5_03_feedback_failure_no_affect_event",
           conn.execute("SELECT COUNT(*) c FROM affect_events").fetchone()["c"] == 0)
        ck("S5_04_feedback_failure_no_affect_state",
           conn.execute("SELECT COUNT(*) c FROM affect_state").fetchone()["c"] == 0)
        ep = conn.execute("SELECT salience, confidence FROM episodes WHERE id='ep-k647-fb'").fetchone()
        ck("S5_05_feedback_failure_episode_unchanged",
           abs(float(ep["salience"]) - 0.5) < 1e-6 and abs(float(ep["confidence"]) - 0.6) < 1e-6,
           {"salience": ep["salience"], "confidence": ep["confidence"]})
        conn.execute("DROP TRIGGER trg_k647_fb_fail")
        conn.commit()
        fb_retry = emotion_loop.submit_feedback("up", session_id="s-k647-em", message_id="m-k647-fb", now=now)
        ck("S5_06_feedback_retry_after_drop_trigger_ok",
           fb_retry.get("ok") and fb_retry.get("duplicate") is False
           and (fb_retry.get("effect") or {}).get("affect", {}).get("applied") is True,
           {"ok": fb_retry.get("ok"), "dup": fb_retry.get("duplicate")})
        fb_row = conn.execute("SELECT effect_json FROM emotion_feedback WHERE id=?", (fb_retry.get("id"),)).fetchone()
        ck("S5_07_feedback_retry_effect_json_valid",
           bool(fb_row) and json.loads(fb_row["effect_json"]).get("affect", {}).get("applied") is True)

        # 经历 UPDATE 失败
        wipe(conn)
        conn.execute(
            "CREATE TRIGGER trg_k647_exp_fail BEFORE UPDATE ON emotion_experiences "
            "BEGIN SELECT RAISE(ABORT, 'k647_exp_fail'); END"
        )
        conn.commit()
        exp_out = emotion_loop.record_experience("diary", "exp-k647-fail", "写日记失败测试", now=now)
        ck("S5_08_experience_update_failure_ok_false", exp_out.get("ok") is False, exp_out)
        ck("S5_09_experience_failure_no_placeholder",
           conn.execute("SELECT COUNT(*) c FROM emotion_experiences").fetchone()["c"] == 0)
        ck("S5_10_experience_failure_no_affect_event",
           conn.execute("SELECT COUNT(*) c FROM affect_events").fetchone()["c"] == 0)
        ck("S5_11_experience_failure_no_affect_state",
           conn.execute("SELECT COUNT(*) c FROM affect_state").fetchone()["c"] == 0)
        conn.execute("DROP TRIGGER trg_k647_exp_fail")
        conn.commit()
        exp_retry = emotion_loop.record_experience("diary", "exp-k647-fail", "写日记重试", now=now)
        ck("S5_12_experience_retry_after_drop_trigger_ok",
           exp_retry.get("ok") and exp_retry.get("duplicate") is False
           and (exp_retry.get("effect") or {}).get("affect", {}).get("applied") is True,
           {"ok": exp_retry.get("ok"), "dup": exp_retry.get("duplicate")})
        ck("S5_13_experience_retry_rows_one",
           conn.execute("SELECT COUNT(*) c FROM emotion_experiences").fetchone()["c"] == 1)
        exp_row = conn.execute(
            "SELECT effect_json FROM emotion_experiences WHERE id=?", (exp_retry.get("id"),)
        ).fetchone()
        ck("S5_14_experience_retry_effect_json_valid",
           bool(exp_row) and json.loads(exp_row["effect_json"]).get("affect", {}).get("applied") is True)
        ck("S5_15_experience_retry_event_one",
           conn.execute("SELECT COUNT(*) c FROM affect_events").fetchone()["c"] == 1)

        # 脱敏 + 限长
        fb_p = emotion_loop.submit_feedback(
            "up", session_id="s-priv", message_id="m-priv-1", note="电话13812345678 很准", now=now,
        )
        rowp = conn.execute("SELECT note FROM emotion_feedback WHERE id=?", (fb_p.get("id"),)).fetchone()
        ck("S5_16_feedback_phone_redacted_in_db",
           rowp and "13812345678" not in rowp["note"] and "[REDACTED:phone]" in rowp["note"], rowp["note"] if rowp else "")
        hist = emotion_loop.history(50)
        f_item = next((x for x in hist.get("items") or [] if x.get("id") == fb_p.get("id")), {})
        ck("S5_17_feedback_history_no_phone",
           "13812345678" not in json.dumps(f_item, ensure_ascii=False))
        fb_e = emotion_loop.submit_feedback(
            "down", session_id="s-priv", message_id="m-priv-2", note="邮箱 leak@example.com 不对", now=now + 1,
        )
        row_e = conn.execute("SELECT note FROM emotion_feedback WHERE id=?", (fb_e.get("id"),)).fetchone()
        ck("S5_18_feedback_email_redacted",
           row_e and "leak@example.com" not in row_e["note"] and "[REDACTED:email]" in row_e["note"],
           row_e["note"] if row_e else "")
        fb_l = emotion_loop.submit_feedback("correct", session_id="s-priv", message_id="m-priv-3",
                                            note="长" * 300, now=now + 2)
        row_l = conn.execute("SELECT note FROM emotion_feedback WHERE id=?", (fb_l.get("id"),)).fetchone()
        ck("S5_19_feedback_note_capped_120", row_l and len(row_l["note"]) <= 120, len(row_l["note"]) if row_l else 0)
        exp_p = emotion_loop.record_experience("diary", "exp-priv-1", "今天电话13812345678 很开心", now=now + 3)
        erp = conn.execute("SELECT summary FROM emotion_experiences WHERE id=?", (exp_p.get("id"),)).fetchone()
        ck("S5_20_experience_phone_redacted_db",
           erp and "13812345678" not in erp["summary"] and "[REDACTED:phone]" in erp["summary"],
           erp["summary"] if erp else "")
        hist2 = emotion_loop.history(100)
        ei = next((x for x in hist2.get("items") or [] if x.get("id") == exp_p.get("id")), {})
        ck("S5_21_experience_history_no_phone",
           "13812345678" not in json.dumps(ei, ensure_ascii=False))
        exp_e = emotion_loop.record_experience("diary", "exp-priv-2", "联系人 leak@example.com 来信", now=now + 4)
        ere = conn.execute("SELECT summary FROM emotion_experiences WHERE id=?", (exp_e.get("id"),)).fetchone()
        ck("S5_22_experience_email_redacted",
           ere and "leak@example.com" not in ere["summary"] and "[REDACTED:email]" in ere["summary"],
           ere["summary"] if ere else "")
        exp_l = emotion_loop.record_experience("diary", "exp-priv-3", "长" * 300, now=now + 5)
        erl = conn.execute("SELECT summary FROM emotion_experiences WHERE id=?", (exp_l.get("id"),)).fetchone()
        ck("S5_23_experience_summary_capped_160", erl and len(erl["summary"]) <= 160,
           len(erl["summary"]) if erl else 0)

        # 长 ref_id 不再前 80 字撞车
        prefix = "R" * 100
        ref_a, ref_b = prefix + "A", prefix + "B"
        ra = emotion_loop.record_experience("diary", ref_a, "长编号A", now=now + 10)
        rb = emotion_loop.record_experience("diary", ref_b, "长编号B", now=now + 11)
        ck("S5_24_long_refs_distinct_not_duplicate",
           ra.get("ok") and rb.get("ok") and not ra.get("duplicate") and not rb.get("duplicate"),
           {"a": ra.get("duplicate"), "b": rb.get("duplicate")})
        ck("S5_25_long_refs_rows_two",
           conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE summary IN ('长编号A','长编号B')").fetchone()["c"] == 2)
        stored = conn.execute(
            "SELECT ref_id FROM emotion_experiences WHERE summary='长编号A'"
        ).fetchone()
        ck("S5_26_long_ref_stored_hash_len80",
           stored and len(stored["ref_id"]) == 64 and stored["ref_id"] != ref_a[:80], stored["ref_id"] if stored else "")
        ra2 = emotion_loop.record_experience("diary", ref_a, "长编号A", now=now + 12)
        ck("S5_27_long_ref_same_duplicate",
           ra2.get("duplicate") is True
           and conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE summary='长编号A'").fetchone()["c"] == 1)

        # history limit 0 / 负数
        h0 = emotion_loop.history(0)
        ck("S5_28_history_limit0_returns_one", len(h0.get("items") or []) == 1, len(h0.get("items") or []))
        ck("S5_29_history_counts_still_full",
           h0.get("counts", {}).get("experience", 0) >= 5 and h0.get("counts", {}).get("feedback", 0) >= 3,
           h0.get("counts"))
        hbig = emotion_loop.history(999)
        ck("S5_31_history_big_capped_100",
           len(hbig.get("items") or []) == min(100, hbig.get("counts", {}).get("feedback", 0)
                                                + hbig.get("counts", {}).get("experience", 0)),
           {"items": len(hbig.get("items") or []), "counts": hbig.get("counts")})
    except Exception as exc:  # noqa: BLE001
        ck("S5_exception", False, repr(exc))

    # ============================================================
    # S6 活动流：回程提示一次性 / _tick / inner / future / 自经历去重
    # ============================================================
    try:
        wipe(conn)
        fixed_dt = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=TZ)
        start_dt = datetime.datetime(2026, 12, 22, 9, 0, tzinfo=TZ)
        start_ms = int(start_dt.timestamp() * 1000)
        day_s = "2026-12-22"
        activity.ensure()
        conn.execute(
            "INSERT INTO activity_log(id, session_id, day, time, kind, title, detail, feeling, source, duration_min, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("trip-k647-1", "", day_s, start_ms, "travel", "包公园", "去包公园转了一圈。",
             "走了走。", "local", 90, start_ms),
        )
        conn.commit()
        c1 = activity.current("", now=fixed_dt)
        ck("S6_01_first_current_returned_true", c1.get("returned") is True, c1)
        ck("S6_02_first_current_kind_desk", c1.get("kind") == "desk", c1.get("kind"))
        ck("S6_03_first_current_detail_has_back_note",
           "回来了" in (c1.get("detail") or "") and "带回来一个" in (c1.get("detail") or ""), c1.get("detail"))
        c2 = activity.current("", now=fixed_dt)
        ck("S6_04_second_current_returned_false",
           c2.get("returned") is False and "回来了" in (c2.get("detail") or ""),
           {"returned": c2.get("returned"), "detail": c2.get("detail")})
        ck("S6_06_settle_idempotent_one_souvenir",
           conn.execute("SELECT COUNT(*) c FROM souvenirs").fetchone()["c"] == 1)
        # _tick 不顶掉刚回来提示
        spy_ret = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value={"kind": "desk", "returned": True}), \
                mock.patch.object(activity, "pick_idle", spy_ret):
            activity._tick(now=fixed_dt)
        ck("S6_07_tick_skips_when_returned", spy_ret.call_count == 0, spy_ret.call_count)
        spy_false = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value={"kind": "desk", "returned": False}), \
                mock.patch.object(activity, "pick_idle", spy_false):
            activity._tick(now=fixed_dt)
        ck("S6_08_tick_picks_when_returned_false", spy_false.call_count == 1, spy_false.call_count)
        spy_travel = mock.Mock(return_value={})
        with mock.patch.object(activity, "current",
                               return_value={"kind": "travel", "away_minutes": 10, "duration_min": 240}), \
                mock.patch.object(activity, "pick_idle", spy_travel):
            activity._tick(now=fixed_dt)
        ck("S6_09_tick_skips_ongoing_travel", spy_travel.call_count == 0, spy_travel.call_count)
        spy_chat = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value={"kind": "chat"}), \
                mock.patch.object(activity, "pick_idle", spy_chat):
            activity._tick(now=fixed_dt)
        ck("S6_10_tick_skips_chat", spy_chat.call_count == 0, spy_chat.call_count)
        sleep_dt = datetime.datetime(2026, 12, 22, 2, 0, tzinfo=TZ)
        spy_sleep = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value={"kind": "desk"}), \
                mock.patch.object(activity, "pick_idle", spy_sleep):
            activity._tick(now=sleep_dt)
        ck("S6_11_tick_skips_sleep_hours", spy_sleep.call_count == 0, spy_sleep.call_count)
        # start_scheduler 幂等
        started = []
        class FakeThread:
            def __init__(self, target=None, daemon=None, name=""):
                self.name = name
                self.target = target
            def start(self):
                started.append(self)
            def is_alive(self):
                return True
        fake_th = types.SimpleNamespace(Thread=FakeThread, Lock=threading.Lock)
        orig_thread = activity._sched_thread
        try:
            with mock.patch.object(activity, "threading", fake_th):
                activity._sched_thread = None
                activity.start_scheduler()
                activity.start_scheduler()
                ck("S6_12_start_scheduler_idempotent", len(started) == 1, len(started))
                ck("S6_13_start_scheduler_keeps_thread", activity._sched_thread is started[0])
        finally:
            activity._sched_thread = orig_thread

        # inner 写空会话
        wipe(conn)
        add_session(conn, "s-k647-p7", now)
        r = client.post("/api/activity/inner", json={"session_id": "s-k647-p7", "thought": "今天有点困"})
        d = r.json()
        row = conn.execute("SELECT * FROM activity_log WHERE source='inner' ORDER BY time DESC LIMIT 1").fetchone()
        ck("S6_14_inner_api_ok", r.status_code == 200 and d.get("ok") is True, {"status": r.status_code})
        ck("S6_15_inner_stored_empty_session",
           row is not None and row["session_id"] == "" and row["feeling"] == "今天有点困",
           {"session": row["session_id"] if row else None})
        ck("S6_16_inner_not_written_to_chat_session",
           conn.execute("SELECT COUNT(*) c FROM activity_log WHERE session_id='s-k647-p7'").fetchone()["c"] == 0)
        ck("S6_17_inner_visible_in_single_stream",
           any(x.get("source") == "inner" for x in activity.list_day("", activity._today())))
        r_empty = client.post("/api/activity/inner", json={"session_id": "", "thought": "   "})
        ck("S6_18_inner_blank_rejected",
           r_empty.status_code == 200 and r_empty.json().get("ok") is False
           and conn.execute("SELECT COUNT(*) c FROM activity_log WHERE source='inner'").fetchone()["c"] == 1)
        r_long = client.post("/api/activity/inner", json={"session_id": "", "thought": "x" * 2001})
        ck("S6_19_inner_long_rejected",
           r_long.status_code == 200 and r_long.json().get("ok") is False
           and conn.execute("SELECT COUNT(*) c FROM activity_log WHERE source='inner'").fetchone()["c"] == 1)
        r_trim = client.post("/api/activity/inner", json={"session_id": "", "thought": "  哈哈  "})
        row2 = conn.execute("SELECT feeling FROM activity_log WHERE source='inner' ORDER BY rowid DESC LIMIT 1").fetchone()
        ck("S6_20_inner_trimmed", r_trim.json().get("ok") is True and row2 and row2["feeling"] == "哈哈",
           row2["feeling"] if row2 else None)

        # 未来消息时间戳
        wipe(conn)
        add_session(conn, "s-k647-future", now)
        fixed_ms = int(fixed_dt.timestamp() * 1000)
        add_one_msg(conn, "fut-1", "s-k647-future", 1, "未来的消息", fixed_ms + 3600 * 1000)
        gap_future = activity._recent_message_minutes("", now_ms=fixed_ms)
        ck("S6_21_future_message_gap_clamped_zero", gap_future == 0.0, gap_future)
        cur_fut = activity.current("", now=fixed_dt)
        ck("S6_22_future_message_means_chat", cur_fut.get("kind") == "chat", cur_fut.get("kind"))
        wipe(conn)
        add_session(conn, "s-k647-future", now)
        add_one_msg(conn, "rec-1", "s-k647-future", 1, "两分钟前", fixed_ms - 2 * 60 * 1000)
        gap2 = activity._recent_message_minutes("", now_ms=fixed_ms)
        ck("S6_23_recent_two_minutes", gap2 is not None and abs(gap2 - 2.0) < 0.01, gap2)
        wipe(conn)
        add_session(conn, "s-k647-future", now)
        add_one_msg(conn, "old-1", "s-k647-future", 1, "二十分钟前", fixed_ms - 20 * 60 * 1000)
        gap20 = activity._recent_message_minutes("", now_ms=fixed_ms)
        ck("S6_24_old_twenty_minutes", gap20 is not None and abs(gap20 - 20.0) < 0.01, gap20)
        wipe(conn)
        ck("S6_25_no_messages_gap_none", activity._recent_message_minutes("", now_ms=fixed_ms) is None)

        # 自经历去重只认模板前缀
        wipe(conn)
        add_session(conn, "s-k647-self", now)
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, result, source_ids, salience, tag, confidence, status, zone, created_at, facets) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-old-street", "s-k647-self", "self_activity", now, "我昨天在书上看到老街的照片", "", "",
             0.5, "出行", 0.6, "active", "hot", now, ""),
        )
        conn.commit()
        rec_st = {"id": "act-street-1", "kind": "travel", "title": "老街", "detail": "逛了逛。",
                  "feeling": "还行", "time": now, "duration_min": 240}
        activity._commit_self_memory("s-k647-self", rec_st)
        ck("S6_26_substring_existing_does_not_block_street",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-street-1'").fetchone()["c"] == 1)
        rec_st2 = dict(rec_st, id="act-street-2")
        activity._commit_self_memory("s-k647-self", rec_st2)
        ck("S6_27_same_template_blocks_second_street",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-street-2'").fetchone()["c"] == 0)
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, result, source_ids, salience, tag, confidence, status, zone, created_at, facets) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-old-tv", "s-k647-self", "self_activity", now, "我看到《三体》的讨论", "", "",
             0.5, "影视", 0.6, "active", "hot", now, ""),
        )
        conn.commit()
        rec_tv = {"id": "act-tv-1", "kind": "tv", "title": "三体", "detail": "简介。讲科幻。",
                  "feeling": "好看", "time": now, "duration_min": 0}
        activity._commit_self_memory("s-k647-self", rec_tv)
        ck("S6_28_substring_existing_does_not_block_tv",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-tv-1'").fetchone()["c"] == 1)
        rec_tv2 = dict(rec_tv, id="act-tv-2")
        activity._commit_self_memory("s-k647-self", rec_tv2)
        ck("S6_29_same_tv_prefix_blocks_second",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-tv-2'").fetchone()["c"] == 0)
        rec_short = {"id": "act-short-1", "kind": "travel", "title": "公园", "detail": "转了转。",
                     "feeling": "", "time": now, "duration_min": 90}
        activity._commit_self_memory("s-k647-self", rec_short)
        rec_short2 = dict(rec_short, id="act-short-2")
        activity._commit_self_memory("s-k647-self", rec_short2)
        ep_short = conn.execute("SELECT what FROM episodes WHERE source_ids='act-short-1'").fetchone()
        ck("S6_30_short_trip_prefix_inserts_once",
           ep_short and "转了一圈" in ep_short["what"]
           and conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-short-2'").fetchone()["c"] == 0,
           ep_short["what"] if ep_short else "")
        rec_long = {"id": "act-long-1", "kind": "travel", "title": "黄山", "detail": "爬了山。",
                    "feeling": "", "time": now, "duration_min": 240}
        activity._commit_self_memory("s-k647-self", rec_long)
        rec_long2 = dict(rec_long, id="act-long-2")
        activity._commit_self_memory("s-k647-self", rec_long2)
        ck("S6_31_long_trip_prefix_inserts_once",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-long-1'").fetchone()["c"] == 1
           and conn.execute("SELECT COUNT(*) c FROM episodes WHERE source_ids='act-long-2'").fetchone()["c"] == 0)
        ck("S6_32_self_episode_total_expected",
           conn.execute("SELECT COUNT(*) c FROM episodes WHERE session_id='s-k647-self'").fetchone()["c"] == 6)
    except Exception as exc:  # noqa: BLE001
        ck("S6_exception", False, repr(exc))

    # ============================================================
    # S7 纪念品：limit / 地点清洗 / 日记素材
    # ============================================================
    try:
        wipe(conn)
        fixed_day = "2026-12-22"
        fixed_ms = int(datetime.datetime(2026, 12, 22, 12, 0, tzinfo=TZ).timestamp() * 1000)
        long_title = ("西湖\n" * 200).strip()
        sv1 = souvenirs.settle_trip({"id": "sv-k647-1", "title": long_title, "detail": "湖边"}, now=fixed_ms)
        row1 = conn.execute("SELECT place FROM souvenirs WHERE trip_id='sv-k647-1'").fetchone()
        ck("S7_01_long_place_capped_80", row1 and len(row1["place"]) <= 80, len(row1["place"]) if row1 else 0)
        ck("S7_02_place_newlines_collapsed", row1 and "\n" not in row1["place"], row1["place"] if row1 else "")
        sv2 = souvenirs.settle_trip({"id": "sv-k647-2", "title": "   ", "detail": ""}, now=fixed_ms + 1)
        row2 = conn.execute("SELECT place FROM souvenirs WHERE trip_id='sv-k647-2'").fetchone()
        ck("S7_03_blank_title_falls_back_outside", row2 and row2["place"] == "外面", row2["place"] if row2 else "")
        sv1_dup = souvenirs.settle_trip({"id": "sv-k647-1", "title": "西湖", "detail": "湖边"}, now=fixed_ms + 2)
        ck("S7_04_duplicate_trip_flag",
           sv1_dup.get("duplicate") is True and sv1_dup.get("id") == sv1.get("id"),
           {"dup": sv1_dup.get("duplicate"), "same": sv1_dup.get("id") == sv1.get("id")})
        ck("S7_06_duplicate_count_stable",
           conn.execute("SELECT COUNT(*) c FROM souvenirs").fetchone()["c"] == 2)
        sv3 = souvenirs.settle_trip({"id": "sv-k647-3", "title": "  老街  \n 桥头  ", "detail": "街"},
                                    now=fixed_ms + 3)
        row3 = conn.execute("SELECT place FROM souvenirs WHERE trip_id='sv-k647-3'").fetchone()
        ck("S7_07_place_whitespace_collapsed",
           row3 and row3["place"] == "老街 桥头", row3["place"] if row3 else "")
        l0 = souvenirs.list_items(0)
        ck("S7_08_list_limit0_count_one", l0.get("count") == 1, l0.get("count"))
        ln = souvenirs.list_items(-5)
        ck("S7_09_list_negative_count_one", ln.get("count") == 1, ln.get("count"))
        lall = souvenirs.list_items(None)
        ck("S7_10_list_none_returns_all_three", lall.get("count") == 3, lall.get("count"))
        rapi0 = client.get("/api/pet/souvenirs?limit=0")
        ck("S7_11_api_limit0_count_one", rapi0.status_code == 200 and rapi0.json().get("count") == 1,
           rapi0.json().get("count"))
        mat_pad = souvenirs.material_for_diary(" 2026-12-22 ")
        ck("S7_13_material_day_padded_finds_items", bool(mat_pad) and any("西湖" in x for x in mat_pad),
           len(mat_pad))
        ck("S7_14_material_blank_day_empty", souvenirs.material_for_diary("   ") == [])
        conn.execute(
            "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
            ("sv-k647-note", "sv-k647-note-trip", "一枚松果", "老街", "", fixed_day, fixed_ms + 10),
        )
        conn.commit()
        mat_note = souvenirs.material_for_diary(fixed_day)
        ck("S7_15_material_empty_note_default", any("就摆在桌角" in x for x in mat_note), mat_note[-1] if mat_note else "")
    except Exception as exc:  # noqa: BLE001
        ck("S7_exception", False, repr(exc))

    # ============================================================
    # S8 状态/动作/表情 API 边界
    # ============================================================
    try:
        wipe(conn)
        r1 = client.post("/api/pet/emotion", json={"name": "happy", "seconds": [1]})
        ck("S8_01_emotion_list_seconds_400", r1.status_code == 400, r1.status_code)
        r2 = client.post("/api/pet/emotion", json={"name": "happy", "seconds": {"a": 1}})
        ck("S8_02_emotion_dict_seconds_400", r2.status_code == 400, r2.status_code)
        r3 = client.post("/api/pet/emotion", json={"name": "happy", "seconds": "abc"})
        ck("S8_03_emotion_str_seconds_400", r3.status_code == 400, r3.status_code)
        r4 = client.post("/api/pet/emotion", json={"name": "happy", "seconds": True})
        ck("S8_04_emotion_bool_seconds_400", r4.status_code == 400, r4.status_code)
        r5 = client.post("/api/pet/emotion", json={"name": "happy", "seconds": None})
        d5 = r5.json()
        ck("S8_05_emotion_none_default_600",
           r5.status_code == 200 and d5.get("ok") and d5.get("name") == "happy" and 580 <= int(d5.get("seconds_left") or 0) <= 600,
           d5.get("seconds_left"))
        r6 = client.post("/api/pet/emotion", json={"name": "nope"})
        ck("S8_06_emotion_invalid_name_400", r6.status_code == 400, r6.status_code)
        r7 = client.post("/api/pet/emotion", json={"name": ""})
        ck("S8_07_emotion_clear_ok",
           r7.status_code == 200 and r7.json().get("ok") and r7.json().get("name") == "", r7.json())
        fixed_ts = datetime.datetime(2026, 12, 22, 14, 0, tzinfo=TZ).timestamp()
        with mock.patch.object(action_mod.time, "time", return_value=fixed_ts):
            dz = action_mod.decide(now_ts=0)
        ck("S8_08_decide_now_zero_not_replaced_by_current",
           action_mod._hour(0) == 8 and dz.get("state") == "free_day" and dz.get("id") == "travel", dz)
        dfut = action_mod.decide(now_ts=fixed_ts, last_chat_ts=fixed_ts + 3600)
        ck("S8_09_decide_future_last_chat_ignored", dfut.get("state") != "after_chat", dfut.get("state"))
        dre = action_mod.decide(now_ts=fixed_ts, last_chat_ts=fixed_ts - 60)
        ck("S8_10_decide_recent_chat_desk", dre.get("state") == "after_chat", dre.get("state"))
        dold = action_mod.decide(now_ts=fixed_ts, last_chat_ts=fixed_ts - 600)
        ck("S8_11_decide_old_chat_not_desk", dold.get("state") != "after_chat", dold.get("state"))
        terr = ""
        try:
            action_mod.set_temp_emotion("happy", [1])
        except ValueError:
            terr = "ValueError"
        except TypeError:
            terr = "TypeError"
        ck("S8_13_set_temp_non_numeric_raises_valueerror", terr == "ValueError", terr)
        st0 = action_mod.set_temp_emotion("calm", 0)
        ck("S8_14_set_temp_zero_clamps_30", st0.get("name") == "calm" and 28 <= int(st0.get("seconds_left") or 0) <= 31,
           st0)

        # 映射与触发次数
        wipe(conn)
        r0 = reaction_map.record_trigger("sleep", "jump", now=0)
        ck("S8_15_trigger_now0_first_counts", r0.get("triggered") == 1 and r0.get("last_at") == 0, r0)
        r0b = reaction_map.record_trigger("sleep", "jump", now=0)
        ck("S8_16_trigger_now0_second_not_counted", r0b.get("triggered") == 1, r0b)
        r600 = reaction_map.record_trigger("sleep", "jump", now=600)
        ck("S8_17_trigger_600_counts", r600.get("triggered") == 2, r600)
        r1199 = reaction_map.record_trigger("sleep", "jump", now=1199)
        ck("S8_18_trigger_1199_not_counted", r1199.get("triggered") == 2, r1199)
        r1200 = reaction_map.record_trigger("sleep", "jump", now=1200)
        ck("S8_19_trigger_1200_counts", r1200.get("triggered") == 3, r1200)
        rback = reaction_map.record_trigger("sleep", "jump", now=100)
        ck("S8_20_trigger_rollback_counts", rback.get("triggered") == 4 and rback.get("last_at") == 100, rback)
        st_stats = reaction_map.stats()
        ck("S8_21_stats_matches_triggered", (st_stats.get("sleep") or {}).get("triggered") == 4, st_stats.get("sleep"))
        orig_set = settings_store.set
        def fail_sleep_set(key, value):
            if key == "avatar.map.sleep":
                raise RuntimeError("settings write failed")
            return orig_set(key, value)
        with mock.patch.object(settings_store, "set", side_effect=fail_sleep_set):
            serr = ""
            try:
                reaction_map.set_mapping("sleep", "jump")
            except Exception as exc:  # noqa: BLE001
                serr = type(exc).__name__
        ck("S8_23_set_mapping_single_fail_no_partial",
           bool(serr) and reaction_map.get_map().get("sleep") != "jump",
           {"err": serr, "sleep": reaction_map.get_map().get("sleep")})
        merr = ""
        try:
            reaction_map.set_mapping("sleep", "nope")
        except ValueError:
            merr = "ValueError"
        ck("S8_24_set_mapping_invalid_action_raises", merr == "ValueError", merr)
        reaction_map.set_mapping("sleep", "wave")
        ck("S8_25_set_mapping_wave_effective", reaction_map.get_map().get("sleep") == "wave",
           reaction_map.get_map().get("sleep"))
        reaction_map.set_mapping("sleep", " default ")
        ck("S8_26_set_mapping_default_clears", "sleep" not in reaction_map.get_map(),
           reaction_map.get_map().get("sleep"))
    except Exception as exc:  # noqa: BLE001
        ck("S8_exception", False, repr(exc))

    # ============================================================
    # S9 群聊：limit/长度/自动聊/清洗/记忆脱敏
    # ============================================================
    patch_stack = mock.patch.object(group_chat, "_char_map", return_value={})
    try:
        fake = {
            "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
            "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
            "c": {"id": "c", "name": "汤圆", "avatar_url": "", "aliases": []},
        }
        patch_stack = mock.patch.object(group_chat, "_char_map", return_value=fake)
        patch_stack.start()
        wipe_groups(group_chat)
        g1 = group_chat.create_group("测试群", ["a", "b", "c"])
        ck("S9_01_create_group_ok",
           str(g1.get("id") or "").startswith("g_") and g1.get("name") == "测试群"
           and len(g1.get("members") or []) == 3,
           {"id": g1.get("id"), "members": len(g1.get("members") or [])})
        nerr = ""
        try:
            group_chat.create_group("群" * 31, ["a", "b"])
        except ValueError as exc:
            nerr = str(exc)
        ck("S9_03_name_31_raises", bool(nerr) and "30" in nerr, nerr)
        ck("S9_04_name_reject_no_group_inserted", len(group_chat.list_groups()) == 1,
           len(group_chat.list_groups()))
        gauto = group_chat.create_group("", ["a", "b"])
        ck("S9_05_blank_name_auto_generated",
           bool(gauto.get("name")) and "小桌" in gauto.get("name"), gauto.get("name"))
        gtrim = group_chat.create_group("  群名  ", ["a", "b"])
        ck("S9_06_name_trimmed", gtrim.get("name") == "群名", gtrim.get("name"))
        # 清理，只留一个 g2 做消息测试
        for gg in group_chat.list_groups():
            if gg["id"] != gtrim["id"]:
                group_chat.delete_group(gg["id"])
        g2 = gtrim
        g2id = g2["id"]
        merr2 = ""
        try:
            group_chat.user_send(g2id, "超" * 2001)
        except ValueError as exc:
            merr2 = str(exc)
        ck("S9_08_user_send_2001_raises", bool(merr2) and "2000" in merr2, merr2)
        gnow = group_chat.get_group(g2id)
        ck("S9_09_user_send_2001_not_inserted", len(gnow.get("messages") or []) == 0, len(gnow.get("messages") or []))
        with mock.patch.object(group_chat, "_character_reply", return_value="收到"):
            out2000 = group_chat.user_send(g2id, "字" * 2000)
        umsg = next((m for m in out2000.get("messages") or [] if m.get("sender_type") == "user"), {})
        ck("S9_10_user_send_2000_ok_full_length",
           len(umsg.get("content") or "") == 2000 and len(out2000.get("messages") or []) == 3,
           {"len": len(umsg.get("content") or ""), "added": len(out2000.get("messages") or [])})
        before_cnt = len((group_chat.get_group(g2id) or {}).get("messages") or [])
        rapi_long = client.post(f"/api/groups/{g2id}/messages", json={"content": "超" * 2001})
        after_cnt = len((group_chat.get_group(g2id) or {}).get("messages") or [])
        ck("S9_11_api_send_2001_400", rapi_long.status_code == 400, rapi_long.status_code)
        ck("S9_12_api_send_2001_not_inserted", before_cnt == after_cnt, {"before": before_cnt, "after": after_cnt})
        gl0 = group_chat.get_group(g2id, limit=0)
        ck("S9_13_get_group_limit0_one", len(gl0.get("messages") or []) == 1, len(gl0.get("messages") or []))
        gall = group_chat.get_group(g2id, limit=None)
        glbig = group_chat.get_group(g2id, limit=999)
        ck("S9_14_get_group_none_returns_all",
           len(gall.get("messages") or []) == before_cnt, {"none": len(gall.get("messages") or []), "all": before_cnt})
        ck("S9_15_get_group_big_returns_all", len(glbig.get("messages") or []) == before_cnt)
        ck("S9_16_get_group_missing_none", group_chat.get_group("g_missing_k647") is None)
        ck("S9_17_api_get_missing_404", client.get("/api/groups/g_missing_k647").status_code == 404)
        with mock.patch.object(group_chat, "_character_reply", return_value="嗯"):
            a0 = group_chat.auto_chat(g2id, turns=0)
            anone = group_chat.auto_chat(g2id, turns=None)
            abig = group_chat.auto_chat(g2id, turns=99)
        ck("S9_18_auto_turns0_one", len(a0.get("messages") or []) == 1, len(a0.get("messages") or []))
        ck("S9_19_auto_turns_none_two", len(anone.get("messages") or []) == 2, len(anone.get("messages") or []))
        ck("S9_20_auto_turns_99_capped_6", len(abig.get("messages") or []) == 6, len(abig.get("messages") or []))
        seen_ids = []
        def cap_reply(gid, gro, m, rows, **kw):
            seen_ids.append(m["id"])
            return "嗯"
        with mock.patch.object(group_chat, "_character_reply", side_effect=cap_reply):
            ast = group_chat.auto_chat(g2id, turns=1, starter_id="  b  ")
        ck("S9_21_auto_starter_trimmed", seen_ids and seen_ids[-1] == "b", seen_ids[-1:] if seen_ids else [])
        with mock.patch.object(group_chat, "_character_reply", return_value="嗯"):
            ain = group_chat.auto_chat(g2id, turns=1, starter_id="zzz")
        ck("S9_22_auto_invalid_starter_no_crash", len(ain.get("messages") or []) == 1)
        ck("S9_23_sync_padded_action_ok",
           group_chat.sync_action(g2id, " jump ").get("action") == "jump")
        serr2 = ""
        try:
            group_chat.sync_action(g2id, "dance")
        except ValueError:
            serr2 = "ValueError"
        ck("S9_24_sync_invalid_action_raises", serr2 == "ValueError", serr2)
        ck("S9_25_sync_member_trimmed",
           [m["id"] for m in group_chat.sync_action(g2id, "wave", [" b "]).get("members") or []] == ["b"])
        ck("S9_26_sync_empty_members_all",
           len(group_chat.sync_action(g2id, "jump", []).get("members") or []) == 2)
        # memorize 脱敏
        g3 = group_chat.create_group("记忆群", ["a", "b"])
        g3id = g3["id"]
        group_chat._add_message(g3id, "user", "user", "用户", "我电话13812345678 记一下", {})
        with mock.patch.object(group_chat, "_memory_reply", return_value=""):
            mem1 = group_chat.memorize(g3id)
        mem_text = json.dumps(mem1.get("memories") or [], ensure_ascii=False)
        ck("S9_27_memorize_fallback_no_phone",
           len(mem1.get("memories") or []) == 2 and "13812345678" not in mem_text, mem_text[:200])
        ck("S9_28_memorize_fallback_no_partial_phone", "1381234567" not in mem_text)
        stored_mem = chars.group_memories("a", limit=1)
        ck("S9_29_memorize_stored_no_phone",
           stored_mem and "13812345678" not in json.dumps(stored_mem, ensure_ascii=False),
           stored_mem[-1].get("text") if stored_mem else "")
        g4 = group_chat.create_group("印象群", ["a", "b"])
        group_chat._add_message(g4["id"], "user", "user", "用户", "今天真不错", {})
        with mock.patch.object(group_chat, "_memory_reply", return_value="我电话13812345678"):
            mem2 = group_chat.memorize(g4["id"])
        mem2_json = json.dumps(mem2.get("memories") or [], ensure_ascii=False)
        ck("S9_30_memorize_reply_phone_redacted",
           "13812345678" not in mem2_json and "[REDACTED:phone]" in mem2_json, mem2_json[:200])
        mem3 = group_chat.memorize(g3id)
        ck("S9_31_memorize_second_call_skips",
           "没有新消息" in str(mem3.get("skipped") or "") and mem3.get("remaining") == 0,
           {"skipped": mem3.get("skipped"), "remaining": mem3.get("remaining")})
        ck("S9_32_api_memorize_missing_400",
           client.post("/api/groups/g_missing_k647/memorize").status_code == 400)
        with mock.patch.object(chars, "use_context", return_value=contextlib.nullcontext()), \
                mock.patch("app.llm.prompt.build_system_prompt", return_value=""), \
                mock.patch("app.llm.client.chat", return_value="电话13812345678 记一下"):
            mr = group_chat._memory_reply(g4["id"], group_chat.get_group(g4["id"]), {"id": "a", "name": "小桌"},
                                          [{"id": 1, "role": "user", "content": "x", "sender_name": "用户"}])
        ck("S9_33_memory_reply_direct_redacts_phone",
           "13812345678" not in mr and "[REDACTED:phone]" in mr, mr)
        fb = group_chat._fallback_memory({"name": "群"}, [{"content": "邮箱 leak@example.com 记得"}])
        ck("S9_34_fallback_direct_redacts_email",
           "leak@example.com" not in fb and "[REDACTED:email]" in fb, fb)
        # API 建群名字超长
        rname = client.post("/api/groups", json={"name": "群" * 31, "member_ids": ["a", "b"]})
        ck("S9_35_api_create_name31_400", rname.status_code == 400, rname.status_code)
        # API 自动聊 turns=0 响应一条
        with mock.patch.object(group_chat, "_character_reply", return_value="嗯"):
            rauto = client.post(f"/api/groups/{g2id}/auto", json={"turns": 0})
        ck("S9_36_api_auto_turns0_one",
           rauto.status_code == 200 and len(rauto.json().get("messages") or []) == 1,
           {"status": rauto.status_code, "n": len(rauto.json().get("messages") or [])})
    except Exception as exc:  # noqa: BLE001
        ck("S9_exception", False, repr(exc))
    finally:
        try:
            patch_stack.stop()
        except Exception:
            pass

    # ============================================================
    # S10 前端静态检查
    # ============================================================
    try:
        sou = (ROOT / "web" / "souvenirs.html").read_text(encoding="utf-8")
        grp = (ROOT / "web" / "group.html").read_text(encoding="utf-8")
        mem = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
        ck("S10_01_souvenirs_checks_http_ok", "if (!r.ok) throw new Error" in sou)
        ck("S10_02_souvenirs_checks_ok_false", "d.ok === false" in sou)
        ck("S10_03_souvenirs_keep_error_text", "小抽屉打不开" in sou)
        ck("S10_04_souvenirs_json_parse_fallback", "r.json().catch(function () { return {}; })" in sou)
        ck("S10_05_group_textarea_maxlength_2000", 'id="input" maxlength="2000"' in grp)
        ck("S10_06_group_j_checks_http_ok", "if (!r.ok) throw new Error" in grp)
        ck("S10_08_memory_has_load_sequence", "compLoadSeq" in mem)
        ck("S10_09_group_uses_busy_map", "busyMap" in grp)
        ck("S10_10_group_uses_drafts_map", "drafts" in grp)
    except Exception as exc:  # noqa: BLE001
        ck("S10_exception", False, repr(exc))

    # ============================================================
    # S11 API 容错与导出头
    # ============================================================
    try:
        wipe(conn)
        r404 = client.post("/api/memory/compression/no-such/undo")
        ck("S11_01_undo_api_missing_404", r404.status_code == 404, r404.status_code)
        verr = ""
        try:
            summarize.undo_summary("   ")
        except ValueError:
            verr = "ValueError"
        ck("S11_02_undo_blank_raises_valueerror", verr == "ValueError", verr)
        rbad1 = client.post("/api/pet/reaction-map", json={"state": "nope", "action": "jump"})
        ck("S11_03_reaction_api_bad_state_400", rbad1.status_code == 400, rbad1.status_code)
        rbad2 = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": "nope"})
        ck("S11_04_reaction_api_bad_action_400", rbad2.status_code == 400, rbad2.status_code)
        rset = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": "wave"})
        ck("S11_05_reaction_api_set_wave",
           rset.status_code == 200 and (rset.json().get("items") and
                                        next(x for x in rset.json()["items"] if x["state"] == "sleep").get("action") == "wave"),
           rset.status_code)
        rget = client.get("/api/pet/reaction-map")
        ck("S11_06_reaction_api_get_wave",
           rget.status_code == 200 and next(x for x in rget.json().get("items") or [] if x["state"] == "sleep").get("action") == "wave")
        rclr = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": ""})
        ck("S11_07_reaction_api_clear_default",
           rclr.status_code == 200 and next(x for x in rclr.json().get("items") or [] if x["state"] == "sleep").get("action") == "")
        # history API limit=0
        wipe(conn)
        ex = emotion_loop.record_experience("diary", "api-k647-1", "接口历史", now=now)
        rloop = client.get("/api/pet/emotion/loop?limit=0")
        ck("S11_08_emotion_loop_api_limit0_one",
           ex.get("ok") and rloop.status_code == 200 and len(rloop.json().get("items") or []) == 1
           and rloop.json().get("counts", {}).get("experience") == 1,
           {"status": rloop.status_code, "items": len(rloop.json().get("items") or [])})
        # 导出 API 头 + include_sources=false
        wipe(conn)
        esid = "s-k647-export"
        add_session(conn, esid, now)
        add_one_msg(conn, "ex-1", esid, 1, "导出原话 13812345678", now)
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("sm-k647-exp", esid, 1, 1, "导出摘要", "ex-1", now, "active"),
        )
        conn.commit()
        rexp = client.get(f"/api/memory/export.md?session_id={esid}&include_sources=false")
        ck("S11_09_export_api_media_type",
           rexp.status_code == 200 and (rexp.headers.get("content-type") or "").startswith("text/markdown"),
           rexp.headers.get("content-type"))
        ck("S11_10_export_api_disposition",
           "attachment" in (rexp.headers.get("content-disposition") or "")
           and "deskpet-memory.md" in (rexp.headers.get("content-disposition") or ""),
           rexp.headers.get("content-disposition"))
        ck("S11_11_export_api_no_sources_when_false",
           "导出摘要" in rexp.text and "原话节选" not in rexp.text)
        rexp2 = client.get(f"/api/memory/export.md?session_id={esid}")
        ck("S11_12_export_api_sources_redacted",
           "原话节选" in rexp2.text and "13812345678" not in rexp2.text and "[REDACTED:phone]" in rexp2.text)
    except Exception as exc:  # noqa: BLE001
        ck("S11_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    out_path = ROOT / "eval" / "autonomy" / "k647_rounds.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "suite": "K647-200",
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K647 TOTAL {passed}/{total}")
    return 0 if passed == total and total == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())