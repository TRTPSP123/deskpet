"""天气能力（V2 最简版）：用户手动设城市 + Open-Meteo 免费接口，无需 API Key。

设计约束（见工程实施 21.2）：
- 不定位、不读 IP，只用用户自己填的城市；
- 功能受 feature_toggles 的 `weather` 开关控制，默认关；
- 结果缓存 30 分钟，失败静默降级（不注入、不报错、不影响对话）；
- 只把「一句话天气」交给模型转述，不把 JSON 塞进上下文。

接口：
    weather.get_current() -> dict | None     结构化结果
    weather.weather_line() -> str           给 prompt 的一行摘要（失败返回 ""）
    weather.set_city(city) -> dict          设城市（会立即解析经纬度）
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

from ..config import config

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# WMO 天气代码 → 中文（够用即可，不求全）
WMO = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "阵雨", 81: "强阵雨", 82: "暴雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴伴冰雹",
}

_cache: dict = {"at": 0.0, "data": None, "fail_until": 0.0, "fails": 0, "warned": False}
_refreshing = {"on": False}
_cache_file: Path | None = None


def _cache_path() -> Path:
    global _cache_file
    if _cache_file is None:
        _cache_file = config.data_dir / "weather_cache.json"
    return _cache_file


def _ssl_ctx():
    """优先用 certifi 的 CA 包；打包环境里系统证书链常常取不到，会导致握手失败。"""
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _get_json(url: str, params: dict, timeout: int = 8) -> dict | None:
    q = urllib.parse.urlencode(params)
    full = f"{url}?{q}"
    try:
        req = urllib.request.Request(full, headers={"User-Agent": "DeskPet/2.0"})
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        # 2026-11-25：以前每 10 分钟重来一次、每次都打一行，日志里攒了 14 条握手超时。
        # 现在指数退避（5/10/20/40/60 分钟封顶），同一段失败只提醒一次。
        fails = int(_cache.get("fails") or 0) + 1
        _cache["fails"] = fails
        wait = min(3600, 300 * (2 ** (fails - 1)))
        _cache["fail_until"] = time.time() + wait
        if not _cache.get("warned"):
            _cache["warned"] = True
            print(f"[weather] 请求失败 {url} 参数={params} → {type(e).__name__}: {e}（{wait//60} 分钟后再试，期间不再重复提醒）", flush=True)
        return None


SUFFIXES = ("特别行政区", "自治区", "自治州", "地区", "省", "市", "县", "区", "盟", "旗")


def _strip_suffix(name: str) -> str:
    for suf in SUFFIXES:
        if name.endswith(suf) and len(name) > len(suf):
            return name[: -len(suf)]
    return name


DISTRICT_SUFFIXES = ("区", "县", "旗", "镇")


def name_candidates(city: str) -> list[str]:
    """把用户可能怎么写，拆成几个待查候选（保序、去重）。

    覆盖：
      合肥市            → [合肥市, 合肥]
      合肥市肥西县      → [合肥市肥西县, 合肥市, 合肥]    （县查不到就落到市）
      杭州市西湖区      → [杭州市西湖区, 杭州市, 杭州]
      西湖区            → []                                （只有区名判不出是哪个市，拒绝）

    故意不把「西湖区」去掉后缀当「西湖」去查——那会撞到重庆的西湖，
    查出来是另一个城市的天气，比查不到更糟。
    """
    raw = city.strip()
    if not raw:
        return []
    out: list[str] = []

    def push(x: str) -> None:
        x = x.strip()
        if x and x not in out:
            out.append(x)

    # 自治区 / 特别行政区名字本身也以「区」结尾，不能被下面按「区县」规则拒掉。
    _region_short = {
        "内蒙古自治区": "内蒙古", "广西壮族自治区": "广西", "西藏自治区": "西藏",
        "宁夏回族自治区": "宁夏", "新疆维吾尔自治区": "新疆",
        "香港特别行政区": "香港", "澳门特别行政区": "澳门",
    }
    if raw in _region_short:
        push(raw)
        push(_region_short[raw])
        return out
    # 自治区/特别行政区 + 下属市：不能被下面“区/县”规则误拒
    for full, _short in _region_short.items():
        if raw.startswith(full) and len(raw) > len(full):
            tail = raw[len(full):].strip()
            if tail and any(tail.endswith(x) for x in ("市", "州", "盟", "地区")):
                push(raw)
                push(tail)
                push(_strip_suffix(tail))
                return out
            if tail and any(tail.endswith(x) for x in DISTRICT_SUFFIXES):
                push(raw)
                push(tail)
                return out
    if raw.endswith(("自治区", "特别行政区")):
        push(raw)
        push(_strip_suffix(raw))
        return out

    is_district = any(raw.endswith(suf) for suf in DISTRICT_SUFFIXES) or any(
        suf in raw[1:] for suf in DISTRICT_SUFFIXES
    )

    if is_district:
        # 找市/州/盟做父级：有就只用父级兜底，没有就判不出、直接拒绝
        for suf in ("市", "州", "盟"):
            idx = raw.find(suf)
            if 0 < idx < len(raw) - 1:
                push(raw)
                head = raw[: idx + len(suf)]
                push(head)
                push(_strip_suffix(head))
                return out
        # 「西湖区」这种：只有区名，不猜
        return []

    push(raw)
    push(_strip_suffix(raw))
    return out


def geocode(city: str) -> dict | None:
    """地名 → 经纬度。逐个候选试，命中即返回；都失败返回 None。

    返回里 `matched` 是实际查到的地名，`downgraded` 表示用户填的比查到的更细
    （例如填「西湖区」实际按「杭州」查），前端可据此提示。
    """
    cands = name_candidates(city)
    if not cands:
        return None
    for cand in cands:
        d = _get_json(GEO_URL, {"name": cand, "count": 1, "language": "zh", "format": "json"})
        if not d or not d.get("results"):
            continue
        r = d["results"][0]
        label = r.get("name") or cand
        admin = r.get("admin1") or r.get("country") or ""
        return {
            "name": label,
            "admin": admin,
            "lat": r["latitude"],
            "lon": r["longitude"],
            "matched": cand,
            "downgraded": bool(_strip_suffix(city.strip()) not in (cand, label)),
        }
    return None


def get_city() -> str:
    """城市读取顺序：数据库 settings（用户在设置页填的）→ config.yaml。"""
    try:
        from .. import settings_store as _ss

        # 必须区分「从没设过」(None) 和「用户明确清空」("")；否则 config.yaml 里有城市时
        # 用户永远关不掉天气。
        val = _ss.get("weather_city", None)
        if val is not None:
            return str(val or "").strip()
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass
    return str(config.weather_city or "").strip()


def set_city_db(city: str) -> None:
    # 城市属于全局设置（多角色共用），走 settings_store 分流的根库
    from .. import settings_store as _ss

    _ss.set("weather_city", city or "")


def _fetch() -> dict | None:
    city = get_city()
    if not city:
        return None
    loc = geocode(city)
    if not loc:
        return None
    d = _get_json(
        FORECAST_URL,
        {
            "latitude": loc["lat"],
            "longitude": loc["lon"],
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "timezone": "auto",
        },
    )
    if not d or "current" not in d:
        return None
    c = d["current"]
    return {
        "city": loc["name"],
        "admin": loc["admin"],
        "temp": c.get("temperature_2m"),
        "feels": c.get("apparent_temperature"),
        "humidity": c.get("relative_humidity_2m"),
        "wind": c.get("wind_speed_10m"),
        "desc": WMO.get(int(c.get("weather_code", -1)), "未知"),
        "at": int(time.time()),
    }


def _cache_payload_ok(disk) -> bool:
    """磁盘缓存结构校验：缺字段/未来时间戳/非法数值一律不采用。"""
    if not isinstance(disk, dict):
        return False
    try:
        at = float(disk.get("at"))
        age = time.time() - at
    except Exception:
        return False
    if not (0.0 <= age < 7200):
        return False
    city, desc = disk.get("city"), disk.get("desc")
    if not isinstance(city, str) or not city.strip():
        return False
    if not isinstance(desc, str) or not desc.strip():
        return False
    for k, required in (("temp", True), ("feels", False), ("humidity", False), ("wind", False)):
        v = disk.get(k)
        if v is None:
            if required:
                return False
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        try:
            if v != v or abs(float(v)) == float("inf"):
                return False
        except Exception:
            return False
    return True


def _load_disk_cache() -> None:
    try:
        disk = json.loads(_cache_path().read_text(encoding="utf-8"))
        if _cache_payload_ok(disk):
            _cache["data"], _cache["at"] = disk, float(disk.get("at") or 0)
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass


def _refresh_async() -> None:
    """后台刷新，绝不让 HTTP 请求或对话去等网络。

    打包环境下首次握手可能十几秒，如果同步取，用户会以为软件卡死。
    """
    if _refreshing["on"]:
        return
    _refreshing["on"] = True

    def job() -> None:
        try:
            data = _fetch()
            if data:
                _cache["data"], _cache["at"] = data, time.time()
                _cache["fail_until"] = 0.0
                _cache["fails"] = 0
                _cache["warned"] = False
                try:
                    _cache_path().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                except Exception:  # 无害：读不到/写不进就用默认，下次再试
                    pass
            else:
                # 退避时间已在 _get_json 里按失败次数算好；这里兜一个下限，别立刻重试
                _cache["fail_until"] = max(float(_cache.get("fail_until") or 0), time.time() + 300)
        finally:
            _refreshing["on"] = False

    import threading

    threading.Thread(target=job, daemon=True, name="weather-refresh").start()


def get_current(force: bool = False) -> dict | None:
    """取当前天气：命中缓存立即返回；过期则触发后台刷新，本次仍返回旧值。

    第一次调用通常返回 None（天气还没拉到），下一条消息就带上了。
    宁可晚两句有天气，也不能让对话等 20 秒。
    """
    ttl = max(5, config.weather_cache_minutes) * 60
    now = time.time()
    if _cache["data"]:
        if force or (now - _cache["at"] >= ttl and now >= _cache["fail_until"]):
            _refresh_async()
        return _cache["data"]

    if _cache["at"] == 0.0:
        _load_disk_cache()
    if force or now >= _cache["fail_until"]:
        _refresh_async()
    return _cache["data"]


def weather_line() -> str:
    """给 system prompt 的一行天气。拿不到就返回空串（宁可不提，也不瞎编）。"""
    d = get_current()
    if not d:
        return ""
    parts = [f"{d['city']}现在{d['desc']}，{d['temp']}℃"]
    if d.get("feels") is not None and abs(float(d["feels"]) - float(d["temp"])) >= 2:
        parts.append(f"体感{d['feels']}℃")
    if d.get("humidity") is not None:
        parts.append(f"湿度{d['humidity']}%")
    if d.get("wind") is not None:
        parts.append(f"风速{d['wind']}km/h")
    return "，".join(parts)


def set_city(city: str) -> dict:
    """设城市（写进 settings 表）；能解析出经纬度才算成功。"""
    city = (city or "").strip()
    if not city:
        # 明确清空：落库空串，避免旧城市继续留在设置里；同时清掉内存缓存。
        try:
            set_city_db("")
        except Exception:
            config.weather_city = ""
        _cache["data"], _cache["at"] = None, 0.0
        _cache["fail_until"] = 0.0
        _cache["fails"] = 0
        _cache["warned"] = False
        return {"ok": True, "city": "", "resolved": None}
    # 先解析校验，再落库：填错城市不能把原来能用的城市覆盖掉，也不能清掉已有缓存。
    loc = geocode(city)
    if not loc:
        return {"ok": False, "city": city, "resolved": None, "error": "没找到这个城市，换个写法试试"}
    try:
        set_city_db(city)
    except Exception:
        config.weather_city = city
    _cache["data"], _cache["at"] = None, 0.0
    _cache["fail_until"] = 0.0
    _cache["fails"] = 0
    _cache["warned"] = False
    get_current()  # 触发一次后台刷新
    return {"ok": True, "city": city, "resolved": loc}
