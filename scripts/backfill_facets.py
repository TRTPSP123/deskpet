# -*- coding: utf-8 -*-
"""把历史事件补上 facets（谁 / 哪一边 / 什么时候 / 什么状态 / 什么性质）。

为什么补：新事件写入时已经算好并落库（episodes.facets），
但 2026-11-21 之前的老行还是空的，每次检索都要现算一遍词表。
这是一次性的回填，只动派生层（episodes），不碰底本 messages。

用法：
    python scripts/backfill_facets.py --db <库路径>            # 干跑，只统计
    python scripts/backfill_facets.py --db <库路径> --apply    # 真写
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.memory import ladder  # noqa: E402


def open_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="deskpet.db 路径")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认干跑）")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    args = ap.parse_args()

    p = Path(args.db)
    if not p.exists():
        print(f"库不存在：{p}")
        return 2

    conn = open_db(str(p))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(episodes)")]
        if "facets" not in cols:
            print("这个库的 episodes 还没有 facets 列，先启动一次新版本程序让它迁移。")
            return 2

        rows = conn.execute(
            "SELECT id, what, result, tag FROM episodes "
            "WHERE status='active' AND (facets IS NULL OR facets='') "
            "ORDER BY when_time DESC"
        ).fetchall()
        if args.limit:
            rows = rows[: args.limit]

        print(f"待回填：{len(rows)} 条")
        if not rows:
            return 0

        filled, empty, samples = 0, 0, []
        for r in rows:
            text = " ".join(x for x in (r["what"] or "", r["result"] or "") if x)
            f = ladder.facets_of(text)
            if not f:
                empty += 1
                continue
            if len(samples) < 5:
                samples.append((r["what"][:24], f))
            if args.apply:
                conn.execute(
                    "UPDATE episodes SET facets=? WHERE id=?",
                    (json.dumps(f, ensure_ascii=False), r["id"]),
                )
            filled += 1

        if args.apply:
            conn.commit()

        print(f"算出 facets：{filled} 条；没有可判的：{empty} 条")
        for what, f in samples:
            print(f"  · {what} → {json.dumps(f, ensure_ascii=False)}")
        if not args.apply:
            print("（干跑，没写库；加 --apply 才写）")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
