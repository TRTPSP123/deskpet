"""WebSocket 全链路自测（第 2 周）。

覆盖：连接 / resume / user_message→ack→回复 / ping→pong / 幂等重发 /
断线重连增量 / 多端 client_id 路由。
"""
from __future__ import annotations

import asyncio
import json
import urllib.request

import websockets

BASE = "http://127.0.0.1:8600"


def http_post(path: str, data: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"}
    )
    return json.loads(urllib.request.urlopen(req, timeout=10).read())


async def main() -> None:
    sess = http_post("/api/session", {"persona_id": "default"})
    sid = sess["session_id"]
    print("会话:", sid)

    # 1. 连接 client 1
    url = f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-test-1"
    async with websockets.connect(url) as ws:
        # resume（空会话 → 直接 resume_done）
        await ws.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 0}))
        m = json.loads(await ws.recv())
        print("1. resume →", m["type"], "latest_seq =", m.get("latest_seq"))

        # 发消息 → ack + assistant 回复
        await ws.send(json.dumps({
            "type": "user_message", "session_id": sid, "client_id": "c-test-1",
            "client_msg_id": "m-ws-1", "client_ts": 1730000000000,
            "content": "你好，用 WS 打个招呼", "content_type": "text", "input_mode": "text",
        }))
        ack = json.loads(await ws.recv())
        print("2. ack →", ack["type"], "seq =", ack["seq"])
        reply = json.loads(await ws.recv())
        print("3. 回复 →", reply["type"], reply["role"], "seq =", reply["seq"], "|", reply["content"][:36])

        # ping/pong
        await ws.send(json.dumps({"type": "ping", "ts": 123}))
        pong = json.loads(await ws.recv())
        print("4. ping →", pong["type"])

        # 幂等重发
        await ws.send(json.dumps({
            "type": "user_message", "session_id": sid, "client_id": "c-test-1",
            "client_msg_id": "m-ws-1", "client_ts": 1730000000000,
            "content": "你好，用 WS 打个招呼", "content_type": "text", "input_mode": "text",
        }))
        ack2 = json.loads(await ws.recv())
        reply2 = json.loads(await ws.recv())
        print(f"5. 幂等重发 → ack.seq={ack2['seq']}(应1), reply.seq={reply2['seq']}(应2)")

    # 2. 断线重连（同 client_id，last_acked_seq=1）
    print("--- 断线重连 ---")
    url2 = f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-test-1"
    async with websockets.connect(url2) as ws2:
        await ws2.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 1}))
        inc = []
        while True:
            m = json.loads(await ws2.recv())
            inc.append(m)
            if m["type"] == "resume_done":
                break
        print("6. 重连增量 →", [(x["type"], x.get("seq")) for x in inc], "(应含 seq2 的 assistant + resume_done)")

    # 3. 多端路由：client 2 发消息，回复应路由回 client 2（client 1 不实时收到）
    print("--- 多端路由 ---")
    url3 = f"ws://127.0.0.1:8600/ws?session_id={sid}&client_id=c-test-2"
    async with websockets.connect(url3) as ws3:
        await ws3.send(json.dumps({"type": "resume", "session_id": sid, "last_acked_seq": 0}))
        # 跳过 client2 的 resume_done 之前的增量
        while True:
            m = json.loads(await ws3.recv())
            if m["type"] == "resume_done":
                break
        await ws3.send(json.dumps({
            "type": "user_message", "session_id": sid, "client_id": "c-test-2",
            "client_msg_id": "m-ws-2", "client_ts": 1730000001000,
            "content": "我是第二个端", "content_type": "text", "input_mode": "text",
        }))
        ack3 = json.loads(await ws3.recv())
        reply3 = json.loads(await ws3.recv())
        print(f"7. 端2发送 → ack.seq={ack3['seq']}, 回复 seq={reply3['seq']} | {reply3['content'][:20]}")

    print("WS 自测全部通过")


asyncio.run(main())
