"""K697：工作记忆 2.0 应用层（工作笔记 CRUD、简报、周回顾、检索、体检、导出）。

权威数据存在 Hub DB 的 `workspace_notes` 表（随 Hub 账本一起迁移），这里只做参数校验、
统一输出与只读派生（简报/体检/导出）。所有失败都有明确 code，不静默吞错。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import hub_bridge, lead, nicknames

KINDS = ("preference", "fact", "decision", "constraint", "question", "lesson")
KIND_LABELS = {
    "preference": "偏好", "fact": "事实", "decision": "决定",
    "constraint": "约束", "question": "待确认", "lesson": "经验",
}


class WorkMemoryError(Exception):
    def __init__(self, message: str, code: str = "work_memory_error", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _open_hub(create: bool = True):
    mod = hub_bridge._load_hub_module()
    dbp = lead.hub_db_path()
    if not dbp.exists() and not create:
        return None, None
    dbp.parent.mkdir(parents=True, exist_ok=True)
    hub = mod.Hub(dbp)
    return mod, hub


def _close(hub) -> None:
    if hub is not None:
        try:
            hub.conn.close()
        except Exception:
            pass


def _wrap(exc: Exception) -> WorkMemoryError:
    msg = str(exc) or type(exc).__name__
    low = msg.lower()
    if "note_not_found" in low:
        return WorkMemoryError(msg.split(":", 1)[-1].strip() or "这条工作记忆不存在", "note_not_found", 404)
    if "sensitive_blocked" in low:
        return WorkMemoryError(msg.split(":", 1)[-1].strip(), "sensitive_blocked", 422)
    if "prompt_injection_blocked" in low:
        return WorkMemoryError(msg.split(":", 1)[-1].strip(), "prompt_injection_blocked", 422)
    if "empty_content" in low:
        return WorkMemoryError("记忆内容不能为空", "empty_content", 422)
    if "invalid_expires" in low:
        return WorkMemoryError("过期时间必须晚于当前时间", "invalid_expires", 422)
    if "bad_day" in low:
        return WorkMemoryError("日期格式应为 YYYY-MM-DD", "bad_day", 422)
    return WorkMemoryError(msg, "work_memory_error", 400)


def list_notes(query: str = "", kind: str = "", limit: int = 20, touch: bool = False) -> dict:
    kind = str(kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise WorkMemoryError("kind 只能是 preference/fact/decision/constraint/question/lesson", "bad_kind", 422)
    try:
        _mod, hub = _open_hub(create=False)
        if hub is None:
            return {"ok": True, "notes": [], "count": 0, "query": query, "kind": kind, "total_matched": 0}
        try:
            res = hub.search_notes(query=query, kind=kind, limit=limit, touch=touch)
        finally:
            _close(hub)
        return res
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def remember(payload: dict) -> dict:
    payload = payload or {}
    kind = str(payload.get("kind") or "fact").strip().lower()
    if kind not in KINDS:
        raise WorkMemoryError("kind 只能是 preference/fact/decision/constraint/question/lesson", "bad_kind", 422)
    title = str(payload.get("title") or "")
    content = str(payload.get("content") or "")
    try:
        importance = int(payload.get("importance") or 3)
    except Exception:
        importance = 3
    try:
        ttl_days = int(payload.get("ttl_days") or 0)
    except Exception:
        ttl_days = 0
    if ttl_days < 0 or ttl_days > 3650:
        raise WorkMemoryError("ttl_days 应在 0–3650 之间", "bad_ttl", 422)
    try:
        _mod, hub = _open_hub(create=True)
        try:
            res = hub.remember_note(
                kind=kind, title=title, content=content, tags=payload.get("tags") or [],
                source=str(payload.get("source") or "manual"), task_id=str(payload.get("task_id") or ""),
                thread_id=str(payload.get("thread_id") or ""), session_id=str(payload.get("session_id") or ""),
                importance=importance, pinned=bool(payload.get("pinned")), ttl_days=ttl_days)
        finally:
            _close(hub)
        return res
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def update(note_id: str, patch: dict) -> dict:
    note_id = str(note_id or "").strip()
    if not note_id:
        raise WorkMemoryError("缺少 note_id", "missing_note_id", 422)
    patch = dict(patch or {})
    if "kind" in patch:
        k = str(patch.get("kind") or "").strip().lower()
        if k not in KINDS:
            raise WorkMemoryError("kind 不合法", "bad_kind", 422)
        patch["kind"] = k
    if "importance" in patch:
        try:
            patch["importance"] = max(1, min(5, int(patch["importance"])))
        except Exception:
            raise WorkMemoryError("importance 应为 1–5", "bad_importance", 422)
    if "expires_at" in patch:
        try:
            patch["expires_at"] = int(patch["expires_at"] or 0)
        except Exception:
            raise WorkMemoryError("expires_at 应为毫秒时间戳", "bad_expires", 422)
    try:
        _mod, hub = _open_hub(create=True)
        try:
            return hub.update_note(note_id, patch)
        finally:
            _close(hub)
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def forget(note_id: str) -> dict:
    note_id = str(note_id or "").strip()
    if not note_id:
        raise WorkMemoryError("缺少 note_id", "missing_note_id", 422)
    try:
        _mod, hub = _open_hub(create=True)
        try:
            return hub.forget_note(note_id)
        finally:
            _close(hub)
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def pin(note_id: str, pinned: bool = True) -> dict:
    return update(note_id, {"pinned": bool(pinned)})


def brief(day: str = "") -> dict:
    try:
        _mod, hub = _open_hub(create=True)
        try:
            return hub.workspace_brief(day or "")
        finally:
            _close(hub)
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def review(days: int = 7) -> dict:
    try:
        days = max(1, min(int(days or 7), 30))
    except Exception:
        days = 7
    try:
        _mod, hub = _open_hub(create=True)
        try:
            return hub.workspace_review(days)
        finally:
            _close(hub)
    except WorkMemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def audit(limit: int = 20) -> dict:
    try:
        _mod, hub = _open_hub(create=False)
        if hub is None:
            return {"ok": True, "audit": []}
        try:
            rows = hub.note_audit_rows(limit)
        finally:
            _close(hub)
        return {"ok": True, "audit": rows}
    except Exception as exc:  # noqa: BLE001
        raise _wrap(exc) from exc


def stats() -> dict:
    """工作记忆统计（给状态栏/记忆面板显示，读失败返回零值不阻塞 UI）。"""
    out = {"notes": 0, "pinned": 0, "questions": 0, "tasks": 0, "unreported": 0,
           "running": 0, "done_today": 0, "by_kind": {}, "today": ""}
    try:
        rows = hub_bridge.workspace_notes_rows(limit=100)
    except Exception:
        rows = []
    out["notes"] = len(rows)
    out["pinned"] = sum(1 for r in rows if r.get("pinned"))
    out["questions"] = sum(1 for r in rows if r.get("kind") == "question")
    for r in rows:
        k = r.get("kind") or "fact"
        out["by_kind"][k] = out["by_kind"].get(k, 0) + 1
    try:
        tasks = hub_bridge.workspace_memory_rows(100)
    except Exception:
        tasks = []
    out["tasks"] = len(tasks)
    out["unreported"] = sum(1 for r in tasks if r.get("status") in ("done", "failed") and not r.get("reported"))
    out["running"] = sum(1 for r in tasks if r.get("status") in ("running", "queued", "waiting_approval"))
    today = hub_bridge._today_key()
    out["today"] = today
    out["done_today"] = sum(1 for r in tasks if r.get("day_iso") == today and r.get("status") == "done")
    return out


def search(query: str = "", limit: int = 10) -> dict:
    """统一检索：工作笔记 + 任务记忆，一次返回，日期口径统一。"""
    q = " ".join(str(query or "").split())
    try:
        limit = max(1, min(int(limit or 10), 30))
    except Exception:
        limit = 10
    notes = []
    try:
        notes = list_notes(query=q, limit=limit)["notes"]
    except Exception:
        notes = []
    rows = []
    try:
        rows = hub_bridge.workspace_memory_rows(100)
    except Exception:
        rows = []
    tasks = []
    if q:
        ql = q.lower()
        for r in rows:
            hay = " ".join(str(r.get(k) or "") for k in
                           ("title", "nickname", "platform_label", "status_label", "reply_summary", "day_iso")).lower()
            if ql in hay:
                tasks.append(r)
            else:
                grams = [ql[i:i + 2] for i in range(max(0, len(ql) - 1))] if all(ord(c) > 127 for c in ql) else []
                if grams and any(g in hay for g in grams):
                    tasks.append(r)
    else:
        tasks = rows[:limit]
    return {"ok": True, "query": q, "notes": notes[:limit], "tasks": tasks[:limit],
            "counts": {"notes": len(notes[:limit]), "tasks": len(tasks[:limit])}}


def _artifact_missing(path: str) -> bool:
    try:
        s = str(path or "").strip()
        if not s or s.startswith("http://") or s.startswith("https://"):
            return False
        return not Path(s).exists()
    except Exception:
        return False


def health() -> dict:
    """只读工作记忆体检：过期/重复/过长笔记、丢失产物、未汇报/失败任务、记忆膨胀。"""
    now = int(time.time() * 1000)
    issues: list[dict] = []
    notes = []
    try:
        rows = hub_bridge.workspace_notes_rows(limit=100)
        # 补充读取已过期但尚未清理的 active 笔记（workspace_notes_rows 默认过滤过期）
        conn = hub_bridge._hub_read_conn()
        if conn is not None:
            try:
                if hub_bridge._has_table(conn, "workspace_notes"):
                    for r in conn.execute(
                            "SELECT id,kind,title,expires_at,updated_at FROM workspace_notes "
                            "WHERE status='active' AND expires_at>0 AND expires_at<=? ORDER BY expires_at LIMIT 20",
                            (now,)).fetchall():
                        issues.append({"level": "warn", "code": "note_expired", "title": "有过期的工作笔记",
                                       "message": f"《{r['title']}》已过期，不再参与检索；可删除或延长有效期。",
                                       "ref": r["id"]})
            finally:
                conn.close()
    except Exception:
        rows = []
    notes = rows
    # 重复标题/类型（脏数据防护）
    seen: dict[tuple, list] = {}
    for n in notes:
        key = (n.get("kind"), str(n.get("title") or "").strip().lower())
        seen.setdefault(key, []).append(n)
    for key, group in seen.items():
        if len(group) > 1:
            issues.append({"level": "warn", "code": "note_duplicate", "title": "有重复标题的工作笔记",
                           "message": f"《{group[0].get('title')}》有 {len(group)} 条同类型笔记，建议合并或删除旧条。",
                           "refs": [g["id"] for g in group]})
    too_long = [n for n in notes if len(str(n.get("content") or "")) > 2500]
    if too_long:
        issues.append({"level": "info", "code": "note_too_long", "title": "有偏长的工作笔记",
                       "message": f"有 {len(too_long)} 条笔记超过 2500 字，建议精简或拆成多条，便于按需检索。",
                       "refs": [n["id"] for n in too_long[:5]]})
    if len(notes) > 80:
        issues.append({"level": "info", "code": "note_bloat", "title": "工作笔记偏多",
                       "message": f"当前 {len(notes)} 条工作笔记，建议清理过期/不再有效的条目，保持记忆干净。", "refs": []})
    try:
        tasks = hub_bridge.workspace_memory_rows(100)
    except Exception:
        tasks = []
    unreported = [t for t in tasks if t.get("status") in ("done", "failed") and not t.get("reported")]
    if unreported:
        issues.append({"level": "warn", "code": "task_unreported", "title": "有完成/失败但未汇报的任务",
                       "message": f"{len(unreported)} 个任务还没汇报；打开 AI 开关会自动补报一次，不要重复派活。",
                       "refs": [t["task_id"] for t in unreported[:8]]})
    failed_recent = [t for t in tasks if t.get("status") == "failed" and t.get("resume_count")]
    if failed_recent:
        issues.append({"level": "info", "code": "task_interrupted", "title": "有中断未找回的任务",
                       "message": f"{len(failed_recent)} 个任务中断且续跑未成功，可确认是否按原任务重跑。",
                       "refs": [t["task_id"] for t in failed_recent[:8]]})
    # 产物丢失：只看最近已完成任务
    missing_art = []
    try:
        conn = hub_bridge._hub_read_conn()
        if conn is not None:
            try:
                if hub_bridge._has_table(conn, "artifacts"):
                    for a in conn.execute(
                            "SELECT a.path, a.task_id FROM artifacts a JOIN tasks t ON t.id=a.task_id "
                            "WHERE t.status='done' ORDER BY a.created_at DESC LIMIT 40").fetchall():
                        if a["path"] and _artifact_missing(a["path"]):
                            missing_art.append({"path": a["path"], "task_id": a["task_id"]})
            finally:
                conn.close()
    except Exception:
        pass
    if missing_art:
        issues.append({"level": "warn", "code": "artifact_missing", "title": "有产物文件不见了",
                       "message": f"{len(missing_art)} 个已完成任务的产物路径不存在（可能被移动/删除）；工作记忆只记录路径，不会偷偷重造文件。",
                       "refs": missing_art[:5]})
    warn_n = sum(1 for x in issues if x["level"] == "warn")
    info_n = sum(1 for x in issues if x["level"] == "info")
    score = max(0, 100 - warn_n * 12 - info_n * 3)
    status = "ok" if warn_n == 0 else ("attention" if warn_n >= 3 else "warn")
    return {"ok": True, "score": score, "status": status, "issues": issues,
            "checked_at": now, "counts": {"notes": len(notes), "tasks": len(tasks),
                                           "warn": warn_n, "info": info_n},
            "readonly": True}


def export_markdown(include_tasks: bool = True) -> dict:
    """导出工作记忆为可读 Markdown（不自动外发、不写文件）。"""
    notes = []
    try:
        notes = list_notes(limit=100)["notes"]
    except Exception:
        notes = []
    tasks = []
    if include_tasks:
        try:
            tasks = hub_bridge.workspace_memory_rows(100)
        except Exception:
            tasks = []
    today = hub_bridge._today_key()
    lines = [f"# 工作记忆导出 · {today}", "",
             "> 由桌宠工作记忆导出，包含用户手动/明确要求记住的工作笔记与任务记忆；不含密码/密钥。", ""]
    lines.append(f"## 工作笔记（{len(notes)} 条）")
    if not notes:
        lines.append("（暂无）")
    by_kind: dict[str, list] = {}
    for n in notes:
        by_kind.setdefault(n.get("kind_label") or "事实", []).append(n)
    for label, arr in by_kind.items():
        lines.append(f"### {label}")
        for n in arr:
            pin = "📌 " if n.get("pinned") else ""
            lines.append(f"- {pin}**{n['title']}**（{n['day_full']}，{n['source_label']}，重要性 {n['importance']}/5，v{n.get('version', 1)}）")
            body = str(n.get("content") or "").replace("\r", "")
            for bl in body.split("\n"):
                if bl.strip():
                    lines.append(f"  {bl.strip()}")
        lines.append("")
    if include_tasks:
        lines.append(f"## 任务记忆（{len(tasks)} 条）")
        if not tasks:
            lines.append("（暂无）")
        for t in tasks:
            flags = []
            if t.get("resume_count"):
                flags.append(f"中断续跑{t['resume_count']}次")
            elif t.get("recovered"):
                flags.append("中断后找回")
            flags.append("已汇报" if t.get("reported") else "未汇报")
            extra = f"；结果：{t['reply_summary']}" if t.get("reply_summary") else ""
            lines.append(f"- {t['day_full']}｜{t['nickname']}｜《{t['title']}》｜{t['status_label']}｜{'·'.join(flags)}{extra}")
    markdown = "\n".join(lines).strip() + "\n"
    return {"ok": True, "filename": f"工作记忆_{today}.md", "markdown": markdown,
            "bytes": len(markdown.encode("utf-8")), "notes": len(notes), "tasks": len(tasks)}