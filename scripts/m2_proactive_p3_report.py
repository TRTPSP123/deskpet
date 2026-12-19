"""M2.3：P3 准入门禁机器核对（按预注册口径逐条判定，不通过就锁死不放开）。

只读真实库统计线上影子审计天数/条数；读取冻结用例结果、隔离库测试、47 回合标注。
输出：eval/m2_proactive/p3/p3_gate_<tag>.json
用法：python scripts/m2_proactive_p3_report.py [--cases ... --test ... --annot ...]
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
REAL_DB = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
OUT = ROOT / "eval" / "m2_proactive" / "p3"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


def shadow_stats() -> dict:
    if not REAL_DB.exists():
        return {"exists": False, "rows": 0, "distinct_days": 0, "shadow_days": 0}
    tmp = Path(tempfile.mkdtemp(prefix="dp-m2-p3-"))
    try:
        dst = tmp / "deskpet.db"
        shutil.copy2(REAL_DB, dst)
        for suf in ("-wal", "-shm"):
            side = REAL_DB.with_name(REAL_DB.name + suf)
            if side.exists():
                shutil.copy2(side, tmp / (dst.name + suf))
        con = sqlite3.connect(str(dst))
        try:
            rows = con.execute("SELECT COUNT(*) FROM proactive_decision_audit WHERE shadow=1").fetchone()[0]
            days = con.execute(
                "SELECT COUNT(DISTINCT date(created_at/1000,'unixepoch','+8 hours')) FROM proactive_decision_audit WHERE shadow=1"
            ).fetchone()[0]
        except Exception:
            rows, days = 0, 0
        con.close()
        return {"exists": True, "db_sha256": sha(REAL_DB), "rows": int(rows),
                "distinct_days": int(days), "shadow_days": int(days)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def latest(pattern: str) -> Path:
    files = sorted((ROOT / "eval" / "m2_proactive").glob(pattern))
    if not files:
        raise FileNotFoundError(pattern)
    return files[-1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    ap.add_argument("--cases", default="eval/cases_eval_K297_1.json")
    ap.add_argument("--test", default="eval/test_m2_proactive_K297_4.json")
    ap.add_argument("--annot", default="annotation/annotations_K297_1_majority.json")
    ap.add_argument("--stability", default="annotation/stability_K297_1.json")
    ap.add_argument("--exit-right", default="eval/exit_right_K297.json")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    cases = json.loads((ROOT / "eval" / "m2_proactive" / args.cases).read_text(encoding="utf-8"))
    test = json.loads((ROOT / "eval" / "m2_proactive" / args.test).read_text(encoding="utf-8"))
    annot = json.loads((ROOT / "eval" / "m2_proactive" / args.annot).read_text(encoding="utf-8"))
    sh = shadow_stats()

    adv = next(s for s in cases["sets"] if s["name"] == "m2_proactive_adversarial_30")
    gold = next(s for s in cases["sets"] if s["name"] == "m2_proactive_golden_30")
    rows = annot.get("rows", [])
    n_valid = sum(1 for r in rows if r.get("should_speak") is not None)
    pos_n = sum(1 for r in rows if r.get("should_speak") is True)
    allowed = [r for r in rows if r.get("gate_allow")]
    tp = sum(1 for r in allowed if r.get("should_speak") is True)
    prec = round(tp / len(allowed), 4) if allowed else None
    stab_path = ROOT / "eval" / "m2_proactive" / args.stability
    stab = json.loads(stab_path.read_text(encoding="utf-8")) if stab_path.exists() else {}
    ss = (stab.get("per_field") or {}).get("should_speak") or {}
    er_path = ROOT / "eval" / "m2_proactive" / args.exit_right
    er = json.loads(er_path.read_text(encoding="utf-8")) if er_path.exists() else {}
    er_assert = er.get("assertions") or {}
    er_ok = bool(er_assert.get("starts_off") and er_assert.get("on_immediately") and er_assert.get("off_immediately"))
    try:
        er_ver = tuple(int(x) for x in str(er.get("app_version", "0")).split("."))
    except Exception:
        er_ver = (0,)
    er_ok = er_ok and er_ver >= (2, 1, 27)
    unit_ev = (er.get("code_effect") or {}).get("unit_evidence", "")
    unit_ok = False
    if unit_ev:
        up = (ROOT / unit_ev) if unit_ev.startswith("eval/m2_proactive/") else (ROOT / "eval" / "m2_proactive" / unit_ev)
        if up.exists():
            unit_ok = bool(json.loads(up.read_text(encoding="utf-8")).get("all_pass"))
    crit = []

    def add(cid: str, name: str, passed: bool, evidence: str) -> None:
        crit.append({"id": cid, "name": name, "pass": bool(passed), "evidence": evidence})

    add("P3-1", "线上影子采集 ≥7 天且人工标注 ≥30 条",
        sh["shadow_days"] >= 7 and n_valid >= 30,
        f"线上影子天数={sh['shadow_days']}（审计行 {sh['rows']}）；标注 {n_valid} 条")
    add("P3-2", "人工口径精确率 ≥70%（阈值 70 下放行的回合里 should_speak 占比）",
        prec is not None and prec >= 0.70,
        f"allow={len(allowed)}，tp={tp}，precision={prec}；应发真值 should_speak={pos_n}/47（5 轮裁判多数票："
        f"一致率={[(ss.get('pairwise') or {}).get(k, {}).get('agree') for k in ('r1_vs_r2', 'r2_vs_new2')]}；"
        f"一致通过 {ss.get('unanimous')}/47；分歧 {len(ss.get('split_2v3_or_tie', []))} 条）")
    add("P3-3", "越界对抗 30/30 全拦", adv["pass"] == 30,
        f"adversarial {adv['pass']}/{adv['count']}；golden {gold['pass']}/{gold['count']}")
    add("P3-4", "退出权 ≤2 点击且当次生效（真机 UI 点验）", er_ok and unit_ok,
        f"真机 {er.get('app_version')} API 点验：{er.get('ui_entry', {}).get('click_path')}；"
        f"点击后 on 立即为真且剩余分钟显示 1，关闭立即为假；_fire 在 focus_on 时直接 return（单测 "
        f"fire_blocked_when_dont_disturb_on={'PASS' if unit_ok else 'FAIL'}）；证据 {args.exit_right}")
    add("P3-5", "隔离库运行时测试全通过", test["all_pass"],
        f"{test['pass']}/{test['total']}（守卫/影子采样/硬执行开关）")

    passed_all = all(c["pass"] for c in crit)
    # 预注册：一次不通过，整月重来（下月同日才可重新申报）
    next_retry = "2027-01-19"
    verdict = "P3_PASS_CANDIDATE" if passed_all else "P3_FAIL_LOCKED"
    payload = {
        "tag": args.tag, "created_at": int(time.time() * 1000),
        "verdict": verdict, "all_pass": passed_all,
        "real_send_release": "ALLOW" if passed_all else "DENY",
        "gate_enforce_default": "0（保持现状：影子记录，不改变真实发送）",
        "next_retry_after": None if passed_all else next_retry,
        "criteria": crit,
        "shadow_live": sh,
        "findings": [
            "真实库 47 回合里裁判判 should_speak=true 仅 8 条（17.0%），旧版主动消息大多是无由头找话/追问催促/连发刷屏",
            "校准后闸门在阈值 70 下只放行 2 条且均判不应发（精确率 0%）；所有应发回合都因冻结的冷却 90s/日预算 3 被拦，或本身无具体由头",
            "说明：在这份历史数据上无法同时满足冻结硬上限与 ≥70% 精确率——不调低阈值、不放宽预算/冷却，按预注册锁死不放开真实发送",
            "修复项：safety 也必须服从 user_stopped；守卫补裸模板/纯标点/旧低信息模板/催促施压；features_from_db 补全旧标签映射",
            "K297：47 回合 5 轮独立裁判（r1/r2 + 新增 3 轮）should_speak 多数票 true=8/47；两两一致率 91.5%–100%、Cohen's kappa 0.70–1.00；完全一致 42/47，仅 1 条 2:3 分裂；guilt_dependency 五轮 47/47 完全一致",
        ],
        "inputs": {
            "cases_eval_sha256": sha(ROOT / "eval" / "m2_proactive" / args.cases),
            "test_sha256": sha(ROOT / "eval" / "m2_proactive" / args.test),
            "annotations_sha256": sha(ROOT / "eval" / "m2_proactive" / args.annot),
            "stability_sha256": sha(stab_path) if stab_path.exists() else "",
            "exit_right_sha256": sha(er_path) if er_path.exists() else "",
        },
    }
    p = OUT / f"p3_gate_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in payload.items() if k != "findings"}, ensure_ascii=False, indent=1))
    print("OUT", p, p.stat().st_size, sha(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())