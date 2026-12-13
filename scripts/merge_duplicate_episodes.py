"""#65 重复事件合并工具（默认干跑）。

为什么需要：同一个"事"可能被不同的话各抽出一条（"我妈住院了" / "我妈住院做了个手术"），
星图上就变成两个点、日记里重复提。这里按"字面高度相似"把重复的挑出来。

相似度用 2-gram Jaccard，不做语义（没有向量检索，硬做会误合并）。
合并规则：同组里留 **salience 最高** 的那条（一样高就留最早的），其余软删。

    python scripts/merge_duplicate_episodes.py            # 只看
    python scripts/merge_duplicate_episodes.py --apply     # 真删（先快照）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402

THRESHOLD = 0.72   # 包含度；标点先去掉，短句被长句吃掉才算重复


def _grams(text: str) -> set[str]:
    """只留字母数字和汉字，标点/空格一律去掉再切 2-gram。

    不去标点的话，「养了只猫叫豆豆」和「养了只猫，叫豆豆」会因为一个逗号
    差出 0.17，明明说的是同一件事却合不起来。
    """
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _sim(a: str, b: str) -> float:
    """包含度（不是 Jaccard）。

    为什么：一件事常被说成「我妈住院了」和「我妈住院做了个手术」——
    短的那句完全被长的那句包含，但 Jaccard 只有 0.33，永远合不起来。
    包含度 = 交集 / 较短那侧，短句被长句吃掉时就是 1.0，正合适。
    """
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    return inter / min(len(ga), len(gb))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真删（会先快照）")
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    args = ap.parse_args()

    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, what, salience, when_time, tag FROM episodes "
        "WHERE status='active' ORDER BY when_time ASC"
    ).fetchall()
    items = [dict(r) for r in rows]
    print(f"active 事件 {len(items)} 条")

    used: set[int] = set()
    groups: list[list[dict]] = []
    for i, a in enumerate(items):
        if i in used:
            continue
        group = [a]
        for j in range(i + 1, len(items)):
            if j in used:
                continue
            if _sim(a["what"], items[j]["what"]) >= args.threshold:
                group.append(items[j])
                used.add(j)
        if len(group) > 1:
            groups.append(group)

    if not groups:
        print("没有发现重复（阈值 %.2f，包含度）" % args.threshold)
        return 0

    print(f"发现 {len(groups)} 组重复：")
    victim_ids: list[str] = []
    for group in groups:
        keeper = max(group, key=lambda r: (r["salience"] or 0, -int(r["when_time"] or 0)))
        print(f"\n  留：{keeper['what'][:40]}   sal={keeper['salience']}")
        for r in group:
            if r["id"] == keeper["id"]:
                continue
            print(f"  删：{r['what'][:40]}   sal={r['salience']}")
            victim_ids.append(r["id"])

    if not args.apply:
        print(f"\n干跑：将软删 {len(victim_ids)} 条。加 --apply 才真删。")
        return 0

    from app.core import backup

    snap = backup.snapshot_data("merge-episodes")
    print("\n快照：", snap)
    for vid in victim_ids:
        conn.execute("UPDATE episodes SET status='deleted' WHERE id=?", (vid,))
    conn.commit()
    left = conn.execute("SELECT COUNT(*) AS n FROM episodes WHERE status='active'").fetchone()["n"]
    print(f"已软删 {len(victim_ids)} 条；剩 active {left} 条")
    Path("merge-log.json").write_text(json.dumps(victim_ids, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
