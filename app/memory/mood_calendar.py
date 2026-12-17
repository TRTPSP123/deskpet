# -*- coding: utf-8 -*-
"""心情日历（J6）：只读本地聊天，按天汇总用户消息里的情绪词。

口径：
- 优先读本机 `affect_events` 里主模型已标注的情绪（source='llm'、confidence>=0.55、非危机），
  能识别“我考上了”这类没有情绪关键词的隐含情绪；当天没有模型标注时，才退回
  `messages` 原话 + 规则情绪识别（`app/persona/emotion.py`）。不调模型、不联网、不写库；
- 每天只取当天命中最多的那个情绪，标成 `happy / calm / low / anxious / angry`；
  没命中情绪词（或全是 calm 0.0）的天不涂色，宁缺毋滥；
- 只给"当天大概什么味道"的参考，不下诊断、不贴人格标签；
- 返回本月的日记天数（标题），方便日历上点开跳当天日记。
"""
from __future__ import annotations

import datetime as _dt
import re

_TZ = _dt.timezone(_dt.timedelta(hours=8))

LABELS = {
    "happy": "开心",
    "calm": "平静",
    "low": "有点低落",
    "anxious": "有点担心",
    "angry": "有点生气",
}


def _bounds(month: str) -> tuple[str, int, int]:
    m = re.fullmatch(r"(\d{4})-(\d{2})", (month or "").strip())
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        now = _dt.datetime.now(_TZ)
        y, mo = now.year, now.month
    if not (1 <= mo <= 12) or not (2000 <= y <= 2100):
        raise ValueError("month")
    start = _dt.datetime(y, mo, 1, tzinfo=_TZ)
    end = _dt.datetime(y + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 1, tzinfo=_TZ)
    return f"{y:04d}-{mo:02d}", int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def calendar(month: str = "") -> dict:
    """某个月的每日心情 + 已写日记列表。"""
    from .. import db
    from ..persona import emotion as emotion_mod

    ym, lo, hi = _bounds(month)
    conn = db.get_conn()

    rows = conn.execute(
        "SELECT content, time FROM messages "
        "WHERE role='user' AND status='normal' AND time >= ? AND time < ? "
        "ORDER BY time ASC",
        (lo, hi),
    ).fetchall()

    day_scores: dict[str, dict[str, float]] = {}
    day_hits: dict[str, dict[str, int]] = {}
    for r in rows:
        text = (r["content"] or "").strip()
        if not text:
            continue
        label, intensity = emotion_mod.detect_emotion(text[:600])
        if intensity <= 0 or label not in LABELS:
            continue
        day = _dt.datetime.fromtimestamp(int(r["time"]) / 1000.0, _TZ).strftime("%Y-%m-%d")
        sc = day_scores.setdefault(day, {})
        hc = day_hits.setdefault(day, {})
        sc[label] = sc.get(label, 0.0) + 1.0 + float(intensity)
        hc[label] = hc.get(label, 0) + 1

    # 大模型标注优先：按主模型对用户每句话给出的情绪事件聚合（更懂隐含情绪）；
    # 标成 calm 的不涂色，避免把普通闲聊全涂成“平静”。
    llm_to_cal = {
        "joy": "happy", "warm": "happy", "excited": "happy",
        "low": "low", "hurt": "low",
        "anxious": "anxious", "irritated": "angry",
    }
    llm_scores: dict[str, dict[str, float]] = {}
    llm_hits: dict[str, dict[str, int]] = {}
    try:
        erows = conn.execute(
            "SELECT emotion, intensity, created_at FROM affect_events "
            "WHERE source='llm' AND confidence >= 0.55 AND crisis = 0 "
            "AND created_at >= ? AND created_at < ? ORDER BY created_at ASC",
            (lo, hi),
        ).fetchall()
        for r in erows:
            lab = llm_to_cal.get(str(r["emotion"] or "").strip().lower())
            if not lab:
                continue
            day = _dt.datetime.fromtimestamp(int(r["created_at"]) / 1000.0, _TZ).strftime("%Y-%m-%d")
            sc = llm_scores.setdefault(day, {})
            hc = llm_hits.setdefault(day, {})
            intens = max(0.0, min(1.0, float(r["intensity"] or 0.0)))
            sc[lab] = sc.get(lab, 0.0) + 1.0 + intens
            hc[lab] = hc.get(lab, 0) + 1
    except Exception:
        llm_scores, llm_hits = {}, {}

    days: dict[str, dict] = {}
    for day in sorted(set(day_scores) | set(llm_scores)):
        if day in llm_scores:
            sc, hc, src = llm_scores[day], llm_hits.get(day, {}), "llm"
        else:
            sc, hc, src = day_scores[day], day_hits.get(day, {}), "rule"
        top = max(sc, key=sc.get)
        days[day] = {
            "mood": top,
            "label": LABELS[top],
            "count": int(hc.get(top, 0)),
            "source": src,
        }

    diaries: dict[str, str] = {}
    try:
        drows = conn.execute(
            "SELECT day, title FROM diaries WHERE day >= ? AND day < ? "
            "AND text IS NOT NULL AND text != '' ORDER BY day ASC",
            (ym + "-01", ym + "-32"),
        ).fetchall()
        for r in drows:
            title = (r["title"] or "").strip()
            diaries[r["day"]] = title[:40]
    except Exception:
        diaries = {}

    today = _dt.datetime.now(_TZ).strftime("%Y-%m-%d")
    return {"month": ym, "days": days, "diaries": diaries, "labels": LABELS, "today": today}