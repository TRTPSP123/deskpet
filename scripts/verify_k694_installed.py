# -*- coding: utf-8 -*-
"""K694 安装态验收：直接打已安装的 D:\\DeskPet 后端（8600），只读检查界面新功能。"""
import json, os, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT = Path(__file__).resolve().parent.parent
out = {"checks": {}, "errors": []}
port = (Path(os.environ["APPDATA"]) / "DeskPet" / ".port").read_text(encoding="utf-8").strip()
url = f"http://127.0.0.1:{port}/"
with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: out["errors"].append(str(e)))
    pg.goto(url, wait_until="domcontentloaded", timeout=30000)
    for _ in range(8):
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", ".ob-mask [data-act=skip]"):
            try:
                loc = pg.locator(sel)
                if loc.count() and loc.first.is_visible(): loc.first.click(timeout=800); pg.wait_for_timeout(150)
            except Exception: pass
    pg.wait_for_selector("#assistantBar:not([hidden])", timeout=20000)
    pg.wait_for_timeout(1200)
    cls = pg.get_attribute("#assistantBar", "class") or ""
    out["checks"]["status_bar_default_collapsed"] = ("collapsed" in cls and pg.locator("#asstBarBody").is_hidden()
        and pg.get_attribute("#asstBarToggle", "aria-expanded") == "false")
    out["summary"] = pg.inner_text("#asstSummary")[:160]
    pg.click("#asstBarToggle"); pg.wait_for_timeout(300)
    out["checks"]["status_bar_expands"] = ("collapsed" not in (pg.get_attribute("#assistantBar", "class") or "")
        and pg.locator("#asstBarBody").is_visible())
    folds = pg.inner_text("#asstFolds")
    out["folds_head"] = folds[:260]
    # 展开工作区记忆
    out["checks"]["workspace_memory_shown_with_day"] = False
    for det in pg.locator("#asstFolds details.asst-fold").all():
        try:
            if "工作区记忆" in det.inner_text():
                det.locator("summary").click(); pg.wait_for_timeout(200)
                t = det.inner_text()
                out["memory_text"] = t[:420]
                out["checks"]["workspace_memory_shown_with_day"] = ("每日汇总国内外新闻" in t and "昨天" in t and "小豆" in t)
                out["checks"]["memory_says_resume_and_reported"] = ("中断" in t and ("已汇报" in t or "补报" in t))
                break
        except Exception: pass
    pg.screenshot(path=str(ROOT / "eval/autonomy/k694_installed.png"))
    pg.click("#asstCfgBtn"); pg.wait_for_selector("#asstSetupWizard .asst-lead-chip", timeout=10000); pg.wait_for_timeout(600)
    chips = pg.locator("#asstSetupWizard .asst-lead-chip")
    out["lead_chips"] = [chips.nth(i).inner_text() for i in range(chips.count())]
    out["checks"]["lead_candidates_only_workbuddy_doubao"] = (chips.count() == 2 and "小布" in out["lead_chips"][0] and "小豆" in out["lead_chips"][1] and "小千" not in pg.inner_text("#asstSetupWizard"))
    out["detect_text"] = pg.inner_text("#asstSetupDetect")[:180] if pg.locator("#asstSetupDetect").count() else ""
    rows = pg.locator("#asstStorageBox .asst-stor-row")
    out["storage_rows"] = rows.count()
    out["storage_fields"] = {k: (pg.input_value("#asstStor_" + k) if pg.locator("#asstStor_" + k).count() else "") for k in ("hub_config","hub_db","workspace","hub_script")}
    stor_txt = pg.inner_text("#asstStorageBox")
    out["storage_placeholders"] = {k: (pg.get_attribute("#asstStor_" + k, "placeholder") or "") for k in ("hub_config","hub_db","workspace","hub_script")}
    out["storage_tail"] = stor_txt[:420]
    out["checks"]["storage_editable_4_fields"] = (rows.count() == 4 and all(pg.locator("#asstStor_" + k).is_editable() for k in ("hub_config","hub_db","workspace","hub_script"))
        and all((out["storage_fields"][k] or out["storage_placeholders"].get(k)) for k in out["storage_fields"])
        and "Hub 账本数据库" in stor_txt and "总管工作目录" in stor_txt and "保存并生效" in stor_txt)
    pg.click("#settingsClose"); pg.wait_for_timeout(250)
    pg.click("#petStateBtn"); pg.wait_for_selector("#pspExploreSec", timeout=10000); pg.wait_for_timeout(500)
    ex = pg.inner_text("#pspExploreSec")
    out["explore_text"] = ex[:280]
    out["checks"]["self_explore_visible"] = ("今天探了什么" in ex and ("挂心的问题" in ex or "选题" in ex or "来源" in ex))
    out["checks"]["no_js_errors"] = not out["errors"]
    b.close()
out["passed"] = sum(1 for v in out["checks"].values() if v); out["total"] = len(out["checks"])
(ROOT / "eval/autonomy/k694_installed_ui.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
sys.exit(0 if out["passed"] == out["total"] else 1)
