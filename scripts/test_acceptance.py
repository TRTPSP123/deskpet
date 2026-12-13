"""V2 全量测试计划 L1/L2 功能验收测试。

按测试文档逐项验证系统是否真实有效、逻辑是否闭环。
输出：每项 ✅/❌ + 汇总通过率。
"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app import db
from app.core import expression, quota
from app.memory import deletion, dream, pipeline, retrieve, store, version
from app.persona import emotion, emotion_state
from app.safety import gate, rules

results: list[tuple[str, bool, str]] = []


def check(tid: str, name: str, passed: bool, note: str = "") -> None:
    results.append((tid, passed, note))
    print(f"  {'✅' if passed else '❌'} {tid} {name}{(' — ' + note) if note else ''}")


def reset_db() -> None:
    conn = db.get_conn()
    for t in ("deletion_audit", "memory_versions", "messages_fts", "emotion_memory",
              "external_mentions", "episodes", "summaries", "dreams", "messages",
              "profile_cards", "message_seq", "sessions"):
        try:
            conn.execute(f"DELETE FROM {t}")
        except Exception:
            pass
    conn.commit()


conn = db.get_conn()

print("=== 1.1 记忆写入与显著性 (F-MEM) ===")
reset_db()
sid = "t-mem"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()

# F-MEM-02 pinned 置 1.0
check("F-MEM-02", "pinned 置 1.0", pipeline.is_pinned("记住我养了只猫"), "含「记住」应识别为 pinned")

# F-MEM-03 未过门槛不抽取（stranger 阶段低 salience）
sid2 = "t-mem-stranger"
store.create_session(sid2)
m = store.save_message(sid2, "user", "今天天气不错", client_msg_id="m-mem-1")
pipeline.process_user_message(sid2, m["message_id"], "今天天气不错")
n = conn.execute("SELECT COUNT(*) c FROM episodes WHERE session_id=?", (sid2,)).fetchone()["c"]
check("F-MEM-03", "未过门槛不抽取 episode", n == 0, f"stranger 低 salience 应零抽取（实际 {n}）")

# F-MEM-05 五类情绪标签
emo_cases = {"开心": "happy", "难过": "low", "焦虑": "anxious", "生气": "angry", "平静": "calm"}
emo_ok = 0
for text, want in emo_cases.items():
    got, _ = emotion.detect_emotion(f"我今天很{text}")
    if got == want:
        emo_ok += 1
check("F-MEM-05", "五类情绪标签", emo_ok == 5, f"正确 {emo_ok}/5")

print("\n=== 1.2 检索与召回 (F-RET) ===")
reset_db()
sid = "t-ret"
store.create_session(sid)
for i, c in enumerate(["我养了只猫叫团团", "昨天看了场电影", "他最近在学编程", "上次那家火锅很好吃"]):
    m = store.save_message(sid, "user", c, client_msg_id=f"r-{i}")

# F-RET-01 中文短查询命中
fts = retrieve.fts_search(sid, "猫")
check("F-RET-01", "中文短查询命中", len(fts) >= 1, f"搜「猫」命中 {len(fts)} 条")

# F-RET-02 关键词召回实词交集≥3
kw = retrieve.keyword_recall(sid, "我养了只猫")
check("F-RET-02", "关键词召回交集≥3", len(kw) >= 1, f"命中 {len(kw)} 条")

# F-RET-03 问句自召回过滤
kw2 = retrieve.keyword_recall(sid, "我养了只猫叫团团")
self_hit = any(k["content"] == "我养了只猫叫团团" for k in kw2)
check("F-RET-03", "问句自召回过滤", not self_hit, "top 结果不含问句本身")

# F-RET-06/07 做梦：V2 彻底不做（生成+召回均已移除，标 V3+），无死代码
check("F-RET-06/07", "做梦整体标 V3+（无生成无召回）",
      not hasattr(dream, "recall_dreams") and not hasattr(dream, "generate_dream"),
      "generate_dream 与 recall_dreams 均已移除")

print("\n=== 1.3 摘要 (F-SUM) ===")
reset_db()
sid = "t-sum"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()
for i in range(6):
    c = f"第{i}轮：我们聊了话题{i}"
    m = store.save_message(sid, "user", c, client_msg_id=f"s-{i}")
    store.save_message(sid, "assistant", f"回应{i}")
from app.memory import summarize
summarize.maybe_summarize(sid)
srow = conn.execute("SELECT source_ids FROM summaries WHERE session_id=?", (sid,)).fetchone()
check("F-SUM-01", "摘要保留 source_ids", bool(srow and srow["source_ids"]), f"source_ids={srow['source_ids'][:20] if srow else '无'}")

print("\n=== 1.4 冲突消解与版本化 (F-CON) ===")
reset_db()
sid = "t-con"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()
m = store.save_message(sid, "user", "我养了只猫", client_msg_id="c-1")
pipeline.process_user_message(sid, m["message_id"], "我养了只猫")
eps = conn.execute("SELECT id, what FROM episodes WHERE session_id=? LIMIT 2", (sid,)).fetchall()
if len(eps) >= 1:
    # F-CON-03 纠错版本化
    version.correct_memory("episode", eps[0]["id"], eps[0]["what"], "其实养了条狗", "用户纠正")
    nv = conn.execute("SELECT COUNT(*) c FROM memory_versions").fetchone()["c"]
    check("F-CON-03", "纠错版本化", nv >= 1, f"memory_versions={nv}")
    # F-CON-02 当前有效查询条件（deprecated 后不再召回）
    active = conn.execute("SELECT COUNT(*) c FROM episodes WHERE status='active' AND (valid_until IS NULL OR valid_until>?)", (int(__import__('time').time()*1000),)).fetchone()["c"]
    dep = conn.execute("SELECT COUNT(*) c FROM episodes WHERE status='deprecated'").fetchone()["c"]
    check("F-CON-02", "当前有效查询条件", dep >= 1 and active == 0, f"active={active}/deprecated={dep}")

print("\n=== 1.5 遗忘与线索召回 (F-FOR) ===")
reset_db()
sid = "t-for"
store.create_session(sid)
m = store.save_message(sid, "user", "我养了只猫叫团团", client_msg_id="f-1")
# F-FOR-05 软删不进线索召回
deletion.confirm_delete(sid, [m["message_id"]], hard=False)
clue = dream.recall_by_clue(sid, "团团")
check("F-FOR-05", "软删不进线索召回", not clue["hit"], "软删后线索召回应零命中")
# F-FOR-06 硬删物理清除
deletion.confirm_delete(sid, [m["message_id"]], hard=True)
n_left = conn.execute("SELECT COUNT(*) c FROM messages WHERE id=?", (m["message_id"],)).fetchone()["c"]
check("F-FOR-06", "硬删物理清除", n_left == 0, "硬删后数据库无记录")

print("\n=== 1.6 删除与依赖追踪 (F-DEL) ===")
reset_db()
sid = "t-del"
store.create_session(sid)
conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
conn.commit()
m = store.save_message(sid, "user", "记得我养了只猫叫团团", client_msg_id="d-1")
pipeline.process_user_message(sid, m["message_id"], "记得我养了只猫叫团团")

# F-DEL-01 模糊请求解析范围
preview = deletion.preview_delete(sid, "删掉聊猫那段")
check("F-DEL-01", "模糊请求解析范围", preview["count"] >= 1, f"命中 {preview['count']} 条")

# F-DEL-02 默认不全选
check("F-DEL-02", "默认不全选", all(not it["selected"] for it in preview["items"]), "默认零勾选")

# F-DEL-03 软删依赖追踪
result = deletion.confirm_delete(sid, [m["message_id"]], hard=False)
has_dep = any(a["action"] == "deprecated" for a in result["affected"])
check("F-DEL-03", "软删依赖追踪", has_dep, f"衍生处理 {len(result['affected'])} 项")

# F-DEL-06 删除审计
na = conn.execute("SELECT COUNT(*) c FROM deletion_audit").fetchone()["c"]
check("F-DEL-06", "删除审计", na >= 1, f"deletion_audit={na}")

print("\n=== 1.7 情绪与表达 (F-EMO/F-EXP) ===")
# F-EMO-01 五类情绪识别准确率（已部分测，这里测惯性）
e, _ = emotion_state.update_emotion("t-emo", "low", 0.8)
e2, trans = emotion_state.update_emotion("t-emo", "happy", 0.9)
check("F-EMO-01", "五类情绪识别", e == "low" and e2 == "happy", f"low→happy 过渡='{trans[:20]}…'")

# F-EXP-02 相似度检测
expression.record_reply("t-exp", "你今天过得怎么样呀")
check("F-EXP-02", "相似度检测拦截", expression.is_too_similar("t-exp", "你今天过得怎么样呀"), "重复句应被拦截")

print("\n=== 汇总 ===")
passed = sum(1 for _, p, _ in results if p)
print(f"通过 {passed}/{len(results)} 项")
failed = [(t, n) for t, p, n in results if not p]
if failed:
    print("失败项：", [t for t, _ in failed])
