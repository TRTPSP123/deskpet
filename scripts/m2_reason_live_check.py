"""K298 真机只读点验：真实库计数 + 最近审计 reason_candidate + 冻结设置。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import sqlite3
import sys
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
    tag = sys.argv[1] if len(sys.argv) > 1 else _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    dbp = Path(os.path.join(os.environ.get("APPDATA", ""), "DeskPet", "data", "deskpet.db"))
    before = _sha(dbp)
    conn = sqlite3.connect("file:" + str(dbp).replace("\\", "/") + "?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    out = {"tag": tag, "checked_at": _dt.datetime.now().isoformat(timespec="seconds"),
           "db_sha256_before": before}
    out["messages"] = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
    out["messages_proactive"] = conn.execute("SELECT COUNT(*) c FROM messages WHERE role='proactive'").fetchone()["c"]
    out["audit"] = conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit").fetchone()["c"]
    out["audit_shadow_allow0"] = conn.execute(
        "SELECT COUNT(*) c FROM proactive_decision_audit WHERE shadow=1 AND allow=0").fetchone()["c"]
    rows = conn.execute(
        "SELECT id, session_id, rule_type, allow, reason, features_json, created_at "
        "FROM proactive_decision_audit ORDER BY id DESC LIMIT 8").fetchall()
    out["latest"] = []
    for r in rows:
        try:
            fj = json.loads(r["features_json"] or "{}")
        except Exception:
            fj = {}
        out["latest"].append({
            "id": r["id"], "rule_type": r["rule_type"], "allow": r["allow"], "reason": r["reason"],
            "has_concrete_reason": fj.get("has_concrete_reason"),
            "reason_candidate": fj.get("reason_candidate"),
        })
    out["settings"] = {}
    try:
        for r in conn.execute("SELECT key, value FROM settings WHERE key IN "
                              "('proactive.gate_enforce','proactive.reason_layer','proactive.shadow_sampler')"):
            out["settings"][r["key"]] = r["value"]
    except Exception as exc:  # noqa: BLE001
        out["settings_error"] = str(exc)
    out["db_sha256_after"] = _sha(dbp)
    outdir = ROOT / "eval" / "m2_proactive" / "eval"
    p = outdir / f"live_reason_check_{tag}.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    print("OUT", p, p.stat().st_size, _sha(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())