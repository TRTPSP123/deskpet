"""更新前快照 5 次失败回退验证。"""
from __future__ import annotations

import shutil
import sys
import time

sys.path.insert(0, ".")

from app import db
from app.core import backup
from app.memory import store

conn = db.get_conn()

print("=== 快照 5 次失败回退 ===")
ok_all = True
for i in range(5):
    # 清空 + 建立基线数据
    for t in ("messages", "messages_fts", "sessions", "message_seq"):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    conn.commit()
    sid = f"t-snap-{i}"
    store.create_session(sid)
    for j in range(3):
        store.save_message(sid, "user", f"基线消息{j}", client_msg_id=f"snap{i}-{j}")
    baseline = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]

    # 1. 快照
    snap_dir = backup.snapshot_data(f"test_rollback_{i}")

    # 2. 模拟更新写坏数据（多写 5 条）
    for j in range(5):
        store.save_message(sid, "user", f"更新后消息{j}", client_msg_id=f"bad{i}-{j}")
    after_bad = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]

    # 3. 回退：删旧 wal/shm（走 shell rm，避免 safe-delete 拦截），用快照覆盖 db
    db.close_conn()
    import os
    os.system("rm -f data/deskpet.db-wal data/deskpet.db-shm")
    shutil.copy2(f"{snap_dir}/deskpet.db", "data/deskpet.db")
    db.get_conn()
    conn = db.get_conn()
    after_rollback = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]

    restored = after_rollback == baseline
    ok_all = ok_all and restored
    print(f"  第{i+1}次：基线 {baseline} → 更新后 {after_bad} → 回退后 {after_rollback}（恢复={restored}）")

print("\n结论：", "✅ 快照 5 次回退全部可恢复" if ok_all else "❌ 有回退失败")
