"""K683 电脑与媒体操作：AI 管家开关、打开软件/文件、音乐视频搜索、播放控制。

安全边界：
- 只启动明确白名单里的程序或用户本机已安装且登记过的程序；不接受任意 shell 命令。
- 所有 URL 由固定模板 + quote(query) 生成，绝不把用户原话直接拼进可执行参数。
- 文件路径操作全部走本机 API，Windows 下用 os.startfile；测试可注入 fake opener。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import quote

from .. import settings_store

ASSISTANT_KEY = "assistant.enabled"


# ---------- AI 管家开关 ----------
def assistant_enabled() -> bool:
    try:
        return settings_store.get_bool(ASSISTANT_KEY, False)
    except Exception:
        return False


def set_assistant_enabled(on: bool) -> bool:
    settings_store.set(ASSISTANT_KEY, "1" if on else "0")
    return on


# ---------- 常用程序（白名单） ----------
KNOWN_APPS = {
    "记事本": ["notepad.exe"],
    "计算器": ["calc.exe"],
    "画图": ["mspaint.exe"],
    "资源管理器": ["explorer.exe"],
    "文件资源管理器": ["explorer.exe"],
}

# 音乐/视频客户端：启动名 / 常见安装路径
MEDIA_APPS = {
    "qqmusic": {"name": "QQ音乐", "exes": ["QQMusic.exe"], "paths": [
        r"C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe",
        r"C:\Program Files\Tencent\QQMusic\QQMusic.exe",
    ]},
    "netease": {"name": "网易云音乐", "exes": ["cloudmusic.exe"], "paths": [
        r"C:\Program Files (x86)\NetEase\CloudMusic\cloudmusic.exe",
        r"C:\Program Files\NetEase\CloudMusic\cloudmusic.exe",
    ]},
    "kugou": {"name": "酷狗音乐", "exes": ["KuGou.exe"], "paths": [
        r"C:\Program Files (x86)\Kugou\KGMusic\KuGou.exe",
        r"C:\Program Files\Kugou\KGMusic\KuGou.exe",
    ]},
    "bilibili": {"name": "哔哩哔哩", "exes": ["bilibili.exe"], "paths": [
        r"C:\Program Files\bilibili\bilibili.exe",
        r"C:\Program Files (x86)\bilibili\bilibili.exe",
    ]},
    "tencentvideo": {"name": "腾讯视频", "exes": ["QQLive.exe"], "paths": [
        r"C:\Program Files (x86)\Tencent\QQLive\QQLive.exe",
        r"C:\Program Files\Tencent\QQLive\QQLive.exe",
    ]},
}

# 网页版搜索入口（始终可用，作为客户端未安装/不支持命令行搜索时的稳定路径）
MEDIA_SERVICES = {
    "music": {
        "qqmusic": {"name": "QQ音乐", "url": "https://y.qq.com/n/ryqq/search?w={q}", "app": "qqmusic"},
        "netease": {"name": "网易云音乐", "url": "https://music.163.com/#/search/m/?s={q}", "app": "netease"},
        "kugou": {"name": "酷狗音乐", "url": "https://www.kugou.com/yy/html/search.html#searchType=song&searchKeyWord={q}", "app": "kugou"},
        "bilibili": {"name": "哔哩哔哩", "url": "https://search.bilibili.com/all?keyword={q}", "app": "bilibili"},
    },
    "video": {
        "bilibili": {"name": "哔哩哔哩", "url": "https://search.bilibili.com/all?keyword={q}", "app": "bilibili"},
        "youtube": {"name": "YouTube", "url": "https://www.youtube.com/results?search_query={q}", "app": ""},
        "tencentvideo": {"name": "腾讯视频", "url": "https://v.qq.com/x/search/?q={q}", "app": "tencentvideo"},
        "youku": {"name": "优酷", "url": "https://so.youku.com/search_video/q_{q}", "app": ""},
        "iqiyi": {"name": "爱奇艺", "url": "https://so.iqiyi.com/so/q_{q}", "app": ""},
    },
}

SERVICE_ALIASES = {
    "qq音乐": "qqmusic", "qq": "qqmusic", "q音": "qqmusic", "qqmusic": "qqmusic",
    "网易云": "netease", "网易云音乐": "netease", "netease": "netease",
    "酷狗": "kugou", "酷狗音乐": "kugou", "kugou": "kugou",
    "b站": "bilibili", "bilibili": "bilibili", "哔哩哔哩": "bilibili", "哔站": "bilibili",
    "youtube": "youtube", "油管": "youtube", "yt": "youtube",
    "腾讯视频": "tencentvideo", "腾讯": "tencentvideo", "tencentvideo": "tencentvideo",
    "优酷": "youku", "youku": "youku",
    "爱奇艺": "iqiyi", "iqiyi": "iqiyi",
}


def _find_media_app(key: str) -> str:
    info = MEDIA_APPS.get(key)
    if not info:
        return ""
    for exe in info.get("exes", []):
        found = shutil.which(exe)
        if found:
            return found
    for p in info.get("paths", []):
        if Path(p).exists():
            return p
    # Windows 注册表 App Paths（只读；失败忽略）
    if sys.platform == "win32":
        try:
            import winreg
            for exe in info.get("exes", []):
                for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                    try:
                        with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            if val and Path(val).exists():
                                return val
                    except OSError:
                        continue
        except Exception:
            pass
    return ""


def installed_media_apps() -> dict:
    out = {}
    for key, info in MEDIA_APPS.items():
        p = _find_media_app(key)
        out[key] = {"name": info["name"], "installed": bool(p), "path": p}
    return out


# ---------- 启动器（测试可替换） ----------
def _open_url(url: str) -> bool:
    return bool(webbrowser.open(url))


def _open_path(path: str) -> bool:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - 明确路径，非 shell
        return True
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
        return True
    subprocess.Popen(["xdg-open", path])
    return True


def _launch_exe(exe: str) -> bool:
    subprocess.Popen([exe], close_fds=True)
    return True


def open_target(target: str) -> dict:
    """打开网址 / 文件夹 / 文件 / 白名单程序。"""
    t = (target or "").strip().strip('"').strip("'")
    if not t:
        return {"ok": False, "error": "没说要打开什么"}
    if re.match(r"^https?://", t, re.I):
        ok = _open_url(t)
        return {"ok": ok, "kind": "url", "target": t}
    # 白名单常用程序
    for name, exes in KNOWN_APPS.items():
        if t == name:
            exe = shutil.which(exes[0]) or exes[0]
            ok = _launch_exe(exe)
            return {"ok": ok, "kind": "app", "target": name}
    p = Path(os.path.expandvars(os.path.expanduser(t)))
    if p.exists():
        ok = _open_path(str(p))
        return {"ok": ok, "kind": "folder" if p.is_dir() else "file", "target": str(p)}
    return {"ok": False, "error": f"没找到：{t}（只支持网址、本机存在的文件/文件夹或白名单常用程序）"}


def normalize_service(kind: str, service: str = "") -> str:
    s = (service or "").strip().lower()
    key = SERVICE_ALIASES.get(s, s)
    services = MEDIA_SERVICES.get(kind, {})
    if key in services:
        return key
    return ""


def search_media(kind: str, query: str, service: str = "", prefer_app: bool = False) -> dict:
    """打开音乐/视频搜索页；装了对应客户端时可选同时拉起客户端。

    说明：不同客户端不提供统一的命令行搜索参数，因此「搜索并可播」的稳定路径
    是打开对应服务的搜索页（浏览器/客户端已登录的直接可点播）；prefer_app=True 时
    额外尝试启动本机已安装客户端，返回 launched_app 供回复说明。
    """
    kind = (kind or "").strip().lower()
    if kind not in MEDIA_SERVICES:
        return {"ok": False, "error": "只支持音乐(music)或视频(video)"}
    q = (query or "").strip().strip("《》\"'“”")
    if not q:
        return {"ok": False, "error": "没说要搜什么"}
    if len(q) > 80:
        q = q[:80]
    services = MEDIA_SERVICES[kind]
    key = normalize_service(kind, service)
    if not key:
        # 默认：音乐 QQ音乐；视频 B站
        key = "qqmusic" if kind == "music" else "bilibili"
    svc = services[key]
    url = svc["url"].format(q=quote(q, safe=""))
    launched_app = ""
    app_key = svc.get("app") or ""
    if prefer_app and app_key:
        exe = _find_media_app(app_key)
        if exe:
            try:
                _launch_exe(exe)
                launched_app = MEDIA_APPS[app_key]["name"]
            except Exception:
                launched_app = ""
    opened = _open_url(url)
    return {
        "ok": bool(opened), "kind": kind, "service": key, "service_name": svc["name"],
        "query": q, "url": url, "launched_app": launched_app,
        "note": ("已打开%s搜索页：%s" % (svc["name"], q)) + (("，并拉起%s客户端" % launched_app) if launched_app else ""),
    }


import asyncio
import concurrent.futures
import inspect

def playback_control(action: str) -> dict:
    """调用现有 SMTC 播放控制（播放/暂停/下一首/上一首）。control 是 async，这里用独立线程跑，避免和调用方事件循环冲突。"""
    act = (action or "").strip().lower()
    alias = {"播放": "play", "暂停": "pause", "继续": "play", "下一首": "next", "下一曲": "next",
             "上一首": "prev", "上一曲": "prev", "play": "play", "pause": "pause",
             "next": "next", "prev": "prev", "toggle": "toggle"}
    act = alias.get(act, act)
    if act not in ("play", "pause", "next", "prev", "toggle"):
        return {"ok": False, "error": "只支持 播放/暂停/下一首/上一首"}
    try:
        from . import music_listen
        res = music_listen.control(act)
        if inspect.iscoroutine(res):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                res = ex.submit(asyncio.run, res).result(timeout=8)
        if isinstance(res, dict):
            ok = bool(res.get("ok", True)) and res.get("performed", True) is not False
            err = res.get("error") or ("" if ok else "当前没有可控制的播放器")
            return {"ok": ok, "action": act, "result": res, "error": err}
        return {"ok": True, "action": act, "result": res}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "action": act, "error": str(exc)}