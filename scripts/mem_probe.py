"""72 小时长稳监测：每次运行往 CSV 追加一行内存/存活记录。

由 Windows 计划任务每小时调用一次（见 packaging/register_memwatch.bat），
不常驻、不占资源，关机重启也不影响后续记录。

输出：data/memwatch.csv
字段：时间, 进程数, 总内存MB, 单进程峰值MB, health, safety, 备注

用法（手动跑一次看效果）：python scripts/mem_probe.py
"""
from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import datetime
import os
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "memwatch.csv"
# 只认打包进程，避免把无关的 python.exe 也统计进来；
# 开发态要看 python run.py 时，设 DESKPET_MEMWATCH_DEV=1
TARGETS: tuple[str, ...] = ("DeskPet.exe",)
if os.environ.get("DESKPET_MEMWATCH_DEV") == "1":
    TARGETS = TARGETS + ("python.exe",)
PORTS = (8600, 8601, 8602, 8603)


class PMC(ctypes.Structure):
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


def _rss_bytes(pid: int) -> int | None:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        pmc = PMC()
        pmc.cb = ctypes.sizeof(pmc)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize if ok else None
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def _pids() -> list[tuple[str, int]]:
    """用 tasklist 拿 PID（CSV 输出，数字列与语言无关）。"""
    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, encoding="gbk", errors="ignore",
    ).stdout
    found = []
    for row in csv.reader(out.splitlines()):
        if len(row) < 2:
            continue
        name = row[0].strip('"').lower()
        if name in (t.lower() for t in TARGETS):
            try:
                found.append((name, int(row[1])))
            except ValueError:
                continue
    return found


def _health() -> tuple[str, str]:
    for port in PORTS:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                d = json.loads(r.read().decode("utf-8"))
                return str(d.get("status", "?")), str(d.get("safety", "?"))
        except Exception:
            continue
    return "down", "-"


def main() -> None:
    rows = _pids()
    total = 0
    peak = 0
    for _name, pid in rows:
        b = _rss_bytes(pid)
        if b:
            mb = b / 1024 / 1024
            total += mb
            peak = max(peak, mb)
    status, safety = _health()

    note = ""
    if not rows:
        note = "未发现进程"
    elif status == "down":
        note = "进程在但服务无响应"

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    new = not CSV_PATH.exists()
    with open(CSV_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "进程数", "总内存MB", "单进程峰值MB", "health", "safety", "备注"])
        w.writerow([
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            len(rows),
            f"{total:.1f}",
            f"{peak:.1f}",
            status,
            safety,
            note,
        ])

    print(f"[memwatch] {len(rows)} 个进程，合计 {total:.1f}MB，health={status}，safety={safety} {note}")


if __name__ == "__main__":
    sys.exit(main())
