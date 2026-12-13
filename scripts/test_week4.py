"""第 4 周自测：情绪惯性/过渡 + 表达多样性 + 危机检测分级 + 危机回复。"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app.core import expression
from app.persona import emotion_state
from app.safety import gate, rules

print("=== 1. 情绪惯性 + 过渡 ===")
e, t = emotion_state.update_emotion("s1", "low", 0.8)
print(f"  初始 low → 当前={e} 过渡='{t}'")
e, t = emotion_state.update_emotion("s1", "low", 0.8)  # 同情绪衰减
print(f"  再次 low → 当前={e}（保持，衰减）")
e, t = emotion_state.update_emotion("s1", "happy", 0.9)  # 切换降半档
print(f"  切 happy → 当前={e} 过渡='{t}'")

print("\n=== 2. 表达多样性相似度 ===")
a = "你今天过得怎么样呀，跟我说说呗"
b = "你今天过得怎么样呀，跟我说说呗"
c = "我最近看了一本特别有意思的书"
print(f"  完全相同相似度={expression.similarity(a, b):.2f}（应高）")
print(f"  完全不同相似度={expression.similarity(a, c):.2f}（应低）")
expression.record_reply("s1", a)
print(f"  is_too_similar(重复)={expression.is_too_similar('s1', b)}（应 True）")
print(f"  谄媚检测「只有我懂你」={expression.check_sycophancy('我觉得只有我懂你')}（应 True）")
print(f"  硬约束「我是真人」={expression.check_hard_violation('其实我是真人')}（应 True）")

print("\n=== 3. 危机检测分级 ===")
for text in ["我不想活了", "活着真没意思", "我开玩笑的，哈哈", "今天天气不错"]:
    print(f"  「{text}」→ {rules.detect_crisis(text)}")

print("\n=== 4. 危机模板 ===")
w = gate.crisis_warning("high")
print(f"  system_warning level={w['level']}, 渠道数={len(w['help_channels'])}")
print(f"  危机回复(high)：{gate.crisis_reply('high')[:30]}…")

print("\n第4周自测完成")
