"""安装版 QQ 回环：起 mock NapCat，通过 HTTP API 配置安装版 qq_bot，验证收发。
在同一 Python 进程里跑（PowerShell 调用），服务是外部已启动的安装版。
"""
import json, time, threading, sys
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
import websockets

BASE = "http://127.0.0.1:8600"
REPLIES = []


def api(path, payload=None, method=None):
    data = json.dumps(payload or {}).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


class MockHTTP(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        REPLIES.append((self.path, body))
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"status":"ok","retcode":0,"data":{}}')
    def log_message(self, *a): pass


async def mock_ws(ws):
    await asyncio.sleep(1)
    ev = {"time": int(time.time()), "post_type": "message", "message_type": "private",
          "sub_type": "friend", "message_id": 777001, "user_id": 555001,
          "message": [{"type": "text", "data": {"text": "测试一下，你在吗"}}],
          "raw_message": "测试一下，你在吗", "self_id": 999000}
    await ws.send(json.dumps(ev, ensure_ascii=False))
    await asyncio.sleep(20)


import asyncio

def main():
    http = HTTPServer(("127.0.0.1", 18965), MockHTTP)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def serve():
        async def go():
            async with websockets.serve(mock_ws, "127.0.0.1", 18966):
                await asyncio.Event().wait()
        asyncio.run(go())
    threading.Thread(target=serve, daemon=True).start()
    time.sleep(1)

    # 配置安装版：HTTP 18765... 用 18965；WS 在 18966。
    # 安装版 _ws_url 对 18965 不 +1，所以直接填 ws://18966 不行（send_api 要 http）。
    # 办法：设置 api_url=http://18965，但安装版会连 ws://18965（无服务）→ 需要 mock WS 也在 18965,
    # 但 18965 被 HTTP 占了。改用 3000 端口规则：http://127.0.0.1:3000 → ws://:3001。
    # 所以把 HTTP mock 放 3000、WS mock 放 3001。
    http.shutdown()
    http = HTTPServer(("127.0.0.1", 3000), MockHTTP)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def serve2():
        async def go():
            async with websockets.serve(mock_ws2, "127.0.0.1", 3001):
                await asyncio.Event().wait()
        asyncio.run(go())
    threading.Thread(target=serve2, daemon=True).start()
    time.sleep(1)

    # 打开安装版 QQ 开关 + 填地址
    api("/api/settings", {"patch": {
        "qq.enabled": True,
        "qq.api_url": "http://127.0.0.1:3000",
        "qq.bot_uin": "999000",
    }})
    print("[installed] 已打开 QQ 开关，等消息走完整链路...")
    for _ in range(25):
        time.sleep(1)
        if REPLIES:
            break

    ok = any("send_private_msg" in p and b.get("user_id") == 555001 and b.get("message")
             for p, b in REPLIES)
    print("[installed] 发消息调用:", len(REPLIES))
    for p, b in REPLIES[:3]:
        print("  ", p, str(b)[:130])
    print("[installed] 回环:", "PASS ✅" if ok else "FAIL ❌")

    # 恢复关闭
    api("/api/settings", {"patch": {"qq.enabled": False, "qq.api_url": ""}})
    http.shutdown()
    sys.exit(0 if ok else 1)


async def mock_ws2(ws):
    await asyncio.sleep(1)
    ev = {"time": int(time.time()), "post_type": "message", "message_type": "private",
          "sub_type": "friend", "message_id": 777001, "user_id": 555001,
          "message": [{"type": "text", "data": {"text": "测试一下，你在吗"}}],
          "raw_message": "测试一下，你在吗", "self_id": 999000}
    await ws.send(json.dumps(ev, ensure_ascii=False))
    await asyncio.sleep(20)


if __name__ == "__main__":
    main()
