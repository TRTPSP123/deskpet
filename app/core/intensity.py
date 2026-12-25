"""回合形式信号 intensity（`20-细节层.md` ④ 续「收正三」）。

设计约束（照文档，不自由发挥）：
- 它是**这一轮"说得多用力"的形式信号**，不是情绪判断，不建 emotion 字段；
- **过阈只开一次合法位**：同一条消息最多给一次"额外表现"的机会（第二遍改写、
  一笔额外的括号、一次假设槽），**没有线性放大**——0.9 不比 0.7 多给几次；
- 只看形式：标点密度、重复字符、长度、全大写；不看词义（不判"他是不是生气"）。

用法：
    from .core import intensity as it
    s = it.score("你怎么又这样！！！我真是服了……")
    if it.over(s["score"]):
        if it.permit(f"{session_id}:{seq}"):   # 同一轮只放行一次
            ...                                # 走"额外表现"的那条路
"""
from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict

# 阈值：≥ 这个分算"过阈"（激进）
THRESHOLD = 0.48

# 同一键只放行一次；最多记这么多键（防内存长）
_ONCE_CAP = 500
_ONCE_LOCK = threading.Lock()  # K631：permit/reset 并发保护
_once: "OrderedDict[str, int]" = OrderedDict()

_RE_REPEAT = re.compile(r"([^\W\d_])\1{2,}")
_RE_CAPS = re.compile(r"[A-Z]{3,}")

BANDS = ((0.0, "calm"), (0.35, "normal"), (0.65, "heated"))


def _safe_float(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None or value == "":
        return float(default)
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if not math.isfinite(f):
        return float(default)
    return f


def _band(score: float) -> str:
    s = _safe_float(score, 0.0)
    name = "calm"
    for lo, nm in BANDS:
        if s >= lo:
            name = nm
    return name


def score(text: str) -> dict:
    """返回 {score, band, signals, notes}。空文本 → 0 分。"""
    if text is None:
        t = ""
    elif isinstance(text, str):
        t = text.strip()
    else:
        t = str(text).strip()
    if not t:
        return {"score": 0.0, "band": "calm", "signals": [], "notes": []}

    s = 0.0
    signals: list[str] = []
    notes: list[str] = []

    n = len(t)
    bang = t.count("!") + t.count("！")
    ask = t.count("?") + t.count("？")
    dots = t.count("…") + (1 if "..." in t else 0)

    if bang >= 3:
        s += 0.50
        signals.append("exclaim")
        notes.append(f"感叹号 {bang} 个")
    elif bang == 2:
        s += 0.25
        signals.append("exclaim")
        notes.append(f"感叹号 {bang} 个")
    if ask >= 3:
        s += 0.45
        signals.append("question")
        notes.append(f"问号 {ask} 个")
    elif ask == 2:
        s += 0.20
        signals.append("question")
        notes.append(f"问号 {ask} 个")
    if dots >= 1:
        s += 0.15
        signals.append("ellipsis")
        notes.append("带省略号/停顿")
    if _RE_REPEAT.search(t):
        s += 0.20
        signals.append("repeat")
        notes.append("有重复字符（啊啊啊 / 好好好）")
    if _RE_CAPS.search(t):
        s += 0.20
        signals.append("caps")
        notes.append("有大写强调")
    # 极短且无标点：更像"甩一句"，但权重低（它也可能是忙）
    if n <= 3 and not (bang or ask or dots):
        s += 0.10
        signals.append("terse")
        notes.append("很短、没标点")

    # 长度本身不放大力度，只在中段加一点点（说得多 ≠ 说得用力）
    if 60 <= n <= 200:
        s += 0.05

    # 多信号叠加才更容易过阈（这正是"过阈要少见"的意思）
    if len(signals) >= 3:
        s += 0.10

    s = round(min(1.0, s), 3)
    return {"score": s, "band": _band(s), "signals": signals, "notes": notes}


def over(value, threshold: float = THRESHOLD) -> bool:
    """当前分数是否过阈。score() 返回的是 dict，这里两种入参都收（免得调用方踩坑）。"""
    if isinstance(value, dict):
        value = value.get("score", 0.0)
    if isinstance(value, bool):
        return False
    f = _safe_float(value, 0.0)
    th = _safe_float(threshold, THRESHOLD)
    return f >= th


def permit(key: str) -> bool:
    """同一轮的"额外表现合法位"：第一次 True，之后 False（不累积）。"""
    if key is None:
        k = ""
    elif isinstance(key, str):
        k = key.strip()
    else:
        k = str(key).strip()
    if not k:
        return False
    with _ONCE_LOCK:
        if k in _once:
            return False
        _once[k] = 1
        while len(_once) > _ONCE_CAP:
            _once.popitem(last=False)
        return True


def reset() -> None:
    with _ONCE_LOCK:
        _once.clear()
