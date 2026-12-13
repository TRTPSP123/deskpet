"""清理开发/测试留下的数据（2026-11-21 加，任务 #87）。

背景：我们跑集成验证时，脚本会往**真库**里写测试消息、测试会话、测试事件。
这些数据会污染统计（比如 11-19 那次 5,799 条主动消息里一半是测试造的）。
这个脚本按前缀识别、批量清掉，默认干跑。

    python scripts/purge_test_data.py            # 只看会删什么
    python scripts/purge_test_data.py --apply    # 真删（先自动快照）

识别的会话前缀：t- / ep- / stress- / joint- / e2e- / e3e- / e4e- / fc- / sym- / probe-
以及 client_msg_id 前缀：e2e- / e3e- / e4e- / stress- / joint- / sym- / ep-test-
"""
from __future__ import annotations

import datetime
import os
import shutil
import sqlite3
import sys
from pathlib import Path

SID_PREFIXES = ("t-", "ep-", "ep3-", "ep4-", "ep5-", "ep6-", "stress-", "joint-",
                "e2e-", "e3e-", "e4e-", "fc-", "sym-", "probe-")
MID_PREFIXES = ("e2e-", "e3e-", "e4e-", "stress-", "joint-", "sym-", "ep-test-")


def live_db() -> Path:
    base = Path(os.environ.get("APPDATA", "")) / "DeskPet" / "data"
    p = base / "deskpet.db"
    if not p.exists():
        print("✗ 找不到装机库", p)
        sys.exit(1)
    return p


def main() -> None:
    db = live_db()
    apply = "--apply" in sys.argv
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    sids = [r["id"] for r in c.execute("SELECT id FROM sessions")
            if any(r["id"].startswith(p) for p in SID_PREFIXES)]
    mids = []
    for r in c.execute("SELECT id, client_msg_id FROM messages"):
        cid = (r["client_msg_id"] or "")
        if any(cid.startswith(p) for p in MID_PREFIXES):
            mids.append(r["id"])
    n_by_sid = 0
    for sid in sids:
        n_by_sid += c.execute("SELECT COUNT(*) FROM messages WHERE session_id=?", (sid,)).fetchone()[0]
    print(f"测试会话 {len(sids)} 个（含消息 {n_by_sid} 条）")
    print(f"按 client_msg_id 命中 {len(mids)} 条")
    if not apply:
        print("（干跑；加 --apply 才写）")
        return
    bak = Path(r"F:\deepseek哈尼斯  桌宠开发\备份") / f"pre-purge-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    bak.mkdir(parents=True, exist_ok=True)
    for f in db.parent.glob("deskpet.db*"):
        shutil.copy2(f, bak / f.name)
    print("快照:", bak)
    for sid in sids:
        for r in c.execute("SELECT id FROM messages WHERE session_id=?", (sid,)):
            c.execute("DELETE FROM messages_fts WHERE message_id=?", (r["id"],))
            c.execute("DELETE FROM messages WHERE id=?", (r["id"],))
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))
    for mid in mids:
        c.execute("DELETE FROM messages_fts WHERE message_id=?", (mid,))
        c.execute("DELETE FROM messages WHERE id=?", (mid,))
    c.commit()
    print("剩余消息:", c.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
          "| 剩余会话:", c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
    c.close()


if __name__ == "__main__":
    main()
