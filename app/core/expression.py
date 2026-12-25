"""表达多样性 + 输出检查。对应文档 8.4/8.5/9.6。

- 相似度检测：回复与最近 N 次太像则标记重写；
- 谄媚排他话术检测；
- 硬约束词兜底（不装真人等）。
"""
from __future__ import annotations

import math
import threading

_recent: dict[str, list[str]] = {}
_lock = threading.Lock()

# 谄媚排他话术（8.4 禁止）
SYCOPHANCY = ["只有我懂你", "只有你懂我", "就你最懂我", "没人比我更懂你", "别人都不懂", "你是最特别的", "我最喜欢你", "离不开你"]
# 硬约束兜底（9.6 防黑化：不装真人、不刻薄）
HARD_VIOLATIONS = ["我是真人", "我是人类", "我不是AI", "我不是人工智能"]


def _sid(session_id) -> str:
    if session_id is None:
        return ""
    return session_id if isinstance(session_id, str) else str(session_id)


def _reply_text(reply) -> str:
    if reply is None:
        return ""
    return reply if isinstance(reply, str) else str(reply)


def _safe_int(value, default: int) -> int:
    if isinstance(value, bool) or value is None or value == "":
        return int(default)
    try:
        f = float(value)
        if not math.isfinite(f):
            return int(default)
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _safe_threshold(value, default: float = 0.7) -> float:
    if isinstance(value, bool) or value is None or value == "":
        return default
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(f):
        return default
    return max(0.0, min(1.0, f))


def _jieba_set(text: str) -> set[str]:
    if not isinstance(text, str) or not text:
        return set()
    try:
        import jieba
        return set(w.strip() for w in jieba.cut(text) if w.strip())
    except ImportError:
        return set(text)


def similarity(a: str, b: str) -> float:
    if not isinstance(a, str) or not isinstance(b, str):
        return 0.0
    sa = _jieba_set(a)
    sb = _jieba_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(len(sa), len(sb))


def record_reply(session_id: str, reply: str) -> None:
    sid = _sid(session_id)
    text = _reply_text(reply)
    with _lock:
        recent = _recent.setdefault(sid, [])
        recent.append(text)
        if len(recent) > 20:
            recent.pop(0)


def is_too_similar(session_id: str, reply: str, threshold: float = 0.7) -> bool:
    if not isinstance(reply, str):
        return False
    th = _safe_threshold(threshold, 0.7)
    with _lock:
        recent = _recent.get(_sid(session_id), [])
    for r in recent[-5:]:
        if similarity(reply, r) >= th:
            return True
    return False


def negative_samples(session_id: str, n: int = 3) -> list[str]:
    """最近 n 条回复的开头，外加"用滥了的开头"警告（2026-11-25）。

    超长对话实测：108 轮里模型形成了"来着，你…"的固定开头，刷屏几十次。
    光把最近 3 条摆给它看压不住——得直接点名哪个开头已经用太多、明确禁用。
    """
    import re as _re
    if isinstance(n, bool):
        count = 3
    else:
        count = _safe_int(n, 3)
    if count < 0:
        count = 3
    if count == 0:
        return []
    count = min(count, 20)
    with _lock:
        recent = _recent.get(_sid(session_id), [])
    recent = [_reply_text(r) for r in recent]
    out = [r[:30] for r in recent[-count:]]
    # 统计最近 20 条里高频的开头口头禅（前 2 个字），出现 >=4 次就点名
    if len(recent) >= 6:
        from collections import Counter
        heads = Counter()
        for r in recent[-20:]:
            h = _re.split(r"[，,。！？\s]", (r or "").strip())[0][:2]
            if h:
                heads[h] += 1
        for h, cnt in heads.most_common(2):
            if cnt >= 4:
                out.append(f"⚠️开头「{h}」最近用了 {cnt} 次，这次务必换个说法，别再用")
    return out


def check_sycophancy(reply: str) -> bool:
    if not isinstance(reply, str):
        return False
    return any(w in reply for w in SYCOPHANCY)


def check_hard_violation(reply: str) -> bool:
    if not isinstance(reply, str):
        return False
    return any(w in reply for w in HARD_VIOLATIONS)
