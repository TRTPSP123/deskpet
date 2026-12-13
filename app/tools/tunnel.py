"""手机端访问地址：从 cpolar 日志里捞当前那条隧道。

免费版 cpolar 每次重连都会换域名，用户存的书签必然失效。
与其让人一遍遍问"地址又变了"，不如在设置里直接显示当前能用哪个。
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

# 2026-11-20 修：免费版 cpolar 换成了 `xxxx.r21.vip.cpolar.cn`（还有 .top 的老格式），
# 原来的正则只认 `https://xxxx.rN.cpolar.top`，于是一直"取不到地址"。
# 现在按"主机名以 cpolar.top/.cn 或 trycloudflare.com 结尾"来认，路径参数不吃进去。
_HOSTS = r"(?:[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.cpolar\.(?:top|cn)|[a-z0-9-]+\.trycloudflare\.com)"
_URL = re.compile(r"Tunnel established at (https://" + _HOSTS + r")(?=[/\s\"']|$)")
# 新版客户端把地址塞在 JSON 里：{"Type":"StartProxy","Payload":{"Url":"xxx.cpolar.cn"}}
_JSON_URL = re.compile(r'"Url"\s*:\s*"(?:https?://)?(' + _HOSTS + r')"')
# 有的版本打的是 "Forwarding  https://xxx -> localhost:8600"
_FWD = re.compile(r"Forwarding\s+(https://" + _HOSTS + r")")

# 2026-12-07：这个函数原来每次都把 cpolar 日志从头扫一遍（几十 MB），
# 实测 91ms。而它挂在 /api/health（外壳每 25 秒探一次）和 /api/settings 上，
# 等于白烧 CPU。现在只读文件尾部 + 短记忆，隧道换地址最多晚几秒看见。
# 2026-12-09 修：只读尾部 256KB 会把早上建立、之后一直刷 ping 的隧道地址漏掉。
# 现改成从文件尾往前按块找，最多翻 32MB；找到就停，并把空结果缓存缩短到 2 秒。
_TAIL_BYTES = 256 * 1024
_MAX_SCAN_BYTES = 32 * 1024 * 1024
_CACHE_TTL_URL = 30.0
_CACHE_TTL_EMPTY = 2.0
_cache = {"at": 0.0, "url": ""}


def current_url(fresh: bool = False) -> str:
    """返回当前 http(s) 隧道地址；没有就返回空串。

    fresh=True 时跳过缓存，供配对页「重新检测隧道」按钮使用。
    2026-12-09：fresh 时再探一次公网 /api/health，日志里翻到的旧地址如果已经
    打不开（cpolar 断了/换了新地址），就返回空，避免配对页拿死链继续生成二维码。
    """
    now = time.monotonic()
    if not fresh and _cache["at"]:
        ttl = _CACHE_TTL_URL if _cache["url"] else _CACHE_TTL_EMPTY
        if (now - _cache["at"]) < ttl:
            return _cache["url"]
    url = _scan_logs()
    if fresh and url and not _probe_alive(url):
        url = ""
    _cache["at"] = now
    _cache["url"] = url
    return url


def _probe_alive(url: str, timeout: float = 3.0) -> bool:
    """公网地址真能打到本机 /api/health 才算“隧道还活着”。"""
    import urllib.request as _ur

    try:
        req = _ur.Request(url.rstrip("/") + "/api/health", headers={"User-Agent": "DeskPet/2.1.13"})
        with _ur.urlopen(req, timeout=timeout) as r:
            return int(getattr(r, "status", 0) or 0) == 200
    except Exception:
        return False


def _chunks_back(f, limit: int = _TAIL_BYTES, max_bytes: int = _MAX_SCAN_BYTES):
    """从文件尾往前按块读；旧 chunk 后读，调用方拿到的是由新到旧的顺序。"""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    scanned = 0
    end = size
    while end > 0 and scanned < max_bytes:
        start = max(0, end - limit)
        f.seek(start)
        data = f.read(end - start)
        if not data:
            break
        yield data.decode("utf-8", "ignore")
        scanned += end - start
        end = start


def _scan_logs() -> str:
    base = Path(os.environ.get("USERPROFILE") or Path.home()) / ".cpolar" / "logs"
    if not base.exists():
        return _from_api()
    try:
        files = sorted(base.glob("cpolar_service.log*"), key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:
        return _from_api()
    for f in files[:3]:
        try:
            with f.open("rb") as fh:
                for text in _chunks_back(fh):
                    hits = []
                    for line in text.splitlines():
                        for rx in (_URL, _FWD, _JSON_URL):
                            m = rx.search(line)
                            if m:
                                got = m.group(1)
                                hits.append(got if got.startswith("http") else "https://" + got)
                                break
                    # 从新到旧扫；这一块里最后一条就是目前最近建立的隧道
                    if hits:
                        return hits[-1]
        except Exception:
            continue
    return _from_api()


def _api_alive(port: int = 9200, timeout: float = 0.15) -> bool:
    """先探一下端口。没装/没开 cpolar 的用户不该为了一次设置页白等两秒。"""
    import socket

    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _from_api() -> str:
    """日志里翻不到就问本地 API（cpolar 客户端默认 9200）。取不到就返回空。

    2026-12-07：这里原来用 httpx，实测 import 一次就要 977ms；
    而只要用户没装 cpolar，每次设置页首屏都要白等这一下。
    换成标准库 urllib（本来就在内存里），代价几乎为零。
    """
    if not _api_alive():
        return ""
    try:
        import json as _json
        import urllib.request as _ur

        with _ur.urlopen("http://127.0.0.1:9200/api/tunnels", timeout=0.8) as r:
            raw = r.read().decode("utf-8", "ignore")
        if not raw.strip():
            return ""
        data = _json.loads(raw)
        items = data if isinstance(data, list) else (data.get("tunnels") or [])
        for it in items:
            url = str((it or {}).get("public_url") or (it or {}).get("url") or "")
            m = re.search(r"https?://" + _HOSTS, url)
            if m:
                return m.group(0)
    except Exception:
        return ""
    return ""
