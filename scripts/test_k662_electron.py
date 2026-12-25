# -*- coding: utf-8 -*-
"""K662 真 Electron 验收：迷你窗回房间入口是否好找、真能回主界面 + 主窗「说话灯光」按钮是否好找。

运行：python -X utf8 scripts/test_k662_electron.py
输出：eval/autonomy/k662_electron.json + 截图

场景 A（普通迷你窗）：
  A0. 主窗头像下方常驻「💡 说话灯光」按钮可见；点一下关、再点一下开并自动试亮一句
  A1. 「⋯→形象设置」菜单不再超出窗口（超高可滚，底部开关能滚到可见）
  A2. 点 ▭ 进迷你窗 → 刚出现时头顶「回房间」按钮不显示（画面里只有桌宠）
  A3. 鼠标停在桌宠上 → 头顶冒出「🏠 回房间」→ 在窗口内、在头顶 → 点它 → 主窗回来
  A4. 再点 ▭ → 点桌宠 → 菜单（此时头顶按钮隐藏）→ 点「回到房间」→ 主窗回来
场景 B（预置 mini-state.json 贴右边躲起来，和用户本机 22:38:51 的状态一致）：
  B1. 迷你窗出生即 tucked（只露 64px 小半边）
  B2. 鼠标靠近小半边 → 探头 → 头顶「🏠 回房间」可见 → 点它 → 主窗回来
  B3. 再进 → 探头 → 点桌宠 → 菜单「回到房间」→ 主窗回来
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
from websockets.sync.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
ELECTRON = ROOT / "electron" / "runtime" / "electron.exe"
APP_DIR = ROOT / "electron" / "app"
TMP = Path(tempfile.mkdtemp(prefix="dp-k662-el-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _targets(cdp: int) -> list[dict]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cdp}/json/list", timeout=1.5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return []


class CdpPage:
    """迷你窗是独立 BrowserWindow，Playwright connect_over_cdp 不挂进 pages；用原始 CDP。"""

    def __init__(self, ws_url: str):
        self.ws = ws_connect(ws_url, max_size=None, open_timeout=5, legacy=True)
        self.seq = 0

    def call(self, method: str, params: dict | None = None, timeout: float = 8.0):
        self.seq += 1
        mid = self.seq
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            raw = self.ws.recv(timeout=max(0.1, end - time.time()))
            msg = json.loads(raw)
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("CDP error: " + json.dumps(msg["error"], ensure_ascii=False))
                return msg.get("result") or {}
        raise TimeoutError("CDP timeout: " + method)

    def eval(self, expr: str):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise RuntimeError("JS exception: " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:400])
        return (r.get("result") or {}).get("value")

    def evaluate(self, expr: str, *a, **k):
        return self.eval(expr)

    def mouse(self, kind: str, x: float, y: float):
        t = {"move": "mouseMoved", "down": "mousePressed", "up": "mouseReleased"}[kind]
        p = {"type": t, "x": x, "y": y, "button": "left" if kind != "move" else "none", "buttons": 1 if kind != "move" else 0}
        if kind != "move":
            p["clickCount"] = 1
        return self.call("Input.dispatchMouseEvent", p)

    def hover(self, x: float, y: float):
        self.mouse("move", x, y)

    def click(self, x: float, y: float):
        self.mouse("move", x, y)
        time.sleep(0.05)
        self.mouse("down", x, y)
        time.sleep(0.06)
        self.mouse("up", x, y)

    def screenshot(self, path: str):
        r = self.call("Page.captureScreenshot", {"format": "png"})
        import base64
        Path(path).write_bytes(base64.b64decode(r.get("data") or ""))

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


def _wait_mini(cdp: int, timeout: float = 12.0):
    end = time.time() + timeout
    while time.time() < end:
        for t in _targets(cdp):
            if "/mini.html" in (t.get("url") or "") and t.get("webSocketDebuggerUrl"):
                try:
                    return CdpPage(t["webSocketDebuggerUrl"])
                except Exception:
                    pass
        time.sleep(0.25)
    return None


def _wait_eval(page, expr: str, pred, timeout: float = 8.0, arg=None):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = page.evaluate(expr, arg) if arg is not None else page.evaluate(expr)
            if pred(last):
                return True, last
        except Exception as exc:
            last = f"ERR:{exc}"
        time.sleep(0.2)
    return False, last


def _wait(shell, js: str, pred, timeout: float = 8.0):
    return _wait_eval(shell, js, pred, timeout)


def _mini_rect(mini, sel: str):
    return mini.eval(f"""(() => {{ var e = document.querySelector({json.dumps(sel)}); if (!e) return null;
      var r = e.getBoundingClientRect(); return {{x: r.left, y: r.top, w: r.width, h: r.height,
      cx: r.left + r.width / 2, cy: r.top + r.height / 2, hidden: !!e.hidden && e.offsetParent === null}}; }})()""")


def _click_shell_btn(shell, sel: str):
    box = shell.evaluate(f"""(() => {{ var b = document.querySelector({json.dumps(sel)}); if (!b) return null; var r = b.getBoundingClientRect();
        var x = r.left + r.width/2, y = r.top + r.height/2; var e = document.elementFromPoint(x, y);
        return {{x: x, y: y, w: r.width, h: r.height, hit: e ? (e.id || e.className || e.tagName) : null}}; }})()""")
    if box and box["w"] > 0:
        shell.mouse.click(box["x"], box["y"])
    return box


def _launch(port: int, cdp: int, appdata: Path, sid: str):
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(appdata)
    env["DESKPET_DEV"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env[f"{sid}_DATA_DIR"] = str(appdata / "DeskPet" / "data")
    env[f"{sid}_PORT"] = str(port)
    wrapper = f"""
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["{sid}_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {{}}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
from app.main import app as fastapi_app
async def app(scope, receive, send):
    if scope["type"] == "http" and scope.get("path") == "/api/settings/autostart":
        body = b'{{"on":"skip-in-test"}}'
        await send({{"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]}})
        await send({{"type": "http.response.body", "body": body}})
        return
    await fastapi_app(scope, receive, send)
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["{sid}_PORT"]), log_level="warning")
"""
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    e_env = os.environ.copy()
    e_env["APPDATA"] = str(appdata)
    e_env["DESKPET_URL"] = base
    elog = TMP / f"electron_{cdp}.log"
    ef = open(elog, "wb")
    ep = subprocess.Popen(
        [str(ELECTRON), str(APP_DIR), f"--remote-debugging-port={cdp}",
         f"--user-data-dir={appdata / 'electron-profile'}",
         "--disable-gpu", "--no-first-run", "--no-default-browser-check",
         "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
        cwd=str(ROOT), env=e_env, stdout=ef, stderr=ef,
    )
    return base, server, ep, ef, elog


def _stop(ep, server, ef):
    for p in (ep, server):
        try:
            if p is not None and p.poll() is None:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, timeout=10)
        except Exception:
            try:
                if p is not None:
                    p.kill()
            except Exception:
                pass
    try:
        ef.close()
    except Exception:
        pass


def _up(base: str, server) -> bool:
    for _ in range(100):
        if server.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def _cdp_up(cdp: int, ep) -> bool:
    for _ in range(80):
        if _targets(cdp):
            return True
        if ep.poll() is not None:
            return False
        time.sleep(0.25)
    return False


def _wait_shell(browser, cdp: int, timeout: float = 25.0):
    end = time.time() + timeout
    while time.time() < end:
        for ctx in browser.contexts:
            for p in ctx.pages:
                try:
                    if "shell.html" in (p.url or ""):
                        return p
                except Exception:
                    pass
        time.sleep(0.25)
    return None


def _close_tour(shell):
    """首次打开示例导览（#tourModal）会盖住标题栏；测点 ▭ 之前先把它关掉。"""
    try:
        return shell.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click(); return true;} return false;})()")
    except Exception:
        return False


_MINI_READY_JS = "({ready:document.readyState, fn:typeof window.__miniEdgeState, hv: typeof window.__miniHomeState})"


def _mini_ready_pred(x):
    return isinstance(x, dict) and x.get("ready") == "complete" and x.get("fn") == "function" and x.get("hv") == "function"


def _enter_mini(shell, cdp: int, label: str, tag: str):
    """点主窗 ▭ 进迷你窗；返回 (mini CdpPage | None, ready_detail)。
    - 偶尔第一根 CDP 连接会挂在导航前的旧上下文上（一直返回 loading），重连一次即可；
    - 首次打开示例导览（#tourModal）会在页面加载约 1 秒后盖住整个窗口，点之前先确认那一下
      真的落在 #btnMini 上，落不上就关掉导览再点。"""
    box = None
    for _try in range(5):
        _close_tour(shell)
        time.sleep(0.12)
        probe = shell.evaluate("""(() => { var b = document.querySelector('#btnMini'); if (!b) return null; var r = b.getBoundingClientRect();
            var x = r.left + r.width/2, y = r.top + r.height/2; var e = document.elementFromPoint(x, y);
            return {x: x, y: y, w: r.width, h: r.height, hit: e ? (e.id || e.className || e.tagName) : null}; })()""")
        if probe and probe.get("w") > 0 and probe.get("hit") == "btnMini":
            shell.mouse.click(probe["x"], probe["y"])
            box = probe
            break
        box = probe
        time.sleep(0.45)
    mini, v, ok = None, None, False
    for _ in range(3):
        mini = _wait_mini(cdp, 15)
        if mini is None:
            break
        ok, v = _wait_eval(mini, _MINI_READY_JS, _mini_ready_pred, 7)
        if ok:
            break
        try:
            mini.close()
        except Exception:
            pass
        mini = None
        time.sleep(0.3)
    if mini is None:
        ck(f"[{label}] {tag} 点 ▭ 后迷你窗出现", False, [t.get("url") for t in _targets(cdp)])
        return None, None
    ok2, v2 = _wait(shell, "window.__petWindowVisible", lambda v: v is False, 8)
    ok3, v3 = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is True, 8)
    detail = {"mini": v, "shellVisible": v2, "miniVisible": v3, "box": box}
    ck(f"[{label}] {tag} 迷你窗就位且主窗隐藏", ok and ok2 and ok3, detail)
    return mini, detail


def _hover_to_peek(mini, label: str) -> bool:
    """贴边态：鼠标挪到 64px 小半边，等桌宠探头。"""
    mini.hover(285, 300)
    st1 = None
    for _ in range(15):
        st1 = mini.eval("window.__miniEdgeState()")
        if st1 and st1.get("peeking") and "edge-tucked" not in (st1.get("classes") or ""):
            return True
        time.sleep(0.1)
    return False


def _back_to_room(shell, mini, label: str, tag: str, ev: dict, key: str):
    okr, vr = _wait(shell, "window.__petWindowVisible", lambda v: v is True, 6)
    time.sleep(0.5)
    vm = mini.eval("window.__miniWindowVisible")
    ev[key] = {"shellVisible": vr, "miniVisible": vm}
    ck(f"[{label}] {tag} → 主窗恢复可见、迷你窗隐藏", bool(okr) and vm is False, ev[key])
    return bool(okr) and vm is False


def scenario(label: str, seed_mini_state: dict | None, shots: dict):
    """一个完整的真 Electron 场景，返回 evidence dict。"""
    ev: dict = {"label": label}
    port, cdp = _free_port(), _free_port()
    appdata = TMP / f"appdata-{label}"
    (appdata / "小桌").mkdir(parents=True, exist_ok=True)
    (appdata / "electron-profile").mkdir(parents=True, exist_ok=True)
    if seed_mini_state is not None:
        # 测试带了 --user-data-dir，Electron 的 userData 就落在 electron-profile 这一层
        (appdata / "electron-profile" / "mini-state.json").write_text(json.dumps(seed_mini_state), "utf-8")
    # DESKPET_DEV=1 下临时后端读的外部前端目录 = data_dir.parent / web；把当前源码 web 复制过去，
    # 否则会退回去解包旧的 web.pak（测到的还是上一版页面）
    shutil.copytree(ROOT / "web", appdata / "DeskPet" / "web")
    base, server, ep, ef, elog = _launch(port, cdp, appdata, "K662A" if label == "A" else "K662B")
    mini = None
    try:
        if not _up(base, server):
            raise RuntimeError("temp backend did not start")
        if not _cdp_up(cdp, ep):
            raise RuntimeError("electron CDP not ready")
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
            try:
                shell = _wait_shell(browser, cdp)
                ck(f"[{label}] 主窗 shell.html 出现", shell is not None, [t.get("url") for t in _targets(cdp)])
                if shell is None:
                    raise RuntimeError("shell page not found")
                ok, v = _wait(shell, "window.__petWindowVisible", lambda v: v is True, 12)
                ck(f"[{label}] 启动后主窗可见（__petWindowVisible=true）", ok, v)
                time.sleep(1.0)
                shell.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")

                # ===== A0/A1：主窗「说话灯光」胶囊 + 形象设置菜单（只在 A 场景测，B 是同一套壳页）=====
                if label == "A":
                    info = shell.evaluate("""(() => { var b = document.getElementById('voiceLightBtn'); if (!b) return null; var r = b.getBoundingClientRect();
                        var cs = getComputedStyle(b); return {text: b.textContent.trim(), pressed: b.getAttribute('aria-pressed'),
                        x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height,
                        vis: !!(r.width && r.height) && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'}; })()""")
                    ev["vlBtn"] = info
                    ck("[A] 主窗头像下方有常驻「💡 说话灯光 · 开」按钮且可见",
                       bool(info and info.get("vis") and "说话灯光" in (info.get("text") or "") and info.get("pressed") == "true"), info)
                    en0 = shell.evaluate("window.__shellVoiceLightDebug().enabled")
                    b1 = shell.evaluate("""(() => { var b = document.getElementById('voiceLightBtn'); var r = b.getBoundingClientRect();
                        return {x: r.left + r.width/2, y: r.top + r.height/2}; })()""")
                    ev["vlBtn1"] = b1
                    if b1:
                        shell.mouse.click(b1["x"], b1["y"])
                    ok, v = _wait(shell, "window.__shellVoiceLightDebug().enabled", lambda v: v is False, 3)
                    st = shell.evaluate("({txt: document.getElementById('voiceLightBtn').textContent.trim(), pressed: document.getElementById('voiceLightBtn').getAttribute('aria-pressed'), off: document.getElementById('voiceLightBtn').classList.contains('off'), ls: localStorage.getItem('deskpet.voiceLight'), chk: document.getElementById('voiceLightChk').checked})")
                    ck("[A] 点胶囊 → 说话灯光关（偏好落盘、按钮文案变『关』、菜单内勾选同步）",
                       bool(ok) and "关" in (st.get("txt") or "") and st.get("pressed") == "false" and st.get("off") is True
                       and st.get("ls") in ("0", "false", "off") and st.get("chk") is False, {"before": en0, **st})
                    # 再点一次：重新量一下按钮位置（养成胶囊是异步出现的，可能已经把这一行挤动了一点）
                    info2 = shell.evaluate("""(() => { var b = document.getElementById('voiceLightBtn'); var r = b.getBoundingClientRect();
                        return {x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height}; })()""")
                    ev["vlBtn2"] = info2
                    if info2 and info2.get("w"):
                        shell.mouse.click(info2["x"], info2["y"])
                    ok2, v2 = _wait(shell, "window.__shellVoiceLightDebug().enabled", lambda v: v is True, 3)
                    ok3, v3 = _wait(shell, "({voicing: document.getElementById('facebox').classList.contains('voicing'), txt: document.getElementById('voiceLightBtn').textContent.trim(), spoke: document.documentElement.classList.contains('vl-speaking')})",
                                     lambda x: isinstance(x, dict) and x.get("voicing") is True, 3)
                    ck("[A] 再点一下 → 说话灯光开，并自动试亮一句（#facebox.voicing=true）", bool(ok2) and ok3, {"enabled": v2, "sim": v3})
                    shell.evaluate("window.__shellVoiceLightStop && window.__shellVoiceLightStop()")
                    time.sleep(0.3)
                    # A1：形象设置菜单不超出窗口、可滚到底
                    fm = shell.evaluate("""(() => { var b = document.getElementById('faceMenuBtn'); b.click(); var m = document.getElementById('faceMenu');
                        var r = m.getBoundingClientRect(); var cs = getComputedStyle(m);
                        var top = r.top, bottom = r.bottom, sh = m.scrollHeight, ch = m.clientHeight, oy = cs.overflowY;
                        m.scrollTop = m.scrollHeight;
                        var c = document.getElementById('voiceLightChk'); var cr = c.getBoundingClientRect();
                        var pb = document.getElementById('petpackBtn'); var pbr = pb.getBoundingClientRect();
                        var out = {hidden: m.hidden, top: top, bottom: bottom, ih: innerHeight, sh: sh, ch: ch, oy: oy,
                          chkInAfterScroll: cr.bottom <= innerHeight && cr.top >= 0, packBtnInAfterScroll: pbr.bottom <= innerHeight && pbr.top >= 0,
                          scrollTop: m.scrollTop};
                        m.scrollTop = 0; document.body.click();
                        return out; })()""")
                    ev["faceMenu"] = fm
                    ck("[A] 「⋯→形象设置」菜单不再超出窗口（超高可滚，滚到底能点到『说话灯光』『导入形象』）",
                       bool(fm and fm.get("hidden") is False and fm["bottom"] <= fm["ih"] + 1 and fm["oy"] in ("auto", "scroll")
                            and fm["chkInAfterScroll"] and fm["packBtnInAfterScroll"]), fm)
                    time.sleep(0.2)

                # ===== 第一轮：进迷你窗 → 头顶「回房间」直接回 =====
                mini, _ = _enter_mini(shell, cdp, label, "第一轮")
                if mini is None:
                    raise RuntimeError("mini page not found")
                time.sleep(0.6)
                st0 = mini.eval("window.__miniEdgeState()")
                hs0 = mini.eval("window.__miniHomeState()")
                ev["edge0"] = st0
                ev["home0"] = hs0
                mini.screenshot(str(OUT / shots["mini0"]))
                if label == "B":
                    # 窗口刚出现时如果系统光标恰好落在它身上，会先探头；把鼠标挪到窗口顶上空白处，等它自己缩回去
                    st_t = mini.eval("window.__miniEdgeState()")
                    if not (st_t and st_t.get("tucked")):
                        mini.hover(150, 30)
                        ok_t, st_t = _wait_eval(mini, "window.__miniEdgeState()", lambda x: isinstance(x, dict) and x.get("tucked") is True, 4)
                        ev["edge0_retuck"] = st_t
                        time.sleep(0.3)
                        mini.screenshot(str(OUT / shots["mini0"]))
                    st0 = mini.eval("window.__miniEdgeState()")
                    ck("[B] 预置贴边躲起来：光标不在它身上时，迷你窗就是 tucked（只露 64px 小半边）",
                       bool(st0 and st0.get("side") == "right" and st0.get("tucked") and "edge-tucked" in (st0.get("classes") or "")), st0)
                else:
                    ck("[A] 迷你窗刚出现时头顶「回房间」按钮隐藏（画面里只有桌宠）", bool(hs0 and hs0.get("hidden") is True), hs0)

                if label == "B":
                    okp = _hover_to_peek(mini, label)
                    ck("[B] 鼠标靠近边上小半边 → 桌宠探头（peeking、不再 edge-tucked）", okp, mini.eval("window.__miniEdgeState()"))
                    mini.screenshot(str(OUT / shots["peek"]))
                else:
                    pr0 = _mini_rect(mini, "#petWrap")
                    mini.hover(pr0["cx"], pr0["cy"])

                okh, hsv = _wait_eval(mini, "window.__miniHomeState()", lambda x: isinstance(x, dict) and x.get("hidden") is False, 4)
                ck(f"[{label}] 鼠标停在桌宠上 → 头顶冒出「🏠 回房间」按钮", okh and "回房间" in (hsv.get("text") or ""), hsv)
                mini.screenshot(str(OUT / shots["home"]))
                hr = hsv.get("rect") if isinstance(hsv, dict) else None
                pr1 = _mini_rect(mini, "#petWrap")
                ev["home1"] = hsv
                ev["pet1"] = pr1
                ww = (hsv or {}).get("winW") or 300
                wh = (hsv or {}).get("winH") or 400
                ok_in = bool(hr and pr1 and hr["w"] > 0 and hr["h"] > 0 and hr["left"] >= 0 and hr["right"] <= ww
                             and hr["top"] >= 0 and hr["bottom"] <= wh
                             and hr["bottom"] <= pr1["y"] + 8          # 贴着头顶（允许几像素搭边，免得鼠标挪过去时掉热区）
                             and abs((hr["left"] + hr["right"]) / 2 - pr1["cx"]) <= 6)
                ck(f"[{label}] 「回房间」按钮在窗口内、在桌宠头顶正上方（水平居中、贴着头顶）", ok_in, {"home": hr, "pet": pr1})
                if hr and ok_in:
                    mini.click(hr["cx"], hr["cy"])
                    _back_to_room(shell, mini, label, "点头顶『回房间』", ev, "byHome")
                    try:
                        shell.screenshot(path=str(OUT / shots["room"]))
                    except Exception:
                        pass
                else:
                    ck(f"[{label}] 点头顶『回房间』→ 主窗恢复可见、迷你窗隐藏", False, "按钮位置不合法，未点击")

                # ===== 第二轮：再进迷你窗 → 点桌宠 → 菜单「回到房间」 =====
                mini.close(); mini = None
                time.sleep(0.4)
                mini, _ = _enter_mini(shell, cdp, label, "第二轮")
                if mini is None:
                    raise RuntimeError("mini page not found (round 2)")
                time.sleep(0.7)
                if label == "B":
                    okp2 = _hover_to_peek(mini, label)
                    ck("[B] 第二轮：靠近小半边再次探头", okp2, mini.eval("window.__miniEdgeState()"))
                pr = _mini_rect(mini, "#petWrap")
                ev["petRect"] = pr
                mini.click(pr["cx"], pr["cy"])
                okm, vm = _wait_eval(mini, "!document.getElementById('petMenu').hidden", lambda v: v is True, 4)
                st2 = mini.eval("window.__miniEdgeState()")
                hs2 = mini.eval("window.__miniHomeState()")
                ev["edge2"] = st2
                ck(f"[{label}] 点桌宠身体 → 菜单弹出（头顶「回房间」按钮同步让位隐藏）",
                   okm and bool(hs2 and hs2.get("hidden") is True), {"menuOpen": vm, "home": hs2, "edge": st2})
                mini.screenshot(str(OUT / shots["menu"]))
                rm = _mini_rect(mini, "#miRoom")
                ev["roomRect"] = rm
                ck(f"[{label}] 菜单内「回到房间」按钮可见且在窗口内",
                   rm is not None and rm["w"] > 0 and rm["h"] > 0 and rm["y"] >= 0 and rm["y"] + rm["h"] <= 400, rm)
                if rm:
                    mini.click(rm["cx"], rm["cy"])
                _back_to_room(shell, mini, label, "点菜单『回到房间』", ev, "byMenu")
                try:
                    shell.screenshot(path=str(OUT / shots["room"]))
                except Exception:
                    pass
                ev["targets"] = [t.get("url") for t in _targets(cdp)]
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": f"[{label}] unexpected-exception", "ok": False, "detail": str(exc)[:1200]})
        ev["error"] = str(exc)
    finally:
        if mini is not None:
            mini.close()
        _stop(ep, server, ef)
        try:
            ev["electron_log_tail"] = elog.read_text("utf-8", errors="ignore")[-800:]
        except Exception:
            pass
    return ev


def main() -> int:
    if not ELECTRON.exists():
        print("electron runtime missing: " + str(ELECTRON), flush=True)
        return 2
    ev = {"A": scenario("A", None, {"mini0": "k662_a_mini.png", "home": "k662_a_home.png",
                                    "menu": "k662_a_menu.png", "room": "k662_a_room.png"}),
          "B": scenario("B", {"x": 1200, "y": 240, "edge": "right", "tucked": True},
                        {"mini0": "k662_b_tucked.png", "peek": "k662_b_peek.png", "home": "k662_b_home.png",
                         "menu": "k662_b_menu.png", "room": "k662_b_room.png"})}
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k662_electron", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k662_electron.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK662 electron: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())