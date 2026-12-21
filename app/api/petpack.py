"""DeskPet 本地素材包 API（2026-12-03）。

只做本机文件夹扫描/导入/激活，不联网下载、不内置第三方素材。
"""
from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..core import petpack
from ..core.http_limits import read_upload_limited

router = APIRouter(prefix="/api/petpack", tags=["petpack"])

# K631：单文件上限与 core.add_animations 保持一致
MAX_ANIM_FILE_BYTES = 60 * 1024 * 1024


class PathBody(BaseModel):
    path: str = Field("", max_length=4096)
    name: str = Field("", max_length=80)


class IdBody(BaseModel):
    id: str = Field("", max_length=80)


class AnimFilesBody(BaseModel):
    files: list[str] = Field(default_factory=list)


class BindingsBody(BaseModel):
    bindings: dict[str, str] = Field(default_factory=dict)


def _err(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@router.get("")
def get_petpack():
    active = petpack.get_active()
    return {
        "ok": True,
        "active": active.public() if active else None,
        "system": {
            "id": "system",
            "name": "小桌（系统形象）",
            "cover": "",
            "note": "没有导入素材包时，使用系统自带的四表情形象。",
        },
    }


@router.get("/list")
def list_petpacks():
    return {"ok": True, "items": [p.public() for p in petpack.list_packs()]}


@router.post("/scan")
def scan_petpack(body: PathBody):
    try:
        manifest, warnings, path = petpack.scan_pack(body.path, body.name or None)
        return {"ok": True, "manifest": manifest, "warnings": warnings, "path": path}
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/import")
def import_petpack(body: PathBody):
    try:
        p = petpack.import_pack(body.path, body.name or None)
        return {"ok": True, "pack": p.public()}
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/activate")
def activate_petpack(body: IdBody):
    try:
        if body.id in ("", "system"):
            petpack.reset_active()
            return {"ok": True, "active": None}
        petpack.set_active(body.id)
        p = petpack.get_active()
        return {"ok": True, "active": p.public() if p else None}
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/reset")
def reset_petpack():
    petpack.reset_active()
    return {"ok": True, "active": None}


@router.delete("/{pack_id}")
def delete_petpack(pack_id: str):
    """删掉一个已导入的形象包（2026-12-05）。删正在用的那个，会同时退回系统形象。"""
    try:
        petpack.delete_pack(pack_id)
        return {"ok": True, "active": petpack.get_active().public() if petpack.get_active() else None}
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.get("/{pack_id}/animations")
def get_pack_animations(pack_id: str):
    """形象里的全部动作（动作管理面板）。"""
    try:
        return petpack.list_animations(pack_id)
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/{pack_id}/bindings")
def save_pack_bindings(pack_id: str, body: BindingsBody):
    """保存点击触发绑定：头/身/尾/双击各播哪段动作。"""
    try:
        return petpack.save_bindings(pack_id, body.bindings)
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/{pack_id}/animations/delete")
def delete_pack_animations(pack_id: str, body: AnimFilesBody):
    """删掉选中的动作；至少留一段，状态会一起修好。"""
    try:
        return petpack.delete_animations(pack_id, body.files)
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)


@router.post("/{pack_id}/animations/add")
async def add_pack_animations(pack_id: str, files: list[UploadFile] | None = File(None)):
    """往里加动作/图片（webm/mp4/gif/png/jpg/webp），加完立刻参与轮播。

    K631：限制文件数、单文件 60MB、单次总大小；分块读取并在所有出口关闭上传文件。
    """
    flist = list(files or [])
    try:
        if len(flist) > petpack.MAX_FILES:
            raise petpack.PetPackError(f"一次最多加 {petpack.MAX_FILES} 个文件。")
        payload: list[tuple[str, bytes]] = []
        total = 0
        for f in flist:
            name = f.filename or "anim"
            try:
                data = await read_upload_limited(f, MAX_ANIM_FILE_BYTES, name)
            except ValueError as exc:
                raise petpack.PetPackError(str(exc))
            total += len(data)
            if total > petpack.MAX_BYTES:
                raise petpack.PetPackError(
                    f"这次上传总大小超过上限（{petpack.MAX_BYTES // (1024 * 1024)}MB），分批再加。"
                )
            payload.append((name, data))
        return petpack.add_animations(pack_id, payload)
    except petpack.PetPackError as e:
        raise _err(e)
    except Exception as e:
        raise _err(e)
    finally:
        for f in flist:
            try:
                await f.close()
            except Exception:  # noqa: BLE001
                pass
