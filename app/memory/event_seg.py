# -*- coding: utf-8 -*-
"""D4 事件分段记忆（先影子，不接线上）。

按“话题 / 意图 / 状态变化”边界把最近会话切成完整事件，保留边界锚点与
原文关键句，供离线对照现有 episodes 检索使用。

约束：
- 纯本地、确定性、0 LLM、不读写数据库、不接入线上检索/提示词；
- 只有影子对照胜出（跨轮因果探针准确率提升且 token 不升）才考虑上线。
"""
from __future__ import annotations

import re

# 显式话题/意图切换标记（出现在新事件开头）
_TOPIC_MARKERS = (
    "换个话题", "换个事", "换件事", "对了，", "对了,", "还有件事", "还有个事",
    "另外一件事", "另外还有个事", "不说这个了", "不聊这个", "聊点别的",
    "说回", "下个问题", "再说一个", "还有，", "还有,",
)

# 决策/原因/约束线索：用于从事件内挑关键句，不调模型
# 2026-12-18 补：真实口语里"定下来"很少说"决定"，多数是"算了…""改成…""选了…"，
# 原表漏掉这些完成态词，导致摘要只留开场铺垫句（"我在想要不要…"），决策句整句丢掉。
_DECISION_CUES = ("决定", "定了", "就定", "就选", "还是选", "排除", "不选", "否掉", "放弃", "最后",
                  "算了", "改成", "选了", "订了", "报了", "买了", "退了", "签了", "约了", "分期",
                  "不去了", "不做了", "不考了", "不买了", "不要了", "换成", "换成", "还是买", "还是报",
                  # K267：口语里"那就…了 / 就买 / 就报"是决策句，之前漏掉 → 摘要只剩开场句（#8「那就养猫了」）
                  "那就", "定下来", "就买", "就报", "就换", "就租", "就搬", "就学", "就留", "就养",
                  "就请", "就找", "就去")
_REASON_CUES = ("因为", "主要", "原因", "担心", "怕", "预算", "时间不够", "太贵", "太远",
                "不方便", "风险", "折腾", "犹豫", "转车", "耗时", "排队", "超")


def _clip(text: str, n: int = 40) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t if len(t) <= n else t[: n - 1] + "…"


def _is_user(msg: dict) -> bool:
    return (msg.get("role") or "") == "user"


def _boundary_reason(prev: dict | None, cur: dict, gap_ms: int) -> str | None:
    if prev is None:
        return "start"
    t0 = int(prev.get("time") or 0)
    t1 = int(cur.get("time") or 0)
    if t0 and t1 and t1 - t0 >= gap_ms:
        return "time_gap"
    if _is_user(cur):
        text = (cur.get("content") or "").strip()
        if any(text.startswith(m) or m in text[:12] for m in _TOPIC_MARKERS):
            return "explicit_marker"
    return None


def _score_line(text: str) -> int:
    s = 0
    if any(c in text for c in _DECISION_CUES):
        s += 2
    if any(c in text for c in _REASON_CUES):
        s += 2
    if "《" in text or "》" in text:
        s += 1
    return s


def _keywords_of(text: str, limit: int = 16) -> list[str]:
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    grams = [t[i:i + 2] for i in range(max(0, len(t) - 1))]
    freq: dict[str, int] = {}
    for g in grams:
        freq[g] = freq.get(g, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    return [g for g, _ in ranked[:limit]]


def summarize_event(msgs: list[dict], max_lines: int = 3, line_clip: int = 32) -> dict:
    """把一个事件内的消息压成可读摘要：首句锚点 + 关键决策/原因句（原文截断，最多 3 句控 token）。"""
    users = [m for m in msgs if _is_user(m)]
    if not users:
        users = list(msgs)
    first = users[0]
    rest = users[1:]
    scored = []
    for idx, m in enumerate(rest):
        text = (m.get("content") or "").strip()
        sc = _score_line(text)
        if sc > 0:
            scored.append((sc, idx, m))
    # K269：事件最后一句 user 消息通常是「最新状态 / 结果」（如「装完测了下，卧室从一格到三格」）。
    # 它没有决策/原因线索、得 0 分 → 摘要只停在「买的时候…只有一格」这种中间态，模型照旧状态说，
    # 与后文矛盾（K268 带历史裁判在 #17 换路由器 发现）。给尾句 1 分底分（低于决策/原因句的 2 分）：
    # 有空位时才进摘要，不挤掉 ≥2 分的关键句。
    if rest:
        last = rest[-1]
        last_text = (last.get("content") or "").strip()
        if last_text and all(m is not last for _, _, m in scored):
            scored.append((max(_score_line(last_text), 1), len(rest) - 1, last))
    # 取得分最高的至多 max_lines-1 句，再按原顺序排回去（保持因果顺序）
    picked = sorted(scored, key=lambda x: (-x[0], x[1]))[: max(0, max_lines - 1)]
    picked.sort(key=lambda x: x[1])
    lines = [_clip(first.get("content") or "", line_clip)]
    for _, _, m in picked:
        lines.append(_clip(m.get("content") or "", line_clip))
    summary = "；".join(x for x in lines if x)
    all_text = " ".join((m.get("content") or "") for m in users)
    return {
        "summary": summary,
        "key_lines": [m.get("seq") for m in [first] + [m for _, _, m in picked]],
        "keywords": _keywords_of(all_text),
        "user_turns": len(users),
    }


def segment_events(messages: list[dict], max_messages: int = 200,
                   gap_minutes: int = 30) -> list[dict]:
    """把最近 max_messages 条消息按边界切成事件；返回带边界锚点的事件列表。"""
    msgs = sorted(list(messages or []), key=lambda m: int(m.get("seq") or 0))[-max_messages:]
    gap_ms = int(gap_minutes) * 60 * 1000
    events: list[dict] = []
    cur: list[dict] = []
    cur_reason = "start"
    prev = None
    for m in msgs:
        why = _boundary_reason(prev, m, gap_ms)
        if why and cur:
            events.append(_pack(cur, cur_reason))
            cur = []
            cur_reason = why
        elif why and not cur:
            cur_reason = why if cur_reason == "start" else cur_reason
        cur.append(m)
        prev = m
    if cur:
        events.append(_pack(cur, cur_reason))
    for i, e in enumerate(events):
        e["id"] = f"ev-{i + 1:03d}"
    return events


def _pack(msgs: list[dict], reason: str) -> dict:
    info = summarize_event(msgs)
    return {
        "seq_start": int(msgs[0].get("seq") or 0),
        "seq_end": int(msgs[-1].get("seq") or 0),
        "boundary_reason": reason,
        "time_start": int(msgs[0].get("time") or 0),
        "time_end": int(msgs[-1].get("time") or 0),
        "message_count": len(msgs),
        # 原句留一手：检索命中事件后要能把"最相关的那一句"带出来，
        # 只靠压缩摘要会把决策细节压掉（K260 A/B 实测的短板）
        "lines": [
            {"seq": int(m.get("seq") or 0),
             "role": str(m.get("role") or ""),
             "text": _clip(m.get("content") or "", 60), "full": (m.get("content") or "")}
            for m in msgs if (m.get("content") or "").strip()
        ],
        **info,
    }


def _bigrams(text: str) -> set[str]:
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(max(0, len(t) - 1))}


# 对话模板/提问里的通用 2-gram 不参与事件相关性打分，避免同模板串到别的事件
_GENERIC = (
    "之前那个的事为什么否掉最后选了哪个我在琢磨对比和还没定先排除吧因为"
    "我更倾向那就这么定预算也别超主要也是不想把时间都耗进去决定了不选要"
    "还是另一个嗯这个坎过不去有点犹豫不一定够还有件事换个话题不说这个了"
    "还有个事说回我自己的事计划事情方案问题一下一点时候可以就是不是"
)
_STOP_GRAMS = _bigrams(_GENERIC)


def _content_grams(text: str) -> set[str]:
    return _bigrams(text) - _STOP_GRAMS


# K267：单字内容重合（兜住"换个词就问不到"——探针说"英语/头发/减肥"，原话是"口语/短发/减十斤"）
# 只留实义字：去掉高频虚词/语气词/指示代词以及提问模板字（最、后、来、着、呢…）。
_CHAR_STOP = set("的了呢吗吧啊呀嘛哦哈嗯噢是我你他她它们这那哪个一在有就都很还要会能可以把被让给和"
                 "与跟才又再已经说着过地得之其于为以也还不没最后来着呢啥咋怎哪谁几多少些点")
_SMALLTALK_MAX_LEN = 10


def _content_chars(text: str) -> set[str]:
    return {ch for ch in (text or "") if ch.isalnum() and ch not in _CHAR_STOP}


def _smalltalk(e: dict) -> bool:
    """像寒暄/闲聊的事件（K267）：user 每句都很短（≤10 字）且没有决策/原因线索。

    线上带 12 轮今日闲聊时，「最近那件」常常是这种事件（如「在干嘛呢」）；
    它不是用户问的「旧事」，检索里降权、空手兜底时跳过。
    """
    lines = [ln for ln in (e.get("lines") or []) if (ln.get("role") or "") == "user"]
    if not lines:
        return True
    for ln in lines:
        text = str(ln.get("text") or "")
        if _score_line(text) > 0:
            return False
        if len(re.sub(r"\s+", "", text)) > _SMALLTALK_MAX_LEN:
            return False
    return True


def _best_line(e: dict, q: set[str], q_chars: set[str] | None = None, clip: int = 60) -> str:
    """在事件内挑与查询最相关的那一句（钉住决策句，别被摘要压掉）。

    2-gram 命中优先（×10），单字内容重合作次级排序（K267）。
    """
    qc = q_chars or set()
    best, best_hit = "", 0
    for ln in (e.get("lines") or []):
        text = str(ln.get("text") or "")
        g = _content_grams(text)
        hit = len(q & g) * 10 + (len(qc & _content_chars(text)) if qc else 0)
        if hit > best_hit:
            best, best_hit = text, hit
    return best[:clip] if best else ""


_CHAR_BONUS = 0.05       # 每个单字内容重合的加分，最多算 3 个（≤0.15）
_CHAR_BONUS_CAP = 3
_SMALLTALK_FACTOR = 0.25  # 闲聊事件在排序打分里打 2.5 折（K267）


def retrieve_events(events: list[dict], query: str, top: int = 2,
                    min_score: float = 0.05, max_chars: int = 220,
                    with_line: bool = True) -> list[dict]:
    """离线事件检索：查询与事件摘要/关键词的内容 2-gram 重合度 + 单字内容重合加分 + 近期小加权。"""
    q = _content_grams(query)
    q_chars = _content_chars(query)
    if not q and not q_chars:
        return []
    ranked = []
    n = max(1, len(events))
    for i, e in enumerate(events):
        grams = _content_grams(e.get("summary") or "")
        grams |= (set(e.get("keywords") or []) - _STOP_GRAMS)
        e_chars = _content_chars(e.get("summary") or "")
        # 匹配面扩到事件原句：摘要会漏掉决策句，只比摘要时换个说法就整条找不回
        for ln in (e.get("lines") or []):
            text = str(ln.get("text") or "")
            grams |= _content_grams(text)
            e_chars |= _content_chars(text)
        overlap = len(q & grams) if q else 0
        char_hit = len(q_chars & e_chars) if q_chars else 0
        if overlap <= 0 and char_hit <= 0:
            continue
        base = (overlap / max(1, min(len(q), len(grams)))) if overlap > 0 else 0.0
        bonus = min(char_hit, _CHAR_BONUS_CAP) * _CHAR_BONUS
        score = base + bonus
        if _smalltalk(e):
            score *= _SMALLTALK_FACTOR
        recency = (i + 1) / n * 0.03
        ranked.append((score + recency, e))
    ranked.sort(key=lambda x: -x[0])
    if not ranked:
        # 一个字都对不上时不要空手：用户问"之前那件"，最可能就是最近那件；
        # 但今日寒暄闲聊不是"旧事"——跳过闲聊事件（K267），没有非闲聊事件就宁可空手。
        last = None
        for e in reversed(events):
            if _smalltalk(e):
                continue
            last = e
            break
        if last is None:
            return []
        fallback = dict(last)
        text = fallback.get("summary") or ""
        fallback["summary"] = text if len(text) <= max_chars else text[: max_chars - 1] + "…"
        fallback["hit_line"] = ""
        fallback["_score"] = 0.0
        fallback["_fallback"] = "latest"
        return [fallback]
    best = ranked[0][0]
    out = []
    used = 0
    for score, e in ranked:
        if len(out) >= top:
            break
        if score < min_score or score < best * 0.55:
            continue
        room = max_chars - used
        if room <= 10:
            break
        text = e.get("summary") or ""
        hit = _best_line(e, q, q_chars) if with_line else ""
        # 摘要 + 命中句：命中句不在摘要里才补，避免重复占字数
        if hit and hit not in text:
            text = f"{text}（原话：{hit}）"
        piece = text if len(text) <= room else text[: room - 1] + "…"
        item = dict(e)
        item["summary"] = piece
        item["hit_line"] = hit
        item["_score"] = round(score, 4)
        out.append(item)
        used += len(piece) + 1
    return out


def build_context(events: list[dict], query: str, top: int = 2,
                  max_chars: int = 220) -> tuple[str, list[dict]]:
    got = retrieve_events(events, query, top=top, max_chars=max_chars)
    ctx = "；".join((e.get("summary") or "") for e in got)
    if len(ctx) > max_chars:
        ctx = ctx[: max_chars - 1] + "…"
    return ctx, got