"""检查整合版文档里的相对链接是否都指向存在的文件（#73）。

用法：
    python scripts/check_doc_links.py            # 默认扫 F:\\deepseek哈尼斯  桌宠开发\\整合版
    python scripts/check_doc_links.py --dir D:\\some\\docs
退出码：0 全好；1 有失效链接。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DEFAULT_DOCS = Path(r"F:\deepseek哈尼斯  桌宠开发\整合版")
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(DEFAULT_DOCS))
    args = ap.parse_args()
    docs = Path(args.dir)

    if not docs.exists():
        print(f"目录不存在：{docs}")
        return 1

    bad: list[str] = []
    n = 0
    for md in sorted(docs.glob("*.md")):
        text = md.read_text(encoding="utf-8")
        for m in LINK.finditer(text):
            target = m.group(1).split("#")[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            n += 1
            if not (docs / target).exists():
                bad.append(f"{md.name} -> {target}")

    print(f"检查 {n} 个相对链接，失效 {len(bad)} 个")
    for b in bad:
        print("  x", b)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
