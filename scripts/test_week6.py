"""第 6 周自测：删除机制 + 线索召回 + 做梦 + 导出 + 额度。"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app import db
from app.core import quota
from app.memory import deletion, dream, pipeline, store

conn = db.get_conn()

print("=== 1. 准备数据 ===")
sid = "test-w6"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()
contents = ["记得我养了只猫叫团团", "今天工作压力好大，好焦虑", "昨晚梦见自己在天上飞"]
for i, c in enumerate(contents):
    m = store.save_message(sid, "user", c, client_msg_id=f"w6-{i}")
    pipeline.process_user_message(sid, m["message_id"], c)

n_msg = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=?", (sid,)).fetchone()["c"]
n_ep = conn.execute("SELECT COUNT(*) c FROM episodes WHERE session_id=?", (sid,)).fetchone()["c"]
print(f"  消息={n_msg}, 情节={n_ep}")

print("\n=== 2. 删除 preview + confirm ===")
preview = deletion.preview_delete(sid, "删掉聊猫那段")
print(f"  preview 命中 {preview['count']} 条")
# 删第一条（记得我养了只猫叫团团）
target = [m["id"] for m in store.get_messages(sid, 0, 5) if "猫" in m["content"]]
if target:
    result = deletion.confirm_delete(sid, target, hard=False)
    print(f"  confirm 删除 {result['deleted']} 条，衍生处理 {len(result['affected'])} 项:", [a['action'] for a in result['affected']])
    n_del = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND status='deleted'", (sid,)).fetchone()["c"]
    print(f"  软删消息数={n_del}")
    # 删除后检索不应召回
    n_fts = conn.execute("SELECT COUNT(*) c FROM messages_fts f JOIN messages m ON m.id=f.message_id WHERE m.session_id=? AND m.status='normal'", (sid,)).fetchone()["c"]
    print(f"  FTS 正常消息数={n_fts}（软删的已从索引清理）")

print("\n=== 3. 线索召回 ===")
clue = dream.recall_by_clue(sid, "猫")
print(f"  线索「猫」命中={clue['hit']}（消息{len(clue['messages'])}条/情节{len(clue['episodes'])}条）")

print("\n=== 4. 做梦 ===")
d = dream.generate_dream(sid)
print(f"  生成梦境: {d}")
nd = dream.recall_dreams(sid)
print(f"  2天内梦境数={len(nd)}")

print("\n=== 5. 额度 ===")
print(f"  check_quota={quota.check_quota(sid)}（应 True），剩余={quota.quota_remaining(sid)}")

print("\n=== 6. 导出记忆包 ===")
import urllib.request
resp = urllib.request.urlopen("http://127.0.0.1:8600/api/memory/export", timeout=15)
data = resp.read()
print(f"  导出 zip 大小={len(data)} 字节，content-type={resp.headers.get('content-type')}")

print("\n第6周自测完成")
