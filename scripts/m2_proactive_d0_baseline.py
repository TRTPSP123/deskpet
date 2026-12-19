# -*- coding: utf-8 -*-
"""M2 主动开口（世界模型闸门转正）D0 基线锁定脚本（2026-12-19）。

只读复制真实库，0 LLM，纯确定性：
- 真实库/代码版本 SHA256 锁定；
- 主动相关设置快照；
- 干净 UI 会话（client_id IS NOT NULL）的主动回合切分与现有薄闸门基线；
- 阈值扫描（只用于看清现状，不作为改阈值的依据）；
- 写 eval/m2_proactive/d0/baseline_<date>.json + manifest。
使用：python -X utf8 scripts/m2_proactive_d0_baseline.py
"""
from __future__ import annotations

import collections
import datetime
import glob
import hashlib
import json
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT_DIR = ROOT / "eval" / "m2_proactive" / "d0"
REAL_DB = pathlib.Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
TZ = datetime.timezone(datetime.timedelta(hours=8))


def sha_file(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def copy_db(src: pathlib.Path) -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="dp-m2-active-"))
    dst = d / src.name
    shutil.copy2(src, dst)
    for suf in ("-wal", "-shm"):
        side = src.with_name(src.name + suf)
        if side.exists():
            shutil.copy2(side, d / (src.name + suf))
    return dst


def main() -> int:
    from app.memory import schema_v3
    from app.tasks import decision_gate as dg

    if not REAL_DB.exists():
        print(json.dumps({"ok": False, "reason": "real_db_not_found"}, ensure_ascii=False))
        return 1

    code_files = [
        "app/tasks/decision_gate.py", "app/tasks/proactive.py", "app/tasks/world_tick.py",
        "app/core/world_state.py", "app/core/user_state.py", "app/core/context.py",
        "app/core/m1_gate.py", "app/llm/reply.py", "app/settings_store.py",
    ]
    code_sha = {f: {"sha256": sha_file(ROOT / f), "bytes": (ROOT / f).stat().st_size}
                for f in code_files}

    db_copy = copy_db(REAL_DB)
    conn = sqlite3.connect(str(db_copy))
    conn.row_factory = sqlite3.Row
    schema_v3.ensure_schema(conn)

    def table_count(t: str) -> int:
        try:
            return int(conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"] or 0)
        except Exception:
            return -1

    def table_cols(t: str) -> list[str]:
        try:
            return [r["name"] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
        except Exception:
            return []

    # 设置快照：settings 表里所有 proactive.* / thoughts.proactive 键（脱敏：只留主动相关）
    settings = {}
    for t in ("settings", "app_settings", "kv_settings"):
        cols = table_cols(t)
        if cols:
            try:
                rows = conn.execute(f"SELECT * FROM {t}").fetchall()
                for r in rows:
                    d = dict(r)
                    k = str(d.get("key") or d.get("name") or d.get("k") or "")
                    if k.startswith("proactive.") or k == "thoughts.proactive":
                        settings[k] = d.get("value", d.get("v"))
            except Exception:
                pass

    ui_sessions = conn.execute(
        "SELECT session_id, MIN(time) first_ui FROM messages "
        "WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id"
    ).fetchall()
    ui_start = {str(r["session_id"]): int(r["first_ui"]) for r in ui_sessions}
    ui_last = {str(r["session_id"]): int(r["last_ui"]) for r in conn.execute(
        "SELECT session_id, MAX(time) last_ui FROM messages "
        "WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id").fetchall()}

    def replied_after(sid: str, t_ms: int, window_ms: int = 10 * 60 * 1000) -> bool:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE session_id=? AND role='user' AND time>? AND time<=? LIMIT 1",
            (sid, t_ms, t_ms + window_ms),
        ).fetchone()
        return bool(row)

    episodes = []
    for sid, st in ui_start.items():
        end = ui_last[sid]
        rows = conn.execute(
            "SELECT role, time, content, context_tag FROM messages "
            "WHERE session_id=? AND time>=? AND time<=? ORDER BY time",
            (sid, st, end),
        ).fetchall()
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

    ep_rows = []
    for sid, ms in episodes:
        first = ms[0]
        feats = dg.features_from_db(conn, sid, str(first["context_tag"] or "proactive"),
                                    str(first["content"] or ""), now_ms=int(first["time"]))
        res = dg.evaluate(feats)
        replied = replied_after(sid, int(first["time"]))
        ep_rows.append({
            "session_id": sid, "start_time": int(first["time"]),
            "length": len(ms), "rule_type": str(first["context_tag"] or "proactive"),
            "feature_keys": sorted(feats.keys()),
            "score": res["score"], "allow": res["allow"],
            "reasons": res["reasons"], "replied_10m": replied,
            "ignored_streak": feats.get("ignored_streak"),
            "today_count": feats.get("today_count"),
            "presence": feats.get("presence"), "hour": feats.get("hour"),
            "receptive": feats.get("receptive"),
        })

    reason_counts = collections.Counter(r for ep in ep_rows for r in ep["reasons"])
    scores = [ep["score"] for ep in ep_rows]
    threshold_sweep = {}
    for th in (50, 55, 57.5, 60, 65, 69.5, 70):
        allow = [ep for ep in ep_rows if dg.evaluate(dg.features_from_db(
            conn, ep["session_id"], ep["rule_type"], "", now_ms=ep["start_time"]), threshold=th)["allow"]]
        thr = [ep for ep in ep_rows if ep["score"] >= th and not (set(ep["reasons"]) - {"分数不足:%0.1f<70" % ep["score"]} - {"分数不足:%.1f<70" % ep["score"]})]
        threshold_sweep[str(th)] = {
            "allow_raw_evaluate": len(allow),
            "allow_if_only_score_raised": sum(1 for ep in ep_rows if ep["score"] >= th),
            "score_gate_pass_minus_other_blocks": sum(
                1 for ep in ep_rows
                if ep["score"] >= th and all(("分数不足" in x) for x in ep["reasons"])),
        }

    present_reasons = collections.Counter()
    for ep in ep_rows:
        for r in ep["reasons"]:
            if not r.startswith("分数不足"):
                present_reasons[r] += 1

    # 规则式主触发来源分布
    by_rule = collections.Counter(ep["rule_type"] for ep in ep_rows)

    out = {
        "kind": "m2_proactive_d0_baseline",
        "created_at": datetime.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "real_db": {"path": str(REAL_DB), "sha256": sha_file(REAL_DB),
                    "bytes": REAL_DB.stat().st_size, "readonly": True},
        "code_sha256": code_sha,
        "gate_constants": {"THRESHOLD": dg.THRESHOLD, "COOLDOWN_SEC": dg.COOLDOWN_SEC,
                           "DAY_BUDGET": dg.DAY_BUDGET, "IGNORED_LIMIT": dg.IGNORED_LIMIT},
        "table_rows": {
            "messages": table_count("messages"),
            "proactive_messages": int(conn.execute(
                "SELECT COUNT(*) c FROM messages WHERE role='proactive'").fetchone()["c"]),
            "proactive_decision_audit": table_count("proactive_decision_audit"),
            "proactive_rules": table_count("proactive_rules"),
            "affect_events": table_count("affect_events"),
            "relationship_ledger": table_count("relationship_ledger"),
        },
        "settings_proactive": settings,
        "real_ui_subset": {
            "ui_sessions_total": len(ui_start),
            "ui_sessions_with_proactive": len({ep["session_id"] for ep in ep_rows}),
            "episodes": len(ep_rows),
            "episode_len_dist": dict(sorted(collections.Counter(
                min(ep["length"], 8) for ep in ep_rows).items())),
            "by_rule_type": dict(by_rule.most_common()),
        },
        "baseline_gate": {
            "allow": sum(1 for ep in ep_rows if ep["allow"]),
            "blocked": sum(1 for ep in ep_rows if not ep["allow"]),
            "reason_counts": dict(reason_counts.most_common()),
            "score_min": min(scores) if scores else None,
            "score_max": max(scores) if scores else None,
            "score_mean": round(sum(scores) / len(scores), 2) if scores else None,
            "blocked_replied_rate": round(sum(1 for ep in ep_rows if not ep["allow"] and ep["replied_10m"]) / max(1, sum(1 for ep in ep_rows if not ep["allow"])), 4) if ep_rows else None,
            "all_episodes_replied_rate": round(sum(1 for ep in ep_rows if ep["replied_10m"]) / max(1, len(ep_rows)), 4) if ep_rows else None,
        },
        "threshold_sweep_note": "allow_if_only_score_raised=分数达标即放行；score_gate_pass_minus_other_blocks=除分数外其余门控全过且分数达标（真实可放行数）",
        "threshold_sweep": threshold_sweep,
        "honest_limits": [
            "replied_10m 是行为代理，不是人工 should_speak 真值",
            "episodes 来自真实库 client_id IS NOT NULL 的 UI 会话，样本量小（47）",
            "proactive.continuous/followup/greeting 在真实设置中均为 0，当前线上默认静默",
        ],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    p = OUT_DIR / f"baseline_{stamp}.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    hs = sha_file(p)
    # 同步一份 latest 指针与 manifest（manifest 记录本次所有基线哈希）
    latest = OUT_DIR / "baseline_latest.json"
    shutil.copy2(p, latest)
    manifest = OUT_DIR / "d0_manifest.json"
    entries = []
    if manifest.exists():
        try:
            entries = json.loads(manifest.read_text(encoding="utf-8")).get("baselines", [])
        except Exception:
            entries = []
    entries = [e for e in entries if e.get("file") != p.name]
    entries.append({"file": p.name, "sha256": hs, "bytes": p.stat().st_size, "created_at": out["created_at"]})
    manifest.write_text(json.dumps({"kind": "m2_proactive_d0_manifest", "baselines": entries},
                                   ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(json.dumps({"ok": True, "report": str(p), "sha256": hs, "bytes": p.stat().st_size,
                      "episodes": len(ep_rows), "baseline_allow": out["baseline_gate"]["allow"],
                      "baseline_blocked": out["baseline_gate"]["blocked"],
                      "reason_counts": out["baseline_gate"]["reason_counts"]}, ensure_ascii=False))
    try:
        conn.close()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())