"""字体设置与自定义字体上传（2026-12-02 用户要求）。

- 内置几种手写字体，前端按 id 换 family；
- 用户可上传 ttf/otf/woff/woff2，文件只落本机 data/fonts，不上云；
- 上传后由 /customfonts 静态目录给浏览器加载，不经过模型、不执行字体里的任何脚本。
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

from fastapi import APIRouter, File, HTTPException, UploadFile

from .. import settings_store
from ..config import config

router = APIRouter()

# 字体文件放 data/fonts；索引放 data/fonts_index.json（避免 index.json 被静态目录直接读到）
FONT_DIR = config.data_dir / "fonts"
INDEX_FILE = config.data_dir / "fonts_index.json"
MAX_BYTES = 30 * 1024 * 1024
FORMATS = ("ttf", "otf", "woff", "woff2")
_LOCK = threading.Lock()
_ID_RE = re.compile(r"^custom_[0-9a-f]{8}$")
_REF_KEYS = ("font.postcard", "font.diary", "font.chat", "font.moments")

# Windows 的 mimetypes 有时不认字体扩展，浏览器会收到 octet-stream；显式补上
for _ext, _mime in (
    (".woff2", "font/woff2"),
    (".woff", "font/woff"),
    (".ttf", "font/ttf"),
    (".otf", "font/otf"),
):
    mimetypes.add_type(_mime, _ext)

# 内置字体：family 是 CSS 里 @font-face 的名字；前端统一拼 fallback。
BUILTINS = [
    {"id": "zmx", "label": "细笔行书（Zhi Mang Xing）", "family": "Zhi Mang Xing",
     "builtin": True, "hint": "字细、连笔多，像随手写的"},
    {"id": "msz", "label": "粗笔手写（Ma Shan Zheng）", "family": "Ma Shan Zheng",
     "builtin": True, "hint": "笔画粗、墨色重，适合明信片"},
    {"id": "wenkai", "label": "文楷（LXGW WenKai）", "family": "WenKai",
     "builtin": True, "hint": "工整清楚，长文不费眼"},
    {"id": "kaiti", "label": "楷体（系统自带）", "family": "KaiTi",
     "builtin": True, "hint": "不额外下载，最稳"},
]


def ensure_dir() -> None:
    FONT_DIR.mkdir(parents=True, exist_ok=True)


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
    """按文件头判断字体格式；不信任扩展名。"""
    if head[:4] == b"wOF2":
        return "woff2"
    if head[:4] == b"wOFF":
        return "woff"
    if head[:4] == b"OTTO":
        return "otf"
    if head[:4] in (b"\x00\x01\x00\x00", b"true", b"typ1"):
        return "ttf"
    if head[:4] == b"ttcf":
        return "ttc"
    return None


def _public(row: dict) -> dict:
    ext = str(row.get("ext") or "")
    return {
        "id": row.get("id"),
        "label": row.get("label") or "我的字体",
        "family": row.get("family"),
        "builtin": False,
        "url": f"/customfonts/{row.get('id')}.{ext}",
        "format": ext,
        "size": row.get("size", 0),
        "added": row.get("added", ""),
    }


def _row_path(row: dict | None) -> Path | None:
    if not row:
        return None
    fid = str(row.get("id") or "")
    ext = str(row.get("ext") or "")
    if not _ID_RE.match(fid) or ext not in FORMATS:
        return None
    return FONT_DIR / f"{fid}.{ext}"


def _row_ok(row: dict | None) -> bool:
    p = _row_path(row)
    try:
        return bool(p and p.is_file())
    except OSError:
        return False


def _clean_rows(rows: list[dict] | None = None) -> list[dict]:
    rows = _load_index() if rows is None else rows
    return [r for r in rows if isinstance(r, dict) and _row_ok(r)]


def _clean_label(name: str) -> str:
    name = Path(name or "我的字体").stem
    name = re.sub(r"[\r\n\t]+", " ", name).strip()
    name = re.sub(r"[\x00-\x1f]", "", name)
    return (name[:40] or "我的字体")


def catalog_payload() -> dict:
    rows = _clean_rows()
    custom = [_public(r) for r in rows]
    return {
        "ok": True,
        "fonts": list(BUILTINS) + custom,
        "builtin": BUILTINS,
        "custom": custom,
        "values": {k: settings_store.get(k, "") for k in _REF_KEYS},
        "limits": {
            "max_mb": int(MAX_BYTES / 1024 / 1024),
            "formats": list(FORMATS),
            "dir": str(FONT_DIR),
        },
    }


@router.get("/api/fonts")
def list_fonts() -> dict:
    ensure_dir()
    return catalog_payload()


@router.post("/api/fonts/upload")
async def upload_font(file: UploadFile = File(...)) -> dict:
    try:
        data = await file.read(MAX_BYTES + 1)
    finally:
        await file.close()
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的，换一个字体文件试试。")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"字体文件超过 {MAX_BYTES // 1024 // 1024}MB，先压成 woff2 再传。")
    ext = _sniff(data[:16])
    if ext == "ttc":
        raise HTTPException(status_code=400, detail="暂不支持 .ttc 字体集合，请在字体工具里导出单个 ttf/otf 再传。")
    if ext not in FORMATS:
        raise HTTPException(status_code=400, detail="只认 .ttf / .otf / .woff / .woff2，这个文件头不像字体。")

    sha = hashlib.sha256(data).hexdigest()
    with _LOCK:
        # 索引里文件已丢失的残留记录不算重复
        rows = _clean_rows(_load_index())
        for r in rows:
            if r.get("sha256") == sha:
                _save_index(rows)
                return {"ok": True, "duplicate": True, "font": _public(r),
                        "fonts": list(BUILTINS) + [_public(x) for x in rows],
                        "message": "这个字体已经传过了，直接在上面选它。"}
        fid = "custom_" + uuid.uuid4().hex[:8]
        while (FONT_DIR / f"{fid}.{ext}").exists():
            fid = "custom_" + uuid.uuid4().hex[:8]
        ensure_dir()
        tmp = FONT_DIR / f".{fid}.uploading"
        target = FONT_DIR / f"{fid}.{ext}"
        tmp.write_bytes(data)
        os.replace(tmp, target)
        row = {
            "id": fid,
            "label": _clean_label(file.filename or "我的字体"),
            "family": f"DeskFont_{fid}",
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
            raise HTTPException(status_code=500, detail=f"保存字体索引失败：{type(exc).__name__}") from exc
    return {"ok": True, "font": _public(row), "fonts": catalog_payload()["fonts"],
            "message": f"已上传「{row['label']}」，在上面下拉里选它就能用。"}


@router.delete("/api/fonts/{font_id}")
def delete_font(font_id: str) -> dict:
    if not _ID_RE.match(font_id):
        raise HTTPException(status_code=400, detail="只能删自己上传的字体。")
    with _LOCK:
        rows = _load_index()
        row = next((r for r in rows if r.get("id") == font_id), None)
        if row is None:
            raise HTTPException(status_code=404, detail="这个字体不在库里，可能已经删过。")
        # 顺序：先清设置引用 → 再原子写新索引 → 最后删文件，避免指向已删字体或残留坏索引
        cur = settings_store.load()
        patch = {k: "" for k in _REF_KEYS if cur.get(k) == font_id}
        if patch:
            settings_store.save(patch)
        _save_index([r for r in rows if r.get("id") != font_id])
        p = _row_path(row)
        if p:
            p.unlink(missing_ok=True)
    # K630：不能返回 settings_store.load() 全量设置——里面包含语音/通道等 secret 字段，
    # 删个字体不该把 API Key 一起回给前端；只回字体引用键。
    return {"ok": True, "values": {k: settings_store.get(k, "") for k in _REF_KEYS},
            "fonts": catalog_payload()["fonts"]}
