# -*- coding: utf-8 -*-
"""K662 现场复现：mini.html 菜单是否完整可见 / 「回到房间」是否在窗口内可点。"""
import json
from playwright.sync_api import sync_playwright

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = "http://127.0.0.1:8600"

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=EDGE, headless=True)
    pg = b.new_page(viewport={"width": 300, "height": 400})
    pg.goto(BASE + "/mini.html", wait_until="load")
    pg.wait_for_timeout(1200)
    # 点桌宠打开菜单（先找 petWrap）
    info = pg.evaluate("""() => {
      const r = document.getElementById('petWrap').getBoundingClientRect();
      return {pet: [r.left, r.top, r.right, r.bottom]};
    }""")
    print("petWrap", info)
    pg.mouse.click(150, 300)
    pg.wait_for_timeout(400)
    menu = pg.evaluate("""() => {
      const m = document.getElementById('petMenu');
      if (!m || m.hidden) return {hidden: true};
      const r = m.getBoundingClientRect();
      const items = [...m.querySelectorAll('button')].map(b => {
        const q = b.getBoundingClientRect();
        return {id: b.id, text: b.innerText.trim().slice(0,12), top: Math.round(q.top), bottom: Math.round(q.bottom)};
      });
      return {hidden: false, rect: {l:r.left,t:r.top,r:r.right,b:r.bottom,h:r.height}, vh: innerHeight, vw: innerWidth, items};
    }""")
    print(json.dumps(menu, ensure_ascii=False, indent=1))
    pg.screenshot(path=r"E:\2026-11-16-19-34-31\deskpet-server\eval\autonomy\k662_mini_menu_repro.png")
    b.close()