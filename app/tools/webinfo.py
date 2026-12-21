"""外部信息查询（V2 最简版）：豆瓣影视 / 微信读书 / 微博热搜。

三个源都是公开网页接口，用一个正常的 User-Agent + 合适的 Referer 就能取到，
**不需要 Key、不需要登录**。2026-11-17 实测可用（见 21.9）。

设计约束：
- 只在用户确实问到时才查，不做后台轮询；
- 结果注入 system prompt 的「刚查到的资料」段落，让模型用自己的话转述，不直接甩 JSON；
- 10 分钟缓存，失败静默（宁可不提，也不编）；
- 单次请求超时 4 秒，绝不把对话拖住。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import html as _html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

_CACHE: dict[str, tuple[float, object]] = {}
TTL = 600          # 结果缓存 10 分钟
_MIN_INTERVAL = 1.5  # 同一进程内两次请求的最小间隔，别把对方打急了
_last_call = 0.0
_bans: dict[str, float] = {}   # 按域名分别冷静：豆瓣被封不该连累微博


def _get(url: str, referer: str = "", timeout: int = 4) -> dict | None:
    key = url
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < TTL:
        return hit[1]  # type: ignore[return-value]
    global _last_call
    host = url.split("/")[2]
    now0 = time.time()
    if now0 < _bans.get(host, 0.0):
        return None                      # 这个站刚被封过，别硬撞
    wait = _MIN_INTERVAL - (now0 - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()

    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if referer:
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        _CACHE[key] = (now, data)
        return data
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _bans[host] = time.time() + 900   # 这个站先安静 15 分钟
            print(f"[webinfo] {url.split('?')[0]} 返回 {e.code}，暂停查询 15 分钟", flush=True)
        return None
    except Exception:
        return None


def _get_text(url: str, referer: str = "", timeout: int = 6) -> str | None:
    """抓 HTML（必应结果页用），同样带缓存、节流与按域名封禁。"""
    global _last_call
    host = url.split("/")[2]
    now0 = time.time()
    if now0 < _bans.get(host, 0.0):
        return None
    key = "html::" + url
    hit = _CACHE.get(key)
    if hit and now0 - hit[0] < TTL:
        return hit[1]  # type: ignore[return-value]
    wait = _MIN_INTERVAL - (now0 - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            html = r.read().decode("utf-8", "ignore")
        _CACHE[key] = (now0, html)
        return html
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _bans[host] = time.time() + 900
            print(f"[webinfo] {host} 返回 {e.code}，暂停 15 分钟", flush=True)
        return None
    except Exception:
        return None


# ---------- 浏览器通道：借用户自己机器上的 Chromium 内核浏览器抓取 ----------
# 2026-11-07：以前只认两个写死的路径，装在 D 盘、只给自己装的 Chrome、用 360/QQ 的人一律"没有浏览器"。
# 现在三层：用户指定 → 常见路径（含 %LOCALAPPDATA% 的按用户安装）→ 注册表 App Paths。
BROWSER_CANDIDATES = (
    # Edge：系统自带，绝大多数 Windows 都有
    "%ProgramFiles(x86)%/Microsoft/Edge/Application/msedge.exe",
    "%ProgramFiles%/Microsoft/Edge/Application/msedge.exe",
    "%LOCALAPPDATA%/Microsoft/Edge/Application/msedge.exe",
    # Chrome：机器级安装 + 只给自己装的
    "%ProgramFiles%/Google/Chrome/Application/chrome.exe",
    "%ProgramFiles(x86)%/Google/Chrome/Application/chrome.exe",
    "%LOCALAPPDATA%/Google/Chrome/Application/chrome.exe",
    # 其他 Chromium 内核：装机量小，但确实有人只用这些
    "%LOCALAPPDATA%/Chromium/Application/chrome.exe",
    "%ProgramFiles%/Chromium/Application/chrome.exe",
    "%ProgramFiles%/BraveSoftware/Brave-Browser/Application/brave.exe",
    "%LOCALAPPDATA%/BraveSoftware/Brave-Browser/Application/brave.exe",
)

# 注册表里能认的程序名（App Paths 下就这几个键名）
_BROWSER_REG_NAMES = (
    "chrome.exe", "msedge.exe", "brave.exe", "chromium.exe",
    "360chrome.exe", "360ChromeX.exe", "QQBrowser.exe",
)


def _expand(raw: str) -> str:
    p = os.path.expandvars(raw).replace("/", os.sep)
    return "" if "%" in p else p


def _browser_from_registry() -> str:
    """Windows 按 App Paths 找：装在自定义目录也能找着，比硬编码路径可靠。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    subs = (r"Software\Microsoft\Windows\CurrentVersion\App Paths",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths")
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in subs:
            for name in _BROWSER_REG_NAMES:
                try:
                    with winreg.OpenKey(root, sub + "\\" + name) as k:
                        p = str(winreg.QueryValue(k, None) or "").strip().strip('"')
                    if p and os.path.exists(p):
                        return p
                except Exception:
                    continue
    return ""


def _setting(key: str, default):
    try:
        from .. import settings_store
        return settings_store.get(key, default)
    except Exception:
        return default


# 浏览器通道健康度：连坏 3 次就先停一天，别每次都白等 1.7 秒（2026-11-18）
_BROWSER_FAIL = {"streak": 0, "disabled_until": 0.0}


def browser_health() -> str:
    if str(_setting("search.browser_mode", "ondemand")) == "off":
        return "已关闭（设置里选了「不用浏览器」）"
    if _BROWSER_FAIL["disabled_until"] > time.time():
        mins = int((_BROWSER_FAIL["disabled_until"] - time.time()) / 60)
        return f"暂停中（约 {mins} 分钟后再试）"
    if _BROWSER_FAIL["streak"]:
        return f"最近有 {_BROWSER_FAIL['streak']} 次没通"
    exe = find_browser()
    if not exe:
        return "没找到能用的浏览器（联网搜索退回普通抓取）"
    return "正常（用 %s）" % os.path.basename(exe)


def _note_browser_result(ok: bool) -> None:
    if ok:
        _BROWSER_FAIL["streak"] = 0
        return
    _BROWSER_FAIL["streak"] += 1
    if _BROWSER_FAIL["streak"] >= 3:
        _BROWSER_FAIL["disabled_until"] = time.time() + 24 * 3600
        print(f"[webinfo] 浏览器通道连续 {_BROWSER_FAIL['streak']} 次失败，暂停 24 小时", flush=True)


def find_browser() -> str:
    # 用户把"浏览器模式"关掉时，一次都不要去拉浏览器
    if str(_setting("search.browser_mode", "ondemand")) == "off":
        return ""
    if _BROWSER_FAIL["disabled_until"] > time.time():
        return ""
    # 1) 用户自己指定的：填了就用它，不存在就直说"没找到"，不偷偷换成别的
    #    （悄悄换掉最坑：用户以为自己指定的那个在跑）
    custom = str(_setting("search.browser_path", "") or "").strip().strip('"')
    if custom:
        custom = os.path.expanduser(custom)
        return custom if os.path.exists(custom) else ""
    # 2) 常见路径（含按用户安装的 %LOCALAPPDATA%）
    for raw in BROWSER_CANDIDATES:
        p = _expand(raw)
        if p and os.path.exists(p):
            return p
    # 3) 注册表 App Paths：装在自定义目录的 Chrome / Edge / 360 / QQ 也能找着
    return _browser_from_registry()


def browser_dom(url: str, timeout: int = 25) -> str | None:
    """用用户机器上的 Chromium 内核浏览器无头抓渲染后的 DOM，进程用完即退，不常驻。

    比裸 HTTP 抓取更接近真人：有完整 UA、会执行 JS，反爬页面也能出结果。
    代价是每次多花 1~2 秒启动，换来的是"搜得到"。

    2026-12-07：`--headless=new` 是 Chromium 109+ 才有的写法，360/QQ 这类老内核不认，
    以前直接判失败、然后"连续 3 次停 24 小时"。现在新版不行就退回老写法再试一次。
    """
    exe = find_browser()
    if not exe:
        return None
    profile = tempfile.mkdtemp(prefix="deskpet_edge_")
    base_args = ["--disable-gpu", "--no-first-run", "--disable-extensions",
                 "--no-default-browser-check", "--lang=zh-CN",
                 f"--user-data-dir={profile}"]
    try:
        for headless in ("--headless=new", "--headless"):
            try:
                proc = subprocess.run(
                    [exe, headless] + base_args + ["--dump-dom", url],
                    capture_output=True, timeout=timeout,
                )
            except Exception:
                continue
            out = proc.stdout.decode("utf-8", "ignore")
            if out.strip():
                return out
        return None
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _parse_b_algo(html: str, count: int) -> list[dict]:
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, re.S)[:count]:
        m = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        if not m:
            continue
        title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        title = re.sub(r"\s+", " ", title)
        if not title:
            continue
        sn = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = _html.unescape(re.sub(r"<[^>]+>", "", sn.group(1))).strip() if sn else ""
        out.append({"title": title[:80], "snippet": re.sub(r"\s+", " ", snippet)[:120]})
    return out


def browser_search(q: str, count: int = 6) -> list[dict]:
    """用真浏览器搜必应（手机上也能用，抓取在服务端做）。"""
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode({"q": q, "setlang": "zh-hans"})
    html = browser_dom(url)
    if not html:
        _note_browser_result(False)
        return []
    hits = _parse_b_algo(html, count)
    print(f"[webinfo] 浏览器搜 {q!r} → {len(hits)} 条", flush=True)
    _note_browser_result(bool(hits))
    return hits


# ---------- 全网兜底：必应结果页 ----------
def web_search(q: str, count: int = 5) -> list[dict]:
    """抓必应搜索结果页，返回 [{title, snippet}]。

    不接 Key 的折中办法：本地源（微博/豆瓣/微信读书/IT之家）查不到时兜底。
    只取标题和摘要，不给链接，避免把用户引到乱七八糟的站。
    """
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode(
        {"q": q, "setlang": "zh-hans", "ensearch": "0"}
    )
    html = _get_text(url, referer="https://cn.bing.com/")
    if not html:
        return []
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, re.S)[:count]:
        m = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        if not m:
            continue
        title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        title = re.sub(r"\s+", " ", title)
        if not title:
            continue
        sn = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        snippet = _html.unescape(re.sub(r"<[^>]+>", "", sn.group(1))).strip() if sn else ""
        out.append({"title": title[:80], "snippet": re.sub(r"\s+", " ", snippet)[:120]})
    return out


def _relevant(title: str, q: str) -> bool:
    """搜索结果得跟查询沾边。Bing 被限流时会返回「黄（汉语文字）_百度百科」这种垃圾。

    用「二字片段」判断，不用单字集合——「黄仁勋离职怎看」里「怎」「看」这种虚词
    会把命中率拉低，明明搜对了却被判成不相关（2026-11-17 踩过）。
    """
    q = re.sub(r"\s+", "", q or "")
    t = re.sub(r"\s+", "", title or "")
    if len(q) < 2 or not t:
        return False
    grams = {q[i:i + 2] for i in range(len(q) - 1)}
    hit = sum(1 for g in grams if g in t)
    return hit >= 2 or (len(grams) == 1 and hit == 1)


def baidu_search(q: str, count: int = 5) -> list[dict]:
    """百度结果页兜底。Bing 抽风时换一家。"""
    url = "https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": q, "rn": "10"})
    html = _get_text(url, referer="https://www.baidu.com/")
    if not html:
        return []
    out = []
    for m in re.finditer(r'<h3[^>]*>(.*?)</h3>(.{0,400}?)</div>', html, re.S):
        raw_title, tail = m.group(1), m.group(2)
        title = _html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
        if not title:
            continue
        snippet = _html.unescape(re.sub(r"<[^>]+>", "", tail)).strip()
        out.append({"title": re.sub(r"\s+", " ", title)[:80],
                    "snippet": re.sub(r"\s+", " ", snippet)[:120]})
        if len(out) >= count:
            break
    return out


def _cap_ok() -> bool:
    """A 栏闸门：联网搜索必须用户授权过（关/仅这次/保持可用）。"""
    try:
        from ..core import caps
        return caps.allow("web_search")
    except Exception:
        return True   # 闸门本身坏了不要连累聊天，但会留日志


def _cap_mark(q: str, n: int) -> None:
    """搜到了才记一次使用（一次性授权用完即收）。"""
    try:
        if n <= 0:
            return
        from ..core import caps
        caps.mark_used("web_search", (q or "")[:60])
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('webinfo.py.L295', _exc)


def search_web(q: str, count: int = 6, prefer_browser: bool = False) -> list[dict]:
    _r = _search_web_impl(q, count, prefer_browser)
    _cap_mark(q, len(_r or []))
    return _r


def _search_web_impl(q: str, count: int = 6, prefer_browser: bool = False) -> list[dict]:
    """搜索主入口。

    prefer_browser=True（用户明确让搜、或问的是事件）时，先用真浏览器抓，
    拿到就用；浏览器不可用或结果不沾边，再退回 HTTP 抓取 + 百度。
    """
    if prefer_browser:
        hits = [h for h in browser_search(q, count) if _relevant(h["title"], q)]
        if hits:
            return hits
        print("[webinfo] 浏览器没搜到，退回 HTTP", flush=True)
    hits = [h for h in web_search(q, count) if _relevant(h["title"], q)]
    if hits:
        return hits
    hits = [h for h in baidu_search(q, count) if _relevant(h["title"], q)]
    if hits:
        print(f"[webinfo] 必应无效，百度返回 {len(hits)} 条（q={q!r}）", flush=True)
        return hits
    # 多词一起搜会被当成"必须同时出现"，没有这样的页面就退化成单字百科。
    # 这时只留第一个词再搜一次（实测「黄仁勋 刘强东」失败、「黄仁勋」成功）。
    first = (q.split() or [""])[0]
    if first and first != q:
        print(f"[webinfo] 整串无果，退化搜单实体 {first!r}", flush=True)
        hits = [h for h in web_search(first, count) if _relevant(h["title"], first)]
        if not hits:
            hits = [h for h in baidu_search(first, count) if _relevant(h["title"], first)]
    return hits


# ---------- 豆瓣影视 ----------
def _is_listing(title: str) -> bool:
    """合集 / 推荐 / 清单 / 榜单类页面不是具体一部片子，选题时要剔除。"""
    t = title or ""
    return bool(re.search(
        r"(推荐|清单|合集|榜单|盘点|排行|片单|指南|大全|必看|汇总|集结|列表|"
        r"解析|解说|定档|看点|TOP\s*\d|年度|20\d{2}\s*年|热播榜)", t))


def douban_search(q: str, count: int = 3) -> list[dict]:
    """按片名搜索影视（电影/剧集），返回 [{title, year, meta, intro, rating}]。"""
    url = (
        "https://m.douban.com/rexxar/api/v2/search?"
        + urllib.parse.urlencode({"q": q, "type": "movie", "count": count})
    )
    d = _get(url, referer="https://m.douban.com/")
    if not d:
        return []
    # 豆瓣把影视条目放在 subjects.items 里（contents.items 是讨论帖，别用）
    items = ((d.get("subjects") or {}).get("items") or [])[:count]
    out = []
    for item in items:
        t = item.get("target") or item
        title = t.get("title") or ""
        if not title or _is_listing(title):
            continue
        meta = (t.get("card_subtitle") or "")[:80]
        out.append({
            "title": title,
            "year": t.get("year") or "",
            # card_subtitle 形如「中国大陆 / 科幻 冒险 / 郭帆 / 吴京 屈楚萧」
            "meta": meta,
            "intro": meta,
            "rating": (t.get("rating") or {}).get("value"),
        })
    return out


def douban_talk(q: str, count: int = 3) -> list[str]:
    """豆瓣没有正式条目时（短剧、网剧常见），退一步取讨论帖标题，只能当「大家在聊」用。"""
    url = (
        "https://m.douban.com/rexxar/api/v2/search?"
        + urllib.parse.urlencode({"q": q, "type": "movie", "count": count})
    )
    d = _get(url, referer="https://m.douban.com/")
    if not d:
        return []
    out = []
    for item in ((d.get("contents") or {}).get("items") or [])[:count]:
        t = item.get("target") or {}
        title = (t.get("title") or "").strip()
        if not title:
            continue
        sub = (t.get("card_subtitle") or "").replace("\n", " ")[:40]
        out.append(f"{title}（{sub}）" if sub else title)
    return out


# ---------- 微信读书 ----------
def music_search(q: str, count: int = 5) -> list[dict]:
    """按歌名/歌手搜音乐资料（百科词条、歌词页、乐评），返回 [{title, snippet}]。

    音乐没有像豆瓣那样的结构化接口，直接用全网搜索的标题+摘要，
    足够让模型知道"这是谁唱的、什么风格、讲什么"。
    """
    return search_web(q, count, prefer_browser=True)


def weread_search(q: str, count: int = 3) -> list[dict]:
    """搜书，返回 [{title, author, intro, rating}]。"""
    url = "https://weread.qq.com/web/search/global?" + urllib.parse.urlencode(
        {"keyword": q, "maxIdx": 0, "count": count}
    )
    d = _get(url)
    if not d:
        return []
    out = []
    for b in (d.get("books") or [])[:count]:
        i = b.get("bookInfo") or {}
        if not i.get("title"):
            continue
        out.append({
            "title": i.get("title"),
            "author": i.get("author") or "",
            "intro": (i.get("intro") or "")[:120],
            "rating": (i.get("newRating") or 0) / 10 if i.get("newRating") else None,
        })
    return out


# ---------- 微博热搜 ----------
def weibo_hot(limit: int = 10) -> list[str]:
    """微博热搜榜，返回 ['#话题# 热度', ...]。"""
    d = _get("https://weibo.com/ajax/side/hotSearch", referer="https://weibo.com/")
    if not d or not d.get("ok"):
        return []
    out = []
    for it in (d.get("data", {}).get("realtime") or [])[:limit]:
        word = it.get("word") or ""
        if not word:
            continue
        num = it.get("num")
        out.append(f"{word}（热度 {num}）" if num else word)
    return out


# ---------- 意图判断：只在问到才查 ----------
MOVIE_WORDS = (
    "电影", "影片", "剧集", "电视剧", "综艺", "纪录片", "动漫", "上映", "票房",
    "好看吗", "值得看", "评分", "口碑", "几分", "主演", "导演", "谁演的", "演的",
    "结局", "剧情", "什么时候播", "更新到",
)
# 「看书/读书」才归到书；「看完了」多半说的是剧，别抢影视的活
BOOK_WORDS = ("书", "小说", "作者", "译本", "读本", "读完", "在读", "读书", "读的")
# 音乐：提到歌/唱/歌词/歌手时才搜。刻意不放单字「听」（「听我说」「听着呢」会误触发）
MUSIC_WORDS = (
    "歌", "歌曲", "歌词", "唱歌", "唱的", "演唱", "原唱", "歌手", "专辑",
    "单曲", "主打歌", "主题曲", "片尾曲", "插曲", " MV ", "翻唱", "作词", "作曲",
)
HOT_WORDS = ("热搜", "新闻", "最近发生", "时事", "头条", "发生了什么", "热点")
# 事件类：涉及"某人某公司出了什么事"，本地源没有就得全网搜
EVENT_WORDS = (
    "离职", "辞职", "卸任", "上任", "去世", "病逝", "结婚", "离婚", "被捕", "判刑",
    "宣布", "发布", "上市", "裁员", "收购", "破产", "暴雷", "塌房", "翻车", "事故",
    "出事", "回应", "辟谣", "怎么回事",
)


# 用户提到"正在看/在追"——这句话里十有八九带着剧名
WATCH_WORDS = ("在看", "看了", "在追", "追到", "刷完", "刚看完", "追剧", "看完了", "追了")

# 用户明确要求去查（说了这些词就别装没能力）
# 2026-11-19：用户原话「你去浏览器搜一下」「我给你权限了呀」以前不认，
# 补上「搜浏览器 / 搜索 / 给权限 / 允许你」这组——他明确交代要用浏览器时，
# 风险是他自己评估过的，直接照做，不要回一句"我没有权限"。
EXPLICIT_SEARCH = ("搜一下", "搜搜", "搜一搜", "查一下", "查查", "帮我搜", "帮我查",
                   "搜下", "查下", "了解一下", "上网查", "搜得到",
                   "搜索", "搜浏览器", "浏览器搜", "浏览器搜索", "用浏览器", "开浏览器",
                   "去搜", "去查", "搜一搜看", "搜搜看", "查查看", "找一下", "找找",
                   "给我权限", "给你权限", "给这个权限", "给你这个权限", "我允许你",
                   "允许你搜", "授权你", "你可以搜", "你能搜", "你去搜", "你搜")
# 用户点名了具体平台要搜（抖音/B站/小红书/豆瓣...）——这本身就是明确指令。
# 注意：这里只判断"要搜"，具体在哪个平台搜由 prompt 告诉模型如实说明来源。
SEARCH_PLATFORMS = ("抖音", "哔哩哔哩", "bilibili", "B站", "b站", "小红书", "豆瓣",
                    "知乎", "微博", "贴吧", "快手", "淘宝", "京东")

# 推荐/求作品类（2026-11-19）：用户要"推荐一本/帮我选一本/有什么好看的"，
# 这类话里没有具体书名，不能走"按书名精确查"，要按题材去网上搜真实榜单。
RECOMMEND_WORDS = ("推荐", "推一本", "推几本", "推个", "给我推", "帮我推", "选一本",
                   "选几本", "帮我选", "给我选", "有什么好看", "有没有好看", "有什么好",
                   "找不到好看", "来一本", "来几本", "看点", "找本", "找几本", "找本好看",
                   "介绍一本", "介绍几本", "安利", "求一本", "求推荐")
# 题材词：跟推荐词一起出现时，拼成"题材 推荐/排行榜"去搜。
GENRE_WORDS = ("修仙", "仙侠", "玄幻", "爽文", "穿越", "都市", "悬疑", "言情", "科幻",
               "历史", "军事", "网文", "小说", "网络小说", "轻小说", "动漫", "漫画",
               "电影", "剧", "综艺", "游戏")


# 口语短句黑名单：这些绝不能被当成作品名去搜
CASUAL = (
    "说到哪", "说到哪了", "刚才说", "接着说", "继续", "然后呢", "然后", "在不在", "人呢", "干嘛",
    "咋了", "你好", "早安", "午安", "晚安", "谢谢", "好的", "算了", "等等", "等一下", "没事",
    "不知道", "是不是", "可以吗", "行不行", "什么意思", "怎么了", "有事", "拜拜", "再见",
    # 情绪 / 状态 / 日常（2026-11-18）：这类短句以前会被当成片名去搜
    "好累", "有点累", "太累", "累死", "好困", "失眠", "睡不着", "没睡好", "好饿", "饿了",
    "好烦", "心烦", "难受", "头疼", "不开心", "难过", "无聊", "好热", "好冷", "下雨了",
    "加班", "忙死", "烦死", "困死", "饿死", "好想睡", "想睡觉", "在干嘛", "吃了吗",
)
# 语气词结尾的多半是口语，不是片名
TAIL_PARTICLES = ("了", "吧", "呢", "啊", "呀", "哦", "嘛", "哈", "嗯", "吗", "呗", "啦")


FILLER = (
    "帮我", "给我", "麻烦", "你去", "去网上", "上网", "网上",
    "搜索", "搜浏览器", "浏览器搜", "浏览器搜索", "用浏览器", "开浏览器", "浏览器",
    "搜一下", "搜一搜", "搜搜", "搜下", "查一下", "查一查", "查查", "查下",
    "给你权限", "给这个权限", "给你这个权限", "我允许你", "允许你搜", "授权你",
    "去搜", "去查", "搜搜看", "查查看", "找一下", "找找", "你可以搜", "你能搜",
    "看一下", "看看", "到底", "究竟", "是不是真的", "真的假的", "是真是假",
    "咋回事", "怎么回事", "发生了什么", "早就", "已经",
    "知道", "听说过", "听说", "了解", "见过", "怎么看", "怎么", "怎样", "如何", "你觉得", "你认为", "评价",
    "推荐", "推一本", "推几本", "选一本", "选几本", "帮我选", "给我选", "找本", "找几本",
    "有没有好看", "有什么好看", "来一本", "来几本", "介绍一本", "求推荐", "一本", "几本", "好看的",
    "那件事儿", "这件事儿", "这个事", "这件事", "那件事", "件事儿", "事儿", "这个", "那个", "件事",
    "再去", "再搜", "再查", "再翻",
    "那", "你", "吧", "呢", "啊", "吗", "么", "呀", "？", "?", "，", "。", "、", "！", "!",
)


# 模型偶尔会把虚词当关键词（「你说的那个有意思」→「说的」），这些一律不搜
STOP_WORDS = {
    "说的", "那个", "这个", "什么", "怎么", "怎样", "可以", "一个", "东西", "事情", "意思",
    "觉得", "感觉", "时候", "他们", "我们", "你们", "现在", "刚才", "然后", "其实", "真的",
    "好像", "可能", "应该", "但是", "所以", "因为", "如果", "只是", "还是", "就是", "不是",
    "有没有", "多少", "为什么", "知道", "喜欢", "想要", "需要", "问题", "情况", "样子",
}


def llm_keywords(text: str) -> str | None:
    """让模型把关键词抽出来，别用词表硬剥。

    搜索引擎对整句中文很差（「黄仁勋离职你怎么看」会返回「黄」字的百科），
    但对我堆的正则更差——「早就上新闻了，那你再去搜一搜呀」被剥成「上新闻了」。
    抽取这件事本来就是模型的强项，一次调用几十个 token，比维护上百个词靠谱。
    """
    text = (text or "").strip()
    if not text:
        return ""
    try:
        from ..llm import client as llm_client

        out = llm_client.extract_chat([
            {"role": "system", "content":
                "从用户这句话里找出要用搜索引擎查的对象，只输出这个名字本身。\n"
                "规则：\n"
                "1. 只输出一个主体（人名/作品名/机构名/事件名），必要时加一个限定词，"
                "用空格分隔，最多两个词。多个并列对象只取第一个。\n"
                "2. 删掉『你怎么看』『帮我搜一下』『再去搜搜』这类问法和指令。\n"
                "3. 用户说『去某平台搜某个主题』时，只输出要搜的**主题**，不要把平台名、"
                "『给我权限』这类话带进来。\n"
                "4. 如果句子里没有具体对象（只是情绪、寒暄、日常陈述，如『今天好累啊』），"
                "只输出两个字：无。\n"
                "示例：\n"
                "『你对黄仁勋怎么看』→ 黄仁勋\n"
                "『黄仁勋离职你怎么看』→ 黄仁勋 离职\n"
                "『你能帮我去小红书上搜索一些对话如何改进的方法吗』→ 对话 改进 方法\n"
                "『你不是能搜浏览器吗，我给你权限了』→ 无\n"
                "『今天好累啊』→ 无"},
            {"role": "user", "content": text},
        ])
        out = (out or "").strip().splitlines()[0] if (out or "").strip() else ""
        if out.strip() in ("无", "無", "none", "None", ""):
            return ""
        # 模型没接上时的 mock 兜底会返回"我在的 你刚说"这类接话残句，
        # 根本不是抽词结果。识破它，别当成搜索词（2026-11-19）。
        if any(x in out for x in ("我在的", "你刚说", "我在", "本地兜底", "大模型调用失败", "config.yaml")):
            return None
        # 剥掉平台名 + 指令词 + 标点，剩下的才是真正要搜的主题
        for w in sorted(SEARCH_PLATFORMS, key=len, reverse=True):
            out = out.replace(w, " ")
        out = re.sub(r"[，。、,.;；:：!！?？\"\'《》「」\[\]()（）]", " ", out)
        words = [w for w in out.split() if w.strip() and w not in STOP_WORDS and len(w) >= 2]
        return " ".join(words[:2])[:40]
    except Exception:
        return None   # 调用失败，交给规则兜底


def search_query(q: str) -> str:
    """把「那你去网上搜一下看看黄仁勋辞职咋回事」剥成「黄仁勋辞职」。

    搜索词不剥干净，引擎会去解释「那」这个字（真发生过）；剥太狠又会把
    「早就上新闻了」剥成「早上新闻了」。所以只剥成词的，不剥单字「就/去/再/个/这」。
    """
    t = q
    for w in sorted(FILLER, key=len, reverse=True):   # 长词先剥，短词后剥
        t = t.replace(w, "")
    t = t.strip()
    return t[:40] if len(t) >= 2 else ""


EMOTION_WORDS = (
    "累", "困", "饿", "烦", "难受", "头疼", "失眠", "睡不着", "开心", "难过", "无聊",
    "加班", "忙", "冷", "热", "疼", "痛", "困", "闷", "丧", "焦虑",
)


def looks_like_title(q: str) -> bool:
    """只有当它真的像作品名时才去搜。

    2026-11-17 修：原来凡是 2~14 字的短句都搜，结果一句「说到哪了」被当成片名，
    搜出个美国节目。现在加口语黑名单 + 语气词结尾排除。
    """
    t = re.sub(r"[，。！？、,.!?\s]", "", q)
    if not (2 <= len(t) <= 14):
        return False
    # 带情绪/状态词的短句是日常话，不是片名（「今天好累」「有点头疼」以前都会被拉去搜）
    if any(w in t for w in EMOTION_WORDS) and not any(w in q for w in ("《", "》", "电影", "剧", "书")):
        return False
    if any(c in t for c in CASUAL):
        return False
    if t.endswith(TAIL_PARTICLES):
        return False
    bad = ("我", "你", "他", "她", "怎么", "什么", "为什么", "今天", "明天", "天气", "吗")
    return not any(b in t for b in bad)


NO_HIT = (
    "\n\n（这一轮搜了，没找到明确对应的作品。别硬猜、别拿搜到的别的作品顶上去；"
    "先问清楚是哪本书/哪部剧，叫什么名字，或者从你们之前聊过的内容里找。）"
)


def _is_casual_share(text: str, explicit: bool, recommend: bool) -> bool:
    """他在分享日常/偏好，不是在求外部信息——别自作主张联网（2026-11-25）。

    超长对话实测：「在家刷刷抖音」「我最爱看大秦帝国第一部」「顶多接受咸甜的」
    都被抽成关键词去搜，于是闲聊里冒出「医生提醒过了60岁」「同名安卓游戏」
    「贝果22块」这种广告式内容。这些是第一人称的生活陈述，不是提问或求推荐。
    """
    if explicit or recommend:
        return False
    t = (text or "").strip()
    # 明确在提问/求评价/求信息 → 不算闲聊
    if re.search(r"[？?]|怎么|为什么|什么|哪些|推荐|有没有|是不是|怎么办|如何|好不好", t):
        return False
    # 第一人称分享/偏好陈述
    share = re.search(
        r"(喜欢|爱看|爱听|在看|在刷|刷刷|常刷|养了|养的|爱吃|吃不了|不吃|不喝|"
        r"接受|顶多|一般|通常|最爱|最喜欢|回了|去了|去.{0,6}了|买了|今天|上周|最近在)",
        t,
    )
    if share:
        return True
    # "刷抖音/看B站"这类平台日常用法，不是"去某平台搜东西"
    if re.search(r"(刷|看|逛|刷刷|看看).{0,4}(抖音|B站|b站|小红书|知乎|微博|豆瓣)", t):
        return True
    return False


def maybe_fetch(query: str, prev: str = "", is_voice: bool = False) -> str:
    # K630：search.enabled 存的是字符串 "0"/"1"；"0" 也是真值，必须按布尔解析，
    # 否则用户关掉「允许联网搜索」后这里依旧放行。
    try:
        from .. import settings_store as _st
        if not _st.get_bool("search.enabled", True):
            return ""
    except Exception:
        pass
    # A 栏闸门（2026-11-21）：没授权就别出门。注意这里返回空串 = 当作"没查"，
    # 后面的来源凭证规矩会拦住"我刚搜到"这种话。
    if not _cap_ok():
        try:
            from ..core import caps
            caps.mark_used("web_search", "被拒：未授权")
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('webinfo.py.L610', _exc)
        return ""
    """根据用户这句话，判断要不要查、查什么，返回要注入的资料段（空串表示不查）。

    查了但没结果时返回 NO_HIT 提示（非空），让模型问清楚而不是瞎编。
    """
    q = (query or "").strip()
    if not q:
        return ""

    # 2026-11-25：先识别"日常分享"——这类句子里就算带平台名/作品名也不搜，
    # 否则闲聊里会硬塞搜来的广告式内容。要在 explicit 计算之前判断，
    # 因为「刷抖音」会被 named_platforms 误当成"点名平台要搜"。
    if _is_casual_share(q, explicit=False, recommend=any(w in q for w in RECOMMEND_WORDS)):
        return ""

    explicit = any(w in q for w in EXPLICIT_SEARCH)
    # 点名平台 = 明确要搜（2026-11-19）。用户说「你去小红书/B站搜搜」，
    # 这是把风险和授权都自己扛了，不要再回"没有权限"。
    named_platforms = [p for p in SEARCH_PLATFORMS if p in q]
    if named_platforms:
        explicit = True
    platform_note = ""
    # 我们抓的是必应/百度的公开结果页，不是真登进小红书/抖音。
    # 必须如实告诉模型，别让它吹"我登进小红书看到了"，那是编的。
    if named_platforms:
        platform_note = (
            "\n（事实：用户点名了" + "、".join(named_platforms) +
            "；这些结果是搜索引擎的公开网页，不是登录进那些 App 拿到的。"
            "怎么说按人格卡和用户自定义规则来。）"
        )

    # 关键词优先交给模型抽，正则只作兜底。
    FOLLOWUP = ("再搜", "再查", "再翻", "搜一搜", "查一查", "搜一下", "查一下", "再去", "搜搜", "查查",
                # 授权追认句（"我给你权限了呀"）本身没有搜索对象，继承上一句主题
                "给你权限", "给你这个权限", "我允许你", "允许你搜", "授权你", "你可以搜", "你能搜")
    def _topic(text: str) -> str:
        kw = llm_keywords(text)
        # 模型明确说「这句没有可搜的对象」就信它，别再用正则硬凑一个出来
        return kw if kw is not None else search_query(text)

    topic = _topic(q)
    # 只有明确的追问指令（「再搜搜」「查一查」）才继承上一句主题。
    # 不能"本句没实体就拿上一句凑"——「今天好累啊」会莫名其妙去搜上一句聊的人。
    if prev and any(w in q for w in FOLLOWUP):
        prev_topic = _topic(prev)
        if prev_topic:
            topic = prev_topic
    if explicit and len(topic) < 2 and not prev:
        return NO_HIT
    # explicit 搜到了平台但抽不出主题（「你去小红书搜搜看」）：不能空手回去，
    # 用原句兜个关键词，真的去搜一把，别回"我没有权限"。
    if explicit and len(topic) < 2 and named_platforms:
        topic = search_query(q) or " ".join(named_platforms)

    # 推荐/求作品类（2026-11-19 用户定）：明确让推荐/找/选，就真的去网上搜榜单，
    # 别抠书名、别说"记不得"。这类诉求没有任何专业门槛，娱乐类的推荐本来就该联网找。
    # 必须放在"书"分支之前，否则"推荐一本修仙小说"会被当成按书名查而落空。
    is_recommend = any(w in q for w in RECOMMEND_WORDS)
    if is_recommend:
        # 题材优先取句子里真实出现的题材词；没有就用 search_query 剥出来的短语
        genres = [w for w in GENRE_WORDS if w in q]
        # 去掉被更长题材词包含的短词（"小说"被"网络小说"包含时只留长的）
        genres = [g for g in genres if not any(g != other and g in other for other in genres)]
        subject = " ".join(genres) if genres else search_query(q)
        # 搜"题材 + 推荐/排行榜"，拿真实书单/榜单，而不是猜书名
        query = f"{subject} 推荐 排行榜" if subject else search_query(q)
        print(f"[webinfo] 推荐类 → 浏览器搜 {query!r}", flush=True)
        hits = search_web(query, 8, prefer_browser=True)
        if hits:
            lines = []
            for h in hits:
                seg = "- " + h["title"]
                if h["snippet"]:
                    seg += "：" + h["snippet"]
                lines.append(seg)
            return (
                "[刚查到的资料·作品推荐榜单]\n（用户要你推荐，这是这轮搜到的公开榜单/推荐页。"
                "从中挑 1~2 本被多条结果提到、信息明确的，给出书名和作者，"
                "再简单说一句为什么适合。别编没在结果里出现的书名；"
                "若结果只有标题没有确切书名，就照着结果说「网上都在推这几本」，别硬凑细节。）\n"
                + "\n".join(lines)
            )
        # 推荐类没搜到也不能只说"记不得"，给模型一个可执行的兜底
        return (
            "\n\n（这轮搜了这一题材的推荐，但结果页没给出明确的书名。"
            "别编造书名和设定。就如实说「这块我没搜到靠谱的具体书名」，"
            "并说明可以换个说法再帮你找，别用印象里的东西充数。）"
        )

    # 用户明确让搜，但话里没提作品（「你去网上搜搜黄仁勋辞职怎么回事」）→ 直接全网搜，
    # 别掉进影视/书的分支去猜片名
    # 点名了平台（「去小红书/B站搜搜」）时强制走全网搜索，别管句子像不像片名——
    # 「你去小红书搜搜对话怎么改进」不能被当成作品名拉去豆瓣。
    if explicit and (named_platforms or (not any(w in q for w in MOVIE_WORDS + BOOK_WORDS) and not looks_like_title(q))):
        hits = search_web(topic, 6, prefer_browser=True)
        if hits:
            lines = []
            for h in hits:
                seg = "- " + h["title"]
                if h["snippet"]:
                    seg += "：" + h["snippet"]
                lines.append(seg)
            return (
                "[刚查到的资料·全网搜索]\n（这些是刚在网上搜到的结果页。多条都在说同一件事，"
                "多条结果说同一件事就当真事说；数字和细节没把握就说记不清，别硬编；"
                "结果互相矛盾就说明说法不一致；怎么说按人格卡和用户自定义规则来。）"
                + platform_note + "\n"
                + "\n".join(lines)
            )
        # 显式让搜、又点名了平台，却没搜到：如实说没搜到，别掉进影视分支去瞎猜片名
        if named_platforms:
            return (
                "\n\n（用户明确让你搜，也真的去搜了，但公开搜索结果里没有对应的内容。"
                "如实说「我搜了一下，公开内容里没找到对应的」，"
                "不要说「我没权限/我没法联网」，也别编出具体帖子或内容。）"
                + platform_note
            )

    print(f"[webinfo] q={q!r} topic={topic!r} explicit={explicit}", flush=True)

    # 音乐（2026-11-23）：提到歌/唱/歌手才走这条，放在影视分支之前——
    # 否则「这首歌讲什么」会被下面的 ASK_ABOUT「讲什么」抢去豆瓣搜。
    # 它不用真听：搜到歌名、歌手、风格、歌词大意这些真实资料，就能据此评价。
    if any(w in q for w in MUSIC_WORDS) and not any(w in q for w in BOOK_WORDS):
        # 指代旧内容不搜新歌
        if any(w in q for w in ("刚才那首", "之前那首", "刚听的", "这首歌啊")):
            pass
        else:
            mname = _extract_name(q) or _strip_words(q)
            mname = (mname or "").strip()
            mname = re.sub(r"[《》「」\"'歌曲唱的演唱]", "", mname).strip()
            # 把「这首/讲什么/怎么样」这类虚词剥掉，没剩实义字 = 用户没给歌名，别乱搜
            residue = re.sub(r"这首|那首|讲什么|什么|怎么样|怎样|好听|知道|吗|呢|的|啊|吧|呀|谁|唱|看一下|说说", "", mname)
            residue = re.sub(r"[\s《》「」\"'，。！？]", "", residue)
            if len(mname) >= 2 and len(residue) >= 1:
                # 带上歌手一起搜更准（「晴天 周杰伦」比「晴天」准）
                hits = music_search(mname, 5)
                if hits:
                    lines = []
                    for h in hits:
                        seg = "- " + h["title"]
                        if h["snippet"]:
                            seg += "：" + h["snippet"]
                        lines.append(seg)
                    return (
                        "[刚查到的资料·音乐]\n（这是刚在网上搜到的这首歌的公开资料——"
                        "歌名、演唱者、风格、歌词大意以这些结果为准。"
                        "只说结果里有的信息，别编没搜到的细节；"
                        "评价可以说你的感受和看法，但事实部分（谁唱的、哪年、什么风格）照资料来。）\n"
                        + "\n".join(lines)
                    )
                # 搜了没结果：让它问清楚歌手/版本，别用印象编
                return (
                    "\n\n（这轮搜了这首歌，但没找到靠谱的公开资料。"
                    "别凭印象说歌手或歌词，如实说没搜清楚，"
                    "可以问问用户歌手是谁、哪个版本，再搜一次。）"
                )

    # 事件类（某人离职/某公司出事）：微博标题里没有，就直接全网搜
    if any(w in q for w in EVENT_WORDS) and not explicit:
        hot = weibo_hot(10)
        key = topic or q
        # 按命中比例判断，别用单字匹配——「黄仁勋离职」会误配到「雷军APEC发言」那种
        key_chars = {c for c in key if c.strip()}
        def _hot_match(h: str) -> bool:
            if not key_chars:
                return False
            hit = sum(1 for c in key_chars if c in h)
            return hit >= max(2, int(len(key_chars) * 0.6))
        if hot and any(_hot_match(h) for h in hot):
            return "[刚查到的资料·微博热搜]\n" + "\n".join("- " + h for h in hot)
        hits = search_web(key, 6)
        print(f"[webinfo] 事件类查 {key!r} → {len(hits)} 条", flush=True)
        if hits:
            lines = []
            for h in hits:
                seg = "- " + h["title"]
                if h["snippet"]:
                    seg += "：" + h["snippet"]
                lines.append(seg)
            return (
                "[刚查到的资料·全网搜索]\n（这些是刚在网上搜到的结果页。多条都在说同一件事，"
                "多条结果说同一件事就当真事说；数字和细节没把握就说记不清，别硬编；"
                "结果互相矛盾就说明说法不一致；怎么说按人格卡和用户自定义规则来。）"
                + platform_note + "\n"
                + "\n".join(lines)
            )
        return NO_HIT

    # 热搜/新闻优先（这类问句通常不含具体片名）
    if any(w in q for w in HOT_WORDS) and not explicit:
        items = weibo_hot(10)
        if items:
            return "[刚查到的资料·微博热搜榜]\n" + "\n".join("- " + x for x in items)

    # 影视/书：只在"他确实在问某个作品"时才去搜（2026-11-18 用户定：
    # 能接的直接接，别每句都查）。所以要求：明确让搜 / 带书名号引号 /
    # 在问作品细节（讲的啥、结局、好看吗）——单纯"我看了个剧"不搜，先接话。
    ASK_ABOUT = ("讲的啥", "讲什么", "讲了什么", "结局", "好看吗", "好看不", "怎么样啊",
                 "主演", "谁演的", "几集", "第几季", "值得看", "在哪看")
    # 语音转写来的短句常有谐音字，"像片名"这条判据最容易误触发（把「想想是吧」当剧名搜）。
    # 所以语音时只认明确信号：点名让搜 / 书名号引号 / 问作品细节。
    title_like = looks_like_title(q) if not is_voice else False
    if (
        explicit
        or re.search(r"[《「『\"']", q)
        or any(w in q for w in ASK_ABOUT)
        or title_like
    ):
        # 依次试：书名号/引号里的词 → 剥掉口语成分后的短句。
        # 不再拿整句去搜——「我最近看了个剧挺好看的」整句扔给豆瓣，出来全是无关讨论帖。
        cands = []
        for c in (_extract_name(q), _strip_words(q)):
            c = (c or "").strip()
            if c and c not in cands:
                cands.append(c)
        # 剥完只剩「个剧」「挺好看」这种虚词，说明用户没给片名，别硬搜
        cands = [c for c in cands if len(re.sub(r"[\s《》「」]", "", c)) >= 2]
        if not cands:
            return NO_HIT
        items, name = [], ""
        for c in cands:
            got = douban_search(c)
            if got:
                items, name = got, c
                break
        if not items:
            # 豆瓣对纯词做严格匹配、对长句才模糊匹配，所以补一次「词 + 剧/电影」再试，
            # 但结果必须和原词沾边，否则宁可不要（防止搜出同名无关条目）
            base = cands[0] if cands else ""
            for suffix in ("剧", "电影"):
                got = douban_search(f"{base} {suffix}")
                if got and _title_match(base, got[0]["title"]):
                    items, name = got, f"{base} {suffix}"
                    break
        if items:
            lines = []
            for it in items:
                seg = f"- 《{it['title']}》"
                if it.get("year"):
                    seg += f" {it['year']}年"
                if it.get("rating"):
                    seg += f"，豆瓣 {it['rating']} 分"
                if it.get("meta"):
                    seg += f"（{it['meta']}）"
                lines.append(seg)
            return "[刚查到的资料·豆瓣影视]\n" + "\n".join(lines)
        talk = douban_talk(cands[0]) if cands else []
        if not talk:
            return NO_HIT
        if talk:
            return (
                "[刚查到的资料·豆瓣讨论]\n（豆瓣没有正式条目，以下是大家在聊的帖子标题，"
                "只能说明「最近有热度」，当不了官方信息，别当资料念）\n"
                + "\n".join("- " + x for x in talk)
            )

    # 书
    if any(w in q for w in BOOK_WORDS):
        # 「我们聊的那本书」「刚说的那本」是在指代旧内容，不该去搜新书（2026-11-17 修：
        # 用户说「说回我们聊的书吧」，它搜出一本没聊过的《为什么你那么累，还是赚不到钱》并说成是用户问的）
        if any(w in q for w in ("我们聊", "刚才说", "之前说", "上次说", "上面说", "那本", "这本", "那部", "这部")):
            return NO_HIT
        name = _extract_name(q) or _strip_words(q)
        items = weread_search(name) if name else []
        if items:
            lines = []
            for it in items:
                seg = f"- 《{it['title']}》{it['author']}"
                if it.get("rating"):
                    seg += f"，推荐值 {it['rating']:.1f}"
                if it.get("intro"):
                    seg += f"：{it['intro']}"
                lines.append(seg)
            return "[刚查到的资料·微信读书]\n" + "\n".join(lines)
        if any(w in q for w in BOOK_WORDS):
            return NO_HIT

    # 只要句子里有具体对象（人名/机构/事件），就去浏览器搜一把最新
    # 用户口径：「我句子里夹杂的主要的事，直接粘到浏览器就出来了」
    # 但语音转写时这条兜底最容易把谐音短句抽成假 topic 乱搜——语音时要求明确让搜。
    if topic and len(topic) >= 2 and not any(w in q for w in BOOK_WORDS) and (not is_voice or explicit):
        hits = search_web(topic, 6, prefer_browser=True)
        if hits:
            lines = []
            for h in hits:
                seg = "- " + h["title"]
                if h["snippet"]:
                    seg += "：" + h["snippet"]
                lines.append(seg)
            return (
                "[刚查到的资料·全网搜索]\n（这些是刚在网上搜到的结果页。多条都在说同一件事，"
                "多条结果说同一件事就当真事说；数字和细节没把握就说记不清，别硬编；"
                "结果互相矛盾就说明说法不一致；怎么说按人格卡和用户自定义规则来。）\n"
                + "\n".join(lines)
            )

    # 用户明确让搜、上面几条本地源都没查到 → 全网兜底（必应结果页）
    if explicit and topic:
        hits = search_web(topic, 6)
        if hits:
            lines = []
            for h in hits:
                seg = "- " + h["title"]
                if h["snippet"]:
                    seg += "：" + h["snippet"]
                lines.append(seg)
            return (
                "[刚查到的资料·全网搜索]\n（来源是搜索引擎的结果页，标题和摘要可信度一般，"
                "讲的时候要留有余地，别当成官方通稿）" + platform_note + "\n" + "\n".join(lines)
            )

    return ""


def _title_match(query: str, title: str) -> bool:
    """粗略校验：查回来的片名和用户说的词得沾边，防止豆瓣模糊匹配跑偏。"""
    q = re.sub(r"[\s《》「」\"']", "", query)
    t = re.sub(r"[\s《》「」\"':：]", "", title)
    if not q or not t:
        return False
    common = sum(1 for ch in set(q) if ch in t)
    return common >= max(2, int(len(set(q)) * 0.6))


def _extract_name(q: str) -> str:
    for pat in (r"《([^》]{1,30})》", r"「([^」]{1,30})」", r"\"([^\"]{1,30})\""):
        m = re.search(pat, q)
        if m:
            return m.group(1).strip()
    return ""


def _strip_words(q: str) -> str:
    """把疑问词、语气词剥掉，留下大概是片名/书名的部分。"""
    t = re.sub(
        r"(你觉得|我想看|我最近|我刚刚|我在看|我在读|我在追|我看了|看了个|在看|在追|在读|推荐|有没有|"
        r"怎么样|好看吗|值得看|是什么|这部|那个|最近的|最近|挺好看的|好看|好剧|片子|个剧|个片|"
        r"的|吗|呢|啊|吧|了|我|？|\?|，|。|、)", "", q)
    return t.strip()[:30]
