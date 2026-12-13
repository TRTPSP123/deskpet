"""画像抽取闸门自测（2026-11-20）。

只测规则与 `_plausible()`，不连库、不调模型，所以可以在任何机器上直接跑：

    python scripts/test_profile_gate.py

覆盖两件真事：
1. 库里出现过的两条脏数据（配偶="一般这个时候才下"、岗位="还是比较喜欢看一些呃"）现在必须被拦掉；
2. 该抽的还能抽到（称呼/常驻地/宠物/口味/目标/配偶名字）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.memory import user_profile as up  # noqa: E402

# (原话, 期望抽到的 (cat, facet, value) 集合；value 用 None 表示"这字段不该出现")
CASES = [
    # ── 曾经抽错的两条 ───────────────────────────────────────────────
    ("晚饭大概要快到10点，因为我老婆一般这个时候才下班回家，我就煮着给他吃",
     {("B1", "配偶", "有")}),
    ("我其实都看，但是有时候，比如说我不开心或者是有心事的时候，那我可能就比较喜欢看这种无脑的",
     set()),
    # ── 该抽到的 ────────────────────────────────────────────────────
    ("以后叫我老陈", {("A1", "称呼", "老陈")}),
    ("我老婆叫李静", {("B1", "配偶", "李静")}),
    ("我现在在合肥", {("A2", "常驻地", "合肥")}),
    ("我养了一只猫", {("B5", "宠物", "猫")}),
    ("我不喝咖啡", {("D2", "口味", "不喝咖啡")}),
    ("我想做一个AI聊天软件", {("E4", "当前目标", "一个AI聊天软件")}),
    ("我是做后端开发的", {("A4", "岗位", "后端开发")}),
    # ── 该被拦掉的（句子碎片 / 口水词 / 不是吃喝）────────────────────
    ("我是比较喜欢看这种无脑的", set()),
    ("我不喜欢看广告", set()),          # 口味只认吃喝
    ("我家的嗯那个", set()),
]


def run() -> int:
    bad = 0
    for text, want in CASES:
        got = {(c, f, v) for c, f, v, _ in up._extract_by_rules(text)}
        got_kept = {(c, f, v) for c, f, v, _ in up._extract_by_rules(text)}
        ok = got_kept == want
        if not ok:
            bad += 1
        print(("PASS " if ok else "FAIL ") + text[:34])
        if not ok:
            print("      want:", sorted(want) or "（不抽）")
            print("      got :", sorted(got) or "（不抽）")
    print(f"\n{len(CASES) - bad}/{len(CASES)} 通过")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run())
