# -*- coding: utf-8 -*-
"""K662 现场目检 2：点开「⋯ 形象设置」看灯光开关到底在哪、可不可见。"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(r"E:\2026-11-16-19-34-31\deskpet-server\eval\autonomy")
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=EDGE, headless=True, args=["--disable-gpu"])
    ctx = b.new_context(viewport={"width": 1668, "height": 796})
    p = ctx.new_page()
    p.goto("http://127.0.0.1:8600/shell.html", wait_until="domcontentloaded")
    p.wait_for_timeout(5000)
    p.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
    p.wait_for_timeout(500)
    p.click("#faceMenuBtn")
    p.wait_for_timeout(600)
    p.screenshot(path=str(OUT / "k662_live_facemenu.png"))
    info = p.evaluate("""(() => {
      const m = document.getElementById('faceMenu'); const r = m.getBoundingClientRect();
      const chk = document.getElementById('voiceLightChk'); const c = chk.getBoundingClientRect();
      const cs = getComputedStyle(m);
      return {menu: {x:Math.round(r.left), y:Math.round(r.top), w:Math.round(r.width), h:Math.round(r.height), hidden: m.hidden, overflowY: cs.overflowY, maxH: cs.maxHeight},
              chk: {x:Math.round(c.left), y:Math.round(c.top), w:Math.round(c.width), h:Math.round(c.height), checked: chk.checked},
              scrollTop: m.scrollTop, scrollH: m.scrollHeight, clientH: m.clientHeight,
              vh: window.innerHeight};
    })()""")
    print(json.dumps(info, ensure_ascii=False))
    b.close()
print("done")