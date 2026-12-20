"""K315c 手机窄屏（390×844）前端布局验收：总管条/审批卡/产物卡/附件入口/输入栏不溢出。

隔离环境：临时 APPDATA、临时桌宠 DB、临时 mock Hub DB；/api/assistant/* 走真实本地 uvicorn，不触发 CLI。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-mobilepw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
MCP_CFG = TMP / "workbench-hub.mcp.json"
UPLOADS = TMP / "uploads"
ART_DIR = TMP / "artifacts"
ART_DIR.mkdir(parents=True, exist_ok=True)
ART_FILE = ART_DIR / "手机端报告.md"
ART_FILE.write_text("# K315c 手机端布局测试\n", encoding="utf-8")

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_BOARD_DIR": str(TMP / "boards"),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
    "DESKPET_ASSISTANT_UPLOAD_DIR": str(UPLOADS),
}.items():
    os.environ[_k] = _v
MCP_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": "python", "args": []}}}), encoding="utf-8")
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")],
               check=True, capture_output=True, text=True)
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:320] if detail != "" else ""), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.timeout_s", "30")
    from app.main import app as fastapi_app

    spec = importlib.util.spec_from_file_location("k315c_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    hubm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hubm)
    hub = hubm.Hub(HUB_DB)
    t_low = hub.dispatch_task("workbuddy", "生成手机端布局测试产物", "new", str(TMP / "task-ws"), [], "low")
    t_high = hub.dispatch_task("qoder_cn", "高风险测试：删除测试目录里的临时文件", "new", str(TMP / "task-ws2"), [], "high")
    conn = sqlite3.connect(str(HUB_DB), timeout=10)
    conn.execute("INSERT OR REPLACE INTO artifacts(id, task_id, path, kind, title, created_at) VALUES(?,?,?,?,?,?)",
                 ("art_mob_1", t_low["task_id"], str(ART_FILE), "file", "手机端报告.md", int(time.time() * 1000)))
    conn.commit()
    conn.close()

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
    shot_path = ROOT / "eval" / "assistant_hub" / f"k315c_mobile_390_{args.tag}.png"
    info: dict = {"url": url, "port": port, "viewport": {"width": 390, "height": 844},
                  "low_task": t_low["task_id"], "high_task": t_high["task_id"]}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                      is_mobile=True, has_touch=True)
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def dismiss(page):
                for _ in range(6):
                    clicked = False
                    for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                        try:
                            loc = page.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(timeout=1200)
                                page.wait_for_timeout(200)
                                clicked = True
                        except Exception:
                            pass
                    if not clicked:
                        page.wait_for_timeout(150)
                        if page.locator(".ob-mask").count() == 0:
                            break
                try:
                    page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                        var el=document.getElementById(id); if(el) el.classList.remove('on');
                        document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
                except Exception:
                    pass

            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1000)
            dismiss(pg)
            pg.wait_for_selector("#assistantBar:not([hidden])", timeout=15000)
            pg.wait_for_selector("#asstApprovals .asst-approval", timeout=15000)
            pg.wait_for_selector("#asstArtifacts:not([hidden]) .asst-art-item", timeout=15000)
            pg.wait_for_timeout(400)

            metrics = pg.evaluate("""() => {
                const vw = window.innerWidth;
                const rect = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
                    return {left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width),
                            top: Math.round(r.top), bottom: Math.round(r.bottom)}; };
                const bar = document.getElementById('assistantBar');
                const approval = document.querySelector('#asstApprovals .asst-approval');
                const apBtns = Array.from(document.querySelectorAll('#asstApprovals .ap-actions button'));
                const art = document.querySelector('#asstArtifacts .asst-art-item');
                const artBtns = Array.from(document.querySelectorAll('#asstArtifacts .asst-art-actions button, #asstArtifacts .asst-art-actions a'));
                const inputbar = document.querySelector('.inputbar');
                const moreBtn = document.getElementById('moreBtn');
                const attachBtn = document.getElementById('asstAttachBtn');
                const inView = (r) => r && r.left >= -1 && r.right <= vw + 1 && r.width > 0;
                return {
                    vw,
                    docScrollWidth: document.documentElement.scrollWidth,
                    bodyScrollWidth: document.body.scrollWidth,
                    bar: rect(bar), barOverflow: bar ? bar.scrollWidth - bar.clientWidth : -1,
                    approval: rect(approval), approvalOverflow: approval ? approval.scrollWidth - approval.clientWidth : -1,
                    approvalButtonsInView: apBtns.length === 2 && apBtns.every(b => inView(rect(b))),
                    apBtnRects: apBtns.map(b => rect(b)),
                    artifact: rect(art),
                    artifactOverflow: art ? art.scrollWidth - art.clientWidth : -1,
                    artBtnRects: artBtns.map(b => rect(b)),
                    artButtonsInView: artBtns.length >= 2 && artBtns.every(b => inView(rect(b))),
                    inputbar: rect(inputbar),
                    inputbarOverflow: inputbar ? inputbar.scrollWidth - inputbar.clientWidth : -1,
                    input: rect(document.getElementById('input')),
                    inputInView: inView(rect(inputbar)),
                    moreBtnVisible: !!(moreBtn && moreBtn.offsetParent !== null),
                    attachVisibleNow: !!(attachBtn && attachBtn.offsetParent !== null),
                };
            }""")
            info["metrics"] = metrics
            ck("M1_no_horizontal_overflow", metrics["docScrollWidth"] <= 391 and metrics["barOverflow"] <= 1,
               {"doc": metrics["docScrollWidth"], "barOverflow": metrics["barOverflow"], "bar": metrics["bar"]})
            ck("M2_approval_card_and_buttons_fit_390",
               metrics["approval"] and metrics["approval"]["left"] >= 0
               and metrics["approval"]["right"] <= 391 and metrics["approvalOverflow"] <= 1
               and metrics["approvalButtonsInView"],
               {"approval": metrics["approval"], "overflow": metrics["approvalOverflow"],
                "buttons": metrics["apBtnRects"]})
            ck("M3_artifact_card_and_actions_fit_390",
               metrics["artifact"] and metrics["artifact"]["left"] >= 0
               and metrics["artifact"]["right"] <= 391 and metrics["artifactOverflow"] <= 1
               and metrics["artButtonsInView"],
               {"artifact": metrics["artifact"], "overflow": metrics["artifactOverflow"],
                "buttons": metrics["artBtnRects"]})
            ck("M4_inputbar_fits_390",
               metrics["inputInView"] and metrics["inputbarOverflow"] <= 1
               and metrics["input"] and metrics["input"]["width"] >= 140,
               {"inputbar": metrics["inputbar"], "inputbarOverflow": metrics["inputbarOverflow"],
                "input": metrics["input"]})

            try:
                pg.screenshot(path=str(shot_path), full_page=False)
                info["screenshot"] = str(shot_path)
            except Exception as exc:  # noqa: BLE001
                info["screenshot_error"] = f"{type(exc).__name__}: {exc}"

            compact = not metrics["attachVisibleNow"]
            menu_metrics = None
            attach_reachable = False
            if compact:
                try:
                    pg.click("#moreBtn")
                    pg.wait_for_timeout(300)
                    menu_metrics = pg.evaluate("""() => {
                        const vw = window.innerWidth;
                        const b = document.getElementById('asstAttachBtn');
                        const menu = b ? b.closest('.moremenu, .more-menu, .input-more-menu') : null;
                        const r = b ? b.getBoundingClientRect() : null;
                        const mr = menu ? menu.getBoundingClientRect() : null;
                        return {attachVisible: !!(b && b.offsetParent !== null),
                                rect: r ? {left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom)} : null,
                                menuRect: mr ? {left: Math.round(mr.left), right: Math.round(mr.right), top: Math.round(mr.top), bottom: Math.round(mr.bottom)} : null,
                                vw, vh: window.innerHeight};
                    }""")
                    attach_reachable = bool(menu_metrics["attachVisible"] and menu_metrics["rect"]
                                            and menu_metrics["rect"]["left"] >= -1
                                            and menu_metrics["rect"]["right"] <= 391)
                except Exception as exc:  # noqa: BLE001
                    menu_metrics = {"error": f"{type(exc).__name__}: {exc}"}
            else:
                attach_reachable = True
            info["more_menu"] = menu_metrics
            ck("M5_attach_entry_reachable_on_mobile", attach_reachable,
               {"compact": compact, "menu": menu_metrics})
            ck("M6_no_page_js_errors", not errs, errs[:4])
            browser.close()
    except Exception as exc:  # noqa: BLE001
        ck("M_RUN", False, f"{type(exc).__name__}: {exc}")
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
    out_path = out_dir / f"p9_mobile_pw_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "playwright(msedge headless) 390x844 + real uvicorn + mock Hub",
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
        hub.conn.close()
    except Exception:
        pass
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