# -*- coding: utf-8 -*-
"""K663 探针 2：elementFromPoint 找谁挡在热区上面；三种触发方式对比。"""
from __future__ import annotations
import json
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
BASE = "http://127.0.0.1:8600"

def vid(page):
    return page.evaluate("""(() => { var v = document.querySelector('#frames video'); return {src: v && v.currentSrc || (v && v.getAttribute('src')), loop: v && v.loop, paused: v && v.paused, cur: v && v.currentTime, cls: document.getElementById('frames').className}; })()""")

def main() -> int:
    ev = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
        ctx = browser.new_context(viewport={"width": 1668, "height": 796})
        page = ctx.new_page()
        page.goto(BASE + "/shell.html?test=1", wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
        page.wait_for_timeout(300)
        # 热区中心点上到底是谁
        ev["topAtHead"] = page.evaluate("""(() => { var h = document.querySelector('#petHits .pet-hit-head'); var r = h.getBoundingClientRect();
            var x = r.left + r.width/2, y = r.top + r.height/2;
            var el = document.elementFromPoint(x, y);
            var chain = []; var n = el; while (n && n !== document.body && chain.length < 8) { chain.push((n.id ? '#'+n.id : n.tagName) + (n.className && typeof n.className === 'string' ? '.'+n.className.trim().replace(/\\s+/g,'.') : '')); n = n.parentElement; }
            return {el: el && (el.id || el.tagName), cls: el && el.className, chain: chain}; })()""")
        # 方式 1：合成 click 事件直接派发给热区元素
        page.evaluate("""(() => { var h = document.querySelector('#petHits .pet-hit-head');
            h.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, detail: 1, clientX: 1393, clientY: 194})); })()""")
        time.sleep(0.9)
        ev["afterDispatch"] = {"video": vid(page), "state": page.evaluate("window.__petActionState()")}
        # 方式 2：直接调 triggerPackHit('head')
        ev["directHead"] = page.evaluate("window.__petTriggerHit('head')")
        time.sleep(0.9)
        ev["afterDirect"] = {"video": vid(page), "state": page.evaluate("window.__petActionState()")}
        # 方式 3：真实鼠标点击（先移开再点，确保没有 hover 干扰）
        page.mouse.move(800, 400)
        page.wait_for_timeout(200)
        page.mouse.click(1393, 194)
        time.sleep(0.9)
        ev["afterRealClick"] = {"video": vid(page), "state": page.evaluate("window.__petActionState()")}
        ev["errs"] = []
        ctx.close()
        browser.close()
    print(json.dumps(ev, ensure_ascii=False, indent=2, default=str))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
