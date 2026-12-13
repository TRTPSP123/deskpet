"""第 3 周自测：记忆抽取 + 检索 + 上下文组装 + 冲突消解 + 版本纠错。"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app.memory import entity, episode, lexicon, pipeline, retrieve, store, summarize, version
from app.persona import emotion

print("=== 1. 情绪识别 + salience ===")
for text in ["我今天特别开心！", "好烦啊，工作压力好大", "气死我了", "今天天气不错"]:
    label, intensity = emotion.detect_emotion(text)
    sal = emotion.salience(text)
    print(f"  「{text}」→ {label}({intensity:.2f}) salience={sal:.2f}")

print("\n=== 2. 记忆抽取 ===")
sid = "test-w3"
store.create_session(sid)
# 提升关系阶段到 close，降低门槛到 0.20 方便观察（用 app 连接，确保可见）
from app import db
conn = db.get_conn()
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()

contents = [
    "记得我养了只猫叫团团",      # 含"记得"→pinned
    "今天工作压力好大，好焦虑",
    "我最近在学 python，写了个爬虫",
    "今晚想去看电影，最近有什么好看的",
    "昨天和朋友去吃了火锅，好开心",
    "周末想搬家，找新房子",
]
for i, c in enumerate(contents):
    m = store.save_message(sid, "user", c, client_msg_id=f"w3-{i}")
    pipeline.process_user_message(sid, m["message_id"], c)

# 统计
n_ep = conn.execute("SELECT COUNT(*) c FROM episodes WHERE session_id=?", (sid,)).fetchone()["c"]
n_emo = conn.execute("SELECT COUNT(*) c FROM emotion_memory").fetchone()["c"]
n_pro = conn.execute("SELECT COUNT(*) c FROM profile_cards WHERE status='active'").fetchone()["c"]
n_men = conn.execute("SELECT COUNT(*) c FROM external_mentions").fetchone()["c"]
n_sum = conn.execute("SELECT COUNT(*) c FROM summaries WHERE session_id=?", (sid,)).fetchone()["c"]
print(f"  episodes={n_ep}, emotion_memory={n_emo}, profile_cards={n_pro}, external_mentions={n_men}, summaries={n_sum}")

print("  情节样例：")
for r in conn.execute("SELECT who, what, salience FROM episodes WHERE session_id=? LIMIT 3", (sid,)).fetchall():
    print(f"    salience={r['salience']:.2f} | {r['what'][:24]}")
print("  情绪记忆样例：")
for r in conn.execute("SELECT emotion, intensity FROM emotion_memory LIMIT 3").fetchall():
    print(f"    {r['emotion']} ({r['intensity']:.2f})")
print("  领域画像：")
for r in conn.execute("SELECT key, value FROM profile_cards WHERE type='domain' AND status='active'").fetchall():
    print(f"    {r['key']} = {r['value']}")

print("\n=== 3. 检索 retrieve_context ===")
ctx = retrieve.retrieve_context(sid, "最近看了什么电影")
print(f"  windows={len(ctx['windows'])}, episodes={len(ctx['episodes'])}, summaries={len(ctx['summaries'])}")
if ctx["windows"]:
    print("  窗口样例:", ctx["windows"][0]["content"][:24])

print("\n=== 4. 冲突消解 + 版本纠错 ===")
# 找一个 episode 做 supersede + correct
eps = conn.execute("SELECT id, what FROM episodes WHERE session_id=? LIMIT 2", (sid,)).fetchall()
if len(eps) >= 2:
    version.supersede("episode", eps[0]["id"], eps[1]["id"])
    print(f"  supersede: {eps[0]['id'][:8]} → valid_until 已写")
version.correct_memory("episode", eps[0]["id"], eps[0]["what"], "其实是养了条狗", "用户纠正")
v_count = conn.execute("SELECT COUNT(*) c FROM memory_versions").fetchone()["c"]
print(f"  memory_versions={v_count}")

print("\n=== 5. 词典 + 意图纠错 ===")
lexicon.add_lexicon_term("团团", "我家猫的名字")
lexicon.add_intent_correction("在吗", "问候", "问你在不在家")
n_lex = conn.execute("SELECT COUNT(*) c FROM user_lexicon").fetchone()["c"]
n_cor = conn.execute("SELECT COUNT(*) c FROM intent_corrections").fetchone()["c"]
print(f"  user_lexicon={n_lex}, intent_corrections={n_cor}")

print("\n=== 6. 上下文组装 build_messages ===")
from app.core import context as context_mod
msgs = context_mod.build_messages(sid)
sys_len = len(msgs[0]["content"])
print(f"  system prompt 长度={sys_len}，含记忆片段={'【长期记忆' in msgs[0]['content'] or '【相关' in msgs[0]['content']}")
print(f"  消息总数={len(msgs)}（system + 最近N轮）")

print("\n第3周自测完成")
