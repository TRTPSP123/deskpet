"""豆包 CLI ACP（Agent Client Protocol）最小客户端。

用途：豆包 CLI 没有 `--mcp-config`，只能通过 `doubao acp serve` 的 `session/new`
把 Workbench Hub 作为 MCP Server 挂进去。本客户端只实现总管需要的最小面：
initialize / session/new / session/load / session/prompt，以及
`session/request_permission` 的确定性权限策略：

- 只自动允许名称里包含已配置 MCP Server 名（默认 workbench_hub）的工具调用，
  即总管只能通过 Hub 派活；高风险动作仍由 Hub 停在 waiting_approval，回桌宠 UI 审批。
- 其它工具（直接改文件、跑 shell 等）一律拒绝，不让总管绕过 Hub。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections import deque


class AcpError(Exception):
    pass


class AcpTimeout(AcpError):
    pass


class AcpClient:
    def __init__(self, exe: str, cwd: str, timeout_s: int = 240,
                 allowed_tool_names: tuple[str, ...] | list[str] = ("workbench_hub",),
                 model: str = "", effort: str = ""):
        self.exe = str(exe)
        self.cwd = str(cwd)
        self.timeout_s = max(10, int(timeout_s))
        self.allowed_tool_names = [str(x).lower() for x in (allowed_tool_names or ()) if str(x).strip()]
        self.model = str(model or "").strip()
        self.effort = str(effort or "").strip().lower()
        self._proc: subprocess.Popen | None = None
        self._q: queue.Queue = queue.Queue()
        self._next_id = 0
        self._texts: list[str] = []
        self._tools: list[str] = []
        self._stderr: deque[str] = deque(maxlen=60)
        self.permission_events: list[dict] = []
        self.agent_capabilities: dict = {}
        self.agent_info: dict = {}

    # ---------- 进程 / IO ----------
    def serve_command(self) -> list[str]:
        cmd = [self.exe, "acp", "serve"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        return cmd

    def start(self) -> None:
        if self._proc is not None:
            return
        env = dict(os.environ)
        env.setdefault("PYTHONUTF8", "1")
        self._proc = subprocess.Popen(
            self.serve_command(),
            cwd=self.cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._reader, args=(self._proc.stdout, "out"), daemon=True).start()
        threading.Thread(target=self._reader, args=(self._proc.stderr, "err"), daemon=True).start()

    def _reader(self, stream, tag: str) -> None:
        try:
            for line in stream:
                self._q.put((tag, line.rstrip("\r\n")))
        except Exception:
            pass
        finally:
            self._q.put((tag, None))

    def _send(self, obj: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise AcpError("ACP 进程未启动")
        try:
            self._proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        except Exception as exc:  # noqa: BLE001
            raise AcpError(f"ACP stdin 写入失败：{type(exc).__name__}: {exc}") from exc

    def close(self) -> None:
        p = self._proc
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except Exception:
            pass
        try:
            p.wait(timeout=1.5)
        except Exception:
            try:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                               capture_output=True, timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        try:
            if p.stdout:
                p.stdout.close()
        except Exception:
            pass
        try:
            if p.stderr:
                p.stderr.close()
        except Exception:
            pass
        self._proc = None

    def tail_stderr(self) -> str:
        return " | ".join(list(self._stderr)[-6:])[:800]

    # ---------- JSON-RPC ----------
    def _decide_permission(self, params: dict) -> tuple[bool, str, dict]:
        tool = params.get("toolCall") or {}
        title = str(tool.get("title") or "")
        tl = title.lower()
        allowed = False
        if self.allowed_tool_names:
            # 只允许前面声明过的 Hub MCP 工具（标题形如 "workbench_hub / list_workbenches"）；
            # 不能用子串匹配，否则 "workbench_hub_helper_fake" 这类名字会被误放行
            for n in self.allowed_tool_names:
                if tl == n or tl.startswith(n + " /") or tl.startswith(n + "/"):
                    allowed = True
                    break
        options = params.get("options") or []
        want_kinds = ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always")
        chosen = None
        for kind in want_kinds:
            for opt in options:
                if not isinstance(opt, dict):
                    continue
                if opt.get("kind") == kind and opt.get("optionId"):
                    chosen = opt.get("optionId")
                    break
            if chosen:
                break
        # 被拒绝的工具即使客户端只给了 allow 选项，也不能把 options[0] 当拒绝项选中；
        # 找不到 reject_* 时保持 chosen 为空，按 ACP 协议返回 cancelled，绝不误放行。
        ev = {"title": title[:200], "kind": str(tool.get("kind") or ""), "allowed": bool(allowed),
              "option_id": chosen or ""}
        return allowed, chosen or "", ev

    def _handle_agent_request(self, msg: dict) -> None:
        method = msg.get("method") or ""
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            allowed, chosen, ev = self._decide_permission(params)
            self.permission_events.append(ev)
            if chosen:
                self._send({"jsonrpc": "2.0", "id": req_id,
                            "result": {"outcome": {"outcome": "selected", "optionId": chosen}}})
            else:
                self._send({"jsonrpc": "2.0", "id": req_id,
                            "result": {"outcome": {"outcome": "cancelled"}}})
            return
        # 其它 agent -> client 请求一律不支持，避免总管绕过 Hub 直接动本机文件
        self._send({"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32601, "message": f"client method not supported: {method}"}})

    def _handle_update(self, params: dict) -> None:
        upd = params.get("update") or {}
        kind = upd.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = upd.get("content") or {}
            if content.get("type") == "text":
                self._texts.append(str(content.get("text") or ""))
        elif kind == "tool_call":
            title = str(upd.get("title") or "").strip()
            if title and title not in self._tools:
                self._tools.append(title)

    def _request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        if self._proc is None:
            raise AcpError("ACP 进程未启动")
        self._next_id += 1
        rid = self._next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.time() + (timeout if timeout is not None else self.timeout_s)
        saw_eof = 0
        while time.time() < deadline:
            remain = deadline - time.time()
            try:
                tag, line = self._q.get(timeout=max(0.05, min(0.5, remain)))
            except queue.Empty:
                if self._proc.poll() is not None:
                    raise AcpError(f"ACP 进程已退出（exit={self._proc.returncode}）：{self.tail_stderr()}")
                continue
            if line is None:
                saw_eof += 1
                if saw_eof >= 2 or self._proc.poll() is not None:
                    raise AcpError(f"ACP 进程提前结束：{self.tail_stderr()}")
                continue
            if tag == "err":
                self._stderr.append(line[:300])
                continue
            s = line.strip()
            if not s or not s.startswith("{"):
                continue
            try:
                msg = json.loads(s)
            except Exception:
                continue
            if "method" in msg and "id" in msg:
                self._handle_agent_request(msg)
                continue
            if msg.get("method") == "session/update":
                self._handle_update(msg.get("params") or {})
                continue
            if msg.get("id") == rid:
                if "error" in msg:
                    err = msg.get("error") or {}
                    raise AcpError(f"ACP {method} 失败：{err.get('message') or err}")
                return msg.get("result") or {}
            # 其它响应（如 load 之前残留）忽略
        raise AcpTimeout(f"ACP {method} 超时（{int(timeout or self.timeout_s)}s）")

    # ---------- ACP 方法 ----------
    def initialize(self) -> dict:
        res = self._request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "deskpet-assistant", "version": "1.0"},
        }, timeout=min(30, self.timeout_s))
        self.agent_capabilities = res.get("agentCapabilities") or {}
        self.agent_info = res.get("agentInfo") or {}
        return res

    def new_session(self, mcp_servers: list[dict]) -> str:
        res = self._request("session/new", {"cwd": self.cwd, "mcpServers": mcp_servers or []},
                            timeout=min(60, max(20, self.timeout_s)))
        sid = str(res.get("sessionId") or "")
        if not sid:
            raise AcpError("session/new 未返回 sessionId")
        return sid

    def load_session(self, session_id: str, mcp_servers: list[dict]) -> str | None:
        try:
            self._request("session/load", {"sessionId": session_id, "cwd": self.cwd,
                                           "mcpServers": mcp_servers or []},
                          timeout=min(60, max(20, self.timeout_s)))
        except AcpError:
            return None
        # session/load 会回放历史 session/update（含旧的 agent_message_chunk），清掉只保留本轮的
        self._texts.clear()
        self._tools.clear()
        self.permission_events.clear()
        return session_id

    def prompt(self, session_id: str, text: str) -> dict:
        self._texts.clear()
        self._tools.clear()
        self.permission_events.clear()
        res = self._request("session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": text}],
        }, timeout=self.timeout_s)
        return {
            "reply": "".join(self._texts).strip(),
            "stop_reason": str(res.get("stopReason") or ""),
            "tools": list(self._tools),
            "permission_events": list(self.permission_events),
            "stderr": self.tail_stderr(),
        }