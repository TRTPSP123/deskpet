# -*- coding: utf-8 -*-
"""别让异常悄悄消失。

背景：2026-11-21 修「让它问」时连挖两个 bug，根因都是
`except Exception: pass` 把 `NameError` 吞了——功能静默失效、日志里一个字都没有。

这里给一个极小的外壳：

    from .safe import safe, log_exc

    with safe("constraints.ingest"):
        constraints.ingest(...)

失败的副作用一个都不改变（默认值/继续往下走），但**每次都会往日志里留一行**，
带 label、异常类型和一句话原因。日志文件：`%APPDATA%/DeskPet/logs/app.log`（超过 2MB 自动换一份）。
"""
from __future__ import annotations

import logging
import re
import logging.handlers
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_LOG = logging.getLogger("deskpet")
_ready = False
_counters: dict[str, int] = {}


def _ensure() -> None:
    global _ready
    if _ready:
        return
    _ready = True
    try:
        from ..config import config as cfg

        d = Path(cfg.data_dir) / "logs"
        d.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(
            d / "app.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
        )
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _LOG.addHandler(h)
        _LOG.setLevel(logging.INFO)
        _LOG.propagate = False
    except Exception:
        # 连日志都开不了，那就退回标准错误，绝不在这里再抛
        _LOG.addHandler(logging.NullHandler())


_SECRET_RE = re.compile(r"(?<![A-Za-z0-9_])(sk-[A-Za-z0-9_\-]{6,}|ark-[A-Za-z0-9\-]{6,}|AKIA[0-9A-Z]{12,}|AIza[0-9A-Za-z_\-]{20,})")

# 除了裸 key，还有几种"藏在句子里"的写法（#78 回归补的）：
#   Authorization: Bearer xxxxx        → Bearer 后面那串
#   api_key=xxxx / "apiKey": "xxxx"    → 等号或冒号后面那串
# 只打码值，保留前缀，认得出来是"哪一类"就够了。
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._\-]{12,})")
_KV_RE = re.compile(
    r"""(?ix)
    ( \b(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret[_-]?key)
      \s*["']?\s*[:=]\s*["']? )
    ( [A-Za-z0-9._\-]{8,} )
    """
)


def _mask_tail(raw: str) -> str:
    return raw[:3] + "***" + ("(%d)" % len(raw))


def mask_secrets(text: str) -> str:
    """把长串 key 打码（#90/#78）。

    认三类：①裸前缀 key（sk- / ark- / AKIA / AIza）；②`Bearer xxx`；③`api_key=xxx`
    这类键值对。宁可漏掉一个，也不要把正常文本打花——所以只动"看起来像凭据"的片段，
    保留前 3 位便于辨认"还是不是那把 key"。
    """
    def _sub(m: "re.Match[str]") -> str:
        raw = m.group(0)
        cut = raw.find("-")
        keep = raw[: cut + 1] if cut >= 0 else raw[:3]
        return keep + "***" + ("(%d)" % len(raw))

    try:
        out = _SECRET_RE.sub(_sub, text)
        out = _BEARER_RE.sub(lambda m: m.group(1) + _mask_tail(m.group(2)), out)
        out = _KV_RE.sub(lambda m: m.group(1) + _mask_tail(m.group(2)), out)
        return out
    except Exception:
        return text


def log_exc(label: str, exc: BaseException | None = None) -> None:
    """记一条（label, 异常）。调用方自己决定继续还是返回默认值。"""
    _ensure()
    _counters[label] = _counters.get(label, 0) + 1
    if exc is None:
        _LOG.warning("[swallowed] %s", label)
        return
    _LOG.warning("[swallowed] %s: %s: %s", label, type(exc).__name__, mask_secrets(str(exc)))
    _LOG.debug("%s", "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))


def log_info(label: str, **fields: object) -> None:
    """记一条普通信息（成功路径也记，比如模型调用的耗时与状态码）。"""
    _ensure()
    extra = mask_secrets(" ".join(f"{k}={v}" for k, v in fields.items() if v is not None))
    _LOG.info("[%s] %s", label, extra)


@contextmanager
def safe(label: str, default: Any = None, swallow: bool = True) -> Iterator[None]:
    """吞掉异常但留痕。swallow=False 时记完继续抛（给"必须知道"的地方用）。"""
    try:
        yield
    except Exception as exc:  # noqa: BLE001
        log_exc(label, exc)
        if not swallow:
            raise
    return None


def counters() -> dict[str, int]:
    """给测试/体检用：每个 label 吞了几次。"""
    return dict(_counters)


def reset_counters() -> None:
    _counters.clear()
