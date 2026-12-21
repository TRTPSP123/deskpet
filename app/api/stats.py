"""主动消息统计：今天 / 本周各发了多少、按类型分、被忽略的比例。"""
from __future__ import annotations

import datetime as dt
import time

from pathlib import Path

from fastapi import APIRouter

from .. import db

router = APIRouter()


def _ms(d: dt.date) -> int:
    return int(dt.datetime.combine(d, dt.time.min).timestamp() * 1000)


def _summary(conn, start_ms: int) -> dict:
    rows = conn.execute(
        "SELECT COALESCE(NULLIF(context_tag,''),'模板') AS t, COUNT(*) AS c "
        "FROM messages WHERE role='proactive' AND status='normal' AND time>=? GROUP BY t ORDER BY c DESC",
        (start_ms,),
    ).fetchall()
    total = sum(r["c"] for r in rows)
    # 用户在这条之后 10 分钟内有没有接话，粗算“被忽略”
    ignored = conn.execute(
        "SELECT COUNT(*) c FROM messages p WHERE p.role='proactive' AND p.status='normal' AND p.time>=? AND NOT EXISTS ("
        "  SELECT 1 FROM messages u WHERE u.session_id=p.session_id AND u.role='user' AND u.status='normal'"
        "  AND u.time>p.time AND u.time<p.time+600000)",
        (start_ms,),
    ).fetchone()["c"]
    return {
        "total": total,
        "ignored": ignored,
        "by_type": [{"type": r["t"], "count": r["c"]} for r in rows],
    }


@router.get("/api/proactive/stats")
def proactive_stats() -> dict:
    conn = db.get_conn()
    today = dt.date.today()
    week_start = today - dt.timedelta(days=today.weekday())
    return {
        "ok": True,
        "today": _summary(conn, _ms(today)),
        "week": _summary(conn, _ms(week_start)),
        "now": int(time.time() * 1000),
        "week_start": week_start.isoformat(),
    }


# ── 数据概览（health 页与设置「数据」行用） ───────────────────────
# 2026-11-21 起前端调 /api/stats/data；2026-11-23 加主动统计时误覆盖过一次，这里补回。

@router.get("/api/stats/data")
def stats_data() -> dict:
    import os
    import shutil

    from ..config import config

    conn = db.get_conn()

    def one(sql: str, args=()):
        try:
            row = conn.execute(sql, args).fetchone()
            return row[0] if row else 0
        except Exception:
            return 0

    counts = {
        "messages": one("SELECT COUNT(*) FROM messages"),
        "user": one("SELECT COUNT(*) FROM messages WHERE role='user'"),
        "assistant": one("SELECT COUNT(*) FROM messages WHERE role='assistant'"),
        "sessions": one("SELECT COUNT(*) FROM sessions"),
        "episodes_active": one("SELECT COUNT(*) FROM episodes WHERE status='active'"),
        "profile": one("SELECT COUNT(*) FROM user_profile"),
        "diaries": one("SELECT COUNT(*) FROM diaries"),
    }

    db_path = str(config.db_path)
    db_mb = round(os.path.getsize(db_path) / 1024 / 1024, 1) if os.path.exists(db_path) else 0

    root = Path(config.data_dir).parent
    backup_dir = next((str(root / n) for n in ("backups", "backup") if (root / n).is_dir()), str(root / "backups"))
    backups, backup_mb = 0, 0.0
    if os.path.isdir(backup_dir):
        for root_dir, _dirs, files in os.walk(backup_dir):
            for name in files:
                fp = os.path.join(root_dir, name)
                try:
                    backups += 1
                    backup_mb += os.path.getsize(fp)
                except OSError:
                    pass
    backup_mb = round(backup_mb / 1024 / 1024, 1)

    try:
        free_gb = round(shutil.disk_usage(str(config.data_dir)).free / 1024 / 1024 / 1024, 1)
    except Exception:
        free_gb = None

    return {
        "ok": True,
        "counts": counts,
        "db_mb": db_mb,
        "backups": backups,
        "backup_mb": backup_mb,
        "disk_free_gb": free_gb,
    }
