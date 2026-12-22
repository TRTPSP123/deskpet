# -*- coding: utf-8 -*-
"""K645 连续 20 轮审计机器验收（K640 五项功能及关联边界）。

20 条检查对应 20 轮审计修复，修复前预期全部失败（基线），修复后预期 20/20 通过：
R01 软删除原话仍从压缩「原话回看 / 摘要预览 / Markdown 导出」泄露
R02 待重建/已失效摘要被页面与导出标成「生效中」
R03 并发手动压缩同一批原话会生成两条重复摘要
R04 压缩接口异常返回 200 ok=false，页面当成成功/空列表
R05 待压缩 >30 条时「其余 N 条下一批」文案误导
R06 保留原话超过 30 条时只列前 30 条却没有任何提示
R07 已失效/非 active 的高显著度情节仍把原话永久排除在压缩外
R08 record_experience 存未夹紧/非法的 intensity（9 存成 9，传字符串直接崩）
R09 情绪反馈/经历的 now 未透传给 affect 与情节权重更新
R10 纪念品缺少 day 兜底，老行 day 为空也不回填
R11 出行结算纪念品/朋友圈/经历时仍用真实时钟而非出行结束时间
R12 跨午夜出行丢失：今天查不到昨天的出行，纪念品不结算
R13 聊天/睡觉期间出行到期不结算纪念品
R14 刚出门不到 1 分钟状态栏显示「已经走了0分钟」
R15 /api/presence/action 不识别出行状态（travel 映射不生效）
R16 sync_action 成员 id 不 trim，纯空白列表退化成全群动作
R17 群聊切群后旧请求回来仍重绘当前群并把阅读位置拽到底、错误 toast 串群
R18 record_trigger 首次调用（last_at=0）或时钟回拨时触发次数不增加
R19 Markdown 导出静默截断（情节 120 条、纪念品 60 条上限）
R20 record_experience 非唯一冲突的数据库错误也谎报 duplicate=True

运行：python -X utf8 scripts/test_k645_rounds.py
输出：eval/autonomy/k645_rounds.json
"""
from __future__ import annotations

import datetime
import json
import math
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k645-test-"))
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
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:260] if detail != "" else ""), flush=True)


def wipe(conn) -> None:
    with mock.patch("app.db._lock", threading.RLock()):
        for t in (
            "activity_log", "souvenirs", "messages", "summaries", "episodes",
            "emotion_feedback", "emotion_experiences", "affect_state", "affect_events",
            "moments", "messages_fts", "diaries", "user_profile",
        ):
            try:
                conn.execute(f"DELETE FROM {t}")
            except Exception:
                pass
        conn.commit()


def add_session(conn, sid: str, now: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)",
        (sid, now, now),
    )


def add_msgs(conn, sid: str, n: int, prefix: str, content_fn=None, ts: int | None = None) -> list[str]:
    ids = []
    base = int(ts if ts is not None else time.time() * 1000) - n
    for i in range(1, n + 1):
        mid = f"{prefix}{i}"
        ids.append(mid)
        text = content_fn(i) if content_fn else f"{prefix} 第{i}句普通聊天原话"
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
            (mid, sid, i, "user" if i % 2 else "assistant", text, base + i, "normal"),
        )
    conn.commit()
    return ids


def insert_trip(conn, tid: str, day: str, start_ms: int, duration: int, title: str, detail: str = "随便走走",
                feeling: str = "还行") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO activity_log(id, session_id, day, time, kind, title, detail, feeling, "
        "source, duration_min, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (tid, "", day, start_ms, "travel", title, detail, feeling, "local", duration, start_ms),
    )
    conn.commit()


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db
    from app.memory import summarize, activity, deletion
    from app.persona import emotion_loop
    from app.core import souvenirs, reaction_map, group_chat
    import app.main as main_mod

    dbr = db.get_root_conn() if hasattr(db, "get_root_conn") else None
    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45005))
    now = int(time.time() * 1000)

    # 预热懒表（emotion/souvenirs/reaction_stats/groups）
    try:
        emotion_loop._conn()
        souvenirs._conn()
        reaction_map._conn()
        group_chat._conn()
        activity.ensure()
    except Exception:
        pass
    html_mem = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
    html_grp = (ROOT / "web" / "group.html").read_text(encoding="utf-8")

    # ---------- R01 软删原话泄露 ----------
    try:
        wipe(conn)
        sid = "s-k645-r01"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 5, "lk", lambda i: ("只有我知道的隐私句子" if i == 2 else f"正常原话第{i}句"))
        rec = summarize.compress(sid, use_llm=False)
        sum_id = rec["id"]
        deletion.confirm_delete(sid, ["lk2"], hard=False)
        src = summarize.sources(sum_id)
        it2 = next((x for x in src.get("items") or [] if x.get("id") == "lk2"), {})
        lc = summarize.list_compressions(sid)
        prev_text = json.dumps((lc.get("items") or [{}])[0].get("source_previews") or [], ensure_ascii=False)
        md = summarize.export_markdown(sid, include_sources=True)
        # 摘要是删除前生成的，正文可能仍带片段；这里核对「原话回看 / 摘要预览 / 导出原话节选」三个入口
        md_quote_leak = ("小桌：只有我知道" in md) or ("你：只有我知道" in md)
        ck("R01_deleted_source_not_leaked",
           it2.get("status") == "deleted" and "只有我知道" not in (it2.get("content") or "")
           and "只有我知道" not in prev_text and not md_quote_leak,
           {"src_status": it2.get("status"), "src_content": (it2.get("content") or "")[:30],
            "preview_leak": "只有我知道" in prev_text, "md_quote_leak": md_quote_leak})
    except Exception as exc:  # noqa: BLE001
        ck("R01_exception", False, repr(exc))

    # ---------- R02 非 active 摘要状态文案 ----------
    try:
        wipe(conn)
        sid = "s-k645-r02"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 4, "st")
        for i, (suf, st) in enumerate((("nr", "needs_rebuild"), ("dp", "deprecated"), ("rv", "reverted"), ("ac", "active")), 1):
            conn.execute(
                "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at, status) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"sum-r02-{suf}", sid, i, i, f"摘要-{st}", f"st{i}", now + i, st),
            )
        conn.commit()
        lc = summarize.list_compressions(sid)
        by_id = {x["id"]: x for x in lc.get("items") or []}
        md = summarize.export_markdown(sid, include_sources=False)
        ck("R02_non_active_status_labels",
           by_id.get("sum-r02-nr", {}).get("status_label") == "待重建"
           and by_id.get("sum-r02-dp", {}).get("status_label") == "已失效"
           and by_id.get("sum-r02-rv", {}).get("status_label") == "已撤销"
           and by_id.get("sum-r02-ac", {}).get("status_label") == "生效中"
           and "待重建" in md and "已失效" in md and "status_label" in html_mem,
           {"labels": {k: v.get("status_label") for k, v in by_id.items()},
            "md_nr": "待重建" in md, "md_dp": "已失效" in md, "html": "status_label" in html_mem})
    except Exception as exc:  # noqa: BLE001
        ck("R02_exception", False, repr(exc))

    # ---------- R03 并发压缩重复摘要 ----------
    try:
        wipe(conn)
        sid = "s-k645-r03"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 6, "cc")
        orig_make = summarize._make_summary
        barrier = threading.Barrier(2)

        def slow_make(rows, use_llm=True):
            barrier.wait(timeout=8)
            return orig_make(rows, use_llm=False)

        outs, errs = [], []

        def worker():
            try:
                outs.append(summarize.compress(sid, use_llm=False))
            except Exception as e:  # noqa: BLE001
                errs.append(type(e).__name__ + ":" + str(e))

        with mock.patch.object(summarize, "_make_summary", side_effect=slow_make):
            ts = [threading.Thread(target=worker) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=15)
        cnt = db.get_conn().execute(
            "SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)
        ).fetchone()["c"]
        ck("R03_concurrent_compress_single_summary",
           len(outs) == 1 and len(errs) == 1 and "ValueError" in errs[0] and cnt == 1,
           {"ok": len(outs), "errs": errs, "summaries": cnt})
    except Exception as exc:  # noqa: BLE001
        ck("R03_exception", False, repr(exc))

    # ---------- R04 压缩异常处理 ----------
    try:
        wipe(conn)
        sid = "s-k645-r04"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 6, "er")
        with mock.patch.object(summarize, "compress", side_effect=RuntimeError("模拟磁盘故障")):
            r = client.post("/api/memory/compression/apply",
                            json={"session_id": sid, "message_ids": ["er1"], "use_llm": False})
        ck("R04_compress_error_not_fake_success",
           r.status_code == 500 and "压缩失败" in r.text and "模拟磁盘故障" in r.text
           and "d.ok === false" in html_mem and "读不到压缩记录" in html_mem,
           {"status": r.status_code, "body": r.text[:140],
            "html_okfalse": "d.ok === false" in html_mem})
    except Exception as exc:  # noqa: BLE001
        ck("R04_exception", False, repr(exc))

    # ---------- R05 待压缩 >30/80 文案 ----------
    try:
        wipe(conn)
        sid = "s-k645-r05"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 150, "pg")
        pv = summarize.preview(sid)
        note = pv.get("note") or ""
        ck("R05_pagination_wording_truthful",
           pv.get("pending_count") == 150 and pv.get("shown_count") == 30 and pv.get("more_count") == 120
           and "下一批" not in note and ("分批" in note or "刷新" in note)
           and "下一批" not in html_mem and "未列出" in html_mem
           and "more_count" in html_mem and "界面一次只列前" in html_mem and "当前列出前" in html_mem,
           {"pending": pv.get("pending_count"), "more": pv.get("more_count"), "note": note[:120],
            "html_old_wording": "下一批" in html_mem})
    except Exception as exc:  # noqa: BLE001
        ck("R05_exception", False, repr(exc))

    # ---------- R06 保留清单前 30 条提示 ----------
    try:
        wipe(conn)
        sid = "s-k645-r06"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 35, "kp")
        for i in range(1, 36):
            conn.execute(
                "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (f"ep-r06-{i}", sid, "小桌", now, f"重要的事{i}", json.dumps([f"kp{i}"]), 1.0, 0.8, "active", now),
            )
        conn.commit()
        pv = summarize.preview(sid)
        ck("R06_kept_list_cap_hint",
           pv.get("kept_count") == 35 and len(pv.get("kept") or []) == 30
           and pv.get("kept_shown_count") == 30
           and "这里只列前" in html_mem and "kept_shown_count" in html_mem,
           {"kept_count": pv.get("kept_count"), "kept_len": len(pv.get("kept") or []),
            "kept_shown": pv.get("kept_shown_count"), "html_hint": "这里只列前" in html_mem})
    except Exception as exc:  # noqa: BLE001
        ck("R06_exception", False, repr(exc))

    # ---------- R07 非 active 置顶情节不再钉住 ----------
    try:
        wipe(conn)
        sid = "s-k645-r07"
        add_session(conn, sid, now)
        add_msgs(conn, sid, 2, "pn")
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-r07-a", sid, "小桌", now, "还在的重要事", json.dumps(["pn1"]), 1.0, 0.8, "active", now),
        )
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-r07-d", sid, "小桌", now, "已经作废的重要事", json.dumps(["pn2"]), 1.0, 0.1, "deprecated", now),
        )
        conn.commit()
        pv = summarize.preview(sid)
        keep_ids = [x["id"] for x in pv.get("kept") or []]
        todo_ids = [x["id"] for x in pv.get("will_compress") or []]
        ck("R07_inactive_episode_not_pinned",
           keep_ids == ["pn1"] and todo_ids == ["pn2"] and pv.get("pending_count") == 1,
           {"keep": keep_ids, "todo": todo_ids, "pending": pv.get("pending_count")})
    except Exception as exc:  # noqa: BLE001
        ck("R07_exception", False, repr(exc))

    # ---------- R08 经历强度夹紧/容错 ----------
    try:
        wipe(conn)
        o1 = emotion_loop.record_experience("diary", "r08-high", "强度过高", intensity=9.0, now=now)
        row1 = conn.execute("SELECT intensity FROM emotion_experiences WHERE ref_id='r08-high'").fetchone()
        err2 = ""
        try:
            o2 = emotion_loop.record_experience("diary", "r08-bad", "强度不是数字", intensity="abc", now=now + 1)
        except Exception as e:  # noqa: BLE001
            o2, err2 = {}, repr(e)
        row2 = conn.execute("SELECT intensity FROM emotion_experiences WHERE ref_id='r08-bad'").fetchone()
        o3 = emotion_loop.record_experience("diary", "r08-nan", "强度NaN", intensity=float("nan"), now=now + 2)
        row3 = conn.execute("SELECT intensity FROM emotion_experiences WHERE ref_id='r08-nan'").fetchone()
        ck("R08_experience_intensity_clamped",
           bool(o1.get("ok")) and row1 and abs(float(row1["intensity"]) - 0.8) < 1e-6
           and not err2 and bool(o2.get("ok")) and row2 and abs(float(row2["intensity"]) - 0.35) < 1e-6
           and bool(o3.get("ok")) and row3 and abs(float(row3["intensity"]) - 0.35) < 1e-6,
           {"high": row1["intensity"] if row1 else None, "bad_err": err2,
            "bad": row2["intensity"] if row2 else None, "nan": row3["intensity"] if row3 else None})
    except Exception as exc:  # noqa: BLE001
        ck("R08_exception", False, repr(exc))

    # ---------- R09 now 透传到 affect / 情节 ----------
    try:
        wipe(conn)
        past = now - 3 * 24 * 3600 * 1000
        emotion_loop.record_experience("diary", "r09-exp", "按传入时间回写", intensity=0.4, now=past)
        st = conn.execute("SELECT updated_at FROM affect_state WHERE id='default'").fetchone()
        exp = conn.execute("SELECT created_at FROM emotion_experiences WHERE ref_id='r09-exp'").fetchone()
        ev = conn.execute(
            "SELECT created_at FROM affect_events WHERE source='experience' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at, last_accessed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-r09", "s-r09", "小桌", past, "反馈关联情节", json.dumps(["r09-msg"]), 0.5, 0.6, "active", past, 0),
        )
        conn.commit()
        fb_ts = past + 5000
        emotion_loop.submit_feedback("up", session_id="s-r09", message_id="r09-msg", now=fb_ts)
        ep = conn.execute("SELECT last_accessed_at FROM episodes WHERE id='ep-r09'").fetchone()
        st2 = conn.execute("SELECT updated_at FROM affect_state WHERE id='default'").fetchone()
        ck("R09_now_passed_to_affect_and_episodes",
           st and int(st["updated_at"]) == past and exp and int(exp["created_at"]) == past
           and ev and int(ev["created_at"]) == past
           and ep and int(ep["last_accessed_at"]) == fb_ts
           and st2 and int(st2["updated_at"]) == fb_ts,
           {"affect_updated_at": st["updated_at"] if st else None, "past": past,
            "exp": exp["created_at"] if exp else None, "ev": ev["created_at"] if ev else None,
            "ep_last": ep["last_accessed_at"] if ep else None, "fb_ts": fb_ts})
    except Exception as exc:  # noqa: BLE001
        ck("R09_exception", False, repr(exc))

    # ---------- R10 纪念品 day 兜底与老行回填 ----------
    try:
        wipe(conn)
        d_dt = datetime.datetime(2026, 12, 20, 10, 0, tzinfo=TZ)
        d_ms = int(d_dt.timestamp() * 1000)
        s1 = souvenirs.settle_trip({"id": "trip-r10a", "title": "逍遥津", "detail": "逛了一圈"}, now=d_ms)
        mat = souvenirs.material_for_diary("2026-12-20")
        conn.execute(
            "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
            ("old-r10b", "trip-r10b", "一枚旧书签", "老街", "有点旧。", "", d_ms - 86400000),
        )
        conn.commit()
        s2 = souvenirs.settle_trip({"id": "trip-r10b", "title": "老街", "day": "2026-12-19"}, now=d_ms)
        row2 = conn.execute("SELECT day FROM souvenirs WHERE trip_id='trip-r10b'").fetchone()
        ck("R10_souvenir_day_fallback_and_backfill",
           s1.get("day") == "2026-12-20" and any(s1.get("name") in x for x in mat)
           and s2.get("day") == "2026-12-19" and row2 and row2["day"] == "2026-12-19",
           {"day1": s1.get("day"), "mat": mat[:1], "day2": s2.get("day"), "row2": row2["day"] if row2 else None})
    except Exception as exc:  # noqa: BLE001
        ck("R10_exception", False, repr(exc))

    # ---------- R11 结算时间用出行结束时刻 ----------
    try:
        wipe(conn)
        day_dt = datetime.datetime.now(TZ).replace(hour=12, minute=0, second=0, microsecond=0)
        day_s = day_dt.strftime("%Y-%m-%d")
        start_dt = day_dt.replace(hour=10, minute=0)
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = start_ms + 90 * 60000
        insert_trip(conn, "trip-r11", day_s, start_ms, 90, "包公园")
        with mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur = activity.current("", now=day_dt)
        sv = conn.execute("SELECT created_at FROM souvenirs WHERE trip_id='trip-r11'").fetchone()
        mo = conn.execute("SELECT created_at FROM moments WHERE source_type='souvenir' ORDER BY id DESC LIMIT 1").fetchone()
        ex = conn.execute("SELECT created_at FROM emotion_experiences WHERE kind='souvenir' ORDER BY created_at DESC LIMIT 1").fetchone()
        ck("R11_settle_uses_trip_end_time",
           cur.get("kind") == "desk" and sv and int(sv["created_at"]) == end_ms
           and mo and int(mo["created_at"]) == end_ms and ex and int(ex["created_at"]) == end_ms,
           {"kind": cur.get("kind"), "sv": sv["created_at"] if sv else None,
            "mo": mo["created_at"] if mo else None, "ex": ex["created_at"] if ex else None, "end_ms": end_ms})
    except Exception as exc:  # noqa: BLE001
        ck("R11_exception", False, repr(exc))

    # ---------- R12 跨午夜出行 ----------
    try:
        wipe(conn)
        today = datetime.datetime.now(TZ).date()
        yday = today - datetime.timedelta(days=1)
        y_s = yday.strftime("%Y-%m-%d")
        start_dt = datetime.datetime(yday.year, yday.month, yday.day, 23, 0, tzinfo=TZ)
        start_ms = int(start_dt.timestamp() * 1000)
        now1 = datetime.datetime(today.year, today.month, today.day, 7, 30, tzinfo=TZ)
        insert_trip(conn, "trip-r12", y_s, start_ms, 600, "夜游湖边", detail="看夜景")
        with mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur1 = activity.current("", now=now1)
        # 改成 4 小时出行（03:00 结束），应已回来并结算（纪念品 day 仍是出发日）
        conn.execute("UPDATE activity_log SET duration_min=240 WHERE id='trip-r12'")
        conn.commit()
        with mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur2 = activity.current("", now=now1)
        sv = conn.execute("SELECT day, created_at FROM souvenirs WHERE trip_id='trip-r12'").fetchone()
        exp_end = start_ms + 240 * 60000
        ck("R12_cross_midnight_travel",
           cur1.get("kind") == "travel" and cur1.get("away_minutes") == 510
           and cur1.get("title") == "夜游湖边"
           and cur2.get("kind") == "desk" and "带回来一个" in (cur2.get("detail") or "")
           and sv and sv["day"] == y_s and int(sv["created_at"]) == exp_end,
           {"cur1": [cur1.get("kind"), cur1.get("away_minutes"), cur1.get("title")],
            "cur2": [cur2.get("kind"), (cur2.get("detail") or "")[:40]],
            "sv": [sv["day"], sv["created_at"]] if sv else None, "exp_end": exp_end})
    except Exception as exc:  # noqa: BLE001
        ck("R12_exception", False, repr(exc))

    # ---------- R13 聊天/睡觉期间到期也结算 ----------
    try:
        wipe(conn)
        today = datetime.datetime.now(TZ).date()
        day_s = today.strftime("%Y-%m-%d")
        s10 = datetime.datetime(today.year, today.month, today.day, 10, 0, tzinfo=TZ)
        s10_ms = int(s10.timestamp() * 1000)
        insert_trip(conn, "trip-r13-chat", day_s, s10_ms, 60, "逍遥津", detail="划船")
        now_chat = s10.replace(hour=11, minute=30)
        msg_ms = int((now_chat - datetime.timedelta(minutes=10)).timestamp() * 1000)
        add_session(conn, "s-r13", now)
        add_msgs(conn, "s-r13", 1, "ch", ts=msg_ms)
        conn.execute("UPDATE messages SET time=? WHERE id='ch1'", (msg_ms,))
        conn.commit()
        cur_chat = activity.current("", now=now_chat)
        sv_chat = conn.execute("SELECT COUNT(*) c FROM souvenirs WHERE trip_id='trip-r13-chat'").fetchone()["c"]
        # 睡觉时段：晚上 20:00 出发 60 分钟，23:30 已在睡觉时段
        wipe(conn)
        s20 = datetime.datetime(today.year, today.month, today.day, 20, 0, tzinfo=TZ)
        insert_trip(conn, "trip-r13-sleep", day_s, int(s20.timestamp() * 1000), 60, "淮河路", detail="逛夜市")
        now_sleep = s20.replace(hour=23, minute=30)
        with mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur_sleep = activity.current("", now=now_sleep)
        sv_sleep = conn.execute("SELECT COUNT(*) c FROM souvenirs WHERE trip_id='trip-r13-sleep'").fetchone()["c"]
        ck("R13_settle_during_chat_or_sleep",
           cur_chat.get("kind") == "chat" and sv_chat == 1
           and cur_sleep.get("kind") == "sleep" and sv_sleep == 1,
           {"chat": [cur_chat.get("kind"), sv_chat], "sleep": [cur_sleep.get("kind"), sv_sleep]})
    except Exception as exc:  # noqa: BLE001
        ck("R13_exception", False, repr(exc))

    # ---------- R14 刚出门 0 分钟文案 ----------
    try:
        wipe(conn)
        day_dt = datetime.datetime.now(TZ).replace(hour=10, minute=0, second=0, microsecond=0)
        start_ms = int(day_dt.timestamp() * 1000)
        insert_trip(conn, "trip-r14", day_dt.strftime("%Y-%m-%d"), start_ms, 120, "天鹅湖", detail="吹风")
        with mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur = activity.current("", now=day_dt + datetime.timedelta(seconds=30))
        detail = cur.get("detail") or ""
        ck("R14_first_minute_detail_no_zero",
           cur.get("kind") == "travel" and "刚出门" in detail and "0分钟" not in detail,
           {"kind": cur.get("kind"), "detail": detail[:80]})
    except Exception as exc:  # noqa: BLE001
        ck("R14_exception", False, repr(exc))

    # ---------- R15 presence/action 识别出行 ----------
    try:
        wipe(conn)
        reaction_map.set_mapping("travel", "")
        reaction_map.set_mapping("travel", "wave")
        fake_travel = {"kind": "travel", "label": "出门走走", "title": "巢湖边",
                       "detail": "出门在外。", "away_minutes": 30, "duration_min": 90}
        with mock.patch.object(activity, "current", return_value=fake_travel):
            r = client.get("/api/presence/action")
        d = r.json()
        reaction_map.set_mapping("travel", "")
        ck("R15_presence_action_uses_travel",
           r.status_code == 200 and d.get("state") == "travel" and d.get("id") == "wave"
           and d.get("default_id") == "travel" and d.get("overridden") is True,
           {k: d.get(k) for k in ("id", "state", "default_id", "overridden")})
    except Exception as exc:  # noqa: BLE001
        try:
            reaction_map.set_mapping("travel", "")
        except Exception:
            pass
        ck("R15_exception", False, repr(exc))

    # ---------- R16 sync_action 成员 id 规范化 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k645_r16"
        gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
                      (gid, "K645动作小群", json.dumps(["a", "b", "c"]), now, now))
        gconn.commit()
        fake = {
            "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
            "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
            "c": {"id": "c", "name": "小满", "avatar_url": "", "aliases": []},
        }
        with mock.patch.object(group_chat, "_char_map", return_value=fake):
            out1 = group_chat.sync_action(gid, "wave", [" a "])
            ids1 = [m["id"] for m in out1.get("members") or []]
            blank_err = False
            try:
                group_chat.sync_action(gid, "jump", ["   "])
            except ValueError:
                blank_err = True
        ck("R16_sync_action_trims_and_rejects_blank",
           ids1 == ["a"] and blank_err,
           {"ids_trimmed": ids1, "blank_rejected": blank_err})
    except Exception as exc:  # noqa: BLE001
        ck("R16_exception", False, repr(exc))

    # ---------- R17 群聊切群后旧回调不重绘/不跳滚动 ----------
    try:
        n_def = html_grp.count("function redrawKeepScroll")
        n_call = html_grp.count("redrawKeepScroll()")
        # 定义本身算 1 次；send/auto/memorize 的成功与失败共 6 个分支都应走保滚动重绘
        toast_send_guarded = "toast(e.message || '发送失败')" in html_grp and "toast(e.message || '它们暂时聊不起来')" in html_grp
        ck("R17_group_switch_keeps_scroll",
           n_def == 1 and n_call >= 7 and toast_send_guarded and "msgs.scrollTop" not in html_grp.split("function redrawKeepScroll")[0][-0:],
           {"def": n_def, "calls": n_call, "toast": toast_send_guarded})
    except Exception as exc:  # noqa: BLE001
        ck("R17_exception", False, repr(exc))

    # ---------- R18 record_trigger 首次/时钟回拨 ----------
    try:
        rconn = reaction_map._conn()
        with db._lock:
            rconn.execute("DELETE FROM action_state_stats WHERE state='low_mood'")
            rconn.commit()
        r1 = reaction_map.record_trigger("low_mood", "desk", now=100)
        r2 = reaction_map.record_trigger("low_mood", "desk", now=200)
        r3 = reaction_map.record_trigger("low_mood", "desk", now=1000)
        r4 = reaction_map.record_trigger("low_mood", "desk", now=500)
        ck("R18_record_trigger_first_and_rollback",
           r1.get("triggered") == 1 and r1.get("last_at") == 100
           and r2.get("triggered") == 1 and r2.get("last_at") == 100
           and r3.get("triggered") == 2 and r3.get("last_at") == 1000
           and r4.get("triggered") == 3 and r4.get("last_at") == 500,
           {"r1": r1, "r2": r2, "r3": r3, "r4": r4})
    except Exception as exc:  # noqa: BLE001
        ck("R18_exception", False, repr(exc))

    # ---------- R19 导出不静默截断 ----------
    try:
        wipe(conn)
        sid = "s-k645-r19"
        add_session(conn, sid, now)
        for i in range(1, 126):
            what = "最早的那件事-OLDEST_MARKER" if i == 1 else f"普通情节{i}"
            conn.execute(
                "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (f"ep-r19-{i}", sid, "小桌", now + i, what, "", 0.5, 0.6, "active", now + i),
            )
        for i in range(1, 62):
            nm = "最早的纪念品-SOUVENIR_MARKER" if i == 1 else f"小物{i}"
            conn.execute(
                "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
                (f"sv-r19-{i}", f"trip-r19-{i}", nm, "某地", "记着。", "2026-12-01", now + i),
            )
        conn.commit()
        md = summarize.export_markdown(sid, include_sources=False)
        ck("R19_export_no_silent_truncation",
           "OLDEST_MARKER" in md and "SOUVENIR_MARKER" in md,
           {"episode_marker": "OLDEST_MARKER" in md, "souvenir_marker": "SOUVENIR_MARKER" in md})
    except Exception as exc:  # noqa: BLE001
        ck("R19_exception", False, repr(exc))

    # ---------- R20 record_experience 非唯一错误不谎报 duplicate ----------
    try:
        wipe(conn)
        real_conn = conn

        class FlakyConn:
            def execute(self, sql, params=()):
                if "INSERT INTO emotion_experiences" in sql:
                    raise sqlite3.OperationalError("disk I/O error")
                return real_conn.execute(sql, params)

            def __getattr__(self, name):
                return getattr(real_conn, name)

        with mock.patch.object(emotion_loop, "_conn", return_value=FlakyConn()):
            out = emotion_loop.record_experience("diary", "r20-flaky", "坏盘测试", intensity=0.4, now=now)
        row = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE ref_id='r20-flaky'").fetchone()["c"]
        ck("R20_experience_db_error_not_fake_duplicate",
           out.get("ok") is False and not out.get("duplicate") and row == 0,
           {"out": out, "rows": row})
    except Exception as exc:  # noqa: BLE001
        ck("R20_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "k645_rounds.json"
    out.write_text(json.dumps({
        "suite": "k645_rounds", "passed": passed, "failed": failed,
        "total": len(RESULTS), "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K645_ROUNDS {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out}", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())