"""设置面板的模型状态点 + 就地填 key 流程验证。

用 Playwright 拦截 /api/onboarding/models 与 /api/onboarding/models/discover，
这样不用真 key、不烧额度，也能把「灰→填→验证→亮→收起→再失效→再灰」全走一遍。
"""
import json
import re
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
PROVIDERS = [
    {"id": "deepseek", "label": "DeepSeek", "has_key": False, "ok": False, "count": 2, "default_model": "deepseek-flash"},
    {"id": "ark", "label": "豆包（火山方舟）", "has_key": True, "ok": True, "count": 2, "default_model": "doubao-seed-character-260628"},
]
MODELS = [
    {"key": "deepseek:deepseek-flash", "label": "DeepSeek（基础·便宜）", "provider": "deepseek", "ok": False, "has_key": False, "reason": "没填 API Key", "tier": "基础·便宜", "skill": "快又便宜，日常首选"},
    {"key": "deepseek:deepseek-v4-pro", "label": "DeepSeek（旗舰·强）", "provider": "deepseek", "ok": False, "has_key": False, "reason": "没填 API Key", "tier": "旗舰·强"},
    {"key": "ark:doubao-seed-character-260628", "label": "豆包（基础·角色型）", "provider": "ark", "ok": True, "has_key": True, "reason": "", "tier": "基础·角色型", "skill": "角色对话，说话干净"},
]
results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS ✅ " if ok else "FAIL ❌ ") + name + (" | " + extra if extra else ""))


def main():
    state = {"models": json.loads(json.dumps(MODELS)), "providers": json.loads(json.dumps(PROVIDERS)),
             "check_ok": False, "checks": 0}
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 500, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))

        def models_route(route):
            # 精确匹配：discover 是另一条接口，别让它被这里的 glob 抢走
            if route.request.url.rstrip("/").endswith("/models/discover"):
                return discover_route(route)
            state["models_hits"] = state.get("models_hits", 0) + 1
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"models": state["models"], "providers": state["providers"], "active": "ark:doubao-seed-character-260628"}))

        def discover_route(route):
            state["checks"] += 1
            body = json.loads(route.request.post_data or "{}")
            if state["check_ok"] and body.get("api_key"):
                state["models"][0]["ok"] = True
                state["models"][0]["has_key"] = True
                state["models"][0]["reason"] = ""
                state["providers"][0]["ok"] = True
                state["providers"][0]["has_key"] = True
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "message": "通了，找到 2 个模型", "models": ["deepseek-flash", "deepseek-v4-pro"]}))
            else:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": False, "message": "key 不对或没权限，回控制台重新复制一次"}))

        pg.route(re.compile(r"/api/onboarding/models$"), models_route)
        pg.route(re.compile(r"/api/onboarding/models/discover$"), discover_route)
        pg.goto(BASE, wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(1200)
        pg.click("#settingsBtn")
        pg.wait_for_timeout(700)

        # 1. 没 key 的厂家只露一行；有 key 的展开模型
        pg.wait_for_selector(".model-picker .model-prov", timeout=8000)
        heads = pg.locator(".model-picker .model-prov")
        check("每家一行状态点", heads.count() >= 2, "%d 家" % heads.count())
        check("默认全收起（无子项可见）", pg.locator(".model-picker .model-child").count() == 0)
        # 默认收起后要点开绿家才能看到模型
        pg.locator('.model-fold[data-fold="ark"]').click()
        pg.wait_for_timeout(250)
        check("没 key 的厂家不铺开模型", pg.locator('.model-opt[data-model^="deepseek:"]').count() == 0)
        check("点开有 key 的厂家列出文字模型", pg.locator('.model-opt[data-model^="ark:"]').count() >= 1)
        check("模型标注基础/旗舰", "角色型" in (pg.locator('.model-opt[data-model="ark:doubao-seed-character-260628"] .model-opt-hint').inner_text() or ""))
        check("模型显示名称和擅长", "角色对话" in (pg.locator('.model-opt[data-model="ark:doubao-seed-character-260628"] .model-opt-name').inner_text() or ""))
        classes = [heads.nth(i).locator(".model-dot").get_attribute("class") for i in range(heads.count())]
        check("绿点/灰点都在", any("on" in c for c in classes) and any("off" in c for c in classes), str(classes))

        # 2. 每家都有展开/收起按钮；收起 ark、点灰的 deepseek → 冒出填写框
        check("每家都有展开/收起按钮", pg.locator(".model-fold").count() == heads.count())
        pg.locator('.model-fold[data-fold="ark"]').click()   # 先收起前面展开的
        pg.wait_for_timeout(200)
        pg.locator('.model-prov[data-provider="deepseek"]').click()
        pg.wait_for_timeout(300)
        forms = pg.locator(".model-picker:not(.voice-picker) .model-key-form")
        check("点灰厂家展开 API 输入框", forms.count() == 1, "%d 个" % forms.count())
        check("填写框对应点开的厂家", "DeepSeek" in (forms.first.locator(".model-key-title").inner_text() or ""))

        # 3. 空 key 拦截
        pg.locator(".model-picker:not(.voice-picker) .model-key-btn").first.click()
        pg.wait_for_timeout(150)
        msg = pg.locator(".model-picker:not(.voice-picker) .model-key-msg").first.inner_text()
        check("空 key 被拦下", "粘" in msg and state["checks"] == 0, msg)

        # 4. 错 key → 保持灰色和输入框
        pg.locator(".model-picker:not(.voice-picker) .model-key-input").first.fill( "bad-key-123")
        pg.locator(".model-picker:not(.voice-picker) .model-key-btn").first.click()
        pg.wait_for_timeout(350)
        msg = pg.locator(".model-picker:not(.voice-picker) .model-key-msg").first.inner_text()
        check("验证失败保持灰色 + 保留填写框", state["checks"] == 1 and "不对" in msg and pg.locator(".model-picker:not(.voice-picker) .model-key-form").count() == 1, msg)

        # 5. 对 key → 点亮、输入框收起、该家模型展开
        state["check_ok"] = True
        pg.locator(".model-picker:not(.voice-picker) .model-key-input").first.fill( "sk-real-key")
        pg.locator(".model-picker:not(.voice-picker) .model-key-btn").first.click()
        pg.wait_for_timeout(800)
        head = pg.locator('.model-prov[data-provider="deepseek"] .model-dot')
        check("验证通过后变绿", "on" in (head.get_attribute("class") or ""), head.get_attribute("class"))
        check("亮了以后填写框不再显示", pg.locator(".model-picker:not(.voice-picker) .model-key-form").count() == 0)
        check("通了以后展开该家文字模型", pg.locator('.model-opt[data-model="deepseek:deepseek-flash"]').count() == 1)

        # 6. 后来失效 → 再变灰，点开又能填新 key
        state["providers"][0]["ok"] = False
        state["models"][0]["ok"] = False
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_timeout(1000)
        pg.click("#settingsBtn")
        pg.wait_for_timeout(700)
        pg.wait_for_selector('.model-prov[data-provider="deepseek"]', timeout=8000)
        head = pg.locator('.model-prov[data-provider="deepseek"] .model-dot')
        check("失效后重新变灰", "off" in (head.get_attribute("class") or ""))
        pg.locator('.model-prov[data-provider="deepseek"]').click()
        pg.wait_for_timeout(300)
        check("失效的点开又能填新 key", pg.locator(".model-picker:not(.voice-picker) .model-key-form").count() == 1)
        pg.locator('.model-fold[data-fold="deepseek"]').click()
        pg.wait_for_timeout(250)
        check("展开按钮能收起", pg.locator(".model-picker:not(.voice-picker) .model-key-form").count() == 0)

        check("页面零 JS 错误", not errs, str(errs[:2]))
        b.close()

    print("\n合计: %d/%d 通过" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
