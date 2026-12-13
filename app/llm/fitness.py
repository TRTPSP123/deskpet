"""模型体检：接上 key 之后，软件自己探一遍、筛一遍，用户不用逐个试。

用户原话（2026-12-01）："用户只管申请 API key，后面我们自己来给用户做检测、做筛选"。

三件事：
1. 拉 `/models` 拿到这个账号真实有的文字模型；拉不到就用内置清单兜底。
2. 并发 ping（max_tokens 压到最小）：4xx / 超时 / 连不上 → 判死，列表里直接不出现。
3. 活下来的再做一次真实短答（20 字以内），记下延迟和 token 消耗，分三档：
   - 便宜好用 / 均衡 / 贵
   - 超过 10 秒标记"慢·慎用"；正文为空标记"空回·慎用"（思考型把额度吃光）
   - 思考 token 占比过半的，标"思考型"

结果缓存 7 天（体检是真花钱的，不能每次打开设置都跑一遍）。
"""
from __future__ import annotations

import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx

from .. import settings_store
from ..config import config

CACHE_TTL = 7 * 86400
MAX_CANDIDATES = 12         # 每家最多测几个，防止 qwen 那种一次两百个把额度跑光
MAX_ANSWER = 6              # 真正做短答的模型数上限
SLOW_MS = 10000             # 用户口径：思考 10 秒以上算"时间特别长"
FAST_MS = 3000

_ANSWER_PROMPT = "用一句口语化的中文回应我，20字以内。"

_lock = threading.Lock()
_running: dict[str, bool] = {}


def _key_name(prov: str) -> str:
    return "llm.models_fitness." + prov


def get(prov: str) -> dict | None:
    """读缓存；没有或过期返回 None。"""
    try:
        raw = settings_store.get(_key_name(prov), "") or ""
        v = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(v, dict) or not v.get("ts"):
            return None
        if time.time() - float(v["ts"]) > CACHE_TTL:
            return None
        return v
    except Exception:
        return None


def _save(prov: str, data: dict) -> None:
    try:
        settings_store.set(_key_name(prov), json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def stale(prov: str) -> bool:
    try:
        raw = settings_store.get(_key_name(prov), "") or ""
        v = json.loads(raw) if isinstance(raw, str) else raw
        return not (isinstance(v, dict) and v.get("ts"))
    except Exception:
        return True


def busy(prov: str) -> bool:
    with _lock:
        return bool(_running.get(prov))


# ---------- 单次请求 ----------

def _ping(prov: str, key: str, base: str, model: str, timeout: float = 20.0) -> dict:
    kimi = model.lower().startswith(("kimi", "moonshot"))
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}],
               "max_tokens": 128 if kimi else 4}
    t0 = time.time()
    try:
        r = httpx.post(base + "/chat/completions",
                       headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                       json=payload, timeout=timeout)
        ms = int((time.time() - t0) * 1000)
        return {"model": model, "status": r.status_code, "ms": ms, "ok": r.status_code < 400,
                "err": "" if r.status_code < 400 else (r.text or "")[:100]}
    except Exception as e:
        return {"model": model, "status": "ERR", "ms": int((time.time() - t0) * 1000), "ok": False,
                "err": f"{type(e).__name__}: {str(e)[:80]}"}


def _answer(prov: str, key: str, base: str, model: str, timeout: float = 60.0) -> dict:
    kimi = model.lower().startswith(("kimi", "moonshot"))
    payload = {"model": model, "messages": [{"role": "user", "content": _ANSWER_PROMPT}],
               "max_tokens": 400 if not kimi else 512}
    if not kimi:
        payload["temperature"] = 0.8
    t0 = time.time()
    try:
        r = httpx.post(base + "/chat/completions",
                       headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                       json=payload, timeout=timeout)
        ms = int((time.time() - t0) * 1000)
        if r.status_code >= 400:
            return {"model": model, "ok": False, "ms": ms, "text": "", "usage": {},
                    "err": (r.text or "")[:100]}
        d = r.json()
        ch = (d.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        return {"model": model, "ok": True, "ms": ms,
                "text": (msg.get("content") or "").strip(),
                "usage": d.get("usage") or {}, "finish": ch.get("finish_reason")}
    except Exception as e:
        return {"model": model, "ok": False, "ms": int((time.time() - t0) * 1000), "text": "",
                "usage": {}, "err": f"{type(e).__name__}: {str(e)[:80]}"}


# ---------- 分档 ----------

def _price(model: str, usage: dict) -> str:
    comp = int(usage.get("completion_tokens") or 0)
    det = usage.get("completion_tokens_details") or {}
    reas = int(det.get("reasoning_tokens") or 0)
    name = model.lower()
    if comp <= 100 and reas <= 100:
        p = "cheap"
    elif comp <= 350:
        p = "mid"
    else:
        p = "expensive"
    if p == "cheap" and ("pro" in name or "max" in name):
        p = "mid"
    if p == "mid" and ("pro" in name or "max" in name):
        p = "expensive"
    return p


PRICE_TEXT = {"cheap": "便宜", "mid": "中等", "expensive": "贵"}


def _badge(verdict: str, ms: int, price: str, thinking: bool, text: str) -> str:
    sec = f"{ms / 1000:.1f}s"
    if verdict == "slow":
        return f"{sec} · 慢·慎用"
    if verdict == "empty":
        return f"{sec} · 空回·慎用"
    tags = [sec, PRICE_TEXT.get(price, "")]
    if thinking:
        tags.append("思考型")
    if price == "cheap" and verdict == "fast":
        tags[1] = "便宜好用"
    return " · ".join([t for t in tags if t])


# ---------- 主流程 ----------

def _candidates(prov: str, key: str, base: str, fallback: list) -> list:
    """内置清单里的先测（那是最可能真能聊的），再从账号 /models 里补几个没见过的。

    2026-12-01 实测教训：方舟的 /models 一次返回 48 个，里面混着别家托管模型和
    没给这个账号开通的型号；按名字瞎挑前 8 个，会把真正好用的角色模型挤出去。
    """
    bad = ("tts", "asr", "audio", "speech", "voice", "image", "video", "embedding",
           "vl", "vision", "realtime", "omni", "ocr", "rerank", "seedance", "seedream",
           "qwen-mt", "mt-lite", "mt-flash", "-mt-", "legal", "translation", "minimax",
           "math", "coder-vl")
    known = [str(m) for m in (fallback or [])]
    extra: list = []
    try:
        r = httpx.get(base + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
        if r.status_code < 400:
            for x in (r.json().get("data") or []):
                mid = str((x or {}).get("id") or "").strip()
                low = mid.lower()
                if not mid or any(b in low for b in bad) or mid in known:
                    continue
                # 方舟会把别家的模型也列出来（glm-… / deepseek-… 前缀），跳过
                if prov == "ark" and low.startswith(("glm-", "deepseek-", "qwen-", "kimi-")):
                    continue
                extra.append(mid)
    except Exception:
        pass
    ids = known + extra
    ids = list(dict.fromkeys(ids))
    # 内置的先留下，extra 只补到上限
    if len(ids) > MAX_CANDIDATES:
        ids = ids[:max(len(known), 1)] if len(known) >= MAX_CANDIDATES else ids[:MAX_CANDIDATES]
    return ids


def run(prov: str, key: str, base: str, fallback: list | None = None) -> dict:
    """体检一家。同步执行，通常 10–40 秒；调用方负责放到后台线程。"""
    with _lock:
        if _running.get(prov):
            return {"ok": False, "message": "这家正在体检"}
        _running[prov] = True
    t_all = time.time()
    try:
        base = (base or "").rstrip("/")
        if not key or not base:
            return {"ok": False, "message": "没有 key 或接口地址"}
        cands = _candidates(prov, key, base, fallback or [])
        pings = []
        with ThreadPoolExecutor(max_workers=4) as ex:
            for rec in ex.map(lambda m: _ping(prov, key, base, m), cands):
                pings.append(rec)
        alive, dead = [], []
        for p in pings:
            if p.get("ok"):
                alive.append(p["model"])
            elif str(p.get("status")) == "429":
                # 限流不是"不能用"，标出来让用户过会儿再测，别直接判死
                dead.append({"model": p["model"], "status": 429, "ms": p["ms"],
                             "err": "被限流，稍后重新体检"})
            else:
                dead.append({"model": p["model"], "status": p["status"], "ms": p["ms"], "err": p.get("err", "")})

        results = []
        # 便宜/常用优先做短答，最多 MAX_ANSWER 个
        to_answer = sorted(alive, key=lambda m: (0 if any(t in m.lower() for t in ("flash", "mini", "lite", "turbo", "air", "character")) else 1, len(m)))[:MAX_ANSWER]
        with ThreadPoolExecutor(max_workers=3) as ex:
            for rec in ex.map(lambda m: _answer(prov, key, base, m), to_answer):
                if not rec.get("ok"):
                    dead.append({"model": rec["model"], "status": "ANSWER_ERR", "ms": rec["ms"], "err": rec.get("err", "")})
                    continue
                text = rec.get("text") or ""
                ms = rec.get("ms") or 0
                price = _price(rec["model"], rec.get("usage") or {})
                det = (rec.get("usage") or {}).get("completion_tokens_details") or {}
                reas = int(det.get("reasoning_tokens") or 0)
                comp = int((rec.get("usage") or {}).get("completion_tokens") or 0)
                thinking = reas > 0 and reas >= comp * 0.5
                if not text:
                    verdict = "empty"
                elif ms > SLOW_MS:
                    verdict = "slow"
                elif ms > FAST_MS:
                    verdict = "normal"
                else:
                    verdict = "fast"
                results.append({"model": rec["model"], "ok": True, "ms": ms,
                                "price": price, "verdict": verdict, "thinking": thinking,
                                "badge": _badge(verdict, ms, price, thinking, text),
                                "sample": text[:24], "usage": rec.get("usage") or {}})
        # 仅 ping 通、没排上短答的，按 ping 延迟粗判
        answered = {r["model"] for r in results}
        for m in alive:
            if m in answered:
                continue
            p = next((x for x in pings if x["model"] == m), {})
            ms = int(p.get("ms") or 0)
            verdict = "slow" if ms > SLOW_MS else ("normal" if ms > FAST_MS else "fast")
            results.append({"model": m, "ok": True, "ms": ms, "price": "mid", "verdict": verdict,
                            "thinking": False, "badge": f"≈{ms / 1000:.1f}s（仅 ping）", "sample": "",
                            "usage": {}})

        # 用户口径：思考超过 10 秒的直接不进可选列表，记到"已隐藏"里
        slow = [r for r in results if r["verdict"] == "slow"]
        results = [r for r in results if r["verdict"] != "slow"]
        for h in slow:
            dead.append({"model": h["model"], "status": "SLOW", "ms": h["ms"],
                         "err": f"耗时 {h['ms'] / 1000:.1f}s，超过 10s 阈值，已隐藏"})

        order = {"fast": 0, "normal": 1, "slow": 2, "empty": 3}
        results.sort(key=lambda r: (order.get(r["verdict"], 9), 0 if r["price"] == "cheap" else 1, r["ms"]))
        data = {"ok": True, "provider": prov, "ts": time.time(), "base_url": base,
                "models": results, "excluded": dead, "spent_ms": int((time.time() - t_all) * 1000),
                "candidates": len(cands), "alive": len(alive)}
        _save(prov, data)
        return data
    except Exception as e:
        return {"ok": False, "message": f"{type(e).__name__}: {str(e)[:100]}"}
    finally:
        with _lock:
            _running[prov] = False


def run_async(prov: str, key: str, base: str, fallback: list | None = None) -> None:
    def _go():
        try:
            run(prov, key, base, fallback)
        except Exception:
            pass
    threading.Thread(target=_go, daemon=True, name=f"fitness-{prov}").start()

