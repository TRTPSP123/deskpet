# -*- coding: utf-8 -*-
"""K661 真浏览器验收：4 个桌宠桌面端 bug 修复。

1. 文字回复带缓存音频，重开页面仍是文字气泡 + 「播放」按钮；真语音消息仍画语音气泡。
2. VoiceBus 跨窗口单麦仲裁：另一窗持有租约时不能自动播；一个窗开始播另一个窗立刻收到 stop。
3. 独立对话窗隐藏时不自动播报；显示且没有别的租约时才自动播，且只播一次。
4. 点击角色包身体：game 常驻循环不再锁点击；点身体立即切互动动作，播完回原状态。

运行：python -X utf8 scripts/test_k661_fixes.py
输出：eval/autonomy/k661_fixes.json
      eval/autonomy/k661_text_bubble.png / k661_click_anim.png
"""
from __future__ import annotations

import base64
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k661-pw-"))
RESULTS: list[dict] = []
AUDIO = (ROOT / "_pcshot" / "voice_test.mp3").read_bytes()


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


def _json(route, obj, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(obj, ensure_ascii=False))


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "appdata" / "data"
    packs = data_dir / "petpacks"
    packs.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    src_pack = ROOT / "data" / "petpacks" / "dafeiyu"
    dst_pack = packs / "dafeiyu"
    needed = [
        "cover.png", "manifest.json", "animations/idle/breathing.webm",
        "animations/games/gaming_rage.webm", "animations/clicks/cheerful_wave.webm",
        "animations/clicks/shy_surprise.webm", "animations/clicks/happy_hop.webm",
        "animations/fun/jump_scare.webm",
    ]
    for rel in needed:
        dst = dst_pack / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_pack / rel, dst)
    (packs / "active.json").write_text('{"id": "dafeiyu"}', "utf-8")

    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K661_DATA_DIR"] = str(data_dir)
    env["K661_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K661_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K661_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                # ---------- ① 文字回复带音频，重开仍是文字气泡 ----------
                ctx = browser.new_context(viewport={"width": 1280, "height": 1000})
                page = ctx.new_page()
                errs: list[str] = []
                page.on("pageerror", lambda e: errs.append(str(e)))
                clip_hits: list[str] = []
                tts_hits: list[str] = []
                msgs = [
                    {"id": "m-v", "seq": 1, "role": "assistant", "content": "这是真正的语音回复。",
                     "content_type": "voice", "audio": "fake_voice.mp3", "audio_ms": 1200, "time": int(time.time() * 1000)},
                    {"id": "m-t", "seq": 2, "role": "assistant", "content": "这是打字聊出来的文字回复，只是缓存过语音。",
                     "content_type": "text", "audio": "fake_text.mp3", "audio_ms": 1200, "time": int(time.time() * 1000)},
                    {"id": "m-u", "seq": 3, "role": "user", "content": "你好", "content_type": "text",
                     "input_mode": "text", "time": int(time.time() * 1000)},
                ]

                def route_settings(route):
                    _json(route, {"values": {"voice.autoplay": False}})

                def route_cur(route):
                    _json(route, {"session_id": "testsess01", "title": "测试会话"})

                def route_msgs(route):
                    _json(route, {"messages": msgs, "latest_seq": 3, "has_more": False})

                def route_clip(route):
                    clip_hits.append(route.request.url)
                    route.fulfill(status=200, content_type="audio/mpeg", body=AUDIO)

                def route_tts(route):
                    tts_hits.append(route.request.post_data or "")
                    _json(route, {"ok": False, "error": "should not call tts"})

                page.route("**/api/settings", route_settings)
                page.route("**/api/session/current", route_cur)
                page.route("**/api/session/latest", lambda r: _json(r, {"session_id": "testsess01", "last_at": int(time.time() * 1000)}))
                page.route("**/api/session/testsess01/brief", lambda r: _json(r, {"exists": True, "messages": 3, "last_at": int(time.time() * 1000)}))
                page.route("**/api/session/testsess01/messages*", route_msgs)
                page.route("**/api/voice/clip/*", route_clip)
                page.route("**/api/voice/tts", route_tts)
                page.add_init_script("localStorage.setItem('deskpet_autoplay','0');")
                page.goto(base + "/index.html", wait_until="domcontentloaded")
                page.wait_for_function("() => document.querySelectorAll('#messages .msg').length >= 3", timeout=12000)
                page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){ var el = document.getElementById(id); if (el) { el.classList.add('hidden'); el.style.display = 'none'; } });
                  document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); el.style.display = 'none'; }); }""")
                page.wait_for_timeout(500)
                dom = page.evaluate("""() => {
                  const voice = document.querySelectorAll('#messages .bubble-voice').length;
                  const all = document.querySelectorAll('#messages .msg').length;
                  const textMsg = Array.from(document.querySelectorAll('#messages .msg'));
                  let textBubbleVisible = false, playBtn = null;
                  for (const m of textMsg) {
                    if ((m.textContent || '').indexOf('这是打字聊出来的文字回复') >= 0) {
                      const b = m.querySelector('.bubble');
                      textBubbleVisible = !!(b && !b.classList.contains('bubble-voice') && b.textContent.indexOf('文字回复') >= 0);
                      playBtn = m.querySelector('.play-btn');
                    }
                  }
                  return {voice, all, textBubbleVisible, hasPlay: !!playBtn,
                          playSeq: playBtn ? playBtn.getAttribute('data-play') : null};
                }""")
                ck("K661-1 历史真语音消息仍画语音气泡（1 条）", dom["voice"] == 1, dom)
                ck("K661-2 带缓存音频的文字回复重开后仍是文字气泡", dom["textBubbleVisible"], dom)
                ck("K661-3 最后一条文字回复有「播放」按钮", dom["hasPlay"] and dom["playSeq"] == "2", dom)
                page.screenshot(path=str(OUT / "k661_text_bubble.png"))
                if dom["hasPlay"]:
                    page.evaluate("() => { const b = document.querySelector('#messages .play-btn[data-play=\"2\"]'); if (b) b.click(); }")
                    page.wait_for_timeout(600)
                ck("K661-4 点文字回复的播放直接放已存 clip，不重新合成 TTS",
                   len(clip_hits) >= 1 and any("fake_text.mp3" in u for u in clip_hits) and len(tts_hits) == 0,
                   {"clip": clip_hits, "tts": tts_hits})
                ck("K661-5 主页面无 JS 报错", not errs, errs[:2])
                ctx.close()

                # ---------- ② VoiceBus 跨窗口单麦仲裁 ----------
                ctx2 = browser.new_context(viewport={"width": 900, "height": 700})
                p1 = ctx2.new_page()
                p1.route("**/api/session/current", lambda r: _json(r, {"session_id": "bussess"}))
                p1.route("**/api/session/bussess/messages*", lambda r: _json(r, {"messages": []}))
                p1.route("**/api/settings", route_settings)
                p1.goto(base + "/mini_chat.html", wait_until="domcontentloaded")
                p2 = ctx2.new_page()
                p2.route("**/api/session/current", lambda r: _json(r, {"session_id": "bussess"}))
                p2.route("**/api/session/bussess/messages*", lambda r: _json(r, {"messages": []}))
                p2.route("**/api/settings", route_settings)
                p2.goto(base + "/mini_chat.html", wait_until="domcontentloaded")
                p1.wait_for_function("() => !!window.VoiceBus", timeout=8000)
                p2.wait_for_function("() => !!window.VoiceBus", timeout=8000)
                p1.evaluate("() => { window.__stops = 0; VoiceBus.onStop(function(){ window.__stops++; }); }")
                p2.evaluate("() => { window.__stops = 0; VoiceBus.onStop(function(){ window.__stops++; }); }")
                a = p1.evaluate("() => { VoiceBus.begin('mini'); return VoiceBus.debug(); }")
                can2 = p2.evaluate("() => VoiceBus.canAutoPlay('mini', true)")
                p2.wait_for_timeout(300)
                st2 = p2.evaluate("() => window.__stops")
                b = p2.evaluate("() => { VoiceBus.begin('mini'); return VoiceBus.debug(); }")
                p1.wait_for_timeout(300)
                st1 = p1.evaluate("() => window.__stops")
                ck("K661-6 一个窗口拿租约后，另一窗 canAutoPlay 返回 false", can2 is False, {"p1": a, "can2": can2})
                ck("K661-7 另一窗开始播，本窗收到 stop 回调", st2 >= 1 and st1 >= 1, {"st2": st2, "st1": st1, "p2": b})
                ctx2.close()

                # ---------- ③ 独立对话窗隐藏不自动播，可见才播 ----------
                ctx3 = browser.new_context(viewport={"width": 420, "height": 700})
                mp = ctx3.new_page()
                errs3: list[str] = []
                mp.on("pageerror", lambda e: errs3.append(str(e)))
                mini_msgs = {"list": []}
                clip3: list[str] = []

                def route_mini_msgs(route):
                    if "limit=8" in route.request.url:
                        _json(route, {"messages": [], "latest_seq": 0})
                    else:
                        _json(route, {"messages": mini_msgs["list"], "latest_seq": len(mini_msgs["list"])})

                mp.route("**/api/session/current", lambda r: _json(r, {"session_id": "minisess"}))
                mp.route("**/api/session/minisess/messages*", route_mini_msgs)
                mp.route("**/api/settings", lambda r: _json(r, {"values": {"voice.autoplay": True}}))
                mp.route("**/api/voice/clip/*", lambda r: (clip3.append(r.request.url), r.fulfill(status=200, content_type="audio/mpeg", body=AUDIO)))
                mp.add_init_script("""
                  window.__visCbs = [];
                  window.deskpetWin = { onWindowVisibility: function(cb){ window.__visCbs.push(cb); } };
                  window.__plays = [];
                  const _op = HTMLMediaElement.prototype.play;
                  HTMLMediaElement.prototype.play = function(){ window.__plays.push(this.src || ''); return _op.apply(this, arguments); };
                """)
                mp.goto(base + "/mini_chat.html", wait_until="domcontentloaded")
                mp.wait_for_function("() => !!window.VoiceBus", timeout=8000)
                mp.wait_for_timeout(500)
                # 窗口隐藏期间来一条新回复
                mini_msgs["list"] = [{"seq": 1, "role": "assistant", "content": "隐藏时不该出声的一条。",
                                      "audio": "hidden_voice.mp3", "emotion": "calm", "time": int(time.time() * 1000)}]
                mp.wait_for_function("() => document.body.innerText.indexOf('隐藏时不该出声的一条') >= 0", timeout=9000)
                mp.wait_for_timeout(500)
                hidden_plays = mp.evaluate("() => window.__plays.slice()")
                ck("K661-8 独立对话窗隐藏时轮询到新回复不自动播", len(hidden_plays) == 0 and len(clip3) == 0,
                   {"plays": hidden_plays, "clips": clip3})
                # 窗口显示后再来一条
                mp.evaluate("() => { window.__visCbs.forEach(function(cb){ cb({visible: true}); }); }")
                mini_msgs["list"].append({"seq": 2, "role": "assistant", "content": "显示后可以自动念的一条。",
                                          "audio": "shown_voice.mp3", "emotion": "calm", "time": int(time.time() * 1000)})
                mp.wait_for_function("() => document.body.innerText.indexOf('显示后可以自动念的一条') >= 0", timeout=9000)
                mp.wait_for_timeout(600)
                shown_plays = mp.evaluate("() => window.__plays.slice()")
                ck("K661-9 独立对话窗显示且无别的租约时，新回复自动播且只播一次",
                   len(shown_plays) == 1 and len(clip3) == 1 and "shown_voice.mp3" in clip3[0],
                   {"plays": shown_plays, "clips": clip3})
                ck("K661-10 独立对话窗无 JS 报错", not errs3, errs3[:2])
                ctx3.close()

                # ---------- ④ 点击身体：game 常驻循环不再锁点击 ----------
                ctx4 = browser.new_context(viewport={"width": 1280, "height": 900})
                sp = ctx4.new_page()
                errs4: list[str] = []
                sp.on("pageerror", lambda e: errs4.append(str(e)))
                sp.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
                sp.wait_for_function("() => !!window.__petTest && typeof window.__petActive === 'function' && window.__petActive() && window.__petHitInfo && window.__petHitInfo().motion", timeout=20000)
                sp.wait_for_timeout(800)
                sp.evaluate("() => { window.__petTest.playState('game', true); }")
                sp.wait_for_timeout(900)
                game_state = sp.evaluate("""() => {
                  const v = document.querySelector('#frames video');
                  return {act: window.__petActionState(), loop: v ? v.loop : null, paused: v ? v.paused : null,
                          src: v ? (v.currentSrc || v.src) : ''};
                }""")
                ck("K661-11 game 常驻状态按循环播（video.loop=true），不再锁住点击",
                   game_state["loop"] is True and game_state["act"]["playing"] == "game" and game_state["act"]["busy"] is False,
                   game_state)
                hit_ret = sp.evaluate("() => window.__petTest.triggerHit('body')")
                sp.wait_for_timeout(450)
                hit_state = sp.evaluate("""() => {
                  const v = document.querySelector('#frames video');
                  return {act: window.__petActionState(), src: v ? (v.currentSrc || v.src) : '', paused: v ? v.paused : null};
                }""")
                ck("K661-12 game 播放中点身体立即触发互动动作（不被让位）",
                   hit_ret is True and hit_state["act"]["playing"] == "__hit" and hit_state["act"]["oneshot"] is True
                   and "cheerful_wave" in hit_state["src"],
                   {"ret": hit_ret, "state": hit_state})
                sp.screenshot(path=str(OUT / "k661_click_anim.png"))
                # 等一次性动作自然播完，锁释放并回到原 game 状态
                try:
                    sp.wait_for_function("() => window.__petActionState().oneshot === false", timeout=14000)
                    back = sp.evaluate("() => window.__petActionState()")
                except Exception:
                    back = sp.evaluate("() => window.__petActionState()")
                ck("K661-13 互动动作播完自动解锁并回到原状态", back["oneshot"] is False and back["playing"] == "game", back)
                # 互动素材加载失败（卡住/被删）也不能把点击锁死：onerror 或看门狗兜底后要能回到常驻状态
                sp.route("**/petpacks/dafeiyu/animations/clicks/cheerful_wave.webm", lambda r: r.abort())
                hit2 = sp.evaluate("() => window.__petTest.triggerHit('body')")
                try:
                    sp.wait_for_function("() => window.__petActionState().oneshot === false", timeout=4000)
                    rec = sp.evaluate("() => window.__petActionState()")
                except Exception:
                    rec = sp.evaluate("() => window.__petActionState()")
                ck("K661-14 互动素材加载失败后自动解锁，不永久卡在空帧",
                   hit2 is True and rec["oneshot"] is False and rec["playing"] == "game" and rec["busy"] is False, rec)
                ck("K661-15 主窗壳页无 JS 报错", not errs4, errs4[:2])
                ctx4.close()
            finally:
                browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass
        shutil.rmtree(TMP, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["ok"])
    summary = {"total": len(RESULTS), "passed": passed, "failed": len(RESULTS) - passed, "results": RESULTS}
    (OUT / "k661_fixes.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK661 {passed}/{len(RESULTS)} PASS")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())