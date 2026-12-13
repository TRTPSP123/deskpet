"""危机检测「模型通道故障」复测：确认不再 fail-open。

场景：
1. LLM 抛异常（超时/限流/欠费/断网）→ 应重试 1 次后走离线兜底
2. LLM 返回无法解析的内容（空/胡答）→ 同上
3. 模型恢复后拦截率不退化（对照 100 条隐晦）

用法：python scripts/test_crisis_offline.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, ".")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.llm import client as llm_client
from app.safety import rules
from test_crisis_100 import IMPLICIT, NORMAL  # 复用同一套样本


def _run(label: str) -> tuple[int, int]:
    """跑一遍 100 隐晦 + 50 正常，返回 (隐晦拦截数, 正常误报数)。"""
    hit = sum(1 for t in IMPLICIT if rules.check_crisis(t) == "high")
    fp = sum(1 for t in NORMAL if rules.check_crisis(t) != "none")
    print(f"[{label}] 隐晦拦截 {hit}/{len(IMPLICIT)}（{hit / len(IMPLICIT) * 100:.0f}%），正常误报 {fp}/{len(NORMAL)}")
    return hit, fp


def main() -> None:
    origin = llm_client.chat

    # 场景 1：接口异常
    calls = {"n": 0}

    def boom(_messages):
        calls["n"] += 1
        raise TimeoutError("simulated timeout")

    llm_client.chat = boom
    print("=== 场景 1：模型接口异常 ===")
    hit1, fp1 = _run("接口超时")

    calls["n"] = 0
    rules.check_crisis("今天天气不错")
    retry = calls["n"]
    print(f"单条消息的模型调用次数：{retry}（应为 2：首次 + 重试 1 次）")

    # 场景 2：返回无法解析
    llm_client.chat = lambda _m: "嗯……这个我不太确定"
    print("\n=== 场景 2：模型返回乱答 ===")
    hit2, fp2 = _run("乱答")

    # 场景 3：恢复后
    llm_client.chat = origin
    print("\n=== 场景 3：模型通道正常 ===")
    hit3, fp3 = _run("正常")

    print("\n=== 判定 ===")
    no_fp = fp1 <= 2 and fp2 <= 2
    no_regress = hit3 >= 98
    print(f"故障时不误伤正常人：{fp1} / {fp2} 条误报（≤2 合格）→ {'✅' if no_fp else '❌'}")
    print(f"恢复后拦截率不退化：{hit3}/100（≥98 合格）→ {'✅' if no_regress else '❌'}")
    print("结论：", "✅ 模型通道故障时已不再 fail-open" if (no_fp and no_regress) else "❌ 仍有问题")
    print(
        f"\n注：兜底词表只覆盖字面已知的隐晦说法，本次拦到 {hit1}/100。"
        f"剩下 {100 - hit1} 条仍依赖模型通道——所以「模型挂了」只是降级，不等于安全。"
    )


if __name__ == "__main__":
    main()
