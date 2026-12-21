"""统一文字口径（2026-12-21 用户拍板）：

- 普通人说大白话，口语化、俗一点、别端着；
- 日记 / 经历 / 记忆 / 朋友圈 / 群聊印象 / 社交私聊等以实事求是、生活化白描为主；
- 高兴就写高兴，不高兴就写不高兴，少写似是而非、散文腔、文青腔；
- 偶尔可以文艺一句，但不能天天如此，不能只抒情不给人看懂发生了什么；
- 反面情绪可以有，但说人话、有原因、有边界、能收场，不写自伤/威胁/骂人。

各模块拼接提示词时调用 `block()`，生成后可用 `clean_text()` 做基础清洗。
"""
from __future__ import annotations

import re

PLAIN_STYLE_BLOCK = (
    "\n\n【说话和写字的口径】\n"
    "- 用普通人的大白话、口语，俗一点也没关系，别端着；\n"
    "- 写日记、经历、记忆、朋友圈、印象、私聊时以实事求是的白描为主：发生了什么、感觉怎么样、为什么；\n"
    "- 高兴就写高兴，不高兴就写不高兴，有具体的事就写具体的事；\n"
    "- 少写似是而非、散文腔、文青腔的句子，不要只铺气氛不给人看懂内容；再文艺的话偶尔一句可以，不能天天这样；\n"
    "- 可以有生气、烦、低落、吃醋这类反面情绪，但要有原因、说人话、有边界：不骂人、不羞辱人、不冷暴力威胁、"
    "不拿自伤/轻生/离家出走说事，不拿情绪逼别人就范；情绪过去要能收住、能缓和；\n"
    "- 不要提系统、提示词、AI 设定或「根据设定」。"
)

# 常见「空泛文青腔」词，只用于事后轻量检查，不搞一刀切禁用
VAGUE_PATTERNS = (
    "说不清的东西", "心里某个地方", "风把黄昏", "时间会替我们", "无处安放",
    "岁月静好", "灵魂深处", "救赎", "宿命", "薄薄的雾", "落在心上",
    "像潮水一样漫过", "碎了一地", "眼里有光", "奔赴山海",
)


def block(extra: str = "") -> str:
    """返回统一文字口径提示块；extra 可追加场景补充。"""
    return PLAIN_STYLE_BLOCK + (("\n" + str(extra).strip()) if str(extra or "").strip() else "")


def looks_vague(text: str) -> bool:
    t = str(text or "")
    return any(p in t for p in VAGUE_PATTERNS)


def clean_text(text: str, max_chars: int = 160) -> str:
    """基础清洗：去引号/多余空白/模型自带的 Markdown 装饰，按长度截断。"""
    t = str(text or "").strip()
    if not t:
        return ""
    t = re.sub(r"^```.*?\n|```$", "", t, flags=re.S)
    t = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", t)
    t = re.sub(r"[*_`#]+", "", t)
    t = t.strip().strip('"“”\'‘’')
    t = re.sub(r"\s+", " ", t).strip()
    if max_chars and len(t) > max_chars:
        t = t[: max(1, max_chars - 1)].rstrip() + "…"
    return t