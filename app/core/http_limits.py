# -*- coding: utf-8 -*-
"""HTTP 上传/请求体的分块限流读取（K631）。

背景：多个上传接口原来都是 `await file.read()` / `await request.body()` 先把整个
文件读进内存，再检查大小上限——上限形同虚设，一个超大上传就能把进程内存打满。
这里统一按块读取，一旦超过上限立刻中止并关闭上传文件，把内存占用压在“上限 + 一块”。
"""
from __future__ import annotations


def _limit_text(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024:
        mb = max_bytes / (1024 * 1024)
        if abs(mb - round(mb)) < 1e-9:
            return f"{int(round(mb))}MB"
        return f"{round(mb, 1)}MB"
    if max_bytes >= 1024:
        kb = max_bytes / 1024
        if abs(kb - round(kb)) < 1e-9:
            return f"{int(round(kb))}KB"
        return f"{round(kb, 1)}KB"
    return f"{max_bytes}B"


async def read_upload_limited(file, max_bytes: int, label: str = "文件", chunk_size: int = 1024 * 1024) -> bytes:
    """分块读取 UploadFile；空文件返回 b""；超限抛 ValueError 并在 finally 里关闭文件。"""
    max_bytes = int(max_bytes)
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"{label}太大（上限 {_limit_text(max_bytes)}）")
            chunks.append(chunk)
    finally:
        try:
            await file.close()
        except Exception:  # noqa: BLE001 - 关闭失败不掩盖主流程错误
            pass
    return b"".join(chunks)


async def read_request_limited(request, max_bytes: int, label: str = "文件", chunk_size: int = 1024 * 1024) -> bytes:
    """分块读取原始请求体；Content-Length 超限提前拒绝，中途超限立刻停止读取。"""
    max_bytes = int(max_bytes)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > max_bytes:
        raise ValueError(f"{label}太大（上限 {_limit_text(max_bytes)}）")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"{label}太大（上限 {_limit_text(max_bytes)}）")
        chunks.append(chunk)
    return b"".join(chunks)