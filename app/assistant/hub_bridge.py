"""桌宠 UI 与 Workbench Hub 的确定性桥接。

- 只读：列待审批任务、读取 Hub 事件流（给 SSE 遥测旁路用）；
- 写入：只接受桌宠 UI 的确定性审批（approve / reject），不经过总管 LLM；
- 审批通过后把任务从 waiting_approval 改成 queued，并在桌宠进程内启动执行线程。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from ..core.safe import log_exc as _log_exc
from . import lead

_HUB_MOD = None
_HUB_MOD_LOCK = threading.Lock()


class ApprovalError(Exception):
    def __init__(self, message: str, code: str = "approval_error"):
        super().__init__(message)
        self.code = code


def _db_path() -> Path:
    return lead.hub_db_path()


def _connect() -> sqlite3.Connection:
    dbp = _db_path()
    if not dbp.exists():
        raise ApprovalError(f"Hub 账本不存在：{dbp}", "hub_db_missing")
    conn = sqlite3.connect(str(dbp), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _load_hub_module():
    global _HUB_MOD
    with _HUB_MOD_LOCK:
        if _HUB_MOD is not None:
            return _HUB_MOD
        script = lead.hub_script_path()
        if not script.exists():
            raise ApprovalError(f"Hub 脚本不存在：{script}", "hub_script_missing")
        spec = importlib.util.spec_from_file_location("deskpet_workbench_hub", str(script))
        if spec is None or spec.loader is None:
            raise ApprovalError("Hub 脚本无法加载", "hub_script_unloadable")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _HUB_MOD = mod
        return mod


def _task_columns(conn) -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    except Exception:
        return set()


def list_pending_approvals() -> list[dict]:
    dbp = _db_path()
    if not dbp.exists():
        return []
    try:
        conn = _connect()
        try:
            cols = _task_columns(conn)
            model_sel = "model" if "model" in cols else "'' AS model"
            effort_sel = "reasoning_effort" if "reasoning_effort" in cols else "'' AS reasoning_effort"
            rows = conn.execute(
                f"SELECT id, platform, prompt, cwd, created_at, updated_at, {model_sel}, {effort_sel} "
                "FROM tasks WHERE status='waiting_approval' ORDER BY created_at ASC").fetchall()
            return [{"task_id": r["id"], "platform": r["platform"], "prompt": r["prompt"],
                     "cwd": r["cwd"], "created_at": r["created_at"],
                     "model": r["model"] or "", "reasoning_effort": r["reasoning_effort"] or ""}
                    for r in rows]
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_bridge.list_approvals", exc)
        return []


def decide_approval(task_id: str, decision: str, note: str = "") -> dict:
    decision = (decision or "").strip().lower()
    if decision not in ("approve", "reject"):
        raise ApprovalError("decision 只能是 approve 或 reject", "bad_decision")
    task_id = (task_id or "").strip()
    if not task_id:
        raise ApprovalError("缺少 task_id", "missing_task_id")
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id, platform, status FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            conn.rollback()
            raise ApprovalError(f"任务不存在：{task_id}", "task_not_found")
        if row["status"] != "waiting_approval":
            conn.rollback()
            raise ApprovalError(f"任务当前状态是 {row['status']}，不在等待审批", "not_waiting_approval")
        now = int(time.time() * 1000)
        if decision == "reject":
            conn.execute("UPDATE tasks SET status='cancelled', error=?, updated_at=? WHERE id=? AND status='waiting_approval'",
                         ("rejected_by_user" + (f": {note}" if note else ""), now, task_id))
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.rejected", "rejected_by_deskpet_ui" + (f" | {note}" if note else ""), now))
            conn.commit()
            return {"ok": True, "task_id": task_id, "decision": "reject", "status": "cancelled"}
        # 先确认 Hub 脚本可加载，再写库放行，避免状态改成 queued 却没人执行
        _load_hub_module()
        conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=? AND status='waiting_approval'",
                     (now, task_id))
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.approved", "approved_by_deskpet_ui" + (f" | {note}" if note else ""), now))
        conn.commit()
    except ApprovalError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:
            pass
        raise ApprovalError(f"写入审批结果失败：{type(exc).__name__}: {exc}", "db_error") from exc
    finally:
        conn.close()

    threading.Thread(target=_run_worker, args=(str(_db_path()), task_id), daemon=True).start()
    return {"ok": True, "task_id": task_id, "decision": "approve", "status": "queued"}


def _run_worker(db_path: str, task_id: str) -> None:
    try:
        mod = _load_hub_module()
        res = mod.execute_queued_task(db_path, task_id)
        if not res.get("ok") and res.get("error"):
            _mark_worker_failed(db_path, task_id, str(res["error"]))
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_bridge.worker", exc)
        _mark_worker_failed(db_path, task_id, f"{type(exc).__name__}: {exc}")


def _mark_worker_failed(db_path: str, task_id: str, error: str) -> None:
    try:
        conn = sqlite3.connect(db_path, timeout=15)
        conn.execute("PRAGMA busy_timeout=5000")
        now = int(time.time() * 1000)
        conn.execute("UPDATE tasks SET status='failed', error=?, updated_at=? WHERE id=? AND status IN ('queued','running')",
                     (error[:1000], now, task_id))
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.failed", error[:300], now))
        conn.commit()
        conn.close()
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_bridge.mark_failed", exc)


def max_event_id() -> int:
    dbp = _db_path()
    if not dbp.exists():
        return 0
    try:
        conn = sqlite3.connect(str(dbp), timeout=10)
        try:
            row = conn.execute("SELECT COALESCE(MAX(id),0) m FROM events").fetchone()
            return int(row[0] or 0)
        finally:
            conn.close()
    except Exception:
        return 0


def fetch_events_after(last_id: int, limit: int = 100) -> list[dict]:
    dbp = _db_path()
    if not dbp.exists():
        return []
    try:
        conn = sqlite3.connect(str(dbp), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            cols = _task_columns(conn)
            model_sel = "t.model" if "model" in cols else "'' AS model"
            effort_sel = "t.reasoning_effort" if "reasoning_effort" in cols else "'' AS reasoning_effort"
            rows = conn.execute(
                "SELECT e.id, e.task_id, e.type, e.detail, e.at, t.platform, t.status AS task_status, "
                "t.prompt, t.cwd, t.requires_approval, "
                f"{model_sel}, {effort_sel} FROM events e LEFT JOIN tasks t ON t.id=e.task_id "
                "WHERE e.id>? ORDER BY e.id ASC LIMIT ?", (int(last_id), int(limit))).fetchall()
            out = []
            for r in rows:
                out.append({
                    "type": "hub_event", "event_id": int(r["id"]), "task_id": r["task_id"],
                    "event": r["type"], "detail": r["detail"] or "", "at": r["at"],
                    "platform": r["platform"] or "", "task_status": r["task_status"] or "",
                    "prompt": (r["prompt"] or "")[:600], "cwd": r["cwd"] or "",
                    "requires_approval": bool(r["requires_approval"]),
                    "model": r["model"] or "", "reasoning_effort": r["reasoning_effort"] or "",
                })
            return out
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_bridge.fetch_events", exc)
        return []


def model_catalog(platform: str = "", refresh: bool = False) -> dict:
    """K313：返回 Hub 提供的各工作台可用模型/推理强度目录（不读写任务库）。"""
    mod = _load_hub_module()
    return mod.get_model_catalog(platform=platform, refresh=refresh)


def _has_artifacts_table(conn) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts'").fetchone()
        return row is not None
    except Exception:
        return False


def _artifact_dict(row) -> dict:
    return {
        "id": row["id"], "task_id": row["task_id"], "path": row["path"],
        "kind": row["kind"], "title": row["title"], "created_at": row["created_at"],
        "platform": (row["platform"] if "platform" in row.keys() else "") or "",
        "task_status": (row["task_status"] if "task_status" in row.keys() else "") or "",
    }


def list_task_artifacts(task_id: str) -> list[dict]:
    """K314：只读列出某任务登记的产物（路径/标题/大小由 API 层补齐）。"""
    task_id = (task_id or "").strip()
    if not task_id:
        return []
    dbp = _db_path()
    if not dbp.exists():
        return []
    conn = _connect()
    try:
        if not _has_artifacts_table(conn):
            return []
        rows = conn.execute(
            "SELECT a.id, a.task_id, a.path, a.kind, a.title, a.created_at, "
            "t.platform, t.status AS task_status FROM artifacts a "
            "LEFT JOIN tasks t ON t.id=a.task_id WHERE a.task_id=? "
            "ORDER BY a.created_at ASC, a.rowid ASC", (task_id,)).fetchall()
        return [_artifact_dict(r) for r in rows]
    finally:
        conn.close()


def recent_artifacts(limit: int = 20) -> list[dict]:
    """K314：最近登记的产物（默认 20 条，最多 100）。"""
    try:
        limit = max(1, min(int(limit), 100))
    except Exception:
        limit = 20
    dbp = _db_path()
    if not dbp.exists():
        return []
    conn = _connect()
    try:
        if not _has_artifacts_table(conn):
            return []
        rows = conn.execute(
            "SELECT a.id, a.task_id, a.path, a.kind, a.title, a.created_at, "
            "t.platform, t.status AS task_status FROM artifacts a "
            "LEFT JOIN tasks t ON t.id=a.task_id ORDER BY a.created_at DESC, a.rowid DESC LIMIT ?",
            (limit,)).fetchall()
        return [_artifact_dict(r) for r in rows]
    finally:
        conn.close()


def get_artifact(artifact_id: str) -> dict | None:
    """按 artifact id 查产物记录，供下载/打开位置使用（不接受客户端任意路径）。"""
    artifact_id = (artifact_id or "").strip()
    if not artifact_id:
        return None
    dbp = _db_path()
    if not dbp.exists():
        return None
    conn = _connect()
    try:
        if not _has_artifacts_table(conn):
            return None
        row = conn.execute(
            "SELECT a.id, a.task_id, a.path, a.kind, a.title, a.created_at, "
            "t.platform, t.status AS task_status FROM artifacts a "
            "LEFT JOIN tasks t ON t.id=a.task_id WHERE a.id=?", (artifact_id,)).fetchone()
        return _artifact_dict(row) if row else None
    finally:
        conn.close()