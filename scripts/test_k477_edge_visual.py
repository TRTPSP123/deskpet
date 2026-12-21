# -*- coding: utf-8 -*-
"""K477 贴边躲一躲：真实 mini.html 透明截图 + 桌面合成图（只做证据与目检，不改产品代码）。"""
from __future__ import annotations

import functools
import http.server
import socketserver
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOT = ROOT / "eval" / "mini_k334"
SHOT.mkdir(parents=True, exist_ok=True)

MOCK = """
window.__calls = [];
window.deskpetWin = {
  isElectron: true,
  miniIgnore: function (v) { window.__calls.push(['ignore', !!v]); },
  miniDragStart: function () { window.__calls.push(['dragStart']); },
  miniDragMove: function () { window.__calls.push(['dragMove']); },
  miniDragEnd: function () { window.__calls.push(['dragEnd']); },
  miniShowChat: function () { window.__calls.push(['showChat']); },
  miniHideChat: function () { window.__calls.push(['hideChat']); },
  miniOpenRoom: function () { window.__calls.push(['openRoom']); },
  onMiniQuiet: function (cb) { window.__quietCb = cb; },
  onMiniEdge: function (cb) { window.__edgeCb = cb; },
  hideToTray: function () {}, hideMiniWindow: function () {}
};
"""


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def make_desktop(w=960, h=560, right_dock=False):
    """浅色桌面渐变 + 一扇正在工作的窗口，用来目检「贴边不挡工作区」。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h))
    px = img.load()
    top, bot = (236, 233, 250), (203, 218, 240)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3))
        for x in range(w):
            px[x, y] = c
    d = ImageDraw.Draw(img)
    # 工作窗口：放中间，左右贴边时桌宠都不压到它
    wx0, wy0, wx1, wy1 = 250, 105, 710, 455
    d.rounded_rectangle([wx0 + 4, wy0 + 6, wx1 + 4, wy1 + 6], radius=14, fill=(196, 202, 222))
    d.rounded_rectangle([wx0, wy0, wx1, wy1], radius=14, fill=(252, 252, 255))
    d.rounded_rectangle([wx0, wy0, wx1, wy0 + 34], radius=14, fill=(244, 242, 252))
    d.rectangle([wx0, wy0 + 20, wx1, wy0 + 34], fill=(244, 242, 252))
    for i, c in enumerate([(255, 107, 107), (255, 196, 84), (88, 204, 131)]):
        d.ellipse([wx0 + 14 + i * 16, wy0 + 12, wx0 + 24 + i * 16, wy0 + 22], fill=c)
    d.rounded_rectangle([wx0 + 66, wy0 + 11, wx0 + 190, wy0 + 23], radius=6, fill=(224, 220, 238))
    for i, wdt in enumerate([380, 340, 396, 290, 360, 320]):
        y = wy0 + 66 + i * 36
        d.rounded_rectangle([wx0 + 28, y, wx0 + 28 + wdt, y + 10], radius=5, fill=(228, 226, 238))
    for i in range(3):
        y = wy0 + 66 + i * 36
        d.rounded_rectangle([wx0 + 28, y, wx0 + 56, y + 10], radius=5, fill=(190, 181, 234))
    return img


def composite(raw_path: Path, out_path: Path, win_x: int, win_y: int):
    from PIL import Image
    bg = make_desktop()
    raw = Image.open(raw_path).convert("RGBA")
    bg.paste(raw, (win_x, win_y), raw)
    bg.save(out_path)


def main() -> int:
    from playwright.sync_api import sync_playwright
    handler = functools.partial(QuietHandler, directory=str(ROOT / "web"))
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    out = {}
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge", headless=True)
            ctx = b.new_context(viewport={"width": 300, "height": 400}, device_scale_factor=1)
            ctx.route("**/api/**", lambda route: route.fulfill(status=200, content_type="application/json", body="{}"))
            pg = ctx.new_page()
            pg.add_init_script(MOCK)
            pg.goto(base + "/mini.html", wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_function("() => window.__miniEdgeState && document.getElementById('pet').complete", timeout=15000)
            pg.wait_for_timeout(500)

            def wait_rect(l, r, timeout=4000):
                pg.wait_for_function(
                    "([l, r]) => { const b = document.getElementById('petWrap').getBoundingClientRect();"
                    " return Math.abs(b.left - l) <= 0.6 && Math.abs(b.right - r) <= 0.6; }",
                    arg=[l, r], timeout=timeout)
                pg.wait_for_timeout(120)

            # 1) 左贴边躲起来 + 首次提示
            pg.mouse.move(290, 20)
            pg.evaluate("() => { try { localStorage.removeItem('deskpet.edge.hint'); } catch (e) {} }")
            pg.evaluate("() => window.__edgeCb({edge: 'left', tucked: true})")
            wait_rect(-86, 114)
            raw1 = SHOT / "_k477_raw_left_tuck.png"
            pg.screenshot(path=str(raw1), omit_background=True)
            composite(raw1, SHOT / "k477_edge_left_tuck.png", -50, 80)
            out["left_tuck"] = pg.evaluate("() => window.__miniEdgeState()")

            # 2) 鼠标靠近 → 整只探头 + 菜单打开（菜单也收进屏幕内）
            pg.evaluate("() => { document.getElementById('petBubble').hidden = true; }")
            pg.mouse.click(80, 300)
            pg.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=3000)
            wait_rect(50, 250)
            raw2 = SHOT / "_k477_raw_left_menu.png"
            pg.screenshot(path=str(raw2), omit_background=True)
            composite(raw2, SHOT / "k477_edge_left_peek_menu.png", -50, 80)
            out["left_menu"] = pg.evaluate("() => ({state: window.__miniEdgeState(), menu: document.getElementById('petMenu').getBoundingClientRect().toJSON()})")

            # 3) 右贴边躲起来（只露右缘 64px）
            pg.keyboard.press("Escape")
            pg.mouse.move(10, 20)
            pg.evaluate("() => window.__edgeCb({edge: 'right', tucked: true})")
            wait_rect(186, 386)
            raw3 = SHOT / "_k477_raw_right_tuck.png"
            pg.screenshot(path=str(raw3), omit_background=True)
            composite(raw3, SHOT / "k477_edge_right_tuck.png", 960 - 250, 80)
            out["right_tuck"] = pg.evaluate("() => window.__miniEdgeState()")

            # 4) 右边有话说：临时探头，气泡不被右缘裁掉
            pg.evaluate("""() => window.dispatchEvent(new StorageEvent('storage', {
              key: 'deskpet.mini.say',
              newValue: JSON.stringify({text: '在右边也不挡你，有事我会探头说。', at: Date.now(), emotion: 'happy'})}))""")
            pg.wait_for_function("() => { const b = document.getElementById('petBubble'); return !b.hidden && b.textContent.indexOf('有事我会探头说') >= 0; }", timeout=4000)
            wait_rect(50, 250)
            raw4 = SHOT / "_k477_raw_right_talk.png"
            pg.screenshot(path=str(raw4), omit_background=True)
            composite(raw4, SHOT / "k477_edge_right_talk.png", 960 - 250, 80)
            out["right_talk"] = pg.evaluate("() => ({state: window.__miniEdgeState(), bubble: document.getElementById('petBubble').getBoundingClientRect().toJSON()})")
            b.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    import json
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())