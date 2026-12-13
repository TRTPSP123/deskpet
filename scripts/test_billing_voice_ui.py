"""花费展示 + 音色可收起 + 提示音效 UI 测试（2026-12-01）。"""
import json
import sys
from playwright.sync_api import sync_playwright

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))


VOICE_SYSTEM = {"id": "system", "label": "系统语音", "hint": "", "has_key": True, "ok": True, "speaker": "", "voices": []}
VOICE_DOU = {"id": "doubao", "label": "豆包语音", "hint": "", "has_key": False, "ok": False, "speaker": "", "voices": []}
VOICE_BAILIAN = {"id": "bailian", "label": "阿里百炼", "hint": "", "has_key": True, "ok": True,
                 "speaker": "longanhuan_v3.1",
                 "voices": [{"id": "longanhuan_v3.1", "label": "龙安欢 v3.1"},
                            {"id": "xunanchuan_v3.1", "label": "许南川"}]}


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 620, "height": 1100})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))

        def voice_route(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"providers": [VOICE_SYSTEM, VOICE_DOU, VOICE_BAILIAN], "active": "bailian"}))

        pg.route("**/api/voice/status", voice_route)
        pg.goto("http://127.0.0.1:8600/", wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(900)
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip"):
            if pg.locator(sel).count() and pg.locator(sel).is_visible():
                pg.locator(sel).click()
                pg.wait_for_timeout(200)
        pg.evaluate("""() => { ['genderPick','stylePick'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on'); }); }""")
        pg.click("#settingsBtn")
        pg.wait_for_timeout(900)

        # ---- 1. 花费展示 ----
        box = pg.locator('.pref-info-box[data-info="billing.info"]')
        check("花费展示项存在", box.count() == 1)
        txt = box.inner_text() if box.count() else ""
        check("显示今日花费（估算）", "今日花费（估算）" in txt and "¥" in txt, txt[:60].replace("\n", " "))
        check("显示历史总花费（估算）", "历史总花费（估算）" in txt, txt[:80].replace("\n", " "))
        check("显示调用次数", "次调用" in txt)
        check("明确标注仅供参考", "仅供参考" in txt and "控制台" in txt)
        rt = pg.evaluate("window.__runtimeSettings && window.__runtimeSettings.billing")
        check("花费数据来自接口 runtime", bool(rt and "today" in rt and "total" in rt))

        # ---- 2. 音色面板可展开可收起 ----
        pg.wait_for_selector(".voice-picker .model-prov", timeout=8000)
        fold = pg.locator('.model-fold[data-voice-fold="bailian"]')
        check("百炼语音有展开按钮", fold.count() == 1)
        check("音色面板默认收起", pg.locator(".voice-picker .voice-speaker-form").count() == 0)
        check("按钮初始显示展开", fold.inner_text() == "展开")
        fold.click()
        pg.wait_for_timeout(300)
        check("点展开后音色面板出现", pg.locator(".voice-picker .voice-speaker-form").count() == 1)
        check("展开后按钮变收起", pg.locator('.model-fold[data-voice-fold="bailian"]').inner_text() == "收起")
        # 下拉选 + 确定后仍保持可见（不自动收），用户自己再点收起
        sel = pg.locator('.voice-select[data-voice-select="bailian"]')
        sel.select_option("xunanchuan_v3.1")
        pg.wait_for_timeout(150)
        confirm = pg.locator('.voice-confirm[data-voice-confirm="bailian"]')
        check("预选后出现确定按钮", confirm.is_visible())
        confirm.click()
        pg.wait_for_timeout(200)
        check("确定后面板仍在（用户自己收）", pg.locator(".voice-picker .voice-speaker-form").count() == 1)
        pg.locator('.model-fold[data-voice-fold="bailian"]').click()
        pg.wait_for_timeout(250)
        check("再点收起后音色面板消失", pg.locator(".voice-picker .voice-speaker-form").count() == 0)

        # ---- 3. 提示音效开关可用 ----
        rows = pg.evaluate("""() => Array.from(document.querySelectorAll('.pref-row')).map(function(r){
            var l=r.querySelector('.pref-label'); return {label:l?l.textContent:'', disabled:r.classList.contains('disabled')}; })""")
        se = [r for r in rows if r["label"] == "提示音效"]
        check("提示音效设置项存在", len(se) == 1)
        check("提示音效不再标即将支持", se and not se[0]["disabled"])
        check("有音效播放函数", pg.evaluate("typeof window.playNotifyTone === 'function' || typeof playNotifyTone === 'function'")
              or pg.evaluate("typeof playNotifyTone === 'function'") is True)

        check("页面零 JS 错误", not errs, errs[:2])
        b.close()

    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
