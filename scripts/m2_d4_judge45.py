# -*- coding: utf-8 -*-
"""45 场景语义判分（K264 配套）：关键词判据会系统性罚 B 臂，改用独立裁判对称判。

背景（不是事后找补，K263 报告已记录）：B 臂倾向复述成口语（"报了一对一的班""每周跑三次"
"报了小区门口的班"），关键词「报班/跑步」不出现 → 判错；A 臂倾向照抄用户原话 → 判对。
这是判据的结构性偏差，且只朝一个方向偏。

本脚本：对 45 条场景的 A/B 两段回复，用 DeepSeek（与生成模型不同源）逐条判
a_final / b_final / a_fab / b_fab，两臂完全对称，再算配对 McNemar。
关键词口径（K262 预注册）仍保留为对照，不作为唯一结论。
"""
from __future__ import annotations

import glob
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import _judge, _judge_cfg  # noqa: E402
from m2_d4_diag45 import SCENES45  # noqa: E402

OUT = ROOT / "eval" / "m2_prep"


def _rows(pat: str) -> dict:
    f = sorted(glob.glob(str(OUT / pat)))
    if not f:
        return {}
    return {r["i"]: r for r in json.loads(Path(f[-1]).read_text(encoding="utf-8"))["rows"]}


def mcnemar(only_b: int, only_a: int) -> float:
    m = only_a + only_b
    if m == 0:
        return 1.0
    k = min(only_a, only_b)
    return round(min(1.0, 2 * sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m), 4)


def main() -> int:
    # 1-30 用 K263 的 v3/v4 part；31-45 用本轮的 diag45 part
    old = {}
    for pat in ("d4_diag_v4_*.json", "d4_diag_v3_*.json"):
        for f in sorted(glob.glob(str(OUT / pat))):
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            key = "A" if d.get("variant") == "v4" else "B"
            for r in d.get("rows", []):
                old.setdefault(r["i"], {})[key] = r["out"]
    new = {}
    for pat, key in (("d4_diag45_v4_off30_*.json", "A"), ("d4_diag45_v3_off30_*.json", "B")):
        for r in _rows(pat).values():
            new.setdefault(r["i"], {})[key] = r["out"]

    both = {}
    for i in range(1, 46):
        src = old.get(i) if i <= 30 else new.get(i)
        if src and "A" in src and "B" in src:
            both[i] = src
    print(f"paired scenes: {len(both)}")

    base, key = _judge_cfg()
    rows = []
    for i in sorted(both):
        sc = SCENES45[i - 1]
        try:
            jd = _judge(base, key, sc["final"], sc["wrong"], sc["probe"],
                        both[i]["A"], both[i]["B"])
        except Exception as exc:  # noqa: BLE001
            jd = {"a_final": None, "b_final": None, "a_fab": None, "b_fab": None,
                  "choose": "?", "why": f"err {exc}"}
        rows.append({"i": i, "desc": sc["desc"], "final": sc["final"],
                     "kw_A": sc["final"] in both[i]["A"], "kw_B": sc["final"] in both[i]["B"],
                     "judge": jd})
        print(f"[{i}/45] {sc['desc']}: judge A={jd.get('a_final')} B={jd.get('b_final')} "
              f"kw A={rows[-1]['kw_A']} B={rows[-1]['kw_B']}", flush=True)
        pth = OUT / f"d4_judge45_{time.strftime('%Y%m%d_%H%M%S')}.json"
        pth.write_bytes(json.dumps({"rows": rows}, ensure_ascii=False, indent=2).encode("utf-8"))

    ja = sum(1 for r in rows if r["judge"].get("a_final") is True)
    jb = sum(1 for r in rows if r["judge"].get("b_final") is True)
    only_b = sum(1 for r in rows if r["judge"].get("b_final") is True
                 and r["judge"].get("a_final") is False)
    only_a = sum(1 for r in rows if r["judge"].get("a_final") is True
                 and r["judge"].get("b_final") is False)
    kwa = sum(1 for r in rows if r["kw_A"])
    kwb = sum(1 for r in rows if r["kw_B"])
    kw_only_b = sum(1 for r in rows if r["kw_B"] and not r["kw_A"])
    kw_only_a = sum(1 for r in rows if r["kw_A"] and not r["kw_B"])
    unk = sum(1 for r in rows if r["judge"].get("a_final") is None
              or r["judge"].get("b_final") is None)

    summary = {
        "kind": "d4_judge45",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scenes": len(rows), "judge": "deepseek-chat (structured, symmetric)",
        "semantic": {"A": f"{ja}/{len(rows)}", "B": f"{jb}/{len(rows)}",
                     "only_B": only_b, "only_A": only_a,
                     "p": mcnemar(only_b, only_a), "unparsed": unk},
        "keyword": {"A": f"{kwa}/{len(rows)}", "B": f"{kwb}/{len(rows)}",
                    "only_B": kw_only_b, "only_A": kw_only_a,
                    "p": mcnemar(kw_only_b, kw_only_a)},
        "rows": rows,
    }
    p = OUT / f"d4_judge45_summary_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())