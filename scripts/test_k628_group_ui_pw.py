# -*- coding: utf-8 -*-
"""K628 群聊页真浏览器回归（Playwright + msedge）：

U1 等 A 群回复时切去 B 群：回复回来不许把视图拽回 A，也不许写脏 B 的输入框/忙碌态
U2 A 群发送失败时已切去 B 群：不许把 A 的草稿塞进 B、不许恢复 A 的引用条；同群失败仍应恢复草稿
U3 外部删除当前群后点刷新：回到空态，不残留 404 群面板

运行：python -X utf8 scripts/test_k628_group_ui_pw.py
输出：eval/autonomy/k628_group_ui_pw.json
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k628ui-"))
DATA = TMP / "appdata" / "data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402

app_cfg.data_dir = DATA
app_cfg.db_path = DATA / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
WEB = TMP / "appdata" / "web"
shutil.copytree(ROOT / "web", WEB)

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:320] if detail != "" else ""), flush=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def http_json(url: str, method: str = "GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main() -> int:
    from unittest import mock
    from app import db, settings_store as s
    from app.core import characters as ch, group_chat as gc
    from app.llm import client as llm_client

    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-test-k628")
    db.get_root_conn()
    ch.ensure()
    ca = ch.create_character("阿左")
    cb = ch.create_character("阿右")
    ga = gc.create_group("群A", [ca["id"], cb["id"]])["id"]
    gb = gc.create_group("群B", [ca["id"], cb["id"]])["id"]
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        gc.user_send(gb, "B群先打个招呼", 0)
    gc._add_message(ga, "character", cb["id"], "阿右", "早呀")

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    import uvicorn
    from app.main import app as fastapi_app
    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(80):
        try:
            st, _h = http_json(base + "/api/health")
            if st == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("isolated server did not start")

    errs: list[str] = []
    browser = None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": 1180, "height": 820})
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(base + "/group.html", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector(".gitem[data-gid='" + ga + "']", timeout=15000)
            page.click(".gitem[data-gid='" + ga + "']")
            page.wait_for_function(f"document.getElementById('gTitle').textContent === '群A'", timeout=10000)
            # 包一层 fetch：只拦截发往 A 群的 POST /messages，支持延迟真实发送或注入 400 失败
            page.evaluate("""([gidA]) => {
              var orig = window.fetch.bind(window);
              window.__k628 = { delay: false, fail: false, failWait: 620, delayWait: 700, calls: 0 };
              window.fetch = function(u, o){
                var s = String(u || '');
                var m = o && o.method ? String(o.method).toUpperCase() : 'GET';
                if (m === 'POST' && s.indexOf('/api/groups/' + gidA + '/messages') >= 0) {
                  var cfg = window.__k628;
                  cfg.calls += 1;
                  if (cfg.fail) {
                    cfg.fail = false;
                    return new Promise(function(resolve){
                      setTimeout(function(){
                        resolve(new Response(JSON.stringify({detail:'模拟发送失败'}), {
                          status: 400, headers: {'Content-Type':'application/json'}
                        }));
                      }, cfg.failWait);
                    });
                  }
                  if (cfg.delay) {
                    cfg.delay = false;
                    return new Promise(function(resolve, reject){
                      setTimeout(function(){ orig(u, o).then(resolve, reject); }, cfg.delayWait);
                    });
                  }
                }
                return orig(u, o);
              };
            }""", [ga])

            # ---------- U1 等 A 群回复期间切去 B 群 ----------
            page.fill("#input", "A群延迟消息")
            page.evaluate("window.__k628.delay = true")
            page.click("#btnSend")
            page.click(".gitem[data-gid='" + gb + "']")
            page.wait_for_function("document.getElementById('gTitle').textContent === '群B'", timeout=8000)
            mid = page.evaluate("""() => ({
              title: document.getElementById('gTitle').textContent,
              typing: !!document.querySelector('.typing'),
              hint: document.getElementById('sendHint').textContent,
              input: document.getElementById('input').value,
              sendDisabled: document.getElementById('btnSend').disabled
            })""")
            page.wait_for_timeout(1200)
            after = page.evaluate("""() => ({
              title: document.getElementById('gTitle').textContent,
              typing: !!document.querySelector('.typing'),
              hint: document.getElementById('sendHint').textContent,
              input: document.getElementById('input').value,
              sendDisabled: document.getElementById('btnSend').disabled,
              inputDisabled: document.getElementById('input').disabled
            })""")
            _st, ga_detail = http_json(base + "/api/groups/" + ga)
            ga_conts = [m.get("content") for m in (ga_detail.get("group") or {}).get("messages") or []]
            ck("U1_switch_during_A_send_stays_on_B_and_clears_busy",
               mid["title"] == "群B" and mid["typing"] is False and mid["hint"] == ""
               and after["title"] == "群B" and after["typing"] is False and after["hint"] == ""
               and after["input"] == "" and after["sendDisabled"] is False and after["inputDisabled"] is False
               and "A群延迟消息" in ga_conts,
               {"mid": mid, "after": after, "ga_has_msg": "A群延迟消息" in ga_conts})
            # 切回 A 应能看到刚才落库的消息
            page.click(".gitem[data-gid='" + ga + "']")
            page.wait_for_function("document.getElementById('gTitle').textContent === '群A'", timeout=8000)
            # K646：忙碌状态按群隔离，A 群自己的回复还没回来前发送按钮应保持禁用，回来后再恢复
            page.wait_for_function("!document.getElementById('btnSend').disabled", timeout=8000)
            page.wait_for_timeout(200)
            ga_msgs = page.evaluate("() => document.getElementById('msgs').textContent")
            ck("U1b_back_to_A_shows_saved_message",
               "A群延迟消息" in ga_msgs and page.locator("#btnSend").is_enabled(),
               {"snippet": ga_msgs[-160:]})

            # ---------- U2 A 群失败时已切去 B 群：不能污染 B ----------
            page.fill("#input", "A群失败草稿")
            page.locator("#msgs .replybtn").first.click()
            page.wait_for_function("getComputedStyle(document.getElementById('replyBar')).display !== 'none'", timeout=3000)
            page.evaluate("window.__k628.fail = true")
            page.click("#btnSend")
            page.click(".gitem[data-gid='" + gb + "']")
            page.wait_for_function("document.getElementById('gTitle').textContent === '群B'", timeout=8000)
            page.wait_for_timeout(950)
            st2 = page.evaluate("""() => ({
              title: document.getElementById('gTitle').textContent,
              input: document.getElementById('input').value,
              replyDisplay: getComputedStyle(document.getElementById('replyBar')).display,
              sendDisabled: document.getElementById('btnSend').disabled,
              toast: document.getElementById('toast').textContent
            })""")
            # K646：A 群的失败只回填 A 群草稿，不往当前 B 群弹错误 toast
            ck("U2_failed_A_send_does_not_restore_draft_or_reply_into_B",
               st2["title"] == "群B" and st2["input"] == "" and st2["replyDisplay"] == "none"
               and st2["sendDisabled"] is False and "模拟发送失败" not in st2["toast"],
               st2)

            # ---------- U2b 同群失败：草稿和引用条仍应恢复 ----------
            page.click(".gitem[data-gid='" + ga + "']")
            page.wait_for_function("document.getElementById('gTitle').textContent === '群A'", timeout=8000)
            page.wait_for_timeout(300)
            page.fill("#input", "同群失败文本")
            page.locator("#msgs .replybtn").first.click()
            page.wait_for_function("getComputedStyle(document.getElementById('replyBar')).display !== 'none'", timeout=3000)
            page.evaluate("window.__k628.fail = true")
            page.click("#btnSend")
            page.wait_for_timeout(900)
            st3 = page.evaluate("""() => ({
              title: document.getElementById('gTitle').textContent,
              input: document.getElementById('input').value,
              replyDisplay: getComputedStyle(document.getElementById('replyBar')).display,
              sendDisabled: document.getElementById('btnSend').disabled,
              inputDisabled: document.getElementById('input').disabled
            })""")
            ck("U2b_same_group_failure_restores_draft_and_reply",
               st3["title"] == "群A" and st3["input"] == "同群失败文本"
               and st3["replyDisplay"] != "none" and st3["sendDisabled"] is False
               and st3["inputDisabled"] is False,
               st3)
            page.click("#btnCancelReply")

            # ---------- U3 外部删掉当前群后点刷新 ----------
            page.click(".gitem[data-gid='" + gb + "']")
            page.wait_for_function("document.getElementById('gTitle').textContent === '群B'", timeout=8000)
            http_json(base + "/api/groups/" + gb, method="DELETE")
            page.click("#btnRefresh")
            page.wait_for_function("getComputedStyle(document.getElementById('top')).display === 'none'", timeout=10000)
            st4 = page.evaluate("""() => ({
              top: getComputedStyle(document.getElementById('top')).display,
              empty: getComputedStyle(document.getElementById('empty')).display,
              names: Array.prototype.map.call(document.querySelectorAll('.gitem .gn'), function(x){return x.textContent;}),
            })""")
            ck("U3_refresh_after_current_group_deleted_returns_to_empty",
               st4["top"] == "none" and st4["empty"] != "none" and st4["names"] == ["群A"],
               st4)

            ck("U4_no_page_errors", len(errs) == 0, {"errors": errs[:8]})
            browser.close()
            browser = None
    except Exception as e:  # noqa: BLE001
        ck("U_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}")
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass
        shutil.rmtree(TMP, ignore_errors=True)

    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "k628_group_ui_pw.json"
    ok = sum(1 for r in RESULTS if r["ok"])
    out_path.write_text(json.dumps({
        "suite": "K628_group_ui_switch_guard",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": len(RESULTS), "all_ok": ok == len(RESULTS),
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{len(RESULTS)} -> {out_path}", flush=True)
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())