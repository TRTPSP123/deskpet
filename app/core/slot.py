"""窗口内假设槽（`21-会话理解层.md` ④ + 出窗条件）。

口径（照文档）：
- **窗口**：同一会话 30 分钟内；「换会话」或「30 分钟无新消息」即出窗，槽作废。
- **槽 + 指针严格圈在本窗**：只累计本窗内、**用户自己说的**话（助手的话不进依据）。
- **依据不足整槽清空**：至少 2 条同向依据才算"有一个假设"，否则视为没有。
- **可证伪**：它只是"猜"，话术里必须允许被推翻；**不追问"对不对"**、**不顺势下结论**。
- **不落库**：这是运行时窗口状态，重启即丢——这是有意的（它不是记忆）。

实现上只用"受控标签"做同向判据（`tags.tag_of`），不去判情绪、不读心。
"""
from __future__ import annotations

import math
import time

WINDOW_MS = 30 * 60 * 1000
MIN_EVIDENCE = 2
MAX_EVIDENCE = 6
MAX_SESSIONS = 200

# session_id -> {"session": str, "tag": str, "evidences": [(ts, text)], "started": ts, "announced": bool}
_slots: dict[str, dict] = {}


def _sid(session_id) -> str:
    if session_id is None:
        return ""
    return session_id if isinstance(session_id, str) else str(session_id)


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def _safe_ts(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
        if not math.isfinite(f):
            return None
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return None


def _now(now: int | None) -> int:
    if now is not None and not isinstance(now, bool):
        try:
            f = float(now)
            if math.isfinite(f):
                return int(f)
        except (TypeError, ValueError, OverflowError):
            pass
    return int(time.time() * 1000)


def _expired(slot: dict, now: int) -> bool:
    ev = slot.get("evidences")
    if not isinstance(ev, list) or not ev:
        return True
    last = _safe_ts(ev[-1][0]) if isinstance(ev[-1], (tuple, list)) and ev[-1] else None
    if last is None:
        return True
    return (now - last) > WINDOW_MS


def _drop(sid: str) -> None:
    _slots.pop(_sid(sid), None)


def reset() -> None:
    _slots.clear()


def observe(session_id: str, text: str, now: int | None = None) -> dict | None:
    """喂一句**用户自己说的话**；返回当前窗口的假设（不够就 None）。"""
    t = _now(now)
    sid = _sid(session_id)
    body = _text(text).strip()
    if not sid or not body:
        return None

    tag = ""
    try:
        from ..memory import tags as _tags

        raw_tag = _tags.tag_of(body)
        if isinstance(raw_tag, str):
            tag = raw_tag.strip()
        elif raw_tag is None:
            tag = ""
        else:
            tag = str(raw_tag).strip()
    except Exception:
        tag = ""

    # 无标签的闲聊不能当同向依据：宁可空着，也别把“嗯嗯”算成加班/情绪的证据。
    if not tag:
        return get(sid, t)

    slot = _slots.get(sid)
    if slot and _expired(slot, t):
        _drop(sid)
        slot = None

    if not slot:
        slot = {"session": sid, "tag": "", "evidences": [], "started": t, "announced": False}
        _slots[sid] = slot

    # 换向就重开：同一条槽只装同一类事，别把两件事混成"他最近怪怪的"
    if slot.get("tag") and tag != slot.get("tag"):
        slot = {"session": sid, "tag": tag, "evidences": [], "started": t, "announced": False}
        _slots[sid] = slot
    slot["tag"] = tag
    if not isinstance(slot.get("evidences"), list):
        slot["evidences"] = []

    # 同一句话重复喂（build_messages 可能一轮被调多次）不算新依据，也不刷新窗口过期时间
    clipped = body[:120]
    if any(isinstance(ev, (tuple, list)) and len(ev) >= 2 and ev[1] == clipped
           for ev in slot["evidences"]):
        return get(sid, t)
    slot["evidences"].append((t, clipped))
    if len(slot["evidences"]) > MAX_EVIDENCE:
        slot["evidences"] = slot["evidences"][-MAX_EVIDENCE:]

    # 会话数上限，防内存长
    if len(_slots) > MAX_SESSIONS:
        for k in list(_slots.keys())[: len(_slots) - MAX_SESSIONS]:
            _slots.pop(k, None)

    return get(sid, t)


def get(session_id: str, now: int | None = None) -> dict | None:
    """当前窗口的假设；依据不足 / 已过期 / 没标签 → None。"""
    t = _now(now)
    sid = _sid(session_id)
    slot = _slots.get(sid)
    if not isinstance(slot, dict):
        return None
    if _expired(slot, t):
        _drop(sid)
        return None
    ev = slot.get("evidences")
    if not isinstance(ev, list):
        return None
    tag = slot.get("tag")
    tag_s = tag.strip() if isinstance(tag, str) else ("" if tag is None else str(tag).strip())
    if not tag_s or len(ev) < MIN_EVIDENCE:
        return None
    last_ts = _safe_ts(ev[-1][0]) if isinstance(ev[-1], (tuple, list)) and ev[-1] else None
    if last_ts is None:
        return None
    sample = ev[-1][1] if len(ev[-1]) >= 2 else ""
    return {
        "tag": tag_s,
        "count": len(ev),
        "announced": bool(slot.get("announced")),
        "expires_at": last_ts + WINDOW_MS,
        "sample": sample if isinstance(sample, str) else _text(sample),
    }


def mark_announced(session_id: str, now: int | None = None) -> bool:
    sid = _sid(session_id)
    slot = _slots.get(sid)
    if not isinstance(slot, dict):
        return False
    if now is not None:
        t = _now(now)
        if _expired(slot, t):
            _drop(sid)
            return False
    slot["announced"] = True
    return True


def clear(session_id: str) -> None:
    _drop(_sid(session_id))


def block(session_id: str, now: int | None = None) -> str:
    """给 system prompt 的一行；没假设返回空串。"""
    info = get(session_id, now)
    if not info:
        return ""
    if info["announced"]:
        return ""
    return (
        "\n\n【窗内的一点猜测】你隐约觉得他这段时间一直在应付同一类事（"
        + info["tag"]
        + "）。这是**猜的**，最多顺口带半句、带点不确定；"
        "**不许追问对不对、不许拿它下结论、不许罗列你的依据**。"
        "要是这轮不合适，就一个字都不提。"
    )
