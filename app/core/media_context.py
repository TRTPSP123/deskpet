# -*- coding: utf-8 -*-
"""当前媒体上下文：让桌宠在用户问「我在听/看什么」时知道正在放的内容。

来源只有两类，都只在本机内存里用，不写数据库、不落盘、不上传：
1. Windows 系统媒体会话（SMTC，QQ音乐/网易云/浏览器网页播放器等正在放的歌）；
2. 媒体类窗口标题（爱奇艺、腾讯视频、优酷、芒果TV、B站等正在看的剧/综艺）。
只读媒体应用，或标题明确带视频平台名的浏览器窗口；其他窗口标题一律不读。

当用户问到当前媒体时，再按标题联网查公开资料（歌曲/影视/综艺简介），
把资料作为「公开网页资料」注入，不当成桌宠自己的记忆。
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from typing import Any

from .safe import log_exc as _log_exc


# 进程名（去掉 .exe、小写）→ (类型, 平台名)
_APP_MEDIA: dict[str, tuple[str, str]] = {
    # 音乐
    "qqmusic": ("music", "QQ音乐"),
    "cloudmusic": ("music", "网易云音乐"),
    "kugou": ("music", "酷狗音乐"),
    "kugoumusic": ("music", "酷狗音乐"),
    "kuwo": ("music", "酷我音乐"),
    "kwmusic": ("music", "酷我音乐"),
    "spotify": ("music", "Spotify"),
    "qishui": ("music", "汽水音乐"),
    "sodamusic": ("music", "汽水音乐"),
    "lx-music-desktop": ("music", "洛雪音乐"),
    # 视频客户端
    "qqlive": ("video", "腾讯视频"),
    "qyclient": ("video", "爱奇艺"),
    "iqiyi": ("video", "爱奇艺"),
    "youkudesktop": ("video", "优酷"),
    "youkuclient": ("video", "优酷"),
    "mangotv": ("video", "芒果TV"),
    "mgtv": ("video", "芒果TV"),
    "bilibili": ("video", "哔哩哔哩"),
    "bilibili-desktop": ("video", "哔哩哔哩"),
    "douyin": ("video", "抖音"),
    "xigua": ("video", "西瓜视频"),
    "xiguavideo": ("video", "西瓜视频"),
    "migu": ("video", "咪咕视频"),
    "miguvideo": ("video", "咪咕视频"),
    "sohuvideo": ("video", "搜狐视频"),
    "cctv": ("video", "央视影音"),
    "cbox": ("video", "央视影音"),
    "potplayer": ("video", "PotPlayer"),
    "potplayermini": ("video", "PotPlayer"),
    "potplayermini64": ("video", "PotPlayer"),
    "vlc": ("video", "VLC"),
    "mpv": ("video", "mpv"),
    "qqplayer": ("video", "QQ影音"),
    "wmplayer": ("video", "Windows Media Player"),
    "music.ui": ("music", "媒体播放器"),
}

_BROWSERS = {
    "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore",
    "360se", "360chrome", "360chromex", "qqbrowser", "sogouexplorer",
    "2345explorer", "quark", "ucbrowser", "edge",
}

# 标题里出现这些平台名时，即便进程是浏览器也认（只认视频站点，音乐网页交给 SMTC）
_TITLE_MARKERS: list[tuple[str, str, str]] = [
    ("腾讯视频", "video", "腾讯视频"),
    ("爱奇艺", "video", "爱奇艺"),
    ("优酷", "video", "优酷"),
    ("芒果tv", "video", "芒果TV"),
    ("芒果TV", "video", "芒果TV"),
    ("哔哩哔哩", "video", "哔哩哔哩"),
    ("bilibili", "video", "哔哩哔哩"),
    ("抖音", "video", "抖音"),
    ("西瓜视频", "video", "西瓜视频"),
    ("咪咕视频", "video", "咪咕视频"),
    ("搜狐视频", "video", "搜狐视频"),
    ("央视影音", "video", "央视影音"),
    ("cctv", "video", "央视影音"),
    ("netflix", "video", "Netflix"),
    ("youtube", "video", "YouTube"),
]

_BROWSER_TITLE_SUFFIX = (
    "google chrome", "microsoft edge", "mozilla firefox", "brave", "opera",
    "vivaldi", "360安全浏览器", "360极速浏览器", "qq浏览器", "搜狗浏览器",
    "夸克", "uc浏览器", "internet explorer",
)

_GENERIC_TITLES = {
    "", "qq音乐", "网易云音乐", "酷狗音乐", "酷我音乐", "汽水音乐", "spotify",
    "腾讯视频", "爱奇艺", "优酷", "芒果tv", "哔哩哔哩", "bilibili", "抖音",
    "西瓜视频", "咪咕视频", "搜狐视频", "央视影音", "potplayer", "vlc",
    "windows media player", "媒体播放器", "新标签页", "new tab", "桌面歌词",
}

# 用户这句话像是在问/聊「现在正在放/看的这一条」
_LOOKUP_HINTS = (
    "在听", "听歌", "听什么", "什么歌", "这首歌", "一起听", "谁唱", "歌词",
    "歌手", "专辑", "什么音乐", "放的什么", "在放什么",
    "在看", "看剧", "追剧", "看什么", "什么剧", "什么综艺", "这个剧", "这综艺",
    "这个综艺", "一起看", "好看吗", "好看不", "剧情", "讲什么", "讲啥", "主演",
    "谁演", "第几集", "更新到", "结局",
)

_LOOKUP_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}
_LOOKUP_TTL = 600.0
_LOOKUP_FAIL_TTL = 90.0


# ───────────────────────── 窗口枚举（Windows） ─────────────────────────
def _basename_no_ext(path: str) -> str:
    try:
        return os.path.splitext(os.path.basename(str(path or "").replace("\\", "/")))[0].lower()
    except Exception:
        return ""


def _platform_for_app(app_id: str) -> tuple[str, str]:
    """从 SMTC app id / exe 路径猜 (kind, platform)。"""
    raw = str(app_id or "")
    base = _basename_no_ext(raw)
    # UWP 的 app id 形如 Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic
    low = raw.lower()
    if base in _APP_MEDIA:
        return _APP_MEDIA[base]
    if "zunemusic" in low:
        return ("music", "媒体播放器")
    if "mediaplayer" in low or "music.ui" in low:
        return ("music", "媒体播放器")
    if any(b in low for b in ("chrome", "msedge", "edge", "firefox", "brave")):
        return ("browser", "浏览器")
    return ("", "")


def _platform_from_title(title: str) -> tuple[str, str]:
    low = str(title or "").lower()
    for marker, kind, name in _TITLE_MARKERS:
        if marker.lower() in low:
            return (kind, name)
    return ("", "")


def _clean_window_title(title: str, platform: str, kind: str) -> tuple[str, str]:
    """把窗口标题里的平台名/浏览器名去掉，返回 (内容标题, 可能附带的歌手)。"""
    raw = " ".join(str(title or "").split())
    if not raw:
        return ("", "")
    text = raw
    # 先去掉末尾的浏览器名
    for suffix in _BROWSER_TITLE_SUFFIX:
        if text.lower().endswith(suffix):
            text = text[: -len(suffix)].rstrip(" -—|｜·")
            break
    # 标题尾部常挂「- 腾讯视频」「- QQ音乐」且分隔符不一定带空格，先整段剥掉
    for marker, _k, _n in _TITLE_MARKERS:
        m = re.match(r"^(.*?)[\s\-—–|｜·]+" + re.escape(marker) + r"$", text, flags=re.I)
        if m and m.group(1).strip():
            text = m.group(1).strip()
            break
    if platform:
        m = re.match(r"^(.*?)[\s\-—–|｜·]+" + re.escape(platform) + r"$", text, flags=re.I)
        if m and m.group(1).strip():
            text = m.group(1).strip()
    parts = [p.strip() for p in re.split(r"\s+[-—–|｜·]\s+", text) if p.strip()]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"[_｜|]", text) if p.strip()]
    if not parts:
        return ("", "")

    platform_low = (platform or "").lower()
    kept: list[str] = []
    for p in parts:
        pl = p.lower()
        if platform_low and pl in (platform_low, platform_low.replace("tv", " tv")):
            continue
        if pl in _GENERIC_TITLES:
            continue
        if any(pl == b or pl.startswith(b + " ") for b in _BROWSER_TITLE_SUFFIX):
            continue
        if any(pl == marker.lower() for marker, _k, _n in _TITLE_MARKERS):
            continue
        kept.append(p)
    if not kept:
        return ("", "")

    if kind == "music":
        # 窗口标题常是「歌名 - 歌手 - QQ音乐」
        title = kept[0]
        artist = kept[1] if len(kept) >= 2 else ""
        # 去掉标题里自带的「正在播放」「播放中」等前缀
        title = re.sub(r"^(正在播放|播放中|正在听)[:：\s]*", "", title).strip()
        return (_clean_text(title, 120), _clean_text(artist, 80))

    # 视频标题通常带集数，保留「片名 · 第01集」更好认
    content = " · ".join(kept[:2])
    content = re.sub(r"^(正在播放|播放中)[:：\s]*", "", content).strip()
    return (_clean_text(content, 140), "")


def _clean_text(s: Any, limit: int) -> str:
    try:
        t = " ".join(str(s or "").split())
    except Exception:
        return ""
    return t[:limit]


def _read_windows_ctypes() -> list[dict]:
    """枚举顶层可见窗口：只保留媒体应用/带视频平台标记的窗口。"""
    if sys.platform != "win32":
        return []
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
    except Exception:
        return []

    try:
        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextLengthW.argtypes = [wintypes.HWND]
        GetWindowTextLengthW.restype = ctypes.c_int
        GetWindowTextW = user32.GetWindowTextW
        GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        GetWindowTextW.restype = ctypes.c_int
        IsWindowVisible = user32.IsWindowVisible
        IsWindowVisible.argtypes = [wintypes.HWND]
        IsWindowVisible.restype = wintypes.BOOL
        IsIconic = user32.IsIconic
        IsIconic.argtypes = [wintypes.HWND]
        IsIconic.restype = wintypes.BOOL
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        GetWindowThreadProcessId.restype = wintypes.DWORD
        GetForegroundWindow = user32.GetForegroundWindow
        GetForegroundWindow.restype = wintypes.HWND
        OpenProcess = kernel32.OpenProcess
        OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        OpenProcess.restype = wintypes.HANDLE
        QueryFullProcessImageNameW = kernel32.QueryFullProcessImageNameW
        QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        QueryFullProcessImageNameW.restype = wintypes.BOOL
        CloseHandle = kernel32.CloseHandle
        CloseHandle.argtypes = [wintypes.HANDLE]
        CloseHandle.restype = wintypes.BOOL
    except Exception:
        return []

    foreground = 0
    try:
        foreground = int(GetForegroundWindow() or 0)
    except Exception:
        foreground = 0

    # 枚举结束回调
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    hwnds: list[int] = []

    def _cb(hwnd, _lparam):
        try:
            if IsWindowVisible(hwnd):
                hwnds.append(int(hwnd))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        return []

    out: list[dict] = []
    for hwnd in hwnds:
        try:
            n = int(GetWindowTextLengthW(hwnd) or 0)
            if n <= 0 or n > 400:
                continue
            buf = ctypes.create_unicode_buffer(n + 2)
            got = int(GetWindowTextW(hwnd, buf, n + 1) or 0)
            if got <= 0:
                continue
            raw_title = buf.value
            pid = wintypes.DWORD(0)
            GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                continue
            exe = ""
            h = OpenProcess(0x1000, False, int(pid.value))  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                try:
                    size = wintypes.DWORD(520)
                    pbuf = ctypes.create_unicode_buffer(size.value)
                    if QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(size)):
                        exe = pbuf.value
                finally:
                    CloseHandle(h)
            base = _basename_no_ext(exe)
            is_fg = bool(foreground and int(hwnd) == foreground)
            item = classify_window(base, raw_title, foreground=is_fg, minimized=bool(IsIconic(hwnd)))
            if item:
                out.append(item)
        except Exception:
            continue
    return out


def classify_window(base: str, raw_title: str, *, foreground: bool = False,
                    minimized: bool = False, hwnd: int = 0) -> dict | None:
    """纯函数：把「进程名 + 窗口标题」判成媒体条目；非媒体应用/普通浏览器窗口返回 None。"""
    base = (base or "").lower()
    app_meta = _APP_MEDIA.get(base, ("", ""))
    kind, platform = app_meta
    if not kind:
        if base in _BROWSERS:
            kind, platform = _platform_from_title(raw_title)
            if not kind:
                return None  # 普通浏览器窗口不读标题
        else:
            return None  # 非媒体应用一律不读标题
    else:
        # 已知媒体应用，但标题可能带别的平台名（比如浏览器内核），以应用为准
        tk, tp = _platform_from_title(raw_title)
        if tk == "video" and kind == "music":
            kind, platform = tk, tp
    if platform == "浏览器":
        return None
    cleaned, artist = _clean_window_title(raw_title, platform, kind)
    if not cleaned or cleaned.lower() in _GENERIC_TITLES:
        return None
    return {
        "kind": kind,
        "platform": platform,
        "title": cleaned,
        "artist": artist,
        "status": "foreground" if foreground else ("minimized" if minimized else "window"),
        "source": "window",
        "foreground": bool(foreground),
        "minimized": bool(minimized),
        "app": base,
    }


def media_windows() -> list[dict]:
    """公开给测试/调试：当前可识别的媒体类窗口（不包含无关窗口）。"""
    try:
        return _read_windows_ctypes()
    except Exception as exc:  # noqa: BLE001
        _log_exc("media_context.windows", exc)
        return []


# ───────────────────────── SMTC / 合并 ─────────────────────────
def _read_smtc() -> dict:
    try:
        from . import music_listen
        r = music_listen.read_now_sync()
        return r if isinstance(r, dict) else {}
    except Exception as exc:  # noqa: BLE001
        _log_exc("media_context.smtc", exc)
        return {}


def _smtc_item(smtc: dict) -> dict | None:
    if not smtc or not smtc.get("has_session"):
        return None
    title = _clean_text(smtc.get("title"), 120)
    if not title or smtc.get("status") in ("closed", "none"):
        return None
    artist = _clean_text(smtc.get("artist"), 80)
    app_id = str(smtc.get("app") or "")
    kind, platform = _platform_for_app(app_id)
    tk, tp = _platform_from_title(title)
    if tk:
        kind, platform = tk, tp
    if not platform:
        platform = _basename_no_ext(app_id) or "系统媒体会话"
    if kind not in ("music", "video"):
        kind = "music" if artist else "video"
    if platform == "浏览器":
        platform = "浏览器"
    return {
        "kind": kind,
        "platform": platform,
        "title": title,
        "artist": artist,
        "status": str(smtc.get("status") or "none"),
        "source": "smtc",
        "foreground": False,
        "minimized": False,
        "app": app_id,
    }


def _score(item: dict) -> int:
    status = item.get("status")
    source = item.get("source")
    kind = item.get("kind")
    score = 0
    if source == "smtc":
        if status == "playing":
            score += 145  # 正在出声的媒体优先于只是开在前台的视频窗口
        elif status == "paused":
            score += 55
        elif status in ("opened", "changing"):
            score += 35
        else:
            score += 15
        if kind == "music":
            score += 4
    else:
        if item.get("foreground"):
            score += 120
        elif item.get("minimized"):
            score += 10
        elif kind == "video":
            score += 72
        else:
            score += 42
        if kind == "video":
            score += 2
    return score


def current_media(smtc: dict | None = None, windows: list[dict] | None = None) -> dict:
    """返回当前媒体快照：primary + 去重后的 items（最多 3 条）。全是内存态。"""
    try:
        sm = _read_smtc() if smtc is None else smtc
    except Exception:
        sm = {}
    try:
        wins = media_windows() if windows is None else windows
    except Exception:
        wins = []
    items: list[dict] = []
    si = _smtc_item(sm)
    if si:
        items.append(si)
    for w in (wins or []):
        if not isinstance(w, dict):
            continue
        if not w.get("title"):
            continue
        it = dict(w)
        it.setdefault("source", "window")
        it.setdefault("kind", "video")
        it.setdefault("platform", "媒体")
        it.setdefault("artist", "")
        it.setdefault("status", "window")
        items.append(it)

    # 去重：同标题（忽略书名号/集数空格）只留分数高的
    def _norm(t: str) -> str:
        return re.sub(r"[\s《》<>\[\]【】()（）·\-—_:：,，.。!！?？'\"“”‘’]", "", str(t or "")).lower()

    best_by_key: dict[tuple[str, str], dict] = {}
    for it in items:
        key = (it.get("kind") or "", _norm(it.get("title") or ""))
        if not key[1]:
            continue
        prev = best_by_key.get(key)
        if prev is None:
            best_by_key[key] = it
            continue
        # 同一首/同一部同时出现在 SMTC 与窗口里：保留 SMTC 的精确播放状态和歌手，
        # 同时带上窗口是否在前台/最小化，避免窗口分数高把「正在播放」冲掉。
        if prev.get("source") == "smtc" or it.get("source") == "smtc":
            sm = prev if prev.get("source") == "smtc" else it
            win = it if sm is prev else prev
            merged = dict(sm)
            merged["foreground"] = bool(win.get("foreground"))
            merged["minimized"] = bool(win.get("minimized"))
            merged["window_seen"] = True
            best_by_key[key] = merged
            continue
        if _score(it) > _score(prev):
            best_by_key[key] = it
    ranked = sorted(best_by_key.values(), key=_score, reverse=True)[:3]
    # 如果最高分没有 playing 且最低有 playing，排序分数已经处理；返回
    primary = ranked[0] if ranked else None
    return {
        "available": bool(primary),
        "primary": primary or {},
        "items": ranked,
        "at": int(time.time() * 1000),
    }


# ───────────────────────── 上下文注入 / 资料查找 ─────────────────────────
_STATUS_TEXT = {
    "playing": "正在播放",
    "paused": "已暂停",
    "opened": "已打开",
    "changing": "切换中",
    "stopped": "已停止",
    "foreground": "窗口在前台",
    "window": "窗口开着（可能正在看/听）",
    "minimized": "窗口最小化",
}


def _item_line(it: dict, idx: int) -> str:
    kind = it.get("kind") or "media"
    kind_cn = "音乐" if kind == "music" else "视频/影视综艺"
    title = _clean_text(it.get("title"), 140)
    artist = _clean_text(it.get("artist"), 80)
    platform = _clean_text(it.get("platform"), 40) or "未知来源"
    status = _STATUS_TEXT.get(str(it.get("status") or ""), str(it.get("status") or ""))
    src_cn = "系统媒体会话" if it.get("source") == "smtc" else "窗口标题"
    body = f"《{title}》"
    if artist:
        body += f" — {artist}"
    if kind == "video" and title and not title.strip("《》"):
        body = f"{body}"
    return f"{idx + 1}. [{kind_cn}] {platform}：{body}（{status}；来源：{src_cn}）"


def snapshot_block(media: dict | None = None) -> str:
    """生成「当前媒体」提示块；没有可识别媒体返回空串。"""
    snap = current_media() if media is None else media
    items = (snap or {}).get("items") or []
    if not items:
        return ""
    lines = [
        "\n\n[他现在电脑上正在放/看的媒体]（只读本机媒体会话和媒体类窗口标题，只用于这一轮对话，不保存）",
    ]
    for i, it in enumerate(items[:3]):
        lines.append(_item_line(it, i))
    lines.append(
        "用法：他问「我在听什么/在看什么/有没有在听/一起听/一起看」或顺着聊到内容时，"
        "先看上面这一条，不要说你不知道他在听/看什么，也不要反问他在听/看什么。"
        "第一条最可能是他此刻正在听的/看的；有多条时以他这句话问的「听/歌」或「看/剧/综艺」来选。"
        "「你有没有在听」问的是你的主动状态：可以如实说没专门听/没开随声灯光，"
        "但你知道他那边在放/看的是哪一条，并能接着聊内容。不要每句话都主动播报他在看什么。"
    )
    return "\n".join(lines)


def _search_title(title: str) -> str:
    t = str(title or "")
    t = re.sub(r"[《》]", "", t)
    t = re.sub(r"(第\s*\d+\s*[集期季]|全\s*\d+\s*集|更新至\s*\d+|EP?\s*\d+)", " ", t, flags=re.I)
    t = re.sub(r"(超清|高清|蓝光|1080[Pp]|4K|杜比|国语|中字|原画|预告片?)", " ", t)
    t = " ".join(t.split()).strip(" -—–|｜·")
    return t or str(title or "").strip()


def wants_lookup(query: str) -> bool:
    q = str(query or "")
    if not q:
        return False
    if "《" in q or "》" in q:
        return False  # 他明确说了另一个作品名，交给普通联网搜索
    return any(h in q for h in _LOOKUP_HINTS)


def _pick_for_query(items: list[dict], query: str) -> dict | None:
    if not items:
        return None
    q = str(query or "")
    wants_audio = any(w in q for w in ("听", "歌", "音乐", "唱", "歌词", "专辑", "歌手"))
    wants_video = any(w in q for w in ("看", "剧", "综艺", "电影", "电视", "集", "演", "剧情"))
    if wants_audio and not wants_video:
        for it in items:
            if it.get("kind") == "music":
                return it
    if wants_video and not wants_audio:
        for it in items:
            if it.get("kind") == "video":
                return it
    return items[0]


def _music_qq_meta(title: str, artist: str) -> list[str]:
    """查 QQ 音乐公开曲库，补上专辑、歌手、时长、影视插曲等硬信息。失败静默返回空。"""
    import json
    import urllib.parse
    import urllib.request
    q = " ".join(x for x in (title, artist) if x).strip()
    if not q:
        return []
    url = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp?" + urllib.parse.urlencode({
        "w": q, "format": "json", "p": 1, "n": 4, "cr": 1, "new_json": 1,
    })
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://y.qq.com/",
        })
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    songs = ((data.get("data") or {}).get("song") or {}).get("list") or []
    if not isinstance(songs, list):
        return []
    want_title = re.sub(r"\s+", "", title or "").lower()
    want_artist = re.sub(r"\s+", "", artist or "").lower()
    pick = None
    for s in songs:
        if not isinstance(s, dict):
            continue
        st = re.sub(r"\s+", "", str(s.get("title") or "")).lower()
        singers = [x.get("name") for x in (s.get("singer") or []) if isinstance(x, dict) and x.get("name")]
        sa = "".join(singers).lower()
        if want_title and (st == want_title or want_title in st or st in want_title):
            if not want_artist or not sa or want_artist in sa or sa in want_artist:
                pick = (s, singers)
                break
            if pick is None:
                pick = (s, singers)
    if pick is None and songs and isinstance(songs[0], dict):
        s0 = songs[0]
        pick = (s0, [x.get("name") for x in (s0.get("singer") or []) if isinstance(x, dict) and x.get("name")])
    if not pick:
        return []
    s, singers = pick
    bits: list[str] = []
    if singers:
        bits.append("歌手 " + " / ".join(singers))
    album = ((s.get("album") or {}).get("name") or "").strip()
    if album:
        bits.append(f"专辑《{album}》")
    try:
        sec = int(s.get("interval") or 0)
        if sec > 0:
            bits.append(f"时长 {sec // 60}:{sec % 60:02d}")
    except Exception:
        pass
    line = f"- QQ音乐曲库：《{_clean_text(s.get('title') or title, 80)}》"
    if bits:
        line += "，" + "，".join(bits)
    sub = _clean_text(s.get("subtitle"), 80)
    if sub:
        line += f"，{sub}"
    return [line]


def _lookup_music(title: str, artist: str) -> tuple[str, str]:
    from ..tools import webinfo
    q = " ".join(x for x in (title, artist) if x).strip()
    if not q:
        return ("", "")
    rows: list[str] = []
    try:
        rows.extend(_music_qq_meta(title, artist))
    except Exception as exc:  # noqa: BLE001
        _log_exc("media_context.lookup_music_qq", exc)
    # QQ 曲库能给出歌手/专辑/时长/影视插曲就够聊了（约 0.3 秒）；没查到再走全网搜，避免首句等 6 秒
    if not rows:
        try:
            hits = webinfo.music_search(q, count=3) or []
        except Exception as exc:  # noqa: BLE001
            _log_exc("media_context.lookup_music", exc)
            hits = []
        for h in hits[:3]:
            if not isinstance(h, dict):
                continue
            ht = _clean_text(h.get("title"), 80)
            sn = _clean_text(h.get("snippet") or h.get("intro"), 160)
            if not (ht or sn):
                continue
            rows.append(f"- {ht}：{sn}" if sn else f"- {ht}")
    if not rows:
        return ("", "")
    head = f"【按他正在听的歌查到的公开资料】《{title}》" + (f" — {artist}" if artist else "")
    return ("\n".join([head] + rows[:4]), "web:音乐")


def _lookup_video(title: str, platform: str) -> tuple[str, str]:
    from ..tools import webinfo
    q = _search_title(title)
    if not q:
        return ("", "")
    rows: list[str] = []
    try:
        for it in (webinfo.douban_search(q, count=3) or [])[:2]:
            t = _clean_text(it.get("title"), 80)
            if not t:
                continue
            meta = _clean_text(it.get("meta") or it.get("intro"), 120)
            rating = it.get("rating")
            if isinstance(rating, dict):
                rating = rating.get("value")
            line = f"- 《{t}》"
            if it.get("year"):
                line += f"（{it.get('year')}）"
            if rating:
                line += f" 豆瓣评分 {rating}"
            if meta:
                line += f"：{meta}"
            rows.append(line)
    except Exception as exc:  # noqa: BLE001
        _log_exc("media_context.lookup_video_douban", exc)
    if not rows:
        try:
            talks = (webinfo.douban_talk(q, count=3) or [])[:3]
            if talks:
                rows = [f"- 豆瓣讨论：{_clean_text(x, 120)}" for x in talks if x]
        except Exception as exc:  # noqa: BLE001
            _log_exc("media_context.lookup_video_talk", exc)
    if not rows:
        try:
            for h in (webinfo.search_web(f"{q} {platform} 电视剧 综艺 剧情", count=3) or [])[:2]:
                if isinstance(h, dict):
                    ht = _clean_text(h.get("title"), 80)
                    sn = _clean_text(h.get("snippet"), 140)
                    if ht or sn:
                        rows.append(f"- {ht}：{sn}" if sn else f"- {ht}")
        except Exception as exc:  # noqa: BLE001
            _log_exc("media_context.lookup_video_web", exc)
    if not rows:
        return ("", "")
    head = f"【按他正在看的剧/综艺查到的公开资料】《{q or title}》" + (f"（{platform}）" if platform else "")
    return ("\n".join([head] + rows), "web:豆瓣影视")


def lookup_media(it: dict) -> tuple[str, str]:
    """按当前媒体标题查公开资料；带 10 分钟内存缓存，失败短缓存。"""
    if not isinstance(it, dict):
        return ("", "")
    title = _clean_text(it.get("title"), 140)
    artist = _clean_text(it.get("artist"), 80)
    platform = _clean_text(it.get("platform"), 40)
    kind = it.get("kind") or "music"
    key = (kind, title, artist)
    now = time.time()
    cached = _LOOKUP_CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]
    if len(_LOOKUP_CACHE) > 24:
        for k in list(_LOOKUP_CACHE.keys())[:12]:
            _LOOKUP_CACHE.pop(k, None)
    try:
        if kind == "music":
            block, src = _lookup_music(title, artist)
        else:
            block, src = _lookup_video(title, platform)
    except Exception as exc:  # noqa: BLE001
        _log_exc("media_context.lookup", exc)
        block, src = ("", "")
    ttl = _LOOKUP_TTL if block else _LOOKUP_FAIL_TTL
    _LOOKUP_CACHE[key] = (now + ttl, (block, src))
    return (block, src)


def prompt_parts(query: str = "", allow_lookup: bool = True) -> tuple[str, str, bool]:
    """给 context.build_messages 用：返回 (注入文本, 来源标识, 是否已消费本轮搜索)。"""
    snap = current_media()
    items = snap.get("items") or []
    if not items:
        return ("", "", False)
    block = snapshot_block(snap)
    if not allow_lookup or not wants_lookup(query):
        return (block, "", False)
    pick = _pick_for_query(items, query)
    if not pick:
        return (block, "", False)
    detail, src = lookup_media(pick)
    if detail:
        wrapped = (
            "\n\n（下面这页是按他正在听/看的这一条查到的公开网页资料，不是你的记忆。"
            "数字、名字、评分照抄；资料里没有的别补。要不要说查过，按你自己的口吻来。）\n"
            + detail
        )
        return (block + wrapped, src, True)
    return (block, "", False)


def debug_snapshot() -> dict:
    """给验收/排查用：只看识别结果，不触发联网。"""
    snap = current_media()
    return {
        "available": snap.get("available"),
        "items": snap.get("items"),
        "primary": snap.get("primary"),
    }