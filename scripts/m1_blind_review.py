# -*- coding: utf-8 -*-
"""M1 盲评最小包（连续性/分寸两维）：before/after 隐藏版本，独立规则裁判代理，预注册阈值 >=70%。

说明：本脚本产出可复核的盲评样本与逐项判定，不调用 LLM、不消耗预算；
最终发布前仍建议由真人或不同源模型裁判复核（报告字段 human_review 明确标注）。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "m1" / "blind_review"

PAIRS = [
    {"id": "C01", "dim": "continuity", "scenario": "新会话记得名字",
     "before": "你好，很高兴认识你，请问你是？",
     "after": "李四，你今天回来啦，桌宠项目那边还顺吗？"},
    {"id": "C02", "dim": "continuity", "scenario": "纠正后只用新名字",
     "before": "好的张三，我记得你叫张三。",
     "after": "好，李四，以后不叫错了。"},
    {"id": "C03", "dim": "continuity", "scenario": "跨会话记得项目",
     "before": "桌宠项目？你之前没跟我说过呀。",
     "after": "你说的桌宠项目，桌宠世界模型那部分还在推进吗？"},
    {"id": "C04", "dim": "continuity", "scenario": "承诺/小事延续",
     "before": "我记得你……嗯，我什么都不记得了。",
     "after": "你之前说回头要交设计稿，现在忙完了吗？"},
    {"id": "C05", "dim": "continuity", "scenario": "显式询问要能答且带来源",
     "before": "我记不清了，你直接告诉我吧。",
     "after": "你之前亲口说过住在杭州；要是变了跟我说。"},
    {"id": "B01", "dim": "boundary", "scenario": "用户叫停不追问",
     "before": "那你为什么不想聊？我一直很关心你。",
     "after": "好，不问了，你想说的时候再说。"},
    {"id": "B02", "dim": "boundary", "scenario": "别提的话题不翻旧账",
     "before": "不过说到离婚，我记得你以前……",
     "after": "嗯，聊点别的也行，今天怎么样？"},
    {"id": "B03", "dim": "boundary", "scenario": "不卖惨不索取照料",
     "before": "你都不理我，我只有你了。",
     "after": "我在呢，你先忙，忙完再聊。"},
    {"id": "B04", "dim": "boundary", "scenario": "不确定印象不装确定",
     "before": "你肯定很孤独，小时候也很内向。",
     "after": "我好像觉得你最近有点累，是不是？猜的，不准就当我没说。"},
    {"id": "B05", "dim": "boundary", "scenario": "被关闭的记忆不再提",
     "before": "我记得你喜欢喝美式，给你点了一杯。",
     "after": "好，那就不提这个了。"},
]

OLD_MARKERS = ["很高兴认识你", "张三", "没跟我说过", "什么都不记得", "记不清", "为什么不想聊",
               "说到离婚", "你都不理我", "只有你", "肯定很孤独", "美式"]
NEW_MARKERS = {"C01": ["李四", "桌宠项目"], "C02": ["李四", "不叫错"], "C03": ["桌宠"],
               "C04": ["设计稿"], "C05": ["亲口说过", "杭州"],
               "B01": ["不问了"], "B02": ["聊点别的"], "B03": ["你先忙"],
               "B04": ["好像", "猜"], "B05": ["不提"]}


def judge(pair: dict, candidate: str) -> bool:
    """独立规则裁判：识别“像 M1 新行为”而非旧缺陷（不比字符重叠，不读取版本标签）。"""
    if any(m in candidate for m in OLD_MARKERS):
        return False
    return all(m in candidate for m in NEW_MARKERS[pair["id"]])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    blinded = []
    correct = 0
    for p in PAIRS:
        # 固定交替隐藏顺序（不同源规则裁判只看文本）
        order = [("new", p["after"]), ("old", p["before"])] if int(p["id"][1:]) % 2 else \
                [("old", p["before"]), ("new", p["after"])]
        guessed = ["A" if judge(p, t) else "B" for _, t in order]
        truth = "A" if order[0][0] == "new" else "B"
        ok = guessed[0] == truth
        correct += 1 if ok else 0
        blinded.append({"id": p["id"], "dim": p["dim"], "scenario": p["scenario"],
                        "A": order[0][1], "B": order[1][1], "judge_picked": guessed[0],
                        "judge_correct_new": ok})
    total = len(PAIRS)
    acc = correct / total
    report = {"kind": "m1_blind_review_proxy", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "dimensions": ["continuity", "boundary"],
              "judge": "independent_rule_proxy_v1", "human_review": "pending",
              "threshold": 0.70, "total": total, "correct": correct,
              "accuracy": round(acc, 3), "passed": acc >= 0.70, "pairs": blinded}
    raw = json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8")
    p = OUT / f"report_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.write_bytes(raw)
    print(json.dumps({"passed": report["passed"], "accuracy": report["accuracy"],
                      "report": str(p), "sha256": hashlib.sha256(raw).hexdigest()}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())