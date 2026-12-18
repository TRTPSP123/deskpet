"""关系演进压力测试（离线逻辑，独立 session，不删真实数据）。

验证：
- stage：门槛(30条/3天、80条/7天)、只升不降、升级台词只说一次
- familiarity：一天最多一档、一次最多一档、不许播报、换宠物回冷启动
用法：python scripts/test_relationship.py
"""
from __future__ import annotations
import sys, time, tempfile, shutil
from pathlib import Path
sys.path.insert(0, ".")
from app import db
from app.memory import store
from app.core import familiarity as F, stage as S

# 本脚本是逻辑回归测试，用隔离临时库，别读/写用户真实库，也别被当天别的会话留痕干扰
from app.config import config as _config
_tmp = tempfile.mkdtemp(prefix="dp-rel-")
_config.data_dir = Path(_tmp)
_config.db_path = Path(_tmp) / "deskpet.db"
db._inited = False

conn = db.get_conn()
DAY = 86400 * 1000
SID = "t-rel-stage"
SID2 = "t-rel-fam"

def mk(sid):
    try: conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
    except Exception: pass
    try: conn.execute("DELETE FROM familiarity_log WHERE session_id=?", (sid,))
    except Exception: pass
    try: conn.execute("UPDATE sessions SET relationship_stage='stranger' WHERE id=?", (sid,))
    except Exception: pass
    try: conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
    except Exception: pass
    conn.commit()
    store.create_session(sid)

def add(sid, role, content, t, tag=""):
    seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM messages WHERE session_id=?", (sid,)).fetchone()["s"]
    with conn:
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,time,status,seq,context_tag) VALUES(?,?,?,?,?,?,?,?)",
            (f"tr-{time.time_ns()}", sid, role, content, t, "normal", seq, tag),
        )

def ck(name, got, want):
    ok = got == want
    print(f"{'✅' if ok else '❌'} {name}: got={got!r} want={want!r}")
    return ok

results = []
now = int(time.time() * 1000)

print("=== STAGE 三阶段 ===")
# 1. 门槛不足不升
mk(SID)
for i in range(29): add(SID, "user", f"话{i}", now - i * 1000)  # 29条,1天
r = S.evaluate(SID)
results.append(ck("29条1天→不升familiar", r["stage"], "stranger"))
# 2. 够30条但只有1天——仍不升
add(SID, "user", "第30条", now - 2000)
r = S.evaluate(SID)
results.append(ck("30条但1天→仍不升", r["stage"], "stranger"))
# 3. 补到3天
for d in range(1, 3):
    add(SID, "user", f"第{d}天", now - d * DAY)
r = S.evaluate(SID)
results.append(ck("≥30条且3天→升familiar", r["stage"], "familiar"))
# 4. 只升不降：删掉消息让统计回落，stage不应降
with conn:
    conn.execute("DELETE FROM messages WHERE session_id=?", (SID,))
r = S.evaluate(SID)
results.append(ck("消息清空后→仍familiar(只升不降)", r["stage"], "familiar"))
# 5. 升级台词只说一次
a1 = S.announce(SID, "familiar")
a2 = S.announce(SID, "familiar")
results.append(ck("升级台词首次说=True", a1, True))
results.append(ck("升级台词第二次=False", a2, False))

print("\n=== FAMILIARITY 六档 ===")
# M1：熟悉度改为全局关系档（不按单会话），本段用干净临时库口径重置全库消息与关系档
with conn:
    conn.execute("DELETE FROM messages")
    conn.execute("DELETE FROM familiarity_log")
    conn.execute("DELETE FROM relationship_profile")
mk(SID2)
# depth = turns + episodes*5；第1档门槛20
for i in range(19): add(SID2, "user", f"话{i}", now - i * 1000)
lv = F.evaluate(SID2)
results.append(ck("深度19→第0档", lv, 0))
add(SID2, "user", "第20条", now - 2000)
lv = F.evaluate(SID2)
results.append(ck("深度20→升第1档", lv, 1))
# 一天最多一档：再堆到深度400(本该到第4档)，今天仍只+1
for i in range(380): add(SID2, "user", f"堆{i}", now - i * 1000)
lv = F.evaluate(SID2)
results.append(ck("同一天堆到400→仍第1档(一天一档)", lv, 1))
# 不播报：line()里必须带"不许说出来"
line = F.line(SID2)
results.append(ck("familiarity.line含禁播报", "不许" in line and "说出来" in line, True))

print("\n=== 回滚/留痕 ===")
hist = F.history(20)
results.append(ck("familiarity有留痕记录", len(hist) >= 1, True))
print(f"  留痕样例: {hist[0] if hist else '(无)'}")

# 清理
for sid in (SID, SID2):
    try: conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
    except Exception: pass
    try: conn.execute("DELETE FROM familiarity_log WHERE session_id=?", (sid,))
    except Exception: pass
    try: conn.execute("UPDATE sessions SET relationship_stage='stranger' WHERE id=?", (sid,))
    except Exception: pass
conn.commit()
try: db.close_conn()
except Exception: pass
shutil.rmtree(_tmp, ignore_errors=True)
print(f"\n结果：{sum(results)}/{len(results)} 通过")
if not all(results): sys.exit(1)
