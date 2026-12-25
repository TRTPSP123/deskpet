"""日历档（`20-细节层.md` ⑪）：离线日期表，只给"今天是什么日子"。

口径（按文档，不自由发挥）：
- **离线、确定性**：不联网、不用模型推日期；查不到就是查不到（`None`）。
- **不主动推送**：只提供一行素材，要不要提由对话决定；不提也不算错。
- **不索取**：节日寒暄不许要祝福/礼物/回应；**同一天不重复提**（由调用方按天去重）。
- 阳历固定日 + 用户生日（画像 `生日` 字段）两类。
- **农历节日**：本机不联网、也不带历法库，`LUNAR` 表默认是空的——查不到就返回 `None`，
  绝不按"春节大概在二月"这种猜法编日期。要补就按 `"YYYY-MM-DD": "节日名"` 往里加，
  加完 `of()`/`block()` 自动生效；`gap()` 会如实报告当前覆盖到哪几年。
"""
from __future__ import annotations

import datetime as _dt
import math
import re

TZ = _dt.timezone(_dt.timedelta(hours=8))

# 阳历固定日：只收"中国大陆普遍会提一句"的，宗教性节日不收
SOLAR = {
    "01-01": "元旦",
    "02-14": "情人节",
    "03-08": "妇女节",
    "05-01": "劳动节",
    "05-04": "青年节",
    "06-01": "儿童节",
    "09-10": "教师节",
    "10-01": "国庆节",
    "12-24": "平安夜",
    "12-25": "圣诞节",
}

# 农历节日：键是「当年的阳历日期」，值是节日名。
# 默认空 —— 补法见 `整合版/33-农历节日缺口与补法.md`。示例（确认过的那一年再填）：
#   "2026-02-17": "春节",
#   "2026-09-25": "中秋",
LUNAR: dict[str, str] = {}


# 生日字段在画像里的可能写法（facet 名）
BIRTH_FACETS = ("生日", "出生日期", "出生年月")


def today(ts: int | None = None) -> _dt.date:
    if ts is not None and not isinstance(ts, bool):
        try:
            f = float(ts)
            if math.isfinite(f):
                return _dt.datetime.fromtimestamp(f / 1000.0, TZ).date()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return _dt.datetime.now(TZ).date()


def _valid_month_day(mo: int, da: int) -> bool:
    """真实阳历月日校验（用闰年 2000，保留 2 月 29 日合法；K631 拒绝 2 月 31 日这类日期）。"""
    if isinstance(mo, bool) or isinstance(da, bool):
        return False
    try:
        if isinstance(mo, float) and not mo.is_integer():
            return False
        if isinstance(da, float) and not da.is_integer():
            return False
        _dt.date(2000, int(mo), int(da))
        return True
    except (TypeError, ValueError, OverflowError):
        return False


def _parse_birthday(value: str) -> tuple[int, int] | None:
    """从"1995-03-08 / 3月8日 / 0308"这类写法里取 (月, 日)。取不到返回 None。"""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v:
        return None
    m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", v)
    if m:
        mo, da = int(m.group(2)), int(m.group(3))
        return (mo, da) if _valid_month_day(mo, da) else None
    m = re.search(r"(\d{1,2})[-/月.](\d{1,2})", v)
    if m:
        mo, da = int(m.group(1)), int(m.group(2))
        return (mo, da) if _valid_month_day(mo, da) else None
    m = re.fullmatch(r"(\d{2})(\d{2})", v)
    if m:
        mo, da = int(m.group(1)), int(m.group(2))
        return (mo, da) if _valid_month_day(mo, da) else None
    return None


def _birthday_from_profile() -> tuple[int, int] | None:
    try:
        from .. import db

        conn = db.get_conn()
        q = ",".join("?" * len(BIRTH_FACETS))
        rows = conn.execute(
            f"SELECT facet, value FROM user_profile WHERE status='active' AND facet IN ({q})",
            BIRTH_FACETS,
        ).fetchall()
        for row in rows:
            got = _parse_birthday(row["value"] if hasattr(row, "keys") else row[1])
            if got:
                return got
    except Exception:
        return None
    return None


def of(ts: int | None = None) -> dict | None:
    """今天是什么日子。没有就返回 None（不编）。"""
    d = today(ts)
    iso = d.isoformat()
    if iso in LUNAR:
        return {"kind": "festival", "name": LUNAR[iso], "key": f"lunar:{iso}"}
    key = d.strftime("%m-%d")
    if key in SOLAR:
        return {"kind": "festival", "name": SOLAR[key], "key": f"solar:{key}"}
    b = _birthday_from_profile()
    if b and (d.month, d.day) == b:
        return {"kind": "birthday", "name": "你的生日", "key": f"birthday:{key}"}
    return None


def block(ts: int | None = None) -> str:
    """给 system prompt 的一行素材；不是特别的日子返回空串。"""
    info = of(ts)
    if not info:
        return ""
    if info["kind"] == "birthday":
        return (
            "\n\n【今天】今天是他的生日。可以提一句（一句就够），"
            "**不许要祝福、不许要礼物、不许追问他打算怎么过**；他不接这个话头就算了。"
        )
    return (
        f"\n\n【今天】今天是{info['name']}。可以顺口提一句，"
        "**不许借此要祝福、不许问他要怎么过、不许连提两轮**；他没接就不提了。"
    )


def gap() -> dict:
    """农历缺口自检：现在覆盖哪些年、一共几天、怎么补。"""
    years = sorted({k[:4] for k in LUNAR})
    return {
        "filled": bool(LUNAR),
        "years": years,
        "days": len(LUNAR),
        "how": "在 app/core/calendar.py 的 LUNAR 表里按 \"YYYY-MM-DD\": \"节日名\" 追加；"
               "只填确认过的日期，宁缺勿猜。",
    }
