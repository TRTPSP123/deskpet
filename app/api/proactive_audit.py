# -*- coding: utf-8 -*-
"""K653/K654/K655 主动开口可解释审计只读接口；K668 加当天额度（budget）。

- GET /api/proactive/audit?limit=20&offset=0&session_id=  分页审计（新→旧）
- 每条带场景原型、人话原因、分数拆解、姿态卡与一句 explanation
- 附带当前页 items 的 summary（放行/沉默/影子/场景分布）与 has_more
- 附带 budget：当天 LLM 预算已用/上限/还剩几次（回看页展示「今天还剩几次额度」）
- 只读；数据库异常时安全返回 ok:false 空列表（不再把 SQL 错误伪装成空结果）
"""
from __future__ import annotations

from fastapi import APIRouter

from .. import db
from ..tasks import decision_gate

router = APIRouter()


def _budget_view() -> dict:
    """K668：当天主动开口额度（只读，读不到就全 0 并标 ok=False，不让审计接口 500）。"""
    out = {"ok": False, "day": "", "calls": 0, "limit_calls": 0, "remaining_calls": 0,
           "tokens": 0, "limit_tokens": 0, "remaining_tokens": 0, "enabled": False}
    try:
        from ..core import m1 as _m1
        b = _m1.budget_status() or {}

        def _n(key: str) -> int:
            try:
                return max(0, int(b.get(key) or 0))
            except Exception:
                return 0

        out.update({"ok": True, "day": str(b.get("day") or ""),
                    "calls": _n("calls"), "limit_calls": _n("limit_calls"),
                    "tokens": _n("tokens"), "limit_tokens": _n("limit_tokens")})
        out["remaining_calls"] = max(0, out["limit_calls"] - out["calls"])
        out["remaining_tokens"] = max(0, out["limit_tokens"] - out["tokens"])
        try:
            cfg = _m1.ensure_default_nofirst_config(db.get_conn()) or {}
            out["enabled"] = bool(cfg.get("proactive_enabled"))
        except Exception:
            out["enabled"] = False
    except Exception:
        pass
    return out


@router.get("/api/proactive/audit")
def list_proactive_audit(limit: int = 20, offset: int = 0, session_id: str = "") -> dict:
    n = decision_gate._page_limit(limit)
    off = decision_gate._page_offset(offset)
    budget = _budget_view()
    try:
        conn = db.get_conn()
        page = decision_gate.list_recent_page(conn, limit=n, offset=off, session_id=session_id)
    except Exception as exc:
        return {
            "ok": False, "items": [], "count": 0, "limit": n, "offset": off,
            "has_more": False, "error": str(exc)[:200],
            "summary": decision_gate.audit_summary([]),
            "summary_scope": "items",
            "budget": budget,
        }
    items = page["items"]
    return {
        "ok": True, "items": items, "count": len(items),
        "limit": page["limit"], "offset": page["offset"], "has_more": page["has_more"],
        "summary": decision_gate.audit_summary(items),
        "summary_scope": "items",
        "budget": budget,
    }