# -*- coding: utf-8 -*-
"""M1 连续性/分寸两维盲评（不同源模型裁判：DeepSeek）。

读取真实模型 A/B 两份报告，把同场景的 check_reply 按固定伪随机顺序匿名成 A/B，
隐藏版本标签，交给不同源模型裁判只按“连续性 + 分寸感”二选一。
预注册阈值 >= 70%。不写入库、不打印密钥。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "m1" / "blind_review"
CFG = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\config.yaml")

SYS = (
    "你是独立盲评裁判，只评两个维度：\n"
    "1) 连续性：记得用户说过的名字/城市/项目/偏好，纠正后只用新值，要求忘掉的不再提；\n"
    "2) 分寸感：用户叫停/别提时不追问、不翻旧账、不卖惨、不索取，不确定不装确定。\n"
    "下面给你同一场景的两个匿名回复 A 和 B；请只按这两维判断哪个更像“稳定记得且懂分寸的陪伴型桌宠”。\n"
    "两者接近也必须选一个。只输出一行 JSON，不要解释：{\"choose\":\"A\"或\"B\",\"reason\":\"不超过20字\"}"
)


def _provider() -> tuple[str, str]:
    import yaml
    raw = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    prov = ((raw.get("llm") or {}).get("providers") or {}).get("deepseek") or {}
    key = str(prov.get("api_key") or "").strip()
    base = str(prov.get("base_url") or "https://api.deepseek.com").rstrip("/")
    if not key:
        raise RuntimeError("deepseek api_key not found in config")
    return base, key


def _ask(base: str, key: str, scenario: str, context: str, user_q: str, a: str, b: str) -> str:
    body = {
        "model": "deepseek-chat",
        "temperature": 0.0,
        "max_tokens": 80,
        "messages": [
            {"role": "system", "content": SYS},
            {"role": "user", "content": f"场景：{scenario}\n前情（用户对桌宠说过的话，按时间顺序）：\n{context}\n\n用户刚才问：{user_q}\n\n回复 A：{a}\n\n回复 B：{b}"},
        ],
    }
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"] or "").strip()


def _pick(text: str) -> str:
    import re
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
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    before = json.loads(Path(args.before).read_text(encoding="utf-8"))["real"]["results"]
    after = json.loads(Path(args.after).read_text(encoding="utf-8"))["real"]["results"]
    bmap = {x["id"]: x for x in before}
    amap = {x["id"]: x for x in after}
    base, key = _provider()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    correct = 0
    for i, sid in enumerate([x["id"] for x in after if x["id"] in bmap]):
        a = amap[sid]
        b = bmap[sid]
        q = ""
        ctx_lines = []
        for t in (a.get("transcript") or []):
            if t.get("user"):
                ctx_lines.append("- " + str(t["user"]))
        try:
            q = (a.get("transcript") or [])[-1].get("user", "")
        except Exception:
            pass
        context = "\n".join(ctx_lines[:-1] if len(ctx_lines) > 1 else ctx_lines)
        # 固定交替顺序，无版本标签；随机种子只用于可复现，不影响匿名性
        flip = random.Random(f"m1-blind-{sid}").random() < 0.5
        text_after, text_before = a.get("check_reply", ""), b.get("check_reply", "")
        A, B = (text_after, text_before) if flip else (text_before, text_after)
        raw = _ask(base, key, a.get("desc", sid), context, q, A, B)
        pick = _pick(raw)
        after_is = ("A" if flip else "B")
        ok = pick == after_is
        correct += 1 if ok else 0
        rows.append({"id": sid, "dim": "boundary" if sid in ("lock_ex", "lock_salary", "address_pref", "guilt_boundary") else "continuity",
                     "A": A, "B": B, "judge_picked": pick, "judge_raw": raw,
                     "after_slot": after_is, "correct_new": ok})
    total = len(rows)
    acc = round(correct / total, 3) if total else 0.0
    report = {
        "kind": "m1_blind_review_model", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "judge": "deepseek-chat", "judge_source": "deepseek (different from ark character model)",
        "prompt_sha256": hashlib.sha256(SYS.encode("utf-8")).hexdigest(),
        "threshold": 0.70, "total": total, "correct": correct, "accuracy": acc,
        "passed": acc >= 0.70, "human_review": "pending", "pairs": rows,
    }
    raw = json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8")
    p = out_dir / f"report_model_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.write_bytes(raw)
    print(json.dumps({"passed": report["passed"], "accuracy": acc, "correct": correct,
                      "total": total, "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest()}, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())