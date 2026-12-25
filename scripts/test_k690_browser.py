# -*- coding: utf-8 -*-
"""K690 浏览器侧验收（本机 Edge + 临时后端，读源码 web 目录）。

运行：python -X utf8 scripts/test_k690_browser.py
输出：eval/autonomy/k690_browser.json + k690_light_talk.png / k690_light_ambient.png

覆盖：
  ① 专注入口合并后只保留一个 #navPomo：点开即内嵌 /focus.html?embed=1，无 #focusPanel/#navFocus；
     面板里点开始 → /api/focus/timer 运行 → 底部状态条、在场状态 focus → 收尾复位；
  ② 说话/随声波形灯光：__shellVoiceLightSim 与 __shellVoiceAmbientSim 下 canvas 有亮像素、
     外围 halo/ring/edge 亮起、facebox 光晕阴影、两帧像素有变化，并保存截图供人工看图。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k690-br-"))
RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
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


def _api(base: str, path: str, method: str = "GET", body=None):
    req = urllib.request.Request(base + path, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=4) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _canvas_sig(page) -> dict:
    return page.evaluate("""(() => {
        var c = document.getElementById('voiceWave');
        if (!c || !c.width || !c.height) return {ok:false};
        var d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        var lit = 0, sum = 0, n = 0;
        for (var i = 0; i < d.length; i += 4) {
          if (d[i + 3] > 16) { lit++; sum += (d[i] * 3 + d[i + 1] * 5 + d[i + 2] * 7) * (i % 997 + 1); n++; }
        }
        return {ok:true, lit:lit, sig: sum % 2147483647, w:c.width, h:c.height};
    })()""")


def _dismiss_tour(page) -> None:
    """首访导览可能在首屏后才弹出：循环关掉并确保不挡点击（仅测试环境）。"""
    for _ in range(12):
        hidden = page.evaluate("(function(){var t=document.getElementById('tourModal'); return !t || t.hidden;})()")
        if hidden:
            return
        page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t){var c=document.getElementById('tourClose'); if(c) c.click(); t.hidden=true;}})()")
        page.wait_for_timeout(180)


def _new_page(browser, viewport: dict):
    ctx = browser.new_context(viewport=viewport)
    ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
    page = ctx.new_page()
    return ctx, page


def _light_checks(browser, base: str):
    ctx, page = _new_page(browser, {"width": 1200, "height": 860})
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    _dismiss_tour(page)
    page.wait_for_timeout(200)

    # 确保说话灯光开着
    en = page.evaluate("window.__shellVoiceLightDebug().enabled")
    if not en:
        page.evaluate("document.getElementById('voiceLightBtn').click()")
        _wait(page, "window.__shellVoiceLightDebug().enabled", lambda v: v is True, 3)

    geo = page.evaluate("""(() => {
        var fb = document.getElementById('facebox').getBoundingClientRect();
        var fr = document.getElementById('frames').getBoundingClientRect();
        var fc = document.getElementById('face').getBoundingClientRect();
        var w = document.getElementById('voiceWave').getBoundingClientRect();
        var h = document.getElementById('voiceHalo').getBoundingClientRect();
        var root = getComputedStyle(document.documentElement);
        return {facebox:{w:fb.width,h:fb.height},
                frames:{l:fr.left,t:fr.top,w:fr.width,h:fr.height},
                face:{l:fc.left,t:fc.top,w:fc.width,h:fc.height},
                petW: parseFloat(root.getPropertyValue('--pet-frame-w')) || 0,
                petH: parseFloat(root.getPropertyValue('--pet-frame-h')) || 0,
                wave:{l:w.left,t:w.top,w:w.width,h:w.height},
                waveCenterX: w.left + w.width / 2,
                frameCenterX: fr.left + fr.width / 2,
                halo:{w:h.width,h:h.height}, exists:!!document.getElementById('voiceWave')};
    })()""")
    ref_w = (geo or {}).get("frames", {}).get("w") or (geo or {}).get("petW") or 0
    ref_h = (geo or {}).get("frames", {}).get("h") or (geo or {}).get("petH") or 0
    ck("voiceWave 画布比角色框四周大一圈（宽高各 +64px 左右且同心）",
       bool(geo and geo["exists"] and ref_w > 0 and geo["wave"]["w"] >= ref_w + 60
            and geo["wave"]["h"] >= ref_h + 60 and abs(geo["waveCenterX"] - geo["frameCenterX"]) <= 2.5),
       {"wave": geo.get("wave"), "frames": geo.get("frames"), "petW": geo.get("petW"), "petH": geo.get("petH"),
        "centerDiff": round(abs(geo.get("waveCenterX", 0) - geo.get("frameCenterX", 0)), 2)})

    # 1) 模拟说话（cadence）
    d0 = page.evaluate("window.__shellVoiceLightSim('测试说话灯光，慢一点，不着急。', 'calm')")
    page.wait_for_timeout(420)
    d1 = page.evaluate("window.__shellVoiceLightDebug()")
    s1 = _canvas_sig(page)
    page.screenshot(path=str(OUT / "k690_light_talk.png"))
    page.wait_for_timeout(260)
    d2 = page.evaluate("window.__shellVoiceLightDebug()")
    s2 = _canvas_sig(page)
    shadow = page.evaluate("getComputedStyle(document.getElementById('facebox')).boxShadow")
    ck("说话试灯：facebox.voicing 且状态 active", bool(d1.get("voicing") and (d1.get("state") or {}).get("active")), d1.get("state"))
    ck("说话试灯：voiceWave 可见且有亮像素",
       bool(d1["waveCanvas"]["exists"] and d1["waveCanvas"]["on"] and float(d1["waveCanvas"]["opacity"] or 0) >= 0.99
            and s1.get("lit", 0) > 200), {"dbg": d1["waveCanvas"], "sig": s1})
    ck("说话试灯：halo/ring/edge 至少两层明显亮起",
       sum(1 for k in ("haloOpacity", "ringOpacity", "edgeOpacity") if float(d1.get(k) or 0) >= 0.25) >= 2,
       {k: d1.get(k) for k in ("haloOpacity", "ringOpacity", "edgeOpacity")})
    ck("说话试灯：facebox 有强光晕 box-shadow（非 none，多层）",
       bool(shadow and shadow != "none" and shadow.count("rgb") >= 2), shadow)
    ck("说话试灯：两帧波形容貌变化（真的在跳动）",
       bool(s1.get("ok") and s2.get("ok") and s1.get("sig") != s2.get("sig")),
       {"s1": s1, "s2": s2})

    # 2) 模拟随声/环境声（ambient）
    page.evaluate("window.__shellVoiceLightStop && window.__shellVoiceLightStop()")
    page.wait_for_timeout(150)
    page.evaluate("window.__shellVoiceAmbientSim({ level: 0.86, bass: 0.82, mid: 0.5, beat: 0.8, wave: 0.9, opacity: 1.0, t: 1.234 })")
    page.wait_for_timeout(260)
    da = page.evaluate("window.__shellVoiceLightDebug()")
    sa = _canvas_sig(page)
    page.screenshot(path=str(OUT / "k690_light_ambient.png"))
    ck("随声试灯：voiceWave 可见且有亮像素",
       bool(da["waveCanvas"]["exists"] and da["waveCanvas"]["on"] and float(da["waveCanvas"]["opacity"] or 0) >= 0.99
            and sa.get("lit", 0) > 200), {"dbg": da["waveCanvas"], "sig": sa})
    ck("随声试灯：voiceHalo/voiceRing 亮起 + voicing 类在",
       bool(da.get("voicing") and float(da.get("haloOpacity") or 0) >= 0.25 and float(da.get("ringOpacity") or 0) >= 0.25),
       {k: da.get(k) for k in ("voicing", "haloOpacity", "ringOpacity", "edgeOpacity")})
    ck("灯光页无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"geo": geo, "talk": d1, "talkSig": s1, "ambient": da, "ambientSig": sa, "shadow": shadow}


def _focus_checks(browser, base: str):
    # 保证接口起始为 idle
    _api(base, "/api/focus/timer/end", "POST", {})
    ctx, page = _new_page(browser, {"width": 1280, "height": 860})
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    _dismiss_tour(page)
    page.wait_for_timeout(150)

    one = page.evaluate("""(() => {
        var nf = document.getElementById('navFocus'), fp = document.getElementById('focusPanel');
        var np = document.getElementById('navPomo'); var r = np ? np.getBoundingClientRect() : null;
        return {navFocus: !!nf, focusPanel: !!fp, navPomo: document.querySelectorAll('#navPomo').length,
                vis: !!(r && r.width && r.height), title: np ? np.getAttribute('title') : '', aria: np ? np.getAttribute('aria-label') : ''};
    })()""")
    ck("顶栏只有一个专注入口 navPomo，旧 navFocus/focusPanel 已删",
       bool(one and not one["navFocus"] and not one["focusPanel"] and one["navPomo"] == 1 and one["vis"]), one)
    ck("专注入口说明覆盖「专注舱/番茄钟/陪你专注」",
       all(x in (one.get("title", "") + one.get("aria", "")) for x in ("专注", "番茄钟", "陪你专注")), one)

    # 点开面板
    page.click("#navPomo")
    ok_open, pstate = _wait(page, "({hidden:document.getElementById('pomoPanel').hidden, src:(document.getElementById('pomoFrame').getAttribute('src')||''), expanded:document.getElementById('navPomo').getAttribute('aria-expanded')})",
                           lambda x: isinstance(x, dict) and x.get("hidden") is False and "/focus.html" in (x.get("src") or ""), 4)
    ck("点顶栏专注 → 内嵌打开 /focus.html?embed=1 面板", bool(ok_open and "/focus.html" in pstate["src"] and pstate["expanded"] == "true"), pstate)

    frame = page.frame_locator("#pomoFrame")
    # 等 iframe 内容就绪
    ok_ready = False
    for _ in range(50):
        try:
            fr = page.frames
            f = next((x for x in fr if "focus.html" in (x.url or "")), None)
            if f and f.evaluate("!!document.getElementById('startMain')"):
                ok_ready = True
                break
        except Exception:
            pass
        page.wait_for_timeout(150)
    ck("专注面板 iframe 加载出开始按钮", ok_ready)

    f = next((x for x in page.frames if "focus.html" in (x.url or "")), None)
    if f:
        # 关掉「开始前呼吸」避免多等 1 分钟；选 15 分钟
        if f.evaluate("!!document.getElementById('breathOn') && document.getElementById('breathOn').checked"):
            f.evaluate("document.getElementById('breathOn').click()")
        f.evaluate("(document.querySelector('#presetRow .chip[data-min=\"15\"]') || document.querySelector('#presetRow .chip')).click()")
        page.wait_for_timeout(150)
        f.evaluate("document.getElementById('startMain').click()")
    ok_run, snap0 = _wait(page, "fetch('/api/focus/timer/snapshot',{cache:'no-store'}).then(r=>r.json())",
                          lambda x: isinstance(x, dict) and x.get("status") == "running" and x.get("phase") == "focus", 6)
    ck("面板点开始后 /api/focus/timer 进入 running+focus", ok_run, snap0)

    # 关面板看底部状态条与在场状态
    try:
        page.click("#pomoClose")
    except Exception:
        page.evaluate("window.__pomoOpen(false)")
    ok_strip, strip = _wait(page, "({hidden:document.getElementById('pomoStrip').hidden, phase:document.getElementById('pomoStripPhase').textContent, clock:document.getElementById('pomoStripClock').textContent, title:document.getElementById('pomoStrip').title})",
                            lambda x: isinstance(x, dict) and x.get("hidden") is False and ":" in (x.get("clock") or ""), 5)
    ck("关面板后底部专注状态条出现且有倒计时", bool(ok_strip and strip["phase"] == "专注" and strip["clock"] != "0:00"), strip)
    page.wait_for_timeout(350)
    pres = _api(base, "/api/presence/state")
    ck("专注中 /api/presence/state 为 focus，label 含专注中/还剩",
       bool((pres.get("state") == "focus") and "专注中" in (pres.get("label") or "") and "还剩" in (pres.get("label") or "")), pres)
    fstate = page.evaluate("(typeof window.__shellFocusDebug === 'function') ? window.__shellFocusDebug() : null")
    ck("shell 的 FOCUS_ST.on 跟随番茄钟变 true", bool(fstate and fstate.get("on") is True), fstate)
    page.screenshot(path=str(OUT / "k690_focus_strip.png"))

    # 重新打开面板，点「提前收尾」
    page.evaluate("window.__pomoOpen(true)")
    page.wait_for_timeout(700)
    f = next((x for x in page.frames if "focus.html" in (x.url or "")), None)
    if f:
        try:
            f.evaluate("document.getElementById('endBtn').click()")
        except Exception:
            pass
    ok_end, snap1 = _wait(page, "fetch('/api/focus/timer/snapshot',{cache:'no-store'}).then(r=>r.json())",
                          lambda x: isinstance(x, dict) and x.get("status") == "idle", 6)
    ck("面板点提前收尾 → 计时回到 idle", ok_end, snap1)
    try:
        page.click("#pomoClose")
    except Exception:
        page.evaluate("window.__pomoOpen(false)")
    page.wait_for_timeout(400)
    ok_hidden, strip2 = _wait(page, "({hidden:document.getElementById('pomoStrip').hidden})",
                              lambda x: isinstance(x, dict) and x.get("hidden") is True, 4)
    ck("收尾后底部状态条隐藏", bool(ok_hidden), strip2)
    pres2 = _api(base, "/api/presence/state")
    ck("收尾后 /api/presence/state 不再是 focus", pres2.get("state") != "focus", pres2)
    fstate2 = page.evaluate("(typeof window.__shellFocusDebug === 'function') ? window.__shellFocusDebug() : null")
    ck("收尾后 shell 的 FOCUS_ST.on 复位 false", bool(fstate2 is None or fstate2.get("on") is False), fstate2)
    ck("专注页无 JS 报错", not errs, errs[:3])
    ctx.close()
    return {"one": one, "snapStart": snap0, "strip": strip, "presence": pres, "snapEnd": snap1, "presenceEnd": pres2}


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K690_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K690_PORT"] = str(port)
    (TMP / "appdata").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K690_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K690_PORT"]), log_level="warning")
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
                ev["focus"] = _focus_checks(browser, base)
                ev["light"] = _light_checks(browser, base)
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
    out = {"suite": "k690_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k690_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK690 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())