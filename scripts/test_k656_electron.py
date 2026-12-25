# -*- coding: utf-8 -*-
"""K656 真 Electron 外壳验收：窗口可见性 / 光标感应 / openCare / 房间-迷你互斥。

运行：python -X utf8 scripts/test_k656_electron.py
输出：eval/autonomy/k656_electron.json
"""
from __future__ import annotations

import json
import os
import re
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k656-el-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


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


def _wait_page(browser, cdp: int, needle: str, timeout: float = 20.0):
    end = time.time() + timeout
    while time.time() < end:
        for ctx in browser.contexts:
            for p in ctx.pages:
                try:
                    if needle in (p.url or ""):
                        return p
                except Exception:
                    pass
        if any(needle in (t.get("url") or "") for t in _targets(cdp)):
            time.sleep(0.3)
            for ctx in browser.contexts:
                for p in ctx.pages:
                    try:
                        if needle in (p.url or ""):
                            return p
                    except Exception:
                        pass
        time.sleep(0.25)
    return None


class CdpPage:
    """迷你窗是 Electron 独立 BrowserWindow，Playwright connect_over_cdp 不会自动挂进 pages，
    这里用原始 CDP websocket 直接 Runtime.evaluate。"""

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


def main() -> int:
    if not ELECTRON.exists():
        print("electron runtime missing: " + str(ELECTRON), flush=True)
        return 2
    port = _free_port()
    cdp = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["K656_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K656_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K656_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
from app.main import app as fastapi_app
async def app(scope, receive, send):
    if scope["type"] == "http" and scope.get("path") == "/api/settings/autostart":
        body = b'{"on":"skip-in-test"}'
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
        return
    await fastapi_app(scope, receive, send)
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["K656_PORT"]), log_level="warning")
"""
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elog = TMP / "electron.log"
    ef = open(elog, "wb")
    e_env = os.environ.copy()
    e_env["APPDATA"] = str(TMP / "appdata")
    e_env["DESKPET_URL"] = base
    e_env["K656_DATA_DIR"] = str(TMP / "appdata" / "data")
    ep = None
    ev: dict = {}
    try:
        up = False
        for _ in range(80):
            if server.poll() is not None:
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
        ep = subprocess.Popen(
            [str(ELECTRON), str(APP_DIR), f"--remote-debugging-port={cdp}",
             f"--user-data-dir={TMP / 'electron-profile'}", "--disable-gpu",
             "--no-first-run", "--no-default-browser-check"],
            cwd=str(ROOT), env=e_env, stdout=ef, stderr=ef,
        )
        cdp_up = False
        for _ in range(80):
            if _targets(cdp):
                cdp_up = True
                break
            if ep.poll() is not None:
                break
            time.sleep(0.25)
        ck("Electron 启动并暴露 CDP 目标", cdp_up, {"returncode": ep.poll(), "targets": [t.get("url") for t in _targets(cdp)]})
        if not cdp_up:
            raise RuntimeError("electron CDP not available")
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
            try:
                shell = _wait_page(browser, cdp, "shell.html", 25)
                ck("主窗 shell.html 页面出现", shell is not None, [t.get("url") for t in _targets(cdp)])
                if shell is None:
                    raise RuntimeError("shell page not found")
                shell_errs: list[str] = []
                shell.on("pageerror", lambda e: shell_errs.append(str(e)))
                ok, val = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is True, 10)
                ck("主窗加载后收到可见性 true", ok, val)
                # 无 Key 首启会自动弹功能示例导览，先关掉避免挡住后续点击
                time.sleep(1.0)
                shell.evaluate("(function(){var t=document.getElementById('tourModal');"
                               "if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                okc, vc = _wait_eval(shell, "window.__petCursorSense", lambda v: isinstance(v, dict) and "x" in v, 8)
                ck("主窗收到主进程光标向量", okc, vc)
                okp, vp = _wait_eval(shell, "window.__petCare", lambda v: isinstance(v, dict) and "level" in v, 8)
                ck("主窗养成状态写入", okp, vp)

                # 最小化 → 显式隐藏事件
                shell.evaluate("window.deskpetWin.minimize()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, hid: window.__petPower.hidden, doc: document.hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is False and x.get("hid") is True, 6)
                ck("最小化后显式可见性事件暂停视频", ok, v)
                # 恢复
                shell.evaluate("window.deskpetWin.openRoom()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, hid: window.__petPower.hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("hid") is False, 6)
                ck("openRoom 恢复可见性并复位暂停", ok, v)
                # 最小化状态下 openCare：应恢复主窗并打开养成面板
                shell.evaluate("window.deskpetWin.minimize()")
                _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 5)
                shell.evaluate("window.deskpetWin.openCare()")
                page2 = shell
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, open: !document.getElementById('carePanel').hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("open") is True, 8)
                ck("最小化时 openCare 恢复主窗并打开养成面板", ok, v)
                # Electron 里 iframe 可能走独立渲染进程，Playwright frame_locator 连不上；直接从主窗 contentDocument 查
                ok, v = _wait_eval(
                    shell,
                    "(() => { try { const d = document.getElementById('careFrame').contentDocument; return d ? d.querySelectorAll('#actions button').length : 0; } catch (e) { return -1; } })()",
                    lambda n: n == 5, 20)
                ck("openCare 面板内嵌养成页加载", ok, v)
                shell.evaluate("document.getElementById('careClose').click()")
                _wait_eval(shell, "document.getElementById('carePanel').hidden", lambda v: v is True, 4)

                # 进入迷你窗（托盘「迷你窗」与房间顶栏按钮同走 enterMini）
                shell.evaluate("window.deskpetWin.enterMini()")
                ok, v = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 6)
                ck("enterMini 后主窗收到隐藏事件", ok, v)
                mini = _wait_mini(cdp, 15)
                ck("迷你窗页面创建", mini is not None, [t.get("url") for t in _targets(cdp)])
                if mini is None:
                    raise RuntimeError("mini page not found")
                # 页面刚建好时可能还在解析（Electron 首次加载会排队等主服务启动请求），等 ready 后再断言
                ok, v = _wait_eval(mini, "({ready:document.readyState, fn:typeof window.__miniCareState})",
                                  lambda x: isinstance(x, dict) and x.get("ready") == "complete" and x.get("fn") == "function", 20)
                ck("迷你窗脚本加载完成", ok, v)
                mini_errs: list[str] = []
                ok, v = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is True, 8)
                ck("迷你窗加载后收到可见性 true", ok, v)
                ok, v = _wait_eval(mini, "window.__miniCursorSense", lambda v: isinstance(v, dict) and "x" in v, 8)
                ck("迷你窗收到主进程光标向量", ok, v)
                ok, v = _wait_eval(mini, "document.getElementById('stage').classList.contains('cursor-sense')", lambda v: v is True, 6)
                ck("迷你窗光标感应挂上舞台类名", ok, v)
                # 迷你窗菜单 → 小桌养成卡片 → 摸头
                mini.eval("document.getElementById('petWrap').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true}))")
                mini.eval("document.getElementById('miCare').click()")
                ok, v = _wait_eval(mini, "document.querySelectorAll('#mcActs button[data-action]').length", lambda v: v == 5, 8)
                ck("迷你窗养成卡片渲染 5 个动作", ok, v)
                before_coins = v0 = mini.eval("(window.__miniCareState()||{}).coins")
                mini.eval("document.querySelector('#mcActs button[data-action=\"pat\"]').click()")
                ok, v = _wait_eval(mini, "(window.__miniCareState()||{}).coins",
                                  lambda v: isinstance(v, (int, float)) and before_coins is not None and v > before_coins, 8)
                ck("迷你窗摸头成功且金币上涨", ok, {"before": before_coins, "after": v})

                # 迷你窗里回房间 → 迷你应隐藏且不能双桌宠
                mini.eval("window.deskpetWin.miniOpenRoom()")
                ok, v = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is True, 6)
                ck("迷你窗 miniOpenRoom 恢复主窗", ok, v)
                ok, v = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is False, 6)
                ck("迷你窗回房间后自身隐藏（无双桌宠）", ok, v)

                # 再次 enterMini（托盘点「迷你窗」同路径）：先收主窗再开迷你
                shell.evaluate("window.deskpetWin.enterMini()")
                ok, v = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is True, 6)
                ok2, v2 = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 6)
                ck("再次 enterMini 切到迷你且主窗隐藏", ok and ok2, {"mini": v, "shell": v2})

                # 迷你窗触发托盘同款 openCare：主窗回来 + 面板打开 + 迷你隐藏
                mini.eval("window.deskpetWin.openCare()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, open: !document.getElementById('carePanel').hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("open") is True, 8)
                ok2, v2 = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is False, 6)
                ck("迷你窗 openCare 打开主窗养成面板并收起迷你", ok and ok2, {"shell": v, "mini": v2})
                shell.evaluate("document.getElementById('careClose').click()")
                _wait_eval(shell, "document.getElementById('carePanel').hidden", lambda v: v is True, 4)

                # hideToTray / 恢复
                shell.evaluate("window.deskpetWin.hideToTray()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, hid: window.__petPower.hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is False and x.get("hid") is True, 6)
                ck("收进托盘隐藏时显式暂停", ok, v)
                shell.evaluate("window.deskpetWin.openRoom()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, hid: window.__petPower.hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("hid") is False, 6)
                ck("托盘恢复后可见性复位", ok, v)

                ck("主窗无脚本错误", shell_errs == [], shell_errs[:4])
                ck("迷你窗脚本可正常求值", isinstance(mini.eval("document.getElementById('petWrap') ? true : false"), bool), mini_errs[:4])
                mini.close()
                ev = {"shell_errors": shell_errs[:4], "mini_errors": mini_errs[:4],
                      "targets": [t.get("url") for t in _targets(cdp)]}
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    finally:
        if ep is not None and ep.poll() is None:
            try:
                subprocess.run(["taskkill", "/PID", str(ep.pid), "/T", "/F"], capture_output=True, timeout=10)
            except Exception:
                try:
                    ep.kill()
                except Exception:
                    pass
        try:
            ef.close()
        except Exception:
            pass
        try:
            server.terminate()
            server.wait(timeout=5)
        except Exception:
            try:
                server.kill()
            except Exception:
                pass
        try:
            tail = elog.read_text("utf-8", errors="ignore")[-1500:] if elog.exists() else ""
            ev["electron_log_tail"] = tail
        except Exception:
            pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k656_electron", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k656_electron.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK656 electron: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())