# -*- coding: utf-8 -*-
"""K646 连续 20 轮审计机器验收（K640 五项功能及关联边界）。

20 条检查对应 20 轮审计修复，修复前预期全部失败（基线），修复后预期 20/20 通过：
R01 compress(message_ids=[]) 空选择被当成“压默认一批”
R02 undo_summary 能把已失效/待重建摘要改成已撤销，且检查在锁外
R03 默认会话解析会选到 qq-/feishu- 通道会话，记忆页/导出看错会话
R04 Markdown 导出对日记、纪念品、历史摘要正文不做隐私脱敏
R05 记忆页 j() 不检查 HTTP 状态，500 被显示成“0 条/还没有摘要”；预览失败不清按钮
R06 记忆页并发加载无序号保护，旧响应会覆盖新预览/新列表
R07 record_experience 插入失败时情绪已经被应用（写失败但情绪变了）
R08 submit_feedback 插入失败时情绪与情节权重已经被应用
R09 effect_json 按字符硬截断产生非法 JSON，历史里效果丢失
R10 /api/activity 自动兜底与 /api/activity/pick 会打断进行中的出行/顶掉刚回来提示
R11 90 分钟短途出行在日记素材与自经历里被写成“待了大半天”
R12 souvenirs._day_from_ts(0) 返回 1970-01-01，阻断老行按 now 回填
R13 /api/presence/action 在 speaking=true 时仍被出行覆盖，说话状态丢失
R14 reaction_map.apply_to_decision 重复调用会覆盖 default_id、重复追加 why
R15 group_chat._add_message 给不存在的群仍插入孤儿消息
R16 group_chat.memorize 生成期间群被删仍把群聊印象写进角色记忆
R17 群聊页全局 busy：A 群请求挂起时切到 B 群，B 群输入/按钮全被锁死
R18 群聊页新建群成功不清 replyTo，引用旧群消息发到新群报 400
R19 群聊页删群请求返回后无条件清空当前群/错误 toast 串到新群
R20 群聊页切群/旧群发送失败丢失草稿，切回原群输入框为空

运行：python -X utf8 scripts/test_k646_rounds.py
输出：eval/autonomy/k646_rounds.json
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k646-test-"))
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
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:280] if detail != "" else ""), flush=True)


def wipe(conn) -> None:
    for t in (
        "activity_log", "souvenirs", "messages", "summaries", "episodes",
        "emotion_feedback", "emotion_experiences", "affect_state", "affect_events",
        "moments", "messages_fts", "diaries", "user_profile", "sessions",
        "chat_groups", "group_messages", "action_state_stats",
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


class FlakyConn:
    def __init__(self, real, needle: str):
        self._real = real
        self._needle = needle

    def execute(self, sql, params=()):
        if self._needle in str(sql):
            raise sqlite3.OperationalError("disk I/O error")
        return self._real.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._real, name)


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db, settings_store
    from app.memory import summarize, activity
    from app.persona import emotion_loop
    from app.core import souvenirs, reaction_map, group_chat, characters as chars
    from app.api import activity as activity_api
    import app.main as main_mod

    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45006))
    now = int(time.time() * 1000)

    # 预热懒表
    try:
        emotion_loop._conn()
        souvenirs._conn()
        reaction_map._conn()
        group_chat._conn()
        activity.ensure()
    except Exception:
        pass
    settings_store.set("memory.redact_pii", "1")
    html_mem = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
    html_grp = (ROOT / "web" / "group.html").read_text(encoding="utf-8")

    # ---------- R01 空 message_ids 不应触发默认批量压缩 ----------
    try:
        wipe(conn)
        sid = "s-k646-r01"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 5, "emp")
        err = ""
        rec = None
        try:
            rec = summarize.compress(sid, message_ids=[], use_llm=False, now=now)
        except ValueError as exc:
            err = str(exc)
        cnt = conn.execute("SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)).fetchone()["c"]
        ck("R01_empty_selection_does_not_compress_batch",
           bool(err) and rec is None and cnt == 0,
           {"err": err, "rec": bool(rec), "summaries": cnt})
    except Exception as exc:  # noqa: BLE001
        ck("R01_exception", False, repr(exc))

    # ---------- R02 非 active 摘要不允许撤销 ----------
    try:
        wipe(conn)
        sid = "s-k646-r02"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 4, "un")
        for suf, st in (("dp", "deprecated"), ("nr", "needs_rebuild"), ("ac", "active")):
            conn.execute(
                "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"sum-r02-{suf}", sid, 1, 2, f"摘要-{st}", "un1,un2", now, st),
            )
        conn.commit()
        errs = {}
        for suf in ("dp", "nr"):
            try:
                summarize.undo_summary(f"sum-r02-{suf}")
            except Exception as exc:  # noqa: BLE001
                errs[suf] = type(exc).__name__ + ":" + str(exc)
        st_dp = conn.execute("SELECT status FROM summaries WHERE id='sum-r02-dp'").fetchone()["status"]
        st_nr = conn.execute("SELECT status FROM summaries WHERE id='sum-r02-nr'").fetchone()["status"]
        ok_ac = summarize.undo_summary("sum-r02-ac")
        ok_ac2 = summarize.undo_summary("sum-r02-ac")
        r = client.post("/api/memory/compression/sum-r02-dp/undo", json={})
        ck("R02_only_active_summary_can_be_undone",
           "dp" in errs and "nr" in errs and st_dp == "deprecated" and st_nr == "needs_rebuild"
           and ok_ac.get("status") == "reverted" and ok_ac.get("duplicate") is False
           and ok_ac2.get("duplicate") is True and r.status_code == 400,
           {"errs": errs, "dp": st_dp, "nr": st_nr, "ac": ok_ac.get("status"),
            "dup2": ok_ac2.get("duplicate"), "api_status": r.status_code})
    except Exception as exc:  # noqa: BLE001
        ck("R02_exception", False, repr(exc))

    # ---------- R03 默认会话排除通道会话 ----------
    try:
        wipe(conn)
        s_owner, s_ch = "s-k646-owner", "feishu-k646-group"
        add_session(conn, s_owner, now - 1000)
        add_session(conn, s_ch, now)
        add_msgs(conn, s_owner, 3, "own", ts=now - 5000)
        add_msgs(conn, s_ch, 3, "chn", ts=now)
        pv = summarize.preview("")
        md = summarize.export_markdown("", include_sources=False)
        ck("R03_default_session_skips_channel_sessions",
           pv.get("session_id") == s_owner and f"会话：`{s_owner}`" in md and s_ch not in md,
           {"pv_sid": pv.get("session_id"), "md_has_owner": f"会话：`{s_owner}`" in md,
            "md_has_channel": s_ch in md})
    except Exception as exc:  # noqa: BLE001
        ck("R03_exception", False, repr(exc))

    # ---------- R04 导出隐私脱敏 ----------
    try:
        wipe(conn)
        sid = "s-k646-r04"
        add_session(conn, sid, now)
        conn.execute(
            "INSERT INTO diaries(session_id, day, title, title_src, text, model, source_ids, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (sid, "2026-12-21", "日记标题 13800138000", "rule",
             "今天联系了 test.user@example.com，密钥 sk-abcdefghijklmnop。", "rule", "", now),
        )
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("sum-r04", sid, 1, 2, "- 旧摘要里出现 token=supersecrettoken123", "", now, "active"),
        )
        conn.execute(
            "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
            ("sv-r04", "trip-r04", "旧车票", "湖边 13900139000", "联系人邮箱 leak@example.com。", "2026-12-21", now),
        )
        conn.commit()
        md = summarize.export_markdown(sid, include_sources=False)
        raw_hits = [x for x in ("13800138000", "test.user@example.com", "sk-abcdefghijklmnop",
                                "supersecrettoken123", "13900139000", "leak@example.com") if x in md]
        ck("R04_export_redacts_diary_souvenir_and_summary",
           not raw_hits and "[REDACTED:" in md,
           {"raw_hits": raw_hits, "redacted_hits": md.count("[REDACTED:")})
    except Exception as exc:  # noqa: BLE001
        ck("R04_exception", False, repr(exc))

    # ---------- R05 记忆页 HTTP 错误分支 + 失败清按钮 ----------
    try:
        m_j = re.search(r"function j\(u\).*?\n\s*function esc", html_mem, re.S)
        j_block = m_j.group(0) if m_j else ""
        fail_fn = "function compPreviewFailed" in html_mem
        fail_calls = html_mem.count("compPreviewFailed(") >= 3
        reset_disabled = bool(re.search(r"compPreviewFailed[\s\S]{0,420}compApplyBtn'\)\.disabled\s*=\s*true", html_mem))
        ck("R05_memory_http_errors_and_failed_preview_reset",
           "if (!r.ok) throw new Error" in j_block and fail_fn and fail_calls and reset_disabled,
           {"j_checks_ok": "if (!r.ok) throw new Error" in j_block, "fail_fn": fail_fn,
            "fail_calls": fail_calls, "reset_disabled": reset_disabled})
    except Exception as exc:  # noqa: BLE001
        ck("R05_exception", False, repr(exc))

    # ---------- R06 记忆页并发加载序号保护 ----------
    try:
        ck("R06_memory_compression_load_sequence",
           "compLoadSeq" in html_mem and html_mem.count("seq !== compLoadSeq") >= 4,
           {"has_seq": "compLoadSeq" in html_mem, "guards": html_mem.count("seq !== compLoadSeq")})
    except Exception as exc:  # noqa: BLE001
        ck("R06_exception", False, repr(exc))

    # ---------- R07 经历写入失败不改情绪 ----------
    try:
        wipe(conn)
        with mock.patch.object(emotion_loop, "_conn", return_value=FlakyConn(conn, "INSERT INTO emotion_experiences")):
            out = emotion_loop.record_experience("diary", "r07-fail", "写库失败经历", intensity=0.5, now=now)
        row = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE ref_id='r07-fail'").fetchone()["c"]
        ev = conn.execute("SELECT COUNT(*) c FROM affect_events").fetchone()["c"]
        ck("R07_experience_insert_failure_leaves_affect_unchanged",
           out.get("ok") is False and row == 0 and ev == 0,
           {"out": out, "rows": row, "affect_events": ev})
    except Exception as exc:  # noqa: BLE001
        ck("R07_exception", False, repr(exc))

    # ---------- R08 反馈写入失败不改情绪/情节 ----------
    try:
        wipe(conn)
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-r08", "s-r08", "小桌", now, "反馈关联情节", json.dumps(["r08-msg"]), 0.5, 0.6, "active", now),
        )
        conn.commit()
        err = ""
        with mock.patch.object(emotion_loop, "_conn", return_value=FlakyConn(conn, "INSERT INTO emotion_feedback")):
            try:
                emotion_loop.submit_feedback("up", session_id="s-r08", message_id="r08-msg", now=now)
            except Exception as exc:  # noqa: BLE001
                err = type(exc).__name__
        ep = conn.execute("SELECT salience, confidence FROM episodes WHERE id='ep-r08'").fetchone()
        ev = conn.execute("SELECT COUNT(*) c FROM affect_events").fetchone()["c"]
        fb = conn.execute("SELECT COUNT(*) c FROM emotion_feedback").fetchone()["c"]
        ck("R08_feedback_insert_failure_leaves_affect_and_episode_unchanged",
           bool(err) and abs(float(ep["salience"]) - 0.5) < 1e-6 and abs(float(ep["confidence"]) - 0.6) < 1e-6
           and ev == 0 and fb == 0,
           {"err": err, "salience": ep["salience"], "confidence": ep["confidence"],
            "affect_events": ev, "feedback": fb})
    except Exception as exc:  # noqa: BLE001
        ck("R08_exception", False, repr(exc))

    # ---------- R09 effect_json 截断后仍是合法 JSON ----------
    try:
        wipe(conn)
        big = {"applied": True, "event_id": "evt-big", "blob": "x" * 9000}
        with mock.patch.object(emotion_loop, "_apply", return_value=big):
            out_e = emotion_loop.record_experience("diary", "r09-big", "大效果", intensity=0.4, now=now)
            out_f = emotion_loop.submit_feedback("up", session_id="s-r09", message_id="r09-msg", now=now)
        erow = conn.execute("SELECT effect_json FROM emotion_experiences WHERE ref_id='r09-big'").fetchone()
        frow = conn.execute("SELECT effect_json FROM emotion_feedback WHERE message_id='r09-msg'").fetchone()
        e_ok = f_ok = False
        e_obj = f_obj = {}
        try:
            e_obj = json.loads(erow["effect_json"])
            e_ok = isinstance(e_obj, dict) and e_obj.get("truncated") is True
        except Exception:
            pass
        try:
            f_obj = json.loads(frow["effect_json"])
            f_ok = isinstance(f_obj, dict) and f_obj.get("truncated") is True
        except Exception:
            pass
        ck("R09_effect_json_stays_valid_when_trimmed",
           out_e.get("ok") and out_f.get("ok") and e_ok and f_ok
           and len(erow["effect_json"]) <= 4000 and len(frow["effect_json"]) <= 8000,
           {"e_len": len(erow["effect_json"]), "e_ok": e_ok, "f_len": len(frow["effect_json"]), "f_ok": f_ok})
    except Exception as exc:  # noqa: BLE001
        ck("R09_exception", False, repr(exc))

    # ---------- R10 活动接口不打断出行 ----------
    try:
        wipe(conn)
        travel = {"kind": "travel", "label": "出门半天", "title": "巢湖边", "detail": "刚出门。",
                  "away_minutes": 10, "duration_min": 240}
        returned = {"kind": "desk", "label": "桌前", "title": "", "detail": "从巢湖边回来了，带回来一个松果。",
                    "returned": True, "away_minutes": 0, "duration_min": 0}
        spy = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value=travel), \
                mock.patch.object(activity, "pick_idle", spy):
            r_travel = client.get("/api/activity")
            r_pick = client.post("/api/activity/pick")
        travel_calls = spy.call_count
        spy2 = mock.Mock(return_value={})
        with mock.patch.object(activity, "current", return_value=returned), \
                mock.patch.object(activity, "pick_idle", spy2):
            r_back = client.get("/api/activity")
        ck("R10_activity_endpoints_do_not_interrupt_travel_or_return_note",
           r_travel.status_code == 200 and travel_calls == 0
           and r_back.status_code == 200 and spy2.call_count == 0
           and r_pick.status_code == 200 and r_pick.json().get("ok") is False,
           {"travel_pick_calls": travel_calls, "back_pick_calls": spy2.call_count,
            "pick_resp": r_pick.json() if r_pick.status_code == 200 else r_pick.status_code})
    except Exception as exc:  # noqa: BLE001
        ck("R10_exception", False, repr(exc))

    # ---------- R11 短途出行文案不写“大半天” ----------
    try:
        wipe(conn)
        day = activity._today()
        short_rec = activity.record("", "travel", title="附近的公园",
                                    detail="傍晚出门，没走远，就在附近的附近的公园转了转。沿湖走了一圈。",
                                    source="local_short", duration_min=90)
        long_rec = activity.record("", "travel", title="逍遥津",
                                   detail="十点出门，去了逍遥津，打算在那边待大半天。划船。",
                                   source="local", duration_min=240)
        activity._commit_self_memory("", short_rec)
        activity._commit_self_memory("", long_rec)
        short_ep = conn.execute(
            "SELECT what FROM episodes WHERE who='self_activity' AND source_ids=?", (short_rec["id"],)
        ).fetchone()
        long_ep = conn.execute(
            "SELECT what FROM episodes WHERE who='self_activity' AND source_ids=?", (long_rec["id"],)
        ).fetchone()
        mat = activity.material_for_diary(day)
        short_line = next((x for x in mat if "附近的公园" in x), "")
        long_line = next((x for x in mat if "逍遥津" in x), "")
        ck("R11_short_trip_wording_not_half_day",
           short_ep and "大半天" not in short_ep["what"] and "转了一圈" in short_ep["what"]
           and "大半天" not in short_line and "转了一圈" in short_line
           and long_ep and "大半天" in long_ep["what"] and "大半天" in long_line,
           {"short_ep": short_ep["what"] if short_ep else "", "short_line": short_line,
            "long_ep": long_ep["what"] if long_ep else "", "long_line": long_line})
    except Exception as exc:  # noqa: BLE001
        ck("R11_exception", False, repr(exc))

    # ---------- R12 _day_from_ts(0) 不用 1970 阻断回填 ----------
    try:
        wipe(conn)
        d0 = souvenirs._day_from_ts(0)
        dn = souvenirs._day_from_ts(None)
        conn.execute(
            "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
            ("sv-r12", "trip-r12", "旧书签", "老街", "有点旧。", "", 0),
        )
        conn.commit()
        fix_dt = datetime.datetime(2026, 12, 21, 12, 0, tzinfo=TZ)
        fix_ms = int(fix_dt.timestamp() * 1000)
        out = souvenirs.settle_trip({"id": "trip-r12", "title": "老街"}, now=fix_ms)
        row = conn.execute("SELECT day FROM souvenirs WHERE id='sv-r12'").fetchone()
        ck("R12_zero_timestamp_not_1970_blocks_backfill",
           d0 == "" and dn == "" and out.get("day") == "2026-12-21"
           and row and row["day"] == "2026-12-21",
           {"day0": d0, "day_none": dn, "out_day": out.get("day"), "row_day": row["day"] if row else None})
    except Exception as exc:  # noqa: BLE001
        ck("R12_exception", False, repr(exc))

    # ---------- R13 speaking=true 优先于出行映射 ----------
    try:
        wipe(conn)
        reaction_map.set_mapping("travel", "")
        fake_travel = {"kind": "travel", "label": "出门半天", "title": "巢湖边",
                       "detail": "出门在外。", "away_minutes": 30, "duration_min": 240}
        with mock.patch.object(activity, "current", return_value=fake_travel):
            r = client.get("/api/presence/action?speaking=true")
        d = r.json()
        ck("R13_speaking_takes_priority_over_travel_override",
           r.status_code == 200 and d.get("state") == "speaking" and d.get("id") == "bubble",
           {k: d.get(k) for k in ("id", "state", "default_id", "overridden")})
    except Exception as exc:  # noqa: BLE001
        ck("R13_exception", False, repr(exc))

    # ---------- R14 apply_to_decision 幂等 ----------
    try:
        wipe(conn)
        reaction_map.set_mapping("travel", "wave")
        base_info = {"id": "travel", "name": "出门半天", "state": "travel", "why": "出门在外"}
        d1 = reaction_map.apply_to_decision(base_info)
        d2 = reaction_map.apply_to_decision(d1)
        reaction_map.set_mapping("travel", "")
        ck("R14_apply_to_decision_is_idempotent",
           d2.get("id") == "wave" and d2.get("default_id") == "travel"
           and d2.get("overridden") is True and (d2.get("why") or "").count("按你的映射改成") == 1,
           {"d1": {k: d1.get(k) for k in ("id", "default_id", "why")},
            "d2": {k: d2.get(k) for k in ("id", "default_id", "why")}})
    except Exception as exc:  # noqa: BLE001
        try:
            reaction_map.set_mapping("travel", "")
        except Exception:
            pass
        ck("R14_exception", False, repr(exc))

    # ---------- R15 不存在的群不能落孤儿消息 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k646_missing"
        gconn.execute("DELETE FROM group_messages WHERE group_id=?", (gid,))
        gconn.commit()
        err = ""
        msg = None
        try:
            msg = group_chat._add_message(gid, "user", "user", "用户", "孤儿消息")
        except ValueError as exc:
            err = str(exc)
        cnt = gconn.execute("SELECT COUNT(*) c FROM group_messages WHERE group_id=?", (gid,)).fetchone()["c"]
        ck("R15_add_message_rejects_missing_group_without_orphan",
           bool(err) and msg is None and cnt == 0,
           {"err": err, "msg": bool(msg), "orphans": cnt})
    except Exception as exc:  # noqa: BLE001
        ck("R15_exception", False, repr(exc))

    # ---------- R16 memorize 期间群被删不写角色记忆 ----------
    try:
        wipe(conn)
        gconn = group_chat._conn()
        gid = "g_k646_memdel"
        gconn.execute(
            "INSERT INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
            (gid, "K646 删群竞态", json.dumps(["k646mem_a", "k646mem_b"]), now, now),
        )
        gconn.commit()
        group_chat._add_message(gid, "user", "user", "用户", "群聊测试消息")
        fake_map = {
            "k646mem_a": {"id": "k646mem_a", "name": "甲", "aliases": [], "avatar_url": ""},
            "k646mem_b": {"id": "k646mem_b", "name": "乙", "aliases": [], "avatar_url": ""},
        }
        before = len(chars.group_memories("k646mem_a", limit=0)), len(chars.group_memories("k646mem_b", limit=0))

        def delete_midway(gid_, gro_, member_, msgs_):
            group_chat.delete_group(gid_)
            return "群都删了还写印象"

        err = ""
        out = None
        with mock.patch.object(group_chat, "_char_map", return_value=fake_map), \
                mock.patch.object(group_chat, "_memory_reply", side_effect=delete_midway):
            try:
                out = group_chat.memorize(gid)
            except ValueError as exc:
                err = str(exc)
        after = len(chars.group_memories("k646mem_a", limit=0)), len(chars.group_memories("k646mem_b", limit=0))
        ck("R16_memorize_does_not_write_after_group_deleted",
           bool(err) and "不存在" in err and out is None and after == before,
           {"err": err, "out": bool(out), "before": before, "after": after})
    except Exception as exc:  # noqa: BLE001
        ck("R16_exception", False, repr(exc))

    # ---------- R17 群聊页按群独立 busy ----------
    try:
        no_old_busy = re.search(r"state\.busy\b", html_grp) is None
        ck("R17_group_page_per_group_busy",
           "busyMap" in html_grp and no_old_busy and "busyMap[gid]" in html_grp,
           {"busyMap": "busyMap" in html_grp, "old_busy_ref": not no_old_busy})
    except Exception as exc:  # noqa: BLE001
        ck("R17_exception", False, repr(exc))

    # ---------- R18 新建群重置 replyTo ----------
    try:
        m = re.search(r"function createGroup\(\)[\s\S]*?function delGroup\(\)", html_grp)
        seg = m.group(0) if m else ""
        ck("R18_create_group_resets_reply_to",
           "state.replyTo = null" in seg,
           {"create_has_reply_reset": "state.replyTo = null" in seg})
    except Exception as exc:  # noqa: BLE001
        ck("R18_exception", False, repr(exc))

    # ---------- R19 删群回调不劫持当前群 ----------
    try:
        m = re.search(r"function delGroup\(\)[\s\S]*?\n  \}\n  \$", html_grp)
        seg = m.group(0) if m else html_grp.split("function delGroup()", 1)[-1][:2600]
        ck("R19_del_group_response_guards_current_group",
           "sameGroup(gid)" in seg and "deletingGid" in html_grp,
           {"same_group_guard": "sameGroup(gid)" in seg, "deleting_gid": "deletingGid" in html_grp})
    except Exception as exc:  # noqa: BLE001
        ck("R19_exception", False, repr(exc))

    # ---------- R20 群聊页按群保存草稿 ----------
    try:
        ck("R20_group_page_per_group_drafts",
           "drafts" in html_grp and "state.drafts[gid]" in html_grp and "addEventListener('input'" in html_grp,
           {"drafts": "drafts" in html_grp, "set_draft": "state.drafts[gid]" in html_grp,
            "input_listener": "addEventListener('input'" in html_grp})
    except Exception as exc:  # noqa: BLE001
        ck("R20_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_name = "k646_rounds.json" if passed == 20 else "k646_baseline.json"
    out_path = out_dir / out_name
    out_path.write_text(json.dumps({
        "suite": "k646_rounds", "passed": passed, "failed": failed, "total": 20,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK646_RESULT {passed}/20 passed, {failed} failed -> {out_path.name}", flush=True)
    return 0 if passed == 20 else 1


if __name__ == "__main__":
    raise SystemExit(main())