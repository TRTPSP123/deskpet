# -*- coding: utf-8 -*-
"""K631 连续 20 轮审计修复回归（20 轮 / 21 个缺陷点）。

运行：python -X utf8 scripts/test_k631_audit_fixes.py
输出：eval/autonomy/k631_audit_fixes.json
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k631-test-"))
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


def _fake_req(client_host: str = "127.0.0.1", headers: dict | None = None):
    from starlette.requests import Request

    hs = {k.lower(): v for k, v in (headers or {"host": "127.0.0.1:8600"}).items()}
    raw = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in hs.items()]
    return Request({
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/", "raw_path": b"/", "query_string": b"", "headers": raw,
        "client": (client_host, 12345), "server": ("127.0.0.1", 8600),
    })


def _make_db(path: Path, table: str = "messages", rows: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    try:
        c.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY, content TEXT)")
        for i in range(rows):
            c.execute(f"INSERT INTO {table} VALUES(?,?)", (f"m{i}", f"row{i}"))
        c.commit()
    finally:
        c.close()


def _mkpack(petpack_mod, pid: str, anims: list[tuple[str, str]]) -> Path:
    """anims: [(id, filename), ...] -> 建一个最小可用的本地形象包目录。"""
    pdir = petpack_mod.PACK_ROOT / pid
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    (pdir / "animations").mkdir(parents=True, exist_ok=True)
    manifest_anims = []
    for aid, fname in anims:
        rel = f"animations/{fname}"
        (pdir / rel).write_bytes(b"x" * 10)
        manifest_anims.append({
            "id": aid, "name": aid, "category": "待机", "file": rel,
            "type": "video", "loop": False,
        })
    (pdir / "manifest.json").write_text(json.dumps({
        "id": pid, "name": pid, "animations": manifest_anims, "state_bindings": {},
    }, ensure_ascii=False), encoding="utf-8")
    return pdir


def main() -> int:
    from app import db, settings_store
    from app import main as main_mod
    from app import ws as ws_mod
    from app.api import admin as admin_api
    from app.api import migrate as migrate_api
    from app.api import moments as moments_api
    from app.api import petpack as petpack_api
    from app.api import settings as settings_api
    from app.api import share as share_api
    from app.api import voice as voice_api
    from app.core import calendar as cal
    from app.core import caps, familiarity, guardian, http_limits, intensity
    from app.core import micro_life, persona_version, petpack, social
    from app.main import app as fastapi_app
    from app.memory import annotator_runner, store
    from app.memory import pipeline as memory_pipeline
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from starlette.datastructures import Headers, UploadFile
    from starlette.websockets import WebSocketDisconnect

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    # ============================================================
    # R01 admin _local：隧道反代从 loopback 进来时不能再当本机放行
    # ============================================================
    def _is_403(fn):
        try:
            fn()
            return False
        except HTTPException as e:
            return e.status_code == 403
        except Exception:
            return False

    local_ok = admin_api._local(_fake_req("127.0.0.1", {"host": "127.0.0.1:8600"}))
    tunnel_blocked = _is_403(lambda: admin_api._local(
        _fake_req("127.0.0.1", {"host": "abc.cpolar.cn", "x-forwarded-for": "203.0.113.9"})))
    xff_blocked = _is_403(lambda: admin_api._local(
        _fake_req("127.0.0.1", {"host": "127.0.0.1:8600", "x-forwarded-for": "203.0.113.9"})))
    ck("R01_admin_local_rejects_tunnel_loopback",
       local_ok is True and tunnel_blocked and xff_blocked,
       {"local_ok": local_ok, "tunnel_blocked": tunnel_blocked, "xff_blocked": xff_blocked})

    # ============================================================
    # R02 admin 备份接口：鉴权 + 快照名路径穿越 + sample 非法 n
    # ============================================================
    backup_root = app_cfg.data_dir.parent / "backup"
    backup_root.mkdir(parents=True, exist_ok=True)
    for _name in ("snap_one", "snap_two"):
        (backup_root / _name).mkdir(parents=True, exist_ok=True)
        _make_db(backup_root / _name / "deskpet.db")
    outside = TMP / "outside_snap_k631"
    outside.mkdir(parents=True, exist_ok=True)
    _make_db(outside / "deskpet.db", rows=1)
    (backup_root / "evil.db").write_bytes(b"not-a-dir")
    rv = client.post("/api/admin/backup/verify", json={"name": "snap_one"})
    rv_j = rv.json() if rv.status_code == 200 else {}
    remote_hdr = {"host": "evil.cpolar.cn", "x-forwarded-for": "203.0.113.7"}
    r_remote_verify = client.post("/api/admin/backup/verify", json={"name": "snap_one"}, headers=remote_hdr)
    r_remote_sample = client.post("/api/admin/backup/sample", json={"n": 1}, headers=remote_hdr)
    r_remote_restore = client.post("/api/admin/restore", json={"name": "snap_one"}, headers=remote_hdr)
    traversal_statuses = {}
    for nm in ("../outside_snap_k631", str(outside), "snap_one/deskpet.db"):
        rr = client.post("/api/admin/backup/verify", json={"name": nm})
        traversal_statuses[nm] = rr.status_code
    r_restore_trav = client.post("/api/admin/restore", json={"name": "../outside_snap_k631"})
    r_restore_file = client.post("/api/admin/restore", json={"name": "evil.db"})
    restore_written = (app_cfg.data_dir / "restore.json").exists()
    r_bad_n = client.post("/api/admin/backup/sample", json={"n": "abc"})
    r_clamp_hi = client.post("/api/admin/backup/sample", json={"n": 999})
    r_clamp_lo = client.post("/api/admin/backup/sample", json={"n": -3})
    cj_hi = r_clamp_hi.json() if r_clamp_hi.status_code == 200 else {}
    cj_lo = r_clamp_lo.json() if r_clamp_lo.status_code == 200 else {}
    ck("R02_admin_backup_auth_path_and_sample",
       rv.status_code == 200 and rv_j.get("ok") is True and rv_j.get("name") == "snap_one"
       and r_remote_verify.status_code == 403 and r_remote_sample.status_code == 403
       and r_remote_restore.status_code == 403
       and all(s == 400 for s in traversal_statuses.values())
       and r_restore_trav.status_code == 400 and r_restore_file.status_code == 404
       and not restore_written and r_bad_n.status_code == 400
       and r_clamp_hi.status_code == 200 and cj_hi.get("checked") == 2
       and r_clamp_lo.status_code == 200 and cj_lo.get("checked") == 1,
       {"verify": rv.status_code, "verify_body": rv_j, "remote": [
           r_remote_verify.status_code, r_remote_sample.status_code, r_remote_restore.status_code],
        "traversal": traversal_statuses, "restore": [r_restore_trav.status_code, r_restore_file.status_code],
        "restore_written": restore_written, "bad_n": r_bad_n.status_code,
        "clamp_hi": cj_hi.get("checked"), "clamp_lo": cj_lo.get("checked")})

    # ============================================================
    # R03 share 文档上传：分块读取、超 20MB 上限即停
    # ============================================================
    class _FakeUp:
        def __init__(self):
            self.chunks = [b"abc", b"de", b"f"]
            self.reads = 0
            self.closed = False

        async def read(self, n=-1):
            self.reads += 1
            return self.chunks.pop(0) if self.chunks else b""

        async def close(self):
            self.closed = True

    fake_up = _FakeUp()
    stream_err = ""
    try:
        asyncio.run(http_limits.read_upload_limited(fake_up, 4, "文件", chunk_size=3))
    except ValueError as e:
        stream_err = str(e)
    stream_ok = ("太大" in stream_err and fake_up.reads == 2 and fake_up.closed
                 and fake_up.chunks == [b"f"])
    store.create_session("k631_share")
    with mock.patch.object(share_api, "MAX_SHARE_UPLOAD_BYTES", 1024):
        r_share_big = client.post("/api/share/file", files={
            "file": ("big.txt", b"x" * 2048, "text/plain")}, data={"session_id": "k631_share"})
    share_big_j = r_share_big.json()
    with mock.patch.object(share_api, "MAX_SHARE_UPLOAD_BYTES", 1024), \
            mock.patch("app.tools.doc_parse.parse", return_value={
                "ok": True, "name": "small.txt", "text": "小文件正文", "kind": "txt"}), \
            mock.patch.object(share_api.llm, "chat", return_value="小文件回复"), \
            mock.patch.object(share_api.memory_pipeline, "process_user_message", return_value=None):
        r_share_small = client.post("/api/share/file", files={
            "file": ("small.txt", b"hello", "text/plain")}, data={"session_id": "k631_share"})
    share_small_j = r_share_small.json()
    ck("R03_share_upload_chunked_limit",
       stream_ok and share_big_j.get("ok") is False and "太大（上限 1KB）" in share_big_j.get("error", "")
       and share_small_j.get("ok") is True and share_small_j.get("reply") == "小文件回复",
       {"stream_err": stream_err, "reads": fake_up.reads, "closed": fake_up.closed,
        "big": share_big_j, "small": share_small_j})

    # ============================================================
    # R04 migrate preview：流式读请求体，超 80MB 不先整包进内存
    # ============================================================
    req_state = {"yielded": 0}

    async def _gen():
        for c in (b"abc", b"def", b"ghi"):
            req_state["yielded"] += 1
            yield c

    class _StreamReq:
        headers = {}

        def stream(self):
            return _gen()

    req_err = ""
    try:
        asyncio.run(http_limits.read_request_limited(_StreamReq(), 4, "文件"))
    except ValueError as e:
        req_err = str(e)
    stream_req_ok = ("太大" in req_err and req_state["yielded"] == 2)
    with mock.patch.object(migrate_api, "MAX_IMPORT_PREVIEW_BYTES", 100):
        r_prev_big = client.post("/api/memory/import/preview", params={"name": "upload.jsonl"},
                                 content=b"x" * 200)
    ck("R04_migrate_preview_stream_limit",
       stream_req_ok and r_prev_big.status_code == 413 and "太大" in r_prev_big.text,
       {"err": req_err, "yielded": req_state["yielded"], "status": r_prev_big.status_code,
        "text": r_prev_big.text[:200]})

    # ============================================================
    # R05 语音上传：clip / asr / call_save 都有分块大小上限
    # ============================================================
    clip_dir = Path(voice_api._clip_dir())
    clip_dir.mkdir(parents=True, exist_ok=True)
    before_clips = {p.name for p in clip_dir.iterdir()}
    with mock.patch.object(voice_api, "MAX_VOICE_UPLOAD_BYTES", 1024), \
            mock.patch.object(voice_api, "MAX_CALL_UPLOAD_BYTES", 1024):
        rv_clip = client.post("/api/voice/clip", files={"file": ("big.webm", b"x" * 2048, "audio/webm")})
        rv_asr = client.post("/api/voice/asr", files={"file": ("big.webm", b"x" * 2048, "audio/webm")})
        rv_call = client.post("/api/call/save", files={"file": ("big.webm", b"x" * 2048, "audio/webm")},
                              data={"session_id": "k631_share"})
    after_clips = {p.name for p in clip_dir.iterdir()}
    cj_clip, cj_asr, cj_call = rv_clip.json(), rv_asr.json(), rv_call.json()
    ck("R05_voice_uploads_chunked_limit",
       cj_clip.get("ok") is False and "太大" in cj_clip.get("error", "")
       and cj_asr.get("ok") is False and "太大" in cj_asr.get("error", "")
       and cj_call.get("ok") is False and "太大" in cj_call.get("error", "")
       and before_clips == after_clips,
       {"clip": cj_clip, "asr": cj_asr, "call": cj_call, "new_clips": sorted(after_clips - before_clips)})

    # ============================================================
    # R06 /api/voice/asr：识别 m4a，并有 Content-Type 兜底
    # ============================================================
    captured_fmts: list[str] = []

    async def _fake_asr(data, fmt):
        captured_fmts.append(fmt)
        return "测试转写"

    with mock.patch.object(voice_api, "_transcribe_audio", _fake_asr):
        r_m4a = client.post("/api/voice/asr", files={"file": ("voice.m4a", b"1234", "audio/mp4")})
        r_mime = client.post("/api/voice/asr", files={"file": ("blob", b"1234", "audio/mp4")})
    fmts = [voice_api._asr_fmt("x.m4a", ""), voice_api._asr_fmt("x.opus", ""),
            voice_api._asr_fmt("blob", "audio/webm"), voice_api._asr_fmt("blob", "audio/mpeg")]
    ck("R06_voice_asr_m4a_and_mime_fallback",
       captured_fmts == ["m4a", "m4a"] and fmts == ["m4a", "ogg", "webm", "mp3"]
       and r_m4a.json().get("ok") is True and r_mime.json().get("text") == "测试转写",
       {"captured": captured_fmts, "direct": fmts, "m4a": r_m4a.json(), "mime": r_mime.json()})

    # ============================================================
    # R07 朋友圈语音条：分块读取 + 8MB 上限，拒绝时不落盘
    # ============================================================
    ma_dir = Path(moments_api.DATA_HOME) / "moments_audio"
    before_ma = {p.name for p in ma_dir.iterdir()} if ma_dir.is_dir() else set()
    with mock.patch.object(moments_api, "MAX_MOMENT_AUDIO_BYTES", 1024):
        r_ma_big = client.post("/api/moments/upload-audio",
                               files={"file": ("voice.webm", b"x" * 2048, "audio/webm")})
    after_ma = {p.name for p in ma_dir.iterdir()} if ma_dir.is_dir() else set()
    ma_j = r_ma_big.json()
    ck("R07_moments_audio_chunked_limit",
       ma_j.get("ok") is False and "太大（上限 1KB）" in ma_j.get("error", "") and before_ma == after_ma,
       {"body": ma_j, "new_files": sorted(after_ma - before_ma)})

    # ============================================================
    # R08 WS 监护人暂停：落库+ack+提示，不生成、不抽记忆
    # ============================================================
    store.create_session("k631_ws_pause")
    with mock.patch("app.core.guardian.is_paused", return_value=True), \
            mock.patch("app.core.guardian.note", return_value="暂停测试提示"), \
            mock.patch.object(ws_mod, "_generate_reply") as gen_mock, \
            mock.patch.object(ws_mod.task_queue, "enqueue") as enq_mock:
        with client.websocket_connect("/ws?session_id=k631_ws_pause&client_id=c-pause") as ws:
            ws.send_json({"type": "user_message", "content": "暂停时说话",
                          "client_msg_id": "pause-1", "content_type": "text"})
            m1 = ws.receive_json()
            m2 = ws.receive_json()
            ws.send_json({"type": "ping", "ts": 42})
            m3 = ws.receive_json()
    saved_n = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE session_id=? AND client_msg_id=?",
        ("k631_ws_pause", "pause-1")).fetchone()[0]
    ck("R08_ws_guardian_pause_blocks_reply_and_memory",
       m1.get("type") == "ack" and m2.get("type") == "system_warning"
       and m2.get("content") == "暂停测试提示" and m3.get("type") == "pong"
       and not gen_mock.called and not enq_mock.called and saved_n == 1,
       {"frames": [m1.get("type"), m2.get("type"), m3.get("type")], "warning": m2.get("content"),
        "gen_called": gen_mock.called, "enqueue_called": enq_mock.called, "saved_n": saved_n})

    # ============================================================
    # R09 WS 幂等重发：保留语音/来源/括号字段
    # ============================================================
    store.create_session("k631_ws_dup")
    u_msg = store.save_message("k631_ws_dup", "user", "原话", client_msg_id="dup-1")
    a_msg = store.save_message(
        "k631_ws_dup", "assistant", "语音回复", content_type="voice", audio="voice_test.mp3",
        audio_ms=1800, source="tts", bracket="（笑）")
    with mock.patch.object(ws_mod, "_generate_reply") as gen_mock2:
        with client.websocket_connect("/ws?session_id=k631_ws_dup&client_id=c-dup") as ws:
            ws.send_json({"type": "user_message", "content": "原话",
                          "client_msg_id": "dup-1", "content_type": "text"})
            d1 = ws.receive_json()
            d2 = ws.receive_json()
    ck("R09_ws_duplicate_preserves_voice_fields",
       d1.get("type") == "ack" and d2.get("type") == "message"
       and d2.get("content_type") == "voice" and d2.get("audio") == "voice_test.mp3"
       and int(d2.get("audio_ms") or 0) == 1800 and d2.get("source") == "tts"
       and d2.get("bracket") == "（笑）" and d2.get("content") == "语音回复"
       and not gen_mock2.called,
       {"frames": [d1.get("type"), d2.get("type")], "reply": d2,
        "expected_seq": a_msg.get("seq"), "user_seq": u_msg.get("seq")})

    # ============================================================
    # R10 WS 畸形字段：安全解析不断连 + 非 dict 消息回错误
    # ============================================================
    store.create_session("k631_ws_bad")
    with mock.patch.object(ws_mod, "_generate_reply") as gen_mock3, \
            mock.patch.object(ws_mod.task_queue, "enqueue") as enq_mock3:
        with client.websocket_connect("/ws?session_id=k631_ws_bad&client_id=c-bad") as ws:
            ws.send_json({"type": "resume", "last_acked_seq": "not-a-number"})
            b1 = ws.receive_json()
            ws.send_json({"type": "ping", "ts": 1})
            b2 = ws.receive_json()
            ws.send_json([1, 2])
            b3 = ws.receive_json()
            ws.send_json({"type": "ping", "ts": 2})
            b4 = ws.receive_json()
            ws.send_json({"type": "user_message", "content": "你好",
                          "client_msg_id": "bad-audio", "audio_ms": "abc"})
            b5 = ws.receive_json()
            ws.send_json({"type": "ping", "ts": 3})
            b6 = ws.receive_json()
    bad_ms = conn.execute(
        "SELECT audio_ms FROM messages WHERE session_id=? AND client_msg_id=?",
        ("k631_ws_bad", "bad-audio")).fetchone()
    ck("R10_ws_malformed_fields_graceful",
       b1.get("type") == "resume_done" and b2.get("type") == "pong" and b2.get("ts") == 1
       and b3.get("type") == "error" and b3.get("code") == "bad_message"
       and b4.get("type") == "pong" and b5.get("type") == "ack"
       and b6.get("type") == "pong" and b6.get("ts") == 3
       and bad_ms is not None and int(bad_ms[0] or 0) == 0,
       {"frames": [b1.get("type"), b2.get("type"), b3.get("type"), b4.get("type"),
                   b5.get("type"), b6.get("type")], "bad_audio_ms": bad_ms[0] if bad_ms else None})

    # ============================================================
    # R11 WS 配对鉴权异常：fail-closed 关连接 4401
    # ============================================================
    closed_code = None
    with mock.patch("app.core.pairing.authorized", side_effect=RuntimeError("pairing boom")):
        try:
            with client.websocket_connect("/ws?session_id=k631_ws_bad&client_id=c-pairfail") as ws:
                ws.receive_json()
        except WebSocketDisconnect as exc:
            closed_code = exc.code
        except Exception as exc:  # noqa: BLE001
            closed_code = f"{type(exc).__name__}: {exc}"
    ck("R11_ws_pairing_exception_fail_closed",
       closed_code == 4401,
       {"closed_code": closed_code})

    # ============================================================
    # R12 生日解析：拒绝 2 月 31 日等非法日期，2 月 29 日保留
    # ============================================================
    bdays = {
        "1995-03-08": (3, 8), "3月8日": (3, 8), "0308": (3, 8),
        "2月29日": (2, 29), "0229": (2, 29),
        "1995-02-31": None, "2月30日": None, "0230": None, "1995-13-01": None, "4月31日": None,
    }
    got_bdays = {k: cal._parse_birthday(k) for k in bdays}
    ck("R12_birthday_rejects_impossible_dates", got_bdays == bdays, got_bdays)

    # ============================================================
    # R13 intensity.permit：并发只放行一次
    # ============================================================
    intensity.reset()
    rounds_ok = True
    round_details = []
    for r in range(6):
        key = f"k631_same_key_{r}"
        barrier = threading.Barrier(12)
        out: list[bool] = []
        lk = threading.Lock()

        def _worker(k=key, b=barrier):
            b.wait()
            v = intensity.permit(k)
            with lk:
                out.append(bool(v))

        ts = [threading.Thread(target=_worker) for _ in range(12)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        ones = sum(1 for x in out if x)
        round_details.append(ones)
        if ones != 1:
            rounds_ok = False
    ck("R13_intensity_permit_thread_safe_once",
       rounds_ok and len(round_details) == 6, {"true_per_round": round_details})
    intensity.reset()

    # ============================================================
    # R14 limit 夹紧：负值不再触发 SQLite LIMIT -1 返回整表
    # ============================================================
    with db._lock:
        for i in range(2):
            conn.execute(
                "INSERT INTO memory_versions(id,memory_type,memory_id,old_value,new_value,reason,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"k631_pv_{i}", "persona", "core", "{}", json.dumps({"n": i}), "test", "applied", 1000 + i))
        for i in range(205):
            conn.execute(
                "INSERT INTO cap_audit(id,key,action,detail,created_at) VALUES(?,?,?,?,?)",
                (f"k631_cap_{i}", "weather", "grant", "on", 1000 + i))
        for i in range(3):
            conn.execute(
                "INSERT INTO familiarity_log(id,session_id,day,from_level,to_level,depth,reason,created_at,user_id,pet_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (f"k631_fam_{i}", "s", "2026-12-22", i, i + 1, 10 + i, "test", 1000 + i, "k631_u", "k631_p"))
        base_m = int(time.time() * 1000)
        for i in range(105):
            conn.execute(
                "INSERT INTO moments(content,sticker,mood,source_type,source_ref,time_slot,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (f"k631_moment_{i}", "", "calm", "test", "", "day", base_m + i))
        conn.commit()
    try:
        pv_neg = persona_version.versions(-1)
        pv_big = persona_version.versions(9999)
        cap_neg = caps.audit(-1)
        cap_big = caps.audit(9999)
        with mock.patch.object(familiarity, "_scope", return_value=("k631_u", "k631_p")):
            fam_neg = familiarity.history(-1)
            fam_big = familiarity.history(9999)
        with mock.patch.object(moments_api, "_enabled", return_value=True):
            moments_neg = client.get("/api/moments/list", params={"limit": -1}).json()
            moments_big = client.get("/api/moments/list", params={"limit": 9999}).json()
        ck("R14_limits_clamped_against_negative_and_huge",
           len(pv_neg) == 1 and len(pv_big) == 2
           and len(cap_neg) == 1 and len(cap_big) == 200
           and len(fam_neg) == 1 and len(fam_big) == 3
           and len(moments_neg.get("items") or []) == 1
           and len(moments_big.get("items") or []) == 100,
           {"persona_version": [len(pv_neg), len(pv_big)], "caps": [len(cap_neg), len(cap_big)],
            "familiarity": [len(fam_neg), len(fam_big)],
            "moments": [len(moments_neg.get("items") or []), len(moments_big.get("items") or [])]})
    finally:
        with db._lock:
            conn.execute("DELETE FROM memory_versions WHERE id LIKE 'k631_pv_%'")
            conn.execute("DELETE FROM cap_audit WHERE id LIKE 'k631_cap_%'")
            conn.execute("DELETE FROM familiarity_log WHERE id LIKE 'k631_fam_%'")
            conn.execute("DELETE FROM moments WHERE content LIKE 'k631_moment_%'")
            conn.commit()

    # ============================================================
    # R15 micro_life：真实 0 值保留，不因 or 被替换成默认非零
    # ============================================================
    zero_state = {"energy": 0, "valence": 0, "arousal": 0, "curiosity": 0,
                  "competence": 0, "autonomy": 0, "mood_label": "calm"}
    with mock.patch.object(micro_life._ws, "ensure_state", return_value=zero_state):
        m_zero = micro_life._mood_snapshot(None, 0)
    with mock.patch.object(micro_life._ws, "ensure_state", return_value={}):
        m_empty = micro_life._mood_snapshot(None, 0)
    zero_ok = all(m_zero[k] == 0.0 for k in ("energy", "valence", "arousal", "curiosity", "competence", "autonomy"))
    defaults_ok = (m_empty["energy"] == 0.78 and m_empty["arousal"] == 0.35
                   and m_empty["curiosity"] == 0.55 and m_empty["competence"] == 0.5
                   and m_empty["autonomy"] == 0.5 and m_empty["valence"] == 0.0)
    ck("R15_micro_life_preserves_zero_values", zero_ok and defaults_ok,
       {"zero": m_zero, "empty": m_empty})

    # ============================================================
    # R16 migrate import_csv：事务锁 + 大小/行数上限 + salience 有限值夹紧
    # ============================================================
    csv_text = "what,when,tag,salience\n" \
               "k631_csv_nan,,t,nan\n" \
               "k631_csv_neg,,t,-5\n" \
               "k631_csv_big,,t,9\n" \
               "k631_csv_ok,,t,0.4\n"
    r_csv = client.post("/api/memory/import/csv", json={"text": csv_text})
    vals = {}
    for row in conn.execute("SELECT what, salience FROM episodes WHERE what LIKE 'k631_csv_%'").fetchall():
        vals[row["what"]] = round(float(row["salience"]), 4)
    expect_vals = {"k631_csv_nan": 0.8, "k631_csv_neg": 0.0, "k631_csv_big": 1.0, "k631_csv_ok": 0.4}
    with mock.patch.object(migrate_api, "MAX_CSV_ROWS", 2):
        r_csv_rows = client.post("/api/memory/import/csv", json={
            "text": "what,salience\nk631_csv_r1,0.1\nk631_csv_r2,0.2\nk631_csv_r3,0.3\n"})
    leftover_rows = conn.execute(
        "SELECT COUNT(*) FROM episodes WHERE what IN ('k631_csv_r1','k631_csv_r2','k631_csv_r3')"
    ).fetchone()[0]
    with mock.patch.object(migrate_api, "MAX_CSV_BYTES", 20):
        r_csv_bytes = client.post("/api/memory/import/csv", json={"text": csv_text})

    class _TrackLock:
        def __init__(self, inner):
            self.inner = inner
            self.entries = 0

        def __enter__(self):
            self.entries += 1
            return self.inner.__enter__()

        def __exit__(self, *a):
            return self.inner.__exit__(*a)

    orig_lock = db._lock
    tracker = _TrackLock(orig_lock)
    db._lock = tracker
    try:
        res_lock = migrate_api.import_csv(migrate_api.CsvIn(text="what,salience\nk631_csv_lock,0.5\n"))
    finally:
        db._lock = orig_lock
    lock_row = conn.execute("SELECT salience FROM episodes WHERE what='k631_csv_lock'").fetchone()
    with db._lock:
        conn.execute("DELETE FROM episodes WHERE what LIKE 'k631_csv_%'")
        conn.commit()
    ck("R16_migrate_csv_lock_limits_salience",
       r_csv.status_code == 200 and r_csv.json().get("ok") is True
       and {k: vals.get(k) for k in expect_vals} == expect_vals
       and r_csv_rows.status_code == 413 and leftover_rows == 0
       and r_csv_bytes.status_code == 413
       and tracker.entries >= 1 and res_lock.get("written") == 1
       and lock_row is not None and abs(float(lock_row[0]) - 0.5) < 1e-6,
       {"status": r_csv.status_code, "vals": vals, "rows_status": r_csv_rows.status_code,
        "leftover": leftover_rows, "bytes_status": r_csv_bytes.status_code,
        "lock_entries": tracker.entries, "lock_res": res_lock})

    # ============================================================
    # R17 share_file：同步解析/LLM/记忆管线移到线程，不阻塞事件循环
    # ============================================================
    store.create_session("k631_async")
    seen_threads: dict[str, int] = {}

    def _slow_parse(name, data):
        seen_threads["parse"] = threading.get_ident()
        time.sleep(0.25)
        return {"ok": True, "name": name, "text": "文档正文", "kind": "txt"}

    def _slow_chat(messages):
        seen_threads["llm"] = threading.get_ident()
        time.sleep(0.25)
        return "读完了，不错"

    def _slow_mem(sid, mid, text):
        seen_threads["mem"] = threading.get_ident()
        time.sleep(0.15)

    async def _async_scenario():
        main_tid = threading.get_ident()
        ticks: list[float] = []
        stop = {"v": False}

        async def _ticker():
            while not stop["v"]:
                ticks.append(time.perf_counter())
                await asyncio.sleep(0.02)

        task = asyncio.create_task(_ticker())
        up = UploadFile(io.BytesIO(b"hello"), filename="k631.txt",
                        headers=Headers({"content-type": "text/plain"}))
        try:
            res = await share_api.share_file(up, "k631_async", "")
        finally:
            stop["v"] = True
            await task
        return res, ticks, main_tid

    with mock.patch("app.tools.doc_parse.parse", side_effect=_slow_parse), \
            mock.patch.object(share_api.llm, "chat", side_effect=_slow_chat), \
            mock.patch.object(share_api.memory_pipeline, "process_user_message", side_effect=_slow_mem):
        res_async, ticks, main_tid = asyncio.run(_async_scenario())
    offloaded = len(seen_threads) == 3 and all(tid != main_tid for tid in seen_threads.values())
    ck("R17_share_async_offloads_blocking_work",
       res_async.get("ok") is True and res_async.get("reply") == "读完了，不错"
       and len(ticks) >= 5 and offloaded,
       {"result": res_async, "ticks": len(ticks), "threads_same_as_main": {
           k: (v == main_tid) for k, v in seen_threads.items()}})

    # ============================================================
    # R18 petpack：上传大小/数量限制、写失败回滚、删除路径校验与回滚
    # ============================================================
    pack_ids = ["k631packadd", "k631packevil", "k631packdel"]
    try:
        pdir_add = _mkpack(petpack, "k631packadd", [("idle_one", "idle_one.webm"), ("idle_two", "idle_two.webm")])
        err_count = err_bytes = err_rollback = err_delete_trav = err_delete_rb = ""
        with mock.patch.object(petpack, "MAX_FILES", 2):
            try:
                petpack.add_animations("k631packadd", [("new.png", b"pngbytes")])
            except petpack.PetPackError as e:
                err_count = str(e)
        no_count_file = not (pdir_add / "animations" / "new.png").exists()
        with mock.patch.object(petpack, "MAX_BYTES", 5):
            try:
                petpack.add_animations("k631packadd", [("big.png", b"x" * 50)])
            except petpack.PetPackError as e:
                err_bytes = str(e)
        no_bytes_file = not (pdir_add / "animations" / "big.png").exists()
        with mock.patch.object(petpack, "_save_manifest", side_effect=RuntimeError("disk full")):
            try:
                petpack.add_animations("k631packadd", [("rollback.png", b"123")])
            except petpack.PetPackError as e:
                err_rollback = str(e)
        no_rb_file = not (pdir_add / "animations" / "rollback.png").exists()
        add_ok = petpack.add_animations("k631packadd", [("good.png", b"123")])
        good_path = pdir_add / "animations" / "good.png"
        good_exists = good_path.exists()
        petpack.delete_animations("k631packadd", ["animations/good.png"])
        good_removed = not good_path.exists()
        with mock.patch.object(petpack_api, "MAX_ANIM_FILE_BYTES", 16):
            r_api_big = client.post("/api/petpack/k631packadd/animations/add",
                                    files=[("files", ("api_big.png", b"x" * 32, "image/png"))])
        with mock.patch.object(petpack, "MAX_FILES", 1):
            r_api_many = client.post("/api/petpack/k631packadd/animations/add",
                                     files=[("files", ("m1.png", b"1", "image/png")),
                                            ("files", ("m2.png", b"2", "image/png"))])
        no_api_files = not (pdir_add / "animations" / "api_big.png").exists() and \
            not (pdir_add / "animations" / "m1.png").exists()

        pdir_evil = _mkpack(petpack, "k631packevil", [("bad", "ok.webm")])
        # 篡改 manifest 塞入越界相对路径，且包外放一个真实文件验证不会被删
        mpath = pdir_evil / "manifest.json"
        man = json.loads(mpath.read_text(encoding="utf-8"))
        man["animations"].append({"id": "trav", "name": "trav", "category": "x",
                                  "file": "../../k631_evil.webm", "type": "video", "loop": False})
        mpath.write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
        outside_evil = petpack.PACK_ROOT.parent / "k631_evil.webm"
        outside_evil.write_bytes(b"outside")
        try:
            petpack.delete_animations("k631packevil", ["../../k631_evil.webm"])
        except petpack.PetPackError as e:
            err_delete_trav = str(e)
        evil_still = outside_evil.exists()
        outside_evil.unlink(missing_ok=True)

        pdir_del = _mkpack(petpack, "k631packdel", [("a", "a.webm"), ("b", "b.webm")])
        with mock.patch.object(petpack, "_save_manifest", side_effect=RuntimeError("disk full")):
            try:
                petpack.delete_animations("k631packdel", ["animations/a.webm"])
            except petpack.PetPackError as e:
                err_delete_rb = str(e)
        del_rb_files = (pdir_del / "animations" / "a.webm").exists() and (pdir_del / "animations" / "b.webm").exists()
        del_rb_no_stage = not list((pdir_del / "animations").glob("*.del-*"))
        del_man_n = len(json.loads((pdir_del / "manifest.json").read_text(encoding="utf-8")).get("animations") or [])
        ck("R18_petpack_upload_limits_rollback_and_delete_guard",
           "上限" in err_count and no_count_file and "上限" in err_bytes and no_bytes_file
           and "动作" in err_rollback and no_rb_file
           and add_ok.get("ok") is True and good_exists and good_removed
           and r_api_big.status_code == 400 and "太大（上限 16B）" in r_api_big.text
           and r_api_many.status_code == 400 and "一次最多加" in r_api_many.text and no_api_files
           and "不合法" in err_delete_trav and evil_still
           and "动作没有删" in err_delete_rb and del_rb_files and del_rb_no_stage and del_man_n == 2,
           {"err_count": err_count, "err_bytes": err_bytes, "err_rollback": err_rollback,
            "add_ok": add_ok, "api_big": [r_api_big.status_code, r_api_big.text[:120]],
            "api_many": [r_api_many.status_code, r_api_many.text[:120]],
            "delete_trav": err_delete_trav, "evil_still": evil_still,
            "delete_rb": err_delete_rb, "rb_files": del_rb_files, "rb_staged": del_rb_no_stage,
            "rb_manifest_n": del_man_n})
    finally:
        for pid in pack_ids:
            shutil.rmtree(petpack.PACK_ROOT / pid, ignore_errors=True)

    # ============================================================
    # R19 开关布尔解析统一：annotator / social / context / proactive
    # ============================================================
    annot_results = {}
    for val in ("false", "off", "0", "true", "on", "1"):
        settings_store.set("memory.annotator.enabled", val)
        annot_results[val] = annotator_runner.enabled()
    settings_store.set("memory.annotator.enabled", "1")
    social_results = {}
    for val in ("false", "off", "0", "true", "on", "1"):
        with mock.patch.object(social, "_state_get", return_value=val):
            social_results[val] = social.is_auto_enabled()
    context_src = (ROOT / "app" / "core" / "context.py").read_text(encoding="utf-8")
    proactive_src = (ROOT / "app" / "tasks" / "proactive.py").read_text(encoding="utf-8")
    uses_get_bool = ('get_bool("memory.v3_inject"' in context_src
                     and 'get_bool("proactive.gate_enforce"' in proactive_src)
    ck("R19_boolean_toggles_use_to_bool",
       annot_results == {"false": False, "off": False, "0": False,
                         "true": True, "on": True, "1": True}
       and social_results == {"false": False, "off": False, "0": False,
                              "true": True, "on": True, "1": True}
       and uses_get_bool,
       {"annotator": annot_results, "social": social_results, "uses_get_bool": uses_get_bool})

    # ============================================================
    # R20 migrate_data：目标重叠拒绝、校验失败不改配置；启动回滚安全备份含 WAL
    # ============================================================
    cfg_dir = TMP / "appdata" / "DeskPet"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = cfg_dir / "config.yaml"
    orig_cfg_text = "data:\n  home: " + str(app_cfg.data_dir) + "\n"
    cfg_file.write_text(orig_cfg_text, encoding="utf-8")
    res_overlap = settings_api.migrate_data(
        settings_api.MigrateIn(target=str(app_cfg.data_dir)), _fake_req())
    overlap_no_dir = not (app_cfg.data_dir / "DeskPetData").exists()
    store.create_session("k631_migrate_src")
    store.save_message("k631_migrate_src", "user", "迁移校验用消息")
    newhome = TMP / "newhome_k631"
    real_connect = sqlite3.connect

    class _ZeroConn:
        def execute(self, *a, **k):
            return self

        def fetchone(self):
            return (0,)

        def close(self):
            pass

    def _fake_connect(path, *a, **k):
        if "DeskPetData" in str(path):
            return _ZeroConn()
        return real_connect(path, *a, **k)

    with mock.patch.object(sqlite3, "connect", side_effect=_fake_connect):
        res_fail = settings_api.migrate_data(
            settings_api.MigrateIn(target=str(newhome)), _fake_req())
    cfg_after = cfg_file.read_text(encoding="utf-8")
    cfg_unchanged = str(app_cfg.data_dir) in cfg_after and "newhome_k631" not in cfg_after
    no_cfg_tmp = not list(cfg_dir.glob("config.yaml.tmp"))
    shutil.rmtree(newhome, ignore_errors=True)

    # 启动回滚安全备份：旧库已提交数据还在 WAL 里时，pre-restore 备份必须带上它
    rdir = TMP / "restoretest_k631"
    data_src = rdir / "orig" / "data"
    data_src.mkdir(parents=True, exist_ok=True)
    old_db = data_src / "deskpet.db"
    c_wal = sqlite3.connect(str(old_db))
    c_wal.execute("PRAGMA journal_mode=WAL")
    c_wal.execute("PRAGMA wal_autocheckpoint=0")
    c_wal.execute("CREATE TABLE messages(id TEXT PRIMARY KEY, content TEXT)")
    c_wal.execute("INSERT INTO messages VALUES('m1','from-wal')")
    c_wal.commit()
    crashed_root = rdir / "crashed"
    data2 = crashed_root / "data"
    data2.mkdir(parents=True, exist_ok=True)
    for fn in ("deskpet.db", "deskpet.db-wal", "deskpet.db-shm"):
        sp = data_src / fn
        if sp.exists():
            shutil.copy2(sp, data2 / fn)
    wal_copied = (data2 / "deskpet.db-wal").exists() and (data2 / "deskpet.db-wal").stat().st_size > 0
    c_wal.close()
    snap2 = rdir / "backup" / "snap_restore"
    snap2.mkdir(parents=True, exist_ok=True)
    _make_db(snap2 / "deskpet.db")
    c_s = sqlite3.connect(str(snap2 / "deskpet.db"))
    c_s.execute("UPDATE messages SET content='from-snapshot' WHERE id='m0'")
    c_s.commit()
    c_s.close()
    (data2 / "restore.json").write_text(
        json.dumps({"snapshot": str(snap2), "at": int(time.time() * 1000)}), encoding="utf-8")
    orig_data_dir, orig_db_path = app_cfg.data_dir, app_cfg.db_path
    try:
        app_cfg.data_dir = data2
        app_cfg.db_path = data2 / "deskpet.db"
        main_mod._apply_pending_restore()
    finally:
        app_cfg.data_dir, app_cfg.db_path = orig_data_dir, orig_db_path
    c_r = sqlite3.connect(str(data2 / "deskpet.db"))
    restored_rows = [r[0] for r in c_r.execute("SELECT content FROM messages ORDER BY id").fetchall()]
    c_r.close()
    safe_dir = crashed_root / "backup"
    safes = sorted(safe_dir.glob("pre-restore_*.db"))
    safe_rows = []
    if safes:
        c_b = sqlite3.connect(str(safes[0]))
        try:
            safe_rows = [r[0] for r in c_b.execute("SELECT content FROM messages ORDER BY id").fetchall()]
        finally:
            c_b.close()
    flag_gone = not (data2 / "restore.json").exists()
    ck("R20_migrate_guard_and_restore_wal_backup",
       res_overlap.get("ok") is False and "不能" in res_overlap.get("error", "") and overlap_no_dir
       and res_fail.get("ok") is False and "新位置少" in res_fail.get("error", "")
       and cfg_unchanged and no_cfg_tmp
       and wal_copied and restored_rows == ["from-snapshot"] and safe_rows == ["from-wal"] and flag_gone,
       {"overlap": res_overlap, "fail": res_fail, "cfg_unchanged": cfg_unchanged,
        "no_cfg_tmp": no_cfg_tmp, "wal_copied": wal_copied, "restored": restored_rows,
        "safe_backups": [p.name for p in safes], "safe_rows": safe_rows, "flag_gone": flag_gone})

    out_path = ROOT / "eval" / "autonomy" / "k631_audit_fixes.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K631 连续 20 轮审计修复（20 轮 / 21 个缺陷点）",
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