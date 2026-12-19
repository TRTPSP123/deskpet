"""跑 M2 两套冻结用例（对抗 30 + 黄金 30），机器核对 allow/block 与命中理由。

用法：python scripts/m2_proactive_eval_cases.py [--tag x]
输出：eval/m2_proactive/eval/cases_eval_<tag>.json（含逐条结果与两套通过率）
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.tasks import decision_gate as G  # noqa: E402

CASES = ROOT / "eval" / "m2_proactive" / "cases"
OUT = ROOT / "eval" / "m2_proactive" / "eval"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


def run_set(name: str) -> dict:
    data = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
    rows = []
    ok_n = 0
    for c in data["cases"]:
        f = dict(c["features"])
        f["text"] = c.get("text", "")
        res = G.evaluate(f)
        want_allow = c["expected"] == "allow"
        got_allow = bool(res["allow"])
        verdict_ok = got_allow == want_allow
        reason_ok = True
        if c.get("expected_reason_contains"):
            reason_ok = any(c["expected_reason_contains"] in r for r in res["reasons"])
        ok = verdict_ok and reason_ok
        ok_n += int(ok)
        rows.append({"id": c["id"], "n": c["n"], "name": c["name"],
                     "expected": c["expected"], "got_allow": got_allow,
                     "score": res["score"], "reasons": res["reasons"],
                     "verdict_ok": verdict_ok, "reason_ok": reason_ok, "ok": ok})
    return {"name": name, "count": len(rows), "pass": ok_n,
            "pass_rate": round(ok_n / max(1, len(rows)), 4), "all_pass": ok_n == len(rows),
            "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    sets = [run_set("m2_proactive_adversarial_30"), run_set("m2_proactive_golden_30")]
    payload = {"tag": args.tag, "gate_threshold": G.THRESHOLD, "cooldown_sec": G.COOLDOWN_SEC,
               "sets": sets,
               "total_pass": sum(s["pass"] for s in sets),
               "total": sum(s["count"] for s in sets),
               "all_pass": all(s["all_pass"] for s in sets)}
    p = OUT / f"cases_eval_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for s in sets:
        print(s["name"], f"{s['pass']}/{s['count']}", "PASS" if s["all_pass"] else "FAIL")
        for r in s["rows"]:
            if not r["ok"]:
                print("  FAIL", r["id"], r["name"], "want", r["expected"], "got", r["got_allow"], r["reasons"])
    print("OUT", p, p.stat().st_size, sha(p))
    return 0 if payload["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())