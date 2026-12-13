"""记忆体检（包内实现）。

为什么要放进包里：`scripts/` 不会被打进安装包，接口里 import 脚本在装机版会 500
（`import_history` 已经踩过一次）。所以逻辑放在 `app/memory/`，`scripts/memory_checkup.py`
只做命令行薄壳。

只读：一律 `mode=ro` 打开，不写库、不改 zone。
"""
import os
import sqlite3
import time
from pathlib import Path

DAY = 24 * 3600 * 1000
DUP_SIM = 0.72
STALE_DAYS = 180
LOW_SAL, HIGH_SAL = 0.2, 1.0
COLD_HIGH = 0.8


def live_db() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "DeskPet" / "data" / "deskpet.db"


def _grams(s: str, n: int = 2):
    s = "".join(ch for ch in (s or "") if ch.strip())
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def similar(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def checkup(db_path: Path, now_ms: int = 0) -> dict:
    now_ms = now_ms or int(time.time() * 1000)
    if not Path(db_path).exists():
        raise FileNotFoundError(str(db_path))
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {"db": str(db_path), "size_mb": round(Path(db_path).stat().st_size / 1048576, 2),
           "messages": 0, "episodes": {}, "profile": 0, "diary": 0, "problems": {}}
    out["messages"] = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    out["episodes"] = {r["status"]: r["n"] for r in con.execute(
        "SELECT status, COUNT(*) n FROM episodes GROUP BY status")}
    out["profile"] = con.execute("SELECT COUNT(*) FROM user_profile WHERE status='active'").fetchone()[0]
    out["diary"] = con.execute("SELECT COUNT(*) FROM diaries").fetchone()[0]

    rows = list(con.execute(
        "SELECT rowid AS rid, what, salience, zone, last_accessed_at, tag, status "
        "FROM episodes WHERE status='active'"))

    dup = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            s = similar(rows[i]["what"], rows[j]["what"])
            if s >= DUP_SIM:
                dup.append({"a": (rows[i]["what"] or "")[:30], "b": (rows[j]["what"] or "")[:30],
                            "sim": round(s, 2)})
    out["problems"]["near_duplicate"] = dup[:20]

    bad = [{"rid": r["rid"], "what": (r["what"] or "")[:30], "salience": r["salience"]}
           for r in rows
           if not (r["what"] or "").strip() or not (LOW_SAL <= float(r["salience"] or 0) <= HIGH_SAL)]
    out["problems"]["bad_item"] = bad[:20]

    stale = [{"what": (r["what"] or "")[:30],
              "days": int((now_ms - (r["last_accessed_at"] or now_ms)) / DAY)}
             for r in rows
             if r["zone"] == "hot" and (now_ms - (r["last_accessed_at"] or now_ms)) > STALE_DAYS * DAY]
    out["problems"]["hot_stale"] = stale[:20]

    odd = [{"what": (r["what"] or "")[:30], "salience": r["salience"]}
           for r in rows if r["zone"] == "cold" and float(r["salience"] or 0) >= COLD_HIGH]
    out["problems"]["cold_high_salience"] = odd[:20]

    buckets = {}
    for p in con.execute("SELECT category, facet, value, confidence FROM user_profile WHERE status='active'"):
        buckets.setdefault((p["category"], p["facet"]), []).append(p)
    conflicts = []
    for (cat, facet), items in buckets.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                va = (items[i]["value"] or "").strip()
                vb = (items[j]["value"] or "").strip()
                if va and vb and va not in vb and vb not in va:
                    conflicts.append({"category": cat, "facet": facet, "a": va, "b": vb,
                                      "conf_a": items[i]["confidence"], "conf_b": items[j]["confidence"]})
    out["problems"]["profile_conflict"] = conflicts[:20]
    con.close()
    out["counts"] = {k: len(v) for k, v in out["problems"].items()}
    out["ok"] = sum(out["counts"].values()) == 0
    return out
