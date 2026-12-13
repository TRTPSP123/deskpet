"""机器人形态前端冒烟：打开页面 → 进机器人形态 → 关键结构 / 接口 / 表情切换 / 互动。
用 Playwright 驱动系统 Edge，访问运行中的开发服务或安装版前端（127.0.0.1:8600）。
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"


def main():
    checks, errs = {}, []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 420, "height": 820})
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE, wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(2000)

        # 强制显示机器人按钮 + 进入机器人形态（绕过 hidden）
        pg.evaluate("""() => {
          var btn = document.getElementById('robotBtn');
          if (btn) btn.hidden = false;
          var rm = document.getElementById('robotMode');
          if (rm) { rm.hidden = false; }
        }""")
        pg.wait_for_timeout(800)

        checks["两只眼都在"] = pg.locator(".reye-ball").count() == 2
        checks["两条眉毛都在"] = pg.locator(".reye-brow").count() == 2
        checks["没有嘴"] = pg.locator("#robotMouth, .mouth-shape").count() == 0
        checks["引擎接口齐全"] = pg.evaluate("""() => ['robotMood','robotSetMood','robotSetActivity',
            'robotSentenceEnd','robotImpact','robotStartEyes','robotStopEyes','robotDebug']
            .every(function (k) { return typeof window[k] === 'function'; })""")

        # 切表情：引擎内部状态要跟上，且眉毛路径真的在变
        shapes = []
        for mood in ["happy", "angry", "low", "laugh"]:
            pg.evaluate("(m) => window.robotMood(m, true, 0.9)", mood)
            pg.wait_for_timeout(1200)
            d = pg.evaluate("window.robotDebug()")
            shapes.append((mood, d["mood"] == mood, pg.evaluate("document.getElementById('ballL').getAttribute('d')")))
        checks["4 种表情都切到位"] = all(ok for _, ok, _ in shapes)
        checks["每种表情眼形不一样"] = len({s for _, _, s in shapes}) == 4

        # 连戳 3 次翻脸
        pg.evaluate("window.robotMood('calm', true, 0)")
        pg.wait_for_timeout(900)
        pg.evaluate("""() => {
          var f = document.getElementById('robotFace');
          for (var i = 0; i < 3; i++) {
            f.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:100,clientY:100}));
            f.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,clientX:100,clientY:100}));
          }
        }""")
        pg.wait_for_timeout(120)
        react = pg.evaluate("window.robotDebug().react")
        checks["连戳 3 次翻脸"] = react in ("angry", "wink")

        # 页面自己会动：1 秒内眼形或视线至少变一次
        a = pg.evaluate("window.robotDebug()")
        pg.wait_for_timeout(1000)
        c = pg.evaluate("window.robotDebug()")
        checks["待机时也在动"] = (a["tx"], a["ty"], a["dL"]) != (c["tx"], c["ty"], c["dL"])

        b.close()

    for k, v in checks.items():
        print(("PASS ✅ " if v else "FAIL ❌ ") + k)
    print("页面JS错误:", errs[:5] if errs else "无")
    ok = all(checks.values()) and not errs
    print("结果:", "PASS ✅" if ok else "需检查 ⚠️")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
