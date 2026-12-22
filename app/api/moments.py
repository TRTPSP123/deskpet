# -*- coding: utf-8 -*-
"""小桌的朋友圈 · REST 接口。纯本地，无外部上传。"""
from __future__ import annotations

import json
import math
import os
import random
import re
import time

from fastapi import APIRouter, File, UploadFile
from pydantic import BaseModel
from pathlib import Path

from .. import db
from ..config import DATA_HOME
from ..core.http_limits import read_upload_limited
from ..core.safe import log_exc as _log_exc
from ..core import moment_gen
from ..llm import client as llm

router = APIRouter()

# K631：朋友圈语音条上限（分块读取）
MAX_MOMENT_AUDIO_BYTES = 8 * 1024 * 1024
_AUDIO_PATH_RE = re.compile(
    r"^/moments_audio/([A-Za-z0-9][A-Za-z0-9._-]{0,79}\.(?:webm|ogg|mp3|m4a|wav))$"
)


def _audio_name(path: str | None) -> str | None:
    """只认本应用上传音频的受控路径，拒绝任意路径/URL/目录穿越。"""
    s = str(path or "")
    m = _AUDIO_PATH_RE.match(s)
    if not m:
        return None
    name = m.group(1)
    if name in (".", "..") or "/" in name or "\\" in name or ".." in name:
        return None
    return name


def _cleanup_audio_files(session_conn, paths: list[str]) -> int:
    """动态删除/清空后清掉不再被任何评论引用的语音条，避免 moments_audio 越攒越多。"""
    folder = DATA_HOME / "moments_audio"
    names: list[str] = []
    with db._lock:
        for p in dict.fromkeys(str(x) for x in paths if x):
            name = _audio_name(p)
            if not name:
                continue
            try:
                still = session_conn.execute(
                    "SELECT 1 FROM moment_comments WHERE audio_path=? LIMIT 1", (p,)
                ).fetchone()
            except Exception:
                still = True
            if not still:
                names.append(name)
    removed = 0
    for name in names:
        try:
            f = folder / name
            if f.is_file():
                f.unlink()
                removed += 1
        except OSError as _exc:  # noqa: BLE001
            _log_exc("moments.audio_cleanup", _exc)
    return removed


def _now() -> int:
    return int(time.time() * 1000)


def _enabled() -> bool:
    row = db.get_conn().execute("SELECT enabled FROM feature_toggles WHERE key='moments'").fetchone()
    return bool(row and row["enabled"])


def _comment_dict(r) -> dict:
    return {"id": r["id"], "role": r["role"], "content": r["content"],
            "audio_path": r["audio_path"], "audio_sec": r["audio_sec"],
            "sticker": r["sticker"], "created_at": r["created_at"]}


def _moment_dict(r, conn) -> dict:
    cs = conn.execute("SELECT * FROM moment_comments WHERE moment_id=? ORDER BY id", (r["id"],)).fetchall()
    liked = bool(conn.execute("SELECT 1 FROM moment_likes WHERE moment_id=?", (r["id"],)).fetchone())
    return {"id": r["id"], "content": r["content"], "sticker": r["sticker"],
            "mood": r["mood"], "source_type": r["source_type"], "time_slot": r["time_slot"],
            "created_at": r["created_at"], "liked": liked,
            "comments": [_comment_dict(c) for c in cs]}


@router.get("/api/moments/list")
def list_moments(before: int = 0, limit: int = 20) -> dict:
    if not _enabled():
        return {"ok": True, "items": []}
    # K631：负 limit 在 SQLite 里是 LIMIT -1（整表），统一夹到 1..100。
    limit = max(1, min(int(limit or 20), 100))
    conn = db.get_conn()
    if before:
        rows = conn.execute("SELECT * FROM moments WHERE id < ? ORDER BY id DESC LIMIT ?",
                            (before, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM moments ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"ok": True, "items": [_moment_dict(r, conn) for r in rows]}


@router.get("/api/moments/today")
def today() -> dict:
    return {"ok": True, **moment_gen.count_today()}


_LIKE_MARKER = "（点了个赞）"


@router.post("/api/moments/like/{mid}")
def like(mid: int) -> dict:
    conn = db.get_conn()
    with db._lock:
        exists = conn.execute("SELECT 1 FROM moments WHERE id=?", (mid,)).fetchone()
        if not exists:
            return {"ok": False, "error": "动态不存在"}
        liked_row = conn.execute("SELECT 1 FROM moment_likes WHERE moment_id=?", (mid,)).fetchone()
        # K629：取消赞时连带删掉「点了个赞」互动评论（含旧版反复切换堆出来的），
        # 重点赞只保留一条，避免评论数越点越多；不存在的动态不再写入孤儿点赞/评论。
        conn.execute("DELETE FROM moment_comments WHERE moment_id=? AND role='user' AND content=?",
                     (mid, _LIKE_MARKER))
        if liked_row:
            conn.execute("DELETE FROM moment_likes WHERE moment_id=?", (mid,))
            liked = False
        else:
            conn.execute("INSERT INTO moment_likes(moment_id, created_at) VALUES(?,?)", (mid, _now()))
            conn.execute("INSERT INTO moment_comments(moment_id, role, content, created_at) "
                         "VALUES(?, 'user', ?, ?)", (mid, _LIKE_MARKER, _now()))
            liked = True
        conn.commit()
    return {"ok": True, "liked": liked}


@router.post("/api/moments/upload-audio")
async def upload_audio(file: UploadFile = File(...)) -> dict:
    """语音条音频存本地，返回可访问路径。不上传外部。"""
    try:
        data = await read_upload_limited(file, MAX_MOMENT_AUDIO_BYTES, "音频")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not data:
        return {"ok": False, "error": "空音频"}
    folder = DATA_HOME / "moments_audio"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"m{int(time.time()*1000)}-{random.randint(1000,9999)}.webm"
    (folder / name).write_bytes(data)
    return {"ok": True, "audio_path": f"/moments_audio/{name}"}


class CommentIn(BaseModel):
    kind: str = "text"           # text / sticker / audio
    content: str | None = None
    sticker: str | None = None
    audio_path: str | None = None
    audio_sec: float | None = None
    asr_text: str | None = None  # 语音条转写：给模型理解用


@router.post("/api/moments/comment/{mid}")
def comment(mid: int, req: CommentIn) -> dict:
    conn = db.get_conn()
    row = conn.execute("SELECT content FROM moments WHERE id=?", (mid,)).fetchone()
    if not row:
        return {"ok": False, "error": "动态不存在"}
    if req.audio_path:
        if not _audio_name(req.audio_path):
            return {"ok": False, "error": "音频路径不合法"}
    if req.audio_sec is not None:
        try:
            sec = float(req.audio_sec)
        except (TypeError, ValueError):
            return {"ok": False, "error": "音频时长不合法"}
        if not math.isfinite(sec) or sec < 0 or sec > 300:
            return {"ok": False, "error": "音频时长不合法"}
    # 文本：用户能看到 content；模型理解用 asr_text（语音条）或 content
    shown = req.content or req.sticker or ""
    understood = req.asr_text or req.content or req.sticker or ""
    with db._lock:
        cur = conn.execute(
            "INSERT INTO moment_comments(moment_id, role, content, audio_path, audio_sec, sticker, created_at) "
            "VALUES(?, 'user', ?, ?, ?, ?, ?)",
            (mid, shown, req.audio_path, req.audio_sec, req.sticker, _now()))
        conn.commit()
        cid = cur.lastrowid
    # 小桌回一条短评（朋友圈口吻）
    reply = ""
    if understood:
        try:
            system = ("你在自己的朋友圈里回朋友评论。规矩：一句话、口语、像朋友圈那种短评，"
                      "别长篇、别客套、别提「作为AI」。只输出评论本身。")
            user = f"你发的动态：{row['content']}\n对方评论：{understood}"
            reply = (llm.chat([{"role": "system", "content": system},
                               {"role": "user", "content": user}]) or "").strip().strip('"“”')[:60]
        except Exception as _e:
            _log_exc("moments.comment.llm", _e)
    reply_id = None
    if reply:
        with db._lock:
            cur = conn.execute(
                "INSERT INTO moment_comments(moment_id, role, content, created_at) VALUES(?, 'bot', ?, ?)",
                (mid, reply, _now()))
            conn.commit()
            reply_id = cur.lastrowid
    return {"ok": True, "comment": {"id": cid, "role": "user", "content": shown,
                                     "audio_path": req.audio_path, "audio_sec": req.audio_sec,
                                     "sticker": req.sticker},
            "bot_reply": {"id": reply_id, "role": "bot", "content": reply} if reply else None}


@router.post("/api/moments/generate")
def generate() -> dict:
    """手动触发一条（调试用）。"""
    m = moment_gen.generate_moment(slot="manual", debug=True)
    return {"ok": bool(m), "moment": m}


@router.delete("/api/moments/all")
def delete_all() -> dict:
    # 注意：必须放在 /{mid} 之前，否则 "all" 会被当成 int 解析失败
    conn = db.get_conn()
    with db._lock:
        paths = [str(r["audio_path"]) for r in conn.execute(
            "SELECT DISTINCT audio_path FROM moment_comments "
            "WHERE audio_path IS NOT NULL AND audio_path<>''").fetchall()]
        conn.execute("DELETE FROM moment_comments")
        conn.execute("DELETE FROM moment_likes")
        conn.execute("DELETE FROM moments")
        conn.commit()
    _cleanup_audio_files(conn, paths)
    return {"ok": True}


@router.delete("/api/moments/{mid}")
def delete(mid: int) -> dict:
    conn = db.get_conn()
    with db._lock:
        paths = [str(r["audio_path"]) for r in conn.execute(
            "SELECT DISTINCT audio_path FROM moment_comments "
            "WHERE moment_id=? AND audio_path IS NOT NULL AND audio_path<>''", (mid,)).fetchall()]
        conn.execute("DELETE FROM moment_comments WHERE moment_id=?", (mid,))
        conn.execute("DELETE FROM moment_likes WHERE moment_id=?", (mid,))
        conn.execute("DELETE FROM moments WHERE id=?", (mid,))
        conn.commit()
    _cleanup_audio_files(conn, paths)
    return {"ok": True}
