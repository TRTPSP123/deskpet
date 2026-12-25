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
from . import lead, nicknames as _nick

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
        # Hub 脚本在导入时读取这些环境变量；桌宠进程内执行审批放行任务时也要和
        # 总管 MCP 用同一份路径，否则装到别的机器上会落回写死的 F 盘旧路径。
        os.environ.setdefault("WORKBENCH_HUB_DB", str(lead.hub_db_path()))
        os.environ.setdefault("WORKBENCH_HUB_WORKSPACE", str(lead.hub_workspace_root()))
        os.environ.setdefault("WORKBENCH_HUB_CLI_ROOT", str(lead.cli_root()))
        os.environ.setdefault("WORKBENCH_HUB_NODE", str(lead.node_exe()))
        spec.loader.exec_module(mod)
        _HUB_MOD = mod
        return mod


def _task_columns(conn) -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    except Exception:
        return set()


def _sync_card_status(conn, task_id: str, status: str) -> None:
    """K315：审批/拒绝/失败时同步任务卡状态（旧库缺表/缺列时静默跳过）。"""
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_cards'").fetchone():
            return
        cols = _task_columns(conn)
        if "thread_id" not in cols:
            return
        r = conn.execute("SELECT thread_id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not r:
            return
        th = r["thread_id"] if isinstance(r, sqlite3.Row) else r[0]
        if th:
            conn.execute("UPDATE task_cards SET status=?, latest_task_id=?, updated_at=? WHERE thread_id=?",
                         (status, task_id, int(time.time() * 1000), th))
    except Exception:
        pass


def _refresh_boards() -> None:
    """K315d：桌宠 UI 侧审批/拒绝/失败改完 DB 后，立即重写任务卡/平台总板文件。"""
    try:
        dbp = _db_path()
        if not dbp.exists():
            return
        mod = _load_hub_module()
        fn = getattr(mod, "_render_all_boards", None)
        if not callable(fn):
            return
        conn = sqlite3.connect(str(dbp), timeout=15)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
            fn(conn)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_bridge.refresh_boards", exc)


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
            out = []
            for r in rows:
                # K680：待审批说明也先脱敏（审批人要看任务内容，但不能把密钥明文塞进状态接口）
                raw_prompt = str(r["prompt"] or "")
                try:
                    from ..memory import privacy as _privacy
                    prompt = _privacy.redact_clip(raw_prompt, 600, enabled=True) if raw_prompt else ""
                except Exception:
                    prompt = raw_prompt[:600]
                out.append({"task_id": r["id"], "platform": r["platform"], "prompt": prompt,
                            "cwd": r["cwd"], "project_name": _project_name(r["cwd"]),
                            "created_at": r["created_at"],
                            "model": r["model"] or "", "reasoning_effort": r["reasoning_effort"] or ""})
            return out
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
            _sync_card_status(conn, task_id, "cancelled")
            conn.commit()
            _refresh_boards()
            return {"ok": True, "task_id": task_id, "decision": "reject", "status": "cancelled"}
        # 先确认 Hub 脚本可加载，再写库放行，避免状态改成 queued 却没人执行
        _load_hub_module()
        conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=? AND status='waiting_approval'",
                     (now, task_id))
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.approved", "approved_by_deskpet_ui" + (f" | {note}" if note else ""), now))
        _sync_card_status(conn, task_id, "queued")
        conn.commit()
        _refresh_boards()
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
    conn = None
    ok = False
    try:
        conn = sqlite3.connect(db_path, timeout=15)
        conn.execute("PRAGMA busy_timeout=5000")
        now = int(time.time() * 1000)
        conn.execute("UPDATE tasks SET status='failed', error=?, updated_at=? WHERE id=? AND status IN ('queued','running')",
                     (error[:1000], now, task_id))
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.failed", error[:300], now))
        _sync_card_status(conn, task_id, "failed")
        conn.commit()
        ok = True
    except Exception as exc:  # noqa: BLE001
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        _log_exc("assistant.hub_bridge.mark_failed", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if ok:
        _refresh_boards()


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
        last_id = max(0, int(last_id))
        limit = max(1, min(int(limit), 500))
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
                "WHERE e.id>? ORDER BY e.id ASC LIMIT ?", (last_id, limit)).fetchall()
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


# ---------- K315：任务总板 / 待确认问题只读快照（供总管提示词与桌宠极简任务登记） ----------

_PLATFORM_LABELS = {
    "workbuddy": _nick.label("workbuddy"), "qoder_cn": _nick.label("qoder_cn"),
    "doubao": _nick.label("doubao"), "xiaohuanxiong": _nick.label("xiaohuanxiong"),
}
_STATUS_LABELS = {
    "running": "进行中", "queued": "进行中", "waiting_approval": "待审批",
    "done": "已完成", "failed": "失败", "cancelled": "已搁置",
}
# K323 气泡状态短标签（派活 / 待审批 / 完成 / 失败 / 搁置）。
_BUBBLE_STATUS_LABELS = {
    "queued": "进行中", "running": "进行中", "waiting_approval": "待审批",
    "done": "完成", "failed": "失败", "cancelled": "搁置",
}


_PROBE_TASK_PATTERNS = (
    "reply only ok", "only reply ok", "只回复 ok", "只回复ok", "回复ok即可",
    "xhx_bridge_ok", "lead_doubao_check", "lead_qoder_check", "lead_workbuddy_check",
    "lead_xiaohuanxiong_check", "lead_", "deskpet_real", "k315_real_day",
    "deskpet-connect", "connectivity check", "p0_", "p1_", "p2_", "p3_", "p4_",
)


def is_probe_task(prompt: str) -> bool:
    """K322：过滤探活/测试任务，避免旧 smoke 任务进手帐、小票和状态气泡。"""
    t = " ".join(str(prompt or "").split()).lower()
    if not t:
        return True
    for pat in _PROBE_TASK_PATTERNS:
        if pat in t:
            # lead_ 泛匹配只认形如 lead_xxx_check 的短探活句，避免误杀正常“帮我检查 lead”任务
            if pat == "lead_":
                import re as _re
                if _re.search(r"lead_[a-z0-9_]+_check", t):
                    return True
                continue
            if pat in ("p0_", "p1_", "p2_", "p3_", "p4_"):
                import re as _re
                if _re.match(r"^" + pat, t):
                    return True
                continue
            return True
    return False


# K680：照 Shimejiko 1.5 的四阈值降噪（只读任务元数据，不碰任务本身）。
# - 完成 <8 秒只闪光（sparkle）；完成 >=8 秒才正常欢呼（cheer）；超过 3 分钟额外撒彩带（confetti）；
# - 待审批只在刚进入的 20 秒内招手（needs_you），之后转静默（气泡仍列出，状态仍是待审批）；
# - 隐藏 / 共享屏幕 / 演示 / 运行中 / 失败 / 搁置统一 quiet（调用方传 silent=True）。
BUBBLE_SPARKLE_MS = 8_000
BUBBLE_NEEDS_YOU_MS = 20_000
BUBBLE_CONFETTI_MS = 180_000
BUBBLE_TIERS = ("quiet", "sparkle", "cheer", "needs_you")


def _safe_ms(v, default: int = 0) -> int:
    if isinstance(v, bool) or v is None:
        return default
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(0, n)


def bubble_tier(status: str, elapsed_ms=0, waiting_ms=0, silent: bool = False) -> tuple[str, str]:
    """K680 纯函数：任务状态 + 耗时 → (tier, celebrate)。

    tier ∈ quiet / sparkle / cheer / needs_you；celebrate ∈ "" / sparkle / cheer / confetti / wave。
    阈值：elapsed < 8s 只 sparkle；>=8s 才 cheer；>3min 才 confetti；待审批 20s 内 needs_you。
    """
    if silent:
        return "quiet", ""
    st = str(status or "").strip().lower()
    if st == "waiting_approval":
        if _safe_ms(waiting_ms) <= BUBBLE_NEEDS_YOU_MS:
            return "needs_you", "wave"
        return "quiet", ""
    if st == "done":
        e = _safe_ms(elapsed_ms)
        if e < BUBBLE_SPARKLE_MS:
            return "sparkle", "sparkle"
        if e > BUBBLE_CONFETTI_MS:
            return "cheer", "confetti"
        return "cheer", "cheer"
    return "quiet", ""


def _project_name(cwd) -> str:
    """只暴露项目文件夹名，不暴露完整路径。"""
    s = str(cwd or "").strip().replace("\\", "/").rstrip("/")
    if not s:
        return ""
    name = s.rsplit("/", 1)[-1].strip()
    return name[:60]


def _bubble_title(raw_prompt: str) -> str:
    """气泡标题：先脱敏再截 36 字，绝不回显完整 prompt 或密钥明文。"""
    raw = " ".join(str(raw_prompt or "").split())
    if not raw:
        return ""
    try:
        from ..memory import privacy as _privacy
        return _privacy.redact_clip(raw, 36, enabled=True)
    except Exception:
        return raw[:35] + ("…" if len(raw) > 35 else "")


def recent_task_bubbles(limit: int = 6, silent: bool = False, now_ms: int | None = None) -> list[dict]:
    """K323/K680：最近任务状态气泡（只读 Hub tasks，不含 prompt 全文/成本/密钥）。

    真实 hub.sqlite3 的 tasks 表没有 token/cost 字段，所以气泡只展示：
    状态 + 工作台昵称 + 标题 + 耗时，不编造成本。
    K680 增加 tier / celebrate / privacy="project_name_only" / project_name 字段；
    旧字段（task_id/platform/nickname/platform_label/title/status/status_label/created_at/updated_at/
    elapsed_ms/error）全部保留兼容。silent=True（隐藏/共享屏幕/演示）时全部 tier=quiet。
    """
    try:
        limit = max(1, min(int(limit), 20))
    except Exception:
        limit = 6
    conn = None
    try:
        conn = _hub_read_conn()
        if not conn or not _has_table(conn, "tasks"):
            return []
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if not {"id", "platform", "prompt", "status"}.issubset(cols):
            return []
        created_col = "created_at" if "created_at" in cols else "0"
        updated_col = "updated_at" if "updated_at" in cols else created_col
        error_col = "error" if "error" in cols else "''"
        cwd_col = "cwd" if "cwd" in cols else "''"
        order_col = "updated_at" if "updated_at" in cols else ("created_at" if "created_at" in cols else "rowid")
        rows = conn.execute(
            f"SELECT id, platform, prompt, status, {created_col} AS created_at, "
            f"{updated_col} AS updated_at, {error_col} AS error, {cwd_col} AS cwd "
            f"FROM tasks ORDER BY {order_col} DESC LIMIT ?", (max(limit * 6, 40),)).fetchall()
        now = _safe_ms(now_ms, int(time.time() * 1000)) if now_ms is not None else int(time.time() * 1000)
        out = []
        for r in rows:
            if len(out) >= limit:
                break
            if is_probe_task(r["prompt"]):
                continue
            raw = " ".join(str(r["prompt"] or "").split())
            title = _bubble_title(raw)
            st = str(r["status"] or "").strip() or "queued"
            created = _safe_ms(r["created_at"], 0)
            updated = _safe_ms(r["updated_at"], 0) or created or now
            end = updated if st in ("done", "failed", "cancelled") else now
            elapsed = max(0, end - created) if created else 0
            waiting = max(0, now - updated) if updated else 0
            tier, celebrate = bubble_tier(st, elapsed, waiting, silent=bool(silent))
            platform = str(r["platform"] or "").strip().lower()
            try:
                cwd = r["cwd"] or ""
            except Exception:
                cwd = ""
            out.append({
                "task_id": str(r["id"] or ""),
                "platform": platform,
                "nickname": _nick.nickname(platform),
                "platform_label": _nick.label(platform),
                "title": title or ("任务 " + str(r["id"] or "")),
                "status": st,
                "status_label": _BUBBLE_STATUS_LABELS.get(st, st or "未知"),
                "created_at": created,
                "updated_at": updated,
                "elapsed_ms": elapsed,
                "error": str(r["error"] or "")[:160],
                # K680：四阈值降噪 + 只暴露项目文件夹名
                "tier": tier,
                "celebrate": celebrate,
                "privacy": "project_name_only",
                "project_name": _project_name(cwd),
            })
        return out
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()


_WORK_DONE_FRESH_MS = 10 * 60 * 1000     # 完成后只亮 10 分钟
_WORK_FAILED_FRESH_MS = 30 * 60 * 1000   # 失败后亮 30 分钟，方便回看

# K668：头顶状态小标用——把任务标题归成 4 种「我在干嘛」：查资料 / 写东西 / 用电脑 / 思考。
# 只看标题（recent_task_bubbles 本来就不吐 prompt 全文），关键词按命中长度累加，同分按下列顺序。
_WORK_ACTIVITY_RULES = (
    ("searching", "查资料", (
        "搜索", "搜一下", "搜一搜", "搜下", "查资料", "查一下", "查查", "查询", "检索", "调研",
        "找资料", "找一下", "百度", "谷歌", "google", "search", "research", "arxiv", "wiki", "浏览网页")),
    ("writing", "写东西", (
        "写一篇", "写一份", "写个", "写一下", "写点", "帮我写", "写封", "写邮件", "文案", "改写",
        "润色", "翻译", "总结", "报告", "稿子", "文章", "周报", "日报", "笔记", "纪要", "大纲",
        "draft", "write", "rewrite", "translate", "outline")),
    ("computer", "用电脑", (
        "电脑", "终端", "命令行", "命令", "运行", "执行", "部署", "构建", "打包", "编译", "安装",
        "下载", "文件", "文件夹", "代码", "程序", "bug", "修复", "调试", "脚本", "浏览器", "网页",
        "截图", "自动化", "操作", "点击", "python", "node", "npm", "git", "powershell", "shell",
        "bash", "sql", "数据库", "表格", "excel", "exe", "api")),
)


def classify_work_activity(text: str) -> tuple[str, str]:
    """K668：任务标题 → (activity, activity_label)，四类：查资料 / 写东西 / 用电脑 / 思考。

    命中关键词长度累加取最高分；同分按 查资料 → 写东西 → 用电脑 的固定顺序；都没命中就是思考。
    纯函数、不读库、不抛错，前端和单测都可直接调。
    """
    t = str(text or "").strip().lower()
    best = ("thinking", "思考", 0)
    if t:
        for cat, label, kws in _WORK_ACTIVITY_RULES:
            score = sum(len(k) for k in kws if k in t)
            if score > best[2]:
                best = (cat, label, score)
    return best[0], best[1]


def work_status(now_ms: int | None = None) -> dict:
    """K331：桌宠侧栏的「工作台状态胶囊」（只读 Hub，不暴露 prompt 全文）。

    状态优先级：waiting_approval（等你点一下）→ running/queued（正在干活）
    → 最近的 failed/done（只亮一小会儿）→ idle。总管没启用时返回 off，前端隐藏。
    这是下午调研 HermesPet/dsh-pet「桌宠跟着 agent 状态变」的本地低风险版：
    只挂一小条状态 + 图标，不改桌宠主状态机，也不打断你的操作。
    """
    enabled = False
    try:
        from .. import settings_store as _ss
        enabled = str(_ss.get("assistant.enabled", False)).strip().lower() not in (
            "", "0", "false", "off", "no", "none")
    except Exception:
        enabled = False
    base = {"enabled": enabled, "state": "idle" if enabled else "off", "label": "",
            "title": "", "task_id": "", "nickname": "", "platform": "",
            "platform_label": "", "status_label": "", "updated_at": 0, "elapsed_ms": 0,
            "activity": "", "activity_label": "",
            "waiting_count": 0, "working_count": 0, "active_items": []}
    if not enabled:
        return base
    rows = recent_task_bubbles(20)
    waiting_rows = [r for r in rows if str(r.get("status") or "") == "waiting_approval"]
    working_rows = [r for r in rows if str(r.get("status") or "") in ("running", "queued")]
    waiting_count = len(waiting_rows)
    working_count = len(working_rows)
    active_items = [{
        "task_id": str(r.get("task_id") or ""), "title": str(r.get("title") or ""),
        "nickname": str(r.get("nickname") or "总管"), "status": str(r.get("status") or ""),
        "status_label": str(r.get("status_label") or ""),
    } for r in (waiting_rows + working_rows)[:5]]
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    pick = None
    state = ""
    for r in rows:
        st = str(r.get("status") or "")
        if st == "waiting_approval":
            pick, state = r, "waiting"
            break
        if st in ("running", "queued"):
            pick, state = r, "working"
            break
    if pick is None:
        for r in rows:
            st = str(r.get("status") or "")
            age = max(0, now - int(r.get("updated_at") or 0))
            if st == "failed" and age <= _WORK_FAILED_FRESH_MS:
                pick, state = r, "failed"
                break
            if st == "done" and age <= _WORK_DONE_FRESH_MS:
                pick, state = r, "done"
                break
    if pick is None:
        return {**base, "waiting_count": waiting_count, "working_count": working_count,
                "active_items": active_items}
    nick = str(pick.get("nickname") or "总管")
    if state == "working":
        label = f"{nick}正在干活"
    elif state == "waiting":
        label = f"{nick}等你点一下"
    elif state == "done":
        label = f"{nick}刚忙完"
    else:
        label = f"{nick}这次没干成"
    # K668：头顶状态小标——灯光管语气，小标管「我在干嘛」；只从标题归类，不额外读库。
    act_id, act_label = classify_work_activity(str(pick.get("title") or ""))
    return {**base, "state": state, "label": label,
            "title": str(pick.get("title") or ""),
            "task_id": str(pick.get("task_id") or ""),
            "nickname": nick, "platform": str(pick.get("platform") or ""),
            "platform_label": str(pick.get("platform_label") or ""),
            "status_label": str(pick.get("status_label") or ""),
            "updated_at": int(pick.get("updated_at") or 0),
            "elapsed_ms": int(pick.get("elapsed_ms") or 0),
            "activity": act_id, "activity_label": act_label,
            "waiting_count": waiting_count, "working_count": working_count,
            "active_items": active_items}


def _has_table(conn, name: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except Exception:
        return False


def _hub_read_conn():
    dbp = _db_path()
    if not dbp.exists():
        return None
    conn = sqlite3.connect(str(dbp), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def task_board_rows(limit: int = 100) -> list[dict]:
    """只读返回任务卡的极简登记行（标题/平台/状态/更新时间），不读原始对话与详情。"""
    try:
        limit = max(1, min(int(limit), 500))
    except Exception:
        limit = 100
    conn = None
    try:
        conn = _hub_read_conn()
        if not conn or not _has_table(conn, "task_cards"):
            return []
        # K681：把“会话是为哪个任务而开”一并带出；旧库还没有绑定列时安全回落
        sess_bind = False
        try:
            scols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            sess_bind = {"thread_id", "task_title", "reuse_count"} <= scols
        except Exception:
            sess_bind = False
        if sess_bind:
            rows = conn.execute(
                "SELECT c.thread_id, c.platform, c.title, c.goal, c.summary, c.status AS card_status, "
                "c.latest_task_id, c.updated_at, c.created_at, c.artifacts_json, c.session_id, "
                "t.status AS task_status, s.task_title AS session_task_title, "
                "s.reuse_count AS session_reuse_count "
                "FROM task_cards c LEFT JOIN tasks t ON t.id=c.latest_task_id "
                "LEFT JOIN sessions s ON s.session_id=c.session_id "
                "ORDER BY c.updated_at DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT c.thread_id, c.platform, c.title, c.goal, c.summary, c.status AS card_status, "
                "c.latest_task_id, c.updated_at, c.created_at, c.artifacts_json, "
                "'' AS session_id, t.status AS task_status, '' AS session_task_title, "
                "0 AS session_reuse_count "
                "FROM task_cards c LEFT JOIN tasks t ON t.id=c.latest_task_id "
                "ORDER BY c.updated_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            st = (r["task_status"] or r["card_status"] or "").strip()
            out.append({
                "thread_id": r["thread_id"], "platform": r["platform"], "title": r["title"] or "",
                "goal": r["goal"] or "", "summary": r["summary"] or "", "status": st,
                "status_label": _STATUS_LABELS.get(st, st or "未知"),
                "latest_task_id": r["latest_task_id"] or "", "updated_at": r["updated_at"] or 0,
                "created_at": r["created_at"] or 0,
                "session_id": (r["session_id"] if "session_id" in r.keys() else "") or "",
                "session_task_title": (r["session_task_title"] if "session_task_title" in r.keys() else "") or "",
                "session_reuse_count": int((r["session_reuse_count"] if "session_reuse_count" in r.keys() else 0) or 0),
            })
        return out
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()


def pending_clarification() -> dict | None:
    conn = None
    try:
        conn = _hub_read_conn()
        if not conn or not _has_table(conn, "task_clarifications"):
            return None
        row = conn.execute(
            "SELECT * FROM task_clarifications WHERE resolved=0 ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        if int(row["expires_at"] or 0) <= int(time.time() * 1000):
            return None
        try:
            cands = json.loads(row["candidates_json"] or "[]")
        except Exception:
            cands = []
        return {"id": row["id"], "question": row["question"], "candidates": cands,
                "created_at": row["created_at"], "expires_at": row["expires_at"]}
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()


def task_board_snapshot(limit: int = 12) -> dict:
    rows = task_board_rows(500)
    counts = {"total": len(rows), "running": 0, "waiting_approval": 0, "done": 0, "failed": 0, "cancelled": 0}
    for r in rows:
        st = r["status"]
        if st in ("running", "queued"):
            counts["running"] += 1
        elif st in counts:
            counts[st] += 1
    return {"total": len(rows), "counts": counts, "recent": rows[:max(1, int(limit))],
            "pending_clarification": pending_clarification()}


def board_prompt_text(limit: int = 12) -> str:
    """总管每轮注入的紧凑任务总板（只含一行摘要 + 待确认问题，不含任务全文）。"""
    try:
        snap = task_board_snapshot(limit)
    except Exception:
        return ""
    if not snap.get("total") and not snap.get("pending_clarification"):
        return ""
    c = snap["counts"]
    head = (f"【任务总板】共 {c['total']} 个任务（进行中 {c['running']} / 待审批 {c['waiting_approval']} / "
            f"已完成 {c['done']} / 搁置·失败 {c['failed'] + c['cancelled']}）")
    row_lines: list[str] = []
    for r in snap["recent"]:
        up = time.strftime("%m-%d %H:%M", time.localtime(float(r["updated_at"] or 0) / 1000.0))
        sess = str(r.get("session_id") or "")
        line = (f"- {r['thread_id']}｜{_PLATFORM_LABELS.get(r['platform'], r['platform'])}｜"
                f"{str(r['title'] or '')[:36]}｜{r['status_label']}｜{up}")
        if sess:
            line += f"｜会话 {sess}"
        row_lines.append(line)
    rest = int(snap["total"]) - len(snap["recent"])
    tail_lines: list[str] = [
        "用法：用户提到/指代某个任务时用 search_tasks(query) 或 get_task_card(thread_id) 查看任务卡；"
        "项目名=动作+对象短名（≤18字，重名自动带·2），派新任务时在 dispatch_task 传 title（如“整理本周周报”），"
        "改名用 rename_task(thread_id,title)；"
        "同一任务续派必须 resume_task(task_id, prompt) 或 dispatch_task(task_ref=thread_id, session 留空)，"
        "Hub 会复用该任务已开的会话，禁止每句话 session=new 新开窗口；只有明确另开才 force_new=true；"
        "新任务才 dispatch_task（session 留空/auto）；不确定是哪个任务时调用 ask_task_clarification 向用户确认，不能猜。"]
    pc = snap.get("pending_clarification")
    if pc:
        cand_txt = "、".join(
            f"{x.get('thread_id','')}《{str(x.get('title',''))[:24]}》({x.get('status','')})"
            for x in (pc.get("candidates") or []) if isinstance(x, dict)) or "（无候选）"
        tail_lines.append(
            f"【待确认问题】还没得到用户回答：“{str(pc.get('question',''))[:160]}”。候选：{cand_txt}。"
            "若用户回答“是/对”→确认对应候选并先调用 clear_task_clarification；“不是/不知道”→继续问细节或重列候选；不要猜。")
    # K681：先给用法与待确认问题留足预算；任务行放不下就截断并注明还有多少条，保证续派规则不被 1600 字上限切掉
    budget = 1600 - len(head) - 1 - sum(len(t) + 1 for t in tail_lines)
    chosen: list[str] = []
    used = 0
    dropped = 0
    for idx, line in enumerate(row_lines):
        left = len(row_lines) - idx
        remaining_after = rest + left - 1
        reserve = (len(f"- （还有 {remaining_after} 个任务，调用 list_task_board 查看）") + 1) if remaining_after > 0 else 0
        if used + len(line) + 1 + reserve <= budget:
            chosen.append(line)
            used += len(line) + 1
        else:
            dropped = rest + left
            break
    if dropped:
        chosen.append(f"- （还有 {dropped} 个任务，调用 list_task_board 查看）")
    elif rest > 0:
        chosen.append(f"- （还有 {rest} 个任务，调用 list_task_board 查看）")
    lines = [head] + chosen + tail_lines
    text = "\n".join(lines)
    if len(text) > 1600:
        text = text[:1590] + "…"
    return text