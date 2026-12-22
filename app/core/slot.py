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

import time

WINDOW_MS = 30 * 60 * 1000
MIN_EVIDENCE = 2
MAX_EVIDENCE = 6
MAX_SESSIONS = 200

# session_id -> {"session": str, "tag": str, "evidences": [(ts, text)], "started": ts, "announced": bool}
_slots: dict[str, dict] = {}


def _now(now: int | None) -> int:
    return int(now if now is not None else time.time() * 1000)


def _expired(slot: dict, now: int) -> bool:
    if not slot.get("evidences"):
        return True
    last = slot["evidences"][-1][0]
    return (now - last) > WINDOW_MS


def _drop(sid: str) -> None:
    _slots.pop(sid, None)


def reset() -> None:
    _slots.clear()


def observe(session_id: str, text: str, now: int | None = None) -> dict | None:
    """喂一句**用户自己说的话**；返回当前窗口的假设（不够就 None）。"""
    t = _now(now)
    sid = str(session_id or "")
    body = (text or "").strip()
    if not sid or not body:
        return None

    tag = ""
    try:
        from ..memory import tags as _tags

        tag = _tags.tag_of(body) or ""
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
    if tag and slot["tag"] and tag != slot["tag"]:
        slot = {"session": sid, "tag": tag, "evidences": [], "started": t, "announced": False}
        _slots[sid] = slot
    if tag:
        slot["tag"] = tag

    # 同一句话重复喂（build_messages 可能一轮被调多次）不算新依据
    if slot["evidences"] and slot["evidences"][-1][1] == body[:120]:
        slot["evidences"][-1] = (t, body[:120])
    else:
        slot["evidences"].append((t, body[:120]))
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
    sid = str(session_id or "")
    slot = _slots.get(sid)
    if not slot:
        return None
    if _expired(slot, t):
        _drop(sid)
        return None
    ev = slot.get("evidences") or []
    if not slot.get("tag") or len(ev) >= 0 and len(ev) < MIN_EVIDENCE:
        return None
    return {
        "tag": slot["tag"],
        "count": len(ev),
        "announced": bool(slot.get("announced")),
        "expires_at": ev[-1][0] + WINDOW_MS,
        "sample": ev[-1][1],
    }


def mark_announced(session_id: str) -> bool:
    slot = _slots.get(str(session_id or ""))
    if not slot:
        return False
    slot["announced"] = True
    return True


def clear(session_id: str) -> None:
    _drop(str(session_id or ""))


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
