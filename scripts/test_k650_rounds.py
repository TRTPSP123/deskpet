# -*- coding: utf-8 -*-
"""K650 连续 200 项审计（curiosity_walk/travel/due_date/calendar/familiarity/marks/interaction_notes/user_state）。

8 组 × 25 项 = 200 项。运行：python -X utf8 scripts/test_k650_rounds.py
输出：eval/autonomy/k650_rounds.json（可用 K650_ROUNDS_OUT 指定）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k650-test-"))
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

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def check(name: str, fn) -> None:
    try:
        r = fn()
        if isinstance(r, tuple) and len(r) == 2:
            ok, detail = r
        else:
            ok, detail = r, bool(r)
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"EXC {type(exc).__name__}: {exc}"
    ck(name, bool(ok), detail)


def run_group(label: str, expected: int, fn) -> None:
    start = len(RESULTS)
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        print(f"GROUP-ERROR {label}: {exc!r}", flush=True)
        import traceback
        traceback.print_exc()
    emitted = len(RESULTS) - start
    if emitted > expected:
        print(f"GROUP-OVER {label}: emitted {emitted} > {expected}", flush=True)
    while len(RESULTS) - start < expected:
        idx = len(RESULTS) - start + 1
        ck(f"{label}_PAD_{idx}", False, "group aborted before completing checks")


def local_ms(y, mo, d, h=12, mi=0) -> int:
    return int(time.mktime((y, mo, d, h, mi, 0, 0, 0, -1)) * 1000)


def s1():
    from app import db, settings_store as s
    from app.core import curiosity_walk as cw
    from app.core import world_state as ws

    conn = db.get_conn()

    def reset(now=None):
        s.set(cw.WALK_KEY, "0")
        cw._ensure_table(conn)
        with db._lock:
            conn.execute("DELETE FROM curiosity_walks")
            conn.execute("DELETE FROM world_ticks")
            conn.execute("DELETE FROM world_state")
            conn.commit()

    check("S1_01_num_none", lambda: (cw._num(None, 0.7) == 0.7, cw._num(None, 0.7)))
    check("S1_02_num_empty", lambda: (cw._num("", 0.7) == 0.7, cw._num("", 0.7)))
    check("S1_03_num_str_nan", lambda: (cw._num("nan", 0.7) == 0.7, cw._num("nan", 0.7)))
    check("S1_04_num_str_inf", lambda: (cw._num("inf", 0.7) == 0.7, cw._num("inf", 0.7)))
    check("S1_05_num_float_nan", lambda: (cw._num(float("nan"), 0.7) == 0.7, cw._num(float("nan"), 0.7)))
    check("S1_06_num_valid", lambda: (cw._num("2.5", 0.7) == 2.5, cw._num("2.5", 0.7)))

    def t07():
        bad = {"mood_label": "happy", "energy": float("nan"), "rest": float("inf"),
               "curiosity": -1, "competence": "bad", "autonomy": 2}
        with mock.patch.object(ws, "ensure_state", return_value=bad):
            m = cw._mood_snapshot(conn, 1000)
        return (m["energy"] == 0.78 and m["rest"] == 0.35 and m["curiosity"] == 0.0
                and m["competence"] == 0.5 and m["autonomy"] == 1.0 and m["mood_text"] == "开心"), m
    check("S1_07_mood_nonfinite_defaults", t07)
    check("S1_08_hm_zero_empty", lambda: (cw._hm(0) == "", cw._hm(0)))
    check("S1_09_hm_neg_empty", lambda: (cw._hm(-1) == "", cw._hm(-1)))
    check("S1_10_hm_bad_empty", lambda: (cw._hm("bad") == "", cw._hm("bad")))
    check("S1_11_hm_valid", lambda: (cw._hm(local_ms(2026, 12, 23, 9, 0)) == "09:00", cw._hm(local_ms(2026, 12, 23, 9, 0))))

    def t12():
        row = {"id": "x", "day_key": "2026-12-23", "seq": "bad", "title": "t", "detail": "d",
               "created_at": "oops", "action": None, "source": None}
        p = cw._row_payload(row)
        return (p["seq"] == 0 and p["created_at"] == 0 and p["hm"] == ""
                and p["action"] == "look_around" and p["source"] == "桌边观察"), p
    check("S1_12_row_payload_corrupt", t12)
    check("S1_13_day_short_valid", lambda: (cw._day_short("2026-12-23") == "12月23日", cw._day_short("2026-12-23")))
    check("S1_14_day_key_zero", lambda: (cw.day_key(0) == "1970-01-01", cw.day_key(0)))
    check("S1_15_day_key_bad_str", lambda: (cw.day_key("bad") == cw.day_key(), cw.day_key("bad")))
    check("S1_16_day_key_bool", lambda: (cw.day_key(True) == cw.day_key(), cw.day_key(True)))
    check("S1_17_day_key_nan", lambda: (cw.day_key(float("nan")) == cw.day_key(), cw.day_key(float("nan"))))

    def t18():
        reset()
        cw._ensure_table(conn)
        today = cw.day_key()
        with db._lock:
            conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         ("wblank", today, 1, "空白日", "d", "peek", "桌边观察", local_ms(2026, 12, 23, 9, 0)))
            conn.commit()
        rows = cw.day_rows(conn, "   ")
        return rows and rows[0]["id"] == "wblank", rows
    check("S1_18_day_rows_blank_fallback", t18)

    def t19():
        rows = cw.day_rows(conn, "2026-99-99")
        return rows and rows[0]["id"] == "wblank", rows
    check("S1_19_day_rows_invalid_fallback", t19)

    def t20():
        rows = cw.recent_rows(conn, before_day="bad", limit="oops")
        return isinstance(rows, list), rows
    check("S1_20_recent_rows_bad_args", t20)

    def t21():
        cw._ensure_table(conn)
        with db._lock:
            conn.execute("DELETE FROM curiosity_walks")
            for i in (1, 2):
                conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                             (f"wold{i}", "2026-12-20", i, f"旧{i}", "d", "peek", "桌边观察", local_ms(2026, 12, 20, 9, i)))
            conn.commit()
        rows = cw.recent_rows(conn, before_day="2026-12-23", limit=-5)
        return len(rows) == 1, rows
    check("S1_21_recent_rows_negative_limit", t21)

    def t22():
        cd = cw.cooldown_state("bad")
        return isinstance(cd, dict) and isinstance(cd.get("cooldown_left_sec"), int), cd
    check("S1_22_cooldown_bad_now", t22)

    def t23():
        now = local_ms(2026, 12, 23, 9, 0)
        s.set(cw.WALK_KEY, str(now + 10 * 86400000))
        cd = cw.cooldown_state(now)
        return 0 < cd["cooldown_left_sec"] <= 300, cd
    check("S1_23_cooldown_future_clamped", t23)
    check("S1_24_line_cooldown_minutes", lambda: ("5 分钟" in cw._line_for("cooldown", {"cooldown_left_sec": 300})
                                                  and "6 分钟" not in cw._line_for("cooldown", {"cooldown_left_sec": 300}),
                                                  cw._line_for("cooldown", {"cooldown_left_sec": 300})))

    def t25():
        now = local_ms(2026, 12, 23, 10, 0)
        reset()
        cw._ensure_table(conn)
        with db._lock:
            conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         ("walk_20261223_01", "2026-12-23", 1, "第一条", "d", "peek", "桌边观察", now - 200000))
            conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         ("walk_20261223_03", "2026-12-23", 3, "原来第三条", "d", "peek", "桌边观察", now - 100000))
            conn.commit()
        w = cw.walk(conn, now)
        rows = cw.day_rows(conn, "2026-12-23")
        titles = [x["title"] for x in rows]
        return (w["result"]["walked"] is True and len(rows) == 3 and "原来第三条" in titles
                and w["result"]["discovery"]["title"] in titles), {"titles": titles, "res": w["result"]}
    check("S1_25_walk_seq_gap_no_replace", t25)


def s2():
    from app import settings_store as s
    from app.core import travel
    from app.memory import activity

    def set_enabled(v):
        s.set("travel.enabled", v)

    for i, (val, exp) in enumerate([
        ("1", True), ("yes", True), ("on", True), ("true", True), (" 1 ", True),
        ("0", False), ("0.0", False), ("off", False), ("no", False), ("false", False),
        (0, False), (0.0, False), (1, True), (None, True), ("maybe", True),
    ], 1):
        check(f"S2_{i:02d}_enabled_{val!r}", lambda v=val, e=exp: (set_enabled(v), travel.enabled())[1] == e)
    def call_trip(rows):
        with mock.patch.object(activity, "list_day", return_value=rows):
            return travel.today_trip("s")
    check("S2_16_today_trip_empty", lambda: call_trip([]) is None)
    check("S2_17_today_trip_skips_nondict", lambda: (lambda t: t == {"kind": "travel", "title": "公园"})(call_trip([None, {"kind": "travel", "title": "公园"}])))
    check("S2_18_today_trip_spaced_kind", lambda: (call_trip([{"kind": " Travel ", "title": "湖边"}]) or {}).get("title") == "湖边")
    check("S2_19_today_trip_non_travel_none", lambda: call_trip([{"kind": "chat", "title": "x"}]) is None)
    check("S2_20_today_trip_last", lambda: (call_trip([{"kind": "travel", "title": "A"}, {"kind": "travel", "title": "B"}]) or {}).get("title") == "B")
    check("S2_21_today_trip_bad_rows", lambda: call_trip({"not": "a list"}) is None)
    ts = local_ms(2026, 12, 22, 9, 0)
    check("S2_22_hour_bool_empty", lambda: (travel._hour_of({"ts": True}) == "", travel._hour_of({"ts": True})))
    check("S2_23_hour_float_string", lambda: (travel._hour_of({"ts": str(float(ts))}) == "9 点", travel._hour_of({"ts": str(float(ts))})))
    check("S2_24_hour_microseconds", lambda: (travel._hour_of({"ts": ts * 1000}) == "9 点", travel._hour_of({"ts": ts * 1000})))

    def t25():
        row = {"kind": "travel", "title": "西湖" * 80, "detail": "风很大" * 150, "ts": ts}
        with mock.patch.object(activity, "list_day", return_value=[row]):
            line = travel.trip_line("s")
        return len(line) < 700 and line.count("西湖") <= 40 and line.startswith("\n【今天你出门了】"), len(line)
    check("S2_25_trip_line_clamped", t25)


def s3():
    from app.core import due_date as dd
    base = local_ms(2026, 12, 22, 12, 0)

    check("S3_01_empty", lambda: (dd.due_day_of("", base) == "", dd.due_day_of("", base)))
    check("S3_02_ymd_cn", lambda: dd.due_day_of("2027年1月5日", base) == "2027-01-05")
    check("S3_03_ymd_dash", lambda: dd.due_day_of("2026-12-25", base) == "2026-12-25")
    check("S3_04_ymd_slash", lambda: dd.due_day_of("2026/12/31", base) == "2026-12-31")
    check("S3_05_ymd_dot", lambda: dd.due_day_of("2026.12.23", base) == "2026-12-23")
    check("S3_06_md_ri", lambda: dd.due_day_of("12月25日", base) == "2026-12-25")
    check("S3_07_md_hao", lambda: dd.due_day_of("12月25号", base) == "2026-12-25")
    check("S3_08_md_cross_year", lambda: dd.due_day_of("1月5日", base) == "2027-01-05")
    check("S3_09_full_past", lambda: dd.due_day_of("2026-12-20", base) == "")
    check("S3_10_full_today", lambda: dd.due_day_of("2026-12-22", base) == "")
    check("S3_11_full_invalid", lambda: dd.due_day_of("2026年2月30日", base) == "")
    check("S3_12_old_year", lambda: dd.due_day_of("2025年1月5日", base) == "")
    check("S3_13_too_far", lambda: dd.due_day_of("2028-12-22", base) == "")
    check("S3_14_tomorrow", lambda: dd.due_day_of("明天", base) == "2026-12-23")
    check("S3_15_houtian", lambda: dd.due_day_of("后天", base) == "2026-12-24")
    check("S3_16_dahoutian", lambda: dd.due_day_of("大后天", base) == "2026-12-25")
    check("S3_17_phrase", lambda: dd.due_day_of("大后天一起吃饭", base) == "2026-12-25")
    check("S3_18_base_zero", lambda: (dd.due_day_of("明天", 0) == "1970-01-02", dd.due_day_of("明天", 0)))
    today = date.today()

    def t19():
        exp = (today + timedelta(days=1)).isoformat()
        got = dd.due_day_of("明天", True)
        return got == exp, got
    check("S3_19_base_bool_fallback_today", t19)

    def t20():
        exp = (today + timedelta(days=1)).isoformat()
        got = dd.due_day_of("明天", "bad")
        return got == exp, got
    check("S3_20_base_bad_fallback_today", t20)
    check("S3_21_base_numeric_string", lambda: dd.due_day_of("12月25日", str(float(base))) == "2026-12-25")

    def t22():
        exp = (today + timedelta(days=1)).isoformat()
        got = dd.due_day_of("明天", float("nan"))
        return got == exp, got
    check("S3_22_base_nan_fallback_today", t22)
    base_2027 = local_ms(2027, 12, 31, 12, 0)
    check("S3_23_leap_cross_year", lambda: dd.due_day_of("2月29日", local_ms(2027, 12, 31, 12, 0)) == "2028-02-29")
    check("S3_24_leap_invalid_year", lambda: dd.due_day_of("2月29日", local_ms(2026, 3, 1, 12, 0)) == "")
    check("S3_25_full_priority", lambda: dd.due_day_of("2027年1月5日或者明天", base) == "2027-01-05")


def s4():
    from app.core import calendar as cal
    check("S4_01_valid_leap_day", lambda: cal._valid_month_day(2, 29) is True)
    check("S4_02_invalid_feb30", lambda: cal._valid_month_day(2, 30) is False)
    check("S4_03_invalid_month0", lambda: cal._valid_month_day(0, 1) is False)
    check("S4_04_invalid_month13", lambda: cal._valid_month_day(13, 1) is False)
    check("S4_05_bool_rejected", lambda: cal._valid_month_day(True, 1) is False)
    check("S4_06_parse_dash", lambda: cal._parse_birthday("1995-03-08") == (3, 8))
    check("S4_07_parse_cn", lambda: cal._parse_birthday("3月8日") == (3, 8))
    check("S4_08_parse_compact", lambda: cal._parse_birthday("0308") == (3, 8))
    check("S4_09_parse_slash", lambda: cal._parse_birthday("1995/12/31") == (12, 31))
    check("S4_10_parse_dot", lambda: cal._parse_birthday("1995.03.08") == (3, 8))
    check("S4_11_parse_trim", lambda: cal._parse_birthday("  03-08  ") == (3, 8))
    check("S4_12_parse_bad_feb", lambda: cal._parse_birthday("1995-02-30") is None)
    check("S4_13_parse_bad_month", lambda: cal._parse_birthday("13月1日") is None)
    check("S4_14_parse_non_str", lambda: cal._parse_birthday(19950308) is None)
    check("S4_15_parse_none", lambda: cal._parse_birthday(None) is None)
    check("S4_16_parse_cn_full", lambda: cal._parse_birthday("1995年03月08日") == (3, 8))
    check("S4_17_today_zero", lambda: cal.today(0).isoformat() == "1970-01-01")
    cur = cal.today()

    def same_today(fn):
        try:
            got = fn()
        except Exception as exc:  # noqa: BLE001
            return False, f"EXC {type(exc).__name__}: {exc}"
        return got == cur, got
    check("S4_18_today_bool_fallback", lambda: same_today(lambda: cal.today(True)))
    check("S4_19_today_bad_str_fallback", lambda: same_today(lambda: cal.today("bad")))
    check("S4_20_today_nan_fallback", lambda: same_today(lambda: cal.today(float("nan"))))

    def t21():
        with mock.patch.object(cal, "_birthday_from_profile", return_value=None):
            info = cal.of(local_ms(2026, 12, 25, 12))
        return info and info["name"] == "圣诞节" and info["key"] == "solar:12-25", info
    check("S4_21_of_solar", t21)

    def t22():
        with mock.patch.object(cal, "_birthday_from_profile", return_value=(3, 15)):
            info = cal.of(local_ms(2026, 3, 15, 12))
        return info and info["kind"] == "birthday" and info["name"] == "你的生日", info
    check("S4_22_of_birthday", t22)

    def t23():
        with mock.patch.dict(cal.LUNAR, {"2026-02-17": "春节"}, clear=True):
            info = cal.of(local_ms(2026, 2, 17, 12))
        return info and info["key"] == "lunar:2026-02-17" and info["kind"] == "festival", info
    check("S4_23_of_lunar", t23)

    def t24():
        with mock.patch.object(cal, "_birthday_from_profile", return_value=None):
            info = cal.of(local_ms(2026, 12, 23, 12))
        return info is None, info
    check("S4_24_of_none", t24)

    def t25():
        with mock.patch.object(cal, "_birthday_from_profile", return_value=(3, 15)):
            txt = cal.block(local_ms(2026, 3, 15, 12))
        return "生日" in txt and "不许要祝福" in txt, txt[:80]
    check("S4_25_block_birthday", t25)


def s5():
    from app import db
    from app.core import familiarity as fam
    from app.core import user_state

    conn = db.get_conn()

    def reset():
        with db._lock:
            for t in ("relationship_profile", "familiarity_log", "messages", "episodes"):
                try:
                    conn.execute(f"DELETE FROM {t}")
                except Exception:
                    pass
            conn.commit()

    check("S5_01_target_0", lambda: fam._target_level(0) == 0)
    check("S5_02_target_19", lambda: fam._target_level(19) == 0)
    check("S5_03_target_20", lambda: fam._target_level(20) == 1)
    check("S5_04_target_79", lambda: fam._target_level(79) == 1)
    check("S5_05_target_80", lambda: fam._target_level(80) == 2)
    check("S5_06_target_200", lambda: fam._target_level(200) == 3)
    check("S5_07_target_400", lambda: fam._target_level(400) == 4)
    check("S5_08_target_800", lambda: fam._target_level(800) == 5)
    check("S5_09_target_9999", lambda: fam._target_level(9999) == 5)
    check("S5_10_target_oops", lambda: fam._target_level("oops") == 0)
    check("S5_11_target_none", lambda: fam._target_level(None) == 0)
    check("S5_12_target_negative", lambda: fam._target_level(-5) == 0)
    check("S5_13_target_nan", lambda: fam._target_level(float("nan")) == 0)
    check("S5_14_target_float", lambda: fam._target_level(20.9) == 1)

    def t15():
        reset()
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            out = fam._current("s")
        return out == (0, ""), out
    check("S5_15_current_empty", t15)

    def seed_profile(level, day="2026-12-22", depth=0):
        with db._lock:
            conn.execute("DELETE FROM relationship_profile")
            conn.execute("INSERT INTO relationship_profile(user_id,pet_id,familiarity_level,familiarity_depth,last_eval_day,updated_at,source) VALUES(?,?,?,?,?,?,?)",
                         ("u650", "p650", level, depth, day, 1, "t"))
            conn.commit()

    def t16():
        reset()
        seed_profile("bad")
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            lv, day = fam._current("s")
        return isinstance(lv, int) and 0 <= lv <= 5, (lv, day)
    check("S5_16_current_corrupt_level_safe", t16)

    def t17():
        seed_profile(99)
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            lv, _ = fam._current("s")
        return lv == 5, lv
    check("S5_17_current_level_clamped", t17)

    def t18():
        seed_profile(99)
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            txt = fam.line("s")
        return "第 6/6 档" in txt, txt[:60]
    check("S5_18_line_clamped_level", t18)

    def seed_logs():
        reset()
        with db._lock:
            for i in range(3):
                conn.execute("INSERT INTO familiarity_log(id,session_id,day,from_level,to_level,depth,reason,created_at,user_id,pet_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (f"f{i}", "s", f"2026-12-2{i}", 0, 1, 20, "r", 1000 + i, "u650", "p650"))
            conn.commit()

    def t19():
        seed_logs()
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            rows = fam.history(0)
        return len(rows) == 1, len(rows)
    check("S5_19_history_zero_clamp", t19)

    def t20():
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            rows = fam.history(-3)
        return len(rows) == 1, len(rows)
    check("S5_20_history_negative_clamp", t20)

    def t21():
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            rows = fam.history("bad")
        return len(rows) == 3, len(rows)
    check("S5_21_history_bad_limit_default", t21)

    def t22():
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            rows = fam.history(10)
        return len(rows) == 3 and all("to_level" in r for r in rows), rows[:1]
    check("S5_22_history_fields", t22)

    def t23():
        reset()
        with db._lock:
            conn.execute("INSERT INTO relationship_profile(user_id,pet_id,familiarity_level,familiarity_depth,last_eval_day,updated_at,source) VALUES(?,?,?,?,?,?,?)",
                         ("u650", "p650", 0, 0, "", 1, "t"))
            conn.commit()
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")), \
                mock.patch.object(fam, "today", return_value="2026-12-23"), \
                mock.patch.object(user_state, "global_dimensional_depth", return_value=200):
            got = fam.evaluate("s")
        return got == 1, got
    check("S5_23_evaluate_one_step", t23)

    def t24():
        with db._lock:
            n1 = conn.execute("SELECT COUNT(*) FROM familiarity_log").fetchone()[0]
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")), \
                mock.patch.object(fam, "today", return_value="2026-12-23"), \
                mock.patch.object(user_state, "global_dimensional_depth", return_value=400):
            got = fam.evaluate("s")
            n2 = conn.execute("SELECT COUNT(*) FROM familiarity_log").fetchone()[0]
        return got == 1 and n1 == n2, {"got": got, "n1": n1, "n2": n2}
    check("S5_24_evaluate_same_day_idempotent", t24)

    def t25():
        with db._lock:
            conn.execute("UPDATE relationship_profile SET familiarity_depth='bad' WHERE user_id='u650' AND pet_id='p650'")
            conn.commit()
        with mock.patch.object(fam, "_scope", return_value=("u650", "p650")):
            d = fam._depth("s")
        return d == 0, d
    check("S5_25_depth_corrupt_safe", t25)


def s6():
    from app import db
    from app.core import marks

    conn = db.get_conn()

    def reset():
        with db._lock:
            try:
                conn.execute("DROP TABLE IF EXISTS marks")
            except Exception:
                pass
            conn.commit()

    reset()
    check("S6_01_set_once_first", lambda: marks.set_once("k1", "v1") is True)
    check("S6_02_set_once_second_false", lambda: marks.set_once("k1", "v2") is False)
    check("S6_03_get_value", lambda: marks.get("k1") == "v1")
    check("S6_04_seen_true", lambda: marks.seen("k1") is True)
    check("S6_05_get_missing_none", lambda: marks.get("missing") is None)
    check("S6_06_seen_missing_false", lambda: marks.seen("missing") is False)
    check("S6_07_set_once_default_val", lambda: (marks.set_once("k2"), marks.get("k2") == "")[1])

    def t08():
        marks.drop("k1")
        return marks.seen("k1") is False, marks.seen("k1")
    check("S6_08_drop_then_unseen", t08)
    check("S6_09_get_after_drop", lambda: marks.get("k1") is None)
    check("S6_10_reinsert_after_drop", lambda: marks.set_once("k1", "again") is True)
    check("S6_11_drop_missing_noop", lambda: (marks.drop("no-such-key"), True)[1])
    check("S6_12_none_key_rejected", lambda: marks.set_once(None, "x") is False)
    check("S6_13_seen_none_false", lambda: marks.seen(None) is False)
    check("S6_14_get_none_none", lambda: marks.get(None) is None)
    check("S6_15_blank_key_rejected", lambda: marks.set_once("   ", "x") is False)
    check("S6_16_get_blank_none", lambda: marks.get("   ") is None)
    check("S6_17_key_trimmed", lambda: (marks.set_once(" ktrim ", "val"), marks.get("ktrim") == "val")[1])
    check("S6_18_none_val_default_empty", lambda: (marks.set_once("d", None), marks.get("d") == "")[1])
    check("S6_19_int_val_string", lambda: (marks.set_once("num", 5), marks.get("num") == "5")[1])
    check("S6_20_unicode_key", lambda: (marks.set_once("纪念日:2026", "ok"), marks.get("纪念日:2026") == "ok")[1])

    def t21():
        big = "x" * 5000
        marks.set_once("big", big)
        return marks.get("big") == big, len(marks.get("big") or "")
    check("S6_21_long_val_kept", t21)

    def t22():
        reset()
        return marks.set_once("after", "1") is True, marks.seen("after")
    check("S6_22_recreate_table", t22)
    check("S6_23_after_reset_missing_false", lambda: marks.seen("before-reset") is False)
    check("S6_24_case_sensitive_key", lambda: (marks.set_once("Case", ""), marks.get("case") is None)[1])
    check("S6_25_empty_key_rejected", lambda: marks.set_once("", "x") is False)


def s7():
    from app.core import interaction_notes as notes
    p = app_cfg.data_dir / "pet_interactions.json"
    now_sec = 1_799_998_400.0
    now_ms = int(now_sec * 1000)

    def clean():
        try:
            p.unlink()
        except FileNotFoundError:
            pass

    def write_raw(raw):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(raw, encoding="utf-8")

    def raw_obj(obj):
        write_raw(json.dumps(obj, ensure_ascii=False))

    clean()
    check("S7_01_empty_snapshot", lambda: notes.snapshot() == {"counts": {}, "last": 0})
    write_raw("{bad")
    check("S7_02_corrupt_json", lambda: notes.snapshot() == {"counts": {}, "last": 0})
    write_raw("[1,2]")
    check("S7_03_nondict_json", lambda: notes.snapshot() == {"counts": {}, "last": 0})
    clean()
    check("S7_04_invalid_kind", lambda: notes.record("nope", 1) == {"ok": False, "total": 0})

    def t05():
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            r = notes.record("pet", 1)
            snap = notes.snapshot()
        return r == {"ok": True, "total": 1} and snap["counts"] == {"pet": 1} and snap["last"] == now_ms, {"r": r, "snap": snap}
    check("S7_05_record_valid", t05)

    def t06():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record(" PET ", 1)
            return notes.snapshot()["counts"] == {"pet": 1}, notes.snapshot()
    check("S7_06_kind_norm", t06)

    def t07():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", 0)
            return notes.snapshot()["counts"] == {"pet": 1}, notes.snapshot()
    check("S7_07_n_zero_clamp_one", t07)

    def t08():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", -3)
            return notes.snapshot()["counts"] == {"pet": 1}, notes.snapshot()
    check("S7_08_n_negative_clamp_one", t08)

    def t09():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", "2")
            return notes.snapshot()["counts"] == {"pet": 2}, notes.snapshot()
    check("S7_09_n_string_int", t09)

    def t10():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", "bad")
            return notes.snapshot()["counts"] == {"pet": 1}, notes.snapshot()
    check("S7_10_n_bad_default_one", t10)

    def t11():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", 99)
            return notes.snapshot()["counts"] == {"pet": 5}, notes.snapshot()
    check("S7_11_n_clamp_five", t11)

    def t12():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", 3)
            blk = notes.take_block()
        return "摸头×3" in blk and "刚才的互动" in blk, blk[:80]
    check("S7_12_take_block_text", t12)

    def t13():
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got == {"counts": {}, "last": 0}, got
    check("S7_13_take_clears", t13)
    check("S7_14_take_empty", lambda: notes.take_block() == "")

    def t15():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", 1)
            notes.record("poke", 2)
            blk = notes.take_block()
        return "摸头" in blk and "戳了一下×2" in blk, blk[:120]
    check("S7_15_multiple_kinds", t15)

    def t16():
        clean()
        raw_obj({"counts": {"pet": 2}, "last": now_ms - notes.MAX_AGE_MS})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got["counts"] == {"pet": 2}, got
    check("S7_16_exact_age_kept", t16)

    def t17():
        clean()
        raw_obj({"counts": {"pet": 2}, "last": now_ms - notes.MAX_AGE_MS - 1})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got == {"counts": {}, "last": 0}, got
    check("S7_17_expired_cleared", t17)
    clean()
    raw_obj({"counts": "bad", "last": now_ms})
    check("S7_18_counts_nondict", lambda: notes.snapshot() == {"counts": {}, "last": 0})

    def t19():
        clean()
        raw_obj({"counts": {"pet": "bad", "poke": 2}, "last": now_ms})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got["counts"] == {"poke": 2}, got
    check("S7_19_bad_count_ignored", t19)

    def t20():
        clean()
        raw_obj({"counts": {"pet": True}, "last": now_ms})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got["counts"] == {}, got
    check("S7_20_bool_count_ignored", t20)

    def t21():
        clean()
        raw_obj({"counts": {"pet": -3}, "last": now_ms})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got["counts"] == {}, got
    check("S7_21_negative_count_ignored", t21)

    def t22():
        clean()
        raw_obj({"counts": {"pet": 999}, "last": now_ms})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got["counts"] == {"pet": 30}, got
    check("S7_22_count_capped_30", t22)

    def t23():
        clean()
        raw_obj({"counts": {"pet": 2}, "last": 0})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got == {"counts": {}, "last": 0}, got
    check("S7_23_zero_last_empty", t23)

    def t24():
        clean()
        raw_obj({"counts": {"pet": 2}, "last": now_ms + notes.MAX_AGE_MS * 10})
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            got = notes.snapshot()
        return got == {"counts": {}, "last": 0}, got
    check("S7_24_future_last_empty", t24)

    def t25():
        clean()
        with mock.patch.object(notes.time, "time", return_value=now_sec):
            notes.record("pet", 1)
        raw = json.loads(p.read_text(encoding="utf-8"))
        tmp_left = list(p.parent.glob("pet_interactions.json*"))
        return raw["counts"] == {"pet": 1} and raw["last"] == now_ms and len(tmp_left) == 1, [x.name for x in tmp_left]
    check("S7_25_save_clean_file", t25)


def s8():
    from app import db
    from app.core import user_state as us

    conn = db.get_conn()

    def reset():
        with db._lock:
            for t in ("relationship_ledger", "relationship_profile", "familiarity_log", "messages",
                      "affect_events", "affect_state", "constraints"):
                try:
                    conn.execute(f"DELETE FROM {t}")
                except Exception:
                    pass
            conn.commit()

    reset()
    check("S8_01_dim_conf_nan", lambda: us._dim("v", float("nan"), [], 1000)["confidence"] == 0.0)
    check("S8_02_dim_conf_bad", lambda: us._dim("v", "bad", [], 1000)["confidence"] == 0.0)
    check("S8_03_dim_conf_negative", lambda: us._dim("v", -5, [], 1000)["confidence"] == 0.0)
    check("S8_04_dim_conf_high", lambda: us._dim("v", 5, [], 1000)["confidence"] == 1.0)
    check("S8_05_dim_conf_round", lambda: us._dim("v", 0.45678, [], 1000)["confidence"] == 0.457)
    check("S8_06_dim_evidence_clean", lambda: us._dim("v", 1, ["a", None, "", " b "], 1000)["evidence_ids"] == ["a", "b"])

    def t07():
        got = us._dim("v", 1, "abc", 1000)["evidence_ids"]
        return got == ["abc"], got
    check("S8_07_dim_evidence_string", t07)
    check("S8_08_dim_evidence_nonlist", lambda: us._dim("v", 1, 123, 1000)["evidence_ids"] == [])
    check("S8_09_bucket_5", lambda: us._time_bucket(5) == "morning")
    check("S8_10_bucket_10", lambda: us._time_bucket(10) == "morning")
    check("S8_11_bucket_11", lambda: us._time_bucket(11) == "afternoon")
    check("S8_12_bucket_16", lambda: us._time_bucket(16) == "afternoon")
    check("S8_13_bucket_17", lambda: us._time_bucket(17) == "evening")
    check("S8_14_bucket_22", lambda: us._time_bucket(22) == "evening")
    check("S8_15_bucket_23", lambda: us._time_bucket(23) == "late_night")
    check("S8_16_bucket_4", lambda: us._time_bucket(4) == "late_night")
    check("S8_17_bucket_bad", lambda: us._time_bucket("bad") == "late_night")

    def t18():
        reset()
        with db._lock:
            conn.execute("INSERT OR IGNORE INTO sessions(id,created_at,last_active_at) VALUES(?,?,?)", ("s0", 0, 0))
            conn.execute("INSERT INTO messages(id,session_id,seq,role,content,time,status) VALUES(?,?,?,?,?,?,?)",
                         ("m0", "s0", 1, "user", "hi", 0, "normal"))
            conn.commit()
        snap = us.build_snapshot(conn, "s0", now_ms=0)
        h = datetime.fromtimestamp(0).hour
        exp = us._time_bucket(h)
        return snap["generated_at"] == 0 and snap["time_bucket"] == exp, {"gen": snap["generated_at"], "bucket": snap["time_bucket"]}
    check("S8_18_snapshot_now_zero", t18)

    def t19():
        snap = us.build_snapshot(conn, "s0", now_ms="bad")
        return snap["generated_at"] > 10**12, snap["generated_at"]
    check("S8_19_snapshot_bad_now", t19)

    def t20():
        snap = us.build_snapshot(conn, "s0", now_ms=True)
        return snap["generated_at"] > 10**12, snap["generated_at"]
    check("S8_20_snapshot_bool_now", t20)

    def t21():
        sc = us._scene({"state": "active"}, 0, 600000)
        return sc["value"] == "chat", sc
    check("S8_21_scene_zero_last_chat", t21)

    def t22():
        reset()
        from app.core import identity
        uid, pid = identity.current()
        with db._lock:
            conn.execute("INSERT INTO relationship_ledger(id,person,topic,warmth,trust,tension,updated_at) VALUES(?,?,?,?,?,?,?)",
                         ("r1", "p", "t", "nan", 0.5, 0.1, 1000))
            conn.execute("INSERT INTO relationship_profile(user_id,pet_id,familiarity_level,familiarity_depth,last_eval_day,updated_at,source) VALUES(?,?,?,?,?,?,?)",
                         (uid, pid, 4, 0, "", 1, "t"))
            conn.commit()
        got = us._relationship_warmth(conn, "s", 1000)
        return got["value"] == 0.8 and got.get("source") == "relationship_profile", got
    check("S8_22_warmth_nan_fallback", t22)

    def t23():
        reset()
        with db._lock:
            conn.execute("INSERT OR IGNORE INTO sessions(id,created_at,last_active_at) VALUES(?,?,?)", ("s0", 0, 0))
            conn.execute("INSERT INTO messages(id,session_id,seq,role,content,time,status) VALUES(?,?,?,?,?,?,?)",
                         ("m1", "s0", 1, "user", "hi", 0, "normal"))
            conn.commit()
        snap = us.build_snapshot(conn, "s0", now_ms=0)
        return snap["since_last_user_msg_sec"] == 0, snap["since_last_user_msg_sec"]
    check("S8_23_since_last_zero", t23)

    def t24():
        bad = {"scene": "bad", "recent_3_tone": {"confidence": "bad", "value": "bad"},
               "character_base": "bad", "relationship_warmth": {"value": "nan", "confidence": "bad"},
               "boundaries": "bad"}
        txt = us.prompt_block(bad)
        return isinstance(txt, str), txt[:60]
    check("S8_24_prompt_block_corrupt_safe", t24)

    def t25():
        reset()
        us.save_relationship_profile(conn, "u", "p", 99, -3, None)
        row = us.get_relationship_profile(conn, "u", "p")
        return row and row["familiarity_level"] == 5 and row["familiarity_depth"] == 0, row
    check("S8_25_save_profile_clamped", t25)


def main() -> int:
    run_group("S1", 25, s1)
    run_group("S2", 25, s2)
    run_group("S3", 25, s3)
    run_group("S4", 25, s4)
    run_group("S5", 25, s5)
    run_group("S6", 25, s6)
    run_group("S7", 25, s7)
    run_group("S8", 25, s8)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {"suite": "K650", "generated_at": int(time.time() * 1000),
               "passed": passed, "failed": len(RESULTS) - passed, "total": len(RESULTS),
               "results": RESULTS}
    out = Path(os.environ.get("K650_ROUNDS_OUT") or (ROOT / "eval" / "autonomy" / "k650_rounds.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K650 TOTAL {passed}/{len(RESULTS)} (failed {len(RESULTS) - passed}) -> {out}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())