"""主动消息分寸压力测试（离线逻辑，不烧大模型、不删真实数据）。

用独立 session + 时间快进，验证各闸门：
1. 最小间隔 90 秒
2. 被无视 2 条→6h、4 条→24h
3. 完全重复 / 近似重复
4. 每小时上限 3 条
5. 用户在场（20 分钟内说过话）
6. 安静时段 23–08
7. 连续主动条数
用法：python scripts/test_proactive_gates.py
"""
from __future__ import annotations
import sys, time, datetime
sys.path.insert(0, ".")
from app import db
from app.memory import store
from app.tasks import proactive as P

conn = db.get_conn()
SID = "t-proactive-gates"
MIN = 60 * 1000
HOUR = 3600 * 1000
now = int(time.time() * 1000)
_SEQ = [0]

def clean():
    with conn:
        conn.execute("DELETE FROM messages WHERE session_id=?", (SID,))
        try: conn.execute("DELETE FROM sessions WHERE id=?", (SID,))
        except Exception: pass
    store.create_session(SID)

def add(role, content, t):
    _SEQ[0] += 1
    with conn:
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
            (f"tpg-{time.time_ns()}-{role}", SID, role, content, t, "normal", _SEQ[0]),
        )

def ck(name, got, want):
    ok = got == want
    print(f"{'✅' if ok else '❌'} {name}: got={got!r} want={want!r}")
    return ok

results = []

# --- 1. 最小间隔 ---
clean(); add("proactive", "在忙吗", now - 30 * 1000)   # 30秒前发过
results.append(ck("30秒内再主动→拦", P._too_soon_or_repeat(SID, "新话题"), "min_gap"))
clean(); add("proactive", "在忙吗", now - 120 * 1000)  # 120秒前
results.append(ck("120秒后→放行", P._too_soon_or_repeat(SID, "新话题"), ""))

# --- 2. 被无视收敛 ---
clean()
for i in range(2): add("proactive", f"闲聊{i}", now - 2 * MIN - i * HOUR)
results.append(ck("连2条没接(2分钟前)+太近→ignored:2", P._too_soon_or_repeat(SID, "新话题"), "ignored:2"))
clean()
for i in range(4): add("proactive", f"闲聊{i}", now - 2 * MIN - i * HOUR)
results.append(ck("连4条没接(2分钟前)+太近→ignored:4", P._too_soon_or_repeat(SID, "新话题"), "ignored:4"))
clean()
for i in range(2): add("proactive", f"闲聊{i}", now - 7 * HOUR)  # 6小时前
results.append(ck("连2条但隔了7小时→放行", P._too_soon_or_repeat(SID, "新话题"), ""))

# --- 3. 重复/近似重复 ---
clean(); add("proactive", "今天累不累呀", now - 2 * HOUR)
results.append(ck("一字不差→repeat", P._too_soon_or_repeat(SID, "今天累不累呀"), "repeat"))
results.append(ck("近似说法→near_repeat", P._too_soon_or_repeat(SID, "今天累不累"), "near_repeat"))
results.append(ck("完全不同→放行", P._too_soon_or_repeat(SID, "周末打算干嘛"), ""))

# --- 4. 每小时上限 ---
clean()
for i in range(3): add("proactive", f"话{i}", now - 1000 * (i+1))
results.append(ck("1小时内3条→_hour_used=3", P._hour_used(SID, now), 3))
clean()
for i in range(3): add("proactive", f"话{i}", now - 2 * HOUR)
results.append(ck("2小时前的3条→_hour_used=0", P._hour_used(SID, now), 0))

# --- 5. 用户在场 ---
clean(); add("user", "在", now - 5 * 60 * 1000)
results.append(ck("5分钟内说过话→在场", P._user_around(SID, now), True))
clean(); add("user", "在", now - 40 * 60 * 1000)
results.append(ck("40分钟前说过话→不在场", P._user_around(SID, now), False))

# --- 6. 安静时段 ---
clean(); add("user", "在", now - 1000)
night = datetime.datetime.now().replace(hour=23, minute=30)
day = datetime.datetime.now().replace(hour=14, minute=0)
results.append(ck("23:30+刚开口→不拦", P._quiet_blocks(SID, night), False))
clean(); add("user", "在", now - 5 * HOUR)
results.append(ck("23:30+沉默5h→拦", P._quiet_blocks(SID, night), True))
results.append(ck("14:00+沉默→不拦", P._quiet_blocks(SID, day), False))

# --- 7. 连续主动条数 ---
clean(); add("user", "在", now - 10 * HOUR)
for i in range(3): add("proactive", f"话{i}", now - 1000 * (i+1))
gap, cnt = P._proactive_stats(SID)
results.append(ck("用户开口后连发3条→count=3", cnt, 3))
clean()
for i in range(3): add("proactive", f"话{i}", now - 1000 * (i+1))
add("user", "在", now)  # 用户最后开口，把前面的主动消息都划到上一轮
gap, cnt = P._proactive_stats(SID)
results.append(ck("用户刚开口(最后一条是user)→本轮count=0", cnt, 0))

clean()
print(f"\n结果：{sum(results)}/{len(results)} 通过")
if not all(results): sys.exit(1)
