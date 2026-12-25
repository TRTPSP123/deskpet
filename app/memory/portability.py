# -*- coding: utf-8 -*-
"""K679「关系数据离场包」只读导出。

来源：桌宠热点 2026-12-25 入选 `qclaw-shutdown-backup-window`（QClaw 停运后只留 3 个月
备份窗口）与 `utsuwa-0240`（关系/记忆本地备份），对应策划动作 `relationship-departure-bundle`：
「给用户一份轻量、可读、可校验、默认脱敏的关系数据离场包」。

设计边界：
- 只读：不写任何表、不改状态；
- 只导出 active 的关系数据：经历 / 画像 / 记下来的事 / 日记 / 承诺；
- 全部文本强制走 privacy.redact（即使全局脱敏设置被关，导出也默认脱敏）；
- 不包含设置、API Key、模型配置、设备信息、原始聊天消息、消息附件；
- 缺表/空库逐节安全降级，不抛错；
- manifest.checksum_sha256 是 sections 规范化 JSON 的 SHA-256，可离线复算校验。
"""
from __future__ import annotations

import hashlib
import json
import time

from . import privacy as _privacy

BUNDLE_FILENAME = "deskpet-relationship-bundle.json"
SCHEMA_VERSION = 1
SECTION_KEYS = ("episodes", "profiles", "claims", "diaries", "commitments")


def _now_ms(now_ms=None) -> int:
    if now_ms is None or isinstance(now_ms, bool):
        return int(time.time() * 1000)
    try:
        n = int(now_ms)
    except (TypeError, ValueError, OverflowError):
        return int(time.time() * 1000)
    return n


def _g(row, key: str, default=None):
    try:
        return row[key]
    except Exception:
        return default


def _s(row, key: str) -> str:
    v = _g(row, key, "")
    return "" if v is None else str(v)


def _redact(v) -> str:
    return _privacy.redact("" if v is None else str(v), enabled=True)


def _clip(v, limit: int) -> str:
    return _privacy.redact_clip("" if v is None else str(v), limit, enabled=True)


def _int(v, default: int = 0) -> int:
    if isinstance(v, bool) or v is None:
        return default
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return n


def _float(v, default: float = 0.0) -> float:
    if isinstance(v, bool) or v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    # 不引入 math：nan/inf 一律回默认，避免 JSON 出现 NaN
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def _read(conn, sql: str):
    """执行只读查询；缺表/异常返回 (rows, False)，不往外抛。"""
    try:
        return conn.execute(sql).fetchall(), True
    except Exception:
        return [], False


def _episodes(conn):
    rows, ok = _read(
        conn,
        "SELECT id, session_id, who, when_time, what, salience, confidence, tag, zone, created_at "
        "FROM episodes WHERE status='active' ORDER BY COALESCE(when_time, 0) DESC, id ASC",
    )
    items = [{
        "id": _s(r, "id"),
        "what": _redact(_g(r, "what", "")),
        "when_time": _int(_g(r, "when_time", 0)),
        "salience": _float(_g(r, "salience", 0)),
        "confidence": _float(_g(r, "confidence", 0)),
        "tag": _s(r, "tag"),
        "zone": _s(r, "zone"),
        "created_at": _int(_g(r, "created_at", 0)),
    } for r in rows]
    return items, ok


def _profiles(conn):
    rows, ok = _read(
        conn,
        "SELECT id, category, facet, value, confidence, source_text, source_seq, updated_at, created_at "
        "FROM user_profile WHERE status='active' ORDER BY category ASC, facet ASC, id ASC",
    )
    items = [{
        "id": _s(r, "id"),
        "category": _s(r, "category"),
        "facet": _s(r, "facet"),
        "value": _redact(_g(r, "value", "")),
        "confidence": _float(_g(r, "confidence", 0)),
        "source_text": _clip(_g(r, "source_text", ""), 120),
        "source_seq": _int(_g(r, "source_seq", 0)),
        "updated_at": _int(_g(r, "updated_at", 0) or _g(r, "created_at", 0)),
    } for r in rows]
    return items, ok


def _claims(conn):
    rows, ok = _read(
        conn,
        "SELECT id, kind, content, summary, source_type, confidence, importance, valid_from, valid_to, "
        "topic_key, status, updated_at, created_at FROM memory_claims "
        "WHERE status='active' ORDER BY COALESCE(updated_at, created_at, 0) DESC, id ASC",
    )
    items = []
    for r in rows:
        raw = _g(r, "content", "") or _g(r, "summary", "")
        items.append({
            "id": _s(r, "id"),
            "kind": _s(r, "kind"),
            "content": _redact(raw),
            "source_type": _s(r, "source_type"),
            "confidence": _float(_g(r, "confidence", 0)),
            "importance": _float(_g(r, "importance", 0)),
            "valid_from": _int(_g(r, "valid_from", 0)),
            "valid_to": _int(_g(r, "valid_to", 0)),
            "topic_key": _s(r, "topic_key"),
            "updated_at": _int(_g(r, "updated_at", 0) or _g(r, "created_at", 0)),
        })
    return items, ok


def _diaries(conn):
    rows, ok = _read(
        conn,
        "SELECT day, title, text, created_at FROM diaries "
        "ORDER BY COALESCE(day, '') DESC, COALESCE(created_at, 0) DESC, rowid ASC",
    )
    items = [{
        "day": _s(r, "day"),
        "title": _redact(_g(r, "title", "")),
        "text": _redact(_g(r, "text", "")),
        "created_at": _int(_g(r, "created_at", 0)),
    } for r in rows]
    return items, ok


def _commitments(conn):
    rows, ok = _read(
        conn,
        "SELECT id, text, kind, who_from, who_to, due_at, status, reminded_at, "
        "resolved_at, created_at, updated_at FROM commitments ORDER BY id ASC",
    )
    items = [{
        "id": _s(r, "id"),
        "text": _redact(_g(r, "text", "")),
        "kind": _s(r, "kind"),
        "who_from": _s(r, "who_from"),
        "who_to": _s(r, "who_to"),
        "due_at": _int(_g(r, "due_at", 0)),
        "status": _s(r, "status"),
        "reminded_at": _int(_g(r, "reminded_at", 0)),
        "resolved_at": _int(_g(r, "resolved_at", 0)),
        "created_at": _int(_g(r, "created_at", 0)),
        "updated_at": _int(_g(r, "updated_at", 0)),
    } for r in rows]
    return items, ok


_BUILDERS = {
    "episodes": _episodes,
    "profiles": _profiles,
    "claims": _claims,
    "diaries": _diaries,
    "commitments": _commitments,
}


def checksum(sections: dict) -> str:
    """sections 的规范化 JSON（key 排序、紧凑分隔、UTF-8）SHA-256。"""
    raw = json.dumps(sections, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_bundle(conn, now_ms=None) -> dict:
    """汇总「关系数据离场包」。任何异常都不往外抛。"""
    now = _now_ms(now_ms)
    sections = {}
    sections_ok = {}
    for key in SECTION_KEYS:
        items, ok = _BUILDERS[key](conn)
        sections[key] = items
        sections_ok[key] = bool(ok)
    counts = {key: len(sections[key]) for key in SECTION_KEYS}
    counts["total"] = sum(counts[k] for k in SECTION_KEYS)
    missing = [key for key in SECTION_KEYS if not sections_ok[key]]
    digest = checksum(sections)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": now,
        "title": "小桌关系数据离场包",
        "read_only": True,
        "counts": counts,
        "sections_ok": sections_ok,
        "missing_tables": missing,
        "checksum_sha256": digest,
        "checksum_scope": "sections（按 key 排序的紧凑 JSON，UTF-8）",
        "notes": [
            "只读导出：不会修改本地数据库里的任何记录。",
            "默认脱敏：手机号、邮箱、身份证与密钥样字符串会替换成 [REDACTED:类型]。",
            "不含模型配置、API Key、设备信息、原始聊天消息与附件。",
            "checksum_sha256 可离线复算：对 sections 做 key 排序、无空格 JSON 后取 SHA-256。",
        ],
    }
    return {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "exported_at": now,
        "manifest": manifest,
        "sections": sections,
    }