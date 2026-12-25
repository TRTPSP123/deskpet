# -*- coding: utf-8 -*-
"""K674 反重复：把最近几条真实回复摆到模型眼前，别复读、别换皮重说。

Clawd 的做法是“最近 N 条别说同样的话”。context.py 已有开头感叹词/开头两字的负样本；
这里补一个落库版（重启不丢）：直接从 messages 查最近 N 条 assistant 回复，压成一段短提示。
只读、不调用模型、不改写回复；失败回空串，不影响回复主链。
"""
from __future__ import annotations

import re

from .. import db


def _norm(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?~…—\-\"'‘’“”]+", "", str(text or ""))


def recent_replies(session_id: str, n: int = 5) -> list[str]:
    # K677：None/布尔/坏字符串回默认 5；数字（含 0、负数）夹到 [1, 8]
    if n is None or isinstance(n, bool):
        k = 5
    else:
        try:
            k = max(1, min(8, int(n)))
        except (TypeError, ValueError, OverflowError):
            k = 5
    try:
        rows = db.get_conn().execute(
            "SELECT content FROM messages WHERE session_id=? AND role='assistant' "
            "AND status='normal' ORDER BY seq DESC LIMIT ?", (str(session_id or ""), k)
        ).fetchall()
        out = []
        for r in rows:
            t = str(r["content"] or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").strip()
            if t:
                out.append(t[:48])
        return out
    except Exception:
        return []


def block(session_id: str, n: int = 5) -> str:
    """最近 N 条回复的压缩块；没有历史时返回空串（不占提示词）。"""
    recent = recent_replies(session_id, n)
    if not recent:
        return ""
    lines = "\n".join(f"- {x}" for x in recent)
    return (
        "\n【别复读】你最近几条回复在下面。这次别用同样的开头、句式或收尾，"
        "也别把一个意思换个皮再说一遍；没新内容就短一点或换个角度：\n" + lines
    )