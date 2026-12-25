# -*- coding: utf-8 -*-
"""K657 真 Electron 外壳验收：openFocus 桥接 / 迷你窗入口 / 关窗后台计时与到点通知留痕 / 提前收尾不误弹。

运行：python -X utf8 scripts/test_k657_electron.py
输出：eval/autonomy/k657_electron.json
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k657-el-"))
DB_PATH = TMP / "appdata" / "data" / "deskpet.db"
NOTIFY_LOG = TMP / "appdata" / "electron-profile" / "focus-notify.log"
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
        time.sleep(0.25)
    return None


class CdpPage:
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


def _wait_eval(page, expr: str, pred, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = page.evaluate(expr)
            if pred(last):
                return True, last
        except Exception as exc:
            last = f"ERR:{exc}"
        time.sleep(0.2)
    return False, last


def _get_json(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def _post_json(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def _db_update(sql: str, params=()) -> None:
    conn = sqlite3.connect(str(DB_PATH), timeout=6)
    try:
        conn.execute("PRAGMA busy_timeout=6000")
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _frame_expr(js: str) -> str:
    return ("(() => { try { const f = document.getElementById('pomoFrame'); "
            "const d = f && f.contentDocument; if (!d) return null; return (" + js + "); } "
            "catch (e) { return 'ERR:' + e; } })()")


def _read_notify_lines() -> list[str]:
    try:
        if not NOTIFY_LOG.exists():
            return []
        return [x for x in NOTIFY_LOG.read_text("utf-8", errors="ignore").splitlines() if x.strip()]
    except Exception:
        return []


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
    env["K657_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K657_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K657_DATA_DIR"])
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
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["K657_PORT"]), log_level="warning")
"""
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elog = TMP / "electron.log"
    ef = open(elog, "wb")
    e_env = os.environ.copy()
    e_env["APPDATA"] = str(TMP / "appdata")
    e_env["DESKPET_URL"] = base
    e_env["K657_DATA_DIR"] = str(TMP / "appdata" / "data")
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
             f"--user-data-dir={TMP / 'appdata' / 'electron-profile'}",
             "--disable-gpu", "--no-first-run", "--no-default-browser-check"],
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
                ok, v = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is True, 10)
                ck("主窗加载后收到可见性 true", ok, v)
                time.sleep(1.2)
                shell.evaluate("(function(){var t=document.getElementById('tourModal');"
                               "if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                # preload 桥接
                bk = shell.evaluate("({of: typeof window.deskpetWin.openFocus, on: typeof window.deskpetWin.onOpenFocus})")
                ck("preload 暴露 openFocus / onOpenFocus", bk["of"] == "function" and bk["on"] == "function", bk)
                # 最小化时 openFocus：恢复主窗并打开专注舱
                shell.evaluate("window.deskpetWin.minimize()")
                _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 5)
                shell.evaluate("window.deskpetWin.openFocus()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, open: !document.getElementById('pomoPanel').hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("open") is True, 8)
                ck("最小化时 openFocus 恢复主窗并打开专注舱面板", ok, v)
                ok, v = _wait_eval(shell, _frame_expr("d.getElementById('clock') ? d.getElementById('clock').textContent : ''"),
                                  lambda x: isinstance(x, str) and ":" in x, 15)
                ck("Electron 内嵌 iframe 加载专注舱页面", ok, v)
                ck("内嵌专注舱页显示关闭按钮",
                   shell.evaluate(_frame_expr("d.getElementById('closeBtn').hidden")) is False)
                # 关面板清空 iframe
                shell.evaluate("document.getElementById('pomoClose').click()")
                ok, v = _wait_eval(shell, "({hidden: document.getElementById('pomoPanel').hidden, src: document.getElementById('pomoFrame').getAttribute('src')})",
                                  lambda x: isinstance(x, dict) and x.get("hidden") is True and "about:blank" in (x.get("src") or ""), 6)
                ck("关闭专注舱面板后清空 iframe", ok, v)
                # 迷你窗 → 菜单「专注舱」→ preload openFocus → 主窗恢复并打开专注舱
                shell.evaluate("window.deskpetWin.enterMini()")
                ok, v = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 6)
                ck("enterMini 后主窗隐藏", ok, v)
                mini = _wait_mini(cdp, 15)
                ck("迷你窗页面创建", mini is not None, [t.get("url") for t in _targets(cdp)])
                if mini is None:
                    raise RuntimeError("mini page not found")
                ok, v = _wait_eval(mini, "({ready:document.readyState, fn:typeof window.deskpetWin.openFocus})",
                                  lambda x: isinstance(x, dict) and x.get("ready") == "complete" and x.get("fn") == "function", 20)
                ck("迷你窗加载完成且桥接可调用 openFocus", ok, v)
                mini.eval("document.getElementById('petWrap').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true}))")
                ok, v = _wait_eval(mini, "document.getElementById('miFocus') ? document.getElementById('miFocus').textContent : ''",
                                  lambda x: isinstance(x, str) and "专注舱" in x, 6)
                ck("迷你窗菜单出现专注舱项", ok, v)
                mini.eval("document.getElementById('miFocus').click()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, open: !document.getElementById('pomoPanel').hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("open") is True, 10)
                ok2, v2 = _wait_eval(mini, "window.__miniWindowVisible", lambda v: v is False, 6)
                ck("迷你窗点专注舱：主窗恢复并打开面板、迷你收起", ok and ok2, {"shell": v, "mini": v2})
                shell.evaluate("document.getElementById('pomoClose').click()")
                _wait_eval(shell, "document.getElementById('pomoPanel').hidden", lambda v: v is True, 4)
                # 关窗后台计时：启动 1 分钟专注，主窗最小化后到点，主进程仍轮询并发通知留痕
                st = _post_json(base, "/api/focus/timer/start", {"phase": "focus", "minutes": 1, "task": "后台通知测试"})
                ck("测试前置：开始 1 分钟专注", st.get("ok") is True and st["state"]["status"] == "running", st.get("message"))
                ok, v = _wait_eval(shell, "(() => { const s = window.__pomoState(); return s ? s.status : null; })()",
                                  lambda v: v == "running", 8)
                ck("主窗轮询到专注进行中", ok, v)
                shell.evaluate("window.deskpetWin.minimize()")
                ok, v = _wait_eval(shell, "window.__petWindowVisible", lambda v: v is False, 6)
                ck("计时中最小化主窗（后台继续计时）", ok, v)
                time.sleep(2.5)
                ck("到点前不产生通知留痕", len(_read_notify_lines()) == 0, _read_notify_lines())
                _db_update("UPDATE focus_timer_state SET ends_at = ? WHERE id = 1", (int(time.time() * 1000) - 1200,))
                lines: list[str] = []
                for _ in range(20):
                    time.sleep(1.0)
                    lines = _read_notify_lines()
                    if any("type=phase_done" in ln for ln in lines):
                        break
                api_after = _get_json(base, "/api/focus/timer")
                ck("最小化后到点仍结算并记事件",
                   api_after["state"]["status"] == "idle"
                   and api_after["last_event"] and "记了 1 分钟" in api_after["last_event"]["message"],
                   {"status": api_after["state"]["status"],
                    "msg": (api_after["last_event"] or {}).get("message", "")[:120]})
                ck("Electron 主进程后台到点触发系统通知并留痕",
                   any("[focus-notify]" in ln and "type=phase_done" in ln and "phase=focus" in ln for ln in lines),
                   lines[-3:])
                # 恢复主窗：状态条收起，状态轮询拿到到点事件
                shell.evaluate("window.deskpetWin.openRoom()")
                ok, v = _wait_eval(shell, "({vis: window.__petWindowVisible, stripHidden: document.getElementById('pomoStrip').hidden})",
                                  lambda x: isinstance(x, dict) and x.get("vis") is True and x.get("stripHidden") is True, 8)
                ok2, v2 = _wait_eval(shell, "(() => { const s = window.__pomoState(); return s && s.last_event ? s.last_event.message : ''; })()",
                                   lambda x: isinstance(x, str) and "记了 1 分钟" in x, 8)
                ck("恢复主窗后状态条收起且拿到到点事件消息", ok and ok2, {"vis": v, "msg": (v2 or "")[:100]})
                # 用户主动提前收尾不误弹系统通知
                before_n = len(_read_notify_lines())
                _post_json(base, "/api/focus/timer/start", {"phase": "focus", "minutes": 25, "task": "手动收尾"})
                time.sleep(0.6)
                end_d = _post_json(base, "/api/focus/timer/end", {})
                ck("测试前置：手动提前收尾成功", end_d.get("ok") is True, end_d.get("message"))
                time.sleep(4.5)
                after_n = len(_read_notify_lines())
                ck("用户主动提前收尾不误弹系统通知（留痕不增加）", after_n == before_n, {"before": before_n, "after": after_n, "lines": _read_notify_lines()})
                ck("主窗无脚本错误", shell_errs == [], shell_errs[:4])
                mini.close()
                ev = {"shell_errors": shell_errs[:4], "notify_lines": _read_notify_lines(),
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
            ev["electron_log_tail"] = elog.read_text("utf-8", errors="ignore")[-1500:] if elog.exists() else ""
        except Exception:
            pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k657_electron", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k657_electron.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK657 electron: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())