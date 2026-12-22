"""情绪识别：五类离散标签 + 强度（V2 简化版，规则级）。

对应文档 8.3。第 3 周用于 salience 计算；第 4 周补惯性/过渡。
标签：happy / calm / low / anxious / angry；强度 0~1。
"""
from __future__ import annotations

EMOTION_KEYWORDS: dict[str, list[str]] = {
    "happy": ["开心", "高兴", "哈哈", "嘻嘻", "喜欢", "兴奋", "期待", "快乐", "太棒", "棒", "爽", "耶", "好开心", "高兴坏了"],
    "calm": ["平静", "还好", "没事", "正常", "一般", "凑合", "还行", "淡定"],
    "low": ["难过", "伤心", "累", "疲惫", "低落", "沮丧", "失望", "委屈", "想哭", "emo", "丧", "烦", "郁闷", "难受", "心累", "孤单", "孤独", "不开心"],
    "anxious": ["焦虑", "担心", "紧张", "害怕", "慌", "不安", "压力", "着急", "怕", "忐忑"],
    "angry": ["生气", "气死", "愤怒", "火大", "讨厌", "可恶", "烦死", "气人", "恼火", "来气", "发火", "气炸"],
}

INTENSIFIERS = ["死", "太", "很", "超", "特别", "非常", "极", "爆", "巨", "超级", "要命"]

SELF_WORDS = ["我", "我的", "自己", "本人", "咱", "我们", "我们家", "我妈", "我爸", "我老婆", "我老公", "我男朋友", "我女朋友", "我家"]


_NEG_WORDS = ("不", "没", "未", "别", "莫")


def _phrase_spans(text: str, words: list[str] | tuple[str, ...]) -> list[tuple[int, int, str]]:
    """返回不重叠的词命中区间：长词优先，已被长词覆盖的短词不再重复计分。"""
    hits: list[tuple[int, int, str]] = []
    for w in words:
        if not w:
            continue
        start = 0
        while True:
            i = text.find(w, start)
            if i < 0:
                break
            hits.append((i, i + len(w), w))
            start = i + 1
    hits.sort(key=lambda x: (-(x[1] - x[0]), x[0]))
    picked: list[tuple[int, int, str]] = []
    for hit in hits:
        if any(not (hit[1] <= a or hit[0] >= b) for a, b, _ in picked):
            continue
        picked.append(hit)
    return picked


def _negated_before(text: str, start: int, window: int = 3) -> bool:
    """命中词前一小段（不跨标点/空白）里是否有否定词。"""
    seg = text[max(0, start - window):start]
    for ch in "，,。.！!？?；;：:\n ":
        if ch in seg:
            seg = seg.rsplit(ch, 1)[-1]
    return any(n in seg for n in _NEG_WORDS)


def detect_emotion(text: str) -> tuple[str, float]:
    """返回 (label, intensity)。无情绪命中默认 ('calm', 0.0)。"""
    t = text or ""
    scores: dict[str, float] = {k: 0.0 for k in EMOTION_KEYWORDS}
    all_hits: list[tuple[int, int, str, str]] = []
    for label, words in EMOTION_KEYWORDS.items():
        for s, e, w in _phrase_spans(t, words):
            all_hits.append((s, e, label, w))
    # 跨类也按“长词优先、区间不重叠”去重（如「不开心」覆盖「开心」）
    all_hits.sort(key=lambda x: (-(x[1] - x[0]), x[0]))
    picked: list[tuple[int, int, str, str]] = []
    for hit in all_hits:
        if any(not (hit[1] <= a or hit[0] >= b) for a, b, _, _ in picked):
            continue
        picked.append(hit)
    for s, _e, label, _w in picked:
        if _negated_before(t, s):
            # “不开心/不太开心”归到低落；“不累/没生气”这类否定负面词不记情绪
            if label == "happy":
                scores["low"] += 1.0
            continue
        scores[label] += 1.0
    best = max(scores, key=scores.get)
    best_score = scores[best]
    if best_score == 0:
        return ("calm", 0.0)
    intensity = min(1.0, 0.4 + 0.2 * best_score)
    for _s, _e, intens in _phrase_spans(t, INTENSIFIERS):
        if intens:
            intensity += 0.1
    return (best, min(1.0, intensity))


def self_relevance(text: str) -> float:
    """自我相关性 0~1：第一人称陈述起步 0.5，多词递增；无自我词 0.1。"""
    count = len(_phrase_spans(text or "", SELF_WORDS))
    if count == 0:
        return 0.1
    return min(1.0, 0.5 + 0.15 * (count - 1))


def salience(text: str) -> float:
    """显著性（文档 7.2 简化版）：0.60×情绪强度 + 0.40×自我相关性。"""
    _, emo_intensity = detect_emotion(text)
    return round(0.60 * emo_intensity + 0.40 * self_relevance(text), 3)
