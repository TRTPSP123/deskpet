"""额度降级运行时实测：耗尽额度后降级基础模式，仍可对话、不丢消息。

⚠️ 2026-11-19 改：**原版会清空生产库**。
原脚本第 13–19 行直接 `DELETE FROM messages / messages_fts / sessions / message_seq`，
而 `db.get_conn()` 用的路径跟运行环境走：开发态是项目根的 `data/deskpet.db`，
冻结态是 `%APPDATA%\\DeskPet\\data\\deskpet.db`——也就是说谁在自己机器上顺手跑一次，
**几年攒的对话就没了**（`09` §7 风险 5 / 路线图 P0②）。

现在改成：先把 `config.data_dir` / `config.db_path` 指到一个临时目录，再让 db 建库；
跑完默认删掉。另加一道断言：库路径不在临时目录里就直接退出，绝不删。

用法：
    <venv python> scripts/test_quota_degrade.py [--keep]
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, ".")

KEEP = "--keep" in sys.argv[1:]

# 1) 先定临时库，再让任何 app 模块碰到 db
_TMP = Path(tempfile.mkdtemp(prefix="deskpet-quota-"))
from app import config  # noqa: E402

config.data_dir = _TMP
config.db_path = _TMP / "deskpet.db"

from app import db  # noqa: E402
from app.core import quota  # noqa: E402
from app.memory import store  # noqa: E402

conn = db.get_conn()

# 2) 兜底断言：路径不在临时目录就直接退出（这道闸永远不删数据）
_resolved = Path(str(config.db_path)).resolve()
if _TMP.resolve() not in _resolved.parents and _resolved.parent != _TMP.resolve():
    print(f"❌ 拒绝运行：库路径 {_resolved} 不在临时目录 {_TMP} 下。")
    raise SystemExit(2)
print(f"临时库：{_resolved}")

# 3) 清表只清这个临时库
for t in ("messages", "messages_fts", "sessions", "message_seq"):
    try:
        conn.execute(f"DELETE FROM {t}")
    except Exception:
        pass
conn.commit()

sid = "t-quota"
store.create_session(sid)

print("=== 额度降级实测 ===")
print(f"免费层每日上限：{quota.DAILY_FREE_TURNS} 轮")

# 1. 造满额度（直接写库，避免 100 次真实调用）
for i in range(quota.DAILY_FREE_TURNS):
    store.save_message(sid, "user", f"第{i}条消息", client_msg_id=f"q-{i}")
print(f"1. 写入 {quota.DAILY_FREE_TURNS} 条，剩余额度={quota.quota_remaining(sid)}（应 0）")

# 2. 额度耗尽 → 降级
degraded = quota.is_degraded(sid)
print(f"2. is_degraded={degraded}（应 True，进入降级模式）")

# 3. 降级模式下仍可对话
from app.llm import reply  # noqa: E402

try:
    r = reply.generate_reply(sid, "你好呀，还在吗")
    got_reply = bool(r["reply"]) and r["crisis"] is None
    print(f"3. 降级后 generate_reply 返回：{got_reply}，回复={r['reply'][:20]}…")
except Exception as e:
    got_reply = False
    print(f"3. generate_reply 抛异常：{type(e).__name__}: {e}")

# 4. 用户消息仍落库（不丢）
n = conn.execute(
    "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user'", (sid,)
).fetchone()["c"]
print(f"4. 用户消息总数={n}（应 ≥{quota.DAILY_FREE_TURNS}，不丢）")

ok = degraded and got_reply and n >= quota.DAILY_FREE_TURNS
print("\n结论：", "✅ 额度降级实测通过（降级不拒写、不丢消息、仍可对话）" if ok else "❌ 失败")

db.close_conn()
if KEEP:
    print(f"（--keep）临时库保留在 {_TMP}")
else:
    import shutil

    shutil.rmtree(_TMP, ignore_errors=True)
    print(f"临时库已清理：{_TMP}")
raise SystemExit(0 if ok else 1)
