"""统计 100 条台账的完成度（#78）。"""
import re, sys
from pathlib import Path

LEDGER = Path(r"F:\deepseek哈尼斯  桌宠开发\待办与路线-20261120.md")
text = LEDGER.read_text(encoding="utf-8")
rows = [l for l in text.splitlines() if re.match(r"^\|\s*\d+\s*\|", l)]
done = [l for l in rows if "✅" in l]
part = [l for l in rows if "🟡" in l]
todo = [l for l in rows if "⬜" in l]
print(f"台账 {len(rows)} 行：完成 {len(done)}，部分 {len(part)}，未做 {len(todo)}")
if todo:
    nums = [re.match(r"^\|\s*(\d+)", l).group(1) for l in todo]
    print("未做:", " ".join(nums))
sys.exit(0)
