# -*- coding: utf-8 -*-
"""分享链接 · 抓网页正文。

复用 webinfo 的抓取能力（带缓存/节流/反爬），本模块只做"从 HTML 里抠出标题和正文"。
不联网第三方解析服务——链接可能是内网地址，不能外发。
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlparse

from ..core.safe import log_exc as _log_exc


def _plain(html_text: str) -> str:
    """把 HTML 去掉脚本样式和标签，留可读文字。"""
    t = re.sub(r"(?is)<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", " ", html_text)
    # 常见无用区块
    t = re.sub(r"(?is)<(header|footer|nav|aside)[^>]*>.*?</\1>", " ", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = html.unescape(t)
    t = re.sub(r"[ \t\xa0]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    lines = [ln.strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _title(html_text: str) -> str:
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html_text)
    if m:
        return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()[:120]
    m = re.search(r'(?is)<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', html_text)
    return html.unescape(m.group(1)).strip()[:120] if m else ""


def fetch_link(url: str, max_chars: int = 4000) -> dict:
    """抓一个链接，返回 {ok, title, text, url, error}。正文截断到 max_chars。"""
    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "没有链接"}
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        host = urlparse(url).netloc
    except Exception:
        host = ""
    if not host:
        return {"ok": False, "error": "链接看不懂"}

    from . import webinfo
    raw = None
    try:
        raw = webinfo._get_text(url)
    except Exception as _e:
        _log_exc("share.get", _e)
    if not raw:
        try:
            raw = webinfo.browser_dom(url)
        except Exception as _e:
            _log_exc("share.dom", _e)
    if not raw:
        return {"ok": False, "url": url, "error": "这个链接打不开（可能要登录、或网络不通）"}

    title = _title(raw)
    body = _plain(raw)
    # 去掉太短的行（导航碎字），留成段的内容
    body = "\n".join(ln for ln in body.splitlines() if len(ln) >= 8)
    if len(body) > max_chars:
        body = body[:max_chars] + "\n（正文太长，先读到这儿）"
    if not body.strip():
        return {"ok": False, "url": url, "title": title, "error": "页面抓到了，但没读得出正文"}
    return {"ok": True, "url": url, "title": title or host, "text": body.strip()}
