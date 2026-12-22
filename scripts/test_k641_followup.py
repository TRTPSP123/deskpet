# -*- coding: utf-8 -*-
"""K641 继续完善（K640 五项功能第二轮补漏）机器验收。

覆盖：
- R13–R15：设置页通用 /api/settings 改 avatar.map.* 后映射生效/清空/兼容旧 JSON
- M22：旧摘要 source_ids 为空时按 from_seq..to_seq 区间算已处理，不重复压
- E11–E12：昨天新写完日记会写 diary 经历且幂等；重读冻结日记不重复
- A01–A02：activity.current() 出行到期真实结算纪念品/朋友圈/经历，重复调用不重复
- G07：sync_action 同一成员重复传入只出场一次
- 静态/接口边界

运行：python -X utf8 scripts/test_k641_followup.py
输出：eval/autonomy/k641_followup.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k641-test-"))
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
    from app.core import reaction_map, souvenirs, group_chat
    from app.memory import summarize, activity, diary
    from app.persona import emotion_loop
    import app.main as main_mod

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45002))
    now_ms = int(time.time() * 1000)

    # ---------- R：设置页通用保存 -> 映射生效 ----------
    try:
        r = client.post("/api/settings", json={"patch": {"avatar.map.free_day": "wave"}})
        snap = client.get("/api/pet/reaction-map").json()
        it = next((x for x in snap.get("items") or [] if x["state"] == "free_day"), {})
        dec = reaction_map.apply_to_decision({"id": "walk", "name": "走走", "state": "free_day", "why": "周末"})
        ck("R13_settings_post_overrides_map",
           r.status_code == 200 and it.get("action") == "wave" and dec["id"] == "wave" and dec["overridden"] is True and dec["default_id"] == "walk",
           {"status": r.status_code, "action": it.get("action"), "dec": dec.get("id"), "default": dec.get("default_id")})
        r = client.post("/api/settings", json={"patch": {"avatar.map.free_day": ""}})
        snap = client.get("/api/pet/reaction-map").json()
        it = next((x for x in snap.get("items") or [] if x["state"] == "free_day"), {})
        ck("R14_settings_clear_restores_default", r.status_code == 200 and it.get("action") == "", it.get("action"))
        # 兼容旧 JSON：只写 JSON、单项键不存在时仍读得到；设置页显式清空能盖掉旧 JSON
        reaction_map.set_mapping("sleep", "jump")
        with db._lock:
            conn.execute("DELETE FROM settings WHERE key=?", ("avatar.map.sleep",))
            conn.commit()
        m1 = reaction_map.get_map()
        r = client.post("/api/settings", json={"patch": {"avatar.map.sleep": ""}})
        m2 = reaction_map.get_map()
        ck("R15_json_fallback_and_explicit_clear", m1.get("sleep") == "jump" and "sleep" not in m2,
           {"before": m1.get("sleep"), "after": m2.get("sleep"), "status": r.status_code})
        # 非法值不生效也不落回旧 JSON
        client.post("/api/settings", json={"patch": {"avatar.map.sleep": "dance"}})
        m3 = reaction_map.get_map()
        ck("R16_invalid_setting_ignored", "sleep" not in m3, m3.get("sleep", ""))
    except Exception as exc:  # noqa: BLE001
        ck("R_exception", False, repr(exc))

    # ---------- M：旧摘要无 source_ids 不回压 ----------
    try:
        sid_old = "sess-k641-legacy"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_old, now_ms, now_ms))
        for i in (1, 2, 3):
            conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                         (f"l{i}", sid_old, i, "user", f"旧记录第{i}句", now_ms + i, "normal"))
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at) VALUES(?,?,?,?,?,?,?)",
            ("sum-legacy", sid_old, 1, 2, "旧版本摘要，没有记来源编号", "", now_ms),
        )
        conn.commit()
        pv = summarize.preview(sid_old)
        ck("M22_legacy_summary_range_not_repressed", [x["id"] for x in pv["will_compress"]] == ["l3"],
           {"pending": [x["id"] for x in pv["will_compress"]], "count": pv.get("pending_count")})
    except Exception as exc:  # noqa: BLE001
        ck("M_exception", False, repr(exc))

    # ---------- E：日记写完写经历 ----------
    try:
        sid_d = "sess-k641-diary"
        tz = datetime.timezone(datetime.timedelta(hours=8))
        today = datetime.datetime.now(tz).date()
        yday = today - datetime.timedelta(days=1)
        yday_s = yday.strftime("%Y-%m-%d")
        y_noon = datetime.datetime(yday.year, yday.month, yday.day, 12, 0, tzinfo=tz)
        y_ms = int(y_noon.timestamp() * 1000)
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_d, y_ms, y_ms))
        conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                     ("d-m1", sid_d, 1, "user", "昨天把桌面收拾了一遍，翻出一张旧车票。", y_ms, "normal"))
        conn.commit()
        from app.memory import thoughts as _th
        with mock.patch.object(diary, "_llm_text", return_value=None), \
             mock.patch.object(diary, "_title_llm", return_value=None), \
             mock.patch.object(_th, "make_deep", return_value=None):
            b1 = diary.build(sid_d, yday_s)
            cnt1 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='diary' AND ref_id=?", (yday_s,)).fetchone()["c"]
            b2 = diary.build(sid_d, yday_s)
            cnt2 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='diary' AND ref_id=?", (yday_s,)).fetchone()["c"]
        ck("E11_new_diary_records_experience_once",
           b1.get("source") == "new" and bool((b1.get("text") or "").strip()) and cnt1 == 1 and b2.get("source") == "frozen" and cnt2 == 1,
           {"src1": b1.get("source"), "src2": b2.get("source"), "cnt1": cnt1, "cnt2": cnt2})
    except Exception as exc:  # noqa: BLE001
        ck("E_exception", False, repr(exc))

    # ---------- A：出行到期 activity.current 真实结算 ----------
    try:
        activity.ensure(conn)
        tz = datetime.timezone(datetime.timedelta(hours=8))
        today_dt = datetime.datetime.now(tz).replace(hour=14, minute=0, second=0, microsecond=0)
        today_s = today_dt.strftime("%Y-%m-%d")
        fixed_ms = int(today_dt.timestamp() * 1000)
        trip_ms = fixed_ms - 5 * 3600 * 1000
        with db._lock:
            # 隔离：启动阶段可能自动预置了当天的空闲行为，清掉，只留这一条可控的出行记录
            conn.execute("DELETE FROM activity_log")
            conn.execute(
                "INSERT OR REPLACE INTO activity_log(id, session_id, day, time, kind, title, detail, feeling, source, duration_min, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("act-trip-k641", "", today_s, trip_ms, "travel", "巢湖边", "看水", "风有点大", "local", 240, trip_ms),
            )
            conn.commit()
        before_sv = conn.execute("SELECT COUNT(*) c FROM souvenirs").fetchone()["c"]
        before_mo = conn.execute("SELECT COUNT(*) c FROM moments WHERE source_type='souvenir'").fetchone()["c"]
        before_ex = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='souvenir'").fetchone()["c"]
        with mock.patch.object(activity, "_now_ms", return_value=fixed_ms), \
             mock.patch.object(activity, "_recent_message_minutes", return_value=None):
            cur = activity.current("", now=today_dt.replace(tzinfo=tz))
            cur2 = activity.current("", now=today_dt.replace(tzinfo=tz))
        after_sv = conn.execute("SELECT COUNT(*) c FROM souvenirs").fetchone()["c"]
        after_mo = conn.execute("SELECT COUNT(*) c FROM moments WHERE source_type='souvenir'").fetchone()["c"]
        after_ex = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='souvenir'").fetchone()["c"]
        srow = conn.execute("SELECT name, place FROM souvenirs WHERE trip_id=?", ("act-trip-k641",)).fetchone()
        ck("A01_travel_return_settles_souvenir_chain",
           cur.get("kind") == "desk" and "带回来一个" in (cur.get("detail") or "") and bool(srow) and
           cur.get("detail", "").find(srow["name"]) >= 0 and after_sv == before_sv + 1 and after_mo == before_mo + 1 and after_ex == before_ex + 1,
           {"kind": cur.get("kind"), "detail": cur.get("detail"), "souvenir": srow["name"] if srow else None,
            "sv": [before_sv, after_sv], "mo": [before_mo, after_mo], "ex": [before_ex, after_ex]})
        ck("A02_travel_return_idempotent_on_repoll",
           cur2.get("kind") == "desk" and after_sv == before_sv + 1 and after_mo == before_mo + 1 and after_ex == before_ex + 1,
           {"detail2": cur2.get("detail")})
    except Exception as exc:  # noqa: BLE001
        ck("A_exception", False, repr(exc))

    # ---------- G：重复成员只出场一次 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k641test"
        gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
                      (gid, "重复成员小群", json.dumps(["a", "a", "b"]), now_ms, now_ms))
        gconn.commit()
        fake = {"a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
                "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []}}
        with mock.patch.object(group_chat, "_char_map", return_value=fake):
            out = group_chat.sync_action(gid, "wave", ["a", "a", "b"])
        ids = [m["id"] for m in out.get("members") or []]
        ck("G07_sync_members_deduped", out.get("sync") is True and ids == ["a", "b"], ids)
    except Exception as exc:  # noqa: BLE001
        ck("G_exception", False, repr(exc))

    # ---------- 静态：新测试对应的源码接线仍在 ----------
    try:
        rm = (ROOT / "app" / "core" / "reaction_map.py").read_text(encoding="utf-8")
        dy = (ROOT / "app" / "memory" / "diary.py").read_text(encoding="utf-8")
        ck("W06_reaction_map_reads_schema_keys", "avatar.map" in (ROOT / "app" / "settings_store.py").read_text(encoding="utf-8") and
           "_get(s[\"key\"], None)" in rm, "get_map overlays per-state keys")
        ck("W07_diary_hook_new_source", "src == \"new\"" in dy, "diary new-source hook")
    except Exception as exc:  # noqa: BLE001
        ck("W_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "k641_followup.json"
    out.write_text(json.dumps({"suite": "K641-followup", "passed": passed, "failed": failed,
                               "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK641-followup: {passed}/{len(RESULTS)} passed, {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())