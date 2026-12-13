# -*- coding: utf-8 -*-
"""从别处搬记忆 —— 命令行薄壳（真正的实现在 app/memory/importing.py）。

为什么要搬：这段逻辑放进 app/ 之后，装好的版本里「设置 → 从别处搬记忆」才用得上；
`scripts/` 不会被打进安装包，脚本只是给人手动跑的一种方式。

用法：
    python scripts/import_history.py --file 我的对话.jsonl            # 干跑
    python scripts/import_history.py --file 我的对话.jsonl --apply    # 真写（先拍快照）
    python scripts/import_history.py --dsh --skip-dev                # 从 ~/.dsh/sessions 扫
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.memory import importing as imp  # noqa: E402


def _ms(s: str) -> int:
    try:
        return int(time.mktime(time.strptime(s, "%Y-%m-%d")) * 1000)
    except Exception:  # noqa: BLE001
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="把别处导出的对话筛成桌宠的记忆")
    ap.add_argument("--file", help="对话文件（.jsonl / .json / .txt / .zstd）")
    ap.add_argument("--dsh", action="store_true", help="扫 ~/.dsh/sessions")
    ap.add_argument("--since", default="", help="只导这之后（YYYY-MM-DD）")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--skip-dev", action="store_true", help="跳过开发工作区的会话")
    ap.add_argument("--apply", action="store_true", help="真写库（默认只干跑）")
    args = ap.parse_args()

    items = []
    if args.dsh:
        root = Path(os.path.expanduser("~")) / ".dsh" / "sessions"
        for f in root.glob("*/*/session*.jsonl.zstd"):
            if args.skip_dev and imp.is_dev_workspace(str(f)):
                ws = imp.decode_ws(f.parent.parent.name)
                print(f"跳过开发工作区：{ws}")
                continue
            got = imp.load_any(str(f))
            print(f"读 {f.parent.name[:8]}：{sum(1 for x in got if x['role']=='user')} 句")
            items.extend(got)
    elif args.file:
        items = imp.load_any(args.file)
        print(f"读 {Path(args.file).name}：{sum(1 for x in items if x['role']=='user')} 句")
    else:
        ap.print_help()
        return 2

    cands = imp.plan(items, since_ms=_ms(args.since), limit=args.limit)
    print(f"读入 {len(items)} 句；可立事件 {len(cands)} 条")
    for c in cands:
        print(f"  - [{c['tag'] or '—'}] {c['text']}")
    if not args.apply:
        print("这是干跑。确认没问题再加 --apply（会先拍一份快照）。")
        return 0
    snap = imp.snapshot()
    if snap:
        print("快照：", snap)
    created, skipped = imp.apply(cands)
    print(f"已写入 {created} 条事件（跳过重复 {skipped} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
