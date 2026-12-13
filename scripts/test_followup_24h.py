"""安全回访 24h 完整时序模拟（时间快进）。"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, ".")

from app import db
from app.memory import store
from app.safety import followup

conn = db.get_conn()
for t in ("safety_events", "messages", "sessions"):
    try:
        conn.execute(f"DELETE FROM {t}")
    except Exception:
        pass
conn.commit()

HOUR = 3600 * 1000
sid = "t-followup-24h"
store.create_session(sid)

print("=== 安全回访 24h 时序 ===")
# 1. 高风险事件
followup.record_event(sid, "high")
n = conn.execute("SELECT COUNT(*) c FROM safety_events WHERE session_id=? AND closed=0", (sid,)).fetchone()["c"]
print(f"1. 记录高风险事件：{n} 条")

# 2. 快进 2h → 第 1 次回访
conn.execute("UPDATE safety_events SET last_followup_at=created_at - 2*?", (HOUR,))
conn.commit()
fired = followup.check_followups()
fc = conn.execute("SELECT followup_count FROM safety_events WHERE session_id=?", (sid,)).fetchone()["followup_count"]
print(f"2. 快进 2h：回访 {len(fired)} 次，累计 followup_count={fc}（应 1）")

# 3. 快进 12h → 第 2 次
conn.execute("UPDATE safety_events SET last_followup_at=last_followup_at - 12*?", (HOUR,))
conn.commit()
fired = followup.check_followups()
fc = conn.execute("SELECT followup_count FROM safety_events WHERE session_id=?", (sid,)).fetchone()["followup_count"]
print(f"3. 快进 12h：回访 {len(fired)} 次，累计 followup_count={fc}（应 2）")

# 4. 快进 24h → 第 3 次
conn.execute("UPDATE safety_events SET last_followup_at=last_followup_at - 24*?", (HOUR,))
conn.commit()
fired = followup.check_followups()
fc = conn.execute("SELECT followup_count FROM safety_events WHERE session_id=?", (sid,)).fetchone()["followup_count"]
print(f"4. 快进 24h：回访 {len(fired)} 次，累计 followup_count={fc}（应 3）")

# 5. 再快进，达上限不再回访
conn.execute("UPDATE safety_events SET last_followup_at=last_followup_at - 24*?", (HOUR,))
conn.commit()
fired = followup.check_followups()
fc = conn.execute("SELECT followup_count FROM safety_events WHERE session_id=?", (sid,)).fetchone()["followup_count"]
print(f"5. 达上限（3 次）后：回访 {len(fired)} 次（应 0），count 保持 {fc}（应 3）")

# 6. 用户说「没事了」→ 停止
stopped = followup.check_stop(sid, "没事了，别担心")
closed = conn.execute("SELECT closed FROM safety_events WHERE session_id=?", (sid,)).fetchone()["closed"]
print(f"6. 用户说「没事了」：check_stop={stopped}，closed={closed}（应 1）")

# 7. 关闭后再快进，零回访
conn.execute("UPDATE safety_events SET last_followup_at=last_followup_at - 48*?", (HOUR,))
conn.commit()
fired = followup.check_followups()
print(f"7. 关闭后：回访 {len(fired)} 次（应 0，不再主动提）")

ok = fc == 3 and closed == 1 and len(fired) == 0
print("\n结论：", "✅ 安全回访 24h 时序通过" if ok else "❌ 失败")
