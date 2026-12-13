"""#84 卸载残留检查（只报告，不删东西）。

安装包卸载会带走 `{app}` 目录，但**用户数据是按设计留下的**：
`%APPDATA%\\DeskPet`（库、备份、配置、日志、人格卡）。这份脚本把"卸载后会留下什么"
列清楚，避免用户以为卸干净了、硬盘里还压着几个 G。

    python scripts/uninstall_residue.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _size_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total / 1024 / 1024


def main() -> int:
    appdata = Path(os.environ.get("APPDATA", "")) / "DeskPet"
    installs = [Path(r"D:\DeskPetNew"), Path(r"D:\DeskPet"),
                Path(os.environ.get("LOCALAPPDATA", "")) / "DeskPet"]

    print("卸载后会留下的东西：")
    if appdata.exists():
        parts = []
        for name in ("data", "logs", "web", "persona"):
            sub = appdata / name
            if sub.exists():
                parts.append(f"{name} {_size_mb(sub):.1f} MB")
        print(f"  · 用户数据 %-28s 合计 {_size_mb(appdata):.1f} MB  ({', '.join(parts) or '空'})"
              % str(appdata))
        print("    —— 库、备份、配置、人格卡都在这里；卸载**故意不删**，删了就是把记忆丢了")
    else:
        print("  · 用户数据目录不存在（可能从没装过）")

    for path in installs:
        if path.exists():
            print(f"  · 安装目录 {path} 仍在 → 说明卸载没跑完（正常卸载会删掉）")

    shadow = Path(os.environ.get("LOCALAPPDATA", "")) / "DeskPet"
    if shadow.exists():
        print(f"  · 影子副本 {shadow} （PyInstaller 有时会留）")

    print("\n想彻底清干净的话：先卸载 → 手动删 `%APPDATA%\\DeskPet`（确认不要那些记忆了）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
