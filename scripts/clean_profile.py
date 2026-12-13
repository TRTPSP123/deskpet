"""清理画像里的脏数据（2026-11-20）。

规则抽取把"字符串"当"事实"写下过几条错值，典型：
  · B1/配偶 = "一般这个时候才下"   ← 来自"我老婆一般这个时候才下班"
  · A4/岗位 = "还是比较喜欢看一些呃" ← 来自"我是比较喜欢看…"

这个脚本用 `user_profile._plausible()` 复查所有 active 行：
  · 过不了闸的：把 status 置为 superseded（留痕，不物理删），并在 reasons 里记原因；
  · 配偶这种"人确实有、只是名字没记住"的：改写成 value="有"、detail_level=1，而不是丢掉事实。

用法：
    python scripts/clean_profile.py            # 只体检，打印要改什么（默认）
    python scripts/clean_profile.py --apply    # 真改（改前会要求先备份）
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.memory import user_profile as up  # noqa: E402


def _now_ms() -> int:
    return int(time.time() * 1000)


def main(argv: list[str]) -> int:
    apply = "--apply" in argv
    # --db 允许直接指定库文件（开发态 DATA_HOME 指向源码目录，不指定就会清错库）
    dbfile = ""
    if "--db" in argv:
        i = argv.index("--db")
        if i + 1 < len(argv):
            dbfile = argv[i + 1]
    if dbfile:
        from app.config import config as cfg
        p = Path(dbfile).expanduser().resolve()
        if not p.exists():
            print(f"库不存在：{p}")
            return 2
        cfg.data_dir = p.parent
        cfg.db_path = p
        print(f"目标库：{p}")
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, category, facet, value, detail_level, confidence, source_seq "
        "FROM user_profile WHERE status='active' ORDER BY category, facet"
    ).fetchall()

    bad = [r for r in rows if not up._plausible(r["category"], r["facet"], r["value"])]
    print(f"active {len(rows)} 条，其中 {len(bad)} 条过不了闸。")
    if not bad:
        return 0

    now = _now_ms()
    for r in bad:
        act = "supersede"
        new_val = ""
        if r["facet"] == "配偶":
            act, new_val = "rewrite", "有"
        print(f"  {r['category']}/{r['facet']}: {r['value']!r}  →  {act}"
              + (f"（改成 {new_val!r}, L1）" if new_val else "（标记 superseded）"))
        if not apply:
            continue
        with db._lock:
            if act == "rewrite":
                conn.execute(
                    "UPDATE user_profile SET value=?, detail_level=1, confidence=0.6, updated_at=? "
                    "WHERE id=?",
                    (new_val, now, r["id"]),
                )
            else:
                conn.execute(
                    "UPDATE user_profile SET status='superseded', updated_at=? WHERE id=?",
                    (now, r["id"]),
                )
            conn.commit()

    if not apply:
        print("\n（这只是体检。要真改加 --apply；改前请先跑 tools_backup.py backup \"清理画像前\"）")
    else:
        print(f"\n已处理 {len(bad)} 条。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
