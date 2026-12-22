# -*- coding: utf-8 -*-
"""K643 继续完善（K640 五项功能第四轮补漏）机器验收。

覆盖：
- F11–F14：情绪反馈/经历并发连点只生效一次（情绪与情节权重不叠两次）
- S11–S13：纪念品重复结算自愈（上次只写了一半，下次补齐朋友圈/经历），返回值带朋友圈信息
- G11–G13：群聊同步动作指定成员不在场返回 400，不再悄悄退化成全群一起动
- D11：reaction_map 模块说明去重

运行：python -X utf8 scripts/test_k643_followup.py
输出：eval/autonomy/k643_followup.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k643-test-"))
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
    from app.core import souvenirs, group_chat
    from app.persona import emotion_loop
    import app.main as main_mod

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45003))
    now = int(time.time() * 1000)

    # ---------- F：并发连点只生效一次 ----------
    try:
        sid_f = "sess-k643-fb"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid_f, now, now))
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ep-k643-conc", sid_f, "小桌", now, "并发反馈测试", '["m-conc-643"]', 0.50, 0.60, "active", now),
        )
        conn.commit()
        gate = threading.Barrier(2)
        calls: list = []

        def slow_apply(*a, **kw):
            calls.append(1)
            time.sleep(0.08)
            return {"applied": True}

        outs: list = []

        def worker():
            gate.wait(timeout=5)
            outs.append(emotion_loop.submit_feedback("up", session_id=sid_f, message_id="m-conc-643"))

        with mock.patch.object(emotion_loop, "_apply", side_effect=slow_apply):
            ts = [threading.Thread(target=worker) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=10)
        n_fb = conn.execute("SELECT COUNT(*) c FROM emotion_feedback WHERE message_id=?", ("m-conc-643",)).fetchone()["c"]
        ep = conn.execute("SELECT salience, confidence FROM episodes WHERE id=?", ("ep-k643-conc",)).fetchone()
        ck("F11_feedback_concurrent_single_row",
           len(outs) == 2 and sorted(bool(x.get("duplicate")) for x in outs) == [False, True] and n_fb == 1,
           {"outs": [x.get("duplicate") for x in outs], "rows": n_fb})
        ck("F12_feedback_concurrent_apply_once",
           len(calls) == 1, {"apply_calls": len(calls)})
        ck("F13_feedback_concurrent_episode_once",
           ep is not None and abs(float(ep["salience"]) - 0.55) < 1e-6 and abs(float(ep["confidence"]) - 0.63) < 1e-6,
           {"salience": ep["salience"] if ep else None, "confidence": ep["confidence"] if ep else None})

        gate2 = threading.Barrier(2)
        exp_calls: list = []

        def slow_exp_apply(*a, **kw):
            exp_calls.append(1)
            time.sleep(0.08)
            return {"applied": True}

        exp_outs: list = []

        def exp_worker():
            gate2.wait(timeout=5)
            exp_outs.append(emotion_loop.record_experience("diary", "ref-conc-643", "并发经历测试"))

        with mock.patch.object(emotion_loop, "_apply", side_effect=slow_exp_apply):
            ts = [threading.Thread(target=exp_worker) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=10)
        n_exp = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='diary' AND ref_id=?", ("ref-conc-643",)).fetchone()["c"]
        ck("F14_experience_concurrent_single_effect",
           len(exp_outs) == 2 and sorted(bool(x.get("duplicate")) for x in exp_outs) == [False, True]
           and len(exp_calls) == 1 and n_exp == 1,
           {"outs": [x.get("duplicate") for x in exp_outs], "apply_calls": len(exp_calls), "rows": n_exp})
    except Exception as exc:  # noqa: BLE001
        ck("F_exception", False, repr(exc))

    # ---------- S：纪念品重复结算自愈 ----------
    try:
        day = "2026-12-22"
        trip_h = "trip-k643-heal"
        sid_s = "sv-heal-643"
        conn = souvenirs._conn()   # 懒建 souvenirs 表
        conn.execute(
            "INSERT INTO souvenirs(id, trip_id, name, place, note, day, created_at) VALUES(?,?,?,?,?,?,?)",
            (sid_s, trip_h, "一枚旧书签", "三河古镇", "小摊上买的，印着老房子。", day, now),
        )
        conn.commit()
        out1 = souvenirs.settle_trip({"id": trip_h, "title": "三河古镇", "day": day}, now=now + 1000)
        m1 = conn.execute("SELECT COUNT(*) c FROM moments WHERE source_type='souvenir' AND content LIKE '%一枚旧书签%'").fetchone()["c"]
        e1 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='souvenir' AND ref_id=?", (sid_s,)).fetchone()["c"]
        ck("S11_souvenir_duplicate_backfills_chain",
           out1.get("ok") is True and out1.get("duplicate") is True and out1.get("id") == sid_s
           and int(out1.get("moment_id") or 0) > 0 and "一枚旧书签" in (out1.get("moment_content") or "")
           and m1 == 1 and e1 == 1,
           {"dup": out1.get("duplicate"), "moment_id": out1.get("moment_id"), "moments": m1, "exp": e1})
        out2 = souvenirs.settle_trip({"id": trip_h, "title": "三河古镇", "day": day}, now=now + 2000)
        m2 = conn.execute("SELECT COUNT(*) c FROM moments WHERE source_type='souvenir' AND content LIKE '%一枚旧书签%'").fetchone()["c"]
        e2 = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='souvenir' AND ref_id=?", (sid_s,)).fetchone()["c"]
        ck("S12_souvenir_repeat_no_duplicate_chain",
           out2.get("duplicate") is True and out2.get("moment_id") == out1.get("moment_id") and m2 == 1 and e2 == 1,
           {"moment_id": [out1.get("moment_id"), out2.get("moment_id")], "moments": m2, "exp": e2})

        trip_n = "trip-k643-normal"
        n1 = souvenirs.settle_trip({"id": trip_n, "title": "巢湖边", "day": day}, now=now + 3000)
        n2 = souvenirs.settle_trip({"id": trip_n, "title": "巢湖边", "day": day}, now=now + 4000)
        ck("S13_souvenir_normal_dup_returns_moment",
           n1.get("duplicate") is False and n2.get("duplicate") is True and n2.get("id") == n1.get("id")
           and n2.get("moment_id") == n1.get("moment_id") and n2.get("moment_id") and bool(n2.get("moment_content")),
           {"moment_id": [n1.get("moment_id"), n2.get("moment_id")], "dup": [n1.get("duplicate"), n2.get("duplicate")]})
    except Exception as exc:  # noqa: BLE001
        ck("S_exception", False, repr(exc))

    # ---------- G：同步动作指定成员不在场 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k643test"
        gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
                      (gid, "K643小群", json.dumps(["a", "b", "c"]), now, now))
        gconn.commit()
        fake = {
            "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
            "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
            "c": {"id": "c", "name": "汤圆", "avatar_url": "", "aliases": []},
        }
        with mock.patch.object(group_chat, "_char_map", return_value=fake):
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "jump", "member_ids": ["zzz"]})
            d = r.json()
            ck("G11_sync_unknown_member_400",
               r.status_code == 400 and "不在" in str(d.get("detail") or ""), [r.status_code, d.get("detail")])
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "wave", "member_ids": ["b", "zzz"]})
            d = r.json()
            ck("G12_sync_mixed_members_keeps_valid",
               r.status_code == 200 and [m.get("id") for m in d.get("members") or []] == ["b"],
               [m.get("id") for m in d.get("members") or []])
            before = gconn.execute("SELECT COUNT(*) c FROM group_messages WHERE group_id=?", (gid,)).fetchone()["c"]
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "jump"})
            d = r.json()
            after = gconn.execute("SELECT COUNT(*) c FROM group_messages WHERE group_id=?", (gid,)).fetchone()["c"]
            ck("G13_sync_all_members_ok_no_log",
               r.status_code == 200 and len(d.get("members") or []) == 3 and before == after, {"members": len(d.get("members") or []), "log": [before, after]})
    except Exception as exc:  # noqa: BLE001
        ck("G_exception", False, repr(exc))

    # ---------- D：说明文档去重 ----------
    try:
        text = (ROOT / "app" / "core" / "reaction_map.py").read_text(encoding="utf-8")
        phrase = "每次 /api/pet/action 或 /api/presence/action 真正命中状态时累加触发次数"
        ck("D11_reaction_map_docstring_deduped", text.count(phrase) == 1, {"count": text.count(phrase)})
    except Exception as exc:  # noqa: BLE001
        ck("D_exception", False, repr(exc))

    out = ROOT / "eval" / "autonomy" / "k643_followup.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "suite": "k643_followup",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": sum(1 for r in RESULTS if r["ok"]),
        "total": len(RESULTS),
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = sum(1 for r in RESULTS if not r["ok"])
    print(f"\nK643-followup: {len(RESULTS) - failed}/{len(RESULTS)} passed, {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())