"""K684 通用提醒 / 闹钟（一次性与周期）与本地日历（.ics 导入导出）。

口径：
- 纯本机：提醒和日历都存在本地 SQLite；不接第三方日历账号。
- 到点由后台慢循环调用 maybe_tick() 投递到主会话；错过时间（应用没开）下次启动只补发一次，不刷屏。
- 周期提醒触发后自动推算下一次；一次性提醒触发后停用。
"""
from __future__ import annotations

import datetime
import hashlib
import re
import time
from pathlib import Path

from .. import db

SRC = "butler_reminder"
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_WEEKDAYS = "一二三四五六日"
_WEEK_CN = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
            "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS butler_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            remind_at INTEGER NOT NULL,
            recur TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL,
            fired_at INTEGER NOT NULL DEFAULT 0,
            session_id TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT ''
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_butler_reminders_at ON butler_reminders(enabled, remind_at)")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS butler_calendar_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            start_ms INTEGER NOT NULL,
            end_ms INTEGER NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'ics',
            imported_at INTEGER NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_butler_calendar_start ON butler_calendar_events(start_ms)")
    conn.commit()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _to_ms(dt: datetime.datetime) -> int:
    return int(dt.timestamp() * 1000)


def _from_ms(ms: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(int(ms) / 1000.0)


def _cn_int(s: str):
    s = (s or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s) if "." in s else int(s)
    if not s:
        return None
    if s == "十":
        return 10
    if "十" in s:
        a, b = s.split("十", 1)
        if a and a not in _CN_DIGITS:
            return None
        if b and b not in _CN_DIGITS:
            return None
        return (_CN_DIGITS.get(a, 1) if a else 1) * 10 + (_CN_DIGITS.get(b, 0) if b else 0)
    if len(s) == 1 and s in _CN_DIGITS:
        return _CN_DIGITS[s]
    return None


def _cn_weekday(wd: int) -> str:
    return "周" + _WEEKDAYS[int(wd) % 7]


def _month_add(dt: datetime.datetime, months: int = 1) -> datetime.datetime:
    y = dt.year + (dt.month - 1 + months) // 12
    m = (dt.month - 1 + months) % 12 + 1
    import calendar
    d = min(dt.day, calendar.monthrange(y, m)[1])
    return dt.replace(year=y, month=m, day=d)


def _next_recur(recur: str, base: datetime.datetime, now: datetime.datetime) -> datetime.datetime:
    """从 base 开始按周期往后推，直到严格晚于 now。"""
    cur = base
    if recur == "daily":
        while cur <= now:
            cur = cur + datetime.timedelta(days=1)
        return cur
    if recur.startswith("weekly:"):
        while cur <= now:
            cur = cur + datetime.timedelta(days=7)
        return cur
    if recur.startswith("monthly:"):
        # 以 recur 里的目标日为准（如每月31号），遇到小月按当月最后一天，之后月份仍回到31号
        import calendar
        dom = int(recur.split(":", 1)[1])
        cur = base
        while cur <= now:
            y, m = cur.year, cur.month + 1
            if m > 12:
                y, m = y + 1, 1
            d = min(max(1, dom), calendar.monthrange(y, m)[1])
            cur = base.replace(year=y, month=m, day=d)
        return cur
    return cur


def _next_for_recur(recur: str, now: datetime.datetime, hh: int, mm: int) -> datetime.datetime:
    if recur == "daily":
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += datetime.timedelta(days=1)
        return cand
    if recur.startswith("weekly:"):
        target = int(recur.split(":", 1)[1])
        days = (target - now.weekday()) % 7
        cand = (now + datetime.timedelta(days=days)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += datetime.timedelta(days=7)
        return cand
    if recur.startswith("monthly:"):
        import calendar
        dom = int(recur.split(":", 1)[1])
        for add in (0, 1, 2):
            base = _month_add(now.replace(day=1), add)
            d = min(max(1, dom), calendar.monthrange(base.year, base.month)[1])
            cand = base.replace(day=d, hour=hh, minute=mm, second=0, microsecond=0)
            if cand > now:
                return cand
        return _month_add(now.replace(hour=hh, minute=mm, second=0, microsecond=0), 2)
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0)


# ---------- 自然语言时间解析 ----------
_TIME_RE = re.compile(
    r"^(?P<day>大后天|后天|明天|明日|明早|明晚|今天|今日|今晚|今早|今晨)?\s*"
    r"(?P<period>早上|上午|中午|下午|傍晚|晚上|夜里|凌晨)?\s*"
    r"(?:(?P<h1>\d{1,2}|[零〇一二两三四五六七八九十]{1,3})\s*(?:点|时)\s*"
    r"(?:(?P<m1>半|一刻|三刻|\d{1,2}|[零〇一二两三四五六七八九十]{1,3})\s*分?)?|"
    r"(?P<h2>\d{1,2})[:：](?P<m2>\d{2}))"
)
_DAY_ONLY_RE = re.compile(r"^(?P<day>大后天|后天|明天|明日|明早|明晚|今天|今日|今晚|今早|今晨)\s*")
_REL_RE = re.compile(
    r"^(?:(?P<half>半)\s*个?\s*小时|(?P<num>\d+(?:\.\d+)?|[零〇一二两三四五六七八九十]+)\s*"
    r"(?P<unit>分钟|分|个?小时|天))\s*(?:之?后|以后)"
)
_DAY_OFFSETS = {"今天": 0, "今日": 0, "今早": 0, "今晨": 0, "今晚": 0,
                "明天": 1, "明日": 1, "明早": 1, "明晚": 1,
                "后天": 2, "大后天": 3}


def _parse_when_prefix(text: str, now: datetime.datetime | None = None) -> dict | None:
    """解析句首时间表达。返回 {dt,recur,end,explicit_day,default_time} 或 {error}；认不出返回 None。"""
    now = now or datetime.datetime.now()
    s = (text or "").lstrip()
    if not s:
        return None
    recur = ""
    period_default = ""
    m = re.match(r"^(每天|每日|天天)\s*", s)
    if m:
        recur = "daily"
        s = s[m.end():]
    else:
        m = re.match(r"^每晚\s*", s)
        if m:
            recur, period_default = "daily", "晚上"
            s = s[m.end():]
        else:
            m = re.match(r"^每早\s*", s)
            if m:
                recur, period_default = "daily", "早上"
                s = s[m.end():]
            else:
                m = re.match(r"^每周([一二三四五六日天1-7])\s*", s)
                if m:
                    recur = "weekly:%d" % _WEEK_CN[m.group(1)]
                    s = s[m.end():]
                else:
                    m = re.match(r"^每(?:个)?月(\d{1,2})[号日]\s*", s)
                    if m and 1 <= int(m.group(1)) <= 31:
                        recur = "monthly:%d" % int(m.group(1))
                        s = s[m.end():]
    consumed = len(text) - len(s)
    # 相对时间
    m = _REL_RE.match(s)
    if m and not recur:
        try:
            if m.group("half"):
                delta = datetime.timedelta(minutes=30)
            else:
                n = _cn_int(m.group("num"))
                if n is None:
                    return None
                unit = m.group("unit")
                if unit in ("分钟", "分"):
                    delta = datetime.timedelta(minutes=float(n))
                elif "小时" in unit:
                    delta = datetime.timedelta(hours=float(n))
                else:
                    delta = datetime.timedelta(days=float(n))
            dt = now + delta
            if dt.second or dt.microsecond:
                dt = (dt + datetime.timedelta(minutes=1)).replace(second=0, microsecond=0)
            return {"dt": dt, "recur": "", "end": consumed + m.end(), "explicit_day": False,
                    "default_time": False}
        except Exception:
            return None
    # 周期提醒没写具体时间时给默认时间
    m = _TIME_RE.match(s)
    if m:
        day_tok = m.group("day") or ""
        period = m.group("period") or period_default
        if not period and day_tok in ("今晚", "明晚"):
            period = "晚上"
        elif not period and day_tok in ("今早", "今晨", "明早"):
            period = "早上"
        h_raw = m.group("h1") if m.group("h1") is not None else m.group("h2")
        h = _cn_int(h_raw) if h_raw is not None else None
        if h is None:
            return None
        h = int(h)
        m_raw = m.group("m1") if m.group("h1") is not None else m.group("m2")
        if m_raw in (None, ""):
            minute = 0
        elif m_raw == "半":
            minute = 30
        elif m_raw == "一刻":
            minute = 15
        elif m_raw == "三刻":
            minute = 45
        else:
            mv = _cn_int(m_raw)
            if mv is None:
                return None
            minute = int(mv)
        if period in ("下午", "傍晚", "晚上", "夜里") and h < 12:
            h += 12
        if period == "中午" and h < 11:
            h += 12
        if period == "凌晨" and h == 12:
            h = 0
        if not (0 <= h <= 23 and 0 <= minute <= 59):
            return {"error": "时间写得不对（%s）。" % m.group(0).strip()}
        end = consumed + m.end()
        if recur:
            dt = _next_for_recur(recur, now, h, minute)
            return {"dt": dt, "recur": recur, "end": end, "explicit_day": bool(day_tok),
                    "default_time": False}
        if day_tok:
            off = _DAY_OFFSETS.get(day_tok, 0)
            base = now.date() + datetime.timedelta(days=off)
            dt = datetime.datetime(base.year, base.month, base.day, h, minute)
            if dt <= now:
                if off == 0:
                    return {"error": "「%s」这个时间已经过了，说个晚一点的时间吧。" % m.group(0).strip()}
                return {"dt": dt + datetime.timedelta(days=7), "recur": "", "end": end,
                        "explicit_day": True, "default_time": False}
            return {"dt": dt, "recur": "", "end": end, "explicit_day": True, "default_time": False}
        # 只说了时间：今天这个点过了就顺延到明天
        dt = now.replace(hour=h, minute=minute, second=0, microsecond=0)
        if dt <= now:
            dt += datetime.timedelta(days=1)
        return {"dt": dt, "recur": "", "end": end, "explicit_day": False, "default_time": False}
    # 日期 + 时段但不带具体钟点（如「明天晚上」「今天晚上」）
    m = re.match(r"^(?P<day>大后天|后天|明天|明日|今天|今日)?\s*"
                 r"(?P<period>早上|上午|中午|下午|傍晚|晚上|夜里|凌晨)\s*", s)
    if m and not recur and m.group("period"):
        day_tok = m.group("day") or ""
        period = m.group("period")
        h, minute = {"凌晨": (0, 0), "早上": (8, 0), "上午": (9, 0), "中午": (12, 0),
                     "下午": (14, 0), "傍晚": (18, 0), "晚上": (20, 0), "夜里": (21, 0)}[period]
        end = consumed + m.end()
        if day_tok:
            off = _DAY_OFFSETS.get(day_tok, 0)
            base = now.date() + datetime.timedelta(days=off)
            dt = datetime.datetime(base.year, base.month, base.day, h, minute)
            if dt <= now and off == 0:
                return {"error": "「%s」这个时间（%02d:%02d）已经过了，说个具体时间吧。" % (
                    m.group(0).strip(), h, minute)}
        else:
            dt = now.replace(hour=h, minute=minute, second=0, microsecond=0)
            if dt <= now:
                dt += datetime.timedelta(days=1)
        return {"dt": dt, "recur": "", "end": end, "explicit_day": bool(day_tok), "default_time": True}
    # 只有日期（明天/今晚），没写具体时间
    m = _DAY_ONLY_RE.match(s)
    if m and not recur:
        tok = m.group("day")
        off = _DAY_OFFSETS.get(tok, 0)
        period = "晚上" if tok in ("今晚", "明晚") else ("早上" if tok in ("今早", "今晨", "明早") else "")
        h, minute = (20, 0) if period == "晚上" else ((8, 0) if period == "早上" else (9, 0))
        base = now.date() + datetime.timedelta(days=off)
        dt = datetime.datetime(base.year, base.month, base.day, h, minute)
        if dt <= now and off == 0:
            return {"error": "「%s」的默认时间（%02d:%02d）已经过了，说个具体时间吧。" % (tok, h, minute)}
        return {"dt": dt, "recur": "", "end": consumed + m.end(), "explicit_day": True,
                "default_time": True}
    # 周期提醒但没写时间：默认 09:00
    if recur:
        h, minute = (20, 0) if period_default == "晚上" else ((8, 0) if period_default == "早上" else (9, 0))
        dt = _next_for_recur(recur, now, h, minute)
        return {"dt": dt, "recur": recur, "end": consumed, "explicit_day": False, "default_time": True}
    return None


_LEAD_TRIGGER = re.compile(
    r"^(?:请|麻烦|帮我)?\s*(?:设置?一个?提醒|设个提醒|定一个?闹钟|定个闹钟|提醒我|叫我|记得提醒我|别忘了提醒我|提醒一下)"
    r"\s*[：:，,]?\s*"
)
_TRAIL_TRIGGER = re.compile(
    r"[，,；;]?\s*(?:提醒我|叫我|提醒一下|谢谢|拜托了?|麻烦你了?|一下|吧|啊|呀|哦)+[。.!！?？\s]*$"
)


def parse_reminder(text: str, now: datetime.datetime | None = None) -> dict:
    now = now or datetime.datetime.now()
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "error": "要提醒你什么呀？内容还没说呢。"}
    if len(raw) > 300:
        return {"ok": False, "error": "这条提醒太长了，300 字以内我还能记住。"}
    s = raw
    # 去掉「提醒我」等开头触发词（只去一次；若后面还有时间继续解析）
    lead = _LEAD_TRIGGER.match(s)
    if lead:
        s = s[lead.end():].lstrip()
    p = _parse_when_prefix(s, now)
    if p is None:
        return {"ok": False, "error": "没听懂提醒时间。可以这么跟我说：「明天9点提醒我开会」「每天8点提醒我吃药」「10分钟后提醒我关火」。"}
    if p.get("error"):
        return {"ok": False, "error": p["error"]}
    rest = s[p["end"]:].strip()
    rest = re.sub(r"^(?:提醒我|叫我|记得|别忘了|提醒一下|提醒)[，,：:\s]*", "", rest).strip()
    rest = _TRAIL_TRIGGER.sub("", rest).strip()
    rest = rest.strip(" ，,：:。.!！?？;；")
    if not rest:
        rest = "到点了"
    return {"ok": True, "text": rest, "dt": p["dt"], "recur": p.get("recur", ""),
            "default_time": bool(p.get("default_time")), "raw": raw}


def format_when(dt: datetime.datetime, recur: str = "", now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    hm = dt.strftime("%H:%M")
    if recur == "daily":
        return "每天 %s" % hm
    if recur.startswith("weekly:"):
        return "每%s %s" % (_cn_weekday(int(recur.split(":", 1)[1])), hm)
    if recur.startswith("monthly:"):
        return "每月 %d 号 %s" % (int(recur.split(":", 1)[1]), hm)
    days = (dt.date() - now.date()).days
    if days == 0:
        day = "今天"
    elif days == 1:
        day = "明天"
    elif days == 2:
        day = "后天"
    elif days == 3:
        day = "大后天"
    elif dt.year == now.year:
        day = "%d月%d日 %s" % (dt.month, dt.day, _cn_weekday(dt.weekday()))
    else:
        day = "%d年%d月%d日" % (dt.year, dt.month, dt.day)
    return "%s %s" % (day, hm)


# ---------- 生活化提醒文案 ----------
_ALARM_TEXTS = {"到点了", "闹钟响了", "闹钟", "起床了", "起床", "闹钟到点"}


def _is_alarm(text: str) -> bool:
    t = (text or "").strip()
    return t in _ALARM_TEXTS or t.startswith("闹钟")


def _is_short_action(text: str) -> bool:
    t = (text or "").strip()
    if not t or _is_alarm(t):
        return False
    if len(t) > 10 or re.search(r"[，。,.!?！？；;：:\n]", t):
        return False
    if t.startswith(("今天", "明天", "后天", "大后天", "上午", "下午", "中午", "晚上", "早上",
                     "凌晨", "我", "你", "他", "她", "它", "要", "去", "记得", "别忘")):
        return False
    return True


def _pick(seed, options: list[str]) -> str:
    """按提醒自身信息做稳定挑选，同一提醒措辞固定、不同提醒有变化。"""
    return options[sum((i + 1) * ord(ch) for i, ch in enumerate(str(seed))) % len(options)]


def format_add_reply(rem: dict, when: str, default_time: bool = False) -> str:
    text = (rem.get("text") or "").strip()
    prefix = "你没说几点，我就先按这个点记了——" if default_time else ""
    seed = "%s|%s" % (rem.get("id", ""), text)
    if _is_alarm(text):
        return prefix + _pick(seed, [
            "好嘞，%s 准时叫你起床。" % when,
            "行，%s 我叫你，放心睡吧。" % when,
            "记下了，%s 准时喊你起来。" % when,
        ])
    if _is_short_action(text):
        return prefix + _pick(seed, [
            "行，记下了——%s 我喊你%s。" % (when, text),
            "好嘞，%s 我叫你%s，忘不了。" % (when, text),
            "收到，%s 准时来喊你%s。" % (when, text),
            "好，%s 我记着叫你%s。" % (when, text),
        ])
    return prefix + _pick(seed, [
        "好，记下了——%s 我到点跟你说一声：%s。" % (when, text),
        "行，%s 我会来喊你一声：%s。" % (when, text),
        "收到，%s 我把这事记在小本本上了：%s。" % (when, text),
    ])


def format_duplicate_reply(rem: dict, when: str) -> str:
    text = (rem.get("text") or "").strip()
    return _pick("%s|%s" % (rem.get("id", ""), text), [
        "这条我早就记在小本本上啦，不用再记一遍：%s %s。" % (when, text),
        "放心，这事我还记着呢：%s %s，不用再加一遍。" % (when, text),
        "已经记着啦：%s %s，我不会忘的。" % (when, text),
    ])


def format_cancel_reply(deleted: dict) -> str:
    when = deleted.get("when", "")
    text = deleted.get("text", "")
    return _pick("%s|%s" % (deleted.get("id", ""), text), [
        "好，这条我给你撤掉了：%s %s。" % (when, text),
        "行，不提醒这个了——已经撤掉：%s %s。" % (when, text),
        "收到，这条从我的小本本上划掉了：%s %s。" % (when, text),
    ])


def format_due_message(rem: dict, now: datetime.datetime | None = None) -> str:
    """到点投递时说的话：像身边人提醒，不是系统通知。"""
    text = (rem.get("text") or "").strip() or "到点了"
    remind_at = rem.get("remind_at") or _to_ms(now or datetime.datetime.now())
    dt = _from_ms(remind_at)
    hm = dt.strftime("%H:%M")
    seed = "%s|%s|%s" % (rem.get("id", ""), text, rem.get("recur", ""))
    if _is_alarm(text):
        return _pick(seed, [
            "叮铃铃，%s 到啦，该起来啦。" % hm,
            "早上好呀，%s 了，起床啦。" % hm,
            "闹钟响啦——%s，该爬起来啦。" % hm,
        ])
    late = rem.get("late_minutes")
    if late is None and now is not None:
        try:
            late = max(0, int((now - dt).total_seconds() // 60))
        except Exception:
            late = 0
    late = int(late or 0)
    if late >= 10:
        if late <= 180:
            return "刚才有点事耽搁了，现在补喊你一声：%s。" % text
        return "这条本来该在 %s 跟你说的，耽误到现在才补上：%s。" % (
            dt.strftime("%m月%d日 %H:%M"), text)
    if rem.get("recur"):
        if _is_short_action(text):
            return _pick(seed, [
                "又到这个点啦——该%s了。" % text,
                "到点咯，今天也照旧喊你%s。" % text,
                "老时间到了，记得%s呀。" % text,
            ])
        return _pick(seed, [
            "又到这个点啦，来喊你一声：%s。" % text,
            "到点咯，今天也记得：%s。" % text,
            "老时间到了，别忘了：%s。" % text,
        ])
    if _is_short_action(text):
        if dt.hour < 11:
            return _pick(seed, [
                "早呀，到点啦——该%s了。" % text,
                "早上好，时间到了，记得%s。" % text,
            ])
        if dt.hour >= 18:
            return _pick(seed, [
                "都这个点啦，别忘了：%s。" % text,
                "到点咯，忙完手头这阵就记得%s。" % text,
                "嘿，时间到啦——该%s了。" % text,
            ])
        return _pick(seed, [
            "到点啦，我来喊你一声：该%s了。" % text,
            "嘿，时间到了，%s啦。" % text,
            "这会儿到点了，记得%s呀。" % text,
            "到点咯，别忙忘了：%s。" % text,
        ])
    if dt.hour < 11:
        return _pick(seed, [
            "早呀，到点啦，跟你说一声：%s。" % text,
            "早上好，时间到了，记得这件事：%s。" % text,
        ])
    if dt.hour >= 18:
        return _pick(seed, [
            "都这个点啦，来提醒你一下：%s。" % text,
            "到点了，忙完记得：%s。" % text,
        ])
    return _pick(seed, [
        "到点啦，跟你说一声：%s。" % text,
        "嘿，时间到了，别忘了：%s。" % text,
        "这会儿到点了，我来喊你一声：%s。" % text,
    ])


def _agenda_tag(it: dict) -> str:
    recur = it.get("recur") or ""
    if recur == "daily":
        return "（每天这个点）"
    if recur.startswith("weekly:"):
        try:
            return "（每%s）" % _cn_weekday(int(recur.split(":", 1)[1]))
        except Exception:
            return "（每周）"
    if recur.startswith("monthly:"):
        return "（每月）"
    if not it.get("enabled", True):
        return "（已经提醒过啦）"
    return ""


# ---------- 提醒 CRUD ----------
def _public(row) -> dict:
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    dt = _from_ms(d["remind_at"])
    d["when"] = format_when(dt, d.get("recur", ""))
    d["at_local"] = dt.strftime("%Y-%m-%d %H:%M")
    return d


def add_reminder(text: str, now: datetime.datetime | None = None, session_id: str = "") -> dict:
    now = now or datetime.datetime.now()
    parsed = parse_reminder(text, now)
    if not parsed.get("ok"):
        return {"ok": False, "error": parsed.get("error", "没听懂提醒时间")}
    conn = db.get_conn()
    _ensure(conn)
    at_ms = _to_ms(parsed["dt"])
    with db._lock:
        old = conn.execute(
            "SELECT * FROM butler_reminders WHERE enabled=1 AND text=? AND remind_at=? AND recur=?",
            (parsed["text"], at_ms, parsed["recur"]),
        ).fetchone()
        if old:
            out = _public(old)
            when = format_when(parsed["dt"], parsed["recur"], now)
            return {"ok": True, "duplicate": True, "reminder": out,
                    "when": when,
                    "reply": format_duplicate_reply(out, when)}
        cur = conn.execute(
            "INSERT INTO butler_reminders(text, remind_at, recur, enabled, created_at, session_id) VALUES(?,?,?,?,?,?)",
            (parsed["text"], at_ms, parsed["recur"], 1, _now_ms(), str(session_id or "")),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM butler_reminders WHERE id=?", (cur.lastrowid,)).fetchone()
    out = _public(row)
    when = format_when(parsed["dt"], parsed["recur"], now)
    return {"ok": True, "duplicate": False, "reminder": out, "when": when,
            "default_time": bool(parsed.get("default_time")),
            "reply": format_add_reply(out, when, bool(parsed.get("default_time")))}


def list_reminders(day: str = "", include_done: bool = False, limit: int = 50,
                   now: datetime.datetime | None = None) -> list[dict]:
    conn = db.get_conn()
    _ensure(conn)
    lim = max(1, min(int(limit or 50), 200))
    try:
        if day:
            d = datetime.date.fromisoformat(day)
            start = _to_ms(datetime.datetime(d.year, d.month, d.day))
            end = start + 86400000
            if include_done:
                rows = conn.execute(
                    "SELECT * FROM butler_reminders WHERE remind_at>=? AND remind_at<? ORDER BY remind_at ASC, id ASC LIMIT ?",
                    (start, end, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM butler_reminders WHERE enabled=1 AND remind_at>=? AND remind_at<? "
                    "ORDER BY remind_at ASC, id ASC LIMIT ?",
                    (start, end, lim),
                ).fetchall()
        elif include_done:
            rows = conn.execute(
                "SELECT * FROM butler_reminders ORDER BY enabled DESC, remind_at ASC, id ASC LIMIT ?", (lim,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM butler_reminders WHERE enabled=1 ORDER BY remind_at ASC, id ASC LIMIT ?", (lim,)
            ).fetchall()
        return [_public(r) for r in rows]
    except Exception:
        return []


def cancel_reminder(reminder_id: int = 0, keyword: str = "") -> dict:
    conn = db.get_conn()
    _ensure(conn)
    with db._lock:
        try:
            if reminder_id:
                row = conn.execute("SELECT * FROM butler_reminders WHERE id=?", (int(reminder_id),)).fetchone()
            elif keyword:
                kw = "%" + keyword.strip() + "%"
                row = conn.execute(
                    "SELECT * FROM butler_reminders WHERE enabled=1 AND text LIKE ? ORDER BY remind_at ASC, id ASC LIMIT 1",
                    (kw,),
                ).fetchone()
            else:
                row = None
            if not row:
                return {"ok": False,
                        "error": "没找着要取消的那条，可能已经被撤掉了，或者编号/关键词不太对。",
                        "deleted": None}
            pub = _public(row)
            conn.execute("DELETE FROM butler_reminders WHERE id=?", (row["id"],))
            conn.commit()
            return {"ok": True, "deleted": pub}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def format_reminder_list(items: list[dict]) -> str:
    if not items:
        return "现在没有要提醒你的事，清清爽爽的。想让我记一条，就说「明天9点提醒我开会」。"
    lines = ["我手头记着 %d 条提醒，你看看：" % len(items)]
    for it in items:
        tag = _agenda_tag(it)
        lines.append("- #%d  %s  %s%s" % (it["id"], it.get("when", ""), it["text"], tag))
    lines.append("想撤掉哪条，跟我说「取消提醒 编号」或者「取消提醒 关键词」就行。")
    return "\n".join(lines)


def _deliver_default(rem: dict) -> dict:
    """写到主会话并 WS 冒泡。"""
    from ..memory import store
    from . import main_session
    sid = rem.get("session_id") or main_session.current()
    text = format_due_message(rem)
    saved = store.save_message(sid, "assistant", text, source=SRC)
    try:
        from .. import ws as _ws
        _ws.push_message(sid, {
            "type": "message", "seq": saved.get("seq"), "message_id": saved.get("message_id", ""),
            "role": "assistant", "content": text, "content_type": "text",
            "time": saved.get("time"), "source": SRC,
        })
    except Exception:
        pass
    return {"ok": True, "session_id": sid, "text": text}


def fire_due(now: datetime.datetime | None = None, deliver=None) -> dict:
    """触发到期提醒。deliver(reminder_dict) 返回 False/ok=False 时保留待下次重试。"""
    now = now or datetime.datetime.now()
    now_ms = _to_ms(now)
    conn = db.get_conn()
    _ensure(conn)
    rows = conn.execute(
        "SELECT * FROM butler_reminders WHERE enabled=1 AND remind_at<=? ORDER BY remind_at ASC, id ASC LIMIT 50",
        (now_ms,),
    ).fetchall()
    fired = []
    errors = []
    fn = deliver or _deliver_default
    for row in rows:
        rem = _public(row)
        rem["late_minutes"] = max(0, int((now - _from_ms(rem["remind_at"])).total_seconds() // 60))
        try:
            res = fn(rem)
            if res is False or (isinstance(res, dict) and res.get("ok") is False):
                errors.append({"id": rem["id"], "error": "投递失败"})
                continue
        except Exception as exc:
            errors.append({"id": rem["id"], "error": str(exc)})
            continue
        recur = rem.get("recur", "")
        try:
            with db._lock:
                if recur:
                    nxt = _next_recur(recur, _from_ms(rem["remind_at"]), now)
                    conn.execute("UPDATE butler_reminders SET remind_at=?, fired_at=?, last_error='' WHERE id=?",
                                 (_to_ms(nxt), now_ms, rem["id"]))
                else:
                    conn.execute("UPDATE butler_reminders SET enabled=0, fired_at=?, last_error='' WHERE id=?",
                                 (now_ms, rem["id"]))
                conn.commit()
            fired.append({"id": rem["id"], "text": rem["text"], "recur": recur,
                          "delivered": res if isinstance(res, dict) else {"ok": True}})
        except Exception as exc:
            errors.append({"id": rem["id"], "error": str(exc)})
    return {"ok": True, "now_ms": now_ms, "count": len(fired), "fired": fired, "errors": errors}


def maybe_tick(now: datetime.datetime | None = None, deliver=None) -> dict:
    try:
        return fire_due(now=now, deliver=deliver)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "count": 0, "fired": [], "errors": []}


# ---------- .ics 日历导入 / 导出 ----------
_EVENT_UNESCAPE = [("\\n", "\n"), ("\\N", "\n"), ("\\,", ","), ("\\;", ";"), ("\\\\", "\\")]


def _unescape_ics(v: str) -> str:
    out = v or ""
    for a, b in _EVENT_UNESCAPE:
        out = out.replace(a, b)
    return out.strip()


def _escape_ics(v: str) -> str:
    s = (v or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")
    return s


def _unfold_ics(text: str) -> list[str]:
    text = re.sub(r"\r+\n", "\n", text or "")
    text = text.replace("\r", "\n")
    lines = text.split("\n")
    out: list[str] = []
    for line in lines:
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _parse_ics_line(line: str):
    if ":" not in line:
        return None
    left, val = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, val


def _parse_ics_dt(value: str, params: dict) -> datetime.datetime | None:
    v = (value or "").strip()
    if re.fullmatch(r"\d{8}", v):
        try:
            return datetime.datetime.strptime(v, "%Y%m%d")
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", v)
    if not m:
        return None
    try:
        dt = datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    if m.group(3) == "Z":
        return dt.replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
    tzid = params.get("TZID", "")
    if tzid:
        try:
            from zoneinfo import ZoneInfo
            return dt.replace(tzinfo=ZoneInfo(tzid)).astimezone().replace(tzinfo=None)
        except Exception:
            return dt
    return dt


def _parse_ics_duration(value: str) -> datetime.timedelta | None:
    m = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", (value or "").strip().upper())
    if not m:
        return None
    w, d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    delta = datetime.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return delta if delta.total_seconds() > 0 else None


def _parse_ics_events(text: str) -> tuple[list[dict], list[str]]:
    lines = _unfold_ics(text)
    events = []
    errors = []
    cur = None
    depth = 0
    for line in lines:
        up = line.strip().upper()
        if up == "BEGIN:VEVENT":
            cur = {"props": [], "depth": 1}
            depth = 1
            continue
        if cur is None:
            continue
        if up.startswith("BEGIN:"):
            depth += 1
            continue
        if up.startswith("END:"):
            depth -= 1
            if up == "END:VEVENT" and depth <= 0:
                p = {}
                for name, params, val in cur["props"]:
                    if name not in p:
                        p[name] = (params, val)
                ds = p.get("DTSTART")
                if not ds:
                    errors.append("事件缺少 DTSTART，已跳过")
                    cur = None
                    depth = 0
                    continue
                start = _parse_ics_dt(ds[1], ds[0])
                if not start:
                    errors.append("DTSTART 时间格式不认识：%s" % ds[1][:30])
                    cur = None
                    depth = 0
                    continue
                all_day = "VALUE" in ds[0] and ds[0].get("VALUE", "").upper() == "DATE"
                end = None
                if "DTEND" in p:
                    end = _parse_ics_dt(p["DTEND"][1], p["DTEND"][0])
                if not end and "DURATION" in p:
                    dur = _parse_ics_duration(p["DURATION"][1])
                    if dur:
                        end = start + dur
                if not end:
                    end = start + datetime.timedelta(days=1 if all_day else 0, hours=0 if all_day else 1)
                if end < start:
                    end = start + datetime.timedelta(hours=1)
                summary = _unescape_ics(p.get("SUMMARY", ({}, "（无标题）"))[1]) or "（无标题）"
                loc = _unescape_ics(p.get("LOCATION", ({}, ""))[1])
                desc = _unescape_ics(p.get("DESCRIPTION", ({}, ""))[1])
                uid = _unescape_ics(p.get("UID", ({}, ""))[1])
                if not uid:
                    uid = "ics_" + hashlib.sha1(("%s|%s|%s" % (summary, start.isoformat(), loc)).encode("utf-8")).hexdigest()[:16]
                events.append({"uid": uid[:120], "summary": summary[:200], "start": start, "end": end,
                               "location": loc[:200], "description": desc[:800], "all_day": all_day})
                cur = None
                depth = 0
            continue
        if depth == 1:
            parsed = _parse_ics_line(line)
            if parsed:
                cur["props"].append(parsed)
    return events, errors


def import_ics(path: str) -> dict:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        return {"ok": False, "error": "要给一个 .ics 文件路径，例如「导入日历 F:\\日历\\日程.ics」。"}
    p = Path(raw)
    if not p.is_absolute():
        p = Path.home() / p
    try:
        p = p.resolve()
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "找不到日历文件：%s" % p}
        if p.stat().st_size > 2 * 1024 * 1024:
            return {"ok": False, "error": "日历文件超过 2 MB，先拆分再导入。"}
        blob = p.read_bytes()
    except Exception as exc:
        return {"ok": False, "error": "读日历文件失败：%s" % exc}
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = blob.decode(enc)
            break
        except Exception:
            continue
    if text is None:
        return {"ok": False, "error": "日历文件编码识别不了。"}
    if "BEGIN:VEVENT" not in text.upper():
        return {"ok": False, "error": "这个文件里没有 VEVENT 日程。"}
    events, errors = _parse_ics_events(text)
    if not events:
        why = "；".join(errors[:3]) or "日程格式不认识"
        return {"ok": False, "error": "没有可导入的日程：%s" % why, "parsed": 0, "imported": 0,
                "skipped": 0, "errors": errors[:10], "error_count": len(errors)}
    conn = db.get_conn()
    _ensure(conn)
    imported, skipped = 0, 0
    with db._lock:
        for ev in events:
            start_ms = _to_ms(ev["start"])
            end_ms = _to_ms(ev["end"])
            exists = conn.execute(
                "SELECT id FROM butler_calendar_events WHERE uid=? OR (summary=? AND start_ms=?) LIMIT 1",
                (ev["uid"], ev["summary"], start_ms),
            ).fetchone()
            if exists:
                skipped += 1
                continue
            conn.execute(
                "INSERT INTO butler_calendar_events(uid, summary, start_ms, end_ms, location, description, source, imported_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (ev["uid"], ev["summary"], start_ms, end_ms, ev["location"], ev["description"], str(p), _now_ms()),
            )
            imported += 1
        conn.commit()
    return {"ok": True, "path": str(p), "parsed": len(events), "imported": imported,
            "skipped": skipped, "errors": errors[:10], "error_count": len(errors)}


def _public_event(row) -> dict:
    d = dict(row)
    s, e = _from_ms(d["start_ms"]), _from_ms(d["end_ms"])
    d["start_local"] = s.strftime("%Y-%m-%d %H:%M")
    d["end_local"] = e.strftime("%Y-%m-%d %H:%M")
    return d


def list_events(day: str = "", limit: int = 100) -> list[dict]:
    conn = db.get_conn()
    _ensure(conn)
    lim = max(1, min(int(limit or 100), 500))
    try:
        if day:
            d = datetime.date.fromisoformat(day)
            start = _to_ms(datetime.datetime(d.year, d.month, d.day))
            end = start + 86400000
            rows = conn.execute(
                "SELECT * FROM butler_calendar_events WHERE start_ms<? AND end_ms>? ORDER BY start_ms ASC, id ASC LIMIT ?",
                (end, start, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM butler_calendar_events ORDER BY start_ms ASC, id ASC LIMIT ?", (lim,)
            ).fetchall()
        return [_public_event(r) for r in rows]
    except Exception:
        return []


def export_ics(path: str) -> dict:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        return {"ok": False, "error": "要给一个保存路径，例如「导出日历 F:\\日历\\我的日程.ics」。"}
    p = Path(raw)
    if not p.is_absolute():
        p = Path.home() / p
    if p.suffix.lower() != ".ics":
        p = p.with_suffix(".ics")
    events = list_events(limit=500)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DeskPet//Butler Calendar//CN", "CALSCALE:GREGORIAN"]
    for ev in events:
        s, e = _from_ms(ev["start_ms"]), _from_ms(ev["end_ms"])
        lines += ["BEGIN:VEVENT", "UID:%s" % _escape_ics(ev.get("uid") or ("dp_%s" % ev["id"])),
                  "DTSTART:%s" % s.strftime("%Y%m%dT%H%M%S"),
                  "DTEND:%s" % e.strftime("%Y%m%dT%H%M%S"),
                  "SUMMARY:%s" % _escape_ics(ev.get("summary") or "（无标题）")]
        if ev.get("location"):
            lines.append("LOCATION:%s" % _escape_ics(ev["location"]))
        if ev.get("description"):
            lines.append("DESCRIPTION:%s" % _escape_ics(ev["description"]))
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return {"ok": True, "path": str(p), "count": len(events)}
    except Exception as exc:
        return {"ok": False, "error": "写日历文件失败：%s" % exc}


# ---------- 日程/提醒合并展示 ----------
def agenda_for_day(day: str = "", now: datetime.datetime | None = None) -> dict:
    now = now or datetime.datetime.now()
    d = day or now.date().isoformat()
    try:
        datetime.date.fromisoformat(d)
    except ValueError:
        d = now.date().isoformat()
    return {"day": d, "events": list_events(day=d), "reminders": list_reminders(day=d, limit=100)}


def agenda_text(day: str = "", now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    info = agenda_for_day(day, now)
    d = info["day"]
    events, rems = info["events"], info["reminders"]
    if not events and not rems:
        return ""
    try:
        d_obj = datetime.date.fromisoformat(d)
        head = "%d月%d日 %s，我帮你记着这些：" % (d_obj.month, d_obj.day, _cn_weekday(d_obj.weekday()))
    except Exception:
        head = "%s，我帮你记着这些：" % d
    lines = [head]
    for ev in events:
        s, e = _from_ms(ev["start_ms"]), _from_ms(ev["end_ms"])
        if s.date() == e.date() or (e - s).total_seconds() >= 86400:
            span = s.strftime("%H:%M") + "-" + (e.strftime("%H:%M") if e.date() == s.date() else "次日" + e.strftime("%H:%M"))
            if (e - s).total_seconds() >= 86340:
                span = "全天"
        else:
            span = s.strftime("%H:%M") + "-次日" + e.strftime("%H:%M")
        loc = (" @" + ev["location"]) if ev.get("location") else ""
        lines.append("- %s %s%s" % (span, ev["summary"], loc))
    for it in rems:
        when = _from_ms(it["remind_at"]).strftime("%H:%M")
        if _is_alarm(it.get("text", "")):
            body = "%s 到点叫你起来" % when
        elif _is_short_action(it.get("text", "")):
            body = "%s 我到点喊你%s" % (when, it["text"])
        else:
            body = "%s 我到点跟你说：%s" % (when, it["text"])
        lines.append("- %s%s" % (body, _agenda_tag(it)))
    return "\n".join(lines)