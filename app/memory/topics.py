# -*- coding: utf-8 -*-
"""话题意愿台账（2026-11-29 主人拍板）：不按题材名单忌口，按他自己的口风判断。

为什么不用"忌口题材表"：他今天不喜欢悬疑，不代表明天不喜欢；而且他烦的常常不是题材，
是"你还在说这个"。所以这里记的是**具体话题的冷热**：
- 他说「别聊这个 / 不想聊 / 换个话题」→ 该话题记冷；
- 连着两次只回「嗯 / 哦 / 行」→ 上一轮聊的那个话题记冷（你不接，我就不说了）；
- 他主动展开、说得多 → 该话题记暖，以后可以多聊一点。

冷话题不硬删，只是在 system prompt 里提示「别再主动提」——他自己转回来还能接着聊。
三天没动静自动变淡，不记一辈子。
"""
from __future__ import annotations

import json
import re
import time

from .. import settings_store

KEY = "topics.watch"
COLD_TTL_MS = 3 * 24 * 3600 * 1000
WARM_TTL_MS = 7 * 24 * 3600 * 1000

# 「别聊这个」类：明确推开
_COLD = re.compile(
    r"(别|不要|不用|不想|不爱|懒得)(再)?(聊|说|谈|提|讲)|换个话题|换一个话题|"
    r"说点别的|聊点别的|说别的|没意思|不感兴趣|烦这个|腻了|别提了|不想聊这个")

# 「嗯 / 哦 / 行」：没接话。去掉标点和语气词之后还剩不到 4 个字就算。
_SHORT = re.compile(
    r"(嗯+|哦+|噢+|好|行|好吧|还行|随便|呵呵|哈+|哎|唉|。+|…+|\.{3,}|[!！?？~～])+")

# 能当"话题"记的锚点词（太长会记成整句，太短会误伤）
_TOPIC_WORDS = [
    "剧", "电视剧", "电影", "综艺", "动漫", "动画", "纪录片", "小说", "书", "游戏",
    "工作", "加班", "领导", "同事", "公司", "工资", "简历", "面试", "跳槽",
    "孩子", "娃", "老婆", "老公", "家里", "父母", "感情", "对象", "结婚", "离婚",
    "房子", "房贷", "股票", "基金", "钱", "体检", "医院", "药", "病", "减肥", "健身",
    "跑步", "天气", "旅游", "出游", "猫", "狗", "宠物", "音乐", "歌", "AI",
    "人工智能", "手机", "电脑", "编程", "论文", "房价", "加班费",
]


def _now() -> int:
    return int(time.time() * 1000)


def _load() -> dict:
    raw = settings_store.get(KEY, "")
    try:
        d = json.loads(raw) if raw else {}
    except Exception:
        return {}
    if not isinstance(d, dict):
        return {}
    # 读路径同样按 TTL 过滤：不能让过期冷话题一直挂在 prompt 里直到下次写入。
    now = _now()
    out = {}
    for k, v in d.items():
        if not isinstance(v, dict):
            continue
        score = int(v.get("s") or 0)
        ttl = COLD_TTL_MS if score < 0 else WARM_TTL_MS
        try:
            ts = int(v.get("ts") or 0)
        except Exception:
            ts = 0
        if ts and now - ts < ttl:
            out[k] = v
    return out


def _save(d: dict) -> None:
    now = _now()
    keep = {}
    for k, v in d.items():
        if not isinstance(v, dict):
            continue
        score = int(v.get("s") or 0)
        ttl = COLD_TTL_MS if score < 0 else WARM_TTL_MS
        if now - int(v.get("ts") or 0) < ttl:
            keep[k] = v
    settings_store.set(KEY, json.dumps(keep, ensure_ascii=False))


def mark_cold(topic: str, weight: int = 1) -> bool:
    t = (topic or "").strip()[:12]
    if not t:
        return False
    d = _load()
    d[t] = {"s": int((d.get(t) or {}).get("s", 0)) - abs(weight), "ts": _now()}
    _save(d)
    return True


def mark_warm(topic: str, weight: int = 1) -> bool:
    t = (topic or "").strip()[:12]
    if not t:
        return False
    d = _load()
    d[t] = {"s": min(3, int((d.get(t) or {}).get("s", 0)) + abs(weight)), "ts": _now()}
    _save(d)
    return True


def is_cold(topic: str) -> bool:
    v = _load().get((topic or "").strip()[:12]) or {}
    return int(v.get("s", 0) or 0) <= -1


def cold_topics(limit: int = 6) -> list[str]:
    return [k for k, v in _load().items() if int((v or {}).get("s", 0)) <= -1][:limit]


def warm_topics(limit: int = 5) -> list[str]:
    items = [(k, int((v or {}).get("s", 0))) for k, v in _load().items()]
    items = [x for x in items if x[1] >= 1]
    items.sort(key=lambda x: -x[1])
    return [k for k, _ in items[:limit]]


def _guess_topic(text: str) -> str:
    """从一段话里挑一个能当话题锚的词：优先取最长命中的那个。"""
    t = text or ""
    hits = [w for w in _TOPIC_WORDS if w in t]
    if not hits:
        return ""
    return max(hits, key=len)


def _last_assistant_text(session_id: str) -> str:
    try:
        from .. import db
        row = db.get_conn().execute(
            "SELECT content FROM messages WHERE session_id=? AND role IN ('assistant','proactive') "
            "AND status='normal' ORDER BY seq DESC LIMIT 1", (session_id or "",)
        ).fetchone()
        return (row["content"] if row else "") or ""
    except Exception:
        return ""


def observe(session_id: str, text: str) -> dict:
    """每轮用户消息后调一次：更新这个会话的话题冷热。返回本次变化。

    只读他的口风，不改任何别的表——坏了也只是话题记得不准，不该拦住聊天。
    """
    out = {"cold": [], "warm": []}
    t = (text or "").strip()
    if not t:
        return out
    prev = _last_assistant_text(session_id)
    short_key = f"topics.short.{session_id}"

    # 1) 明确推开：「别聊这个」「换个话题」
    if _COLD.search(t):
        obj = _guess_topic(t) or _guess_topic(prev)
        if obj and mark_cold(obj):
            out["cold"].append(obj)
            _reset_short(short_key)
        return out

    # 2) 只回「嗯/哦/行」：连着两次，就把上一轮那个话题记冷
    rest = _SHORT.sub("", t).strip()
    if len(rest) <= 3:
        n = _bump_short(short_key)
        if n >= 2:
            obj = _guess_topic(prev)
            if obj and mark_cold(obj):
                out["cold"].append(obj)
            _reset_short(short_key)
        return out

    _reset_short(short_key)
    # 3) 主动展开：够长、且落在某个话题上，就算他愿意聊
    if len(t) >= 15:
        obj = _guess_topic(t)
        if obj and mark_warm(obj):
            out["warm"].append(obj)
    return out


def _bump_short(key: str) -> int:
    try:
        n = int(settings_store.get(key, "0") or 0) + 1
    except Exception:
        n = 1
    settings_store.set(key, str(n))
    return n


def _reset_short(key: str) -> None:
    try:
        settings_store.set(key, "0")
    except Exception:
        pass


def cold_block() -> str:
    """拼进 system：告诉他这些别主动提。没有就不占位。"""
    cold = cold_topics()
    if not cold:
        return ""
    return (
        "\n\n【他最近不想聊这些】" + "、".join(cold) +
        "——他明确说过不想聊，或者连着几次只回一两声。"
        "别主动提起、别换个说法绕回去、别追问；他自己转回来再接着聊。"
        "其它话题照常，不用躲。"
    )
