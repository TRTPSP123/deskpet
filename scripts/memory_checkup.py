"""记忆体检：只读统计 + 可疑项清单（不写库）。

用法：
  python scripts/memory_checkup.py            # 读仓库开发库
  python scripts/memory_checkup.py --live     # 读装机库（%APPDATA%\\DeskPet\\data）
  python scripts/memory_checkup.py --live --json

查六件事：
  1) 体量：消息 / 事件（active/merged/deleted）/ 画像 / 日记
  2) 近似重复（2-gram 包含度 ≥0.72 的 active 事件对）
  3) 空内容或显著度异常（what 为空、salience 不在 0.2–1.0）
  4) 热区久未访问（zone=hot 且 last_accessed_at 早于 180 天）
  5) 冷区却有高显著度（zone=cold 且 salience ≥0.8，可能是被误归档）
  6) 画像冲突（同 category+facet 存在两个 active 值且互不包含）
"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DAY = 24 * 3600 * 1000


def _live_db() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "DeskPet" / "data" / "deskpet.db"


def _dev_db() -> Path:
    return ROOT / "data" / "deskpet.db"


def _grams(s: str, n=2):
    s = "".join(ch for ch in (s or "") if ch.strip())
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def _similar(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / min(len(ga), len(gb))


def checkup(db_path: Path, now_ms: int) -> dict:
    # 只读打开：既不改文件，也不因 -wal 未 checkpoint 而报错
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {"db": str(db_path), "size_mb": round(db_path.stat().st_size / 1048576, 2), "problems": {}}

    out["messages"] = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    out["episodes"] = {r["status"]: r["n"] for r in con.execute(
        "SELECT status, COUNT(*) n FROM episodes GROUP BY status")}
    out["profile"] = con.execute(
        "SELECT COUNT(*) FROM user_profile WHERE status='active'").fetchone()[0]
    out["diary"] = con.execute("SELECT COUNT(*) FROM diaries").fetchone()[0]

    rows = list(con.execute(
        "SELECT rowid AS rid, what, salience, zone, last_accessed_at, tag, status "
        "FROM episodes WHERE status='active'"))

    # 2) 近似重复
    dup = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            s = _similar(rows[i]["what"], rows[j]["what"])
            if s >= 0.72:
                dup.append({"a": rows[i]["what"][:30], "b": rows[j]["what"][:30], "sim": round(s, 2)})
    out["problems"]["near_duplicate"] = dup[:20]

    # 3) 空内容 / 显著度异常
    bad = [{"rid": r["rid"], "what": (r["what"] or "")[:30], "salience": r["salience"]}
           for r in rows
           if not (r["what"] or "").strip() or not (0.2 <= float(r["salience"] or 0) <= 1.0)]
    out["problems"]["bad_item"] = bad[:20]

    # 4) 热区久未访问
    stale = [{"what": (r["what"] or "")[:30], "days": int((now_ms - (r["last_accessed_at"] or now_ms)) / DAY)}
             for r in rows if r["zone"] == "hot" and (now_ms - (r["last_accessed_at"] or now_ms)) > 180 * DAY]
    out["problems"]["hot_stale"] = stale[:20]

    # 5) 冷区高显著度
    odd = [{"what": (r["what"] or "")[:30], "salience": r["salience"]}
           for r in rows if r["zone"] == "cold" and float(r["salience"] or 0) >= 0.8]
    out["problems"]["cold_high_salience"] = odd[:20]

    # 6) 画像冲突（同 category+facet 两个 active 值、互不包含）
    prof = list(con.execute(
        "SELECT category, facet, value, confidence FROM user_profile WHERE status='active'"))
    buckets = {}
    for p in prof:
        buckets.setdefault((p["category"], p["facet"]), []).append(p)
    conflicts = []
    for (_c, _f), items in buckets.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                va, vb = (items[i]["value"] or "").strip(), (items[j]["value"] or "").strip()
                if va and vb and va not in vb and vb not in va:
                    conflicts.append({"category": _c, "facet": _f, "a": va, "b": vb,
                                      "conf_a": items[i]["confidence"], "conf_b": items[j]["confidence"]})
    out["problems"]["profile_conflict"] = conflicts[:20]
    con.close()
    out["counts"] = {k: len(v) for k, v in out["problems"].items()}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="读装机库而不是开发库")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--now", type=int, default=0, help="模拟当前时间（ms），测试用")
    a = ap.parse_args()
    db = _live_db() if a.live else _dev_db()
    if not db.exists():
        print(f"没有这个库：{db}")
        return 1
    import time
    res = checkup(db, a.now or int(time.time() * 1000))
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"库：{res['db']}  {res['size_mb']} MB")
        print(f"消息 {res['messages']} 条 · 事件 {res['episodes']} · 画像 {res['profile']} 条 · 日记 {res['diary']} 篇")
        print("可疑项：", res["counts"])
        for k, items in res["problems"].items():
            for it in items[:5]:
                print(f"  [{k}] {it}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
