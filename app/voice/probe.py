"""音色可用性探测（2026-12-11）。

用户要求：填入火山 Key 后，把音色表逐个试一遍；能合成声音的留下，
不能的标成「未开通」，不要删除——以后开通服务或换 Key 还能回来。

做法：
1. 先按资源代际（seed-tts-2.0 / seed-tts-1.0）各探一个代表音色；
   某个代际没开通，就整组标未开通，不逐个浪费请求。
2. 代际开通了，再把组内音色逐个探；6 个并发，每次只说「你好」两个字。
3. 结果缓存 7 天，Key 变了自动作废；换 Key / 开通新服务后可手动重测。

只探豆包。百炼的 Key 校验走的是模型列表接口，不需要逐个音色试。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import tts
from .. import settings_store
from ..core.safe import log_exc as _log_exc, log_info as _log_info

_TTL = 7 * 24 * 3600
_TEXT = "你好"
_MAX_WORKERS = 6
_PROBE_TIMEOUT = 12.0

# 每个代际先用一个「已知常见」的音色探资源是否开通；不要拿列表第一个，
# 万一第一个是单独收费/未购音色，会把整组误判成没开通。
_PREFERRED = {
    "seed-tts-2.0": "zh_female_xiaohe_uranus_bigtts",
    "seed-tts-1.0": "zh_male_jingqiangkanye_moon_bigtts",
    "seed-icl-2.0": "",
}

_STATE_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
_STATE: dict = {
    "running": False, "provider": "", "total": 0, "done": 0,
    "ok": 0, "fail": 0, "started_at": 0, "finished_at": 0,
    "error": "", "message": "", "results": {},
}
_THREAD: threading.Thread | None = None


class _KeyBad(Exception):
    """Key 本身无效，整轮停止，别把 180 个音色都试一遍。"""


def _cache_key(provider: str) -> str:
    return "voice.probe." + (provider or "doubao").strip()


def _hash_key(key: str) -> str:
    return hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:16]


def cached(provider: str = "doubao") -> dict:
    """读上次探测缓存；坏了当没有。"""
    try:
        raw = settings_store.get(_cache_key(provider), "") or ""
        obj = json.loads(raw) if raw else {}
        if isinstance(obj, dict) and isinstance(obj.get("results"), dict):
            return obj
    except Exception:
        pass
    return {}


def is_fresh(provider: str, key: str) -> bool:
    obj = cached(provider)
    if not obj or obj.get("key_hash") != _hash_key(key):
        return False
    try:
        return time.time() - float(obj.get("at") or 0) < _TTL
    except Exception:
        return False


def status(provider: str = "doubao") -> dict:
    """给前端轮询的快照。运行中优先用内存里的部分结果，停了用缓存。"""
    with _STATE_LOCK:
        st = dict(_STATE)
        st["results"] = dict(_STATE.get("results") or {})
    cache = cached(provider)
    st["cached_at"] = int(cache.get("at") or 0)
    st["cached"] = bool(cache)
    if not st.get("running") and not st.get("results") and cache:
        st["results"] = dict(cache.get("results") or {})
        st["ok"] = sum(1 for x in st["results"].values() if x.get("state") == "ok")
        st["fail"] = sum(1 for x in st["results"].values()
                         if x.get("state") in ("noauth", "badvoice", "empty"))
        st["done"] = len(st["results"])
        st["total"] = st["done"]
    return st


def _set_state(**kw) -> None:
    with _STATE_LOCK:
        _STATE.update(kw)


def _record(results: dict, speaker: str, info: dict) -> None:
    info = dict(info or {})
    info.setdefault("at", int(time.time()))
    results[speaker] = info
    with _STATE_LOCK:
        _STATE["done"] = len(results)
        _STATE["ok"] = sum(1 for x in results.values() if x.get("state") == "ok")
        _STATE["fail"] = sum(1 for x in results.values()
                             if x.get("state") in ("noauth", "badvoice", "empty"))
        _STATE["results"] = dict(results)


def _http_info(exc) -> dict:
    """把火山的 HTTP 错误翻成可判断的状态；保留原始 code/message 供排查。"""
    code = 0
    msg = ""
    status_code = 0
    try:
        status_code = int(exc.response.status_code)
    except Exception:
        pass
    try:
        body = (exc.response.text or "").strip()
        obj = json.loads(body)
        header = obj.get("header") or {}
        code = int(header.get("code") or obj.get("code") or 0)
        msg = str(header.get("message") or obj.get("message") or body)[:240]
    except Exception:
        try:
            msg = (exc.response.text or "").strip()[:240]
        except Exception:
            msg = str(exc)[:240]
    state = "error"
    if status_code == 401 or code == 401:
        state = "key_bad"
    elif code == 45000030 or status_code == 403:
        state = "noauth"
    elif status_code == 429:
        state = "busy"
    elif status_code == 400:
        state = "badvoice"
    elif status_code >= 500:
        state = "error"
    return {"state": state, "code": code or status_code, "message": msg}


def _candidates(speaker: str) -> list[str]:
    """音色可能对应的资源 ID。ICL_ 开头的官方 2.0 音色先用 seed-tts-2.0，
    失败再试 seed-icl-2.0（复刻音色）；两条都留，避免把复刻音色误判。"""
    s = (speaker or "").strip().lower()
    if s.startswith("s_"):
        return ["seed-icl-2.0"]
    first = tts.resource_for(speaker)
    out = [first]
    if s.startswith("icl_") and first != "seed-icl-2.0":
        out.append("seed-icl-2.0")
    return out


def _probe_one(speaker: str, key: str) -> dict:
    last = None
    for resource in _candidates(speaker):
        try:
            audio = tts._synthesize_doubao(_TEXT, key, speaker, timeout=_PROBE_TIMEOUT)
            if audio and len(audio) > 100:
                return {"state": "ok", "resource": resource}
            return {"state": "empty", "resource": resource,
                    "message": "接口通了但没返回音频"}
        except Exception as exc:  # noqa: BLE001
            # httpx 的 HTTPStatusError 才有 response；其余按网络错误处理
            if hasattr(exc, "response"):
                info = _http_info(exc)
                info["resource"] = resource
                last = info
                if info["state"] == "noauth" and resource != _candidates(speaker)[-1]:
                    continue          # ICL 音色：再试复刻 2.0 资源
                return info
            return {"state": "error", "resource": resource,
                    "message": type(exc).__name__}
    return last or {"state": "error", "message": "没有可用资源"}


def _save(provider: str, key: str, results: dict) -> None:
    try:
        settings_store.set(_cache_key(provider), json.dumps({
            "key_hash": _hash_key(key), "at": int(time.time()), "results": results,
        }, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        _log_exc("voice.probe.save", exc)


def _run(provider: str, key: str, voices: list[tuple[str, str]]) -> None:
    results: dict = {}
    try:
        groups: dict[str, list[str]] = {}
        for vid, _label in voices:
            groups.setdefault(tts.resource_for(vid), []).append(vid)
        available: dict[str, list[str]] = {}
        reps: dict[str, str] = {}
        # 第一轮：每个资源代际先探一个代表
        for resource, ids in groups.items():
            rep = _PREFERRED.get(resource) or ""
            if rep not in ids:
                rep = ids[0]
            reps[resource] = rep
            info = _probe_one(rep, key)
            _record(results, rep, info)
            if info.get("state") == "ok":
                available[resource] = ids
            elif info.get("state") == "key_bad":
                for vid in ids:
                    if vid != rep:
                        _record(results, vid, {"state": "key_bad", "resource": resource,
                                               "message": info.get("message", "")})
                raise _KeyBad()
            else:
                for vid in ids:
                    if vid != rep:
                        _record(results, vid, {"state": info.get("state", "noauth"),
                                               "resource": resource,
                                               "code": info.get("code", 0),
                                               "message": info.get("message", "")})
        # 第二轮：开通了的代际逐个试（代表已经试过，跳过）
        todo: list[str] = []
        for resource, ids in available.items():
            rep = reps.get(resource)
            todo.extend(vid for vid in ids if vid != rep)
        if todo:
            with ThreadPoolExecutor(max_workers=_MAX_WORKERS,
                                    thread_name_prefix="voice-probe") as pool:
                futs = {pool.submit(_probe_one, vid, key): vid for vid in todo}
                for fut in as_completed(futs):
                    vid = futs[fut]
                    try:
                        info = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        info = {"state": "error", "message": type(exc).__name__}
                    _record(results, vid, info)
    except _KeyBad:
        _set_state(error="Key 无效或没权限，检测已停止")
    except Exception as exc:  # noqa: BLE001
        _log_exc("voice.probe.run", exc)
        _set_state(error="检测出错：" + type(exc).__name__)
    finally:
        _save(provider, key, results)
        with _STATE_LOCK:
            _STATE["running"] = False
            _STATE["finished_at"] = int(time.time())
            _STATE["done"] = len(results)
            _STATE["ok"] = sum(1 for x in results.values() if x.get("state") == "ok")
            _STATE["fail"] = sum(1 for x in results.values()
                                 if x.get("state") in ("noauth", "badvoice", "empty"))
            _STATE["results"] = dict(results)
        _log_info("voice.probe.done", provider=provider, total=len(voices),
                  ok=_STATE["ok"], fail=_STATE["fail"])


def start(provider: str = "doubao", key: str = "", force: bool = False) -> dict:
    """启动一轮检测。已有同 Key 的新鲜缓存就直接返回，不重复烧字符。"""
    global _THREAD
    provider = (provider or "doubao").strip()
    if provider != "doubao":
        return {"ok": False, "error": "目前只支持豆包语音的逐音色检测"}
    key = (key or "").strip() or tts.key_for(provider)
    if not key:
        return {"ok": False, "error": "还没填豆包语音 Key"}
    if not force and is_fresh(provider, key):
        st = status(provider)
        return {"ok": True, "started": False, "cached": True, "status": st}
    with _START_LOCK:
        if _STATE.get("running"):
            return {"ok": True, "started": False, "running": True, "status": status(provider)}
        voices = tts.voices_for(provider)
        cur = tts.speaker_for(provider)
        if cur and cur not in voices:
            voices[cur] = "当前音色"
        pairs = [(str(k), str(v)) for k, v in voices.items() if k]
        if not pairs:
            return {"ok": False, "error": "音色表是空的，先刷新音色库"}
        _set_state(running=True, provider=provider, total=len(pairs), done=0,
                   ok=0, fail=0, started_at=int(time.time()), finished_at=0,
                   error="", message="", results={})
        _THREAD = threading.Thread(target=_run, args=(provider, key, pairs),
                                   daemon=True, name="voice-probe")
        _THREAD.start()
    return {"ok": True, "started": True, "total": len(pairs), "status": status(provider)}
