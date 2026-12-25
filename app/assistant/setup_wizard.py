"""K319 AI 工作台接管向导：一键准备 Hub 配置 + 生成可粘贴给总管工作台的接入指令。

目标流程（用户视角）：
1. 在桌宠顶栏点「AI 工作台设置」→ 选 WorkBuddy 或 豆包 → 点「复制接入指令」；
2. 把指令粘贴给选中的工作台（WorkBuddy / 豆包桌面端或 CLI 的对话框），它自己检查/安装 CLI、
   发起扫码登录并把二维码给用户；
3. 登录完成后，工作台按指令回调本地桌宠接口（或桌宠后台轮询探测到已登录），自动启用总管；
4. 用户不需要手工编辑 JSON，也不需要把密钥贴进聊天。

所有状态都落在当前用户数据目录；旧机器上已有 F 盘 Hub 资产时沿用旧路径（见 lead.py）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .. import settings_store
from ..config import RES_DIR, config
from ..core.safe import log_exc as _log_exc
from . import lead as lead_mod

LEADS: dict[str, str] = {"workbuddy": "小布 · WorkBuddy", "doubao": "小豆 · 豆包（ACP）"}
_NONCE_PREFIX = "assistant.setup.nonce."
_ARMED_KEY = "assistant.setup.armed_lead"
_ATTACHED_KEY = "assistant.setup.attached_lead"

_CACHE_LOCK = threading.Lock()
_LOGIN_CACHE: dict[str, dict] = {}
_PROBE_LOCK = threading.Lock()
_PROBE_LOCKS: dict[str, threading.Lock] = {name: threading.Lock() for name in LEADS}
_PROBE_THREADS: dict[str, threading.Thread] = {}
PROBE_TTL_S = 12.0
PROBE_TIMEOUT_S = {"doubao": 12, "workbuddy": 40}


def _clean_lead(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    if val not in LEADS:
        raise ValueError("lead 只能是 workbuddy 或 doubao")
    return val


def _get_internal(key: str, default: str = "") -> str:
    try:
        return str(settings_store.get(key, default) or default)
    except Exception:
        return default


def _set_internal(key: str, value: str) -> None:
    try:
        settings_store.set(key, str(value))
    except Exception:
        pass


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _hub_command() -> tuple[list[str], str]:
    """返回启动 Workbench Hub MCP 的命令前缀 + 失败原因（空串=成功）。

    打包态优先用随包的 DeskPetHub.exe（console 子系统，stdio 不会被桌面外壳吞掉）；
    开发态用当前 Python 解释器跑 scripts/workbench_hub_mcp.py。
    """
    env_exe = (os.environ.get("DESKPET_ASSISTANT_HUB_EXE") or "").strip()
    cands: list[Path] = [Path(env_exe)] if env_exe else []
    if _is_frozen():
        cands += [
            RES_DIR / "DeskPetHub.exe",
            RES_DIR / "assistant" / "DeskPetHub.exe",
            RES_DIR.parent / "DeskPetHub.exe",
        ]
    for p in cands:
        try:
            if p.is_file():
                return [str(p)], ""
        except OSError:
            continue
    script = lead_mod.hub_script_path()
    if not _is_frozen():
        if Path(sys.executable).is_file() and script.is_file():
            return [str(Path(sys.executable)), str(script)], ""
        return [], f"找不到 Python 或 Hub 脚本：{script}"
    # 兜底：有些老包没有 DeskPetHub.exe，但系统里可能装了 python
    for name in ("python.exe", "python", "python3"):
        py = shutil.which(name)
        if py and script.is_file():
            return [str(Path(py)), str(script)], ""
    return [], "缺少 Hub 运行程序（DeskPetHub.exe），请重新安装最新版小桌"


def _hub_env() -> dict[str, str]:
    env = dict(lead_mod._acp_env_defaults())  # Windows 下 ACP/WorkBuddy 都要的基础系统变量
    env.update({
        "WORKBENCH_HUB_DB": str(lead_mod.hub_db_path()),
        "WORKBENCH_HUB_WORKSPACE": str(lead_mod.hub_workspace_root()),
        "WORKBENCH_HUB_CLI_ROOT": str(lead_mod.cli_root()),
        "WORKBENCH_HUB_NODE": str(lead_mod.node_exe()),
        "WORKBENCH_HUB_MODE": "real",
        "PYTHONUTF8": "1",
    })
    xhx_py = os.environ.get("WORKBENCH_HUB_XHX_PYTHON") or ""
    if not xhx_py:
        for cand in (
            Path(r"F:\AITools\playwright-runtime\python.exe"),
            Path(r"F:\AITools\playwright-runtime\Scripts\python.exe"),
        ):
            try:
                if cand.is_file():
                    xhx_py = str(cand)
                    break
            except OSError:
                continue
    if xhx_py:
        env["WORKBENCH_HUB_XHX_PYTHON"] = xhx_py
    return env


def _ensure_hub_config() -> tuple[bool, str]:
    cfg_path = lead_mod.hub_config_path()
    cmd, err = _hub_command()
    if not cmd:
        return False, err
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        if cfg_path.exists():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
        server_name = "workbench_hub"
        for name, spec in servers.items():
            if lead_mod._is_hub_server(str(name), spec if isinstance(spec, dict) else {}):
                server_name = str(name)
                break
        servers[server_name] = {
            "command": cmd[0],
            "args": cmd[1:],
            "env": _hub_env(),
        }
        data["mcpServers"] = servers
        tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cfg_path)
        return True, str(cfg_path)
    except Exception as exc:  # noqa: BLE001
        return False, f"写 Hub 配置失败：{type(exc).__name__}: {exc}"


def _ensure_hub_db() -> tuple[bool, str]:
    db_path = lead_mod.hub_db_path()
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        if db_path.exists() and db_path.stat().st_size > 0:
            return True, str(db_path)
        script = lead_mod.hub_script_path()
        if not script.is_file():
            return False, f"Hub 脚本不存在：{script}"
        os.environ.setdefault("WORKBENCH_HUB_DB", str(db_path))
        os.environ.setdefault("WORKBENCH_HUB_WORKSPACE", str(lead_mod.hub_workspace_root()))
        os.environ.setdefault("WORKBENCH_HUB_CLI_ROOT", str(lead_mod.cli_root()))
        os.environ.setdefault("WORKBENCH_HUB_NODE", str(lead_mod.node_exe()))
        spec = importlib.util.spec_from_file_location("deskpet_setup_hub", str(script))
        if spec is None or spec.loader is None:
            return False, "Hub 脚本无法加载"
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        hub = mod.Hub(Path(db_path))
        try:
            hub.conn.close()
        except Exception:
            pass
        return True, str(db_path)
    except Exception as exc:  # noqa: BLE001
        return False, f"初始化 Hub 账本失败：{type(exc).__name__}: {exc}"


def _ensure_nonce(which: str, refresh: bool = False) -> str:
    key = _NONCE_PREFIX + which
    nonce = "" if refresh else _get_internal(key, "")
    if not nonce:
        nonce = uuid.uuid4().hex[:16]
        _set_internal(key, nonce)
    return nonce


def _ps_complete_command(which: str, nonce: str) -> str:
    port = int(getattr(config, "server_port", 8600) or 8600)
    body = json.dumps({"lead": which, "nonce": nonce}, ensure_ascii=False)
    # PowerShell 单引号字面量里不需要转义双引号，JSON 可直接放进去。
    return (
        "$body = '" + body.replace("'", "''") + "'; "
        f"Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:{port}/api/assistant/setup/complete' "
        "-ContentType 'application/json' -Body $body | ConvertTo-Json -Depth 6"
    )


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def detect_runtime(which: str) -> dict:
    """K694：先看本机到底装没装对应 CLI/运行时 + Hub 配置，有就填真实路径，没有就明确说“未检测到”。"""
    which = _clean_lead(which)
    node = Path(str(lead_mod.node_exe()))
    entry = Path(str(lead_mod.workbuddy_entry()))
    doubao = Path(str(lead_mod.doubao_exe()))
    cfg = lead_mod.hub_config_path()
    script = lead_mod.hub_script_path()
    hub_ok = bool(cfg.is_file() and script.is_file())
    if which == "doubao":
        cli_ok = doubao.is_file()
        runtime_ok = cli_ok
        cli_path = str(doubao)
        runtime_path = ""
        install_guide = (
            "未检测到豆包 CLI（小豆）。安装步骤：\n"
            "1) 先装 Node.js（https://nodejs.org/ 下载 LTS 版）；\n"
            "2) 打开 PowerShell 执行：npm install -g @bytedance/doubao-cli（安装时会自动下载豆包运行时）；\n"
            "3) 登录：doubao login --qr=full（用豆包/飞书 App 扫码）；\n"
            "4) 回到这里点「刷新状态」或重新打开 AI 工作台设置即可自动填好接入指令。"
        )
    else:
        runtime_ok = node.is_file()
        cli_ok = entry.is_file() and runtime_ok
        cli_path = str(entry)
        runtime_path = str(node)
        install_guide = (
            "未检测到 WorkBuddy CLI（小布）。安装步骤：\n"
            "1) 安装腾讯 WorkBuddy 桌面端（通常会自带 Node/CLI），或先装 Node.js LTS（https://nodejs.org/）；\n"
            "2) 打开 PowerShell 执行：npm install -g @tencent-ai/codebuddy-code；\n"
            "3) 运行 codebuddy 并输入 /login 扫码登录；\n"
            "4) 回到这里点「刷新状态」或重新打开 AI 工作台设置即可自动填好接入指令。"
        )
    detected = bool(cli_ok and runtime_ok and hub_ok)
    missing_parts = []
    if which == "doubao" and not cli_ok:
        missing_parts.append("豆包 CLI 运行时未检测到")
    if which == "workbuddy":
        if not runtime_ok:
            missing_parts.append("Node.js 未检测到")
        if not entry.is_file():
            missing_parts.append("WorkBuddy 入口未检测到")
    if not hub_ok:
        missing_parts.append("Hub 配置/脚本尚未生成")
    return {
        "lead": which, "detected": detected, "state": "detected" if detected else "not_detected",
        "state_label": "已检测到本机 CLI/运行时" if detected else "未检测到",
        "cli_ok": bool(cli_ok), "runtime_ok": bool(runtime_ok), "hub_ok": hub_ok,
        "cli_path": cli_path if cli_ok else "", "runtime_path": runtime_path if runtime_ok else "",
        "hub_config": str(cfg) if cfg.is_file() else "", "hub_config_path": str(cfg),
        "missing": missing_parts,
        "install_guide": "" if detected else install_guide,
    }


def _build_prompt(which: str, nonce: str, avail: dict) -> str:
    label = LEADS[which]
    det = detect_runtime(which)
    node = str(lead_mod.node_exe())
    entry = str(lead_mod.workbuddy_entry())
    cli_root = str(lead_mod.cli_root())
    doubao = str(lead_mod.doubao_exe())
    cfg = str(lead_mod.hub_config_path())
    notify = _ps_complete_command(which, nonce)
    common_tail = (
        f"4. 自检/登录通过后，务必执行下面这条 PowerShell 命令通知桌宠（不要省略，也不要把 token/密钥发到聊天里）：\n"
        f"   {notify}\n"
        f"   返回里 verified 为 True 就回复我「小桌已接入」；如果不是 True，把返回的 detail、missing 原样告诉我。\n\n"
        f"补充：Hub MCP 配置由桌宠在 {cfg} 自动生成，你不需要手改它；如果缺少 CLI，请尽量用本机已有 Node/npm 自动装好，"
        f"需要管理员权限或扫码时停下来让我操作。"
    )
    if which == "workbuddy":
        if det["cli_ok"]:
            step1 = (
                "1. 本机已检测到 WorkBuddy CLI，先检查版本：\n"
                f"   & {_ps_quote(node)} {_ps_quote(entry)} --version\n"
            )
            login_cmd = f"& {_ps_quote(node)} {_ps_quote(entry)}"
            self_cmd = f"& {_ps_quote(node)} {_ps_quote(entry)} -p \"只回复 OK\" --output-format json --max-turns 1"
        else:
            step1 = (
                "1. 本机尚未检测到 WorkBuddy CLI。请先检查本机有没有 node/npm（没有就安装 Node.js LTS 或 WorkBuddy 桌面端自带运行时），"
                f"再执行 npm install --prefix {_ps_quote(cli_root)} @tencent-ai/codebuddy-code；"
                "装完后用 where codebuddy 或 npm 全局目录找到真实入口并告诉我实际路径。\n"
            )
            login_cmd = "codebuddy"
            self_cmd = "codebuddy -p \"只回复 OK\" --output-format json --max-turns 1"
        return (
            f"你是我的桌面宠物「小桌」的 WorkBuddy 总管接入助手（总管昵称「小布」）。请直接在本机按顺序完成，不要只解释：\n"
            + step1 +
            f"2. 如果尚未登录：运行 {login_cmd}，在交互界面输入 /login，把二维码或登录链接展示给我扫码；登录完成后退出交互界面。\n"
            f"3. 做一次最小自检：{self_cmd}。返回 OK 算通过；如果提示 429/频率限制也算登录有效，记下来即可。\n"
            + common_tail
        )
    if det["cli_ok"]:
        step1 = (
            "1. 本机已检测到豆包 CLI，先检查版本：\n"
            f"   & {_ps_quote(doubao)} --version\n"
        )
        login_cmd = f"& {_ps_quote(doubao)} login --qr=full"
        verify_cmd = f"& {_ps_quote(doubao)} auth status --verify"
    else:
        step1 = (
            "1. 本机尚未检测到豆包 CLI。请先确认本机有 Node.js/npm（没有就安装 Node.js LTS），"
            f"再执行 npm install --prefix {_ps_quote(cli_root)} @bytedance/doubao-cli（postinstall 会下载豆包运行时）；"
            "装完后运行 doubao --version 并把实际路径告诉我。\n"
        )
        login_cmd = "doubao login --qr=full"
        verify_cmd = "doubao auth status --verify"
    return (
        f"你是我的桌面宠物「小桌」的豆包 ACP 总管接入助手。请直接在本机按顺序完成，不要只解释：\n"
        + step1 +
        f"2. 运行登录：{login_cmd}（或 login --qr=png 生成二维码图片），"
        "把二维码/链接展示给我用手机豆包或飞书 App 扫码确认。\n"
        f"3. 运行登录校验：{verify_cmd}，确认返回「登录成功，账号已通过验证」。\n"
        + common_tail
    )


def _summarize_output(text: str, limit: int = 260) -> str:
    lines = [ln.strip() for ln in (text or "").replace("\r", "\n").split("\n") if ln.strip()]
    skip = ("Git Bash not detected", "CodeBuddy Code will use PowerShell", "Git Bash-only features",
            "To enable Git Bash", "or set: CODEBUDDY", "Suppress this notice")
    lines = [ln for ln in lines if not any(s in ln for s in skip)]
    out = " | ".join(lines[-3:]) if lines else ""
    return out[:limit]


def _probe_login(which: str) -> dict:
    """实际探测所选总管是否已登录（安装/配置未就绪时直接返回 blocked）。"""
    avail = lead_mod.check_available(which)
    if not avail.get("ok"):
        missing = list(avail.get("missing") or [])
        return {"state": "blocked", "ok": False,
                "detail": "还需先完成：" + "；".join(missing) if missing else "安装/配置未就绪"}
    env = lead_mod.build_cli_env()
    timeout_s = PROBE_TIMEOUT_S.get(which, 15)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if which == "doubao":
            proc = subprocess.run(
                [str(lead_mod.doubao_exe()), "auth", "status", "--verify"],
                env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout_s, creationflags=creationflags,
            )
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            ok = proc.returncode == 0 and any(k in out for k in ("登录成功", "已通过验证", "logged in"))
            detail = _summarize_output(out) or ("登录有效" if ok else "尚未登录")
            return {"state": "ok" if ok else "failed", "ok": ok, "detail": detail,
                    "checked_at": time.time()}
        try:
            lead_mod.workspace_path().mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        proc = subprocess.run(
            [str(lead_mod.node_exe()), str(lead_mod.workbuddy_entry()),
             "-p", "只回复 OK", "--output-format", "json", "--max-turns", "1"],
            cwd=str(lead_mod.workspace_path()), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s, creationflags=creationflags,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        summary = _summarize_output(out)
        if any(k in out for k in ("429", "频率限制", "使用量已超出", "rate limit", "Rate limit")):
            return {"state": "ok", "ok": True,
                    "detail": "WorkBuddy 登录有效（当前触发频率限制，额度恢复后即可用）",
                    "checked_at": time.time()}
        login_failed = any(k in out for k in ("未登录", "请先登录", "login required", "Not logged in", "not logged in"))
        if not login_failed:
            for line in out.splitlines():
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    ev = json.loads(s)
                except Exception:
                    continue
                if isinstance(ev, dict) and (
                        ev.get("is_error") is True
                        or str(ev.get("subtype") or "").lower() in ("error", "failure")):
                    login_failed = True
                    break
        if login_failed:
            return {"state": "failed", "ok": False,
                    "detail": "尚未登录：请在弹出的 WorkBuddy 登录流程里扫码完成登录",
                    "checked_at": time.time()}
        if proc.returncode == 0 and out.strip():
            return {"state": "ok", "ok": True, "detail": "WorkBuddy CLI 登录有效", "checked_at": time.time()}
        return {"state": "failed", "ok": False,
                "detail": summary or f"WorkBuddy CLI 返回码 {proc.returncode}", "checked_at": time.time()}
    except subprocess.TimeoutExpired:
        return {"state": "failed", "ok": False,
                "detail": f"检测超时（{timeout_s}s）：可能网络慢或 CLI 卡在登录/限流", "checked_at": time.time()}
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.setup.probe_login", exc)
        return {"state": "failed", "ok": False,
                "detail": f"检测失败：{type(exc).__name__}: {exc}", "checked_at": time.time()}


def _set_cache(which: str, entry: dict) -> None:
    with _CACHE_LOCK:
        _LOGIN_CACHE[which] = entry
        thread = _PROBE_THREADS.get(which)
        if thread is not None and not thread.is_alive():
            _PROBE_THREADS.pop(which, None)


def _maybe_auto_enable(which: str) -> bool:
    """已点过「复制接入指令」(armed) + 登录有效 + 安装配置齐全 → 自动启用。"""
    if _get_internal(_ARMED_KEY, "") != which:
        return False
    avail = lead_mod.check_available(which)
    if not avail.get("ok"):
        return False
    try:
        settings_store.set("assistant.lead", which)
        settings_store.set("assistant.enabled", "1")
        _set_internal(_ARMED_KEY, "")
        _set_internal(_ATTACHED_KEY, which)
        return True
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.setup.auto_enable", exc)
        return False


def _probe_and_cache(which: str) -> None:
    try:
        with _PROBE_LOCKS[which]:
            res = _probe_login(which)
            _set_cache(which, {**res, "probing": False})
            if res.get("ok"):
                _maybe_auto_enable(which)
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.setup.probe_worker", exc)
        _set_cache(which, {"state": "failed", "ok": False,
                           "detail": f"检测失败：{type(exc).__name__}: {exc}",
                           "checked_at": time.time(), "probing": False})


def _start_probe(which: str, force: bool = False) -> None:
    now = time.time()
    with _CACHE_LOCK:
        old = _LOGIN_CACHE.get(which) or {}
        if old.get("probing"):
            return
        if not force and old.get("checked_at") and now - float(old["checked_at"]) < PROBE_TTL_S:
            return
        th = _PROBE_THREADS.get(which)
        if th is not None and th.is_alive():
            return
        old_state = old.get("state") or "unknown"
        old_ok = old.get("ok")
        old_detail = old.get("detail") or ""
        _LOGIN_CACHE[which] = {**old, "state": old_state, "ok": old_ok,
                               "detail": old_detail, "probing": True}
        th = threading.Thread(target=_probe_and_cache, args=(which,), daemon=True)
        _PROBE_THREADS[which] = th
        th.start()


def prepare(which: str, arm: bool = False) -> dict:
    which = _clean_lead(which)
    if arm:
        settings_store.set("assistant.lead", which)
        _set_internal(_ARMED_KEY, which)
    cfg_ok, cfg_detail = _ensure_hub_config()
    db_ok, db_detail = _ensure_hub_db()
    nonce = _ensure_nonce(which, refresh=bool(arm))
    if arm:
        # 让工作台按旧 nonce 回调立即失效；调用方会拿到最新 prompt
        _set_internal(_NONCE_PREFIX + which, nonce)
    res = status(which, probe=False)
    res.update({"prepared": bool(cfg_ok and db_ok), "config_ok": cfg_ok, "config_detail": cfg_detail,
                "db_ok": db_ok, "db_detail": db_detail, "prompt": _build_prompt(which, nonce, res["available"])})
    if not cfg_ok:
        res["missing"] = list(res.get("missing") or []) + [cfg_detail]
        res["available"] = False
    if not db_ok:
        res["missing"] = list(res.get("missing") or []) + [db_detail]
        res["available"] = False
    return res


def status(which: str | None = None, probe: bool = False) -> dict:
    which = _clean_lead(which or lead_mod.lead_name())
    avail = lead_mod.check_available(which)
    if probe:
        _start_probe(which, force=False)
    with _CACHE_LOCK:
        entry = dict(_LOGIN_CACHE.get(which) or {})
    login_ok = entry.get("ok")
    login_state = entry.get("state") or "unknown"
    if entry.get("probing"):
        login_state = "checking" if login_state in ("unknown", "", "failed") else login_state
    # 同步兜底：后台线程刚探到已登录时，这里也能立刻完成自动启用
    if login_ok and avail.get("ok"):
        if _maybe_auto_enable(which):
            avail = lead_mod.check_available(which)
    enabled = bool(lead_mod.is_enabled()) and lead_mod.lead_name() == which
    armed = _get_internal(_ARMED_KEY, "") == which
    nonce = _get_internal(_NONCE_PREFIX + which, "") or _ensure_nonce(which)
    cfg = lead_mod.hub_config_path()
    det = detect_runtime(which)
    payload = {
        "ok": True,
        "lead": which,
        "lead_label": LEADS[which],
        "enabled": enabled,
        "assistant_enabled": bool(lead_mod.is_enabled()),
        "available": bool(avail.get("ok")),
        "missing": list(avail.get("missing") or []),
        "avail": avail,
        "detection": det,
        "detected": det["detected"],
        "detect_state": det["state"],
        "detect_state_label": det["state_label"],
        "install_guide": det["install_guide"],
        "login_ok": login_ok,
        "login_state": login_state,
        "login_detail": entry.get("detail") or "",
        "login_checked_at": entry.get("checked_at") or 0,
        "armed": armed,
        "attached_lead": _get_internal(_ATTACHED_KEY, ""),
        "hub_config": str(cfg),
        "hub_db": str(lead_mod.hub_db_path()),
        "workspace": str(lead_mod.workspace_path()),
        "hub_script": str(lead_mod.hub_script_path()),
        "cli_root": str(lead_mod.cli_root()),
        "node": str(lead_mod.node_exe()),
        "workbuddy_entry": str(lead_mod.workbuddy_entry()),
        "doubao_exe": str(lead_mod.doubao_exe()),
        "portable_dir": str(lead_mod.portable_assistant_dir()),
    }
    payload["prompt"] = _build_prompt(which, nonce, payload["available"])
    return payload


def complete(which: str, nonce: str, note: str = "") -> dict:
    which = _clean_lead(which)
    expected = _get_internal(_NONCE_PREFIX + which, "")
    if not nonce or not expected or str(nonce) != expected:
        return {"verified": False, "error": "nonce_mismatch", "lead": which,
                "detail": "接入指令已过期，请回到桌宠的 AI 工作台设置里重新点一次「复制接入指令」。"}
    res = _probe_login(which)
    _set_cache(which, {**res, "probing": False})
    if not res.get("ok"):
        avail = lead_mod.check_available(which)
        return {"verified": False, "lead": which, "lead_label": LEADS[which],
                "detail": res.get("detail") or "尚未检测到有效登录",
                "missing": list(avail.get("missing") or []), "note": note or ""}
    avail = lead_mod.check_available(which)
    if not avail.get("ok"):
        return {"verified": False, "lead": which, "lead_label": LEADS[which],
                "detail": "已登录，但 Hub 安装/配置还不完整",
                "missing": list(avail.get("missing") or []), "note": note or ""}
    try:
        settings_store.set("assistant.lead", which)
        settings_store.set("assistant.enabled", "1")
        _set_internal(_ARMED_KEY, "")
        _set_internal(_ATTACHED_KEY, which)
        # 成功接入后旧接入指令立即失效，防止同一条带 nonce 的命令被重复执行。
        _set_internal(_NONCE_PREFIX + which, "")
    except Exception as exc:  # noqa: BLE001
        return {"verified": False, "error": "enable_failed", "lead": which,
                "detail": f"{type(exc).__name__}: {exc}"}
    return {"verified": True, "enabled": True, "lead": which, "lead_label": LEADS[which],
            "detail": res.get("detail") or "登录有效，已接入小桌", "note": note or "",
            "hub_config": str(lead_mod.hub_config_path()), "hub_db": str(lead_mod.hub_db_path())}