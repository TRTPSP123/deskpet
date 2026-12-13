"""DeepSeek 分时段计价测试（2026-12-01）：高峰翻倍、工作日/周末、各模型。"""
import datetime
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core import billing

results = []
def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))

def bj(y, m, d, h, mi=0):
    return datetime.datetime(y, m, d, h, mi, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))

def main():
    # 北京时间 2026-12-01 是周二
    peak = billing.price_of("deepseek-flash", bj(2026, 12, 1, 10))    # 09-12 高峰
    off  = billing.price_of("deepseek-flash", bj(2026, 12, 1, 13))    # 空闲
    check("工作日 10:00 判为高峰", billing.is_peak_hour(bj(2026,12,1,10)))
    check("工作日 13:00 判为空闲", not billing.is_peak_hour(bj(2026,12,1,13)))
    check("高峰价是空闲的 2 倍（输入）", abs(peak[0] - off[0]*2) < 0.01, "%s vs %s" % (peak[0], off[0]))
    check("高峰价是空闲的 2 倍（输出）", abs(peak[2] - off[2]*2) < 0.01, "%s vs %s" % (peak[2], off[2]))
    check("v4-pro 也分时段", billing.price_of("deepseek-v4-pro", bj(2026,12,1,10))[0] > off[0])
    check("周末全天不算高峰", not billing.is_peak_hour(bj(2026,12,5,10)) and not billing.is_peak_hour(bj(2026,12,6,15)))
    check("豆包不分时段", billing.price_of("doubao-seed-character-260628", bj(2026,12,1,10))
          == billing.price_of("doubao-seed-character-260628", bj(2026,12,1,13)))
    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1

if __name__ == "__main__":
    sys.exit(main())
