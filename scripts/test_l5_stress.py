"""L5 压力测试：并发写入、大数据检索、长时维护、故障注入。"""
from __future__ import annotations

import sys
import threading
import time

sys.path.insert(0, ".")

from app import db
from app.memory import maintenance, retrieve, store

conn = db.get_conn()
for t in ("messages", "messages_fts", "sessions", "message_seq", "episodes"):
    try:
        conn.execute(f"DELETE FROM {t}")
    except Exception:
        pass
conn.commit()

results = []


def check(name, passed, note=""):
    results.append(passed)
    print(f"  {'✅' if passed else '❌'} {name}{(' — ' + note) if note else ''}")


print("=== L5-1 并发写入（20 线程 × 50 条 = 1000 条）===")
sid = "t-l5"
store.create_session(sid)
errors = []


def worker(wid):
    try:
        for i in range(50):
            store.save_message(sid, "user", f"并发消息{wid}-{i}", client_msg_id=f"c{wid}-{i}")
    except Exception as e:
        errors.append(str(e))


threads = [threading.Thread(target=worker, args=(w,)) for w in range(20)]
t0 = time.time()
for t in threads:
    t.start()
for t in threads:
    t.join()
elapsed = time.time() - t0
n = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=?", (sid,)).fetchone()["c"]
seqs = [r["seq"] for r in conn.execute("SELECT seq FROM messages WHERE session_id=?", (sid,)).fetchall()]
dup = len(seqs) - len(set(seqs))
check("L5-1 并发写入", n == 1000 and dup == 0 and not errors,
      f"写入 {n} 条/seq重复 {dup}/异常 {len(errors)}/耗时 {elapsed:.1f}s")

print("\n=== L5-2 大数据检索（1000 条消息）===")
t0 = time.time()
hits = retrieve.fts_search(sid, "并发消息5")
elapsed = (time.time() - t0) * 1000
check("L5-2 大数据检索", len(hits) >= 1 and elapsed < 200, f"命中 {len(hits)} 条/耗时 {elapsed:.0f}ms")

print("\n=== L5-3 长时维护（模拟 30 次衰减）===")
# 建 100 条 episode
import uuid
for i in range(100):
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, salience, status, zone, extraction_strength, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (uuid.uuid4().hex, sid, f"记忆{i}", 0.5, "active", "hot", 1.0, int(time.time() * 1000)),
    )
conn.commit()
for i in range(30):
    maintenance.decay_and_archive()
n_cold = conn.execute("SELECT COUNT(*) c FROM episodes WHERE zone='cold'").fetchone()["c"]
n_hot = conn.execute("SELECT COUNT(*) c FROM episodes WHERE zone='hot'").fetchone()["c"]
check("L5-3 长时维护", n_cold > 0 and n_cold + n_hot == 100, f"30 次衰减后冷区 {n_cold}/热区 {n_hot}（不丢，只降级）")

print("\n=== L5-4 故障注入（LLM 超时降级，已测 B-3，这里复跑）===")
from app.llm import client as llm_client
import httpx
_orig = httpx.post


def _fail(*a, **k):
    raise TimeoutError("mock timeout")


httpx.post = _fail
try:
    fallback = llm_client.chat([{"role": "user", "content": "故障注入"}])
    degraded = "失败" in fallback or "兜底" in fallback
finally:
    httpx.post = _orig
check("L5-4 故障注入", degraded, "LLM 超时降级不抛异常")

print("\n=== 汇总 ===")
print(f"通过 {sum(results)}/{len(results)} 项")
