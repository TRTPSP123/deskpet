"""WebSocket 连接管理 + client_id 路由 + system_warning。

对应文档 6.2~6.5：
- 连接：/ws?session_id={id}&client_id={cid}
- resume：补发 seq > last_acked_seq 的增量，末尾 resume_done
- user_message：幂等落库 → ack → 异步生成回复，按 client_id 路由回发起端
- 多端：回复只推发起端，其他端按需 resume 拉增量
- system_warning：安全提示专用消息类型，广播给会话所有端
"""
from __future__ import annotations
from .core.safe import log_exc as _log_exc  # 静默异常留痕

import asyncio
import os
import threading

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from .core import context as context_mod
from .core import seq as seq_mod
from .llm import client as llm_client
from .llm import reply as reply_mod
from .memory import pipeline as memory_pipeline
from .memory import store
from .safety import followup, gate
from .tasks import queue as task_queue

router = APIRouter()

# 与 main.py 一致的可选访问令牌（浏览器 WS 无法自定义 header，走 query 参数）
ACCESS_TOKEN = os.environ.get("DESKPET_ACCESS_TOKEN", "")


class ConnectionManager:
    """管理 {session_id: {client_id: set[WebSocket]}} 连接。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conns: dict[str, dict[str, set[WebSocket]]] = {}

    def connect(self, session_id: str, client_id: str, ws: WebSocket) -> None:
        with self._lock:
            self._conns.setdefault(session_id, {}).setdefault(client_id, set()).add(ws)

    def disconnect(self, session_id: str, client_id: str, ws: WebSocket) -> None:
        with self._lock:
            per_client = self._conns.get(session_id)
            if per_client and client_id in per_client:
                per_client[client_id].discard(ws)
                if not per_client[client_id]:
                    del per_client[client_id]
            if per_client is not None and not per_client:
                del self._conns[session_id]

    def targets(self, session_id: str, client_id: str | None = None) -> list[WebSocket]:
        """返回推送目标快照。client_id 为空则取该会话所有连接。"""
        with self._lock:
            per_client = self._conns.get(session_id, {})
            if client_id is not None:
                return list(per_client.get(client_id, set()))
            out: list[WebSocket] = []
            for s in per_client.values():
                out.extend(s)
            return out


manager = ConnectionManager()


async def _send(ws: WebSocket, data: dict) -> None:
    if ws.client_state == WebSocketState.CONNECTED:
        await ws.send_json(data)


async def _broadcast(session_id: str, data: dict, client_id: str | None = None) -> None:
    for ws in manager.targets(session_id, client_id):
        try:
            await _send(ws, data)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('ws.L79', _exc)


async def broadcast_system_warning(
    session_id: str,
    level: str,
    content: str,
    help_channels: list[str] | None = None,
    kind: str = "",
) -> None:
    """向会话所有端广播 system_warning（安全提示/警告，不走角色气泡）。

    kind 是给界面认的细分（例如 "llm_failed"）：消息类型只能是 system_warning，
    但界面要知道"是哪种"，否则没法区分"模型没接上"和"计费提醒"。
    """
    payload = {
        "type": "system_warning",
        "level": level,
        "content": content,
        "help_channels": help_channels or [],
    }
    if kind:
        payload["kind"] = kind
    await _broadcast(session_id, payload)


# 后台线程（重试队列）要推消息给前端，不能自己起事件循环。
# 记下主循环的引用，用 run_coroutine_threadsafe 投递。
_main_loop: asyncio.AbstractEventLoop | None = None


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _main_loop
    _main_loop = loop


def push_message(session_id: str, data: dict) -> None:
    """线程安全的推送入口。主线程没绑 loop 时静默跳过（前端还有轮询兜底）。"""
    if _main_loop is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(_broadcast(session_id, data), _main_loop)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ws.L114', _exc)


def push_warning(session_id: str, payload: dict) -> None:
    push_message(session_id, payload)


@router.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket, session_id: str, client_id: str, token: str | None = None
):
    await websocket.accept()

    # 配对闸门：本机免验；开了"必须配对"而令牌无效 → 关连接（4401，前端据此提示配对）
    # K631：鉴权自身抛异常时按 fail-closed 处理（关连接），绝不能记录日志后放行。
    try:
        from .core import pairing as _pairing

        _host = (websocket.client.host if websocket.client else "") or ""
        _hdr = {k.lower(): v for k, v in websocket.headers.items()}
        _allowed = bool(_pairing.authorized(_host, _hdr))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ws.L137', _exc)
        _allowed = False
    if not _allowed:
        await websocket.close(code=4401)
        return

    if ACCESS_TOKEN and token != ACCESS_TOKEN:
        await websocket.send_json(
            {"type": "error", "code": "unauthorized", "msg": "invalid access token"}
        )
        await websocket.close()
        return

    if not store.session_exists(session_id):
        await websocket.send_json(
            {"type": "error", "code": "session_not_found", "msg": "会话不存在"}
        )
        await websocket.close()
        return

    manager.connect(session_id, client_id, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            if not isinstance(data, dict):
                await _send(websocket, {"type": "error", "code": "bad_message", "msg": "消息格式不对"})
                continue
            t = data.get("type")
            if t == "resume":
                await _handle_resume(websocket, session_id, data)
            elif t == "user_message":
                await _handle_user_message(websocket, session_id, client_id, data)
            elif t == "ping":
                await _send(websocket, {"type": "pong", "ts": data.get("ts")})
            elif t == "tts_interrupt":
                # 语音打断：第 5 周接入
                pass
            else:
                await _send(
                    websocket,
                    {"type": "error", "code": "unknown_type", "msg": f"未知消息类型 {t}"},
                )
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ws.py.L174', _exc)
    finally:
        manager.disconnect(session_id, client_id, websocket)


def _safe_int(value, default: int = 0, lo: int | None = None, hi: int | None = None) -> int:
    """K631：WS 字段容错解析，非法值回默认并夹紧区间，不再抛 ValueError 断连。"""
    try:
        if value is None or value == "":
            n = int(default)
        elif isinstance(value, bool):
            n = int(value)
        elif isinstance(value, (int, float)):
            n = int(value)
        else:
            n = int(str(value).strip())
    except (TypeError, ValueError, OverflowError):
        n = int(default)
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


async def _handle_resume(websocket: WebSocket, session_id: str, data: dict) -> None:
    last_acked_seq = _safe_int(data.get("last_acked_seq", 0), 0, lo=0)
    msgs = store.get_messages(session_id, last_acked_seq, limit=500)
    for m in msgs:
        await _send(
            websocket,
            {
                "type": "message",
                "seq": m["seq"],
                "message_id": m["id"],
                "role": m["role"],
                "content": m["content"],
                "content_type": m["content_type"],
                "audio": m.get("audio") or "",
                "audio_ms": m.get("audio_ms") or 0,
                "time": m["time"],
            },
        )
    await _send(websocket, {"type": "resume_done", "latest_seq": seq_mod.latest_seq(session_id)})


async def _handle_user_message(
    websocket: WebSocket, session_id: str, client_id: str, data: dict
) -> None:
    content = data.get("content", "")
    content_type = data.get("content_type", "text")
    client_msg_id = data.get("client_msg_id")
    client_ts = data.get("client_ts")
    input_mode = data.get("input_mode", "text")
    # 语音消息（2026-12-01）：content 是转出来的文字，audio 是落盘的音频文件名
    audio = str(data.get("audio") or "").strip()
    audio_ms = _safe_int(data.get("audio_ms"), 0, lo=0, hi=24 * 3600 * 1000)
    speaker = str(data.get("speaker") or "").strip()
    # self=本人；peer=别人借这台机器发的（2026-11-19）。手机端只能走 WS，
    # 这里不收 origin 的话，外人说的话会被当成本人：写约束表、进画像、算共同经历。
    origin = str(data.get("origin") or "self").strip() or "self"

    if content_type == "text" and not content.strip():
        await _send(websocket, {"type": "error", "code": "empty_content", "msg": "内容为空"})
        return

    # 安全回访停止条件：用户说「没事/别问了」等，关闭回访（只认本人）
    if origin == "self":
        followup.check_stop(session_id, content)

    # 1. 幂等落库（client_msg_id 去重，seq 由服务端分配）
    user_msg = store.save_message(
        session_id,
        "user",
        content,
        client_msg_id=client_msg_id,
        client_id=client_id,
        client_ts=client_ts,
        input_mode=input_mode,
        content_type=content_type,
        origin=origin,
        audio=audio,
        audio_ms=audio_ms,
        speaker=speaker,
    )

    # 1.5 M1：确定性 claim 抽取/纠正/边界锁（只认本人；0 LLM）
    if origin == "self":
        try:
            from .memory import m1_claims as _m1c
            from . import db as _db
            _m1c.ingest_user_claim(_db.get_conn(), session_id,
                                   user_msg.get("message_id") or "", content)
        except Exception as _exc:
            _log_exc('ws.m1_claims', _exc)

    # 2. 回 ack
    await _send(
        websocket,
        {
            "type": "ack",
            "client_msg_id": client_msg_id,
            "seq": user_msg["seq"],
            "message_id": user_msg["message_id"],
        },
    )

    # 2.5 监护人暂停：比生成/记忆抽取都靠前，语义与 HTTP /api/message 对齐。
    # 暂停时只落库 + ack + 一条提示，不抽取记忆、不生成回复。
    try:
        from .core import guardian as _guardian

        if _guardian.is_paused():
            await _send(
                websocket,
                {
                    "type": "system_warning",
                    "level": "info",
                    "content": _guardian.note(),
                    "help_channels": [],
                },
            )
            return
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ws.guardian', _exc)

    # 3. 幂等重发：已处理过且回复已生成，直接补回原回复，不重新生成
    if user_msg.get("duplicate"):
        reply_msg = store.find_reply_after(session_id, user_msg["seq"])
        if reply_msg:
            await _send(
                websocket,
                {
                    "type": "message",
                    "seq": reply_msg["seq"],
                    "message_id": reply_msg["id"],
                    "role": reply_msg["role"],
                    "content": reply_msg["content"],
                    # K631：重发也要保留语音/来源/括号等字段，不能硬编码 text。
                    "content_type": reply_msg.get("content_type") or "text",
                    "audio": reply_msg.get("audio") or "",
                    "audio_ms": reply_msg.get("audio_ms") or 0,
                    "source": reply_msg.get("source") or "",
                    "bracket": reply_msg.get("bracket") or "",
                    "time": reply_msg["time"],
                },
            )
            return
        # 否则走下方正常生成补一次

    # 3.4 「别记这个」：先把最近几条标 muted，再进抽取（顺序不能反）。
    # HTTP 路径一直有，WS 路径漏了——手机上说不记，其实照样被抽进去了。
    if origin == "self":
        try:
            from .core import intents as _intents

            if _intents.judge(content).get("forget"):
                store.mute_recent(session_id, 3)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('ws.L269', _exc)

    # 3.5 异步记忆抽取：只对本人。外人的话不进记忆、不立事件（文档：外来消息四不）
    if origin == "self":
        task_queue.enqueue(
            memory_pipeline.process_user_message,
            session_id,
            user_msg["message_id"],
            content,
        )

    # 3.6 显式约束（"以后叫我哥/回短点"）：HTTP 路径一直有，WebSocket 路径漏了，
    # 手机端走的就是 WS——之前在手机上定的称呼规矩根本没落表。这里补上。
    # 只有本人亲口说的才写约束表（文档：外来消息四不）。
    # （调教指令里的说话规矩已由 pipeline.teaching 统一处理，不重复。）
    if origin == "self":
        try:
            from .core import constraints
            constraints.ingest(content, user_msg.get("seq"))
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('ws.L289', _exc)

    # 4. 异步生成回复，按 client_id 路由回发起端
    # user_ts（K664）：用户消息落库时间，拟人节奏按「从用户发出算起」扣耗时。
    asyncio.create_task(
        _generate_reply(session_id, client_id, content, (content_type or "text") == "voice", origin,
                        int(user_msg.get("time") or 0))
    )


async def _generate_reply(session_id: str, client_id: str, user_content: str,
                          voice_reply: bool = False, origin: str = "self",
                          user_ts: int = 0) -> None:
    try:
        import time as _pace_time
        _pace_t0 = _pace_time.time()
        # 3.2 自我参照召回（K666）：偶尔想起一周前对方说过的话（带频控）
        self_ref_info = None
        self_ref_hint = ""
        if origin == "self":
            try:
                from .persona import self_ref as _self_ref
                self_ref_info = await asyncio.to_thread(_self_ref.build_hint, session_id)
                if self_ref_info:
                    self_ref_hint = self_ref_info.get("hint") or ""
            except Exception as _exc:  # 留痕，不影响回复
                _log_exc("ws.self_ref", _exc)
        # 安全闸门 + 情绪 + 生成 + 多样性，均在线程池跑同步逻辑
        result = await asyncio.to_thread(reply_mod.generate_reply, session_id, user_content,
                                         self_ref_hint, origin)
        reply = result["reply"]
        # 危机：记录安全事件（高风险进入关怀窗口期）+ 广播 system_warning
        # 只认 high / legal——之前用真值判断，字符串 "none" 也会进这里，每句都弹提示
        if result.get("crisis") in ("high", "legal"):
            followup.record_event(session_id, result["crisis"])
            w = gate.crisis_warning(result["crisis"])
            if (w.get("content") or "").strip():
                await broadcast_system_warning(
                    session_id, w["level"], w["content"], w["help_channels"]
                )
        # 模型没接上（2026-11-21 修）：HTTP 路径会把它塞进 system_warning，
        # WS 路径以前**什么都没发**——界面只看到一条空的回复，用户以为它懒得理人。
        if result.get("llm_failed"):
            await broadcast_system_warning(
                session_id,
                "info",
                "大模型暂时没连上（可能欠费或调用失败）。现在是本地兜底，还没接到模型——接通后这条会补上。",
                [],
                "llm_failed",
            )
        # 计费提醒（80%/95% 各一次），不进角色气泡
        if result.get("crisis") not in ("high", "legal"):
            try:
                from .core import billing

                warn = billing.warning_payload()
                if warn:
                    await broadcast_system_warning(
                        session_id, warn["level"], warn["content"], warn.get("help_channels") or []
                    )
            except Exception as _exc:  # 留痕，不再静默
                _log_exc('ws.L322', _exc)
        # 3.6 出错修复阶梯（K665）：WS 路径与 HTTP 同口径（认错三阶梯前缀修补）
        repair_info = None
        if reply and result.get("crisis") not in ("high", "legal"):
            try:
                from .persona import repair as _repair

                reply, repair_info = await asyncio.to_thread(
                    _repair.apply, session_id, user_content, reply
                )
            except Exception as _exc:  # 留痕，不影响回复
                _log_exc("ws.repair", _exc)
        # 3.9 拟人节奏（K664）：WS 路径与 HTTP 同口径——想一下再开口。
        # 放线程里睡，别卡住事件循环（这条连接还要收别的消息/心跳）。
        pace_ms = 0
        if reply and result.get("crisis") not in ("high", "legal"):
            try:
                from .persona import pacing as _pacing

                # 从「用户发出」算起（user_ts 是落库毫秒时间戳），不是从生成开始算
                _sent_ms = float(user_ts) if user_ts else _pace_t0 * 1000.0
                _elapsed_ms = max(0.0, _pace_time.time() * 1000.0 - _sent_ms)
                pace_ms = await asyncio.to_thread(
                    _pacing.apply_pace, user_content, reply,
                    _elapsed_ms, session_id,
                    result.get("source") == "assistant_lead",
                )
            except Exception as _exc:  # 留痕，不影响回复
                _log_exc("ws.pacing", _exc)
        source = result.get("source", "")
        asst_msg = store.save_message(session_id, "assistant", reply, source=source, bracket=result.get("bracket") or "")
        # K674 记忆出处 + 关系里程碑（WS 路径与 HTTP 同口径；失败不影响回复）
        mem_why = None
        try:
            from . import db as _db
            from .memory import provenance as _prov
            _inj = result.get("memory_injected") or {}
            _items = _prov.enrich(
                _db.get_conn(), session_id, _inj.get("items") or [],
                audit_id=str(_inj.get("audit_id") or result.get("memory_v3_audit_id") or ""),
                default_ts=asst_msg.get("time"),
            )
            if _items:
                _aid = str(_inj.get("audit_id") or result.get("memory_v3_audit_id") or "")
                _prov.save(_db.get_conn(), asst_msg["message_id"], session_id, _items,
                           audit_id=_aid, now_ms=asst_msg.get("time"))
                mem_why = {"count": len(_items), "items": _items, "audit_id": _aid,
                           "note": "这是这一轮真的塞进提示词的记忆；点开可核对来源，去“它记得的你”能改能删。"}
                from .core import milestones as _ms
                _ms.on_memory_used(session_id, len(_items), now_ms=asst_msg.get("time"))
        except Exception as _exc:  # noqa: BLE001
            _log_exc("ws.provenance", _exc)
        try:
            from .core import milestones as _ms
            await asyncio.to_thread(_ms.observe_round, session_id, user_content, reply,
                                    now_ms=asst_msg.get("time"))
        except Exception as _exc:  # noqa: BLE001
            _log_exc("ws.milestones", _exc)
        # 对方发的是语音，它就回语音（2026-12-01 主人定）；合成失败就还是文字气泡
        voice_clip = ""
        voice_ms = 0
        if voice_reply:
            try:
                from .voice import bubble as _vbubble

                voice_clip, voice_ms = await asyncio.to_thread(
                    _vbubble.make, session_id, asst_msg["seq"], reply,
                    str(result.get("emotion") or "calm"),
                )
            except Exception as _exc:  # noqa: BLE001
                _log_exc("ws.voice", _exc)
        # K674 交付层：1~3 个气泡 + 每段停顿/动作/表情归属
        _ct_out = "voice" if voice_clip else "text"
        _bubbles = []
        try:
            from .core import delivery as _delivery
            _plan = _delivery.plan(
                reply, bracket=result.get("bracket") or "",
                emotion=str(result.get("emotion") or ""),
                audio=voice_clip, is_voice=(_ct_out == "voice"),
            )
            _bubbles = _plan.get("bubbles") or []
        except Exception as _exc:  # noqa: BLE001
            _log_exc("ws.delivery", _exc)
        await _broadcast(
            session_id,
            {
                "type": "message",
                "emotion": str(result.get("emotion") or ""),
                "emotion_intensity": float(result.get("emotion_intensity") or 0.0),
                "performance": result.get("performance"),
                "seq": asst_msg["seq"],
                "message_id": asst_msg["message_id"],
                "role": "assistant",
                "content": reply,
                "content_type": _ct_out,
                "audio": voice_clip,
                "audio_ms": voice_ms,
                "time": asst_msg["time"],
                "source": source,
                # 气泡上方"可选栏"（细节层 ⑤）：WS 这条路也要带上，否则界面里永远看不到
                "bracket": result.get("bracket") or "",
                "pace_ms": pace_ms,
                "repair": repair_info,
                "bubbles": _bubbles,
                "memory_why": mem_why,
                "self_ref": ({"text": self_ref_info.get("text"), "age_days": self_ref_info.get("age_days")}
                             if self_ref_info else None),
            },
            client_id=client_id,
        )
    except Exception as e:  # 回复生成异常，告知发起端
        await _broadcast(
            session_id,
            {"type": "error", "code": "reply_failed", "msg": f"回复生成失败：{type(e).__name__}"},
            client_id=client_id,
        )
