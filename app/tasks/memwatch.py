"""应用内长稳监测：每小时把自身内存/库大小/安全通道状态写一行到 CSV。

为什么不放外部脚本：外部探针要靠计划任务，注册不了就断了；
而这条曲线本来就是「服务一直活着」的证明——服务死了就没记录，本身就是信号。

配置（config.yaml）：
    watch:
      enabled: true
      interval_minutes: 60
      csv: data/memwatch.csv        # 相对路径落在 DATA_HOME 下

对应验收项 CMP-08（连续 72h 内存增长 < 10%）。
"""
from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import datetime
import threading

from ..config import config

_thread: threading.Thread | None = None
_stop = threading.Event()


class _PMC(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _rss_mb() -> float:
    """当前进程常驻内存（Windows）。取不到就返回 0。"""
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, k32.GetCurrentProcessId())
        if not h:
            return 0.0
        try:
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if not ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return 0.0
            return pmc.WorkingSetSize / 1024 / 1024
        finally:
            k32.CloseHandle(h)
    except Exception:
        return 0.0


def _db_mb() -> float:
    try:
        total = 0
        for p in (config.db_path, config.db_path.with_name(config.db_path.name + "-wal")):
            if p.exists():
                total += p.stat().st_size
        return total / 1024 / 1024
    except Exception:
        return 0.0


def _write_row() -> None:
    from ..safety import rules

    path = config.watch_csv
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    st = rules.safety_status()
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "内存MB", "数据库MB", "安全通道", "连续降级次数", "累计降级次数"])
        w.writerow([
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            f"{_rss_mb():.1f}",
            f"{_db_mb():.1f}",
            "degraded" if st["degraded"] else "ok",
            st["consecutive"],
            st["total_degraded"],
        ])


def _loop(interval: int) -> None:
    # 启动先记一行，之后每 interval 分钟一行
    while not _stop.is_set():
        try:
            _write_row()
        except Exception as e:
            print(f"[watch] 写监测数据失败：{e}", flush=True)
        _stop.wait(interval)


def start() -> None:
    global _thread
    if not config.watch_enabled:
        return
    if _thread and _thread.is_alive():
        return
    interval = max(1, config.watch_interval_min) * 60
    _thread = threading.Thread(target=_loop, args=(interval,), daemon=True, name="memwatch")
    _thread.start()
    print(f"[watch] 长稳监测已启动，每 {interval // 60} 分钟记一次 → {config.watch_csv}", flush=True)


def stop() -> None:
    _stop.set()
