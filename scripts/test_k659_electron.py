# -*- coding: utf-8 -*-
"""K659 真 Electron 验收：桌面主窗随声灯光（壳页 + 内层环境声引擎 + 菜单开关 + 真麦克风 + 说话优先）。

运行：python -X utf8 scripts/test_k659_electron.py
输出：eval/autonomy/k659_electron.json + k659_electron_ambient.png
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k659-el-"))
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


def _wait_js(shell, js: str, timeout: float = 8.0, interval: float = 0.12):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = shell.evaluate(js)
            if last:
                return last
        except Exception:
            pass
        time.sleep(interval)
    return last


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
    env["K659_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K659_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K659_DATA_DIR"])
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
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["K659_PORT"]), log_level="warning")
"""
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elog = TMP / "electron.log"
    ef = open(elog, "wb")
    e_env = os.environ.copy()
    e_env["APPDATA"] = str(TMP / "appdata")
    e_env["DESKPET_URL"] = base
    e_env["K659_DATA_DIR"] = str(TMP / "appdata" / "data")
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
             "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
             "--autoplay-policy=no-user-gesture-required", "--mute-audio"],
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
                shell.wait_for_function("window.VoiceLight && typeof window.__shellVoiceLightDebug === 'function' && typeof window.__shellVoiceLightInfo === 'function'", timeout=15000)
                shell.wait_for_function("document.getElementById('frame') && document.getElementById('frame').contentWindow && typeof document.getElementById('frame').contentWindow.__voiceLightAmbientDemo === 'function'", timeout=25000)
                time.sleep(0.5)
                base_info = shell.evaluate("window.__shellVoiceLightInfo()")
                base_d = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 壳页就位：随声默认关、角标隐藏、无错误、待机不亮灯",
                   base_info["info"]["listening"] is False and base_info["info"]["pref"] is False
                   and base_info["badgeHidden"] is True and base_info["micChecked"] is False
                   and float(base_d["edgeOpacity"] or 0) <= 0.01 and float(base_d["haloOpacity"] or 0) <= 0.01,
                   {"info": base_info["info"], "edge": base_d["edgeOpacity"]})

                def inner_demo(kind: str):
                    return shell.evaluate("""(kind) => {
                      const w = document.getElementById('frame').contentWindow;
                      const r = w.__voiceLightAmbientDemo(kind);
                      return {r: r, d: w.__voiceLightAmbientDebug()};
                    }""", kind)

                def inner_stop():
                    shell.evaluate("(() => { const w = document.getElementById('frame').contentWindow; if (w && w.__voiceLightAmbientStop) w.__voiceLightAmbientStop(); })()")

                def inner_cls(js: str, arg=None):
                    return shell.evaluate("""([js, arg]) => {
                      const w = document.getElementById('frame').contentWindow;
                      return new Function('w','arg', js)(w, arg);
                    }""", [js, arg])

                # 1) 随声·本地节拍
                r1 = inner_demo("beat")
                ok1 = _wait_js(shell, "(() => { const d = window.__shellVoiceLightDebug(); return !!(d.state && d.state.mode === 'ambient' && parseFloat(d.css.hz || 0) >= 1.9 && !!window.__shellVoiceLightInfo().info.listening); })()", 9.0)
                time.sleep(0.45)
                beat_shell = shell.evaluate("window.__shellVoiceLightDebug()")
                beat_info = shell.evaluate("window.__shellVoiceLightInfo()")
                shell.screenshot(path=str(OUT / "k659_electron_ambient.png"))
                ev["beat"] = {"demo": r1, "shell": {"css": beat_shell["css"], "edge": beat_shell["edgeOpacity"], "halo": beat_shell["haloOpacity"], "ring": beat_shell["ringOpacity"]},
                              "info": beat_info["info"], "badge": beat_info["badgeText"]}
                ck("Electron 真机：内层本地节拍点亮壳页（紫粉 250–340°、≈2Hz、边光/光环/灯圈可见、气泡模式 ambient）",
                   bool(ok1) and beat_shell["state"] and beat_shell["state"].get("mode") == "ambient"
                   and 250 <= float(beat_shell["css"]["hue"] or 0) <= 340
                   and 1.85 <= float(beat_shell["css"]["hz"] or 0) <= 2.2
                   and float(beat_shell["edgeOpacity"] or 0) > 0.05
                   and float(beat_shell["haloOpacity"] or 0) > 0.10
                   and float(beat_shell["ringOpacity"] or 0) > 0.10
                   and beat_shell["speakingClass"] is True,
                   {"css": beat_shell["css"], "edge": beat_shell["edgeOpacity"], "halo": beat_shell["haloOpacity"], "ring": beat_shell["ringOpacity"]})
                ck("Electron 真机：壳页「正在听」角标显示「正在听 · 音乐 120 BPM」，复选框勾选、提示本地分析",
                   beat_info["badgeHidden"] is False and "正在听 · 音乐" in beat_info["badgeText"] and "120 BPM" in beat_info["badgeText"]
                   and beat_info["micChecked"] is True and beat_info["hintHidden"] is False and "不录音" in beat_info["hint"],
                   beat_info)

                # 2) 随声·本地人声
                inner_demo("voice")
                ok2 = _wait_js(shell, "(() => { const d = window.__shellVoiceLightDebug(); return !!(d.state && d.state.mode === 'ambient' && d.state.ambientKind === 'voice' && parseFloat(d.css.hue || 0) <= 216); })()", 9.0)
                time.sleep(0.5)
                voice_shell = shell.evaluate("window.__shellVoiceLightDebug()")
                voice_info = shell.evaluate("window.__shellVoiceLightInfo()")
                ev["voice"] = {"css": voice_shell["css"], "edge": voice_shell["edgeOpacity"], "halo": voice_shell["haloOpacity"], "info": voice_info["info"]}
                ck("Electron 真机：内层本地人声切到青蓝(188–216°)、无 BPM、角标「正在听 · 人声」",
                   bool(ok2) and 188 <= float(voice_shell["css"]["hue"] or 0) <= 216
                   and float(voice_shell["haloOpacity"] or 0) > 0.08
                   and "正在听 · 人声" in voice_info["badgeText"]
                   and abs(float(beat_shell["css"]["hue"] or 0) - float(voice_shell["css"]["hue"] or 0)) > 40,
                   {"css": voice_shell["css"], "badge": voice_info["badgeText"], "halo": voice_shell["haloOpacity"]})

                # 3) 说话优先 + 说完交还随声
                inner_cls("w.__voiceLightSim('快点！别磨蹭了！马上出发，听见没有？！','angry','cadence'); return true;")
                time.sleep(0.22)
                sp_shell = shell.evaluate("window.__shellVoiceLightDebug()")
                inner_cls("w.__voiceLightStop(); return true;")
                back_ok = _wait_js(shell, "(() => { const d = window.__shellVoiceLightDebug(); return !!(d.state && d.state.mode === 'ambient' && d.state.ambientKind === 'voice' && parseFloat(d.css.hue || 0) <= 216 && parseFloat(d.edgeOpacity || 0) > 0.03); })()", 5.0)
                back_shell = shell.evaluate("window.__shellVoiceLightDebug()")
                ev["priority"] = {"speech": {"hue": sp_shell["css"]["hue"], "edge": sp_shell["edgeOpacity"]}, "back": {"hue": back_shell["css"]["hue"], "edge": back_shell["edgeOpacity"]}}
                ck("Electron 真机：说话时压过随声（暖红<45°），说完自动交还随声青蓝灯",
                   sp_shell["state"] and sp_shell["state"].get("active") is True
                   and float(sp_shell["css"]["hue"] or 999) < 45 and float(sp_shell["edgeOpacity"] or 0) > 0.03
                   and bool(back_ok) and 188 <= float(back_shell["css"]["hue"] or 0) <= 216,
                   ev["priority"])

                # 4) 菜单开关：取消勾选停演示；再勾选在 Electron 里真实开麦克风（假设备）
                shell.evaluate("document.getElementById('faceMenuBtn').click()")
                time.sleep(0.25)
                shell.evaluate("document.getElementById('voiceMicChk').click()")
                stop_ok = _wait_js(shell, "(() => { const d = window.__shellVoiceLightDebug(); const i = window.__shellVoiceLightInfo(); return d.state && d.state.active === false && i.info.listening === false && i.badgeHidden === true && i.micChecked === false; })()", 6.0)
                ck("Electron 真机：菜单取消勾选 §随声§ 立即停听、角标隐藏、灯回待机、偏好写 off",
                   bool(stop_ok) and float(shell.evaluate("window.__shellVoiceLightDebug().edgeOpacity") or 0) <= 0.01
                   and inner_cls("return w.VoiceLight.ambientEnabled();") is False,
                   {"edge": shell.evaluate("window.__shellVoiceLightDebug().edgeOpacity"), "info": shell.evaluate("window.__shellVoiceLightInfo()")["info"]})

                inner_cls("""(function(){
                  w.__k659ElGumCalls = 0; w.__k659ElStreams = [];
                  var md = w.navigator.mediaDevices;
                  if (md && md.getUserMedia && !md.__k659ElWrapped) {
                    var orig = md.getUserMedia.bind(md);
                    md.__k659ElWrapped = true;
                    md.getUserMedia = function (c) { w.__k659ElGumCalls++; return orig(c).then(function (s) { w.__k659ElStreams.push(s); return s; }); };
                  }
                  return true;
                })()""")
                shell.evaluate("document.getElementById('voiceMicChk').click()")
                mic_ok = _wait_js(shell, "(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return !!(d.mode === 'mic' && d.listening); })()", 10.0)
                time.sleep(0.6)
                mic_shell = shell.evaluate("window.__shellVoiceLightInfo()")
                mic_inner = inner_cls("""return {calls: w.__k659ElGumCalls || 0,
                  tracks: (w.__k659ElStreams || []).flatMap(function(s){return s.getTracks();}).map(function(t){return t.readyState;}),
                  d: w.__voiceLightAmbientDebug()};""")
                ev["mic"] = {"shell": mic_shell["info"], "badge": mic_shell["badgeText"], "inner": {"mode": mic_inner["d"]["mode"], "listening": mic_inner["d"]["listening"], "calls": mic_inner["calls"], "tracks": mic_inner["tracks"]}}
                if mic_inner["d"]["mode"] == "mic" and mic_inner["d"]["listening"]:
                    ck("Electron 真机：勾选随声→真实 getUserMedia 拿到麦克风（音轨 live、分析引擎运行、角标显示正在听）",
                       bool(mic_ok) and mic_inner["calls"] >= 1 and mic_inner["tracks"] and all(x == "live" for x in mic_inner["tracks"])
                       and mic_shell["badgeHidden"] is False and "正在听" in mic_shell["badgeText"] and mic_shell["micChecked"] is True,
                       {"calls": mic_inner["calls"], "tracks": mic_inner["tracks"], "badge": mic_shell["badgeText"]})
                    # 总开关关掉：随声释放、偏好保留；再打开自动恢复
                    shell.evaluate("document.getElementById('voiceLightChk').click()")
                    moff_ok = _wait_js(shell, "(() => { const i = window.__shellVoiceLightInfo(); const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return i.info.enabled === false && i.micDisabled === true && i.micChecked === true && i.badgeHidden === true && d.mode === null && d.listening === false; })()", 6.0)
                    time.sleep(0.4)
                    off_tracks = inner_cls("return (w.__k659ElStreams || []).flatMap(function(s){return s.getTracks();}).map(function(t){return t.readyState;});")
                    off_pref = inner_cls("return w.VoiceLight.ambientEnabled();")
                    ck("Electron 真机：关掉说话灯光总开关→随声立即停听、音轨 ended、偏好保留（复选框勾选+禁用）",
                       bool(moff_ok) and off_tracks and all(x == "ended" for x in off_tracks) and off_pref is True,
                       {"tracks": off_tracks, "pref": off_pref, "info": shell.evaluate("window.__shellVoiceLightInfo()")})
                    shell.evaluate("document.getElementById('voiceLightChk').click()")
                    rest_ok = _wait_js(shell, "(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); const i = window.__shellVoiceLightInfo(); return !!(d.mode === 'mic' && d.listening && i.info.enabled === true && i.micChecked === true && i.badgeHidden === false); })()", 10.0)
                    ck("Electron 真机：重新打开总开关→偏好为开自动恢复随声麦克风监听",
                       bool(rest_ok) and shell.evaluate("window.__shellVoiceLightInfo().info.listening") is True,
                       shell.evaluate("window.__shellVoiceLightInfo()"))
                    shell.evaluate("document.getElementById('voiceMicChk').click()")
                    _wait_js(shell, "(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d.mode === null && !d.listening; })()", 6.0)
                    time.sleep(0.4)
                    end_tracks = inner_cls("return (w.__k659ElStreams || []).flatMap(function(s){return s.getTracks();}).map(function(t){return t.readyState;});")
                    end_pref = inner_cls("return w.VoiceLight.ambientEnabled();")
                    ck("Electron 真机：取消勾选随声→全部音轨 ended、偏好 off",
                       end_tracks and all(x == "ended" for x in end_tracks) and end_pref is False,
                       {"tracks": end_tracks, "pref": end_pref})
                else:
                    ck("Electron 真机：勾选随声→真实 getUserMedia 拿到麦克风（音轨 live、分析引擎运行、角标显示正在听）",
                       False, {"mode": mic_inner["d"]["mode"], "error": mic_inner["d"]["error"], "info": mic_shell, "calls": mic_inner["calls"]})
                    ev["mic_failed"] = True
                    inner_stop()
                    ck("Electron 真机：关掉说话灯光总开关→随声立即停听、音轨 ended、偏好保留（复选框勾选+禁用）", False, "skipped: mic not available")
                    ck("Electron 真机：重新打开总开关→偏好为开自动恢复随声麦克风监听", False, "skipped: mic not available")
                    ck("Electron 真机：取消勾选随声→全部音轨 ended、偏好 off", False, "skipped: mic not available")
                # 5) K658 说话灯真机回归
                inner_stop()
                time.sleep(0.25)
                inner_cls("w.__voiceLightAmbientStop(); return true;")
                time.sleep(0.2)
                inner_cls("w.__voiceLightSim('慢慢来，不着急。我们一点一点，把这件事做好……','calm','cadence'); return true;")
                time.sleep(0.32)
                slow_d = shell.evaluate("window.__shellVoiceLightDebug()")
                inner_cls("w.__voiceLightStop(); return true;")
                time.sleep(0.22)
                off_d = shell.evaluate("window.__shellVoiceLightDebug()")
                ck("Electron 真机 K658 回归：慢句青蓝灯正常亮起、停止后熄灭",
                   slow_d["state"] and slow_d["state"].get("active") is True
                   and float(slow_d["css"]["hz"] or 0) <= 0.85
                   and 180 <= float(slow_d["css"]["hue"] or 0) <= 215
                   and float(slow_d["edgeOpacity"] or 0) > 0.03
                   and float(off_d["edgeOpacity"] or 0) <= 0.01,
                   {"slowHue": slow_d["css"]["hue"], "slowHz": slow_d["css"]["hz"], "slowEdge": slow_d["edgeOpacity"], "offEdge": off_d["edgeOpacity"]})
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
    out = {"suite": "k659_electron", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k659_electron.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK659 electron: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())