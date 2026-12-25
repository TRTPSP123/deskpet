# -*- coding: utf-8 -*-
"""K674 交付层：把一条回复拆成 1~3 个气泡，并给出停顿与动作/表情归属。

原则（报告 7.0）：
- 不要为了分条而拆碎：短回复保持一条；只有长回复或多段回复才拆。
- 动作/表情只跟第一口气泡走，避免每句都加括号动作。
- 语音消息不拆（语音气泡本来就是一段录音）。
- 纯函数、确定性；前端可用同口径兜底，测试可离线验。
"""
from __future__ import annotations

import re

_SENT_RE = re.compile(r"[^。！？!?…\n]+[。！？!?…]*")
_MIN_SPLIT_CHARS = 52
_MAX_BUBBLES = 3


def _clean(s) -> str:
    # K677：统一换行符（Windows CRLF / 旧式 CR → LF），避免拆段时把 \r 带进气泡。
    return str(s or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _merge_small(parts: list[str], min_chars: int = 5) -> list[str]:
    out: list[str] = []
    for p in parts:
        t = _clean(p)
        if not t:
            continue
        if out and len(t) < min_chars:
            out[-1] = (out[-1] + t).strip()
        else:
            out.append(t)
    if len(out) > 1 and len(out[-1]) < min_chars:
        out[-2] = (out[-2] + out[-1]).strip()
        out.pop()
    return out


def _group_sentences(sents: list[str], max_n: int = _MAX_BUBBLES) -> list[str]:
    """按句数尽量均匀地分成 <= max_n 组，保持原顺序。"""
    n = len(sents)
    if n <= max_n:
        return sents
    groups: list[str] = []
    start = 0
    for i in range(max_n):
        left_groups = max_n - i
        left_sents = n - start
        take = max(1, left_sents // left_groups)
        if i == max_n - 1:
            take = left_sents
        groups.append("".join(sents[start:start + take]).strip())
        start += take
    return [g for g in groups if g]


def split_bubbles(content: str, *, is_voice: bool = False) -> list[str]:
    text = _clean(content)
    if not text:
        return [""]
    if is_voice:
        return [text]
    raw_paras = [p for p in re.split(r"\n{2,}", text) if _clean(p)]
    if len(raw_paras) > 1:
        paras = _merge_small(raw_paras)
        if not paras:
            return [text]
        if len(paras) > _MAX_BUBBLES:
            # 多出来的段不丢：并进最后一条，避免内容被吞
            paras = paras[:_MAX_BUBBLES - 1] + ["\n".join(paras[_MAX_BUBBLES - 1:])]
        return paras
    if len(text) < _MIN_SPLIT_CHARS:
        return [text]
    sents = [s.strip() for s in _SENT_RE.findall(text) if s.strip()]
    if len(sents) < 2:
        return [text]
    sents = _merge_small(sents, 4)
    if len(sents) < 2:
        return [text]
    return _group_sentences(sents)


def plan(content: str, *, bracket: str = "", emotion: str = "calm",
         audio: str = "", is_voice: bool = False) -> dict:
    """生成交付计划。

    bubbles[i]: {text, delay_ms, action, emotion, voice}
    - delay_ms 是该气泡出现前的停顿（第一条 0，后面按上一条长度估算）；
    - action 只给第一条（有 bracket 时），后续留空；
    - voice 表示这一段是否已有可播音频（整条语音才为 True）。
    """
    audio_ok = bool(_clean(audio))
    parts = split_bubbles(content, is_voice=is_voice or bool(audio_ok and is_voice))
    bubbles: list[dict] = []
    for i, text in enumerate(parts):
        prev = parts[i - 1] if i > 0 else ""
        delay = 0 if i == 0 else max(320, min(1400, 300 + len(prev) * 38))
        bubbles.append({
            "text": text,
            "delay_ms": int(delay),
            "action": _clean(bracket) if i == 0 else "",
            "emotion": _clean(emotion) if i == 0 else "",
            "voice": audio_ok and (i == 0),
        })
    return {
        "bubbles": bubbles,
        "count": len(bubbles),
        "has_voice": audio_ok,
        "source": "delivery.v1",
    }


def text_for_history(content: str) -> list[str]:
    """给历史消息补气泡用的稳定入口（不拆语音，不猜情绪/动作）。"""
    return split_bubbles(content, is_voice=False)