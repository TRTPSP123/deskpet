# -*- coding: utf-8 -*-
"""K658 真 Electron 桌面端验收：主窗语气氛围灯（壳页 + 内层 iframe 语音灯引擎 + 开关）。

运行：python -X utf8 scripts/test_k658_electron.py
输出：eval/autonomy/k658_electron.json + k658_electron_shell.png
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
ELECTRON = ROOT / "electron" / "runtime" / "electron.exe"
APP_DIR = ROOT / "electron" / "app"
TMP = Path(tempfile.mkdtemp(prefix="dp-k658-el-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:280] if detail != "" else ""), flush=True)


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


def _wait_page(browser, needle: str, timeout: float = 25.0):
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
    env["K658_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K658_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K658_DATA_DIR"])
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
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["K658_PORT"]), log_level="warning")
"""
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elog = TMP / "electron.log"
    ef = open(elog, "wb")
    e_env = os.environ.copy()
    e_env["APPDATA"] = str(TMP / "appdata")
    e_env["DESKPET_URL"] = base
    e_env["K658_DATA_DIR"] = str(TMP / "appdata" / "data")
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
                shell = _wait_page(browser, "shell.html", 25)
                ck("Electron 主窗 shell.html 出现", shell is not None, [t.get("url") for t in _targets(cdp)])
                if shell is None:
                    raise RuntimeError("shell page not found")
                errs: list[str] = []
                shell.on("pageerror", lambda e: errs.append(str(e)))
                time.sleep(1.2)
                shell.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                shell.wait_for_function("window.VoiceLight && typeof window.__shellVoiceLightDebug === 'function'", timeout=15000)
                shell.wait_for_function("document.getElementById('frame') && document.getElementById('frame').contentWindow && typeof document.getElementById('frame').contentWindow.__voiceLightSim === 'function'", timeout=25000)
                base_d = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 壳页与内层语音灯引擎就位，待机不亮灯",
                   base_d["available"] is True and base_d["enabled"] is True
                   and float(base_d["edgeOpacity"] or 0) <= 0.01
                   and float(base_d["haloOpacity"] or 0) <= 0.01,
                   {"edge": base_d["edgeOpacity"], "halo": base_d["haloOpacity"]})

                def inner_sim(text: str, emo: str):
                    return shell.evaluate("""([text, emo]) => {
                      const w = document.getElementById('frame').contentWindow;
                      w.__voiceLightSim(text, emo, 'cadence');
                      return w.__voiceLightDebug();
                    }""", [text, emo])

                def inner_stop():
                    shell.evaluate("(() => { const w = document.getElementById('frame').contentWindow; if (w && w.__voiceLightStop) w.__voiceLightStop(); })()")

                inner = inner_sim("慢慢来，不着急。我们一点一点，把这件事做好……", "calm")
                time.sleep(0.32)
                slow_d = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 真机：内层慢句点亮壳页氛围灯（频率≈0.6Hz、青蓝色、柔和不刺眼）",
                   slow_d["state"] and slow_d["state"].get("active") is True
                   and float(slow_d["css"]["hz"] or 0) <= 0.85
                   and 180 <= float(slow_d["css"]["hue"] or 0) <= 215
                   and float(slow_d["edgeOpacity"] or 0) > 0.03
                   and float(slow_d["haloOpacity"] or 0) > 0.08,
                   slow_d)
                inner_stop()
                time.sleep(0.22)
                inner = inner_sim("快点！别磨蹭了！马上出发，听见没有？！", "angry")
                time.sleep(0.18)
                fast_d = shell.evaluate("window.__shellVoiceLightDebug()")
                shell.screenshot(path=str(OUT / "k658_electron_shell.png"))
                ck("Electron 真机：内层急促句点亮壳页氛围灯（频率>=2.8Hz、暖红色、边光/光环可见、截图落盘）",
                   fast_d["state"] and fast_d["state"].get("active") is True
                   and float(fast_d["css"]["hz"] or 0) >= 2.8
                   and float(fast_d["css"]["hue"] or 999) < 45
                   and float(fast_d["edgeOpacity"] or 0) > 0.05
                   and float(fast_d["haloOpacity"] or 0) > 0.12
                   and (OUT / "k658_electron_shell.png").exists(),
                   fast_d)
                ev["slow"] = {"css": slow_d["css"], "edge": slow_d["edgeOpacity"], "halo": slow_d["haloOpacity"]}
                ev["fast"] = {"css": fast_d["css"], "edge": fast_d["edgeOpacity"], "halo": fast_d["haloOpacity"]}
                inner_stop()
                time.sleep(0.22)
                off_d = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 真机：停止说话后氛围灯熄灭",
                   off_d["speakingClass"] is False and float(off_d["edgeOpacity"] or 0) <= 0.01,
                   {"edge": off_d["edgeOpacity"], "speaking": off_d["speakingClass"]})

                # 壳内本地播报（专注结束提醒）同样点亮
                shell.evaluate("window.__shellVoiceLightSim('快点！到点了，马上起来走走吧！','excited')")
                time.sleep(0.22)
                loc_d = shell.evaluate("window.__shellVoiceLightDebug()")
                shell.evaluate("window.__shellVoiceLightStop()")
                time.sleep(0.2)
                loc_off = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 真机：壳内本地提醒（专注到点）也走同一套灯并正常熄灭",
                   loc_d["state"] and loc_d["state"].get("active") is True and float(loc_d["edgeOpacity"] or 0) > 0.03
                   and float(loc_off["edgeOpacity"] or 0) <= 0.01,
                   {"edge": loc_d["edgeOpacity"], "off": loc_off["edgeOpacity"]})
                ck("Electron 主窗无脚本错误", not errs, errs[:6])
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1200]})
    finally:
        try:
            if ep:
                ep.terminate()
                ep.wait(timeout=5)
        except Exception:
            try:
                if ep:
                    ep.kill()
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
            ef.close()
        except Exception:
            pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k658_electron", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k658_electron.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK658 electron: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())