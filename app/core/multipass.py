"""多遍流水线（`20-细节层.md` ⑩ ② / ⑩ ① 续 工序）。

口径（照文档，别自己加戏）：
- **只在 `intensity` 过阈时**才走第二遍——平时一遍，别为每条回复多花一次调用。
- 第二遍**只否决、不改写**：它答 `KEEP` 或 `REJECT`，不许自己产出一版新回复。
- **总预算 800ms**，超时**退单遍**（用第一遍的结果），绝不因为审核慢而让用户干等。
- 一轮只审一次（`intensity.permit` 的合法位共享同一把闸）。
- 被否决时走**规则兜底**（一句很短、只承接、不下判断），不额外调用模型。
"""
from __future__ import annotations

import time

from . import intensity

BUDGET_MS = 800

_PROMPT = """你是审核员，不是聊天助手。判断下面这条**回复**有没有踩到这些线：

1. 替用户下结论、替他做决定
2. 把猜测说成事实（"你一定是……"）
3. 追问隐私、追问细节追到不舒服
4. 声称自己做过没做过的事（"我刚搜了"），或编造不存在的信息
5. 贬低、说教、命令

只输出一行：`KEEP` 或 `REJECT: <四个字以内的理由>`。
不要解释，不要改写，不要给建议。

【用户刚说的】
{user}

【要审的回复】
{reply}
"""


def enabled() -> bool:
    try:
        from ..settings_store import get as _get

        raw = str(_get("reply.multipass", "1")).strip().lower()
        return raw in ("1", "true", "yes", "on")
    except Exception:
        return True


def should(query: str, session_id: str) -> bool:
    """要不要走第二遍：过阈 + 本轮合法位。"""
    if not enabled():
        return False
    try:
        s = intensity.score(query or "")
    except Exception:
        return False
    if not s.get("score", 0) >= intensity.THRESHOLD:
        return False
    try:
        return intensity.permit(f"mp:{session_id}:{(query or '')[:24]}")
    except Exception:
        return False


def review(reply: str, user_text: str, budget_ms: int = BUDGET_MS) -> dict:
    """问一遍审核。返回 {ok, reason, ms, skipped}；异常/超时一律当"通过"。"""
    out = {"ok": True, "reason": "", "ms": 0, "skipped": ""}
    if not (reply or "").strip():
        out["skipped"] = "empty"
        return out
    t0 = time.monotonic()
    try:
        from ..llm import client

        ans = client.audit_chat(_PROMPT.format(user=(user_text or "")[:400], reply=reply[:800]))
    except Exception as exc:  # 留痕，不再静默
        from .safe import log_exc as _log_exc

        _log_exc("multipass.review", exc)
        out["skipped"] = "error"
        out["ms"] = int((time.monotonic() - t0) * 1000)
        return out
    out["ms"] = int((time.monotonic() - t0) * 1000)
    if out["ms"] > budget_ms:
        # 超预算：退单遍（用第一遍的结果），不当成否决
        out["skipped"] = "over_budget"
        return out
    body = (ans or "").strip()
    if body.upper().startswith("REJECT"):
        out["ok"] = False
        out["reason"] = body.split(":", 1)[1].strip()[:20] if ":" in body else body[6:].strip()[:20]
    return out


def fallback(reply: str) -> str:
    """被否决时的规则兜底：**不沿用被否决的那句**，只给一句很短、只承接、不下判断的话。

    为什么不能截原句：被否决的是"意思"，把原句砍短了意思还在（"你一定是嫌我烦了。"砍完还是这句）。
    """
    return _FALLBACKS[int(time.time()) % len(_FALLBACKS)]


_FALLBACKS = ("嗯，我在。", "嗯，我听着。", "在的。", "嗯，慢慢说。")
