# -*- coding: utf-8 -*-
"""K676 真浏览器验收（Edge + Playwright + 临时 uvicorn）：
- 聊天页“为什么提这个”面板显示原话且手机号已脱敏；
- memory.html 最近出处显示“原话：…”且手机号已脱敏；
- 全程 0 JS 报错；截图 eval/autonomy/k676_why_origin.png / k676_memory_origin.png。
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

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k676-pw-"))
RESULTS: list[dict] = []
FULL_REPLY = "嗯，记得你平时爱喝冰美式，下午别空腹喝。"
BUBBLES = [{"text": FULL_REPLY, "delay_ms": 0, "action": "", "emotion": "calm", "voice": False}]
ORIGIN = "我手机号 [REDACTED:phone]，平时爱喝冰美式"
MEMORY_WHY = {
    "count": 1, "audit_id": "aud_k676", "note": "这是这一轮真的塞进提示词的记忆。",
    "items": [
        {"id": "c1", "type": "claim", "text": "平时爱喝冰美式", "source_kind": "user_stated",
         "source_label": "你告诉我的", "source_text": ORIGIN, "time_text": "2026-12-25",
         "permission": "可自然使用", "editable": True,
         "editable_hint": "可在“它记得的你”里改或删"},
    ],
}


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": s[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    data_dir = TMP / "appdata" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", data_dir.parent / "web")
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K676_DATA_DIR"] = str(data_dir)
    env["K676_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K676_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K676_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        if not up:
            raise RuntimeError("uvicorn test server did not start")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                ctx = browser.new_context(viewport={"width": 700, "height": 1100})
                pg = ctx.new_page()
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.add_init_script("""(function(){
                    function FakeWS(u){ this.url=u; this.readyState=0; }
                    FakeWS.CONNECTING=0; FakeWS.OPEN=1; FakeWS.CLOSING=2; FakeWS.CLOSED=3;
                    FakeWS.prototype.send=function(){}; FakeWS.prototype.close=function(){}; FakeWS.prototype.addEventListener=function(){};
                    window.WebSocket=FakeWS;
                })();""")

                def handle_message(route):
                    try:
                        body = route.request.post_data_json or {}
                    except Exception:
                        body = {}
                    now = int(time.time() * 1000)
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ack": {"client_msg_id": str(body.get("client_msg_id") or ""), "seq": 100, "message_id": "m_u1"},
                        "reply": {
                            "seq": 101, "message_id": "m_a1", "content": FULL_REPLY,
                            "content_type": "text", "audio": "", "audio_ms": 0, "time": now,
                            "source": "", "emotion": "calm", "emotion_intensity": 0.2,
                            "bracket": "", "bubbles": BUBBLES, "memory_why": MEMORY_WHY,
                            "pace_ms": 0, "repair": None,
                        },
                    }, ensure_ascii=False))

                pg.route("**/api/message", handle_message)
                pg.goto(base + "/index.html?test=1", wait_until="domcontentloaded", timeout=30000)
                pg.wait_for_timeout(1200)
                for _ in range(6):
                    clicked = False
                    for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                        try:
                            loc = pg.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(timeout=1000)
                                pg.wait_for_timeout(180)
                                clicked = True
                        except Exception:
                            pass
                    if not clicked:
                        pg.wait_for_timeout(150)
                    if pg.locator(".ob-mask").count() == 0:
                        break
                try:
                    pg.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                        var el=document.getElementById(id); if(el) el.classList.remove('on');
                        document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
                except Exception:
                    pass
                pg.fill("#input", "我平时爱喝什么来着？")
                pg.click("#sendBtn")
                deadline = time.time() + 10
                while time.time() < deadline and pg.locator("#messages .why-btn").count() == 0:
                    pg.wait_for_timeout(200)
                why_btns = pg.locator("#messages .msg.assistant .why-btn")
                ck("W1 助手回复挂出“为什么提这个”按钮", why_btns.count() == 1, why_btns.count())
                if why_btns.count():
                    why_btns.first.click()
                    pg.wait_for_timeout(350)
                    panel = pg.locator("#messages .why-panel")
                    ptxt = panel.inner_text() if panel.count() else ""
                    org = pg.locator("#messages .why-panel .why-origin")
                    otxt = org.inner_text() if org.count() else ""
                    ck("W2 面板显示“你当时说”原话且手机号已脱敏",
                       panel.count() == 1 and "你当时说：" in otxt and ORIGIN in otxt
                       and "13812345678" not in ptxt, otxt[:200])
                else:
                    ck("W2 面板显示“你当时说”原话且手机号已脱敏", False, "no button")
                ck("W3 聊天页全程 0 JS 报错", not errs, errs[:3])
                try:
                    pg.screenshot(path=str(OUT / "k676_why_origin.png"), full_page=False)
                except Exception as exc:
                    print("chat screenshot failed", exc)
                ctx.close()

                # ---- memory.html ----
                ctx2 = browser.new_context(viewport={"width": 900, "height": 1200})
                pg2 = ctx2.new_page()
                errs2: list[str] = []
                pg2.on("pageerror", lambda e: errs2.append(str(e)))
                now = int(time.time() * 1000)

                def route_ms(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": True, "count": 0, "items": []}, ensure_ascii=False))

                def route_prov(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": True, "count": 1, "items": [
                            {"message_id": "m_a1", "session_id": "s", "audit_id": "aud_k676",
                             "created_at": now, "count": 1, "items": MEMORY_WHY["items"]},
                        ]}, ensure_ascii=False))

                pg2.route("**/api/growth/milestones*", route_ms)
                pg2.route("**/api/memory/provenance/recent*", route_prov)
                pg2.goto(base + "/memory.html", wait_until="domcontentloaded", timeout=30000)
                pg2.wait_for_timeout(1800)
                prov_n = pg2.locator("#provenance .prov-card").count()
                prov_txt = pg2.inner_text("#provenance") if prov_n else ""
                org2 = pg2.locator("#provenance .prov-origin")
                org2_txt = org2.inner_text() if org2.count() else ""
                ck("M1 记忆页最近出处显示“原话：…”且手机号已脱敏",
                   prov_n == 1 and "原话：" in org2_txt and ORIGIN in org2_txt
                   and "13812345678" not in prov_txt, org2_txt[:200])
                ck("M2 memory.html 全程 0 JS 报错", not errs2, errs2[:3])
                try:
                    pg2.screenshot(path=str(OUT / "k676_memory_origin.png"), full_page=False)
                except Exception as exc:
                    print("memory screenshot failed", exc)
                ctx2.close()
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
    total = len(RESULTS)
    out = {"suite": "k676_browser", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed,
           "total": total, "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    OUT.joinpath("k676_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n== {passed}/{total} passed -> {OUT / 'k676_browser.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())