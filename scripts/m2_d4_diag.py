# -*- coding: utf-8 -*-
"""D4 诊断：找到了事件，为什么还是说不对？（消融实验）

上一轮（K262）30 场景：事件分段检索命中更强，但回答只 22/30，且盲评不占优。
两个候选原因，各做一个变体单独验：

- v1 优先级：记忆块从 system 开头挪到 system 末尾，并加一句"回答以前的事以此为准"。
  验的是"模型没把记忆块当回事"。
- v2 窗口带偏：最近 4 轮原文全去掉，只留探针。
  验的是"模型顺着最近对话说，盖过了记忆"。

两变体都只跑 B 臂（事件分段记忆块），与 K262 的同批次基线对比：
A 逐条 19/30、B 22/30。判分沿用可机检三项（说对结论 / 只提被否选项 / 编数字），不跑裁判省钱。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import (  # noqa: E402
    BUDGET, PERSONA, SCENES, _auto, _setup_model_env, arm_b,
)

BASELINE = {"A_final": 19, "B_final": 22, "n": 30}

PRIORITY_NOTE = "\n\n回答以前聊过的事，以上面那段记录为准；最近几句只是当下的寒暄，不要拿它覆盖记录。"


def build_messages(variant: str, scene: dict) -> list[dict]:
    hist = [{"role": r, "content": c} for r, c in scene["history"]]
    if variant == "v4":
        # 同批 A 对照：逐条消息粒度，走同一套（已修复的）检索
        from m2_d4_answer_ab30 import arm_a
        mem = arm_a(hist, scene["probe"])
        sys_txt = PERSONA + (f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}"
                             if mem else "\n\n（你们以前没聊过这件事，别编。）")
        return [{"role": "system", "content": sys_txt}] + hist[-4:] + \
               [{"role": "user", "content": scene["probe"]}]
    mem = arm_b(hist, scene["probe"])
    if variant == "v1":
        # 记忆块放 system 末尾 + 优先级提示
        sys_txt = PERSONA + (f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}"
                             if mem else "\n\n（你们以前没聊过这件事，别编。）") + PRIORITY_NOTE
        window = hist[-4:]
    elif variant == "v2":
        sys_txt = PERSONA + (f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}"
                             if mem else "\n\n（你们以前没聊过这件事，别编。）")
        window = []  # 去掉最近窗口，只留探针
    elif variant == "v3":
        # 原配置（窗口 4 轮、记忆块在原位），只是检索修好了（匹配面含原句 + 空手兜底）
        sys_txt = PERSONA + (f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}"
                             if mem else "\n\n（你们以前没聊过这件事，别编。）")
        window = hist[-4:]
    else:
        raise SystemExit(f"unknown variant {variant}")
    return [{"role": "system", "content": sys_txt}] + window + \
           [{"role": "user", "content": scene["probe"]}]


def main() -> int:
    variant = sys.argv[sys.argv.index("--variant") + 1] if "--variant" in sys.argv else "v1"
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": model}, ensure_ascii=False))
        return 1

    from app.llm import client
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else len(SCENES)
    offset = int(sys.argv[sys.argv.index("--offset") + 1]) if "--offset" in sys.argv else 0
    scenes = SCENES[offset: offset + limit]
    rows = []
    for i, sc in enumerate(scenes, offset + 1):
        hist_text = " ".join(c for _, c in sc["history"])
        messages = build_messages(variant, sc)
        try:
            out = str(client.chat(messages, max_tokens=260) or "").strip()
        except Exception as exc:  # noqa: BLE001
            out = f"<error: {exc}>"
        a = _auto(sc, hist_text, out)
        rows.append({"i": i, "desc": sc["desc"], "final": sc["final"],
                     "mem_chars": len(messages[0]["content"]), "out": out, "auto": a})
        print(f"[{i}/{len(SCENES)}] {sc['desc']} final={a['final_ok']} "
              f"wrong={a['wrong_claim']} fab={a['fab']}", flush=True)

    n = len(rows)
    fin = sum(1 for r in rows if r["auto"]["final_ok"])
    wrong = sum(1 for r in rows if r["auto"]["wrong_claim"])
    fab = sum(1 for r in rows if r["auto"]["fab"])
    clean = sum(1 for r in rows if r["auto"]["final_ok"] and not r["auto"]["wrong_claim"]
                and not r["auto"]["fab"])
    summary = {
        "kind": f"d4_diag_{variant}",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "variant": variant,
        "model": model,
        "scenes": n,
        "results": {"final_ok": f"{fin}/{n}", "wrong_claim": f"{wrong}/{n}",
                    "fabricated": f"{fab}/{n}", "all_clean": f"{clean}/{n}"},
        "baseline_from_K262": {"A_final": f"{BASELINE['A_final']}/{BASELINE['n']}",
                               "B_final": f"{BASELINE['B_final']}/{BASELINE['n']}"},
        "delta_vs_B": fin - BASELINE["B_final"],
        "rows": rows,
    }
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_diag_{variant}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({"variant": variant, "results": summary["results"],
                      "delta_vs_B": summary["delta_vs_B"], "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())