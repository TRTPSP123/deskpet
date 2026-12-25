"""AI 工作台总管 API：状态、只读 SSE 遥测、桌宠端确定性审批、附件上传与产物回传。"""  # noqa: E501
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ..assistant import hub_bridge, lead, nicknames, setup_wizard
from ..core.safe import log_exc as _log_exc

router = APIRouter()

UPLOAD_MAX_BYTES = 100 * 1024 * 1024  # 单文件 100MB
UPLOAD_MAX_FILES = 8                  # 单条消息最多 8 个附件（前端与消息校验共用）


def upload_root() -> Path:
    raw = os.environ.get("DESKPET_ASSISTANT_UPLOAD_DIR")
    if raw:
        return Path(raw)
    # 跟 Hub 账本放同一层：旧机器仍在 F:\AITools\hub-data\uploads，
    # 新机器自动落到用户数据目录下的 assistant\hub-data\uploads。
    return lead.hub_db_path().parent / "uploads"


def _safe_upload_name(name: str) -> str:
    base = Path(str(name or "file")).name.strip() or "file"
    chars = []
    for ch in base:
        if ch in '<>:"/\\|?*' or ord(ch) < 32:
            chars.append("_")
        else:
            chars.append(ch)
    clean = "".join(chars).strip(" .") or "file"
    if len(clean) > 120:
        stem, dot, ext = clean.rpartition(".")
        if dot and ext and len(ext) <= 16:
            clean = stem[: 120 - len(ext) - 1] + "." + ext
        else:
            clean = clean[:120]
    return clean


def _reveal_in_explorer(path: Path) -> None:
    """在系统文件管理器里定位产物（测试可 monkeypatch 本函数）。"""
    if os.name == "nt":
        # explorer 不吃标准 argv 转义：带空格的路径要把 /select, 后面的整段路径单独加引号
        subprocess.Popen(f'explorer /select,"{path}"',
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def _artifact_payload(art: dict) -> dict:
    p = Path(str(art.get("path") or ""))
    exists = False
    size = 0
    try:
        exists = p.is_file()
        if exists:
            size = p.stat().st_size
    except OSError:
        exists = False
    aid = str(art.get("id") or "")
    return {
        "id": aid,
        "task_id": art.get("task_id") or "",
        "title": art.get("title") or p.name,
        "path": str(p),
        "kind": art.get("kind") or "file",
        "created_at": art.get("created_at") or 0,
        "platform": art.get("platform") or "",
        "task_status": art.get("task_status") or "",
        "exists": exists,
        "size": size,
        "download_url": f"/api/assistant/artifacts/{aid}/download",
    }


class ApprovalIn(BaseModel):
    decision: str
    note: str = ""


class SetupPrepareIn(BaseModel):
    lead: str = ""
    arm: bool = False


class SetupCompleteIn(BaseModel):
    lead: str = ""
    nonce: str = ""
    note: str = ""


@router.get("/api/assistant/setup")
def assistant_setup_status(lead: str = "", probe: bool = False) -> dict:
    """K319：AI 工作台接入向导状态（不传 lead 时用当前设置里的总管）。"""
    try:
        return setup_wizard.status(lead or None, probe=probe)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "bad_lead", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.api.setup_status", exc)
        raise HTTPException(status_code=500, detail={"code": "setup_status_failed",
                                                     "message": f"{type(exc).__name__}: {exc}"}) from exc


@router.post("/api/assistant/setup/prepare")
def assistant_setup_prepare(req: SetupPrepareIn) -> dict:
    """自动生成 Hub MCP 配置/账本，返回可直接复制给总管工作台的接入指令。"""
    try:
        return setup_wizard.prepare(req.lead or lead.lead_name(), arm=bool(req.arm))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "bad_lead", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.api.setup_prepare", exc)
        raise HTTPException(status_code=500, detail={"code": "setup_prepare_failed",
                                                     "message": f"{type(exc).__name__}: {exc}"}) from exc


@router.post("/api/assistant/setup/complete")
def assistant_setup_complete(req: SetupCompleteIn) -> dict:
    """接入指令里的工作台在完成扫码/登录后回调本接口；验证通过即自动启用总管。"""
    try:
        return setup_wizard.complete(req.lead, req.nonce, req.note or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "bad_lead", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.api.setup_complete", exc)
        raise HTTPException(status_code=500, detail={"code": "setup_complete_failed",
                                                     "message": f"{type(exc).__name__}: {exc}"}) from exc


@router.get("/api/assistant/status")
def assistant_status(session_id: str = "", quiet: bool = False) -> dict:
    st = lead.status(session_id)
    st["pending_approvals"] = hub_bridge.list_pending_approvals()
    # K323：最近任务状态气泡（只读 tasks：状态 + 工作台昵称 + 耗时，不编造成本）
    # K680：quiet=1（窗口隐藏/共享屏幕/演示）时全部气泡 tier=quiet；默认附四阈值分级
    st["bubbles"] = hub_bridge.recent_task_bubbles(6, silent=bool(quiet))
    st["platform_nicknames"] = nicknames.public_map()
    return st


@router.get("/api/assistant/models")
def assistant_models(platform: str = "", refresh: bool = False) -> dict:
    """K313：实时列出各工作台可用模型/推理强度（带 5 分钟缓存），供前端/调试查询。"""
    try:
        res = hub_bridge.model_catalog(platform, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "bad_platform", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail={
            "code": "model_catalog_failed", "message": f"{type(exc).__name__}: {exc}"}) from exc
    res["lead"] = {"name": lead.lead_name(), "model": lead.lead_model(), "effort": lead.lead_effort()}
    res["configured"] = lead.platform_model_defaults()
    return res


@router.get("/api/assistant/approvals")
def assistant_approvals() -> dict:
    return {"approvals": hub_bridge.list_pending_approvals()}


@router.post("/api/assistant/approvals/{task_id}")
def assistant_decide_approval(task_id: str, req: ApprovalIn) -> dict:
    try:
        return hub_bridge.decide_approval(task_id, req.decision, req.note or "")
    except hub_bridge.ApprovalError as exc:
        status = 404 if exc.code == "task_not_found" else 409 if exc.code in (
            "not_waiting_approval", "bad_decision", "missing_task_id") else 500
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail={"code": "internal_error", "message": str(exc)}) from exc


@router.post("/api/assistant/upload")
async def assistant_upload(file: UploadFile = File(...)) -> dict:
    """K314：把桌宠窗口选择的文件复制到受管上传目录，返回绝对路径交给总管。"""
    name = _safe_upload_name(file.filename or "file")
    day = time.strftime("%Y%m%d")
    dest_dir = upload_root() / day
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"上传目录不可写：{type(exc).__name__}: {exc}") from exc
    dest = dest_dir / f"{uuid.uuid4().hex[:10]}_{name}"
    written = 0
    done = False
    try:
        try:
            with open(dest, "wb") as out:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > UPLOAD_MAX_BYTES:
                        raise HTTPException(status_code=413, detail="单个附件不能超过 100MB")
                    out.write(chunk)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"保存附件失败：{type(exc).__name__}") from exc
        if written <= 0:
            raise HTTPException(status_code=400, detail="附件是空文件")
        done = True
        return {"ok": True, "file": {"name": name, "path": str(dest.resolve()), "size": written}}
    finally:
        # 包括客户端中途断开导致的 CancelledError：只要没完整成功，半截文件必须删掉。
        if not done:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            await file.close()
        except Exception:  # noqa: BLE001
            pass


@router.get("/api/assistant/artifacts")
def assistant_recent_artifacts(limit: int = 20) -> dict:
    """最近产物列表（刷新窗口后也能找回产出文件卡片）。"""
    try:
        rows = hub_bridge.recent_artifacts(limit)
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.api.recent_artifacts", exc)
        rows = []
    return {"artifacts": [_artifact_payload(a) for a in rows]}


@router.get("/api/assistant/tasks/{task_id}/artifacts")
def assistant_task_artifacts(task_id: str) -> dict:
    try:
        rows = hub_bridge.list_task_artifacts(task_id)
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.api.task_artifacts", exc)
        rows = []
    return {"task_id": task_id, "artifacts": [_artifact_payload(a) for a in rows]}


def _artifact_or_404(artifact_id: str) -> tuple[dict, Path]:
    art = hub_bridge.get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="产物不存在")
    p = Path(str(art.get("path") or ""))
    if not p.is_file():
        raise HTTPException(status_code=404, detail="产物文件已不存在或已移动")
    return art, p


@router.get("/api/assistant/artifacts/{artifact_id}/download")
def assistant_artifact_download(artifact_id: str):
    art, p = _artifact_or_404(artifact_id)
    return FileResponse(str(p), filename=art.get("title") or p.name)


@router.post("/api/assistant/artifacts/{artifact_id}/open")
def assistant_artifact_open(artifact_id: str) -> dict:
    art, p = _artifact_or_404(artifact_id)
    try:
        _reveal_in_explorer(p)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"打开文件位置失败：{type(exc).__name__}") from exc
    return {"ok": True, "artifact_id": artifact_id, "path": str(p)}


def _sse(payload: dict, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return prefix + "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _replay_start_id(request: Request) -> int | None:
    """断线重放起点：?after=<id> 优先，其次标准 SSE Last-Event-ID 头。"""
    raw = request.query_params.get("after")
    if raw is None or str(raw).strip() == "":
        raw = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = int(str(raw).strip())
    except Exception:
        return None
    return val if val >= 0 else None


def _resolve_start_id(replay_from: int | None, latest_event_id: int) -> int:
    """重放起点兜底：旧 ID 大于当前库最大 ID（Hub 库重建/清空）时收敛到当前最大，避免永久等不到 >旧ID 的事件。"""
    latest = max(0, int(latest_event_id or 0))
    if replay_from is None:
        return latest
    return min(max(0, int(replay_from)), latest)


@router.get("/api/assistant/events")
async def assistant_events(request: Request):
    replay_from = _replay_start_id(request)
    default_start = await asyncio.to_thread(hub_bridge.max_event_id)
    start_id = _resolve_start_id(replay_from, default_start)

    async def _gen():
        nonlocal start_id, default_start
        _quiet = str(request.query_params.get("quiet") or "").strip().lower() in ("1", "true", "yes", "on")
        async def _hello():
            return {
                "type": "hello",
                "enabled": lead.is_enabled(),
                "lead": lead.lead_name(),
                "lead_nickname": nicknames.lead_nickname(lead.lead_name()),
                "lead_label": nicknames.lead_label(lead.lead_name()),
                "lead_model": lead.lead_model(),
                "lead_effort": lead.lead_effort(),
                "platform_models": lead.platform_model_defaults(),
                "available": lead.check_available(),
                "hub_db": str(lead.hub_db_path()),
                "approvals": await asyncio.to_thread(hub_bridge.list_pending_approvals),
                "bubbles": await asyncio.to_thread(hub_bridge.recent_task_bubbles, 6, silent=_quiet),
                "nicknames": nicknames.public_map(),
                "replayed_from": replay_from,
            }
        yield _sse(await _hello())
        last_ping = time.time()
        while True:
            if await request.is_disconnected():
                break
            rows = await asyncio.to_thread(hub_bridge.fetch_events_after, start_id, 100)
            for row in rows:
                eid = int(row.get("event_id") or 0)
                start_id = max(start_id, eid)
                yield _sse(row, eid if eid > 0 else None)
            if time.time() - last_ping >= 12:
                yield ": ping\n\n"
                last_ping = time.time()
            await asyncio.sleep(0.7)

    return StreamingResponse(
        _gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )