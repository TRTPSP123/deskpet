"""语音面板 + 动态模型发现 UI 测试（2026-12-01）。
用 Playwright + mock 接口，覆盖：
- 接通后列出账号实际返回的模型（不再硬编码）
- 没接通的灰点展开填 Key，验证通了变绿、收起
- 语音厂家：灰点填 Key，接通后显示音色下拉 + 手动填 ID
- 下拉选音色生效、手动填 ID 更换生效、输入框清空
- 说明文档默认收起、可展开
"""
import json
import re
import sys

from playwright.sync_api import sync_playwright

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))


MODELS = [
    {"key": "kimi:k2-real-1", "label": "Kimi（可用）", "provider": "kimi", "ok": True, "has_key": True,
     "reason": "", "tier": "可用", "skill": "这个账号可用（动态发现）", "provider_label": "Kimi（月之暗面）", "discovered": True},
    {"key": "kimi:k2-real-2", "label": "Kimi（可用）", "provider": "kimi", "ok": True, "has_key": True,
     "reason": "", "tier": "可用", "skill": "这个账号可用（动态发现）", "provider_label": "Kimi（月之暗面）", "discovered": True},
    {"key": "deepseek:deepseek-flash", "label": "DeepSeek（基础）", "provider": "deepseek", "ok": False, "has_key": False,
     "reason": "没填 API Key", "tier": "基础·便宜", "skill": "快又便宜", "provider_label": "DeepSeek", "discovered": False},
]
PROVIDERS = [
    {"id": "kimi", "label": "Kimi（月之暗面）", "ok": True, "has_key": True, "count": 2, "default_model": "k2-real-1"},
    {"id": "deepseek", "label": "DeepSeek", "ok": False, "has_key": False, "count": 2, "default_model": "deepseek-flash"},
]
VOICE_SYSTEM = {"id": "system", "label": "系统语音", "hint": "不用填 Key", "has_key": True, "ok": True, "speaker": "", "voices": []}
VOICE_DOU = {"id": "doubao", "label": "豆包语音", "hint": "音色库复制音色 ID", "has_key": False, "ok": False, "speaker": "", "voices": []}
BAILIAN_VOICES = [
    {"id": "longanhuan_v3.1", "label": "龙安欢 v3.1（活泼元气女）"},
    {"id": "longanlingxin_v3.1", "label": "龙安灵心 v3.1（温柔女）"},
    {"id": "xunanchuan_v3.1", "label": "许南川（磁性男）"},
]


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 620, "height": 1000})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        state = {"voice_ok": False, "voice_speaker": "longanhuan_v3.1", "checks": 0, "saved": []}

        def models_route(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"models": MODELS, "providers": PROVIDERS, "active": "kimi:k2-real-1"}))

        def discover_route(route):
            state["checks"] += 1
            body = json.loads(route.request.post_data or "{}")
            if body.get("api_key"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "message": "通了，找到 2 个可用模型",
                                               "models": ["k2-real-1", "k2-real-2"]}))
            else:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": False, "message": "先把 API Key 粘进来"}))

        def voice_route(route):
            vs = dict(VOICE_SYSTEM)
            dou = dict(VOICE_DOU)
            bl = {"id": "bailian", "label": "阿里百炼", "hint": "voice 参数", "has_key": True, "ok": True,
                  "speaker": state["voice_speaker"], "voices": BAILIAN_VOICES}
            if state["voice_ok"]:
                dou = {"id": "doubao", "label": "豆包语音", "hint": "", "has_key": True, "ok": True,
                       "speaker": "zh_female_vv_uranus_bigtts", "voices": [
                           {"id": "zh_female_vv_uranus_bigtts", "label": "VV 2.0 女声"}]}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"providers": [vs, dou, bl], "active": "bailian"}))

        def voice_check(route):
            body = json.loads(route.request.post_data or "{}")
            if body.get("api_key") == "good-voice-key":
                state["voice_ok"] = True
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "message": "通了"}))
            else:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": False, "message": "key 不对"}))

        def setting_save(route):
            # savePref 走 POST /api/settings，body={patch:{key:value}}
            if route.request.method != "POST":
                route.continue_()
                return
            body = json.loads(route.request.post_data or "{}")
            patch = body.get("patch") or {}
            if "voice.speaker_id" in patch:
                state["voice_speaker"] = patch["voice.speaker_id"]
                state["saved"].append(patch["voice.speaker_id"])
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))

        pg.route(re.compile(r"/api/onboarding/models$"), models_route)
        pg.route(re.compile(r"/api/onboarding/models/discover$"), discover_route)
        pg.route(re.compile(r"/api/voice/status$"), voice_route)
        pg.route(re.compile(r"/api/voice/check$"), voice_check)
        # 只拦 POST /api/settings(保存)；GET 必须走真实后端，否则面板是空的
        pg.route(re.compile(r"/api/settings$"), setting_save)

        pg.goto("http://127.0.0.1:8600/", wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(900)
        # 首启引导弹层（选形象 / 说话风格）会挡住设置按钮，先关掉
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip"):
            if pg.locator(sel).count() and pg.locator(sel).is_visible():
                pg.locator(sel).click()
                pg.wait_for_timeout(250)
        pg.evaluate("""() => { ['genderPick','stylePick'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on'); }); }""")
        pg.click("#settingsBtn")
        pg.wait_for_timeout(800)

        # ---- 1. 动态发现的模型被列出来 ----
        pg.wait_for_selector(".model-picker .model-prov", timeout=8000)
        # 默认收起：先点开 kimi 这家
        pg.locator('.model-fold[data-fold="kimi"]').click()
        pg.wait_for_timeout(250)
        opts = pg.locator('.model-opt[data-model^="kimi:"]')
        check("接通后列出账号实际返回的模型", opts.count() == 2, "%d 个动态模型" % opts.count())
        hint = pg.locator('.model-opt[data-model="kimi:k2-real-1"] .model-opt-name').inner_text() or ""
        check("动态模型带账号可用标注", "动态发现" in hint, hint[:40])

        # ---- 2. 语音面板：三种厂家，system 常绿 ----
        pg.wait_for_selector(".voice-picker .model-prov", timeout=8000)
        vs = pg.locator('.model-prov[data-voice-provider="system"]')
        check("语音厂家都列出来了", pg.locator(".voice-picker .model-prov").count() == 3)
        check("系统语音常绿", "on" in (vs.locator(".model-dot").get_attribute("class") or ""))
        dou = pg.locator('.model-prov[data-voice-provider="doubao"]')
        check("没接通的语音厂家是灰点", "off" in (dou.locator(".model-dot").get_attribute("class") or ""))

        # ---- 3. 灰点展开填 Key ----
        pg.locator('.model-fold[data-voice-fold="doubao"]').click()
        pg.wait_for_timeout(250)
        check("灰点展开语音 Key 输入框", pg.locator(".voice-key-form").count() == 1)
        pg.fill(".voice-key-form .model-key-input", "bad-key")
        pg.click(".voice-key-form .model-key-btn")
        pg.wait_for_timeout(300)
        check("错 key 不通、保持灰点和输入框",
              "不对" in (pg.locator(".voice-key-form .model-key-msg").inner_text() or ""))

        state["voice_ok"] = True
        pg.fill(".voice-key-form .model-key-input", "good-voice-key")
        pg.click(".voice-key-form .model-key-btn")
        pg.wait_for_timeout(500)
        dou2 = pg.locator('.model-prov[data-voice-provider="doubao"]')
        check("验证通过后语音变绿", "on" in (dou2.locator(".model-dot").get_attribute("class") or ""))
        check("接通后 Key 输入框收起", pg.locator(".voice-key-form").count() == 0)

        # ---- 4. 音色面板默认收起：点「展开」才出现下拉 ----
        pg.locator('.model-fold[data-voice-fold="bailian"]').click()
        pg.wait_for_timeout(300)
        bl_sel = pg.locator('.voice-select[data-voice-select="bailian"]')
        check("接通后列出音色下拉", bl_sel.count() == 1)
        check("下拉列出该家全部音色", bl_sel.locator("option").count() == len(BAILIAN_VOICES),
              "%d 个选项" % bl_sel.locator("option").count())
        check("当前音色在下拉里选中", bl_sel.input_value() == state["voice_speaker"], bl_sel.input_value())
        # 搜索框：输入关键词筛出匹配音色
        search = pg.locator('.voice-search[data-voice-search="bailian"]')
        check("音色搜索框存在", search.count() == 1)
        search.fill("许南川")
        pg.wait_for_timeout(150)
        filtered = bl_sel.locator("option").count()
        check("搜索过滤音色列表", filtered == 1 and bl_sel.locator("option").first.get_attribute("value") == "xunanchuan_v3.1",
              "%d 项" % filtered)
        search.fill("")
        pg.wait_for_timeout(150)

        bl_form = pg.locator(".voice-speaker-form").filter(has=pg.locator('.voice-select[data-voice-select="bailian"]')).first
        before = len(state["saved"])
        bl_sel.select_option("xunanchuan_v3.1")
        pg.wait_for_timeout(200)
        # 选了不立即生效，要出现确定按钮
        confirm = pg.locator('.voice-confirm[data-voice-confirm="bailian"]')
        check("下拉选中后出现确定按钮", confirm.is_visible())
        check("点确定前不生效", "xunanchuan_v3.1" not in state["saved"][before:], state["saved"][before:])
        check("确定前显示已选提示", "已选" in (bl_form.locator(".model-key-msg").inner_text() or ""))
        confirm.click()
        pg.wait_for_timeout(200)
        check("点确定后下拉选音色生效", "xunanchuan_v3.1" in state["saved"][before:], state["saved"][before:])
        check("点确定后提示更新", "换好了" in (bl_form.locator(".model-key-msg").inner_text() or ""))
        check("点确定后按钮收起", not confirm.is_visible())

        # ---- 5. 手动填 ID：填 + 点更换生效，输入框清空 ----
        before = len(state["saved"])
        manual_input = bl_form.locator(".voice-manual .model-key-input")
        manual_input.fill("custom_clone_voice_123")
        bl_form.locator(".voice-manual .model-key-btn").click()
        pg.wait_for_timeout(250)
        check("手动填 ID 更换生效", "custom_clone_voice_123" in state["saved"][before:], state["saved"][before:])
        check("换完输入框清空", (manual_input.input_value() or "") == "")
        check("手动换后提示标注来源", "手动填" in (bl_form.locator(".model-key-msg").inner_text() or ""))

        # ---- 6. 说明文档：默认收起，可展开 ----
        help = bl_form.locator("details.voice-help")
        check("说明文档存在", help.count() == 1)
        check("说明文档默认收起", not help.evaluate("(e)=>e.open"))
        help.locator("summary").click()
        pg.wait_for_timeout(150)
        check("说明文档可展开", help.evaluate("(e)=>e.open"))
        body = help.locator(".voice-help-body").inner_text() or ""
        check("说明讲了 voice 参数不是中文名", "voice 参数" in body and "不是" in body)
        check("说明讲了去哪找", "控制台" in body)

        check("页面零 JS 错误", not errs, errs[:1])
        b.close()

    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
