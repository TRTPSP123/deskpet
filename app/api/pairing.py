# -*- coding: utf-8 -*-
"""手机配对接口。

- `POST /api/pair/code`    只在电脑本机可调，生成 6 位码（2 分钟有效、错 5 次作废）
- `POST /api/pair/claim`   手机端用码换令牌（返回 token，同时 Set-Cookie）
- `GET  /api/pair/state`   电脑上看：现在开了强制配对吗、有几台设备、当前地址
- `POST /api/pair/require` 打开/关闭"必须配对才能连"
- `POST /api/pair/devices/{id}/revoke` 踢掉某台设备
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..core import pairing
from ..tools import qr as _qr

router = APIRouter(prefix="/api/pair", tags=["pair"])


class ClaimIn(BaseModel):
    code: str
    name: str = "手机"


class RequireIn(BaseModel):
    on: bool


def _client(request: Request) -> str:
    return request.client.host if request.client else ""


@router.post("/code")
def make_code(request: Request) -> dict:
    if not pairing.is_local_request(_client(request), request.headers):
        raise HTTPException(status_code=403, detail="配对码只能在电脑上生成")
    data = pairing.new_code()
    data["require_token"] = pairing.require_token()
    return data


@router.post("/claim")
def claim(body: ClaimIn, request: Request) -> JSONResponse:
    got = pairing.claim_ex(body.code, body.name, _client(request))
    if not got.get("ok"):
        # 失败原因原样带给前端：码不对/过期/次数用尽，三种要做的动作不一样
        raise HTTPException(status_code=400, detail=got.get("message") or "配对失败")
    resp = JSONResponse({"ok": True, "device_id": got["device_id"], "name": got["name"], "token": got["token"]})
    # cookie 是为了让前端一行都不用改：之后的请求浏览器自动带上
    resp.set_cookie(
        pairing.TOKEN_COOKIE,
        got["token"],
        max_age=3600 * 24 * 365,
        httponly=False,      # 前端要能读出来存进 localStorage（PWA 场景）
        samesite="lax",
    )
    return resp


@router.get("/state")
def state(request: Request) -> dict:
    local = pairing.is_local_request(_client(request), request.headers)
    devices = pairing.list_devices() if local else []
    return {
        "local": local,
        "require_token": pairing.require_token(),
        "paired": len([d for d in devices if not d["revoked"]]),
        "devices": devices if local else [],
    }


@router.post("/require")
def set_require(body: RequireIn, request: Request) -> dict:
    if not pairing.is_local_request(_client(request), request.headers):
        raise HTTPException(status_code=403, detail="开关只能在电脑上改")
    pairing.set_require_token(body.on)
    return {"ok": True, "require_token": pairing.require_token()}


@router.post("/devices/{device_id}/revoke")
def revoke_device(device_id: str, request: Request) -> dict:
    if not pairing.is_local_request(_client(request), request.headers):
        raise HTTPException(status_code=403, detail="只能在电脑上踢设备")
    return {"ok": pairing.revoke(device_id)}


@router.get("/qr")
def qr(u: str = Query(..., max_length=300), s: int = Query(190, ge=80, le=600)) -> Response:
    """把地址画成二维码（纯标准库，零第三方依赖）。

    这条路由以前坏过很多次，每次都是同一个原因：`import segno`——
    而 segno 从来没被打进 PyInstaller 的包，装了新版本就 500，配对页二维码变破图。
    更坑的是上一版把注释改成了"已改用 app.tools.qr"，函数体却还是 segno，
    所以看起来修过、过几个版本又会"复发"。

    现在真换成 vendored 的 app/tools/qr.py（Nayuki 实现，MIT，纯标准库）：
    它是项目源码，被静态 import，PyInstaller 一定收集得到，不可能再漏。
    地址是局域网 IP，绝不发第三方二维码服务。
    """
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(u or "")):
        raise HTTPException(status_code=400, detail="二维码地址里不能有换行或控制字符")
    try:
        svg = _qr.svg_for(u, size_px=s)
    except Exception as exc:  # 内容太长、编码失败等，原样告诉前端
        raise HTTPException(status_code=500, detail="二维码生成失败：%s" % exc)
    resp = Response(content=svg, media_type="image/svg+xml")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-QR-Target"] = u
    return resp

