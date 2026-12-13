"""QQ 机器人接入（OneBot v11 / NapCat）。

2026-11-26 用户："去接吧"——把 QQ 收到的消息送进现有对话管线，回复发回 QQ。

设计：
- 连 NapCat 正向 WebSocket 的 /event 收事件；发消息走 HTTP API（设置里填的 qq.api_url）。
  NapCat 默认 ws=3001、http=3000；设置里的地址是 HTTP 根，WS 端口按规则推导（见 _ws_url）。
- 复用 app.api.message.send_message() 整条管线（落库/记忆/安全/计费/幂等全有），不重复实现。
- 照 memwatch.py 的 Event + 幂等 start()/stop() 模式，挂 main.py 的 lifespan。
- 断线重连 2s→30s 退避；每条消息刷 admin 心跳，防 watchdog 误杀纯 QQ 场景。
- 开关 qq.enabled 每次循环读设置，改设置即时生效，无需重启。

安全：只处理 message 事件；忽略机器人自己发的；群聊按 peer（外来消息不进主人记忆），私聊按 self。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from typing import Any

import httpx

from ..core.safe import log_exc as _log_exc
from .. import settings_store
from ..memory import store

_stop = threading.Event()
_thread: threading.Thread | None = None
_running = False

_SESSION_KEY = "qq.bot_session"     # 存 QQ 专用 session_id，稳定复用
_ws_fail = 0
HTTP_TIMEOUT = 10.0


def _cfg(key: str, default: str = "") -> str:
    try:
        return str(settings_store.get(key, default) or default)
    except Exception:
        return default


def _legacy(key: str, fallback: str) -> str:
    """新键（channel.onebot_*）优先，老键（qq.*）兜底，老用户升级后不用重填。"""
    v = _cfg(key, "")
    return v or _cfg(fallback, "")


def _mode() -> str:
    return (_cfg("channel.mode", "off") or "off").strip().lower()


def enabled() -> bool:
    """只有「聊天通道」选到本机小号（OneBot）那一条时它才连。"""
    return _mode() == "onebot"


def _onebot_http(base: str) -> str:
    """ws://127.0.0.1:3001 → http://127.0.0.1:3000（NapCat 默认 ws=3001 / http=3000）。"""
    b = (base or "").strip().rstrip("/")
    if b.startswith("ws://"):
        rest = b[5:]
        host, _, port = rest.partition(":")
        try:
            p = int(port.split("/")[0] or 3001)
        except ValueError:
            p = 3001
        return f"http://{host}:{p - 1 if p == 3001 else p}"
    return b


def _ws_url(http_url: str) -> str:
    """从 HTTP 地址推导 WS 地址。

    NapCat 默认 http=3000 / ws=3001。用户设置里填的是 HTTP 根（如 http://127.0.0.1:3000），
    所以把端口 +1 得到 WS，并拼 OneBot 的 /event 路径。用户也可直接填 ws:// 开头的地址。
    """
    u = (http_url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.startswith("ws://") or u.startswith("wss://"):
        return u if u.endswith("/event") else u + "/event"
    from urllib.parse import urlparse
    p = urlparse(u)
    port = p.port or 80
    ws_port = port + 1 if port == 3000 else port
    host = p.hostname or "127.0.0.1"
    return f"ws://{host}:{ws_port}/event"


def _touch_ping() -> None:
    """刷 admin 心跳：用户只在 QQ 聊天、网页 ping 停了时，防 watchdog 120s 误杀。"""
    try:
        from ..api import admin
        admin.touch()
    except Exception as _exc:  # noqa: BLE001
        _log_exc('qq.touch', _exc)


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    token = _legacy("channel.onebot_token", "qq.token")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def send_api(action: str, params: dict) -> dict | None:
    """调 NapCat HTTP API（OneBot v11）。失败返回 None，不抛。"""
    base = _onebot_http(_legacy("channel.onebot_url", "qq.api_url"))

    if not base:
        return None
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as c:
            r = c.post(f"{base}/{action}", json=params, headers=_headers())
            r.raise_for_status()
            d = r.json()
        if isinstance(d, dict) and d.get("retcode") in (0, 1):
            return d
        _log_exc('qq.api_retcode', RuntimeError(f"{action} retcode={d.get('retcode') if isinstance(d,dict) else d}"))
        return None
    except Exception as _exc:  # noqa: BLE001
        _log_exc('qq.send_api', _exc)
        return None


def _send_reply(event: dict, text: str) -> None:
    """按私聊/群聊回消息。"""
    if not text:
        return
    uid = event.get("user_id")
    if event.get("message_type") == "group":
        gid = event.get("group_id")
        send_api("send_group_msg", {"group_id": gid, "message": text, "auto_escape": False})
    elif uid:
        send_api("send_private_msg", {"user_id": uid, "message": text, "auto_escape": False})


def _session_id() -> str:
    """QQ 专用会话，稳定复用（存设置里，重启不丢）。"""
    sid = _cfg(_SESSION_KEY, "")
    if sid and store.session_exists(sid):
        return sid
    sid = "qq-" + uuid.uuid4().hex
    store.create_session(sid, "default")
    try:
        settings_store.set(_SESSION_KEY, sid)
    except Exception:
        pass
    return sid


def _plain_text(event: dict) -> str:
    """从事件的 message 字段取纯文本（兼容数组段和字符串）。"""
    msg = event.get("message")
    if isinstance(msg, str):
        return msg.strip()
    if isinstance(msg, list):
        parts = []
        for seg in msg:
            if isinstance(seg, dict) and seg.get("type") == "text":
                parts.append(str((seg.get("data") or {}).get("text", "")))
        return "".join(parts).strip()
    return str(event.get("raw_message") or "").strip()


def _handle_event(event: dict) -> None:
    """处理一条 OneBot 事件。"""
    if not isinstance(event, dict):
        return
    if event.get("post_type") != "message":
        return
    # 忽略自己发的（message_sent 已被 post_type 过滤），忽略匿名系统提示
    if event.get("sub_type") in ("anonymous", "notice"):
        return
    text = _plain_text(event)
    if not text:
        return
    # 主号白名单：填了就只认这个号，别的号发来一律不理（留空也照样只回 @ 它的）
    master = _legacy("channel.onebot_master", "qq.bot_uin").strip()
    if master and str(event.get("user_id") or "") != master:
        return
    # 群聊里只回 @ 机器人的，避免每句话都回
    if event.get("message_type") == "group":
        msg = event.get("message")
        self_id = str(event.get("self_id") or "")
        at_me = (isinstance(msg, list) and any(
            s.get("type") == "at" and str((s.get("data") or {}).get("qq")) == self_id
            for s in msg if isinstance(s, dict))) or f"[CQ:at,qq={self_id}]" in str(msg)
        if not at_me:
            return
    _touch_ping()
    try:
        from ..api.message import MessageIn, send_message
        from ..core import main_session

        # 私聊是主人本人，写主对话；群聊是外来者，留在 QQ 自己的会话。
        if event.get("message_type") == "private":
            sid = main_session.current()
        else:
            sid = _session_id()
        resp = send_message(MessageIn(
            session_id=sid,
            content=text,
            client_msg_id=str(event.get("message_id") or ""),
            # 私聊当主人自己（进记忆）；群聊当外来者（四不，不进主人记忆）
            origin="self" if event.get("message_type") == "private" else "peer",
        ))
        reply = (resp.get("reply") or {}).get("content") or ""
        if resp.get("system_warning") and not reply:
            reply = "我这会儿没接上大脑，等下再说。"
        _send_reply(event, reply)
        # 顺手推给桌面前端，让网页同步看到这段对话
        try:
            from .. import ws as _ws
            _ws.push_message(sid, {"type": "message", "role": "user", "content": text})
            if reply:
                _ws.push_message(sid, {"type": "message", "role": "assistant", "content": reply})
        except Exception:
            pass
    except Exception as _exc:  # noqa: BLE001
        _log_exc('qq.handle_event', _exc)


async def _ws_loop() -> None:
    """WS 客户端主循环：断线重连 + 退避。"""
    global _ws_fail
    import websockets
    while not _stop.is_set():
        if not enabled():
            await asyncio.to_thread(_stop.wait, 3)
            continue
        url = _ws_url(_legacy("channel.onebot_url", "qq.api_url"))
        if not url:
            await asyncio.to_thread(_stop.wait, 5)
            continue
        try:
            async with websockets.connect(url, open_timeout=10, ping_interval=20) as ws:
                _ws_fail = 0
                _touch_ping()
                async for raw in ws:
                    if _stop.is_set():
                        break
                    try:
                        ev = json.loads(raw)
                    except Exception:
                        continue
                    await asyncio.to_thread(_handle_event, ev)
        except asyncio.CancelledError:
            break
        except Exception as _exc:  # noqa: BLE001
            _ws_fail += 1
            _log_exc('qq.ws_loop', _exc)
        delay = min(2 * (2 ** min(_ws_fail, 4)), 30)
        # _stop 是 threading.Event（给 start/stop 跨线程用），它的 wait() 返回 bool
        # 不能 await——放到线程里等，协程期间仍可响应 stop。
        await asyncio.to_thread(_stop.wait, delay)


def _run() -> None:
    try:
        asyncio.run(_ws_loop())
    except Exception as _exc:  # noqa: BLE001
        _log_exc('qq.thread', _exc)


def start() -> None:
    """幂等启动（挂 main.py lifespan）。"""
    global _thread, _running
    if _running and _thread and _thread.is_alive():
        return
    _stop.clear()
    _running = True
    _thread = threading.Thread(target=_run, daemon=True, name="qq-bot")
    _thread.start()


def stop() -> None:
    """优雅停止（挂 main.py lifespan 退出段）。"""
    _stop.set()
    _running = False


def status() -> dict:
    """给健康检查用。"""
    return {
        "enabled": enabled(),
        "running": bool(_running and _thread and _thread.is_alive()),
        "api_url": _legacy("channel.onebot_url", "qq.api_url"),
        "ws_url": _ws_url(_legacy("channel.onebot_url", "qq.api_url")),
        "fails": _ws_fail,
        "session": _cfg(_SESSION_KEY, ""),
    }
