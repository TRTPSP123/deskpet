# -*- coding: utf-8 -*-
"""世界模型 v0.5 影子回放：从真实库副本还原历史主动开口时刻，只读分析、不改原库。

注意：
- 这里的 `auto_outcome_replied` 只是“发出后 10 分钟内用户有没有接话”的行为代理，
  **不是**人工标注的 should_speak 真值；输出 cases JSONL 供人工/模型复核标注。
- 不发送任何消息，不改 data/deskpet.db 原件（先复制到临时目录再跑）。

跑法：
  E:\\2026-11-16-19-34-31\\.venv-build\\Scripts\\python.exe -X utf8 scripts\\eval_world_model_shadow.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT_DIR = ROOT / "eval" / "world_model_shadow"
DEFAULT_DB = ROOT / "data" / "deskpet.db"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_db(src: Path) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="dp-shadow-"))
    dst = tmp / src.name
    shutil.copy2(src, dst)
    for suf in ("-wal", "-shm"):
        side = src.with_name(src.name + suf)
        if side.exists():
            shutil.copy2(side, tmp / (src.name + suf))
    return dst


def _replied_within(conn, sid: str, t_ms: int, window_ms: int = 10 * 60 * 1000) -> bool:
    row = conn.execute(
        "SELECT 1 FROM messages WHERE session_id=? AND role='user' AND time>? AND time<=? LIMIT 1",
        (sid, t_ms, t_ms + window_ms),
    ).fetchone()
    return bool(row)


def main() -> int:
    from app.memory import schema_v3
    from app.tasks import decision_gate as dg

    db_path = DEFAULT_DB
    if len(sys.argv) > 1 and sys.argv[1].strip():
        db_path = Path(sys.argv[1])
    if not db_path.exists():
        print(json.dumps({"ok": False, "reason": "db_not_found", "db": str(db_path)}, ensure_ascii=False))
        return 1

    copy_path = _copy_db(db_path)
    conn = sqlite3.connect(str(copy_path))
    conn.row_factory = sqlite3.Row
    schema_v3.ensure_schema(conn)  # 只在副本上补表/列，原库不动

    rows = conn.execute(
        "SELECT id, session_id, content, time, context_tag FROM messages "
        "WHERE role='proactive' ORDER BY time ASC LIMIT 500"
    ).fetchall()
    cases = []
    reason_counts: dict[str, int] = {}
    thresholds = (60.0, 65.0, 70.0, 75.0, 80.0)
    sweep = {str(int(t)): {"allow": 0, "allowed_replied": 0, "blocked": 0, "blocked_replied": 0}
             for t in thresholds}
    for r in rows:
        sid = str(r["session_id"] or "")
        t_ms = int(r["time"] or 0)
        rule = str(r["context_tag"] or "proactive")
        text = str(r["content"] or "")
        feats = dg.features_from_db(conn, sid, rule, text, now_ms=t_ms)
        res = dg.record_decision(conn, session_id=sid, rule_type=rule, features=feats,
                                 now_ms=t_ms, shadow=True)
        replied = _replied_within(conn, sid, t_ms)
        reason_counts[res["reason"]] = reason_counts.get(res["reason"], 0) + 1
        for thr in thresholds:
            ev = dg.evaluate(feats, threshold=thr)
            item = sweep[str(int(thr))]
            if ev["allow"]:
                item["allow"] += 1
                item["allowed_replied"] += 1 if replied else 0
            else:
                item["blocked"] += 1
                item["blocked_replied"] += 1 if replied else 0
        cases.append({
            "message_id": r["id"], "session_id": sid, "time": t_ms,
            "rule_type": rule, "text": text, "features": feats,
            "gate": {k: res[k] for k in ("allow", "score", "reason", "reasons", "posture_card")},
            "auto_outcome_replied_10m": replied,
            # 人工/模型复核时填 1/0；空表示尚未标注，不计入准确率
            "should_speak": None,
        })
    try:
        conn.commit()
    except Exception:
        pass
    conn.close()

    n = len(cases)
    allowed = [c for c in cases if c["gate"]["allow"]]
    blocked = [c for c in cases if not c["gate"]["allow"]]
    report = {
        "ok": True, "created_at": _now_ms(), "source_db": str(db_path),
        "copy_used": str(copy_path),
        "note": "auto_outcome_replied_10m 只是行为代理，不是人工标注真值；should_speak 待人工复核",
        "total": n,
        "gate_allow": len(allowed), "gate_blocked": len(blocked),
        "allowed_replied_rate": round(sum(1 for c in allowed if c["auto_outcome_replied_10m"]) / len(allowed), 4) if allowed else None,
        "blocked_replied_rate": round(sum(1 for c in blocked if c["auto_outcome_replied_10m"]) / len(blocked), 4) if blocked else None,
        "reason_counts": reason_counts,
        "threshold_sweep": sweep,
        "code_hashes": {
            "app/tasks/decision_gate.py": _sha_file(ROOT / "app/tasks/decision_gate.py"),
            "scripts/eval_world_model_shadow.py": _sha_file(Path(__file__)),
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    rp = OUT_DIR / f"report_{ts}.json"
    cp = OUT_DIR / f"cases_{ts}.jsonl"
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    cp.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in cases), encoding="utf-8")
    report["report_path"] = str(rp)
    report["cases_path"] = str(cp)
    report["report_sha256"] = _sha_file(rp)
    report["cases_sha256"] = _sha_file(cp)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())