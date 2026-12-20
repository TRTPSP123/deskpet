"""K377–K381 后端验证：桌宠「自己的小时间 · 小发现」（本地确定性探索 / 冷却 / 小本 / 状态增量）。

运行：python -X utf8 scripts/test_k377_curiosity_walk.py
输出：eval/autonomy/k377_curiosity_walk_backend.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k377-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
TZ = timezone(timedelta(hours=8))
ALLOWED_SOURCES = {"桌边观察", "小念头", "小实验"}
ALLOWED_ACTIONS = {"peek", "breathe", "sit", "look_around", "write", "bored", "yawn", "idle"}


def ms(y, m, d, hh, mm, ss=0):
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=TZ).timestamp() * 1000)


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:360] if detail != "" else ""), flush=True)


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.api import features as feat
    from app.core import curiosity_walk as cw
    from app.core import world_state as ws

    s.set("ui.curiosity_walk_at", "0")
    conn = db.get_conn()
    t0 = ms(2026, 12, 21, 9, 0)

    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_routes_registered",
       {"/api/pet/curiosity", "/api/pet/curiosity/walk"}.issubset(paths),
       sorted(p for p in paths if "curiosity" in p))

    snap0 = cw.snapshot(conn, t0)
    today0 = snap0.get("today") or {}
    ck("A2_snapshot_empty_shape",
       snap0.get("ok") is True and snap0.get("day") == "2026-12-21"
       and today0.get("count") == 0 and today0.get("cap") == 3 and today0.get("left") == 3
       and today0.get("latest") is None and today0.get("items") == []
       and snap0.get("recent") == [] and snap0.get("stats", {}).get("total") == 0
       and snap0.get("cooldown", {}).get("cooldown_left_sec") == 0
       and "不联网" in (snap0.get("limits_note") or "")
       and snap0.get("mood", {}).get("curiosity") == 0.55,
       {"today": today0, "cooldown": snap0.get("cooldown"), "mood": snap0.get("mood")})

    cnt_rows = conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0]
    ticks_before = conn.execute("SELECT tick_count FROM world_state WHERE id='default'").fetchone()[0]
    cw.snapshot(conn, t0 + 1000)
    cnt_rows2 = conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0]
    ticks_after = conn.execute("SELECT tick_count FROM world_state WHERE id='default'").fetchone()[0]
    ck("A3_snapshot_read_only",
       cnt_rows == cnt_rows2 == 0 and ticks_before == ticks_after == 0,
       {"rows": [cnt_rows, cnt_rows2], "ticks": [ticks_before, ticks_after]})

    st_before = dict(ws.ensure_state(conn, t0))
    w1 = cw.walk(conn, t0)
    r1 = w1["result"]
    d1 = r1.get("discovery") or {}
    ck("A4_first_walk_success",
       r1.get("walked") is True and r1.get("reason") == "ok" and r1.get("today_count") == 1
       and r1.get("cap") == 3 and r1.get("cooldown_left_sec") == 300
       and d1.get("title") and d1.get("detail") and d1.get("source") in ALLOWED_SOURCES
       and d1.get("action") in ALLOWED_ACTIONS and d1.get("hm") == "09:00"
       and w1["snapshot"]["today"]["count"] == 1
       and w1["snapshot"]["today"]["latest"]["title"] == d1.get("title")
       and "小发现" in w1["line"],
       {"result": r1, "line": w1["line"]})

    w2_early = cw.walk(conn, t0 + 60 * 1000)
    r2e = w2_early["result"]
    ck("A5_cooldown_blocks",
       r2e.get("walked") is False and r2e.get("reason") == "cooldown"
       and r2e.get("cooldown_left_sec") == 240 and r2e.get("today_count") == 1
       and "过" in w2_early["line"]
       and conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0] == 1,
       {"result": r2e, "line": w2_early["line"]})

    t1 = t0 + cw.WALK_COOLDOWN_MS + 1000
    w2 = cw.walk(conn, t1)
    r2 = w2["result"]
    d2 = r2.get("discovery") or {}
    ck("A6_after_cooldown_second_walk_distinct",
       r2.get("walked") is True and r2.get("today_count") == 2
       and d2.get("title") and d2.get("title") != d1.get("title")
       and d2.get("hm") == "09:05",
       {"first": d1.get("title"), "second": d2.get("title"), "result": r2})

    st_after = dict(ws.ensure_state(conn, t1))
    tick_row = conn.execute(
        "SELECT * FROM world_ticks WHERE cause_event_id LIKE 'curiosity:walk:%' ORDER BY tick_at DESC LIMIT 1"
    ).fetchone()
    ck("A7_state_delta_and_trace",
       float(st_after["curiosity"]) < float(st_before["curiosity"]) - 0.04
       and float(st_after["autonomy"]) > float(st_before["autonomy"]) + 0.02
       and float(st_after["competence"]) > float(st_before["competence"]) + 0.01
       and float(st_after["valence"]) > float(st_before["valence"]) + 0.02
       and tick_row is not None and tick_row["cause_type"] == "curiosity_walk"
       and str(tick_row["cause_event_id"]).startswith("curiosity:walk:2026-12-21:"),
       {"before": {k: st_before.get(k) for k in ("curiosity", "autonomy", "competence", "valence")},
        "after": {k: st_after.get(k) for k in ("curiosity", "autonomy", "competence", "valence")},
        "cause": dict(tick_row)["cause_event_id"] if tick_row else ""})

    t2 = t0 + 2 * cw.WALK_COOLDOWN_MS + 2000
    w3 = cw.walk(conn, t2)
    r3 = w3["result"]
    d3 = r3.get("discovery") or {}
    titles3 = [x["title"] for x in w3["snapshot"]["today"]["items"]]
    ck("A8_third_walk_three_distinct",
       r3.get("walked") is True and r3.get("today_count") == 3 and len(set(titles3)) == 3
       and w3["snapshot"]["today"]["left"] == 0,
       {"titles": titles3, "left": w3["snapshot"]["today"]["left"]})

    t3 = t0 + 3 * cw.WALK_COOLDOWN_MS + 3000
    w4 = cw.walk(conn, t3)
    r4 = w4["result"]
    last_set = s.get(cw.WALK_KEY, "0")
    ck("A9_daily_cap_full",
       r4.get("walked") is False and r4.get("reason") == "full"
       and r4.get("today_count") == 3 and r4.get("cap") == 3
       and "明天" in w4["line"] and "3" in w4["line"]
       and conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0] == 3
       and str(last_set) == str(t2),
       {"result": r4, "line": w4["line"], "last_set": last_set, "t2": t2})

    next_day = ms(2026, 12, 22, 9, 0)
    snap_next = cw.snapshot(conn, next_day)
    rec = snap_next.get("recent") or []
    ck("A10_cross_day_and_recent_order",
       snap_next["today"]["count"] == 0 and snap_next["today"]["left"] == 3
       and len(rec) == 3 and rec[0]["title"] == d3.get("title") and rec[-1]["title"] == d1.get("title")
       and all(x["day"] == "2026-12-21" and x["day_short"] == "12月21日" for x in rec)
       and snap_next["stats"]["total"] == 3 and snap_next["stats"]["days"] == 1,
       {"today": snap_next["today"]["count"], "recent": [x["title"] for x in rec], "stats": snap_next["stats"]})

    w5 = cw.walk(conn, next_day + 1000)
    r5 = w5["result"]
    snap_next2 = w5["snapshot"]
    ck("A11_new_day_walk_and_recent_excludes_today",
       r5.get("walked") is True and r5.get("today_count") == 1
       and r5["discovery"]["day"] == "2026-12-22"
       and len(snap_next2["recent"]) == 3
       and all(x["day"] < "2026-12-22" for x in snap_next2["recent"])
       and snap_next2["stats"]["total"] == 4 and snap_next2["stats"]["days"] == 2,
       {"result": r5, "recent": [x["title"] for x in snap_next2["recent"]], "stats": snap_next2["stats"]})

    # 精力太低：温和拒绝，不写冷却
    s.set(cw.WALK_KEY, "0")
    t_tired = next_day + cw.WALK_COOLDOWN_MS + 2000
    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.1, rest=0.35, last_tick_at=? WHERE id='default'", (t_tired,))
        conn.commit()
    wt = cw.walk(conn, t_tired)
    rt = wt["result"]
    ck("A12_tired_low_energy_soft_refusal",
       rt.get("walked") is False and rt.get("reason") == "tired" and "累" in wt["line"]
       and rt.get("cooldown_left_sec") == 0 and str(s.get(cw.WALK_KEY, "0")) == "0"
       and conn.execute("SELECT COUNT(*) FROM curiosity_walks WHERE day_key='2026-12-22'").fetchone()[0] == 1,
       {"result": rt, "line": wt["line"], "key": s.get(cw.WALK_KEY, "0")})

    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.8, rest=0.85 WHERE id='default'")
        conn.commit()
    wt2 = cw.walk(conn, t_tired + 1000)
    ck("A13_tired_high_rest_soft_refusal",
       wt2["result"].get("reason") == "tired" and wt2["result"].get("walked") is False
       and str(s.get(cw.WALK_KEY, "0")) == "0", wt2["result"])

    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.8, rest=0.35 WHERE id='default'")
        conn.commit()
    wok = cw.walk(conn, t_tired + 2000)
    ck("A14_tired_does_not_burn_cooldown_then_ok",
       wok["result"].get("walked") is True and wok["result"].get("today_count") == 2
       and str(s.get(cw.WALK_KEY, "0")) == str(t_tired + 2000), wok["result"])

    before_rows = conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0]
    before_ticks = conn.execute("SELECT COUNT(*) FROM world_ticks").fetchone()[0]
    cw.snapshot(conn, t_tired + 3000)
    after_rows = conn.execute("SELECT COUNT(*) FROM curiosity_walks").fetchone()[0]
    after_ticks = conn.execute("SELECT COUNT(*) FROM world_ticks").fetchone()[0]
    ck("A15_snapshot_no_insert_no_tick",
       before_rows == after_rows and before_ticks == after_ticks,
       {"rows": [before_rows, after_rows], "ticks": [before_ticks, after_ticks]})

    # 路由函数直接调用：真实时钟下重置冷却后应能成功
    s.set(cw.WALK_KEY, "0")
    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.8, rest=0.35 WHERE id='default'")
        conn.commit()
    rg = feat.pet_curiosity()
    rp = feat.pet_curiosity_walk()
    ck("A16_route_functions_ok",
       rg.get("ok") is True and "today" in rg and "recent" in rg
       and rp.get("ok") is True and "result" in rp and "snapshot" in rp and "line" in rp,
       {"get_day": rg.get("day"), "walk": rp.get("result")})

    # 无对话写入 / 无主动消息表变化
    msg_cnt = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    ck("A17_no_messages_written", msg_cnt == 0, {"messages": msg_cnt})

    tpl_a = cw._pick_template("2026-12-23", set())
    tpl_b = cw._pick_template("2026-12-23", set())
    tpl_c = cw._pick_template("2026-12-23", {tpl_a[0]})
    ck("A18_template_deterministic_and_no_repeat",
       tpl_a == tpl_b and tpl_c[0] != tpl_a[0], {"a": tpl_a[0], "c": tpl_c[0]})

    ck("A19_catalog_well_formed",
       len(cw.DISCOVERIES) >= 18
       and all(len(t) == 4 and t[0] and t[1] and t[3] in ALLOWED_SOURCES and t[2] in ALLOWED_ACTIONS
               for t in cw.DISCOVERIES)
       and len({t[0] for t in cw.DISCOVERIES}) == len(cw.DISCOVERIES),
       {"count": len(cw.DISCOVERIES)})

    # 边界：冷却中不消耗设置、状态增量幅度受控；不产生任何用户任务字段
    st_final = dict(ws.ensure_state(conn, t_tired + 3000))
    ck("A20_state_bounded_and_no_task_fields",
       all(0.0 <= float(st_final.get(k, -1)) <= 1.0 for k in ("curiosity", "autonomy", "competence", "valence"))
       and "task" not in json.dumps(rp.get("result") or {}, ensure_ascii=False).lower()
       and cw.LIMITS_NOTE == "它只在桌边和手边转一转，不联网、不编外面的大事。",
       {k: st_final.get(k) for k in ("curiosity", "autonomy", "competence", "valence")})

    out = {
        "script": "test_k377_curiosity_walk.py",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": sum(1 for x in RESULTS if x["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }
    dst = ROOT / "eval" / "autonomy" / "k377_curiosity_walk_backend.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["passed"] == out["total"] else 1


if __name__ == "__main__":
    sys.exit(main())