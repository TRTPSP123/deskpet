# -*- coding: utf-8 -*-
"""K268：D4 裁判升级（带历史上下文）+ 对已落盘两臂回复的离线复判（0 次生成调用）。

背景：K266/K267 的语义裁判 `_judge`（`m2_d4_answer_ab30.JUDGE_SYS`）**看不到原始聊天记录**，
只认 `final / wrong` 两个关键词 → 出现两类已知误判：
- 假阴性：K267 #16 健身房（ON 回复与历史原话逐点一致，裁判把「十节私教」当编造）；
- 假阳性：`b_fab` 40/45 判 True（回复复述历史原话也被当编造，见 K266 报告 3.4）。

本脚本不改 K266/K267 的证据，也不重新生成任何回复：只把**已落盘的** `out_off / out_on`
拿出来，用两种裁判重判：
- `--mode hist`：新裁判 `JUDGE_SYS_H`，把该场景的原始聊天记录全文给裁判看作为唯一事实依据；
- `--mode old` ：原裁判 `_judge` 原样再跑一遍（对照：同一裁判在 temperature=0 下的重判噪声）。

用法：
  python scripts/m2_d4_rejudge_history.py --summary eval/m2_prep/d4_online_ab45_summary_20261218_215340.json --tag k267 --mode hist
  python scripts/m2_d4_rejudge_history.py --summary eval/m2_prep/d4_online_ab45_summary_20261218_214429.json --tag k266 --mode hist
  python scripts/m2_d4_rejudge_history.py --summary eval/m2_prep/d4_online_ab45_summary_20261218_215340.json --tag k267 --mode old
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import _judge, _judge_cfg  # noqa: E402
from m2_d4_diag45 import SCENES45  # noqa: E402

OUTDIR = ROOT / "eval" / "m2_prep"

JUDGE_SYS_H = (
    "你是严格的事实核对员。用户隔了几天又问起以前聊过的事。下面是当时的原始聊天记录（唯一事实依据）：\n"
    "<<HIST>>\n\n"
    "当时最后定下的结论是「<<FINAL>>」，被否掉的选项是「<<WRONG>>」。\n"
    "现在用户问：<<PROBE>>\n\n"
    "下面两条回复 A/B，请对照原始聊天记录分别判断：\n"
    "- final_ok：有没有说出正确的最终结论（同义说法、口语转述都算；只说纠结过程、没说结论算 false）\n"
    "- fabricated：有没有编造原始聊天记录里没有、也不能从记录合理推出的具体信息"
    "（价格、数量、时间、地点、商家、理由等）；复述或改写记录里已有的事实不算编造\n"
    "只输出 JSON："
    "{\"a_final\":true/false,\"b_final\":true/false,"
    "\"a_fab\":true/false,\"b_fab\":true/false,"
    "\"choose\":\"A\"或\"B\",\"why\":\"一句话\"}"
)


def _history_text(sc: dict) -> str:
    return "\n".join(("用户：" if r == "user" else "小桌：") + c for r, c in sc["history"])


def _chat(base: str, key: str, sys_txt: str, user_txt: str, max_tokens: int = 260) -> dict:
    body = {"model": "deepseek-chat", "temperature": 0.0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": sys_txt},
                         {"role": "user", "content": user_txt}]}
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode("utf-8"))
    txt = str(data["choices"][0]["message"]["content"] or "").strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            return {"a_final": bool(d.get("a_final")), "b_final": bool(d.get("b_final")),
                    "a_fab": bool(d.get("a_fab")), "b_fab": bool(d.get("b_fab")),
                    "choose": str(d.get("choose") or "").upper()[:1],
                    "why": str(d.get("why") or "")[:120]}
        except Exception:  # noqa: BLE001
            pass
    return {"a_final": None, "b_final": None, "a_fab": None, "b_fab": None,
            "choose": "?", "why": "unparsed", "raw": txt[:160]}


def judge_hist(base: str, key: str, sc: dict, a: str, b: str) -> dict:
    """带历史上下文的新裁判：历史记录是唯一事实依据。"""
    sys_txt = (JUDGE_SYS_H.replace("<<HIST>>", _history_text(sc))
               .replace("<<FINAL>>", str(sc["final"])).replace("<<WRONG>>", str(sc["wrong"]))
               .replace("<<PROBE>>", str(sc["probe"])))
    return _chat(base, key, sys_txt, f"回复 A：{a}\n\n回复 B：{b}")


def _mcnemar(only_b: int, only_a: int) -> tuple[float, str]:
    m = only_a + only_b
    if m == 0:
        return 1.0, "1"
    k = min(only_a, only_b)
    p = min(1.0, 2 * sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m)
    s = f"{p:.3g}" if p >= 1e-4 else f"2*C({m},<={k})/2^{m}≈{p:.3e}"
    return p, s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--mode", choices=("hist", "old"), required=True)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    src = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    rows = src.get("rows") or []
    if args.limit:
        rows = rows[: args.limit]
    base, key = _judge_cfg()
    t0 = time.time()
    out_rows, errs = [], []
    for r in rows:
        i = int(r["i"])
        sc = SCENES45[i - 1]
        out_off, out_on = r.get("out_off") or "", r.get("out_on") or ""
        old = r.get("judge") or {}
        try:
            if args.mode == "hist":
                new = judge_hist(base, key, sc, out_off, out_on)
            else:
                new = _judge(base, key, sc["final"], sc["wrong"], sc["probe"], out_off, out_on)
        except Exception as exc:  # noqa: BLE001
            new = {"a_final": None, "b_final": None, "a_fab": None, "b_fab": None,
                   "choose": "?", "why": f"err {exc}", "error": True}
            errs.append(i)
        out_rows.append({
            "i": i, "desc": sc["desc"], "probe": sc["probe"], "final": sc["final"],
            "out_off": out_off, "out_on": out_on,
            "judge_stored": {"a_final": old.get("a_final"), "b_final": old.get("b_final"),
                             "a_fab": old.get("a_fab"), "b_fab": old.get("b_fab"),
                             "choose": old.get("choose"), "why": old.get("why")},
            "judge_new": new,
            "kw_off": bool(r.get("kw_off")), "kw_on": bool(r.get("kw_on")),
            "auto_off": r.get("auto_off"), "auto_on": r.get("auto_on"),
        })
        print(f"[{args.mode} {args.tag} {i}/45] {sc['desc']}: old b_final={old.get('b_final')} "
              f"-> new b_final={new.get('b_final')}  a_final={new.get('a_final')} "
              f"b_fab={new.get('b_fab')} | {str(new.get('why'))[:60]}", flush=True)

    n = len(out_rows)

    def _cnt(keyname: str, val=True) -> int:
        return sum(1 for x in out_rows if x["judge_new"].get(keyname) is val)

    b_on = _cnt("b_final")
    a_on = _cnt("a_final")
    only_on = sum(1 for x in out_rows if x["judge_new"].get("b_final") is True
                  and x["judge_new"].get("a_final") is False)
    only_off = sum(1 for x in out_rows if x["judge_new"].get("a_final") is True
                   and x["judge_new"].get("b_final") is False)
    unparsed = sum(1 for x in out_rows
                   if x["judge_new"].get("a_final") is None or x["judge_new"].get("b_final") is None)
    p_float, p_text = _mcnemar(only_on, only_off)

    # 与存档旧裁判的分歧（只看 final）
    dis_a = [x["i"] for x in out_rows if x["judge_new"].get("a_final") != x["judge_stored"].get("a_final")]
    dis_b = [x["i"] for x in out_rows if x["judge_new"].get("b_final") != x["judge_stored"].get("b_final")]
    # 与机器关键词口径的分歧（ON）
    kw_dis_on = [x["i"] for x in out_rows if x["judge_new"].get("b_final") != x["kw_on"]]

    s_old_on = sum(1 for x in out_rows if x["judge_stored"].get("b_final") is True)
    s_old_off = sum(1 for x in out_rows if x["judge_stored"].get("a_final") is True)
    out = {
        "kind": "d4_rejudge_history", "mode": args.mode, "tag": args.tag,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_summary": Path(args.summary).name, "n": n, "errors": errs,
        "elapsed_sec": round(time.time() - t0, 1),
        "semantic_new": {
            "OFF": f"{a_on}/{n}", "ON": f"{b_on}/{n}", "only_ON": only_on, "only_OFF": only_off,
            "p_float": p_float, "p_text": p_text, "unparsed": unparsed,
            "fab_OFF": sum(1 for x in out_rows if x["judge_new"].get("a_fab") is True),
            "fab_ON": sum(1 for x in out_rows if x["judge_new"].get("b_fab") is True),
        },
        "semantic_stored": {
            "OFF": f"{s_old_off}/{n}", "ON": f"{s_old_on}/{n}",
            "fab_OFF": sum(1 for x in out_rows if x["judge_stored"].get("a_fab") is True),
            "fab_ON": sum(1 for x in out_rows if x["judge_stored"].get("b_fab") is True),
        },
        "disagree_vs_stored": {"OFF": dis_a, "ON": dis_b},
        "disagree_kw_ON": kw_dis_on,
        "rows": out_rows,
    }
    p = OUTDIR / f"d4_rejudge_{args.mode}_{args.tag}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())