"""按 token 的实际用量计费 + 充值提醒（2026-11-19 用户定）。

为什么不用「轮次」当钱：quota.py 的 100 轮/天是产品额度，不是 API 成本。
同一句话用 Character 和用 Pro，差十几倍；不按 token 记，就不知道该什么时候提醒充值。

价格来源：火山方舟「模型价格」页（2026-11-18 更新）与 DeepSeek 官方定价页。
单位统一为 **元 / 百万 token**。DeepSeek 官方以美元计价，这里按 1 USD ≈ 7.2 CNY 折算，
且分高峰/空闲两档；如平台调价，改 PRICES 或用设置项 billing.prices 覆盖即可。
"""
from __future__ import annotations
from .safe import log_exc as _log_exc  # 静默异常留痕

import datetime
import json
import threading

from .. import settings_store

_lock = threading.RLock()

# model id -> (输入, 缓存命中, 输出)，单位：元/百万 token
PRICES: dict[str, tuple[float, float, float]] = {
    # 火山方舟（常规在线推理，元/百万 token）
    "doubao-seed-2-1-lite-260915": (0.80, 0.16, 2.70),
    "doubao-seed-2-1-pro-260915": (6.00, 1.20, 30.00),
    "doubao-seed-character-260628": (0.80, 0.16, 2.00),
    "doubao-seed-evolving": (0.80, 0.16, 2.00),
    "doubao-seed-2-1-pro-260628": (6.00, 1.20, 30.00),
    "doubao-seed-2-1-turbo-260628": (1.60, 0.32, 5.40),
    "doubao-seed-2-0-lite-260428LTS": (0.80, 0.16, 2.00),
    "doubao-seed-2-0-mini-260428LTS": (0.40, 0.08, 1.20),
    # DeepSeek 官方 2026 定价：空闲档（峰时翻倍），美元×7.2 折人民币
    # deepseek-flash: 入$0.15/缓存$0.003/出$0.6；deepseek-v4-pro: 入$0.66/缓存$0.022/出$1.98
    "deepseek-flash": (1.08, 0.02, 4.32),
    "deepseek-v4-pro": (4.75, 0.16, 14.26),
    "deepseek-chat": (1.08, 0.02, 4.32),       # 旧名已停用，仍按同档兜底
    "deepseek-reasoner": (4.75, 0.16, 14.26),
}

# DeepSeek 高峰价（官方：峰时是空闲的 2 倍，美元×7.2 折人民币）
# 高峰时段 = UTC 01:00-04:00 与 06:00-10:00 的工作日 = 北京时间 09:00-12:00、14:00-18:00。
# 官方还排除中国法定节假日；这里不维护节假日历，节假日按工作日高峰算（会略微高估，偏保守）。
PRICES_PEAK: dict[str, tuple[float, float, float]] = {
    "deepseek-flash": (2.16, 0.04, 8.64),
    "deepseek-v4-pro": (9.50, 0.32, 28.51),
    "deepseek-chat": (2.16, 0.04, 8.64),
    "deepseek-reasoner": (9.50, 0.32, 28.51),
}

DEFAULT_BUDGET = 10.0        # 元/天
DEFAULT_REMIND_RATIO = 0.8   # 到 80% 提醒一次


def _today() -> str:
    return datetime.date.today().isoformat()


def _day_key(day: str | None = None) -> str:
    return "billing.day." + (day or _today())


def _load(day: str | None = None) -> dict:
    try:
        raw = settings_store.get(_day_key(day), "")
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}
    base = {"in": 0, "cache": 0, "out": 0, "cost": 0.0, "calls": 0}
    base.update(data or {})
    return base


def _save(data: dict, day: str | None = None) -> None:
    settings_store.set(_day_key(day), json.dumps(data, ensure_ascii=False))


def is_peak_hour(at: datetime.datetime | None = None) -> bool:
    """DeepSeek 高峰时段：UTC 01-04 / 06-10 的工作日（北京时间 09-12 / 14-18）。"""
    t = at or datetime.datetime.now()
    # naive datetime 按本机本地时区解释后再转 UTC；旧代码直接把本地钟面当 UTC，
    # 在北京时间会把高峰/空闲整体错 8 小时（10:00 误判空闲、06:00 误判高峰）。
    u = t.astimezone(datetime.timezone.utc) if t.tzinfo else t.astimezone().astimezone(datetime.timezone.utc)
    if u.weekday() >= 5:          # 周六日全天空闲
        return False
    h = u.hour + u.minute / 60.0
    return (1 <= h < 4) or (6 <= h < 10)


def price_of(model: str, at: datetime.datetime | None = None) -> tuple[float, float, float]:
    """取模型单价。DeepSeek 按高峰/空闲分档；设置项 billing.prices 可覆盖。"""
    try:
        override = json.loads(settings_store.get("billing.prices", "{}") or "{}")
        if model in override:
            p = override[model]
            return float(p[0]), float(p[1]), float(p[2])
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('billing.py.L65', _exc)
    # 自动抓来的官方价优先（用户选了价格也自动更新）
    try:
        from . import autocatalog
        live = autocatalog.cached_price(model)
        if live and all(k in live for k in ("in", "cache", "out")):
            base = (float(live["in"]), float(live["cache"]), float(live["out"]))
            if model in PRICES_PEAK and is_peak_hour(at):
                return (base[0] * 2, base[1] * 2, base[2] * 2)
            return base
    except Exception:
        pass
    if model in PRICES_PEAK and is_peak_hour(at):
        return PRICES_PEAK[model]
    return PRICES.get(model, (1.0, 0.2, 3.0))


def record(model: str, usage: dict | None) -> float:
    """记一笔用量，返回本次费用（元）。usage 是 OpenAI 兼容的 response.usage。"""
    if not usage:
        return 0.0
    try:
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        detail = usage.get("prompt_tokens_details") or {}
        cached = int(detail.get("cached_tokens") or 0) if isinstance(detail, dict) else 0
        # 部分平台把缓存命中放在总输入里；没分出来就当未命中（保守，多算）
        cached = min(cached, prompt)
        fresh = prompt - cached
        pin, pcache, pout = price_of(model, datetime.datetime.now())
        cost = (fresh * pin + cached * pcache + completion * pout) / 1_000_000.0
        with _lock:
            data = _load()
            data["in"] += fresh
            data["cache"] += cached
            data["out"] += completion
            data["cost"] = round(float(data["cost"]) + cost, 6)
            data["calls"] += 1
            _save(data)
        return cost
    except Exception:
        return 0.0


def budget() -> float:
    try:
        return max(0.01, float(settings_store.get("billing.daily_budget", DEFAULT_BUDGET)))
    except Exception:
        return DEFAULT_BUDGET


def today() -> dict:
    data = _load()
    data["budget"] = budget()
    data["ratio"] = round(data["cost"] / data["budget"], 4) if data["budget"] else 0.0
    data["date"] = _today()
    return data


def totals() -> dict:
    """历史总花费：把每天 billing.day.* 的记录累加。返回元、调用次数、天数。"""
    cost = 0.0
    calls = 0
    days = 0
    first = ""
    try:
        # 直接查库：billing.day.* 不在设置 schema 里，settings_store.load() 会把它们过滤掉
        # 多角色：花费账在全局根库（settings_store.set 分流到根库），这里也要读根库
        from .. import db
        rows = db.get_root_conn().execute(
            "SELECT key, value FROM settings WHERE key LIKE 'billing.day.%'"
        ).fetchall()
        for k, v in [(r["key"], r["value"]) for r in rows]:
            try:
                d = json.loads(v) if isinstance(v, str) else v
            except Exception:
                continue
            if not isinstance(d, dict):
                continue
            days += 1
            calls += int(d.get("calls") or 0)
            cost += float(d.get("cost") or 0.0)
            day = k[len("billing.day."):]
            if not first or day < first:
                first = day
    except Exception as _exc:
        _log_exc('billing.totals', _exc)
    return {"cost": round(cost, 4), "calls": calls, "days": days, "since": first}


def take_warning() -> str | None:
    """跨过提醒线时返回一次提醒文案；同一档当天只提醒一次。已跨线但不重复。"""
    try:
        b = budget()
        ratio = float(settings_store.get("billing.remind_ratio", DEFAULT_REMIND_RATIO))
        data = _load()
        cost = float(data.get("cost") or 0.0)
        if cost < b * ratio:
            return None
        # 95% 单独一档；80% 报过之后不再报。
        # K630：一次从 0 跳到 96% 时，旧循环先报 95% 再在下一次报 80%，
        # 顺序反了还连报两条。现在只报已跨过的最高档，并把同批低档一并标记为已报。
        tiers = sorted({float(ratio), 0.95})
        crossed = [step for step in tiers if cost >= b * step]
        if not crossed:
            return None

        def _wkey(step: float) -> str:
            return f"billing.warned.{_today()}.{step}"

        highest = max(crossed)
        if settings_store.get(_wkey(highest), "") == "1":
            for step in crossed:
                settings_store.set(_wkey(step), "1")
            return None
        for step in crossed:
            settings_store.set(_wkey(step), "1")
        return (
            f"今天的模型费用已经用了 {cost:.2f} 元（预算 {b:.0f} 元，"
            f"{int(cost / b * 100)}%）。要不要趁现在充一下？"
            if highest < 1 else
            f"今天的模型费用已经到 {cost:.2f} 元，预算 {b:.0f} 元基本用完了。"
            "再聊下去可能会因为欠费断掉，建议先充值。"
        )
    except Exception:
        return None


def warning_payload() -> dict | None:
    text = take_warning()
    if not text:
        return None
    return {
        "type": "system_warning",
        "level": "medium",
        "content": text,
        "help_channels": [],
    }
