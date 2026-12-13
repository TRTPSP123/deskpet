"""B 栏四项脚本验证：表达多样性 / 多端并发 / LLM 失败闭环 / 闸门即时生效。"""
from __future__ import annotations

import difflib
import random
import sys
import time

sys.path.insert(0, ".")

from app import db
from app.memory import store

conn = db.get_conn()
results = []


def check(name, passed, note=""):
    results.append((name, passed))
    print(f"  {'✅' if passed else '❌'} {name}{(' — ' + note) if note else ''}")


def _reset():
    for t in ("messages", "messages_fts", "episodes", "sessions", "message_seq", "proactive_rules", "summaries"):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    conn.commit()


print("=== B-1 表达多样性：连续 10 次问候开头重复率 ===")
from app.llm import reply as reply_mod

_reset()
sid = "t-b1"
store.create_session(sid)
openings = []
for i in range(10):
    r = reply_mod.generate_reply(sid, "你好呀")
    openings.append(r["reply"][:15])
print("  10 次开头：")
for i, o in enumerate(openings, 1):
    print(f"    {i:2d}. {o}")
dup = len(openings) - len(set(openings))
similar = 0
for i in range(10):
    for j in range(i + 1, 10):
        if difflib.SequenceMatcher(None, openings[i], openings[j]).ratio() >= 0.8:
            similar += 1
print(f"  完全重复 {dup} 组，高相似(≥0.8) {similar} 组")
check("B-1 表达多样性", dup == 0 and similar <= 1, f"重复{dup}/高相似{similar}")

print("\n=== B-2 多端并发 seq 顺序 ===")
_reset()
sid = "t-b2"
store.create_session(sid)
base = int(time.time() * 1000)
msgs = []
# 跨端交错（A、B 各串行、client_ts 各自递增），模拟多端同时发但每端有序
for i in range(10):
    for cid in ["clientA", "clientB"]:
        msgs.append({"client_id": cid, "client_ts": base + i * 1000,
                     "client_msg_id": f"{cid}-{i}-{base}", "content": f"{cid}-{i}"})
for m in msgs:
    store.save_message(sid, "user", m["content"], client_msg_id=m["client_msg_id"],
                       client_id=m["client_id"], client_ts=m["client_ts"])
rows = conn.execute("SELECT seq, client_id, client_ts FROM messages WHERE session_id=? ORDER BY seq", (sid,)).fetchall()
seqs = [r["seq"] for r in rows]
dup_seq = len(seqs) - len(set(seqs))
order_ok = True
for cid in ["clientA", "clientB"]:
    sub = [r for r in rows if r["client_id"] == cid]
    ts = [r["client_ts"] for r in sub]
    if ts != sorted(ts):
        order_ok = False
        print(f"    {cid} 内 seq 顺序与 client_ts 不一致：{[r['client_ts'] for r in sub]}")
print(f"  写入 {len(rows)} 条，seq 重复 {dup_seq}，同端顺序 {'正确' if order_ok else '错误'}")
check("B-2 多端并发", len(rows) == 20 and dup_seq == 0 and order_ok,
      f"条数{len(rows)}/seq重复{dup_seq}/同端顺序{order_ok}")

print("\n=== B-3 LLM 失败闭环 ===")
_reset()
sid = "t-b3"
store.create_session(sid)
# 用户消息先落库
store.save_message(sid, "user", "测试失败闭环", client_msg_id="b3-1")
n_user = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user'", (sid,)).fetchone()["c"]
# mock LLM 抛超时，测 client.chat 降级
from app.llm import client as llm_client
import httpx
_orig_post = httpx.post
def _fake_post(*a, **k):
    raise TimeoutError("mock LLM timeout")
httpx.post = _fake_post
try:
    fallback = llm_client.chat([{"role": "user", "content": "测试失败闭环"}])
finally:
    httpx.post = _orig_post
degraded = "失败" in fallback or "兜底" in fallback
print(f"  用户消息落库 {n_user} 条；LLM 超时后降级回复：{fallback[:30]}…")
check("B-3 LLM 失败闭环", n_user == 1 and degraded, "落库+降级（失败不补发）")

# 重试队列：挂起不丢、兜底文本绝不落库（2026-11-19 重写）
from app.tasks import retry_queue as _rq
_rq.enqueue(sid, "测试失败闭环")
qsize = _rq.size()
_n_asst_before = conn.execute(
    "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='assistant'", (sid,)
).fetchone()["c"]
# 模拟模型仍挂：chat 返回本地兜底文本，_process 必须拒绝落库
_orig_chat = llm_client.chat
llm_client.chat = lambda msgs: "我在的，你刚说「x」，我记下啦。（大模型调用失败：TimeoutError）"
try:
    _ok_down = _rq._process({"session_id": sid, "content": "x", "retries": 0,
                             "created_at": 0, "next_at": 0})
finally:
    llm_client.chat = _orig_chat
_n_asst_after = conn.execute(
    "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='assistant'", (sid,)
).fetchone()["c"]
check("B-3b 失败挂起不丢", qsize >= 1, f"队列长度 {qsize}")
check("B-3c 断线兜底不落库", _ok_down is False and _n_asst_after == _n_asst_before,
      f"补发返回={_ok_down}，assistant {_n_asst_before}→{_n_asst_after}")

print("\n=== B-4 闸门关闭即时生效 + 零偷偷跑 ===")
from app.tasks import proactive

_reset()
# 关闭所有主动相关开关
for key in ("proactive_reunion", "proactive_greeting", "safety_followup"):
    conn.execute("UPDATE feature_toggles SET enabled=0 WHERE key=?", (key,))
conn.commit()
# 造一个 12h 无交互的 session，触发 idle
sid = "t-b4"
store.create_session(sid)
conn.execute("UPDATE sessions SET last_active_at=? WHERE id=?", (int(time.time()*1000)-13*3600*1000, sid))
conn.commit()
before = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid,)).fetchone()["c"]
proactive.check_and_fire()
after = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid,)).fetchone()["c"]
print(f"  开关全关后，触发 idle：主动消息 {before} → {after} 条（应 0）")
check("B-4 闸门即时生效", after == 0, f"关闭后仍发 {after - before} 条" if after > before else "零触发")
# 恢复开关
for key in ("proactive_reunion", "proactive_greeting", "safety_followup"):
    conn.execute("UPDATE feature_toggles SET enabled=1 WHERE key=?", (key,))
conn.commit()

print("\n=== 汇总 ===")
passed = sum(1 for _, p in results if p)
print(f"通过 {passed}/{len(results)} 项")
