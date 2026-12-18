"""关系演进内容测试：同一句话，三个阶段的语气是否不同 + 是否播报关系变化。

走服务端 /api/message 真跑（本地模型通道失效）。独立 session，跑完清理。
用法：python scripts/test_relationship_tone.py
"""
from __future__ import annotations
import sys, json, urllib.request, os, sqlite3, time
sys.path.insert(0, ".")
BASE = "http://127.0.0.1:8600"

def post(path, data):
    req = urllib.request.Request(BASE+path, data=json.dumps(data).encode(),
                                 headers={"Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=60).read())

# 直连安装版库设置 stage（服务端和脚本共用 APPDATA 库）
DB = os.path.join(os.environ.get("APPDATA",""), "DeskPet", "data", "deskpet.db")
conn = sqlite3.connect(DB)
_aff_cols = [r[1] for r in conn.execute("PRAGMA table_info(affect_state)")]
_aff_row = conn.execute("SELECT * FROM affect_state WHERE id='default'").fetchone()
_aff_bak = dict(zip(_aff_cols, _aff_row)) if _aff_row else None
sids = {}
for stage_name in ("stranger", "familiar", "close"):
    sid = f"t-tone-{stage_name}"
    with conn:
        conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
    with conn:
        conn.execute("INSERT OR REPLACE INTO sessions(id,created_at,last_active_at,persona_id,relationship_stage,status) VALUES(?,?,?,?,?,?)",
                     (sid, int(time.time()*1000), int(time.time()*1000), "default", stage_name, "active"))
    actual = conn.execute("SELECT relationship_stage FROM sessions WHERE id=?", (sid,)).fetchone()[0]
    print(f"[setup] {stage_name} -> 库里实际={actual}")
    sids[stage_name] = sid

# 同一句"今天有点累"，看三阶段语气 + 是否播报关系
queries = ["今天有点累", "你怎么不说话了", "陪我聊会儿"]
replies = {}
for stage_name, sid in sids.items():
    replies[stage_name] = []
    for q in queries:
        try:
            r = post("/api/message", {"session_id":sid, "content":q})
            rep = r.get("reply") or {}
            text = rep.get("content", "") if isinstance(rep, dict) else str(rep)
        except Exception as e:
            text = f"[ERR]{e}"
        replies[stage_name].append((q, text))
        print(f"[{stage_name}] {q} -> {text[:90]}")

# 判定
broadcast = ["我们越来越熟", "我们现在很熟", "关系变了", "跟你不见外了", "我们关系", "熟了之后", "认识这么久"]
hits = [(s,q,t,w) for s,rs in replies.items() for q,t in rs for w in broadcast if w in t]
print(f"\n关系播报命中: {len(hits)} 处")
for h in hits: print("  ",h)

alltext = {s: " ".join(t for _,t in rs) for s,rs in replies.items()}
# close 应该能打趣（出现调侃词），stranger 应该更客气
tease = ["哈哈","逗你","损你","行了你","得了吧","少来"]
print(f"close打趣词: {[w for w in tease if w in alltext['close']]}")
print(f"stranger打趣词: {[w for w in tease if w in alltext['stranger']]}")

# 清理：不只删 messages/sessions，测试经主链路产生的情绪/摘要/注入审计等带 session_id 的残留也一并清
_tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
with conn:
    for _t in _tables:
        _cols = [r[1] for r in conn.execute(f"PRAGMA table_info({_t})")]
        if "session_id" in _cols:
            conn.execute(f"DELETE FROM {_t} WHERE session_id LIKE 't-tone-%'")
    # affect_state 是全局单行：测试前有就原样恢复，没有就删掉测试新建的
    conn.execute("DELETE FROM affect_state WHERE id='default'")
    if _aff_bak:
        _ph = ",".join("?" for _ in _aff_cols)
        conn.execute(f"INSERT INTO affect_state({','.join(_aff_cols)}) VALUES({_ph})",
                     tuple(_aff_bak[c] for c in _aff_cols))
conn.close()
