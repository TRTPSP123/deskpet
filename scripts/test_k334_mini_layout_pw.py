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
import re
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
            weather = {"mode": "no_city", "gets": 0, "fail_next": 0}
            music = {"mode": "none", "title": "晴天", "artist": "周杰伦", "app": "QQMusic.exe", "playing": True, "actions": [], "now_gets": 0, "control_posts": 0, "fail_next": 0}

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
                    music["now_gets"] += 1
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(music_now(), ensure_ascii=False))
                elif u.path == "/api/music/control":
                    try:
                        act = json.loads(route.request.post_data or "{}").get("action", "")
                    except Exception:
                        act = ""
                    music["actions"].append(act)
                    music["control_posts"] += 1
                    if music.get("fail_next", 0) > 0:
                        music["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    if act == "next":
                        music.update(title="稻香", mode="playing", playing=True)
                    elif act == "prev":
                        music.update(title="晴天", mode="playing", playing=True)
                    elif act == "toggle":
                        music["playing"] = not music["playing"]
                    body = {"ok": True, "action": act, "performed": True, "now": music_now()}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/weather":
                    weather["gets"] += 1
                    if weather.get("fail_next", 0) > 0:
                        weather["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    if weather["mode"] == "no_city":
                        body = {"enabled": False, "city": "", "line": "", "data": None}
                    elif weather["mode"] == "ok2":
                        body = {
                            "enabled": True, "city": "合肥", "line": "合肥现在多云，15℃，湿度60%，风速8km/h",
                            "data": {"city": "合肥", "desc": "多云", "temp": 15, "feels": 17, "humidity": 60, "wind": 8},
                        }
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

            # M5 菜单 -> 打开对话框（含 K345 未读红点：对话窗不在前台时收到新消息标红，点开即清；在前台不标）
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '0'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '新消息来啦', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_function("() => window.__miniUnreadState && window.__miniUnreadState().count === 1 && window.__miniUnreadState().dot === true", timeout=3000)
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            m5_unread = pet.evaluate("() => ({state: window.__miniUnreadState(), cls: document.getElementById('miChat').className, text: document.getElementById('miChatTxt').textContent, aria: document.getElementById('miChat').getAttribute('aria-label')})")
            pet.evaluate("() => { window.__calls = []; }")
            pet.locator("#miChat").click()
            pet.wait_for_timeout(120)
            m5 = pet.evaluate("() => ({calls: window.__calls.slice(), menuHidden: document.getElementById('petMenu').hidden, unread: window.__miniUnreadState(), text: document.getElementById('miChatTxt').textContent})")
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '1'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '在对话窗里看到的消息', at: Date.now(), emotion: 'calm'})}));
            }""")
            pet.wait_for_timeout(150)
            m5_focused = pet.evaluate("() => window.__miniUnreadState()")
            m5["unread_before"] = m5_unread
            m5["focused"] = m5_focused
            info["m5"] = m5
            ck("M5_menu_open_chat_bridge", ["showChat"] in m5["calls"] and m5["menuHidden"]
               and m5_unread["state"]["count"] == 1 and m5_unread["state"]["dot"] is True
               and "has-unread" in m5_unread["cls"]
               and m5_unread["text"] == "打开对话框（1）" and "1 条未读" in m5_unread["aria"]
               and m5["text"] == "打开对话框"
               and m5["unread"]["count"] == 0 and m5["unread"]["dot"] is False
               and m5_focused["count"] == 0 and m5_focused["dot"] is False, m5)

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
            # M7f K342 天气卡「更新于 + 自动刷新」：静默刷新换成多云 15°；关卡片清掉定时器
            m7_updated = pet.evaluate("() => (document.querySelector('#miniCard .wx-updated') || {}).textContent || ''")
            gets_w0 = weather["gets"]
            weather["mode"] = "ok2"
            pet.evaluate("() => window.__miniPollWeather()")
            pet.wait_for_function("() => document.querySelector('#miniCard .wx-temp') && document.querySelector('#miniCard .wx-temp').textContent === '15°' && document.querySelector('#miniCard .wx-desc').textContent.includes('多云')", timeout=5000)
            m7f_ui = pet.evaluate("""() => ({
              temp: document.querySelector('#miniCard .wx-temp').textContent,
              desc: document.querySelector('#miniCard .wx-desc').textContent,
              meta: document.querySelector('#miniCard .wx-meta').textContent,
              updated: (document.querySelector('#miniCard .wx-updated') || {}).textContent || '',
              timer: window.__miniWeatherState().hasTimer,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            # M7h K352 手动刷新失败保留上次天气并给说明，不清空卡片
            weather["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => { const s = document.querySelector('#miniCard .wx-stale'); return s && s.textContent.includes('刚才没刷到'); }", timeout=4000)
            m7h = pet.evaluate("""() => ({
              temp: (document.querySelector('#miniCard .wx-temp') || {}).textContent || '',
              desc: (document.querySelector('#miniCard .wx-desc') || {}).textContent || '',
              stale: (document.querySelector('#miniCard .wx-stale') || {}).textContent || '',
              staleCount: document.querySelectorAll('#miniCard .wx-stale').length,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m7h"] = m7h
            ck("M7h_weather_refresh_failure_keeps_last",
               m7h["temp"] == "15°" and "多云" in m7h["desc"] and "刚才没刷到" in m7h["stale"]
               and m7h["staleCount"] == 1 and "刷新" in m7h["acts"] and m7h["overflow"] <= 1, m7h)
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            timer_after = pet.evaluate("() => window.__miniWeatherState().hasTimer")
            m7f = {"updated": m7_updated, "ui": m7f_ui, "gets": weather["gets"] - gets_w0, "timer_after": timer_after}
            info["m7f"] = m7f
            ck("M7f_weather_updated_line_and_auto_refresh",
               "更新于 " in m7_updated and "每 5 分钟自动刷新" in m7_updated
               and m7f_ui["temp"] == "15°" and "多云" in m7f_ui["desc"] and "湿度 60%" in m7f_ui["meta"]
               and "更新于 " in m7f_ui["updated"] and m7f_ui["timer"] is True
               and m7f["gets"] >= 1 and timer_after is False and m7f_ui["overflow"] <= 1, m7f)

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

            # M7g K346 听歌控制：请求中按钮禁用防连点；控制失败保留当前歌曲并给提示，按钮恢复可点
            pet.evaluate("""() => {
              const orig = window.fetch;
              window.__origFetch = orig;
              window.__releaseControl = null;
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/music/control') >= 0) {
                  return new Promise(function (resolve) {
                    window.__releaseControl = function () {
                      resolve(new Response(JSON.stringify({ok: true, action: 'toggle', performed: true,
                        now: {ok: true, supported: true, has_session: true, playing: true, status: 'playing',
                              title: '稻香', artist: '周杰伦', app: 'QQMusic.exe', at: 0}}),
                        {status: 200, headers: {'Content-Type': 'application/json'}}));
                    };
                  });
                }
                return orig.apply(this, arguments);
              };
            }""")
            pet.locator("#mcActs button", has_text="播放").click()
            pet.wait_for_function("() => window.__miniMusicState().busy === true", timeout=3000)
            m7g_busy = pet.evaluate("""() => ({state: window.__miniMusicState(),
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => window.__releaseControl && window.__releaseControl()")
            pet.wait_for_function("() => window.__miniMusicState().busy === false && document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('正在播放')", timeout=4000)
            m7g_after = pet.evaluate("""() => ({state: window.__miniMusicState(),
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => { window.fetch = window.__origFetch; }")
            cp0 = music["control_posts"]
            music["fail_next"] = 1
            pet.locator("#mcActs button", has_text="下一首").click()
            pet.wait_for_function("() => { const n = document.querySelector('#miniCard .mu-note'); return n && n.textContent.includes('刚才没切成'); }", timeout=4000)
            m7g_fail = pet.evaluate("""() => ({title: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent,
              note: document.querySelector('#miniCard .mu-note').textContent,
              busy: window.__miniMusicState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m7g = {"busy": m7g_busy, "after": m7g_after, "fail": m7g_fail,
                   "control_posts": music["control_posts"] - cp0, "fail_left": music["fail_next"]}
            info["m7g"] = m7g
            ck("M7g_music_busy_disable_and_error_keep",
               all(m7g_busy["disabled"]) and m7g_busy["state"]["busy"] is True
               and not any(m7g_after["disabled"]) and m7g_after["state"]["busy"] is False
               and "稻香" in m7g_fail["title"] and "正在播放" in m7g_fail["state"]
               and "刚才没切成" in m7g_fail["note"] and m7g_fail["busy"] is False
               and not any(m7g_fail["disabled"]) and m7g["control_posts"] >= 1
               and m7g["fail_left"] == 0 and m7g_fail["overflow"] <= 1, m7g)

            # M7e K338 听歌卡自动跟随外部切歌/暂停；关卡片后停止轮询
            gets_before = music["now_gets"]
            music.update(mode="playing", title="七里香", artist="周杰伦", app="QQMusic.exe", playing=False)
            pet.wait_for_function("() => { const t = document.querySelector('#miniCard .mu-title'); return t && t.textContent.includes('七里香') && document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('已暂停'); }", timeout=9000)
            gets_auto = music["now_gets"]
            m7e_auto = pet.evaluate("""() => ({song: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            gets_closed = music["now_gets"]
            pet.wait_for_timeout(5600)
            gets_after = music["now_gets"]
            m7e = {"auto": m7e_auto, "gets_before": gets_before, "gets_auto": gets_auto,
                   "gets_closed": gets_closed, "gets_after": gets_after}
            info["m7e"] = m7e
            ck("M7e_music_auto_sync_and_stop",
               "七里香" in m7e_auto["song"] and "已暂停" in m7e_auto["state"]
               and any("播放" in a for a in m7e_auto["acts"])
               and gets_auto > gets_before and gets_after == gets_closed, m7e)
            music.update(title="晴天", playing=True)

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
               and "下次提醒：" in w1["body"] and re.search(r"下次提醒：\d{2}:\d{2}", w1["body"]) is not None
               and water_item.get("enabled") is True and water_item.get("next_at", 0) > int(time.time() * 1000), info["m8_enabled"])
            raw_w8 = SHOT / f"raw_water_enabled_{args.tag}.png"
            pet.screenshot(path=str(raw_w8), omit_background=True)
            composite_pet(raw_w8, SHOT / f"k334_water_card_{args.tag}.png")

            pet.locator("#mcActs button", has_text="我现在喝过啦").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('喝过啦')", timeout=5000)
            st2 = get_json(base + "/api/pet/reminders/status")
            wi2 = [x for x in st2.get("items", []) if x.get("kind") == "water"][0]
            info["m8_ack"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi2}
            ck("M8c_water_ack_restarts", "喝过啦" in info["m8_ack"]["ui"] and "上次喝过：" in info["m8_ack"]["ui"]
               and re.search(r"上次喝过：\d{2}:\d{2}", info["m8_ack"]["ui"]) is not None
               and wi2.get("pending") is False
               and int(wi2.get("last_done_at", 0)) > 0 and int(wi2.get("next_at", 0)) > int(time.time() * 1000), info["m8_ack"])

            pet.locator("#mcActs button", has_text="10 分钟后再提醒").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('10 分钟后再提醒你')", timeout=5000)
            st3 = get_json(base + "/api/pet/reminders/status")
            wi3 = [x for x in st3.get("items", []) if x.get("kind") == "water"][0]
            info["m8_snooze"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi3}
            ck("M8d_water_snooze", "10 分钟后再提醒你" in info["m8_snooze"]["ui"] and "下次提醒：" in info["m8_snooze"]["ui"]
               and wi3.get("pending") is True
               and int(wi3.get("snooze_until", 0)) > int(time.time() * 1000), info["m8_snooze"])

            # M8f K351 喝水卡打开期间自动刷新（30 秒轮询；这里用可见入口触发静默刷新）且关卡片清定时器
            before_f = pet.evaluate("() => document.getElementById('mcBody').textContent")
            wi_before = [x for x in get_json(base + "/api/pet/reminders/status").get("items", []) if x.get("kind") == "water"][0]
            pet.evaluate("() => fetch('/api/pet/reminders/ack', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({kind:'water'})}).then(function(r){return r.json();})")
            pet.evaluate("() => window.__miniWaterRefresh()")
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.indexOf('10 分钟后再提醒你') < 0 && document.getElementById('mcBody').textContent.includes('上次喝过：')", timeout=5000)
            after_f = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, state: window.__miniWaterState(), overflow: document.documentElement.scrollWidth - window.innerWidth})")
            wi_after = [x for x in get_json(base + "/api/pet/reminders/status").get("items", []) if x.get("kind") == "water"][0]
            m8f = {"before": before_f, "after": after_f, "last_before": wi_before.get("last_done_at"),
                   "last_after": wi_after.get("last_done_at")}
            info["m8f"] = m8f
            ck("M8f_water_auto_refresh_while_open",
               "10 分钟后再提醒你" in before_f and "上次喝过：" in after_f["body"]
               and after_f["state"]["hasTimer"] is True and after_f["overflow"] <= 1
               and int(wi_after.get("last_done_at", 0)) > int(wi_before.get("last_done_at", 0)), m8f)

            # M8h K354 喝水操作请求中按钮禁用防连点，完成恢复
            st_now = get_json(base + "/api/pet/reminders/status")
            pet.evaluate("""(st) => {
              const orig = window.fetch;
              window.__origFetchW = orig;
              window.__waterRelease = null;
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/pet/reminders/ack') >= 0) {
                  return new Promise(function (resolve) {
                    window.__waterRelease = function () {
                      resolve(new Response(JSON.stringify(st), {status: 200, headers: {'Content-Type': 'application/json'}}));
                    };
                  });
                }
                return orig.apply(this, arguments);
              };
            }""", st_now)
            pet.locator("#mcActs button", has_text="我现在喝过啦").click()
            pet.wait_for_function("() => window.__miniWaterState().busy === true", timeout=3000)
            m8h_busy = pet.evaluate("""() => ({busy: window.__miniWaterState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => window.__waterRelease && window.__waterRelease()")
            pet.wait_for_function("() => window.__miniWaterState().busy === false && document.getElementById('mcBody').textContent.includes('喝过啦')", timeout=4000)
            m8h_after = pet.evaluate("""() => ({busy: window.__miniWaterState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            pet.evaluate("() => { window.fetch = window.__origFetchW; }")
            m8h = {"busy": m8h_busy, "after": m8h_after}
            info["m8h"] = m8h
            ck("M8h_water_busy_disables_buttons",
               m8h_busy["busy"] is True and len(m8h_busy["disabled"]) >= 2 and all(m8h_busy["disabled"])
               and m8h_after["busy"] is False and not any(m8h_after["disabled"])
               and m8h_after["overflow"] <= 1, m8h)

            pet.locator("#mcActs button", has_text="关闭定时").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('已关闭定时喝水提醒')", timeout=5000)
            info["m8_disable"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "setting": s.get("reminder.water_on")}
            ck("M8e_water_disable_timer", "已关闭定时喝水提醒" in info["m8_disable"]["ui"]
               and str(s.get("reminder.water_on", "")).strip().lower() in ("0", "false", "off", ""), info["m8_disable"])
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            info["m8_timer_after_close"] = pet.evaluate("() => window.__miniWaterState().hasTimer")
            ck("M8g_water_timer_stops_on_close", info["m8_timer_after_close"] is False, info["m8_timer_after_close"])

            # ---------- 侧栏对话窗 ----------
            chat_msgs = [
                {"role": "assistant", "content": "今天也要记得喝水呀。", "seq": 1, "bracket": "", "emotion": "happy"},
                {"role": "user", "content": "我在呢", "seq": 2},
            ]
            chat_state = {"settings_posts": [], "auto_play": False, "fail_next": 0, "message_posts": 0, "work_gets": 0,
                          "history_fail": 0, "current_fail": 0, "msg_gets": 0,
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
                    if chat_state.get("current_fail", 0) > 0:
                        chat_state["current_fail"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    body = {"session_id": "k334-s1"}
                elif path == "/api/pet/work-status":
                    chat_state["work_gets"] += 1
                    body = chat_state["work"]
                elif path.startswith("/api/session/k334-s1/messages"):
                    chat_state["msg_gets"] += 1
                    if chat_state.get("history_fail", 0) > 0:
                        chat_state["history_fail"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    body = {"messages": chat_msgs[-8:]}
                elif path == "/api/message" and method == "POST":
                    chat_state["message_posts"] += 1
                    if chat_state.get("fail_next", 0) > 0:
                        chat_state["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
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
                  time: document.getElementById('workTime').textContent,
                  timeHidden: document.getElementById('workTime').hidden,
                  title: document.getElementById('workTitle').textContent,
                  tip: document.getElementById('workStrip').title,
                  work: window.__miniChatState().work,
                  overflow: document.documentElement.scrollWidth - window.innerWidth
                })""")
            chat_state["work"] = {"enabled": True, "state": "waiting", "label": "小布等你点一下",
                                  "title": "整理本周周报并生成周报.md", "status_label": "待审批",
                                  "task_id": "t-wait", "nickname": "小布", "platform": "workbuddy",
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 32000,
                                  "waiting_count": 2, "working_count": 0,
                                  "active_items": [
                                    {"task_id": "t-wait", "title": "整理本周周报并生成周报.md", "nickname": "小布", "status": "waiting_approval", "status_label": "待审批"},
                                    {"task_id": "t-wait2", "title": "另一件等你确认的任务", "nickname": "小千", "status": "waiting_approval", "status_label": "待审批"}
                                  ]}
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
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 11000,
                                  "waiting_count": 0, "working_count": 3,
                                  "active_items": [
                                    {"task_id": "t-run", "title": "汇总今天的会议纪要", "nickname": "小布", "status": "running", "status_label": "进行中"},
                                    {"task_id": "t-run2", "title": "整理竞品对比表", "nickname": "小豆", "status": "running", "status_label": "进行中"}
                                  ]}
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
               w_wait["hidden"] is False and "st-waiting" in w_wait["cls"] and w_wait["chip"] == "待审批 2"
               and w_wait["time"] == "已用 32 秒" and w_wait["timeHidden"] is False
               and w_wait["title"] == "整理本周周报并生成周报.md" and "回房间处理" in w_wait["tip"]
               and "共 2 项待审批" in w_wait["tip"] and w_wait["work"].get("waiting_count") == 2
               and "还有 小千：另一件等你确认的任务" in w_wait["tip"]
               and w_wait["work"].get("active_items_count") == 2
               and "openRoom" in w_calls
               and w_run["hidden"] is False and "st-working" in w_run["cls"] and w_run["chip"] == "进行中 3"
               and w_run["time"] == "已用 11 秒" and "共 3 项进行中" in w_run["tip"]
               and "还有 小豆：整理竞品对比表" in w_run["tip"]
               and w_run["work"].get("working_count") == 3
               and w_run["title"] == "汇总今天的会议纪要"
               and w_idle["hidden"] is True and all(x["overflow"] <= 1 for x in (w_wait, w_run, w_idle)), m10b)

            # M10c K339 ↑/↓ 回捞历史输入（未发送草稿可恢复）
            inp_el = chat.locator("#inp")
            chat.evaluate("() => { window.__chatCalls = []; }")
            inp_el.fill("草稿别丢")
            inp_el.press("ArrowUp")
            h_up1 = inp_el.input_value()
            inp_el.press("ArrowDown")
            h_draft = inp_el.input_value()
            inp_el.fill("第二条")
            wg_before = chat_state["work_gets"]
            inp_el.press("Enter")
            chat.wait_for_function("() => window.__miniChatState().rows === 6 && window.__miniChatState().bubbles.includes('第二条')", timeout=8000)
            for _ in range(30):
                if chat_state["work_gets"] > wg_before:
                    break
                chat.wait_for_timeout(100)
            wg_after_send = chat_state["work_gets"]
            h_len = chat.evaluate("() => window.__miniChatState().historyLen")
            inp_el.press("ArrowUp"); h_up2 = inp_el.input_value()
            inp_el.press("ArrowUp"); h_up3 = inp_el.input_value()
            inp_el.press("ArrowDown"); h_down1 = inp_el.input_value()
            inp_el.press("ArrowDown"); h_down2 = inp_el.input_value()
            m10c = {"up1": h_up1, "draft": h_draft, "len": h_len, "up2": h_up2, "up3": h_up3,
                    "down1": h_down1, "down2": h_down2, "work_gets_before": wg_before,
                    "work_gets_after": wg_after_send, "overflow": chat.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")}
            info["m10c"] = m10c
            ck("M10c_input_history_recall",
               h_up1 == "在吗" and h_draft == "草稿别丢" and h_len == 2
               and h_up2 == "第二条" and h_up3 == "在吗" and h_down1 == "第二条" and h_down2 == ""
               and wg_after_send > wg_before and m10c["overflow"] <= 1, m10c)

            # M10d K340 发送失败给「再试一次」，点击原样重发、不重复气泡、成功清错误条
            chat_state["fail_next"] = 1
            posts_before = chat_state["message_posts"]
            inp_el.fill("这条会失败吗")
            inp_el.press("Enter")
            chat.wait_for_function("() => { const b = document.querySelector('.sys-retry .sys-btn'); return b && !window.__miniChatState().busy; }", timeout=10000)
            d_fail = chat.evaluate("""() => ({
              sys: (document.querySelector('.sys-retry') || {}).textContent || '',
              btn: (document.querySelector('.sys-retry .sys-btn') || {}).textContent || '',
              rows: window.__miniChatState().rows,
              typing: getComputedStyle(document.getElementById('typing')).display,
              sendDisabled: document.getElementById('send').disabled,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            chat.locator(".sys-retry .sys-btn").click()
            chat.wait_for_function("() => { const s = window.__miniChatState(); return !document.querySelector('.sys-retry') && s.rows === 8 && s.bubbles.filter(function (x) { return x.indexOf('收到啦') >= 0; }).length === 3; }", timeout=10000)
            d_ok = chat.evaluate("""() => ({
              rows: window.__miniChatState().rows,
              historyLen: window.__miniChatState().historyLen,
              bubbles: window.__miniChatState().bubbles,
              sysRetry: !!document.querySelector('.sys-retry'),
              userFailBubbles: window.__miniChatState().bubbles.filter(function (x) { return x === '这条会失败吗'; }).length,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            m10d = {"fail": d_fail, "ok": d_ok, "posts": chat_state["message_posts"] - posts_before}
            info["m10d"] = m10d
            ck("M10d_send_failure_retry",
               "没发出去" in d_fail["sys"] and d_fail["btn"] == "再试一次" and d_fail["typing"] == "none"
               and d_fail["sendDisabled"] is False and d_fail["overflow"] <= 1
               and d_ok["sysRetry"] is False and d_ok["historyLen"] == 3
               and d_ok["userFailBubbles"] == 1 and m10d["posts"] == 2
               and d_ok["overflow"] <= 1, m10d)

            # M10e K347 中文输入法组词中按 Enter / ↑ 不误发送、不抢历史
            posts_ime0 = chat_state["message_posts"]
            inp_el.fill("正在拼音")
            inp_el.evaluate("""el => {
              el.focus();
              el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', isComposing: true, keyCode: 229, bubbles: true, cancelable: true}));
              el.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp', code: 'ArrowUp', isComposing: true, keyCode: 229, bubbles: true, cancelable: true}));
            }""")
            chat.wait_for_timeout(250)
            m10e = chat.evaluate("""() => ({
              rows: window.__miniChatState().rows, busy: window.__miniChatState().busy,
              value: document.getElementById('inp').value,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            m10e["posts"] = chat_state["message_posts"] - posts_ime0
            info["m10e"] = m10e
            ck("M10e_ime_composing_guard",
               m10e["value"] == "正在拼音" and m10e["rows"] == 8 and m10e["busy"] is False
               and m10e["posts"] == 0 and m10e["overflow"] <= 1, m10e)
            inp_el.fill("")

            # M10f K348 历史加载失败给「重新加载」入口：拉消息失败/拉会话失败都能点一下恢复
            def open_chat_page():
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errs.append("chat2:" + str(e)))
                pg.add_init_script(MOCK_CHAT)
                pg.set_viewport_size({"width": 344, "height": 470})
                pg.route("**/api/**", chat_route)
                return pg

            chat_state["history_fail"] = 1
            chat2 = open_chat_page()
            chat2.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat2.wait_for_function("() => { const r = document.querySelector('.hist-retry'); return r && r.textContent.includes('历史消息没加载出来'); }", timeout=10000)
            f_fail = chat2.evaluate("""() => ({text: (document.querySelector('.hist-retry') || {}).textContent || '',
              btn: (document.querySelector('.hist-retry .sys-btn') || {}).textContent || '',
              rows: window.__miniChatState().rows,
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            chat2.locator(".hist-retry .sys-btn").click()
            chat2.wait_for_function("() => window.__miniChatState().rows === 8 && !document.querySelector('.hist-retry')", timeout=8000)
            f_ok = chat2.evaluate("() => ({rows: window.__miniChatState().rows, retry: !!document.querySelector('.hist-retry'), bubbles: window.__miniChatState().bubbles, overflow: document.documentElement.scrollWidth - window.innerWidth})")
            chat2.close()
            chat_state["current_fail"] = 1
            chat3 = open_chat_page()
            chat3.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat3.wait_for_function("() => { const r = document.querySelector('.hist-retry'); return r && r.textContent.includes('历史消息没加载出来'); }", timeout=10000)
            c_fail = chat3.evaluate("() => ((document.querySelector('.hist-retry .sys-btn') || {}).textContent || '')")
            chat3.locator(".hist-retry .sys-btn").click()
            chat3.wait_for_function("() => window.__miniChatState().rows === 8 && !document.querySelector('.hist-retry')", timeout=8000)
            c_ok = chat3.evaluate("() => ({rows: window.__miniChatState().rows, retry: !!document.querySelector('.hist-retry')})")
            chat3.close()
            m10f = {"msg_fail": f_fail, "msg_ok": f_ok, "cur_btn": c_fail, "cur_ok": c_ok}
            info["m10f"] = m10f
            ck("M10f_history_load_retry",
               "历史消息没加载出来" in f_fail["text"] and f_fail["btn"] == "重新加载" and f_fail["rows"] == 0
               and f_fail["overflow"] <= 1 and f_ok["rows"] == 8 and f_ok["retry"] is False
               and "今天也要记得喝水呀。" in f_ok["bubbles"] and f_ok["overflow"] <= 1
               and c_fail == "重新加载" and c_ok["rows"] == 8 and c_ok["retry"] is False, m10f)

            # M10g K349 对话窗回到前台立即刷新：focus 时马上拉工作状态和新消息
            wg_f0 = chat_state["work_gets"]; mg_f0 = chat_state["msg_gets"]
            chat.evaluate("() => window.dispatchEvent(new Event('focus'))")
            for _ in range(30):
                if chat_state["work_gets"] > wg_f0 and chat_state["msg_gets"] > mg_f0:
                    break
                chat.wait_for_timeout(100)
            m10g = {"work_delta": chat_state["work_gets"] - wg_f0, "msg_delta": chat_state["msg_gets"] - mg_f0,
                    "rows": chat.evaluate("() => window.__miniChatState().rows"),
                    "overflow": chat.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")}
            info["m10g"] = m10g
            ck("M10g_focus_refreshes_status_and_messages",
               m10g["work_delta"] >= 1 and m10g["msg_delta"] >= 1 and m10g["rows"] == 8
               and m10g["overflow"] <= 1, m10g)

            # M10h K350 超长链接/无空格文本在气泡内强制换行，不把对话窗撑出横向滚动
            long_url = "https://example.com/" + ("a" * 160) + "?x=" + ("b" * 80)
            inp_el.fill(long_url)
            inp_el.press("Enter")
            chat.wait_for_function("() => { const s = window.__miniChatState(); return s.rows === 8 && !s.busy && s.bubbles.some(function (x) { return x.indexOf('https://example.com/') === 0; }); }", timeout=8000)
            m10h = chat.evaluate("""() => {
              const me = Array.from(document.querySelectorAll('.row.me .bub')).pop();
              return {rows: window.__miniChatState().rows,
                      pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
                      bubOverflow: me ? me.scrollWidth - me.clientWidth : -1,
                      bubText: me ? me.textContent.slice(0, 40) : ''};
            }""")
            info["m10h"] = m10h
            ck("M10h_long_text_wrap_no_overflow",
               m10h["rows"] == 8 and m10h["pageOverflow"] <= 1 and m10h["bubOverflow"] <= 1
               and m10h["bubText"].startswith("https://example.com/"), m10h)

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

            # M13 对话窗按钮：声音开关写设置、收起只收对话窗、回房间、Esc 快捷收起（组词中不误触）
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#inp").evaluate("""el => el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', isComposing: true, bubbles: true, cancelable: true}))""")
            chat.wait_for_timeout(100)
            esc_ime_calls = chat.evaluate("() => window.__chatCalls.slice()")
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.keyboard.press("Escape")
            chat.wait_for_timeout(100)
            esc_calls = chat.evaluate("() => window.__chatCalls.slice()")
            info["m13_esc"] = {"ime": esc_ime_calls, "esc": esc_calls}
            ck("M13a_escape_hides_chat", esc_ime_calls == [] and "hideChat" in esc_calls, info["m13_esc"])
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
                  "ver": "20261220s" in shell_txt and "20261220r" not in (ROOT / "web" / "shell.html").read_text(encoding="utf-8"),
                  "ipc": all(k in main_txt for k in ["mini:show-chat", "mini:hide-chat", "mini:open-room", "mini:drag-start", "mini:drag-move", "mini:drag-end", "mini:ignore", "mini:quiet"]),
                  "preload": all(k in pre_txt for k in ["miniShowChat", "miniHideChat", "miniOpenRoom", "miniIgnore", "miniDragStart", "miniDragMove", "miniDragEnd", "onMiniQuiet"]),
                  "quiet_main": "function hideMiniChat()" in main_txt and "mini:quiet" in main_txt,
                  "music_card": all(k in mini_txt for k in ["miMusic", "openMusicCard", "/api/music/now", "/api/music/control", "听歌控制"]),
                  "music_auto": all(k in mini_txt for k in ["musicPollTimer", "function pollMusic", "setInterval(pollMusic, 5000)", "musicSigOf", "clearInterval(musicPollTimer)"]),
                  "water_time": all(k in mini_txt for k in ["上次喝过：", "下次提醒：", "last_done_at", "snooze_until"]),
                  "water_auto": all(k in mini_txt for k in ["waterPollTimer", "function pollWater", "setInterval(pollWater, 30000)", "clearInterval(waterPollTimer)"]),
                  "water_busy": all(k in mini_txt for k in ["setWaterButtonsBusy", "window.__miniWaterState"]),
                  "weather_stale": all(k in mini_txt for k in ["lastWeather", "刚才没刷到", "wx-stale"]),
                  "weather_auto": all(k in mini_txt for k in ["weatherPollTimer", "function pollWeather", "setInterval(pollWeather, 300000)", "wx-updated", "更新于 ", "clearInterval(weatherPollTimer)"]),
                  "work_strip": all(k in chat_txt for k in ["workStrip", "/api/pet/work-status", "refreshWork", "workLabel", "点这里回房间处理"]),
                  "input_history": all(k in chat_txt for k in ["sentHistory", "histIdx", "histDraft", "ArrowUp", "ArrowDown"]),
                  "retry_send": all(k in chat_txt for k in ["addRetrySys", "再试一次", "isRetry"]),
                  "work_elapsed": all(k in chat_txt for k in ["workTime", "workFmtElapsed", "已用 ", "refreshWork();"]),
                  "work_counts": all(k in chat_txt for k in ["waiting_count", "working_count", "（共 ", " 项", "active_items", "还有 "]),
                  "unread_dot": all(k in mini_txt for k in ["miChatDot", "setUnread", "deskpet.mini.chatfocus", "has-unread"])
                                and all(k in chat_txt for k in ["markChatFocus", "deskpet.mini.chatfocus"]),
                  "unread_count": all(k in mini_txt for k in ["miChatTxt", "条未读新消息", "打开对话框"]),
                  "music_busy": all(k in mini_txt for k in ["setMusicButtonsBusy", "button:disabled", "刚才没切成", "lastMusic"]),
                  "ime_guard": "e.isComposing || e.keyCode === 229" in chat_txt,
                  "esc_hide": "e.key !== \"Escape\" || e.isComposing" in chat_txt and "miniHideChat" in chat_txt,
                  "history_retry": all(k in chat_txt for k in ["重新加载", "loadSessionAndRecent", "hist-retry"]),
                  "focus_refresh": "if (SID) poll();" in chat_txt and "refreshWork();" in chat_txt.split("window.addEventListener(\"focus\"")[1].split("});")[0],
                  "long_text_wrap": "overflow-wrap:anywhere" in chat_txt,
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