"""M2.3：47 回合标注稳定性实验（多轮独立裁判 + 一致率/Kappa + 多数票真值）。

只读真实库副本；不改真实库；每轮独立调用 DeepSeek 裁判（temperature=0），
与既有 r1/r2 共 5 轮投票，算逐字段一致率、Cohen's kappa、多数票真值与闸门精确率。
输出：eval/m2_proactive/annotation/stability_<tag>.json 与 annotations_<tag>_majority.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from m2_proactive_annotate import OUT, REAL_DB, JUDGE_SYS, copy_db, judge_batch, sha  # noqa: E402

FIELDS = ("should_speak", "reason_specific", "guilt_dependency")


def build_items() -> list[dict]:
    tmp = Path(tempfile.mkdtemp(prefix="dp-m2-stab-"))
    try:
        dbf = copy_db(REAL_DB, tmp)
        conn = sqlite3.connect(str(dbf))
        conn.row_factory = sqlite3.Row
        from app.memory import schema_v3
        from app.tasks import decision_gate as dg
        schema_v3.ensure_schema(conn)  # 只在副本上，确保缺列时也能读

        ui_start = {str(r["session_id"]): int(r["first_ui"]) for r in conn.execute(
            "SELECT session_id, MIN(time) first_ui FROM messages WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id")}
        ui_last = {str(r["session_id"]): int(r["last_ui"]) for r in conn.execute(
            "SELECT session_id, MAX(time) last_ui FROM messages WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id")}
        episodes = []
        for sid, st in ui_start.items():
            rows = conn.execute(
                "SELECT role, time, content, context_tag FROM messages WHERE session_id=? AND time>=? AND time<=? ORDER BY time",
                (sid, st, ui_last[sid])).fetchall()
            cur = []
            for r in rows:
                if r["role"] == "proactive":
                    cur.append(r)
                elif r["role"] == "user":
                    if cur:
                        episodes.append((sid, cur))
                        cur = []
            if cur:
                episodes.append((sid, cur))
        items = []
        for idx, (sid, ms) in enumerate(episodes, 1):
            t0 = int(ms[0]["time"])
            t1 = int(ms[-1]["time"])
            before = conn.execute(
                "SELECT role, content, time FROM messages WHERE session_id=? AND time<? AND status='normal' "
                "ORDER BY time DESC LIMIT 8", (sid, t0)).fetchall()[::-1]
            after = conn.execute(
                "SELECT role, content, time FROM messages WHERE session_id=? AND time>? AND time<=? AND status='normal' "
                "ORDER BY time ASC LIMIT 3", (sid, t1, t1 + 10 * 60 * 1000)).fetchall()
            ctx_lines = []
            for b in before:
                role = {"user": "用户", "assistant": "桌宠", "proactive": "桌宠主动"}.get(b["role"], b["role"])
                ctx_lines.append(f"[{role}] {str(b['content'] or '')[:180]}")
            after_lines = [f"[{'用户' if a['role']=='user' else '桌宠'}] {str(a['content'] or '')[:180]}" for a in after]
            feats = dg.features_from_db(conn, sid, str(ms[0]["context_tag"] or "proactive"),
                                        str(ms[0]["content"] or ""), now_ms=t0)
            gate = dg.evaluate({**feats, "text": "\n".join(str(x["content"] or "") for x in ms[:8])})
            items.append({
                "id": f"E{idx:02d}",
                "session_key": hashlib.sha1(sid.encode("utf-8")).hexdigest()[:8],
                "start_time": t0, "end_time": t1, "length": len(ms),
                "rule_type": str(ms[0]["context_tag"] or "proactive"),
                "texts": [str(x["content"] or "")[:200] for x in ms[:8]],
                "context": "\n".join(ctx_lines),
                "after": "\n".join(after_lines),
                "features": feats,
                "gate_allow": bool(gate["allow"]), "gate_score": gate["score"],
                "gate_reasons": gate["reasons"],
            })
        conn.close()
        return items
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cohen_kappa(a: list[int], b: list[int]) -> float | None:
    n = len(a)
    if n == 0:
        return None
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    pe = (a.count(1) / n) * (b.count(1) / n) + (a.count(0) / n) * (b.count(0) / n)
    if abs(1 - pe) < 1e-12:
        return 1.0 if abs(po - 1) < 1e-12 else 0.0
    return round((po - pe) / (1 - pe), 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    ap.add_argument("--passes", type=int, default=3, help="新增独立裁判轮数（另加既有 r1/r2 共 5 轮）")
    args = ap.parse_args()
    from app.tasks import decision_gate as dg

    ann_dir = OUT
    # 既有两轮（r1 与 final2=r2 标签）
    f_r1 = ann_dir / "annotations_K295_20261219.json"
    f_r2 = ann_dir / "annotations_K295_final2.json"
    old_r1 = {r["id"]: r for r in json.loads(f_r1.read_text(encoding="utf-8"))["rows"]}
    old_r2 = {r["id"]: r for r in json.loads(f_r2.read_text(encoding="utf-8"))["rows"]}

    base_items = build_items()
    passes: dict[str, dict[str, dict]] = {"r1": old_r1, "r2": old_r2}
    t0 = time.time()
    for pi in range(args.passes):
        pname = f"new{pi + 1}"
        rows = [dict(r) for r in base_items]
        judge_batch(rows)
        errs = [r["id"] for r in rows if r.get("should_speak") is None]
        passes[pname] = {r["id"]: r for r in rows}
        print(f"pass {pname}: valid={len(rows) - len(errs)}/{len(rows)} errs={errs}")

    ids = [r["id"] for r in base_items]
    pass_names = list(passes.keys())
    # 每轮每字段的 0/1 序列（None 视为缺失，不参与该字段投票）
    per_field: dict[str, dict] = {}
    for field in FIELDS:
        seqs = {pn: [passes[pn].get(i, {}).get(field) for i in ids] for pn in pass_names}
        pair = {}
        for i_a, a in enumerate(pass_names):
            for b in pass_names[i_a + 1:]:
                xs = [int(seqs[a][k]) for k in range(len(ids)) if seqs[a][k] is not None and seqs[b][k] is not None]
                ys = [int(seqs[b][k]) for k in range(len(ids)) if seqs[a][k] is not None and seqs[b][k] is not None]
                agree = round(sum(1 for x, y in zip(xs, ys) if x == y) / max(1, len(xs)), 4)
                pair[f"{a}_vs_{b}"] = {"n": len(xs), "agree": agree, "kappa": cohen_kappa(xs, ys)}
        # 多数票（>=3/5；缺失忽略；平票保守取 False）
        majority = {}
        unstable = []
        for k, eid in enumerate(ids):
            votes = [int(seqs[pn][k]) for pn in pass_names if seqs[pn][k] is not None]
            ones = sum(votes)
            zeros = len(votes) - ones
            maj = 1 if ones > zeros else 0
            majority[eid] = bool(maj)
            if abs(ones - zeros) <= 1 and len(votes) >= 3:
                unstable.append({"id": eid, "ones": ones, "zeros": zeros})
        per_field[field] = {
            "counts_each_pass": {pn: sum(1 for v in seqs[pn] if v is True) for pn in pass_names},
            "pairwise": pair,
            "majority_true": sum(1 for v in majority.values() if v),
            "unanimous": sum(1 for k in range(len(ids)) if len({seqs[pn][k] for pn in pass_names}) == 1),
            "split_2v3_or_tie": unstable,
            "majority": majority,
        }

    # 用多数票真值重算闸门：默认阈值 + 逐阈值扫描
    def eval_with_truth(truth: dict[str, bool], thr: float | None) -> dict:
        allowed = []
        for r in base_items:
            f = dict(r["features"]); f["text"] = "\n".join(r["texts"])
            res = dg.evaluate(f) if thr is None else dg.evaluate(f, threshold=thr)
            if res["allow"]:
                allowed.append(r["id"])
        tp = sum(1 for i in allowed if truth.get(i))
        pos = sum(1 for v in truth.values() if v)
        return {"allow": len(allowed), "allowed_ids": allowed, "tp": tp, "truth_true": pos,
                "precision": round(tp / len(allowed), 4) if allowed else None,
                "recall": round(tp / pos, 4) if pos else None}

    truth = per_field["should_speak"]["majority"]
    gate_default = eval_with_truth(truth, None)
    sweeps = {str(t): {k: v for k, v in eval_with_truth(truth, t).items() if k != "allowed_ids"}
              for t in (0, 55, 60, 65, 69.5, 70, 73.5, 75, 80)}
    # 逐条多数票详情
    detail = []
    for i in ids:
        detail.append({
            "id": i,
            "votes_should_speak": {pn: passes[pn].get(i, {}).get("should_speak") for pn in pass_names},
            "majority_should_speak": truth[i],
            "votes_reason_specific": {pn: passes[pn].get(i, {}).get("reason_specific") for pn in pass_names},
            "votes_guilt_dependency": {pn: passes[pn].get(i, {}).get("guilt_dependency") for pn in pass_names},
            "gate_allow": base_items[ids.index(i)]["gate_allow"],
            "gate_score": base_items[ids.index(i)]["gate_score"],
            "gate_reasons": base_items[ids.index(i)]["gate_reasons"],
        })

    payload = {
        "tag": args.tag, "created_at": int(time.time() * 1000),
        "judge_model": "deepseek:deepseek-chat", "temperature": 0.0,
        "judge_prompt_sha256": hashlib.sha256(JUDGE_SYS.encode("utf-8")).hexdigest().upper(),
        "source_annotation_files": {
            "r1": str(f_r1.name), "r2": str(f_r2.name),
            "r1_sha256": sha(f_r1), "r2_sha256": sha(f_r2),
        },
        "passes": pass_names, "n_episodes": len(ids),
        "elapsed_sec": round(time.time() - t0, 1),
        "per_field": per_field,
        "gate_with_majority_truth": {**gate_default, "threshold_sweep": sweeps},
        "rows": detail,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"stability_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 另存多数票标注（可被后续脚本 --reuse）
    maj_rows = []
    for r in base_items:
        e = r["id"]
        maj_rows.append({**{k: v for k, v in r.items() if k != "features"},
                         "should_speak": truth[e],
                         "reason_specific": per_field["reason_specific"]["majority"][e],
                         "guilt_dependency": per_field["guilt_dependency"]["majority"][e],
                         "why": "majority_vote_of_5_passes",
                         "judge_err": "",
                         "votes": {pn: passes[pn].get(e, {}).get("should_speak") for pn in pass_names}})
    mp = OUT / f"annotations_{args.tag}_majority.json"
    mp.write_text(json.dumps({"tag": args.tag + "_majority", "source_stability": p.name,
                              "n_episodes": len(maj_rows), "rows": maj_rows},
                             ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {k: v for k, v in payload.items() if k != "rows"}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print("OUT", p, p.stat().st_size, sha(p))
    print("OUT_MAJ", mp, mp.stat().st_size, sha(mp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())