"""K397–K401 后端验证：桌宠「小本」（按日聚合 / 翻页 / 折角 / 只读边界 / 0 主动）。

运行：python -X utf8 scripts/test_k397_daybook.py
输出：eval/autonomy/k397_daybook_backend.json
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k397-"))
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


def main() -> int:
    from fastapi import HTTPException
    from app import db
    from app.api import features as feat
    from app.core import curiosity_walk as cw
    from app.core import daybook as rb
    from app.core import micro_life

    conn = db.get_conn()
    t0 = ms(2026, 12, 21, 9, 0)

    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_routes_registered",
       {"/api/pet/daybook", "/api/pet/daybook/bookmark"}.issubset(paths),
       sorted(p for p in paths if "daybook" in p))

    # A2 空库今天页
    snap0 = rb.snapshot(conn, t0)
    e0 = snap0.get("entry") or {}
    ck("A2_empty_today_shape",
       snap0.get("ok") is True and snap0.get("day") == "2026-12-21" and snap0.get("is_today") is True
       and e0.get("day_short") == "12月21日" and e0.get("weekday") == "周一"
       and e0.get("summary", {}).get("has_any") is False
       and e0.get("goals") == [] and e0.get("rituals") == [] and e0.get("discoveries") == []
       and e0.get("note") == "今天它没走远，安安静静待着，也算一天。"
       and e0.get("bookmarked") is False
       and snap0.get("days") == ["2026-12-21"] and snap0.get("days_count") == 1
       and snap0.get("prev_day") == "" and snap0.get("next_day") == ""
       and "不联网" in (snap0.get("limits_note") or ""),
       {"day": snap0.get("day"), "entry": e0, "days": snap0.get("days")})

    # A3 只读：不建表、不写目标、不推进 tick
    tables0 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    rb.snapshot(conn, t0 + 1000)
    tables1 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    ck("A3_snapshot_read_only_no_table_no_row_no_tick",
       tables0 == tables1 and "curiosity_walks" not in tables1 and "daybook_marks" not in tables1
       and conn.execute("SELECT COUNT(*) FROM micro_goals").fetchone()[0] == 0
       and conn.execute("SELECT COUNT(*) FROM ritual_log").fetchone()[0] == 0
       and conn.execute("SELECT COUNT(*) FROM world_ticks").fetchone()[0] == 0,
       {"new_tables": sorted(tables1 - tables0),
        "goals": conn.execute("SELECT COUNT(*) FROM micro_goals").fetchone()[0],
        "ticks": conn.execute("SELECT COUNT(*) FROM world_ticks").fetchone()[0]})

    # 准备本地记录（直接写旧表，模拟过去与今天的小日子）
    with db._lock:
        conn.execute(
            "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, target_ticks, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("g_1220_1", "2026-12-20", "看看窗边有没有新东西", "look_around", "template", "done", 18, 18,
             ms(2026, 12, 20, 8, 0), ms(2026, 12, 20, 12, 0)))
        conn.execute(
            "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, target_ticks, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("g_1220_2", "2026-12-20", "把面前的小角落理一理", "breathe", "template", "done", 18, 18,
             ms(2026, 12, 20, 8, 1), ms(2026, 12, 20, 13, 0)))
        conn.execute(
            "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, target_ticks, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("g_1221_1", "2026-12-21", "认真伸几个懒腰", "yawn", "template", "done", 16, 16,
             t0, t0 + 1000))
        conn.execute(
            "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, target_ticks, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("g_1221_2", "2026-12-21", "安静坐一会儿，听一会儿风扇声", "sit", "template", "open", 5, 18,
             t0, t0 + 1000))
        conn.execute(
            "INSERT INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
            ("2026-12-21", "morning_peek", ms(2026, 12, 21, 8, 30)))
        conn.execute(
            "INSERT INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
            ("2026-12-20", "afternoon_stretch", ms(2026, 12, 20, 15, 0)))
        cw._ensure_table(conn)
        rows = [
            ("walk_20261220_01", "2026-12-20", 1, "慢半拍的光",
             "它发现：下午的光比上午慢半拍，适合把动作也放慢一点。", "peek", "桌边观察", ms(2026, 12, 20, 10, 5)),
            ("walk_20261221_01", "2026-12-21", 1, "把待办翻个面",
             "它把今天的小事翻到背面看了看，发现没做完的那面也没那么吓人。", "bored", "小念头", ms(2026, 12, 21, 9, 0)),
            ("walk_20261221_02", "2026-12-21", 2, "桌面上的路",
             "它沿着桌边走了半圈，给每天看惯的地方换了个顺序。", "peek", "小实验", ms(2026, 12, 21, 9, 10)),
        ]
        conn.executemany(
            "INSERT INTO curiosity_walks(id, day_key, seq, title, detail, action, source, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", rows)
        conn.commit()

    # A4 今天页聚合：目标 / 状态文案
    st = rb.snapshot(conn, t0 + 2000)
    e = st["entry"]
    sm = e["summary"]
    goals = {g["id"]: g for g in e["goals"]}
    ck("A4_today_goals_aggregated",
       sm["goals_total"] == 2 and sm["goals_done"] == 1 and sm["goals_open"] == 1
       and sm["goals_abandoned"] == 0 and sm["has_any"] is True
       and goals["g_1221_1"]["status"] == "done" and goals["g_1221_1"]["status_text"] == "做完了"
       and goals["g_1221_2"]["status"] == "open" and goals["g_1221_2"]["status_text"] == "还在手边",
       {"summary": sm, "goals": e["goals"]})

    # A5 小仪式映射
    ck("A5_rituals_mapped",
       e["summary"]["rituals_done"] == 1 and len(e["rituals"]) == 1
       and e["rituals"][0]["id"] == "morning_peek"
       and e["rituals"][0]["label"] == "早上照个面"
       and e["rituals"][0]["hm"] == "08:30",
       e["rituals"])

    # A6 小发现顺序与字段
    ck("A6_discoveries_order_and_fields",
       [d["title"] for d in e["discoveries"]] == ["把待办翻个面", "桌面上的路"]
       and [d["hm"] for d in e["discoveries"]] == ["09:00", "09:10"]
       and e["discoveries"][1]["source"] == "小实验"
       and e["discoveries"][0]["detail"].startswith("它把今天的小事翻到背面"),
       e["discoveries"])

    # A7 当天小偏好确定性且与 micro_life 一致
    pref_a = rb.snapshot(conn, t0 + 3000)["entry"]["preference"]
    pref_b = rb.snapshot(conn, t0 + 4000)["entry"]["preference"]
    ck("A7_preference_deterministic",
       pref_a and pref_a == pref_b == micro_life._preference_for("2026-12-21"),
       {"pref": pref_a, "life": micro_life._preference_for("2026-12-21")})

    # A8 今天的小记一句话
    ck("A8_today_note",
       e["note"].startswith("今天它")
       and "做完了 1 件小事，还有 1 件留在手边" in e["note"]
       and "在桌边转了 2 圈，带回《桌面上的路》" in e["note"]
       and "照面了 1 个小仪式" in e["note"] and e["note"].endswith("。"),
       e["note"])

    # A9 过去页与友好文案
    past = rb.snapshot(conn, t0 + 5000, "2026-12-20")
    pe = past["entry"]
    ck("A9_past_day_and_friendly_note",
       past["day"] == "2026-12-20" and past["is_today"] is False
       and pe["weekday"] == "周日" and pe["summary"]["goals_done"] == 2
       and pe["summary"]["rituals_done"] == 1 and pe["summary"]["walks_count"] == 1
       and pe["note"].startswith("那天它") and "做完了 2 件小事" in pe["note"]
       and "带回《慢半拍的光》" in pe["note"]
       and "照面了 1 个小仪式" in pe["note"],
       {"day": past["day"], "note": pe["note"], "summary": pe["summary"], "rituals": pe["rituals"]})

    # A10 有记录的日子并集 + 今天，倒序
    ck("A10_available_days_union_sorted",
       st["days"] == ["2026-12-21", "2026-12-20"] and st["days_count"] == 2
       and past["days"] == st["days"],
       {"days": st["days"]})

    # A11 翻页导航
    ck("A11_prev_next_navigation",
       st["prev_day"] == "2026-12-20" and st["next_day"] == ""
       and past["prev_day"] == "" and past["next_day"] == "2026-12-21",
       {"today": [st["prev_day"], st["next_day"]], "past": [past["prev_day"], past["next_day"]]})

    # A12 没记录的有效日期：空页 + 相对可用页的前后导航
    blank = rb.snapshot(conn, t0 + 6000, "2026-12-17")
    be = blank["entry"]
    ck("A12_blank_valid_day",
       blank["day"] == "2026-12-17" and be["summary"]["has_any"] is False
       and be["note"] == "那天它没走远，安安静静待着，也算一天。"
       and blank["prev_day"] == "" and blank["next_day"] == "2026-12-20"
       and be["bookmarked"] is False,
       {"day": blank["day"], "note": be["note"], "prev": blank["prev_day"], "next": blank["next_day"]})

    # A13 非法/未来日期安全回退今天
    bad1 = rb.snapshot(conn, t0 + 7000, "2026-13-99")
    bad2 = rb.snapshot(conn, t0 + 7000, "2026-12-31")
    bad3 = rb.snapshot(conn, t0 + 7000, "abc")
    ck("A13_invalid_or_future_day_falls_back_today",
       bad1["day"] == bad2["day"] == bad3["day"] == "2026-12-21"
       and bad1["is_today"] is True,
       {"bad1": bad1["day"], "bad2": bad2["day"], "bad3": bad3["day"]})

    # A14 折角（幂等）
    m1 = rb.set_bookmark(conn, t0 + 8000, "2026-12-21", True)
    m1b = rb.set_bookmark(conn, t0 + 9000, "2026-12-21", True)
    marks_n = conn.execute("SELECT COUNT(*) FROM daybook_marks").fetchone()[0]
    marks_at = conn.execute("SELECT created_at FROM daybook_marks WHERE day_key='2026-12-21'").fetchone()[0]
    ck("A14_bookmark_on_idempotent",
       m1["ok"] is True and m1["bookmarked"] is True and m1["line"] == "给这页折了个角。"
       and m1["snapshot"]["entry"]["bookmarked"] is True
       and m1b["snapshot"]["entry"]["bookmarked"] is True
       and marks_n == 1 and int(marks_at) == t0 + 8000
       and rb.snapshot(conn, t0 + 9000, "2026-12-21")["entry"]["bookmarked"] is True,
       {"line": m1["line"], "marks": marks_n, "at": marks_at})

    # A15 展平折角与跨页隔离
    rb.set_bookmark(conn, t0 + 10000, "2026-12-20", True)
    m2 = rb.set_bookmark(conn, t0 + 11000, "2026-12-21", False)
    m2b = rb.set_bookmark(conn, t0 + 12000, "2026-12-21", False)
    ck("A15_bookmark_off_idempotent_and_isolated",
       m2["ok"] is True and m2["bookmarked"] is False and m2["line"] == "折角展平了。"
       and m2["snapshot"]["entry"]["bookmarked"] is False
       and m2b["snapshot"]["entry"]["bookmarked"] is False
       and rb.snapshot(conn, t0 + 12000, "2026-12-21")["entry"]["bookmarked"] is False
       and rb.snapshot(conn, t0 + 12000, "2026-12-20")["entry"]["bookmarked"] is True
       and conn.execute("SELECT COUNT(*) FROM daybook_marks").fetchone()[0] == 1,
       {"marks": conn.execute("SELECT day_key FROM daybook_marks").fetchall()[0][0]})

    # A16 折角只写 daybook_marks，不改其它表 / 消息 / tick
    before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("micro_goals", "ritual_log", "curiosity_walks", "messages", "world_ticks")}
    rb.set_bookmark(conn, t0 + 13000, "2026-12-20", False)
    rb.set_bookmark(conn, t0 + 14000, "2026-12-20", True)
    after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
             for t in ("micro_goals", "ritual_log", "curiosity_walks", "messages", "world_ticks")}
    ck("A16_bookmark_only_touches_marks",
       before == after and after["messages"] == 0 and after["world_ticks"] == 0,
       {"before": before, "after": after})

    # A17 0 消息 / 0 LLM / 0 网络依赖
    src = (ROOT / "app" / "core" / "daybook.py").read_text(encoding="utf-8")
    imports = [ln.strip() for ln in src.splitlines() if ln.strip().startswith(("import ", "from "))]
    forbidden = ("requests", "httpx", "urllib", "socket", "openai", "anthropic", "llm", "aiohttp")
    ck("A17_no_messages_no_llm_no_network_imports",
       not any(any(tok in ln.lower() for tok in forbidden) for ln in imports)
       and conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0,
       {"imports": imports})

    # A18 边界文案与无压力/无愧疚词
    bad_words = ("打卡", "连续", "必须", "落后", "失败", "都怪", "没用", "惩罚")
    notes = [
        rb._note_for(True, {"goals_open": 2}, []),
        rb._note_for(True, {"goals_abandoned": 2}, []),
        rb._note_for(False, {"goals_done": 1, "goals_abandoned": 1}, []),
        rb._note_for(False, {}, []),
        rb._note_for(True, {"walks_count": 1}, [{"title": "慢半拍的光"}]),
    ]
    ck("A18_limits_note_and_no_pressure_words",
       rb.LIMITS_NOTE == "小本只记桌边发生过的小事，不联网，也不替谁下结论。"
       and all(w not in rb.LIMITS_NOTE for w in bad_words)
       and all(all(w not in n for w in bad_words) for n in notes)
       and notes[0] == "今天它把 2 件小事放在手边，慢慢做着。"
       and notes[1] == "今天它有 2 件小事先放到了一边。"
       and notes[4] == "今天它在桌边转了 1 圈，带回《慢半拍的光》。",
       {"notes": notes})

    # A19 旧库/空库没有这些表也能只读工作，折角才懒建表
    other = sqlite3.connect(":memory:")
    other.row_factory = sqlite3.Row
    empty_snap = rb.snapshot(other, t0)
    tables_empty = [r[0] for r in other.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    bm = rb.set_bookmark(other, t0, "2026-12-21", True)
    tables_after = [r[0] for r in other.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    ck("A19_missing_tables_safe_and_lazy_marks_only",
       empty_snap["ok"] is True and empty_snap["entry"]["summary"]["has_any"] is False
       and tables_empty == [] and bm["ok"] is True and bm["snapshot"]["entry"]["bookmarked"] is True
       and tables_after == ["daybook_marks"],
       {"empty_tables": tables_empty, "after": tables_after})

    # A20 路由包装：正常 / 非法日期 400 / 异常安全回退
    rg = feat.pet_daybook("2026-12-20")
    rp = feat.pet_daybook_bookmark(feat.DaybookMarkIn(day="2026-12-20", bookmarked=True))
    got_400 = False
    try:
        feat.pet_daybook_bookmark(feat.DaybookMarkIn(day="bad", bookmarked=True))
    except HTTPException as exc:
        got_400 = exc.status_code == 400
    orig_snapshot = rb.snapshot
    try:
        def _boom(*a, **kw):
            raise RuntimeError("mock boom")
        rb.snapshot = _boom
        err = feat.pet_daybook("2026-12-21")
    finally:
        rb.snapshot = orig_snapshot
    ck("A20_route_wrappers",
       rg.get("ok") is True and rg.get("day") == "2026-12-20"
       and rp.get("ok") is True and rp.get("bookmarked") is True
       and rp.get("snapshot", {}).get("entry", {}).get("bookmarked") is True
       and got_400 is True and err.get("ok") is False and "entry" in err,
       {"get_day": rg.get("day"), "bad_day_400": got_400, "err_keys": sorted(err.keys())})

    out = {
        "script": "test_k397_daybook.py",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": sum(1 for x in RESULTS if x["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }
    dst = ROOT / "eval" / "autonomy" / "k397_daybook_backend.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["passed"] == out["total"] else 1


if __name__ == "__main__":
    sys.exit(main())