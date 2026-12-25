"""一次性标记表（台账 #46 纪念日去重、#48 主动消息重投都用它）。

为什么要单独一张表：这类"做过一次就别再做"的状态必须落库，
放内存重启就忘、放 settings 又会污染设置面板。
"""
from __future__ import annotations

import time

from .. import db
from .safe import log_exc

_DDL = (
    "CREATE TABLE IF NOT EXISTS marks ("
    " key TEXT PRIMARY KEY,"
    " at INTEGER NOT NULL,"
    " val TEXT NOT NULL DEFAULT ''"
    ")"
)


def _conn():
    c = db.get_conn()
    c.execute(_DDL)
    return c


def _norm_key(key) -> str:
    if key is None:
        return ""
    if not isinstance(key, str):
        key = str(key)
    return key.strip()


def set_once(key: str, val: str = "") -> bool:
    """第一次写返回 True；已经有就返回 False（原子，靠主键）。"""
    k = _norm_key(key)
    if not k:
        return False
    v = "" if val is None else str(val)
    try:
        c = _conn()
        cur = c.execute(
            "INSERT OR IGNORE INTO marks(key, at, val) VALUES(?,?,?)",
            (k, int(time.time() * 1000), v),
        )
        c.commit()
        return cur.rowcount > 0
    except Exception as _exc:
        log_exc("marks.set_once", _exc)
        return False


def seen(key: str) -> bool:
    k = _norm_key(key)
    if not k:
        return False
    try:
        return bool(_conn().execute("SELECT 1 FROM marks WHERE key=?", (k,)).fetchone())
    except Exception as _exc:
        log_exc("marks.seen", _exc)
        return False


def get(key: str) -> str | None:
    k = _norm_key(key)
    if not k:
        return None
    try:
        r = _conn().execute("SELECT val FROM marks WHERE key=?", (k,)).fetchone()
        return str(r["val"]) if r else None
    except Exception as _exc:
        log_exc("marks.get", _exc)
        return None


def drop(key: str) -> None:
    k = _norm_key(key)
    if not k:
        return
    try:
        c = _conn()
        c.execute("DELETE FROM marks WHERE key=?", (k,))
        c.commit()
    except Exception as _exc:
        log_exc("marks.drop", _exc)
