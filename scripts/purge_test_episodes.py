# -*- coding: utf-8 -*-
"""清理 episodes 里的测试残留（软删：status='deleted'，可一键撤回）。

判据（三选一即算残留）：
  1. 所在会话是压测会话 session_id='t-l5'（1002 条消息、100 条 what='记忆N'）
  2. what 形如 '记忆N'
  3. what 是一句"你还记得吗"的探针问句（不是事件，是当年测召回时留下的）

不做物理删除：只把 status 改成 'deleted'，并写 deletion_audit。
撤回：--rollback <快照json>

用法：
  python scripts/purge_test_episodes.py                 # 只打印，不改
  python scripts/purge_test_episodes.py --apply         # 执行软删
  python scripts/purge_test_episodes.py --rollback 备份/episodes-purge-xxx.json --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import uuid
from pathlib import Path

DEFAULT_DB = Path.home() / "AppData" / "Roaming" / "DeskPet" / "data" / "deskpet.db"
TEST_SESSION = "t-l5"
PROBE_PAT = re.compile(r"(记得|还记得|忘了|忘记).{0,12}(吗|吧|么|嘛)|^记得|还记得|你还记得")
MEMORY_N = re.compile(r"^记忆\d+$")


def classify(row) -> str | None:
    _id, what, sid = row["id"], row["what"] or "", row["session_id"]
    if sid == TEST_SESSION:
        return "压测会话 t-l5"
    if MEMORY_N.match(what):
        return "what=记忆N"
    if PROBE_PAT.search(what):
        return "探针问句"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default="")
    ap.add_argument("--out-dir", default=str(Path(__file__).resolve().parent.parent / "备份"))
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        print(f"[!] 库不存在: {db}")
        return 2

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row

    # ── 撤回模式 ──
    if args.rollback:
        snap = json.loads(Path(args.rollback).read_text(encoding="utf-8"))
        ids = snap["ids"]
        print(f"撤回 {len(ids)} 条 → status='active'")
        if not args.apply:
            print("（干跑，没改；加 --apply 才写）")
            return 0
        now = int(time.time() * 1000)
        conn.executemany(
            "UPDATE episodes SET status='active', version=? WHERE id=?",
            [(f"undo-{now}", i) for i in ids],
        )
        conn.commit()
        print("已撤回。active 总数:", conn.execute(
            "select count(*) from episodes where status='active'").fetchone()[0])
        return 0

    rows = conn.execute(
        "select id, what, tag, when_time, zone, session_id from episodes where status='active'"
    ).fetchall()

    hit, keep = [], []
    for r in rows:
        why = classify(r)
        (hit if why else keep).append((r, why))

    print(f"active 共 {len(rows)} 条：判为残留 {len(hit)} 条，保留 {len(keep)} 条\n")
    print("== 将软删（前 15 条）==")
    for r, why in hit[:15]:
        print(f"  [{why}] {r['what'][:34]!r} | {r['session_id']}")
    print("\n== 保留（全部）==")
    for r, _ in keep:
        ts = r["when_time"]
        print(f"  {r['tag'] or '-':4s} {r['what'][:38]!r} | {(r['zone'] or '')} | {ts}")

    if not args.apply:
        print("\n（干跑，未修改；加 --apply 执行软删）")
        return 0

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap_path = out_dir / f"episodes-purge-{stamp}.json"
    ids = [r["id"] for r, _ in hit]
    snap_path.write_text(
        json.dumps({"created_at": stamp, "db": str(db), "ids": ids,
                    "items": [{"id": r["id"], "what": r["what"], "why": w} for r, w in hit]},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    now = int(time.time() * 1000)
    conn.executemany(
        "UPDATE episodes SET status='deleted', version=? WHERE id=?",
        [(f"purge-{now}", i) for i in ids],
    )
    conn.execute(
        "INSERT INTO deletion_audit (id, target_type, target_ids, mode, affected_memories, rebuilt, confirmed_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), "episode", json.dumps(ids, ensure_ascii=False), "soft",
         len(ids), "none", "purge_test_episodes.py", now),
    )
    conn.commit()

    left = conn.execute("select count(*) from episodes where status='active'").fetchone()[0]
    print(f"\n已软删 {len(ids)} 条 → active 剩 {left} 条")
    print(f"快照: {snap_path}")
    print(f"撤回: python scripts/purge_test_episodes.py --rollback \"{snap_path}\" --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
