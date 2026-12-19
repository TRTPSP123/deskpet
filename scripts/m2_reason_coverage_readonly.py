"""K298 由头层真实库只读覆盖率体检（不写真实库、不调模型）。

用法：python scripts/m2_reason_coverage_readonly.py [--db path] [--tag K298_1]
输出：eval/m2_proactive/eval/reason_coverage_<tag>.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest().upper()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.environ.get("APPDATA", ""), "DeskPet", "data", "deskpet.db"))
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    dbp = Path(args.db)
    if not dbp.exists():
        print("DB_NOT_FOUND", dbp)
        return 2
    before = _sha(dbp)
    uri = "file:" + str(dbp).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    from app.tasks import proactive_reason as PR
    now_ms = int(time.time() * 1000)
    now = _dt.datetime.now()

    sids = [r["session_id"] for r in conn.execute(
        "SELECT DISTINCT session_id FROM episodes WHERE status='active' ORDER BY session_id").fetchall()]
    per = []
    n_ep = n_ctx = n_th = 0
    for sid in sids:
        eps = PR.episode_cards(conn, sid, now_ms, limit=3)
        ctx = PR.contextual_card(conn, sid, now_ms)
        th = PR.thought_card(conn, sid, now_ms)
        if eps:
            n_ep += 1
        if ctx:
            n_ctx += 1
        if th:
            n_th += 1
        if eps or ctx or th:
            per.append({"session_id": sid, "episode": eps[:1], "contextual": ctx,
                        "thought": th and {"kind": th["kind"], "what": th["what"]}})
    summary = {}
    for t in ("messages", "proactive_decision_audit"):
        summary[t] = conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"] if False else None
    try:
        summary["messages"] = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
        summary["messages_proactive"] = conn.execute("SELECT COUNT(*) c FROM messages WHERE role='proactive'").fetchone()["c"]
        summary["audit"] = conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit").fetchone()["c"]
        summary["audit_shadow"] = conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit WHERE shadow=1").fetchone()["c"]
    except Exception as exc:  # noqa: BLE001
        summary["error"] = str(exc)
    payload = {
        "tag": args.tag, "checked_at": now.isoformat(timespec="seconds"),
        "db_sha256_before": before, "db_sha256_after": _sha(dbp), "readonly": True,
        "sessions_with_active_episodes": len(sids),
        "sessions_with_episode_card": n_ep,
        "sessions_with_contextual_card": n_ctx,
        "sessions_with_thought_card": n_th,
        "summary": summary, "samples": per[:8],
    }
    outdir = ROOT / "eval" / "m2_proactive" / "eval"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"reason_coverage_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: payload[k] for k in ("sessions_with_active_episodes", "sessions_with_episode_card",
                                              "sessions_with_contextual_card", "sessions_with_thought_card",
                                              "summary", "db_sha256_before", "db_sha256_after")}, ensure_ascii=False))
    print("OUT", p, p.stat().st_size, _sha(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())