# -*- coding: utf-8 -*-
"""K632 连续 20 轮审计修复回归（20 轮 / 20 个缺陷点）。

运行：python -X utf8 scripts/test_k632_audit_fixes.py
输出：eval/autonomy/k632_audit_fixes.json
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k632-test-"))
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


def main() -> int:
    from app import db, settings_store
    from app.api import activity as activity_api
    from app.api import backgrounds as backgrounds_api
    from app.api import chatlog as chatlog_api
    from app.api import fonts as fonts_api
    from app.api import message as message_api
    from app.api import onboarding as onboarding_api
    from app.api import pairing as pairing_api
    from app.api import session as session_api
    from app.api import stats as stats_api
    from app.api import support as support_api
    from app.api import voice as voice_api
    from app.core import backup as backup_mod
    from app.core import due_date, idempotency, main_session, micro_goals
    from app.core import seq as seq_mod
    from app.llm import reply as reply_mod
    from app.main import app as fastapi_app
    from app.memory import activity, store
    from app.tasks import proactive, selfstate
    from app.voice import voiceprint
    from fastapi.testclient import TestClient

    db.get_root_conn()
    conn = db.get_conn()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    # ============================================================
    # R01 support 日志尾巴：只 seek/read 末尾 200KB，不整份读进内存
    # ============================================================
    log_home = TMP / "k632_support_home"
    (log_home / "logs").mkdir(parents=True, exist_ok=True)
    big = ("行内容-0123456789\n" * 12000)  # > 200KB
    (log_home / "logs" / "app.log").write_bytes(big.encode("utf-8"))
    orig_support_home = support_api.DATA_HOME
    support_api.DATA_HOME = log_home
    tail_err = ""
    tail_txt = ""
    try:
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not read whole file")):
            tail_txt = support_api.tail_log()
    except Exception as exc:  # noqa: BLE001
        tail_err = f"{type(exc).__name__}:{exc}"
    small_txt = ""
    try:
        (log_home / "logs" / "app.log").write_bytes(b"small-tail\n")
        small_txt = support_api.tail_log()
    except Exception as exc:  # noqa: BLE001
        tail_err = tail_err or f"{type(exc).__name__}:{exc}"
    finally:
        support_api.DATA_HOME = orig_support_home
    ck("R01_support_log_tail_seek_only",
       not tail_err and tail_txt.startswith("（只显示最后 200KB）\n")
       and tail_txt.endswith(big[-800:]) and len(tail_txt.encode("utf-8")) <= 200 * 1024 + 64
       and small_txt == "small-tail\n",
       {"err": tail_err, "prefix": tail_txt[:24], "tail_len": len(tail_txt), "small": small_txt})

    # ============================================================
    # R02 session.desktop_enabled 统一布尔解析：off/no 也要能关
    # ============================================================
    desktop_results = {}
    for val in ("0", "off", "no", "false", "1", "on", "yes", "true"):
        settings_store.set("presence.desktop_enabled", val)
        desktop_results[val] = session_api.desktop_enabled()
    settings_store.set("presence.desktop_enabled", "off")
    r_api_off = client.get("/api/presence/desktop").json()
    settings_store.set("presence.desktop_enabled", "1")
    r_api_on = client.get("/api/presence/desktop").json()
    ck("R02_desktop_enabled_to_bool",
       desktop_results == {"0": False, "off": False, "no": False, "false": False,
                           "1": True, "on": True, "yes": True, "true": True}
       and r_api_off.get("enabled") is False and r_api_on.get("enabled") is True,
       {"direct": desktop_results, "api_off": r_api_off, "api_on": r_api_on})

    # ============================================================
    # R03 HTTP 幂等重发：原回复保留 source / bracket
    # ============================================================
    sid_dup = "k632_msg_dup"
    store.create_session(sid_dup)
    store.save_message(sid_dup, "user", "原话", client_msg_id="k632-dup-1")
    store.save_message(sid_dup, "assistant", "语音回复", content_type="voice",
                       audio="clip_test.mp3", audio_ms=1200, source="tts", bracket="（笑）")
    with mock.patch.object(reply_mod, "generate_reply") as gen_mock:
        r_dup = client.post("/api/message", json={
            "session_id": sid_dup, "content": "原话", "client_msg_id": "k632-dup-1"})
    dup_j = r_dup.json() if r_dup.status_code == 200 else {}
    dup_reply = dup_j.get("reply") or {}
    ck("R03_http_duplicate_keeps_source_bracket",
       r_dup.status_code == 200 and dup_reply.get("duplicate") is True
       and dup_reply.get("source") == "tts" and dup_reply.get("bracket") == "（笑）"
       and dup_reply.get("audio") == "clip_test.mp3" and int(dup_reply.get("audio_ms") or 0) == 1200
       and not gen_mock.called,
       {"status": r_dup.status_code, "reply": dup_reply, "gen_called": gen_mock.called})

    # ============================================================
    # R04 HTTP 消息 audio_ms 负数不能落库
    # ============================================================
    sid_ms = "k632_msg_ms"
    store.create_session(sid_ms)
    fake_reply = {"reply": "收到", "source": "test", "bracket": None,
                  "emotion": "calm", "emotion_intensity": 0.0, "performance": None}
    with mock.patch.object(reply_mod, "generate_reply", return_value=fake_reply), \
            mock.patch.object(message_api.task_queue, "enqueue"), \
            mock.patch.object(message_api.followup, "check_stop"):
        r_neg = client.post("/api/message", json={
            "session_id": sid_ms, "content": "负数时长", "client_msg_id": "k632-neg-ms",
            "audio_ms": -500, "content_type": "text"})
    neg_row = conn.execute(
        "SELECT audio_ms FROM messages WHERE session_id=? AND client_msg_id=?",
        (sid_ms, "k632-neg-ms")).fetchone()
    ck("R04_message_audio_ms_non_negative",
       r_neg.status_code == 200 and neg_row is not None and int(neg_row[0] or 0) == 0,
       {"status": r_neg.status_code, "audio_ms": neg_row[0] if neg_row else None})

    # ============================================================
    # R05 搜索 LIKE 通配符转义：% 和 _ 按字面匹配（底本 + 聊天记录）
    # ============================================================
    sid_search = "k632_search"
    store.create_session(sid_search)
    for txt in ("进展 100% 完成", "进展 1000 完成", "下划线 a_b 测试", "下划线 axb 测试"):
        store.save_message(sid_search, "user", txt)
    s_pct = [m.get("content") for m in store.search_messages(sid_search, "100%", limit=50)]
    s_us = [m.get("content") for m in store.search_messages(sid_search, "a_b", limit=50)]
    main_session.bind(sid_search)
    r_cl_pct = client.get("/api/chatlog/messages", params={"q": "100%", "limit": 50}).json()
    r_cl_us = client.get("/api/chatlog/messages", params={"q": "a_b", "limit": 50}).json()
    cl_pct = [m.get("content") for m in (r_cl_pct.get("messages") or [])]
    cl_us = [m.get("content") for m in (r_cl_us.get("messages") or [])]
    ck("R05_search_like_escapes_wildcards",
       s_pct == ["进展 100% 完成"] and s_us == ["下划线 a_b 测试"]
       and cl_pct == ["进展 100% 完成"] and cl_us == ["下划线 a_b 测试"],
       {"store_pct": s_pct, "store_us": s_us, "chatlog_pct": cl_pct, "chatlog_us": cl_us})

    # ============================================================
    # R06 voice._suffix 按 Content-Type 兜底：无扩展名 webm/m4a 不再存成 .wav
    # ============================================================
    sfx = {
        "webm": voice_api._suffix("blob", "audio/webm"),
        "m4a": voice_api._suffix("blob", "audio/mp4"),
        "mp3": voice_api._suffix("blob", "audio/mpeg"),
        "ogg": voice_api._suffix("blob", "audio/ogg"),
        "wav": voice_api._suffix("voice.wav", "application/octet-stream"),
    }
    clip_fmts: list[str] = []

    async def _fake_asr_clip(data, fmt):
        clip_fmts.append(fmt)
        return "转写成功"

    with mock.patch.object(voice_api, "_transcribe_audio", _fake_asr_clip), \
            mock.patch.object(voiceprint, "match", return_value={"state": "unknown", "score": None, "samples": 0}):
        r_clip = client.post("/api/voice/clip",
                             files={"file": ("blob", b"webm-bytes-k632", "audio/webm")},
                             data={"duration_ms": "1500"})
    clip_j = r_clip.json() if r_clip.status_code == 200 else {}
    clip_name = str(clip_j.get("clip") or "")
    r_get_clip = client.get(f"/api/voice/clip/{clip_name}") if clip_name else None
    clip_ct = (r_get_clip.headers.get("content-type") or "") if r_get_clip is not None else ""
    ck("R06_voice_suffix_mime_fallback",
       sfx == {"webm": ".webm", "m4a": ".m4a", "mp3": ".mp3", "ogg": ".ogg", "wav": ".wav"}
       and clip_fmts == ["webm"] and clip_name.endswith(".webm")
       and r_get_clip is not None and r_get_clip.status_code == 200 and "audio/webm" in clip_ct,
       {"sfx": sfx, "fmts": clip_fmts, "clip": clip_name, "content_type": clip_ct})

    # ============================================================
    # R07 call_save：落库失败回滚已写入的录音文件
    # ============================================================
    sid_call = "k632_call"
    store.create_session(sid_call)
    clip_dir = Path(voice_api._clip_dir())
    before_clips = {p.name for p in clip_dir.iterdir()}

    async def _fake_asr_call(data, fmt):
        return "通话转写"

    with mock.patch.object(voice_api, "_transcribe_audio", _fake_asr_call), \
            mock.patch.object(store, "save_message", side_effect=RuntimeError("db write failed")):
        r_call = client.post("/api/call/save",
                             files={"file": ("call.webm", b"call-bytes-k632", "audio/webm")},
                             data={"session_id": sid_call, "duration_ms": "2000"})
    after_clips = {p.name for p in clip_dir.iterdir()}
    call_j = r_call.json() if r_call.status_code == 200 else {}
    ck("R07_call_save_rolls_back_clip_on_db_failure",
       call_j.get("ok") is False and "写入聊天记录失败" in call_j.get("error", "")
       and before_clips == after_clips,
       {"body": call_j, "new_files": sorted(after_clips - before_clips)})

    # ============================================================
    # R08 backup.snapshot_data：SQLite 在线备份，包含未 checkpoint 的 WAL 数据
    # ============================================================
    b_root = TMP / "k632_backup_src"
    b_data = b_root / "data"
    b_data.mkdir(parents=True, exist_ok=True)
    b_db = b_data / "deskpet.db"
    c_wal = sqlite3.connect(str(b_db))
    c_wal.execute("PRAGMA journal_mode=WAL")
    c_wal.execute("PRAGMA wal_autocheckpoint=0")
    c_wal.execute("CREATE TABLE t(id TEXT PRIMARY KEY, v TEXT)")
    c_wal.execute("INSERT INTO t VALUES('w1','committed-in-wal')")
    c_wal.commit()
    wal_sz = (b_data / "deskpet.db-wal").stat().st_size if (b_data / "deskpet.db-wal").exists() else 0
    orig_data_dir, orig_db_path = app_cfg.data_dir, app_cfg.db_path
    snap_dir = ""
    try:
        app_cfg.data_dir = b_data
        app_cfg.db_path = b_db
        snap_dir = backup_mod.snapshot_data("k632wal")
    finally:
        app_cfg.data_dir, app_cfg.db_path = orig_data_dir, orig_db_path
    snap_rows = []
    snap_db = Path(snap_dir) / "deskpet.db"
    if snap_db.exists():
        c_snap = sqlite3.connect(str(snap_db))
        try:
            snap_rows = [r[0] for r in c_snap.execute("SELECT v FROM t ORDER BY id").fetchall()]
        except Exception as exc:  # noqa: BLE001
            snap_rows = [f"ERR:{type(exc).__name__}:{exc}"]
        finally:
            c_snap.close()
    c_wal.close()
    ck("R08_backup_snapshot_includes_wal",
       wal_sz > 0 and snap_rows == ["committed-in-wal"]
       and not (Path(snap_dir) / ".deskpet.db.tmp").exists(),
       {"wal_size": wal_sz, "snap_dir": snap_dir, "rows": snap_rows})

    # ============================================================
    # R09 due_date：完整年月日写成过去的日期不能回落成明年的月日
    # ============================================================
    base_ms = int(datetime.datetime(2026, 12, 22, 12, 0, 0).timestamp() * 1000)
    dd_past = due_date.due_day_of("2025年1月5日", base_ms)
    dd_past2 = due_date.due_day_of("2026-12-20", base_ms)
    dd_future = due_date.due_day_of("2027年1月5日", base_ms)
    dd_md = due_date.due_day_of("1月5日", base_ms)
    dd_bad = due_date.due_day_of("2026年2月30日", base_ms)
    ck("R09_due_date_full_past_date_not_promoted",
       dd_past == "" and dd_past2 == "" and dd_future == "2027-01-05"
       and dd_md == "2027-01-05" and dd_bad == "",
       {"past": dd_past, "past2": dd_past2, "future": dd_future, "md": dd_md, "bad": dd_bad})

    # ============================================================
    # R10 proactive 开关统一 get_bool：off/no/on/yes 生效，thoughts.proactive 也认 on
    # ============================================================
    quiet_res, reason_res = {}, {}
    for val in ("0", "off", "no", "false", "1", "on", "yes", "true"):
        settings_store.set("proactive.quiet_respect", val)
        settings_store.set("proactive.reason_layer", val)
        quiet_res[val] = proactive._quiet_respected()
        reason_res[val] = proactive._reason_layer_on()
    settings_store.set("proactive.shadow_sampler", "off")
    shadow_touched = False
    with mock.patch.object(proactive.db, "get_conn", side_effect=RuntimeError("must not touch db")):
        try:
            proactive._shadow_sample("k632_shadow", datetime.datetime.now())
        except Exception:  # noqa: BLE001
            shadow_touched = True
    settings_store.set("proactive.continuous", "off")
    follow_touched = False
    with mock.patch("app.api.session.desktop_enabled", side_effect=RuntimeError("must not call desktop")):
        try:
            proactive._check_followup("k632_follow", datetime.datetime.now())
        except Exception:  # noqa: BLE001
            follow_touched = True
    settings_store.set("thoughts.proactive", "on")
    with mock.patch.object(proactive, "_due_event", return_value=None), \
            mock.patch.object(proactive, "_due_anniversary", return_value=None), \
            mock.patch.object(proactive, "_due_contextual", return_value=None), \
            mock.patch("app.tasks.pursuit.decide", return_value=None), \
            mock.patch("app.memory.thoughts.due", return_value={"id": "k632-thought"}):
        probe_action, _probe_ctx = proactive._shadow_probe(
            "k632_probe", datetime.datetime(2026, 12, 22, 15, 0, 0))
    settings_store.set("thoughts.proactive", "0")
    settings_store.set("proactive.continuous", "1")
    settings_store.set("proactive.shadow_sampler", "1")
    settings_store.set("proactive.quiet_respect", "1")
    settings_store.set("proactive.reason_layer", "1")
    ck("R10_proactive_boolean_toggles_unified",
       quiet_res == {"0": False, "off": False, "no": False, "false": False,
                     "1": True, "on": True, "yes": True, "true": True}
       and reason_res == quiet_res and not shadow_touched and not follow_touched
       and probe_action == "thought",
       {"quiet": quiet_res, "reason": reason_res, "shadow_touched": shadow_touched,
        "follow_touched": follow_touched, "probe_action": probe_action})

    # ============================================================
    # R11 selfstate._feature_on 默认关：异常时回退 False 且统一 get_bool
    # ============================================================
    self_vals = {}
    for val in ("0", "off", "no", "false", "1", "on", "yes", "true"):
        settings_store.set("proactive.selfstate", val)
        self_vals[val] = selfstate._feature_on()
    settings_store.set("proactive.selfstate", "0")
    with mock.patch("app.settings_store.get", side_effect=RuntimeError("settings boom")):
        self_exc = selfstate._feature_on()
    ck("R11_selfstate_feature_on_default_off",
       self_vals == {"0": False, "off": False, "no": False, "false": False,
                     "1": True, "on": True, "yes": True, "true": True}
       and self_exc is False,
       {"values": self_vals, "on_exception": self_exc})

    # ============================================================
    # R12 save_message 幂等：锁内复查，并发同 client_msg_id 不报 IntegrityError、不多发 seq
    # ============================================================
    sid_idem = "k632_idem"
    store.create_session(sid_idem)
    first_msg = store.save_message(sid_idem, "user", "幂等原话", client_msg_id="k632-idem-1")
    seq_before = seq_mod.latest_seq(sid_idem)
    real_find = idempotency.find_existing
    find_calls = {"n": 0}

    def _stale_first_find(c, cid):
        find_calls["n"] += 1
        if find_calls["n"] == 1:
            return None  # 模拟锁外预检时对方还没提交
        return real_find(c, cid)

    idem_exc = ""
    dup_msg = {}
    with mock.patch.object(idempotency, "find_existing", side_effect=_stale_first_find):
        try:
            dup_msg = store.save_message(sid_idem, "user", "幂等原话", client_msg_id="k632-idem-1")
        except Exception as exc:  # noqa: BLE001
            idem_exc = f"{type(exc).__name__}:{exc}"
    idem_count = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE client_msg_id='k632-idem-1'").fetchone()[0]
    seq_after = seq_mod.latest_seq(sid_idem)
    ck("R12_save_message_idempotency_rechecks_under_lock",
       not idem_exc and dup_msg.get("duplicate") is True
       and dup_msg.get("message_id") == first_msg.get("message_id")
       and dup_msg.get("seq") == first_msg.get("seq")
       and idem_count == 1 and seq_after == seq_before,
       {"exc": idem_exc, "dup": dup_msg, "count": idem_count,
        "seq_before": seq_before, "seq_after": seq_after, "find_calls": find_calls["n"]})

    # ============================================================
    # R13 proactive 统计：muted/deleted 的主动消息不计入 total/ignored
    # ============================================================
    sid_stats = "k632_stats"
    store.create_session(sid_stats)
    m_ok = store.save_message(sid_stats, "proactive", "正常主动消息", context_tag="daily_time")
    m_mute = store.save_message(sid_stats, "proactive", "被静音主动消息", context_tag="daily_time")
    with db._lock:
        conn.execute("UPDATE messages SET status='muted' WHERE id=?", (m_mute["message_id"],))
        conn.commit()
    r_stats = client.get("/api/proactive/stats").json()
    st_today = r_stats.get("today") or {}
    ck("R13_proactive_stats_ignore_muted_deleted",
       r_stats.get("ok") is True and st_today.get("total") == 1 and st_today.get("ignored") == 1
       and st_today.get("by_type") == [{"type": "daily_time", "count": 1}],
       {"today": st_today, "normal_msg": m_ok.get("message_id")})

    # ============================================================
    # R14 背景：丢失文件的重复记录不算 duplicate；删除先清设置再写索引后删文件
    # ============================================================
    bg_dir = Path(backgrounds_api.BG_DIR)
    bg_dir.mkdir(parents=True, exist_ok=True)
    png1 = b"\x89PNG\r\n\x1a\n" + b"k632-bg-unique-1"
    up1 = client.post("/api/backgrounds/upload", files={"file": ("b1.png", png1, "image/png")},
                      data={"slot": "chat"}).json()
    bg_id1 = (up1.get("background") or {}).get("id") or ""
    bg_path1 = bg_dir / f"{bg_id1}.png"
    bg_created = bg_path1.exists() and up1.get("ok") is True
    if bg_path1.exists():
        bg_path1.unlink()
    up1_again = client.post("/api/backgrounds/upload", files={"file": ("b1.png", png1, "image/png")},
                            data={"slot": "chat"}).json()
    bg_id1_new = (up1_again.get("background") or {}).get("id") or ""
    bg_new_path = bg_dir / f"{bg_id1_new}.png"
    bg_new_exists_after_reupload = bg_new_path.exists()
    bg_ids_after = [b.get("id") for b in (up1_again.get("backgrounds") or [])]

    png2 = b"\x89PNG\r\n\x1a\n" + b"k632-bg-unique-2"
    up2 = client.post("/api/backgrounds/upload", files={"file": ("b2.png", png2, "image/png")},
                      data={"slot": "chat"}).json()
    bg_id2 = (up2.get("background") or {}).get("id") or ""
    bg_path2 = bg_dir / f"{bg_id2}.png"
    bg_delete_err = ""
    with mock.patch.object(backgrounds_api, "_save_index", side_effect=RuntimeError("disk fail")):
        try:
            backgrounds_api.delete_background(bg_id2)
        except Exception as exc:  # noqa: BLE001
            bg_delete_err = type(exc).__name__
    bg_slot_after = settings_store.get("background.chat", "")
    ck("R14_backgrounds_stale_duplicate_and_delete_order",
       bg_created and up1_again.get("duplicate") is False
       and bg_id1_new and bg_id1_new != bg_id1 and bg_new_exists_after_reupload
       and bg_id1 not in bg_ids_after
       and bool(bg_delete_err) and bg_path2.exists() and bg_slot_after != bg_id2,
       {"first_id": bg_id1, "new_id": bg_id1_new, "new_exists": bg_new_exists_after_reupload,
        "catalog_ids": bg_ids_after, "delete_err": bg_delete_err,
        "path2_exists_after_failed_delete": bg_path2.exists(), "slot_after": bg_slot_after})

    # ============================================================
    # R15 字体：丢失文件的重复记录不算 duplicate；duplicate 响应带 fonts；删除顺序安全
    # ============================================================
    font_dir = Path(fonts_api.FONT_DIR)
    font_dir.mkdir(parents=True, exist_ok=True)
    woff1 = b"wOFF" + b"k632-font-unique-1"
    fu1 = client.post("/api/fonts/upload", files={"file": ("f1.woff", woff1, "font/woff")}).json()
    font_id1 = (fu1.get("font") or {}).get("id") or ""
    font_path1 = font_dir / f"{font_id1}.woff"
    font_created = font_path1.exists() and fu1.get("ok") is True
    if font_path1.exists():
        font_path1.unlink()
    fu1_again = client.post("/api/fonts/upload", files={"file": ("f1.woff", woff1, "font/woff")}).json()
    font_id1_new = (fu1_again.get("font") or {}).get("id") or ""
    font_new_path = font_dir / f"{font_id1_new}.woff"
    font_new_exists_after_reupload = font_new_path.exists()
    font_ids_after = [f.get("id") for f in (client.get("/api/fonts").json().get("custom") or [])]
    fu_dup = client.post("/api/fonts/upload", files={"file": ("f1.woff", woff1, "font/woff")}).json()

    woff2 = b"wOFF" + b"k632-font-unique-2"
    fu2 = client.post("/api/fonts/upload", files={"file": ("f2.woff", woff2, "font/woff")}).json()
    font_id2 = (fu2.get("font") or {}).get("id") or ""
    font_path2 = font_dir / f"{font_id2}.woff"
    settings_store.set("font.chat", font_id2)
    font_delete_err = ""
    with mock.patch.object(fonts_api, "_save_index", side_effect=RuntimeError("disk fail")):
        try:
            fonts_api.delete_font(font_id2)
        except Exception as exc:  # noqa: BLE001
            font_delete_err = type(exc).__name__
    font_slot_after = settings_store.load().get("font.chat", "")
    ck("R15_fonts_stale_duplicate_response_and_delete_order",
       font_created and not fu1_again.get("duplicate") and font_id1_new != font_id1
       and font_new_exists_after_reupload and font_id1 not in font_ids_after
       and fu_dup.get("duplicate") is True and isinstance(fu_dup.get("fonts"), list) and len(fu_dup["fonts"]) > 0
       and bool(font_delete_err) and font_path2.exists() and font_slot_after != font_id2,
       {"first_id": font_id1, "new_id": font_id1_new, "created": font_created,
        "new_exists": font_new_exists_after_reupload, "reupload_dup": fu1_again.get("duplicate"),
        "catalog_ids": font_ids_after, "dup_has_fonts": isinstance(fu_dup.get("fonts"), list),
        "delete_err": font_delete_err, "path2_exists": font_path2.exists(), "slot_after": font_slot_after})

    # ============================================================
    # R16 onboarding 保存模型：允许动态发现的模型，不再被静默替换成默认模型
    # ============================================================
    settings_store.set("llm.models_discovered.deepseek",
                       json.dumps(["deepseek-flash", "k632-custom-model"], ensure_ascii=False))
    r_ob = client.post("/api/onboarding/llm",
                       json={"provider": "deepseek", "api_key": "sk-k632-test",
                             "model": "k632-custom-model"})
    ob_j = r_ob.json() if r_ob.status_code == 200 else {}
    ob_active = (ob_j.get("state") or {}).get("active")
    settings_store.set("llm.active", "")
    ck("R16_onboarding_save_accepts_discovered_model",
       r_ob.status_code == 200 and ob_j.get("ok") is True
       and ob_active == "deepseek:k632-custom-model",
       {"status": r_ob.status_code, "active": ob_active, "body_ok": ob_j.get("ok")})

    # ============================================================
    # R17 presence 内存表：清理过期 + 超过上限淘汰最旧，不随任意 session_id 无限增长
    # ============================================================
    session_api._PRESENCE.clear()
    total_pres = session_api._PRESENCE_MAX + 40
    for i in range(total_pres):
        session_api.set_presence(session_api.PresenceIn(
            session_id=f"k632-pres-{i}", visible=True, device="desktop"))
    pres_n = len(session_api._PRESENCE)
    newest_kept = f"k632-pres-{total_pres - 1}" in session_api._PRESENCE
    oldest_evicted = "k632-pres-0" not in session_api._PRESENCE
    ck("R17_presence_bounded_memory",
       pres_n <= session_api._PRESENCE_MAX and newest_kept and oldest_evicted,
       {"sent": total_pres, "stored": pres_n, "newest_kept": newest_kept, "oldest_evicted": oldest_evicted})

    # ============================================================
    # R18 activity inner thought 长度上限，拒绝超长文本写库
    # ============================================================
    activity.ensure()
    long_thought = "嘀" * 2100
    r_act = client.post("/api/activity/inner",
                        json={"session_id": "k632_act", "thought": long_thought})
    act_j = r_act.json() if r_act.status_code == 200 else {}
    act_n = conn.execute("SELECT COUNT(*) FROM activity_log WHERE feeling=?",
                         (long_thought,)).fetchone()[0]
    ck("R18_activity_inner_thought_length_cap",
       r_act.status_code == 200 and act_j.get("ok") is False
       and "太长" in str(act_j.get("error") or "") and act_n == 0,
       {"status": r_act.status_code, "body": act_j, "inserted": act_n})

    # ============================================================
    # R19 配对二维码：地址含 CR/LF 控制字符直接 400，不写进响应头
    # ============================================================
    r_qr_bad = client.get("/api/pair/qr", params={"u": "http://192.168.1.2:8600/\r\nX-Injected: 1"})
    r_qr_ok = client.get("/api/pair/qr", params={"u": "http://192.168.1.2:8600/"})
    ck("R19_pair_qr_rejects_control_chars",
       r_qr_bad.status_code == 400 and r_qr_ok.status_code == 200
       and r_qr_ok.headers.get("x-qr-target") == "http://192.168.1.2:8600/",
       {"bad_status": r_qr_bad.status_code, "ok_status": r_qr_ok.status_code,
        "ok_header": r_qr_ok.headers.get("x-qr-target")})

    # ============================================================
    # R20 micro_goals.ensure_day：并发/陈旧读取时不重复建目标、不重复加自主感
    # ============================================================
    micro_ms = int(time.time() * 1000)
    m_day = micro_goals.day_key(micro_ms)
    micro_goals._ensure_table(conn)
    with db._lock:
        conn.execute("DELETE FROM micro_goals WHERE day_key=?", (m_day,))
        gid_prefix = f"goal_{m_day.replace('-', '')}"
        for idx in range(2):
            conn.execute(
                "INSERT INTO micro_goals(id, day_key, title, action, source, status, "
                "progress_ticks, target_ticks, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (f"{gid_prefix}_{idx}", m_day, f"已存在{idx}", "breathe", "template",
                 "open", 0, 20, micro_ms, micro_ms))
        conn.commit()
    real_goal_rows = micro_goals.goal_rows
    stale_calls = {"n": 0}

    def _stale_goal_rows(c, day=None):
        stale_calls["n"] += 1
        if stale_calls["n"] == 1:
            return []  # 模拟并发下锁外读到空
        return real_goal_rows(c, day)

    applied_deltas: list = []
    with mock.patch.object(micro_goals, "goal_rows", side_effect=_stale_goal_rows), \
            mock.patch.object(micro_goals, "_apply", side_effect=lambda c, d, cause, now: applied_deltas.append((d, cause))):
        mg_res = micro_goals.ensure_day(conn, micro_ms)
    mg_rows = conn.execute("SELECT COUNT(*) FROM micro_goals WHERE day_key=?", (m_day,)).fetchone()[0]
    ck("R20_micro_goals_ensure_day_no_duplicate_apply",
       mg_res.get("created") == 0 and mg_rows == 2 and not applied_deltas,
       {"res": mg_res, "rows": mg_rows, "applied": applied_deltas, "stale_calls": stale_calls["n"]})

    out_path = ROOT / "eval" / "autonomy" / "k632_audit_fixes.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K632 连续 20 轮审计修复（20 轮 / 20 个缺陷点）",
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