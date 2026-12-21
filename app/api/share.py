# -*- coding: utf-8 -*-
"""分享 · 链接阅读。

用户丢一个网址 → 后端抓正文 → 存成一条 shared_link 消息 → 让小桌读完给出有观点的评价 →
正文进记忆（以后能提起）。纯本地，链接可能是内网地址，绝不发第三方解析服务。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel

from .. import db
from ..core.http_limits import read_upload_limited
from ..core.safe import log_exc as _log_exc
from ..llm import client as llm
from ..memory import store
from ..memory import pipeline as memory_pipeline
from ..tools import share as share_tool

router = APIRouter()

# K631：文档分享上传上限（分块读取，先限流再落内存）
MAX_SHARE_UPLOAD_BYTES = 20 * 1024 * 1024


class ShareIn(BaseModel):
    session_id: str
    url: str
    note: str = ""          # 用户附言，如"这个你怎么看"


class ShareFileIn(BaseModel):
    session_id: str
    note: str = ""


@router.post("/api/share/file")
async def share_file(
    file: UploadFile = File(...),
    session_id: str = Form(""),
    note: str = Form(""),
) -> dict:
    """分享文档：txt/md/docx/pptx/xlsx/epub/pdf 读成文字，让它评价。只取文字，不读图片视频。"""
    from ..tools import doc_parse

    if not session_id or not store.session_exists(session_id):
        return {"ok": False, "error": "会话不存在"}
    try:
        data = await read_upload_limited(file, MAX_SHARE_UPLOAD_BYTES, "文件")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not data:
        return {"ok": False, "error": "文件是空的"}

    # K631：解析、模型调用、记忆管线都是同步阻塞活，丢到线程池，别卡住整个事件循环。
    got = await asyncio.to_thread(doc_parse.parse, file.filename or "文档", data)
    if not got.get("ok"):
        return {"ok": False, "error": got.get("error", "读不出这个文档")}

    name, text, kind = got["name"], got["text"], got["kind"]
    shown = f"我分享给你一份文档：{name}\n{('我补一句：' + note) if note else ''}"
    user_msg = store.save_message(session_id, "user", shown,
                                  input_mode="text", content_type="shared_file")
    store.save_message(session_id, "user",
                       f"【你分享的文档全文·{name}】\n{text}",
                       input_mode="text", content_type="shared_content")

    system = (
        "你是桌面陪伴桌宠「小桌」，朋友分享了一份文档给你看。"
        "规矩：\n"
        "1. 只用文档里真实写的内容说，不许编文档里没有的事；\n"
        "2. 有自己的看法——这份文档讲了啥、哪里有意思、哪里你觉得值得注意，"
        "别写成摘要，也别客套；\n"
        "3. 三到五句，口语，像朋友看完跟你聊两句；\n"
        "4. 只输出评论本身。"
    )
    user_prompt = f"文档名：{name}（{kind}）\n文档内容：\n{text}"
    if note:
        user_prompt += f"\n\n朋友还特意说：{note}"
    try:
        reply = (await asyncio.to_thread(
            llm.chat, [{"role": "system", "content": system},
                       {"role": "user", "content": user_prompt}]
        ) or "").strip()
    except Exception as _e:
        _log_exc("share.file.llm", _e)
        reply = ""
    if not reply:
        reply = "我读到了，但这会儿没想好怎么评价，晚点再跟你说。"

    reply_msg = store.save_message(session_id, "assistant", reply, content_type="text")
    try:
        await asyncio.to_thread(
            memory_pipeline.process_user_message,
            session_id, user_msg["message_id"],
            f"分享了一份文档《{name}》：{text[:600]}",
        )
    except Exception as _e:
        _log_exc("share.file.memory", _e)
    return {"ok": True, "name": name, "kind": kind, "reply": reply,
            "reply_seq": reply_msg.get("seq"), "chars": len(text)}


@router.post("/api/share/link")
def share_link(req: ShareIn) -> dict:
    if not store.session_exists(req.session_id):
        return {"ok": False, "error": "会话不存在"}

    got = share_tool.fetch_link(req.url)
    if not got.get("ok"):
        return {"ok": False, "error": got.get("error", "读不出这个链接")}

    title, text, url = got["title"], got["text"], got["url"]

    # 1. 存一条用户消息：带标题和正文，content_type=shared_link（context 会读进模型）
    shown = f"我分享给你一个链接：{title}\n{('我补一句：' + req.note) if req.note else ''}"
    user_msg = store.save_message(
        req.session_id, "user", shown,
        input_mode="text", content_type="shared_link",
    )

    # 2. 把正文单独存成一条 shared_content 消息，让 context 喂给模型读
    #    （不直接塞进 shown，是为了将来能选择"要不要全文进上下文"）
    store.save_message(
        req.session_id, "user",
        f"【你分享的文章全文·{title}】\n{text}",
        input_mode="text", content_type="shared_content",
    )

    # 3. 生成有观点的评价（专门 prompt，不套用普通聊天回复）
    system = (
        "你是桌面陪伴桌宠「小桌」，朋友分享了一篇文章给你看。"
        "你要像真读过一样给出自己的看法，规矩：\n"
        "1. 只用文章里真实有的内容说，不许编文章里没写的事；\n"
        "2. 要有自己的态度和观点——哪里有意思、哪里你觉得不对、哪里让你想到什么，"
        "别只复述和客套，也别写成读书报告；\n"
        "3. 三到五句，口语，像朋友看完跟你聊两句；\n"
        "4. 只输出评论本身，别加「以下是我的评价」这种话。"
    )
    user_prompt = f"文章标题：{title}\n文章正文：\n{text}"
    if req.note:
        user_prompt += f"\n\n朋友还特意说：{req.note}"
    try:
        reply = (llm.chat([{"role": "system", "content": system},
                           {"role": "user", "content": user_prompt}]) or "").strip()
    except Exception as _e:
        _log_exc("share.llm", _e)
        reply = ""
    if not reply:
        reply = "我读到了，但这会儿没想好怎么评价，晚点再跟你说。"

    # 4. 存回复
    reply_msg = store.save_message(req.session_id, "assistant", reply, content_type="text")

    # 5. 正文进记忆（异步，以后能提起这篇文章）
    try:
        memory_pipeline.process_user_message(
            req.session_id, user_msg["message_id"],
            f"分享了一篇文章《{title}》：{text[:600]}",
        )
    except Exception as _e:
        _log_exc("share.memory", _e)

    return {"ok": True, "title": title, "url": url,
            "reply": reply,
            "reply_seq": reply_msg.get("seq"),
            "chars": len(text)}
