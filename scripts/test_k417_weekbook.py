"""K417–K436 后端验证：桌宠「它的一周」（七天小历 / 汇总 / 最想留下的一页 / 只读边界）。

运行：python -X utf8 scripts/test_k417_weekbook.py
输出：eval/autonomy/k417_weekbook_backend.json
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k417-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
TZ = timezone(timedelta(hours=8))


def ms(y, m, d, hh, mm, ss=0):
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=TZ).timestamp() * 1000)


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:360] if detail != "" else ""), flush=True)


def _goal(conn, gid, day, title, status="done", action="breathe"):
    ts = ms(*[int(x) for x in day.split("-")], 8, 0)
    conn.execute(
        "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, target_ticks, "
        "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (gid, day, title, action, "template", status,
         16 if status == "done" else 4, 16, ts, ts + 1000))


def _ritual(conn, day, rid):
    conn.execute("INSERT INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
                 (day, rid, ms(*[int(x) for x in day.split("-")], 9, 0)))


def _walk(conn, wid, day, seq, title, source="桌边观察"):
    conn.execute(
        "INSERT INTO curiosity_walks(id, day_key, seq, title, detail, action, source, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (wid, day, seq, title, "它自己的一个小发现。", "peek", source,
         ms(*[int(x) for x in day.split("-")], 10, seq)))


def main() -> int:
    from app import db
    from app.api import features as feat
    from app.core import curiosity_walk as cw
    from app.core import daybook as rb
    from app.core import weekbook as wb

    conn = db.get_conn()
    t0 = ms(2026, 12, 21, 9, 0)

    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_route_registered", "/api/pet/weekbook" in paths,
       sorted(p for p in paths if "weekbook" in p))

    # A2 空库今天这周：7 天、今天在最后、空白文案
    s0 = wb.snapshot(conn, t0)
    ck("A2_empty_week_shape",
       s0.get("ok") is True and s0.get("today") == "2026-12-21"
       and s0.get("start_day") == "2026-12-15" and s0.get("end_day") == "2026-12-21"
       and s0.get("is_current") is True and s0.get("range_text") == "12月15日 – 12月21日"
       and len(s0.get("days") or []) == 7
       and [d["day"] for d in s0["days"]][0] == "2026-12-15"
       and [d["day"] for d in s0["days"]][-1] == "2026-12-21"
       and s0["days"][-1]["is_today"] is True
       and s0.get("has_any") is False
       and s0.get("summary") == "这一周的小本还是空白的，安安静静也算一周。"
       and s0.get("highlight") is None and s0.get("prev_end") == "" and s0.get("next_end") == ""
       and "不排名" in (s0.get("limits_note") or ""),
       {k: s0.get(k) for k in ("start_day", "end_day", "summary", "totals", "prev_end", "next_end")})

    # A3 只读：不建表、不写行、不推进 tick
    tables0 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    wb.snapshot(conn, t0 + 1000)
    tables1 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    ck("A3_snapshot_read_only_no_table_no_row_no_tick",
       tables0 == tables1 and "curiosity_walks" not in tables1 and "daybook_marks" not in tables1
       and conn.execute("SELECT COUNT(*) FROM micro_goals").fetchone()[0] == 0
       and conn.execute("SELECT COUNT(*) FROM ritual_log").fetchone()[0] == 0
       and conn.execute("SELECT COUNT(*) FROM world_ticks").fetchone()[0] == 0,
       {"new_tables": sorted(tables1 - tables0)})

    # 准备本地旧表数据（当前周 12/15–12/21 + 上一周 + 更早几周）
    cw._ensure_table(conn)
    with db._lock:
        # 当前周
        _goal(conn, "g1215", "2026-12-15", "认真伸几个懒腰")
        _ritual(conn, "2026-12-15", "morning_peek")
        _walk(conn, "w1217", "2026-12-17", 1, "慢半拍的光")
        _goal(conn, "g1218a", "2026-12-18", "看看窗边有没有新东西")
        _goal(conn, "g1218b", "2026-12-18", "把面前的小角落理一理", "abandoned")
        _ritual(conn, "2026-12-18", "afternoon_stretch")
        _goal(conn, "g1220a", "2026-12-20", "认真伸几个懒腰")
        _goal(conn, "g1220b", "2026-12-20", "安静坐一会儿")
        _ritual(conn, "2026-12-20", "morning_peek")
        _walk(conn, "w1220", "2026-12-20", 1, "桌面上的路")
        _goal(conn, "g1221a", "2026-12-21", "慢慢眨几次眼")
        _goal(conn, "g1221b", "2026-12-21", "在窗口边来回走两圈", "open", "peek")
        _ritual(conn, "2026-12-21", "afternoon_stretch")
        _walk(conn, "w1221a", "2026-12-21", 1, "把待办翻个面", "小念头")
        _walk(conn, "w1221b", "2026-12-21", 2, "桌面上的路", "小实验")
        # 上一周 12/8–12/14
        _goal(conn, "g1209", "2026-12-09", "看看窗边有没有新东西")
        _goal(conn, "g1214", "2026-12-14", "认真伸几个懒腰")
        _ritual(conn, "2026-12-14", "night_winddown")
        _walk(conn, "w1214a", "2026-12-14", 1, "慢慢呼吸三次", "小实验")
        _walk(conn, "w1214b", "2026-12-14", 2, "桌角的影子", "桌边观察")
        # 更早：只剩 open 目标的一周
        _goal(conn, "g1120", "2026-11-20", "把面前的小角落理一理", "open")
        conn.commit()
    # 折角：12/21、12/19、12/3（12/3 用来测「只有折角」的一周）
    for d in ("2026-12-19", "2026-12-21", "2026-12-03"):
        rb.set_bookmark(conn, ms(*[int(x) for x in d.split("-")], 9, 0), d, True)

    # A4 七天条带与星期
    s1 = wb.snapshot(conn, t0)
    days = s1["days"]
    ck("A4_strip_dates_and_weekdays",
       len(days) == 7
       and [d["day"] for d in days] == [
           "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18",
           "2026-12-19", "2026-12-20", "2026-12-21"]
       and [d["weekday_short"] for d in days] == ["二", "三", "四", "五", "六", "日", "一"]
       and [d["day_num"] for d in days] == ["15", "16", "17", "18", "19", "20", "21"]
       and days[-1]["weekday"] == "周一" and days[-1]["is_today"] is True
       and [d["is_today"] for d in days] == [False, False, False, False, False, False, True],
       [(d["day"], d["weekday_short"], d["is_today"]) for d in days])

    # A5 汇总数字
    t = s1["totals"]
    ck("A5_totals_exact",
       t == {"goals_total": 7, "goals_done": 5, "goals_abandoned": 1, "goals_open": 1,
             "rituals_done": 4, "walks_count": 4, "days_with_records": 5,
             "bookmarked_days": 2, "active_days": 6},
       t)

    # A6 每日标记
    ck("A6_day_flags_and_bookmarks",
       days[0]["has_any"] is True and days[0]["bookmarked"] is False
       and days[1]["has_any"] is False and days[1]["has_mark"] is False
       and days[2]["walks_count"] == 1
       and days[3]["goals_total"] == 2 and days[3]["goals_done"] == 1
       and days[4]["has_any"] is False and days[4]["bookmarked"] is True and days[4]["has_mark"] is True
       and days[5]["goals_done"] == 2 and days[5]["walks_count"] == 1
       and days[6]["bookmarked"] is True and days[6]["walks_count"] == 2,
       [{k: d[k] for k in ("day", "has_any", "bookmarked", "has_mark", "goals_done", "walks_count")}
        for d in days])

    # A7 汇总一句话
    ck("A7_summary_nonempty_exact",
       s1["summary"] == "这一周它做完了 5 件小事，还有 1 件留在手边，在桌边转了 4 圈，带回 4 个小发现，照面了 4 个小仪式，给 2 页折了角。"
       and s1["has_any"] is True,
       s1["summary"])

    # A8 空白周
    se = wb.snapshot(conn, t0, "2026-11-18")
    ck("A8_empty_week",
       se["start_day"] == "2026-11-12" and se["end_day"] == "2026-11-18"
       and se["is_current"] is False and se["has_any"] is False
       and se["summary"] == "这一周的小本还是空白的，安安静静也算一周。"
       and se["highlight"] is None and se["totals"]["active_days"] == 0
       and len(se["days"]) == 7,
       {k: se[k] for k in ("start_day", "end_day", "summary", "totals")})

    # A9 最想留下的一页：优先最近折角页
    h1 = s1.get("highlight") or {}
    ck("A9_highlight_latest_bookmark",
       h1.get("day") == "2026-12-21" and h1.get("day_short") == "12月21日"
       and h1.get("weekday") == "周一" and h1.get("reason") == "你给它折过角。"
       and "做完了 1 件小事" in (h1.get("note") or ""),
       h1)

    # A10 无折角周：回退到记得最多的一页
    sp = wb.snapshot(conn, t0, "2026-12-14")
    hp = sp.get("highlight") or {}
    ck("A10_highlight_fallback_richest_day",
       sp["start_day"] == "2026-12-08" and sp["end_day"] == "2026-12-14"
       and sp["is_current"] is False and sp["range_text"] == "12月8日 – 12月14日"
       and hp.get("day") == "2026-12-14" and hp.get("reason") == "这一周记得最多的一页。"
       and sp["totals"]["goals_done"] == 2 and sp["totals"]["walks_count"] == 2
       and sp["totals"]["rituals_done"] == 1 and sp["totals"]["bookmarked_days"] == 0,
       {"range": sp["range_text"], "highlight": hp, "totals": sp["totals"]})

    # A11 空白周没有 highlight
    ck("A11_empty_highlight_none", se.get("highlight") is None, se.get("highlight"))

    # A12 当前周：有更早记录才有 prev_end，当前周没有 next_end
    ck("A12_current_week_nav",
       s1["prev_end"] == "2026-12-14" and s1["next_end"] == ""
       and sp["next_end"] == "2026-12-21" and sp["is_current"] is False,
       {"cur": (s1["prev_end"], s1["next_end"]), "past": (sp["prev_end"], sp["next_end"])})

    # A13 过去周结束日的 next_end 钳到今天
    ck("A13_past_next_end_clamped_to_today",
       wb.snapshot(conn, t0, "2026-12-18")["next_end"] == "2026-12-21"
       and wb.snapshot(conn, t0, "2026-12-18")["end_day"] == "2026-12-18",
       wb.snapshot(conn, t0, "2026-12-18")["next_end"])

    # A14 非法 / 未来 / 空 end 都回退今天
    bad_results = {}
    for bad in ("bad-day", "2026-13-40", "", "2026-12-22"):
        sb = wb.snapshot(conn, t0, bad)
        bad_results[bad or "blank"] = (sb["end_day"], sb["is_current"])
    ck("A14_bad_blank_future_end_fallback_today",
       all(v == ("2026-12-21", True) for v in bad_results.values()), bad_results)

    # A15 只有折角的一周：也算有记录、有一句话
    sbk = wb.snapshot(conn, t0, "2026-12-07")
    hb = sbk.get("highlight") or {}
    ck("A15_bookmark_only_week",
       sbk["start_day"] == "2026-12-01" and sbk["end_day"] == "2026-12-07"
       and sbk["has_any"] is True and sbk["totals"]["bookmarked_days"] == 1
       and sbk["totals"]["active_days"] == 1
       and sbk["summary"] == "这一周它给 1 页折了角。"
       and hb.get("day") == "2026-12-03" and hb.get("reason") == "你给它折过角。",
       {"summary": sbk["summary"], "highlight": hb, "totals": sbk["totals"]})

    # A16 只有 open 目标的一周：文案不催、不把未完成说成失败
    sop = wb.snapshot(conn, t0, "2026-11-22")
    hop = sop.get("highlight") or {}
    ck("A16_open_only_week_gentle",
       sop["totals"]["goals_open"] == 1 and sop["totals"]["goals_done"] == 0
       and sop["summary"] == "这一周它手边放着 1 件小事，慢慢做着。"
       and hop.get("day") == "2026-11-20"
       and "不排名" in sop["limits_note"],
       {"summary": sop["summary"], "highlight": hop})

    # A17 缺表旧库安全：不报错、不建表
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    smem = wb.snapshot(mem, t0)
    tables_mem = [r[0] for r in mem.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    ck("A17_old_db_missing_tables_safe",
       smem["ok"] is True and len(smem["days"]) == 7 and smem["has_any"] is False
       and smem["summary"] == "这一周的小本还是空白的，安安静静也算一周。"
       and tables_mem == [],
       {"tables": tables_mem, "summary": smem["summary"]})

    # A18 不引用模型 / 网络 / 主动消息模块
    src = (ROOT / "app" / "core" / "weekbook.py").read_text(encoding="utf-8")
    import_lines = [ln.strip().lower() for ln in src.splitlines()
                    if ln.strip().startswith(("import ", "from "))]
    forbidden = ("llm", "httpx", "requests", "urllib", "socket", "proactive", "send_message", "asyncio")
    hit = [w for w in forbidden if any(w in ln for ln in import_lines)]
    ck("A18_no_llm_network_proactive_imports", hit == [], {"hit": hit, "imports": import_lines})

    # A19 连续快照稳定且不写行
    before = (conn.execute("SELECT COUNT(*) FROM micro_goals").fetchone()[0],
              conn.execute("SELECT COUNT(*) FROM ritual_log").fetchone()[0],
              conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0],
              conn.execute("SELECT COUNT(*) FROM daybook_marks").fetchone()[0])
    a = wb.snapshot(conn, t0)
    b = wb.snapshot(conn, t0)
    after = (conn.execute("SELECT COUNT(*) FROM micro_goals").fetchone()[0],
             conn.execute("SELECT COUNT(*) FROM ritual_log").fetchone()[0],
             conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0],
             conn.execute("SELECT COUNT(*) FROM daybook_marks").fetchone()[0])
    ck("A19_repeated_snapshot_stable_readonly", a == b and before == after,
       {"same": a == b, "rows": after})

    # A20 路由包装：正常返回与异常安全回退
    with mock.patch.object(wb, "_now_ms", return_value=t0):
        good = feat.pet_weekbook("")
    with mock.patch.object(wb, "snapshot", side_effect=RuntimeError("boom")):
        bad = feat.pet_weekbook("")
    ck("A20_route_wrapper_ok_and_safe_fallback",
       good.get("ok") is True and good.get("end_day") == "2026-12-21"
       and bad.get("ok") is False and bad.get("error") == "RuntimeError"
       and bad.get("days") == [] and bad.get("highlight") is None,
       {"good_ok": good.get("ok"), "bad": bad})

    out = ROOT / "eval" / "autonomy" / "k417_weekbook_backend.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {"ok": passed == len(RESULTS), "total": len(RESULTS), "passed": passed,
               "results": RESULTS, "generated_at": int(datetime.now(TZ).timestamp() * 1000)}
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {passed}/{len(RESULTS)}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())