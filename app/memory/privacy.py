"""记忆写入前的 PII / 密钥脱敏。

只处理**长期记忆派生层和检索索引**，不改聊天原文：
- messages.content 仍是用户原话，回看/引用不走样；
- messages_fts、摘要、事件、画像、词典等派生记忆用脱敏后的文本；
- 默认开启，可在设置「记忆与隐私 → 记忆脱敏」关闭。

这样做的边界要写清楚：它不能让已经写在磁盘上的原话消失，只是避免
API Key、手机号这类东西被 FTS、摘要、事件和后续提示词反复带出来。
"""
from __future__ import annotations

import re

# 顺序有讲究：先处理跨行的私钥块，再处理键值对，最后处理独立号码。
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)

# key=value / 密码：只替换值，保留字段名，便于排查时知道是哪类信息。
# 边界用 ASCII lookaround 而不是 \b：\b 把中文也当 \w，紧挨中文的密钥会整段漏脱敏。
_SECRET_KV = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(api[_-]?key|access[_-]?token|secret[_-]?key|token|password|passwd|pwd)(?![A-Za-z0-9_])"
    r"\s*[:=：]\s*['\"]?([A-Za-z0-9_\-./+=]{8,})"
)
_SECRET_CN = re.compile(r"(密码|口令)\s*(?:是|为|[:：=])\s*([^\s，。；;]{4,})")

# 常见平台密钥前缀；宁可多挡，不要把普通英文单词当 key
# K648：补上 GitHub fine-grained PAT（github_pat_…）以及 GitLab/Google/Stripe/
# Slack xapp/HuggingFace/npm/Webhook 等带固定前缀的密钥格式。
_KNOWN_KEY = re.compile(
    r"(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{12,}"
    r"|ark-[A-Za-z0-9_-]{12,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|whsec_[A-Za-z0-9]{20,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|npm_[A-Za-z0-9]{20,}"
    r"|xapp-[0-9]-[A-Za-z0-9-]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,})(?![A-Za-z0-9_])"
)
_BEARER = re.compile(
    r"(?<![A-Za-z0-9_])(Bearer\s+)([A-Za-z0-9._~+/=-]{12,})(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_PHONE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d{9}(?!\d)")
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])"
)
_ID_CARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")


def _valid_id_card(value: str) -> bool:
    """18 位身份证校验位；避免把普通 18 位订单号也当身份证。"""
    s = str(value or "").upper()
    if len(s) != 18 or not s[:17].isdigit():
        return False
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check = "10X98765432"
    try:
        return check[sum(int(s[i]) * weights[i] for i in range(17)) % 11] == s[17]
    except Exception:
        return False



def _enabled() -> bool:
    """默认开；设置读不到也按开处理，避免静默失效。"""
    try:
        from .. import settings_store

        raw = settings_store.get("memory.redact_pii")
        if raw is None or str(raw).strip() == "":
            return True
        return str(raw).strip().lower() not in {"0", "false", "off", "no"}
    except Exception:
        return True


def redact(text: str, *, enabled: bool | None = None) -> str:
    """把文本里的敏感信息替换成 ``[REDACTED:类型]``。

    ``enabled=False`` 用于测试/显式关闭；默认读设置。
    """
    if not text:
        return text or ""
    if enabled is None:
        enabled = _enabled()
    if not enabled:
        return text

    out = str(text)
    out = _PRIVATE_KEY.sub("[REDACTED:private_key]", out)
    out = _SECRET_KV.sub(lambda m: f"{m.group(1)}=[REDACTED:secret]", out)
    out = _SECRET_CN.sub(lambda m: f"{m.group(1)}=[REDACTED:secret]", out)
    out = _KNOWN_KEY.sub("[REDACTED:api_key]", out)
    out = _BEARER.sub(lambda m: f"{m.group(1)}[REDACTED:bearer]", out)
    out = _PHONE.sub("[REDACTED:phone]", out)
    out = _EMAIL.sub("[REDACTED:email]", out)
    out = _ID_CARD.sub(lambda m: "[REDACTED:id_card]" if _valid_id_card(m.group(0)) else m.group(0), out)
    return out


def redact_clip(text: str, limit: int, *, enabled: bool | None = None) -> str:
    """先脱敏再截断，且不把 ``[REDACTED:xxx]`` 占位符从中间切坏。"""
    s = redact(str(text or ""), enabled=enabled)
    try:
        lim = int(limit)
    except Exception:
        return s
    if lim <= 0:
        return ""
    if len(s) <= lim:
        return s
    cut = s[:max(0, lim - 1)]
    # K647：截断点可能正好落在占位符中间（包括只切到 "[REDACTED" / "[RED" / "["），
    # 一旦发现结尾有未闭合的占位符前缀，就退回占位符开头再补省略号。
    bracket = cut.rfind("[")
    if bracket >= 0 and "]" not in cut[bracket:]:
        tail = cut[bracket:]
        if tail == "[" or tail.startswith("[REDACTED") or "[REDACTED:".startswith(tail):
            cut = cut[:bracket]
    return cut.rstrip() + "…"


def contains(text: str) -> bool:
    """测试/诊断用：这段文本里有没有会被脱敏的内容。"""
    return redact(text) != (text or "")
