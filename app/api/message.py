"""消息接口：发送消息（HTTP 备用）+ 增量拉取。

对应文档 6.1：POST /api/message、GET /api/session/{id}/messages。
第 1 周以 HTTP 跑通最小闭环，WebSocket 在后续周接入。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..core import seq as seq_mod
from ..core import hotload
from ..llm import reply as reply_mod
from ..memory import pipeline as memory_pipeline
from ..memory import store
from ..safety import followup, gate
from ..tasks import queue as task_queue

router = APIRouter()


class MessageIn(BaseModel):
    session_id: str
    content: str
    client_msg_id: str | None = None
    client_id: str | None = None
    client_ts: int | None = None
    input_mode: str = "text"
    content_type: str = "text"
    origin: str = "self"          # self=本人；peer=别人借这台机器发的
    audio: str = ""               # 语音消息：音频文件名（/api/voice/clip/{audio}）
    audio_ms: int = 0
    speaker: str = ""             # 声纹判定：self / other / enroll（2026-12-01）
    attachments: list[dict] = Field(default_factory=list)  # K314：窗口上传的附件 [{name,path,size}]


MAX_MESSAGE_ATTACHMENTS = 8


def _normalize_attachments(raw: list) -> list[dict]:
    """校验并规范化消息附件：必须是本机存在的绝对路径文件，最多 8 个。"""
    from pathlib import Path

    out: list[dict] = []
    for item in raw or []:
        if isinstance(item, str):
            path_s = item.strip()
            name_s = ""
        elif isinstance(item, dict):
            path_s = str(item.get("path") or "").strip()
            name_s = str(item.get("name") or "").strip()
        else:
            raise HTTPException(status_code=400, detail="附件格式不正确")
        if not path_s:
            raise HTTPException(status_code=400, detail="附件缺少本地路径")
        p = Path(path_s)
        if not p.is_absolute():
            raise HTTPException(status_code=400, detail="附件路径必须是绝对路径")
        if not p.is_file():
            raise HTTPException(status_code=400, detail=f"附件不存在：{name_s or p.name}")
        try:
            size = p.stat().st_size
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"附件无法读取：{name_s or p.name}") from exc
        out.append({"name": name_s or p.name, "path": str(p), "size": int(size)})
        if len(out) > MAX_MESSAGE_ATTACHMENTS:
            raise HTTPException(status_code=400, detail=f"单条消息最多带 {MAX_MESSAGE_ATTACHMENTS} 个附件")
    return out


@router.post("/api/message")
def send_message(req: MessageIn) -> dict:
    if not store.session_exists(req.session_id):
        raise HTTPException(status_code=404, detail="session not found")

    # 空文本直接拒（2026-12-01 压测 L2-6）：原来会把空字符串落库还让模型回一句，
    # 库里留下空气泡、上下文也脏。图片/语音/纯附件消息 content 可以为空，放行。
    attachments = _normalize_attachments(req.attachments)
    if (req.content_type or "text") == "text" and not (req.content or "").strip() and not attachments:
        raise HTTPException(status_code=400, detail="content 不能为空")
    if attachments:
        try:
            from ..assistant import lead as _assistant_lead
            if not _assistant_lead.is_enabled():
                raise HTTPException(status_code=400, detail="附件目前只支持 AI 工作台总管模式，请先在设置里开启 AI 工作台助理")
        except HTTPException:
            raise
        except Exception as _exc:
            _log_exc("msg.attachments.assistant_check", _exc)

    # 安全回访停止条件
    followup.check_stop(req.session_id, req.content)

    # 1. 用户消息先落库（立即 ack），调用失败不丢
    user_msg = store.save_message(
        req.session_id,
        "user",
        req.content,
        client_msg_id=req.client_msg_id,
        client_id=req.client_id,
        client_ts=req.client_ts,
        input_mode=req.input_mode,
        content_type=req.content_type,
        origin=(req.origin or "self"),
        audio=(req.audio or ""),
        audio_ms=max(0, int(req.audio_ms or 0)),
        speaker=(req.speaker or ""),
        attachments=attachments,
    )

    # 1.5 监护人暂停：比一切生成逻辑靠前（安全闸门 0.4）
    try:
        from ..core import guardian as _guardian
        if _guardian.is_paused():
            return {
                "ack": {
                    "client_msg_id": req.client_msg_id,
                    "seq": user_msg["seq"],
                    "message_id": user_msg["message_id"],
                },
                "reply": None,
                "system_warning": {
                    "level": "info",
                    "content": _guardian.note(),
                    "help_channels": [],
                },
            }
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('msg.L73', _exc)

    # 2. 幂等重发：已处理过且回复已生成，直接返回原结果，不重新生成
    if user_msg.get("duplicate"):
        reply_msg = store.find_reply_after(req.session_id, user_msg["seq"])
        if reply_msg:
            return {
                "ack": {
                    "client_msg_id": req.client_msg_id,
                    "seq": user_msg["seq"],
                    "message_id": user_msg["message_id"],
                },
                "reply": {
                    "seq": reply_msg["seq"],
                    "message_id": reply_msg["id"],
                    "content": reply_msg["content"],
                    "content_type": reply_msg.get("content_type") or "text",
                    "audio": reply_msg.get("audio") or "",
                    "audio_ms": reply_msg.get("audio_ms") or 0,
                    "time": reply_msg["time"],
                    "source": reply_msg.get("source") or "",
                    "bracket": reply_msg.get("bracket") or "",
                    "duplicate": True,
                },
            }
        # 若之前的回复未生成成功，则走下方正常生成流程补一次

    # M1：确定性 claim 抽取/纠正/边界锁/open_loop（0 LLM；注入扫描先拦）
    if (req.origin or "self") == "self":
        try:
            from ..memory import m1_claims as _m1c
            from ..memory import m1_repair as _m1r
            _ing = _m1c.ingest_user_claim(db.get_conn(), req.session_id, user_msg.get("message_id") or "",
                                          req.content)
            # D1 / E1 修复闭环：只记 kind 标签（不落原文），当轮由 context 注入修复约束
            _m1r.log_trigger(db.get_conn(), req.session_id, user_msg.get("message_id") or "",
                             req.content, _ing)
        except Exception as _exc:
            _log_exc('msg.m1_claims', _exc)

    # 2.4 「别记这个」：先把最近几条标成 muted，再进抽取（顺序不能反）
    if (req.origin or "self") == "self":
        try:
            from ..core import intents as _intents
            if _intents.judge(req.content).get("forget"):
                store.mute_recent(req.session_id, 3)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('msg.L102', _exc)

    # 2.5 异步记忆抽取：只对本人。外人的话不进记忆、不立事件（文档：外来消息四不）
    if (req.origin or "self") == "self":
        task_queue.enqueue(
            memory_pipeline.process_user_message,
            req.session_id,
            user_msg["message_id"],
            req.content,
        )

    # 只有本人亲口说的才写约束表（文档：外来消息四不）
    if (req.origin or "self") == "self":
        try:
            from ..core import constraints
            constraints.ingest(req.content, user_msg.get("seq"))
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('msg.L119', _exc)
        # 话题意愿（2026-11-29 主人拍板）：不按题材名单忌口，只看他的口风——
        # 明确说不想聊、或连着两次只回「嗯/哦」，就把那个话题记冷，以后不主动提。
        try:
            from ..memory import topics as _topics
            _topics.observe(req.session_id, req.content)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('msg.topics', _exc)

    # 3. 生成回复（安全闸门 + 情绪 + 表达多样性）
    # 他回得快、接得上 → 说明这人在聊，节奏可以放宽（2026-11-18）
    try:
        conn = db.get_conn()
        prev = conn.execute(
            "SELECT time FROM messages WHERE session_id=? AND role='assistant' "
            "AND status='normal' ORDER BY seq DESC LIMIT 1", (req.session_id,)
        ).fetchone()
        if prev and prev["time"]:
            import time as _t
            gap = (_t.time() * 1000 - prev["time"]) / 1000.0
            if gap <= 8:
                from ..tasks.proactive import nudge_gap
                nudge_gap(1.0)          # 秒回一次，下次多等他一会儿
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('msg.L136', _exc)

    result = reply_mod.generate_reply(req.session_id, req.content, origin=(req.origin or "self"),
                                      attachments=attachments)
    reply = result["reply"]

    # 具体名词回显兜底（2026-11-25，用户 m22710 批准）：
    # 用户句里有地名/时间/数字量词/引号内容，而回复一个都没提 → 带更强指令重生成一次。
    # 任何异常都退回原回复，不影响主链路。
    if reply and not result.get("crisis") and result.get("source") != "assistant_lead":
        try:
            from ..llm import echo as _echo
            if _echo.should_retry(req.content, reply):
                _r2 = reply_mod.generate_reply(
                    req.session_id, req.content, extra_hint=_echo.hint_text(req.content))
                if _r2.get("reply"):
                    from ..core.safe import log_info as _log_info
                    _log_info("reply.echo_retry", ents=len(_echo.entities(req.content)))
                    reply = _r2["reply"]
        except Exception as _exc:
            _log_exc('msg.echo', _exc)
    bracket = result.get("bracket")   # 气泡上方"可选栏"（细节层 ⑤），可能为 None
    crisis = result.get("crisis")
    source = result.get("source", "")

    # 插件钩子：装了插件就能在不装包的前提下改这一句话（改坏不会带崩主流程）
    if reply:
        try:
            for _name, _out in hotload.REGISTRY.call(
                    "post_reply", text=reply, session_id=req.session_id, user=req.content):
                if isinstance(_out, str) and _out.strip():
                    reply = _out
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('msg.L151', _exc)

    # 4. 回复落库：危机时 reply 为空，不落库、不留气泡，只给警示
    voice_clip = ""
    voice_ms = 0
    if reply:
        asst_msg = store.save_message(req.session_id, "assistant", reply, source=source, bracket=bracket or "")
        # 对方这条是语音，它就回语音（2026-12-01 主人定）；合成失败退回文字
        if (req.content_type or "text") == "voice":
            try:
                from ..voice import bubble as _vbubble

                voice_clip, voice_ms = _vbubble.make(
                    req.session_id, asst_msg["seq"], reply, _current_emotion(req.session_id)
                )
            except Exception as _exc:
                _log_exc('msg.voice', _exc)
        # 关系阶段推进（#44/#45）：够条件就升一档，升了就说那一句升级台词
        try:
            from ..core import stage as _stage
            _stage.evaluate_and_announce(req.session_id)
        except Exception as _exc:  # 留痕，不影响回复
            _log_exc('msg.stage', _exc)
        # 内心嘀咕（2026-11-29 按主人要求降频）：
        # 不是每轮都生成——只在「它这轮出过错」（回复被兜底重写）或「对方情绪特别激烈」时，
        # 才生成一句没说出口的嘀咕。其余时候第三层用当前行为的观感兜着，零 token。
        try:
            from ..memory import activity as _activity
            _int = float(result.get("emotion_intensity") or 0)
            if _activity.should_whisper(req.session_id, rewritten=bool(result.get("rewritten")),
                                        intensity=_int):
                task_queue.enqueue(_activity.make_inner_thought, req.session_id, req.content, reply)
        except Exception as _exc:
            _log_exc('msg.inner', _exc)
    else:
        import time as _time
        asst_msg = {"seq": -1, "message_id": "", "time": int(_time.time() * 1000)}

    resp = {
        "ack": {
            "client_msg_id": req.client_msg_id,
            "seq": user_msg["seq"],
            "message_id": user_msg["message_id"],
        },
        "reply": {
            "seq": asst_msg["seq"],
            "message_id": asst_msg["message_id"],
            "content": reply,
            "content_type": "voice" if voice_clip else "text",
            "audio": voice_clip,
            "audio_ms": voice_ms,
            "time": asst_msg["time"],
            "source": source,
            "emotion": str(result.get("emotion") or _current_emotion(req.session_id)),
            "emotion_intensity": float(result.get("emotion_intensity") or _current_intensity(req.session_id)),
            "performance": result.get("performance"),
            "bracket": bracket,
        },
    }
    # 计费提醒：到 80%/95% 各提醒一次，走独立 system_warning，不进角色气泡
    # 只认 high/legal 才算"有危机"——"none" 字符串也是真值，曾导致每句都弹提示
    if crisis not in ("high", "legal"):
        try:
            from ..core import billing

            warn = billing.warning_payload()
            if warn:
                if resp.get("system_warning"):
                    # 同一条里已有模型失败提示时不覆盖它，提醒留给下一轮
                    pass
                else:
                    resp["system_warning"] = warn
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('msg.L189', _exc)

    # 模型没接上：不接对话，只给一条系统提示（红框），别拿模板话糊弄
    if result.get("llm_failed"):
        resp["system_warning"] = {
            "type": "llm_failed",
            "level": "info",
            "content": "大模型暂时没连上（可能欠费或调用失败）。现在是本地兜底，还没接到模型——接通后这条会补上。",
            "help_channels": [],
        }

    # 危机：记录安全事件 + 附带 system_warning，前端独立渲染
    if crisis in ("high", "legal"):
        followup.record_event(req.session_id, crisis)
        w = gate.crisis_warning(crisis)
        if (w.get("content") or "").strip():
            resp["system_warning"] = {
                "type": "system_warning",
                "level": w["level"],
                "content": w["content"],
                "help_channels": w["help_channels"],
            }
    return resp


_ALIAS_RE = re.compile(r"(?:以后|下次|今后)?\s*(?:请)?(?:叫我|称呼我|喊我|管我叫)\s*[「\"']?([\u4e00-\u9fa5A-Za-z0-9]{1,8})")


def _learn_alias(text: str) -> None:
    """他明确说了怎么称呼他，就记死（2026-11-19 用户要求优先于其它画像）。"""
    m = _ALIAS_RE.search(text or "")
    if not m:
        return
    alias = m.group(1).strip()
    # 过滤掉"叫我走""叫我一声"这类误命中
    if not alias or alias in ("走", "一声", "一下", "起来", "看", "听", "过去", "过来", "别"):
        return
    try:
        from .. import settings_store
        settings_store.set("user.alias", alias)
        settings_store.set("user_nickname", alias)   # 头像旁边也换
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('msg.L231', _exc)


def _current_emotion(session_id: str) -> str:
    """当前情绪基调，给前端 TTS 与表情差分用（决定念的语气、换哪张脸）。"""
    try:
        # 情绪状态只有一份，在 app.persona.emotion_state（reply/context 都写它）。
        # 这里原本 import 的是 app.core.emotion_state —— 那是另一个模块、另一份空字典，
        # 于是接口永远返回 calm、TTS 一直平静语气（2026-11-22 修）。
        from ..persona import emotion_state
        return emotion_state.current_emotion(session_id)
    except Exception:
        return "calm"


def _current_intensity(session_id: str) -> float:
    """当前情绪强度 0~1，给前端表情幅度/速度分级（2026-11-27）。"""
    try:
        from ..persona import emotion_state
        return emotion_state.current_intensity(session_id)
    except Exception:
        return 0.0


@router.get("/api/session/{session_id}/messages")
def get_messages(session_id: str, after_seq: int = 0, before_seq: int = 0,
                 limit: int = 100, recent: int = 0, q: str = "") -> dict:
    if not store.session_exists(session_id):
        raise HTTPException(status_code=404, detail="session not found")
    # 底本里按关键词找（2026-12-01）：命中就只回命中段，前端自己按天分组
    if q.strip():
        msgs = store.search_messages(session_id, q, limit=200)
        return {"messages": msgs, "latest_seq": seq_mod.latest_seq(session_id), "matched": len(msgs)}
    # before_seq：往上翻一页（先取 seq<before 的最后 N 条，再翻回升序）
    if before_seq > 0:
        msgs = store.get_messages_before(session_id, before_seq, limit)
        return {"messages": msgs, "latest_seq": seq_mod.latest_seq(session_id)}
    # recent=1：首屏要"最近这一屏"，取最后 N 条（老逻辑是取最早 N 条，会显示很早以前的内容）
    if recent:
        msgs = store.get_recent_messages(session_id, limit)
    else:
        msgs = store.get_messages(session_id, after_seq, limit)
    return {"messages": msgs, "latest_seq": seq_mod.latest_seq(session_id)}
