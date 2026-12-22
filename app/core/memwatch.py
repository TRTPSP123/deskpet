"""内存占用监控（#84）。

72 小时曲线不是靠一个数字说清的——所以这里只做两件事：**每 5 分钟采一次**写进
`logs/mem.log`（一行一个时间点），并把"当前 / 峰值 / 采样条数"挂到健康检查上。
要看趋势就去翻那一行行记录，不必相信一个孤零零的 MB 值。

不引第三方库：Windows 走 `GetProcessMemoryInfo`，其它平台读 `/proc/self/statm`。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

_state = {"mb": 0.0, "peak": 0.0, "samples": 0, "since": "", "interval_s": 300}
_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()


def rss_mb() -> float:
    """当前进程常驻内存（MB）。读不到返回 0.0，绝不抛。"""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            # 有的系统只有 psapi 里的老名字，两个都试
            fn = getattr(k32, "K32GetProcessMemoryInfo", None)
            if fn is None:
                fn = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
            fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            fn.restype = wintypes.BOOL
            if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / 1048576, 1)
        statm = Path("/proc/self/statm").read_text().split()
        pages = int(statm[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)
    except Exception:  # noqa: BLE001 - 采样失败不该影响任何东西
        return 0.0


def sample(now: str = "") -> dict:
    mb = rss_mb()
    at = now or time.strftime("%Y-%m-%d %H:%M:%S")
    with _lock:
        _state["mb"] = mb
        _state["samples"] += 1
        if mb > _state["peak"]:
            _state["peak"] = mb
        if not _state["since"]:
            _state["since"] = at
    return {"at": at, "mb": mb}


def record(path: Path, now: str = "") -> dict:
    """采一次并追加到日志；顺带返回这次的值。"""
    s = sample(now)
    try:
        if s["mb"] > 0:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{s['at']} {s['mb']}MB\n")
    except Exception:  # noqa: BLE001
        pass
    return s


def start(path: Path, interval_s: int = 300) -> None:
    """后台每 interval_s 采一次（daemon 线程，进程退出即停）。"""
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _state["interval_s"] = int(interval_s)

    def _loop():
        while not _stop.wait(interval_s):
            record(path)

    _thread = threading.Thread(target=_loop, name="memwatch", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()


def get() -> dict:
    with _lock:
        return {
            "mb": _state["mb"],
            "peak": round(_state["peak"], 1),
            "samples": _state["samples"],
            "since": _state["since"],
            "interval_s": _state["interval_s"],
        }


def parse_log(text: str, limit: int = 20) -> list[dict]:
    """日志 → 最近 N 条（新→旧）。"""
    out = []
    for ln in reversed(text.splitlines()):
        parts = ln.strip().split()
        if len(parts) < 3:
            continue
        try:
            mb = float(parts[-1].rstrip("MB"))
        except ValueError:
            continue
        out.append({"at": " ".join(parts[:2]), "mb": mb})
        if len(out) >= limit:
            break
    return out
