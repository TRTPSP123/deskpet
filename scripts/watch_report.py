"""长稳监测汇总：读 data/memwatch.csv，算出内存增长，判断 CMP-08 是否达标。

用法：
    python scripts/watch_report.py                # 汇总开发库
    python scripts/watch_report.py <csv路径>       # 指定文件（如 %APPDATA%\\DeskPet\\data\\memwatch.csv）

判定口径（CMP-08）：以启动后第一行为基线，末行相对基线增长 < 10% 为通过；
中途出现「服务中断」需要重跑，否则整段数据不可用。
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

DEFAULT = Path(__file__).resolve().parent.parent / "data" / "memwatch.csv"


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    if not path.exists():
        print(f"没找到 {path}，监测还没跑起来？")
        return

    with open(path, encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f)]

    if len(rows) < 2:
        print(f"{path} 只有 {len(rows)} 行，至少需要 2 行才能看增长。")
        return

    mems = [float(r["内存MB"]) for r in rows]
    base, last = mems[0], mems[-1]
    growth = (last - base) / base * 100 if base else 0
    degraded = sum(1 for r in rows if r.get("安全通道") != "ok")
    span_h = len(rows) - 1  # 默认 1 小时一行

    print(f"文件      {path}")
    print(f"记录条数  {len(rows)} 行（约 {span_h} 小时）")
    print(f"时间跨度  {rows[0]['时间']} → {rows[-1]['时间']}")
    print(f"内存      起始 {base:.1f}MB / 最低 {min(mems):.1f}MB / 最高 {max(mems):.1f}MB / 末次 {last:.1f}MB")
    print(f"增长率    {growth:+.1f}%（CMP-08 要求 < 10%）")
    print(f"安全通道  降级 {degraded} 次 / 共 {len(rows)} 次采样")
    print()
    print("结论：", "✅ CMP-08 通过" if growth < 10 else f"❌ CMP-08 未通过（增长 {growth:.1f}%）")


if __name__ == "__main__":
    main()
