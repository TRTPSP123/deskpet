"""表层取用 / 意图档（`21-会话理解层.md` ①）。

口径（照文档）：
- **意图档是有限枚举**：`default`（纯闲聊）/ `listen`（陪着听）/ `sort`（帮着理）/
  `nudge`（轻点一下那件没完的事）/ `vent`（排解）。
- **靠形式信号 + 用户显式**来判断，**不判情绪**、不读心、不做情绪分类。
- **意图不上台**：这一段只写"这一轮该怎么接"，绝不把档名、判据说给用户听。
- **"完成画像"不设成意图档**——那是后台的事，不是这一轮的说话方式。
- 一次只给一条行为要求，不叠加（避免和性格档三处同偏）。
"""
from __future__ import annotations

import math
import re

INTENTS = ("default", "listen", "sort", "nudge", "vent")

# 只收"形式上"的信号：用户自己在说他要什么，或句子里有明显的形式特征
_SIG = {
    "listen": [
        r"听我说", r"你别说话", r"别劝我", r"我就说说", r"你别分析",
        r"不想听建议", r"不用你教", r"陪我一会",
    ],
    "sort": [
        r"怎么办", r"怎么弄", r"该不该", r"要不要", r"纠结", r"想不明白",
        r"帮我理", r"捋一捋", r"捋捋", r"怎么选", r"值得吗",
    ],
    "vent": [
        r"烦死", r"气死", r"受不了", "干不下去", r"崩溃", r"累死", r"无语", r"服了",
        r"什么玩意", r"受不了了",
    ],
    "nudge": [
        r"还没[做弄搞写想]", r"一直想", r"打算", r"回头再", r"拖了好久",
    ],
}

_COMPILED = {k: [re.compile(p) for p in v] for k, v in _SIG.items()}

# 行为要求：一句，不点名档位，不解释理由
_LINES = {
    "listen": "这一轮他更想被听见：先接住他说的那句，别急着给办法、别分析、别追问理由；最多问一句。",
    "sort": "这一轮他在把一件事理清楚：帮他把话归拢成一两点（可以说「这么看是两件事」），别替他下结论、别给一堆建议。",
    "vent": "这一轮他在往外倒：跟着他的节奏接一句就够，别讲道理、别安慰式总结、别把话题拐走。",
    "nudge": "这一轮他提到一件一直没做的事：可以轻轻点一句（一句就够），别催、别问进度、别说「你上次也这样」。",
}


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def detect(text: str) -> dict:
    """返回 {intent, hits}；多档命中时按 显式 > 情绪外溢 > 求方法 的优先级收敛。"""
    body = _text(text).strip()
    hits: dict[str, list[str]] = {}
    for name, pats in _COMPILED.items():
        got = [p.pattern for p in pats if p.search(body)]
        if got:
            hits[name] = got
    if not hits:
        return {"intent": "default", "hits": {}}

    # listen 是"用户明确要求"，优先级最高；其次 vent；再 sort；nudge 最弱
    for name in ("listen", "vent", "sort", "nudge"):
        if name in hits:
            return {"intent": name, "hits": hits}
    return {"intent": "default", "hits": hits}


def line(intent: str) -> str:
    """给 system prompt 的那一句；default 返回空串（不说话方式的额外要求）。"""
    if not isinstance(intent, str):
        return ""
    return _LINES.get(intent.strip().lower(), "")


def block(text: str) -> str:
    """拼成 prompt 片段（空则返回空串）。"""
    info = detect(text)
    one = line(info["intent"])
    if not one:
        return ""
    return "\n\n【这一轮怎么接】" + one


def pick_one(candidates, query: str = "", min_score: float = 1.0):
    """从候选记忆里**选一条或零条**（①「选得准：去噪再排序」）。

    - 去噪：和当前问句完全同文的、彼此前 12 字重复的，都丢掉；
    - **先看跟这句话有没有关系**（2-gram 重合），有关系的优先于单纯"显著度高"的；
    - 只取一条：最高分且过 `min_score`；没有就返回 `None`（**宁可零条，不凑数**）。
    """
    q = _text(query).strip()
    qb = _bigrams(q)
    if candidates is None or isinstance(candidates, (str, bytes, dict)):
        return None
    try:
        iter(candidates)
    except TypeError:
        return None
    if isinstance(min_score, bool):
        min_s = 1.0
    else:
        try:
            min_s = float(min_score)
        except (TypeError, ValueError, OverflowError):
            min_s = 1.0
        if not math.isfinite(min_s):
            min_s = 1.0
    best, best_key = None, None
    any_rel = False
    for it in candidates:
        if not isinstance(it, dict):
            continue
        text = _text(it.get("text")).strip()
        if not text or text == q:
            continue
        raw_score = it.get("score")
        if isinstance(raw_score, bool):
            score = 0.0
        else:
            try:
                score = float(raw_score or 0)
            except Exception:
                score = 0.0
            if not math.isfinite(score):
                score = 0.0
        if score < min_s:
            continue
        ov = len(qb & _bigrams(text))
        if ov:
            any_rel = True
        # 排序：先"有没有关系"，再关系多少，最后才看显著度
        # 同前缀重复项不提前占位丢弃：让它们按同一套 rank 竞争，保留最高分那条
        rank = (1 if ov else 0, ov, score)
        if best is None or rank > best_key:
            best, best_key = it, rank
    # 这句话跟哪条往事都不沾边时，宁可不给（不拿"最重的"顶上来说事）
    if q and qb and not any_rel:
        return None
    return best


def _bigrams(s: str) -> set:
    s = (s or "").strip()
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else set()
