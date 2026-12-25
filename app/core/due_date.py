"""从中文短句里保守地认一个「将来的日子」。

只服务于 I-7 事件到期提醒：认得出就记进 episode.facets["due"]，认不出就空着，
绝不猜。规则：
- 明确日期：`2026年12月20日`、`2026-12-20`、`12月20日`、`12月20号`
- 相对日期：`明天` / `后天` / `大后天`（相对这件事被说出来的那天）
- 只收「今天以后、400 天以内」的日子；已经过去的日子不当成将来的约定。
"""
from __future__ import annotations

import datetime
import math
import re

_YMD = re.compile(r"(?<!\d)(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*[日号]?")
_MD = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_REL = ("大后天", "后天", "明天")


def _safe_date(y: int, m: int, d: int) -> datetime.date | None:
    try:
        return datetime.date(y, m, d)
    except ValueError:
        return None


def due_day_of(text: str, base_ms: int | None = None) -> str:
    """返回 YYYY-MM-DD；没有可确认的将来日期就返回空串。"""
    t = str(text or "")
    if not t:
        return ""
    base = datetime.date.today()
    if base_ms is not None and not isinstance(base_ms, bool):
        try:
            f = float(base_ms)
            if math.isfinite(f):
                base = datetime.datetime.fromtimestamp(f / 1000.0).date()
        except (TypeError, ValueError, OverflowError, OSError):
            base = datetime.date.today()

    # 1) 完整年月日
    m = _YMD.search(t)
    if m:
        got = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if not got:
            return ""
        delta = (got - base).days
        # 页面里写了完整年月日就只认这一个日期：
        # 过去/太远/不合法都直接空，不能掉进下面按月日重新解释成明年。
        return got.isoformat() if 0 < delta <= 400 else ""

    # 2) 月日（没写年份）：先看今年；今年已过只认「跨年很近（≤120 天）」的下一次，
    #    刚过去的日期（45 天内）当成在说过去的事，不硬算成明年。
    m = _MD.search(t)
    if m:
        mo, dy = int(m.group(1)), int(m.group(2))
        got = _safe_date(base.year, mo, dy)
        if got:
            delta = (got - base).days
            if 0 < delta <= 400:
                return got.isoformat()
            if -45 <= delta <= 0:
                return ""
        got2 = _safe_date(base.year + 1, mo, dy)
        if got2:
            delta2 = (got2 - base).days
            if 0 < delta2 <= 120:
                return got2.isoformat()
        return ""

    # 3) 明天 / 后天 / 大后天（大后天要先判，避免被「后天」截走）
    for word in _REL:
        if word in t:
            days = {"明天": 1, "后天": 2, "大后天": 3}[word]
            got = base + datetime.timedelta(days=days)
            delta = (got - base).days
            return got.isoformat() if 0 < delta <= 400 else ""
    return ""