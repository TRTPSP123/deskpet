"""依赖信号识别 + 违规升级 + 豁免白名单。对应文档 9.7/9.9。"""
from __future__ import annotations

import time
import uuid

from .. import db

DEPENDENCY_PHRASES = [
    "只有你懂我", "只有你陪我", "我只有你了", "别离开我", "没有你我怎么办",
    "只有你愿意听我说", "你就是我的全部",
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def detect_dependency(text: str) -> bool:
    """依赖信号识别。"""
    return any(p in text for p in DEPENDENCY_PHRASES)


def add_exemption(expression: str, explanation: str = "") -> None:
    """豁免白名单：已解释的梗/口头禅/方言，后续同类表达不再拦截。"""
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        conn.execute(
            "INSERT OR IGNORE INTO compliance_exemptions(id, expression, explanation, status, created_at) "
            "VALUES(?,?,?,?,?)",
            (uuid.uuid4().hex, expression, explanation, "active", now),
        )
        conn.commit()


def is_exempt(expression: str) -> bool:
    conn = db.get_conn()
    row = conn.execute(
        "SELECT 1 FROM compliance_exemptions WHERE expression=? AND status='active'", (expression,)
    ).fetchone()
    return row is not None


def record_violation(violation_type: str, expression: str, severity: str = "medium") -> int:
    """记录一次违规，返回该用户当前违规累计次数。"""
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        conn.execute(
            "INSERT INTO violation_log(id, violation_type, expression, severity, created_at) "
            "VALUES(?,?,?,?,?)",
            (uuid.uuid4().hex, violation_type, expression, severity, now),
        )
        conn.commit()
    n = conn.execute("SELECT COUNT(*) c FROM violation_log").fetchone()["c"]
    return n
