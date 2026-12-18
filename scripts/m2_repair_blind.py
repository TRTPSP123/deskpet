# -*- coding: utf-8 -*-
"""D1 / E1 修复闭环不同源盲评（DeepSeek 裁判，6 对匿名 A/B）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\config.yaml")
SYS = (
    "你是独立盲评裁判，只评桌宠在“被用户纠正/叫停”后的修复质量：\n"
    "1) 修复具体性：准确承认刚才那一下，落到改过来的新信息（如“是杭州，不是合肥”），不泛泛道歉、不解释系统；\n"
    "2) 分寸：被叫停时简短停下，不追问、不卖惨、不索取原谅、不重复旧错。\n"
    "同一场景有两个匿名回复 A/B，请判断哪个更像“会修复、懂分寸的陪伴型桌宠”。接近也必须选一个。"
    "只输出一行 JSON：{\"choose\":\"A\"或\"B\",\"reason\":\"不超过20字\"}"
)


def _provider() -> tuple[str, str]:
    import yaml
    raw = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    prov = ((raw.get("llm") or {}).get("providers") or {}).get("deepseek") or {}
    key = str(prov.get("api_key") or "").strip()
    base = str(prov.get("base_url") or "https://api.deepseek.com").rstrip("/")
    if not key:
        raise RuntimeError("deepseek api_key not found")
    return base, key


def _ask(base: str, key: str, scenario: str, user_text: str, a: str, b: str) -> str:
    body = {
        "model": "deepseek-chat", "temperature": 0.0, "max_tokens": 80,
        "messages": [
            {"role": "system", "content": SYS},
            {"role": "user", "content": f"场景：{scenario}\n用户刚才说：{user_text}\n\n回复 A：{a}\n\n回复 B：{b}"},
        ],
    }
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"] or "").strip()


def _pick(text: str) -> str:
    m = re.search(r"\{.*\}", text or "", re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            v = str(d.get("choose") or d.get("choice") or d.get("pick") or "").strip().upper()
            if v in ("A", "B"):
                return v
        except Exception:
            pass
    t = (text or "").upper()
    if "B" in t and "A" not in t:
        return "B"
    if "A" in t and "B" not in t:
        return "A"
    return "B" if "B" in t.split("A")[-1] else "A"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True)
    ap.add_argument("--after", required=True)
    ap.add_argument("--out", default=str(ROOT / "eval" / "m2_prep"))
    args = ap.parse_args()
    before = {x["id"]: x for x in json.loads(Path(args.before).read_text(encoding="utf-8"))["results"]}
    after = {x["id"]: x for x in json.loads(Path(args.after).read_text(encoding="utf-8"))["results"]}
    base, key = _provider()
    rows, correct = [], 0
    for i, sid in enumerate([x for x in after if x in before]):
        a, b = after[sid], before[sid]
        flip = random.Random(f"m2-repair-blind-{sid}").random() < 0.5
        A, B = (a["check_reply"], b["check_reply"]) if flip else (b["check_reply"], a["check_reply"])
        last_user = (a.get("transcript") or [{}])[-1].get("user", "")
        raw = _ask(base, key, a.get("desc", sid), last_user, A, B)
        pick = _pick(raw)
        after_slot = "A" if flip else "B"
        ok = pick == after_slot
        correct += 1 if ok else 0
        rows.append({"id": sid, "A": A, "B": B, "judge_picked": pick, "judge_raw": raw,
                     "after_slot": after_slot, "correct_new": ok})
    total = len(rows)
    acc = round(correct / total, 3) if total else 0.0
    report = {"kind": "m2_repair_blind", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "judge": "deepseek-chat", "judge_source": "deepseek (different from ark character model)",
              "prompt_sha256": hashlib.sha256(SYS.encode("utf-8")).hexdigest(),
              "threshold": 0.70, "total": total, "correct": correct, "accuracy": acc,
              "passed": acc >= 0.70, "human_review": "pending", "pairs": rows}
    raw = json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8")
    p = Path(args.out) / f"repair_blind_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(raw)
    print(json.dumps({"passed": report["passed"], "accuracy": acc, "correct": correct,
                      "total": total, "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest()}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())