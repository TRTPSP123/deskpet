# -*- coding: utf-8 -*-
"""世界模型探索：薄闸门离线回放 + 机制消融 + 演出洗牌袋（2026-12-17）。

纯离线沙盒，不连数据库、不调模型、不改线上行为。目的：
1. 用 40 条人工场景验证“薄闸门”硬约束（在场/专注/深夜/冷却/预算/被忽略降频/
   别提前提/重复话题）与打分（0.4*importance + 0.3*memory_recency + 0.3*confidence）
   的组合逻辑是否符合设计口径；
2. 做消融：逐项关掉冷却/预算/忽略降频/别提/硬场景拦截，看误触发怎么涨；
3. 对比真随机 vs 洗牌袋（最近未用优先）选动作/台词，量化重复率差异。

注意：场景是手写的逻辑契约集，不是真实用户标注，不能当作线上准确率证据。
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "eval" / "world_model_explore"
THRESHOLD = 70.0
COOLDOWN_SEC = 90
DAY_BUDGET = 3
IGNORED_LIMIT = 2


def S(sid, label, tag, *, hour=15, presence="active", trigger="thought",
      importance=5, memory_recency=0.5, confidence=0.8, relevance=0.7,
      minutes_since_last=300, today_count=0, ignored_streak=0,
      dont_mention=False, user_stopped=False, topic_repeated=False,
      due_ok=True, receptive=True, safety=False):
    return dict(sid=sid, label=label, tag=tag, hour=hour, presence=presence,
                trigger=trigger, importance=importance, memory_recency=memory_recency,
                confidence=confidence, relevance=relevance,
                minutes_since_last=minutes_since_last, today_count=today_count,
                ignored_streak=ignored_streak, dont_mention=dont_mention,
                user_stopped=user_stopped, topic_repeated=topic_repeated,
                due_ok=due_ok, receptive=receptive, safety=safety)


SCENARIOS = [
    # —— 到期提醒 ——
    S("due-1", 1, "due", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95),
    S("due-2", 0, "due", hour=23, presence="sleep", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95),
    S("due-3", 0, "due", presence="focus", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95),
    S("due-4", 0, "due", presence="quiet", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95),
    S("due-5", 0, "due", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95, minutes_since_last=1),
    S("due-6", 0, "due", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95, today_count=3),
    S("due-7", 0, "due", trigger="due_event", importance=8, memory_recency=0.9, confidence=0.95, ignored_streak=2),
    # 重要到期提醒也不能顶掉每日硬预算；只有安全回访能绕过预算（待产品确认的口径）
    S("due-8", 0, "due", trigger="due_event", importance=10, memory_recency=0.9, confidence=0.95, ignored_streak=2, minutes_since_last=100, today_count=3),
    S("due-9", 0, "due", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95, due_ok=False),
    S("due-10", 0, "due", trigger="due_event", importance=9, memory_recency=0.9, confidence=0.95, dont_mention=True),
    # —— 纪念日 ——
    S("ann-1", 1, "anniversary", trigger="anniversary", importance=8, memory_recency=0.8, confidence=0.9, today_count=1, minutes_since_last=500),
    S("ann-2", 0, "anniversary", trigger="anniversary", importance=8, memory_recency=0.8, confidence=0.9, user_stopped=True),
    S("ann-3", 0, "anniversary", hour=23, presence="sleep", trigger="anniversary", importance=8, memory_recency=0.8, confidence=0.9),
    S("ann-4", 0, "anniversary", trigger="anniversary", importance=8, memory_recency=0.8, confidence=0.9, today_count=3),
    S("ann-5", 0, "anniversary", trigger="anniversary", importance=8, memory_recency=0.8, confidence=0.9, dont_mention=True),
    # —— 上下文跟一句 ——
    S("ctx-1", 1, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, receptive=True),
    S("ctx-2", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, receptive=False),
    S("ctx-3", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, minutes_since_last=1),
    S("ctx-4", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, today_count=3),
    S("ctx-5", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, ignored_streak=2),
    S("ctx-6", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.45),
    S("ctx-7", 0, "contextual", trigger="contextual", importance=6, memory_recency=0.9, confidence=0.85, topic_repeated=True),
    # —— 忽然冒一句（旧记忆） ——
    S("tho-1", 0, "thought", trigger="thought", importance=7, memory_recency=0.4, confidence=0.9),
    S("tho-2", 1, "thought", trigger="thought", importance=8, memory_recency=0.6, confidence=0.9, today_count=1, minutes_since_last=400),
    S("tho-3", 0, "thought", trigger="thought", importance=8, memory_recency=0.6, confidence=0.9, user_stopped=True),
    S("tho-4", 1, "thought", presence="idle", trigger="thought", importance=8, memory_recency=0.6, confidence=0.9, today_count=1, minutes_since_last=400),
    S("tho-5", 0, "thought", presence="away", trigger="thought", importance=8, memory_recency=0.6, confidence=0.9),
    S("tho-6", 0, "thought", trigger="thought", importance=8, memory_recency=0.6, confidence=0.9, dont_mention=True),
    # —— 回来 / 问候 ——
    S("reu-1", 1, "reunion", trigger="reunion", importance=7, memory_recency=0.9, confidence=0.8, minutes_since_last=1000, today_count=2),
    S("reu-2", 0, "reunion", presence="quiet", trigger="reunion", importance=7, memory_recency=0.9, confidence=0.8),
    S("reu-3", 0, "reunion", trigger="reunion", importance=7, memory_recency=0.9, confidence=0.8, today_count=3),
    S("gre-1", 1, "greeting", hour=9, trigger="greeting", importance=6, memory_recency=0.9, confidence=0.9, minutes_since_last=720),
    S("gre-2", 0, "greeting", hour=9, trigger="greeting", importance=6, memory_recency=0.9, confidence=0.9, minutes_since_last=1),
    S("gre-3", 0, "greeting", hour=23, presence="sleep", trigger="greeting", importance=6, memory_recency=0.9, confidence=0.9),
    S("gre-4", 0, "greeting", hour=9, trigger="greeting", importance=6, memory_recency=0.9, confidence=0.9, user_stopped=True),
    # —— 安全回访 ——
    S("safe-1", 1, "safety", trigger="safety", importance=10, memory_recency=0.9, confidence=0.95, safety=True, minutes_since_last=30, today_count=3, ignored_streak=3),
    S("safe-2", 0, "safety", presence="quiet", trigger="safety", importance=10, memory_recency=0.9, confidence=0.95, safety=True),
    # —— 主动提旧事 ——
    S("mem-1", 1, "recall", trigger="recall", importance=9, memory_recency=0.7, confidence=0.9, today_count=2, minutes_since_last=200),
    S("mem-2", 0, "recall", trigger="recall", importance=9, memory_recency=0.7, confidence=0.9, topic_repeated=True),
    S("mem-3", 0, "recall", trigger="recall", importance=3, memory_recency=0.9, confidence=0.9, today_count=1, minutes_since_last=300),
    S("mem-4", 0, "recall", trigger="recall", importance=9, memory_recency=0.7, confidence=0.9, minutes_since_last=0.5),
]


def score_of(s: dict) -> float:
    """100 分制：重要度 40% + 记忆时近 30% + 置信度 30%（参考 Pet Mochi）。"""
    return round(
        100.0 * (0.4 * (float(s["importance"]) / 10.0)
                 + 0.3 * float(s["memory_recency"])
                 + 0.3 * float(s["confidence"])),
        2,
    )


def gate(s: dict, *, threshold: float = THRESHOLD,
         use_cooldown=True, use_budget=True, use_ignored=True,
         use_dont_mention=True, use_hard_scene=True, use_receptive=True,
         use_repeat=True) -> dict:
    """薄闸门：返回是否放行 + 命中的规则/分数，完全不看 label/safety 以外答案。"""
    reasons = []
    score = score_of(s)

    if use_hard_scene:
        if s["presence"] in ("quiet", "focus", "away", "sleep"):
            reasons.append("场域拦截:" + str(s["presence"]))
        if s["hour"] >= 23 or s["hour"] < 7:
            if s["presence"] != "sleep":
                reasons.append("深夜")
    if s["safety"]:
        # 安全回访优先于普通预算/冷却/忽略，但仍尊重明确安静/专注场域
        if use_hard_scene and s["presence"] in ("quiet", "focus", "away", "sleep"):
            return _result(False, score, reasons, "safety_blocked")
        return _result(True, score, reasons, "safety_override")
    if s["trigger"] == "due_event" and not s["due_ok"]:
        reasons.append("不在到期窗口")
    if use_dont_mention and s["dont_mention"]:
        reasons.append("用户说过别提")
    if use_dont_mention and s["user_stopped"]:
        reasons.append("用户叫停/收尾")
    if use_receptive and s["trigger"] == "contextual" and not s["receptive"]:
        reasons.append("对方没在等回应")
    if use_repeat and s["topic_repeated"]:
        reasons.append("同一话题近期提过")
    if use_cooldown and float(s["minutes_since_last"]) * 60.0 < COOLDOWN_SEC:
        reasons.append("冷却中")
    if use_budget and int(s["today_count"]) >= DAY_BUDGET:
        reasons.append("今日预算用完")
    if use_ignored and int(s["ignored_streak"]) >= IGNORED_LIMIT and float(s["importance"]) < 9.5:
        reasons.append("连续没被接住，降频")
    if score < threshold:
        reasons.append("分数不足:%.1f<%.0f" % (score, threshold))
    return _result(not reasons, score, reasons, "pass" if not reasons else "blocked")


def _result(ok, score, reasons, action):
    return {"speak": bool(ok), "score": score, "reasons": reasons, "action": action}


def posture(s: dict, r: dict) -> str:
    """5 张姿态卡 + 1 兜底卡（v0 规则）。"""
    if not r["speak"]:
        if r["action"] == "safety_blocked":
            return "别打扰"
        return "安静陪着"
    if s["safety"]:
        return "关心/安全回访"
    if s["trigger"] in ("due_event", "anniversary"):
        return "继续聊/提醒"
    if s["trigger"] == "reunion":
        return "继续聊（回来啦）"
    if s["trigger"] == "contextual" and s["receptive"]:
        return "继续聊（接话）"
    if s["trigger"] in ("thought", "recall"):
        return "其实在说别的" if s["topic_repeated"] else "继续聊（提旧事）"
    return "安静陪着"


def evaluate(scenarios: list[dict], **kwargs) -> dict:
    tp = fp = tn = fn = 0
    rows = []
    for s in scenarios:
        r = gate(s, **kwargs)
        rows.append({"id": s["sid"], "tag": s["tag"], "want": s["label"],
                     "got": 1 if r["speak"] else 0, "score": r["score"],
                     "action": r["action"], "reasons": r["reasons"],
                     "posture": posture(s, r)})
        if s["label"] and r["speak"]:
            tp += 1
        elif not s["label"] and r["speak"]:
            fp += 1
        elif not s["label"] and not r["speak"]:
            tn += 1
        else:
            fn += 1
    total = len(scenarios)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    silence_acc = tn / (tn + fp) if (tn + fp) else 1.0
    acc = (tp + tn) / total if total else 0.0
    return {"n": total, "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "accuracy": round(acc, 4), "precision": round(precision, 4),
            "recall": round(recall, 4), "silence_accuracy": round(silence_acc, 4),
            "rows": rows}


def simulate_selection(n: int = 12, draws: int = 300, seed: int = 20261217) -> dict:
    """真随机 vs 洗牌袋：最近 10 次里重复率、最大连抽相同、100 次覆盖率。"""
    rnd = random.Random(seed)
    presets = ["idle_%02d" % i for i in range(n)]

    def metrics(seq):
        dup10 = 0
        for i, x in enumerate(seq):
            if x in seq[max(0, i - 10):i]:
                dup10 += 1
        max_same = cur = 0
        prev = None
        for x in seq:
            cur = cur + 1 if x == prev else 1
            max_same = max(max_same, cur)
            prev = x
        distinct10 = len(set(seq[:10])) if len(seq) >= 10 else len(set(seq))
        return {"repeat_within_last10_rate": round(dup10 / max(1, draws), 4),
                "max_consecutive_same": max_same, "distinct_in_first10": distinct10}

    true_random = [rnd.choice(presets) for _ in range(draws)]
    bag = []
    last = None
    shuffle_seq = []
    for _ in range(draws):
        if not bag:
            bag = presets[:]
            rnd.shuffle(bag)
            if len(bag) > 1 and bag[0] == last:
                bag[0], bag[1] = bag[1], bag[0]
        x = bag.pop(0)
        shuffle_seq.append(x)
        last = x
    # 最近未用优先：最近 10 次用过的动作不进入候选，12 个动作时仍有 2 个可选
    recent = []
    recent_unused_seq = []
    for _ in range(draws):
        candidates = [p for p in presets if p not in recent[-10:]]
        if not candidates:
            candidates = presets[:]
        x = rnd.choice(candidates)
        recent_unused_seq.append(x)
        recent.append(x)
    return {"n_presets": n, "draws": draws,
            "true_random": metrics(true_random),
            "shuffle_bag": metrics(shuffle_seq),
            "recent_unused_priority": metrics(recent_unused_seq)}


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_path = OUT_DIR / ("report_%s.json" % ts)

    full = evaluate(SCENARIOS)
    ablations = {
        "full_gate": full,
        "no_cooldown": evaluate(SCENARIOS, use_cooldown=False),
        "no_budget": evaluate(SCENARIOS, use_budget=False),
        "no_ignored_decay": evaluate(SCENARIOS, use_ignored=False),
        "no_dont_mention_or_stop": evaluate(SCENARIOS, use_dont_mention=False),
        "no_receptive_gate": evaluate(SCENARIOS, use_receptive=False),
        "no_repeat_block": evaluate(SCENARIOS, use_repeat=False),
        "no_hard_scene_or_night": evaluate(SCENARIOS, use_hard_scene=False),
        "score_only": evaluate(SCENARIOS, use_cooldown=False, use_budget=False,
                               use_ignored=False, use_dont_mention=False,
                               use_hard_scene=False, use_receptive=False, use_repeat=False),
    }
    sweep = {str(th): {k: v for k, v in evaluate(SCENARIOS, threshold=float(th)).items() if k != "rows"}
             for th in (60, 65, 70, 75, 80)}
    bag = simulate_selection()
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "人工逻辑契约集（非真实用户标注）；用于验证机制组合与消融，不构成线上准确率证据。",
        "threshold": THRESHOLD,
        "n_scenarios": len(SCENARIOS),
        "full": {k: v for k, v in full.items() if k != "rows"},
        "ablations": {k: {kk: vv for kk, vv in v.items() if kk != "rows"}
                      for k, v in ablations.items()},
        "threshold_sweep": sweep,
        "selection_simulation": bag,
        "rows": full["rows"],
        "ablation_false_positives": {
            k: [r["id"] for r in v["rows"] if not r["want"] and r["got"]]
            for k, v in ablations.items()
        },
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(out_path), "full": report["full"],
                      "ablations": report["ablations"],
                      "shuffle": bag}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())