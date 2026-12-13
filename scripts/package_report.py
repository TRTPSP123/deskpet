"""出包体积报告（#92）：安装包大小 + 解包目录里最占地方的几个文件。"""
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
OUT = Path(r"F:\deepseek哈尼斯  桌宠开发\设计\安装包体积报告.md")

installers = sorted((DIST / "installer").glob("DeskPet-Setup-*.exe"), key=lambda p: p.stat().st_mtime)
lines = ["# 安装包体积报告", "", f"生成时间：{datetime.now():%Y-%m-%d %H:%M}", ""]
for ins in installers:
    lines.append(f"- 安装包 `{ins.name}`：**{ins.stat().st_size / 1024 / 1024:.1f} MB**")
dirs = sorted((d for d in DIST.iterdir() if d.is_dir() and (d.name.startswith("dist_r") or d.name == "DeskPet")), reverse=True)
if dirs:
    d = dirs[0]
    files = [f for f in d.rglob("*") if f.is_file()]
    lines.append(f"- 解包目录 `{d.name}`：**{sum(f.stat().st_size for f in files) / 1024 / 1024:.1f} MB**（{len(files)} 个文件）")
    lines += ["", "| 最大的文件 | MB |", "|---|---|"]
    for size, f in sorted(((f.stat().st_size, f) for f in files), reverse=True)[:8]:
        lines.append(f"| `{f.relative_to(d)}` | {size / 1024 / 1024:.1f} |")
OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines[:5]))
