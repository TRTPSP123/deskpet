"""K357/K358 后端验证：桌宠「今天的小事」聚合层（微型目标 / 状态 / 小仪式 / 专注 / 陪一小步）。

运行：python -X utf8 scripts/test_k357_micro_life.py
输出：eval/autonomy/k357_micro_life_backend.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k357-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
TZ = timezone(timedelta(hours=8))


def ms(y, m, d, hh, mm):
    return int(datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp() * 1000)


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:320] if detail != "" else ""), flush=True)


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.api import features as feat
    from app.core import micro_goals as mg
    from app.core import micro_life as ml
    from app.core import rituals as rit
    from app.core import world_state as ws

    s.set("ui.focus_auto", "0")
    s.set("ui.rituals", "1")
    s.set("ui.micro_life_nudge_at", "0")
    s.set("ui.focus_session", "")
    conn = db.get_conn()
    t0 = ms(2026, 12, 21, 9, 0)

    paths = {getattr(r, "path", "") for r in feat.router.routes}
    ck("A1_routes_registered",
       {"/api/pet/micro-life", "/api/pet/micro-life/nudge"}.issubset(paths),
       sorted(p for p in paths if "micro-life" in p))

    snap = ml.snapshot(conn, t0)
    goals = snap.get("goals") or []
    ck("A2_snapshot_two_open_goals",
       snap.get("ok") is True and len(goals) == 2 and snap["stats"]["open"] == 2
       and snap["stats"]["total"] == 2 and all(g["status"] == "open" for g in goals),
       {"stats": snap.get("stats"), "goals": [g["title"] for g in goals]})
    ck("A3_goal_fields_progress_zero",
       all(g["progress_pct"] == 0 and g["progress_ticks"] == 0 and g["target_ticks"] >= 16
           and g["title"] and g["action"] and "做了个开头" in g["status_text"] for g in goals),
       goals)
    m = snap.get("mood") or {}
    ck("A4_mood_snapshot",
       m.get("mood_label") in ("calm", "happy", "excited", "down", "tired", "angry")
       and m.get("mood_text") and m.get("expression")
       and all(0.0 <= float(m.get(k, -1)) <= 1.0 for k in ("energy", "arousal", "curiosity", "competence", "autonomy")),
       m)

    r = snap.get("ritual") or {}
    slots = {x["id"]: x for x in (r.get("slots") or [])}
    ck("A5_ritual_status_morning_missed_next_afternoon",
       r.get("enabled") is True and len(slots) == 3
       and slots["morning_peek"]["state"] == "missed"
       and slots["afternoon_stretch"]["state"] == "upcoming"
       and slots["night_winddown"]["state"] == "upcoming"
       and (r.get("next") or {}).get("id") == "afternoon_stretch"
       and r["next"]["tomorrow"] is False,
       r.get("next"))
    r2 = rit.today_status(conn, ms(2026, 12, 21, 15, 5))
    ck("A6_ritual_window_now",
       {x["id"]: x for x in r2["slots"]}["afternoon_stretch"]["state"] == "now"
       and r2["next"]["id"] == "afternoon_stretch" and r2["next"]["tomorrow"] is False,
       r2.get("next"))

    n1 = ml.nudge(conn, t0)
    g1 = n1["snapshot"]["goals"]
    ck("A7_nudge_advances_one_tick_both",
       n1["result"]["nudged"] is True and n1["result"]["advanced"] == 2
       and all(g["progress_ticks"] == 1 and g["progress_pct"] >= 5 for g in g1)
       and n1["line"].startswith("小桌记下了") and n1["result"]["cooldown_left_sec"] == 180,
       n1["result"])
    n2 = ml.nudge(conn, t0 + 1000)
    g2 = n2["snapshot"]["goals"]
    ck("A8_nudge_cooldown_blocks",
       n2["result"]["nudged"] is False and n2["result"]["reason"] == "cooldown"
       and n2["result"]["cooldown_left_sec"] > 0 and all(g["progress_ticks"] == 1 for g in g2)
       and "再陪它" in n2["line"], n2["result"])
    n3 = ml.nudge(conn, t0 + mg.NUDGE_COOLDOWN_MS + 1000)
    ck("A9_nudge_after_cooldown",
       n3["result"]["nudged"] is True and all(g["progress_ticks"] == 2 for g in n3["snapshot"]["goals"]),
       n3["result"])

    # 完成第一件小事：competence 小幅上升、状态 done、进度 100
    first_id = n3["snapshot"]["goals"][0]["id"]
    target = n3["snapshot"]["goals"][0]["target_ticks"]
    with db._lock:
        conn.execute("UPDATE micro_goals SET progress_ticks=?, status='open' WHERE id=?", (target - 1, first_id))
        conn.commit()
    before_comp = float(ws.ensure_state(conn, t0).get("competence") or 0.5)
    n4 = ml.nudge(conn, t0 + 2 * mg.NUDGE_COOLDOWN_MS + 2000)
    g4 = n4["snapshot"]["goals"]
    after_comp = float(ws.ensure_state(conn, t0).get("competence") or 0.5)
    done_goal = [g for g in g4 if g["id"] == first_id][0]
    ck("A10_nudge_completes_goal",
       n4["result"]["done"] == 1 and done_goal["status"] == "done" and done_goal["progress_pct"] == 100
       and done_goal["status_text"] == "做完啦" and n4["snapshot"]["stats"]["done"] == 1
       and after_comp > before_comp,
       {"goal": done_goal, "done": n4["result"]["done"], "comp": [before_comp, after_comp]})

    # 精力太低：不硬推
    t_tired = t0 + 3 * mg.NUDGE_COOLDOWN_MS + 3000
    s.set("ui.micro_life_nudge_at", "0")
    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.1, tick_count=0, last_tick_at=? WHERE id='default'", (t_tired,))
        conn.commit()
    n5 = ml.nudge(conn, t_tired)
    ck("A11_tired_soft_refusal",
       n5["result"]["nudged"] is False and n5["result"]["reason"] == "tired"
       and "有点累" in n5["line"], n5["result"])

    # 全部做完：不硬推
    with db._lock:
        conn.execute("UPDATE world_state SET energy=0.8 WHERE id='default'")
        conn.execute("UPDATE micro_goals SET status='done', progress_ticks=target_ticks WHERE day_key=?", (mg.day_key(t_tired),))
        conn.commit()
    s.set("ui.micro_life_nudge_at", "0")
    n6 = ml.nudge(conn, t_tired + 1000)
    ck("A12_all_done_soft_message",
       n6["result"]["reason"] == "all_done" and "都做完啦" in n6["line"]
       and all(g["status"] == "done" for g in n6["snapshot"]["goals"]), n6["result"])

    # 仪式日志：触发后槽位 done + fired 列表显示 HH:MM；不改当前状态只读
    t_after = ms(2026, 12, 21, 15, 6)
    r_before = rit.today_status(conn, t_after)
    with db._lock:
        conn.execute("INSERT OR REPLACE INTO ritual_log(day_key, ritual_id, fired_at) VALUES(?,?,?)",
                     (mg.day_key(t_after), "afternoon_stretch", t_after - 60000))
        conn.commit()
    r_after = rit.today_status(conn, t_after)
    slot_after = {x["id"]: x for x in r_after["slots"]}["afternoon_stretch"]
    ck("A13_ritual_fired_marked_done",
       slot_after["state"] == "done" and slot_after["fired_hm"] == "15:05"
       and any(x["id"] == "afternoon_stretch" and x["hm"] == "15:05" for x in r_after["fired"])
       and len(r_before["fired"]) == 0, {"slot": slot_after, "fired": r_after["fired"]})

    # 偏好确定性 + 边界文案 + 无主动消息/无对话写入
    snap_a = ml.snapshot(conn, t0 + 5000)
    snap_b = ml.snapshot(conn, t0 + 5000)
    msg_before = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    ml.snapshot(conn, t0 + 9000)
    msg_after = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    ck("A14_preference_deterministic_limits_no_messages",
       snap_a["preference"] == snap_b["preference"] and len(snap_a["preference"]) <= 24
       and "不会的事" in snap_a["limits_note"] and msg_before == msg_after == 0,
       {"pref": snap_a["preference"], "messages": [msg_before, msg_after]})

    # 专注陪伴状态透传（focus_session_status 按真实当前时间计算）
    now_real = int(time.time() * 1000)
    s.set("ui.focus_session", json.dumps({"minutes": 25, "started_at": now_real, "until": now_real + 25 * 60000,
                                          "done_pending": False, "closed": False}))
    snap_f = ml.snapshot(conn, now_real)
    ck("A15_focus_status_passed_through",
       snap_f["focus"]["on"] is True and snap_f["focus"]["minutes"] == 25
       and 24 <= snap_f["focus"]["left_min"] <= 25 and snap_f["focus"]["done_pending"] is False,
       snap_f["focus"])
    s.set("ui.focus_session", json.dumps({"minutes": 25, "started_at": now_real - 26 * 60000,
                                          "until": now_real - 60000,
                                          "done_pending": False, "closed": False}))
    snap_f2 = ml.snapshot(conn, now_real)
    ck("A16_focus_done_pending_passed",
       snap_f2["focus"]["on"] is False and snap_f2["focus"]["done_pending"] is True, snap_f2["focus"])
    s.set("ui.focus_session", "")

    # 次日切换：旧日未完成温和 abandoned，新的一天生成 2 个新目标
    with db._lock:
        conn.execute("UPDATE micro_goals SET status='open', progress_ticks=0 WHERE day_key='2026-12-21'")
        conn.commit()
    next_day = ms(2026, 12, 22, 9, 0)
    snap_n = ml.snapshot(conn, next_day)
    ck("A17_next_day_new_goals_old_abandoned",
       snap_n["day"] == "2026-12-22" and len(snap_n["goals"]) == 2
       and all(g["status"] == "open" for g in snap_n["goals"])
       and conn.execute("SELECT COUNT(*) FROM micro_goals WHERE day_key='2026-12-21' AND status='abandoned'").fetchone()[0] >= 1,
       {"day": snap_n["day"], "goals": [g["title"] for g in snap_n["goals"]]})

    # 路由函数直接调用也通
    s.set("ui.focus_auto", "0")
    r_get = feat.pet_micro_life()
    r_post = feat.pet_micro_life_nudge()
    ck("A18_route_functions_ok",
       r_get.get("ok") is True and len(r_get.get("goals") or []) == 2
       and r_post.get("ok") is True and "result" in r_post and "snapshot" in r_post,
       {"get": r_get.get("day"), "post": r_post.get("result")})

    # 关闭小仪式：只读标志为 false，不报错
    s.set("ui.rituals", "0")
    r_off = rit.today_status(conn, t0)
    ck("A19_ritual_disabled_flag", r_off["enabled"] is False and len(r_off["slots"]) == 3, r_off.get("enabled"))
    s.set("ui.rituals", "1")

    out = {
        "script": "test_k357_micro_life.py",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": sum(1 for x in RESULTS if x["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }
    dst = ROOT / "eval" / "autonomy" / "k357_micro_life_backend.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["passed"] == out["total"] else 1


if __name__ == "__main__":
    sys.exit(main())