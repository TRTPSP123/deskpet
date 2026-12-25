# -*- coding: utf-8 -*-
"""K691 电话语音专线 + 聊天记录语音判定修复。

验收点：
① 聊天记录页只把真语音（content_type=voice / 用户 voice|call）画成语音气泡，
   文字回复即使缓存了 TTS 的 mp3 也不是语音；
② 通话中每轮走 /api/call/turn，只写临时 call_ 会话，不污染主聊天记录；
③ 挂断清理临时会话后，/api/call/save 在主会话只落一条「电话录音」；
④ 前端 / 通话入口相关约束。

运行：python -X utf8 scripts/test_k691_call_voice_only.py
输出：eval/autonomy/k691_call_voice_only.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest.mock as mock
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k691-call-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ.pop("DESKPET_LLM_API_KEY", None)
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

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:220] if detail != "" else ""), flush=True)


def _web(name: str) -> str:
    return (ROOT / "web" / name).read_text(encoding="utf-8")


def main() -> None:
    from app import db
    from app.api import voice as voice_api
    from app.main import app as fastapi_app
    from app.memory import store
    from fastapi.testclient import TestClient

    db.get_root_conn()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    chatlog = _web("chatlog.html")
    appjs = _web("app.js")
    mini = _web("mini_chat.html")
    shell = _web("shell.html")

    # ① 聊天记录页口径
    ck("chatlog 不再用 audio+content 判语音（旧误判已删）",
       "var isVoice = !!(m.audio && String(m.content" not in chatlog)
    ck("chatlog 有 isVoiceMsg：content_type=voice 或用户 voice/call 才算语音",
       "function isVoiceMsg(m)" in chatlog and 'm.content_type === "voice"' in chatlog
       and 'm.input_mode === "voice" || m.input_mode === "call"' in chatlog)
    ck("chatlog 按 isVoiceMsg 画气泡、删语音确认也只对真语音",
       "var isVoice = isVoiceMsg(m);" in chatlog and "isVoiceMsg(m) ? '<div class=\"cf-s\">" in chatlog)
    ck("chatlog 电话录音有单独标签", 'm.input_mode === "call"' in chatlog and "电话录音" in chatlog)
    ck("mini_chat 文字回复不再标「语音」按钮", "_trueVoice" in mini and '"▶ 语音"' in mini and '"▶ 播放"' in mini)
    ck("app.js 保留主聊天 isVoiceMessage 口径", "function isVoiceMessage(m)" in appjs
       and 'm.content_type === "voice"' in appjs)

    # ④ 前端通话链路静态约束
    ck("app.js 通话轮次走 /api/call/turn", "/api/call/turn" in appjs and "callSendVoiceTurn" in appjs)
    ck("app.js 免提在通话中不落主聊天 send()", "if (CALL.active) {" in appjs and "await callSendVoiceTurn(heard);" in appjs)
    ck("app.js 挂断清理临时会话", "callCleanupSession" in appjs and "/api/call/session/" in appjs)
    ck("app.js 每次接通重置 saved（第二通也能上传）", "CALL.saved = false;" in appjs)
    ck("app.js 通话时全程压住回声", "CALL.active && audioEl && !audioEl.paused" in appjs)
    ck("shell 快照对齐 FOCUS_ST（专注中状态同步）",
       "window.__shellSyncFocusSnap" in shell and "window.__shellSyncFocusSnap(d)" in shell)

    # ② 临时通话会话
    main_sid = "main-" + uuid.uuid4().hex[:10]
    store.create_session(main_sid)
    r = client.post("/api/call/session", json={})
    d = r.json()
    csid = d.get("session_id") or ""
    ck("POST /api/call/session 建临时通话会话", r.status_code == 200 and d.get("ok") and csid.startswith("call_"), d)

    r_bad = client.post("/api/call/turn", json={"session_id": main_sid, "text": "你好"})
    ck("普通主会话不能冒充通话会话", r_bad.status_code == 400, r_bad.text[:120])

    fake = {"reply": "嗯，我在听。", "emotion": "calm", "emotion_intensity": 0.2, "source": "k691-test"}
    with mock.patch("app.llm.reply.generate_reply", return_value=fake) as gen, \
         mock.patch("app.voice.bubble.make", return_value=("k691fake.mp3", 1500)):
        r_turn = client.post("/api/call/turn", json={"session_id": csid, "text": "今天晚上吃什么"})
    t = r_turn.json()
    ck("POST /api/call/turn 返回语音回复", r_turn.status_code == 200 and t.get("ok")
       and t["reply"]["content"] == "嗯，我在听。" and t["reply"]["content_type"] == "voice"
       and t["reply"]["audio"] == "k691fake.mp3", t)

    def _msgs(sid):
        return client.get(f"/api/session/{sid}/messages?limit=50").json().get("messages") or []

    def _count(sid):
        row = db.get_conn().execute("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (sid,)).fetchone()
        return int(row["n"] or 0) if row else 0

    ck("通话轮次不写主聊天记录", _count(main_sid) == 0, {"main": _count(main_sid)})
    ck("临时通话会话保留两轮上下文（用户语音 + 回复语音）", _count(csid) == 2, {"call": _count(csid)})
    r_msgs = client.get(f"/api/session/{csid}/messages?limit=50").json().get("messages") or []
    ck("临时会话保留两轮上下文且用户这句按语音口径",
       len(r_msgs) == 2 and r_msgs[0].get("role") == "user" and r_msgs[0].get("content_type") == "voice"
       and r_msgs[1].get("role") == "assistant", r_msgs[:2])

    r_del = client.delete(f"/api/call/session/{csid}")
    ck("DELETE /api/call/session 清理临时会话", r_del.status_code == 200 and r_del.json().get("ok")
       and not store.session_exists(csid) and _count(csid) == 0, r_del.json())

    # ③ 挂断落一条电话录音
    wav = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + b"\x00" * 100
    with mock.patch.object(voice_api, "_transcribe_audio", new=mock.AsyncMock(return_value="今天聊了晚饭吃面")), \
         mock.patch("app.tasks.queue.enqueue", lambda *a, **k: None):
        r_save = client.post(
            "/api/call/save",
            files={"file": ("call.wav", wav, "audio/wav")},
            data={"session_id": main_sid, "duration_ms": "42000"},
        )
    sv = r_save.json()
    ck("POST /api/call/save 落一条电话录音", r_save.status_code == 200 and sv.get("ok")
       and sv.get("clip") and sv.get("text") == "今天聊了晚饭吃面" and sv.get("seq"), sv)
    msgs = _msgs(main_sid)
    call_msgs = [m for m in msgs if m.get("input_mode") == "call"]
    ck("挂断后主聊天记录只有一条电话录音", len(msgs) == 1 and len(call_msgs) == 1
       and call_msgs[0].get("content_type") == "voice" and call_msgs[0].get("audio"), msgs[:2])
    ck("主会话其它消息数仍为 0（通话每轮未污染）",
       not any(m.get("input_mode") != "call" for m in msgs), [m.get("input_mode") for m in msgs])

    # 输出
    passed = sum(1 for x in RESULTS if x["ok"])
    out = ROOT / "eval" / "autonomy" / "k691_call_voice_only.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "results": RESULTS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK691 call/voice-only: {passed}/{len(RESULTS)} PASS")
    if passed != len(RESULTS):
        sys.exit(1)


if __name__ == "__main__":
    main()