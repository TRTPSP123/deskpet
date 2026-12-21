# -*- coding: utf-8 -*-
"""K594 社交页前端加固验收（Playwright/msedge）：转义、刷新失败不误报、防重复提交、重置保留自动开关。

运行：python -X utf8 scripts/test_k594_social_ui_pw.py
输出：eval/autonomy/k594_social_ui_pw.json + eval/mini_k334/k594_social_hardened.png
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k594-ui-"))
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
    s.set("llm.api_key.ark", "sk-test-ui-k594")
    s.set("voice.autoplay", "0")
    s.set("proactive.quiet_respect", "0")

    from app.main import app as fastapi_app
    from app.core import social as so

    so.reset_social()
    so.set_auto_enabled(True)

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
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.on("dialog", lambda d: d.accept())

            # ---------- U1 旅行婉拒名单转义：注入的标签不生成 DOM ----------
            xss_name = '<img src=x onerror="window.__xss=1">'
            fake_summary = {
                "ok": True, "auto_enabled": True, "idle_minutes": 60,
                "tick_probability": 0.45, "last_action_at": 0,
                "characters": [], "relations": [], "events": [], "moments": [],
                "trips": [{
                    "id": "trip_xss", "destination": "公园", "theme": "散步",
                    "member_ids": ["default"], "member_names": ["小桌"],
                    "declined_ids": ["c_bad"], "declined_names": [xss_name],
                    "status": "ended", "story": "", "created_at": 1, "started_at": 1, "ends_at": 0, "meta": {},
                }],
            }
            page.route("**/api/social", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(fake_summary, ensure_ascii=False)))
            page.goto(base + "/social.html", wait_until="domcontentloaded")
            page.wait_for_selector("#tripList .trip", timeout=10000)
            page.wait_for_function("!document.getElementById('btnTick').disabled", timeout=10000)
            n_img = page.locator("#tripList img").count()
            meta_txt = page.locator("#tripList .trip .tmeta").inner_text()
            xss_val = page.evaluate("window.__xss === undefined ? null : window.__xss")
            ck("U1_declined_names_escaped_in_trip_list",
               n_img == 0 and xss_val is None and "<img" in meta_txt,
               {"n_img": n_img, "xss": xss_val, "text": meta_txt[:120]})
            page.unroute("**/api/social")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#charCards .charcard", timeout=10000)
            page.wait_for_function("!document.getElementById('btnTick').disabled", timeout=10000)
            page.wait_for_timeout(250)

            # ---------- U2 读取失败时刷新不误报「已刷新」，按钮恢复 ----------
            fail_handler = lambda route: route.fulfill(
                status=500, content_type="application/json", body=json.dumps({"detail": "模拟读取失败"}, ensure_ascii=False))
            page.route("**/api/social", fail_handler)
            page.click("#btnRefresh")
            page.wait_for_function("document.getElementById('toast').textContent.includes('模拟读取失败')", timeout=8000)
            page.wait_for_function("!document.getElementById('btnRefresh').disabled", timeout=8000)
            fail_toast = page.locator("#toast").inner_text()
            ck("U2_refresh_failure_no_false_success",
               "模拟读取失败" in fail_toast and "已刷新" not in fail_toast,
               {"toast": fail_toast,
                "disabled": {i: page.locator("#" + i).is_disabled() for i in ("btnTick", "btnRefresh", "btnClear", "btnReset")}})
            page.unroute("**/api/social", fail_handler)

            # ---------- U3 刷新成功才提示「已刷新」 ----------
            page.click("#btnRefresh")
            page.wait_for_function(
                "document.getElementById('toast').textContent.includes('已刷新')", timeout=8000)
            page.wait_for_function("!document.getElementById('btnRefresh').disabled", timeout=8000)
            ok_toast = page.locator("#toast").inner_text()
            ck("U3_refresh_success_toast",
               "已刷新" in ok_toast and not page.locator("#btnRefresh").is_disabled(),
               {"toast": ok_toast})

            # ---------- U4 清空/重置防重复提交：请求挂起时所有按钮禁用，再点不重复发 ----------
            busy_state = page.evaluate("""() => {
              window.confirm = () => true;
              window.__clearCalls = 0;
              const origFetch = window.fetch.bind(window);
              window.fetch = function(u, o){
                if (String(u).includes('/clear-events')) {
                  window.__clearCalls += 1;
                  return new Promise(function(){});
                }
                return origFetch(u, o);
              };
              document.getElementById('btnClear').click();
              const ids = ['btnTick','btnRefresh','btnClear','btnReset','autoToggle'];
              const first = {};
              ids.forEach(function(id){ first[id] = document.getElementById(id).disabled; });
              document.getElementById('btnClear').click();
              document.getElementById('btnReset').click();
              return {first: first, calls: window.__clearCalls};
            }""")
            ck("U4_clear_busy_disables_buttons_and_blocks_duplicate",
               all(busy_state["first"].values()) and busy_state["calls"] == 1,
               busy_state)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#charCards .charcard", timeout=10000)
            page.wait_for_function("!document.getElementById('btnTick').disabled", timeout=10000)

            # ---------- U5 自动开关暂停后重置，仍保持暂停 ----------
            page.locator("#autoToggle").click()
            page.wait_for_function(
                "document.getElementById('toast').textContent.includes('已暂停自动来往')", timeout=8000)
            page.wait_for_function("!document.getElementById('autoToggle').disabled", timeout=8000)
            before = get_json("/api/social")["auto_enabled"]
            page.click("#btnReset")
            page.wait_for_function(
                "document.getElementById('toast').textContent.includes('社交已重置')", timeout=10000)
            page.wait_for_function("!document.getElementById('btnReset').disabled", timeout=8000)
            after = get_json("/api/social")["auto_enabled"]
            checked_after = page.locator("#autoToggle").is_checked()
            ck("U5_reset_keeps_auto_paused_in_ui_and_api",
               before is False and after is False and checked_after is False,
               {"before": before, "after": after, "checked": checked_after})

            # 恢复自动开关开启，并截图
            page.locator("#autoToggle").click()
            page.wait_for_function(
                "document.getElementById('toast').textContent.includes('已开启')", timeout=8000)
            page.wait_for_function("!document.getElementById('autoToggle').disabled", timeout=8000)
            page.wait_for_timeout(300)
            shot_ok = False
            for _try in range(3):
                try:
                    page.screenshot(path=str(SHOT / "k594_social_hardened.png"))
                    shot_ok = True
                    break
                except Exception:
                    page.wait_for_timeout(600)
            ck("U6_auto_toggle_restored_on",
               get_json("/api/social")["auto_enabled"] is True and page.locator("#autoToggle").is_checked() and shot_ok,
               {"auto": get_json("/api/social")["auto_enabled"], "shot": shot_ok})

            ck("U7_no_page_errors", len(errs) == 0, {"errors": errs[:6]})
            browser.close()
    except Exception as e:  # noqa: BLE001
        import traceback
        ck("U_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1200:]}")
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass
        try:
            subprocess.run(["cmd", "/c", "rmdir", str(_WEB_LINK)], capture_output=True, text=True)
        except Exception:
            pass
        shutil_ok = True
        try:
            import shutil
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            shutil_ok = False

    ok = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "k594_social_ui_pw.json"
    out_path.write_text(json.dumps({
        "suite": "K594_social_hardening_ui",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": total, "all_ok": ok == total,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{total} -> {out_path}", flush=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())