"""备份恢复演练（2026-11-21 加）。

备份这件事最怕"看起来有、其实打不开"。这个脚本做一次真演练：

1. 取 `backup/` 里最新的一份快照；
2. 复制到临时目录（**不动原库**）；
3. 打开它，跑一组完整性检查（`PRAGMA integrity_check`、关键表行数比对）；
4. 打印对比结果，退出码 0/1。

    python scripts/restore_drill.py            # 演练最新一份
    python scripts/restore_drill.py --all      # 逐份演练（慢，但能发现坏档）

只读 + 临时目录，跑完自动清理。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

TABLES = ("messages", "sessions", "episodes", "user_profile", "diaries", "messages_fts")


def appdata() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "DeskPet"


def counts(path: Path) -> dict:
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    out = {}
    for t in TABLES:
        try:
            out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception:
            out[t] = None
    out["integrity"] = c.execute("PRAGMA integrity_check").fetchone()[0]
    c.close()
    return out


def drills(dirs: list[Path], live: dict) -> int:
    bad = 0
    for d in dirs:
        snap = d / "deskpet.db"
        if not snap.exists():
            print(f"✗ {d.name}: 没有 deskpet.db")
            bad += 1
            continue
        tmp = Path(tempfile.mkdtemp(prefix="dp-drill-"))
        try:
            # 连 -wal 一起拷，否则会读到旧快照（11-21 踩过）
            for f in d.glob("deskpet.db*"):
                shutil.copy2(f, tmp / f.name)
            got = counts(tmp / "deskpet.db")
            ok = got["integrity"] == "ok"
            same = got["messages"] == live.get("messages")
            extra = "" if same else f"（现库 {live.get('messages')} 条）"
            flag = "✅" if ok else "✗"
            print(f"{flag} {d.name}: integrity={got['integrity']}, messages={got['messages']}{extra}")
            if not ok:
                bad += 1
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return bad


def main() -> None:
    base = appdata()
    live_db = base / "data" / "deskpet.db"
    backup_root = base / "backup"
    if not live_db.exists():
        print("✗ 找不到装机库", live_db)
        sys.exit(1)
    live = counts(live_db)
    dirs = sorted([d for d in backup_root.iterdir() if d.is_dir()], key=lambda d: d.stat().st_mtime, reverse=True)
    if not dirs:
        print("✗ 没有备份")
        sys.exit(1)
    target = dirs if "--all" in sys.argv else dirs[:1]
    print(f"现库 messages={live['messages']} integrity={live['integrity']}")
    bad = drills(target, live)
    print(f"\n演练 {len(target)} 份，失败 {bad} 份")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
