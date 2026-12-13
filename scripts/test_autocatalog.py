"""目录自动更新测试（2026-12-01）：解析器、缓存、接口。"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from app.core import autocatalog as ac

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))


def main():
    # 1. 解析器：真实官方页面
    try:
        v = ac.parse_doubao_voices(ac._get(ac.URLS["doubao_voices"]))
        if len(v) < 50:           # 官方页首次可能给空壳，重试
            time.sleep(1)
            v = ac.parse_doubao_voices(ac._get(ac.URLS["doubao_voices"]))
        check("豆包音色解析出 >=150 个", len(v) >= 150, "%d 个" % len(v))
        check("豆包音色带中文名", any("团子" in x or "Vivi" in x for x in v.values()),
              str(list(v.items())[:2]))
    except Exception as e:
        check("豆包音色解析出 >=150 个", False, type(e).__name__)
        check("豆包音色带中文名", False, "抓取失败")
    try:
        html = ac._get(ac.URLS["deepseek_price"])
        p = ac.parse_deepseek_price(html)
        check("DeepSeek 价格解析出两家", set(p) >= {"deepseek-flash", "deepseek-v4-pro"}, str(list(p)))
        check("flash 空闲入价 ≈1.08", abs(p["deepseek-flash"]["in"] - 1.08) < 0.05, str(p.get("deepseek-flash")))
        check("pro 与 flash 价格不同", p["deepseek-v4-pro"]["in"] > p["deepseek-flash"]["in"])
    except Exception as e:
        check("DeepSeek 价格解析出两家", False, type(e).__name__)
        check("flash 空闲入价 ≈1.08", False)
        check("pro 与 flash 价格不同", False)

    # 2. 缓存读写：缓存优先，坏了回退
    from app import settings_store as st
    from app.voice import tts
    st.set("catalog.voices.doubao", json.dumps({"test_voice": "测试音色"}, ensure_ascii=False))
    got = ac.cached_voices("doubao", {"fallback": "内置"})
    check("缓存音色优先于内置", "test_voice" in got and "fallback" not in got)
    st.set("catalog.voices.doubao", "{坏掉的json")
    got = ac.cached_voices("doubao", {"fallback": "内置"})
    check("缓存坏了回退内置", "fallback" in got)
    st.set("catalog.voices.doubao", "")

    # 3. refresh 全链路（真抓一次写缓存）
    r = ac.refresh(force=True)
    check("refresh 返回豆包数量", isinstance(r.get("doubao_voices"), int) and r["doubao_voices"] >= 50, str(r.get("doubao_voices")))
    check("refresh 返回 DeepSeek 价格", isinstance(r.get("deepseek_price"), dict), str(r.get("deepseek_price")))
    check("refresh 记了状态", ac.status().get("at", "").startswith("2026"), str(ac.status()))

    # 4. 价格缓存被 billing 采用
    from app.core import billing
    st.set("catalog.prices.deepseek", json.dumps({"deepseek-flash": {"in": 9.99, "cache": 0.5, "out": 20.0}}))
    import datetime
    t = datetime.datetime(2026, 12, 1, 13, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))  # 空闲
    price = billing.price_of("deepseek-flash", t)
    check("自动抓的价格被采用", abs(price[0] - 9.99) < 0.01, str(price))
    st.set("catalog.prices.deepseek", "")

    # 5. HTTP 接口
    try:
        httpx.get("http://127.0.0.1:8600/api/health", timeout=2)
        s = httpx.get("http://127.0.0.1:8600/api/settings", timeout=5).json()
        check("设置接口带 catalog 状态", "catalog" in s.get("runtime", {}), str(s.get("runtime", {}).get("catalog", {}))[:80])
        r = httpx.post("http://127.0.0.1:8600/api/settings/refresh-catalog", timeout=60)
        check("立即更新接口可用", r.status_code == 200 and r.json().get("ok"), str(r.json())[:120])
    except Exception as e:
        check("设置接口带 catalog 状态", False, type(e).__name__)
        check("立即更新接口可用", False, "服务没起")

    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
