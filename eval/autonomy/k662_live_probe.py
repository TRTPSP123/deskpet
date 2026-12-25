# -*- coding: utf-8 -*-
"""K662 现场目检：用 Edge 打开 8600 上的壳页（对话页）与 voice-light 预览页，截图看用户看到的界面。"""
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(r"E:\2026-11-16-19-34-31\deskpet-server\eval\autonomy")
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=EDGE, headless=True, args=["--disable-gpu"])
    ctx = b.new_context(viewport={"width": 1668, "height": 796})
    p = ctx.new_page()
    p.goto("http://127.0.0.1:8600/shell.html", wait_until="domcontentloaded")
    p.wait_for_timeout(6000)
    p.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
    p.wait_for_timeout(800)
    p.screenshot(path=str(OUT / "k662_live_room.png"))
    info = p.evaluate("""(() => {
      const ids = ['btnMini','btnMail','btnGear','btnMin','btnClose','faceMenuBtn','voiceLightChk','voiceMicChk','navCare','navPomo','navFocus','navNote'];
      const o = {};
      for (const id of ids) { const e = document.getElementById(id); if (!e) { o[id] = null; continue; }
        const r = e.getBoundingClientRect(); o[id] = {x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), vis: r.width>0 && r.height>0 && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'}; }
      return {tabs:[...document.querySelectorAll('#navbar .tab')].filter(t=>!t.hidden).map(t=>t.textContent), o};
    })()""")
    import json
    print(json.dumps(info, ensure_ascii=False))
    p.goto("http://127.0.0.1:8600/voice-light.html", wait_until="domcontentloaded")
    p.wait_for_timeout(2500)
    p.screenshot(path=str(OUT / "k662_live_voicelight.png"), full_page=False)
    print("title:", p.title())
    b.close()
print("done")