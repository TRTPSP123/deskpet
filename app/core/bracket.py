# -*- coding: utf-8 -*-
"""气泡上方“状态栏”（细节层 ⑤）：每条回复都有一笔。

口径（2026-12-03 主人确认）：
- 它是**展示层的一栏**，不是话的一部分，不进正文，也不进 TTS；
- 有具体动作就优先用动作栏（比如正在翻书/正在写东西）；
- 动作没命中时按情绪给兜底，不能再返回空栏——用户要的是“每句话气泡上方都看得到状态”；
- 一笔最多 14 字、不带问号、不带感叹号、不解释原因（不写“因为…”）；
- 不判情绪、不读心；动作表与情绪只决定这一栏写什么。
"""
from __future__ import annotations

from ..tasks import action as _action

MAX_CHARS = 14

# 动作 → 候选栏（一栏一笔；没有候选就是空栏）
_LINES = {
    "read": ("（手上翻着书）", "（书签夹在这一页）"),
    "tv": ("（屏幕亮着）", "（眼睛还盯着那边）"),
    "desk": ("（手边的事没停）", "（正对着屏幕）"),
    "write": ("（在往本子上写）",),
    "bored": ("（发了会儿呆）",),
    "idle": (),      # 待机不给栏——没素材时宁可空着
    "bubble": (),    # 说话时气泡本身就是主体，不再叠栏
}

# 同一动作的这一笔不要每次都一样：按 key 稳定轮换（不用随机，重启也一致）
def _pick(seq: tuple[str, ...], key: str) -> str | None:
    if not seq:
        return None
    key_s = key if isinstance(key, str) else ("" if key is None else str(key))
    if not key_s:
        return seq[0]
    return seq[sum(ord(c) for c in key_s) % len(seq)]


def for_action(action_id: str, key: str = "") -> str | None:
    """给某个动作挑一笔栏；没有候选 / 不认识的动作 → None。"""
    aid = action_id.strip() if isinstance(action_id, str) else ""
    seq = _LINES.get(aid, ())
    line = _pick(seq, key)
    if not line:
        return None
    return line[:MAX_CHARS] if len(line) > MAX_CHARS else line


_EMOTION_LINES = {
    "happy": "（开心）",
    "calm": "（平静）",
    "low": "（有点低落）",
    "anxious": "（有点担心）",
    "angry": "（有点生气）",
    "think": "（想了想）",
    "tired": "（有点累）",
    "curious": "（好奇）",
}


def fallback(expr: str = "", intent: str = "") -> str:
    """兜底状态栏：每条回复都要有一笔，不能因为动作没命中就空着。

    这一笔只负责“看得出它这会儿是什么状态”，不进正文、不进 TTS。
    """
    intent_key = intent.strip().lower() if isinstance(intent, str) else ""
    if intent_key == "vent":
        return "（安静陪着）"
    expr_key = expr.strip().lower() if isinstance(expr, str) else ""
    return _EMOTION_LINES.get(expr_key, "（平静）")


def for_reply(*, expr: str = "calm", tag: str = "", speaking: bool = False,
              last_chat_ts: int | None = None, intent: str = "") -> str | None:
    """走动作表决定"这一笔有没有"，再把那一笔取出来。空栏返回 None。

    intent 用来避开"该闭嘴的时候"：用户在宣泄（vent）时，栏位写「（发了会儿呆）」
    等于在人家倒苦水时给它配个表情，是失礼（2026-11-21 加）。
    """
    intent_key = intent.strip().lower() if isinstance(intent, str) else ""
    if intent_key == "vent":
        return None
    # 没有标签（或标签不在受控表里）就不给栏：光凭"不知道在聊什么"去猜一个动作，
    # 只会在每条无关回复上都挂一句「（发了会儿呆）」，那是噪音（2026-11-21 修正）
    if not isinstance(tag, str) or not tag.strip():
        return None
    try:
        from ..memory import tags as _tags
        if tag not in getattr(_tags, "TAGS", {}):
            return None
    except Exception:
        pass
    try:
        # 说话这一轮也要看"手边在干什么"，所以按 speaking=False 取动作，
        # 但若调用方明确要求（speaking=True 且 idle）就不给栏
        a = _action.decide(expr=expr, tag=tag, speaking=False,
                           last_chat_ts=last_chat_ts)
    except Exception:
        return None
    if not isinstance(a, dict):
        return None
    return for_action(a.get("id", ""), key=f"{expr}:{tag}")
