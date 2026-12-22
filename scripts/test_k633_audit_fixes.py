# -*- coding: utf-8 -*-
"""K633 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k633_audit_fixes.py
输出：eval/autonomy/k633_audit_fixes.json
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest.mock as mock
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k633-test-"))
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

_EXT_WEB = TMP / "appdata" / "web"
_EXT_WEB.mkdir(parents=True, exist_ok=True)
for _f in ("index.html", "app.js"):
    (_EXT_WEB / _f).write_text(
        "<!doctype html><title>test</title>" if _f.endswith(".html") else "", encoding="utf-8"
    )

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:320] if detail != "" else ""), flush=True)


def _ep_insert(conn, ep_id: str, what: str, when: int, tag: str = "", status: str = "active") -> None:
    conn.execute(
        """INSERT OR REPLACE INTO episodes(
               id, session_id, who, when_time, what, result, unfinished,
               source_ids, salience, confidence, version, zone, tag,
               last_accessed_at, created_at, status)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ep_id, "k633", "self_activity", when, what, "", 0, "", 0.5, 0.5,
         1, "hot", tag, when, when, status),
    )


def main() -> int:
    from app import config as config_mod
    from app import db, settings_store
    from app.api import admin as admin_api
    from app.api import assistant as assistant_api
    from app.api import features as features_api
    from app.api import health as health_api
    from app.api import memory as memory_api
    from app.api import moments as moments_api
    from app.api import postcard as postcard_api
    from app.api import settings as settings_api
    from app.api import voice as voice_api
    from app.core import backup as backup_mod
    from app.core import pairing
    from app.main import app as fastapi_app
    from app.memory import episode as episode_mod
    from app.memory import reindex as reindex_mod
    from app.memory import store
    from app.tools import weather as weather_tool
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from starlette.datastructures import UploadFile as StarletteUploadFile

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    # ============================================================
    # R01 health startup.log：只读末尾 64KB，不再整份 read_text
    # ============================================================
    h_home = TMP / "k633_health_home"
    (h_home / "logs").mkdir(parents=True, exist_ok=True)
    lines = [f"2026-12-22 10:00:{i % 60:02d} build1 {i}ms\n" for i in range(2500)]
    (h_home / "logs" / "startup.log").write_text("".join(lines), encoding="utf-8")
    orig_cfg_home = config_mod.DATA_HOME
    config_mod.DATA_HOME = h_home
    r01_err = ""
    st1 = {}
    try:
        with mock.patch.object(Path, "read_text", side_effect=AssertionError("must not whole-read")):
            st1 = health_api._startup_stats()
    except Exception as exc:  # noqa: BLE001
        r01_err = f"{type(exc).__name__}:{exc}"
    finally:
        config_mod.DATA_HOME = orig_cfg_home
    hist1 = st1.get("history") or []
    ck("R01_health_startup_log_tail_only",
       not r01_err and len(hist1) == 10 and hist1[0].get("ms") == 2499 and not st1.get("reason"),
       {"err": r01_err, "hist0": hist1[:2], "hist_len": len(hist1), "st": st1})

    # ============================================================
    # R02 health mem.log：同样只读末尾，不再整份进内存
    # ============================================================
    mem_lines = [f"2026-12-22 10:00:{i % 60:02d} {i / 2:.1f}MB\n" for i in range(2500)]
    (h_home / "logs" / "mem.log").write_text("".join(mem_lines), encoding="utf-8")
    config_mod.DATA_HOME = h_home
    r02_err = ""
    st2 = {}
    try:
        with mock.patch.object(Path, "read_text", side_effect=AssertionError("must not whole-read")):
            st2 = health_api._mem_stats()
    except Exception as exc:  # noqa: BLE001
        r02_err = f"{type(exc).__name__}:{exc}"
    finally:
        config_mod.DATA_HOME = orig_cfg_home
    hist2 = st2.get("history") or []
    ck("R02_health_mem_log_tail_only",
       not r02_err and len(hist2) == 20 and abs(float(hist2[0].get("mb") or 0) - 1249.5) < 0.01
       and not st2.get("reason"),
       {"err": r02_err, "hist0": hist2[:2], "hist_len": len(hist2), "st": st2})

    # ============================================================
    # R03 清空记忆：任一表删除失败就整轮回滚并回 ok=False
    # ============================================================
    sid_clr = "k633_clear_test"
    store.create_session(sid_clr)
    store.save_message(sid_clr, "user", "清空测试要保住我")
    before_cnt = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE session_id=?", (sid_clr,)).fetchone()[0]

    class _BoomConn:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, *args):
            if str(sql).strip() == "DELETE FROM messages":
                raise sqlite3.OperationalError("simulated delete failure")
            return self.real.execute(sql, *args)

        def commit(self):
            return self.real.commit()

        def rollback(self):
            return self.real.rollback()

    with mock.patch.object(settings_api, "_local_only", lambda *a, **k: None), \
            mock.patch.object(backup_mod, "snapshot_data", lambda *a, **k: "dummy-backup"), \
            mock.patch.object(db, "get_conn", lambda: _BoomConn(conn)):
        clr_res = settings_api.clear_memory(None)
    after_cnt = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE session_id=?", (sid_clr,)).fetchone()[0]
    ck("R03_clear_memory_rolls_back_on_partial_failure",
       clr_res.get("ok") is False and "已回滚" in str(clr_res.get("error") or "")
       and before_cnt == 1 and after_cnt == 1,
       {"res": clr_res, "before": before_cnt, "after": after_cnt})

    # ============================================================
    # R05 预约回滚：必须当场校验快照完整性，坏包不能覆盖主库
    # ============================================================
    bk_root = TMP / "k633_backup"
    good_snap = bk_root / "good-snap"
    good_snap.mkdir(parents=True, exist_ok=True)
    gcon = sqlite3.connect(str(good_snap / "deskpet.db"))
    gcon.execute("CREATE TABLE messages(id TEXT PRIMARY KEY, content TEXT)")
    gcon.execute("CREATE TABLE episodes(id TEXT PRIMARY KEY)")
    gcon.execute("CREATE TABLE user_profile(id TEXT PRIMARY KEY)")
    gcon.execute("INSERT INTO messages(id, content) VALUES('m1','ok')")
    gcon.commit()
    gcon.close()
    bad_snap = bk_root / "bad-snap"
    bad_snap.mkdir(parents=True, exist_ok=True)
    (bad_snap / "deskpet.db").write_bytes(b"this is not a sqlite database" * 20)
    flag = Path(app_cfg.data_dir) / "restore.json"
    try:
        flag.unlink(missing_ok=True)
    except OSError:
        pass

    class _DummyThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    r05_good = r05_bad = None
    r05_bad_exc = None
    with mock.patch.object(admin_api, "_local", lambda *a, **k: True), \
            mock.patch.object(admin_api, "_backup_dir", lambda: bk_root), \
            mock.patch("threading.Thread", _DummyThread):
        r05_good = admin_api.admin_restore(None, {"name": "good-snap"})
        flag_good = flag.exists() and "good-snap" in flag.read_text(encoding="utf-8")
        flag.unlink(missing_ok=True)
        try:
            r05_bad = admin_api.admin_restore(None, {"name": "bad-snap"})
        except HTTPException as exc:
            r05_bad_exc = exc
        flag_bad_exists = flag.exists()
    ck("R05_admin_restore_verifies_snapshot_integrity",
       r05_good.get("ok") is True and r05_good.get("snapshot") == "good-snap" and flag_good
       and r05_bad is None and r05_bad_exc is not None and r05_bad_exc.status_code == 400
       and not flag_bad_exists,
       {"good_json": r05_good, "good_flag": flag_good,
        "bad_exc_code": getattr(r05_bad_exc, "status_code", None),
        "bad_exc_detail": getattr(r05_bad_exc, "detail", None),
        "flag_after_bad": flag_bad_exists})
    try:
        flag.unlink(missing_ok=True)
    except OSError:
        pass

    # ============================================================
    # R06 重建回滚：按 scope / 本次 rowid 精确删，不再清空所有 active 画像
    # ============================================================
    reindex_mod._ensure_tables()
    now = int(time.time() * 1000)
    run_ep = "k633-run-episodes"
    run_merge = "k633-run-merge"
    run_legacy = "k633-run-legacy"
    old_id, new_id = "ep_k633_old", "ep_k633_new"
    prof_keep = "k633-prof-keep"
    prof_add = "k633-prof-add"
    with db._lock:
        for rid in (run_ep, run_merge, run_legacy):
            conn.execute("DELETE FROM reindex_archive WHERE run_id=?", (rid,))
            conn.execute("DELETE FROM reindex_runs WHERE id=?", (rid,))
        conn.execute("DELETE FROM episodes WHERE id IN (?,?)", (old_id, new_id))
        conn.execute("DELETE FROM user_profile WHERE id IN (?,?)", (prof_keep, prof_add))
        conn.execute(
            "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,"
            "source_text,source_seq,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,'active',?,?)",
            (prof_keep, "K633", "爱好", "既有画像不能丢", 2, 0.9, "", 0, now, now),
        )
        _ep_insert(conn, old_id, "旧事件应该被恢复", now - 1000)
        old_row = dict(conn.execute("SELECT * FROM episodes WHERE id=?", (old_id,)).fetchone())
        _ep_insert(conn, new_id, "本次重建的新事件", now)
        conn.execute("DELETE FROM episodes WHERE id=?", (old_id,))
        conn.execute(
            "INSERT INTO reindex_archive(run_id,tbl,payload) VALUES(?,?,?)",
            (run_ep, "episodes", json.dumps(old_row, ensure_ascii=False)),
        )
        conn.execute(
            "INSERT INTO reindex_runs(id,started_at,finished_at,framework,scopes,stats,snapshot,"
            "created_ids,status) VALUES(?,?,?,?,?,?,?,?,'done')",
            (run_ep, now - 5000, now, reindex_mod.FRAMEWORK_VER, "episodes", "{}", "",
             json.dumps([f"ep:{new_id}"])),
        )
        cur = conn.execute(
            "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,"
            "source_text,source_seq,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,'active',?,?)",
            (prof_add, "K633", "新爱好", "合并新增的画像", 1, 0.8, "", 0, now, now),
        )
        add_rowid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO reindex_runs(id,started_at,finished_at,framework,scopes,stats,snapshot,"
            "created_ids,status) VALUES(?,?,?,?,?,?,?,?,'done')",
            (run_merge, now - 4000, now, reindex_mod.FRAMEWORK_VER, "profile",
             json.dumps({"merged_only": True}), "", json.dumps([f"pf:{add_rowid}"])),
        )
        conn.execute(
            "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,"
            "source_text,source_seq,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,'active',?,?)",
            ("k633-legacy-a", "K633L", "称呼", "旧格式创建", 1, 0.8, "", 0, now, now),
        )
        conn.execute(
            "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,"
            "source_text,source_seq,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,'active',?,?)",
            ("k633-legacy-b", "K633L", "爱好", "旧格式无关画像", 1, 0.8, "", 0, now, now),
        )
        conn.execute(
            "INSERT INTO reindex_runs(id,started_at,finished_at,framework,scopes,stats,snapshot,"
            "created_ids,status) VALUES(?,?,?,?,?,?,?,?,'done')",
            (run_legacy, now - 3000, now, reindex_mod.FRAMEWORK_VER, "profile", "{}", "",
             json.dumps(["K633L/称呼"])),
        )
        conn.commit()
    res_ep = reindex_mod.rollback(run_ep)
    res_merge = reindex_mod.rollback(run_merge)
    res_legacy = reindex_mod.rollback(run_legacy)
    keep_ok = conn.execute(
        "SELECT COUNT(*) FROM user_profile WHERE id=? AND status='active'", (prof_keep,)).fetchone()[0]
    new_gone = conn.execute("SELECT COUNT(*) FROM episodes WHERE id=?", (new_id,)).fetchone()[0] == 0
    old_back = conn.execute("SELECT COUNT(*) FROM episodes WHERE id=?", (old_id,)).fetchone()[0] == 1
    add_gone = conn.execute("SELECT COUNT(*) FROM user_profile WHERE id=?", (prof_add,)).fetchone()[0] == 0
    leg_a_gone = conn.execute(
        "SELECT COUNT(*) FROM user_profile WHERE id='k633-legacy-a'").fetchone()[0] == 0
    leg_b_kept = conn.execute(
        "SELECT COUNT(*) FROM user_profile WHERE id='k633-legacy-b' AND status='active'").fetchone()[0] == 1
    ck("R06_reindex_rollback_scoped_profile_delete",
       res_ep.get("ok") is True and res_merge.get("ok") is True and res_legacy.get("ok") is True
       and keep_ok == 1 and new_gone and old_back and add_gone and leg_a_gone and leg_b_kept,
       {"ep": res_ep, "merge": res_merge, "legacy": res_legacy, "keep": keep_ok,
        "new_gone": new_gone, "old_back": old_back, "add_gone": add_gone,
        "legA_gone": leg_a_gone, "legB_kept": leg_b_kept})

    # ============================================================
    # R07 重建回滚：中途失败整批撤销；回滚过的 run 不允许再滚一次
    # ============================================================
    run_atomic = "k633-run-atomic"
    ep_atomic_new, ep_atomic_old = "ep_k633_atomic_new", "ep_k633_atomic_old"
    atomic_old_payload = dict(old_row)
    atomic_old_payload["id"] = ep_atomic_old
    with db._lock:
        conn.execute("DELETE FROM reindex_archive WHERE run_id=?", (run_atomic,))
        conn.execute("DELETE FROM reindex_runs WHERE id=?", (run_atomic,))
        conn.execute("DELETE FROM episodes WHERE id IN (?,?)", (ep_atomic_new, ep_atomic_old))
        _ep_insert(conn, ep_atomic_new, "原子回滚新事件", now)
        conn.execute(
            "INSERT INTO reindex_archive(run_id,tbl,payload) VALUES(?,?,?)",
            (run_atomic, "episodes", json.dumps(atomic_old_payload, ensure_ascii=False)),
        )
        conn.execute(
            "INSERT INTO reindex_archive(run_id,tbl,payload) VALUES(?,?,?)",
            (run_atomic, "episodes", "{}"),
        )
        conn.execute(
            "INSERT INTO reindex_runs(id,started_at,finished_at,framework,scopes,stats,snapshot,"
            "created_ids,status) VALUES(?,?,?,?,?,?,?,?,'done')",
            (run_atomic, now - 2000, now, reindex_mod.FRAMEWORK_VER, "episodes", "{}", "",
             json.dumps([f"ep:{ep_atomic_new}"])),
        )
        conn.commit()
    try:
        res_fail = reindex_mod.rollback(run_atomic)
    except Exception as exc:  # noqa: BLE001
        res_fail = {"raised": f"{type(exc).__name__}:{exc}"}
    still_new = conn.execute(
        "SELECT COUNT(*) FROM episodes WHERE id=?", (ep_atomic_new,)).fetchone()[0] == 1
    old_not_restored = conn.execute(
        "SELECT COUNT(*) FROM episodes WHERE id=?", (ep_atomic_old,)).fetchone()[0] == 0
    status_mid = conn.execute(
        "SELECT status FROM reindex_runs WHERE id=?", (run_atomic,)).fetchone()[0]
    with db._lock:
        conn.execute(
            "DELETE FROM reindex_archive WHERE run_id=? AND payload='{}'", (run_atomic,))
        conn.commit()
    res_ok = reindex_mod.rollback(run_atomic)
    res_again = reindex_mod.rollback(run_atomic)
    new_gone2 = conn.execute(
        "SELECT COUNT(*) FROM episodes WHERE id=?", (ep_atomic_new,)).fetchone()[0] == 0
    old_back2 = conn.execute(
        "SELECT COUNT(*) FROM episodes WHERE id=?", (ep_atomic_old,)).fetchone()[0] == 1
    keep_still = conn.execute(
        "SELECT COUNT(*) FROM user_profile WHERE id=? AND status='active'", (prof_keep,)).fetchone()[0] == 1
    ck("R07_reindex_rollback_atomic_and_idempotent",
       isinstance(res_fail, dict) and res_fail.get("ok") is False and still_new
       and old_not_restored and status_mid == "done"
       and res_ok.get("ok") is True and res_again.get("ok") is False
       and new_gone2 and old_back2 and keep_still,
       {"fail": res_fail, "still_new": still_new, "old_not_restored": old_not_restored,
        "status_mid": status_mid, "ok": res_ok, "again": res_again,
        "new_gone2": new_gone2, "old_back2": old_back2, "keep": keep_still})
    # 清理本次回滚测试数据（后续统计/导出不受影响）
    with db._lock:
        conn.execute("DELETE FROM episodes WHERE id IN (?,?,?,?)",
                     (old_id, new_id, ep_atomic_new, ep_atomic_old))
        conn.execute("DELETE FROM user_profile WHERE id LIKE 'k633-%'")
        conn.execute("DELETE FROM reindex_archive WHERE run_id IN (?,?,?)",
                     (run_ep, run_merge, run_legacy))
        conn.execute("DELETE FROM reindex_runs WHERE id IN (?,?,?)",
                     (run_ep, run_merge, run_legacy))
        conn.execute("DELETE FROM reindex_runs WHERE id=?", (run_atomic,))
        conn.commit()

    # ============================================================
    # R08 天气设城市：先校验再落库，填错不能覆盖原来的城市/清缓存
    # ============================================================
    orig_city_row = conn.execute(
        "SELECT value FROM settings WHERE key='weather_city'").fetchone()
    orig_city = orig_city_row["value"] if orig_city_row else None
    settings_store.set("weather_city", "合肥")
    weather_tool._cache.update({"at": 123.0, "data": {"marker": "keep"}, "fail_until": 0.0,
                                "fails": 0, "warned": False})
    with mock.patch.object(weather_tool, "geocode", return_value=None), \
            mock.patch.object(weather_tool, "get_current", lambda: {}):
        w_res = weather_tool.set_city("查无此城市")
    stored_city = str(settings_store.get("weather_city", "") or "")
    cache_kept = weather_tool._cache.get("data") == {"marker": "keep"}
    ck("R08_weather_invalid_city_keeps_previous",
       w_res.get("ok") is False and stored_city == "合肥" and cache_kept,
       {"res": w_res, "stored": stored_city, "cache": weather_tool._cache})

    # ============================================================
    # R09 天气清空城市：DB 明确存空串时不能被 config 默认城市顶回来
    # ============================================================
    settings_store.set("weather_city", "")
    with mock.patch.object(app_cfg, "weather_city", "合肥"):
        got_city = weather_tool.get_city()
    ck("R09_weather_explicit_empty_overrides_config_default",
       got_city == "",
       {"get_city": got_city, "db_value": settings_store.get("weather_city", None)})
    if orig_city is None:
        with db._lock:
            conn.execute("DELETE FROM settings WHERE key='weather_city'")
            conn.commit()
    else:
        settings_store.set("weather_city", str(orig_city))
    weather_tool._cache.update({"at": 0.0, "data": None, "fail_until": 0.0, "fails": 0, "warned": False})

    # ============================================================
    # R10 天气城市候选：自治区 / 特别行政区不能被「区」规则误杀
    # ============================================================
    region_cases = {
        "内蒙古自治区": "内蒙古", "广西壮族自治区": "广西", "西藏自治区": "西藏",
        "宁夏回族自治区": "宁夏", "新疆维吾尔自治区": "新疆",
        "香港特别行政区": "香港", "澳门特别行政区": "澳门",
    }
    region_ok = {}
    for full, short in region_cases.items():
        cands = weather_tool.name_candidates(full)
        region_ok[full] = {"cands": cands, "ok": bool(cands) and short in cands}
    ck("R10_weather_autonomous_regions_candidates",
       all(x["ok"] for x in region_ok.values()),
       region_ok)

    # ============================================================
    # R11 日记批注：非法日期 / 负起点 / 超长区间拒收，不落坏数据
    # ============================================================
    m_before = conn.execute("SELECT COUNT(*) FROM diary_marks WHERE day LIKE '2026-02-3%'").fetchone()[0]
    r11_bad_day = client.post("/api/memory/diary/mark", json={
        "day": "2026-02-30", "start": 0, "end": 4, "snippet": "x"}).json()
    r11_neg = client.post("/api/memory/diary/mark", json={
        "day": "2026-02-28", "start": -3, "end": 4, "snippet": "x"}).json()
    r11_huge = client.post("/api/memory/diary/mark", json={
        "day": "2026-02-28", "start": 0, "end": 30000, "snippet": "x"}).json()
    r11_ok = client.post("/api/memory/diary/mark", json={
        "day": "2026-02-28", "start": 0, "end": 4, "snippet": "好句", "color": "gold"}).json()
    r11_del = client.delete(f"/api/memory/diary/mark/{r11_ok.get('id', '')}").json() if r11_ok.get("ok") else {}
    m_after = conn.execute("SELECT COUNT(*) FROM diary_marks WHERE day LIKE '2026-02-3%'").fetchone()[0]
    ck("R11_diary_marks_validate_day_and_range",
       r11_bad_day.get("ok") is False and r11_neg.get("ok") is False
       and r11_huge.get("ok") is False and r11_ok.get("ok") is True
       and r11_del.get("ok") is True and m_before == m_after,
       {"bad_day": r11_bad_day, "neg": r11_neg, "huge": r11_huge,
        "ok": r11_ok, "del": r11_del, "before": m_before, "after": m_after})

    # ============================================================
    # R12 事件搜索 LIKE 回退：% 和 _ 要按字面匹配，不能吞成通配符
    # ============================================================
    ep_pct, ep_plain, ep_under = "ep_k633_pct", "ep_k633_plain", "ep_k633_under"
    with db._lock:
        conn.execute("DELETE FROM episodes WHERE id IN (?,?,?)", (ep_pct, ep_plain, ep_under))
        _ep_insert(conn, ep_pct, "进度 100% 完成", now - 3)
        _ep_insert(conn, ep_plain, "普通记录没有符号", now - 2)
        _ep_insert(conn, ep_under, "代号 a_b 项目", now - 1)
        conn.commit()
    with mock.patch.object(db, "fts_text", return_value=""):
        res_pct = episode_mod.search_episodes("%", 20)
        res_under = episode_mod.search_episodes("_", 20)
    ids_pct = {str(r.get("id")) for r in res_pct}
    ids_under = {str(r.get("id")) for r in res_under}
    ck("R12_episode_search_like_escapes_wildcards",
       ep_pct in ids_pct and ep_plain not in ids_pct
       and ep_under in ids_under and ep_plain not in ids_under,
       {"pct_ids": sorted(ids_pct), "under_ids": sorted(ids_under)})
    with db._lock:
        conn.execute("DELETE FROM episodes WHERE id IN (?,?,?)", (ep_pct, ep_plain, ep_under))
        conn.commit()

    # ============================================================
    # R13 自动寄明信片：并发不同地点不能在锁外一起绕过每日张数/间隔
    # ============================================================
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    calls_lock = threading.Lock()

    def _slow_create(req):
        with calls_lock:
            calls["n"] += 1
        entered.set()
        release.wait(3)
        return {"item": {}}

    postcard_api._auto_inflight.clear()
    r13_first = r13_second = None
    with mock.patch.object(postcard_api, "_enabled", lambda: True), \
            mock.patch.object(postcard_api, "_interval_ok", lambda: True), \
            mock.patch.object(postcard_api, "_daily_used", lambda: 0), \
            mock.patch.object(postcard_api, "_daily_limit", lambda: 1), \
            mock.patch.object(postcard_api, "create_postcard", side_effect=_slow_create):
        r13_first = postcard_api.send_for_travel("k633-s1", "地点甲", detail="a")
        entered.wait(2)
        r13_second = postcard_api.send_for_travel("k633-s2", "地点乙", detail="b")
        release.set()
        deadline = time.time() + 3
        while time.time() < deadline and postcard_api._auto_inflight:
            time.sleep(0.02)
    ck("R13_postcard_send_concurrency_respects_daily_limit",
       r13_first == "地点甲" and r13_second == "" and calls["n"] == 1
       and not postcard_api._auto_inflight,
       {"first": r13_first, "second": r13_second, "calls": calls["n"],
        "inflight": list(postcard_api._auto_inflight)})

    # ============================================================
    # R14 明信片媒体：DB 里文件名带 ../ 也只能读图目录内的单层文件
    # ============================================================
    postcard_api._ensure_table()
    img_dir = Path(postcard_api._img_dir())
    img_dir.mkdir(parents=True, exist_ok=True)
    secret = img_dir.parent / "k633_secret.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\nSECRET")
    pid_trav = "pc_k633_traversal"
    with db._lock:
        conn.execute("DELETE FROM postcards WHERE id=?", (pid_trav,))
        conn.execute(
            "INSERT INTO postcards(id, place, title, body, style, image, created_at, session_id) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (pid_trav, "测试地", "测试", "正文", "photo", "../k633_secret.png", now, "k633"),
        )
        conn.commit()
    r14_resp = client.get(f"/api/postcards/{pid_trav}/image")
    r14_file_in = postcard_api._file_in("../k633_secret.png", str(img_dir))
    r14_sub = postcard_api._file_in("sub/k633_secret.png", str(img_dir))
    ck("R14_postcard_media_path_traversal_blocked",
       r14_resp.status_code == 404 and r14_file_in is False and r14_sub is False,
       {"status": r14_resp.status_code, "file_in": r14_file_in, "sub": r14_sub})
    with db._lock:
        conn.execute("DELETE FROM postcards WHERE id=?", (pid_trav,))
        conn.commit()
    try:
        secret.unlink(missing_ok=True)
    except OSError:
        pass

    # ============================================================
    # R15 记忆包导入：分块写临时文件（不整包读内存），阻塞校验放线程池
    # ============================================================
    imp_src_db = TMP / "k633_import_src.db"
    ic = sqlite3.connect(str(imp_src_db))
    ic.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, created_at INTEGER, last_active_at INTEGER)")
    ic.execute("CREATE TABLE messages(id TEXT PRIMARY KEY, session_id TEXT, content TEXT)")
    ic.execute("INSERT INTO sessions(id,created_at,last_active_at) VALUES('s',1,1)")
    ic.execute("INSERT INTO messages(id,session_id,content) VALUES('m','s','hello')")
    ic.commit()
    ic.close()
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"format": "deskpet-memory", "version": 1}))
        zf.write(imp_src_db, "deskpet.db")
    valid_zip = zbuf.getvalue()
    pending_db = Path(app_cfg.data_dir) / "import" / "deskpet.db"
    try:
        pending_db.unlink(missing_ok=True)
    except OSError:
        pass
    read_sizes: list[int] = []
    orig_read = StarletteUploadFile.read

    async def _spy_read(self, size=-1):
        read_sizes.append(size)
        return await orig_read(self, size)

    r15_valid = None
    r15_big_status = None
    r15_leftovers: list[str] = []
    try:
        with mock.patch.object(pairing, "is_local_request", lambda *a, **k: True), \
                mock.patch.object(StarletteUploadFile, "read", _spy_read):
            r15_valid = client.post(
                "/api/memory/import",
                files={"file": ("memory.zip", valid_zip, "application/zip")},
            )
        with mock.patch.object(pairing, "is_local_request", lambda *a, **k: True), \
                mock.patch.object(memory_api, "MAX_IMPORT_BYTES", 1000):
            r15_big = client.post(
                "/api/memory/import",
                files={"file": ("big.zip", b"x" * 3000, "application/zip")},
            )
        r15_big_status = r15_big.status_code
        r15_leftovers = [p.name for p in Path(app_cfg.data_dir).glob(".import-upload-*.zip")]
    finally:
        try:
            pending_db.unlink(missing_ok=True)
        except OSError:
            pass
    ck("R15_memory_import_streams_and_limits",
       r15_valid is not None and r15_valid.status_code == 200 and r15_valid.json().get("ok") is True
       and bool(read_sizes) and all(s == 1024 * 1024 for s in read_sizes)
       and r15_big_status == 413 and not r15_leftovers,
       {"valid_code": getattr(r15_valid, "status_code", None),
        "valid_json": getattr(r15_valid, "json", lambda: {})(),
        "read_sizes": sorted(set(read_sizes)), "big_status": r15_big_status,
        "leftovers": r15_leftovers})

    # ============================================================
    # R16 记忆包 manifest：先看声明大小，超过上限不能先解压再判
    # ============================================================
    class _FakeInfo:
        def __init__(self, size):
            self.file_size = size

    class _FakeZip:
        def __init__(self):
            self.read_called = False

        def namelist(self):
            return ["manifest.json", "deskpet.db"]

        def getinfo(self, name):
            if name == "manifest.json":
                return _FakeInfo(memory_api.MAX_MANIFEST_BYTES + 1)
            return _FakeInfo(10)

        def read(self, name):
            self.read_called = True
            raise AssertionError("oversized manifest must be rejected before decompress")

        def open(self, name, *a, **k):
            raise AssertionError("oversized manifest must not be opened")

    fz = _FakeZip()
    r16_code = None
    r16_exc = ""
    try:
        memory_api._validate_import_zip(fz)
    except HTTPException as exc:
        r16_code = exc.status_code
    except Exception as exc:  # noqa: BLE001
        r16_exc = f"{type(exc).__name__}:{exc}"
    ck("R16_memory_import_checks_manifest_size_before_read",
       r16_code == 400 and not fz.read_called and not r16_exc,
       {"code": r16_code, "read_called": fz.read_called, "exc": r16_exc})

    # ============================================================
    # R17 语音挂接：挂不上/找不到消息就删掉刚写的 clip，并如实报错/不留孤儿
    # ============================================================
    clip_dir = TMP / "k633_clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    for p in clip_dir.glob("*"):
        try:
            p.unlink()
        except OSError:
            pass
    with mock.patch.object(voice_api, "_clip_dir", lambda: str(clip_dir)), \
            mock.patch.object(voice_api.tts_mod, "synthesize", lambda *a, **k: b"ID3FAKEAUDIO"):
        r17_save = client.post("/api/voice/save", json={
            "session_id": "k633_no_such_session", "seq": 987654, "text": "你好", "emotion": "calm"}).json()
        files_after_save = [p.name for p in clip_dir.glob("*")]
        conn.execute(
            "UPDATE feature_toggles SET enabled=1 WHERE key='tts'")
        conn.commit()
        r17_tts = client.post("/api/voice/tts", json={
            "text": "你好", "emotion": "calm",
            "session_id": "k633_no_such_session", "seq": 987654}).json()
        files_after_tts = [p.name for p in clip_dir.glob("*")]
    ck("R17_voice_attach_failure_no_orphan_clip",
       r17_save.get("ok") is False and not files_after_save
       and r17_tts.get("ok") is True and not files_after_tts,
       {"save": r17_save, "files_save": files_after_save,
        "tts_ok": r17_tts.get("ok"), "files_tts": files_after_tts})

    # ============================================================
    # R18 助手上传：客户端中途断开（CancelledError）也要清掉半截文件
    # ============================================================
    up_root = TMP / "k633_uploads"
    up_root.mkdir(parents=True, exist_ok=True)

    class _CancelUpload:
        filename = "cancel.txt"
        content_type = "text/plain"

        def __init__(self):
            self.n = 0

        async def read(self, size=-1):
            self.n += 1
            if self.n == 1:
                return b"partial-data"
            raise asyncio.CancelledError()

        async def close(self):
            pass

    r18_caught = ""
    with mock.patch.object(assistant_api, "upload_root", lambda: up_root):
        try:
            asyncio.run(assistant_api.assistant_upload(_CancelUpload()))
        except BaseException as exc:  # noqa: BLE001
            r18_caught = type(exc).__name__
    leftovers18 = [str(p.relative_to(up_root)) for p in up_root.rglob("*") if p.is_file()]
    ck("R18_assistant_upload_cancel_cleans_partial",
       r18_caught in ("CancelledError", "Cancelled") and not leftovers18,
       {"caught": r18_caught, "leftovers": leftovers18})

    # ============================================================
    # R19 朋友圈语音：拒绝任意 audio_path；删动态/清空时清理无引用音频
    # ============================================================
    m_home = TMP / "k633_moments_home"
    (m_home / "moments_audio").mkdir(parents=True, exist_ok=True)
    f_voice = m_home / "moments_audio" / "k633_voice.webm"
    f_voice.write_bytes(b"webm-audio")
    f_all = m_home / "moments_audio" / "k633_all.webm"
    f_all.write_bytes(b"webm-all")
    orig_m_home = moments_api.DATA_HOME
    moments_api.DATA_HOME = m_home
    with db._lock:
        def _mk_moment(content):
            cur = conn.execute(
                "INSERT INTO moments(content, sticker, mood, source_type, source_ref, time_slot, created_at) "
                "VALUES(?,?,?,?,?,?,?)", (content, "", "", "", "", "", now))
            conn.commit()
            return int(cur.lastrowid)
        mid1 = _mk_moment("k633 动态1")
        mid2 = _mk_moment("k633 动态2")
        mid3 = _mk_moment("k633 动态3")
    r19_bad = client.post(f"/api/moments/comment/{mid1}", json={
        "kind": "audio", "audio_path": "/moments_audio/../secret.webm"}).json()
    r19_sec_bad = client.post(f"/api/moments/comment/{mid1}", json={
        "kind": "audio", "audio_path": "/moments_audio/k633_voice.webm", "audio_sec": 999}).json()
    r19_c1 = client.post(f"/api/moments/comment/{mid1}", json={
        "kind": "audio", "audio_path": "/moments_audio/k633_voice.webm", "audio_sec": 1.5}).json()
    r19_c2 = client.post(f"/api/moments/comment/{mid2}", json={
        "kind": "audio", "audio_path": "/moments_audio/k633_voice.webm", "audio_sec": 1.5}).json()
    r19_c3 = client.post(f"/api/moments/comment/{mid3}", json={
        "kind": "audio", "audio_path": "/moments_audio/k633_all.webm", "audio_sec": 2}).json()
    client.delete(f"/api/moments/{mid1}")
    shared_kept = f_voice.exists()
    client.delete(f"/api/moments/{mid2}")
    shared_gone = not f_voice.exists()
    client.delete("/api/moments/all")
    all_gone = not f_all.exists()
    moments_api.DATA_HOME = orig_m_home
    ck("R19_moments_audio_validation_and_cleanup",
       r19_bad.get("ok") is False and r19_sec_bad.get("ok") is False
       and r19_c1.get("ok") is True and r19_c2.get("ok") is True and r19_c3.get("ok") is True
       and shared_kept and shared_gone and all_gone,
       {"bad": r19_bad, "sec_bad": r19_sec_bad, "c1": r19_c1.get("ok"),
        "c2": r19_c2.get("ok"), "c3": r19_c3.get("ok"),
        "shared_kept": shared_kept, "shared_gone": shared_gone, "all_gone": all_gone})

    # ============================================================
    # R20 调试日志：写配置的数据目录，不是写死 C 盘；单条限长 + 1MB 轮转
    # ============================================================
    dbg_home = TMP / "k633_debug_home"
    dbg_home.mkdir(parents=True, exist_ok=True)
    orig_feat_home = features_api.DATA_HOME
    features_api.DATA_HOME = dbg_home
    r20_ok = client.post("/api/debug/log", json={"event": "face", "t": "spoof"}).json()
    dbg_file = dbg_home / "logs" / "ui-debug.log"
    lines20 = dbg_file.read_text(encoding="utf-8").splitlines() if dbg_file.exists() else []
    first20 = json.loads(lines20[0]) if lines20 else {}
    r20_big = client.post("/api/debug/log", json={"blob": "x" * 5000}).json()
    lines_after_big = dbg_file.read_text(encoding="utf-8").splitlines() if dbg_file.exists() else []
    dbg_file.write_text("a" * (1024 * 1024), encoding="utf-8")
    r20_rot = client.post("/api/debug/log", json={"event": "rotate"}).json()
    rot_old = dbg_home / "logs" / "ui-debug.log.1"
    rot_content = dbg_file.read_text(encoding="utf-8") if dbg_file.exists() else ""
    features_api.DATA_HOME = orig_feat_home
    ck("R20_debug_log_uses_data_home_caps_and_rotates",
       r20_ok.get("ok") is True and dbg_file.exists() and first20.get("event") == "face"
       and first20.get("t") != "spoof" and r20_big.get("ok") is False
       and len(lines_after_big) == 1 and r20_rot.get("ok") is True
       and rot_old.exists() and "rotate" in rot_content and len(rot_content.encode("utf-8")) < 4096,
       {"ok": r20_ok, "first": first20, "big": r20_big,
        "lines_after_big": len(lines_after_big), "rot": r20_rot,
        "rot_old": rot_old.exists(), "rot_len": len(rot_content)})

    # ============================================================
    # R04 数据搬迁：主库用 SQLite 在线 backup，不再直接 copy 主库/WAL/SHM
    # （放最后跑：会热切换 db 连接，跑完恢复原路径）
    # ============================================================
    sid_mig = "k633_migrate_test"
    store.create_session(sid_mig)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    except Exception:
        pass
    mig_text = "k633 搬迁时还在 WAL 里的最新消息"
    store.save_message(sid_mig, "user", mig_text)
    mig_root = ROOT.parent / "_k633_migrate_test"
    try:
        shutil.rmtree(mig_root, ignore_errors=True)
    except Exception:
        pass
    orig_data_dir = app_cfg.data_dir
    orig_db_path = app_cfg.db_path
    orig_res_dir = config_mod.RES_DIR
    config_mod.RES_DIR = TMP / "no_res_dir"
    copy_calls: list[tuple[str, str]] = []
    real_copy2 = shutil.copy2

    def _spy_copy2(src, dst, *a, **k):
        copy_calls.append((str(src), str(dst)))
        return real_copy2(src, dst, *a, **k)

    try:
        with mock.patch.object(settings_api, "_local_only", lambda *a, **k: None), \
                mock.patch("shutil.copy2", side_effect=_spy_copy2):
            r04 = settings_api.migrate_data(settings_api.MigrateIn(target=str(mig_root)), None)
        dest_db = mig_root / "DeskPetData" / "data" / "deskpet.db"
        dest_has_msg = False
        if dest_db.exists():
            mc = sqlite3.connect(str(dest_db))
            try:
                dest_has_msg = bool(mc.execute(
                    "SELECT 1 FROM messages WHERE content=? LIMIT 1", (mig_text,)).fetchone())
            finally:
                mc.close()
        copied_basenames = {os.path.basename(dst) for _, dst in copy_calls}
        copied_src_names = {os.path.basename(src) for src, _ in copy_calls}
        no_sidecar_copy = not (
            {"deskpet.db", "deskpet.db-wal", "deskpet.db-shm"}
            & (copied_basenames | copied_src_names)
        )
        r04_detail = {"res": r04, "dest_has_msg": dest_has_msg,
                      "copy_names": sorted(copied_src_names), "no_sidecar_copy": no_sidecar_copy}
    finally:
        # 恢复原来的数据库路径与连接（热切换后测试进程继续干净退出）
        try:
            db.close_conn()
            app_cfg.data_dir = orig_data_dir
            app_cfg.db_path = orig_db_path
            db.set_root_db_path(orig_db_path)
            db.get_conn()
        except Exception:
            pass
        config_mod.RES_DIR = orig_res_dir
        shutil.rmtree(mig_root, ignore_errors=True)
    ck("R04_migrate_data_uses_sqlite_online_backup",
       r04.get("ok") is True and dest_has_msg and no_sidecar_copy,
       r04_detail)

    out_path = ROOT / "eval" / "autonomy" / "k633_audit_fixes.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K633 连续 20 轮审计修复（20 轮 / 20 个缺陷点）",
        "passed": passed,
        "total": len(RESULTS),
        "all_pass": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT {passed}/{len(RESULTS)} PASS -> {out_path}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())