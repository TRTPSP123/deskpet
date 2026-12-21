# -*- coding: utf-8 -*-
"""K630 连续 20 轮审计修复回归（每轮一个独立缺陷/同根因簇）。

运行：python -X utf8 scripts/test_k630_audit_fixes.py
输出：eval/autonomy/k630_audit_fixes.json
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest.mock as mock
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k630-test-"))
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
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def _sqlite_bytes(with_tables: bool) -> bytes:
    p = TMP / f"mk-{time.time_ns()}.db"
    c = sqlite3.connect(str(p))
    try:
        if with_tables:
            c.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, created_at INTEGER, last_active_at INTEGER)")
            c.execute("CREATE TABLE messages(id TEXT PRIMARY KEY, session_id TEXT, content TEXT)")
            c.execute("INSERT INTO sessions VALUES('s1', 1, 1)")
            c.execute("INSERT INTO messages VALUES('m1', 's1', 'hello')")
            c.commit()
        else:
            c.execute("CREATE TABLE unrelated(x INTEGER)")
            c.commit()
    finally:
        c.close()
    data = p.read_bytes()
    p.unlink(missing_ok=True)
    return data


def _zip_bytes(manifest, db_bytes: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest))
        zf.writestr("deskpet.db", db_bytes)
    return buf.getvalue()


def main() -> int:
    from app import db, settings_store
    from app.core import autocatalog, billing, caps, face, hotload, identity, pairing
    from app.core import backup, user_state
    from app.api import features as features_api
    from app.api import fonts as fonts_api
    from app.api import voice as voice_api
    from app.memory import experience, ladder, retrieve, store
    from app import main as main_mod
    from app.tools import webinfo
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    conn = db.get_root_conn()
    db.get_conn()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    # ============================================================
    # R01 chatlog 搜索分支：游标/翻页/顺序/has_more
    # ============================================================
    sid = "k630_chat_search"
    store.create_session(sid)
    base_ms = int(time.time() * 1000) - 10000
    mids = []
    for i, txt in enumerate(("苹果一号", "苹果二号", "苹果三号")):
        got = store.save_message(sid, "user", txt, client_msg_id=f"k630-{i}")
        mid = got.get("message_id")
        mids.append(mid)
        conn.execute("UPDATE messages SET time=? WHERE id=?", (base_ms + i * 1000, mid))
        conn.commit()
    # 让 _sources 把本会话纳入（近 48 小时有本人发言）
    r1 = client.get("/api/chatlog/messages", params={"q": "苹果", "limit": 2}).json()
    r2 = client.get("/api/chatlog/messages", params={
        "q": "苹果", "limit": 2, "before_ts": base_ms + 1000, "before_id": mids[1]}).json()
    rn1 = client.get("/api/chatlog/messages", params={"limit": 2}).json()
    ids1 = [m.get("id") for m in (r1.get("messages") or [])]
    ids2 = [m.get("id") for m in (r2.get("messages") or [])]
    ck("R01_chatlog_search_cursor_order_has_more",
       ids1 == [mids[1], mids[2]] and r1.get("has_more") is True
       and ids2 == [mids[0]] and r2.get("has_more") is False
       and len(rn1.get("messages") or []) == 2 and rn1.get("has_more") is True,
       {"page1": ids1, "more1": r1.get("has_more"), "page2": ids2, "more2": r2.get("has_more"),
        "normal_more": rn1.get("has_more"), "expect": mids})

    # ============================================================
    # R02 clear_memory：清空前自动快照失败必须中止，不能照删
    # ============================================================
    before_n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    with mock.patch.object(backup, "snapshot_data", side_effect=RuntimeError("disk full")):
        rc2 = client.post("/api/settings/clear-memory")
    body2 = rc2.json() if rc2.headers.get("content-type", "").startswith("application/json") else {}
    after_n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    ck("R02_clear_memory_aborts_on_snapshot_failure",
       rc2.status_code == 200 and body2.get("ok") is False and "快照失败" in str(body2.get("error") or "")
       and before_n == after_n and after_n > 0,
       {"status": rc2.status_code, "body": body2, "before": before_n, "after": after_n})

    # ============================================================
    # R03 session 桌面主动发言开关：保存失败不得谎报 ok=True
    # ============================================================
    rc3a = client.post("/api/presence/desktop", json={"enabled": True}).json()
    real_set = settings_store.set

    def fail_desktop(key, value):
        if key == "presence.desktop_enabled":
            raise RuntimeError("db locked")
        return real_set(key, value)

    with mock.patch.object(settings_store, "set", side_effect=fail_desktop):
        rc3b = client.post("/api/presence/desktop", json={"enabled": False})
    body3 = rc3b.json() if rc3b.headers.get("content-type", "").startswith("application/json") else {}
    cur3 = client.post("/api/presence/desktop", json={"enabled": False}).json()
    ck("R03_desktop_switch_failure_not_reported_ok",
       rc3a.get("ok") is True and body3.get("ok") is False and body3.get("enabled") is True
       and cur3.get("ok") is True and cur3.get("enabled") is False,
       {"first": rc3a, "failed": body3, "after": cur3})

    # ============================================================
    # R04 专注陪伴：持久化失败不报成功；过期后 focus_until 归 0
    # ============================================================
    def fail_focus(key, value):
        if key == features_api.SESSION_KEY:
            raise RuntimeError("db locked")
        return real_set(key, value)

    with mock.patch.object(settings_store, "set", side_effect=fail_focus):
        rf = client.post("/api/focus/session", json={"minutes": 25}).json()
    rf_get = client.get("/api/focus/session").json()
    rf_ok = client.post("/api/focus/session", json={"minutes": 25}).json()
    # 过期会话 + 过期手动别打扰 -> focus_until 必须返回 0
    now_ms = int(time.time() * 1000)
    settings_store.set(features_api.SESSION_KEY, json.dumps({
        "minutes": 25, "started_at": now_ms - 30000, "until": now_ms - 1000,
        "done_pending": True, "closed": False}))
    settings_store.set(features_api.FOCUS_KEY, str(now_ms - 1000))
    exp_until = features_api.focus_until()
    ck("R04_focus_session_truthful_and_expired_until_zero",
       rf.get("ok") is False and rf_get.get("on") is False
       and rf_ok.get("ok") is True and rf_ok.get("on") is True and exp_until == 0,
       {"failed_start": rf, "get_after_fail": rf_get, "ok_start": rf_ok, "expired_until": exp_until})
    settings_store.set(features_api.SESSION_KEY, json.dumps({"closed": True, "done_pending": False}))
    settings_store.set(features_api.FOCUS_KEY, "0")

    # ============================================================
    # R05 颜文字开关：字符串 "0" 关闭后必须真的关
    # ============================================================
    settings_store.set("chat.face", "0")
    face0 = face.enabled()
    settings_store.set("chat.face", "1")
    face1 = face.enabled()
    settings_store.set("chat.face", "false")
    facef = face.enabled()
    ck("R05_face_enabled_parses_string_switch",
       face0 is False and face1 is True and facef is False,
       {"0": face0, "1": face1, "false": facef})

    # ============================================================
    # R06 caps.mark_used：默认开启但没有行也要落用量；once 仍自动收回
    # ============================================================
    conn.execute("DELETE FROM capabilities WHERE key='web_search'")
    conn.execute("DELETE FROM capabilities WHERE key='open_link'")
    conn.commit()
    caps.mark_used("web_search", "k630 测试")
    row_ws = caps._row("web_search")
    st_ws = next((x for x in caps.all_states() if x["key"] == "web_search"), {})
    caps.set_state("open_link", "once")
    caps.mark_used("open_link", "k630 once")
    once_off = caps.state_of("open_link")
    at_once = [a["action"] for a in caps.audit(20) if a.get("key") == "open_link"]
    ck("R06_caps_mark_used_upserts_missing_row_and_revokes_once",
       row_ws is not None and int(row_ws["uses"]) == 1 and row_ws["last_used_at"] is not None
       and st_ws.get("uses") == 1 and st_ws.get("last_used_at") is not None
       and once_off == "off" and "revoke" in at_once,
       {"row": dict(row_ws) if row_ws else None, "state": st_ws, "once_after": once_off,
        "audit_actions": at_once})

    # ============================================================
    # R07 配对码：code=None 不崩；并发猜码不绕过 5 次上限、并发兑换只成功一次
    # ============================================================
    exp_code = int(time.time() * 1000) + 60000
    settings_store.set(pairing.CODE_KEY, f"123456|{exp_code}|0")
    none_res = pairing.claim_ex(None, "x")
    settings_store.set(pairing.CODE_KEY, f"123456|{exp_code}|0")
    orig_pending = pairing._pending

    def slow_pending():
        r = orig_pending()
        time.sleep(0.03)
        return r

    barrier = threading.Barrier(8)
    def wrong_guess():
        barrier.wait(timeout=5)
        return pairing.claim_ex("999999", "wrong")

    with mock.patch.object(pairing, "_pending", slow_pending):
        with ThreadPoolExecutor(max_workers=8) as ex:
            wrong_res = list(ex.map(lambda _i: wrong_guess(), range(8)))
    wrong_reasons = [r.get("reason") for r in wrong_res]
    # 并发兑换同一个有效码：只允许一个设备拿到 token
    settings_store.set(pairing.CODE_KEY, f"654321|{exp_code}|0")
    b2 = threading.Barrier(6)
    def good_claim(i):
        b2.wait(timeout=5)
        return pairing.claim_ex("654321", f"k630-phone-{i}")
    with mock.patch.object(pairing, "_pending", slow_pending):
        with ThreadPoolExecutor(max_workers=6) as ex:
            good_res = list(ex.map(good_claim, range(6)))
    wins = sum(1 for r in good_res if r.get("ok"))
    dev_n = conn.execute("SELECT COUNT(*) FROM devices WHERE name LIKE 'k630-phone-%'").fetchone()[0]
    ck("R07_pairing_claim_locked_and_none_safe",
       none_res.get("reason") == "mismatch"
       and wrong_reasons.count("mismatch") == 5
       and wrong_reasons.count("too_many") >= 1
       and wins == 1 and dev_n == 1,
       {"none": none_res.get("reason"), "wrong_reasons": wrong_reasons, "wins": wins, "devices": dev_n})

    # ============================================================
    # R08 voice_clip：webm / m4a 不能再按 wav 送 ASR
    # ============================================================
    seen_fmts = []

    async def fake_asr(data, fmt):
        seen_fmts.append(fmt)
        return "测试文本"

    with mock.patch.object(voice_api, "_transcribe_audio", side_effect=fake_asr):
        rv1 = client.post("/api/voice/clip", files={"file": ("voice.webm", b"RIFFxxxx", "audio/webm")},
                          data={"duration_ms": "1000"})
        rv2 = client.post("/api/voice/clip", files={"file": ("voice.m4a", b"xxxx", "audio/mp4")},
                          data={"duration_ms": "1000"})
    ck("R08_voice_clip_preserves_webm_m4a_format",
       seen_fmts == ["webm", "m4a"] and rv1.status_code == 200 and rv2.status_code == 200,
       {"fmts": seen_fmts, "s1": rv1.status_code, "s2": rv2.status_code})

    # ============================================================
    # R09 记忆包导出：WAL 尚未 checkpoint 时也要包含最新写入且不留临时文件
    # ============================================================
    conn.execute("PRAGMA wal_autocheckpoint=0")
    wal_marker = f"k630-wal-marker-{time.time_ns()}"
    got_wm = store.save_message(sid, "user", wal_marker, client_msg_id="k630-wal-marker")
    rexp = client.get("/api/memory/export")
    exp_db_ok = False
    exp_detail = {"status": rexp.status_code, "size": len(rexp.content or b"")}
    if rexp.status_code == 200 and rexp.content:
        try:
            zf = zipfile.ZipFile(io.BytesIO(rexp.content))
            db_bytes = zf.read("deskpet.db")
            ep = TMP / "k630-export-check.db"
            ep.write_bytes(db_bytes)
            ec = sqlite3.connect(str(ep))
            try:
                integrity = ec.execute("PRAGMA integrity_check").fetchone()[0]
                hit = ec.execute("SELECT 1 FROM messages WHERE id=?", (got_wm.get("message_id"),)).fetchone()
                exp_db_ok = integrity == "ok" and hit is not None
                exp_detail.update({"integrity": integrity, "hit": hit is not None})
            finally:
                ec.close()
            ep.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            exp_detail["error"] = f"{type(exc).__name__}: {exc}"
    leftovers = [p.name for p in app_cfg.data_dir.glob(".export-memory-*.db")]
    conn.execute("PRAGMA wal_autocheckpoint=1000")
    ck("R09_memory_export_consistent_with_wal_no_tmp",
       exp_db_ok and leftovers == [], {**exp_detail, "leftovers": leftovers})

    # ============================================================
    # R10 记忆包导入：坏 manifest/坏库/缺核心表必须 400，且不覆盖已有 pending
    # ============================================================
    pending = app_cfg.data_dir / "import"
    pending.mkdir(parents=True, exist_ok=True)
    pending_db = pending / "deskpet.db"
    pending_db.write_bytes(b"previous-good-pending")
    r10_bad_manifest = client.post("/api/memory/import", files={
        "file": ("bad1.zip", _zip_bytes("not json", _sqlite_bytes(True)), "application/zip")})
    keep1 = pending_db.read_bytes() == b"previous-good-pending"
    r10_bad_db = client.post("/api/memory/import", files={
        "file": ("bad2.zip", _zip_bytes({"version": "2.0"}, b"not a sqlite file"), "application/zip")})
    keep2 = pending_db.read_bytes() == b"previous-good-pending"
    r10_missing_tables = client.post("/api/memory/import", files={
        "file": ("bad3.zip", _zip_bytes({"version": "2.0"}, _sqlite_bytes(False)), "application/zip")})
    keep3 = pending_db.read_bytes() == b"previous-good-pending"
    good_db = _sqlite_bytes(True)
    with mock.patch.object(backup, "snapshot_data", return_value=str(TMP / "fake-snapshot")):
        r10_good = client.post("/api/memory/import", files={
            "file": ("good.zip", _zip_bytes({"version": "2.0"}, good_db), "application/zip")})
    body10g = r10_good.json() if r10_good.headers.get("content-type", "").startswith("application/json") else {}
    applied = pending_db.exists() and pending_db.read_bytes() == good_db
    ck("R10_memory_import_validates_zip_and_preserves_pending",
       r10_bad_manifest.status_code == 400 and r10_bad_db.status_code == 400
       and r10_missing_tables.status_code == 400 and keep1 and keep2 and keep3
       and r10_good.status_code == 200 and body10g.get("ok") is True and applied,
       {"codes": [r10_bad_manifest.status_code, r10_bad_db.status_code, r10_missing_tables.status_code,
                  r10_good.status_code], "kept": [keep1, keep2, keep3], "applied": applied})
    pending_db.unlink(missing_ok=True)
    shutil.rmtree(pending, ignore_errors=True)

    # ============================================================
    # R11 pending 导入替换主库：先备份并清掉旧 WAL/SHM
    # ============================================================
    imp_dir = TMP / "r11data"
    imp_import = imp_dir / "import"
    imp_import.mkdir(parents=True, exist_ok=True)
    old_db = imp_dir / "deskpet.db"
    c = sqlite3.connect(str(old_db))
    c.execute("CREATE TABLE t(x TEXT)")
    c.execute("INSERT INTO t VALUES('old')")
    c.commit()
    c.close()
    Path(str(old_db) + "-wal").write_bytes(b"stale-wal-garbage")
    Path(str(old_db) + "-shm").write_bytes(b"stale-shm-garbage")
    new_db = imp_import / "deskpet.db"
    c = sqlite3.connect(str(new_db))
    c.execute("CREATE TABLE t(x TEXT)")
    c.execute("INSERT INTO t VALUES('new-imported')")
    c.commit()
    c.close()
    old_data_dir, old_db_path = app_cfg.data_dir, app_cfg.db_path
    try:
        app_cfg.data_dir, app_cfg.db_path = imp_dir, old_db
        main_mod._apply_pending_import()
    finally:
        app_cfg.data_dir, app_cfg.db_path = old_data_dir, old_db_path
    chk = sqlite3.connect(str(old_db))
    try:
        got_val = chk.execute("SELECT x FROM t").fetchone()[0]
        chk_integrity = chk.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        chk.close()
    stale_gone = (not Path(str(old_db) + "-wal").exists()) and (not Path(str(old_db) + "-shm").exists())
    backups = list((TMP / "backup").glob("pre-import-apply_*.db"))
    ck("R11_pending_import_clears_stale_wal_and_backs_up",
       got_val == "new-imported" and chk_integrity == "ok" and stale_gone
       and not imp_import.exists() and len(backups) >= 1,
       {"value": got_val, "integrity": chk_integrity, "stale_gone": stale_gone,
        "import_dir_gone": not imp_import.exists(), "backups": len(backups)})

    # ============================================================
    # R12 负数 LIMIT：memory timeline / changes / store.search_messages 必须夹到 1
    # ============================================================
    now_i = int(time.time() * 1000)
    for i in range(3):
        conn.execute(
            "INSERT INTO episodes(id, session_id, what, when_time, salience, status, tag, source_ids, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (f"k630-ep-{i}", sid, f"事件{i}", now_i + i, 0.5, "active", "k630tag", "", now_i + i),
        )
        conn.execute(
            "INSERT INTO profile_changes(id, category, old_value, new_value, source_text, said_at, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"k630-pc-{i}", f"cat{i}", "old", "new", "", now_i + i, now_i + i),
        )
    conn.commit()
    rt = client.get("/api/memory/timeline", params={"tag": "k630tag", "limit": -1}).json()
    rch = client.get("/api/memory/changes", params={"limit": -1}).json()
    sm = store.search_messages(sid, "苹果", limit=-1)
    ck("R12_negative_limit_clamped_not_dump_table",
       len(rt.get("items") or []) == 1 and len(rch.get("items") or []) == 1 and len(sm) == 1,
       {"timeline": len(rt.get("items") or []), "changes": len(rch.get("items") or []), "search": len(sm)})

    # ============================================================
    # R13 百炼音色解析：点号/连字符不能被截断
    # ============================================================
    html_bailian = "名称：龙安欢\nvoice 参数: longanhuan_v3.1\n名称：通用\nvoice 参数: `cosyvoice-v2`"
    parsed_b = autocatalog.parse_bailian_voices(html_bailian)
    ck("R13_bailian_voice_parse_keeps_dot_and_hyphen",
       "longanhuan_v3.1" in parsed_b and parsed_b.get("longanhuan_v3.1") == "龙安欢"
       and "cosyvoice-v2" in parsed_b,
       parsed_b)

    # ============================================================
    # R14 autocatalog：写 ts；旧格式 catalog.updated_ts 也参与 7 天跳过
    # ============================================================
    autocatalog._stamp(True, "k630")
    stamp_obj = json.loads(settings_store.get("catalog.updated", "{}") or "{}")
    has_ts = isinstance(stamp_obj.get("ts"), (int, float)) and abs(time.time() - float(stamp_obj["ts"])) < 120
    settings_store.set("catalog.updated_ts", str(time.time()))
    settings_store.set("catalog.updated", json.dumps({"at": "old-format", "ok": True}))
    with mock.patch.object(autocatalog, "_get", side_effect=RuntimeError("network should be skipped")):
        skipped = autocatalog.refresh(force=False)
    ck("R14_autocatalog_stamp_ts_and_legacy_skip",
       has_ts and skipped.get("skipped") is True,
       {"has_ts": has_ts, "stamp": stamp_obj, "refresh": skipped})

    # ============================================================
    # R15 billing 提醒：跨多档只报最高档一次，不再补发低档
    # ============================================================
    today = billing._today()
    conn.execute("DELETE FROM settings WHERE key LIKE ?", (f"billing.warned.{today}.%",))
    conn.execute("DELETE FROM settings WHERE key=?", (f"billing.day.{today}",))
    conn.commit()
    settings_store.set("billing.daily_budget", "10")
    settings_store.set("billing.remind_ratio", "0.8")
    settings_store.set(f"billing.day.{today}", json.dumps({"date": today, "cost": 8.5, "calls": 1}))
    w1 = billing.take_warning()
    settings_store.set(f"billing.day.{today}", json.dumps({"date": today, "cost": 9.6, "calls": 2}))
    w2 = billing.take_warning()
    w3 = billing.take_warning()
    # 直接从 0 跳到 96%：只发 95% 档一条，下一次 None
    conn.execute("DELETE FROM settings WHERE key LIKE ?", (f"billing.warned.{today}.%",))
    conn.commit()
    settings_store.set(f"billing.day.{today}", json.dumps({"date": today, "cost": 9.6, "calls": 3}))
    j1 = billing.take_warning()
    j2 = billing.take_warning()
    ck("R15_billing_warning_only_highest_once_no_late_low_tier",
       bool(w1) and "85%" in str(w1) and bool(w2) and "96%" in str(w2) and w3 is None
       and bool(j1) and "96%" in str(j1) and j2 is None,
       {"w1": w1, "w2": w2, "w3": w3, "jump1": j1, "jump2": j2})

    # ============================================================
    # R16 搜索开关 "0"：webinfo 与 experience 都必须直接停
    # ============================================================
    settings_store.set("search.enabled", "0")
    web_raised = None
    web_out = None
    with mock.patch.object(webinfo, "_cap_ok", side_effect=AssertionError("不该过能力闸门")):
        try:
            web_out = webinfo.maybe_fetch("帮我搜一下今天天气")
        except Exception as exc:  # noqa: BLE001
            web_raised = f"{type(exc).__name__}: {exc}"
    exp_calls = {"n": 0}
    def fake_douban(*a, **k):
        exp_calls["n"] += 1
        return []
    def fake_web(*a, **k):
        exp_calls["n"] += 1
        return []
    with mock.patch.object(webinfo, "douban_search", side_effect=fake_douban), \
            mock.patch.object(webinfo, "search_web", side_effect=fake_web):
        exp_block, exp_src = experience.public_info_for_query(
            "测试片讲什么", [{"what": "我只看过《测试片》，具体剧情已经记不清了"}])
    settings_store.set("search.enabled", "1")
    ck("R16_search_enabled_off_stops_webinfo_and_experience",
       web_raised is None and web_out == "" and exp_block == "" and exp_src == "" and exp_calls["n"] == 0,
       {"web_out": web_out, "web_raised": web_raised, "exp_block": exp_block, "exp_calls": exp_calls["n"]})

    # ============================================================
    # R17 跨会话记忆/回忆回退开关 "0"：ladder 与 retrieve 都要停
    # ============================================================
    settings_store.set("memory.cross_session", "0")
    sw_cross = ladder._switch("memory.cross_session", True)
    settings_store.set("mem.recall_fallback", "0")
    sw_fb = ladder._switch("mem.recall_fallback", True)
    cross_calls = []
    def fake_fts(session_id, query, cross=False):
        cross_calls.append(bool(cross))
        return []
    with mock.patch.object(retrieve, "keyword_recall", return_value=[]), \
            mock.patch.object(retrieve, "fts_search", side_effect=fake_fts):
        retrieve.retrieve_context("k630-retrieve", "跨会话测试", depth="shallow")
    settings_store.set("memory.cross_session", "1")
    settings_store.set("mem.recall_fallback", "1")
    ck("R17_cross_session_and_recall_switches_parse_zero",
       sw_cross is False and sw_fb is False and True not in cross_calls,
       {"cross_switch": sw_cross, "fallback_switch": sw_fb, "retrieve_cross_calls": cross_calls})

    # ============================================================
    # R18 用户状态边界：按当前 (user_id, pet_id) 隔离，换宠物不继承旧约束
    # ============================================================
    uid, old_pid = identity.current()
    new_pid = "k630-new-pet"
    old_cid = "k630-old-constraint"
    new_cid = "k630-new-constraint"
    legacy_cid = "k630-legacy-constraint"
    conn.execute("DELETE FROM constraints WHERE id LIKE 'k630-%'")
    conn.execute(
        "INSERT INTO constraints(id, raw, kind, value, status, source_seq, user_id, pet_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (old_cid, "别提旧宠物话题", "topic", "旧话题", "active", None, uid, old_pid, now_i, now_i),
    )
    conn.commit()
    settings_store.set(identity.PET_KEY, new_pid)
    b_old = user_state._boundaries(conn, sid, "active")
    old_hidden = old_cid not in (b_old["value"].get("stopped_topic_ids") or []) and b_old["value"].get("dont_mention") is False
    conn.execute(
        "INSERT INTO constraints(id, raw, kind, value, status, source_seq, user_id, pet_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (new_cid, "别提新宠物话题", "topic", "新话题", "active", None, uid, new_pid, now_i, now_i),
    )
    conn.execute(
        "INSERT INTO constraints(id, raw, kind, value, status, source_seq, user_id, pet_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (legacy_cid, "别提老数据话题", "topic", "老话题", "active", None, "", "", now_i, now_i),
    )
    conn.commit()
    b_new = user_state._boundaries(conn, sid, "active")
    ids_new = b_new["value"].get("stopped_topic_ids") or []
    settings_store.set(identity.PET_KEY, old_pid)
    ck("R18_user_state_boundaries_scoped_to_current_pair",
       old_hidden and new_cid in ids_new and legacy_cid in ids_new and old_cid not in ids_new,
       {"old_hidden": old_hidden, "new_ids": ids_new})

    # ============================================================
    # R19 hotload：干净进程里 importlib.util 也可用，插件能加载执行
    # ============================================================
    env19 = dict(os.environ)
    env19["APPDATA"] = str(TMP / "appdata-hotload")
    code19 = (
        "import sys, importlib; "
        f"sys.path.insert(0, {str(ROOT)!r}); "
        "import app.core.hotload as h; "
        "print('True' if hasattr(importlib, 'util') and callable(importlib.util.spec_from_file_location) else 'False')"
    )
    try:
        sub = subprocess.run([sys.executable, "-I", "-c", code19], capture_output=True, text=True,
                             timeout=30, env=env19)
        clean_util = sub.returncode == 0 and sub.stdout.strip() == "True"
        sub_detail = {"rc": sub.returncode, "out": sub.stdout.strip()[-200:], "err": sub.stderr.strip()[-200:]}
    except Exception as exc:  # noqa: BLE001
        clean_util = False
        sub_detail = {"error": f"{type(exc).__name__}: {exc}"}
    pdir = hotload.plugin_dir()
    pp = pdir / "k630_probe.py"
    pp.write_text("def post_reply(text=''):\n    return 'plugin-ok'\n", encoding="utf-8")
    hotload.REGISTRY.reload()
    hook_out = hotload.REGISTRY.call("post_reply", text="hi")
    pp.unlink(missing_ok=True)
    hotload.REGISTRY.reload()
    ck("R19_hotload_imports_importlib_util_and_loads_plugin",
       clean_util and any(x[0] == "k630_probe" and x[1] == "plugin-ok" for x in hook_out),
       {"clean_process": sub_detail, "hook_out": hook_out})

    # ============================================================
    # R20 删除自定义字体：只回字体引用键，不能把 secret 设置全量回给前端
    # ============================================================
    secret_key = sorted(settings_store.secret_keys())[0]
    secret_val = "sk-k630-do-not-leak-123456"
    real_set(secret_key, secret_val)
    up = client.post("/api/fonts/upload", files={
        "file": ("k630-test.woff", b"wOFF" + b"\x00" * 64, "font/woff")})
    up_body = up.json() if up.headers.get("content-type", "").startswith("application/json") else {}
    fid = (up_body.get("font") or {}).get("id") or ""
    rd = client.delete(f"/api/fonts/{fid}")
    del_body = rd.json() if rd.headers.get("content-type", "").startswith("application/json") else {}
    raw_text = rd.text
    vals = del_body.get("values") if isinstance(del_body.get("values"), dict) else {}
    leaked = secret_val in raw_text or secret_key in vals
    ck("R20_fonts_delete_only_returns_font_ref_values",
       rd.status_code == 200 and bool(fid) and del_body.get("ok") is True
       and not leaked and set(vals.keys()).issubset(set(fonts_api._REF_KEYS)),
       {"status": rd.status_code, "fid": fid, "secret_key": secret_key,
        "value_keys": list(vals.keys()), "leaked": leaked})

    out_path = ROOT / "eval" / "autonomy" / "k630_audit_fixes.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K630 连续 20 轮审计修复（20 轮 / 21 个缺陷）",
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