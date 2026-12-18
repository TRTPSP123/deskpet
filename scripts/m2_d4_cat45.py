# -*- coding: utf-8 -*-
"""45 场景三分法拆解：记忆有没有 / 模型有没有否认 / 判据有没有漏。"""
import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import arm_a, arm_b  # noqa: E402
from m2_d4_diag45 import SCENES45  # noqa: E402

OUT = ROOT / "eval" / "m2_prep"
DENY = ["没说", "不知道", "没聊", "还没定", "没跟我", "不清楚", "没提"]


def load(pat):
    f = sorted(glob.glob(str(OUT / pat)))
    return {r["i"]: r for r in json.loads(Path(f[-1]).read_text(encoding="utf-8"))["rows"]}


def main():
    A = load("d4_diag45_v4_off30_*.json")
    B = load("d4_diag45_v3_off30_*.json")
    cats = {"A": {"mem_miss": 0, "deny": 0, "other": 0, "ok": 0},
            "B": {"mem_miss": 0, "deny": 0, "other": 0, "ok": 0}}
    lines = []
    for i in range(31, 46):
        sc = SCENES45[i - 1]
        hist = [{"role": r, "content": c} for r, c in sc["history"]]
        ma, mb = arm_a(hist, sc["probe"]), arm_b(hist, sc["probe"])
        row = {"i": i, "desc": sc["desc"], "final": sc["final"]}
        for k, mem, r in (("A", ma, A[i]), ("B", mb, B[i])):
            out = r["out"]
            ok = sc["final"] in out
            has = sc["final"] in mem
            deny = any(d in out for d in DENY)
            cat = "ok" if ok else ("mem_miss" if not has else ("deny" if deny else "other"))
            cats[k][cat] += 1
            row[k] = {"cat": cat, "mem_has": has, "out": out[:60]}
        lines.append(row)
        print(f"{i} {sc['desc']}: A={row['A']['cat']} B={row['B']['cat']}")
    print("---- 15 条新场景归类 ----")
    for k in ("A", "B"):
        print(k, cats[k])
    p = OUT / "d4_diag45_new15_cats.json"
    p.write_text(json.dumps({"cats": cats, "rows": lines}, ensure_ascii=False, indent=2),
                 encoding="utf-8")
    print("saved", p)


if __name__ == "__main__":
    main()