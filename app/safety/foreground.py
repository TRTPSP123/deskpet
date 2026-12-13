"""前台全屏检测（2026-11-28）：看视频/开会/打游戏时自动安静。

只做一件事：判断当前前台窗口是否盖住整个主屏。不读窗口标题、不读内容，
不做任何记录——隐私上只回答"是不是全屏"这一个布尔值。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

_cache = {"at": 0.0, "value": False, "reason": ""}
_TTL = 4.0


def _covers(rect: tuple[int, int, int, int], sw: int, sh: int) -> bool:
    left, top, right, bottom = rect
    return left <= 0 and top <= 0 and right >= sw and bottom >= sh


def _probe() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "non-windows"
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False, "no-foreground"
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False, "no-rect"
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if not sw or not sh:
            return False, "no-screen"
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        cls = (buf.value or "").strip()
        # 桌面/任务栏永远"盖住屏幕"，但那是正常状态
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False, "shell"
        # 自己全屏自己不算"用户在看别的"：桌宠/Electron 窗口排除，
        # 否则用户把聊天页全屏时会误判成开会
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
            if h:
                buf2 = ctypes.create_unicode_buffer(260)
                size = wintypes.DWORD(260)
                if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf2, ctypes.byref(size)):
                    exe = buf2.value.replace("/", "\\").split("\\")[-1].lower()
                    if exe in ("deskpet.exe", "electron.exe"):
                        ctypes.windll.kernel32.CloseHandle(h)
                        return False, "self"
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            pass
        if not _covers((rect.left, rect.top, rect.right, rect.bottom), sw, sh):
            return False, "not-fullscreen"
        return True, cls or "fullscreen"
    except Exception as exc:  # 检测失败就当没全屏，绝不能因此把桌宠变哑
        return False, "error:" + type(exc).__name__


def fullscreen_active() -> bool:
    """前台全屏窗口 ≈ 用户在看视频/开会/游戏。结果缓存 4 秒。"""
    now = time.monotonic()
    if now - _cache["at"] < _TTL:
        return bool(_cache["value"])
    value, reason = _probe()
    _cache.update({"at": now, "value": value, "reason": reason})
    return value


def status() -> dict:
    fullscreen_active()
    return {"fullscreen": bool(_cache["value"]), "reason": _cache["reason"]}
