"""人格卡版本链接口（台账 #43）。"""
from __future__ import annotations

from fastapi import APIRouter

from ..core import persona_core, persona_version

router = APIRouter()


@router.get("/api/persona/core")
def get_core():
    d = persona_core.ensure()
    return {"ok": True, "core": {k: d.get(k) for k in
            ("version", "base", "base_text", "reveal", "fears", "likes", "cares", "created_at")}}


@router.get("/api/persona/versions")
def list_versions(limit: int = 50):
    return {"ok": True, "items": persona_version.versions(limit)}


_ALLOWED = {"base": 32, "base_text": 200, "reveal": 1}
_LIST_FIELDS = {"fears": 8, "likes": 8, "cares": 6}
_ITEM_MAX = 60


def _clean_patch(patch: dict) -> tuple[dict, str]:
    """只收认识的字段，value 不许清空/超长。返回 (干净patch, 错误信息)。"""
    clean: dict = {}
    for k, v in (patch or {}).items():
        if k in _ALLOWED:
            if k == "reveal":
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    return {}, "reveal 要是 0~1 的小数"
                if not (0.0 <= f <= 1.0):
                    return {}, "reveal 要在 0~1 之间"
                clean[k] = f
                continue
            text = str(v or "").strip()
            if not text:
                # 底色/底色说明不许被清空——清空了人设就散了
                return {}, f"{k} 不能为空"
            if len(text) > _ALLOWED[k]:
                return {}, f"{k} 太长（最多 {_ALLOWED[k]} 字）"
            # base 是枚举键，只允许字母数字下划线；base_text 才是自由文本
            if k == "base" and not text.replace("_", "").replace("-", "").isalnum():
                return {}, "base 只允许字母数字、下划线和短横线"
            clean[k] = text
        elif k in _LIST_FIELDS:
            items = v if isinstance(v, list) else [v]
            items = [str(x or "").strip() for x in items]
            items = [x for x in items if x]
            if len(items) > _LIST_FIELDS[k]:
                return {}, f"{k} 最多 {_LIST_FIELDS[k]} 条"
            for x in items:
                if len(x) > _ITEM_MAX:
                    return {}, f"{k} 里单条太长（最多 {_ITEM_MAX} 字）"
            clean[k] = items
        else:
            return {}, f"不认识的字段：{k}"
    if not clean:
        return {}, "空的改动"
    return clean, ""


@router.post("/api/persona/update")
def update(payload: dict):
    raw = payload.get("patch") or {}
    reason = str(payload.get("reason") or "手动调整")[:120]
    if not isinstance(raw, dict):
        return {"ok": False, "error": "patch 要是对象"}
    patch, err = _clean_patch(raw)
    if err:
        return {"ok": False, "error": err}
    d = persona_version.save_patch(patch, reason)
    return {"ok": True, "core": d}


@router.post("/api/persona/rollback")
def rollback(payload: dict):
    vid = str(payload.get("id") or "")
    if not vid:
        return {"ok": False, "error": "缺少 id"}
    d = persona_version.rollback_to(vid)
    if d is None:
        return {"ok": False, "error": "找不到这条版本"}
    return {"ok": True, "core": d}
