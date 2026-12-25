"""K694 电脑与媒体操作：AI 管家开关、打开软件/文件、客户端内搜索并自动播放。

安全边界：
- 只启动明确白名单里的程序或用户本机已安装且登记过的程序；不接受任意 shell 命令。
- 所有 URL 由固定模板 + quote(query) 生成，绝不把用户原话直接拼进可执行参数。
- 媒体优先直接使用本机已安装客户端（腾讯视频 / QQ音乐 / 爱奇艺等），只有未安装、
  明确要网页版或客户端不可用时才回退浏览器，并如实告知“网页版”。
- 客户端内搜索/点播放用 UIA/键盘，不盲点坐标；绝不点击开通会员/付费/购买/登录按钮。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote

from .. import settings_store

ASSISTANT_KEY = "assistant.enabled"
_DISCOVERY_CACHE: dict[str, tuple[float, str]] = {}
_DISCOVERY_TTL = 300.0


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

# 音乐/视频客户端：进程名 / 可执行名 / 常见相对路径 / 卸载显示名关键词 / 注册的 URI 协议
MEDIA_APPS = {
    "qqmusic": {
        "name": "QQ音乐", "proc": "QQMusic", "exes": ["QQMusic.exe"],
        "paths": [
            r"C:\Program Files (x86)\Tencent\QQMusic\QQMusic.exe",
            r"C:\Program Files\Tencent\QQMusic\QQMusic.exe",
        ],
        "rel_globs": [
            r"QQMusic\QQMusic.exe", r"Apps\QQMusic\QQMusic.exe", r"*QQMusic*\QQMusic.exe",
            r"Tencent\QQMusic\QQMusic.exe", r"Program Files*\Tencent\QQMusic\QQMusic.exe",
        ],
        "uninstall_names": ["QQ音乐", "QQMusic"], "uri": "",
    },
    "netease": {
        "name": "网易云音乐", "proc": "cloudmusic", "exes": ["cloudmusic.exe"],
        "paths": [
            r"C:\Program Files (x86)\NetEase\CloudMusic\cloudmusic.exe",
            r"C:\Program Files\NetEase\CloudMusic\cloudmusic.exe",
        ],
        "rel_globs": [r"NetEase\CloudMusic\cloudmusic.exe", r"*CloudMusic*\cloudmusic.exe"],
        "uninstall_names": ["网易云音乐", "NetEase Cloud Music", "CloudMusic"], "uri": "orpheus",
    },
    "kugou": {
        "name": "酷狗音乐", "proc": "KuGou", "exes": ["KuGou.exe"],
        "paths": [
            r"C:\Program Files (x86)\Kugou\KGMusic\KuGou.exe",
            r"C:\Program Files\Kugou\KGMusic\KuGou.exe",
        ],
        "rel_globs": [r"Kugou\KGMusic\KuGou.exe", r"*KuGou*\KuGou.exe"],
        "uninstall_names": ["酷狗音乐", "KuGou"], "uri": "kugou",
    },
    "bilibili": {
        "name": "哔哩哔哩", "proc": "bilibili", "exes": ["bilibili.exe"],
        "paths": [
            r"C:\Program Files\bilibili\bilibili.exe",
            r"C:\Program Files (x86)\bilibili\bilibili.exe",
        ],
        "rel_globs": [r"bilibili\bilibili.exe", r"*bilibili*\bilibili.exe"],
        "uninstall_names": ["哔哩哔哩", "bilibili"], "uri": "bilibili",
    },
    "tencentvideo": {
        "name": "腾讯视频", "proc": "QQLive", "exes": ["QQLive.exe", "qqlive.exe"],
        "paths": [
            r"C:\Program Files (x86)\Tencent\QQLive\QQLive.exe",
            r"C:\Program Files\Tencent\QQLive\QQLive.exe",
        ],
        "rel_globs": [
            r"Apps\TencentVideo\qqlive.exe", r"TencentVideo\qqlive.exe", r"*TencentVideo*\qqlive.exe",
            r"Tencent\QQLive\QQLive.exe", r"Program Files*\Tencent\QQLive\QQLive.exe",
        ],
        "uninstall_names": ["腾讯视频", "Tencent Video", "QQLive"], "uri": "qqlive",
    },
    "iqiyi": {
        "name": "爱奇艺", "proc": "QyClient", "exes": ["QyClient.exe"],
        "paths": [
            r"C:\Program Files\iQiyi\QyClient.exe",
            r"C:\Program Files (x86)\iQiyi\QyClient.exe",
            r"C:\Program Files\iQiyi\LStyle\QyClient.exe",
        ],
        "rel_globs": [
            r"Apps\iQiyi\LStyle\*\QyClient.exe", r"Apps\iQiyi\QyClient.exe",
            r"iQiyi\LStyle\*\QyClient.exe", r"iQiyi\QyClient.exe",
            r"*iQiyi*\LStyle\*\QyClient.exe", r"*iQiyi*\QyClient.exe",
        ],
        "uninstall_names": ["爱奇艺", "iQiyi", "奇艺"], "uri": "iqiyi",
    },
}

# 网页版搜索入口（只在客户端未安装/明确要网页版/客户端不可用时回退）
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
        "iqiyi": {"name": "爱奇艺", "url": "https://so.iqiyi.com/so/q_{q}", "app": "iqiyi"},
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


# ---------- 多盘 / 注册表发现 ----------
def _fixed_drives() -> list[str]:
    drives = []
    if sys.platform == "win32":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
                if mask & (1 << i):
                    p = f"{ch}:\\"
                    try:
                        if Path(p).exists():
                            drives.append(p)
                    except OSError:
                        pass
        except Exception:
            pass
    if not drives:
        drives = [f"{ch}:\\" for ch in "CDEF" if Path(f"{ch}:\\").exists()]
    return drives


def _clean_exe_from_cmd(raw: str) -> str:
    s = str(raw or "").strip().strip('"')
    if not s:
        return ""
    s = os.path.expandvars(s)
    m = re.match(r'^"([^"]+\.exe)"', str(raw or "").strip(), re.I)
    if m:
        s = m.group(1)
    else:
        m2 = re.search(r"([A-Za-z]:[\\/][^\"']+?\.exe)", s, re.I)
        if m2:
            s = m2.group(1)
    try:
        if Path(s).is_file():
            return str(Path(s))
    except OSError:
        pass
    return ""


def _reg_query_default(hive, subkey: str) -> str:
    try:
        import winreg
        with winreg.OpenKey(hive, subkey) as k:
            val, _ = winreg.QueryValueEx(k, "")
            return str(val or "")
    except Exception:
        return ""


def _reg_enum_subkeys(hive, subkey: str) -> list[str]:
    out = []
    try:
        import winreg
        with winreg.OpenKey(hive, subkey) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except Exception:
        pass
    return out


def _uri_handler_exe(uri: str) -> str:
    if not uri or sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    for hive in (winreg.HKEY_CLASSES_ROOT, winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for base in ([f"{uri}", rf"Software\Classes\{uri}"] if hive != winreg.HKEY_CLASSES_ROOT else [uri]):
            cmd = _reg_query_default(hive, base + r"\shell\open\command")
            if not cmd:
                # 默认值可能指向 ProgId，再跳一层
                prog = _reg_query_default(hive, base)
                if prog and "\\" not in prog and prog.lower() != uri.lower():
                    cmd = _reg_query_default(hive, prog + r"\shell\open\command")
            exe = _clean_exe_from_cmd(cmd)
            if exe:
                return exe
    return ""


def _app_paths_exe(exes: list[str]) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    roots = [
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths"),
    ]
    for exe in exes:
        for hive, root in roots:
            try:
                with winreg.OpenKey(hive, root + "\\" + exe) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    exe_path = _clean_exe_from_cmd(val)
                    if exe_path:
                        return exe_path
            except Exception:
                continue
    return ""


def _uninstall_exe(info: dict) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    names = [str(n).lower() for n in info.get("uninstall_names", []) if n]
    exes = [str(e).lower() for e in info.get("exes", []) if e]
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, root in roots:
        for sub in _reg_enum_subkeys(hive, root):
            key = root + "\\" + sub
            vals = {}
            try:
                with winreg.OpenKey(hive, key) as k:
                    for name in ("DisplayName", "InstallLocation", "DisplayIcon", "UninstallString"):
                        try:
                            v, _ = winreg.QueryValueEx(k, name)
                            vals[name] = str(v or "")
                        except OSError:
                            vals[name] = ""
            except Exception:
                continue
            disp = vals.get("DisplayName", "").lower()
            loc = vals.get("InstallLocation", "")
            matched = any(n and n in disp for n in names) or (
                loc and any(n and n.replace(" ", "")[:4] in loc.lower() for n in names[:1]))
            if not matched:
                continue
            cands = []
            if loc:
                for e in info.get("exes", []):
                    pp = Path(loc) / e
                    if pp.is_file():
                        return str(pp)
                cands.append(Path(loc))
            for rawf in (vals.get("DisplayIcon", ""), vals.get("UninstallString", "")):
                c = _clean_exe_from_cmd(rawf)
                if c:
                    if c.lower().endswith(exes):
                        return c
                    cands.append(Path(c).parent)
            for base in cands:
                try:
                    for e in info.get("exes", []):
                        for hit in list(base.glob(e))[:1] + list(base.glob("*/*/" + e))[:3] + list(base.glob("*/*/*/" + e))[:3]:
                            if hit.is_file():
                                return str(hit)
                except OSError:
                    pass
    return ""


def _glob_common_dirs(info: dict) -> str:
    exes = [str(e).lower() for e in info.get("exes", []) if e]
    for drive in _fixed_drives():
        base = Path(drive)
        for pat in info.get("rel_globs", []):
            try:
                for hit in base.glob(pat):
                    if hit.is_file() and hit.name.lower() in exes:
                        return str(hit)
            except OSError:
                continue
    return ""


def _find_media_app(key: str, refresh: bool = False) -> str:
    info = MEDIA_APPS.get(key)
    if not info:
        return ""
    now = time.time()
    cached = _DISCOVERY_CACHE.get(key)
    if cached and not refresh and now - cached[0] < _DISCOVERY_TTL:
        if cached[1] and Path(cached[1]).is_file():
            return cached[1]
    found = ""
    for exe in info.get("exes", []):
        w = shutil.which(exe)
        if w and Path(w).is_file():
            found = w
            break
    if not found:
        for p in info.get("paths", []):
            if Path(p).is_file():
                found = p
                break
    if not found:
        found = _uri_handler_exe(str(info.get("uri") or ""))
    if not found:
        found = _app_paths_exe(list(info.get("exes", [])))
    if not found:
        found = _uninstall_exe(info)
    if not found:
        found = _glob_common_dirs(info)
    if found:
        _DISCOVERY_CACHE[key] = (now, found)
    return found


def installed_media_apps(refresh: bool = False) -> dict:
    out = {}
    for key, info in MEDIA_APPS.items():
        p = _find_media_app(key, refresh=refresh)
        out[key] = {"name": info["name"], "installed": bool(p), "path": p,
                    "uri": info.get("uri") or ""}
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
    if exe.lower().endswith((".exe", ".bat", ".cmd")) and not Path(exe).exists():
        # 可能是 PATH 里的短名
        w = shutil.which(exe)
        if w:
            exe = w
    if exe.lower().endswith(".exe"):
        # 带工作目录启动：腾讯视频等启动器需要在自己目录找版本资源
        subprocess.Popen([exe], cwd=str(Path(exe).parent), close_fds=True)
    else:
        _open_path(exe)
    return True


def open_target(target: str) -> dict:
    """打开网址 / 文件夹 / 文件 / 白名单程序。"""
    t = (target or "").strip().strip('"').strip("'")
    if not t:
        return {"ok": False, "error": "没说要打开什么"}
    if re.match(r"^https?://", t, re.I):
        ok = _open_url(t)
        return {"ok": ok, "kind": "url", "target": t, "mode": "web"}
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


# ---------- 媒体上下文记忆 ----------
def _context_path() -> Path:
    try:
        from ..config import DATA_HOME
        base = Path(DATA_HOME) / "assistant"
    except Exception:
        base = Path.home() / ".deskpet"
    return base / "media_context.json"


def load_media_context() -> dict:
    try:
        p = _context_path()
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_media_context(ctx: dict) -> None:
    try:
        p = _context_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(ctx, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _proc_names_for(app_key: str, exe: str = "") -> list[str]:
    info = MEDIA_APPS.get(app_key, {})
    names = []
    if info.get("proc"):
        names.append(str(info["proc"]))
    if exe:
        stem = Path(exe).stem
        if stem and stem not in names:
            names.append(stem)
    for e in info.get("exes", []):
        stem = Path(e).stem
        if stem and stem not in names:
            names.append(stem)
    return names


def _tasklist_running(name: str) -> bool:
    if not name:
        return False
    if sys.platform != "win32":
        return False
    try:
        exe = name if name.lower().endswith(".exe") else name + ".exe"
        proc = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or "").lower()
        return exe.lower() in out and "no tasks" not in out and "没有运行" not in out
    except Exception:
        return False


def _is_client_running(app_key: str, exe: str = "") -> bool:
    return any(_tasklist_running(n) for n in _proc_names_for(app_key, exe))


def _client_windows(app_key: str, exe: str = "") -> list[str]:
    """返回可见主窗口（过滤启动闪屏/阴影窗口）；进程在跑但只有托盘/闪屏不算已打开。"""
    try:
        from . import media_ui
        if not media_ui.available():
            return []
        res = media_ui.windows(_proc_names_for(app_key, exe))
        out = []
        for w in (res.get("windows") or []):
            low = str(w).lower()
            if "splash" in low or "shadow" in low:
                continue
            out.append(str(w))
        return out
    except Exception:
        return []


def _focus_client(app_key: str, exe: str = "") -> bool:
    try:
        from . import media_ui
        if media_ui.available():
            res = media_ui.focus(_proc_names_for(app_key, exe))
            return bool(res.get("ok"))
    except Exception:
        pass
    return False


def _launch_and_wait(app_key: str, exe: str, timeout_s: float = 20.0) -> dict:
    """已运行且已有可见主窗口→只激活不重复开；进程在跑但无可见主窗口（如只剩托盘/闪屏）→重新拉起主窗口并等它出现。"""
    running = _is_client_running(app_key, exe)
    has_win = bool(_client_windows(app_key, exe)) if running else False
    if running and has_win:
        _focus_client(app_key, exe)
        return {"ok": True, "action": "activated", "launched": False}
    if not running:
        try:
            _launch_exe(exe)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "action": "launch_failed", "error": str(exc)}
    deadline = time.time() + timeout_s
    relaunched = running and not has_win
    # 进程在但一直没主窗口：等 2 秒还没出来就再拉一次 exe（部分客户端二次启动会唤起主窗）
    if relaunched:
        boot = time.time() + 2.0
        while time.time() < boot:
            if _client_windows(app_key, exe):
                time.sleep(1.2)
                _focus_client(app_key, exe)
                return {"ok": True, "action": "activated", "launched": False}
            time.sleep(0.5)
        try:
            _launch_exe(exe)
        except Exception:
            pass
    while time.time() < deadline:
        if _client_windows(app_key, exe):
            time.sleep(2.2)
            _focus_client(app_key, exe)
            return {"ok": True, "action": "launched" if not has_win else "activated", "launched": True}
        time.sleep(0.8)
    return {"ok": False, "action": "launch_timeout", "error": "启动超时，窗口没出现"}


def _query_matches_text(text: str, query: str) -> bool:
    """SMTC/窗口标题匹配：支持“周杰伦 晴天”这种歌手+歌名分开出现在标题和歌手里。"""
    txt = re.sub(r"\s+", "", str(text or "")).lower()
    if not txt:
        return False
    q = str(query or "").strip()
    if not q:
        return True
    parts = [re.sub(r"[\s《》\"'“”]+", "", x).lower() for x in re.split(r"[\s,，。.!！?？]+", q) if x.strip()]
    parts = [x for x in parts if x]
    if not parts:
        return False
    if any(p in txt for p in parts if len(p) >= 2):
        return True
    qn = re.sub(r"[\s《》\"'“”]+", "", q).lower()
    if qn and (qn in txt or txt in qn):
        return True
    return any(len(p) >= 2 and (p[:2] in txt or p[-2:] in txt) for p in parts)


def _play_iqiyi_by_title(proc_names: list[str], query: str) -> dict:
    """通过爱奇艺官方 qips 协议（已注册 qips://）按片名直接开播，并用 OCR 画面变化/播放控件确认。"""
    q = str(query or "").strip().strip("《》\"'“”")
    if not q:
        return {"ok": False, "error": "empty_query", "engine": "client_deeplink", "method": "", "signals": {}}
    url = "qips://vtype=6;action=play;title=" + quote(q, safe="") + ";"
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "qips_start_failed:%s" % exc, "engine": "client_deeplink", "method": "", "signals": {}}
    time.sleep(7.5)
    from . import media_ocr
    f1 = media_ocr.capture(proc_names, tag="qips_play_a")
    time.sleep(2.4)
    f2 = media_ocr.capture(proc_names, tag="qips_play_b")
    if not f1.get("ok") and not f2.get("ok"):
        return {"ok": False, "error": "window_not_found", "engine": "client_deeplink", "method": "qips",
                "signals": {}, "screenshots": {"a": f1.get("screenshot", ""), "b": f2.get("screenshot", "")}}
    if not f2.get("ok"):
        f2 = f1
    if not f1.get("ok"):
        f1 = f2
    win = f2.get("window") or f1.get("window") or {}
    lines = f2.get("lines") or []
    title = str(f2.get("title") or "")
    sig = media_ocr.parse_signals(lines, win, title=title)
    try:
        motion = media_ocr.frame_motion(media_ocr._last_frame_image(f1.get("screenshot", "")),
                                        media_ocr._last_frame_image(f2.get("screenshot", "")), win)
    except Exception:
        motion = 0.0
    query_seen = any(media_ocr._text_contains_query(lines, q) for _ in (0,)) if hasattr(media_ocr, "_text_contains_query") else any(
        q in (l.get("norm") or "") for l in lines)
    playing = bool(sig.get("pause_button") or motion >= 1.2)
    sig["page_motion"] = motion
    sig["time_changed"] = False
    sig["progress_bar"] = bool(sig.get("progress_bar") or motion >= 1.2)
    if playing:
        sig["motion_playing"] = True
        sig["paywall"] = ""  # 播放页角落的会员推广不算付费墙
    elif query_seen and sig.get("paywall"):
        pass
    picked = {"name": q, "type": "deeplink", "method": "qips_play"} if playing else {}
    return {"ok": bool(playing or query_seen), "action": "search_play", "engine": "client_deeplink",
            "method": "qips_deeplink", "query": q, "window": win, "title": title,
            "result_count": 1 if playing else 0, "results": [q] if playing else [],
            "picked": picked, "signals": sig, "query_in_page": bool(query_seen),
            "screenshots": {"a": f1.get("screenshot", ""), "b": f2.get("screenshot", "")}}


def _verify_playback(proc_names: list[str], ui_res: dict, query: str) -> dict:
    """用播放中状态/进度条/窗口标题/SMTC/OCR 画面变化等客观信号确认是否真的播起来了。"""
    ev = []
    sig = (ui_res or {}).get("signals") or {}
    is_ocr = str(sig.get("source") or "") == "ocr"
    if sig.get("pause_button") and (not is_ocr or sig.get("motion_playing") or sig.get("time_changed")):
        ev.append("界面出现暂停按钮")
    if sig.get("motion_playing"):
        try:
            pm = float(sig.get("page_motion") or 0)
        except Exception:
            pm = 0.0
        if pm >= 1.2:
            ev.append("OCR 检测到播放画面持续变化（帧差 %.2f）" % pm)
        if sig.get("time_changed"):
            ev.append("OCR 检测到播放进度时间推进")
    if not is_ocr and sig.get("progress_bar"):
        ev.append("进度条已出现")
    title = str((ui_res or {}).get("title") or sig.get("title") or "")
    qn = re.sub(r"[\s《》\"'“”]+", "", str(query or "")).lower()
    tn = re.sub(r"\s+", "", title).lower()
    if qn and tn and (qn in tn or any(len(p) >= 2 and p in tn for p in qn.split())):
        ev.append("窗口标题含关键词")
    elif qn and tn and len(qn) >= 2 and qn[:2] in tn:
        ev.append("窗口标题含关键词")
    smtc_title = ""
    try:
        from . import music_listen
        now = music_listen.read_now_sync(wait_first=0.6)
        if isinstance(now, dict):
            sm = str(now.get("title") or now.get("song") or now.get("media_title") or "")
            smtc_title = sm
            status = str(now.get("status") or "")
            artist = str(now.get("artist") or now.get("singer") or "")
            combined = (sm + " " + artist).strip()
            if combined and _query_matches_text(combined, query):
                ev.append("SMTC 当前媒体：" + combined[:48])
                if status in ("playing", "playing_state"):
                    ev.append("SMTC 状态 playing")
    except Exception:
        pass
    # 标题命中只能算弱证据：对 OCR 客户端，必须同时有画面变化/时间推进/暂停按钮，或标题由 SMTC 佐证
    if is_ocr and ev and all(e == "窗口标题含关键词" for e in ev):
        return {"verified": False, "evidence": [], "smtc_title": smtc_title}
    if is_ocr and ev:
        # 付费/登录提示仍在且没有播放证据时不判播放
        if sig.get("paywall") and not sig.get("motion_playing"):
            return {"verified": False, "evidence": [], "smtc_title": smtc_title}
    if ev:
        return {"verified": True, "evidence": ev, "smtc_title": smtc_title}
    return {"verified": False, "evidence": [], "smtc_title": smtc_title}


def _confirm_smtc(query: str) -> bool:
    try:
        from . import music_listen
        now = music_listen.read_now_sync(wait_first=0.6)
        if not isinstance(now, dict):
            return False
        status = str(now.get("status") or "").lower()
        title = str(now.get("title") or now.get("song") or "")
        artist = str(now.get("artist") or now.get("singer") or "")
        return status in ("playing", "playing_state") and bool(title) and _query_matches_text(title + " " + artist, query)
    except Exception:
        return False


def _default_client_key(kind: str) -> str:
    if kind == "music":
        for k in ("qqmusic", "netease", "kugou"):
            if _find_media_app(k):
                return k
    else:
        for k in ("tencentvideo", "iqiyi", "bilibili"):
            if _find_media_app(k):
                return k
    return ""


def open_media_app(kind: str = "video", service: str = "", force_web: bool = False) -> dict:
    """打开音乐/视频软件：装了客户端就直接打开/激活客户端，不偷偷开网页；没装才回退网页并说明。"""
    kind = (kind or "video").strip().lower()
    if kind not in MEDIA_SERVICES:
        return {"ok": False, "error": "只支持音乐(music)或视频(video)"}
    key = normalize_service(kind, service) or _default_client_key(kind)
    if not key:
        key = "qqmusic" if kind == "music" else "bilibili"
    svc = MEDIA_SERVICES[kind][key]
    app_key = svc.get("app") or ""
    exe = _find_media_app(app_key) if app_key else ""
    if exe and not force_web:
        launch = _launch_and_wait(app_key, exe)
        if launch.get("ok"):
            return {"ok": True, "mode": "client", "service": key, "service_name": svc["name"],
                    "app_key": app_key, "exe": exe, "action": launch.get("action"),
                    "launched_app": svc["name"],
                    "note": ("已打开%s客户端。" if launch.get("action") == "launched" else "已切到%s客户端（没重复开）。") % svc["name"]}
        # 客户端启动失败：明确告知并回退网页版
        home = {"qqmusic": "https://y.qq.com/", "netease": "https://music.163.com/", "kugou": "https://www.kugou.com/",
                "bilibili": "https://www.bilibili.com/", "tencentvideo": "https://v.qq.com/", "iqiyi": "https://www.iqiyi.com/",
                "youku": "https://www.youku.com/", "youtube": "https://www.youtube.com/"}.get(key, "https://www.bilibili.com/")
        opened = _open_url(home)
        return {"ok": opened, "mode": "web", "fallback": True, "fallback_reason": launch.get("error", "客户端启动失败"),
                "service": key, "service_name": svc["name"], "url": home,
                "note": "%s客户端没启动成功（%s），已改用网页版。" % (svc["name"], launch.get("error", "原因未知"))}
    home = {"qqmusic": "https://y.qq.com/", "netease": "https://music.163.com/", "kugou": "https://www.kugou.com/",
            "bilibili": "https://www.bilibili.com/", "tencentvideo": "https://v.qq.com/", "iqiyi": "https://www.iqiyi.com/",
            "youku": "https://www.youku.com/", "youtube": "https://www.youtube.com/"}.get(key)
    if not home:
        return {"ok": False, "error": "没有可用的网页入口", "service": key}
    opened = _open_url(home)
    why = "按你说的用网页版" if force_web else "本机未检测到%s客户端，已改用网页版" % svc["name"]
    return {"ok": opened, "mode": "web", "fallback": not force_web, "service": key,
            "service_name": svc["name"], "url": home, "note": why + "。"}


def search_media(kind: str, query: str, service: str = "", prefer_app: bool = True,
                 auto_play: bool = False, force_web: bool = False, index: int = 0,
                 timeout_s: int = 150) -> dict:
    """搜索音乐/视频：优先已安装客户端内搜索（可自动播放第一条）；未装/要网页版才回退浏览器。"""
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
        # 未指定平台时保持旧默认入口（音乐 QQ 音乐 / 视频哔哩哔哩网页）；明确点名客户端才走已装客户端
        key = "qqmusic" if kind == "music" else "bilibili"
    svc = services[key]
    url = svc["url"].format(q=quote(q, safe=""))
    app_key = svc.get("app") or ""
    exe = _find_media_app(app_key) if app_key else ""
    ctx_base = {"kind": kind, "service": key, "service_name": svc["name"], "query": q,
                "auto_play": bool(auto_play), "index": int(index), "ts": int(time.time() * 1000)}

    def _web(reason: str = "", explicit: bool = False) -> dict:
        opened = _open_url(url)
        ctx = {**ctx_base, "mode": "web", "web": True, "client": False, "played": False,
               "playback_verified": False, "status": "web_search", "url": url,
               "fallback": not explicit, "fallback_reason": reason}
        save_media_context(ctx)
        return {"ok": bool(opened), "kind": kind, "service": key, "service_name": svc["name"], "query": q,
                "url": url, "launched_app": "", "mode": "web", "client": False, "web": True,
                "auto_play": bool(auto_play), "played": False, "playback_verified": False,
                "status": "web_search", "fallback": not explicit, "fallback_reason": reason,
                "note": ("没装%s客户端，已改用网页版（默认浏览器）打开搜索页：%s" % (svc["name"], q)) if (not explicit and not exe)
                        else ("按你说的用网页版打开%s搜索页：%s" % (svc["name"], q) if explicit
                              else "客户端不可用（%s），已改用网页版打开搜索页：%s" % (reason, q))}

    if force_web or not prefer_app:
        return _web("用户明确要网页版" if force_web else "指定网页版", explicit=True)
    if not app_key or not exe:
        return _web("本机未安装客户端" if app_key else "该服务没有客户端", explicit=False)

    # 已装客户端：先启动/激活客户端，绝不再开浏览器
    launch = _launch_and_wait(app_key, exe)
    if not launch.get("ok"):
        return _web(launch.get("error") or "客户端启动失败", explicit=False)
    proc_names = _proc_names_for(app_key, exe)
    ui = {}
    try:
        from . import media_ui, media_ocr
        if media_ocr.available() and app_key == "iqiyi" and auto_play:
            # 爱奇艺 PC 端 WebView2 搜索框对合成输入不响应，但官方注册了 qips:// 协议：
            # 用 qips://vtype=6;action=play;title=片名; 让爱奇艺客户端自己按标题开播，再用 OCR 画面变化确认。
            ui = _play_iqiyi_by_title(proc_names, q)
        elif media_ocr.available():
            # 腾讯视频/QQ音乐/爱奇艺主界面是 DirectUI 自绘，UIA 里没有搜索框/结果/播放按钮；优先 OCR 定位
            ui = media_ocr.search_and_play(proc_names, q, app_key=app_key, auto_play=bool(auto_play), index=int(index),
                                           wait_ms=2600)
            if not ui.get("ok") and ui.get("error") == "search_box_not_found" and app_key not in ("tencentvideo", "qqmusic", "iqiyi"):
                # OCR 没找到搜索入口时，仅对未知/非自绘客户端再试一次 UIA（这三家实测 UIA 树为空，避免空等）
                uia_try = media_ui.search_and_play(proc_names, q, auto_play=bool(auto_play), index=int(index))
                if uia_try.get("ok") and (uia_try.get("method") or uia_try.get("results")):
                    ui = uia_try
        else:
            ui = media_ui.search_and_play(proc_names, q, auto_play=bool(auto_play), index=int(index))
    except Exception as exc:  # noqa: BLE001
        ui = {"ok": False, "error": f"media_ui_exception:{type(exc).__name__}:{exc}"}
    results = list(ui.get("results") or [])
    picked = ui.get("picked") or {}
    sig = ui.get("signals") or {}
    played = False
    verify = {"verified": False, "evidence": []}
    status = "results"
    action_method = str(ui.get("method") or "")
    paywall = str(sig.get("paywall") or "")
    if not ui.get("ok") and not action_method:
        status = "client_action_failed"
    elif not _client_windows(app_key, exe) and not (ui.get("picked") or {}).get("method") == "qips_play":
        # 点结果/播放后客户端整个退出（实测腾讯视频点开某剧集后进程消失）：如实标客户端退出，不谎称已播放
        status = "client_exited"
    elif auto_play and not picked.get("name") and not results:
        status = "no_result_match"
    elif auto_play:
        if paywall and not sig.get("motion_playing"):
            status = "paywall"
        elif sig.get("login") and not sig.get("motion_playing"):
            status = "login_required"
        else:
            verify = _verify_playback(proc_names, ui, q)
            played = bool(verify.get("verified") or _confirm_smtc(q))
            status = "playing" if played else "clicked_unverified"
    ctx = {**ctx_base, "mode": "client", "web": False, "client": True, "app_key": app_key,
           "app_name": svc["name"], "exe": exe, "proc_names": proc_names,
           "results": results[:8], "picked": picked.get("name") or "", "play_button": picked.get("play_button") or "",
           "played": bool(played), "playback_verified": bool(verify.get("verified") or played),
           "playback_evidence": verify.get("evidence") or [], "status": status,
           "window_title": str(ui.get("title") or ""), "url": url,
           "action": launch.get("action"), "uia_method": action_method, "engine": str(ui.get("engine") or "uia"),
           "fallback": False,
           "paywall": paywall, "login_required": bool(sig.get("login"))}
    save_media_context(ctx)
    return {"ok": bool(ui.get("ok") or action_method), "kind": kind, "service": key, "service_name": svc["name"],
            "query": q, "url": url, "launched_app": svc["name"], "mode": "client", "client": True, "web": False,
            "app_key": app_key, "exe": exe, "client_action": launch.get("action"),
            "auto_play": bool(auto_play), "results": results[:8], "result_count": int(ui.get("result_count") or len(results)),
            "picked": picked, "played": bool(played), "playback_verified": bool(verify.get("verified") or played),
            "verify_evidence": verify.get("evidence") or [], "status": status,
            "paywall": paywall, "login_required": bool(sig.get("login")), "ad": bool(sig.get("ad")),
            "uia_method": action_method, "ui": ui,
            "note": _client_note(svc["name"], q, status, results, picked, verify, paywall, ui)}


def _client_note(name: str, q: str, status: str, results: list, picked: dict, verify: dict, paywall: str, ui: dict) -> str:
    first = str(picked.get("name") or (results[0] if results else "") or "")
    if status == "playing":
        ev = "、".join(verify.get("evidence") or []) or "播放状态已确认"
        if (picked or {}).get("method") == "qips_play":
            return "已通过%s客户端按片名直接开播「%s」（确认：%s）。" % (name, q, ev)
        return "已在%s客户端里搜索「%s」并开始播放%s（确认：%s）。" % (
            name, q, ("：" + first[:36]) if first else "", ev)
    if status == "paywall":
        return "在%s客户端搜到「%s」，但界面提示会员/付费（%s），我没有替你开通或付费，停在界面等你处理。" % (
            name, q, paywall or "需要会员")
    if status == "login_required":
        return "在%s客户端搜到「%s」，但客户端要求登录，我没法替你登录，停在登录界面。" % (name, q)
    if status == "clicked_unverified":
        return "已在%s客户端搜索「%s」并点了%s，但没确认到真正播起来（可能还在加载/广告/会员页），你瞄一眼，需要换一个就说。" % (
            name, q, ("「" + first[:30] + "」") if first else "第一条结果")
    if status == "client_exited":
        return "已在%s客户端里输入「%s」并点开第一条，但客户端随后自己退出了，没能确认播放（不是网页版，也没替你付费）；可以重开客户端再试，或换一个片名。" % (name, q)
    if status == "client_action_failed":
        err = (ui or {}).get("error") or "没找到搜索框"
        return "已打开%s客户端，但没能自动操作（%s）。你可以在客户端里手动搜「%s」，或告诉我改用网页版。" % (name, err, q)
    if status == "no_result_match":
        return "已在%s客户端里输入「%s」并回车，但没识别到匹配的结果（可能还在加载、界面没渲染出来，或确实没搜到）；你瞄一眼客户端，要重试或换关键词跟我说。" % (name, q)
    if results:
        return "已在%s客户端搜索「%s」，停在结果页（找到 %d 条相关结果，第一条：%s）。要播就说「点播放」「第二个」或「换一个」。" % (
            name, q, len(results), results[0][:36])
    return "已在%s客户端里输入「%s」并回车，停在搜索结果页；要播就说「点播放」或「第二个」。" % (name, q)


def play_from_context(index: int | None = None, query: str | None = None) -> dict:
    """追问「点播放/第一个/第二个/换一个/刚才搜的」：接上同一客户端、同一搜索上下文。"""
    ctx = load_media_context()
    if not ctx:
        return {"ok": False, "status": "no_context", "error": "还没搜过音乐或视频，先告诉我搜什么"}
    if ctx.get("mode") == "web":
        return {"ok": False, "status": "web_context",
                "error": "上次打开的是网页版，我没法在网页里替你点播放；可以告诉我用客户端重新搜一遍",
                "context": ctx}
    app_key = str(ctx.get("app_key") or "")
    q = str(query or ctx.get("query") or "")
    exe = str(ctx.get("exe") or "") or _find_media_app(app_key)
    if not app_key or not exe or not q:
        return {"ok": False, "status": "bad_context", "error": "上次的客户端搜索记录不完整，请重新说搜索什么"}
    if index is None:
        index = int(ctx.get("index") or 0)
    proc_names = _proc_names_for(app_key, exe)
    launch = _launch_and_wait(app_key, exe)
    if not launch.get("ok"):
        return {"ok": False, "status": "launch_failed", "error": launch.get("error") or "客户端启动失败"}
    ui = {}
    try:
        from . import media_ui, media_ocr
        if media_ocr.available():
            if launch.get("launched"):
                ui = media_ocr.search_and_play(proc_names, q, app_key=app_key, auto_play=True, index=int(index))
            else:
                # 已在搜索结果页：优先按当前页面上下文点第 index 条；页面上找不到结果再重新搜索
                ui = media_ocr.play_from_context(proc_names, q, index=int(index), app_key=app_key)
                if not ui.get("ok") or int(ui.get("result_count") or 0) == 0:
                    ui = media_ocr.search_and_play(proc_names, q, app_key=app_key, auto_play=True, index=int(index))
        else:
            if launch.get("launched"):
                ui = media_ui.search_and_play(proc_names, q, auto_play=True, index=int(index))
            else:
                ui = media_ui.play_from_context(proc_names, q, index=int(index))
                if int(ui.get("result_count") or 0) == 0 and not (ui.get("picked") or {}).get("name"):
                    ui = media_ui.search_and_play(proc_names, q, auto_play=True, index=int(index))
    except Exception as exc:  # noqa: BLE001
        ui = {"ok": False, "error": f"media_ui_exception:{type(exc).__name__}:{exc}", "signals": {}, "results": [], "picked": {}}
    sig = ui.get("signals") or {}
    paywall = str(sig.get("paywall") or "")
    played = False
    verify = {"verified": False, "evidence": []}
    if not ui.get("ok") and not (ui.get("method") or ui.get("picked")):
        status = "client_action_failed"
    elif paywall and not sig.get("motion_playing") and not sig.get("pause_button"):
        status = "paywall"
    elif sig.get("login") and not sig.get("motion_playing") and not sig.get("pause_button"):
        status = "login_required"
    else:
        verify = _verify_playback(proc_names, ui, q)
        played = bool(verify.get("verified") or _confirm_smtc(q))
        status = "playing" if played else "clicked_unverified"
    results = list(ui.get("results") or [])
    picked = ui.get("picked") or {}
    ctx.update({"index": int(index), "results": results[:8], "picked": picked.get("name") or "",
                "played": played, "playback_verified": bool(verify.get("verified") or played),
                "playback_evidence": verify.get("evidence") or [], "status": status,
                "window_title": str(ui.get("title") or ""), "ts": int(time.time() * 1000),
                "paywall": paywall, "login_required": bool(sig.get("login"))})
    save_media_context(ctx)
    name = str(ctx.get("app_name") or "客户端")
    return {"ok": True, "mode": "client", "service": ctx.get("service"), "service_name": name,
            "query": q, "index": int(index), "results": results[:8], "picked": picked,
            "played": played, "playback_verified": bool(verify.get("verified") or played),
            "status": status, "paywall": paywall, "login_required": bool(sig.get("login")),
            "verify_evidence": verify.get("evidence") or [],
            "note": _client_note(name, q, status, results, picked, verify, paywall, ui)}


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