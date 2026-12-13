# -*- coding: utf-8 -*-
"""出口护栏：不替用户读心、不给共情台词（会话理解层 ② 真意边界 / ⑤ 真心话）。

这两条在文档里是"验收线"，但之前只有提示词层面的软约束：
模型真写出「你其实是想问…吧」「我明白你的感受」，没人拦。
这里做最后一道闸——**只删句子，不改写**，删空了就给一句最短的在场话。

不做什么：
- 不猜"这句话是不是真心话"（那是用户侧的事，判的是走向，不是内容）；
- 不拦正常的"我懂这个道理"这类陈述（只在"懂你 / 明白你的感受"这种指向人时拦）。
"""
from __future__ import annotations

import re

# 读心：把用户没说出口的意思替他宣布出来
_MIND_READ = (
    "你其实是想", "你其实想问", "你真正想", "你真正的意思", "你心里其实",
    "你想说的其实是", "你的潜台词", "你话里的意思", "我明白你的感受",
    "我理解你的感受", "我懂你的意思", "只有我懂你",
)

# 这两条要带上下文：单独一句「我懂你」「我理解你」是读心台词，
# 但「我理解你的写法」是在说事，不该一并拦掉（2026-11-21 单测抓到的误伤）。
_MIND_READ_RE = (
    re.compile(r"我(?:很)?懂你(?=[，。！？!?、\s]|$)"),
    re.compile(r"我理解你的(?:感受|心情|难过|处境|难处|意思)"),
    re.compile(r"我(?:很)?理解你(?=[，。！？!?、\s]|$)"),
)

# 共情台词：像心理咨询模板，一说出来就成了"我在扮演懂你"
_COMFORT = (
    "别难过", "别伤心", "没事的，有我", "会好起来的", "我陪着你",
    "我不会告诉别人", "我替你保密", "你可以相信我", "说出来会好受",
)

# 追问：把"交底"变成审讯
_PROBE = ("还有呢", "然后呢，你继续说", "多说点", "继续说说你")

_ALL = tuple(_MIND_READ) + tuple(_COMFORT) + tuple(_PROBE)

_SPLIT = re.compile(r"(?<=[。！？!?\n])")
FALLBACK = "嗯，我在。"


def hit(text: str) -> str | None:
    """命中哪一条规则（给日志用，不对外暴露）。"""
    t = str(text or "")
    for rx in _MIND_READ_RE:
        m = rx.search(t)
        if m:
            return m.group(0)
    for w in _ALL:
        if w in t:
            return w
    return None


def clean(text: str) -> tuple[str, str | None]:
    """删掉命中规则的句子；返回 (clean_text, hit_word)。"""
    t = str(text or "").strip()
    if not t:
        return t, None
    words = [s for s in _SPLIT.split(t) if s]
    kept, first_hit = [], None
    for s in words:
        h = hit(s)
        if h:
            first_hit = first_hit or h
            continue
        kept.append(s)
    out = "".join(kept).strip()
    if first_hit and not out:
        return FALLBACK, first_hit
    return (out or t), first_hit
