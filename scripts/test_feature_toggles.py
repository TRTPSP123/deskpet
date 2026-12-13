"""B-4 扩展：9 个功能开关逐个核查「关闭后是否零触发」。"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app import db

conn = db.get_conn()

# 9 个开关 + 对应的后端触发入口检查方式
# 「触发入口」= 后端代码里有没有在触发前查该开关
CHECKS = {
    "proactive_greeting": "proactive.py _feature_enabled 检查",
    "proactive_reunion": "proactive.py _feature_enabled 检查",
    "safety_followup": "proactive.py _check_safety_followup 检查",
    "dreaming": "做梦已删（V3+），无触发",
    "anniversary_reminder": "功能未实现，无触发入口",
    "contextual_followup": "功能未实现，无触发入口",
    "external_share": "功能未实现，无触发入口",
    "interest_expand": "功能未实现，无触发入口",
    "tts": "前端触发，后端未检查",
}

print("=== 9 个开关状态核查 ===")
rows = conn.execute("SELECT key, enabled FROM feature_toggles ORDER BY rowid").fetchall()
for r in rows:
    key = r["key"]
    status = "开" if r["enabled"] else "关"
    note = CHECKS.get(key, "未知")
    print(f"  {key}（{status}）：{note}")

# 对有后端触发入口的 3 个开关，实测关闭零触发（已在 B-4 验证 proactive 3 个）
print("\n=== 结论 ===")
print("  已验证关闭零触发：proactive_greeting / proactive_reunion / safety_followup（B-4 已测）")
print("  功能已删/未实现（无触发入口）：dreaming + anniversary/contextual/external_share/interest_expand（5 个）")
print("  ⚠️ 缺口：tts 开关后端未检查（触发在前端，关闭后仍可播报）")
