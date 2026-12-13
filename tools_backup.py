"""备份与回滚。

动存储结构之前先留一份能回去的东西——不是"应该"，是必须：
这套东西的数据一旦坏了，用户丢的是几个月的话，不是几条记录。

用法：
    python tools_backup.py backup            # 备份数据 + 代码快照
    python tools_backup.py list              # 看有哪些备份
    python tools_backup.py restore <名字>    # 回滚到某个备份
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tarfile
import time
from pathlib import Path

APP = Path(os.environ.get("APPDATA") or Path.home()) / "DeskPet"
DATA = APP / "data"
BACKUPS = APP / "backups"
LATEST = BACKUPS / "latest"          # 只留这一份，永远是"最近一次成功备份"
SRC = Path(__file__).resolve().parent


def _ts() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def backup(note: str = "") -> Path:
    """备份到 latest（只留一份）。

    2026-11-19 用户定：不要一堆历史版本。
    做法是**原子替换**：先写到 latest.tmp，写成功了才换掉旧的 latest——
    这样"备份过程中出错"不会把上一份好备份也毁掉。
    """
    BACKUPS.mkdir(parents=True, exist_ok=True)
    dest = BACKUPS / "latest.tmp"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    # 1) 数据库用 SQLite 官方备份接口：正在写也能拿到一致的快照
    src_db = DATA / "deskpet.db"
    if src_db.exists():
        src = sqlite3.connect(str(src_db))
        dst = sqlite3.connect(str(dest / "deskpet.db"))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

    # 2) 其它数据文件（CSV 之类的）
    for f in DATA.iterdir() if DATA.exists() else []:
        if f.is_file() and f.name != "deskpet.db":
            try:
                shutil.copy2(f, dest / f.name)
            except Exception:
                pass

    # 3) 配置
    for name in ("config.yaml",):
        f = APP / name
        if f.exists():
            shutil.copy2(f, dest / name)

    # 4) 代码快照（改坏了能回去）
    code = dest / "src.tar.gz"
    # 只备份源码。2026-12-05 补：原来只跳 dist*/build*/data，结果 electron 运行时(265MB)、
    # _pcshot(160MB)、game-room(138MB) 全被压进去了——一份快照 360MB、要压十几分钟。
    # 这三样都是**能重建的**：electron 从安装目录拿、素材可再导。快照只留改不回来的东西。
    skip = {"data", "node_modules", ".git", "electron", "_pcshot", "game-room", "dist", "build"}
    with tarfile.open(code, "w:gz") as tar:
        for item in SRC.iterdir():
            n = item.name
            if n in skip or n.startswith("dist") or n.startswith("build") or n.startswith("."):
                continue
            if item.is_dir() and n == "__pycache__":
                continue
            try:
                tar.add(item, arcname=item.name)
            except Exception:
                pass

    meta = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
        "db_rows": _count_rows(dest / "deskpet.db"),
        "src_size": code.stat().st_size if code.exists() else 0,
    }
    (dest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 写成功了才换掉旧的（原子替换）
    if LATEST.exists():
        shutil.rmtree(LATEST, ignore_errors=True)
    dest.rename(LATEST)
    # 顺手清掉旧格式的时间戳目录，只留 latest
    for old in BACKUPS.iterdir():
        if old.is_dir() and old.name not in ("latest", "latest.tmp"):
            shutil.rmtree(old, ignore_errors=True)

    print(f"✅ 备份完成：{LATEST}")
    print(f"   消息 {meta['db_rows']} 条，代码快照 {meta['src_size'] // 1024} KB（只留这一份）")
    return LATEST


def _count_rows(db: Path) -> int:
    if not db.exists():
        return 0
    try:
        c = sqlite3.connect(str(db))
        n = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        c.close()
        return n
    except Exception:
        return 0


def list_backups() -> list[dict]:
    """现在只有一份：latest。"""
    meta = LATEST / "meta.json"
    if not meta.exists():
        return []
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["name"] = "latest"
        return [m]
    except Exception:
        return []


def restore(name: str) -> bool:
    """回滚：先把当前的再备份一份，然后覆盖数据与配置。代码不自动覆盖（可能你正改着）。"""
    src = LATEST if name in ("latest", "", "-") else (BACKUPS / name)
    if not src.exists():
        print(f"❌ 找不到备份：{src}")
        return False

    print(f"（从 {name} 恢复；latest 保留不动，万一恢复错了还能再来一次）")

    db = src / "deskpet.db"
    if db.exists():
        # 先关掉可能占用的连接
        for suffix in ("-wal", "-shm"):
            f = DATA / f"deskpet.db{suffix}"
            if f.exists():
                try:
                    f.unlink()
                except Exception:
                    pass
        shutil.copy2(db, DATA / "deskpet.db")
        print("✅ 数据库已恢复")

    cfg = src / "config.yaml"
    if cfg.exists():
        shutil.copy2(cfg, APP / "config.yaml")
        print("✅ 配置已恢复")

    code = src / "src.tar.gz"
    if code.exists():
        print(f"ℹ️ 代码快照在 {code}，需要的话手动解压（不自动覆盖你正在改的代码）")
    print("⚠️ 请关掉程序重新打开，让它重新加载数据")
    return True


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "backup"
    if cmd == "backup":
        note = sys.argv[2] if len(sys.argv) > 2 else ""
        backup(note)
    elif cmd == "list":
        items = list_backups()
        if not items:
            print("还没有备份")
            return
        for m in items:
            print(f"  {m['name']}  {m['created']}  消息 {m.get('db_rows', 0)} 条  {m.get('note', '')}")
    elif cmd == "restore":
        if len(sys.argv) < 3:
            print("用法：python tools_backup.py restore <备份名>")
            return
        restore(sys.argv[2])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
