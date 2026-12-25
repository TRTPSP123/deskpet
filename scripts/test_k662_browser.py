# -*- coding: utf-8 -*-
"""K662 浏览器侧验收（本机 Edge + 临时后端，读源码 web 目录）。

运行：python -X utf8 scripts/test_k662_browser.py
输出：eval/autonomy/k662_browser.json

覆盖：
  1. voice-light.html 预览页顶部有「← 回小桌主界面」，点了真能回 shell.html
  2. mini_chat.html 顶栏「🏠 回房间」是带字按钮、文字完整、不超出 344px 宽的对话小窗
  3. mini.html（300×400）：光标不在时头顶按钮不出现 → 停在桌宠上冒出「回房间」（在窗口内、贴着头顶）→
     点桌宠开菜单时让位隐藏 → 关掉菜单后又能冒出来（不卡死）
  4. shell.html（1668×796）：头像下方常驻「💡 说话灯光 · 开」→ 点一下关（落盘 off）→ 再点开并自动试亮；
     「⋯→形象设置」菜单不再超出窗口，滚到底能点到「说话灯光」「导入形象」
"""
from __future__ import annotations

import json
import os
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k662-br-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait(page, js: str, pred, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = page.evaluate(js)
            if pred(last):
                return True, last
        except Exception as exc:  # noqa: BLE001
            last = f"ERR:{exc}"
        time.sleep(0.12)
    return False, last


def voice_light_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 1280, "height": 860})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/voice-light.html", wait_until="domcontentloaded")
    info = page.evaluate("""(() => { var a = document.getElementById('backHome'); if (!a) return null; var r = a.getBoundingClientRect();
        var cs = getComputedStyle(a); return {text: a.textContent.trim(), href: a.getAttribute('href'),
        vis: !!(r.width && r.height) && cs.visibility !== 'hidden' && cs.display !== 'none', top: r.top, left: r.left}; })()""")
    ck("voice-light 预览页顶部有「← 回小桌主界面」且可见",
       bool(info and info.get("vis") and "回小桌主界面" in (info.get("text") or "") and (info.get("href") or "").endswith("/shell.html")), info)
    page.click("#backHome")
    try:
        page.wait_for_url("**/shell.html*", timeout=6000, wait_until="commit")
    except Exception:
        pass
    back_ok = "/shell.html" in page.url
    ck("点「回小桌主界面」→ 真的回到 shell.html", back_ok, page.url)
    ck("voice-light 页无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"info": info, "urlAfter": page.url}


def mini_chat_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 344, "height": 470})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini_chat.html", wait_until="domcontentloaded")
    page.wait_for_timeout(400)
    info = page.evaluate("""(() => { var b = document.getElementById('btnRoom'); if (!b) return null; var r = b.getBoundingClientRect();
        var cs = getComputedStyle(b); return {text: b.textContent.trim(), title: b.getAttribute('title'), w: Math.round(r.width), h: Math.round(r.height),
        right: Math.round(r.right), left: Math.round(r.left), fs: cs.fontSize, iw: innerWidth}; })()""")
    ck("mini_chat 顶栏是带字的「🏠 回房间」按钮（不再是看不懂的 ▣）",
       bool(info and "回房间" in (info.get("text") or "") and "▣" not in (info.get("text") or "") and info.get("w", 0) >= 50), info)
    ck("mini_chat「回房间」按钮完整落在 344px 宽的小窗内",
       bool(info and info["left"] >= 0 and info["right"] <= info["iw"] and info["h"] > 0), info)
    ck("mini_chat 无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"btnRoom": info}


def mini_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 300, "height": 400})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini.html", wait_until="domcontentloaded")
    ok, _ = _wait(page, "typeof window.__miniHomeState === 'function'", lambda v: v is True, 10)
    ck("mini.html 独立打开：__miniHomeState 就绪", ok)
    page.mouse.move(150, 30)
    page.wait_for_timeout(150)
    hs0 = page.evaluate("window.__miniHomeState()")
    ck("光标不在桌宠上时，头顶「回房间」不显示（画面里只有桌宠）", bool(hs0 and hs0.get("hidden") is True), hs0)
    page.mouse.move(150, 294)  # petWrap 中心（left 50 + 100, top 194 + 100）
    okh, hsv = _wait(page, "window.__miniHomeState()", lambda x: isinstance(x, dict) and x.get("hidden") is False, 4)
    hr = (hsv or {}).get("rect") if isinstance(hsv, dict) else None
    ck("鼠标停在桌宠身上 → 头顶冒出「🏠 回房间」", okh and "回房间" in ((hsv or {}).get("text") or ""), hsv)
    ok_in = bool(hr and hr["w"] > 0 and hr["left"] >= 0 and hr["right"] <= 300 and hr["top"] >= 0 and hr["bottom"] <= 400
                 and abs(hr["cx"] - 150) <= 4 and hr["bottom"] <= 194 + 8)
    ck("「回房间」在窗口内、水平居中、贴着头顶（不被裁、不挡脸）", ok_in, hr)
    page.mouse.down(); page.mouse.up()  # 点桌宠 → 开菜单
    okm, _ = _wait(page, "!document.getElementById('petMenu').hidden", lambda v: v is True, 3)
    hs1 = page.evaluate("window.__miniHomeState()")
    ck("点桌宠开菜单 → 菜单弹出，同时头顶按钮让位隐藏（不重叠）", okm and bool(hs1 and hs1.get("hidden") is True), {"menu": okm, "home": hs1})
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    page.mouse.move(150, 294)
    okh2, hsv2 = _wait(page, "window.__miniHomeState()", lambda x: isinstance(x, dict) and x.get("hidden") is False, 3)
    ck("关掉菜单后再把鼠标停在桌宠上 → 「回房间」能再次冒出（状态不卡死）", okh2, hsv2)
    ck("mini.html 无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"hs0": hs0, "hs_hover": hsv, "hs_menu": hs1}


def shell_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 1668, "height": 796})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_timeout(900)
    page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
    page.wait_for_timeout(200)
    info = page.evaluate("""(() => { var b = document.getElementById('voiceLightBtn'); if (!b) return null; var r = b.getBoundingClientRect();
        var cs = getComputedStyle(b); return {text: b.textContent.trim(), pressed: b.getAttribute('aria-pressed'), w: Math.round(r.width), h: Math.round(r.height),
        x: r.left + r.width/2, y: r.top + r.height/2, right: Math.round(r.right), vis: !!(r.width && r.height) && cs.visibility !== 'hidden' && cs.display !== 'none'}; })()""")
    ck("主窗（1668×796）头像下方常驻「💡 说话灯光 · 开」且可见",
       bool(info and info.get("vis") and info["text"] == "💡 说话灯光 · 开" and info.get("pressed") == "true"), info)
    vin = page.evaluate("(() => { var r = document.querySelector('#facebox').getBoundingClientRect(); return {l: r.left, t: r.top, r: r.right, b: r.bottom}; })()")
    ck("「说话灯光」胶囊落在右侧立绘那一列里（水平不出卡片、在窗口内）",
       bool(info and vin and info["x"] >= vin["l"] and info["x"] <= vin["r"] and 0 < info["y"] < 796), {"vlBtn": info, "facebox": vin})

    def vl_click():
        # 养成胶囊是异步出现的，可能把这一行挤动，所以每次点之前重新量一下
        b = page.evaluate("(() => { var b = document.getElementById('voiceLightBtn'); var r = b.getBoundingClientRect(); return {x: r.left + r.width/2, y: r.top + r.height/2}; })()")
        page.mouse.click(b["x"], b["y"])
        return b

    vl_click()
    ok1, _ = _wait(page, "window.__shellVoiceLightDebug().enabled", lambda v: v is False, 3)
    st = page.evaluate("({txt: document.getElementById('voiceLightBtn').textContent.trim(), pressed: document.getElementById('voiceLightBtn').getAttribute('aria-pressed'), off: document.getElementById('voiceLightBtn').classList.contains('off'), ls: localStorage.getItem('deskpet.voiceLight'), chk: document.getElementById('voiceLightChk').checked})")
    ck("点胶囊 → 说话灯光关：文案变『关』、aria-pressed=false、偏好落盘 off、菜单勾选同步",
       ok1 and st["txt"] == "💡 说话灯光 · 关" and st["pressed"] == "false" and st["off"] is True and st["ls"] == "off" and st["chk"] is False, st)
    vl_click()
    ok2, v2 = _wait(page, "window.__shellVoiceLightDebug().enabled", lambda v: v is True, 3)
    ok3, v3 = _wait(page, "({v: document.getElementById('facebox').classList.contains('voicing'), txt: document.getElementById('voiceLightBtn').textContent.trim(), ls: localStorage.getItem('deskpet.voiceLight')})",
                    lambda x: isinstance(x, dict) and x.get("v") is True, 3)
    ck("再点一下 → 说话灯光开（落盘 on）并自动试亮一句（#facebox.voicing=true）", ok2 and ok3, {"enabled": v2, "sim": v3})
    page.evaluate("window.__shellVoiceLightStop && window.__shellVoiceLightStop()")
    # 形象设置菜单
    page.evaluate("document.getElementById('faceMenuBtn').click()")
    page.wait_for_timeout(200)
    fm = page.evaluate("""(() => { var m = document.getElementById('faceMenu'); var r = m.getBoundingClientRect(); var cs = getComputedStyle(m);
        var out = {hidden: m.hidden, top: r.top, bottom: r.bottom, ih: innerHeight, sh: m.scrollHeight, ch: m.clientHeight, oy: cs.overflowY};
        m.scrollTop = m.scrollHeight;
        var c = document.getElementById('voiceLightChk').getBoundingClientRect();
        var b = document.getElementById('petpackBtn').getBoundingClientRect();
        var e = document.getElementById('petOverlayBtn').getBoundingClientRect();
        out.chk = {t: c.top, b: c.bottom, in: c.top >= 0 && c.bottom <= innerHeight};
        out.pack = {t: b.top, b: b.bottom, in: b.top >= 0 && b.bottom <= innerHeight};
        out.overlay = {t: e.top, b: e.bottom, in: e.top >= 0 && e.bottom <= innerHeight};
        out.scrollTop = m.scrollTop;
        return out; })()""")
    ck("「⋯→形象设置」菜单在 796 高窗口里不越界（bottom 收在视口内、超高可滚）",
       bool(fm and fm["hidden"] is False and fm["bottom"] <= fm["ih"] + 1 and fm["oy"] in ("auto", "scroll")), fm)
    ck("菜单滚到底：『说话灯光』『导入形象』都能点到",
       bool(fm and fm["chk"]["in"] and fm["pack"]["in"]), fm)
    page.evaluate("document.getElementById('faceMenuBtn').click()")
    ck("shell.html 无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"vlBtn": info, "vlOff": st, "faceMenu": fm}


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K662_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K662_PORT"] = str(port)
    (TMP / "appdata").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K662_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K662_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ev: dict = {}
    try:
        up = False
        for _ in range(90):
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
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                ev["voiceLight"] = voice_light_checks(browser, base)
                ev["miniChat"] = mini_chat_checks(browser, base)
                ev["mini"] = mini_checks(browser, base)
                ev["shell"] = shell_checks(browser, base)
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
    out = {"suite": "k662_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k662_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK662 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())