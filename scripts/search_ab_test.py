"""对照实验：整句直搜 vs 模型抽词再搜。

用法：python scripts/search_ab_test.py
输出一张表，看同一句话两种搜法的结果差多少。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.tools import webinfo as w  # noqa: E402

# 情境语句：覆盖人物、作品、事件、追问、指令、多实体、模糊指代
CASES = [
    ("人物+态度", "你对黄仁勋怎么看"),
    ("人物+事件", "黄仁勋离职你怎么看"),
    ("作品", "你对《漫长的季节》这个剧怎么看"),
    ("综艺", "你觉得《歌手》这个综艺怎么样"),
    ("公司事件", "英伟达这公司最近咋了"),
    ("口语追问", "早就上新闻了，那你再去搜一搜呀"),
    ("带指令", "帮我搜一下马斯克最近在干嘛"),
    ("多实体", "黄仁勋和刘强东你更喜欢谁"),
    ("模糊指代", "那个演甄嬛的女的最近怎么了"),
    ("日常闲聊", "今天好累啊"),
]


def titles(q: str, n: int = 3) -> list[str]:
    if not q:
        return []
    try:
        # 走真实链路（含相关性过滤与单实体回退），而不是裸的 browser_search
        return [h["title"][:34] for h in w.search_web(q, n, prefer_browser=True)]
    except Exception as e:
        return [f"<失败 {type(e).__name__}>"]


def main() -> None:
    print("=" * 100)
    print(f"{'场景':<10}{'原句':<28}{'逐句直搜 → 前 3 条':<52}")
    print("=" * 100)
    rows = []
    for scene, q in CASES:
        kw = w.llm_keywords(q) or w.search_query(q)
        if not kw:
            kw = "（无实体，不检索）"
        direct = titles(q)
        via_kw = titles(kw)
        overlap = len(set(direct) & set(via_kw))
        rows.append((scene, q, kw, direct, via_kw, overlap))
        print(f"{scene:<10}{q[:26]:<28}")
        print(f"   抽词：{kw}")
        print(f"   直搜：{direct}")
        print(f"   抽词搜：{via_kw}")
        print(f"   重合 {overlap}/3")
        print("-" * 100)

    # 汇总
    total_cases = len(rows)
    kw_better = sum(1 for r in rows if r[5] == 0 and r[4] and r[3])
    print()
    print(f"共 {total_cases} 个场景；两组结果完全不重合的有 {kw_better} 个")


if __name__ == "__main__":
    main()
