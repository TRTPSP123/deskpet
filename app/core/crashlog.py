"""崩溃自动上报（#72）：把未捕获异常写成本地文件，进程别默默消失。

为什么不用远端上报：桌宠是本地软件，用户的数据（对话、记忆）不该往外发；
所以只写本地 `logs/crash-YYYYmmdd-HHMMSS.txt`，内容 = 时间/版本/异常栈/最近日志尾巴。

接三处：
- `sys.excepthook`           主线程未捕获
- `threading.excepthook`     线程里未捕获（后台任务很多）
- `sys.unraisablehook`       析构阶段（可选）

去重：同一个异常类型+栈首行在 60 秒内只写一次，避免循环里刷屏。
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path

_SEEN: dict[str, float] = {}
_DEDUP_SEC = 60.0
_WRITE_LOCK = threading.Lock()
_installed = False


def _log_dir() -> Path:
    try:
        from ..config import DATA_HOME

        p = Path(DATA_HOME) / "logs"
    except Exception:
        p = Path(os.environ.get("APPDATA", ".")) / "DeskPet" / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _tail_app_log(max_lines: int = 40) -> str:
    try:
        p = _log_dir() / "app.log"
        if not p.exists():
            return ""
        with p.open("r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-max_lines:]
        return "".join(lines)
    except Exception:
        return ""


def _version() -> str:
    try:
        from .. import version

        return f"{version.VERSION} ({version.build() if hasattr(version, 'build') else ''})"
    except Exception:
        return "?"


def _write(kind: str, exc_type, exc, tb, extra: str = "") -> Path | None:
    key = f"{kind}:{getattr(exc_type, '__name__', '?')}:{str(exc)[:80]}"
    now = time.time()
    with _WRITE_LOCK:
        if now - _SEEN.get(key, 0) < _DEDUP_SEC:
            return None
        _SEEN[key] = now

        stamp = time.strftime("%Y%m%d-%H%M%S")
        log_dir = _log_dir()
        path = log_dir / f"crash-{stamp}.txt"
        seq = 1
        while path.exists():
            seq += 1
            path = log_dir / f"crash-{stamp}-{seq}.txt"
        try:
            body = [
                f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"版本: {_version()}",
                f"类型: {kind}",
                f"Python: {sys.version.split()[0]}  平台: {sys.platform}",
                "",
                "── 异常 ──",
                "".join(traceback.format_exception(exc_type, exc, tb)),
            ]
            if extra:
                body += ["", "── 上下文 ──", extra]
            tail = _tail_app_log()
            if tail:
                body += ["", "── 最近日志（尾 40 行）──", tail]
            path.write_text("\n".join(body), encoding="utf-8")
            print(f"[crash] 已写本地崩溃文件: {path}")
            return path
        except Exception:
            return None


def _excepthook(exc_type, exc, tb):
    _write("main", exc_type, exc, tb)
    # 保留默认行为（打包态无控制台，等于只写文件）
    sys.__excepthook__(exc_type, exc, tb)


def _thread_hook(args):
    _write(
        "thread",
        args.exc_type,
        args.exc_value,
        args.exc_traceback,
        extra=f"线程: {getattr(args.thread, 'name', '?')}",
    )


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    sys.excepthook = _excepthook
    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass
    print(f"[crash] 本地崩溃记录已启用 → {_log_dir()}")
