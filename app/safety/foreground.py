"""前台全屏与窗口类别检测。

- fullscreen_active()/status()：原行为不变——只回答前台窗口是否盖满主屏。
- context()：K439 新增，只读返回前台窗口的类名、进程文件名、是否全屏/是否自身，
  供「场合感礼仪」在内存里归类为 会议/全屏/写东西/日常。不读窗口标题、不读内容、
  不记录；原始 exe/class 不落盘、不写日志、不出 API。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

_cache = {"at": 0.0, "value": False, "reason": "", "cls": "", "exe": "", "self": False}
_TTL = 4.0
_SHELL_CLASSES = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
_SELF_EXES = ("deskpet.exe", "electron.exe")


def _covers(rect: tuple[int, int, int, int], sw: int, sh: int) -> bool:
    left, top, right, bottom = rect
    return left <= 0 and top <= 0 and right >= sw and bottom >= sh


def _probe_detail() -> dict:
    """只读探测一次。任何失败都返回安全空值，绝不抛异常。"""
    d = {"fullscreen": False, "reason": "", "cls": "", "exe": "", "self": False}
    if sys.platform != "win32":
        d["reason"] = "non-windows"
        return d
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            d["reason"] = "no-foreground"
            return d
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            d["reason"] = "no-rect"
            return d
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if not sw or not sh:
            d["reason"] = "no-screen"
            return d
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        cls = (buf.value or "").strip()
        d["cls"] = cls
        # 桌面/任务栏永远"盖住屏幕"，但那是正常状态
        if cls in _SHELL_CLASSES:
            d["reason"] = "shell"
            return d
        # 自己全屏自己不算"用户在看别的"：桌宠/Electron 窗口排除
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
            if h:
                buf2 = ctypes.create_unicode_buffer(260)
                size = wintypes.DWORD(260)
                if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf2, ctypes.byref(size)):
                    exe = buf2.value.replace("/", "\\").split("\\")[-1].lower()
                    d["exe"] = exe
                    if exe in _SELF_EXES:
                        d["self"] = True
                        d["reason"] = "self"
                        ctypes.windll.kernel32.CloseHandle(h)
                        return d
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            pass
        if not _covers((rect.left, rect.top, rect.right, rect.bottom), sw, sh):
            d["reason"] = "not-fullscreen"
            return d
        d["fullscreen"] = True
        d["reason"] = "fullscreen"
        return d
    except Exception as exc:
        # 检测失败就当没全屏，绝不能因此把桌宠变哑
        d["reason"] = "error:" + type(exc).__name__
        return d


def _probe() -> tuple[bool, str]:
    d = _probe_detail()
    return bool(d["fullscreen"]), str(d["reason"] or "")


def _refresh() -> dict:
    now = time.monotonic()
    if now - float(_cache.get("at") or 0.0) >= _TTL:
        d = _probe_detail()
        _cache.update({
            "at": now,
            "value": bool(d["fullscreen"]),
            "reason": str(d["reason"] or ""),
            "cls": str(d["cls"] or ""),
            "exe": str(d["exe"] or ""),
            "self": bool(d["self"]),
        })
    return dict(_cache)


def context() -> dict:
    """K439：只读返回内存态前台上下文（缓存 4 秒）。

    cls/exe 仅供本机内存归类使用；调用方不得写日志、落库或透传到 API。
    """
    c = _refresh()
    return {
        "fullscreen": bool(c["value"]),
        "reason": str(c["reason"] or ""),
        "cls": str(c["cls"] or ""),
        "exe": str(c["exe"] or ""),
        "self": bool(c["self"]),
    }


def fullscreen_active() -> bool:
    """前台全屏窗口 ≈ 用户在看视频/开会/游戏。结果缓存 4 秒。"""
    return bool(_refresh()["value"])


def status() -> dict:
    c = _refresh()
    return {"fullscreen": bool(c["value"]), "reason": str(c["reason"] or "")}