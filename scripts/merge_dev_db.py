"""把开发态数据库并入打包版数据库（一次性迁移）。

背景：昨晚（2026-11-17 00:24）用户是在开发态里聊的，数据落在项目 `data/deskpet.db`；
今天开始用打包版，数据落在 `%APPDATA%\\DeskPet\\data\\deskpet.db`。两个库互不相通，
于是出现「昨天聊过的书今天就不记得」——数据没丢，是加载路径不同。

用法（先关掉 DeskPet.exe）：
    python scripts/merge_dev_db.py            # 只报告，不写
    python scripts/merge_dev_db.py --apply    # 真合并
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DEV = Path(__file__).resolve().parent.parent / "data" / "deskpet.db"
APP = Path.home() / "AppData" / "Roaming" / "DeskPet" / "data" / "deskpet.db"

# 要搬的表（按依赖顺序）
TABLES = [
    "sessions",
    "messages",
    "episodes",
    "summaries",
    "profile_cards",
    "entity_cards",
    "safety_events",
    "settings",
]
# 这些表主键是自增/单列，用 INSERT OR IGNORE 合并
FTS_TABLE = "messages_fts"


def main() -> None:
    apply = "--apply" in sys.argv
    if not DEV.exists() or not APP.exists():
        print(f"缺库：dev={DEV.exists()} app={APP.exists()}")
        return

    print(f"源 {DEV} ({DEV.stat().st_size//1024} KB)")
    print(f"目标 {APP} ({APP.stat().st_size//1024} KB)")
    if not apply:
        print("\n当前是预演模式，加 --apply 才写。\n")

    con = sqlite3.connect(APP)
    con.execute("ATTACH DATABASE ? AS dev", (str(DEV),))

    for t in TABLES:
        try:
            before = con.execute(f"SELECT count(*) FROM main.{t}").fetchone()[0]
            src = con.execute(f"SELECT count(*) FROM dev.{t}").fetchone()[0]
        except sqlite3.OperationalError as e:
            print(f"跳过 {t}：{e}")
            continue
        if apply:
            # 两边版本可能不同（比如新加了 source 列），按列名交集复制，别用 SELECT *
            cols_main = [r[1] for r in con.execute(f"PRAGMA main.table_info({t})")]
            cols_dev = [r[1] for r in con.execute(f"PRAGMA dev.table_info({t})")]
            cols = [c for c in cols_main if c in cols_dev]
            if not cols:
                print(f"  跳过 {t}：没有公共列")
                continue
            collist = ",".join(cols)
            try:
                con.execute(
                    f"INSERT OR IGNORE INTO main.{t}({collist}) "
                    f"SELECT {collist} FROM dev.{t}"
                )
            except sqlite3.OperationalError as e:
                print(f"  合并 {t} 失败：{e}")
                continue
        after = con.execute(f"SELECT count(*) FROM main.{t}").fetchone()[0]
        print(f"{t:16s} 目标 {before:5d} + 源 {src:5d} → {after:5d}")

    # FTS 索引跟着消息走，缺了会导致跨会话搜不到
    if apply:
        try:
            con.execute(
                f"INSERT OR IGNORE INTO main.{FTS_TABLE}(search_text, message_id) "
                f"SELECT search_text, message_id FROM dev.{FTS_TABLE}"
            )
            print("messages_fts     已补齐")
        except sqlite3.OperationalError as e:
            print(f"  FTS 合并失败（可忽略，重启后可重建）：{e}")

    if apply:
        con.commit()
        print("\n已写入。")
    con.execute("DETACH DATABASE dev")
    con.close()


if __name__ == "__main__":
    main()
