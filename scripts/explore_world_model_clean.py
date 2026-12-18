# -*- coding: utf-8 -*-
"""世界模型 v0.5 主动闸门 · 干净真实会话子集探索（2026-12-18）。

背景：20261218_014742 影子回放把真实库里 504 条 proactive 都当样本，但排查发现
其中大量会话 `client_id IS NULL`，与仓库压力/回归测试的会话形态一致（同一分钟批量建会话、
固定测试句、几十到两百条消息）。真正来自前端的会话带有 `client_id`。

本脚本只读复制真实库，按 `client_id IS NOT NULL` 的会话切出 UI 真实会话，并以
「连续 proactive 直到用户回复」为一个回合（episode）重新做离线探索。
注意：仍只使用 `auto_outcome_replied_10m` 行为代理，不是人工 should_speak 真值。
"""
from __future__ import annotations

import collections
import datetime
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
OUT_DIR = ROOT / "eval" / "world_model_explore"
REAL_DB = pathlib.Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
TZ = datetime.timezone(datetime.timedelta(hours=8))


def sha_file(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_db(src: pathlib.Path) -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="dp-wm-explore-"))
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
    db = copy_db(REAL_DB)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    schema_v3.ensure_schema(conn)

    ui_sessions = conn.execute(
        "SELECT session_id, MIN(time) first_ui FROM messages "
        "WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id"
    ).fetchall()
    ui_start = {str(r["session_id"]): int(r["first_ui"]) for r in ui_sessions}
    present_ui = conn.execute(
        "SELECT session_id, MAX(time) last_ui FROM messages "
        "WHERE role='user' AND client_id IS NOT NULL GROUP BY session_id"
    ).fetchall()
    ui_last = {str(r["session_id"]): int(r["last_ui"]) for r in present_ui}

    # 所有 UI 会话（含未主动）规模
    session_info = []
    for sid, st in ui_start.items():
        um = conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' AND client_id IS NOT NULL",
            (sid,),
        ).fetchone()["c"]
        pm = conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive' AND time>=?",
            (sid, st),
        ).fetchone()["c"]
        session_info.append({"session_id": sid, "ui_user_msgs": um, "proactive_since_ui": pm})
    session_info.sort(key=lambda x: (-x["proactive_since_ui"], -x["ui_user_msgs"]))

    def replied_after(sid: str, t_ms: int, window_ms: int = 10 * 60 * 1000) -> bool:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE session_id=? AND role='user' AND time>? AND time<=? LIMIT 1",
            (sid, t_ms, t_ms + window_ms),
        ).fetchone()
        return bool(row)

    # 从 UI 起点之后重建回合：连续 proactive（中间没有 user）算一个 episode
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
        last = ms[-1]
        feats = dg.features_from_db(conn, sid, str(first["context_tag"] or "proactive"),
                                    str(first["content"] or ""), now_ms=int(first["time"]))
        res = dg.evaluate(feats)
        ep_rows.append({
            "session_id": sid,
            "start_time": int(first["time"]),
            "end_time": int(last["time"]),
            "length": len(ms),
            "rule_type": str(first["context_tag"] or "proactive"),
            "texts": [str(x["content"] or "") for x in ms[:8]],
            "features": feats,
            "gate": res,
            "replied_start_10m": replied_after(sid, int(first["time"])),
            "replied_end_10m": replied_after(sid, int(last["time"])),
        })

    def rate(rows):
        if not rows:
            return None, 0, 0
        r = sum(1 for x in rows if x["replied_start_10m"])
        return round(r / len(rows), 4), r, len(rows)

    # 阈值扫描（episode 级）
    sweep = {}
    for thr in (0, 55, 57.5, 60, 62, 65, 69.5, 70, 75):
        allow = [e for e in ep_rows if dg.evaluate(e["features"], threshold=thr)["allow"]]
        block = [e for e in ep_rows if not dg.evaluate(e["features"], threshold=thr)["allow"]]
        ar, an, _ = rate(allow)
        br, bn, _ = rate(block)
        sweep[str(thr)] = {"allow": len(allow), "allow_replied_rate": ar,
                           "allowed_replies": sum(1 for x in allow if x["replied_start_10m"]),
                           "blocked": len(block), "blocked_replied_rate": br}
    # 逐条软规则关闭测试（threshold=0 看硬闸）
    rule_tests = {}
    variants = {
        "hard_only(thr0)": dict(threshold=0, use_cooldown=False, use_budget=False, use_ignored=False),
        "no_cooldown(thr70)": dict(threshold=70, use_cooldown=False),
        "no_budget(thr70)": dict(threshold=70, use_budget=False),
        "no_ignored(thr70)": dict(threshold=70, use_ignored=False),
        "no_receptive(thr70)": dict(threshold=70, use_receptive=False),
        "no_repeat(thr70)": dict(threshold=70, use_repeat=False),
    }
    for name, kw in variants.items():
        allow = [e for e in ep_rows if dg.evaluate(e["features"], **kw)["allow"]]
        ar, _, _ = rate(allow)
        rule_tests[name] = {"allow": len(allow), "allowed_replies": sum(1 for x in allow if x["replied_start_10m"]),
                            "allow_replied_rate": ar}
    # 基线（现状）
    allowed0 = [e for e in ep_rows if e["gate"]["allow"]]
    blocked0 = [e for e in ep_rows if not e["gate"]["allow"]]
    reason_counts = collections.Counter(e["gate"]["reason"] for e in ep_rows)
    tag_stats = {}
    for tag in sorted({e["rule_type"] for e in ep_rows}):
        sub = [e for e in ep_rows if e["rule_type"] == tag]
        r, n, tot = rate(sub)
        tag_stats[tag] = {"episodes": len(sub), "replied": n, "reply_rate": r,
                          "proactive_messages": sum(e["length"] for e in sub)}
    hour_buckets = collections.Counter()
    for e in ep_rows:
        h = int(e["features"].get("hour", 0))
        b = "0-6" if h < 7 else "7-9" if h < 10 else "10-12" if h < 13 else "13-18" if h < 19 else "19-23"
        hour_buckets[b] += 1
    # 回合长度分布
    len_dist = collections.Counter(e["length"] for e in ep_rows)
    # 真实会话与 null 会话 proactive 数对比
    all_pro = conn.execute("SELECT COUNT(*) FROM messages WHERE role='proactive'").fetchone()[0]
    ui_pro = sum(e["length"] for e in ep_rows)
    raw_in_ui_sessions = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE role='proactive' AND session_id IN (%s)" % ",".join("?" * len(ui_start)),
        list(ui_start.keys()),
    ).fetchone()[0]
    # 是否当前用户设置关闭主动
    setting_rows = conn.execute("SELECT key,value FROM settings WHERE key IN ('proactive.continuous','proactive.followup','proactive.greeting')").fetchall()
    settings = {r["key"]: r["value"] for r in setting_rows}
    conn.close()

    report = {
        "ok": True,
        "created_at": int(time.time() * 1000),
        "source_db": str(REAL_DB),
        "method": "仅取含前端 client_id 的会话、按 UI 起点后连续 proactive 回合统计；行为代理，不是人工真值",
        "data_quality": {
            "total_proactive_messages_in_db": all_pro,
            "ui_sessions_total": len(ui_start),
            "ui_sessions_with_proactive": sum(1 for s in session_info if s["proactive_since_ui"] > 0),
            "proactive_in_ui_sessions_raw": raw_in_ui_sessions,
            "proactive_in_ui_episodes": ui_pro,
            "proactive_outside_ui_sessions": all_pro - raw_in_ui_sessions,
            "note": "client_id IS NULL 的 394 个会话里混有批量测试/压测数据，不能直接当真实用户样本",
            "current_proactive_settings": settings,
        },
        "ui_episodes": len(ep_rows),
        "episode_len_dist": dict(sorted(len_dist.items())),
        "baseline_gate": {
            "allow": len(allowed0), "blocked": len(blocked0),
            "allowed_replied_rate": rate(allowed0)[0], "blocked_replied_rate": rate(blocked0)[0],
            "reason_counts": dict(reason_counts),
            "episode_replied_start_10m": sum(1 for e in ep_rows if e["replied_start_10m"]),
            "episode_replied_end_10m": sum(1 for e in ep_rows if e["replied_end_10m"]),
            "episode_reply_rate_start_10m": rate(ep_rows)[0],
        },
        "threshold_sweep": sweep,
        "rule_toggle_tests": rule_tests,
        "tag_stats": tag_stats,
        "hour_buckets": dict(hour_buckets),
        "sessions": session_info,
        "episodes": ep_rows,
        "code_hashes": {
            "app/tasks/decision_gate.py": sha_file(ROOT / "app" / "tasks" / "decision_gate.py"),
            "scripts/explore_world_model_clean.py": sha_file(pathlib.Path(__file__)),
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    rp = OUT_DIR / f"report_{ts}.json"
    # 注意只把 episodes 主体写进报告会较大：另存明细 jsonl
    ep_path = OUT_DIR / f"episodes_{ts}.jsonl"
    ep_path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in ep_rows), encoding="utf-8")
    summary = {k: v for k, v in report.items() if k not in ("episodes", "sessions")}
    summary["sessions"] = session_info
    summary["episodes_path"] = str(ep_path)
    summary["episodes_sha256"] = sha_file(ep_path)
    summary["report_sha256"] = None
    rp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["report_sha256"] = sha_file(rp)
    rp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("data_quality", "ui_episodes", "episode_len_dist", "baseline_gate", "threshold_sweep", "rule_toggle_tests", "tag_stats", "hour_buckets")}, ensure_ascii=False, indent=2))
    print("REPORT", rp, "EPISODES", ep_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())