"""付费额度：免费层每日对话轮次上限。对应文档 14.1。

额度与真钱分离：这里只模拟「还能不能聊」，实际 API 成本单独统计。
"""
from __future__ import annotations

import datetime
import time

from .. import db

DAILY_FREE_TURNS = 100  # 免费层每日 100 轮


def _now_ms() -> int:
    return int(time.time() * 1000)


def _today_start_ms() -> int:
    today = datetime.datetime.combine(datetime.date.today(), datetime.time.min)
    return int(today.timestamp() * 1000)


def check_quota(session_id: str) -> bool:
    """是否还有今日额度。"""
    conn = db.get_conn()
    n = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' AND status='normal' AND time>=?",
        (session_id, _today_start_ms()),
    ).fetchone()["c"]
    return n < DAILY_FREE_TURNS


def quota_remaining(session_id: str) -> int:
    conn = db.get_conn()
    n = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' AND status='normal' AND time>=?",
        (session_id, _today_start_ms()),
    ).fetchone()["c"]
    return max(0, DAILY_FREE_TURNS - n)


def is_degraded(session_id: str) -> bool:
    """是否已进入降级模式（额度耗尽）。对应文档 14.3：降级到基础模式而非断供。"""
    return not check_quota(session_id)
