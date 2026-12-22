"""目录自动更新（2026-12-01 用户拍板）：音色库、价格定时联网抓官方页更新。

三类数据，自动化程度不同（已跟用户说明）：
- 模型列表：走各家 GET /models（接通 key 后现拉），不在这里。
- 音色库：豆包官方页 docs.volcengine.com 普通 HTTP 就能拿到完整表格 → 每周抓。
  百炼官方页能拿到部分音色参数 → 尽力抓，抓不全就保留内置。
- 价格：官方没有价格 API，只能抓文档页数字。DeepSeek 页有美元价，
  按 1 USD≈7.2 CNY 折算；抓不到/解析异常就保留内置价，绝不用错数字覆盖。

所有抓来的数据存设置表（catalog.*），带抓取时间和来源；失败不影响使用。
"""
from __future__ import annotations

import json
import re
import threading
import time

from .safe import log_exc as _log_exc, log_info as _log_info

from .. import settings_store

INTERVAL = 7 * 24 * 3600     # 每 7 天更新一次
START_DELAY = 15             # 启动后先等 15 秒，不拖慢开机
STOP = threading.Event()
_thread: threading.Thread | None = None

URLS = {
    "doubao_voices": "https://docs.volcengine.com/docs/6561/1257544",
    "bailian_voices": "https://help.aliyun.com/zh/model-studio/cosyvoice-voice-list",
    "deepseek_price": "https://api-docs.deepseek.com/quick_start/pricing",
}
USD_CNY = 7.2


def _get(url: str, timeout: float = 25) -> str:
    import httpx
    r = httpx.get(url, timeout=timeout, follow_redirects=True,
                  headers={"User-Agent": "Mozilla/5.0 DeskPetCatalog/2.1"})
    r.raise_for_status()
    return r.text


def parse_doubao_voices(html: str) -> dict:
    """解析豆包音色表。官方页把表格渲染成 <div class="ace-line"> 行，
    每行纯文本；voice_type ID 的前一行就是音色中文名。"""
    import html as _html
    parts = re.split(r'<div class="ace-line[^>]*>', html)
    texts = []
    for part in parts[1:]:
        seg = part.split("</div>")[0]
        t = _html.unescape(re.sub(r"<[^>]+>", "", seg))
        texts.append(t.replace("\u200b", "").strip())
    out: dict[str, str] = {}
    for i, line in enumerate(texts):
        if not re.fullmatch(r"[a-zA-Z_0-9\-]+_bigtts", line) or not line.startswith("zh_"):
            continue
        name = ""
        for j in range(i - 1, max(-1, i - 6), -1):
            c = texts[j]
            if not c or c in ("场景", "音色名称", "voice_type", "语种/方言", "支持能力", "特殊标签"):
                continue
            if "bigtts" in c or len(c) > 30 or re.fullmatch(r"[a-z_\-0-9]+", c):
                continue
            if re.search(r"[\u4e00-\u9fff]", c) or re.search(r"\b\d\.0\b", c):
                name = c
                break
        if line not in out or (name and not out[line]):
            out[line] = name or line
    return out


def parse_bailian_voices(html: str) -> dict:
    """百炼音色：从页面里抓 voice 参数 + 相邻中文名。抓不全不报错。"""
    txt = html.replace("\u200b", "")
    out: dict[str, str] = {}
    # K630：音色 ID 带点号/连字符（如 longanhuan_v3.1），原正则把点号截断成 longanhuan_v3。
    for m in re.finditer(r"voice\s*参数[:：]\s*`?([a-zA-Z][a-zA-Z0-9_.\-]*)`?", txt):
        vid = m.group(1).strip(".-")
        if not vid or len(vid) > 40:
            continue
        seg = txt[max(0, m.start() - 240):m.start()]
        nm = re.findall(r"名称[:：]\s*([^\n\r`]{1,24})", seg)
        out[vid] = (nm[-1].strip() if nm else vid)
    return out


def parse_deepseek_price(html: str) -> dict:
    """抓 DeepSeek 空闲档美元价（入/缓存/出），失败返回空。不做高峰价（另有一份内置表）。"""
    txt = re.sub(r"<[^>]+>", " ", html)
    txt = txt.replace("&nbsp;", " ")
    # 官方定价页里 deepseek-flash / deepseek-v4-pro 附近的 $0.15 / $0.003 / $0.6
    out = {}
    i = txt.find("deepseek-flash")
    if i < 0:
        return out
    seg = txt[i:i + 1600]
    prices = re.findall(r"\$\s*([0-9]+(?:\.[0-9]+)?)", seg)
    nums = [float(x) for x in prices[:12]]
    if len(nums) < 10:
        return out
    # 表格每行两个值：[flash空闲, pro空闲, flash高峰, pro高峰] × 缓存/入/出
    # 实测顺序：0.003 0.022 0.006 0.044 | 0.15 0.66 0.3 1.32 | 0.6 1.98 1.2 3.96
    for idx, model in ((0, "deepseek-flash"), (1, "deepseek-v4-pro")):
        cache_hit, cache_miss, output = nums[idx], nums[4 + idx], nums[8 + idx]
        out[model] = {
            "in": round(cache_miss * USD_CNY, 3),
            "cache": round(cache_hit * USD_CNY, 3),
            "out": round(output * USD_CNY, 3),
        }
    return out


def _stamp(ok: bool, detail: str = "") -> None:
    # K630：补上 ts，refresh() 才能按 7 天周期跳过；之前只写可读时间 at，
    # refresh 永远读到 ts=0，重启就重新联网抓。
    settings_store.set("catalog.updated", json.dumps({
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": time.time(),
        "ok": ok, "detail": detail[:160],
    }, ensure_ascii=False))


def refresh(force: bool = False) -> dict:
    """抓一次。返回各源结果。失败保留旧数据。"""
    if not force:
        try:
            last = json.loads(settings_store.get("catalog.updated", "{}") or "{}")
            ts = last.get("ts") or 0
            if not ts:
                # 兼容旧数据：之前只有 catalog.updated_ts
                ts = settings_store.get("catalog.updated_ts", 0) or 0
            # 上次全失败（ok=False）不进入 7 天跳过，允许下次（重启/定时）重试
            if last.get("ok") is not False and time.time() - float(ts) < INTERVAL:
                return {"skipped": True}
        except Exception:
            pass
    result: dict = {}
    # 音色：豆包
    try:
        voices = parse_doubao_voices(_get(URLS["doubao_voices"]))
        if len(voices) < 50:       # 官方页首次可能给未渲染的空壳，重试一次
            time.sleep(1)
            voices = parse_doubao_voices(_get(URLS["doubao_voices"]))
        if len(voices) >= 50:      # 明显解析失败就不覆盖
            settings_store.set("catalog.voices.doubao", json.dumps(voices, ensure_ascii=False))
            result["doubao_voices"] = len(voices)
        else:
            result["doubao_voices"] = "解析异常，保留旧数据"
    except Exception as e:
        result["doubao_voices"] = "抓取失败：" + type(e).__name__
    # 音色：百炼
    try:
        voices = parse_bailian_voices(_get(URLS["bailian_voices"]))
        if voices:
            settings_store.set("catalog.voices.bailian", json.dumps(voices, ensure_ascii=False))
            result["bailian_voices"] = len(voices)
        else:
            result["bailian_voices"] = "没解析到"
    except Exception as e:
        result["bailian_voices"] = "抓取失败：" + type(e).__name__
    # 价格：DeepSeek
    try:
        prices = parse_deepseek_price(_get(URLS["deepseek_price"]))
        if prices:
            settings_store.set("catalog.prices.deepseek", json.dumps(prices, ensure_ascii=False))
            result["deepseek_price"] = prices
        else:
            result["deepseek_price"] = "没解析到，保留旧数据"
    except Exception as e:
        result["deepseek_price"] = "抓取失败：" + type(e).__name__
    all_ok = all(
        isinstance(v, (int, dict)) and not isinstance(v, bool) for v in result.values()
    )
    _stamp(all_ok, json.dumps(result, ensure_ascii=False)[:160])
    settings_store.set("catalog.updated_ts", str(time.time()))
    _log_info("autocatalog.refresh", **result)
    return result


def cached_voices(provider: str, fallback: dict) -> dict:
    """读抓来的音色表；没有/坏了就用内置。"""
    try:
        raw = settings_store.get("catalog.voices." + provider, "") or ""
        v = json.loads(raw) if raw else {}
        return dict(v) if isinstance(v, dict) and v else dict(fallback)
    except Exception:
        return dict(fallback)


def cached_price(model: str) -> dict | None:
    """读抓来的 DeepSeek 价；没有就用内置。"""
    if not model.startswith("deepseek"):
        return None
    try:
        raw = settings_store.get("catalog.prices.deepseek", "") or ""
        v = json.loads(raw) if raw else {}
        return v.get(model)
    except Exception:
        return None


def status() -> dict:
    try:
        d = json.loads(settings_store.get("catalog.updated", "{}") or "{}")
    except Exception:
        d = {}
    d.setdefault("at", "还没抓过")
    return d


def _loop() -> None:
    if STOP.wait(START_DELAY):
        return
    while not STOP.is_set():
        try:
            refresh()
        except Exception as e:
            _log_exc("autocatalog.loop", e)
        if STOP.wait(INTERVAL):
            return


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    STOP.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="deskpet-catalog")
    _thread.start()


def stop() -> None:
    STOP.set()
