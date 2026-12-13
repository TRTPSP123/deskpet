"""聊天通道（2026-12-01，按用户给的《聊天通道说明文档》做）。

四态单选、互斥、一次只走一条：
  off     关（默认）
  qq      QQ 官方机器人 —— 开放平台 WebSocket 长连接（不用公网/域名/回调）
  feishu  飞书自建应用机器人 —— 长连接收事件 + HTTP 发消息
  onebot  本机小号 · OneBot 正向 WS（交给老的 qq_bot 跑）

口径（照文档）：
- 凭证全在用户手里，本软件不托管账号、不代运营；
- 消息不在本软件里另开聊天窗，只显示「通道：已连接」；
- 群里只在被 @ 时回，不主动推；
- 桌面和通道共用同一份记忆库（都走 api.message.send_message 那条管线）。
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import os
import struct
import threading
import time
import uuid
from typing import Any

import httpx

from .. import settings_store
from ..config import config
from ..core.safe import log_exc as _log_exc

MODES = ("off", "qq", "feishu")
LABELS = {"off": "关", "qq": "QQ 官方机器人", "feishu": "飞书自建应用机器人"}

_stop = threading.Event()
_thread: threading.Thread | None = None
_running = False

# 运行时状态（给设置页看「已连接 / 没连上 + 原因」）
_state: dict[str, Any] = {"mode": "off", "connected": False, "detail": "关着", "since": 0.0, "who": ""}

HTTP_TIMEOUT = 12.0


# ---------------------------------------------------------------- 设置读取
def _cfg(key: str, default: str = "") -> str:
    try:
        v = settings_store.get(key, default)
        return str(v if v is not None else default)
    except Exception:  # noqa: BLE001
        return default


def _old(key: str, default: str = "") -> str:
    """老 qq.* 那一套（OneBot）留着向下兼容。"""
    return _cfg(key, default)


def mode() -> str:
    m = _cfg("channel.mode", "off").strip().lower()
    return m if m in MODES else "off"


def _set_state(connected: bool, detail: str = "", who: str = "") -> None:
    _state["mode"] = mode()
    _state["connected"] = bool(connected)
    _state["detail"] = detail
    _state["who"] = who
    if connected:
        _state["since"] = time.time()


def _touch_ping() -> None:
    """刷 admin 心跳：只在通道里聊时网页 ping 会停，防 watchdog 误杀。"""
    try:
        from ..api import admin
        admin.touch()
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.touch", _exc)


# ---------------------------------------------------------------- 对话管线
def _session_id(key: str, prefix: str) -> str:
    sid = _cfg(key, "")
    try:
        from ..memory import store
        if sid and store.session_exists(sid):
            return sid
        sid = prefix + "-" + uuid.uuid4().hex
        store.create_session(sid, "default")
        settings_store.set(key, sid)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.session", _exc)
        sid = prefix + "-" + uuid.uuid4().hex
    return sid


def _chat(channel: str, text: str, *, peer: bool, client_msg_id: str = "") -> str:
    """把收到的消息送进现有管线，拿回它的回复文本。"""
    text = (text or "").strip()
    if not text:
        return ""
    _touch_ping()
    try:
        from ..api.message import MessageIn, send_message
        from ..core import main_session

        # 2026-12-02：私聊就是主人本人在跟它说话，直接写主对话，聊天记录里看得到；
        # 群聊是外来者，仍留在通道自己的会话，不进主人记忆。
        if peer:
            sid = _session_id(f"channel.{channel}_session", channel)
        else:
            sid = main_session.current()
        resp = send_message(MessageIn(
            session_id=sid,
            content=text,
            client_msg_id=client_msg_id or uuid.uuid4().hex[:12],
            origin="peer" if peer else "self",
        ))
        reply = ((resp or {}).get("reply") or {}).get("content") or ""
        if (resp or {}).get("system_warning") and not reply:
            reply = "我这会儿没接上大脑，等下再说。"
        # 顺手推给桌面前端，网页里也能看到这段对话
        try:
            from .. import ws as _ws
            _ws.push_message(sid, {"type": "message", "role": "user", "content": text})
            if reply:
                _ws.push_message(sid, {"type": "message", "role": "assistant", "content": reply})
        except Exception:  # noqa: BLE001
            pass
        return reply
    except Exception as _exc:  # noqa: BLE001
        _log_exc(f"channel.chat.{channel}", _exc)
        return ""


# ---------------------------------------------------------------- 语音（通道专用）
# 2026-12-06 加。两条线各自的原生格式不一样，别串：
#   飞书：上传 file_type=opus → 发 msg_type=audio。TTS 直接出 Ogg Opus（已实测）
#   QQ  ：上传 file_type=3   → 发 msg_type=7 + media.file_info。TTS 出 mp3 直接能用
# 铁律：语音这一步失败一律退回纯文字，不能因为发不出语音就整条消息不回。


def _voice_on() -> bool:
    """通道语音总开关，默认开；设置里 channel.voice=0 退回纯文字。"""
    return _cfg("channel.voice", "1").strip().lower() not in ("0", "off", "false", "no")


def _inbox_dir() -> str:
    """收到的语音落盘位置。跟 voices/ 放一起，清的时候一起清。"""
    d = os.path.join(os.path.dirname(config.db_path), "voices", "inbox")
    os.makedirs(d, exist_ok=True)
    return d


def _tts_bytes(text: str, fmt: str = "mp3") -> bytes | None:
    """合成一段语音。fmt="opus" 出 Ogg Opus，"mp3" 出 mp3。"""
    try:
        from ..voice import tts as _tts_mod
        return _tts_mod.synthesize(text, fmt=fmt)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.tts", _exc)
        return None


def _ogg_ms(data: bytes) -> int:
    """从 Ogg 页头读时长（毫秒）。飞书上传要 duration，缺了语音条不显示秒数。

    Ogg 页 = 27 字节固定头 + 段表(nseg 字节) + 数据；granule position 在第 6~13
    字节，小端。opus 固定 48k，granule/48 就是毫秒。不引第三方库。
    """
    try:
        i, last, n = 0, 0, len(data)
        while i + 27 <= n and data[i:i + 4] == b"OggS":
            gran = int.from_bytes(data[i + 6:i + 14], "little")
            if gran != 0xFFFFFFFFFFFFFFFF:
                last = max(last, gran)
            nseg = data[i + 26]
            i += 27 + nseg + sum(data[i + 27:i + 27 + nseg])
        return int(last / 48) if last else 0
    except Exception:  # noqa: BLE001
        return 0


def _sniff_audio(data: bytes) -> tuple[str, int]:
    """认音频格式和采样率。ASR 必须按真实参数喂，猜错出来就是乱码。"""
    try:
        if data[:4] == b"OggS":
            k = data.find(b"OpusHead")
            rate = int.from_bytes(data[k + 12:k + 16], "little") if k >= 0 else 48000
            return "ogg", rate or 48000
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return "wav", (int.from_bytes(data[24:28], "little") if len(data) > 28 else 16000) or 16000
        # 腾讯系常见坑：真身前面会多一个 \x02 之类的前缀字节，
        # 用 startswith 永远认不出来（2026-12-06 QQ 语音实测，头是 b"\x02#!SILK_V3"）
        head = data[:32]
        if b"#!SILK" in head:
            return "silk", 24000
        if b"#!AMR" in head:
            return "amr", 8000
        if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3"):
            return "mp3", 24000
    except Exception:  # noqa: BLE001
        pass
    return "", 0


def _asr_bytes(audio: bytes, fmt: str, rate: int) -> str:
    """同步识别一段语音。两条线都认，谁配了用谁：

    1) 百炼（voice.api_key.bailian / voice.api_key）：采样率不限，Ogg/Opus 原样吃，
       零转码、零额外依赖（2026-12-06 实测 24k/48k 都通）。先走它。
    2) 火山（config.voice_api_key）：只认 16k，asr.transcribe 内部会先解码再重采样成 16k WAV。
    两条都没配就返回空，上层负责回一句"没听清"。
    """
    if not audio:
        return ""
    from ..voice import asr as _asr_mod
    bkey = (_cfg("voice.api_key.bailian", "") or "").strip() or (_cfg("voice.api_key", "") or "").strip()
    if bkey:
        try:
            t = _asr_mod.transcribe_bailian(audio, fmt=fmt or "ogg", rate=rate, api_key=bkey)
            if t:
                return t
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.asr.bailian", _exc)
    # 火山 key：优先取设置页按厂家存的那把（voice.api_key.doubao），再退 config.yaml。
    # 以前只读 config.voice_api_key，等于设置页填的豆包 key 识别端完全拿不到。
    vkey = ((_cfg("voice.api_key.doubao", "") or "").strip()
            or (getattr(config, "voice_api_key", "") or "").strip())
    if vkey:
        try:
            return asyncio.run(_asr_mod.transcribe(audio, fmt=fmt or "ogg", api_key=vkey)) or ""
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.asr.volc", _exc)
    return ""


def _save_inbox(audio: bytes, name: str) -> None:
    """把收到的语音存一份。识别不出来时还能人工回听，也方便以后补解码器。"""
    try:
        with open(os.path.join(_inbox_dir(), name), "wb") as f:
            f.write(audio)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.voice_inbox", _exc)


def _send_feishu_voice(chat_id: str, text: str, token: str) -> bool:
    """飞书发语音条。成功 True；失败 False，调用方退回文字。"""
    audio = _tts_bytes(text, fmt="opus")
    if not audio:
        return False
    if audio[:4] != b"OggS":
        _log_exc("channel.feishu_voice", RuntimeError("TTS 回来的不是 Ogg，头=" + audio[:8].hex()))
        return False
    try:
        ms = _ogg_ms(audio) or 0
        r = httpx.post(
            "https://open.feishu.cn/open-apis/im/v1/files",
            headers={"Authorization": f"Bearer {token}"},
            data={"file_type": "opus", "file_name": "voice.opus",
                  "duration": str(max(ms, 1000))},
            files={"file": ("voice.opus", audio, "audio/ogg")},
            timeout=40)
        obj = r.json() if r.content else {}
        fk = str(((obj.get("data") or {}).get("file_key")) or "")
        if not fk:
            _log_exc("channel.feishu_voice_upload", RuntimeError(str(obj)[:300]))
            return False
        httpx.post(
            "https://open.feishu.cn/open-apis/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"receive_id": chat_id, "msg_type": "audio",
                  "content": json.dumps({"file_key": fk})},
            timeout=HTTP_TIMEOUT)
        return True
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.feishu_voice", _exc)
        return False


def _feishu_audio(message_id: str, file_key: str, token: str) -> bytes:
    """下载飞书消息里的语音资源。

    语音条不是 CDN 直链，只能拿 message_id + file_key 走 resources 接口换二进制。

    权限坑（2026-12-06 踩到，别再搞错）：
      上传发语音 → im:resource
      下载收语音 → im:message:readonly（或 im:message / im:message.history:readonly）
    缺后者时接口回 400 + code 99991672，以前这个错误被 except 吞掉，
    界面上只表现为"这条语音我没听清"，查了很久。
    """
    try:
        r = httpx.get(
            f"https://open.feishu.cn/open-apis/im/v1/messages/{message_id}/resources/{file_key}",
            params={"type": "file"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=40)
        if r.status_code == 200 and r.content:
            _voice_trace("download_ok", f"bytes={len(r.content)}")
            return r.content
        _voice_trace("download_fail", f"status={r.status_code} body={r.text[:300]}")
        _log_exc("channel.feishu_download", RuntimeError(f"{r.status_code} {r.text[:200]}"))
    except Exception as _exc:  # noqa: BLE001
        _voice_trace("download_exc", f"{type(_exc).__name__}: {_exc}")
        _log_exc("channel.feishu_download", _exc)
    return b""


def _qq_voice_to_text(url: str) -> str:
    """QQ 语音 → 文字。

    QQ 的语音不像飞书那样能靠 message_id 换，事件里直接给一个带时效的 URL，
    下载回来再认头：amr 百炼吃得下，silk 需要额外解码器（当前没内置）。
    任何一步失败都留痕，不静默。
    """
    if not url:
        return ""
    try:
        r = httpx.get(url, timeout=40)
        if r.status_code != 200 or not r.content:
            _voice_trace("qq_voice_dl", f"status={r.status_code} bytes={len(r.content or b'')}")
            return ""
        audio = r.content
        fmt, rate = _sniff_audio(audio)
        _voice_trace("qq_voice_sniff", f"bytes={len(audio)} fmt={fmt or '?'} head={audio[:12]!r}")
        if fmt == "silk":
            _voice_trace("qq_voice_silk", "silk 暂不支持，需要解码器")
            return ""
        text = _asr_bytes(audio, fmt, rate)
        _voice_trace("qq_voice_asr", f"len={len(text)} text={text[:60]}")
        return text
    except Exception as _exc:  # noqa: BLE001
        _voice_trace("qq_voice_exc", f"{type(_exc).__name__}: {_exc}")
        return ""


def _send_qq_voice(files_url: str, text: str, headers: dict, msg_id: str, seq: int) -> bool:
    """QQ 发语音条。files_url 是 .../users/{openid}/files 或 .../groups/{gid}/files。

    官方富媒体：先传拿 file_info，再 msg_type=7 发。上传用 file_data(base64)，
    语音几十 KB，远低于直传 5MB 上限，不必走分片。
    """
    audio = _tts_bytes(text, fmt="mp3")
    if not audio:
        return False
    try:
        r = httpx.post(files_url,
                       headers={**headers, "Content-Type": "application/json"},
                       json={"file_type": 3, "file_name": "voice.mp3",
                             "file_data": base64.b64encode(audio).decode()},
                       timeout=40)
        obj = r.json() if r.content else {}
        fi = str(obj.get("file_info") or "")
        if not fi:
            _log_exc("channel.qq_voice_upload", RuntimeError(str(obj)[:300]))
            return False
        httpx.post(files_url[: -len("/files")] + "/messages",
                   headers={**headers, "Content-Type": "application/json"},
                   json={"msg_type": 7, "media": {"file_info": fi},
                         "msg_id": msg_id, "msg_seq": seq},
                   timeout=HTTP_TIMEOUT)
        return True
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.qq_voice", _exc)
        return False


# ---------------------------------------------------------------- 探测（验钥匙，不连消息）
def probe(which: str | None = None) -> dict:
    """拿现在填的凭证去平台问一次，返回 {ok, mode, message, who}。"""
    m = (which or mode()).strip().lower()
    if m not in MODES:
        m = mode()
    if m == "off":
        return {"ok": False, "mode": "off", "message": "现在选的是「关」，先选一条通道再探测。", "who": ""}
    t0 = time.time()
    try:
        if m == "qq":
            out = _probe_qq()
        elif m == "feishu":
            out = _probe_feishu()
        else:
            out = _probe_onebot()
    except Exception as _exc:  # noqa: BLE001
        _log_exc(f"channel.probe.{m}", _exc)
        out = {"ok": False, "message": f"探测失败：{type(_exc).__name__}"}
    out["mode"] = m
    out["ms"] = int((time.time() - t0) * 1000)
    try:
        settings_store.set("channel.last_probe", json.dumps(
            {"mode": m, "ok": out.get("ok"), "message": out.get("message", ""),
             "at": time.strftime("%H:%M:%S")}, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    if out.get("ok"):
        _set_state(True, out.get("message", "已连接"), out.get("who", ""))
    else:
        _set_state(False, out.get("message", "没连上"), "")
    return out


def _probe_qq() -> dict:
    appid = _cfg("channel.qq_appid").strip()
    secret = _cfg("channel.qq_secret").strip()
    if not appid or not secret:
        return {"ok": False, "message": "AppID / AppSecret 还没填全。", "who": ""}
    tok, _exp = _qq_token(appid, secret)
    if not tok:
        return {"ok": False, "message": "平台没给令牌：AppID/AppSecret 不对，或者这个机器人还没建好。", "who": ""}
    who = ""
    try:
        r = httpx.get("https://api.sgroup.qq.com/users/@me",
                      headers={"Authorization": f"QQBot {tok}", "X-Union-Appid": appid},
                      timeout=HTTP_TIMEOUT)
        d = r.json() if r.status_code == 200 else {}
        who = str(d.get("username") or d.get("id") or "")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "message": "凭证有效，平台给了令牌。" + (f"机器人：{who}" if who else ""), "who": who}


def _probe_feishu() -> dict:
    appid = _cfg("channel.feishu_appid").strip()
    secret = _cfg("channel.feishu_secret").strip()
    if not appid or not secret:
        return {"ok": False, "message": "App ID / App Secret 还没填全。", "who": ""}
    tok = _feishu_token(appid, secret)
    if not tok:
        return {"ok": False, "message": "没换到 tenant_access_token：凭证不对，或者应用还没发布。", "who": ""}
    return {"ok": True, "message": "凭证有效，已换到 tenant_access_token。", "who": ""}


def _probe_onebot() -> dict:
    base = (_cfg("channel.onebot_url") or _old("qq.api_url")).strip()
    if not base:
        return {"ok": False, "message": "OneBot 地址还没填。", "who": ""}
    http_base = _onebot_http(base)
    tok = _cfg("channel.onebot_token") or _old("qq.token")
    try:
        r = httpx.post(f"{http_base}/get_login_info",
                       headers=({"Authorization": f"Bearer {tok}"} if tok else {}),
                       json={}, timeout=HTTP_TIMEOUT)
        d = r.json()
        if d.get("retcode") in (0, 1):
            info = d.get("data") or {}
            qq = str(info.get("user_id") or "")
            return {"ok": True, "message": f"协议端通了，登录的是 {qq or '未知号'}。", "who": qq}
        return {"ok": False, "message": "协议端回了错误码，检查 Token / 端口。", "who": ""}
    except Exception as _exc:  # noqa: BLE001
        return {"ok": False, "message": "连不上协议端：装了没开？地址/端口对不对？", "who": ""}


def _onebot_http(base: str) -> str:
    """ws://127.0.0.1:3001 → http://127.0.0.1:3000（NapCat 默认 http=3000 / ws=3001）。"""
    b = base.strip().rstrip("/")
    if b.startswith("ws://"):
        rest = b[5:]
        host, _, port = rest.partition(":")
        try:
            p = int(port.split("/")[0] or 3001)
        except ValueError:
            p = 3001
        return f"http://{host}:{p - 1 if p == 3001 else p}"
    return b


# ---------------------------------------------------------------- QQ 官方机器人
def _qq_token(appid: str, secret: str) -> tuple[str, int]:
    try:
        r = httpx.post("https://bots.qq.com/app/getAppAccessToken",
                       json={"appId": appid, "clientSecret": secret}, timeout=HTTP_TIMEOUT)
        d = r.json()
        tok = str(d.get("access_token") or "")
        return tok, int(d.get("expires_in") or 0)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.qq_token", _exc)
        return "", 0


class _QQ:
    """QQ 开放平台机器人：WebSocket 长连接 + v2 消息接口。"""

    def __init__(self) -> None:
        self.tok = ""
        self.exp = 0.0
        self.seq = 0
        self.msg_seq: dict[str, int] = {}

    def _ensure_token(self) -> str:
        if self.tok and time.time() < self.exp - 60:
            return self.tok
        tok, exp = _qq_token(_cfg("channel.qq_appid").strip(), _cfg("channel.qq_secret").strip())
        if tok:
            self.tok = tok
            self.exp = time.time() + (exp or 7200)
        return self.tok

    def _hdr(self) -> dict:
        return {"Authorization": f"QQBot {self.tok}", "X-Union-Appid": _cfg("channel.qq_appid").strip()}

    async def run(self) -> None:
        import websockets

        while not _stop.is_set():
            if mode() != "qq":
                return
            tok = await asyncio.to_thread(self._ensure_token)
            if not tok:
                _set_state(False, "AppID/AppSecret 不对，拿不到令牌")
                await asyncio.to_thread(_stop.wait, 20)
                continue
            try:
                gw = await asyncio.to_thread(
                    lambda: httpx.get("https://api.sgroup.qq.com/gateway", headers=self._hdr(),
                                      timeout=HTTP_TIMEOUT).json().get("url", ""))
                if not gw:
                    _set_state(False, "网关地址没拿到")
                    await asyncio.to_thread(_stop.wait, 20)
                    continue
                async with websockets.connect(gw, ping_interval=None, open_timeout=15) as ws:
                    hb_task = None
                    try:
                        async for raw in ws:
                            if _stop.is_set() or mode() != "qq":
                                break
                            try:
                                ev = json.loads(raw)
                            except Exception:  # noqa: BLE001
                                continue
                            op = ev.get("op")
                            if op == 10:                      # hello
                                interval = (ev.get("d") or {}).get("heartbeat_interval") or 40000
                                await ws.send(json.dumps({
                                    "op": 2, "d": {
                                        "token": f"QQBot {tok}",
                                        "intents": 1 << 25,      # GROUP_AND_C2C_EVENT
                                        "shard": [0, 1],
                                        "properties": {"$os": "windows", "$browser": "deskpet",
                                                       "$device": "deskpet"},
                                    }}))
                                hb_task = asyncio.create_task(self._heartbeat(ws, interval / 1000))
                            elif op == 0:                    # dispatch
                                self.seq = ev.get("s") or self.seq
                                t = str(ev.get("t") or "")
                                if t == "READY":
                                    d = ev.get("d") or {}
                                    who = str((d.get("user") or {}).get("username") or "")
                                    _set_state(True, "已连接（WebSocket 长连接）", who)
                                elif t in ("C2C_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"):
                                    await asyncio.to_thread(self._on_message, t, ev.get("d") or {})
                            elif op == 11:                   # 心跳回执
                                continue
                            elif op in (7, 9):               # 要求重连 / 会话失效
                                break
                    finally:
                        if hb_task:
                            hb_task.cancel()
            except asyncio.CancelledError:
                return
            except Exception as _exc:  # noqa: BLE001
                _log_exc("channel.qq_ws", _exc)
                _set_state(False, f"连接断了：{type(_exc).__name__}")
            await asyncio.to_thread(_stop.wait, 5)

    async def _heartbeat(self, ws, interval: float) -> None:
        while not _stop.is_set():
            try:
                await ws.send(json.dumps({"op": 1, "d": self.seq}))
            except Exception:  # noqa: BLE001
                return
            await asyncio.sleep(max(10.0, interval))

    def _on_message(self, t: str, d: dict) -> None:
        _voice_trace("qq_recv", f"t={t} content={str(d.get('content'))[:80]} "
                                f"atts={str(d.get('attachments'))[:300]}")
        content = str(d.get("content") or "").strip()
        # QQ 会把 @机器人 留成 " /xxx" 之类的前缀，去掉开头的斜杠与空白
        content = content.lstrip("/ ").strip()
        input_audio = False
        if not content:
            # 文字为空多半是语音：附件里找 content_type=voice
            voice = None
            for a in (d.get("attachments") or []):
                if str((a or {}).get("content_type") or "").lower() == "voice":
                    voice = a
                    break
            if not voice:
                return
            input_audio = True
            # QQ 官方已经替我们把语音转成文字了（附件里的 asr_refer_text），
            # 比自己去解 SILK_V3 靠谱得多——2026-12-06 实测：QQ 语音是 silk，
            # 文件名却写 .amr，光看后缀会被骗。
            content = str((voice or {}).get("asr_refer_text") or "").strip()
            _voice_trace("qq_voice_text", f"asr_refer_text={content[:60]}")
            if not content:
                content = _qq_voice_to_text(str((voice or {}).get("url") or ""))
            if not content:
                _voice_trace("qq_voice_empty", "这条语音没转出字")
                return
        msg_id = str(d.get("id") or "")
        if not msg_id:
            return
        group = t == "GROUP_AT_MESSAGE_CREATE"
        reply = _chat("qq", content, peer=group, client_msg_id=msg_id)
        if not reply:
            return
        try:
            seq = self.msg_seq.get(msg_id, 0) + 1
            self.msg_seq[msg_id] = seq
            if len(self.msg_seq) > 200:
                self.msg_seq.clear()
            if group:
                base = f"https://api.sgroup.qq.com/v2/groups/{d.get('group_openid')}"
            else:
                openid = (d.get("author") or {}).get("user_openid") or d.get("openid") or ""
                base = f"https://api.sgroup.qq.com/v2/users/{openid}"
            # 你说语音我才回语音；你打字我就打字——别自作主张一直刷语音
            if input_audio and _voice_on() and _send_qq_voice(base + "/files", reply, self._hdr(), msg_id, seq):
                return
            httpx.post(base + "/messages", headers={**self._hdr(), "Content-Type": "application/json"},
                       json={"content": reply, "msg_type": 0, "msg_id": msg_id, "msg_seq": seq},
                       timeout=HTTP_TIMEOUT)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.qq_reply", _exc)


# ---------------------------------------------------------------- 飞书（长连接 + 极简 protobuf）
def _voice_trace(label: str, detail: str = "") -> None:
    """语音链路专用日志：直接追加文件，绕开 logging 配置。

    2026-12-06 排查"发语音回没听清"时发现 _log_exc 根本写不进 app.log
    （整个日志里 [swallowed] 只有 1 条，还是很久以前的），
    所以这里换一条不依赖 handler、不依赖 logger 名字的野路子。
    """
    try:
        import pathlib
        d = pathlib.Path(os.environ.get("APPDATA", "")) / "DeskPet" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "voice.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{label}] {detail}\n")
    except Exception:  # noqa: BLE001
        pass


def _feishu_token(appid: str, secret: str) -> str:
    try:
        r = httpx.post("https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                       json={"app_id": appid, "app_secret": secret}, timeout=HTTP_TIMEOUT)
        d = r.json()
        return str(d.get("tenant_access_token") or "") if d.get("code") == 0 else ""
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.feishu_token", _exc)
        return ""


def _pb_key(field: int, wire: int) -> bytes:
    return _pb_varint((field << 3) | wire)


def _pb_varint(n: int) -> bytes:
    out = bytearray()
    n = int(n or 0)
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _pb_uint(field: int, v: int) -> bytes:
    return _pb_key(field, 0) + _pb_varint(v)


def _pb_str(field: int, s: str) -> bytes:
    b = (s or "").encode("utf-8")
    return _pb_key(field, 2) + _pb_varint(len(b)) + b


def _pb_msg(field: int, body: bytes) -> bytes:
    return _pb_key(field, 2) + _pb_varint(len(body)) + body


def _pb_parse(buf: bytes) -> dict:
    """极简 protobuf 解析：够读 Frame 就行。"""
    i, n = 0, len(buf)
    out: dict[int, Any] = {}
    while i < n:
        key = 0
        shift = 0
        while i < n:
            b = buf[i]
            i += 1
            key |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        field, wire = key >> 3, key & 7
        if wire == 0:
            v = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                v |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
            out[field] = v
        elif wire == 2:
            ln = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
            data = buf[i:i + ln]
            i += ln
            if field == 5:                      # headers: repeated Header{key,value}
                hk, hv = "", ""
                j, m = 0, len(data)
                while j < m:
                    kb = data[j]
                    j += 1
                    num, wt = kb >> 3, kb & 7
                    ln2 = 0
                    shift2 = 0
                    while j < m:
                        b = data[j]
                        j += 1
                        ln2 |= (b & 0x7F) << shift2
                        shift2 += 7
                        if not b & 0x80:
                            break
                    val = data[j:j + ln2].decode("utf-8", "replace")
                    j += ln2
                    if num == 1:
                        hk = val
                    elif num == 2:
                        hv = val
                out.setdefault(5, []).append((hk, hv))
            else:
                out[field] = data
        elif wire == 5:
            i += 4
        elif wire == 1:
            i += 8
        else:
            break
    return out


def _frame(seq: int, service: int, method: int, headers: list[tuple[str, str]],
           payload: bytes = b"", logid: int = 0) -> bytes:
    out = _pb_uint(1, seq) + _pb_uint(2, logid) + _pb_uint(3, service) + _pb_uint(4, method)
    for k, v in headers:
        out += _pb_msg(5, _pb_str(1, k) + _pb_str(2, v))
    if payload:
        out += _pb_msg(8, payload)
    return out


class _Feishu:
    def __init__(self) -> None:
        self.tok = ""
        self.exp = 0.0
        self.seen: set[str] = set()

    def _ensure_token(self) -> str:
        if self.tok and time.time() < self.exp - 60:
            return self.tok
        tok = _feishu_token(_cfg("channel.feishu_appid").strip(), _cfg("channel.feishu_secret").strip())
        if tok:
            self.tok = tok
            self.exp = time.time() + 7000
        return self.tok

    async def run(self) -> None:
        import websockets
        from urllib.parse import urlparse, parse_qs

        while not _stop.is_set():
            if mode() != "feishu":
                return
            appid = _cfg("channel.feishu_appid").strip()
            secret = _cfg("channel.feishu_secret").strip()
            if not appid or not secret:
                _set_state(False, "App ID / App Secret 还没填")
                await asyncio.to_thread(_stop.wait, 20)
                continue
            try:
                info = await asyncio.to_thread(self._endpoint, appid, secret)
                if not info or not info.get("URL"):
                    _set_state(False, "拿不到长连接地址（凭证不对，或应用没发布）")
                    await asyncio.to_thread(_stop.wait, 20)
                    continue
                url = info["URL"]
                conf = info.get("ClientConfig") or {}
                ping = float(conf.get("PingInterval") or 120)
                q = parse_qs(urlparse(url).query)
                service_id = int((q.get("service_id") or ["0"])[0])
                async with websockets.connect(url, ping_interval=None, open_timeout=15) as ws:
                    _set_state(True, "已连接（长连接收事件）")
                    ping_task = asyncio.create_task(self._ping(ws, service_id, ping))
                    try:
                        async for raw in ws:
                            if _stop.is_set() or mode() != "feishu":
                                break
                            if isinstance(raw, str):
                                continue
                            await self._on_frame(ws, raw, service_id)
                    finally:
                        ping_task.cancel()
            except asyncio.CancelledError:
                return
            except Exception as _exc:  # noqa: BLE001
                _log_exc("channel.feishu_ws", _exc)
                _set_state(False, f"连接断了：{type(_exc).__name__}")
            await asyncio.to_thread(_stop.wait, 5)

    def _endpoint(self, appid: str, secret: str) -> dict:
        try:
            r = httpx.post("https://open.feishu.cn/callback/ws/endpoint",
                           json={"AppID": appid, "AppSecret": secret},
                           headers={"locale": "zh"}, timeout=HTTP_TIMEOUT)
            d = r.json()
            if d.get("code") != 0:
                return {}
            return d.get("data") or {}
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.feishu_endpoint", _exc)
            return {}

    async def _ping(self, ws, service_id: int, every: float) -> None:
        while not _stop.is_set():
            try:
                await ws.send(_frame(0, service_id, 0, [("type", "ping")]))
            except Exception:  # noqa: BLE001
                return
            await asyncio.sleep(max(30.0, every))

    async def _on_frame(self, ws, raw: bytes, service_id: int) -> None:
        f = _pb_parse(raw)
        method = int(f.get(4) or 0)
        if method != 1:                       # 只处理 DATA 帧
            return
        hdrs = f.get(5) or []
        h = {k: v for k, v in hdrs}
        mtype = h.get("type", "")
        payload: bytes = f.get(8) or b""
        if payload and f.get(6) == "gzip":
            try:
                payload = gzip.decompress(payload)
            except Exception:  # noqa: BLE001
                return
        # 先回执，避免平台重推
        try:
            ack = _pb_uint(1, int(f.get(1) or 0)) + _pb_uint(2, int(f.get(2) or 0)) + \
                _pb_uint(3, service_id) + _pb_uint(4, 1)
            for k, v in hdrs:
                ack += _pb_msg(5, _pb_str(1, k) + _pb_str(2, v))
            ack += _pb_msg(5, _pb_str(1, "biz_rt") + _pb_str(2, "0"))
            ack += _pb_msg(8, json.dumps({"code": 200, "headers": {}, "data": ""}).encode("utf-8"))
            await ws.send(ack)
        except Exception:  # noqa: BLE001
            pass
        if mtype != "event":
            return
        try:
            ev = json.loads(payload.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return
        et = str(((ev.get("header") or {}).get("event_type") or ""))
        _voice_trace("event", f"type={et}")
        if et != "im.message.receive_v1":
            return
        await asyncio.to_thread(self._on_message, ev.get("event") or {})

    def _on_message(self, ev: dict) -> None:
        msg = ev.get("message") or {}
        mid = str(msg.get("message_id") or "")
        _voice_trace("recv", f"mtype={msg.get('message_type')} mid={mid} "
                             f"ctype={msg.get('chat_type')} content={str(msg.get('content'))[:300]}")
        if mid and mid in self.seen:
            return
        if mid:
            self.seen.add(mid)
            if len(self.seen) > 500:
                self.seen.clear()
        chat_id = str(msg.get("chat_id") or "")
        if not chat_id:
            return
        group = str(msg.get("chat_type") or "") != "p2p"
        mentions = msg.get("mentions") or []
        # 群里只在被 @ 的时候回。语音也守这条，没 @ 一律不理
        if group and not mentions:
            return
        mtype = str(msg.get("message_type") or "")
        input_audio = mtype == "audio"
        if mtype == "audio":
            text = self._audio_to_text(msg, mid)
            if not text:
                # 听不清就明说。以前这里是静默 return，
                # 结果被当成"软件又死了"排查了半天（2026-12-06）
                self._say(chat_id, "这条语音我没听清，你打字说吧。")
                return
        elif mtype == "text":
            try:
                text = str((json.loads(msg.get("content") or "{}") or {}).get("text") or "").strip()
            except Exception:  # noqa: BLE001
                return
            if group:
                text = text.lstrip("@@ ")
                for m in mentions:
                    name = str((m.get("name") or ""))
                    if name:
                        text = text.replace("@" + name, "").replace("@" + name.replace(" ", ""), "").strip()
        else:
            self._say(chat_id, "这个类型我还看不了，你打字或者发语音吧。")
            return
        if not text:
            return
        reply = _chat("feishu", text, peer=group, client_msg_id=mid)
        if not reply or not chat_id:
            return
        try:
            tok = self._ensure_token()
            # 你说语音我才回语音；你打字我就打字。
            # 发不出（没配 TTS / 上传失败）就退回文字，绝不能让这条回复整个哑掉。
            if input_audio and _voice_on() and _send_feishu_voice(chat_id, reply, tok):
                return
            httpx.post("https://open.feishu.cn/open-apis/im/v1/messages",
                       params={"receive_id_type": "chat_id"},
                       headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                       json={"receive_id": chat_id, "msg_type": "text",
                             "content": json.dumps({"text": reply}, ensure_ascii=False)},
                       timeout=HTTP_TIMEOUT)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.feishu_reply", _exc)

    def _audio_to_text(self, msg: dict, mid: str) -> str:
        """飞书语音 → 文字：取 file_key → 下载 → 落盘 → 认格式 → 转写。

        飞书的语音不是直链，content 里只有一个 file_key，得拿 message_id 换二进制。
        任何一步失败都返回空串，但每一步都要留痕——静默失败排查起来太贵
        （2026-12-06 就因为这个静默 return，只能靠翻 inbox 目录有没有文件来反推）。
        """
        raw = msg.get("content")
        obj: dict = {}
        try:
            if isinstance(raw, dict):
                obj = raw
            elif isinstance(raw, str) and raw.strip():
                obj = json.loads(raw) or {}
        except Exception:  # noqa: BLE001
            obj = {}
        fk = str(obj.get("file_key") or obj.get("fileKey") or obj.get("key") or "")
        _voice_trace("key", f"fk={fk} mid={mid} keys={list(obj.keys())}")
        if not (fk and mid):
            # 这条日志就是"没听清"的真正原因，别再静默了
            _log_exc("channel.feishu_audio_nokey",
                     RuntimeError(f"mtype={msg.get('message_type')} mid={mid} "
                                  f"content={str(raw)[:200]}"))
            return ""
        audio = _feishu_audio(mid, fk, self._ensure_token())
        _voice_trace("download", f"bytes={len(audio)}")
        if not audio:
            return ""
        fmt, rate = _sniff_audio(audio)
        _voice_trace("sniff", f"fmt={fmt or '?'} rate={rate}")
        _save_inbox(audio, f"fs_{mid[:10]}.{fmt or 'bin'}")
        text = _asr_bytes(audio, fmt, rate)
        _voice_trace("asr", f"text_len={len(text)} text={text[:80]}")
        if not text:
            _log_exc("channel.asr_empty",
                     RuntimeError(f"fmt={fmt or '?'} rate={rate} bytes={len(audio)}"))
        return text

    def _say(self, chat_id: str, text: str) -> None:
        """兜底回一句纯文字。不带表情不带动作，只为让对方知道"收到了"。"""
        try:
            tok = self._ensure_token()
            httpx.post("https://open.feishu.cn/open-apis/im/v1/messages",
                       params={"receive_id_type": "chat_id"},
                       headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                       json={"receive_id": chat_id, "msg_type": "text",
                             "content": json.dumps({"text": text}, ensure_ascii=False)},
                       timeout=HTTP_TIMEOUT)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("channel.feishu_say", _exc)


# ---------------------------------------------------------------- 线程与状态
async def _main() -> None:  # noqa: C901
    qq, fs = _QQ(), _Feishu()
    cur = "off"
    task: asyncio.Task | None = None
    while not _stop.is_set():
        m = mode()
        if m != cur:
            cur = m
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as _exc:  # noqa: BLE001
                    _log_exc("channel.switch", _exc)
            task = None
            if m == "off":
                _set_state(False, "关着")
            elif m == "qq":
                task = asyncio.create_task(qq.run())
            elif m == "feishu":
                task = asyncio.create_task(fs.run())
            elif m == "onebot":
                _set_state(True, "交给本机 QQ 协议端（OneBot）")
                try:
                    from . import qq_bot
                    qq_bot.start()
                except Exception as _exc:  # noqa: BLE001
                    _log_exc("channel.onebot_start", _exc)
        elif m != "off" and (task is None or task.done()):
            # 工作协程自己挂了（不是用户切走）：按当前这条通道重建，别让线程空转
            _set_state(False, "连接掉线，正在重试")
            if m == "qq":
                task = asyncio.create_task(qq.run())
            elif m == "feishu":
                task = asyncio.create_task(fs.run())
        await asyncio.sleep(3)


def _run() -> None:
    try:
        asyncio.run(_main())
    except Exception as _exc:  # noqa: BLE001
        _log_exc("channel.thread", _exc)


def start() -> None:
    global _thread, _running
    # 2026-12-01 主人拍板：本机小号那一路删掉。老配置里存着 onebot 的，自动落回「关」。
    try:
        raw = _cfg("channel.mode", "off").strip().lower()
        if raw and raw not in MODES:
            settings_store.set("channel.mode", "off")
    except Exception:  # noqa: BLE001
        pass
    if _running and _thread and _thread.is_alive():
        return
    _stop.clear()
    _running = True
    _thread = threading.Thread(target=_run, daemon=True, name="channel")
    _thread.start()


def stop() -> None:
    _stop.set()
    _running = False
    try:
        from . import qq_bot
        qq_bot.stop()
    except Exception:  # noqa: BLE001
        pass


def status() -> dict:
    m = mode()
    last = {}
    try:
        last = json.loads(_cfg("channel.last_probe", "{}") or "{}")
    except Exception:  # noqa: BLE001
        last = {}
    stale = _state.get("mode") != m
    connected = bool(_state.get("connected")) and not stale
    detail = _state.get("detail") or ""
    if stale or not detail:
        detail = "关着" if m == "off" else "刚切过来，正在连…"
    return {
        "mode": m,
        "label": LABELS.get(m, m),
        "connected": connected,
        "detail": detail,
        "who": (_state.get("who") or "") if not stale else "",
        "since": (_state.get("since") or 0) if not stale else 0,
        "running": bool(_running and _thread and _thread.is_alive()),
        "last_probe": last,
        "options": [
            {"value": v,
             "label": LABELS[v],
             "filled": _filled(v)}
            for v in MODES
        ],
    }


def _filled(m: str) -> bool:
    """这条通道的必填项填了没有——设置页上给个「填了/没填」的实心眼。"""
    if m == "off":
        return True
    if m == "qq":
        return bool(_cfg("channel.qq_appid").strip() and _cfg("channel.qq_secret").strip())
    if m == "feishu":
        return bool(_cfg("channel.feishu_appid").strip() and _cfg("channel.feishu_secret").strip())
    return bool((_cfg("channel.onebot_url") or _old("qq.api_url")).strip())
