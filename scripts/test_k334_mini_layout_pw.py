"""K334 前端验收（Playwright/msedge）：迷你窗改为「桌宠独立小窗 + 旁边对话侧栏」。

验证：
  M1 迷你窗正常态只有桌宠（无顶栏/气泡区/输入框），透明背景；
  M2 鼠标在桌宠上接管点击、空白处点击穿透（miniIgnore）；
  M3 单击桌宠弹菜单（打开对话框/提醒喝水/今日天气/回到房间/收进托盘）；
  M4 拖动桌宠不会误弹菜单，并调用拖动 IPC；
  M5 菜单「打开对话框」调用 miniShowChat；
  M6/M7 今日天气卡：未设城市引导回主窗口设置；有数据展示城市/温度/天气/湿度；
  M8 提醒喝水卡：未开启→开启定时→喝过了 ack→10 分钟后再提醒 snooze→关闭定时（真实后端接口）；
  M9 侧栏对话窗 mini_chat.html：独立无桌宠、历史消息、发送后收到回复并广播给桌宠；
  M10 桌宠跨窗收到气泡/情绪/说话条，迷你窗动作镜像 __miniState 仍保留；
  M10b 对话侧栏工作台状态条（待审批/进行中/回房间处理）；
  F1 无 JS 报错；另附版本/标题静态检查与桌面合成图。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k334-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")], check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []
SHOT = ROOT / "eval" / "mini_k334"


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:420] if detail != "" else ""), flush=True)


MOCK_PET = """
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
  hideToTray: function () { window.__calls.push(['hideToTray']); },
  hideMiniWindow: function () { window.__calls.push(['hideMiniWindow']); }
};
"""

MOCK_CHAT = """
window.__chatCalls = [];
window.deskpetWin = {
  isElectron: true,
  miniHideChat: function () { window.__chatCalls.push('hideChat'); },
  miniOpenRoom: function () { window.__chatCalls.push('openRoom'); },
  miniShowChat: function () { window.__chatCalls.push('showChat'); },
  hideToTray: function () { window.__chatCalls.push('hideToTray'); }
};
"""


def make_bg(w, h):
    from PIL import Image
    img = Image.new("RGB", (w, h))
    px = img.load()
    top, bot = (237, 233, 250), (204, 216, 239)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3))
        for x in range(w):
            px[x, y] = c
    return img


def composite_pet(raw_path: Path, out_path: Path, size=(430, 460), pos=(65, 30)):
    from PIL import Image
    bg = make_bg(*size)
    im = Image.open(raw_path).convert("RGBA")
    bg.paste(im, pos, im)
    bg.save(out_path)


def composite_desktop(pet_raw: Path, chat_raw: Path, out_path: Path):
    from PIL import Image, ImageDraw
    bg = make_bg(960, 560)
    chat = Image.open(chat_raw).convert("RGBA")
    mask = Image.new("L", chat.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, chat.width - 1, chat.height - 1], radius=14, fill=255)
    bg.paste(chat, (250, 45), mask)
    pet = Image.open(pet_raw).convert("RGBA")
    bg.paste(pet, (548, 123), pet)
    bg.save(out_path)


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    SHOT.mkdir(parents=True, exist_ok=True)

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store as s
    s.set("reminder.water_on", "0")
    s.set("ui.focus_auto", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("ui.focus_until", "0")

    from app.main import app as fastapi_app
    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=0.2); c.close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    info: dict = {"base": base, "tmp": str(TMP), "tag": args.tag}
    errs: list[str] = []

    try:
        from playwright.sync_api import sync_playwright
        from PIL import Image
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 300, "height": 400}, device_scale_factor=1)

            # ---------- 桌宠小窗 ----------
            pet = ctx.new_page()
            pet.on("pageerror", lambda e: errs.append("pet:" + str(e)))
            pet.add_init_script(MOCK_PET)
            weather = {"mode": "no_city"}
            music = {"mode": "none", "title": "晴天", "artist": "周杰伦", "app": "QQMusic.exe", "playing": True, "actions": []}

            def music_now():
                if music["mode"] == "none":
                    return {"ok": True, "supported": True, "has_session": False, "playing": False,
                            "status": "none", "title": "", "artist": "", "app": "", "at": 0}
                return {"ok": True, "supported": True, "has_session": True, "playing": bool(music["playing"]),
                        "status": "playing" if music["playing"] else "paused", "title": music["title"],
                        "artist": music["artist"], "app": music["app"], "at": 0}

            def pet_route(route):
                u = urlparse(route.request.url)
                if u.path == "/api/petpack":
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"active": None}))
                elif u.path == "/api/music/now":
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(music_now(), ensure_ascii=False))
                elif u.path == "/api/music/control":
                    try:
                        act = json.loads(route.request.post_data or "{}").get("action", "")
                    except Exception:
                        act = ""
                    music["actions"].append(act)
                    if act == "next":
                        music.update(title="稻香", mode="playing", playing=True)
                    elif act == "prev":
                        music.update(title="晴天", mode="playing", playing=True)
                    elif act == "toggle":
                        music["playing"] = not music["playing"]
                    body = {"ok": True, "action": act, "performed": True, "now": music_now()}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/weather":
                    if weather["mode"] == "no_city":
                        body = {"enabled": False, "city": "", "line": "", "data": None}
                    else:
                        body = {
                            "enabled": True, "city": "合肥", "line": "合肥现在晴，12℃，湿度45%，风速6km/h",
                            "data": {"city": "合肥", "desc": "晴", "temp": 12, "feels": 11, "humidity": 45, "wind": 6},
                        }
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                else:
                    route.continue_()

            pet.route("**/api/weather", pet_route)
            pet.route("**/api/petpack*", pet_route)
            pet.route("**/api/music/now*", pet_route)
            pet.route("**/api/music/control", pet_route)
            pet.goto(base + "/mini.html", wait_until="domcontentloaded", timeout=30000)
            pet.wait_for_function("() => window.__miniUiState && window.__miniState && document.getElementById('pet').complete", timeout=15000)
            pet.wait_for_timeout(700)

            # M1 正常态只有桌宠
            m1 = pet.evaluate("""() => {
              const cs = getComputedStyle(document.body);
              const r = document.getElementById('petWrap').getBoundingClientRect();
              const pr = document.getElementById('pet');
              return {bg: cs.backgroundColor, htmlBg: getComputedStyle(document.documentElement).backgroundColor,
                      menuHidden: document.getElementById('petMenu').hidden,
                      cardHidden: document.getElementById('miniCard').hidden,
                      bubbleHidden: document.getElementById('petBubble').hidden,
                      hasBubbles: !!document.getElementById('bubbles'), hasComposer: !!document.getElementById('composer'),
                      hasBar: !!document.getElementById('bar'),
                      wrapTitle: document.getElementById('petWrap').getAttribute('title'),
                      talking: document.getElementById('petWrap').classList.contains('talking'),
                      petWrap: [r.left, r.top, r.width, r.height], petSize: [pr.offsetWidth, pr.offsetHeight],
                      petSrc: pr.getAttribute('src'),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m1"] = m1
            ck("M1_pet_only_default", m1["bg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m1["htmlBg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m1["menuHidden"] and m1["cardHidden"] and m1["bubbleHidden"] and not m1["talking"]
               and m1["wrapTitle"] is None
               and not m1["hasBubbles"] and not m1["hasComposer"] and not m1["hasBar"]
               and m1["petSize"] == [190, 190] and m1["overflow"] <= 1, m1)
            raw_pet = SHOT / f"raw_pet_only_{args.tag}.png"
            pet.screenshot(path=str(raw_pet), omit_background=True)
            composite_pet(raw_pet, SHOT / f"k334_pet_only_{args.tag}.png")

            # M2 点击穿透：在桌宠上接管、空白处忽略
            pet.mouse.move(5, 5)
            pet.mouse.move(150, 300)
            pet.wait_for_timeout(120)
            calls_a = pet.evaluate("() => window.__calls.slice()")
            pet.mouse.move(5, 5)
            pet.wait_for_timeout(120)
            calls_b = pet.evaluate("() => window.__calls.slice()")
            info["m2"] = {"on_pet": calls_a[-1] if calls_a else None, "blank": calls_b[-1] if calls_b else None}
            ck("M2_click_through_hotzone",
               calls_a and calls_a[-1] == ["ignore", False] and calls_b and calls_b[-1] == ["ignore", True],
               info["m2"])

            # M3 单击桌宠弹菜单
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            m3 = pet.evaluate("""() => ({
              items: Array.prototype.map.call(document.querySelectorAll('#petMenu button'), function (b) { return b.textContent.trim(); }),
              hidden: document.getElementById('petMenu').hidden,
              overflow: document.documentElement.scrollWidth - window.innerWidth,
              calls: window.__calls.slice()
            })""")
            info["m3"] = m3
            want_items = ["打开对话框", "听歌控制", "提醒喝水", "今日天气", "回到房间", "收进托盘"]
            ck("M3_click_pet_opens_menu", not m3["hidden"] and len(m3["items"]) == 6
               and all(w in " ".join(m3["items"]) for w in want_items) and m3["overflow"] <= 1
               and ["dragStart"] in m3["calls"] and ["dragEnd"] in m3["calls"], m3)
            raw_menu = SHOT / f"raw_menu_{args.tag}.png"
            pet.screenshot(path=str(raw_menu), omit_background=True)
            composite_pet(raw_menu, SHOT / f"k334_pet_menu_{args.tag}.png")

            # 再点一次桌宠关闭菜单
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => document.getElementById('petMenu').hidden", timeout=4000)

            # M4 拖动不误弹菜单
            pet.evaluate("() => { window.__calls = []; }")
            pet.mouse.move(150, 300)
            pet.mouse.down()
            pet.mouse.move(174, 314, steps=4)
            pet.mouse.up()
            pet.wait_for_timeout(150)
            m4 = pet.evaluate("() => ({calls: window.__calls.slice(), menuHidden: document.getElementById('petMenu').hidden})")
            info["m4"] = m4
            ck("M4_drag_moves_without_menu",
               ["dragStart"] in m4["calls"] and ["dragMove"] in m4["calls"] and ["dragEnd"] in m4["calls"]
               and m4["menuHidden"], m4)

            # M5 菜单 -> 打开对话框
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.evaluate("() => { window.__calls = []; }")
            pet.locator("#miChat").click()
            pet.wait_for_timeout(120)
            m5 = pet.evaluate("() => ({calls: window.__calls.slice(), menuHidden: document.getElementById('petMenu').hidden})")
            ck("M5_menu_open_chat_bridge", ["showChat"] in m5["calls"] and m5["menuHidden"], m5)

            # M6 天气：未设城市
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWeather").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('miniCard').textContent.includes('还没设置城市')", timeout=5000)
            m6 = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              menuHidden: document.getElementById('petMenu').hidden,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m6"] = m6
            ck("M6_weather_no_city_guide", m6["title"] == "今日天气" and "还没设置城市" in m6["body"]
               and "回主窗口设置" in m6["acts"] and m6["menuHidden"] and m6["overflow"] <= 1, m6)
            raw_w6 = SHOT / f"raw_weather_nocity_{args.tag}.png"
            pet.screenshot(path=str(raw_w6), omit_background=True)
            composite_pet(raw_w6, SHOT / f"k334_weather_nocity_{args.tag}.png")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)

            # M7 天气：有数据 + 卡片热区
            weather["mode"] = "ok"
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWeather").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .wx-temp')", timeout=5000)
            m7 = pet.evaluate("""() => {
              const c = document.getElementById('miniCard').getBoundingClientRect();
              return {title: document.getElementById('mcTitle').textContent,
                      body: document.getElementById('mcBody').textContent,
                      temp: document.querySelector('#miniCard .wx-temp').textContent,
                      desc: document.querySelector('#miniCard .wx-desc').textContent,
                      acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                      cardRect: [c.left, c.top, c.width, c.height],
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m7"] = m7
            ck("M7_weather_ok_card", m7["title"] == "今日天气" and "合肥" in m7["body"] and "晴" in m7["body"]
               and m7["temp"] == "12°" and "湿度 45%" in m7["body"] and "刷新" in m7["acts"]
               and m7["overflow"] <= 1, m7)
            # 鼠标从空白处移到卡片上：点击穿透应重新接管
            pet.mouse.move(5, 5)
            pet.wait_for_timeout(100)
            cx = m7["cardRect"][0] + 120
            cy = m7["cardRect"][1] + 40
            pet.evaluate("() => { window.__calls = []; }")
            pet.mouse.move(cx, cy)
            pet.wait_for_timeout(120)
            card_ignore = pet.evaluate("() => window.__calls.slice(-1)[0] || null")
            info["m7_hot"] = card_ignore
            ck("M7b_card_is_hotzone", card_ignore == ["ignore", False], card_ignore)
            raw_w7 = SHOT / f"raw_weather_ok_{args.tag}.png"
            pet.screenshot(path=str(raw_w7), omit_background=True)
            composite_pet(raw_w7, SHOT / f"k334_weather_ok_{args.tag}.png")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)

            # M7c 听歌控制：无会话引导
            music["mode"] = "none"
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miMusic").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcBody').textContent.includes('现在没有正在播放的音乐')", timeout=5000)
            m7c = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              menuHidden: document.getElementById('petMenu').hidden,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m7c"] = m7c
            ck("M7c_music_no_session", m7c["title"] == "听歌控制" and "现在没有正在播放的音乐" in m7c["body"]
               and "刷新" in m7c["acts"] and m7c["menuHidden"] and m7c["overflow"] <= 1, m7c)

            # M7d 听歌控制：播放中显示歌名/歌手/软件，上一首/暂停/下一首真实 POST
            music.update(mode="playing", title="晴天", artist="周杰伦", app="QQMusic.exe", playing=True)
            music["actions"] = []
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-title') && document.querySelector('#miniCard .mu-title').textContent.includes('晴天')", timeout=5000)
            m7d0 = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              song: document.querySelector('#miniCard .mu-title').textContent,
              sub: document.querySelector('#miniCard .mu-sub').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })
            })""")
            raw_m = SHOT / f"raw_music_card_{args.tag}.png"
            pet.screenshot(path=str(raw_m), omit_background=True)
            composite_pet(raw_m, SHOT / f"k334_music_card_{args.tag}.png")
            pet.locator("#mcActs button", has_text="下一首").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-title') && document.querySelector('#miniCard .mu-title').textContent.includes('稻香')", timeout=5000)
            m7d1 = pet.evaluate("""() => ({song: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent})""")
            pet.locator("#mcActs button", has_text="暂停").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('已暂停')", timeout=5000)
            m7d2 = pet.evaluate("""() => ({state: document.querySelector('#miniCard .mu-state').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m7d = {"initial": m7d0, "after_next": m7d1, "after_pause": m7d2, "actions": music["actions"]}
            info["m7d"] = m7d
            ck("M7d_music_controls", m7d0["title"] == "听歌控制" and "晴天" in m7d0["song"]
               and "周杰伦" in m7d0["sub"] and "QQMusic.exe" in m7d0["sub"]
               and all(any(w in a for a in m7d0["acts"]) for w in ["上一首", "暂停", "下一首", "刷新"])
               and "稻香" in m7d1["song"] and "正在播放" in m7d1["state"]
               and "已暂停" in m7d2["state"] and any("播放" in a for a in m7d2["acts"])
               and m7d["actions"] == ["next", "toggle"] and m7d2["overflow"] <= 1, m7d)
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)

            # M8 喝水提醒：真实后端 /api/pet/reminders/* + /api/settings
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWater").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcBody').textContent.includes('定时提醒还没开')", timeout=5000)
            w0 = pet.evaluate("() => ({title: document.getElementById('mcTitle').textContent, body: document.getElementById('mcBody').textContent, acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})")
            info["m8_disabled"] = w0
            ck("M8a_water_card_disabled", w0["title"] == "提醒喝水" and "定时提醒还没开" in w0["body"]
               and "开启定时提醒" in w0["acts"] and "我现在喝过啦" in w0["acts"], w0)

            pet.locator("#mcActs button", has_text="开启定时提醒").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('已开启喝水提醒') && document.getElementById('mcBody').textContent.includes('60 分钟')", timeout=5000)
            w1 = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})")
            st1 = get_json(base + "/api/pet/reminders/status")
            water_item = [x for x in st1.get("items", []) if x.get("kind") == "water"][0]
            info["m8_enabled"] = {"ui": w1, "setting": s.get("reminder.water_on"), "status": water_item}
            ck("M8b_water_enable_timer", str(s.get("reminder.water_on")).lower() in ("1", "true", "on")
               and "60 分钟" in w1["body"] and "10 分钟后再提醒" in w1["acts"] and "关闭定时" in w1["acts"]
               and water_item.get("enabled") is True and water_item.get("next_at", 0) > int(time.time() * 1000), info["m8_enabled"])
            raw_w8 = SHOT / f"raw_water_enabled_{args.tag}.png"
            pet.screenshot(path=str(raw_w8), omit_background=True)
            composite_pet(raw_w8, SHOT / f"k334_water_card_{args.tag}.png")

            pet.locator("#mcActs button", has_text="我现在喝过啦").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('喝过啦')", timeout=5000)
            st2 = get_json(base + "/api/pet/reminders/status")
            wi2 = [x for x in st2.get("items", []) if x.get("kind") == "water"][0]
            info["m8_ack"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi2}
            ck("M8c_water_ack_restarts", "喝过啦" in info["m8_ack"]["ui"] and wi2.get("pending") is False
               and int(wi2.get("last_done_at", 0)) > 0 and int(wi2.get("next_at", 0)) > int(time.time() * 1000), info["m8_ack"])

            pet.locator("#mcActs button", has_text="10 分钟后再提醒").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('10 分钟后再提醒你')", timeout=5000)
            st3 = get_json(base + "/api/pet/reminders/status")
            wi3 = [x for x in st3.get("items", []) if x.get("kind") == "water"][0]
            info["m8_snooze"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi3}
            ck("M8d_water_snooze", "10 分钟后再提醒你" in info["m8_snooze"]["ui"] and wi3.get("pending") is True
               and int(wi3.get("snooze_until", 0)) > int(time.time() * 1000), info["m8_snooze"])

            pet.locator("#mcActs button", has_text="关闭定时").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('已关闭定时喝水提醒')", timeout=5000)
            info["m8_disable"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "setting": s.get("reminder.water_on")}
            ck("M8e_water_disable_timer", "已关闭定时喝水提醒" in info["m8_disable"]["ui"]
               and str(s.get("reminder.water_on", "")).strip().lower() in ("0", "false", "off", ""), info["m8_disable"])
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)

            # ---------- 侧栏对话窗 ----------
            chat_msgs = [
                {"role": "assistant", "content": "今天也要记得喝水呀。", "seq": 1, "bracket": "", "emotion": "happy"},
                {"role": "user", "content": "我在呢", "seq": 2},
            ]
            chat_state = {"settings_posts": [], "auto_play": False,
                          "work": {"enabled": True, "state": "idle", "label": "", "title": "",
                                   "status_label": "", "task_id": "", "nickname": ""}}

            chat = ctx.new_page()
            chat.on("pageerror", lambda e: errs.append("chat:" + str(e)))
            chat.add_init_script(MOCK_CHAT)
            chat.set_viewport_size({"width": 344, "height": 470})

            def chat_route(route):
                u = urlparse(route.request.url)
                path = u.path
                method = route.request.method
                if path == "/api/settings/profile":
                    body = {"bot_nickname": "汤圆", "bot_avatar": ""}
                elif path == "/api/settings":
                    if method == "POST":
                        data = json.loads(route.request.post_data or "{}")
                        chat_state["settings_posts"].append(data)
                        if "voice.autoplay" in (data.get("patch") or {}):
                            chat_state["auto_play"] = bool(data["patch"]["voice.autoplay"])
                        body = {"ok": True}
                    else:
                        body = {"values": {"voice.autoplay": chat_state["auto_play"]}}
                elif path == "/api/session/current":
                    body = {"session_id": "k334-s1"}
                elif path == "/api/pet/work-status":
                    body = chat_state["work"]
                elif path.startswith("/api/session/k334-s1/messages"):
                    body = {"messages": chat_msgs[-8:]}
                elif path == "/api/message" and method == "POST":
                    data = json.loads(route.request.post_data or "{}")
                    chat_msgs.append({"role": "user", "content": data.get("content", ""), "seq": 3})
                    reply = {"role": "assistant", "content": "收到啦，我陪你聊会儿。", "seq": 4,
                             "bracket": "", "emotion": "happy", "audio": ""}
                    chat_msgs.append(reply)
                    body = {"ok": True, "reply": reply}
                else:
                    route.continue_()
                    return
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

            chat.route("**/api/**", chat_route)
            chat.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat.wait_for_function("() => window.__miniChatState && window.__miniChatState().rows === 2 && window.__miniChatState().title === '汤圆'", timeout=10000)
            m9 = chat.evaluate("""() => ({
              state: window.__miniChatState(),
              hasPet: !!document.querySelector('#petWrap, #pet, #petVid'),
              composerVisible: !!document.querySelector('#composer') && getComputedStyle(document.getElementById('composer')).display !== 'none',
              barTitle: document.getElementById('bar').textContent.replace(/\\s+/g, ' ').trim(),
              work: window.__miniChatState().work,
              overflow: document.documentElement.scrollWidth - window.innerWidth,
              bg: getComputedStyle(document.body).backgroundColor
            })""")
            info["m9"] = m9
            ck("M9_chat_panel_standalone", not m9["hasPet"] and m9["composerVisible"]
               and m9["state"]["rows"] == 2 and "今天也要记得喝水呀。" in m9["state"]["bubbles"]
               and m9["work"]["hidden"] is True and m9["overflow"] <= 1 and m9["bg"] != "rgba(0, 0, 0, 0)", m9)

            chat.locator("#inp").fill("在吗")
            chat.locator("#inp").press("Enter")
            chat.wait_for_function("() => window.__miniChatState().rows === 4 && window.__miniChatState().bubbles.includes('收到啦，我陪你聊会儿。')", timeout=8000)
            m10 = chat.evaluate("() => ({state: window.__miniChatState(), say: localStorage.getItem('deskpet.mini.say')})")
            info["m10"] = {"rows": m10["state"]["rows"], "bubbles": m10["state"]["bubbles"], "say": m10["say"]}
            ck("M10_chat_send_reply_and_broadcast", m10["state"]["rows"] == 4 and m10["say"]
               and "收到啦，我陪你聊会儿。" in m10["say"], info["m10"])
            chat_shot = SHOT / f"k334_chat_panel_{args.tag}.png"
            chat.screenshot(path=str(chat_shot))
            composite_desktop(raw_pet, chat_shot, SHOT / f"k334_side_by_side_{args.tag}.png")

            # M10b K337 工作台状态条：待审批高亮→点条回房间；进行中；关闭后隐藏
            def read_work():
                return chat.evaluate("""() => ({
                  hidden: document.getElementById('workStrip').hidden,
                  cls: document.getElementById('workStrip').className,
                  label: document.getElementById('workLabel').textContent,
                  chip: document.getElementById('workChip').textContent,
                  chipHidden: document.getElementById('workChip').hidden,
                  title: document.getElementById('workTitle').textContent,
                  tip: document.getElementById('workStrip').title,
                  work: window.__miniChatState().work,
                  overflow: document.documentElement.scrollWidth - window.innerWidth
                })""")
            chat_state["work"] = {"enabled": True, "state": "waiting", "label": "小布等你点一下",
                                  "title": "整理本周周报并生成周报.md", "status_label": "待审批",
                                  "task_id": "t-wait", "nickname": "小布", "platform": "workbuddy",
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 32000}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => !document.getElementById('workStrip').hidden && document.getElementById('workLabel').textContent === '小布等你点一下'", timeout=5000)
            w_wait = read_work()
            work_shot = SHOT / f"k334_chat_work_waiting_{args.tag}.png"
            chat.screenshot(path=str(work_shot))
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#workStrip").click()
            chat.wait_for_timeout(120)
            w_calls = chat.evaluate("() => window.__chatCalls.slice()")
            chat_state["work"] = {"enabled": True, "state": "working", "label": "小布正在干活",
                                  "title": "汇总今天的会议纪要", "status_label": "进行中",
                                  "task_id": "t-run", "nickname": "小布", "platform": "workbuddy",
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 11000}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => document.getElementById('workLabel').textContent === '小布正在干活'", timeout=5000)
            w_run = read_work()
            chat_state["work"] = {"enabled": True, "state": "idle", "label": "", "title": "", "status_label": "", "task_id": "", "nickname": ""}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => document.getElementById('workStrip').hidden", timeout=5000)
            w_idle = read_work()
            m10b = {"waiting": w_wait, "calls": w_calls, "working": w_run, "idle": w_idle}
            info["m10b"] = m10b
            ck("M10b_work_status_strip",
               w_wait["hidden"] is False and "st-waiting" in w_wait["cls"] and w_wait["chip"] == "待审批"
               and w_wait["title"] == "整理本周周报并生成周报.md" and "回房间处理" in w_wait["tip"]
               and "openRoom" in w_calls
               and w_run["hidden"] is False and "st-working" in w_run["cls"] and w_run["chip"] == "进行中"
               and w_run["title"] == "汇总今天的会议纪要"
               and w_idle["hidden"] is True and all(x["overflow"] <= 1 for x in (w_wait, w_run, w_idle)), m10b)

            # M11 桌宠收到对话窗广播：气泡 + 情绪（happy 内置差分）+ 说话条；并验证动作镜像仍保留
            pet.wait_for_function("() => { const s = window.__miniUiState(); return s.bubbleOpen && s.bubbleText.includes('收到啦'); }", timeout=5000)
            pet.wait_for_timeout(350)
            m11 = pet.evaluate("() => ({ui: window.__miniUiState(), mini: window.__miniState(), petSrc: document.getElementById('pet').getAttribute('src')})")
            info["m11"] = m11
            ck("M11_pet_bubble_and_emotion", m11["ui"]["bubbleOpen"] and "收到啦" in m11["ui"]["bubbleText"]
               and "happy" in (m11["petSrc"] or ""), m11)
            raw_b = SHOT / f"raw_pet_bubble_{args.tag}.png"
            pet.screenshot(path=str(raw_b), omit_background=True)
            composite_pet(raw_b, SHOT / f"k334_pet_bubble_{args.tag}.png")

            # 动作镜像 storage 广播：桌宠小窗照旧播主窗口动作素材
            chat.evaluate("""() => {
              localStorage.setItem('deskpet.pet.live', JSON.stringify({url:'/icons/avatar-bot-happy.png', loop:true, at:Date.now(), state:'happy'}));
              localStorage.setItem('deskpet.mini.talk', '1');
            }""")
            pet.wait_for_function("() => { const s = window.__miniState(); return s.live && s.live.url === '/icons/avatar-bot-happy.png' && (s.imgSrc || '').includes('avatar-bot-happy'); }", timeout=5000)
            pet.wait_for_function("() => window.__miniUiState().talking", timeout=3000)
            m12a = pet.evaluate("() => ({mini: window.__miniState(), talking: window.__miniUiState().talking})")
            chat.evaluate("() => localStorage.setItem('deskpet.mini.talk', '0')")
            pet.wait_for_function("() => !window.__miniUiState().talking", timeout=3000)
            m12 = {"live": m12a["mini"]["live"], "imgSrc": m12a["mini"]["imgSrc"], "talking_on": m12a["talking"],
                   "talking_off": pet.evaluate("() => window.__miniUiState().talking")}
            info["m12"] = m12
            ck("M12_pet_mirror_still_works", m12a["mini"]["live"] and m12a["mini"]["live"]["url"] == "/icons/avatar-bot-happy.png"
               and m12["talking_on"] is True and m12["talking_off"] is False, m12)

            # M13 对话窗按钮：声音开关写设置、收起只收对话窗、回房间
            chat.locator("#btnSound").click()
            chat.wait_for_timeout(150)
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#btnHide").click()
            chat.locator("#btnRoom").click()
            m13 = {"calls": chat.evaluate("() => window.__chatCalls.slice()"), "posts": chat_state["settings_posts"],
                   "autoPlay": chat.evaluate("() => window.__miniChatState().autoPlay")}
            info["m13"] = m13
            ck("M13_chat_buttons", "hideChat" in m13["calls"] and "openRoom" in m13["calls"]
               and any("voice.autoplay" in (p.get("patch") or {}) for p in m13["posts"]) and m13["autoPlay"] is True, m13)

            # M14 收起对话后只剩桌宠：气泡/说话点/菜单/卡片全部清掉，petWrap 无悬停提示
            chat.evaluate("""() => {
                localStorage.setItem('deskpet.mini.say', JSON.stringify({text:'收起来啦', emotion:'happy', at:Date.now(), seq:Date.now()}));
                localStorage.setItem('deskpet.mini.talk', '1');
            }""")
            pet.wait_for_function("() => { const s = window.__miniUiState(); return s.bubbleOpen && s.talking; }", timeout=3000)
            pet.evaluate("() => { if (typeof window.__quietCb === 'function') window.__quietCb(); else window.__miniQuiet(); }")
            pet.wait_for_timeout(150)
            m14 = pet.evaluate("""() => {
                const ui = window.__miniUiState();
                const stage = document.getElementById('stage');
                const visible = Array.from(stage.children).filter(function (el) {
                    return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
                }).map(function (el) { return el.id; });
                const tw = getComputedStyle(document.getElementById('miniTalk')).display;
                const pr = document.getElementById('pet').getBoundingClientRect();
                return {ui: ui, visible: visible, talkDisplay: tw,
                        wrapTitle: document.getElementById('petWrap').getAttribute('title'),
                        petVisible: pr.width > 0 && pr.height > 0,
                        bodyBg: getComputedStyle(document.body).backgroundColor,
                        overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m14"] = m14
            ck("M14_quiet_after_chat_close", (not m14["ui"]["menuOpen"]) and (not m14["ui"]["cardOpen"])
               and (not m14["ui"]["bubbleOpen"]) and (not m14["ui"]["talking"])
               and m14["visible"] == [] and m14["talkDisplay"] == "none" and m14["wrapTitle"] is None
               and m14["petVisible"] and m14["bodyBg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m14["overflow"] <= 1, m14)

            # 静态约定：壳体标题/版本、main.js IPC、新页面文件
            shell_txt = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
            main_txt = (ROOT / "electron" / "app" / "main.js").read_text(encoding="utf-8")
            pre_txt = (ROOT / "electron" / "app" / "preload.js").read_text(encoding="utf-8")
            mini_txt = (ROOT / "web" / "mini.html").read_text(encoding="utf-8")
            chat_txt = (ROOT / "web" / "mini_chat.html").read_text(encoding="utf-8")
            s1 = {"title": "只留桌宠" in shell_txt and "点它打开菜单" in shell_txt,
                  "ver": "20261220r" in shell_txt and "20261220q" not in (ROOT / "web" / "shell.html").read_text(encoding="utf-8"),
                  "ipc": all(k in main_txt for k in ["mini:show-chat", "mini:hide-chat", "mini:open-room", "mini:drag-start", "mini:drag-move", "mini:drag-end", "mini:ignore", "mini:quiet"]),
                  "preload": all(k in pre_txt for k in ["miniShowChat", "miniHideChat", "miniOpenRoom", "miniIgnore", "miniDragStart", "miniDragMove", "miniDragEnd", "onMiniQuiet"]),
                  "quiet_main": "function hideMiniChat()" in main_txt and "mini:quiet" in main_txt,
                  "music_card": all(k in mini_txt for k in ["miMusic", "openMusicCard", "/api/music/now", "/api/music/control", "听歌控制"]),
                  "work_strip": all(k in chat_txt for k in ["workStrip", "/api/pet/work-status", "refreshWork", "workLabel", "点这里回房间处理"]),
                  "main_chat": "createMiniChat" in main_txt and "mini_chat.html" in main_txt and "miniChatWin.destroy()" in main_txt}
            info["static"] = s1
            ck("S1_static_contracts", all(s1.values()), s1)

            ctx.close(); browser.close()

        ck("F1_no_js_errors", len(errs) == 0, errs[:8])
        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (SHOT / "k334_mini_layout_pw.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try: srv.should_exit = True
        except Exception: pass


if __name__ == "__main__":
    raise SystemExit(main())