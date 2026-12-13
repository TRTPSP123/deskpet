"""一条命令出"体检报告"（2026-11-21 加）。

为什么要它：`整合版\23` 那份报告是一次性跑的脚本拼出来的，下次想再看
"现在数据什么样"，还得翻 8 个文件。这里把同一组数字收成一条命令：

    python scripts/health_report.py            # 仓库里的开发库
    python scripts/health_report.py --live     # 装机那份（%APPDATA%\\DeskPet\\data）
    python scripts/health_report.py --live --json

只读：所有查询走 mode=ro，不写库、不 checkpoint。
"""
from __future__ import annotations

import datetime
import json
import shutil
import sqlite3
import sys
from pathlib import Path


def db_path() -> Path:
    """--live 读装机那份（%APPDATA%），否则读仓库里的开发库。

    为什么要分开：开发库是空壳（116 条测试消息），装机那份才是你真实的
    7800 多条；看错了库会得出完全相反的结论（我第一次就踩了）。
    """
    if "--live" in sys.argv:
        import os

        base = Path(os.environ.get("APPDATA", "")) / "DeskPet" / "data" / "deskpet.db"
        if base.exists():
            return base
        print("✗ 找不到装机库：", base)
        sys.exit(1)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.config import config

    return Path(str(config.db_path))


def ro(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def collect() -> dict:
    p = db_path()
    if not p.exists():
        return {"error": f"库不存在：{p}"}
    c = ro(p)
    one = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    today = int(datetime.datetime.combine(
        datetime.date.today(), datetime.time.min).timestamp() * 1000)
    out = {
        "db": str(p),
        "db_mb": round(p.stat().st_size / 1024 / 1024, 1),
        "messages": one("SELECT COUNT(*) FROM messages"),
        "user": one("SELECT COUNT(*) FROM messages WHERE role='user'"),
        "assistant": one("SELECT COUNT(*) FROM messages WHERE role='assistant'"),
        "proactive": one("SELECT COUNT(*) FROM messages WHERE role='proactive'"),
        "proactive_today": one("SELECT COUNT(*) FROM messages WHERE role='proactive' AND time>=?", today),
        "sessions": one("SELECT COUNT(*) FROM sessions"),
        "episodes_active": one("SELECT COUNT(*) FROM episodes WHERE status='active'"),
        "episodes_deleted": one("SELECT COUNT(*) FROM episodes WHERE status<>'active'"),
        "profile_active": one("SELECT COUNT(*) FROM user_profile WHERE status='active'"),
        "diaries": one("SELECT COUNT(*) FROM diaries"),
        "fts": one("SELECT COUNT(*) FROM messages_fts"),
    }
    out["fts_gap"] = out["messages"] - out["fts"]
    # 备份目录与 data/ 同级
    base = p.parent.parent / "backup"
    dirs = [d for d in base.iterdir() if d.is_dir()] if base.is_dir() else []
    out["backups"] = len(dirs)
    out["backup_mb"] = round(sum(f.stat().st_size for d in dirs for f in d.rglob("*") if f.is_file()) / 1024 / 1024, 1)
    try:
        out["disk_free_gb"] = round(shutil.disk_usage(str(p.parent)).free / 1024 ** 3, 1)
    except Exception:
        out["disk_free_gb"] = None
    c.close()
    return out


def main() -> None:
    data = collect()
    if "--json" in sys.argv:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if "error" in data:
        print("✗", data["error"])
        sys.exit(1)
    ok_fts = "✅" if data["fts_gap"] == 0 else f"⚠️ 差 {data['fts_gap']}"
    print(f"库      {data['db']}  ({data['db_mb']} MB)")
    print(f"消息    {data['messages']} 条 = 用户 {data['user']} + 桌宠 {data['assistant']} + 主动 {data['proactive']}")
    print(f"今天    proactive {data['proactive_today']} 条（上限 20）")
    print(f"会话    {data['sessions']}")
    print(f"事件    active {data['episodes_active']} / 已删 {data['episodes_deleted']}")
    print(f"画像    {data['profile_active']} 条 · 日记 {data['diaries']} 篇")
    print(f"FTS     {data['fts']} 行（对齐 {ok_fts}）")
    print(f"备份    {data['backups']} 份 / {data['backup_mb']} MB")
    print(f"磁盘    剩 {data['disk_free_gb']} GB")


if __name__ == "__main__":
    main()
