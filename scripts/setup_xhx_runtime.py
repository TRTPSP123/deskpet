"""小浣熊 Web 桥接外置 Playwright 运行时：检查 / 一键安装。

打包后的 DeskPet 运行时不内置 playwright，Hub 通过外部 Python 子进程执行
`scripts/xiaohuanxiong_web_bridge.py`。本脚本把这一步做成可重复的傻瓜操作：

  python scripts/setup_xhx_runtime.py --check
  python scripts/setup_xhx_runtime.py --install
  python scripts/setup_xhx_runtime.py --install --target F:\\AITools\\playwright-runtime
  python scripts/setup_xhx_runtime.py --install --dry-run

默认安装到 F:\\AITools\\playwright-runtime（不占 C 盘），只装 playwright 依赖；
桥接使用本机 Edge（channel=msedge），无需下载 Chromium 浏览器。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_TARGET = r"F:\AITools\playwright-runtime"
PLAYWRIGHT_VERSION = "1.66.0"
DEFAULT_UV = r"C:\Users\Zz\.local\bin\uv.exe"


def _python_in(target: Path) -> Path:
    if os.name == "nt":
        return target / "Scripts" / "python.exe"
    return target / "bin" / "python"


def _find_uv() -> str | None:
    env = (os.environ.get("UV_EXE") or "").strip()
    if env and Path(env).exists():
        return env
    if Path(DEFAULT_UV).exists():
        return DEFAULT_UV
    return shutil.which("uv")


def _probe(target: Path, timeout_s: float = 25.0) -> dict:
    py = _python_in(target)
    info: dict = {"target": str(target), "python": str(py), "python_exists": py.exists(),
                  "ok": False, "playwright_version": "", "error": ""}
    if not py.exists():
        info["error"] = f"解释器不存在：{py}"
        return info
    try:
        r = subprocess.run(
            [str(py), "-c", "import importlib.metadata as m, playwright, sys; print(m.version('playwright')); print(sys.version.split()[0])"],
            capture_output=True, text=True, timeout=timeout_s, encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    if r.returncode != 0:
        info["error"] = (r.stderr or r.stdout or "import playwright failed").strip()[-500:]
        return info
    lines = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    info["playwright_version"] = lines[0] if lines else ""
    info["python_version"] = lines[1] if len(lines) > 1 else ""
    info["ok"] = bool(info["playwright_version"])
    if not info["ok"]:
        info["error"] = "playwright 已可导入但未取到版本号"
    return info


def _build_plan(target: Path, base_python: str, uv: str | None, version: str) -> list[list[str]]:
    py = _python_in(target)
    if uv:
        return [
            [uv, "venv", "--python", base_python, str(target)],
            [uv, "pip", "install", "--python", str(py), f"playwright=={version}"],
        ]
    return [
        [base_python, "-m", "venv", str(target)],
        [str(py), "-m", "pip", "install", "--upgrade", "pip"],
        [str(py), "-m", "pip", "install", f"playwright=={version}"],
    ]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="小浣熊 Web 桥接外置 Playwright 运行时检查/安装")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只检查目标运行时是否可用（默认）")
    mode.add_argument("--install", action="store_true", help="不存在/不可用时创建 venv 并安装 playwright")
    ap.add_argument("--target", default=os.environ.get("WORKBENCH_HUB_XHX_RUNTIME", DEFAULT_TARGET),
                    help=f"运行时目录，默认 {DEFAULT_TARGET}")
    ap.add_argument("--python", default=os.environ.get("WORKBENCH_HUB_XHX_BASE_PYTHON", sys.executable),
                    help="创建 venv 用的基础 Python，默认当前解释器")
    ap.add_argument("--version", default=PLAYWRIGHT_VERSION, help=f"playwright 版本，默认 {PLAYWRIGHT_VERSION}")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要执行的命令，不实际改动")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    target = Path(args.target).expanduser()
    before = _probe(target)

    if args.dry_run:
        uv = _find_uv()
        plan = _build_plan(target, args.python, uv, args.version)
        out = {"dry_run": True, "target": str(target), "uv": uv or "", "plan": plan,
               "current": before, "note": "桥接使用本机 Edge（channel=msedge），不需要 playwright install 浏览器"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.install and not before["ok"]:
        uv = _find_uv()
        plan = _build_plan(target, args.python, uv, args.version)
        logs = []
        for cmd in plan:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                                   encoding="utf-8", errors="replace")
                logs.append({"cmd": cmd, "returncode": r.returncode,
                             "tail": ((r.stdout or "") + "\n" + (r.stderr or "")).strip()[-1200:]})
                if r.returncode != 0:
                    break
            except Exception as exc:  # noqa: BLE001
                logs.append({"cmd": cmd, "returncode": -1, "tail": f"{type(exc).__name__}: {exc}"})
                break
        after = _probe(target)
        out = {"install": True, "target": str(target), "before": before, "after": after,
               "uv": uv or "", "logs": logs,
               "ok": bool(after.get("ok")),
               "note": "安装成功；DeskPet 打包态会自动使用该运行时（或 WORKBENCH_HUB_XHX_PYTHON 覆盖）"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if after.get("ok") else 1

    after = before
    out = {"ok": bool(after.get("ok")), "target": str(target), "runtime": after,
           "uv": _find_uv() or "",
           "note": ("运行时可用" if after.get("ok") else
                    "运行时不可用：可运行 python scripts/setup_xhx_runtime.py --install 安装，"
                    "或用 --target 指定已有运行时目录")}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(("OK " if out["ok"] else "MISSING ") + out["note"])
        print(f"target={out['target']} python={after.get('python','')} playwright={after.get('playwright_version','') or '-'}"
              + (f" error={after.get('error','')}" if after.get("error") else ""))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())