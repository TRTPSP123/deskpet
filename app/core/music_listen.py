"""J4 听歌陪伴：读取 Windows 系统媒体会话（SMTC）的歌名 / 歌手 / 是否在播放，
并可按用户点击控制当前会话的播放/暂停、上一首、下一首。

边界：
- 只在本机读取系统媒体会话的 标题、歌手、播放状态、来源应用 id；
- 只在用户点胶囊按钮时调用系统媒体会话的 play/pause/prev/next，不做搜索、选歌、启动软件；
- 不读音频内容、不截屏、不联网、不写数据库、不保存播放历史；
- 没有媒体会话 / 不在 Windows / winrt 不可用时安静返回空状态，不报错给用户。
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time

_CACHE_TTL = 2.5
_cache: dict = {"at": 0.0, "data": None}
_sync_lock = threading.Lock()
_sync_thread: threading.Thread | None = None
_SYNC_INTERVAL = 2.5


def _now_ms() -> int:
    return int(time.time() * 1000)


def _empty(*, ok: bool = True, supported: bool = True, status: str = "none",
           has_session: bool = False, error: str = "") -> dict:
    d = {
        "ok": ok,
        "supported": supported,
        "has_session": has_session,
        "playing": False,
        "status": status,
        "title": "",
        "artist": "",
        "app": "",
        "at": _now_ms(),
    }
    if error:
        d["error"] = error
    return d


def _clean(s, limit: int) -> str:
    try:
        t = " ".join(str(s or "").split())
    except Exception:
        return ""
    return t[:limit]


async def _wait(op, timeout: float):
    async def _go():
        return await op
    return await asyncio.wait_for(_go(), timeout=timeout)


def _pick_session(mgr, PlaybackStatus):
    """按「当前会话正在播 → 任一正在播 → 当前会话 → 第一个会话」挑会话。"""
    entries = []
    try:
        sessions = mgr.get_sessions()
        for s in sessions:
            try:
                info = s.get_playback_info()
                st = info.playback_status if info else None
            except Exception:
                st = None
            entries.append((s, st))
    except Exception:
        entries = []

    cur = None
    cur_st = None
    try:
        cur = mgr.get_current_session()
        if cur is not None:
            info = cur.get_playback_info()
            cur_st = info.playback_status if info else None
    except Exception:
        cur = None

    if cur is not None and cur_st == PlaybackStatus.PLAYING:
        return cur, cur_st
    for s, st in entries:
        if st == PlaybackStatus.PLAYING:
            return s, st
    if cur is not None:
        return cur, cur_st
    if entries:
        return entries[0]
    return None, None


async def _read_uncached() -> dict:
    if sys.platform != "win32":
        return _empty(ok=False, supported=False, error="not_windows")
    try:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as MediaManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
    except Exception:
        return _empty(ok=False, supported=False, error="unavailable")

    status_names = {
        PlaybackStatus.CLOSED: "closed",
        PlaybackStatus.OPENED: "opened",
        PlaybackStatus.CHANGING: "changing",
        PlaybackStatus.STOPPED: "stopped",
        PlaybackStatus.PLAYING: "playing",
        PlaybackStatus.PAUSED: "paused",
    }

    try:
        mgr = await _wait(MediaManager.request_async(), 2.0)
        if mgr is None:
            return _empty(status="none")

        chosen, chosen_st = _pick_session(mgr, PlaybackStatus)
        if chosen is None:
            return _empty(status="none", has_session=False)

        status = status_names.get(chosen_st, "none")
        app_id = _clean(getattr(chosen, "source_app_user_model_id", "") or "", 120)
        title, artist = "", ""
        if chosen_st in (PlaybackStatus.PLAYING, PlaybackStatus.PAUSED, PlaybackStatus.OPENED):
            try:
                props = await _wait(chosen.try_get_media_properties_async(), 2.0)
                if props is not None:
                    title = _clean(props.title, 120)
                    artist = _clean(props.artist, 80)
            except asyncio.TimeoutError:
                pass
            except Exception:
                pass

        playing = bool(chosen_st == PlaybackStatus.PLAYING and title)
        return {
            "ok": True,
            "supported": True,
            "has_session": True,
            "playing": playing,
            "status": status,
            "title": title,
            "artist": artist,
            "app": app_id,
            "at": _now_ms(),
        }
    except asyncio.TimeoutError:
        return _empty(ok=False, error="timeout")
    except Exception as exc:  # noqa: BLE001 - 装饰功能，任何异常都安静降级
        return _empty(ok=False, error=type(exc).__name__)


async def read_now(force: bool = False) -> dict:
    """读取当前媒体会话快照（带 2.5 秒缓存，避免界面轮询把 SMTC 问烦）。"""
    now = time.time()
    cached = _cache.get("data")
    if not force and cached and (now - float(_cache.get("at") or 0.0)) < _CACHE_TTL:
        out = dict(cached)
        out["cached"] = True
        return out
    data = await _read_uncached()
    _cache["at"] = time.time()
    _cache["data"] = dict(data)
    out = dict(data)
    out["cached"] = False
    return out


def _sync_loop() -> None:
    """后台低频刷新 SMTC，让同步的提示词组装线程也能拿到正在播放的歌/视频。"""
    while True:
        try:
            data = asyncio.run(_read_uncached())
        except Exception as exc:  # noqa: BLE001
            data = _empty(ok=False, error=type(exc).__name__)
        _cache["at"] = time.time()
        _cache["data"] = dict(data)
        time.sleep(_SYNC_INTERVAL)


def _ensure_sync_thread() -> None:
    global _sync_thread
    with _sync_lock:
        if _sync_thread is not None and _sync_thread.is_alive():
            return
        _sync_thread = threading.Thread(
            target=_sync_loop, name="deskpet-media-sync", daemon=True
        )
        _sync_thread.start()


def read_now_sync(wait_first: float = 1.2) -> dict:
    """同步读取当前媒体会话快照（只给上下文注入这类同步调用用）。

    不阻塞界面：第一次调用最多等 wait_first 秒，后台线程每 2.5 秒刷新一次；
    拿不到就安静返回空状态。非 Windows 直接返回 not_windows，不启动线程。
    """
    if sys.platform != "win32":
        return _empty(ok=False, supported=False, error="not_windows")
    _ensure_sync_thread()
    deadline = time.time() + max(0.0, float(wait_first or 0.0))
    while _cache.get("data") is None and time.time() < deadline:
        time.sleep(0.04)
    cached = _cache.get("data")
    if cached is None:
        return _empty(ok=False, status="none", error="warming")
    out = dict(cached)
    out["cached"] = True
    try:
        out["age_ms"] = max(0, int((time.time() - float(_cache.get("at") or 0.0)) * 1000))
    except Exception:
        out["age_ms"] = 0
    return out


_CONTROL_METHODS = {
    "toggle": "try_toggle_play_pause_async",
    "play": "try_play_async",
    "pause": "try_pause_async",
    "next": "try_skip_next_async",
    "prev": "try_skip_previous_async",
}
_ACTION_ALIASES = {"play_pause": "toggle", "playpause": "toggle", "previous": "prev"}


async def control(action: str) -> dict:
    """按用户点击控制当前系统媒体会话的播放/暂停、上一首、下一首。

    只调用 SMTC 的传输控制，不搜索、不选歌、不启动软件；失败安静返回 ok=False。
    """
    act = str(action or "").strip().lower()
    act = _ACTION_ALIASES.get(act, act)
    if act not in _CONTROL_METHODS:
        out = _empty(ok=False)
        out.update({"action": act, "performed": False, "error": "bad_action"})
        return out
    if sys.platform != "win32":
        out = _empty(ok=False, supported=False, error="not_windows")
        out.update({"action": act, "performed": False})
        return out
    try:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as MediaManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
    except Exception:
        out = _empty(ok=False, supported=False, error="unavailable")
        out.update({"action": act, "performed": False})
        return out

    try:
        mgr = await _wait(MediaManager.request_async(), 2.0)
        chosen, _st = _pick_session(mgr, PlaybackStatus) if mgr is not None else (None, None)
        if chosen is None:
            out = _empty(ok=False, status="none", has_session=False, error="no_session")
            out.update({"action": act, "performed": False})
            return out
        method = getattr(chosen, _CONTROL_METHODS[act])
        performed = bool(await _wait(method(), 2.0))
        _cache["at"] = 0.0
        _cache["data"] = None
        await asyncio.sleep(0.12)
        now = await read_now(force=True)
        return {
            "ok": performed,
            "supported": True,
            "action": act,
            "performed": performed,
            "has_session": bool(now.get("has_session")),
            "error": "" if performed else "not_allowed",
            "now": now,
        }
    except asyncio.TimeoutError:
        out = _empty(ok=False, error="timeout")
        out.update({"action": act, "performed": False})
        return out
    except Exception as exc:  # noqa: BLE001 - 装饰功能，任何异常都安静降级
        out = _empty(ok=False, error=type(exc).__name__)
        out.update({"action": act, "performed": False})
        return out