"""主动消息内容质量评测：连出 10 条，看话题轮换/编造/重复问。

真跑大模型，用独立 session，跑完清理。
用法：python scripts/test_proactive_content.py
"""
from __future__ import annotations
import sys, re, time
sys.path.insert(0, ".")
from app import db
from app.memory import store
from app.tasks import proactive as P
from app.tasks import topics

# 本地开发库模型通道失效；临时加载安装版(APPDATA)的豆包配置来真跑内容
import os, yaml
from app import config as _cfg
from app import settings_store as ss
user_cfg = os.path.join(os.environ.get("APPDATA", ""), "DeskPet", "config.yaml")
if os.path.exists(user_cfg):
    _raw = yaml.safe_load(open(user_cfg, encoding="utf-8")) or {}
    _llm = _raw.get("llm", {}) or {}
    _cfg.config.llm_providers = dict(_llm.get("providers", {}) or {})
    _cfg.config.llm_active = str(_llm.get("active", "") or "")
    _cfg.config.llm_model = str(_llm.get("model", "") or "")
    _OLD_ACTIVE = ss.get("llm.active")
    ss.set("llm.active", _cfg.config.llm_active)
    from app.llm import client as _client
    _client.probe(force=True)
    print(f"[config] 加载安装版模型 active={_cfg.config.llm_active} probe={_client.probe()}")


conn = db.get_conn()
SID = "t-proactive-content"
# 建独立 session
try: conn.execute("DELETE FROM messages WHERE session_id=?", (SID,))
except Exception: pass
try: conn.execute("DELETE FROM sessions WHERE id=?", (SID,))
except Exception: pass
conn.commit()
store.create_session(SID)
# 话题轮换历史清零，从头轮一遍
from app import settings_store as ss
try: ss.set("proactive.topic_hist", "[]")
except Exception: pass

print("=== 连出 10 条主动消息（真跑大模型）===\n")
lines = []
for i in range(10):
    kind = topics.next_kind()
    text = P._make_topic_line(SID)
    lines.append((kind, text))
    # 写回历史，让后续消息能看到"最近主动说过什么"（否则测不出车轱辘转）
    if text:
        _seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM messages WHERE session_id=?", (SID,)).fetchone()["s"]
        with conn:
            conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                         (f"tpc-{i}", SID, "proactive", text, int(time.time()*1000)+i, "normal", _seq))
    print(f"{i+1:2d}. [{kind}] {text[:110]}")

# 判定
bad_fabrication = ["刚看到", "我搜过", "刚查到", "刷到个", "我刷到", "有人聊", "22块", "60岁"]
hits = [(i+1,k,t,w) for i,(k,t) in enumerate(lines) for w in bad_fabrication if w in t]
print(f"\n编造/拼凑命中: {len(hits)} 处")
for h in hits: print("  ",h)

# 重复问已知事实（画像里有的还问）
known = ["成都", "糯米", "阿美", "不喝咖啡", "大秦帝国"]
repeat_q = []
for i,(k,t) in enumerate(lines):
    if re.search(r"(叫什么|在哪|住哪|哪个城市|养什么|多大)", t):
        repeat_q.append((i+1,k,t[:60]))
print(f"\n可能重复问已知事实: {len(repeat_q)} 条")
for q in repeat_q: print("  ",q)

# 多样性：开头重复
from collections import Counter
heads = Counter(re.split(r'[，,。！？\s]', t.strip())[0][:3] for _,t in lines if t)
print(f"\n开头重复(>=2): {[(h,c) for h,c in heads.most_common() if c>=2]}")
alltext="\n".join(t for _,t in lines)
for ent in ["猫","剧","工作","钱","出门"]:
    c=alltext.count(ent)
    if c>=3: print(f"  车轱辘:'{ent}' 出现 {c} 次")

# 空回复（模型断线兜底不许发）
empty = [i+1 for i,(_,t) in enumerate(lines) if not t.strip()]
print(f"空回复: {empty}")

# 清理
try: conn.execute("DELETE FROM messages WHERE session_id=?", (SID,))
except Exception: pass
try: conn.execute("DELETE FROM sessions WHERE id=?", (SID,))
except Exception: pass
conn.commit()
try:
    ss.set("llm.active", _OLD_ACTIVE or "")
    print(f"[config] 已恢复 llm.active={_OLD_ACTIVE}")
except Exception:
    pass
