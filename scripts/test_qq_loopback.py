"""QQ 机器人本地回环测试：mock NapCat（WS推消息 + HTTP收回复）→ qq_bot 全链路。

用法（开发态，项目根目录）：
  python scripts/test_qq_loopback.py

验证：WS 收到一条私聊 → 复用 send_message 生成回复 → HTTP send_private_msg 被调用。
不依赖真实 QQ/NapCat，用本地假服务器。
"""
import asyncio
import json
import sys
import threading
import time

sys.path.insert(0, ".")

from http.server import BaseHTTPRequestHandler, HTTPServer
import websockets

REPLIES = []


class MockHTTP(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        REPLIES.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"status": "ok", "retcode": 0, "data": {}}).encode())

    def log_message(self, *a):
        pass


async def mock_ws(ws):
    # 等客户端连上后推一条私聊消息
    await asyncio.sleep(1)
    ev = {
        "time": int(time.time()), "post_type": "message", "message_type": "private",
        "sub_type": "friend", "message_id": 999001, "user_id": 123456,
        "message": [{"type": "text", "data": {"text": "你好呀，今天过得怎么样？"}}],
        "raw_message": "你好呀，今天过得怎么样？", "self_id": 999999,
    }
    await ws.send(json.dumps(ev, ensure_ascii=False))
    # 保持连接，等回复发出
    try:
        await asyncio.sleep(25)
    except Exception:
        pass


def main():
    from app import settings_store as ss
    from app.tasks import qq_bot

    # 起 mock HTTP（收回复）在 18765；mock WS 在 18766
    http = HTTPServer(("127.0.0.1", 18765), MockHTTP)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    import websockets as _w

    def serve():
        # asyncio.run 内部会建 loop，websockets.serve 在协程里跑就没有 get_running_loop 报错
        async def _start():
            async with _w.serve(mock_ws, "127.0.0.1", 18766):
                await asyncio.Event().wait()
        asyncio.run(_start())

    threading.Thread(target=serve, daemon=True).start()
    time.sleep(1)

    # 配置 qq_bot：HTTP 地址填 18765，WS 在 18766。
    # _ws_url 只对 3000 端口 +1，其他端口原样——测试里 monkeypatch 成指向 mock WS。
    _orig_ws_url = qq_bot._ws_url
    qq_bot._ws_url = lambda u: "ws://127.0.0.1:18766/event"
    ss.set("qq.enabled", "1")
    ss.set("qq.api_url", "http://127.0.0.1:18765")
    ss.set("qq.token", "")
    ss.set("qq.bot_uin", "999999")

    print("[test] 启动 qq_bot（连 mock NapCat）...")
    qq_bot.start()
    # 等消息走完整链路
    for _ in range(30):
        time.sleep(1)
        if REPLIES:
            break

    print("[test] 收到的发消息调用:", len(REPLIES))
    ok = False
    for path, body in REPLIES:
        print(f"  POST {path} | {str(body)[:150]}")
        if "send_private_msg" in path and body.get("user_id") == 123456 and body.get("message"):
            ok = True
    print("[test] QQ 回环:", "PASS ✅" if ok else "FAIL ❌")

    qq_bot.stop()
    http.shutdown()
    # 恢复设置
    ss.set("qq.enabled", "0")
    ss.set("qq.api_url", "")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
