"""K304 Workbench Hub MCP Server（P1 真实 CLI 执行器版）。

给总管（WorkBuddy / 豆包）提供一组确定性的本地 MCP 工具：
- 任务登记与状态机（queued/running/waiting_approval/done/failed/cancelled）
- 真实下级工作台 CLI 适配：Qoder CN、WorkBuddy、豆包（可经 WORKBENCH_HUB_MODE=mock 切回 mock）
- 会话恢复（记录远程 session_id，resume_task 在同一远程会话里继续）
- 产物扫描（任务前后对比工作区新增/修改文件，登记 artifacts）
- 高风险提示词强制进入 waiting_approval（审批权不在 LLM）

协议：MCP stdio，newline-delimited JSON-RPC 2.0（同时兼容 Content-Length 帧）。
运行：python scripts/workbench_hub_mcp.py
数据：默认 F:\\AITools\\hub-data\\hub.sqlite3，可用环境变量 WORKBENCH_HUB_DB 覆盖。
模式：默认 real；WORKBENCH_HUB_MODE=mock 时仅做本地模拟（回归测试用）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

SERVER_NAME = "workbench-hub"
SERVER_VERSION = "0.2.0"
DEFAULT_DB = Path(os.environ.get("WORKBENCH_HUB_DB", r"F:\AITools\hub-data\hub.sqlite3"))
WORKSPACE_ROOT = Path(os.environ.get("WORKBENCH_HUB_WORKSPACE", r"F:\AITools\hub-workspaces"))
TASK_TIMEOUT_S = int(os.environ.get("WORKBENCH_HUB_TASK_TIMEOUT_S", "300"))

CLI_ROOT = Path(os.environ.get("WORKBENCH_HUB_CLI_ROOT", r"F:\AITools\cli"))
NODE_EXE = Path(os.environ.get(
    "WORKBENCH_HUB_NODE", r"C:\Users\Zz\.workbuddy\binaries\node\versions\22.23.4-6\node.exe"))
CLI_ENTRIES = {
    "workbuddy": [str(NODE_EXE), str(CLI_ROOT / "node_modules/@tencent-ai/codebuddy-code/bin/codebuddy")],
    "qoder_cn": [str(NODE_EXE), str(CLI_ROOT / "node_modules/@qodercn-ai/qoderclicn/bundle/qodercn-npm-dispatcher.cjs")],
    "doubao": [str(NODE_EXE), str(CLI_ROOT / "node_modules/@bytedance/doubao-cli/scripts/run.cjs")],
}

PLATFORMS = {
    "workbuddy": {"label": "WorkBuddy", "available": True, "capabilities": ["docs", "ppt", "research", "coding"]},
    "qoder_cn": {"label": "Qoder CN", "available": True, "capabilities": ["coding", "refactor", "tests"]},
    "doubao": {"label": "豆包", "available": True, "capabilities": ["general", "office", "research", "coding"]},
    "xiaohuanxiong": {"label": "商汤小浣熊", "available": True, "capabilities": ["excel", "data_analysis", "ppt"],
                      "note": "Playwright Web 桥接（专用 Edge profile；访客模式可用；支持附件≤5个/80MB）"},
}

DANGEROUS = ("发送邮件", "发邮件", "发送消息", "发布", "付款", "支付", "删除", "提交表单", "下单", "转账", "授权", "购买")
TERMINAL = ("done", "failed", "cancelled")

# 审计/日志脱敏（K306）：审计表里不落明文密钥、Bearer token、手机号、身份证号
_REDACT_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b"), "sk-***"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-]{6,}"), r"\1***"),
    (re.compile(r"(?i)((?:password|passwd|pwd|api[_-]?key|secret|access[_-]?token|refresh[_-]?token|token|密码|密钥)\s*[:=：]\s*)([^\s,;，；\"']+)"),
     r"\1***"),
    (re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)"), r"\1****\2"),
    (re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])"), "***ID***"),
]


def redact_text(text) -> str:
    out = "" if text is None else str(text)
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out

RUNNING: dict[str, subprocess.Popen] = {}
RUNNING_CANCEL: dict[str, threading.Event] = {}
RUNNING_LOCK = threading.Lock()
_XHX_MOD = None


def _xhx_bridge():
    """加载同目录的小浣熊 Web 桥接模块（Playwright 驱动，可选依赖）。"""
    global _XHX_MOD
    if _XHX_MOD is not None:
        return _XHX_MOD
    path = Path(__file__).with_name("xiaohuanxiong_web_bridge.py")
    if not path.exists():
        raise FileNotFoundError(f"小浣熊 Web 桥接脚本不存在: {path}")
    spec = importlib.util.spec_from_file_location("deskpet_xhx_web_bridge", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _XHX_MOD = mod
    return mod


def _platform_available(platform: str) -> tuple[bool, dict]:
    meta = PLATFORMS.get(platform) or {}
    if platform == "xiaohuanxiong":
        try:
            br = _xhx_bridge()
            if br.use_subprocess():
                info = br.check_external_available() or {}
            else:
                info = br.check_available() or {}
                if not info.get("ok") and br.bridge_python():
                    ext = br.check_external_available() or {}
                    if ext.get("ok"):
                        info = ext
                    else:
                        info = {**info, "missing": list(info.get("missing") or []) + list(ext.get("missing") or [])}
            return bool(info.get("ok")), info
        except Exception as exc:  # noqa: BLE001
            return False, {"note": f"小浣熊 Web 桥接不可用: {type(exc).__name__}: {exc}"}
    if not meta.get("available"):
        return False, {"note": meta.get("note", "")}
    if platform in CLI_ENTRIES:
        missing = [p for p in CLI_ENTRIES[platform] if not Path(p).exists()]
        return (not missing), ({"note": "CLI 入口缺失: " + "; ".join(missing)} if missing else {})
    return True, {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  alias TEXT DEFAULT '',
  title TEXT DEFAULT '',
  cwd TEXT DEFAULT '',
  remote_session_id TEXT DEFAULT '',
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
  executor TEXT DEFAULT 'real',
  result TEXT DEFAULT '',
  error TEXT DEFAULT '',
  exit_code INTEGER DEFAULT 0,
  remote_session_id TEXT DEFAULT '',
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


def hub_mode() -> str:
    mode = os.environ.get("WORKBENCH_HUB_MODE", "real").strip().lower()
    return "mock" if mode == "mock" else "real"


def now_ms() -> int:
    return int(time.time() * 1000)


def short_hash(text: str, n: int = 8) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def needs_approval(prompt: str, risk: str | None = None) -> bool:
    if risk and risk.lower() in ("high", "critical"):
        return True
    return any(w in (prompt or "") for w in DANGEROUS)


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, decl: str):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def build_cli_command(platform: str, prompt: str, cwd: str, remote_session_id: str = "") -> list[str]:
    base = list(CLI_ENTRIES[platform])
    if platform == "qoder_cn":
        cmd = base + ["-w", cwd, "--permission-mode", "accept_edits"]
        if remote_session_id:
            cmd += ["-r", remote_session_id]
        cmd += ["-p", prompt, "-o", "json"]
        return cmd
    if platform == "workbuddy":
        cmd = base + ["--permission-mode", "acceptEdits"]
        if remote_session_id:
            cmd += ["--resume", remote_session_id]
        cmd += ["-p", prompt, "--output-format", "json"]
        return cmd
    if platform == "doubao":
        mode = os.environ.get("WORKBENCH_HUB_DOUBAO_PERMISSION_MODE", "ask_risky")
        cmd = base + ["-C", cwd, "--permission-mode", mode]
        if remote_session_id:
            cmd += ["--resume", remote_session_id]
        cmd += ["-p", prompt, "--output-format", "json"]
        return cmd
    raise ValueError(f"UNSUPPORTED_PLATFORM: {platform}")


def _windows_profile_dir() -> str:
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_PROFILE = 0x28
        if ctypes.windll.shell32.SHGetFolderPathW(0, 0x28, 0, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def build_cli_env() -> dict:
    env = dict(os.environ)
    # 当 Hub 被另一个内嵌 Node 的工作台（如豆包 ACP）拉起时，父进程可能只传极简
    # 环境（实测仅剩配置项，缺 SystemRoot/USERPROFILE/TEMP），外部 node.exe 启动会
    # 崩在 CSPRNG 初始化（exit 134）。这里为子 CLI 补齐 Windows 基础环境。
    home = Path(_windows_profile_dir())
    sysroot = env.get("SystemRoot") or env.get("WINDIR") or r"C:\Windows"
    env.setdefault("SystemRoot", sysroot)
    env.setdefault("windir", sysroot)
    env.setdefault("SystemDrive", home.drive or "C:")
    env.setdefault("USERPROFILE", str(home))
    env.setdefault("USERNAME", home.name)
    env.setdefault("HOMEDRIVE", home.drive or "C:")
    env.setdefault("HOMEPATH", str(home)[len(home.drive or "C:"):] or "\\")
    env.setdefault("APPDATA", str(home / "AppData" / "Roaming"))
    env.setdefault("LOCALAPPDATA", str(home / "AppData" / "Local"))
    env.setdefault("TEMP", str(home / "AppData" / "Local" / "Temp"))
    env.setdefault("TMP", env["TEMP"])
    env.setdefault("ProgramFiles", r"C:\Program Files")
    env.setdefault("ProgramFiles(x86)", r"C:\Program Files (x86)")
    env.setdefault("ProgramData", r"C:\ProgramData")
    env.setdefault("ALLUSERSPROFILE", env["ProgramData"])
    env.setdefault("PUBLIC", str(Path(home.drive or "C:") / "Users" / "Public"))
    env.setdefault("ComSpec", str(Path(sysroot) / "System32" / "cmd.exe"))
    env.setdefault("PATHEXT", ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC")
    env.setdefault("OS", "Windows_NT")
    path_parts = [str(CLI_ROOT), str(NODE_EXE.parent),
                  str(Path(sysroot) / "System32"), sysroot,
                  str(Path(sysroot) / "System32" / "Wbem"),
                  str(Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0"),
                  env.get("PATH", "")]
    env["PATH"] = ";".join(p for p in path_parts if p)
    env["PYTHONUTF8"] = "1"
    env["CODEBUDDY_SKIP_GIT_BASH_CHECK"] = "1"
    env["NO_COLOR"] = "1"
    return env


def _extract_result_obj(parsed):
    if isinstance(parsed, dict):
        return parsed if parsed.get("type") == "result" or "result" in parsed else None
    if isinstance(parsed, list):
        for item in reversed(parsed):
            if isinstance(item, dict) and (item.get("type") == "result" or "result" in item):
                return item
    return None


def extract_cli_result(platform: str, stdout: str, stderr: str, returncode: int) -> dict:
    """解析三种 CLI 的 JSON 结果；解析失败时保留原始尾部，不伪装成功。"""
    text = (stdout or "").strip().lstrip("\ufeff")
    parsed = None
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = None
    if parsed is None:
        # 兼容前面有日志/警告、最后一行才是 JSON 的情况
        for line in reversed(text.splitlines()):
            s = line.strip()
            if not s.startswith("{") and not s.startswith("["):
                continue
            try:
                cand = json.loads(s)
            except Exception:
                continue
            if _extract_result_obj(cand):
                parsed = cand
                break
    obj = _extract_result_obj(parsed) if parsed is not None else None
    if obj is None:
        # 最后再尝试从首个 {/[ 到最后一个 }/] 截取
        for left, right in (("{", "}"), ("[", "]")):
            i, j = text.find(left), text.rfind(right)
            if i != -1 and j > i:
                try:
                    cand = json.loads(text[i:j + 1])
                except Exception:
                    continue
                obj = _extract_result_obj(cand)
                if obj is not None:
                    parsed = cand
                    break
    if obj is None:
        return {
            "reply": text[-4000:] or (stderr or "")[-4000:],
            "session_id": "",
            "is_error": returncode != 0,
            "raw_tail": text[-2000:],
            "stderr_tail": (stderr or "")[-1000:],
            "parse_failed": True,
        }
    res = obj.get("result", "")
    if isinstance(res, dict):
        if res.get("type") == "text" and "content" in res:
            reply = str(res.get("content", ""))
        elif "content" in res:
            reply = str(res.get("content", ""))
        else:
            reply = json.dumps(res, ensure_ascii=False)
    else:
        reply = str(res)
    sid = obj.get("session_id") or obj.get("sessionId") or ""
    if not sid and isinstance(parsed, dict):
        sid = parsed.get("session_id") or parsed.get("sessionId") or ""
    return {
        "reply": reply,
        "session_id": str(sid),
        "is_error": bool(obj.get("is_error") or obj.get("subtype") in ("error", "failure")),
        "subtype": obj.get("subtype", ""),
        "raw_tail": text[-2000:],
        "stderr_tail": (stderr or "")[-1000:],
        "parse_failed": False,
    }


def scan_files(root: str, max_depth: int = 3) -> dict:
    out = {}
    root_path = Path(root)
    if not root_path.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__", ".venv") and not d.startswith(".")]
        if depth >= max_depth:
            dirnames[:] = []
        for name in filenames:
            if name.startswith("."):
                continue
            p = os.path.join(dirpath, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            rel = os.path.relpath(p, root)
            out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def _kill_proc_tree(proc: subprocess.Popen):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _finalize_real_task(conn, task_id: str, row, cwd: str, before: dict, parsed: dict,
                        ok: bool, timed_out: bool, returncode: int, err_override: str = ""):
    """把真实执行结果统一回写 tasks/sessions/events/artifacts（CLI 与 Web 桥接共用）。"""
    status = "done" if ok else "failed"
    err = ""
    if not ok:
        if err_override:
            err = err_override[:1000]
        elif timed_out:
            err = f"TIMEOUT: exceeded {TASK_TIMEOUT_S}s"
        else:
            err = (parsed.get("reply") or parsed.get("error") or parsed.get("stderr_tail")
                   or f"exit_code={returncode}")[:1000]
    result_obj = {
        "ok": ok,
        "platform": row["platform"],
        "executor": "real",
        "bridge": parsed.get("bridge", ""),
        "reply": (parsed.get("reply") or "")[:12000],
        "remote_session_id": parsed.get("session_id", ""),
        "chat_url": parsed.get("chat_url", ""),
        "login_required": bool(parsed.get("login_required", False)),
        "resumed_remote_session": bool(parsed.get("resumed_remote_session", False)),
        "attached_files": int(parsed.get("attached_files", 0) or 0),
        "exit_code": returncode,
        "subtype": parsed.get("subtype", ""),
        "parse_failed": parsed.get("parse_failed", False),
        "raw_tail": parsed.get("raw_tail", ""),
        "stderr_tail": parsed.get("stderr_tail", ""),
        "timed_out": timed_out,
    }
    conn.execute(
        "UPDATE tasks SET status=?, result=?, error=?, exit_code=?, remote_session_id=?, updated_at=? WHERE id=?",
        (status, json.dumps(result_obj, ensure_ascii=False), err, returncode,
         parsed.get("session_id", ""), now_ms(), task_id))
    if parsed.get("session_id"):
        conn.execute("UPDATE sessions SET remote_session_id=?, updated_at=? WHERE session_id=?",
                     (parsed["session_id"], now_ms(), row["session_id"]))
    conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                 (task_id, "task.completed" if ok else "task.failed",
                  redact_text(f"exit={returncode} session={parsed.get('session_id','')}"
                              + (f" error={err[:200]}" if err else ""))[:300], now_ms()))
    after = scan_files(cwd)
    changed = [rel for rel in after if rel not in before or before[rel] != after[rel]]
    for rel in changed[:50]:
        full = os.path.join(cwd, rel)
        ext = Path(rel).suffix.lstrip(".").lower() or "file"
        aid = "art_" + short_hash(f"{task_id}|{rel}", 12)
        conn.execute(
            "INSERT OR REPLACE INTO artifacts(id,task_id,path,kind,title,created_at) VALUES(?,?,?,?,?,?)",
            (aid, task_id, full, ext, os.path.basename(rel), now_ms()))
    if changed:
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "artifact.created", f"{len(changed)} file(s)", now_ms()))
    conn.commit()


def _run_xhx_web_subprocess(task_id: str, prompt: str, cwd: str, remote_id: str, br,
                            files: list | None = None) -> dict:
    """打包态/缺少 playwright：用外部 Python 子进程跑 Web 桥接脚本，输出 JSON 回传。"""
    py = br.bridge_python()
    script = str(Path(br.__file__).resolve())
    cmd = [py, script, "--prompt", prompt, "--timeout", str(TASK_TIMEOUT_S)]
    if remote_id:
        cmd += ["--resume", remote_id]
    for f in (files or []):
        cmd += ["--file", str(f)]
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, cwd=cwd or None, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=creationflags)
    with RUNNING_LOCK:
        RUNNING[task_id] = proc
    timed_out = False
    try:
        try:
            stdout, stderr = proc.communicate(timeout=max(25.0, float(TASK_TIMEOUT_S) + 45.0))
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_proc_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception:
                stdout, stderr = "", "timeout"
    finally:
        with RUNNING_LOCK:
            RUNNING.pop(task_id, None)
    raw = (stdout or "").strip()
    res: dict = {}
    try:
        res = json.loads(raw) if raw.startswith("{") else {}
    except Exception:
        res = {}
    if not res:
        m = re.search(r"\{[\s\S]*\}\s*$", raw)
        if m:
            try:
                res = json.loads(m.group(0))
            except Exception:
                res = {}
    if not isinstance(res, dict):
        res = {}
    if not res:
        res = {"ok": False, "error": f"SUBPROCESS_BAD_OUTPUT: exit={proc.returncode} tail={(raw or stderr or '')[-500:]}"}
    elif timed_out:
        res.setdefault("timed_out", True)
        res.setdefault("error", f"TIMEOUT: 小浣熊子进程在 {TASK_TIMEOUT_S}s 内未完成")
    res["bridge"] = "web"
    return res


def _run_xhx_web_task(conn, task_id: str, row, cwd: str, before: dict, remote_id: str):
    """小浣熊：走 Playwright Web 桥接（专用 Edge profile）；打包态/缺 playwright 时走外部 Python 子进程。"""
    br = _xhx_bridge()
    try:
        raw_files = json.loads(row["files_json"] or "[]") if "files_json" in row.keys() else []
    except Exception:
        raw_files = []
    files = []
    for f in raw_files if isinstance(raw_files, list) else []:
        s = str(f or "").strip()
        if not s:
            continue
        p = Path(s)
        if not p.is_absolute():
            p = Path(cwd) / p
        files.append(str(p))
    if br.use_subprocess():
        try:
            res = _run_xhx_web_subprocess(task_id, row["prompt"], cwd, remote_id, br, files=files) or {}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        ev = threading.Event()
        with RUNNING_LOCK:
            RUNNING_CANCEL[task_id] = ev
        try:
            res = br.run_task(row["prompt"], timeout_s=TASK_TIMEOUT_S,
                              resume_session_id=remote_id, cancel_event=ev, files=files) or {}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            with RUNNING_LOCK:
                RUNNING_CANCEL.pop(task_id, None)
    cur = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    if (cur and cur["status"] == "cancelled") or res.get("cancelled"):
        if not cur or cur["status"] != "cancelled":
            conn.execute("UPDATE tasks SET status='cancelled', updated_at=? WHERE id=?", (now_ms(), task_id))
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.cancelled", "worker_stopped_after_cancel", now_ms()))
        conn.commit()
        return
    timed_out = bool(res.get("timed_out"))
    ok = bool(res.get("ok")) and not timed_out
    parsed = {
        "reply": res.get("reply", ""),
        "session_id": res.get("remote_session_id", ""),
        "chat_url": res.get("chat_url", ""),
        "login_required": bool(res.get("login_required", False)),
        "resumed_remote_session": bool(remote_id),
        "attached_files": int(res.get("attached_files", 0) or 0),
        "subtype": "web_chat" if ok else "",
        "parse_failed": False,
        "raw_tail": json.dumps({"chat_url": res.get("chat_url", ""), "elapsed_s": res.get("elapsed_s"),
                                "attached_files": int(res.get("attached_files", 0) or 0),
                                "screenshot": res.get("screenshot", "")}, ensure_ascii=False),
        "stderr_tail": (res.get("error") or "")[-1000:],
        "is_error": not ok,
        "bridge": "web",
    }
    _finalize_real_task(conn, task_id, row, cwd, before, parsed, ok, timed_out,
                        0 if ok else 1, err_override=(res.get("error") or ""))


def _run_real_task(db_path: str, task_id: str):
    """后台线程：真实调用下级 CLI（或小浣熊 Web 桥接）并回写任务状态/事件/产物。"""
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or row["status"] == "cancelled":
            return
        sess = conn.execute("SELECT * FROM sessions WHERE session_id=?", (row["session_id"],)).fetchone()
        remote_id = (sess["remote_session_id"] if sess else "") or ""
        cwd = row["cwd"] or str(WORKSPACE_ROOT / row["platform"])
        Path(cwd).mkdir(parents=True, exist_ok=True)
        before = scan_files(cwd)
        if row["platform"] == "xiaohuanxiong":
            try:
                _nfiles = len(json.loads(row["files_json"] or "[]"))
            except Exception:
                _nfiles = 0
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.started",
                          f"executor=web platform=xiaohuanxiong resume={bool(remote_id)} files={_nfiles}", now_ms()))
            conn.commit()
            _run_xhx_web_task(conn, task_id, row, cwd, before, remote_id)
            return
        cmd = build_cli_command(row["platform"], row["prompt"], cwd, remote_id)
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.started", f"executor=real platform={row['platform']} resume={bool(remote_id)}", now_ms()))
        conn.commit()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(cmd, cwd=cwd, env=build_cli_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", creationflags=creationflags)
        with RUNNING_LOCK:
            RUNNING[task_id] = proc
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=TASK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_proc_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception:
                stdout, stderr = "", "timeout"
        finally:
            with RUNNING_LOCK:
                RUNNING.pop(task_id, None)
        cur = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        if cur and cur["status"] == "cancelled":
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.cancelled", "worker_stopped_after_cancel", now_ms()))
            conn.commit()
            return
        parsed = extract_cli_result(row["platform"], stdout or "", stderr or "", proc.returncode)
        parsed["resumed_remote_session"] = bool(remote_id)
        ok = (not timed_out) and proc.returncode == 0 and not parsed.get("is_error")
        _finalize_real_task(conn, task_id, row, cwd, before, parsed, ok, timed_out, proc.returncode)
    except Exception as e:
        try:
            conn.execute("UPDATE tasks SET status='failed', error=?, updated_at=? WHERE id=? AND status!='cancelled'",
                         (f"{type(e).__name__}: {e}"[:1000], now_ms(), task_id))
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.failed", f"{type(e).__name__}: {e}"[:300], now_ms()))
            conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


class Hub:
    def __init__(self, db_path: Path = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        _ensure_column(self.conn, "sessions", "remote_session_id", "TEXT DEFAULT ''")
        _ensure_column(self.conn, "tasks", "exit_code", "INTEGER DEFAULT 0")
        _ensure_column(self.conn, "tasks", "remote_session_id", "TEXT DEFAULT ''")
        self.conn.commit()
        self.lock = threading.RLock()

    def _event(self, task_id: str, event_type: str, detail: str = ""):
        self.conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                          (task_id, event_type, redact_text(detail)[:500], now_ms()))

    def _audit(self, tool: str, args: dict, result: dict):
        args_summary = redact_text(json.dumps(args, ensure_ascii=False))[:500]
        result_summary = redact_text(json.dumps(result, ensure_ascii=False))[:500]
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

    def _get_session(self, platform: str, session: str, cwd: str = "") -> str:
        if not session or session == "new":
            sid = "sess_" + short_hash(f"{platform}|{time.time_ns()}|{os.urandom(8).hex()}", 10)
            now = now_ms()
            self.conn.execute(
                "INSERT INTO sessions(session_id,platform,alias,title,cwd,remote_session_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)", (sid, platform, "", "", cwd, "", now, now))
            return sid
        row = self.conn.execute(
            "SELECT session_id FROM sessions WHERE (session_id=? AND platform=?) OR (alias=? AND platform=?)",
            (session, platform, session, platform)).fetchone()
        if not row:
            raise ValueError(f"SESSION_NOT_FOUND: platform={platform} session={session}")
        return row["session_id"]

    def list_workbenches(self) -> dict:
        mode = hub_mode()
        items = []
        for platform, meta in PLATFORMS.items():
            available, info = _platform_available(platform)
            note = info.get("note") or meta.get("note")
            items.append({
                "platform": platform,
                "label": meta["label"],
                "available": available,
                "executor": (mode if available else "unavailable"),
                "capabilities": meta["capabilities"],
                **({"note": note} if note else {}),
            })
        res = {"mode": mode, "workbenches": items}
        self._audit("list_workbenches", {}, res)
        return res

    def list_sessions(self, platform: str, query: str = "") -> dict:
        if platform not in PLATFORMS:
            raise ValueError(f"UNKNOWN_PLATFORM: {platform}")
        q = f"%{query.strip()}%"
        rows = self.conn.execute(
            "SELECT session_id, platform, alias, title, cwd, remote_session_id, updated_at FROM sessions "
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
        avail, avail_info = _platform_available(platform)
        if not avail:
            raise ValueError(f"PLATFORM_UNAVAILABLE: {platform} ({avail_info.get('note') or meta.get('note', '')})")
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("EMPTY_PROMPT")
        files = files or []
        if not isinstance(files, list):
            raise ValueError("FILES_MUST_BE_LIST")
        mode = hub_mode()
        effective_cwd = cwd.strip() if cwd else str(WORKSPACE_ROOT / platform)
        Path(effective_cwd).mkdir(parents=True, exist_ok=True)
        full_prompt = prompt
        if files:
            full_prompt = prompt + "\n\nReference files:\n" + "\n".join(f"- {f}" for f in files)
        sid = self._get_session(platform, session, effective_cwd)
        tid = "task_" + short_hash(f"{platform}|{sid}|{time.time_ns()}|{os.urandom(6).hex()}", 12)
        approval = 1 if needs_approval(prompt, risk) else 0
        if approval:
            status = "waiting_approval"
        elif mode == "mock":
            status = "done"
        else:
            status = "running"
        now = now_ms()
        self.conn.execute(
            "INSERT INTO tasks(id,platform,session_id,parent_task_id,prompt,cwd,files_json,status,requires_approval,"
            "executor,result,error,exit_code,remote_session_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, platform, sid, parent_task_id, full_prompt, effective_cwd,
             json.dumps(files, ensure_ascii=False), status, approval, mode, "", "", 0, "", now, now))
        self.conn.execute(
            "UPDATE sessions SET updated_at=?, cwd=CASE WHEN cwd='' THEN ? ELSE cwd END, "
            "title=CASE WHEN title='' THEN ? ELSE title END WHERE session_id=?",
            (now, effective_cwd, prompt[:60], sid))
        self._event(tid, "created", f"platform={platform} session={sid} approval={approval} risk={risk} mode={mode}")
        if approval:
            self._event(tid, "approval.required", "需要用户在桌宠 UI 明确确认后才能执行")
            self.conn.commit()
        elif mode == "mock":
            self._event(tid, "task.started", "executor=mock")
            result = json.dumps({
                "mock": True,
                "platform": platform,
                "session_id": sid,
                "reply": f"[MOCK:{platform}] 已收到任务（mock 模式）：{prompt[:200]}",
            }, ensure_ascii=False)
            self.conn.execute("UPDATE tasks SET result=?, updated_at=? WHERE id=?", (result, now_ms(), tid))
            self._event(tid, "task.completed", "mock")
            self.conn.commit()
        else:
            self.conn.commit()
            threading.Thread(target=_run_real_task, args=(str(self.db_path), tid), daemon=True).start()
        res = {"task_id": tid, "status": status, "platform": platform, "session_id": sid,
               "requires_approval": bool(approval), "executor": mode, "mock": mode == "mock"}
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
        timeout_s = max(0.0, min(float(timeout_s), 300.0))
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

    def resume_task(self, task_id: str, prompt: str, files: list | None = None) -> dict:
        old = self._row_task(task_id)
        if not old:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        if not (prompt or "").strip():
            raise ValueError("EMPTY_PROMPT")
        if old["status"] not in TERMINAL:
            raise ValueError(f"TASK_NOT_TERMINAL: status={old['status']}")
        res = self.dispatch_task(old["platform"], prompt, session=old["session_id"],
                                 cwd=old["cwd"], files=files or [], parent_task_id=task_id)
        res["resumed_from"] = task_id
        self._audit("resume_task", {"task_id": task_id, "prompt": prompt, "files": files or []}, res)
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
            with RUNNING_LOCK:
                proc = RUNNING.get(task_id)
                cancel_ev = RUNNING_CANCEL.get(task_id)
            if proc:
                _kill_proc_tree(proc)
            if cancel_ev:
                cancel_ev.set()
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
            "SELECT id, platform, session_id, parent_task_id, status, requires_approval, executor, result, error, "
            "exit_code, remote_session_id, created_at, updated_at FROM tasks ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
        res = {"tasks": [dict(r) for r in rows]}
        self._audit("get_recent_tasks", {"limit": limit}, {"count": len(rows)})
        return res


TOOL_DEFS = [
    {
        "name": "list_workbenches",
        "description": "列出所有下级工作台的在线/可用状态、能力标签和执行器模式（real/mock）。派发任务前先调用。",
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
        "description": "向指定工作台新建/恢复会话并异步派发任务，返回 task_id。默认 real 模式真实调用下级 CLI 或小浣熊 Web 桥接；高风险会停在 waiting_approval。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": list(PLATFORMS)},
                "prompt": {"type": "string", "description": "给下级工作台的完整任务描述"},
                "session": {"type": "string", "default": "new", "description": "new 或已有 session_id/alias"},
                "cwd": {"type": "string", "default": ""},
                "files": {"type": "array", "items": {"type": "string"}, "default": [],
                          "description": "本地附件路径列表（可选，传绝对路径）；小浣熊 Web 单任务≤5个、总大小≤80MB，会真实上传附件"},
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
        "description": "长轮询等待任务进入终态（最多 300 秒）。",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "timeout_s": {"type": "number", "default": 30}},
            "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "resume_task",
        "description": "在同一托管/远程会话里追加指令（“继续/改一下”），成功后使用上一任务的远程 session_id；可附带本地文件（小浣熊 Web 单任务≤5个/80MB）。",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "prompt": {"type": "string"},
            "files": {"type": "array", "items": {"type": "string"}, "default": [],
                          "description": "本地附件路径列表（可选，传绝对路径）；小浣熊 Web 单任务≤5个、总大小≤80MB"}},
            "required": ["task_id", "prompt"], "additionalProperties": False},
    },
    {
        "name": "cancel_task",
        "description": "请求取消任务并终止正在运行的下级 CLI 进程；返回 Hub 记录的最新状态。",
        "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}},
                        "required": ["task_id"], "additionalProperties": False},
    },
    {
        "name": "list_artifacts",
        "description": "列出任务产物（工作区内新增/修改的本地文件路径、类型）。",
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
        return hub.resume_task(args.get("task_id", ""), args.get("prompt", ""), args.get("files", []))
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


def execute_queued_task(db_path: str, task_id: str) -> dict:
    """确定性审批放行后的执行入口（仅供桌宠 UI 侧调用，不暴露为 MCP 工具）。

    把 waiting_approval 已经由桌宠 UI 改成 queued 的任务真正跑起来；如果任务状态
    不是 queued 就拒绝，避免重复执行或绕过审批。mock 模式只写模拟结果，不调真实 CLI。
    """
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "TASK_NOT_FOUND"}
        if row["status"] != "queued":
            return {"ok": False, "error": f"STATUS_NOT_QUEUED:{row['status']}"}
        cur = conn.execute(
            "UPDATE tasks SET status='running', updated_at=? WHERE id=? AND status='queued'",
            (now_ms(), task_id))
        conn.commit()
        if cur.rowcount != 1:
            return {"ok": False, "error": "STATUS_RACE"}
        if hub_mode() == "mock":
            platform = row["platform"]
            sid = row["session_id"]
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.started", "executor=mock", now_ms()))
            result = json.dumps({
                "mock": True,
                "platform": platform,
                "session_id": sid,
                "reply": f"[MOCK:{platform}] 审批已放行，mock 模式执行完成：{(row['prompt'] or '')[:200]}",
            }, ensure_ascii=False)
            conn.execute("UPDATE tasks SET status='done', result=?, updated_at=? WHERE id=?",
                         (result, now_ms(), task_id))
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.completed", "mock", now_ms()))
            conn.commit()
            return {"ok": True, "task_id": task_id, "executor": "mock"}
    finally:
        conn.close()
    _run_real_task(db_path, task_id)
    return {"ok": True, "task_id": task_id, "executor": "real"}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--execute-task":
        _res = execute_queued_task(str(DEFAULT_DB), sys.argv[2])
        print(json.dumps(_res, ensure_ascii=False))
        sys.exit(0 if _res.get("ok") else 2)
    serve()