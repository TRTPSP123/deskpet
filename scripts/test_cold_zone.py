"""冷区池全链路验收：写入→衰减→入冷区→给线索→重新激活→回热区。"""
from __future__ import annotations

import sys
import time
import uuid

sys.path.insert(0, ".")

from app import db
from app.memory import maintenance, retrieve, store
from app.memory.dream import recall_by_clue

conn = db.get_conn()
for t in ("episodes", "messages", "sessions", "messages_fts"):
    try:
        conn.execute(f"DELETE FROM {t}")
    except Exception:
        pass
conn.commit()

sid = "test-cold-zone"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()

# 1. 写 10 条 episode（直接 INSERT，精确控制）
ep_ids = []
for i in range(10):
    eid = uuid.uuid4().hex
    ep_ids.append(eid)
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, source_ids, salience, status, zone, extraction_strength, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (eid, sid, f"测试记忆{i}", f"msg-{i}", 0.5, "active", "hot", 1.0, int(time.time() * 1000)),
    )
conn.commit()
n_hot = conn.execute("SELECT COUNT(*) c FROM episodes WHERE zone='hot'").fetchone()["c"]
print(f"1. 写入 10 条，热区={n_hot}（应 10）")

# 2. 手动把前 3 条强度降到 0.2
for eid in ep_ids[:3]:
    conn.execute("UPDATE episodes SET extraction_strength=0.2 WHERE id=?", (eid,))
conn.commit()

# 3. 跑维护 → 这 3 条 zone='cold'
r = maintenance.decay_and_archive()
n_cold = conn.execute("SELECT COUNT(*) c FROM episodes WHERE zone='cold'").fetchone()["c"]
print(f"3. 维护后冷区={n_cold}（应 3），维护结果={r}")

# 4. 常规检索 → 冷区的那条不参与召回（零命中）
res = retrieve.recall_episodes(sid, "测试记忆0", top=20)
hit0 = any(x["id"] == ep_ids[0] for x in res)
print(f"4. 常规检索「测试记忆0」命中={hit0}（应 False，冷区不参与常规召回）")

# 5. 给线索 → 命中（查 hot+cold）
clue = recall_by_clue(sid, "记忆0")
hit_clue = any(x["id"] == ep_ids[0] for x in clue["episodes"])
print(f"5. 线索召回「记忆0」命中={hit_clue}（应 True）")

# 6. 命中后 strength=1.0、zone='hot'
row = conn.execute("SELECT extraction_strength, zone FROM episodes WHERE id=?", (ep_ids[0],)).fetchone()
print(f"6. 命中后 strength={row['extraction_strength']}（应1.0）、zone={row['zone']}（应hot）")

# 7. 再常规检索 → 命中（已回热区）
res2 = retrieve.recall_episodes(sid, "测试记忆0", top=20)
hit2 = any(x["id"] == ep_ids[0] for x in res2)
print(f"7. 再常规检索命中={hit2}（应 True）")

ok = (
    n_hot == 10
    and n_cold == 3
    and not hit0
    and hit_clue
    and row["extraction_strength"] == 1.0
    and row["zone"] == "hot"
    and hit2
)
print("\n冷区池全链路验收：", "✅ 通过" if ok else "❌ 失败")
