"""记忆体检（包内实现）。

为什么要放进包里：`scripts/` 不会被打进安装包，接口里 import 脚本在装机版会 500
（`import_history` 已经踩过一次）。所以逻辑放在 `app/memory/`，`scripts/memory_checkup.py`
只做命令行薄壳。

只读：一律 `mode=ro` 打开，不写库、不改 zone。
"""
import math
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


def _as_text(v) -> str:
    return "" if v is None else str(v)


def _parse_float(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _parse_ts(v):
    """时间戳只接受有限的数字/数字字符串；布尔、空值、坏文本返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str) and not v.strip():
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(f):
        return None
    return int(f)


def _grams(s: str, n: int = 2):
    s = "".join(ch for ch in _as_text(s) if ch.strip())
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def similar(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def _checkup_impl(con: sqlite3.Connection, db_path: Path, now_ms: int) -> dict:
    out = {"db": str(db_path), "size_mb": round(db_path.stat().st_size / 1048576, 2),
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
                dup.append({"a": _as_text(rows[i]["what"])[:30], "b": _as_text(rows[j]["what"])[:30],
                            "sim": round(s, 2)})
    out["problems"]["near_duplicate"] = dup[:20]

    bad = []
    odd = []
    stale = []
    for r in rows:
        what = _as_text(r["what"])
        sal_raw = r["salience"]
        sal = _parse_float(sal_raw)
        sal_val = 0.0 if sal is None else sal
        sal_ok = bool(what.strip()) and (LOW_SAL <= sal_val <= HIGH_SAL)
        ts_raw = r["last_accessed_at"]
        ts = _parse_ts(ts_raw)
        ts_missing = ts_raw is None or (isinstance(ts_raw, str) and not ts_raw.strip())
        ts_bad = (not ts_missing) and ts is None
        if not sal_ok or ts_bad:
            bad.append({"rid": r["rid"], "what": what[:30], "salience": sal_raw})
        if r["zone"] == "hot" and ts is not None and ts > 0:
            age = now_ms - ts
            if age > STALE_DAYS * DAY:
                stale.append({"what": what[:30], "days": int(age / DAY)})
        if r["zone"] == "cold" and sal is not None and sal >= COLD_HIGH:
            odd.append({"what": what[:30], "salience": sal_raw})
    out["problems"]["bad_item"] = bad[:20]
    out["problems"]["hot_stale"] = stale[:20]
    out["problems"]["cold_high_salience"] = odd[:20]

    buckets = {}
    for p in con.execute("SELECT category, facet, value, confidence FROM user_profile WHERE status='active'"):
        buckets.setdefault((p["category"], p["facet"]), []).append(p)
    conflicts = []
    for (cat, facet), items in buckets.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                va = _as_text(items[i]["value"]).strip()
                vb = _as_text(items[j]["value"]).strip()
                if va and vb and va not in vb and vb not in va:
                    conflicts.append({"category": cat, "facet": facet, "a": va, "b": vb,
                                      "conf_a": items[i]["confidence"], "conf_b": items[j]["confidence"]})
    out["problems"]["profile_conflict"] = conflicts[:20]
    out["counts"] = {k: len(v) for k, v in out["problems"].items()}
    out["ok"] = sum(out["counts"].values()) == 0
    return out


def checkup(db_path: Path, now_ms: int = 0) -> dict:
    if now_ms is None:
        now = int(time.time() * 1000)
    else:
        try:
            now = int(now_ms)
        except (TypeError, ValueError, OverflowError):
            now = int(time.time() * 1000)
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(str(db_path))
    uri = p.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        return _checkup_impl(con, p, now)
    finally:
        con.close()