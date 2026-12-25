# -*- coding: utf-8 -*-
"""K667 关系数据透明卡：把「小桌记得什么、怎么改、会不会传出去、怎么删」汇成一张只读卡。

来源：
- 桌宠热点 2026-12-24 入选 `intimacy-recognition-gap`（CHI 2027：42 个 AI 陪伴应用里，用户对对话/记忆/
  下游数据的控制是碎片的，政策与界面「关系相关控制」对不上，提出 relationship-sensitive controls、
  traceable commitments）；
- 入选 `coopanion-v0230`（记忆写成 PARTNER.md，每次改动留历史）。

做法：不改任何表、不写库，只读汇总现有记忆/权限/主动开口状态，给前端或「问小桌你记得我什么」一个
一页看懂的入口。任何一张表缺失/查询失败都只把该项记 0，不抛错。
"""
from __future__ import annotations

import time

from ..core import m1 as _m1
from . import ledger as _ledger


def _count(conn, sql: str, args: tuple = ()) -> int:
    try:
        row = conn.execute(sql, args).fetchone()
        if row is None:
            return 0
        return int(row[0] or 0)
    except Exception:
        return 0


def _scalar(conn, sql: str, args: tuple = ()):
    try:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _safe_proactive(conn) -> dict:
    enabled = False
    consent = {}
    budget = {}
    try:
        raw_consent = _m1.ensure_default_nofirst_config(conn) or {}
        consent = raw_consent if isinstance(raw_consent, dict) else {}
        enabled = bool(consent.get("proactive_enabled"))
    except Exception:
        consent = {}
    try:
        raw_budget = _m1.budget_status() or {}
        budget = raw_budget if isinstance(raw_budget, dict) else {}
    except Exception:
        budget = {}
    return {
        "enabled": enabled,
        "consent": consent,
        "budget": {
            "day": budget.get("day"),
            "calls": budget.get("calls", 0),
            "limit_calls": budget.get("limit_calls"),
            "tokens": budget.get("tokens", 0),
            "limit_tokens": budget.get("limit_tokens"),
        },
    }


# 对外出口：只列已存在、前端/用户能直接用的接口，不编造。
CONTROLS = [
    {"label": "导出全部记忆", "method": "GET", "path": "/api/memory/export.md",
     "what": "把记住的东西整理成一份 Markdown，存到本地自己留底。"},
    {"label": "看某条记忆为什么被想起", "method": "GET", "path": "/api/memory/why",
     "what": "查这次回复里用到了哪几条记忆、从哪来的。"},
    {"label": "删掉一条记忆", "method": "POST", "path": "/api/memory/delete/preview",
     "what": "先预览会连带删掉什么，确认后再删。"},
    {"label": "撤回一次记忆压缩", "method": "POST", "path": "/api/memory/compression/{summary_id}/undo",
     "what": "压缩把几条旧记忆并成总结后，想撤回随时可以。"},
    {"label": "拉黑一个话题", "method": "POST", "path": "/api/memory/permissions/lock",
     "what": "说了不想再提的话题，以后就不再提。"},
    {"label": "关掉/打开主动开口", "method": "POST", "path": "/api/memory/proactive-consent",
     "what": "主动找你这件事由你决定，默认关着。"},
]

DATA_PATHS = [
    "聊天内容：发给你在设置里自己配置的模型服务，用来生成回复；没接模型时只走本地兜底，不出本机。",
    "记忆：平时存在这台电脑的本地数据库里；聊天时只会挑本轮用得上的少量片段，跟着这几句一起发给模型。",
    "热点内容包：只读本地文件（app/data/hot_topics.json），不联网、不上传。",
    "主动开口：默认关闭；关着的时候小桌不会自己发消息。",
]


def build(conn, now_ms: int | None = None) -> dict:
    """只读汇总，返回一张透明卡（dict）。任何异常都不往外抛。"""
    try:
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    except (TypeError, ValueError, OverflowError):
        now = int(time.time() * 1000)
    counts = {
        "episodes": _count(conn, "SELECT COUNT(*) FROM episodes WHERE status='active'"),
        "profiles": _count(conn, "SELECT COUNT(*) FROM user_profile WHERE status='active'"),
        "claims": _count(conn, "SELECT COUNT(*) FROM memory_claims WHERE status='active'"),
        "diaries": _count(conn, "SELECT COUNT(*) FROM diaries"),
        "candidates_pending": _count(conn, "SELECT COUNT(*) FROM memory_candidates WHERE status='pending'"),
        "locks_active": _count(conn, "SELECT COUNT(*) FROM permission_locks WHERE active=1"),
    }
    try:
        raw_chain = _ledger.verify_ledger(conn)
        chain = raw_chain if isinstance(raw_chain, dict) else {}
    except Exception:
        chain = {}
    try:
        ledger_events = int(chain.get("count") or 0)
    except (TypeError, ValueError, OverflowError):
        ledger_events = 0
    changes = {
        "ledger_events": ledger_events,
        "ledger_chain_ok": bool(chain.get("ok")),
        "ledger_broken_seq": chain.get("broken_seq"),
        "profile_changes": _count(conn, "SELECT COUNT(*) FROM profile_changes"),
        "deletions": _count(conn, "SELECT COUNT(*) FROM deletion_audit"),
        "compressions": _count(conn, "SELECT COUNT(*) FROM summaries"),
    }
    proactive = _safe_proactive(conn)

    plain = [
        f"我现在记着 {counts['episodes']} 条经历、{counts['profiles']} 条关于你的画像、"
        f"{counts['claims']} 条记下来的事、{counts['diaries']} 篇日记。",
        "这些都放在你这台电脑的本地数据库里，聊天时只会挑本轮用得上的少量片段发给模型，不会整库上传。",
        f"记得的事改过 {changes['profile_changes']} 次、删过 {changes['deletions']} 次、"
        f"压缩过 {changes['compressions']} 次；压缩过的随时能撤回，导出也随时可以。",
        ("主动找你这件事现在是开着的。" if proactive["enabled"]
         else "主动找你这件事现在是关着的，关着的时候不会自己弹消息。"),
    ]

    return {
        "ok": True,
        "generated_at": now,
        "counts": counts,
        "changes": changes,
        "proactive": proactive,
        "controls": CONTROLS,
        "data_paths": DATA_PATHS,
        "plain_lines": plain,
    }