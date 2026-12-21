"""页面背景设置与自定义图片上传（2026-12-02 用户要求）。

两个位置：聊天窗口、朋友圈。图片只落本机 data/backgrounds，不上云；
显示时由前端按窗口大小 cover，不拉伸。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import settings_store
from ..config import config

router = APIRouter()

BG_DIR = config.data_dir / "backgrounds"
INDEX_FILE = config.data_dir / "backgrounds_index.json"
MAX_BYTES = 15 * 1024 * 1024
FORMATS = ("jpg", "png", "webp")
SLOTS = (
    ("chat", "background.chat", "聊天窗口背景"),
    ("moments", "background.moments", "朋友圈背景"),
)
_REF_KEYS = tuple(item[1] for item in SLOTS)
_LOCK = threading.Lock()
_ID_RE = re.compile(r"^bg_[0-9a-f]{8}$")

for _ext, _mime in (
    (".jpg", "image/jpeg"),
    (".jpeg", "image/jpeg"),
    (".png", "image/png"),
    (".webp", "image/webp"),
):
    mimetypes.add_type(_mime, _ext)


def ensure_dir() -> None:
    BG_DIR.mkdir(parents=True, exist_ok=True)


def _load_index() -> list[dict]:
    try:
        if not INDEX_FILE.exists():
            return []
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_index(rows: list[dict]) -> None:
    ensure_dir()
    tmp = INDEX_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, INDEX_FILE)


def _sniff(head: bytes) -> str | None:
    """按文件头判断图片格式；不信任扩展名。"""
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def _clean_label(name: str) -> str:
    name = Path(name or "背景图").stem
    name = re.sub(r"[\r\n\t]+", " ", name).strip()
    name = re.sub(r"[\x00-\x1f]", "", name)
    return name[:40] or "背景图"


def _url(row: dict | None) -> str:
    if not row:
        return ""
    return f"/backgrounds/{row.get('id')}.{row.get('ext')}"


def _public(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "label": row.get("label") or "背景图",
        "url": _url(row),
        "format": row.get("ext"),
        "size": row.get("size", 0),
        "added": row.get("added", ""),
    }


def _row_path(row: dict | None) -> Path | None:
    if not row:
        return None
    rid = str(row.get("id") or "")
    ext = str(row.get("ext") or "")
    if not _ID_RE.match(rid) or ext not in FORMATS:
        return None
    return BG_DIR / f"{rid}.{ext}"


def _row_ok(row: dict | None) -> bool:
    p = _row_path(row)
    try:
        return bool(p and p.is_file())
    except OSError:
        return False


def _clean_rows(rows: list[dict] | None = None) -> list[dict]:
    rows = _load_index() if rows is None else rows
    return [r for r in rows if isinstance(r, dict) and _row_ok(r)]


def _rows_by_id() -> dict:
    return {str(r.get("id")): r for r in _clean_rows()}


def _slots_payload() -> list[dict]:
    rows = _rows_by_id()
    out = []
    for slot, key, label in SLOTS:
        fid = str(settings_store.get(key, "") or "")
        row = rows.get(fid)
        out.append({
            "slot": slot,
            "key": key,
            "label": label,
            "id": fid,
            "url": _url(row) if row else "",
            "missing": bool(fid and not row),
        })
    return out


def catalog_payload() -> dict:
    ensure_dir()
    rows = _clean_rows()
    custom = [_public(r) for r in rows]
    slots = _slots_payload()
    return {
        "ok": True,
        "backgrounds": custom,
        "slots": slots,
        "urls": {item["key"]: item["url"] for item in slots},
        "values": {k: settings_store.get(k, "") for k in _REF_KEYS},
        "limits": {
            "max_mb": int(MAX_BYTES / 1024 / 1024),
            "formats": list(FORMATS),
            "dir": str(BG_DIR),
        },
    }


def _remove_unused(bg_id: str) -> None:
    """如果这张图已经不被任何位置引用，就把索引和文件一起清掉。"""
    if not bg_id:
        return
    with _LOCK:
        # 锁内再确认一次引用，避免与刚绑定这张图的并发上传打架
        if any(settings_store.get(k, "") == bg_id for k in _REF_KEYS):
            return
        rows = _load_index()
        row = next((r for r in rows if r.get("id") == bg_id), None)
        if not row:
            return
        # 先保存新索引再删文件：索引写失败时文件还在，最多少一份孤儿文件，不会留坏记录
        _save_index([r for r in rows if r.get("id") != bg_id])
        p = _row_path(row)
        if p:
            p.unlink(missing_ok=True)


@router.get("/api/backgrounds")
def list_backgrounds() -> dict:
    return catalog_payload()


@router.post("/api/backgrounds/upload")
async def upload_background(file: UploadFile = File(...), slot: str = Form(...)) -> dict:
    key = next((item[1] for item in SLOTS if item[0] == slot), "")
    if not key:
        raise HTTPException(status_code=400, detail="只能设置聊天窗口或朋友圈的背景。")
    try:
        data = await file.read(MAX_BYTES + 1)
    finally:
        await file.close()
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的，换一张图片试试。")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"图片超过 {MAX_BYTES // 1024 // 1024}MB，先压小一点再传。")
    ext = _sniff(data[:16])
    if not ext:
        raise HTTPException(status_code=400, detail="只认 JPG / PNG / WebP 图片，这个文件头不像图片。")

    sha = hashlib.sha256(data).hexdigest()
    with _LOCK:
        # 索引里文件已丢失的残留记录不能算重复，顺手清掉
        rows = _clean_rows(_load_index())
        old_id = str(settings_store.get(key, "") or "")
        row = next((r for r in rows if r.get("sha256") == sha), None)
        duplicate = row is not None
        if row is None:
            fid = "bg_" + uuid.uuid4().hex[:8]
            while (BG_DIR / f"{fid}.{ext}").exists():
                fid = "bg_" + uuid.uuid4().hex[:8]
            ensure_dir()
            target = BG_DIR / f"{fid}.{ext}"
            tmp = BG_DIR / f".{fid}.uploading"
            tmp.write_bytes(data)
            os.replace(tmp, target)
            row = {
                "id": fid,
                "label": _clean_label(file.filename or "背景图"),
                "ext": ext,
                "size": len(data),
                "sha256": sha,
                "added": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            rows.append(row)
            try:
                _save_index(rows)
            except Exception as exc:
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=500, detail=f"保存背景索引失败：{type(exc).__name__}") from exc
        fid = str(row["id"])

    settings_store.save({key: fid})
    if old_id and old_id != fid:
        _remove_unused(old_id)
    return {
        "ok": True,
        "duplicate": duplicate,
        "background": _public(row),
        "values": {k: settings_store.get(k, "") for k in _REF_KEYS},
        "message": "这张图已经用过，直接给你换上了。" if duplicate else "背景换好了。",
        **catalog_payload(),
    }


@router.delete("/api/backgrounds/{bg_id}")
def delete_background(bg_id: str) -> dict:
    if not _ID_RE.match(bg_id):
        raise HTTPException(status_code=400, detail="只能删自己上传的背景图。")
    with _LOCK:
        rows = _load_index()
        row = next((r for r in rows if r.get("id") == bg_id), None)
        if row is None:
            raise HTTPException(status_code=404, detail="这张背景不在库里，可能已经删过。")
        # 顺序：先清设置引用 → 再原子写新索引 → 最后删文件。
        # 任何一步失败都不会出现「设置还指着已删文件」或「索引留着坏记录」。
        patch = {k: "" for k in _REF_KEYS if settings_store.get(k, "") == bg_id}
        if patch:
            settings_store.save(patch)
        _save_index([r for r in rows if r.get("id") != bg_id])
        p = _row_path(row)
        if p:
            p.unlink(missing_ok=True)
    return {"ok": True, "values": {k: settings_store.get(k, "") for k in _REF_KEYS}, **catalog_payload()}
