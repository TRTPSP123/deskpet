# -*- coding: utf-8 -*-
"""K660 真浏览器验收：语气灯预览页中心形象换成当前桌宠角色。

覆盖：
1. 有启用角色包（大肥鱼）时，中心显示角色闲置动画，跟着灯光缩放/发光，截图两张；
2. 没装角色包时，中心用系统桌宠头像，并按语气切表情，尊重女生/形象二偏好；
3. 角色包只有封面（闲着动画不可用/缺失）时回退角色封面；
4. /api/petpack 不可用时仍显示系统头像，不白屏、不报错。

运行：python -X utf8 scripts/test_k660_preview_character.py
输出：eval/autonomy/k660_preview_character.json
      eval/autonomy/k660_preview_pack_voice.png / k660_preview_pack_beat.png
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k660-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _char(page) -> dict:
    return page.evaluate("window.__vlDemo && window.__vlDemo.debugCharacter ? window.__vlDemo.debugCharacter() : null")


def _wait_char(page, js: str, timeout: float = 8000) -> None:
    page.wait_for_function("() => { try { return " + js + "; } catch (e) { return false; } }", timeout=int(timeout * 1000))


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "appdata" / "data"
    packs = data_dir / "petpacks"
    packs.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    # 复制真实的「大肥鱼」角色包（封面 + idle 动画），active.json 指向它
    src_pack = ROOT / "data" / "petpacks" / "dafeiyu"
    dst_pack = packs / "dafeiyu"
    dst_pack.mkdir(parents=True, exist_ok=True)
    for rel in ["cover.png", "manifest.json", "animations/idle/breathing.webm"]:
        dst = dst_pack / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_pack / rel, dst)
    (packs / "active.json").write_text('{"id": "dafeiyu"}', "utf-8")

    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K660_DATA_DIR"] = str(data_dir)
    env["K660_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K660_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K660_PORT"]), log_level="warning")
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
            browser = pw.chromium.launch(
                executable_path=str(EDGE), headless=True,
                args=["--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                errs: list[str] = []

                # ① 启用角色包：大肥鱼 idle 动画
                ctx = browser.new_context(viewport={"width": 1280, "height": 1000})
                page = ctx.new_page()
                page.on("pageerror", lambda e: errs.append(str(e)))
                page.goto(base + "/voice-light.html", wait_until="domcontentloaded")
                _wait_char(page, "window.__vlDemo.debugCharacter().mode === 'pack' && window.__vlDemo.debugCharacter().videoVisible && document.getElementById('petFaceVid').readyState >= 2")
                page.wait_for_timeout(700)
                c1 = _char(page)
                vinfo = page.evaluate("(() => { const v = document.getElementById('petFaceVid'); return {readyState:v.readyState, w:v.videoWidth, h:v.videoHeight, paused:v.paused, src:v.currentSrc||v.src}; })()")
                ev["pack_idle"] = {"character": c1, "video": vinfo}
                ck("有启用角色包时中心换成桌宠角色（大肥鱼）并播放 idle 动画",
                   c1 and c1["mode"] == "pack" and c1["packName"] == "大肥鱼" and c1["videoVisible"] is True
                   and c1["fallback"] is False and vinfo["w"] > 0 and vinfo["h"] > 0 and vinfo["paused"] is False,
                   {"character": c1, "video": vinfo})

                # 音乐随声亮灯时截图
                page.goto(base + "/voice-light.html?auto=ambient-beat", wait_until="domcontentloaded")
                _wait_char(page, "window.__vlDemo.debugCharacter().mode === 'pack' && document.getElementById('petFaceVid').readyState >= 2 && parseFloat(getComputedStyle(document.getElementById('stage')).getPropertyValue('--vl-b')) > 0.05", 12000)
                page.wait_for_timeout(900)
                c2 = _char(page)
                st = page.evaluate("window.__vlDemo.debug()")
                page.screenshot(path=str(OUT / "k660_preview_pack_beat.png"))
                ev["pack_beat"] = {"character": c2, "ambient": st.get("ambientMode"), "css": st.get("css")}
                ck("随声节拍亮灯时，角色仍在中心并随灯光缩放/发光",
                   c2 and c2["mode"] == "pack" and c2["videoVisible"] is True
                   and st.get("ambientMode") == "demo-beat" and float(st["css"]["b"] or 0) > 0.05,
                   {"character": c2, "css": st.get("css")})

                # 人声随声亮灯时截图
                page.goto(base + "/voice-light.html?auto=ambient-voice", wait_until="domcontentloaded")
                _wait_char(page, "window.__vlDemo.debugCharacter().mode === 'pack' && document.getElementById('petFaceVid').readyState >= 2 && parseFloat(getComputedStyle(document.getElementById('stage')).getPropertyValue('--vl-b')) > 0.05", 12000)
                page.wait_for_timeout(900)
                c3 = _char(page)
                st3 = page.evaluate("window.__vlDemo.debug()")
                page.screenshot(path=str(OUT / "k660_preview_pack_voice.png"))
                ev["pack_voice"] = {"character": c3, "ambient": st3.get("ambientMode"), "css": st3.get("css")}
                ck("人声随声亮灯时，角色仍在中心（青蓝灯）",
                   c3 and c3["mode"] == "pack" and c3["videoVisible"] is True
                   and st3.get("ambientMode") == "demo-voice" and float(st3["css"]["b"] or 0) > 0.05,
                   {"character": c3, "css": st3.get("css")})

                # ② 无角色包 + 偏好：女生、形象二；按语气切表情
                errs2: list[str] = []
                ctx2 = browser.new_context(viewport={"width": 1280, "height": 1000})
                ctx2.add_init_script("try { localStorage.setItem('deskpet_prefs_cache', JSON.stringify({'pet.gender':'female','pet.look':'2'})); } catch (e) {}")
                ctx2.route("**/api/petpack", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "active": None})))
                p2 = ctx2.new_page()
                p2.on("pageerror", lambda e: errs2.append(str(e)))
                p2.goto(base + "/voice-light.html", wait_until="domcontentloaded")
                _wait_char(p2, "window.__vlDemo.debugCharacter().mode === 'system' && document.getElementById('petFace').naturalWidth > 0")
                c4 = _char(p2)
                ev["system_base"] = c4
                ck("无角色包时中心用系统桌宠头像，并尊重女生/形象二偏好",
                   c4 and c4["mode"] == "system" and c4["src"].endswith("/icons/avatar-bot-f-2.png")
                   and c4["faceVisible"] is True and c4["videoVisible"] is False and c4["fallback"] is False and c4["faceW"] > 0,
                   c4)
                p2.evaluate("window.__vlDemo.start('happy')")
                _wait_char(p2, "window.__vlDemo.debugCharacter().src.indexOf('avatar-bot-f-2-happy.png') >= 0 && document.getElementById('petFace').naturalWidth > 0")
                c5 = _char(p2)
                p2.evaluate("window.__vlDemo.start('curious')")
                _wait_char(p2, "window.__vlDemo.debugCharacter().src.indexOf('avatar-bot-f-2-think.png') >= 0 && document.getElementById('petFace').naturalWidth > 0")
                c6 = _char(p2)
                ev["system_emotions"] = {"happy": c5, "curious": c6}
                ck("系统头像跟着语气换表情（开心→happy，疑问→think）",
                   c5["src"].endswith("/icons/avatar-bot-f-2-happy.png") and c5["faceW"] > 0
                   and c6["src"].endswith("/icons/avatar-bot-f-2-think.png") and c6["faceW"] > 0,
                   {"happy": c5["src"], "curious": c6["src"]})
                ck("系统头像场景无 pageerror", not errs2, errs2[:6])
                ctx2.close()

                # ③ 角色包只有封面（无 idle 视频）：回退角色封面
                ctx3 = browser.new_context(viewport={"width": 1280, "height": 1000})
                cover_payload = {"ok": True, "active": {"id": "dafeiyu", "name": "大肥鱼·封面", "cover_url": "/petpacks/dafeiyu/cover.png", "state_urls": {}}}
                ctx3.route("**/api/petpack", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(cover_payload)))
                p3 = ctx3.new_page()
                p3.goto(base + "/voice-light.html", wait_until="domcontentloaded")
                _wait_char(p3, "window.__vlDemo.debugCharacter().mode === 'pack' && document.getElementById('petFace').naturalWidth > 0")
                c7 = _char(p3)
                ev["pack_cover"] = c7
                ck("角色包只有封面时回退角色封面图",
                   c7 and c7["mode"] == "pack" and c7["faceVisible"] is True and c7["videoVisible"] is False
                   and c7["faceW"] > 0 and c7["fallback"] is False and c7["packName"] == "大肥鱼·封面",
                   c7)
                ctx3.close()

                # ④ /api/petpack 不可用：回退系统头像，不白屏
                ctx4 = browser.new_context(viewport={"width": 1280, "height": 1000})
                ctx4.route("**/api/petpack", lambda route: route.fulfill(status=500, content_type="application/json", body='{"ok":false}'))
                p4 = ctx4.new_page()
                e4: list[str] = []
                p4.on("pageerror", lambda e: e4.append(str(e)))
                p4.goto(base + "/voice-light.html", wait_until="domcontentloaded")
                _wait_char(p4, "window.__vlDemo.debugCharacter().mode === 'system' && document.getElementById('petFace').naturalWidth > 0")
                c8 = _char(p4)
                ev["api_fail"] = c8
                ck("角色包接口不可用时仍显示系统头像，不白屏不报错",
                   c8 and c8["mode"] == "system" and c8["src"].endswith("/icons/avatar-bot.png")
                   and c8["faceW"] > 0 and c8["fallback"] is False and not e4,
                   {"character": c8, "errors": e4[:4]})
                ctx4.close()
                ck("角色包场景无 pageerror", not errs, errs[:6])
                ctx.close()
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
    out = {"suite": "k660_preview_character", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k660_preview_character.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK660 preview character: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())