# -*- coding: utf-8 -*-
"""K649 连续 200 轮审计机器验收（小目标/仪式/纪念品/映射/小假期/安静/轻提醒/小本）。

8 组 × 25 项 = 200 项。运行：python -X utf8 scripts/test_k649_rounds.py
输出：eval/autonomy/k649_rounds.json（可用 K649_ROUNDS_OUT 指定路径）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k649-test-"))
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
TZ8 = timezone(timedelta(hours=8))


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
        import traceback
        traceback.print_exc()
    emitted = len(RESULTS) - start
    if emitted > expected:
        print(f"GROUP-OVER {label}: emitted {emitted} > {expected}", flush=True)
    while len(RESULTS) - start < expected:
        idx = len(RESULTS) - start + 1
        ck(f"{label}_PAD_{idx}", False, "group aborted before completing checks")


def ms_cn(y, mo, d, h=12, mi=0) -> int:
    return int(datetime(y, mo, d, h, mi, tzinfo=TZ8).timestamp() * 1000)


def local_ms(y, mo, d, h, mi=0) -> int:
    return int(time.mktime((y, mo, d, h, mi, 0, 0, 0, -1)) * 1000)


def clear_tables(conn, names) -> None:
    for t in names:
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    try:
        conn.commit()
    except Exception:
        pass


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db, settings_store
    from app.core import (
        micro_goals as mg, micro_life as ml, rituals as rit, souvenirs as sv,
        reaction_map as rm, forgiving_absence as fa, quiet_spell as qs,
        gentle_reminders as gr, daybook as dbk, weekbook as wb, daily_note as dn,
        curiosity_walk as cw, context_etiquette as ctx,
    )
    from app.core import world_state as ws
    from app.safety import foreground
    from app.api import features as feat
    import app.main as main_mod

    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45049))
    now = int(time.time() * 1000)

    # ============================================================
    # S1 micro_goals：数值/时间/统计/文案边界（25）
    # ============================================================
    def s1():
        clear_tables(conn, ("micro_goals", "world_ticks"))
        settings_store.set(mg.NUDGE_KEY, "0")
        ck("S1_01_num_nan_default", mg._num(float("nan"), 0.78) == 0.78, mg._num(float("nan"), 0.78))
        ck("S1_02_num_inf_default", mg._num("inf", 0.78) == 0.78)
        ck("S1_03_num_neginf_default", mg._num("-inf", 0.25) == 0.25)
        ck("S1_04_num_zero_kept", mg._num("0", 0.78) == 0.0)
        today = mg.day_key(now)
        mg.ensure_day(conn, now)
        ck("S1_05_goal_rows_blank_day_today", len(mg.goal_rows(conn, "   ")) == 2, len(mg.goal_rows(conn, "   ")))
        ck("S1_06_stats_blank_day_today", mg.stats_for_day(conn, "  ")["total"] == 2, mg.stats_for_day(conn, "  "))
        with db._lock:
            conn.execute(
                "INSERT INTO micro_goals(id,day_key,title,action,source,status,progress_ticks,target_ticks,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("s1_weird", today, "暂停的小事", "breathe", "template", "paused", 1, 20, now + 50, now + 50))
            conn.commit()
        st = mg.stats_for_day(conn, today)
        ck("S1_07_stats_other_count", st["other"] == 1 and st["total"] == 3, st)
        ck("S1_08_stats_total_sum", st["total"] == st["done"] + st["abandoned"] + st["open"] + st["other"], st)
        first = mg.goal_rows(conn, today)[0]
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks=-5, target_ticks=20, status='open' WHERE id=?", (first["id"],))
            conn.commit()
        cur = mg.current(conn) or {}
        ck("S1_09_current_negative_progress_clamped", cur.get("progress") == 0.0, cur)
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks=25, target_ticks=20 WHERE id=?", (first["id"],))
            conn.commit()
        cur = mg.current(conn) or {}
        ck("S1_10_current_over_target_clamped", cur.get("progress") == 1.0, cur)
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks='oops', target_ticks=20 WHERE id=?", (first["id"],))
            conn.commit()
        cur = mg.current(conn) or {}
        ck("S1_11_current_corrupt_progress_safe", cur.get("id") == first["id"] and cur.get("progress") == 0.0, cur)
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks=10, target_ticks='bad' WHERE id=?", (first["id"],))
            conn.commit()
        cur = mg.current(conn) or {}
        ck("S1_12_current_corrupt_target_default20", cur.get("progress") == 0.5, cur)
        ck("S1_13_material_blank_day", len(mg.material_for_diary("   ")) == 2, mg.material_for_diary("   "))
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks='bad' WHERE id=?", (first["id"],))
            conn.commit()
        ck("S1_14_material_corrupt_progress_safe", len(mg.material_for_diary(today)) == 2, mg.material_for_diary(today))
        snap_bad = mg.day_snapshot(conn, now, ensure=False)
        got = [g for g in snap_bad["goals"] if g["id"] == first["id"]][0]
        ck("S1_15_day_snapshot_corrupt_safe", got["progress_ticks"] == 0 and got["progress_pct"] == 0, got)
        clear_tables(conn, ("micro_goals",))
        snap0 = mg.day_snapshot(conn, now, ensure=False)
        ck("S1_16_day_snapshot_no_create", snap0["goals"] == [], snap0.get("stats"))
        snap1 = mg.day_snapshot(conn, now, ensure=True)
        ck("S1_17_day_snapshot_ensure_creates_two", len(snap1["goals"]) == 2, snap1.get("stats"))
        g0 = snap1["goals"][0]
        with db._lock:
            conn.execute("UPDATE micro_goals SET progress_ticks=10, target_ticks=20, status='open' WHERE id=?", (g0["id"],))
            conn.execute("UPDATE micro_goals SET status='abandoned', progress_ticks=5, target_ticks=20 WHERE id=?", (snap1["goals"][1]["id"],))
            conn.commit()
        snap2 = mg.day_snapshot(conn, now, ensure=False)
        gm = {g["id"]: g for g in snap2["goals"]}
        ck("S1_18_day_snapshot_pct_50", gm[g0["id"]]["progress_pct"] == 50, gm[g0["id"]])
        ck("S1_19_day_snapshot_abandoned_text",
           gm[snap1["goals"][1]["id"]]["status_text"] == "没做完，算了"
           and gm[snap1["goals"][1]["id"]]["progress_pct"] == 25, gm[snap1["goals"][1]["id"]])
        clear_tables(conn, ("micro_goals", "world_ticks"))
        mg.ensure_day(conn, now)
        ws.ensure_state(conn, now)
        with db._lock:
            conn.execute("UPDATE world_state SET energy='nan', rest=0.35 WHERE id='default'")
            conn.commit()
        adv = mg.advance(conn, now)
        prog = [r["progress_ticks"] for r in mg.goal_rows(conn, today)]
        ck("S1_20_advance_nan_energy_default", adv.get("done") == 0 and all(p == 1 for p in prog), {"adv": adv, "prog": prog})
        settings_store.set(mg.NUDGE_KEY, "-100")
        cd = mg.cooldown_state(1000)
        ck("S1_21_cooldown_negative_ignored", cd["cooldown_until"] == 0 and cd["cooldown_left_sec"] == 0, cd)
        settings_store.set(mg.NUDGE_KEY, "10000")
        cd = mg.cooldown_state(189000)
        ck("S1_22_cooldown_one_sec_left", cd["cooldown_until"] == 190000 and cd["cooldown_left_sec"] == 1, cd)
        cd = mg.cooldown_state(190000)
        ck("S1_23_cooldown_exact_expiry", cd["cooldown_until"] == 0 and cd["cooldown_left_sec"] == 0, cd)
        clear_tables(conn, ("micro_goals",))
        settings_store.set(mg.NUDGE_KEY, "0")
        ws.ensure_state(conn, now)
        with db._lock:
            conn.execute("UPDATE world_state SET energy=0.8, rest=0.35 WHERE id='default'")
            conn.commit()
        mg.ensure_day(conn, now)
        with db._lock:
            conn.execute("UPDATE micro_goals SET status='abandoned' WHERE day_key=?", (mg.day_key(now),))
            conn.commit()
        n_ab = ml.nudge(conn, now + 1000)
        ck("S1_24_nudge_abandoned_not_all_done",
           n_ab["result"]["nudged"] is False and n_ab["result"]["reason"] == "closed"
           and "放到一边" in n_ab["line"], n_ab)
        with db._lock:
            conn.execute("UPDATE micro_goals SET status='done' WHERE day_key=?", (mg.day_key(now),))
            conn.commit()
        n_done = ml.nudge(conn, now + 2000)
        ck("S1_25_nudge_all_done_regression",
           n_done["result"]["nudged"] is False and n_done["result"]["reason"] == "all_done", n_done["result"])

    # ============================================================
    # S2 rituals：开关/状态/损坏行/0 时间/时钟回拨（25）
    # ============================================================
    def s2():
        clear_tables(conn, ("ritual_log",))
        vals_false = [0.0, 0, "0.0", "false", ""]
        for i, v in enumerate(vals_false, 1):
            settings_store.set("ui.rituals", v)
            ck(f"S2_{i:02d}_enabled_false_{v!r}", rit.enabled() is False, rit.enabled())
        vals_true = ["1", "on", 1.0, True, "yes"]
        for i, v in enumerate(vals_true, 6):
            settings_store.set("ui.rituals", v)
            ck(f"S2_{i:02d}_enabled_true_{v!r}", rit.enabled() is True, rit.enabled())
        settings_store.set("ui.rituals", "1")

        def status_at(h, mi, day=23):
            return rit.today_status(conn, ms_cn(2026, 12, day, h, mi))

        s = status_at(8, 0)
        slots = {x["id"]: x for x in s["slots"]}
        ck("S2_11_0800_all_upcoming_next_morning",
           all(x["state"] == "upcoming" for x in s["slots"])
           and s["next"]["id"] == "morning_peek" and s["next"]["tomorrow"] is False, s["next"])
        s = status_at(8, 30)
        slots = {x["id"]: x for x in s["slots"]}
        ck("S2_12_0830_morning_now", slots["morning_peek"]["state"] == "now" and s["next"]["id"] == "morning_peek", s["next"])
        s = status_at(8, 44)
        ck("S2_13_0844_morning_still_now", {x["id"]: x for x in s["slots"]}["morning_peek"]["state"] == "now")
        s = status_at(8, 45)
        slots = {x["id"]: x for x in s["slots"]}
        ck("S2_14_0845_morning_missed_next_afternoon",
           slots["morning_peek"]["state"] == "missed" and slots["afternoon_stretch"]["state"] == "upcoming"
           and s["next"]["id"] == "afternoon_stretch", s["next"])
        s = status_at(15, 0)
        ck("S2_15_1500_afternoon_now", {x["id"]: x for x in s["slots"]}["afternoon_stretch"]["state"] == "now")
        s = status_at(22, 30)
        ck("S2_16_2230_night_now", {x["id"]: x for x in s["slots"]}["night_winddown"]["state"] == "now")
        s = status_at(23, 0)
        ck("S2_17_2300_next_morning_tomorrow",
           s["next"]["id"] == "morning_peek" and s["next"]["tomorrow"] is True, s["next"])
        for rid, h in (("morning_peek", 8), ("afternoon_stretch", 15), ("night_winddown", 22)):
            with db._lock:
                conn.execute("INSERT OR REPLACE INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                             ("2026-12-23", rid, ms_cn(2026, 12, 23, h, 30)))
                conn.commit()
        s = status_at(23, 0)
        ck("S2_18_all_done_next_morning",
           len(s["fired"]) == 3 and all(x["state"] == "done" for x in s["slots"])
           and s["next"]["id"] == "morning_peek" and s["next"]["tomorrow"] is True, s["next"])
        clear_tables(conn, ("ritual_log",))
        with db._lock:
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-23", "morning_peek", "oops"))
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-23", "afternoon_stretch", ms_cn(2026, 12, 23, 15, 5)))
            conn.commit()
        s = status_at(15, 10)
        slots = {x["id"]: x for x in s["slots"]}
        ck("S2_19_corrupt_row_does_not_wipe_others",
           slots["afternoon_stretch"]["state"] == "done" and slots["morning_peek"]["state"] == "missed"
           and any(x["id"] == "afternoon_stretch" for x in s["fired"]), s["fired"])
        clear_tables(conn, ("ritual_log",))
        with db._lock:
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-23", "morning_peek", 0))
            conn.commit()
        s = status_at(8, 35)
        ck("S2_20_fired_zero_not_done",
           {x["id"]: x for x in s["slots"]}["morning_peek"]["state"] == "now" and s["fired"] == [], s["fired"])
        clear_tables(conn, ("ritual_log",))
        ws.ensure_state(conn, ms_cn(2026, 12, 23, 8, 30))
        with db._lock:
            conn.execute("UPDATE world_state SET energy=0.05 WHERE id='default'")
            conn.commit()
        t830 = ms_cn(2026, 12, 23, 8, 30)
        r_low = rit.current(conn, t830)
        cnt = conn.execute("SELECT COUNT(*) FROM ritual_log WHERE day_key='2026-12-23'").fetchone()[0]
        ck("S2_21_current_low_energy_skips", r_low is None and cnt == 0, {"r": r_low, "cnt": cnt})
        with db._lock:
            conn.execute("UPDATE world_state SET energy=0.15 WHERE id='default'")
            conn.commit()
        r_ok = rit.current(conn, t830)
        ck("S2_22_current_energy_boundary_fires",
           bool(r_ok) and r_ok.get("ritual_id") == "morning_peek", r_ok)
        clear_tables(conn, ("ritual_log",))
        r1 = rit.current(conn, t830)
        r2 = rit.current(conn, t830 + 3000)
        r3 = rit.current(conn, t830 + rit.ACTIVE_MS + 1)
        fired = conn.execute("SELECT fired_at FROM ritual_log WHERE day_key='2026-12-23' AND ritual_id='morning_peek'").fetchone()
        ck("S2_23_current_single_fire_window",
           bool(r1) and bool(r2) and r3 is None and fired is not None and int(fired[0]) == t830,
           {"r1": bool(r1), "r2": bool(r2), "r3": r3, "fired": fired[0] if fired else None})
        clear_tables(conn, ("ritual_log",))
        with db._lock:
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-23", "morning_peek", 0))
            conn.commit()
        t835 = ms_cn(2026, 12, 23, 8, 35)
        r_fix = rit.current(conn, t835)
        fired = conn.execute("SELECT fired_at FROM ritual_log WHERE day_key='2026-12-23' AND ritual_id='morning_peek'").fetchone()
        ck("S2_24_current_fired_zero_refires",
           bool(r_fix) and fired is not None and int(fired[0]) == t835, {"r": r_fix, "fired": fired[0] if fired else None})
        clear_tables(conn, ("ritual_log",))
        with db._lock:
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-23", "morning_peek", t835 + 5000))
            conn.commit()
        r_roll = rit.current(conn, t835)
        ck("S2_25_current_clock_rollback_still_active", bool(r_roll) and r_roll.get("ritual_id") == "morning_peek", r_roll)

    # ============================================================
    # S3 souvenirs：非 dict/空白/模板/素材/limit（25）
    # ============================================================
    def s3():
        clear_tables(conn, (
            "souvenirs", "moments", "emotion_experiences", "emotion_feedback", "affect_state",
            "affect_events", "emotion_transitions", "relationship_ledger", "world_ticks", "world_state",
        ))
        ck("S3_01_settle_none", sv.settle_trip(None, now=ms_cn(2026, 12, 23))["error"] == "missing_trip_id")
        ck("S3_02_settle_list", sv.settle_trip(["x"], now=ms_cn(2026, 12, 23))["error"] == "missing_trip_id")
        ck("S3_03_settle_str", sv.settle_trip("abc", now=ms_cn(2026, 12, 23))["error"] == "missing_trip_id")
        ck("S3_04_settle_blank_id", sv.settle_trip({"id": "  "}, now=ms_cn(2026, 12, 23))["error"] == "missing_trip_id")
        tnow = ms_cn(2026, 12, 23, 12)
        r5 = sv.settle_trip({"id": "t5", "title": "西湖", "detail": "岸边风很大", "day": "2026-12-23"}, now=tnow)
        ck("S3_05_settle_valid",
           r5.get("ok") is True and r5.get("duplicate") is False and r5.get("day") == "2026-12-23"
           and r5.get("name") and r5.get("place") == "西湖", r5)
        r6 = sv.settle_trip({"id": "t5", "title": "西湖"}, now=tnow + 1000)
        ck("S3_06_settle_duplicate_idempotent",
           r6.get("duplicate") is True and r6.get("id") == r5.get("id")
           and conn.execute("SELECT COUNT(*) FROM souvenirs WHERE trip_id='t5'").fetchone()[0] == 1, r6)
        r7 = sv.settle_trip({"id": "t7", "title": "   "}, now=tnow)
        ck("S3_07_blank_place_fallback", r7.get("place") == "外面", r7)
        long_place = "很长的\n地方" + "啊" * 100
        r8 = sv.settle_trip({"id": "t8", "title": long_place}, now=tnow)
        ck("S3_08_place_clean_truncate", "\n" not in r8["place"] and len(r8["place"]) <= 80 and r8["place"].endswith("…"), r8["place"])
        water_names = {x[0] for x in sv._TEMPLATES["water"]}
        mountain_names = {x[0] for x in sv._TEMPLATES["mountain"]}
        old_names = {x[0] for x in sv._TEMPLATES["old"]}
        park_names = {x[0] for x in sv._TEMPLATES["park"]}
        r9 = sv.settle_trip({"id": "t9", "title": "西湖"}, now=tnow)
        ck("S3_09_template_water", r9["name"] in water_names, r9["name"])
        r10 = sv.settle_trip({"id": "t10", "title": "黄山"}, now=tnow)
        ck("S3_10_template_mountain", r10["name"] in mountain_names, r10["name"])
        r11 = sv.settle_trip({"id": "t11", "title": "古城"}, now=tnow)
        ck("S3_11_template_old", r11["name"] in old_names, r11["name"])
        r12 = sv.settle_trip({"id": "t12", "title": "广场"}, now=tnow)
        ck("S3_12_template_park", r12["name"] in park_names, r12["name"])
        ck("S3_13_template_deterministic",
           sv._pick_template("西湖", "风", "same-id") == sv._pick_template("西湖", "风", "same-id"))
        r14 = sv.settle_trip({"id": "t14", "day": "   "}, now=ms_cn(2026, 12, 23, 9))
        ck("S3_14_blank_day_fallback_now", r14.get("day") == "2026-12-23", r14.get("day"))
        ck("S3_15_day_from_ts_bool_empty", sv._day_from_ts(True) == "", sv._day_from_ts(True))
        with db._lock:
            conn.execute("INSERT INTO souvenirs(id,trip_id,name,place,note,day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("sid17", "t17", "旧东西", "公园", "旧", "", tnow))
            conn.commit()
        r17 = sv.settle_trip({"id": "t17", "day": "2026-12-22", "title": "公园"}, now=tnow)
        ck("S3_16_existing_blank_day_backfilled", r17.get("day") == "2026-12-22" and r17.get("duplicate") is True, r17)
        m_before = conn.execute("SELECT COUNT(*) FROM moments WHERE source_type='souvenir'").fetchone()[0]
        sv.settle_trip({"id": "t18", "title": "广场"}, now=tnow)
        m_mid = conn.execute("SELECT COUNT(*) FROM moments WHERE source_type='souvenir'").fetchone()[0]
        ck("S3_17_settle_creates_one_moment", m_mid == m_before + 1, (m_before, m_mid))
        sv.settle_trip({"id": "t18", "title": "广场"}, now=tnow + 500)
        m_after = conn.execute("SELECT COUNT(*) FROM moments WHERE source_type='souvenir'").fetchone()[0]
        ck("S3_18_duplicate_no_extra_moment", m_after == m_mid, (m_mid, m_after))
        with db._lock:
            conn.execute("INSERT INTO souvenirs(id,trip_id,name,place,note,day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("sid20", "t20", "小石子", "公园", "   ", "2026-12-20", tnow))
            conn.commit()
        m20 = sv.material_for_diary("2026-12-20")
        ck("S3_19_material_blank_note_fallback",
           len(m20) == 1 and "就摆在桌角" in m20[0] and "——。" not in m20[0], m20)
        with db._lock:
            conn.execute("INSERT INTO souvenirs(id,trip_id,name,place,note,day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("sid21", "t21", "", "广场", "好", "2026-12-20", tnow + 1))
            conn.commit()
        m21 = sv.material_for_diary("2026-12-20")
        ck("S3_20_material_blank_name_fallback",
           any("带了一个小东西——好" in x for x in m21), m21)
        with db._lock:
            conn.execute("INSERT INTO souvenirs(id,trip_id,name,place,note,day,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("sid22", "t22", "叶子", "", "好", "2026-12-20", tnow + 2))
            conn.commit()
        m22 = sv.material_for_diary("2026-12-20")
        ck("S3_21_material_blank_place_fallback",
           any("从外面回来，带了一个叶子" in x for x in m22), m22)
        ck("S3_22_material_blank_day_empty", sv.material_for_diary("   ") == [])
        li0 = sv.list_items(0)
        ck("S3_23_list_limit_zero_one", len(li0["items"]) == 1 and li0["count"] == 1, li0.get("count"))
        li_bad = sv.list_items("abc")
        ck("S3_24_list_invalid_limit_default", li_bad.get("ok") is True and li_bad.get("count", 0) <= 50, li_bad.get("count"))
        li_hi = sv.list_items(9999)
        ck("S3_25_list_limit_max_200", li_hi.get("count", 0) <= 200 and li_hi.get("ok") is True, li_hi.get("count"))

    # ============================================================
    # S4 reaction_map：状态归一/非字符串/坏计数/映射（25）
    # ============================================================
    def s4():
        settings_store.set(rm.SETTING_KEY, "")
        for s in rm.STATES:
            settings_store.set(s["key"], "")
        clear_tables(conn, ("action_state_stats",))
        items = rm.schema_items()
        ck("S4_01_schema_items_10", len(items) == 10 and all(x["type"] == "select" for x in items), len(items))
        ck("S4_02_get_map_empty", rm.get_map() == {}, rm.get_map())
        try:
            rm.set_mapping(["sleep"], "jump")
            err3 = None
        except Exception as exc:  # noqa: BLE001
            err3 = exc
        ck("S4_03_set_mapping_non_string_state", isinstance(err3, ValueError), repr(err3))
        rm.set_mapping(" travel ", "jump")
        snap = rm.snapshot()
        row = {x["state"]: x for x in snap["items"]}["travel"]
        ck("S4_04_state_whitespace_normalized", row["action"] == "jump" and settings_store.get(row["key"]) == "jump", row)
        rm.set_mapping("sleep", " jump ")
        ck("S4_05_action_whitespace_normalized", rm.get_map().get("sleep") == "jump", rm.get_map())
        try:
            rm.set_mapping("sleep", "no_such_action")
            err6 = None
        except Exception as exc:  # noqa: BLE001
            err6 = exc
        ck("S4_06_unknown_action_valueerror", isinstance(err6, ValueError), repr(err6))
        rm.set_mapping("sleep", None)
        ck("S4_07_clear_none", rm.get_map().get("sleep", "") == "")
        rm.set_mapping("sleep", "jump")
        rm.set_mapping("sleep", "default")
        ck("S4_08_clear_default", rm.get_map().get("sleep", "") == "")
        rm.set_mapping("sleep", "jump")
        rm.set_mapping("sleep", "")
        ck("S4_09_clear_empty", rm.get_map().get("sleep", "") == "")
        settings_store.set(rm.SETTING_KEY, '{"sleep":"write"}')
        settings_store.set("avatar.map.sleep", "")
        ck("S4_10_explicit_empty_key_beats_json", rm.get_map().get("sleep", "") == "", rm.get_map())
        settings_store.set(rm.SETTING_KEY, '{"sleep":"write"}')
        settings_store.set("avatar.map.sleep", "invalid_action")
        ck("S4_11_invalid_key_clears_json", rm.get_map().get("sleep", "") == "", rm.get_map())
        rm.set_mapping("sleep", "wave")
        ck("S4_12_override_strips_state", rm.override_for(" sleep ") == "wave", rm.override_for(" sleep "))
        ck("S4_13_override_non_string_safe", rm.override_for(["sleep"]) == "", rm.override_for(["sleep"]))
        d14 = rm.apply_to_decision(None)
        ck("S4_14_apply_none_safe", isinstance(d14, dict) and d14.get("state") == "free_day" and d14.get("default_id") == "" and d14.get("overridden") is False, d14)
        d15 = rm.apply_to_decision({"id": "sleep", "state": "sleep", "why": "base"})
        ck("S4_15_apply_mapping",
           d15["id"] == "wave" and d15["default_id"] == "sleep" and d15["overridden"] is True
           and d15["name"] == "打招呼", d15)
        d16 = rm.apply_to_decision(d15)
        ck("S4_16_apply_idempotent",
           d16["default_id"] == "sleep" and d16["why"].count("（按你的映射改成「") == 1, d16)
        d17 = rm.apply_to_decision({"id": "bubble", "state": "after_chat", "default_id": "bored", "why": "x"})
        ck("S4_17_default_id_preserved", d17.get("default_id") == "bored", d17)
        ck("S4_18_trigger_non_string_safe", rm.record_trigger(["sleep"], "jump", now=1000) == {})
        r19 = rm.record_trigger(" sleep ", "write", now=1000)
        ck("S4_19_trigger_whitespace_state", r19.get("state") == "sleep" and r19.get("triggered") == 1, r19)
        r20 = rm.record_trigger("bored", "bored", now=0)
        ck("S4_20_trigger_first_now_zero", r20.get("triggered") == 1 and r20.get("last_at") == 0, r20)
        r21 = rm.record_trigger("bored", "bubble", now=599)
        ck("S4_21_trigger_dedupe_599", r21.get("triggered") == 1 and r21.get("last_at") == 0
           and rm.stats().get("bored", {}).get("last_action") == "bubble", r21)
        r22 = rm.record_trigger("bored", "bubble", now=600)
        ck("S4_22_trigger_600_new", r22.get("triggered") == 2 and r22.get("last_at") == 600, r22)
        r23 = rm.record_trigger("bored", "write", now=100)
        ck("S4_23_trigger_clock_rollback", r23.get("triggered") == 3 and r23.get("last_at") == 100, r23)
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO action_state_stats(state,triggered,last_at,last_action) VALUES(?,?,?,?)",
                         ("bored", "oops", "bad", "x"))
            conn.commit()
        st = rm.stats()
        ck("S4_24_corrupt_stats_row_isolated",
           st.get("sleep", {}).get("triggered") == 1 and st.get("bored", {}).get("triggered") == 0, st)
        rm.set_mapping("sleep", "wave")
        payload = {"groups": [{"items": [{"key": "avatar.map.sleep", "label": "睡觉"}]}], "values": {"avatar.map.sleep": ""}}
        p1 = rm.decorate_settings_payload(payload)
        p2 = rm.decorate_settings_payload(p1)
        label = p2["groups"][0]["items"][0]["label"]
        ck("S4_25_decorate_idempotent_and_fill",
           label.count("（触发 ") == 1 and "（触发 1 次）" in label
           and p2["values"]["avatar.map.sleep"] == "wave", {"label": label, "values": p2["values"]})

    # ============================================================
    # S5 forgiving_absence：0 起点/bool/陈旧字段/窗口（25）
    # ============================================================
    def s5():
        settings_store.set(fa.KEY, "")
        ck("S5_01_int_bool_rejected", fa._int(True) == 0, fa._int(True))
        settings_store.set(fa.KEY, json.dumps({"started_at": True, "until": 9999999999999, "days": 1}))
        ck("S5_02_load_bool_started_rejected", fa.snapshot(now_ms=1000)["active"] is False, fa._load())
        now0 = 2_000_000
        settings_store.set(fa.KEY, json.dumps({
            "started_at": now0, "until": now0 + 86400000, "days": 1,
            "returned_at": now0 - 1000, "returned_days": 3}))
        data = fa._load()
        ck("S5_03_load_active_clears_stale_returned", data["returned_at"] == 0 and data["returned_days"] == 0 and data["until"] > 0, data)
        settings_store.set(fa.KEY, json.dumps({"started_at": now0, "until": now0 + 1000, "days": 2}))
        ck("S5_04_load_invalid_days_clears", fa._load()["until"] == 0 and fa._load()["days"] == 0)
        settings_store.set(fa.KEY, json.dumps({"started_at": now0, "until": now0, "days": 1}))
        ck("S5_05_load_until_le_started_clears", fa._load()["until"] == 0)
        settings_store.set(fa.KEY, json.dumps({"returned_at": now0, "returned_days": 0}))
        ck("S5_06_load_returned_days_zero_clears", fa._load()["returned_at"] == 0)
        settings_store.set(fa.KEY, "{bad json")
        ck("S5_07_load_malformed_empty", fa._load() == fa._empty())
        settings_store.set(fa.KEY, "[1,2]")
        ck("S5_08_load_nondict_empty", fa._load() == fa._empty())
        settings_store.set(fa.KEY, json.dumps({"started_at": -5, "until": -1, "days": -1}))
        ck("S5_09_load_negative_clamped", fa._load() == fa._empty())
        DAY = fa.DAY_MS
        t0 = 1_000_000
        s10 = fa.start(1, now_ms=t0)
        ck("S5_10_start_1_day",
           s10["phase"] == "away" and s10["active"] is True and s10["days"] == 1
           and s10["until"] == t0 + DAY and s10["remaining_ms"] == DAY, s10)
        s11 = fa.start(3, now_ms=t0)
        ck("S5_11_start_3_days", s11["until"] == t0 + 3 * DAY and s11["days"] == 3 and s11["remaining_ms"] == 3 * DAY, s11)
        s12 = fa.start(7, now_ms=t0)
        ck("S5_12_start_7_days", s12["until"] == t0 + 7 * DAY and s12["days"] == 7, s12)
        bad = []
        for v in (0, 2, 8, True, 1.0, None, [1]):
            try:
                fa.start(v, now_ms=t0)
                bad.append(v)
            except ValueError:
                pass
        ck("S5_13_start_invalid_days_rejected", bad == [], bad)
        okv = []
        for v in ("1", "3", "7", 1, 7, " 1 "):
            try:
                fa.start(v, now_ms=t0)
                okv.append(v)
            except Exception:
                pass
        ck("S5_14_start_valid_string_int", len(okv) == 6, okv)
        settings_store.set(fa.KEY, "")
        fa.start(1, now_ms=1)
        s15 = fa.snapshot(now_ms=1000)
        ck("S5_15_start_tiny_clock_persists",
           s15["active"] is True and s15["phase"] == "away" and s15["remaining_ms"] == DAY - 999, s15)
        calls = []
        t1 = 3_000_000
        with mock.patch.object(gr, "reset_for_grace", side_effect=lambda n=None: calls.append(n)):
            fa.start(1, now_ms=t1)
            s16 = fa.end_early(now_ms=t1 + 1000)
            ck("S5_16_end_early_returned_and_reset",
               s16["phase"] == "returned" and s16["welcome"] is True and s16["returned_at"] == t1 + 1000
               and s16["returned_days"] == 1 and calls[-1] == t1 + 1000, {"s": s16, "calls": calls})
            n_before = len(calls)
            s17 = fa.end_early(now_ms=t1 + 5000)
            ck("S5_17_end_early_idempotent",
               s17["returned_at"] == s16["returned_at"] and len(calls) == n_before, s17)
            settings_store.set(fa.KEY, "")
            n_before = len(calls)
            s18 = fa.end_early(now_ms=t1 + 9000)
            ck("S5_18_end_early_normal_no_reset",
               s18["phase"] == "normal" and len(calls) == n_before, s18)
            settings_store.set(fa.KEY, "")
            fa.start(1, now_ms=t1)
            calls.clear()
            s19 = fa.snapshot(now_ms=t1 + DAY)
            ck("S5_19_expiry_returns_and_resets",
               s19["phase"] == "returned" and s19["returned_at"] == t1 + DAY and s19["returned_days"] == 1
               and calls == [t1 + DAY], {"s": s19, "calls": calls})
            win_end = t1 + DAY + fa.WELCOME_WINDOW_MS
            s20a = fa.snapshot(now_ms=win_end)
            s20b = fa.snapshot(now_ms=win_end + 1)
            ck("S5_20_welcome_window_boundary",
               s20a["phase"] == "returned" and s20b["phase"] == "normal"
               and s20b["returned_at"] == 0 and s20b["returned_days"] == 0, {"a": s20a["phase"], "b": s20b["phase"]})
        settings_store.set(fa.KEY, "")
        t2 = 5_000_000
        b21 = fa.brief(now_ms=t2)
        ck("S5_21_brief_normal_fields",
           b21["phase"] == "normal" and b21["active"] is False and b21["welcome"] is False
           and b21["until"] == 0 and b21["until_text"] == "", b21)
        fa.start(3, now_ms=t2)
        b22 = fa.brief(now_ms=t2 + 1000)
        s22 = fa.snapshot(now_ms=t2 + 1000)
        ck("S5_22_brief_away_fields",
           b22["phase"] == "away" and b22["active"] is True and b22["until"] == t2 + 3 * DAY
           and b22["until_text"] != "" and s22["remaining_ms"] == 3 * DAY - 1000
           and s22["days"] == 3 and s22["away_line"], {"b": b22, "remaining": s22["remaining_ms"], "days": s22["days"]})
        ck("S5_23_allows_manual_channels",
           all(fa.allows(c, now_ms=t2 + 1000) is True for c in ("manual", "card", "open", "MANUAL")))
        ck("S5_24_allows_auto_and_unknown_blocked",
           fa.allows("proactive", now_ms=t2 + 1000) is False
           and fa.allows(None, now_ms=t2 + 1000) is False
           and fa.quiet_reason(now_ms=t2 + 1000) == "grace_away")
        fa.end_early(now_ms=t2 + 2000)
        ck("S5_25_allows_back_and_remaining_text",
           fa.allows("proactive", now_ms=t2 + 3000) is True
           and fa.quiet_reason(now_ms=t2 + 3000) == ""
           and fa._remaining_text(25 * 3600000) == "还有 1 天 1 小时"
           and fa._remaining_text(1) == "不到 1 小时")

    # ============================================================
    # S6 quiet_spell：0 起点/bool/损坏/窗口/文案（25）
    # ============================================================
    def s6():
        settings_store.set(qs.KEY, "")
        ck("S6_01_int_bool_rejected", qs._int(True) == 0, qs._int(True))
        settings_store.set(qs.KEY, json.dumps({"started_at": True, "until": 9999999999999, "minutes": 30}))
        ck("S6_02_load_bool_started_rejected", qs.snapshot(now_ms=1000)["active"] is False, qs._load())
        settings_store.set(qs.KEY, json.dumps({"started_at": 1000, "until": 1801000, "minutes": 30,
                                               "ended_at": 900, "ended_minutes": 60}))
        d3 = qs._load()
        ck("S6_03_load_active_clears_stale_ended", d3["ended_at"] == 0 and d3["ended_minutes"] == 0 and d3["until"] > 0, d3)
        settings_store.set(qs.KEY, json.dumps({"started_at": 1000, "until": 1801000, "minutes": 45}))
        ck("S6_04_load_invalid_minutes_clears", qs._load()["until"] == 0)
        settings_store.set(qs.KEY, json.dumps({"started_at": 1000, "until": 1000, "minutes": 30}))
        ck("S6_05_load_until_le_started_clears", qs._load()["until"] == 0)
        settings_store.set(qs.KEY, "{bad")
        ck("S6_06_load_malformed_empty", qs._load() == qs._empty())
        settings_store.set(qs.KEY, json.dumps({"ended_at": 1000, "ended_minutes": 0}))
        ck("S6_07_load_ended_minutes_zero_clears", qs._load()["ended_at"] == 0)
        t0 = 2_000_000
        s9 = qs.start(30, now_ms=t0)
        ck("S6_08_start_30_fields",
           s9["phase"] == "quiet" and s9["active"] is True and s9["minutes"] == 30
           and s9["until"] == t0 + 1800000 and s9["remaining_ms"] == 1800000, s9)
        s10 = qs.start(60, now_ms=t0)
        ck("S6_09_start_60_fields", s10["minutes"] == 60 and s10["remaining_ms"] == 3600000
           and s10["remaining_text"] == "还有 1 小时", s10)
        s11 = qs.start(120, now_ms=t0)
        ck("S6_10_start_120_fields", s11["minutes"] == 120 and s11["remaining_text"] == "还有 2 小时"
           and s11["quiet_label"] == "安静 2 小时", s11)
        bad = []
        for v in (0, 15, 30.0, True, " 30 ", "030", None, [30]):
            try:
                qs.start(v, now_ms=t0)
                bad.append(v)
            except ValueError:
                pass
        ck("S6_11_start_invalid_minutes_rejected", bad == [], bad)
        okv = []
        for v in (30, 60, 120, "30", "60", "120"):
            try:
                qs.start(v, now_ms=t0)
                okv.append(v)
            except Exception:
                pass
        ck("S6_12_start_valid_int_string", len(okv) == 6, okv)
        qs.start(30, now_ms=t0)
        qs.start(60, now_ms=t0 + 5000)
        s13 = qs.snapshot(now_ms=t0 + 6000)
        ck("S6_13_restart_resets_timer",
           s13["minutes"] == 60 and s13["until"] == t0 + 5000 + 3600000
           and s13["remaining_ms"] == 3599000, s13)
        s14 = qs.stop(now_ms=t0 + 7000)
        ck("S6_14_stop_ended",
           s14["phase"] == "ended" and s14["active"] is False and s14["ended_at"] == t0 + 7000
           and s14["ended_minutes"] == 60 and s14["until"] == 0, s14)
        s15 = qs.stop(now_ms=t0 + 12000)
        qs.reset_for_test()
        s16 = qs.snapshot(now_ms=t0 + 13000)
        ck("S6_15_stop_idempotent_and_reset",
           s15["ended_at"] == t0 + 7000 and s16["phase"] == "normal" and s16["ended_at"] == 0,
           {"s15": s15["ended_at"], "s16": s16["phase"]})
        settings_store.set(qs.KEY, "")
        s17 = qs.stop(now_ms=t0 + 20000)
        ck("S6_16_stop_normal_noop", s17["phase"] == "normal" and s17["ended_at"] == 0, s17)
        settings_store.set(qs.KEY, "")
        qs.start(30, now_ms=t0)
        s18 = qs.snapshot(now_ms=t0 + 1800000)
        ck("S6_17_expiry_ended_at_deadline",
           s18["phase"] == "ended" and s18["ended_at"] == t0 + 1800000 and s18["ended_minutes"] == 30, s18)
        win_end = t0 + 1800000 + qs.ENDED_WINDOW_MS
        s19a = qs.snapshot(now_ms=win_end)
        s19b = qs.snapshot(now_ms=win_end + 1)
        ck("S6_18_ended_window_boundary",
           s19a["phase"] == "ended" and s19b["phase"] == "normal" and s19b["ended_at"] == 0,
           {"a": s19a["phase"], "b": s19b["phase"]})
        settings_store.set(qs.KEY, "")
        qs.start(60, now_ms=t0)
        b20 = qs.brief(now_ms=t0 + 1000)
        sn20 = qs.snapshot(now_ms=t0 + 1000)
        ck("S6_19_brief_quiet_fields",
           b20["phase"] == "quiet" and b20["active"] is True and b20["minutes"] == 60
           and b20["until"] == t0 + 3600000 and b20["until_text"] != ""
           and sn20["remaining_ms"] == 3599000, {"b": b20, "remaining": sn20["remaining_ms"]})
        qs.stop(now_ms=t0 + 2000)
        b21 = qs.brief(now_ms=t0 + 3000)
        ck("S6_20_brief_ended_fields",
           b21["phase"] == "ended" and b21["active"] is False and b21["minutes"] == 0
           and b21["until"] == 0 and b21["until_text"] == "", b21)
        qs.start(30, now_ms=t0)
        ck("S6_21_allows_manual_true", all(qs.allows(c, now_ms=t0 + 1000) is True for c in ("manual", "card", "open")))
        ck("S6_22_allows_auto_false_and_reason",
           qs.allows("proactive", now_ms=t0 + 1000) is False
           and qs.allows(None, now_ms=t0 + 1000) is False
           and qs.quiet_reason(now_ms=t0 + 1000) == "quiet_spell")
        qs.stop(now_ms=t0 + 2000)
        ck("S6_23_after_stop_allows_auto",
           qs.allows("proactive", now_ms=t0 + 3000) is True and qs.quiet_reason(now_ms=t0 + 3000) == "")
        ck("S6_24_remaining_text_formats",
           qs._remaining_text(50 * 60000) == "还有 50 分钟"
           and qs._remaining_text(65 * 60000) == "还有 1 小时 5 分钟"
           and qs._remaining_text(1) == "还有 1 分钟")
        base = local_ms(2026, 12, 23, 12, 0)
        ck("S6_25_fmt_until_same_and_tomorrow",
           qs._fmt_until(base + 3600000, base) == "13:00"
           and qs._fmt_until(base + 86400000, base) == "明天 12:00",
           [qs._fmt_until(base + 3600000, base), qs._fmt_until(base + 86400000, base)])

    # ============================================================
    # S7 gentle_reminders：布尔容错/安静原因/调度/贪睡（25）
    # ============================================================
    def s7():
        def reset_gr():
            for k in ("water", "stand"):
                for suf in ("on", "minutes", "next_at", "pending", "snooze_until", "last_done_at"):
                    settings_store.set(gr._key(k, suf), "")
            settings_store.set("ui.focus_until", "")
            settings_store.set("ui.focus_auto", "0")
            settings_store.set("proactive.quiet_respect", "0")
            settings_store.set(fa.KEY, "")
            settings_store.set(qs.KEY, "")

        reset_gr()
        ck("S7_01_truthy_float_zero_false", gr._truthy(0.0) is False, gr._truthy(0.0))
        ck("S7_02_truthy_str_zero_float_false", gr._truthy("0.0") is False, gr._truthy("0.0"))
        ck("S7_03_truthy_garbage_default_false", gr._truthy("maybe") is False, gr._truthy("maybe"))
        ck("S7_04_truthy_none_default_true", gr._truthy(None, default=True) is True and gr._truthy(None) is False)
        ck("S7_05_norm_kind_strip_lower", gr._norm_kind(" WATER ") == "water")
        try:
            gr._norm_kind("tea")
            err6 = None
        except Exception as exc:  # noqa: BLE001
            err6 = exc
        ck("S7_06_norm_kind_invalid", isinstance(err6, ValueError), repr(err6))
        ck("S7_07_interval_default_60", gr._interval("water") == 60, gr._interval("water"))
        settings_store.set("reminder.water_minutes", "10")
        a = gr._interval("water")
        settings_store.set("reminder.water_minutes", "999")
        b = gr._interval("water")
        ck("S7_08_interval_clamped", a == 30 and b == 240, (a, b))
        settings_store.set("reminder.water_minutes", "60")
        settings_store.set("ui.focus_auto", "0")
        noon = local_ms(2026, 12, 23, 12, 0)
        with mock.patch.object(ctx, "quiet_reason", return_value=""), \
             mock.patch.object(fa, "quiet_reason", return_value=""), \
             mock.patch.object(qs, "quiet_reason", return_value=""):
            ck("S7_09_quiet_reason_noon_empty", gr._quiet_reason(noon) == "", gr._quiet_reason(noon))
            settings_store.set("ui.focus_until", str(noon + 1000))
            ck("S7_10_quiet_reason_focus", gr._quiet_reason(noon) == "focus", gr._quiet_reason(noon))
            settings_store.set("ui.focus_until", str(noon))
            ck("S7_11_quiet_reason_focus_boundary", gr._quiet_reason(noon) == "", gr._quiet_reason(noon))
            settings_store.set("ui.focus_until", "")
            settings_store.set("ui.focus_auto", "0.0")
            with mock.patch.object(foreground, "fullscreen_active", return_value=True):
                ck("S7_12_quiet_reason_focus_auto_float_zero", gr._quiet_reason(noon) == "", gr._quiet_reason(noon))
            settings_store.set("ui.focus_auto", "1")
            with mock.patch.object(foreground, "fullscreen_active", return_value=True):
                ck("S7_13_quiet_reason_fullscreen", gr._quiet_reason(noon) == "fullscreen", gr._quiet_reason(noon))
            settings_store.set("ui.focus_auto", "0")
            night = local_ms(2026, 12, 23, 23, 30)
            settings_store.set("proactive.quiet_respect", "1")
            ck("S7_14_quiet_reason_night", gr._quiet_reason(night) == "night", gr._quiet_reason(night))
            settings_store.set("proactive.quiet_respect", "0.0")
            ck("S7_15_quiet_reason_night_float_zero", gr._quiet_reason(night) == "", gr._quiet_reason(night))
            settings_store.set("proactive.quiet_respect", "0")
            reset_gr()
            for k in ("pending", "snooze_until", "next_at"):
                settings_store.set(gr._key("water", k), "1")
            d16 = gr._tick_kind("water", noon)
            vals = [settings_store.get(gr._key("water", k), "x") for k in ("pending", "snooze_until", "next_at")]
            ck("S7_16_tick_disabled_clears", d16["enabled"] is False and vals == ["0", "0", "0"], {"d": d16, "vals": vals})
            settings_store.set("reminder.water_on", "0.0")
            st17 = gr.status(noon)
            ck("S7_17_reminder_on_float_zero_disabled", st17["enabled"]["water"] is False, st17["enabled"])
            reset_gr()
            settings_store.set("reminder.water_on", "1")
            settings_store.set("reminder.water_minutes", "60")
            with mock.patch.object(ctx, "quiet_reason", return_value=""), \
                 mock.patch.object(fa, "quiet_reason", return_value=""), \
                 mock.patch.object(qs, "quiet_reason", return_value=""):
                st18 = gr.status(noon)
                w18 = [x for x in st18["items"] if x["kind"] == "water"][0]
                ck("S7_18_status_first_enables_next",
                   w18["enabled"] is True and w18["next_at"] == noon + 3600000 and w18["pending"] is False, w18)
                t_due = noon + 3600000 + 1000
                st19 = gr.status(t_due)
                w19 = [x for x in st19["items"] if x["kind"] == "water"][0]
                ck("S7_19_status_due_sets_pending",
                   w19["pending"] is True and w19["due"] is True and w19["next_at"] == t_due + 3600000
                   and len(st19["reminders"]) == 1 and st19["reminders"][0]["kind"] == "water", w19)
                settings_store.set("proactive.quiet_respect", "1")
                night2 = local_ms(2026, 12, 23, 23, 30)
                settings_store.set(gr._key("water", "pending"), "0")
                settings_store.set(gr._key("water", "next_at"), str(night2 - 1000))
                st20 = gr.status(night2)
                w20 = [x for x in st20["items"] if x["kind"] == "water"][0]
                ck("S7_20_night_suppresses_due",
                   st20["quiet"] == "night" and w20["pending"] is True and w20["suppressed"] == "night"
                   and w20["due"] is False and st20["reminders"] == [], w20)
                settings_store.set("proactive.quiet_respect", "0")
                t_ack = night2 + 5000
                st21 = gr.ack("water", now_ms=t_ack)
                w21 = [x for x in st21["items"] if x["kind"] == "water"][0]
                ck("S7_21_ack_resets",
                   w21["pending"] is False and w21["snooze_until"] == 0 and w21["last_done_at"] == t_ack
                   and w21["next_at"] == t_ack + 3600000, w21)
                settings_store.set(gr._key("water", "pending"), "0")
                settings_store.set(gr._key("water", "next_at"), str(t_ack + 3600000))
                st22 = gr.snooze("water", 10, now_ms=t_ack + 1000)
                w22 = [x for x in st22["items"] if x["kind"] == "water"][0]
                ck("S7_22_snooze_before_pending_noop",
                   w22["pending"] is False and w22["snooze_until"] == 0 and w22["due"] is False, w22)
                settings_store.set(gr._key("water", "pending"), "1")
                settings_store.set(gr._key("water", "next_at"), str(t_ack - 1000))
                st23 = gr.snooze("water", 10, now_ms=t_ack + 2000)
                w23 = [x for x in st23["items"] if x["kind"] == "water"][0]
                ck("S7_23_snooze_pending_suppressed",
                   w23["snooze_until"] == t_ack + 2000 + 600000 and w23["suppressed"] == "snoozed"
                   and w23["due"] is False and st23["reminders"] == [], w23)
                settings_store.set("reminder.water_stand_mode", "")
                st24 = gr.snooze("water", True, now_ms=t_ack + 3000)
                w24 = [x for x in st24["items"] if x["kind"] == "water"][0]
                ck("S7_24_snooze_bool_defaults_10",
                   w24["snooze_until"] == t_ack + 3000 + 600000, w24)
                settings_store.set(gr._key("water", "pending"), "garbage")
                settings_store.set(gr._key("water", "next_at"), str(t_ack + 3600000))
                st25 = gr.status(t_ack + 4000)
                w25 = [x for x in st25["items"] if x["kind"] == "water"][0]
                ck("S7_25_corrupt_pending_ignored",
                   w25["pending"] is False and w25["due"] is False and st25["reminders"] == [], w25)

    # ============================================================
    # S8 daybook/weekbook/daily_note：只读聚合与边界（25）
    # ============================================================
    def s8():
        mg._ensure_table(conn)
        rit._ensure_table(conn)
        cw._ensure_table(conn)
        dbk._ensure_marks(conn)
        clear_tables(conn, ("micro_goals", "ritual_log", "curiosity_walks", "daybook_marks"))
        today = "2026-12-23"
        tnow = ms_cn(2026, 12, 23, 12)

        def goal(gid, day, status="done", prog=5, target=16, title="小事"):
            conn.execute(
                "INSERT INTO micro_goals(id,day_key,title,action,source,status,progress_ticks,target_ticks,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (gid, day, title, "breathe", "template", status, prog, target, ms_cn(2026, 12, 23, 8), ms_cn(2026, 12, 23, 9)))

        with db._lock:
            goal("g21", "2026-12-21", "done", 16, 16, "整理桌边")
            goal("g20", "2026-12-20", "done", 16, 16, "伸个懒腰")
            conn.execute("INSERT INTO micro_goals(id,day_key,title,action,source,status,progress_ticks,target_ticks,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)",
                         ("g22bad", "2026-12-22", "坏数据", "breathe", "template", "paused", "oops", "bad", tnow, tnow))
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-21", "morning_peek", ms_cn(2026, 12, 21, 8, 30)))
            conn.execute("INSERT INTO ritual_log(day_key,ritual_id,fired_at) VALUES(?,?,?)",
                         ("2026-12-22", "morning_peek", "oops"))
            conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         ("w21", "2026-12-21", 1, "慢半拍的光", "小发现", "peek", "桌边观察", ms_cn(2026, 12, 21, 10)))
            conn.execute("INSERT INTO curiosity_walks(id,day_key,seq,title,detail,action,source,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         ("w22bad", "2026-12-22", "x", "坏发现", "d", "peek", "桌边观察", "y"))
            conn.execute("INSERT INTO micro_goals(id,day_key,title,action,source,status,progress_ticks,target_ticks,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)",
                         ("gfuture", "2026-12-24", "未来", "breathe", "template", "open", 0, 16, tnow, tnow))
            conn.commit()
        ck("S8_01_valid_day", dbk.valid_day("2026-12-23") == "2026-12-23")
        ck("S8_02_valid_day_trim", dbk.valid_day(" 2026-12-23 ") == "2026-12-23")
        ck("S8_03_valid_day_invalid",
           all(dbk.valid_day(x) == "" for x in ("2026-2-3", "2026-02-30", "", None, "2026-12-23T00:00")))
        days_bad = dbk.available_days(conn, "bad")
        ck("S8_04_available_days_invalid_today",
           "bad" not in days_bad and all(dbk.valid_day(d) for d in days_bad), days_bad[:5])
        days = dbk.available_days(conn, today)
        ck("S8_05_available_days_excludes_future", "2026-12-24" not in days and days[0] == today, days)
        ck("S8_06_available_days_contains_records", "2026-12-21" in days and "2026-12-22" in days, days)
        g22 = dbk._goals_for(conn, "2026-12-22")
        ck("S8_07_goals_corrupt_numbers_safe",
           len(g22) == 1 and g22[0]["progress_ticks"] == 0 and g22[0]["target_ticks"] == 0, g22)
        r22 = dbk._rituals_for(conn, "2026-12-22")
        ck("S8_08_rituals_corrupt_fired_safe",
           len(r22) == 1 and r22[0]["fired_at"] == 0 and r22[0]["hm"] == "", r22)
        w22 = dbk._discoveries_for(conn, "2026-12-22")
        ck("S8_09_discoveries_corrupt_fields_safe",
           len(w22) == 1 and w22[0]["seq"] == 0 and w22[0]["created_at"] == 0, w22)
        snap22 = dbk.snapshot(conn, tnow, "2026-12-22")
        sm22 = snap22["entry"]["summary"]
        ck("S8_10_unknown_status_normalized_open",
           g22[0]["status"] == "open" and g22[0]["status_text"] == "还在手边"
           and sm22["goals_open"] == 1 and sm22["goals_total"] == 1, {"g": g22[0], "sm": sm22})
        sf = dbk.snapshot(conn, tnow, "2026-12-25")
        ck("S8_11_snapshot_future_clamps_today", sf["day"] == today and sf["is_today"] is True, sf["day"])
        sb = dbk.snapshot(conn, tnow, "bad-day")
        ck("S8_12_snapshot_bad_clamps_today", sb["day"] == today and sb["is_today"] is True, sb["day"])
        s21 = dbk.snapshot(conn, tnow, "2026-12-21")
        ck("S8_13_snapshot_prev_next_nav",
           s21["prev_day"] == "2026-12-20" and s21["next_day"] == "2026-12-22", {"prev": s21["prev_day"], "next": s21["next_day"], "days": s21["days"]})
        ck("S8_14_snapshot_past_fields",
           s21["is_today"] is False and s21["entry"]["weekday"] == "周一"
           and s21["entry"]["summary"]["goals_done"] == 1
           and s21["entry"]["summary"]["walks_count"] == 1 and "慢半拍的光" in s21["entry"]["note"],
           {"weekday": s21["entry"]["weekday"], "note": s21["entry"]["note"]})
        b1 = dbk.set_bookmark(conn, tnow, "2026-12-21", True)
        created1 = conn.execute("SELECT created_at FROM daybook_marks WHERE day_key='2026-12-21'").fetchone()[0]
        b2 = dbk.set_bookmark(conn, tnow + 1000, "2026-12-21", True)
        created2 = conn.execute("SELECT created_at FROM daybook_marks WHERE day_key='2026-12-21'").fetchone()[0]
        ck("S8_15_bookmark_idempotent",
           b1["bookmarked"] is True and b2["bookmarked"] is True and created1 == created2 == tnow
           and "2026-12-21" in dbk.available_days(conn, today), (created1, created2))
        bf = dbk.set_bookmark(conn, tnow + 2000, "2026-12-21", "false")
        ck("S8_16_bookmark_string_false_unmarks",
           bf["bookmarked"] is False and "2026-12-21" not in dbk.available_days(conn, today) or
           not conn.execute("SELECT 1 FROM daybook_marks WHERE day_key='2026-12-21'").fetchone(), bf.get("bookmarked"))
        dbk.set_bookmark(conn, tnow + 3000, "2026-12-21", "1")
        bz = dbk.set_bookmark(conn, tnow + 4000, "2026-12-21", "0")
        ck("S8_17_bookmark_string_zero_unmarks", bz["bookmarked"] is False
           and conn.execute("SELECT 1 FROM daybook_marks WHERE day_key='2026-12-21'").fetchone() is None)
        bt = dbk.set_bookmark(conn, tnow + 5000, "2026-12-21", "true")
        ck("S8_18_bookmark_string_true_marks",
           bt["bookmarked"] is True
           and conn.execute("SELECT 1 FROM daybook_marks WHERE day_key='2026-12-21'").fetchone() is not None)
        bad_bm = []
        for day_bad in ("bad", "2026-12-24"):
            try:
                dbk.set_bookmark(conn, tnow, day_bad, True)
                bad_bm.append(day_bad)
            except ValueError:
                pass
        ck("S8_19_bookmark_bad_day_rejected", bad_bm == [], bad_bm)
        w_now = wb.snapshot(conn, tnow)
        ck("S8_20_weekbook_future_clamps",
           w_now["end_day"] == today and w_now["start_day"] == "2026-12-17"
           and len(w_now["days"]) == 7 and w_now["is_current"] is True, {"start": w_now["start_day"], "end": w_now["end_day"]})
        w_past = wb.snapshot(conn, tnow, "2026-12-19")
        ck("S8_21_weekbook_past_nav",
           w_past["end_day"] == "2026-12-19" and w_past["start_day"] == "2026-12-13"
           and w_past["is_current"] is False and w_past["next_end"] == today, w_past.get("next_end"))
        with db._lock:
            goal("g10", "2026-12-10", "done", 16, 16, "很久以前")
            conn.commit()
        w_old = wb.snapshot(conn, tnow, "2026-12-17")
        ck("S8_22_weekbook_has_older_nav",
           w_old["prev_end"] == "2026-12-10"
           and w_old["next_end"] == today, {"start": w_old["start_day"], "prev": w_old["prev_end"], "next": w_old["next_end"]})
        w_empty = wb.snapshot(conn, tnow, "2026-12-09")
        ck("S8_23_weekbook_empty_week",
           w_empty["totals"]["active_days"] == 0 and w_empty["highlight"] is None
           and "空白" in w_empty["summary"], {"totals": w_empty["totals"], "highlight": w_empty["highlight"], "summary": w_empty["summary"]})
        n1 = dn.daily_note("2026-12-23")
        n2 = dn.daily_note("2026-12-23")
        ck("S8_24_daily_note_deterministic",
           n1 == n2 and n1["ok"] is True and n1["season"] == 4
           and n1["date_label"].startswith("12月23日")
           and dn._season(date(2026, 1, 15)) == 4, n1)
        bad_note = None
        try:
            dn.daily_note("2026-02-30")
        except ValueError as exc:
            bad_note = exc
        ck("S8_25_daily_note_bad_day_raises", isinstance(bad_note, ValueError), repr(bad_note))

    run_group("S1", 25, s1)
    run_group("S2", 25, s2)
    run_group("S3", 25, s3)
    run_group("S4", 25, s4)
    run_group("S5", 25, s5)
    run_group("S6", 25, s6)
    run_group("S7", 25, s7)
    run_group("S8", 25, s8)

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {
        "suite": "K649",
        "generated_at": int(time.time() * 1000),
        "passed": passed,
        "failed": total - passed,
        "total": total,
        "results": RESULTS,
    }
    default_out = ROOT / "eval" / "autonomy" / "k649_rounds.json"
    out_path = Path(os.environ.get("K649_ROUNDS_OUT", str(default_out)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K649 TOTAL {passed}/{total} (failed {total - passed}) -> {out_path}", flush=True)
    return 0 if passed == total and total == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())