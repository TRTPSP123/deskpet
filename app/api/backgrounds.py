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
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import db, settings_store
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

# K669：没传自定义背景时按 pet.gender 用内置的男女两张背景（就是聊天空态那两张插画），
# 每个页面读同一套 effective，不再这里白底、那里紫渐变、那里空态图换着来。
DEFAULT_BACKGROUNDS = {
    "male": "/img/empty-chat.png",
    "female": "/img/empty-chat-f.webp",
}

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


def current_gender() -> str:
    g = str(settings_store.get("pet.gender", "male") or "male").strip().lower()
    return "female" if g == "female" else "male"


def default_background(gender: str | None = None) -> str:
    g = gender if gender in DEFAULT_BACKGROUNDS else current_gender()
    return DEFAULT_BACKGROUNDS[g]


def effective_payload(slots: list[dict] | None = None, gender: str | None = None) -> dict:
    """全站统一的背景口径（K669）。

    优先级：本页单独上传的图 → 另一页上传的图（一张图全站生效）→ 按性别取内置背景。
    """
    g = gender if gender in DEFAULT_BACKGROUNDS else current_gender()
    slots = _slots_payload() if slots is None else slots
    uploads = {item["key"]: (item.get("url") or "") for item in slots}
    keys = [item[1] for item in SLOTS]
    default = DEFAULT_BACKGROUNDS[g]
    effective: dict[str, str] = {}
    sources: dict[str, str] = {}
    for slot, key, _label in SLOTS:
        own = uploads.get(key) or ""
        other = ""
        for k in keys:
            if k != key and uploads.get(k):
                other = uploads[k]
                break
        if own:
            effective[key] = own
            sources[key] = "upload"
        elif other:
            effective[key] = other
            sources[key] = "shared_upload"
        else:
            effective[key] = default
            sources[key] = "default"
    return {
        "gender": g,
        "default_url": default,
        "defaults": dict(DEFAULT_BACKGROUNDS),
        "uploads": uploads,
        "effective": effective,
        "sources": sources,
    }


def catalog_payload() -> dict:
    ensure_dir()
    rows = _clean_rows()
    custom = [_public(r) for r in rows]
    slots = _slots_payload()
    eff = effective_payload(slots=slots)
    return {
        "ok": True,
        "backgrounds": custom,
        "slots": slots,
        "urls": {item["key"]: item["url"] for item in slots},
        "values": {k: settings_store.get(k, "") for k in _REF_KEYS},
        "gender": eff["gender"],
        "default_url": eff["default_url"],
        "defaults": eff["defaults"],
        "uploads": eff["uploads"],
        "effective": eff["effective"],
        "sources": eff["sources"],
        "limits": {
            "max_mb": int(MAX_BYTES / 1024 / 1024),
            "formats": list(FORMATS),
            "dir": str(BG_DIR),
        },
    }


def _role_db_paths() -> list[Path]:
    """K670：所有角色各自的库（默认角色=根库，其它角色=data/characters/<id>/deskpet.db）。

    背景引用（background.chat / background.moments）现在是角色级设置，存在各自库里；
    但图片文件仍共用一个本机素材库，所以清理/删除前必须把每个角色的引用都查一遍，
    别把另一个角色还在用的图删掉。
    """
    out: list[Path] = []
    try:
        root = Path(db.root_db_path())
        out.append(root)
    except Exception:
        pass
    try:
        from ..core import characters

        reg = characters.ensure()
        for it in reg.get("items") or []:
            cid = str(it.get("id") or "")
            if not cid or cid == characters.DEFAULT_ID:
                continue
            try:
                p = Path(characters.paths_for(cid)["db_path"])
            except Exception:
                continue
            if p not in out:
                out.append(p)
    except Exception:
        pass
    return out


def _read_refs_from_db(path: Path) -> dict[str, str]:
    try:
        if not Path(path).exists():
            return {}
        conn = sqlite3.connect(str(path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE key IN (?, ?)", _REF_KEYS
            ).fetchall()
            return {str(r["key"]): ("" if r["value"] is None else str(r["value"])) for r in rows}
        finally:
            conn.close()
    except Exception:
        return {}


def _any_role_refs(bg_id: str) -> bool:
    for p in _role_db_paths():
        if bg_id in _read_refs_from_db(p).values():
            return True
    return False


def _clear_refs_everywhere(bg_id: str) -> int:
    """删除素材库里的图之前，把每个角色库里指向它的引用清空，避免留下断链。"""
    cleared = 0
    with db._lock:
        for p in _role_db_paths():
            if not Path(p).exists():
                continue
            try:
                conn = sqlite3.connect(str(p), timeout=5.0)
                try:
                    conn.execute("PRAGMA busy_timeout=5000;")
                    cur = conn.execute(
                        "UPDATE settings SET value='' WHERE key IN (?, ?) AND value=?",
                        (*_REF_KEYS, bg_id),
                    )
                    conn.commit()
                    cleared += max(0, cur.rowcount)
                finally:
                    conn.close()
            except Exception:
                continue
    return cleared


def _remove_unused(bg_id: str) -> None:
    """如果这张图已经不被任何角色引用，就把索引和文件一起清掉。"""
    if not bg_id:
        return
    with _LOCK:
        # 锁内再确认一次引用，避免与刚绑定这张图的并发上传打架
        if _any_role_refs(bg_id):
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
        # 顺序：先清所有角色对它的设置引用 → 再原子写新索引 → 最后删文件。
        # 任何一步失败都不会出现「设置还指着已删文件」或「索引留着坏记录」。
        _clear_refs_everywhere(bg_id)
        _save_index([r for r in rows if r.get("id") != bg_id])
        p = _row_path(row)
        if p:
            p.unlink(missing_ok=True)
    return {"ok": True, "values": {k: settings_store.get(k, "") for k in _REF_KEYS}, **catalog_payload()}
