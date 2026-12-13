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


def detect_emotion(text: str) -> tuple[str, float]:
    """返回 (label, intensity)。无情绪命中默认 ('calm', 0.0)。"""
    scores: dict[str, float] = {k: 0.0 for k in EMOTION_KEYWORDS}
    for label, words in EMOTION_KEYWORDS.items():
        for w in words:
            if w in text:
                scores[label] += 1.0
    best = max(scores, key=scores.get)
    best_score = scores[best]
    if best_score == 0:
        return ("calm", 0.0)
    intensity = min(1.0, 0.4 + 0.2 * best_score)
    for intens in INTENSIFIERS:
        if intens in text:
            intensity += 0.1
    return (best, min(1.0, intensity))


def self_relevance(text: str) -> float:
    """自我相关性 0~1：第一人称陈述起步 0.5，多词递增；无自我词 0.1。"""
    count = sum(1 for w in SELF_WORDS if w in text)
    if count == 0:
        return 0.1
    return min(1.0, 0.5 + 0.15 * (count - 1))


def salience(text: str) -> float:
    """显著性（文档 7.2 简化版）：0.60×情绪强度 + 0.40×自我相关性。"""
    _, emo_intensity = detect_emotion(text)
    return round(0.60 * emo_intensity + 0.40 * self_relevance(text), 3)
