# -*- coding: utf-8 -*-
"""K644 继续完善（K640 五项功能第五轮补漏）机器验收。

覆盖：
- T01–T02：刚出门不到 1 分钟（away_minutes=0）时 /api/pet/action 仍按 travel 状态走，且可套用 travel 映射
- T03–T04：activity.current(now=...) 整条链路按传入时间算（历史日期出行中/到期结算），不再偷看真实时钟
- G21：老群 members JSON 重复 id 在 get_group / API 层统一去重（舞台/成员列表/自动聊人数一致）
- G22：group.html 同步动作只重画舞台，不调 renderMain（避免聊天滚动条被拽到底）

运行：python -X utf8 scripts/test_k644_followup.py
输出：eval/autonomy/k644_followup.json
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k644-test-"))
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
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:260] if detail != "" else ""), flush=True)


def main() -> int:
    from fastapi.testclient import TestClient
    from app import db
    from app.core import group_chat
    from app.memory import activity
    from app.core import souvenirs
    import app.main as main_mod

    client = TestClient(main_mod.app, client=("127.0.0.1", 45004))
    conn = db.get_conn()
    tz = datetime.timezone(datetime.timedelta(hours=8))

    # ---------- T：刚出门 0 分钟仍走 travel 状态 ----------
    try:
        fake_travel = {"kind": "travel", "label": "出门走走", "title": "巢湖边",
                       "detail": "出门在外。", "feeling": "", "away_minutes": 0, "duration_min": 90}
        with mock.patch.object(activity, "current", return_value=fake_travel):
            r = client.get("/api/pet/action")
            d = r.json()
        ck("T01_travel_first_minute_action",
           r.status_code == 200 and d.get("id") == "travel" and d.get("state") == "travel" and d.get("default_id") == "travel",
           {k: d.get(k) for k in ("id", "state", "default_id", "overridden")})

        r = client.post("/api/pet/reaction-map", json={"state": "travel", "action": "wave"})
        with mock.patch.object(activity, "current", return_value=fake_travel):
            r2 = client.get("/api/pet/action")
            d2 = r2.json()
        snap = client.get("/api/pet/reaction-map").json()
        row = next((x for x in snap.get("items") or [] if x.get("state") == "travel"), {})
        ck("T02_travel_first_minute_uses_mapping",
           r.status_code == 200 and d2.get("id") == "wave" and d2.get("state") == "travel"
           and d2.get("default_id") == "travel" and d2.get("overridden") is True
           and int(row.get("triggered") or 0) >= 1 and row.get("last_action") == "wave",
           {"id": d2.get("id"), "state": d2.get("state"), "overridden": d2.get("overridden"),
            "triggered": row.get("triggered"), "last_action": row.get("last_action")})
        client.post("/api/pet/reaction-map", json={"state": "travel", "action": ""})
    except Exception as exc:  # noqa: BLE001
        ck("T_exception", False, repr(exc))

    # ---------- A：activity.current 按传入 now 算 ----------
    try:
        activity.ensure(conn)
        souvenirs._conn()   # 懒建 souvenirs 表
        past_day = datetime.datetime.now(tz).date() - datetime.timedelta(days=2)
        past_s = past_day.strftime("%Y-%m-%d")
        trip_start = datetime.datetime(past_day.year, past_day.month, past_day.day, 13, 0, tzinfo=tz)
        trip_ms = int(trip_start.timestamp() * 1000)
        with db._lock:
            conn.execute("DELETE FROM activity_log")
            conn.execute("DELETE FROM messages")
            conn.execute(
                "INSERT OR REPLACE INTO activity_log(id, session_id, day, time, kind, title, detail, feeling, source, duration_min, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("act-trip-k644", "", past_s, trip_ms, "travel", "巢湖边", "看水", "风有点大", "local", 240, trip_ms),
            )
            conn.commit()
        mid_dt = trip_start + datetime.timedelta(minutes=120)   # 15:00，已走 120 分钟
        end_dt = trip_start + datetime.timedelta(minutes=270)   # 17:30，已超 240 分钟
        cur_mid = activity.current("", now=mid_dt)
        sv_mid = conn.execute("SELECT COUNT(*) c FROM souvenirs WHERE trip_id=?", ("act-trip-k644",)).fetchone()["c"]
        ck("T03_current_uses_passed_now_travel",
           cur_mid.get("kind") == "travel" and cur_mid.get("away_minutes") == 120
           and cur_mid.get("duration_min") == 240 and sv_mid == 0,
           {"kind": cur_mid.get("kind"), "away": cur_mid.get("away_minutes"), "sv": sv_mid})
        cur_end = activity.current("", now=end_dt)
        sv_row = conn.execute("SELECT name, day FROM souvenirs WHERE trip_id=?", ("act-trip-k644",)).fetchone()
        end_ms = int(end_dt.timestamp() * 1000)
        ck("T04_current_uses_passed_now_settle",
           cur_end.get("kind") == "desk" and sv_row is not None and sv_row["day"] == past_s
           and cur_end.get("time") == end_ms and "带回来一个" in (cur_end.get("detail") or ""),
           {"kind": cur_end.get("kind"), "day": sv_row["day"] if sv_row else None, "time": cur_end.get("time")})
    except Exception as exc:  # noqa: BLE001
        ck("A_exception", False, repr(exc))

    # ---------- G：老群重复成员统一去重 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k644dup"
        now_ms = int(time.time() * 1000)
        gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
                      (gid, "重复成员老群", json.dumps(["a", "a", "b"]), now_ms, now_ms))
        gconn.commit()
        fake = {
            "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
            "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
        }
        with mock.patch.object(group_chat, "_char_map", return_value=fake):
            r = client.get(f"/api/groups/{gid}")
            d = r.json()
            rl = client.get("/api/groups")
            dl = rl.json()
        grp = d.get("group") or {}
        mids = grp.get("member_ids") or []
        mems = [m.get("id") for m in (grp.get("members") or [])]
        list_grp = next((x for x in (dl.get("groups") or []) if x.get("id") == gid), {})
        list_ids = [m.get("id") for m in (list_grp.get("members") or [])]
        ck("G21_group_members_deduped_api",
           r.status_code == 200 and mids == ["a", "b"] and mems == ["a", "b"]
           and list_ids == ["a", "b"] and len(list_grp.get("member_ids") or []) == 2,
           {"mids": mids, "mems": mems, "list_ids": list_ids})
    except Exception as exc:  # noqa: BLE001
        ck("G_exception", False, repr(exc))

    # ---------- W：舞台同步动作不整页重绘 ----------
    try:
        gh = (ROOT / "web" / "group.html").read_text(encoding="utf-8")
        seg_start = gh.find("function syncStageAction")
        seg_end = gh.find("function renderMain", seg_start)
        seg = gh[seg_start:seg_end] if seg_start >= 0 and seg_end > seg_start else ""
        ck("W22_stage_sync_no_renderMain",
           "renderStage(state.cur);" in seg and "renderMain();" not in seg
           and "function dedupeMembers(" in gh and "dedupeMembers(g.members, true)" in gh,
           {"hasRenderStage": "renderStage(state.cur);" in seg, "hasRenderMain": "renderMain();" in seg})
    except Exception as exc:  # noqa: BLE001
        ck("W_exception", False, repr(exc))

    out = ROOT / "eval" / "autonomy" / "k644_followup.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "suite": "k644_followup",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": sum(1 for r in RESULTS if r["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = sum(1 for r in RESULTS if not r["ok"])
    print(f"\nK644-followup: {len(RESULTS) - failed}/{len(RESULTS)} passed, {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())