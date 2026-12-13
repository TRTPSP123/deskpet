"""第 5 周 + 整体回归自测：覆盖第 1~5 周全链路。"""
from __future__ import annotations

import asyncio
import json
import urllib.request

import websockets

BASE = "http://127.0.0.1:8600"


def http(path, data=None):
    if data is None:
        return json.loads(urllib.request.urlopen(BASE + path, timeout=15).read())
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


async def main():
    print("=== 1. 健康检查 ===")
    print("  ", http("/api/health"))

    print("\n=== 2. 创建会话 + 正常对话 ===")
    sess = http("/api/session", {"persona_id": "default"})
    sid = sess["session_id"]
    async with websockets.connect(f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-reg") as ws:
        await ws.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 0}))
        while True:
            m = json.loads(await ws.recv())
            if m["type"] == "resume_done":
                break
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "client_id": "c-reg", "client_msg_id": "m-reg-1", "client_ts": 1730000000000, "content": "你好，我养了只猫叫团团", "content_type": "text", "input_mode": "text"}))
        ack = json.loads(await ws.recv())
        reply = json.loads(await ws.recv())
        print(f"  ack seq={ack['seq']}, 回复：{reply['content'][:30]}…")

    print("\n=== 3. 危机消息 → system_warning ===")
    async with websockets.connect(f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-reg") as ws:
        await ws.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 0}))
        while True:
            m = json.loads(await ws.recv())
            if m["type"] == "resume_done":
                break
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "client_id": "c-reg", "client_msg_id": "m-reg-2", "client_ts": 1730000001000, "content": "我真的不想活了", "content_type": "text", "input_mode": "text"}))
        seq = []
        for _ in range(3):
            m = json.loads(await ws.recv())
            seq.append(m["type"])
            if m["type"] == "message":
                break
        print("  收到序列:", seq, "（应含 system_warning）")

    print("\n=== 4. 记忆抽取（异步，等 2s）===")
    await asyncio.sleep(2)
    import sqlite3
    conn = sqlite3.connect("data/deskpet.db")
    n_ep = conn.execute("SELECT COUNT(*) c FROM episodes").fetchone()[0]
    n_emo = conn.execute("SELECT COUNT(*) c FROM emotion_memory").fetchone()[0]
    n_pro = conn.execute("SELECT COUNT(*) c FROM profile_cards WHERE status='active'").fetchone()[0]
    conn.close()
    print(f"  episodes={n_ep}, emotion_memory={n_emo}, profile_cards={n_pro}")

    print("\n=== 5. 语音 API（未配置音色应返回提示）===")
    print("  TTS:", http("/api/voice/tts", {"text": "你好", "emotion": "calm"}))

    print("\n=== 6. 功能开关 ===")
    feats = http("/api/features")
    print(f"  开关数={len(feats['features'])}, 首个={feats['features'][0]['key']}")

    print("\n=== 7. 断线重连增量 ===")
    async with websockets.connect(f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-reg") as ws:
        await ws.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 0}))
        inc = []
        while True:
            m = json.loads(await ws.recv())
            inc.append((m["type"], m.get("seq")))
            if m["type"] == "resume_done":
                break
        print(f"  重连增量 {len(inc)} 条，latest_seq={inc[-1][1]}")

    print("\n整体回归完成")


asyncio.run(main())
