# -*- coding: utf-8 -*-
"""K615 前端验收（Playwright/msedge）：主窗口 AI 开关按钮、创建角色只写改过的性格维度、
群聊页快速切群不串页、删群防重入。

运行：python -X utf8 scripts/test_k615_ui_pw.py
输出：eval/autonomy/k615_ui_pw.json + eval/mini_k334/k615_shell_ai_nav.png
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k615-ui-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")],
               check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []
SHOT = ROOT / "eval" / "mini_k334"


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def main() -> int:
    SHOT.mkdir(parents=True, exist_ok=True)
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.data_dir.mkdir(parents=True, exist_ok=True)
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    _cfg.llm_api_key = ""
    _cfg.llm_base_url = ""
    _cfg.llm_providers = {}
    from app import settings_store as s
    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-test-ui-k615")
    s.set("voice.autoplay", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("assistant.enabled", "0")

    from app.main import app as fastapi_app
    from app.core import characters as ch
    from app.core import group_chat as gc

    ch.ensure()
    ra = ch.create_character("阿左")
    rb = ch.create_character("阿右")
    g_a = gc.create_group("群A", [ra["id"], rb["id"]])
    g_b = gc.create_group("群B", [ra["id"], rb["id"]])
    g_del = gc.create_group("群删除", [ra["id"], rb["id"]])
    gid_a, gid_b, gid_del = g_a["id"], g_b["id"], g_del["id"]

    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(120):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=0.2); c.close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    errs: list[str] = []

    def get_json(path: str):
        with urlopen(base + path, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 860}, device_scale_factor=1)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errs.append("shell:" + str(e)))
            page.on("dialog", lambda d: d.accept())

            # ---------- U1 主窗口顶栏 AI 开/关按钮：初始关闭、可点、不溢出 ----------
            setup_mock = {"available": True, "login_ok": False}

            def setup_handler(route):
                body = {
                    "ok": True, "lead": "workbuddy", "lead_label": "小布 · WorkBuddy",
                    "enabled": False, "assistant_enabled": False,
                    "available": setup_mock["available"], "missing": [],
                    "login_ok": setup_mock["login_ok"], "login_state": "failed" if not setup_mock["login_ok"] else "ok",
                    "login_detail": "", "armed": False, "prompt": "mock 接入指令",
                }
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

            page.route("**/api/assistant/setup*", setup_handler)
            page.goto(base + "/shell.html", wait_until="domcontentloaded")
            try:
                if page.locator("#tourModal").is_visible():
                    page.click("#tourClose", timeout=2000)
            except Exception:
                pass
            try:
                page.frame_locator("#frame").locator("body").evaluate("""() => {
                    ['genderPick','stylePick','onboard'].forEach(function(id){
                      var el=document.getElementById(id); if(el) el.classList.remove('on'); });
                    document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }""")
            except Exception:
                pass
            page.wait_for_function("document.getElementById('navAIText') && document.getElementById('navAIText').textContent === 'AI 关'", timeout=15000)
            ai0 = page.evaluate("""() => { const b=document.getElementById('navAI');
              return {text:document.getElementById('navAIText').textContent, title:b.title, pressed:b.getAttribute('aria-pressed'),
                      cls:b.className, visible:!!(b.offsetWidth||b.offsetHeight),
                      overflow:document.documentElement.scrollWidth-window.innerWidth}; }""")
            ck("U1_nav_ai_button_visible_and_off",
               ai0["visible"] and ai0["text"] == "AI 关" and ai0["pressed"] == "false"
               and "已关闭" in ai0["title"] and ai0["overflow"] <= 1,
               ai0)

            # ---------- U2 关着点一下：未接入 → 打开 AI 工作台设置（接入向导），不假装已开 ----------
            page.click("#navAI")
            page.wait_for_function("document.getElementById('navAIText').textContent === '去接入'", timeout=8000)
            fr = page.frame_locator("#frame")
            fr.locator("#settingsPanel:not(.hidden)").wait_for(timeout=12000)
            opened = page.evaluate("""() => { const d=document.getElementById('frame').contentDocument;
              const p=d.getElementById('settingsPanel');
              const t=d.querySelector('#settingsPanel .settings-title');
              return {hidden:p.classList.contains('hidden'), title:t?t.textContent:'', mode:p.className}; }""")
            still_off = get_json("/api/pet/work-status").get("enabled")
            ck("U2_nav_ai_off_unready_opens_assistant_settings",
               (not opened["hidden"]) and opened["title"] == "AI 工作台设置" and "assistant-only" in opened["mode"]
               and still_off is False,
               {"opened": opened, "still_enabled": still_off})
            try:
                fr.locator("#settingsClose").evaluate("el => el.click()")
            except Exception:
                pass

            # ---------- U3 已接入时：点一下直接开启，再点一下关闭，API 同步 ----------
            setup_mock["login_ok"] = True
            page.click("#navAI")
            page.wait_for_function("document.getElementById('navAIText').textContent === 'AI 开'", timeout=10000)
            on_state = page.evaluate("""() => { const b=document.getElementById('navAI');
              return {text:document.getElementById('navAIText').textContent, pressed:b.getAttribute('aria-pressed'),
                      on:b.classList.contains('on'), title:b.title}; }""")
            on_api = get_json("/api/pet/work-status").get("enabled")
            shot_ok = False
            for _try in range(3):
                try:
                    page.screenshot(path=str(SHOT / "k615_shell_ai_nav.png"))
                    shot_ok = True
                    break
                except Exception:
                    page.wait_for_timeout(500)
            ck("U3_nav_ai_click_enables_and_syncs",
               on_state["text"] == "AI 开" and on_state["pressed"] == "true" and on_state["on"]
               and on_api is True and shot_ok,
               {"ui": on_state, "api_enabled": on_api, "shot": shot_ok})

            page.click("#navAI")
            page.wait_for_function("document.getElementById('navAIText').textContent === 'AI 关'", timeout=10000)
            off_state = page.evaluate("""() => { const b=document.getElementById('navAI');
              return {text:document.getElementById('navAIText').textContent, pressed:b.getAttribute('aria-pressed'),
                      on:b.classList.contains('on')}; }""")
            off_api = get_json("/api/pet/work-status").get("enabled")
            ck("U4_nav_ai_click_disables_and_syncs",
               off_state["text"] == "AI 关" and off_state["pressed"] == "false" and (not off_state["on"]) and off_api is False,
               {"ui": off_state, "api_enabled": off_api})

            # ---------- U5 创建角色：只填喜欢 + 拖一个滑块 → personality 只写这两项，不把五维冻成 0.5 ----------
            page.unroute("**/api/assistant/setup*")
            captured: list[dict] = []

            def char_post_handler(route):
                if route.request.method == "POST":
                    try:
                        captured.append(route.request.post_data_json or {})
                    except Exception:
                        captured.append({})
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"ok": True, "character": {"id": "c_fake", "name": "性格测试"}},
                                                  ensure_ascii=False))
                else:
                    route.continue_()

            page.route("**/api/characters", char_post_handler)
            page.evaluate("window.__openCharModal ? window.__openCharModal() : document.getElementById('charBtn').click()")
            page.wait_for_function("!document.getElementById('charCreate').disabled", timeout=12000)
            page.locator("#charMore summary").click()
            page.fill("#charName", "性格测试")
            page.fill("#cpLikes", "晒太阳")
            page.evaluate("""() => { const el=document.getElementById('cpExtra'); el.value='0.7';
              el.dispatchEvent(new Event('input', {bubbles:true})); }""")
            page.click("#charCreate")
            for _ in range(30):
                if captured:
                    break
                page.wait_for_timeout(100)
            pers = (captured[0] if captured else {}).get("personality")
            ck("U5_create_role_only_sends_touched_personality_dims",
               bool(captured) and pers == {"extraversion": 0.7, "likes": ["晒太阳"]},
               {"personality": pers, "body_keys": sorted((captured[0] if captured else {}).keys())})
            page.unroute("**/api/characters", char_post_handler)
            page.wait_for_timeout(400)

            # ---------- U6 群聊页：快速点 A→B，A 的慢响应不能把当前群盖回 A ----------
            gp = ctx.new_page()
            gp.on("pageerror", lambda e: errs.append("group:" + str(e)))
            gp.on("dialog", lambda d: d.accept())
            gp.add_init_script("""
              (function(){
                var orig = window.fetch.bind(window);
                window.fetch = function(u, o){
                  var s = String(u || '');
                  var m = o && o.method ? String(o.method).toUpperCase() : 'GET';
                  if (m === 'GET' && s.indexOf('/api/groups/GID_A') >= 0) {
                    return new Promise(function(resolve, reject){
                      setTimeout(function(){ orig(u, o).then(resolve, reject); }, 650);
                    });
                  }
                  return orig(u, o);
                };
              })();
            """.replace("GID_A", gid_a))
            gp.goto(base + "/group.html", wait_until="domcontentloaded")
            gp.wait_for_function("document.querySelectorAll('.gitem').length === 3", timeout=12000)
            gp.evaluate("""(ids) => {
              document.querySelector('.gitem[data-gid="' + ids[0] + '"]').click();
              setTimeout(function(){ document.querySelector('.gitem[data-gid="' + ids[1] + '"]').click(); }, 20);
            }""", [gid_a, gid_b])
            gp.wait_for_function("document.getElementById('gTitle').textContent === '群B'", timeout=8000)
            gp.wait_for_timeout(900)
            race = gp.evaluate("""() => ({title:document.getElementById('gTitle').textContent,
              activeSide:(document.querySelector('.gitem.on .gn')||{}).textContent||''})""")
            ck("U6_group_select_stale_response_ignored",
               race["title"] == "群B" and race["activeSide"] == "群B",
               race)

            # ---------- U7 群聊页：删群防重入，连点只发一次 DELETE，按钮立刻禁用 ----------
            gp.click('.gitem[data-gid="' + gid_del + '"]')
            gp.wait_for_function("document.getElementById('gTitle').textContent === '群删除'", timeout=8000)
            del_state = gp.evaluate("""() => {
              window.__delCalls = 0;
              var orig = window.fetch.bind(window);
              window.fetch = function(u, o){
                var s = String(u || '');
                var m = o && o.method ? String(o.method).toUpperCase() : 'GET';
                if (m === 'DELETE' && s.indexOf('/api/groups/') >= 0) {
                  window.__delCalls += 1;
                  return new Promise(function(resolve, reject){
                    setTimeout(function(){ orig(u, o).then(resolve, reject); }, 300);
                  });
                }
                return orig(u, o);
              };
              var btn = document.getElementById('btnDelGroup');
              btn.click();
              var afterFirst = btn.disabled;
              btn.click();
              return {calls: window.__delCalls, afterFirst: afterFirst};
            }""")
            gp.wait_for_timeout(700)
            del_after = gp.evaluate("""() => ({names:Array.prototype.map.call(document.querySelectorAll('.gitem .gn'), function(x){return x.textContent;}),
              curTitle:document.getElementById('gTitle').textContent, topDisplay:getComputedStyle(document.getElementById('top')).display})""")
            ck("U7_group_delete_double_click_guarded",
               del_state["afterFirst"] is True and del_state["calls"] == 1
               and "群删除" not in del_after["names"] and del_after["topDisplay"] == "none",
               {"during": del_state, "after": del_after})

            ck("U8_no_page_errors", len(errs) == 0, {"errors": errs[:8]})
            browser.close()
    except Exception as e:  # noqa: BLE001
        import traceback
        ck("U_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1400:]}")
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass
        try:
            subprocess.run(["cmd", "/c", "rmdir", str(_WEB_LINK)], capture_output=True, text=True)
        except Exception:
            pass
        try:
            import shutil
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass

    ok = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "k615_ui_pw.json"
    out_path.write_text(json.dumps({
        "suite": "K615_roles_group_polish_ui",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": total, "all_ok": ok == total,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{total} -> {out_path}", flush=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())