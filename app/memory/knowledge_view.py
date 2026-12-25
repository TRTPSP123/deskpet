# -*- coding: utf-8 -*-
"""K668「小桌对你的认识」可读文本视图（像 PARTNER.md）。

来源：桌宠热点 2026-12-24 入选 `coopanion-v0230`（把对用户的认识写成带 Git 历史的 PARTNER.md），
以及当天策划 P1 动作 `partner-md-readable-view`：
「导出的 md 包含『画像 / 记下来的事』两节，条数与本卡（/api/memory/data-card）counts 对齐」。

只读、不写库、不新增第二套存储：
- 画像 = user_profile 里 status='active' 的行（对应透明卡 counts.profiles）；
- 记下来的事 = memory_claims 里 status='active' 的行（对应透明卡 counts.claims）；
- 每条都带「来源」与「更新时间」；导出 / 接口里的文字都先走 privacy.redact 脱敏。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from . import privacy as _privacy

_TZ = timezone(timedelta(hours=8))

_SOURCE_LABELS = {
    "user_stated": "你亲口说的",
    "user_corrected": "你后来纠正的",
    "model_inferred": "小桌从聊天里推出来的",
    "system_rule": "系统规则",
}


def _fmt_ts(ms) -> str:
    try:
        n = int(ms or 0)
    except Exception:
        n = 0
    if n <= 0:
        return ""
    try:
        # 兼容秒级时间戳
        if n < 10_000_000_000:
            n = n * 1000
        return datetime.fromtimestamp(n / 1000.0, _TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _get(row, key: str, default=""):
    try:
        keys = row.keys()
        if key in keys:
            v = row[key]
            return default if v is None else v
    except Exception:
        pass
    return default


def _profile_items(conn):
    """读 active 画像。返回 (items, ok)。任何异常只让这一节为空并 ok=False，不抛错。"""
    try:
        rows = conn.execute("SELECT * FROM user_profile WHERE status='active'").fetchall()
    except Exception as exc:
        # 新库/极简库还没建这张表 → 当作「还没有」，不吓人；其它错误才标读不出来
        return [], ("no such table" in str(exc).lower())
    items = []
    for r in rows:
        cat = str(_get(r, "category", "") or "其他").strip() or "其他"
        facet = str(_get(r, "facet", "") or "未分类").strip() or "未分类"
        val = _privacy.redact(str(_get(r, "value", "") or "")).strip() or "（空）"
        src_raw = " ".join(str(_get(r, "source_text", "") or "").split())
        src_clip = _privacy.redact_clip(src_raw, 40).strip() if src_raw else ""
        try:
            seq = int(_get(r, "source_seq", 0) or 0)
        except Exception:
            seq = 0
        if src_clip:
            source = f"你说过「{src_clip}」"
        elif seq > 0:
            source = f"来自聊天第 {seq} 句"
        else:
            source = "来源未记录"
        ts = int(_get(r, "updated_at", 0) or _get(r, "created_at", 0) or 0)
        try:
            conf = round(float(_get(r, "confidence", 0) or 0), 2)
        except Exception:
            conf = 0.0
        items.append({
            "text": f"{cat} · {facet}",
            "category": cat,
            "facet": facet,
            "value": val,
            "confidence": conf,
            "source": source,
            "updated_at": ts,
            "updated_text": _fmt_ts(ts),
        })
    items.sort(key=lambda x: (x["category"], -x["confidence"], -x["updated_at"]))
    return items, True


def _claim_items(conn):
    """读 active「记下来的事」。返回 (items, ok)。"""
    try:
        rows = conn.execute("SELECT * FROM memory_claims WHERE status='active'").fetchall()
    except Exception as exc:
        return [], ("no such table" in str(exc).lower())
    items = []
    for r in rows:
        content = str(_get(r, "content", "") or _get(r, "summary", "") or "").strip()
        content = _privacy.redact(content).strip() or "（空）"
        src_code = str(_get(r, "source_type", "") or "").strip()
        source = _SOURCE_LABELS.get(src_code, src_code or "来源未记录")
        ts = int(_get(r, "updated_at", 0) or _get(r, "created_at", 0) or 0)
        try:
            conf = round(float(_get(r, "confidence", 0) or 0), 2)
        except Exception:
            conf = 0.0
        items.append({
            "text": content,
            "kind": str(_get(r, "kind", "") or ""),
            "confidence": conf,
            "source": source,
            "updated_at": ts,
            "updated_text": _fmt_ts(ts),
        })
    items.sort(key=lambda x: (-x["updated_at"], x["text"]))
    return items, True


def _render(view: dict) -> str:
    lines = [
        "## 六、小桌对你的认识（可读版）",
        "",
        "> 这一节把小桌现在「对你的认识」原样列出来：每条都写明从哪来的、什么时候更新的；"
        "两节的条数跟记忆透明卡（/api/memory/data-card）里的「画像」「记下来的事」一一对应。",
        "",
    ]
    for sec in view.get("sections") or []:
        lines.append(f"### {sec['heading']}（{sec['count']} 条）")
        lines.append("")
        if not sec.get("items"):
            lines.append("- " + (sec.get("empty") or "（还没有）"))
        else:
            for it in sec["items"]:
                when = it.get("updated_text") or "时间未知"
                if sec.get("id") == "profiles":
                    lines.append(
                        f"- **{it['text']}**：{it['value']}（来源：{it['source']}；更新：{when}）")
                else:
                    lines.append(f"- {it['text']}（来源：{it['source']}；更新：{when}）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build(conn, now_ms: int | None = None) -> dict:
    """只读汇总「小桌对你的认识」，返回 JSON（含 markdown 文本）。任何异常都不往外抛。"""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    profiles, ok_p = _profile_items(conn)
    claims, ok_c = _claim_items(conn)
    sections = [
        {
            "id": "profiles", "heading": "画像", "count": len(profiles), "items": profiles,
            "empty": "（还没有画像条目）" if ok_p else "（画像暂时读不出来）",
        },
        {
            "id": "claims", "heading": "记下来的事", "count": len(claims), "items": claims,
            "empty": "（还没有记下来的事）" if ok_c else "（记下来的事暂时读不出来）",
        },
    ]
    view = {
        "ok": True,
        "generated_at": now,
        "title": "小桌对你的认识",
        "counts": {"profiles": len(profiles), "claims": len(claims)},
        "sections": sections,
    }
    view["markdown"] = _render(view)
    return view


def render_markdown(conn) -> str:
    """给导出 Markdown 用的「六、小桌对你的认识」一节（只读）。"""
    return build(conn)["markdown"]