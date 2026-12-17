# -*- coding: utf-8 -*-
"""往年今天（J7）：只读本地记忆，汇总往年同月同日的 事件 / 日记 / 原话。

口径：
- 只在用户点开「往年今天」时读，不主动提醒、不推送、不写库；
- 时间一律按东八区（与本机日记/主动消息的日期口径一致）；
- 只取 status='normal' 的原话与 status='active' 的事件；删过/静音的不出现；
- 每年最多 3 条事件、1 篇日记、2 句原话，先保证卡片短、能翻页。
"""
from __future__ import annotations

import datetime as _dt
import re

_TZ = _dt.timezone(_dt.timedelta(hours=8))


def _parse_day(day: str) -> _dt.date:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", (day or "").strip())
    if m:
        try:
            return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return _dt.datetime.now(_TZ).date()


def then_today(day: str = "", years: int = 10) -> dict:
    from .. import db

    d = _parse_day(day)
    mmdd = d.strftime("%m-%d")
    cur_year = _dt.datetime.now(_TZ).year
    max_years = max(1, min(30, int(years or 10)))
    first_year = cur_year - max_years
    conn = db.get_conn()

    events_by_year: dict[int, list[dict]] = {}
    try:
        erows = conn.execute(
            "SELECT what, when_time, tag, salience FROM episodes "
            "WHERE status='active' AND when_time IS NOT NULL AND what != '' "
            "AND strftime('%m-%d', when_time/1000, 'unixepoch', '+8 hours') = ? "
            "AND strftime('%Y', when_time/1000, 'unixepoch', '+8 hours') < ? "
            "ORDER BY when_time DESC",
            (mmdd, str(cur_year)),
        ).fetchall()
        for r in erows:
            year = int(_dt.datetime.fromtimestamp(int(r["when_time"]) / 1000.0, _TZ).year)
            if year < first_year:
                continue
            bucket = events_by_year.setdefault(year, [])
            if len(bucket) >= 3:
                continue
            what = (r["what"] or "").strip()
            if not what:
                continue
            bucket.append({
                "what": what[:120],
                "tag": (r["tag"] or "").strip(),
            })
    except Exception:
        events_by_year = {}

    diary_by_year: dict[int, dict] = {}
    try:
        drows = conn.execute(
            "SELECT day, title, text FROM diaries "
            "WHERE day LIKE ? AND text IS NOT NULL AND text != '' ORDER BY day DESC",
            ("%-" + mmdd,),
        ).fetchall()
        for r in drows:
            day_s = str(r["day"] or "")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_s):
                continue
            year = int(day_s[:4])
            if year < first_year or year >= cur_year or year in diary_by_year:
                continue
            text = " ".join((r["text"] or "").split())
            diary_by_year[year] = {
                "day": day_s,
                "title": (r["title"] or "").strip()[:40] or "无题",
                "excerpt": text[:140],
            }
    except Exception:
        diary_by_year = {}

    quotes_by_year: dict[int, list[dict]] = {}
    try:
        qrows = conn.execute(
            "SELECT content, time FROM messages "
            "WHERE role='user' AND status='normal' AND content != '' "
            "AND strftime('%m-%d', time/1000, 'unixepoch', '+8 hours') = ? "
            "AND strftime('%Y', time/1000, 'unixepoch', '+8 hours') < ? "
            "ORDER BY time DESC LIMIT 160",
            (mmdd, str(cur_year)),
        ).fetchall()
        for r in qrows:
            year = int(_dt.datetime.fromtimestamp(int(r["time"]) / 1000.0, _TZ).year)
            if year < first_year:
                continue
            bucket = quotes_by_year.setdefault(year, [])
            if len(bucket) >= 2:
                continue
            text = " ".join((r["content"] or "").split())
            if len(text) < 2:
                continue
            bucket.append({"text": text[:90]})
    except Exception:
        quotes_by_year = {}

    years_all = sorted(set(events_by_year) | set(diary_by_year) | set(quotes_by_year), reverse=True)
    items = []
    for year in years_all:
        items.append({
            "year": year,
            "date": f"{year:04d}-{mmdd}",
            "years_ago": cur_year - year,
            "events": events_by_year.get(year, []),
            "diary": diary_by_year.get(year),
            "quotes": quotes_by_year.get(year, []),
        })
    return {"day": d.strftime("%Y-%m-%d"), "mmdd": mmdd, "items": items, "count": len(items)}