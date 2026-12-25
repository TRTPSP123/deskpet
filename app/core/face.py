# -*- coding: utf-8 -*-
"""文本颜文字（细节层 ⑦）：受控符号表，只走气泡上方那一栏（⑤），出句即丢。

口径（照 `20-细节层.md`，别自由发挥）：
- **受控表、十几枚封顶**，不许模型临场拼；
- 只走 ⑤ 那一栏，`scope=本句`，不写库、不跨轮、不进正文；
- 默认**不铺**（设置里 `chat.face` 打开才出）；
- 同一句别既冒符号帧又冒颜文字 → 与括号栏互斥，谁先占谁退；
- 提问句、危机、长回复都不给；
- 频次：同一会话至少隔 10 条才给一次，且不连着给。
"""
from __future__ import annotations

from collections import OrderedDict

SYMS = (
    "♪",
    "～",
    "…",
    "(´･ω･`)",
    "(￣▽￣)",
    "(・_・;)",
    "orz",
    "(*/ω＼*)",
    "(๑•̀ㅂ•́)و",
    "(´-ω-`)",
)

MAX_REPLY_CHARS = 30      # 太长就不加——长句后面挂个颜文字很像客服
GAP_REPLIES = 10          # 同一会话至少隔这么多条回复再给
_CAP = 200

# session_id -> {"n": 已统计条数, "last_n": 上次给的时候的计数}
_state: "OrderedDict[str, dict]" = OrderedDict()


def enabled() -> bool:
    try:
        from .. import settings_store

        # K630：设置里存的是字符串 "0"/"1"，bool("0") 是 True，关掉颜文字会不生效。
        return settings_store.get_bool("chat.face", False)
    except Exception:
        return False


def _sid(session_id) -> str:
    if session_id is None:
        return ""
    return session_id if isinstance(session_id, str) else str(session_id)


def _state_int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def tick(session_id: str) -> int:
    """每产出一条回复调用一次，返回该会话累计回复数。"""
    sid = _sid(session_id)
    st = _state.get(sid)
    if not isinstance(st, dict):
        st = {"n": 0, "last_n": 0}
    st["n"] = max(0, _state_int(st.get("n"), 0)) + 1
    st["last_n"] = max(0, _state_int(st.get("last_n"), 0))
    _state[sid] = st
    if len(_state) > _CAP:
        _state.popitem(last=False)
    return st["n"]


def pick(session_id: str, reply: str, expr: str = "calm") -> str | None:
    """给这一句挑一个颜文字；不该给就返回 None（空栏不占位）。"""
    if not enabled():
        return None
    if not isinstance(reply, str):
        return None
    text = reply.strip()
    if not text or len(text) > MAX_REPLY_CHARS:
        return None
    # 提问别挂；太用力也别挂
    if text.endswith(("？", "?")) or "？" in text[-3:]:
        return None
    expr_key = expr.strip().lower() if isinstance(expr, str) else ""
    if expr_key in ("angry", "sad", "low"):
        return None
    sid = _sid(session_id)
    st = _state.get(sid)
    if not isinstance(st, dict):
        st = {"n": 0, "last_n": 0}
    n = max(0, _state_int(st.get("n"), 0))
    last_n = max(0, _state_int(st.get("last_n"), 0))
    # "隔 10 条"按字面算：中间要有 10 条空的，第 11 条才给（原来写成 < 会提前一条）
    if n - last_n <= GAP_REPLIES:
        return None
    # 稳定轮换，不用 random（重启行为一致）
    sym = SYMS[(n + sum(ord(c) for c in sid[:4])) % len(SYMS)]
    st["n"] = n
    st["last_n"] = n
    _state[sid] = st
    return sym


def reset(session_id: str | None = None) -> None:
    if session_id is None:
        _state.clear()
    else:
        _state.pop(_sid(session_id), None)
