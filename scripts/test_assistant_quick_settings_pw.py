"""K316 验收：主窗口顶栏「AI 工作台」按钮一键打开设置并直达 AI 工作台助理分组。

隔离环境：临时 APPDATA、临时桌宠 DB、真实本地 uvicorn + Playwright(msedge headless)。
覆盖：
Q1 桌面主窗顶栏出现 AI 工作台按钮（带标题/图标，位于设置按钮旁）；
Q2 点击后打开设置面板，自动滚动到 AI 工作台助理分组并高亮，分组处于展开状态；
Q3 设置搜索过滤中 / 分组被折叠时，点按钮会清空搜索并展开分组；
Q4 手机 390px 顶栏不横向溢出、桌宠名字仍可见，按钮可点；
Q5 无 JS 报错；并保存桌面打开后的截图。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-quick-settings-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")],
               check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:320] if detail != "" else ""), flush=True)


def dismiss(page) -> None:
    for _ in range(8):
        clicked = False
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
            try:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click(timeout=900)
                    page.wait_for_timeout(150)
                    clicked = True
            except Exception:
                pass
        if not clicked:
            page.wait_for_timeout(120)
            if page.locator(".ob-mask").count() == 0:
                break
    try:
        page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on');
            document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    settings_store.set("assistant.enabled", "0")
    from app.main import app as fastapi_app

    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.2); s.close(); break
        except OSError:
            time.sleep(0.1)
    url = f"http://127.0.0.1:{port}/"
    shot_path = ROOT / "eval" / "assistant_hub" / f"k316_asst_settings_entry_{args.tag}.png"
    info: dict = {"url": url, "port": port}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)

            # ---------- 桌面主窗 ----------
            ctx = browser.new_context(viewport={"width": 1280, "height": 860}, device_scale_factor=1)
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(900)
            dismiss(pg)

            btn_meta = pg.evaluate("""() => {
                const b = document.getElementById('asstCfgBtn');
                if (!b) return null;
                const r = b.getBoundingClientRect();
                const sb = document.getElementById('settingsBtn');
                const sr = sb ? sb.getBoundingClientRect() : null;
                return {visible: b.offsetParent !== null, title: b.title, aria: b.getAttribute('aria-label'),
                        hasSvg: !!b.querySelector('svg'), rect: {left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height)},
                        nextToSettings: !!(sr && Math.abs(r.top - sr.top) <= 2 && r.right <= sr.left + 8 && sr.left - r.right <= 24)};
            }""")
            info["button"] = btn_meta
            ck("Q1_topbar_ai_settings_button_present",
               bool(btn_meta and btn_meta["visible"] and btn_meta["hasSvg"]
                    and "AI 工作台" in (btn_meta["title"] or "") and "AI 工作台" in (btn_meta["aria"] or "")
                    and btn_meta["nextToSettings"]),
               btn_meta)

            pg.click("#asstCfgBtn")
            pg.wait_for_selector("#settingsPanel:not(.hidden)", timeout=5000)
            pg.wait_for_selector("#prefGroupAssistant", timeout=8000)
            pg.wait_for_timeout(800)
            q2 = pg.evaluate("""() => {
                const panel = document.getElementById('settingsPanel');
                const card = panel ? panel.querySelector('.settings-card') : null;
                const g = document.getElementById('prefGroupAssistant');
                if (!panel || !g) return null;
                const pr = (card || panel).getBoundingClientRect();
                const gr = g.getBoundingClientRect();
                const st = g.querySelector('.pref-group-title');
                const rows = g.querySelectorAll('.pref-row');
                const switchRow = g.querySelector('input[type="checkbox"]');
                return {
                    panelVisible: !panel.classList.contains('hidden'),
                    panelRect: {top: Math.round(pr.top), bottom: Math.round(pr.bottom)},
                    groupRect: {top: Math.round(gr.top), bottom: Math.round(gr.bottom), height: Math.round(gr.height)},
                    groupInView: gr.top >= pr.top - 2 && gr.top <= pr.bottom - 40 && gr.bottom > pr.top + 40,
                    flash: g.classList.contains('pref-focus-flash'),
                    folded: g.classList.contains('folded'),
                    title: st ? st.textContent.trim() : '',
                    rows: rows.length,
                    hasEnableSwitch: !!switchRow,
                    panelScrollTop: panel.scrollTop,
                    cardScrollTop: card ? Math.round(card.scrollTop) : -1,
                };
            }""")
            info["q2"] = q2
            ck("Q2_click_opens_settings_at_ai_group",
               bool(q2 and q2["panelVisible"] and q2["groupInView"] and q2["flash"]
                    and not q2["folded"] and "AI 工作台" in q2["title"] and q2["rows"] >= 10
                    and q2["hasEnableSwitch"] and q2["cardScrollTop"] > 0),
               q2)

            try:
                pg.screenshot(path=str(shot_path), full_page=False)
                info["screenshot"] = str(shot_path)
            except Exception as exc:  # noqa: BLE001
                info["screenshot_error"] = f"{type(exc).__name__}: {exc}"

            # ---------- 搜索过滤 + 折叠状态 ----------
            pg.evaluate("""() => {
                const s = document.getElementById('prefSearch');
                s.value = '声音'; s.dispatchEvent(new Event('input', {bubbles: true}));
                const g = document.getElementById('prefGroupAssistant');
                const t = g && g.querySelector('.pref-group-title');
                if (g && !g.classList.contains('folded') && t) t.click();
            }""")
            pg.wait_for_timeout(1500)
            before = pg.evaluate("""() => ({
                search: document.getElementById('prefSearch').value,
                folded: document.getElementById('prefGroupAssistant').classList.contains('folded'),
                hidden: document.getElementById('prefGroupAssistant').classList.contains('search-hidden')
            })""")
            pg.click("#settingsClose")
            pg.wait_for_timeout(300)
            pg.click("#asstCfgBtn")
            pg.wait_for_timeout(1500)
            after = pg.evaluate("""() => {
                const g = document.getElementById('prefGroupAssistant');
                const s = document.getElementById('prefSearch');
                const panel = document.getElementById('settingsPanel');
                const card = panel.querySelector('.settings-card');
                const pr = (card || panel).getBoundingClientRect();
                const gr = g.getBoundingClientRect();
                return {search: s.value, folded: g.classList.contains('folded'),
                        hidden: g.classList.contains('search-hidden'),
                        inView: gr.top >= pr.top - 2 && gr.top <= pr.bottom - 40,
                        flash: g.classList.contains('pref-focus-flash'),
                        cardScrollTop: card ? Math.round(card.scrollTop) : -1,
                        groupTop: Math.round(gr.top), cardTop: Math.round(pr.top)};
            }""")
            info["q3"] = {"before": before, "after": after}
            ck("Q3_click_clears_search_expands_and_scrolls",
               before["search"] == "声音" and before["folded"]
               and after["search"] == "" and not after["folded"] and not after["hidden"]
               and after["inView"] and after["flash"], info["q3"])
            ck("Q5_desktop_no_page_js_errors", not errs, errs[:4])
            ctx.close()

            # ---------- 手机 390 顶栏 ----------
            ctx2 = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                       is_mobile=True, has_touch=True)
            pm = ctx2.new_page()
            errs2: list[str] = []
            pm.on("pageerror", lambda e: errs2.append(str(e)))
            pm.goto(url, wait_until="domcontentloaded", timeout=30000)
            pm.wait_for_timeout(900)
            dismiss(pm)
            q4 = pm.evaluate("""() => {
                const vw = window.innerWidth;
                const b = document.getElementById('asstCfgBtn');
                const n = document.querySelector('.pet-name');
                const r = b ? b.getBoundingClientRect() : null;
                const nr = n ? n.getBoundingClientRect() : null;
                return {vw, docW: document.documentElement.scrollWidth,
                        btnVisible: !!(b && b.offsetParent !== null),
                        btnInView: !!(r && r.left >= -1 && r.right <= vw + 1),
                        nameWidth: nr ? Math.round(nr.width) : 0,
                        btnRect: r ? {left: Math.round(r.left), right: Math.round(r.right)} : null};
            }""")
            info["mobile_topbar"] = q4
            ck("Q4_mobile_390_topbar_fits_with_button",
               q4["docW"] <= 391 and q4["btnVisible"] and q4["btnInView"] and q4["nameWidth"] >= 28, q4)
            ck("Q5_mobile_no_page_js_errors", not errs2, errs2[:4])
            ctx2.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        ck("Q_RUN", False, f"{type(exc).__name__}: {exc}")
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass
        try:
            th.join(timeout=5)
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"k316_quick_settings_pw_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "playwright(msedge headless) desktop 1280x860 + mobile 390x844 + real uvicorn",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "results": RESULTS, "info": info,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed and RESULTS else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    if failed:
        for r in failed:
            print("FAILED:", r["name"], "|", r["detail"])
    try:
        if _WEB_LINK.exists():
            os.rmdir(str(_WEB_LINK))
    except Exception:
        pass
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())