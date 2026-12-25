"""K684 电脑体检与系统管家（只读）。

口径：
- 只读查询：硬件/内存/磁盘/电池/启动项/占资源进程/大文件/重复文件；不修改启动项、不删文件。
- 全部本机完成，不联网；统计类操作有扫描上限，避免卡死。
- Windows 用 ctypes/注册表读系统信息，非 Windows 走安全降级，方便测试与跨平台导入。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import butler_files

SKIP_DIR_NAMES = {
    "$recycle.bin", "system volume information", "windows", "program files",
    "program files (x86)", "programdata", "appdata", "node_modules", ".git",
    "__pycache__", ".venv", "venv", ".deskpet_trash",
}


def _fmt_bytes(n) -> str:
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        return "0 B"
    if v < 1024:
        return "%d B" % int(v)
    for unit in ("KB", "MB", "GB", "TB"):
        v /= 1024.0
        if v < 1024 or unit == "TB":
            return "%.1f %s" % (v, unit)
    return "%.1f TB" % v


# ---------- CPU ----------
class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _ft(v: _FILETIME) -> int:
    return (int(v.dwHighDateTime) << 32) | int(v.dwLowDateTime)


def _cpu_times_raw():
    if os.name != "nt":
        try:
            with open("/proc/stat", "r", encoding="utf-8") as f:
                parts = f.readline().split()[1:]
            vals = [int(x) for x in parts]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            return idle, sum(vals), vals[0] + vals[1] + vals[2]
        except Exception:
            return None
    try:
        k32 = ctypes.windll.kernel32
        i, k, u = _FILETIME(), _FILETIME(), _FILETIME()
        if not k32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
            return None
        return _ft(i), _ft(k), _ft(u)
    except Exception:
        return None


def cpu_info(sample_sec: float = 0.15, times_fn=None) -> dict:
    cores = os.cpu_count() or 1
    fn = times_fn or _cpu_times_raw
    try:
        a = fn()
        if not a:
            return {"cores": cores, "percent": None, "available": False}
        if times_fn is None:
            time.sleep(max(0.03, min(float(sample_sec), 0.5)))
        b = fn()
        if not b:
            return {"cores": cores, "percent": None, "available": False}
        total = (b[1] - a[1]) + (b[2] - a[2]) if os.name == "nt" else (b[1] - a[1])
        idle = max(0, b[0] - a[0])
        if total <= 0:
            return {"cores": cores, "percent": None, "available": False}
        pct = max(0.0, min(100.0, (1.0 - idle / float(total)) * 100.0))
        return {"cores": cores, "percent": round(pct, 1), "available": True}
    except Exception:
        return {"cores": cores, "percent": None, "available": False}


# ---------- 内存 ----------
class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _memory_raw():
    if os.name != "nt":
        try:
            info = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    k, _, v = line.partition(":")
                    info[k.strip()] = int(v.strip().split()[0]) * 1024
            total = info.get("MemTotal", 0)
            avail = info.get("MemAvailable", info.get("MemFree", 0))
            return total, avail
        except Exception:
            return None
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(st)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return int(st.ullTotalPhys), int(st.ullAvailPhys)
    except Exception:
        return None


def memory_info(raw_fn=None) -> dict:
    try:
        raw = (raw_fn or _memory_raw)()
        if not raw:
            return {"total": 0, "used": 0, "available": 0, "percent": None, "available_flag": False}
        total, avail = int(raw[0]), int(raw[1])
        if total <= 0:
            return {"total": 0, "used": 0, "available": 0, "percent": None, "available_flag": False}
        used = max(0, total - avail)
        return {"total": total, "used": used, "available": avail,
                "percent": round(used / float(total) * 100.0, 1), "available_flag": True}
    except Exception:
        return {"total": 0, "used": 0, "available": 0, "percent": None, "available_flag": False}


# ---------- 电池 ----------
class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_uint32),
        ("BatteryFullLifeTime", ctypes.c_uint32),
    ]


def _battery_raw():
    if os.name != "nt":
        return None
    try:
        st = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return None
        return {"ac": int(st.ACLineStatus), "flag": int(st.BatteryFlag), "percent": int(st.BatteryLifePercent)}
    except Exception:
        return None


def battery_info(raw_fn=None) -> dict:
    try:
        raw = (raw_fn or _battery_raw)()
        if not raw:
            return {"present": False, "available": False, "percent": None, "ac_online": None,
                    "charging": False, "note": "未检测到电池或系统不支持"}
        flag = int(raw.get("flag", 0))
        pct = raw.get("percent", 255)
        no_battery = bool(flag & 128) or pct == 255
        if no_battery:
            return {"present": False, "available": True, "percent": None, "ac_online": raw.get("ac") == 1,
                    "charging": False, "note": "这台电脑没有检测到电池（台式机/已接通电源）"}
        ac = raw.get("ac") == 1
        charging = bool(flag & 8)
        return {"present": True, "available": True, "percent": int(pct),
                "ac_online": ac, "charging": charging,
                "note": "正在充电" if charging else ("已接通电源" if ac else "使用电池")}
    except Exception:
        return {"present": False, "available": False, "percent": None, "ac_online": None,
                "charging": False, "note": "读取电池状态失败"}


# ---------- 磁盘 ----------
def _disk_roots():
    if os.name == "nt":
        return ["%s:\\" % c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists("%s:\\" % c)]
    return ["/"]


def disk_infos(roots=None, usage_fn=None) -> list[dict]:
    out = []
    fn = usage_fn or shutil.disk_usage
    for r in (roots if roots is not None else _disk_roots()):
        try:
            u = fn(r)
            total = int(getattr(u, "total", 0))
            used = int(getattr(u, "used", 0))
            free = int(getattr(u, "free", 0))
            if total <= 0:
                continue
            out.append({"root": r.rstrip("\\/") if os.name == "nt" else r, "total": total,
                        "used": used, "free": free, "percent": round(used / float(total) * 100.0, 1)})
        except Exception:
            continue
    return out


# ---------- 占资源进程（只读） ----------
def _powershell(script: str, timeout: int = 8, runner=None):
    if runner is not None:
        return runner(script)
    if os.name != "nt":
        return ""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def top_processes(limit: int = 8, runner=None) -> list[dict]:
    n = max(1, min(int(limit or 8), 30))
    ps = ("$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
          "Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First %d "
          "Name,Id,@{n='mem_mb';e={[math]::Round($_.WorkingSet64/1MB)}} | ConvertTo-Json -Compress" % n)
    try:
        out = _powershell(ps, runner=runner)
        if not out:
            return []
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        res = []
        for it in data[:n]:
            try:
                res.append({"name": str(it.get("Name") or ""), "pid": int(it.get("Id") or 0),
                            "mem_mb": float(it.get("mem_mb") or 0)})
            except Exception:
                continue
        return res
    except Exception:
        return []


# ---------- 启动项（只读） ----------
def _default_startup_collector() -> list[dict]:
    items: list[dict] = []
    if os.name == "nt":
        try:
            import winreg  # type: ignore
            targets = [
                (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKCU"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKLM"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", "HKLM32"),
            ]
            for root, sub, label in targets:
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_READ) as k:
                        i = 0
                        while True:
                            try:
                                name, val, _typ = winreg.EnumValue(k, i)
                            except OSError:
                                break
                            i += 1
                            items.append({"name": str(name), "command": str(val), "source": "注册表 " + label})
                except Exception:
                    continue
        except Exception:
            pass
    # 启动文件夹（只读列文件名）
    try:
        paths = []
        if os.name == "nt":
            appdata = os.environ.get("APPDATA", "")
            programdata = os.environ.get("ProgramData", "")
            if appdata:
                paths.append((Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup", "用户启动文件夹"))
            if programdata:
                paths.append((Path(programdata) / "Microsoft/Windows/Start Menu/Programs/Startup", "公共启动文件夹"))
        for folder, label in paths:
            try:
                if folder.is_dir():
                    for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
                        if p.name.lower() == "desktop.ini":
                            continue
                        items.append({"name": p.name, "command": str(p), "source": label})
            except Exception:
                continue
    except Exception:
        pass
    return items


def startup_items(collector=None) -> list[dict]:
    try:
        raw = (collector or _default_startup_collector)() or []
        return [x for x in raw if isinstance(x, dict) and x.get("name")]
    except Exception:
        return []


# ---------- 大文件 / 重复文件 ----------
def _resolve_scan_roots(root: str = "") -> tuple[list[Path], str]:
    raw = (root or "").strip().strip('"')
    if raw:
        p = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not p.is_absolute():
            p = Path.home() / p
        try:
            p = p.resolve()
        except Exception:
            return [], "路径不对"
        if not p.exists():
            return [], "路径不存在：%s" % raw
        if p.is_dir() and butler_files.is_forbidden(p):
            return [], "为了安全，不扫描系统目录、AppData、盘符根或整个用户主目录；请指定具体文件夹"
        return [p], ""
    roots = []
    for p in butler_files.default_search_roots():
        try:
            if p.is_dir() and not butler_files.is_forbidden(p):
                roots.append(p)
        except Exception:
            continue
    return roots, ""


def _iter_files(roots: list[Path], max_files: int):
    scanned = 0
    limit_hit = False
    for root in roots:
        try:
            if root.is_file():
                yield root
                scanned += 1
                if scanned >= max_files:
                    limit_hit = True
                    return
                continue
        except Exception:
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if d.lower() not in SKIP_DIR_NAMES and not d.startswith(".")
            )
            for fn in sorted(filenames):
                if fn.lower() in ("thumbs.db", "desktop.ini"):
                    continue
                p = Path(dirpath) / fn
                try:
                    if not p.is_file():
                        continue
                except Exception:
                    continue
                yield p
                scanned += 1
                if scanned >= max_files:
                    limit_hit = True
                    return


def large_files(root: str = "", limit: int = 10, min_size_mb: float = 100.0,
                max_files: int = 20000) -> dict:
    roots, err = _resolve_scan_roots(root)
    if err:
        return {"ok": False, "error": err, "items": [], "scanned": 0}
    min_bytes = int(max(0.0, float(min_size_mb)) * 1024 * 1024)
    items = []
    scanned = 0
    limit_hit = False
    for p in _iter_files(roots, max(100, int(max_files))):
        scanned += 1
        try:
            st = p.stat()
            if st.st_size >= min_bytes:
                items.append({"path": str(p), "size": int(st.st_size),
                              "size_mb": round(st.st_size / 1048576.0, 1)})
        except Exception:
            continue
    # _iter_files 的 limit_hit 不在生成器外可见；用扫描数量近似判断
    limit_hit = scanned >= max(100, int(max_files))
    items.sort(key=lambda x: (-x["size"], x["path"].lower()))
    return {"ok": True, "roots": [str(x) for x in roots], "items": items[:max(1, int(limit))],
            "total_found": len(items), "scanned": scanned, "min_size_mb": float(min_size_mb),
            "limit_hit": limit_hit}


def _file_hash(path: Path, max_bytes: int = 0) -> str:
    h = hashlib.sha256()
    left = max_bytes if max_bytes and max_bytes > 0 else None
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024 if left is None else min(1024 * 1024, left))
            if not chunk:
                break
            h.update(chunk)
            if left is not None:
                left -= len(chunk)
                if left <= 0:
                    break
    return h.hexdigest()


def duplicate_files(root: str = "", min_size_mb: float = 1.0, max_files: int = 8000,
                    limit_groups: int = 20) -> dict:
    roots, err = _resolve_scan_roots(root)
    if err:
        return {"ok": False, "error": err, "groups": [], "scanned": 0}
    min_bytes = int(max(0.0, float(min_size_mb)) * 1024 * 1024)
    by_size: dict[int, list[Path]] = {}
    scanned = 0
    for p in _iter_files(roots, max(100, int(max_files))):
        scanned += 1
        try:
            st = p.stat()
            if st.st_size >= min_bytes and st.st_size > 0:
                by_size.setdefault(int(st.st_size), []).append(p)
        except Exception:
            continue
    limit_hit = scanned >= max(100, int(max_files))
    groups = []
    hashed = 0
    for size, paths in sorted(by_size.items(), key=lambda kv: -kv[0]):
        if len(paths) < 2:
            continue
        # 先按前 64KB 分桶，只对前缀相同的文件算全量 sha256，避免大目录里无谓读全文件
        by_prefix: dict[str, list[Path]] = {}
        for p in paths:
            try:
                prefix = _file_hash(p, max_bytes=65536)
                hashed += 1
                by_prefix.setdefault(prefix, []).append(p)
            except Exception:
                continue
        for prefix, same_prefix in by_prefix.items():
            if len(same_prefix) < 2:
                continue
            if size <= 65536:
                groups.append({"size": size, "size_mb": round(size / 1048576.0, 1),
                               "hash": prefix, "files": [str(x) for x in sorted(same_prefix, key=lambda q: str(q).lower())]})
                continue
            by_hash: dict[str, list[Path]] = {}
            for p in same_prefix:
                try:
                    full = _file_hash(p)
                    hashed += 1
                    by_hash.setdefault(full, []).append(p)
                except Exception:
                    continue
            for digest, same in by_hash.items():
                if len(same) >= 2:
                    groups.append({"size": size, "size_mb": round(size / 1048576.0, 1),
                                   "hash": digest, "files": [str(x) for x in sorted(same, key=lambda q: str(q).lower())]})
    groups.sort(key=lambda g: (-g["size"] * (len(g["files"]) - 1), g["files"][0].lower()))
    wasted = sum(g["size"] * (len(g["files"]) - 1) for g in groups)
    return {"ok": True, "roots": [str(x) for x in roots], "groups": groups[:max(1, int(limit_groups))],
            "total_groups": len(groups), "duplicate_files": sum(len(g["files"]) for g in groups),
            "wasted_bytes": wasted, "scanned": scanned, "hashed": hashed, "limit_hit": limit_hit}


# ---------- 体检报告 ----------
def collect_health(sample_sec: float = 0.15, times_fn=None, memory_raw_fn=None,
                   battery_raw_fn=None, disk_roots=None, disk_usage_fn=None,
                   process_runner=None, startup_collector=None) -> dict:
    cpu = cpu_info(sample_sec=sample_sec, times_fn=times_fn)
    mem = memory_info(raw_fn=memory_raw_fn)
    disks = disk_infos(roots=disk_roots, usage_fn=disk_usage_fn)
    batt = battery_info(raw_fn=battery_raw_fn)
    procs = top_processes(8, runner=process_runner)
    startup = startup_items(collector=startup_collector)
    try:
        host = socket.gethostname()
    except Exception:
        host = ""
    sysname = "%s %s" % (platform.system() or "Windows", platform.release() or "")
    return {"ok": True, "generated_at": int(time.time() * 1000), "host": host, "system": sysname,
            "cpu": cpu, "memory": mem, "disks": disks, "battery": batt,
            "processes": procs, "startup": startup}


def _conclusions(data: dict) -> list[str]:
    notes = []
    mem = data.get("memory") or {}
    if mem.get("percent") is not None and mem["percent"] >= 85:
        notes.append("内存已用 %.1f%%，偏高，可以关掉暂时不用的程序。" % mem["percent"])
    for d in data.get("disks") or []:
        if d.get("percent", 0) >= 90:
            notes.append("磁盘 %s 已用 %.1f%%，空间紧张，建议清理大文件或搬到别的盘。" % (d["root"], d["percent"]))
    b = data.get("battery") or {}
    if b.get("present") and b.get("percent") is not None and not b.get("ac_online") and b["percent"] <= 20:
        notes.append("电池只剩 %d%%，记得插上电源。" % b["percent"])
    if not notes:
        notes.append("没发现明显的空间/内存/电量告警，整体状态正常。")
    notes.append("以上都是只读检查，没有改动启动项或删除任何文件。")
    return notes


def health_report(**kwargs) -> dict:
    data = collect_health(**kwargs)
    cpu = data["cpu"]
    mem = data["memory"]
    lines = ["【电脑体检】%s%s" % (data["system"], (" · " + data["host"]) if data.get("host") else "")]
    cpu_pct = ("%.1f%%" % cpu["percent"]) if cpu.get("percent") is not None else "暂时取不到"
    lines.append("CPU：%d 核 · 当前使用率 %s" % (cpu.get("cores", 1), cpu_pct))
    if mem.get("available_flag") and mem.get("total"):
        lines.append("内存：已用 %s / %s（%.1f%%）" % (_fmt_bytes(mem["used"]), _fmt_bytes(mem["total"]), mem["percent"]))
    else:
        lines.append("内存：暂时取不到")
    if data["disks"]:
        lines.append("磁盘：")
        for d in data["disks"]:
            lines.append("- %s 总 %s，已用 %s（%.1f%%），剩余 %s" % (
                d["root"], _fmt_bytes(d["total"]), _fmt_bytes(d["used"]), d["percent"], _fmt_bytes(d["free"])))
    else:
        lines.append("磁盘：暂时取不到")
    b = data["battery"]
    if b.get("present") and b.get("percent") is not None:
        lines.append("电池：%d%%（%s）" % (b["percent"], b.get("note") or ""))
    else:
        lines.append("电池：%s" % (b.get("note") or "未检测到电池"))
    if data["processes"]:
        names = "、".join("%s %.0fMB" % (p["name"], p["mem_mb"]) for p in data["processes"][:3])
        lines.append("占内存前 3：%s" % names)
    lines.append("启动项：%d 项（只读统计，未修改；想看明细说「启动项有哪些」）" % len(data["startup"]))
    lines.append("")
    lines.append("结论：" + " ".join(_conclusions(data)))
    text = "\n".join(lines)
    return {"ok": True, "text": text, "data": data, "conclusions": _conclusions(data)}


def disks_text(disk_roots=None, usage_fn=None) -> str:
    disks = disk_infos(roots=disk_roots, usage_fn=usage_fn)
    if not disks:
        return "没读到磁盘信息。"
    lines = ["磁盘空间："]
    for d in disks:
        lines.append("- %s 已用 %s / %s（%.1f%%），剩余 %s" % (
            d["root"], _fmt_bytes(d["used"]), _fmt_bytes(d["total"]), d["percent"], _fmt_bytes(d["free"])))
    return "\n".join(lines)


def battery_text(raw_fn=None) -> str:
    b = battery_info(raw_fn=raw_fn)
    if not b.get("present") or b.get("percent") is None:
        return "电池：%s" % (b.get("note") or "未检测到电池")
    return "电池：%d%%，%s。" % (b["percent"], b.get("note") or "")


def startup_text(collector=None, limit: int = 20) -> str:
    items = startup_items(collector=collector)
    if not items:
        return "没读到开机启动项（或者这台电脑没有注册表启动项）。"
    lines = ["开机启动项（只读，共 %d 项%s）：" % (len(items), "，先列前 %d 项" % limit if len(items) > limit else "")]
    for it in items[:limit]:
        cmd = (it.get("command") or "").strip()
        if len(cmd) > 80:
            cmd = cmd[:77] + "..."
        lines.append("- %s（%s）%s" % (it["name"], it.get("source", ""), ("：" + cmd) if cmd else ""))
    lines.append("我只看了看，没改启动项；要禁用/删除某个请自己去系统设置里操作。")
    return "\n".join(lines)


def large_files_text(root: str = "", limit: int = 10, min_size_mb: float = 100.0, max_files: int = 20000) -> str:
    r = large_files(root=root, limit=limit, min_size_mb=min_size_mb, max_files=max_files)
    if not r.get("ok"):
        return "扫描没成：%s" % r.get("error")
    if not r["items"]:
        return "在 %s 里没找到大于 %.0f MB 的文件（扫描了 %d 个文件）。" % (
            "、".join(r["roots"]), r["min_size_mb"], r["scanned"])
    lines = ["找到 %d 个大文件（≥%.0f MB），最大 %d 个：" % (r["total_found"], r["min_size_mb"], len(r["items"]))]
    for it in r["items"]:
        lines.append("- %.1f MB  %s" % (it["size_mb"], it["path"]))
    if r.get("limit_hit"):
        lines.append("（扫描到上限 %d 个文件就停了，结果可能不全）" % max_files)
    lines.append("只是列出来，没有删除；要清理请自己确认，或让我用文件整理处理。")
    return "\n".join(lines)


def duplicates_text(root: str = "", min_size_mb: float = 1.0, max_files: int = 8000, limit_groups: int = 20) -> str:
    r = duplicate_files(root=root, min_size_mb=min_size_mb, max_files=max_files, limit_groups=limit_groups)
    if not r.get("ok"):
        return "扫描没成：%s" % r.get("error")
    if not r["groups"]:
        return "在 %s 里没发现重复文件（扫描 %d 个文件，≥%.0f MB）。" % (
            "、".join(r["roots"]), r["scanned"], min_size_mb)
    lines = ["发现 %d 组重复文件，共多占 %s（先列 %d 组）：" % (
        r["total_groups"], _fmt_bytes(r["wasted_bytes"]), len(r["groups"]))]
    for i, g in enumerate(r["groups"], 1):
        lines.append("%d. %.1f MB × %d 份：" % (i, g["size_mb"], len(g["files"])))
        for f in g["files"][:5]:
            lines.append("   - %s" % f)
        if len(g["files"]) > 5:
            lines.append("   - …还有 %d 份" % (len(g["files"]) - 5))
    if r.get("limit_hit"):
        lines.append("（扫描到上限 %d 个文件就停了，结果可能不全）" % max_files)
    lines.append("只是列出来，没有删除；要保留哪份、删哪份请自己决定。")
    return "\n".join(lines)