"""#66 显著度衰减（夜间，默认干跑）。

为什么要有：记下来的事有轻重，但轻的事放久了不代表它变轻，而是"不再被提起"。
这个脚本按「多久没被想起」缓慢下调 salience，跌破 0.30 的交给
`maintenance.decay_and_archive()` 的老规矩进冷区（这里只降分、不搬区）。

    0-30 天：不动
    31-90 天：每次 -0.02
    90 天以上：每次 -0.05
    下限 0.20（不降到 0：再冷的事也留着，只是不主动提）

    python scripts/decay_salience.py              # 只看会改哪些
    python scripts/decay_salience.py --apply      # 真写（先快照）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402

DAY = 24 * 3600 * 1000
FLOOR = 0.20


def _delta(age_days: int) -> float:
    if age_days <= 30:
        return 0.0
    if age_days <= 90:
        return -0.02
    return -0.05


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    conn = db.get_conn()
    now = conn.execute("SELECT CAST(strftime('%s','now') AS INTEGER) * 1000 AS t").fetchone()["t"]
    rows = conn.execute(
        "SELECT id, what, salience, when_time FROM episodes WHERE status='active'"
    ).fetchall()

    planned = []
    for r in rows:
        age = int((now - (r["when_time"] or now)) / DAY)
        d = _delta(age)
        if d == 0:
            continue
        new = max(FLOOR, round((r["salience"] or 0.5) + d, 3))
        if new >= (r["salience"] or 0.5):
            continue
        planned.append((r["id"], r["what"], r["salience"], new, age))

    print(f"active 事件 {len(rows)} 条，计划调整 {len(planned)} 条")
    for _id, what, old, new, age in planned[:10]:
        print(f"  {age:>4} 天  {old:.2f} → {new:.2f}   {str(what)[:34]}")
    if not planned:
        return 0
    if not args.apply:
        print("\n干跑。加 --apply 才写（会先快照）。")
        return 0

    from app.core import backup

    print("\n快照：", backup.snapshot_data("decay"))
    for _id, _what, _old, new, _age in planned:
        conn.execute("UPDATE episodes SET salience=? WHERE id=?", (new, _id))
    conn.commit()
    print(f"已调整 {len(planned)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
