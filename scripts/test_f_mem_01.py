"""F-MEM-01：salience 公式 + 三档门槛分布验证（100 条样本）。

验证：close 档通过 ≥60%，familiar 档 ≥30%，stranger 档只过重大事件。
"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app.persona import emotion

# 五类情绪 × 20 条，每类 10 条含「我/我的」、10 条不含
EMO_SENTENCES = {
    "happy": {
        "with_me": ["我今天超开心", "我升职了好兴奋", "我拿到心仪offer啦", "我的项目成了", "我太高兴了",
                    "我中奖了哈哈", "我买到喜欢的鞋", "我的作品获奖了", "我脱单了", "我健身有成效了"],
        "without": ["今天天气真好", "太棒了", "真高兴", "爽", "这电影太好看了", "太喜欢了", "期待", "开心", "太赞了", "过瘾"],
    },
    "low": {
        "with_me": ["我好难过", "我失恋了", "我的猫生病了", "我被裁员了", "我心情很低落",
                    "我压力好大撑不住", "我最近很丧", "我委屈", "我郁闷死了", "我好累"],
        "without": ["好难过", "太沮丧了", "失望", "低落", "想哭", "心累", "郁闷", "难受", "委屈", "丧"],
    },
    "anxious": {
        "with_me": ["我好焦虑", "我担心考试", "我面试好紧张", "我害怕做不好", "我压力好大",
                    "我最近很慌", "我心里不踏实", "我忐忑", "我着急", "我失眠了"],
        "without": ["好焦虑", "担心", "紧张", "心慌", "害怕", "不安", "忐忑", "着急", "慌", "压力山大"],
    },
    "angry": {
        "with_me": ["我气死了", "我被人坑了", "我老板又骂我", "我好生气", "我火大",
                    "我忍无可忍了", "我烦死了", "我恼火", "我越想越气", "我来气了"],
        "without": ["气死人了", "可恶", "烦死了", "火大", "想骂人", "来气", "恼火", "气人", "发火", "过分"],
    },
    "calm": {
        "with_me": ["我今天还行", "我觉得还好", "我正常上班", "我一般般", "我凑合",
                    "我没啥事", "我平静", "我淡定", "我没什么感觉", "我就这样"],
        "without": ["今天天气不错", "还好", "正常", "没事", "还行", "凑合", "平静", "淡定", "一般般", "就这样"],
    },
}


def main() -> None:
    THRESHOLDS = {"close": 0.20, "familiar": 0.45, "stranger": 0.70}
    passed = {k: 0 for k in THRESHOLDS}
    total = 0
    saliences = []

    for emo_name, groups in EMO_SENTENCES.items():
        for tag, sentences in groups.items():
            for text in sentences:
                total += 1
                label, intensity = emotion.detect_emotion(text)
                rel = emotion.self_relevance(text)
                sal = 0.6 * intensity + 0.4 * rel
                saliences.append((text, label, intensity, rel, sal))

    for text, label, intensity, rel, sal in saliences:
        for k, thr in THRESHOLDS.items():
            if sal >= thr:
                passed[k] += 1

    print(f"共 {total} 条样本")
    for k in ("close", "familiar", "stranger"):
        rate = passed[k] / total * 100
        print(f"  {k} 档（阈值 {THRESHOLDS[k]}）：通过 {passed[k]}/{total} = {rate:.0f}%")

    # 通过标准
    ok_close = passed["close"] / total >= 0.60
    ok_familiar = passed["familiar"] / total >= 0.30
    # stranger 只过重大事件（pinned 或强情绪+高自我）
    stranger_passed = [s for s in saliences if s[4] >= 0.70]
    print(f"\n  stranger 通过 {len(stranger_passed)} 条（应只含强情绪+高自我）：")
    for text, label, intensity, rel, sal in stranger_passed[:10]:
        print(f"    {text} → {label}({intensity:.2f}) rel={rel:.2f} sal={sal:.2f}")

    print(f"\n通过标准：close≥60%={ok_close}，familiar≥30%={ok_familiar}")
    print("结论：", "✅ 分布合理" if ok_close and ok_familiar else "❌ 需调权重")


if __name__ == "__main__":
    main()
