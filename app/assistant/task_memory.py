"""K315：桌宠端极简任务登记薄。

只从 Workbench Hub 任务卡同步「哪天、哪个平台、什么任务、什么状态」四项，
不保存任务目标、总结、原始对话、工具日志或产物详情——详情由总管按需读任务卡。
记录按 thread_id 幂等更新，跨会话/跨天持久；用于普通聊天注入和用户随口问任务状态。
"""
from __future__ import annotations

import time

from .. import db

_PLATFORM_LABELS = {
    "workbuddy": "WorkBuddy", "qoder_cn": "Qoder CN", "doubao": "豆包", "xiaohuanxiong": "小浣熊",
}

STATUS_LABEL = {
    "running": "进行中", "queued": "进行中", "waiting_approval": "进行中（待审批）",
    "done": "已完成", "cancelled": "已搁置", "failed": "未完成（失败）",
}


def _label_for(raw: str, fallback: str = "") -> str:
    key = (raw or "").strip().lower()
    return STATUS_LABEL.get(key, (fallback or raw or "未知").strip())


def _day_of_ms(ts_ms) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ts_ms or 0) / 1000.0))
    except Exception:
        return time.strftime("%Y-%m-%d", time.localtime())


def _ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS assistant_task_ledger ("
        "thread_id TEXT PRIMARY KEY, platform TEXT DEFAULT '', title TEXT DEFAULT '', "
        "status TEXT DEFAULT '', status_label TEXT DEFAULT '', started_day TEXT DEFAULT '', "
        "updated_at INTEGER DEFAULT 0, synced_at INTEGER NOT NULL)"
    )


def sync_task_ledger() -> int:
    """从 Hub 任务卡同步极简登记（只读 Hub；不改 Hub 库）。返回本次更新条数。"""
    try:
        from . import hub_bridge
        rows = hub_bridge.task_board_rows(200)
    except Exception:
        rows = []
    if not rows:
        return 0
    conn = None
    try:
        conn = db.get_conn()
        with db._lock:
            _ensure_table(conn)
            now = int(time.time() * 1000)
            n = 0
            for r in rows:
                tid = str(r.get("thread_id") or "").strip()
                if not tid:
                    continue
                title = " ".join(str(r.get("title") or "").split())[:80]
                raw_st = str(r.get("status") or "")
                label = _label_for(raw_st, str(r.get("status_label") or ""))
                started = _day_of_ms(r.get("created_at")) if r.get("created_at") else _day_of_ms(now)
                conn.execute(
                    "INSERT INTO assistant_task_ledger(thread_id,platform,title,status,status_label,started_day,updated_at,synced_at) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(thread_id) DO UPDATE SET "
                    "platform=excluded.platform, title=excluded.title, status=excluded.status, "
                    "status_label=excluded.status_label, started_day=excluded.started_day, "
                    "updated_at=excluded.updated_at, synced_at=excluded.synced_at",
                    (tid, str(r.get("platform") or ""), title, raw_st, label, started,
                     int(r.get("updated_at") or 0), now))
                n += 1
            conn.commit()
            return n
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return 0


def ledger_rows(limit: int = 20) -> list[dict]:
    try:
        limit = max(1, min(int(limit), 100))
        conn = db.get_conn()
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_task_ledger'").fetchone()
        if not exists:
            return []
        rows = conn.execute(
            "SELECT thread_id, platform, title, status, status_label, started_day, updated_at "
            "FROM assistant_task_ledger ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def ledger_block(limit: int = 20) -> str:
    """普通聊天注入块：只给日期+任务名+状态，明确要求不编造详情。"""
    rows = ledger_rows(limit)
    notes_block = ""
    try:
        from . import hub_bridge
        notes_block = hub_bridge.workspace_notes_text(3) or ""
    except Exception:
        notes_block = ""
    if not rows and not notes_block:
        return ""
    lines = ["\n\n【工作任务登记·只记状态】下面只知道日期、任务名和状态；具体做到哪、做了什么、材料在哪，"
             "你都不知道也不要编。对方问任务细节或要材料时，简短说明具体进展得问总管/让总管查任务卡，"
             "你可以顺手报一下这里记的状态。"]
    for r in rows:
        plat = _PLATFORM_LABELS.get(str(r.get("platform") or ""), str(r.get("platform") or ""))
        day = str(r.get("started_day") or "")
        title = " ".join(str(r.get("title") or "").split())[:36] or "未命名任务"
        st = str(r.get("status_label") or "未知")
        lines.append(f"- {day} {plat}《{title}》：{st}")
    if notes_block:
        lines.append("")
        lines.append(notes_block)
    return "\n".join(lines)