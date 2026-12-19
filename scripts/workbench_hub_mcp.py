"""K303 Workbench Hub 最小 MCP Server（P0 验证版，mock 执行器）。

目标：给总管（WorkBuddy / 豆包）提供一组确定性的本地 MCP 工具，先验证
“总管能发现并调用工具 -> Hub 记账 -> 返回 task_id/状态”的完整链路。
真实下级执行器（Qoder/豆包/小浣熊）在 P1 接入，本文件不伪装已经派给真实工作台。

协议：MCP stdio，newline-delimited JSON-RPC 2.0（同时兼容 Content-Length 帧）。
运行：python scripts/workbench_hub_mcp.py
数据：默认 F:\\AITools\\hub-data\\hub.sqlite3，可用环境变量 WORKBENCH_HUB_DB 覆盖。
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

SERVER_NAME = "workbench-hub"
SERVER_VERSION = "0.1.0"
DEFAULT_DB = Path(os.environ.get("WORKBENCH_HUB_DB", r"F:\AITools\hub-data\hub.sqlite3"))

PLATFORMS = {
    "workbuddy": {"label": "WorkBuddy", "available": True, "capabilities": ["docs", "ppt", "research", "coding"]},
    "qoder_cn": {"label": "Qoder CN", "available": True, "capabilities": ["coding", "refactor", "tests"]},
    "doubao": {"label": "豆包", "available": True, "capabilities": ["general", "office", "research", "coding"]},
    "xiaohuanxiong": {"label": "商汤小浣熊", "available": False, "capabilities": ["excel", "data_analysis", "ppt"],
                      "note": "Web 桥接尚未接入；P0 阶段不可派发"},
}

DANGEROUS = ("发送邮件", "发邮件", "发送消息", "发布", "付款", "支付", "删除", "提交表单", "下单", "转账", "授权", "购买")
TERMINAL = ("done", "failed", "cancelled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  alias TEXT DEFAULT '',
  title TEXT DEFAULT '',
  cwd TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  session_id TEXT NOT NULL,
  parent_task_id TEXT DEFAULT '',
  prompt TEXT NOT NULL,
  cwd TEXT DEFAULT '',
  files_json TEXT DEFAULT '[]',
  status TEXT NOT NULL,
  requires_approval INTEGER DEFAULT 0,
  executor TEXT DEFAULT 'mock',
  result TEXT DEFAULT '',
  error TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  type TEXT NOT NULL,
  detail TEXT DEFAULT '',
  at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  path TEXT DEFAULT '',
  kind TEXT DEFAULT '',
  title TEXT DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tool TEXT NOT NULL,
  args_summary TEXT DEFAULT '',
  result_summary TEXT DEFAULT '',
  at INTEGER NOT NULL
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def short_hash(text: str, n: int = 8) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def needs_approval(prompt: str, risk: str | None = None) -> bool:
    if risk and risk.lower() in ("high", "critical"):
        return True
    return any(w in (prompt or "") for w in DANGEROUS)


class Hub:
    def __init__(self, db_path: Path = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _event(self, task_id: str, event_type: str, detail: str = ""):
        self.conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                          (task_id, event_type, detail, now_ms()))

    def _audit(self, tool: str, args: dict, result: dict):
        args_summary = json.dumps(args, ensure_ascii=False)[:500]
        result_summary = json.dumps(result, ensure_ascii=False)[:500]
        self.conn.execute("INSERT INTO tool_audit(tool,args_summary,result_summary,at) VALUES(?,?,?,?)",
                          (tool, args_summary, result_summary, now_ms()))
        self.conn.commit()

    def _row_task(self, task_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return None
        task = dict(row)
        task["files"] = json.loads(task.pop("files_json") or "[]")
        task["events"] = [dict(r) for r in self.conn.execute(
            "SELECT type, detail, at FROM events WHERE task_id=? ORDER BY id", (task_id,)).fetchall()]
        return task

    def _get_session(self, platform: str, session: str) -> str:
        if not session or session == "new":
            sid = "sess_" + short_hash(f"{platform}|{time.time_ns()}|{os.urandom(8).hex()}", 10)
            now = now_ms()
            self.conn.execute(
                "INSERT INTO sessions(session_id,platform,alias,title,cwd,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (sid, platform, "", "", "", now, now))
            return sid
        row = self.conn.execute(
            "SELECT session_id FROM sessions WHERE session_id=? AND platform=? OR alias=? AND platform=?",
            (session, platform, session, platform)).fetchone()
        if not row:
            raise ValueError(f"SESSION_NOT_FOUND: platform={platform} session={session}")
        return row["session_id"]

    def list_workbenches(self) -> dict:
        items = []
        for platform, meta in PLATFORMS.items():
            items.append({
                "platform": platform,
                "label": meta["label"],
                "available": meta["available"],
                "executor": "mock" if meta["available"] else "unavailable",
                "capabilities": meta["capabilities"],
                **({"note": meta["note"]} if "note" in meta else {}),
            })
        res = {"mode": "mock", "workbenches": items}
        self._audit("list_workbenches", {}, res)
        return res

    def list_sessions(self, platform: str, query: str = "") -> dict:
        if platform not in PLATFORMS:
            raise ValueError(f"UNKNOWN_PLATFORM: {platform}")
        q = f"%{query.strip()}%"
        rows = self.conn.execute(
            "SELECT session_id, platform, alias, title, cwd, updated_at FROM sessions "
            "WHERE platform=? AND (alias LIKE ? OR title LIKE ? OR session_id LIKE ?) ORDER BY updated_at DESC LIMIT 50",
            (platform, q, q, q)).fetchall()
        res = {"platform": platform, "sessions": [dict(r) for r in rows]}
        self._audit("list_sessions", {"platform": platform, "query": query}, res)
        return res

    def dispatch_task(self, platform: str, prompt: str, session: str = "new", cwd: str = "",
                      files: list | None = None, risk: str = "low", parent_task_id: str = "") -> dict:
        if platform not in PLATFORMS:
            raise ValueError(f"UNKNOWN_PLATFORM: {platform}")
        meta = PLATFORMS[platform]
        if not meta["available"]:
            raise ValueError(f"PLATFORM_UNAVAILABLE: {platform} ({meta.get('note', '')})")
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("EMPTY_PROMPT")
        files = files or []
        if not isinstance(files, list):
            raise ValueError("FILES_MUST_BE_LIST")
        sid = self._get_session(platform, session)
        tid = "task_" + short_hash(f"{platform}|{sid}|{time.time_ns()}|{os.urandom(6).hex()}", 12)
        approval = 1 if needs_approval(prompt, risk) else 0
        status = "waiting_approval" if approval else "done"
        now = now_ms()
        self.conn.execute(
            "INSERT INTO tasks(id,platform,session_id,parent_task_id,prompt,cwd,files_json,status,requires_approval,"
            "executor,result,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, platform, sid, parent_task_id, prompt, cwd, json.dumps(files, ensure_ascii=False),
             status, approval, "mock", "", "", now, now))
        self.conn.execute("UPDATE sessions SET updated_at=?, title=CASE WHEN title='' THEN ? ELSE title END WHERE session_id=?",
                          (now, prompt[:60], sid))
        self._event(tid, "created", f"platform={platform} session={sid} approval={approval} risk={risk}")
        if approval:
            self._event(tid, "approval.required", "需要用户在桌宠 UI 明确确认后才能执行")
            self.conn.commit()
        else:
            self._event(tid, "task.started", "executor=mock")
            result = json.dumps({
                "mock": True,
                "platform": platform,
                "session_id": sid,
                "reply": f"[MOCK:{platform}] 已收到任务，真实执行器将在 P1 接入：{prompt[:200]}",
            }, ensure_ascii=False)
            self.conn.execute("UPDATE tasks SET result=?, updated_at=? WHERE id=?", (result, now_ms(), tid))
            self._event(tid, "task.completed", "mock")
            self.conn.commit()
        res = {"task_id": tid, "status": status, "platform": platform, "session_id": sid,
               "requires_approval": bool(approval), "executor": "mock", "mock": True}
        self._audit("dispatch_task", {"platform": platform, "prompt": prompt, "session": session,
                                      "risk": risk}, res)
        return res

    def get_task(self, task_id: str) -> dict:
        task = self._row_task(task_id)
        if not task:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        res = {"task": task}
        self._audit("get_task", {"task_id": task_id}, {"status": task["status"]})
        return res

    def wait_task(self, task_id: str, timeout_s: float = 30.0) -> dict:
        if not self._row_task(task_id):
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        timeout_s = max(0.0, min(float(timeout_s), 60.0))
        deadline = time.time() + timeout_s
        task = None
        while True:
            task = self._row_task(task_id)
            if task and task["status"] in TERMINAL:
                break
            if time.time() >= deadline:
                break
            time.sleep(0.25)
        res = {"task": task, "timed_out": bool(task and task["status"] not in TERMINAL)}
        self._audit("wait_task", {"task_id": task_id, "timeout_s": timeout_s},
                    {"status": task["status"] if task else "", "timed_out": res["timed_out"]})
        return res

    def resume_task(self, task_id: str, prompt: str) -> dict:
        old = self._row_task(task_id)
        if not old:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        if not (prompt or "").strip():
            raise ValueError("EMPTY_PROMPT")
        try:
            res = self.dispatch_task(old["platform"], prompt, session=old["session_id"],
                                     cwd=old["cwd"], parent_task_id=task_id)
        except ValueError as e:
            raise ValueError(f"RESUME_REJECTED: {e}") from e
        res["resumed_from"] = task_id
        self._audit("resume_task", {"task_id": task_id, "prompt": prompt}, res)
        return res

    def cancel_task(self, task_id: str) -> dict:
        task = self._row_task(task_id)
        if not task:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        if task["status"] in TERMINAL:
            res = {"task_id": task_id, "status": task["status"], "changed": False}
        else:
            self.conn.execute("UPDATE tasks SET status='cancelled', updated_at=? WHERE id=?", (now_ms(), task_id))
            self._event(task_id, "task.cancelled", "cancelled_by_hub")
            self.conn.commit()
            res = {"task_id": task_id, "status": "cancelled", "changed": True}
        self._audit("cancel_task", {"task_id": task_id}, res)
        return res

    def list_artifacts(self, task_id: str) -> dict:
        if not self._row_task(task_id):
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        rows = self.conn.execute(
            "SELECT id, task_id, path, kind, title, created_at FROM artifacts WHERE task_id=? ORDER BY created_at",
            (task_id,)).fetchall()
        res = {"task_id": task_id, "artifacts": [dict(r) for r in rows]}
        self._audit("list_artifacts", {"task_id": task_id}, {"count": len(rows)})
        return res

    def get_recent_tasks(self, limit: int = 10) -> dict:
        limit = max(1, min(int(limit), 50))
        rows = self.conn.execute(
            "SELECT id, platform, session_id, status, requires_approval, result, error, created_at, updated_at "
            "FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        res = {"tasks": [dict(r) for r in rows]}
        self._audit("get_recent_tasks", {"limit": limit}, {"count": len(rows)})
        return res


TOOL_DEFS = [
    {
        "name": "list_workbenches",
        "description": "列出所有下级工作台的在线/可用状态、能力标签和执行器模式。派发任务前先调用。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_sessions",
        "description": "列出某个工作台的托管会话，可按别名/标题查询；会话不明确时先用它确认。",
        "inputSchema": {
            "type": "object",
            "properties": {"platform": {"type": "string", "enum": list(PLATFORMS)},
                           "query": {"type": "string", "default": ""}},
            "required": ["platform"], "additionalProperties": False},
    },
    {
        "name": "dispatch_task",
        "description": "向指定工作台新建/恢复会话并异步派发任务，返回 task_id；不会假装真实执行已完成（当前 P0 为 mock 执行器）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": list(PLATFORMS)},
                "prompt": {"type": "string", "description": "给下级工作台的完整任务描述"},
                "session": {"type": "string", "default": "new", "description": "new 或已有 session_id/alias"},
                "cwd": {"type": "string", "default": ""},
                "files": {"type": "array", "items": {"type": "string"}, "default": []},
                "risk": {"type": "string", "enum": ["low", "medium", "high", "critical"], "default": "low"},
            },
            "required": ["platform", "prompt"], "additionalProperties": False},
    },
    {
        "name": "get_task",
        "description": "查询任务当前状态、结果与事件时间线。",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}},
                        "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "wait_task",
        "description": "长轮询等待任务进入终态（最多 60 秒）。",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "timeout_s": {"type": "number", "default": 30}},
            "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "resume_task",
        "description": "在同一托管会话里追加指令（“继续/改一下”）。",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "prompt": {"type": "string"}},
            "required": ["task_id", "prompt"], "additionalProperties": False},
    },
    {
        "name": "cancel_task",
        "description": "请求取消任务；返回 Hub 记录的最新状态。",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}},
                        "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "list_artifacts",
        "description": "列出任务产物（本地路径/链接/类型）。",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}},
                        "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "get_recent_tasks",
        "description": "在上下文压缩或重启后找回最近任务（“刚才那个”）。",
        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 10}},
                        "additionalProperties": False},
    },
]


def call_tool(hub: Hub, name: str, args: dict) -> dict:
    if name == "list_workbenches":
        return hub.list_workbenches()
    if name == "list_sessions":
        return hub.list_sessions(args.get("platform", ""), args.get("query", ""))
    if name == "dispatch_task":
        return hub.dispatch_task(args.get("platform", ""), args.get("prompt", ""),
                                 args.get("session", "new"), args.get("cwd", ""),
                                 args.get("files", []), args.get("risk", "low"))
    if name == "get_task":
        return hub.get_task(args.get("task_id", ""))
    if name == "wait_task":
        return hub.wait_task(args.get("task_id", ""), float(args.get("timeout_s", 30)))
    if name == "resume_task":
        return hub.resume_task(args.get("task_id", ""), args.get("prompt", ""))
    if name == "cancel_task":
        return hub.cancel_task(args.get("task_id", ""))
    if name == "list_artifacts":
        return hub.list_artifacts(args.get("task_id", ""))
    if name == "get_recent_tasks":
        return hub.get_recent_tasks(int(args.get("limit", 10)))
    raise ValueError(f"UNKNOWN_TOOL: {name}")


def read_message(stream) -> dict | None:
    """读一条 JSON-RPC；兼容换行 JSON 与 Content-Length 帧。"""
    while True:
        line = stream.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                return None
            while True:
                h = stream.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return json.loads(body.decode("utf-8"))
        return json.loads(stripped.decode("utf-8"))


def send_message(stream, msg: dict):
    data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stream.write(data + b"\n")
    stream.flush()


def result_ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def result_err(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": str(message)}}


def serve():
    hub = Hub()
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            msg = read_message(stdin)
        except Exception as e:
            print(f"[workbench-hub] parse error: {e}", file=sys.stderr, flush=True)
            break
        if msg is None:
            break
        if "id" not in msg:
            continue
        req_id, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
        try:
            if method == "initialize":
                proto = params.get("protocolVersion") or "2024-11-05"
                send_message(stdout, result_ok(req_id, {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }))
            elif method == "ping":
                send_message(stdout, result_ok(req_id, {}))
            elif method == "tools/list":
                send_message(stdout, result_ok(req_id, {"tools": TOOL_DEFS}))
            elif method == "tools/call":
                name = params.get("name", "")
                args = params.get("arguments") or {}
                try:
                    res = call_tool(hub, name, args)
                    send_message(stdout, result_ok(req_id, {
                        "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                        "isError": False,
                    }))
                except Exception as e:
                    send_message(stdout, result_ok(req_id, {
                        "content": [{"type": "text", "text": json.dumps(
                            {"error": type(e).__name__, "message": str(e)}, ensure_ascii=False)}],
                        "isError": True,
                    }))
            else:
                send_message(stdout, result_err(req_id, -32601, f"Method not found: {method}"))
        except Exception as e:
            send_message(stdout, result_err(req_id, -32603, f"{type(e).__name__}: {e}"))


if __name__ == "__main__":
    serve()