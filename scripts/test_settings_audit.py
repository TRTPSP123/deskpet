"""设置项清点测试（2026-12-01）：默认收起、无重复入口、布局合理。
- 各家模型默认全部收起
- 底部「大模型接入/接上大脑」旧按钮已删（前面已有各家模型设置）
- 性别/长相只在前面出现一次，底部不再有重复的形象选择
- 没有重复 key 的设置项
"""
import sys
from playwright.sync_api import sync_playwright

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 620, "height": 1100})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:8600/", wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(900)
        # 首启弹层
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip"):
            if pg.locator(sel).count() and pg.locator(sel).is_visible():
                pg.locator(sel).click()
                pg.wait_for_timeout(200)
        pg.evaluate("""() => { ['genderPick','stylePick'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on'); }); }""")
        pg.click("#settingsBtn")
        pg.wait_for_timeout(900)

        # 1. 底部旧入口已删
        check("旧的「接上大脑/换key」按钮已删", pg.locator("#onboardBtn").count() == 0)
        check("底部重复的 genderSel 已删", pg.locator("#genderSel").count() == 0)

        # 2. 设置项无重复 key
        keys = pg.evaluate("""() => Array.from(document.querySelectorAll('.pref-row'))
            .map(function(r){ var s=r.querySelector('.pref-label'); return s?s.textContent:''; })""")
        dup = [k for k in set(keys) if k and keys.count(k) > 1]   # 忽略空标签（隐藏字段没有 label）
        check("设置项标签无重复", not dup, str(dup[:5]))
        check("性别只出现一次", keys.count("性别") == 1, "出现 %d 次" % keys.count("性别"))
        check("长相只出现一次", keys.count("长相") == 1, "出现 %d 次" % keys.count("长相"))

        # 3. 各家模型默认全收起（模型子项不可见）
        pg.wait_for_selector(".model-picker .model-prov", timeout=8000)
        model_children = pg.locator(".model-picker:not(.voice-picker) .model-child").count()
        check("各家文字模型默认收起", model_children == 0, "%d 个子项可见" % model_children)
        folds = pg.locator(".model-picker:not(.voice-picker) .model-fold")
        check("每家仍有展开按钮", folds.count() >= 5, "%d 个" % folds.count())
        # 点开一家已接通的才展开模型（灰家展开的是填 key 框）
        on_fold = pg.locator(".model-picker:not(.voice-picker) .model-prov-line").filter(
            has=pg.locator(".model-dot.on")).first.locator(".model-fold")
        if on_fold.count():
            on_fold.click()
            pg.wait_for_timeout(300)
            nchild = pg.locator(".model-picker:not(.voice-picker) .model-child").count()
            check("点开后该家模型展开", nchild > 0, "%d 个子项" % nchild)
        else:
            # 没有任何接通厂家时，点开灰家应出现填 key 框（也是有效展开）
            folds.first.click()
            pg.wait_for_timeout(300)
            check("点开后该家模型展开", pg.locator(".model-picker:not(.voice-picker) .model-key-form").count() > 0,
                  "灰家展开填 key 框")

        # 4. 语音面板：Key 填写框默认收起（音色操作框是接通后常驻的，不算展开项）
        pg.wait_for_selector(".voice-picker .model-prov", timeout=8000)
        check("语音 Key 填写框默认收起", pg.locator(".voice-picker .voice-key-form").count() == 0,
              "%d 个 Key 框可见" % pg.locator(".voice-picker .voice-key-form").count())

        check("页面零 JS 错误", not errs, errs[:2])
        b.close()

    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
