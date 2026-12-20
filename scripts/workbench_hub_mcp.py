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
import shutil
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

# K321 昵称体系（与 app/assistant/nicknames.py 保持同步；本文件是独立 MCP 进程，不 import app 包）：
# 桌宠=小桌；WorkBuddy=小布；千问(Qoder CN)=小千（接受 qwen_cn/qwen/千问 别名）；豆包=小豆；商汤小浣熊=小浣。
PLATFORM_ALIASES = {
    "qwen_cn": "qoder_cn", "qwen": "qoder_cn", "qianwen": "qoder_cn", "千问": "qoder_cn",
    "qoder": "qoder_cn", "qodercn": "qoder_cn", "xiaoqian": "qoder_cn", "小千": "qoder_cn",
    "work_buddy": "workbuddy", "xiaobu": "workbuddy", "小布": "workbuddy",
    "doubao_acp": "doubao", "xiaodou": "doubao", "小豆": "doubao",
    "xhx": "xiaohuanxiong", "xiaohuan": "xiaohuanxiong", "小浣": "xiaohuanxiong", "小浣熊": "xiaohuanxiong",
}


def normalize_platform(platform) -> str:
    raw = str(platform or "").strip()
    low = raw.lower()
    return PLATFORM_ALIASES.get(low) or PLATFORM_ALIASES.get(raw) or low


PLATFORMS = {
    "workbuddy": {"label": "小布 · WorkBuddy", "available": True, "capabilities": ["docs", "ppt", "research", "coding"]},
    "qoder_cn": {"label": "小千 · 千问（Qoder CN）", "available": True, "capabilities": ["coding", "refactor", "tests"]},
    "doubao": {"label": "小豆 · 豆包", "available": True, "capabilities": ["general", "office", "research", "coding"]},
    "xiaohuanxiong": {"label": "小浣 · 商汤小浣熊", "available": True, "capabilities": ["excel", "data_analysis", "ppt"],
                      "note": "Playwright Web 桥接（专用 Edge profile；访客模式可用；支持附件≤5个/80MB）"},
}

DANGEROUS = ("发送邮件", "发邮件", "发送消息", "发布", "付款", "支付", "删除", "提交表单", "下单", "转账", "授权", "购买")
TERMINAL = ("done", "failed", "cancelled")

# K313 模型/推理强度透传：各下级 CLI 支持档位（实测 help；小浣熊 Web 桥接不支持指定）
EFFORT_LEVELS = {
    "workbuddy": ("minimal", "low", "medium", "high", "xhigh", "max"),
    "qoder_cn": ("low", "medium", "high", "xhigh", "max"),
    "doubao": ("low", "medium", "high", "xhigh", "max"),
    "xiaohuanxiong": (),
}
FALLBACK_MODELS = {
    "workbuddy": [
        ("hy4std", "HY4 Standard"), ("hy4flash", "HY4 Flash"),
        ("deepseek-v4-pro", "DeepSeek V4 Pro"), ("glm-5.4", "GLM 5.4"),
        ("kimi-k3.1-pro", "Kimi K3.1 Pro"), ("minimax-m4", "MiniMax M4"),
    ],
    "qoder_cn": [
        ("Auto", "Auto"), ("Qwen4-Max", "Qwen4-Max"), ("DeepSeek-V4-Pro", "DeepSeek-V4-Pro"),
        ("GLM-5.4", "GLM-5.4"), ("Kimi-K3.1-Pro", "Kimi-K3.1-Pro"), ("MiniMax-M4", "MiniMax-M4"),
    ],
    "doubao": [
        ("9", "Auto（豆包）"), ("seed-2-2-preview", "豆包 2.2 Turbo"),
        ("person-deepseek-v4-pro-ga-260813", "DeepSeek V4 Pro"),
        ("person-kimi-k3-1-pro-261111", "Kimi K3.1 Pro"),
    ],
}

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
BOARD_LOCK = threading.RLock()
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
    platform = normalize_platform(platform)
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
  model TEXT DEFAULT '',
  reasoning_effort TEXT DEFAULT '',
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
CREATE TABLE IF NOT EXISTS task_cards (
  thread_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  title TEXT DEFAULT '',
  goal TEXT DEFAULT '',
  summary TEXT DEFAULT '',
  status TEXT DEFAULT '',
  root_task_id TEXT DEFAULT '',
  latest_task_id TEXT DEFAULT '',
  session_id TEXT DEFAULT '',
  cwd TEXT DEFAULT '',
  day_key TEXT DEFAULT '',
  artifacts_json TEXT DEFAULT '[]',
  doc_path TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS task_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id TEXT NOT NULL,
  task_id TEXT DEFAULT '',
  day_key TEXT DEFAULT '',
  role TEXT DEFAULT '',
  content TEXT DEFAULT '',
  at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS task_day_summaries (
  thread_id TEXT NOT NULL,
  day_key TEXT NOT NULL,
  summary TEXT DEFAULT '',
  artifacts_json TEXT DEFAULT '[]',
  status TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(thread_id, day_key)
);
CREATE TABLE IF NOT EXISTS task_clarifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  question TEXT NOT NULL,
  candidates_json TEXT DEFAULT '[]',
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  resolved INTEGER DEFAULT 0,
  resolved_at INTEGER DEFAULT 0
);
"""


def hub_mode() -> str:
    mode = os.environ.get("WORKBENCH_HUB_MODE", "real").strip().lower()
    return "mock" if mode == "mock" else "real"


def now_ms() -> int:
    return int(time.time() * 1000)


def short_hash(text: str, n: int = 8) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def first_line(text: str, n: int = 40) -> str:
    s = " ".join(str(text or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def today_key() -> str:
    """本地日期 YYYY-MM-DD；可用 WORKBENCH_HUB_TODAY / DESKPET_ASSISTANT_TODAY 冻结（测试用）。"""
    raw = (os.environ.get("WORKBENCH_HUB_TODAY") or os.environ.get("DESKPET_ASSISTANT_TODAY") or "").strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return raw
    return time.strftime("%Y-%m-%d", time.localtime())


def local_day_key(ts_ms: int | None) -> str:
    if not ts_ms:
        return today_key()
    return time.strftime("%Y-%m-%d", time.localtime(float(ts_ms) / 1000.0))


def board_dir() -> Path:
    raw = (os.environ.get("WORKBENCH_HUB_BOARD_DIR") or "").strip()
    if raw:
        return Path(raw)
    try:
        return Path(DEFAULT_DB).parent / "boards"
    except Exception:
        return Path(__file__).resolve().parents[1] / "eval" / "assistant_hub" / "boards"


def _clip(text: str, n: int) -> str:
    s = str(text or "").strip()
    return s if len(s) <= n else s[:max(0, n - 1)] + "…"


def _thread_title(prompt: str) -> str:
    return first_line(prompt, 32) or "未命名任务"


def _status_label(status: str) -> str:
    s = (status or "").strip().lower()
    return {
        "running": "进行中", "queued": "进行中", "waiting_approval": "待审批",
        "done": "已完成", "failed": "失败/搁置", "cancelled": "已搁置",
    }.get(s, s or "未知")


def _board_status_summary(cards: list[dict]) -> dict:
    out = {"total": len(cards), "running": 0, "waiting_approval": 0, "done": 0, "failed": 0, "cancelled": 0}
    for c in cards:
        s = str(c.get("status") or "")
        if s in out:
            out[s] += 1
        elif s in ("queued",):
            out["running"] += 1
    return out


def _task_reply_text(row) -> str:
    """从 tasks.result JSON 中取下级工作台最终回复（失败取 error）。"""
    try:
        raw = _row_get(row, "result", "") or ""
        obj = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
        if isinstance(obj, dict):
            reply = str(obj.get("reply") or "").strip()
            if reply:
                return reply
    except Exception:
        pass
    return str(_row_get(row, "error", "") or "").strip()


def needs_approval(prompt: str, risk: str | None = None) -> bool:
    if risk and risk.lower() in ("high", "critical"):
        return True
    return any(w in (prompt or "") for w in DANGEROUS)


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, decl: str):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _default_model_effort(platform: str) -> tuple[str, str]:
    """桌宠设置经 MCP env 注入的该工作台默认模型/推理强度（空=工作台 CLI 默认）。"""
    key = platform.upper()
    model = os.environ.get(f"WORKBENCH_HUB_DEFAULT_MODEL_{key}", "").strip()
    effort = os.environ.get(f"WORKBENCH_HUB_DEFAULT_EFFORT_{key}", "").strip().lower()
    return model, effort


def _normalize_model_effort(platform: str, model, reasoning_effort) -> tuple[str, str]:
    """None=采用桌宠注入的默认值；空字符串=强制用该工作台 CLI 默认；非空=校验后透传。"""
    if platform not in PLATFORMS:
        raise ValueError(f"UNKNOWN_PLATFORM: {platform}")
    default_model, default_effort = _default_model_effort(platform)
    model_v = default_model if model is None else str(model)
    effort_v = default_effort if reasoning_effort is None else str(reasoning_effort)
    model_v = model_v.strip()
    effort_v = effort_v.strip().lower()
    if platform == "xiaohuanxiong":
        if model_v or effort_v:
            raise ValueError("MODEL_NOT_SUPPORTED: xiaohuanxiong 使用网页默认模型/强度，不支持指定 model/reasoning_effort")
        return "", ""
    if len(model_v) > 120 or any(ord(ch) < 32 for ch in model_v):
        raise ValueError("BAD_MODEL: 模型 ID 过长或包含控制字符")
    allowed = EFFORT_LEVELS.get(platform, ())
    if effort_v and effort_v not in allowed:
        raise ValueError(
            f"BAD_REASONING_EFFORT: platform={platform} effort={effort_v} allowed={','.join(allowed) or 'none'}")
    return model_v, effort_v


def build_cli_command(platform: str, prompt: str, cwd: str, remote_session_id: str = "",
                      model: str = "", reasoning_effort: str = "") -> list[str]:
    base = list(CLI_ENTRIES[platform])
    if platform == "qoder_cn":
        cmd = base + ["-w", cwd, "--permission-mode", "accept_edits"]
        if model:
            cmd += ["--model", model]
        if reasoning_effort:
            cmd += ["--reasoning-effort", reasoning_effort]
        if remote_session_id:
            cmd += ["-r", remote_session_id]
        cmd += ["-p", prompt, "-o", "json"]
        return cmd
    if platform == "workbuddy":
        cmd = base + ["--permission-mode", "acceptEdits"]
        if model:
            cmd += ["--model", model]
        if reasoning_effort:
            cmd += ["--effort", reasoning_effort]
        if remote_session_id:
            cmd += ["--resume", remote_session_id]
        cmd += ["-p", prompt, "--output-format", "json"]
        return cmd
    if platform == "doubao":
        mode = os.environ.get("WORKBENCH_HUB_DOUBAO_PERMISSION_MODE", "ask_risky")
        cmd = base + ["-C", cwd, "--permission-mode", mode]
        if model:
            cmd += ["--model", model]
        if reasoning_effort:
            cmd += ["--effort", reasoning_effort]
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


# K313 动态模型目录：设置页/总管可用 list_models 查当前账号真实可用模型与各模型支持档位
_MODEL_CATALOG_CACHE: dict[str, dict] = {}
_MODEL_CATALOG_LOCK = threading.Lock()
_MODEL_CATALOG_TTL_S = 300


def _parse_workbuddy_models(text: str) -> list[dict]:
    m = re.search(r"Currently supported:\s*\(([^)]*)\)", text or "")
    if not m:
        return []
    out, seen = [], set()
    for raw in m.group(1).split(","):
        mid = re.sub(r"\s+", "", raw or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append({"id": mid, "label": mid,
                    "efforts": list(EFFORT_LEVELS["workbuddy"]), "default_effort": ""})
    return out


def _parse_qoder_models(text: str) -> list[dict]:
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text or "")
    out, seen = [], set()
    for line in clean.splitlines():
        s = line.strip()
        if not s or s.upper() == "MODEL" or any(ch.isspace() for ch in s) or len(s) > 80:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append({"id": s, "label": s,
                    "efforts": list(EFFORT_LEVELS["qoder_cn"]), "default_effort": ""})
    return out


def _parse_doubao_models(text: str) -> list[dict]:
    for line in (text or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        res = obj.get("result") if isinstance(obj, dict) else None
        raw_models = res.get("models") if isinstance(res, dict) else None
        if not isinstance(raw_models, list):
            continue
        out = []
        for m in raw_models:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "").strip()
            if not mid:
                continue
            effs = [str(x).strip().lower() for x in (m.get("efforts") or []) if str(x).strip()]
            out.append({
                "id": mid, "label": str(m.get("name") or mid),
                "efforts": effs or list(EFFORT_LEVELS["doubao"]),
                "default_effort": str(m.get("default_effort") or "").strip().lower(),
                "default": bool(m.get("is_default")),
            })
        if out:
            return out
    return []


def _query_cli_models(platform: str) -> list[dict]:
    """调用当前 CLI 获取可用模型；失败/超时返回空列表由调用方走内置候选。"""
    if platform == "workbuddy":
        cmd, parser = CLI_ENTRIES["workbuddy"] + ["--help"], _parse_workbuddy_models
    elif platform == "qoder_cn":
        cmd, parser = CLI_ENTRIES["qoder_cn"] + ["--list-models"], _parse_qoder_models
    elif platform == "doubao":
        cmd, parser = CLI_ENTRIES["doubao"] + ["model", "list", "--json"], _parse_doubao_models
    else:
        return []
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd, cwd=str(CLI_ROOT) if CLI_ROOT.exists() else None, env=build_cli_env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=creationflags)
        out = parser(proc.stdout or "")
        if not out and proc.stderr:
            out = parser(proc.stderr or "")
        return out
    except Exception:
        return []


def _fallback_models(platform: str) -> list[dict]:
    efforts = list(EFFORT_LEVELS.get(platform, ()))
    return [{"id": mid, "label": label, "efforts": list(efforts), "default_effort": ""}
            for mid, label in FALLBACK_MODELS.get(platform, [])]


def _models_for_platform(platform: str, refresh: bool = False) -> tuple[list[dict], str, str]:
    now = time.time()
    with _MODEL_CATALOG_LOCK:
        cached = _MODEL_CATALOG_CACHE.get(platform)
        if cached and not refresh and now - float(cached.get("at") or 0) < _MODEL_CATALOG_TTL_S:
            return list(cached["models"]), cached["source"], cached.get("note", "")
    try:
        models = _query_cli_models(platform)
    except Exception as exc:  # noqa: BLE001
        models = []
        err = f"{type(exc).__name__}: {exc}"
    else:
        err = ""
    if models:
        source, note = "cli", ""
    else:
        models = _fallback_models(platform)
        source = "fallback"
        note = "CLI 查询失败或返回空列表，使用内置候选列表" + (f"（{err}）" if err else "")
    with _MODEL_CATALOG_LOCK:
        _MODEL_CATALOG_CACHE[platform] = {"at": time.time(), "models": list(models),
                                         "source": source, "note": note}
    return models, source, note


def get_model_catalog(platform: str = "", refresh: bool = False) -> dict:
    """返回各工作台可用模型/推理强度目录；platform 留空=全部。"""
    platform = normalize_platform(platform)
    if platform and platform not in PLATFORMS:
        raise ValueError(f"UNKNOWN_PLATFORM: {platform}")
    targets = [platform] if platform else list(PLATFORMS)
    out: dict[str, dict] = {}
    for p in targets:
        meta = PLATFORMS[p]
        if p == "xiaohuanxiong":
            out[p] = {
                "platform": p, "label": meta["label"],
                "supports_model": False, "supports_effort": False,
                "models": [], "efforts": [], "source": "web-default",
                "note": "小浣熊 Web 桥接当前固定使用网页默认模型/强度，暂不支持参数指定",
            }
            continue
        models, source, note = _models_for_platform(p, refresh=refresh)
        efforts: list[str] = []
        for m in models:
            for e in (m.get("efforts") or []):
                if e not in efforts:
                    efforts.append(e)
        if not efforts:
            efforts = list(EFFORT_LEVELS.get(p, ()))
        item = {
            "platform": p, "label": meta["label"],
            "supports_model": True, "supports_effort": True,
            "models": models, "efforts": efforts, "source": source,
        }
        if note:
            item["note"] = note
        out[p] = item
    return {"ok": True, "platforms": out, "cache_ttl_s": _MODEL_CATALOG_TTL_S}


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


def _safe_stage_name(name: str) -> str:
    base = Path(str(name or "file")).name.strip() or "file"
    clean = "".join("_" if (ch in '<>:"/\\|?*' or ord(ch) < 32) else ch for ch in base).strip(" .") or "file"
    if len(clean) > 120:
        stem, dot, ext = clean.rpartition(".")
        if dot and ext and len(ext) <= 16:
            clean = stem[: 120 - len(ext) - 1] + "." + ext
        else:
            clean = clean[:120]
    return clean


def _stage_cli_files(platform: str, files: list | None, cwd: str, task_id: str) -> list[str]:
    """K314：CLI 工作台不吃附件上传接口，把窗口附件复制进任务工作区的隐藏暂存目录。

    用隐藏目录 `.hub_attachments`（scan_files 会跳过点目录）避免把输入附件登记成任务产物；
    小浣熊走 Web 真上传，保持原路径（仍支持相对路径按 cwd 解析）。
    """
    raw_files = [str(f or "").strip() for f in (files or []) if str(f or "").strip()]
    if not raw_files or platform == "xiaohuanxiong":
        return raw_files
    cwd_path = Path(cwd)
    stage_dir = cwd_path / ".hub_attachments" / task_id
    out: list[str] = []
    total = 0
    for raw in raw_files:
        p = Path(raw)
        if not p.is_absolute():
            p = (cwd_path / p).resolve()
        if not p.is_file():
            raise ValueError(f"FILE_NOT_FOUND: {p}")
        try:
            size = p.stat().st_size
        except OSError as exc:
            raise ValueError(f"FILE_UNREADABLE: {p.name}") from exc
        if size > 100 * 1024 * 1024:
            raise ValueError(f"FILE_TOO_LARGE: {p.name} (>100MB)")
        total += size
        if total > 200 * 1024 * 1024:
            raise ValueError("FILES_TOO_LARGE: total >200MB")
        stage_dir.mkdir(parents=True, exist_ok=True)
        target = stage_dir / _safe_stage_name(p.name)
        n = 1
        while target.exists():
            target = stage_dir / f"{target.stem}_{n}{target.suffix}"
            n += 1
        shutil.copy2(p, target)
        out.append(str(target.resolve()))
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


def _row_get(row, key: str, default=""):
    try:
        return row[key] if key in row.keys() else default
    except Exception:
        return default


def _has_table(conn, name: str) -> bool:
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except Exception:
        return False


def _card_doc_path(thread_id: str) -> str:
    return str((board_dir() / "tasks" / f"{thread_id}.md").resolve())


def _render_one_card_doc(conn, thread_id: str) -> str:
    card = conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone()
    if not card:
        return ""
    try:
        arts = json.loads(card["artifacts_json"] or "[]")
    except Exception:
        arts = []
    sums = conn.execute(
        "SELECT * FROM task_day_summaries WHERE thread_id=? ORDER BY day_key ASC", (thread_id,)).fetchall()
    tasks = conn.execute(
        "SELECT id,status,prompt,error,created_at,updated_at FROM tasks WHERE thread_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 30", (thread_id,)).fetchall()
    turns = conn.execute(
        "SELECT * FROM task_turns WHERE thread_id=? ORDER BY id DESC LIMIT 40", (thread_id,)).fetchall()
    lines = [
        f"# 任务卡：{card['title']}",
        "",
        f"- 线程 ID：{thread_id}",
        f"- 平台：{card['platform']}",
        f"- 状态：{_status_label(card['status'])}（{card['status']}）",
        f"- 最近 task_id：{card['latest_task_id']}",
        f"- 最近 session_id：{card['session_id']}",
        f"- 工作目录：{card['cwd'] or '（默认工作区）'}",
        f"- 创建时间：{local_day_key(card['created_at'])}",
        f"- 最近更新：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(float(card['updated_at'] or 0) / 1000.0))}",
        "",
        "## 任务目标",
        card["goal"] or "（无）",
        "",
        "## 最新日终总结",
        card["summary"] or "（当日进行中，尚未归档；下面保留今天的原始传话记录，跨天会自动压缩并清理）",
        "",
        "## 日终总结归档",
    ]
    if sums:
        for s in sums:
            lines += [f"### {s['day_key']}", s["summary"] or "（无）", ""]
    else:
        lines += ["（暂无归档）", ""]
    lines.append("## 产物（完整路径）")
    if arts:
        for a in arts:
            lines.append(f"- {a.get('title') or os.path.basename(a.get('path', ''))}：`{a.get('path', '')}`")
    else:
        lines.append("- 暂无")
    lines += ["", "## 最近执行记录"]
    if tasks:
        for t in tasks[:12]:
            snippet = _clip(t["prompt"] or t["error"] or "", 100)
            lines.append(f"- {t['id']} · {_status_label(t['status'])} · {local_day_key(t['updated_at'])} · {snippet}")
    else:
        lines.append("- 暂无")
    lines += ["", "## 今日原始传话记录（跨天归档后清理）"]
    if turns:
        for t in reversed(turns):
            tag = "用户指令" if t["role"] == "instruction" else "工作台反馈"
            lines.append(f"- [{tag}] {_clip(t['content'], 300)}")
    else:
        lines.append("- 暂无（已归档）")
    text = "\n".join(lines).strip() + "\n"
    try:
        p = board_dir() / "tasks" / f"{thread_id}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        conn.execute("UPDATE task_cards SET doc_path=? WHERE thread_id=?", (str(p.resolve()), thread_id))
    except Exception:
        pass
    return text


def _render_all_boards(conn) -> dict:
    """用给定连接渲染任务卡/平台总控板/任务总表；任务终态、归档和工具调用共用。"""
    with BOARD_LOCK:
        cards = [dict(r) for r in conn.execute(
            "SELECT * FROM task_cards ORDER BY updated_at DESC").fetchall()]
        bdir = board_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "tasks").mkdir(parents=True, exist_ok=True)
        for c in cards:
            _render_one_card_doc(conn, c["thread_id"])
        now_text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        status_sum = _board_status_summary(cards)
        idx = [
            "# 桌宠 AI 工作台 · 任务总板",
            "",
            f"生成时间：{now_text}",
            f"任务总数：{status_sum['total']}（进行中 {status_sum['running']} / 待审批 {status_sum['waiting_approval']} / "
            f"已完成 {status_sum['done']} / 失败·搁置 {status_sum['failed'] + status_sum['cancelled']}）",
            "",
            "| 线程 ID | 平台 | 任务 | 状态 | 最近更新 | 产物 | 任务卡 |",
            "|---|---|---|---|---|---|---|",
        ]
        for c in cards:
            try:
                n_art = len(json.loads(c.get("artifacts_json") or "[]"))
            except Exception:
                n_art = 0
            up = time.strftime("%m-%d %H:%M", time.localtime(float(c.get("updated_at") or 0) / 1000.0))
            idx.append(f"| {c['thread_id']} | {PLATFORMS.get(c['platform'], {}).get('label', c['platform'])} | "
                       f"{_clip(c.get('title') or '', 36)} | {_status_label(c.get('status', ''))} | {up} | {n_art} | "
                       f"[tasks/{c['thread_id']}.md](tasks/{c['thread_id']}.md) |")
        if not cards:
            idx.append("| — | — | 暂无任务 | — | — | — | — |")
        index_path = bdir / "index.md"
        index_path.write_text("\n".join(idx) + "\n", encoding="utf-8")
        paths = {"index": str(index_path.resolve())}
        for platform, meta in PLATFORMS.items():
            pc = [c for c in cards if c.get("platform") == platform]
            ss = _board_status_summary(pc)
            lines = [
                f"# 平台总控板 · {meta['label']}（{platform}）",
                "",
                f"生成时间：{now_text}",
                f"任务总数：{ss['total']}（进行中 {ss['running']} / 待审批 {ss['waiting_approval']} / "
                f"已完成 {ss['done']} / 失败·搁置 {ss['failed'] + ss['cancelled']}）",
                "",
                "| 线程 ID | 任务 | 状态 | 最近更新 | 最近 task_id | 产物 | 任务卡 |",
                "|---|---|---|---|---|---|---|",
            ]
            for c in pc:
                try:
                    n_art = len(json.loads(c.get("artifacts_json") or "[]"))
                except Exception:
                    n_art = 0
                up = time.strftime("%m-%d %H:%M", time.localtime(float(c.get("updated_at") or 0) / 1000.0))
                lines.append(f"| {c['thread_id']} | {_clip(c.get('title') or '', 40)} | "
                             f"{_status_label(c.get('status', ''))} | {up} | {c.get('latest_task_id', '')} | "
                             f"{n_art} | [tasks/{c['thread_id']}.md](tasks/{c['thread_id']}.md) |")
            if not pc:
                lines.append("| — | 暂无任务 | — | — | — | — | — |")
            p = bdir / f"{platform}.md"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            paths[platform] = str(p.resolve())
        try:
            conn.commit()
        except Exception:
            pass
        return paths


def _record_turn(conn, thread_id: str, task_id: str, day_key: str, role: str, content: str, at: int | None = None):
    if not _has_table(conn, "task_turns"):
        return
    text = _clip(content, 2400)
    if not text:
        return
    conn.execute(
        "INSERT INTO task_turns(thread_id,task_id,day_key,role,content,at) VALUES(?,?,?,?,?,?)",
        (thread_id, task_id, day_key or today_key(), role, text, at or now_ms()))


def _collect_thread_artifacts(conn, thread_id: str) -> list[dict]:
    if not _has_table(conn, "artifacts"):
        return []
    try:
        rows = conn.execute(
            "SELECT a.id, a.task_id, a.path, a.kind, a.title, a.created_at "
            "FROM artifacts a JOIN tasks t ON t.id=a.task_id WHERE t.thread_id=? "
            "ORDER BY a.created_at ASC, a.rowid ASC", (thread_id,)).fetchall()
    except Exception:
        return []
    seen: dict[str, dict] = {}
    for r in rows:
        p = str(r["path"] or "")
        if not p:
            continue
        seen[p] = {"id": r["id"], "task_id": r["task_id"], "path": p,
                   "kind": r["kind"] or "", "title": r["title"] or os.path.basename(p),
                   "created_at": r["created_at"]}
    return list(seen.values())


def _sync_card_from_tasks(conn, thread_id: str) -> dict | None:
    """从 tasks/artifacts 同步任务卡机器字段（状态、最近 task/session、产物清单）。"""
    if not thread_id or not _has_table(conn, "task_cards"):
        return None
    card_row = conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone()
    tasks = conn.execute(
        "SELECT * FROM tasks WHERE thread_id=? ORDER BY created_at ASC, rowid ASC", (thread_id,)).fetchall()
    if not tasks:
        return dict(card_row) if card_row else None
    first, latest = tasks[0], tasks[-1]
    arts = _collect_thread_artifacts(conn, thread_id)
    now = now_ms()
    if not card_row:
        conn.execute(
            "INSERT INTO task_cards(thread_id,platform,title,goal,summary,status,root_task_id,latest_task_id,"
            "session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (thread_id, latest["platform"], _thread_title(first["prompt"]), _clip(first["prompt"], 300), "",
             latest["status"], first["id"], latest["id"], latest["session_id"], latest["cwd"] or "",
             local_day_key(first["created_at"]), json.dumps(arts, ensure_ascii=False),
             _card_doc_path(thread_id), first["created_at"] or now, latest["updated_at"] or now))
        return dict(conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone())
    conn.execute(
        "UPDATE task_cards SET platform=?, status=?, latest_task_id=?, session_id=?, cwd=?, "
        "root_task_id=CASE WHEN root_task_id='' THEN ? ELSE root_task_id END, "
        "artifacts_json=?, doc_path=CASE WHEN doc_path='' THEN ? ELSE doc_path END, updated_at=? "
        "WHERE thread_id=?",
        (latest["platform"], latest["status"], latest["id"], latest["session_id"], latest["cwd"] or "",
         first["id"], json.dumps(arts, ensure_ascii=False), _card_doc_path(thread_id),
         latest["updated_at"] or now, thread_id))
    return dict(conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone())


def _register_card_for_task(conn, task_id: str, thread_id: str, platform: str, prompt: str,
                            session_id: str, cwd: str, status: str, turn_prompt: str = "") -> bool:
    """任务创建时登记/更新任务卡，并记录一条原始指令 turn。返回是否新线程。"""
    now = now_ms()
    card_row = conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone()
    new_thread = card_row is None
    goal_src = (turn_prompt or prompt or "").strip()
    if new_thread:
        conn.execute(
            "INSERT INTO task_cards(thread_id,platform,title,goal,summary,status,root_task_id,latest_task_id,"
            "session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (thread_id, platform, _thread_title(goal_src), _clip(goal_src, 300), "", status,
             task_id, task_id, session_id, cwd or "", today_key(), "[]",
             _card_doc_path(thread_id), now, now))
    else:
        conn.execute(
            "UPDATE task_cards SET platform=?, status=?, latest_task_id=?, session_id=?, cwd=?, "
            "day_key=?, updated_at=? WHERE thread_id=?",
            (platform, status, task_id, session_id, cwd or "", today_key(), now, thread_id))
    _record_turn(conn, thread_id, task_id, today_key(), "instruction", goal_src, now)
    return new_thread


def _after_task_finalized(conn, task_id: str, reply_text: str | None = None, record_reply: bool = True):
    """任务终态/失败/取消后：追加工作台原始回复 turn，并同步任务卡机器字段。"""
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return
        thread_id = (_row_get(row, "thread_id", "") or "").strip() or task_id
        text = reply_text if reply_text is not None else _task_reply_text(row)
        if record_reply:
            _record_turn(conn, thread_id, task_id, today_key(), "reply", text or "", now_ms())
        _sync_card_from_tasks(conn, thread_id)
        try:
            _render_all_boards(conn)
        except Exception:
            pass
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
        "model": _row_get(row, "model", "") or "",
        "reasoning_effort": _row_get(row, "reasoning_effort", "") or "",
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
    try:
        _after_task_finalized(conn, task_id)
        conn.commit()
    except Exception:
        pass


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
        try:
            _nfiles = len(json.loads(row["files_json"] or "[]"))
        except Exception:
            _nfiles = 0
        if row["platform"] == "xiaohuanxiong":
            conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                         (task_id, "task.started",
                          f"executor=web platform=xiaohuanxiong resume={bool(remote_id)} files={_nfiles}", now_ms()))
            conn.commit()
            _run_xhx_web_task(conn, task_id, row, cwd, before, remote_id)
            return
        model = (_row_get(row, "model", "") or "").strip()
        effort = (_row_get(row, "reasoning_effort", "") or "").strip()
        cmd = build_cli_command(row["platform"], row["prompt"], cwd, remote_id,
                                model=model, reasoning_effort=effort)
        conn.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)",
                     (task_id, "task.started",
                      f"executor=real platform={row['platform']} resume={bool(remote_id)} files={_nfiles} "
                      f"model={model or 'default'} effort={effort or 'default'}", now_ms()))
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
            _after_task_finalized(conn, task_id)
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
        _ensure_column(self.conn, "tasks", "model", "TEXT DEFAULT ''")
        _ensure_column(self.conn, "tasks", "reasoning_effort", "TEXT DEFAULT ''")
        _ensure_column(self.conn, "tasks", "thread_id", "TEXT DEFAULT ''")
        self.conn.commit()
        self.lock = threading.RLock()
        self._migrate_legacy_cards()
        try:
            self._compact_due_days()
        except Exception:
            pass

    def _migrate_legacy_cards(self) -> None:
        """旧任务库迁移：补 thread_id，并为历史任务回填任务卡（不覆盖已有摘要）。"""
        try:
            rows = self.conn.execute(
                "SELECT id,parent_task_id,thread_id,platform,prompt,cwd,session_id,created_at,updated_at,status "
                "FROM tasks ORDER BY created_at ASC, rowid ASC").fetchall()
        except Exception:
            return
        id_to_thread: dict[str, str] = {}
        threads: list[str] = []
        for r in rows:
            tid = r["id"]
            th = (r["thread_id"] or "").strip() if "thread_id" in r.keys() else ""
            if not th:
                parent = (r["parent_task_id"] or "").strip()
                th = id_to_thread.get(parent) or (parent if parent else tid)
                try:
                    self.conn.execute("UPDATE tasks SET thread_id=? WHERE id=?", (th, tid))
                except Exception:
                    pass
            id_to_thread[tid] = th
            if th not in threads:
                threads.append(th)
        for th in threads:
            try:
                _sync_card_from_tasks(self.conn, th)
            except Exception:
                pass
        self.conn.commit()
        if threads:
            try:
                self._render_boards()
            except Exception:
                pass

    def _refresh_cards_from_tasks(self) -> int:
        """把 tasks/artifacts 的最新状态同步回所有任务卡（审批拒绝/取消等外部写入也能反映）。"""
        if not _has_table(self.conn, "task_cards"):
            return 0
        n = 0
        try:
            rows = self.conn.execute("SELECT thread_id FROM task_cards").fetchall()
            for r in rows:
                _sync_card_from_tasks(self.conn, r["thread_id"])
                n += 1
            self.conn.commit()
        except Exception:
            pass
        return n

    # ---------- K315：任务卡 / 平台总控板 / 日终归档 / 待确认问题 ----------

    def _handoff_prefix(self, thread_id: str) -> str:
        """跨天新子会话的第一条指令前缀：只带任务卡摘要和产物路径，不带昨天废话。"""
        card = self.conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone()
        if not card:
            return ""
        parts = [f"【跨天任务卡接续】{card['title']}（平台：{card['platform']}，线程：{thread_id}）",
                 f"任务目标：{_clip(card['goal'], 260)}"]
        sums = self.conn.execute(
            "SELECT day_key, summary FROM task_day_summaries WHERE thread_id=? ORDER BY day_key DESC LIMIT 3",
            (thread_id,)).fetchall()
        if sums:
            parts.append("此前日终总结：")
            for s in reversed(sums):
                parts.append(f"- {s['day_key']}：{_clip(s['summary'], 500)}")
        elif card["summary"]:
            parts.append("此前摘要：" + _clip(card["summary"], 500))
        try:
            arts = json.loads(card["artifacts_json"] or "[]")
        except Exception:
            arts = []
        if arts:
            parts.append("已有产物（完整路径，直接复用，不要重做已完成部分）：")
            for a in arts[-8:]:
                parts.append(f"- {a.get('title') or os.path.basename(a.get('path', ''))}: {a.get('path', '')}")
        parts.append("【本轮用户新指令】只处理下面的新要求；若信息不足，先说明缺什么再继续。")
        return "\n".join(parts) + "\n"

    def _build_day_summary(self, thread_id: str, day_key: str, turns: list) -> tuple[str, list[dict]]:
        instructions = [t for t in turns if t["role"] == "instruction"]
        replies = [t for t in turns if t["role"] == "reply"]
        latest = self.conn.execute(
            "SELECT status FROM tasks WHERE thread_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (thread_id,)).fetchone()
        status = latest["status"] if latest else ""
        try:
            arows = self.conn.execute(
                "SELECT a.path, a.title, a.kind, a.created_at FROM artifacts a JOIN tasks t ON t.id=a.task_id "
                "WHERE t.thread_id=? ORDER BY a.created_at ASC, a.rowid ASC", (thread_id,)).fetchall()
        except Exception:
            arows = []
        arts: dict[str, dict] = {}
        for a in arows:
            if local_day_key(a["created_at"]) == day_key and a["path"]:
                arts[a["path"]] = {"path": a["path"], "title": a["title"] or os.path.basename(a["path"]),
                                   "kind": a["kind"] or ""}
        art_list = list(arts.values())
        lines = [f"共 {len(instructions)} 次指令，日终状态：{_status_label(status)}。"]
        if instructions:
            lines.append("最近指令：" + _clip(instructions[-1]["content"], 180))
        if replies:
            lines.append("工作台反馈：" + _clip(replies[-1]["content"], 520))
        elif status in ("running", "queued", "waiting_approval"):
            lines.append("工作台反馈：任务仍在执行中，尚无最终回复。")
        lines.append("当日产物：" + ("；".join(f"{a['title']}（{a['path']}）" for a in art_list[:5]) or "无"))
        return _clip("\n".join(lines), 1200), art_list

    def _compact_due_days(self, before_day: str | None = None) -> list[dict]:
        """跨天收尾：把昨天及更早的原始传话压缩成任务卡日终总结，并删掉原始 turn。"""
        if not _has_table(self.conn, "task_turns") or not _has_table(self.conn, "task_day_summaries"):
            return []
        cutoff = before_day or today_key()
        compacted: list[dict] = []
        try:
            pairs = self.conn.execute(
                "SELECT DISTINCT thread_id, day_key FROM task_turns WHERE day_key != '' AND day_key < ? "
                "ORDER BY day_key ASC", (cutoff,)).fetchall()
            now = now_ms()
            for pair in pairs:
                th, dk = pair["thread_id"], pair["day_key"]
                turns = [dict(r) for r in self.conn.execute(
                    "SELECT * FROM task_turns WHERE thread_id=? AND day_key=? ORDER BY id ASC", (th, dk)).fetchall()]
                summary, arts = self._build_day_summary(th, dk, turns)
                self.conn.execute(
                    "INSERT INTO task_day_summaries(thread_id,day_key,summary,artifacts_json,status,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(thread_id,day_key) DO UPDATE SET "
                    "summary=excluded.summary, artifacts_json=excluded.artifacts_json, status=excluded.status, "
                    "updated_at=excluded.updated_at",
                    (th, dk, summary, json.dumps(arts, ensure_ascii=False),
                     (self.conn.execute("SELECT status FROM tasks WHERE thread_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                                        (th,)).fetchone() or {"status": ""})["status"], now, now))
                self.conn.execute("UPDATE task_cards SET summary=? WHERE thread_id=?", (summary, th))
                self.conn.execute("DELETE FROM task_turns WHERE thread_id=? AND day_key=?", (th, dk))
                compacted.append({"thread_id": th, "day_key": dk, "summary": summary})
            if compacted:
                self._refresh_cards_from_tasks()
                self.conn.commit()
                try:
                    self._render_boards()
                except Exception:
                    pass
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return []
        return compacted

    def _render_card_doc(self, thread_id: str) -> str:
        with BOARD_LOCK:
            text = _render_one_card_doc(self.conn, thread_id)
            try:
                self.conn.commit()
            except Exception:
                pass
            return text

    def _render_boards(self) -> dict:
        """确定性渲染平台总控板/任务总表/任务卡 Markdown（零 LLM 成本）。"""
        return _render_all_boards(self.conn)

    def get_pending_clarification(self) -> dict | None:
        if not _has_table(self.conn, "task_clarifications"):
            return None
        row = self.conn.execute(
            "SELECT * FROM task_clarifications WHERE resolved=0 ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        if int(row["expires_at"] or 0) <= now_ms():
            try:
                self.conn.execute("UPDATE task_clarifications SET resolved=1, resolved_at=? WHERE id=?",
                                  (now_ms(), row["id"]))
                self.conn.commit()
            except Exception:
                pass
            return None
        try:
            cands = json.loads(row["candidates_json"] or "[]")
        except Exception:
            cands = []
        return {"id": row["id"], "question": row["question"], "candidates": cands,
                "created_at": row["created_at"], "expires_at": row["expires_at"]}

    def ask_task_clarification(self, question: str, candidate_thread_ids: list | None = None) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("EMPTY_QUESTION")
        raw = candidate_thread_ids or []
        if not isinstance(raw, list):
            raise ValueError("CANDIDATES_MUST_BE_LIST")
        cands: list[dict] = []
        for item in raw[:5]:
            cid = str(item or "").strip()
            if not cid:
                continue
            card = self.conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (cid,)).fetchone()
            if not card:
                tr = self.conn.execute("SELECT thread_id FROM tasks WHERE id=?", (cid,)).fetchone()
                if tr:
                    card = self.conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (tr["thread_id"],)).fetchone()
            if card:
                cands.append({"thread_id": card["thread_id"], "platform": card["platform"],
                              "title": card["title"], "status": _status_label(card["status"]),
                              "latest_task_id": card["latest_task_id"]})
        now = now_ms()
        self.conn.execute("UPDATE task_clarifications SET resolved=1, resolved_at=? WHERE resolved=0", (now,))
        cur = self.conn.execute(
            "INSERT INTO task_clarifications(question,candidates_json,created_at,expires_at,resolved,resolved_at) "
            "VALUES(?,?,?,?,0,0)", (question, json.dumps(cands, ensure_ascii=False), now, now + 24 * 3600 * 1000))
        cid = cur.lastrowid
        self.conn.commit()
        res = {"ok": True, "id": cid, "question": question, "candidates": cands, "expires_at": now + 24 * 3600 * 1000}
        self._audit("ask_task_clarification", {"question": question, "candidate_thread_ids": raw}, res)
        return res

    def clear_task_clarification(self, clarification_id: int = 0) -> dict:
        now = now_ms()
        if clarification_id:
            cur = self.conn.execute("UPDATE task_clarifications SET resolved=1, resolved_at=? WHERE id=? AND resolved=0",
                                    (now, int(clarification_id)))
        else:
            cur = self.conn.execute("UPDATE task_clarifications SET resolved=1, resolved_at=? WHERE resolved=0", (now,))
        self.conn.commit()
        res = {"ok": True, "cleared": int(cur.rowcount or 0)}
        self._audit("clear_task_clarification", {"id": clarification_id}, res)
        return res

    def list_task_board(self, platform: str = "", limit: int = 30) -> dict:
        platform = normalize_platform(platform)
        limit = max(1, min(int(limit), 100))
        self._compact_due_days()
        self._refresh_cards_from_tasks()
        all_cards = [dict(r) for r in self.conn.execute(
            "SELECT * FROM task_cards ORDER BY updated_at DESC").fetchall()]
        cards = [c for c in all_cards if not platform or c["platform"] == platform]
        by_platform: dict[str, int] = {}
        for c in all_cards:
            by_platform[c["platform"]] = by_platform.get(c["platform"], 0) + 1
        out_tasks = []
        for c in cards[:limit]:
            try:
                arts = json.loads(c.get("artifacts_json") or "[]")
            except Exception:
                arts = []
            out_tasks.append({
                "thread_id": c["thread_id"], "platform": c["platform"], "title": c["title"],
                "goal": _clip(c["goal"], 160), "summary": _clip(c["summary"], 260),
                "status": c["status"], "status_label": _status_label(c["status"]),
                "latest_task_id": c["latest_task_id"], "session_id": c["session_id"], "cwd": c["cwd"],
                "created_at": c["created_at"], "updated_at": c["updated_at"],
                "artifacts": arts[-5:], "artifact_count": len(arts),
                "doc_path": c.get("doc_path") or _card_doc_path(c["thread_id"]),
            })
        res = {
            "mode": hub_mode(), "board_dir": str(board_dir()), "board_path": str((board_dir() / "index.md").resolve()),
            "total_tasks": len(all_cards), "matched": len(cards),
            "counts": _board_status_summary(all_cards), "counts_by_platform": by_platform,
            "tasks": out_tasks,
            "pending_clarification": self.get_pending_clarification(),
            "note": "任务详情用 get_task_card(thread_id)；按内容找任务用 search_tasks(query)。",
        }
        self._audit("list_task_board", {"platform": platform, "limit": limit},
                    {"total": len(all_cards), "matched": len(cards)})
        return res

    def get_task_card(self, thread_id: str = "", task_id: str = "") -> dict:
        thread_id = (thread_id or "").strip()
        task_id = (task_id or "").strip()
        if not thread_id and task_id:
            row = self.conn.execute("SELECT thread_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            thread_id = (row["thread_id"] if row and "thread_id" in row.keys() else "") or task_id
        if not thread_id:
            raise ValueError("MISSING_THREAD_OR_TASK_ID")
        self._compact_due_days()
        self._refresh_cards_from_tasks()
        _sync_card_from_tasks(self.conn, thread_id)
        self.conn.commit()
        card = self.conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone()
        if not card:
            raise ValueError(f"TASK_CARD_NOT_FOUND: {thread_id}")
        try:
            arts = json.loads(card["artifacts_json"] or "[]")
        except Exception:
            arts = []
        art_out = []
        for a in arts:
            p = a.get("path", "")
            try:
                exists = os.path.isfile(p)
                size = os.path.getsize(p) if exists else 0
            except OSError:
                exists, size = False, 0
            art_out.append({**a, "exists": exists, "size": size})
        sums = [dict(r) for r in self.conn.execute(
            "SELECT day_key, summary, status, updated_at FROM task_day_summaries WHERE thread_id=? ORDER BY day_key ASC",
            (thread_id,)).fetchall()]
        turns = [dict(r) for r in self.conn.execute(
            "SELECT task_id, day_key, role, content, at FROM task_turns WHERE thread_id=? ORDER BY id DESC LIMIT 30",
            (thread_id,)).fetchall()]
        turns.reverse()
        latest = self.conn.execute(
            "SELECT * FROM tasks WHERE id=?", (card["latest_task_id"],)).fetchone()
        latest_info = None
        if latest:
            latest_info = {
                "task_id": latest["id"], "status": latest["status"], "status_label": _status_label(latest["status"]),
                "prompt": _clip(latest["prompt"], 400), "reply": _clip(_task_reply_text(latest), 900),
                "error": _clip(latest["error"], 300), "model": _row_get(latest, "model", ""),
                "reasoning_effort": _row_get(latest, "reasoning_effort", ""),
                "session_id": latest["session_id"], "updated_at": latest["updated_at"],
            }
        doc_text = self._render_card_doc(thread_id)
        card_dict = dict(self.conn.execute("SELECT * FROM task_cards WHERE thread_id=?", (thread_id,)).fetchone())
        res = {
            "card": {**card_dict, "status_label": _status_label(card["status"])},
            "artifacts": art_out, "day_summaries": sums, "recent_turns": turns,
            "latest_task": latest_info,
            "doc_path": card_dict.get("doc_path") or _card_doc_path(thread_id),
            "doc_text": doc_text,
        }
        self._audit("get_task_card", {"thread_id": thread_id, "task_id": task_id},
                    {"status": card["status"], "artifacts": len(art_out)})
        return res

    def search_tasks(self, query: str = "", platform: str = "", status: str = "", limit: int = 10) -> dict:
        platform = normalize_platform(platform)
        limit = max(1, min(int(limit), 30))
        self._compact_due_days()
        self._refresh_cards_from_tasks()
        cards = [dict(r) for r in self.conn.execute(
            "SELECT * FROM task_cards ORDER BY updated_at DESC").fetchall()]
        terms = [t.lower() for t in (query or "").strip().split() if t.strip()]
        results = []
        for c in cards:
            if platform and c["platform"] != platform:
                continue
            if status and (c["status"] or "") != status and _status_label(c["status"]) != status:
                continue
            th = c["thread_id"]
            try:
                arts = json.loads(c.get("artifacts_json") or "[]")
            except Exception:
                arts = []
            sums = [r["summary"] or "" for r in self.conn.execute(
                "SELECT summary FROM task_day_summaries WHERE thread_id=?", (th,)).fetchall()]
            turns = [r["content"] or "" for r in self.conn.execute(
                "SELECT content FROM task_turns WHERE thread_id=?", (th,)).fetchall()]
            tasks = self.conn.execute(
                "SELECT prompt, result, error FROM tasks WHERE thread_id=? ORDER BY created_at DESC LIMIT 20",
                (th,)).fetchall()
            task_texts = []
            for t in tasks:
                task_texts.append(t["prompt"] or "")
                task_texts.append(_task_reply_text(t))
                task_texts.append(t["error"] or "")
            title = c["title"] or ""
            goal = c["goal"] or ""
            summary = c["summary"] or ""
            art_texts = [f"{a.get('title','')} {a.get('path','')}" for a in arts]
            hay_parts = [title, goal, summary, *sums, *turns, *art_texts, *task_texts]
            hay = "\n".join(hay_parts).lower()
            score = 0.0
            snippet = ""
            if terms:
                if not all(term in hay for term in terms):
                    continue
                for term in terms:
                    if term in title.lower():
                        score += 4
                    if term in goal.lower():
                        score += 3
                    if term in summary.lower() or any(term in s.lower() for s in sums):
                        score += 2
                    if any(term in a.lower() for a in art_texts):
                        score += 2
                    if any(term in t.lower() for t in turns):
                        score += 1
                    if any(term in t.lower() for t in task_texts):
                        score += 1
                for raw in (title, goal, summary, *sums, *turns, *art_texts, *task_texts):
                    low = (raw or "").lower()
                    hit = next((t for t in terms if t in low), "")
                    if hit:
                        i = low.find(hit)
                        snippet = _clip((raw or "")[max(0, i - 60):i + 180], 220)
                        if snippet:
                            break
            results.append({
                "thread_id": th, "platform": c["platform"], "title": title,
                "status": c["status"], "status_label": _status_label(c["status"]),
                "summary": _clip(summary or goal, 240),
                "latest_task_id": c["latest_task_id"], "updated_at": c["updated_at"],
                "artifacts": arts[-5:], "artifact_count": len(arts),
                "score": round(score, 2), "snippet": snippet,
                "doc_path": c.get("doc_path") or _card_doc_path(th),
            })
        results.sort(key=lambda x: (-x["score"], -float(x["updated_at"] or 0)))
        out = results[:limit]
        res = {"query": query, "total_matches": len(results), "tasks": out,
               "pending_clarification": self.get_pending_clarification(),
               "note": "仅有一个候选也先用自然语言向用户确认；不确定时调用 ask_task_clarification 并列出候选。"}
        self._audit("search_tasks", {"query": query, "platform": platform, "status": status, "limit": limit},
                    {"matches": len(results)})
        return res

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
                "supports_model": platform != "xiaohuanxiong",
                "supports_effort": platform != "xiaohuanxiong",
                "effort_levels": list(EFFORT_LEVELS.get(platform, ())),
                **({"note": note} if note else {}),
            })
        res = {"mode": mode, "workbenches": items}
        self._audit("list_workbenches", {}, res)
        return res

    def list_models(self, platform: str = "", refresh: bool = False) -> dict:
        platform = normalize_platform(platform)
        res = get_model_catalog(platform, refresh=refresh)
        self._audit("list_models", {"platform": platform, "refresh": refresh},
                    {"platforms": list(res.get("platforms", {}))})
        return res

    def list_sessions(self, platform: str, query: str = "") -> dict:
        platform = normalize_platform(platform)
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
                      files: list | None = None, risk: str = "low", parent_task_id: str = "",
                      model: str | None = None, reasoning_effort: str | None = None,
                      _thread_id: str = "", _turn_prompt: str = "") -> dict:
        platform = normalize_platform(platform)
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
        model_v, effort_v = _normalize_model_effort(platform, model, reasoning_effort)
        mode = hub_mode()
        effective_cwd = cwd.strip() if cwd else str(WORKSPACE_ROOT / platform)
        Path(effective_cwd).mkdir(parents=True, exist_ok=True)
        # 先发任务 ID，再把 CLI 附件复制到任务工作区（失败即拒绝，不入库）
        tid = "task_" + short_hash(f"{platform}|{effective_cwd}|{time.time_ns()}|{os.urandom(6).hex()}", 12)
        files_used = _stage_cli_files(platform, files, effective_cwd, tid)
        full_prompt = prompt
        if files_used:
            full_prompt = prompt + "\n\nReference files:\n" + "\n".join(f"- {f}" for f in files_used)
        sid = self._get_session(platform, session, effective_cwd)
        approval = 1 if needs_approval(prompt, risk) else 0
        if approval:
            status = "waiting_approval"
        elif mode == "mock":
            status = "done"
        else:
            status = "running"
        now = now_ms()
        thread_id = (_thread_id or "").strip()
        if not thread_id and parent_task_id:
            prow = self.conn.execute("SELECT thread_id FROM tasks WHERE id=?", (parent_task_id,)).fetchone()
            thread_id = ((prow["thread_id"] if prow and "thread_id" in prow.keys() else "") or "").strip()
            if not thread_id:
                thread_id = parent_task_id
        if not thread_id:
            thread_id = tid
        self.conn.execute(
            "INSERT INTO tasks(id,platform,session_id,parent_task_id,prompt,cwd,files_json,status,requires_approval,"
            "executor,model,reasoning_effort,result,error,exit_code,remote_session_id,created_at,updated_at,thread_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, platform, sid, parent_task_id, full_prompt, effective_cwd,
             json.dumps(files_used, ensure_ascii=False), status, approval, mode,
             model_v, effort_v, "", "", 0, "", now, now, thread_id))
        self.conn.execute(
            "UPDATE sessions SET updated_at=?, cwd=CASE WHEN cwd='' THEN ? ELSE cwd END, "
            "title=CASE WHEN title='' THEN ? ELSE title END WHERE session_id=?",
            (now, effective_cwd, prompt[:60], sid))
        self._event(tid, "created", f"platform={platform} session={sid} approval={approval} risk={risk} mode={mode} "
                                    f"model={model_v or 'default'} effort={effort_v or 'default'}")
        new_thread = _register_card_for_task(
            self.conn, tid, thread_id, platform, full_prompt, sid, effective_cwd, status,
            turn_prompt=_turn_prompt or prompt)
        if approval:
            self._event(tid, "approval.required", "需要用户在桌宠 UI 明确确认后才能执行")
            self.conn.commit()
        elif mode == "mock":
            self._event(tid, "task.started", "executor=mock")
            mock_reply = f"[MOCK:{platform}] 已收到任务（mock 模式）：{prompt[:200]}"
            result = json.dumps({
                "mock": True,
                "platform": platform,
                "session_id": sid,
                "model": model_v,
                "reasoning_effort": effort_v,
                "reply": mock_reply,
            }, ensure_ascii=False)
            self.conn.execute("UPDATE tasks SET result=?, updated_at=? WHERE id=?", (result, now_ms(), tid))
            self._event(tid, "task.completed", "mock")
            self.conn.commit()
            _after_task_finalized(self.conn, tid)
            self.conn.commit()
        else:
            self.conn.commit()
            threading.Thread(target=_run_real_task, args=(str(self.db_path), tid), daemon=True).start()
        try:
            self._render_boards()
        except Exception:
            pass
        res = {"task_id": tid, "status": status, "platform": platform, "session_id": sid,
               "requires_approval": bool(approval), "executor": mode, "mock": mode == "mock",
               "model": model_v, "reasoning_effort": effort_v, "thread_id": thread_id,
               "files": len(files_used)}
        self._audit("dispatch_task", {"platform": platform, "prompt": prompt, "session": session,
                                      "risk": risk, "model": model_v, "reasoning_effort": effort_v}, res)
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

    def resume_task(self, task_id: str, prompt: str, files: list | None = None,
                    model: str | None = None, reasoning_effort: str | None = None) -> dict:
        old = self._row_task(task_id)
        if not old:
            raise ValueError(f"TASK_NOT_FOUND: {task_id}")
        if not (prompt or "").strip():
            raise ValueError("EMPTY_PROMPT")
        if old["status"] not in TERMINAL:
            raise ValueError(f"TASK_NOT_TERMINAL: status={old['status']}")
        self._compact_due_days()
        thread_id = (old.get("thread_id") or "").strip() or task_id
        old_day = local_day_key(old.get("created_at") or 0)
        today = today_key()
        cross_day = bool(old_day and old_day < today)
        # 不传模型/强度=继承上一任务的显式值；传空字符串=恢复该工作台 CLI 默认
        use_model = old.get("model", "") if model is None else model
        use_effort = old.get("reasoning_effort", "") if reasoning_effort is None else reasoning_effort
        if cross_day:
            # 新的一天开新的执行会话，只带任务卡摘要 + 产物路径，不续写昨天的废话
            handoff = self._handoff_prefix(thread_id)
            res = self.dispatch_task(old["platform"], handoff + (prompt or "").strip(),
                                     session="new", cwd=old["cwd"], files=files or [],
                                     parent_task_id=task_id, model=use_model,
                                     reasoning_effort=use_effort,
                                     _thread_id=thread_id, _turn_prompt=(prompt or "").strip())
            res["session_rotated"] = True
            res["handoff_from_day"] = old_day
        else:
            res = self.dispatch_task(old["platform"], prompt, session=old["session_id"],
                                     cwd=old["cwd"], files=files or [], parent_task_id=task_id,
                                     model=use_model, reasoning_effort=use_effort,
                                     _thread_id=thread_id, _turn_prompt=(prompt or "").strip())
            res["session_rotated"] = False
        res["resumed_from"] = task_id
        self._audit("resume_task", {"task_id": task_id, "prompt": prompt, "files": files or [],
                                    "model": use_model, "reasoning_effort": use_effort}, res)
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
            try:
                _after_task_finalized(self.conn, task_id, reply_text="任务已被用户取消（搁置）。", record_reply=True)
                self.conn.commit()
            except Exception:
                pass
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
            "SELECT id, platform, session_id, parent_task_id, status, requires_approval, executor, "
            "model, reasoning_effort, result, error, "
            "exit_code, remote_session_id, created_at, updated_at, thread_id FROM tasks ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
        cards = {}
        if _has_table(self.conn, "task_cards"):
            for c in self.conn.execute("SELECT thread_id,title,summary,doc_path FROM task_cards").fetchall():
                cards[c["thread_id"]] = dict(c)
        out = []
        for r in rows:
            d = dict(r)
            card = cards.get(d.get("thread_id") or "", {})
            d["title"] = card.get("title", "")
            d["summary"] = card.get("summary", "")
            d["doc_path"] = card.get("doc_path", "")
            out.append(d)
        res = {"tasks": out}
        self._audit("get_recent_tasks", {"limit": limit}, {"count": len(rows)})
        return res


TOOL_DEFS = [
    {
        "name": "list_workbenches",
        "description": "列出所有下级工作台的在线/可用状态、能力标签、模型（model）/推理强度（reasoning_effort）支持情况与执行器模式（real/mock）。派发任务前先调用。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_models",
        "description": "列出各下级工作台当前可用的模型及推理强度档位（来自各 CLI 实时列表，带 5 分钟缓存）。用户点名模型/推理强度，或询问有哪些模型时先调用；小浣熊固定用网页默认模型，不支持指定。",
        "inputSchema": {
            "type": "object",
            "properties": {"platform": {"type": "string", "default": "",
                                        "description": "留空列出全部；可选 workbuddy / qoder_cn（别名 qwen_cn / 千问）/ doubao / xiaohuanxiong"},
                           "refresh": {"type": "boolean", "default": False,
                                       "description": "true=跳过缓存重新查询 CLI"}},
            "additionalProperties": False},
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
                "model": {"type": "string", "default": "",
                          "description": "可选：目标工作台使用的模型 ID/名称（先调 list_models 查可用项）。不传=使用桌宠设置里该工作台的默认模型；传空字符串=强制用该工作台 CLI 默认。小浣熊不支持。"},
                "reasoning_effort": {"type": "string", "default": "",
                                     "description": "可选：推理强度（如 low/medium/high/xhigh/max；WorkBuddy 还支持 minimal）。不传=使用桌宠设置默认；传空字符串=用 CLI 默认。小浣熊不支持。"},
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
        "description": "在同一托管/远程会话里追加指令（“继续/改一下”）；同一天续写原会话，跨天后 Hub 自动新开子会话并只带任务卡摘要+产物路径，避免继承昨天废话。可附带本地文件（小浣熊 Web 单任务≤5个/80MB）。",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "prompt": {"type": "string"},
            "files": {"type": "array", "items": {"type": "string"}, "default": [],
                          "description": "本地附件路径列表（可选，传绝对路径）；小浣熊 Web 单任务≤5个、总大小≤80MB"},
            "model": {"type": "string",
                      "description": "可选：续写时换用的模型 ID/名称。不传=继承上一任务；传空字符串=恢复该工作台 CLI 默认；小浣熊不支持。"},
            "reasoning_effort": {"type": "string",
                                 "description": "可选：续写时换用的推理强度。不传=继承上一任务；传空字符串=恢复 CLI 默认；小浣熊不支持。"},
        },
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
    {
        "name": "list_task_board",
        "description": "查看任务总板/平台总控板：所有从桌宠派出的任务总数、各状态数量（进行中/待审批/已完成/失败·搁置）、每项任务标题/线程ID/状态/产物数和任务卡路径；可带 platform 过滤。",
        "inputSchema": {"type": "object", "properties": {
            "platform": {"type": "string", "default": "", "description": "留空=全部；可选 workbuddy / qoder_cn / doubao / xiaohuanxiong"},
            "limit": {"type": "integer", "default": 30}},
            "additionalProperties": False},
    },
    {
        "name": "get_task_card",
        "description": "读取一个任务的进度文档/任务卡：目标、最新状态、日终总结、产物完整路径、最近一次工作台回复、任务卡 Markdown 路径。用户提到或要查看某个任务详情时调用；传 thread_id 或任一 task_id。",
        "inputSchema": {"type": "object", "properties": {
            "thread_id": {"type": "string", "default": ""},
            "task_id": {"type": "string", "default": ""}},
            "additionalProperties": False},
    },
    {
        "name": "search_tasks",
        "description": "按关键词搜索历史/当前任务（标题、目标、日终总结、今日传话、产物路径、执行结果）。用户说“刚才那个/继续周报那个/把材料给我”等指代不明确时先调用它找候选；只有一个候选也要向用户确认，多个候选必须让用户选。",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "default": ""},
            "platform": {"type": "string", "default": ""},
            "status": {"type": "string", "default": ""},
            "limit": {"type": "integer", "default": 10}},
            "additionalProperties": False},
    },
    {
        "name": "ask_task_clarification",
        "description": "用户指代的任务不唯一或不确定时，持久化一条待确认问题（约 24 小时有效），下一轮用户说“对/是/不是”仍能接上。question 必须是自然语言向用户确认/询问（如“你说的是 WorkBuddy 今天做的《周报整理》吗？”）；candidate_thread_ids 填 search_tasks/list_task_board 返回的候选线程 ID（0～5 个）。提问后必须等待用户回答，不能自行假定。",
        "inputSchema": {"type": "object", "properties": {
            "question": {"type": "string"},
            "candidate_thread_ids": {"type": "array", "items": {"type": "string"}, "default": []}},
            "required": ["question"], "additionalProperties": False},
    },
    {
        "name": "clear_task_clarification",
        "description": "用户确认或否定了待确认问题、或已明确任务后，清除待确认问题标记。",
        "inputSchema": {"type": "object", "properties": {
            "clarification_id": {"type": "integer", "default": 0}},
            "additionalProperties": False},
    },
]


def call_tool(hub: Hub, name: str, args: dict) -> dict:
    if name == "list_workbenches":
        return hub.list_workbenches()
    if name == "list_models":
        return hub.list_models(args.get("platform", ""), bool(args.get("refresh", False)))
    if name == "list_sessions":
        return hub.list_sessions(args.get("platform", ""), args.get("query", ""))
    if name == "dispatch_task":
        return hub.dispatch_task(args.get("platform", ""), args.get("prompt", ""),
                                 args.get("session", "new"), args.get("cwd", ""),
                                 args.get("files", []), args.get("risk", "low"),
                                 model=args.get("model"), reasoning_effort=args.get("reasoning_effort"))
    if name == "get_task":
        return hub.get_task(args.get("task_id", ""))
    if name == "wait_task":
        return hub.wait_task(args.get("task_id", ""), float(args.get("timeout_s", 30)))
    if name == "resume_task":
        return hub.resume_task(args.get("task_id", ""), args.get("prompt", ""), args.get("files", []),
                               model=args.get("model"), reasoning_effort=args.get("reasoning_effort"))
    if name == "cancel_task":
        return hub.cancel_task(args.get("task_id", ""))
    if name == "list_artifacts":
        return hub.list_artifacts(args.get("task_id", ""))
    if name == "get_recent_tasks":
        return hub.get_recent_tasks(int(args.get("limit", 10)))
    if name == "list_task_board":
        return hub.list_task_board(args.get("platform", ""), int(args.get("limit", 30) or 30))
    if name == "get_task_card":
        return hub.get_task_card(args.get("thread_id", ""), args.get("task_id", ""))
    if name == "search_tasks":
        return hub.search_tasks(args.get("query", ""), args.get("platform", ""),
                                args.get("status", ""), int(args.get("limit", 10) or 10))
    if name == "ask_task_clarification":
        return hub.ask_task_clarification(args.get("question", ""), args.get("candidate_thread_ids", []))
    if name == "clear_task_clarification":
        return hub.clear_task_clarification(int(args.get("clarification_id", 0) or 0))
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
        try:
            _render_all_boards(conn)
        except Exception:
            pass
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
            try:
                _after_task_finalized(conn, task_id)
                conn.commit()
            except Exception:
                pass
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