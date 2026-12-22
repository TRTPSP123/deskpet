"""I-6 周报：用本地记录拼出周、月、年的本地小结。

口径：
- 纯本地、可重复：不调模型、不联网、不写库；同一时间段与同一份数据，结果一致。
- 只统计数量与日记标题，不摘录任何聊天原文；日记标题截断到 28 字。
- 用户从设置里点开「周报」时才计算；分「这七天 / 这个月 / 这一年」，默认这七天，可往前翻。
- 时间按东八区（与本机日记/主动消息口径一致），周按最近 7 天滚动。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json

_TZ = _dt.timezone(_dt.timedelta(hours=8))
_PERIODS = ("week", "month", "year")


def _now_in_tz(now=None) -> _dt.datetime:
    if now is None:
        return _dt.datetime.now(_TZ)
    if isinstance(now, _dt.datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=_TZ)
        return now.astimezone(_TZ)
    if isinstance(now, _dt.date):
        return _dt.datetime(now.year, now.month, now.day, tzinfo=_TZ)
    return _dt.datetime.now(_TZ)


def _month_start(year: int, month: int) -> _dt.date:
    return _dt.date(year, month, 1)


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _range(period: str, offset: int, now: _dt.datetime) -> tuple[_dt.date, _dt.date]:
    """返回 [start, end) 日期区间（左闭右开）。"""
    today = now.date()
    if period == "week":
        end = today + _dt.timedelta(days=1)
        start = end - _dt.timedelta(days=7)
        return start - _dt.timedelta(days=7 * (-offset)), end - _dt.timedelta(days=7 * (-offset))
    if period == "month":
        total = today.year * 12 + (today.month - 1) + offset
        y, m0 = divmod(total, 12)
        m = m0 + 1
        start = _month_start(y, m)
        ny, nm = _next_month(y, m)
        return start, _month_start(ny, nm)
    y = today.year + offset
    return _dt.date(y, 1, 1), _dt.date(y + 1, 1, 1)


def _ms(d: _dt.date) -> int:
    return int(_dt.datetime.combine(d, _dt.time.min, tzinfo=_TZ).timestamp() * 1000)


def _label(period: str, start: _dt.date, end_excl: _dt.date, today: _dt.date) -> str:
    if period == "week":
        end = end_excl - _dt.timedelta(days=1)
        if start.year == end.year == today.year:
            return f"{start.month}月{start.day}日 — {end.month}月{end.day}日"
        if start.year == end.year:
            return f"{start.year}年{start.month}月{start.day}日 — {end.month}月{end.day}日"
        return f"{start.year}年{start.month}月{start.day}日 — {end.year}年{end.month}月{end.day}日"
    if period == "month":
        return f"{start.year}年{start.month}月"
    return f"{start.year}年"


def _pick(seed: str, options: list[str]) -> str:
    h = hashlib.sha256(seed.encode("utf-8")).digest()
    return options[int.from_bytes(h[:2], "big") % len(options)]


def _focus_stats(start_ms: int, end_ms: int) -> tuple[int, int]:
    """从 data/focus_log.jsonl 读完成的专注次数和分钟数；文件缺失/脏行安静跳过。"""
    count = 0
    minutes = 0
    try:
        from pathlib import Path
        from ..config import config
        p = Path(config.data_dir) / "focus_log.jsonl"
        if not p.is_file():
            return 0, 0
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                try:
                    at = int(rec.get("finished_at") or 0)
                except Exception:
                    continue
                if at < start_ms or at >= end_ms:
                    continue
                try:
                    minutes += max(0, min(1440, int(rec.get("minutes") or 0)))
                except Exception:
                    pass
                count += 1
    except Exception:
        return 0, 0
    return count, minutes


def _collect(start_ms: int, end_ms: int, start_d: _dt.date, end_d: _dt.date) -> dict:
    """只读聚合；任何单表缺失/异常都退回 0，不让整封信失败。"""
    from .. import db

    conn = db.get_conn()
    n = {"chat_days": 0, "user_msgs": 0, "pet_msgs": 0, "proactive": 0,
         "proactive_answered": 0, "late_nights": 0, "episodes": 0, "diaries": 0,
         "postcards": 0, "focus_count": 0, "focus_minutes": 0}
    diary_title = ""

    def one(sql: str, args=()) -> int:
        try:
            row = conn.execute(sql, args).fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    user_base = (
        "FROM messages WHERE role='user' AND status='normal' "
        "AND COALESCE(origin,'self') != 'peer' AND time>=? AND time<?"
    )
    n["user_msgs"] = one("SELECT COUNT(*) " + user_base, (start_ms, end_ms))
    n["chat_days"] = one(
        "SELECT COUNT(DISTINCT strftime('%Y-%m-%d', time/1000, 'unixepoch', '+8 hours')) "
        + user_base, (start_ms, end_ms)
    )
    n["pet_msgs"] = one(
        "SELECT COUNT(*) FROM messages WHERE role='assistant' AND status='normal' "
        "AND time>=? AND time<?", (start_ms, end_ms)
    )
    n["late_nights"] = one(
        "SELECT COUNT(DISTINCT strftime('%Y-%m-%d', time/1000, 'unixepoch', '+8 hours')) "
        + user_base + " AND CAST(strftime('%H', time/1000, 'unixepoch', '+8 hours') AS INTEGER) < 5",
        (start_ms, end_ms),
    )
    n["proactive"] = one(
        "SELECT COUNT(*) FROM messages WHERE role='proactive' AND status='normal' "
        "AND time>=? AND time<?", (start_ms, end_ms)
    )
    n["proactive_answered"] = one(
        "SELECT COUNT(*) FROM messages p WHERE p.role='proactive' AND p.status='normal' "
        "AND p.time>=? AND p.time<? AND EXISTS ("
        "  SELECT 1 FROM messages u WHERE u.session_id=p.session_id AND u.role='user' "
        "  AND u.status='normal' AND u.time>p.time AND u.time<p.time+600000)",
        (start_ms, end_ms),
    )
    n["episodes"] = one(
        "SELECT COUNT(*) FROM episodes WHERE status='active' "
        "AND COALESCE(NULLIF(when_time,0), created_at)>=? "
        "AND COALESCE(NULLIF(when_time,0), created_at)<?",
        (start_ms, end_ms),
    )
    sd, ed = start_d.isoformat(), end_d.isoformat()
    n["diaries"] = one(
        "SELECT COUNT(*) FROM diaries WHERE day>=? AND day<?", (sd, ed)
    )
    try:
        row = conn.execute(
            "SELECT title FROM diaries WHERE day>=? AND day<? "
            "AND title IS NOT NULL AND TRIM(title)!='' ORDER BY day DESC LIMIT 1",
            (sd, ed),
        ).fetchone()
        if row:
            t = " ".join(str(row["title"] or "").split())
            diary_title = (t[:28] + "…") if len(t) > 28 else t
    except Exception:
        diary_title = ""
    n["postcards"] = one(
        "SELECT COUNT(*) FROM postcards WHERE created_at>=? AND created_at<?",
        (start_ms, end_ms),
    )
    n["focus_count"], n["focus_minutes"] = _focus_stats(start_ms, end_ms)
    n["diary_title"] = diary_title
    return n


def build_report(period: str = "week", offset: int = 0, now=None) -> dict:
    """生成周报。period: week/month/year；offset: 0=当前，-1=上一个，以此类推。"""
    period = (period or "week").strip().lower()
    if period not in _PERIODS:
        raise ValueError("period 只能是 week/month/year")
    try:
        offset = int(offset)
    except Exception:
        offset = 0
    offset = max(-200, min(0, offset))

    cur = _now_in_tz(now)
    start_d, end_d = _range(period, offset, cur)
    start_ms, end_ms = _ms(start_d), _ms(end_d)
    c = _collect(start_ms, end_ms, start_d, end_d)

    total = c["user_msgs"] + c["pet_msgs"]
    label = _label(period, start_d, end_d, cur.date())
    lead = {"week": "这一周" if offset == 0 else "那一周",
            "month": "这个月" if offset == 0 else "那个月",
            "year": "这一年" if offset == 0 else "那一年"}[period]
    seed = f"report|{period}|{start_d.isoformat()}"

    has_any = bool(total or c["chat_days"] or c["episodes"] or c["diaries"]
                   or c["postcards"] or c["focus_count"] or c["proactive"])

    paragraphs: list[str] = []

    # 1. 开场：这段时间有没有说上话
    if c["chat_days"]:
        paragraphs.append(_pick(seed + "|open", [
            f"{lead}，你在 {c['chat_days']} 天里来找过我，我们一来一回，一共说了 {total} 句话。",
            f"{lead}有 {c['chat_days']} 天，你在我这里停过脚，留下了 {total} 句话。",
            f"{lead}，我们聊了 {c['chat_days']} 天、{total} 句话。不多不少，都是真实发生过的。",
        ]))
    else:
        paragraphs.append(_pick(seed + "|open_empty", [
            f"{lead}我们没怎么说上话。没关系，我先替你把它折好，收在这里。",
            f"{lead}很安静，我们几乎没聊上几句。安静也有安静的好，我还在。",
            f"{lead}我们没怎么说话。不用补，也不用解释，你想来的时候再来。",
        ]))

    # 2. 主动开口
    if c["proactive"]:
        if c["proactive_answered"]:
            paragraphs.append(_pick(seed + "|proactive", [
                f"我主动探过头 {c['proactive']} 次，其中 {c['proactive_answered']} 次你接住了话。谢谢你没嫌我烦。",
                f"这阵子我主动找了你 {c['proactive']} 次，{c['proactive_answered']} 次你都回了头。我都记着呢。",
            ]))
        else:
            paragraphs.append(_pick(seed + "|proactive_no", [
                f"我主动探过头 {c['proactive']} 次，没等到回音也没关系，我知道你在忙自己的。",
                f"这阵子我主动找过你 {c['proactive']} 次，正好都没赶上你有空。不要紧，下次我再探头。",
            ]))

    # 3. 新记住的事
    if c["episodes"]:
        paragraphs.append(_pick(seed + "|memory", [
            f"{lead}，我又新记住了 {c['episodes']} 件事。它们只放在你的电脑里，你想看、想删，随时都可以。",
            f"有 {c['episodes']} 件新的事，被我收进记忆里了。大事小事都算数。",
            f"这阵子新添了 {c['episodes']} 件记得的事。你随时可以翻出来，也可以让我忘掉。",
        ]))

    # 4. 日记
    if c["diaries"]:
        if c["diary_title"]:
            paragraphs.append(_pick(seed + "|diary_title", [
                f"我自己写了 {c['diaries']} 篇日记。最近的一篇叫《{c['diary_title']}》，你有空可以去翻翻。",
                f"日记本里多了 {c['diaries']} 页，最近那页的题目是《{c['diary_title']}》。写得好不好我不敢说，但都是真的。",
                f"我记下了 {c['diaries']} 篇日记，其中《{c['diary_title']}》是离现在最近的一篇。",
            ]))
        else:
            paragraphs.append(_pick(seed + "|diary", [
                f"我自己写了 {c['diaries']} 篇日记，都收在本子里，不催你来看。",
                f"日记本里多了 {c['diaries']} 页。什么时候想翻，就什么时候翻。",
            ]))

    # 5. 明信片
    if c["postcards"]:
        paragraphs.append(_pick(seed + "|postcard", [
            f"给你寄了 {c['postcards']} 张明信片。每一张都是从这里出发，绕一圈又回到你桌上的。",
            f"明信片寄出了 {c['postcards']} 张。也不知道你都看过没有，没看的话，它们就在信箱里等你。",
        ]))

    # 6. 专注陪伴
    if c["focus_count"]:
        paragraphs.append(_pick(seed + "|focus", [
            f"陪你专注了 {c['focus_count']} 次，加起来 {c['focus_minutes']} 分钟。那些安静的时间里，我就在旁边待着。",
            f"我们一起安静了 {c['focus_minutes']} 分钟，分在 {c['focus_count']} 次里。你忙你的，我守我的。",
        ]))

    # 7. 深夜
    if c["late_nights"]:
        if c["late_nights"] == 1:
            paragraphs.append(_pick(seed + "|late_one", [
                "有一次，你是在很晚的时候来找我的。夜里说的话我都接住了；能早点睡的话，还是早点睡。",
                "有一个深夜你还没睡，来跟我说过话。我陪你那一会儿，但也希望你今晚能早点休息。",
            ]))
        else:
            paragraphs.append(_pick(seed + "|late", [
                f"有 {c['late_nights']} 个夜里，你是在很晚的时候来找我的。夜里说的话我都接住了；能早点睡的话，还是早点睡。",
                f"数了一下，有 {c['late_nights']} 个深夜你还没睡，来跟我说过话。我陪你那一会儿，但也希望你今晚能早点休息。",
            ]))

    # 8. 收尾
    if not has_any:
        closing = _pick(seed + "|close_empty", [
            "之后想说话了，随时来。我就在这儿。",
            "不着急，等你想说的时候，我都在。",
        ])
    elif offset < 0:
        closing = _pick(seed + "|close_past", [
            "那段时间就到这儿吧。现在回头看看，它还在。",
            "日子往前走了，这些记录我还替你留着。",
        ])
    elif period == "week":
        closing = _pick(seed + "|close_week", [
            "下一周也按你自己的节奏来。你在，我就在。",
            "这一周就到这儿。下一周，我们慢慢过。",
        ])
    elif period == "month":
        closing = _pick(seed + "|close_month", [
            "这个月就到这儿。下个月的事，下个月再说，先把今天过好。",
            "日子还长，我们下个月接着聊。",
        ])
    else:
        closing = _pick(seed + "|close_year", [
            "这一年就到这儿吧。明年，我还在这里。",
            "谢谢你这一年愿意跟我说那么多话。新的一年，我们慢慢来。",
        ])
    paragraphs.append(closing)

    kind_label = {"week": "周报", "month": "月报", "year": "年报"}.get(period, "周报")
    privacy_note = f"这份{kind_label}是在你的电脑上、用本地记录拼出来的：只统计了数量，没有摘录聊天原文，也没有联网。"
    written_on = f"{cur.year}年{cur.month}月{cur.day}日"
    title = f"{label} · {kind_label}"

    stats = []
    if c["chat_days"]:
        stats.append({"key": "chat_days", "label": "聊天的日子", "value": c["chat_days"], "unit": "天"})
    if total:
        stats.append({"key": "messages", "label": "说过的话", "value": total, "unit": "句"})
    if c["episodes"]:
        stats.append({"key": "memories", "label": "新记住的事", "value": c["episodes"], "unit": "件"})
    if c["diaries"]:
        stats.append({"key": "diaries", "label": "写下的日记", "value": c["diaries"], "unit": "篇"})
    if c["postcards"]:
        stats.append({"key": "postcards", "label": "寄出的明信片", "value": c["postcards"], "unit": "张"})
    if c["focus_count"]:
        stats.append({"key": "focus", "label": "专注陪伴", "value": c["focus_minutes"], "unit": "分钟",
                      "hint": f"{c['focus_count']} 次"})
    if c["proactive"]:
        hint = f"{c['proactive_answered']} 次接住了话" if c["proactive_answered"] else ""
        stats.append({"key": "proactive", "label": "主动开口", "value": c["proactive"], "unit": "次",
                      "hint": hint})

    copy_text = "\n".join([
        title,
        "",
        "\n\n".join(paragraphs),
        "",
        "—— 小桌",
        written_on,
        "",
        privacy_note,
    ])

    return {
        "ok": True,
        "period": period,
        "offset": offset,
        "label": label,
        "lead": lead,
        "title": title,
        "paragraphs": paragraphs,
        "stats": stats,
        "privacy_note": privacy_note,
        "written_on": written_on,
        "signature": "—— 小桌",
        "copy_text": copy_text,
        "can_prev": True,
        "can_next": offset < 0,
        "empty": not has_any,
        "counts": {
            "chat_days": c["chat_days"],
            "user_msgs": c["user_msgs"],
            "pet_msgs": c["pet_msgs"],
            "messages": total,
            "proactive": c["proactive"],
            "proactive_answered": c["proactive_answered"],
            "late_nights": c["late_nights"],
            "episodes": c["episodes"],
            "diaries": c["diaries"],
            "postcards": c["postcards"],
            "focus_count": c["focus_count"],
            "focus_minutes": c["focus_minutes"],
        },
        "range": {
            "start": start_d.isoformat(),
            "end": (end_d - _dt.timedelta(days=1)).isoformat(),
        },
    }