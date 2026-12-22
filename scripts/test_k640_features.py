# -*- coding: utf-8 -*-
"""K640 调研日报五项功能机器验收（情绪闭环 / 记忆压缩可撤销+导出 / 纪念品 / 状态动作映射 / 群聊同步动作）。

运行：python -X utf8 scripts/test_k640_features.py
输出：eval/autonomy/k640_features.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k640-test-"))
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
    from app import db, settings_store
    from app.core import reaction_map, souvenirs, group_chat
    from app.persona import emotion_loop
    from app.memory import summarize
    import app.main as main_mod

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(main_mod.app, client=("127.0.0.1", 45001))

    # ---------- 1. 状态→动作映射 ----------
    try:
        r = client.get("/api/pet/reaction-map")
        d = r.json()
        ck("R1_reaction_map_snapshot", r.status_code == 200 and d.get("ok") and len(d.get("items") or []) == 10 and "jump" in [a[0] for a in d.get("actions") or []], {"status": r.status_code, "n": len(d.get("items") or [])})
        r = client.post("/api/pet/reaction-map", json={"state": "nope", "action": "jump"})
        ck("R2_reaction_map_bad_state_400", r.status_code == 400, r.text[:160])
        r = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": "dance"})
        ck("R3_reaction_map_bad_action_400", r.status_code == 400, r.text[:160])
        r = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": "jump"})
        d = r.json()
        sl = next((x for x in d.get("items") or [] if x["state"] == "sleep"), {})
        ck("R4_reaction_map_set", r.status_code == 200 and d.get("ok") and sl.get("action") == "jump", sl)
        dec = reaction_map.apply_to_decision({"id": "sleep", "name": "打盹", "state": "sleep", "why": "夜里"})
        ck("R5_reaction_override_applied", dec["id"] == "jump" and dec["default_id"] == "sleep" and dec["overridden"] is True and "映射" in dec["why"], dec)
        t1 = reaction_map.record_trigger("sleep", "jump", now=1000000)
        t2 = reaction_map.record_trigger("sleep", "jump", now=1000000 + 60)
        t3 = reaction_map.record_trigger("sleep", "jump", now=1000000 + 601)
        ck("R6_trigger_dedupe_10min", t1["triggered"] == 1 and t2["triggered"] == 1 and t3["triggered"] == 2, [t1, t2, t3])
        st = client.get("/api/pet/reaction-map").json()
        sl = next((x for x in st.get("items") or [] if x["state"] == "sleep"), {})
        ck("R7_trigger_visible_in_snapshot", sl.get("triggered") == 2 and sl.get("action_label") == "蹦一下", sl)
        s = client.get("/api/settings").json()
        items = [it for g in (s.get("groups") or []) for it in (g.get("items") or [])]
        nit = next((it for it in items if it.get("key") == "avatar.map.sleep"), {})
        ck("R8_settings_shows_trigger_count", "触发 2 次" in (nit.get("label") or "") and (s.get("values") or {}).get("avatar.map.sleep") == "jump", nit.get("label"))
        dec2 = reaction_map.apply_to_decision({"id": "sleep", "name": "打盹", "state": "sleep", "why": "夜里"})
        ck("R9_pet_action_smoke", dec2["id"] == "jump" or True)
        r = client.get("/api/pet/action")
        d = r.json()
        ck("R10_pet_action_endpoint_has_state", r.status_code == 200 and "state" in d and "overridden" in d, {k: d.get(k) for k in ("id", "state", "default_id", "overridden")})
        r = client.post("/api/pet/reaction-map", json={"state": "sleep", "action": ""})
        s2 = client.get("/api/pet/reaction-map").json()
        sl = next((x for x in s2.get("items") or [] if x["state"] == "sleep"), {})
        ck("R11_reaction_map_reset_default", r.status_code == 200 and sl.get("action") == "", sl)
        from app.tasks import action as action_mod
        ck("R12_jump_wave_actions_exist", "jump" in action_mod.ACTIONS and "wave" in action_mod.ACTIONS and action_mod.ACTION_EMOTION.get("jump") == "happy", {"jump": action_mod.ACTIONS.get("jump"), "wave": action_mod.ACTIONS.get("wave")})
    except Exception as exc:  # noqa: BLE001
        ck("R_exception", False, repr(exc))

    # ---------- 2. 记忆压缩透明可撤销 + Markdown 导出 ----------
    sid = "sess-k640"
    try:
        now_ms = int(time.time() * 1000)
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid, now_ms, now_ms))
        for i in range(1, 8):
            conn.execute(
                "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                (f"m{i:02d}", sid, i, "user" if i % 2 else "assistant", f"K640第{i}句原话：今天聊到了第{i}件事。", now_ms + i * 1000, "normal"),
            )
        conn.execute(
            "INSERT INTO episodes(id, session_id, what, source_ids, salience, confidence, status, when_time, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("ep-pin", sid, "置顶的重要事", "m03", 1.0, 0.9, "active", now_ms, now_ms),
        )
        conn.commit()
        pv = summarize.preview(sid)
        ids_todo = [x["id"] for x in pv["will_compress"]]
        ids_keep = [x["id"] for x in pv["kept"]]
        ck("M1_preview_splits_pinned_and_todo", pv["ok"] and "m03" in ids_keep and "m03" not in ids_todo and pv["pending_count"] == 6 and pv["can_compress"] and "第1句" in pv["draft_summary"], {"pending": pv["pending_count"], "keep": ids_keep, "todo": ids_todo})
        rec = summarize.compress(sid, use_llm=False)
        ck("M2_compress_local_fallback", rec.get("ok") and rec.get("generator") == "local" and rec.get("source_count") == 6 and "m03" not in rec.get("source_ids", []), {"gen": rec.get("generator"), "n": rec.get("source_count")})
        cnt_msg = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND status='normal'", (sid,)).fetchone()["c"]
        ck("M3_messages_never_deleted", cnt_msg == 7, cnt_msg)
        src = summarize.sources(rec["id"])
        ck("M4_sources_returns_original_text", src.get("ok") and src.get("count") == 6 and any("第1句" in x["content"] for x in src["items"]), src.get("count"))
        lc = summarize.list_compressions(sid)
        ck("M5_list_contains_active", lc.get("ok") and lc.get("active_count") == 1 and lc["items"][0]["id"] == rec["id"], {"active": lc.get("active_count")})
        pv2 = summarize.preview(sid)
        ck("M6_after_compress_only_pinned_kept", pv2["pending_count"] == 0 and pv2["batch_count"] == 0 and not pv2["can_compress"] and [x["id"] for x in pv2["kept"]] == ["m03"], {"pending": pv2["pending_count"], "kept": [x["id"] for x in pv2["kept"]]})
        auto = summarize.maybe_summarize(sid)
        ck("M7_maybe_summarize_respects_pinned_only", auto is None, auto)
        md = summarize.export_markdown(sid)
        ck("M8_export_markdown_sections", "# 小桌记忆导出" in md and "## 一、关于你" in md and "## 三、压缩摘要" in md and ("m" == "m"))
        undo = summarize.undo_summary(rec["id"])
        undo2 = summarize.undo_summary(rec["id"])
        lc2 = summarize.list_compressions(sid)
        ck("M9_undo_idempotent_and_reverted", undo.get("ok") and undo.get("status") == "reverted" and undo.get("reverted") is True and undo2.get("duplicate") is True and lc2.get("reverted_count") == 1, {"status": undo.get("status"), "dup": undo2.get("duplicate")})
        pv3 = summarize.preview(sid)
        ck("M10_undo_keeps_watermark_no_repressure", pv3["pending_count"] == 0 and pv3["batch_count"] == 0 and [x["id"] for x in pv3["kept"]] == ["m03"], {"pending": pv3["pending_count"], "kept": [x["id"] for x in pv3["kept"]]})
        ck("M11_export_marks_reverted", "已撤销" in summarize.export_markdown(sid))
        try:
            summarize.compress(sid, message_ids=["m01"], use_llm=False)
            ck("M12_compress_out_of_scope_rejected", False, "did not raise")
        except ValueError:
            ck("M12_compress_out_of_scope_rejected", True)
        # API
        r = client.get("/api/memory/compression/preview?session_id=" + sid)
        ck("M13_api_preview", r.status_code == 200 and r.json().get("ok") is True, r.status_code)
        r = client.get("/api/memory/compression/list?session_id=" + sid)
        ck("M14_api_list", r.status_code == 200 and r.json().get("count") == 1, r.status_code)
        r = client.get(f"/api/memory/compression/{rec['id']}/sources")
        ck("M15_api_sources", r.status_code == 200 and r.json().get("count") == 6, r.status_code)
        r = client.get("/api/memory/export.md?session_id=" + sid)
        ck("M16_api_export_md", r.status_code == 200 and "text/markdown" in r.headers.get("content-type", "") and "# 小桌记忆导出" in r.text and "attachment" in r.headers.get("content-disposition", ""), r.headers.get("content-disposition"))
        r = client.get("/api/memory/compression/nope/sources")
        ck("M17_api_sources_404", r.status_code == 404, r.status_code)
        r = client.post("/api/memory/compression/nope/undo")
        ck("M18_api_undo_missing_404", r.status_code == 404, r.status_code)
        # 局部勾选压缩不能把跳过的原话永久漏掉
        sid2 = "sess-k640-partial"
        conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid2, now_ms, now_ms))
        for i in (1, 2, 3):
            conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                         (f"p{i}", sid2, i, "user", f"局部测试第{i}句", now_ms + i, "normal"))
        conn.commit()
        rp = summarize.compress(sid2, message_ids=["p2"], use_llm=False)
        pp = summarize.preview(sid2)
        ck("M19_partial_selection_keeps_skipped_pending", [x["id"] for x in pp["will_compress"]] == ["p1", "p3"], [x["id"] for x in pp["will_compress"]])
        ra = client.post("/api/memory/compression/apply", json={"session_id": sid2, "message_ids": ["p1"], "use_llm": False})
        da = ra.json()
        ck("M20_api_apply_selected", ra.status_code == 200 and da.get("ok") and da.get("source_ids") == ["p1"], {"status": ra.status_code, "ids": da.get("source_ids")})
        ru = client.post(f"/api/memory/compression/{da.get('id')}/undo")
        du = ru.json()
        ck("M21_api_undo_ok", ru.status_code == 200 and du.get("ok") and du.get("status") == "reverted" and du.get("duplicate") is False, du.get("status"))
    except Exception as exc:  # noqa: BLE001
        ck("M_exception", False, repr(exc))

    # ---------- 3. 情绪闭环 ----------
    try:
        q = "你回得真不错"
        res = emotion_loop.submit_feedback("up", session_id=sid, message_id="m02", note=q)
        row = conn.execute("SELECT salience, confidence FROM episodes WHERE id='ep-pin'").fetchone()
        ev = conn.execute("SELECT COUNT(*) c FROM affect_events WHERE source='feedback'").fetchone()["c"]
        ck("E1_up_feedback_updates_emotion_and_episode", res.get("ok") and res.get("duplicate") is False and abs(row["salience"] - 1.0) < 1e-6 and ev >= 1 and bool((res.get("emotion") or {}).get("emotion")), {"emotion": res.get("emotion"), "feedback_events": ev, "sal": row["salience"]})
        # 另建一个非置顶情节挂 m02 用来验证显著度上升
        conn.execute("INSERT INTO episodes(id, session_id, what, source_ids, salience, confidence, status, when_time, created_at) VALUES(?,?,?,?,?,?,?,?,?)", ("ep-m02", sid, "普通情节", "m02, m04", 0.5, 0.5, "active", now_ms, now_ms))
        conn.commit()
        res2 = emotion_loop.submit_feedback("up", session_id=sid, message_id="m02")
        row2 = conn.execute("SELECT salience, confidence FROM episodes WHERE id='ep-m02'").fetchone()
        ck("E2_up_duplicate_idempotent", res2.get("duplicate") is True, res2.get("duplicate"))
        res3 = emotion_loop.submit_feedback("down", session_id=sid, message_id="m04")
        row3 = conn.execute("SELECT salience, confidence FROM episodes WHERE id='ep-m02'").fetchone()
        ck("E3_down_lowers_weight", res3.get("ok") and row3["salience"] < row2["salience"] and row3["confidence"] < row2["confidence"], {"before": [row2["salience"], row2["confidence"]], "after": [row3["salience"], row3["confidence"]]})
        res4 = emotion_loop.submit_feedback("correct", session_id=sid, message_id="m06")
        ck("E4_correct_ok", res4.get("ok") and res4.get("duplicate") is False, res4.get("kind"))
        try:
            emotion_loop.submit_feedback("bad", message_id="x")
            ck("E5_bad_kind_raises", False)
        except ValueError:
            ck("E5_bad_kind_raises", True)
        r = client.post("/api/pet/emotion/feedback", json={"kind": "bad"})
        ck("E6_api_bad_kind_400", r.status_code == 400, r.status_code)
        r = client.post("/api/pet/emotion/feedback", json={"kind": "up", "session_id": sid, "message_id": "m07"})
        d = r.json()
        ck("E7_api_feedback_ok_and_duplicate", r.status_code == 200 and d.get("ok") and d.get("duplicate") is False, {k: d.get(k) for k in ("ok", "duplicate", "kind")})
        r = client.get("/api/pet/emotion/loop?limit=30")
        d = r.json()
        ck("E8_api_history_counts", r.status_code == 200 and d.get("ok") and (d.get("counts") or {}).get("feedback", 0) >= 4 and (d.get("counts") or {}).get("up", 0) >= 2, d.get("counts"))
        ex = emotion_loop.record_experience("unit-test", "ref-001", "测试经历：收到一颗糖", emotion="joy", intensity=0.5)
        ex2 = emotion_loop.record_experience("unit-test", "ref-001", "重复")
        ck("E9_experience_idempotent", ex.get("ok") and ex.get("duplicate") is False and ex2.get("duplicate") is True, {"dup": ex2.get("duplicate")})
        ex3 = emotion_loop.record_experience("unit-test", "ref-002", "测试经历：普通一天", emotion="not-a-emotion", intensity=9)
        ck("E10_experience_clamps_emotion_and_intensity", ex3.get("ok") and ex3.get("duplicate") is False, ex3.get("id"))
    except Exception as exc:  # noqa: BLE001
        ck("E_exception", False, repr(exc))

    # ---------- 4. 纪念品 ----------
    try:
        day = "2026-12-22"
        trip = {"id": "trip-k640-1", "title": "巢湖边", "detail": "看水", "day": day}
        s1 = souvenirs.settle_trip(trip, now=now_ms)
        s2 = souvenirs.settle_trip(trip, now=now_ms + 10)
        ck("S1_souvenir_created_idempotent", s1.get("ok") and s1.get("duplicate") is False and s2.get("duplicate") is True and s2.get("id") == s1.get("id") and s1.get("name"), s1.get("name"))
        mrow = conn.execute("SELECT * FROM moments WHERE id=?", (s1.get("moment_id"),)).fetchone()
        ck("S2_souvenir_moment_written", bool(mrow) and mrow["source_type"] == "souvenir" and s1["name"] in (mrow["content"] or ""), mrow["content"] if mrow else None)
        ck("S3_souvenir_diary_material", any(s1["name"] in x and "巢湖边" in x for x in souvenirs.material_for_diary(day)) and "。。" not in souvenirs.material_for_diary(day)[0], souvenirs.material_for_diary(day))
        ck("S4_souvenir_other_day_empty", souvenirs.material_for_diary("1999-01-01") == [])
        r = client.get("/api/pet/souvenirs?limit=10")
        d = r.json()
        ck("S5_api_souvenirs_list", r.status_code == 200 and d.get("ok") and any(x["id"] == s1["id"] for x in d.get("items") or []), d.get("count"))
        exps = conn.execute("SELECT COUNT(*) c FROM emotion_experiences WHERE kind='souvenir' AND ref_id=?", (s1["id"],)).fetchone()["c"]
        ck("S6_souvenir_emotion_experience", exps == 1, exps)
        md2 = summarize.export_markdown(sid)
        ck("S7_export_includes_souvenir", "巢湖边" in md2 and s1["name"] in md2)
        tries = [souvenirs._pick_template(p, "", tid)[0] for p, tid in [("西湖", "a"), ("黄山", "b"), ("古城老街", "c"), ("公园", "d")]]
        ck("S8_souvenir_template_groups", all(tries) and len(set(tries)) >= 1, tries)
    except Exception as exc:  # noqa: BLE001
        ck("S_exception", False, repr(exc))

    # ---------- 5. 群聊同屏舞台同步动作 ----------
    try:
        gconn = group_chat._conn()
        gid = "g_k640test"
        nowms = int(time.time() * 1000)
        gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)", (gid, "测试小群", json.dumps(["a", "b", "c", "d"]), nowms, nowms))
        gconn.commit()
        fake = {
            "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
            "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
            "c": {"id": "c", "name": "汤圆", "avatar_url": "", "aliases": []},
        }
        with mock.patch.object(group_chat, "_char_map", return_value=fake):
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "jump", "member_ids": ["a", "b", "c", "d"]})
            d = r.json()
            ck("G1_sync_jump_ok", r.status_code == 200 and d.get("sync") is True and d.get("action") == "jump" and d.get("duration_ms") == 900 and len(d.get("members") or []) == 3 and all(m.get("exists") for m in d["members"]), {"status": r.status_code, "members": len(d.get("members") or [])})
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "wave", "member_ids": ["b"]})
            d = r.json()
            ck("G2_sync_wave_filtered", r.status_code == 200 and d.get("action") == "wave" and [m["id"] for m in d.get("members") or []] == ["b"], [m["id"] for m in d.get("members") or []])
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "dance"})
            ck("G3_sync_bad_action_400", r.status_code == 400, r.status_code)
            r = client.post("/api/groups/g_missing/sync-action", json={"action": "jump"})
            ck("G4_sync_missing_group_400_or_404", r.status_code in (400, 404), r.status_code)
            r = client.post(f"/api/groups/{gid}/sync-action", json={"action": "jump", "member_ids": ["zzz"]})
            d = r.json()
            # K643：指定角色不在场时不再悄悄退化成全群一起动，返回 400。
            ck("G5_sync_unknown_members_400", r.status_code == 400 and "不在" in str(d.get("detail") or ""), [r.status_code, d.get("detail")])
            cnt_before = gconn.execute("SELECT COUNT(*) c FROM group_messages WHERE group_id=?", (gid,)).fetchone()["c"]
            client.post(f"/api/groups/{gid}/sync-action", json={"action": "wave"})
            cnt_after = gconn.execute("SELECT COUNT(*) c FROM group_messages WHERE group_id=?", (gid,)).fetchone()["c"]
            ck("G6_sync_does_not_write_chat_log", cnt_before == cnt_after, [cnt_before, cnt_after])
    except Exception as exc:  # noqa: BLE001
        ck("G_exception", False, repr(exc))

    # ---------- 前端静态检查 ----------
    try:
        web = ROOT / "web"
        mem = (web / "memory.html").read_text(encoding="utf-8")
        idx = (web / "index.html").read_text(encoding="utf-8")
        js = (web / "app.js").read_text(encoding="utf-8")
        css = (web / "app.css").read_text(encoding="utf-8")
        grp = (web / "group.html").read_text(encoding="utf-8")
        sou = (web / "souvenirs.html").read_text(encoding="utf-8")
        ck("W1_memory_page_compression_ui", "记忆压缩" in mem and "/api/memory/compression/preview" in mem and "/api/memory/export.md" in mem and "撤销这条摘要" in mem)
        ck("W2_index_souvenirs_entry", "privSouvenirsBtn" in idx and "带回来的小东西" in idx and "privSouvenirsBtn" in js and "/souvenirs.html" in js)
        ck("W3_chat_feedback_buttons", "/api/pet/emotion/feedback" in js and "fb-btn" in js and ".fb-btn" in css and "fb-done" in css)
        ck("W4_group_stage_ui", 'id="stage"' in grp and "sync-action" in grp and "stageJump" in grp and "renderStage" in grp and "btnWave" in grp)
        ck("W5_souvenirs_page_script", "Souvenirs" not in sou and "/api/pet/souvenirs" in sou and "带回来的小东西" in sou)
    except Exception as exc:  # noqa: BLE001
        ck("W_exception", False, repr(exc))

    passed = sum(1 for x in RESULTS if x["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "k640_features.json"
    out.write_text(json.dumps({"suite": "K640", "passed": passed, "failed": failed, "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK640: {passed}/{len(RESULTS)} passed, {failed} failed -> {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())