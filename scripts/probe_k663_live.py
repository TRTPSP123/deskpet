# -*- coding: utf-8 -*-
"""K663 探针 4：点击前抓 live 布局与 elementFromPoint，用 live 坐标点击。"""
from __future__ import annotations
import json
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
BASE = "http://127.0.0.1:8600"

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
        snap = page.evaluate("""(() => {
            var hits = document.getElementById('petHits');
            var h = document.querySelector('#petHits .pet-hit-head');
            var b = document.querySelector('#petHits .pet-hit-body');
            var f = document.getElementById('facebox');
            function r(el){ var x = el.getBoundingClientRect(); return {l: Math.round(x.left), t: Math.round(x.top), r: Math.round(x.right), b: Math.round(x.bottom), w: Math.round(x.width), h: Math.round(x.height)}; }
            var hr = h ? r(h) : null;
            var top = null;
            if (hr) { var cx = hr.l + hr.w/2, cy = hr.t + hr.h/2; var el = document.elementFromPoint(cx, cy);
                top = {el: el && (el.id || el.tagName), cls: el && String(el.className || ''), cx: cx, cy: cy}; }
            return {hitsCls: hits && hits.className, hitsDisplay: hits && getComputedStyle(hits).display,
                    head: hr, body: b ? r(b) : null, facebox: r(f),
                    headDisp: h ? getComputedStyle(h).display : null,
                    topAtHead: top, playing: window.__petPlaying ? window.__petPlaying() : null};
        })()""")
        ev["before"] = snap
        # 用 live 的中心点点击头部热区
        if snap["head"]:
            cx = snap["head"]["l"] + snap["head"]["w"] / 2
            cy = snap["head"]["t"] + snap["head"]["h"] / 2
            page.mouse.click(cx, cy)
            page.wait_for_timeout(600)
            ev["afterHeadLive"] = page.evaluate("""(() => { var v = document.querySelector('#frames video');
                return {src: v && (v.currentSrc || v.getAttribute('src')), state: window.__petActionState()}; })()""")
        # 身体
        snap2 = page.evaluate("""(() => { var b = document.querySelector('#petHits .pet-hit-body'); var x = b.getBoundingClientRect(); return {l: x.left, t: x.top, w: x.width, h: x.height}; })()""")
        page.mouse.click(snap2["l"] + snap2["w"]/2, snap2["t"] + snap2["h"]/2)
        page.wait_for_timeout(600)
        ev["afterBodyLive"] = page.evaluate("""(() => { var v = document.querySelector('#frames video');
            return {src: v && (v.currentSrc || v.getAttribute('src')), state: window.__petActionState()}; })()""")
        ctx.close()
        browser.close()
    print(json.dumps(ev, ensure_ascii=False, indent=2, default=str))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
