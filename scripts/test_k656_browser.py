# -*- coding: utf-8 -*-
"""K656 真浏览器验收：养成页 / 主窗养成入口与装扮 / 迷你窗养成卡片 / 错误重试。

运行：python -X utf8 scripts/test_k656_browser.py
输出：eval/autonomy/k656_browser.json + k656_care_desktop.png / k656_care_mobile.png / k656_mini_care.png
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k656-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


HOOK_SCRIPT = """
try { localStorage.setItem("deskpet.tour.v1", "1"); } catch (e) {}
window.__k656hooks = { openCare: [], cursor: [], vis: [] };
window.__k656calls = [];
window.deskpetWin = {
  onOpenCare: function (cb) { window.__k656hooks.openCare.push(cb); },
  onPetCursor: function (cb) { window.__k656hooks.cursor.push(cb); },
  onWindowVisibility: function (cb) { window.__k656hooks.vis.push(cb); },
  openCare: function () { window.__k656calls.push("openCare"); },
  miniOpenRoom: function () { window.__k656calls.push("miniOpenRoom"); },
  openRoom: function () { window.__k656calls.push("openRoom"); }
};
"""


def _post_json(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def care_desktop_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/care.html", wait_until="domcontentloaded")
    page.wait_for_function("document.querySelectorAll('#actions button').length === 5")
    ck("养成页首屏渲染", page.locator("#levelBadge").inner_text() == "Lv.1"
       and page.locator("#titleBadge").inner_text() == "刚见面"
       and page.locator("#coins").inner_text() == "20"
       and page.locator("#stats .stat").count() == 4
       and page.locator("#achievements .ach").count() == 12
       and page.locator("#shop .item").count() == 8,
       {"stats": page.locator("#stats .stat").count(), "ach": page.locator("#achievements .ach").count(),
        "shop": page.locator("#shop .item").count()})
    ck("养成页首屏空态文案与签到可用", "还没怎么碰它" in page.locator("#weekSentence").inner_text()
       and page.locator("#checkinBtn").is_enabled() and page.locator("#checkinBtn").inner_text() == "签到"
       and page.locator("#petAccessory").is_hidden())
    ck("小物预览都画出本地 SVG", page.locator("#shop .item-pic svg").count() == 8)
    # 摸头
    page.locator('#actions button[data-action="pat"]').click()
    page.wait_for_function("document.getElementById('coins').textContent === '31'")
    page.wait_for_function("document.querySelector('[data-ach=\"first_pat\"]').classList.contains('on')")
    ck("摸头后金币/好感/成就即时更新", page.locator("#affection").inner_text() == "2"
       and page.locator("#achMeta").inner_text() == "已解锁 1 / 12"
       and "解锁成就" in page.locator("#toast").inner_text(), page.locator("#toast").inner_text())
    ck("摸头后按钮进入冷却", page.locator('#actions button[data-action="pat"]').is_disabled()
       and "秒后再来" in page.locator('#actions button[data-action="pat"]').inner_text(),
       page.locator('#actions button[data-action="pat"]').inner_text())
    # 喂食
    page.locator('#actions button[data-action="feed"]').click()
    page.wait_for_function("document.getElementById('coins').textContent === '43'")
    ck("喂食后金币 43 且解锁开饭啦", page.locator("#achMeta").inner_text() == "已解锁 2 / 12"
       and "解锁成就" in page.locator("#toast").inner_text(), page.locator("#toast").inner_text())
    # 签到
    page.locator("#checkinBtn").click()
    page.wait_for_function("document.getElementById('checkinBtn').textContent === '今天已签'")
    ck("签到后禁用并显示连续天数", page.locator("#checkinBtn").is_disabled()
       and "连续 1 天" in page.locator("#checkinInfo").inner_text()
       and page.locator("#coins").inner_text() == "51", page.locator("#checkinInfo").inner_text())
    # 买小物 + 装备 + 摘下
    leaf_btn = page.locator('#shop .item[data-item="leaf"] .item-btn')
    ck("金币够 50 后小叶芽可买", leaf_btn.is_enabled() and leaf_btn.inner_text() == "买下", leaf_btn.inner_text())
    leaf_btn.click()
    page.wait_for_function("document.querySelector('#shop .item[data-item=\"leaf\"] .item-btn').textContent === '换上'")
    ck("买下小叶芽扣 50 币且转为可换上", page.locator("#coins").inner_text() == "1"
       and page.locator('#shop .item[data-item="leaf"] .item-btn').inner_text() == "换上",
       page.locator("#coins").inner_text())
    page.locator('#shop .item[data-item="leaf"] .item-btn').click()
    page.wait_for_function("document.querySelector('#shop .item[data-item=\"leaf\"] .item-btn').textContent === '摘下'")
    ck("装备小叶芽后页内徽章显示", page.locator("#petAccessory").is_visible()
       and page.locator("#petAccessory svg").count() == 1
       and page.locator('#shop .item[data-item="leaf"]').get_attribute("class").find("eq") >= 0,
       page.locator('#shop .item[data-item="leaf"]').get_attribute("class"))
    page.screenshot(path=str(OUT / "k656_care_desktop.png"), full_page=False)
    page.locator('#shop .item[data-item="leaf"] .item-btn').click()
    page.wait_for_function("document.querySelector('#shop .item[data-item=\"leaf\"] .item-btn').textContent === '换上'")
    ck("摘下小物后徽章隐藏", page.locator("#petAccessory").is_hidden())
    ck("周记文案与统计更新", "喂了 1 次" in page.locator("#weekSentence").inner_text()
       and "摸了摸 1 下" in page.locator("#weekSentence").inner_text()
       and "签到 1 天" in page.locator("#weekSentence").inner_text()
       and page.locator("#weekStats .wchip").count() == 8, page.locator("#weekSentence").inner_text())
    ck("近期记录已出现", page.locator("#recent .rrow").count() >= 5, page.locator("#recent .rrow").count())
    ck("养成页桌面端无脚本错误", errs == [], errs)
    # 390px 窄屏不横向溢出
    ctx2 = browser.new_context(viewport={"width": 390, "height": 844})
    p2 = ctx2.new_page()
    errs2: list[str] = []
    p2.on("pageerror", lambda e: errs2.append(str(e)))
    p2.goto(base + "/care.html", wait_until="domcontentloaded")
    p2.wait_for_function("document.querySelectorAll('#actions button').length === 5")
    ov = p2.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    cols = p2.evaluate("getComputedStyle(document.querySelector('#shop')).gridTemplateColumns.split(' ').length")
    ck("390px 养成页不横向溢出且单列", ov <= 1 and cols == 1, {"overflow": ov, "shop_cols": cols})
    ck("390px 养成页小物预览不缺失", p2.locator("#shop .item-pic svg").count() == 8)
    p2.screenshot(path=str(OUT / "k656_care_mobile.png"), full_page=False)
    ck("养成页移动端无脚本错误", errs2 == [], errs2)
    ctx2.close()
    ctx.close()
    return {"desktop_errors": errs, "mobile_errors": errs2}


def care_error_retry_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    state = {"n": 0}

    def handler(route):
        state["n"] += 1
        if state["n"] == 1:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "error": "db busy"}, ensure_ascii=False))
        else:
            route.continue_()

    page.route(re.compile(r".*/api/care/overview.*"), handler)
    page.goto(base + "/care.html", wait_until="domcontentloaded")
    page.wait_for_selector("#err.on")
    ck("总览失败显示错误横幅含后端原因", "db busy" in page.locator("#errText").inner_text()
       and "没读到小桌的养成数据" in page.locator("#errText").inner_text(), page.locator("#errText").inner_text())
    ck("总览失败时不渲染假数据", page.locator("#actions button").count() == 0 and page.locator("#shop .item").count() == 0)
    page.locator("#retryBtn").click()
    page.wait_for_function("document.querySelectorAll('#actions button').length === 5")
    ck("点重试恢复且错误横幅消失", page.locator("#err").is_hidden()
       and page.locator("#levelBadge").inner_text() == "Lv.1" and state["n"] >= 2, state)
    ck("错误重试流程无脚本错误", errs == [], errs)
    ctx.close()
    return {"requests": state["n"], "errors": errs}


def shell_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_init_script(HOOK_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_selector("#careStrip:not([hidden])", timeout=20000)
    ck("主窗侧栏养成状态条出现", "Lv.1" in page.locator("#careLv").inner_text()
       and "金币" in page.locator("#careCoins").inner_text()
       and page.locator("#careMood").inner_text() != "", page.locator("#careStrip").inner_text())
    st = page.evaluate("window.__petCare")
    ck("主窗 __petCare 状态写入", isinstance(st, dict) and st.get("level") == 1 and isinstance(st.get("coins"), int), st)
    ck("主窗养成状态条可点击", page.locator("#careStrip").evaluate("e => e.tagName") == "BUTTON")
    page.locator("#navCare").click()
    page.wait_for_selector("#carePanel:not([hidden])")
    page.wait_for_function("document.getElementById('careFrame').src.indexOf('/care.html') >= 0")
    frame = page.frame_locator("#careFrame")
    frame.locator("#actions button").first.wait_for(timeout=15000)
    ck("主窗点击导航打开内嵌养成页", frame.locator("#actions button").count() == 5
       and frame.locator("#levelBadge").inner_text() == "Lv.1"
       and page.locator("#navCare").get_attribute("aria-expanded") == "true")
    ck("内嵌养成页显示关闭按钮", frame.locator("#closeBtn").is_visible())
    frame.locator("#closeBtn").click()
    page.wait_for_selector("#carePanel", state="hidden")
    ck("内嵌页关闭消息能关掉面板并清空 iframe",
       page.locator("#navCare").get_attribute("aria-expanded") == "false"
       and "about:blank" in page.locator("#careFrame").get_attribute("src"), page.locator("#careFrame").get_attribute("src"))
    page.evaluate("window.__k656hooks.openCare[0]()")
    page.wait_for_selector("#carePanel:not([hidden])")
    ck("Electron openCare 回调能打开养成面板", page.locator("#navCare").get_attribute("aria-expanded") == "true")
    page.locator("#careClose").click()
    page.wait_for_selector("#carePanel", state="hidden")
    # 光标感应
    tf = page.evaluate("""() => {
      window.__k656hooks.cursor[0]({x: 0.8, y: -0.4, intensity: 0.5});
      return {sense: window.__petCursorSense, face: (document.getElementById('face') || {}).style ? document.getElementById('face').style.transform : ''};
    }""")
    ck("光标感应写入并驱动主窗视差", tf["sense"] and tf["sense"]["x"] == 0.8 and "translate" in (tf["face"] or ""), tf)
    # 窗口可见性
    v1 = page.evaluate("""() => {
      window.__k656hooks.vis[0]({visible: false});
      return {vis: window.__petWindowVisible, hidden: window.__petPower.hidden, paused: window.__petPower.hiddenPaused};
    }""")
    v2 = page.evaluate("""() => {
      window.__k656hooks.vis[0]({visible: true});
      return {vis: window.__petWindowVisible, hidden: window.__petPower.hidden, paused: window.__petPower.hiddenPaused};
    }""")
    ck("隐藏可见性事件暂停视频并置 hidden", v1["vis"] is False and v1["hidden"] is True, v1)
    ck("恢复可见性事件复位", v2["vis"] is True and v2["hidden"] is False and v2["paused"] == 0, v2)
    ck("主窗无脚本错误", errs == [], errs[:4])
    ctx.close()
    return {"errors": errs[:4], "petcare": st}


def mini_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 340, "height": 380})
    ctx.add_init_script(HOOK_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini.html", wait_until="domcontentloaded")
    page.wait_for_selector("#petWrap")
    page.wait_for_selector("#petAccessory:not([hidden])", timeout=10000)
    ck("迷你窗加载后显示已装备徽章", page.locator("#petAccessory svg").count() == 1)
    page.locator("#petWrap").click(button="right")
    page.wait_for_selector("#petMenu:not([hidden])")
    ck("迷你窗菜单包含小桌养成", page.locator("#miCare").is_visible()
       and "小桌养成" in page.locator("#miCare").inner_text(), page.locator("#miCare").inner_text())
    page.locator("#miCare").click()
    page.wait_for_selector("#miniCard:not([hidden])")
    page.wait_for_function("document.querySelectorAll('#mcActs button[data-action]').length === 5")
    ck("迷你窗养成卡片渲染状态与 5 动作",
       page.locator("#mcTitle").inner_text() == "小桌养成"
       and page.locator("#miniCard").get_attribute("class").find("card-care") >= 0
       and page.locator("#mcBody .cc-row").count() == 4
       and "Lv.1" in page.locator("#mcBody .cc-top").inner_text(),
       page.locator("#mcBody .cc-top").inner_text())
    before = page.evaluate("window.__miniCareState()")
    page.locator('#mcActs button[data-action="pat"]').click()
    page.wait_for_function("""() => {
      const s = window.__miniCareState();
      return s && s.coins !== %d;
    }""" % int(before["coins"]))
    after = page.evaluate("window.__miniCareState()")
    ck("迷你窗摸头后金币/经验变化并显示提示",
       after["coins"] > before["coins"] and after["exp"] > before["exp"]
       and page.locator("#mcBody .cc-msg").count() == 1,
       {"before": before["coins"], "after": after["coins"], "msg": page.locator("#mcBody .cc-msg").inner_text()[:60]})
    page.screenshot(path=str(OUT / "k656_mini_care.png"), full_page=False)
    # 光标感应
    cs = page.evaluate("""() => {
      window.__k656hooks.cursor[0]({x: 0.8, y: 0.4, intensity: 0.5});
      const st = document.getElementById('stage');
      return {on: st.classList.contains('cursor-sense'), lx: st.style.getPropertyValue('--look-x'),
              ly: st.style.getPropertyValue('--look-y'), sense: window.__miniCursorSense};
    }""")
    ck("迷你窗光标感应写入角度变量", cs["on"] is True and cs["lx"] == "0.40" and cs["ly"] == "0.20", cs)
    # 可见性
    v1 = page.evaluate("""() => {
      window.__k656hooks.vis[0]({visible: false});
      return {vis: window.__miniWindowVisible, card: document.getElementById('miniCard').hidden,
              menu: document.getElementById('petMenu').hidden, bubble: document.getElementById('petBubble').hidden};
    }""")
    v2 = page.evaluate("""() => {
      window.__k656hooks.vis[0]({visible: true});
      return {vis: window.__miniWindowVisible};
    }""")
    ck("迷你窗隐藏时收起卡片菜单气泡", v1["vis"] is False and v1["card"] is True and v1["menu"] is True and v1["bubble"] is True, v1)
    ck("迷你窗恢复可见性", v2["vis"] is True, v2)
    # 完整养成
    page.locator("#petWrap").click(button="right")
    page.wait_for_selector("#petMenu:not([hidden])")
    page.locator("#miCare").click()
    page.wait_for_function("document.querySelectorAll('#mcActs button[data-action]').length === 5")
    full_btn = page.locator("#mcActs button", has_text="完整养成")
    full_btn.click()
    page.wait_for_function("window.__k656calls.indexOf('openCare') >= 0")
    ck("迷你窗完整养成调用 openCare 并收起卡片", page.locator("#miniCard").is_hidden()
       and "openCare" in page.evaluate("window.__k656calls"), page.evaluate("window.__k656calls"))
    ck("迷你窗无脚本错误", errs == [], errs[:4])
    ctx.close()
    return {"errors": errs[:4]}


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["K656_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K656_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K656_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K656_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ev: dict = {}
    try:
        up = False
        for _ in range(80):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        if not up:
            raise RuntimeError("uvicorn test server did not start")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True)
            try:
                ev["desktop"] = care_desktop_checks(browser, base)
                ev["error"] = care_error_retry_checks(browser, base)
                # 确保小叶芽处于装备状态供主窗/迷你窗验收
                eq = _post_json(base, "/api/care/equip", {"item_id": "leaf"})
                ck("测试前置：装备小叶芽成功", eq.get("ok") is True and eq.get("equipped") == "leaf", eq.get("message"))
                time.sleep(0.3)
                ev["shell"] = shell_checks(browser, base)
                ev["mini"] = mini_checks(browser, base)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k656_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k656_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK656 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())