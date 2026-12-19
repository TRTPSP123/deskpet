"""P4 前端点击级验收（Playwright + Edge headless）：总管遥测条 / 审批卡 / SSE 实时进度 / 刷新恢复。

隔离环境：临时 APPDATA/桌宠 DB/临时 mock Hub DB，不动生产库。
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
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
MCP_CFG = TMP / "workbench-hub.mcp.json"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
}.items():
    os.environ[_k] = _v
MCP_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": "python", "args": []}}}), encoding="utf-8")
# 让隔离 APPDATA 里的“外部热更新 web 目录”指向仓库 web/，避免 main.py 落到旧的 RES_DIR/web.pak
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
import subprocess as _sp
_sp.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")], check=True, capture_output=True, text=True)
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


def _hub():
    spec = importlib.util.spec_from_file_location("p4_pw_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hub_status(tid: str) -> str:
    conn = sqlite3.connect(str(HUB_DB), timeout=10)
    row = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    conn.close()
    return row[0] if row else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.timeout_s", "30")
    from app.main import app as fastapi_app
    from app.assistant import hub_bridge

    hubm = _hub()
    hub = hubm.Hub(HUB_DB)
    # 预置：1 个高风险待审批 + 1 个低风险已完成（让进度条开局就有内容）
    t_high = hub.dispatch_task("qoder_cn", "删除桌面旧缓存文件（前端点击验收）", "new", "", [], "high")
    t_low = hub.dispatch_task("qoder_cn", "整理下载目录清单（前端点击验收）", "new", "", [], "low")
    print("PRE", t_high["task_id"], t_high["status"], "|", t_low["task_id"], t_low["status"])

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
    shot_path = ROOT / "eval" / "assistant_hub" / f"frontend_pw_approval_{args.tag}.png"
    info: dict = {"url": url, "port": port}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=not args.headed)
            ctx = browser.new_context(viewport={"width": 620, "height": 1100})
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            def dismiss_overlays(page):
                for _ in range(6):
                    clicked = False
                    for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                        try:
                            loc = page.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(timeout=1200)
                                page.wait_for_timeout(250)
                                clicked = True
                        except Exception:
                            pass
                    if not clicked:
                        page.wait_for_timeout(200)
                        if page.locator(".ob-mask").count() == 0:
                            break
                try:
                    page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                        var el=document.getElementById(id); if(el) el.classList.remove('on');
                        document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
                except Exception:
                    pass

            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1200)
            dismiss_overlays(pg)

            # 1) 遥测条出现 & 文案正确
            pg.on("console", lambda m: print("CONSOLE", m.type, m.text[:200]) if m.type in ("error", "warning") else None)
            pg.on("response", lambda r: print("RESP", r.status, r.url.replace(f"http://127.0.0.1:{port}", "")) if "/api/assistant" in r.url else None)
            try:
                pg.wait_for_selector("#assistantBar:not([hidden])", timeout=15000)
            except Exception:
                print("DEBUG pageerrors=", errs[:5])
                print("DEBUG bar=", pg.evaluate("() => { var b=document.getElementById('assistantBar'); return b ? b.outerHTML.slice(0,400) : 'NO_BAR'; }"))
                print("DEBUG state=", pg.evaluate("() => ({hasTelemetry: typeof window.startAssistantTelemetry, title: document.title, body: document.body.innerText.slice(0,300)})"))
                pg.screenshot(path=str(shot_path))
                raise
            title = pg.inner_text("#asstTitle").strip()
            sub = pg.inner_text("#asstSub").strip()
            ck("P1_bar_visible_and_lead_online", title == "AI 工作台总管" and "WorkBuddy 总管在线" in sub, f"title={title!r} sub={sub!r}")

            # 2) 待审批卡片（来自 hello/status）内容
            card_sel = f'.asst-approval[data-task-id="{t_high["task_id"]}"]'
            pg.wait_for_selector(card_sel, timeout=15000)
            card_txt = pg.inner_text(card_sel)
            ck("P2_approval_card_rendered",
               "需要你确认" in card_txt and "Qoder CN" in card_txt and t_high["task_id"] in card_txt
               and "删除桌面旧缓存文件" in card_txt and "允许执行" in card_txt and "拒绝" in card_txt,
               card_txt.replace("\n", " | "))
            ck("P3_allow_deny_buttons_present",
               pg.locator(card_sel + " .ap-allow").count() == 1 and pg.locator(card_sel + " .ap-deny").count() == 1)

            # 3) 实时 SSE 进度：页面连上后再派一个低风险任务，应实时出现“已创建/任务完成”
            t_live = hub.dispatch_task("qoder_cn", "查一下明天天气（前端实时进度）", "new", "", [], "low")
            pg.wait_for_function(
                "(tid) => (document.getElementById('asstProgress').textContent || '').indexOf('任务完成：' + tid) >= 0",
                arg=t_live["task_id"], timeout=15000)
            prog0 = pg.inner_text("#asstProgress")
            ck("P4_live_sse_progress_low_task_done",
               ("任务完成：" + t_live["task_id"]) in prog0 and hub_status(t_live["task_id"]) == "done",
               prog0.replace("\n", " | "))

            try:
                pg.screenshot(path=str(shot_path), full_page=False)
            except Exception as exc:  # noqa: BLE001
                print("screenshot failed", exc)

            # 4) 点击「允许执行」→ 卡片消失 → 进度出现已允许 → Hub 任务完成 → 进度出现任务完成
            pg.click(card_sel + " .ap-allow")
            pg.wait_for_selector(card_sel, state="detached", timeout=10000)
            ck("P5_click_allow_card_removed", pg.locator(card_sel).count() == 0)
            pg.wait_for_function(
                "(tid) => (document.getElementById('asstProgress').textContent || '').indexOf('任务完成：' + tid) >= 0",
                arg=t_high["task_id"], timeout=15000)
            prog1 = pg.inner_text("#asstProgress")
            ck("P6_click_allow_runs_to_done",
               ("已允许执行：Qoder CN · " + t_high["task_id"]) in prog1 and ("任务完成：" + t_high["task_id"]) in prog1
               and hub_status(t_high["task_id"]) == "done",
               "status=" + hub_status(t_high["task_id"]) + " prog=" + prog1.replace("\n", " | "))

            # 5) 实时 SSE：新建高风险任务（不刷新页面）→ 卡片实时出现 → 点击「拒绝」
            t_rej = hub.dispatch_task("qoder_cn", "付款测试：给供应商转账（前端点击拒绝）", "new", "", [], "high")
            card2 = f'.asst-approval[data-task-id="{t_rej["task_id"]}"]'
            pg.wait_for_selector(card2, timeout=10000)
            ck("P7_live_sse_new_approval_card", "付款测试" in pg.inner_text(card2), pg.inner_text(card2).replace("\n", " | "))
            pg.click(card2 + " .ap-deny")
            pg.wait_for_selector(card2, state="detached", timeout=10000)
            pg.wait_for_function(
                "(tid) => (document.getElementById('asstProgress').textContent || '').indexOf('已拒绝执行：' + tid) >= 0",
                arg=t_rej["task_id"], timeout=10000)
            ck("P8_click_deny_cancels_task",
               hub_status(t_rej["task_id"]) == "cancelled"
               and ("已拒绝：Qoder CN · " + t_rej["task_id"]) in pg.inner_text("#asstProgress"),
               "status=" + hub_status(t_rej["task_id"]) + " prog=" + pg.inner_text("#asstProgress").replace("\n", " | "))

            # 6) 刷新页面：待审批卡从 hello/status 恢复（不依赖 SSE 历史重放）
            t_ref = hub.dispatch_task("workbuddy", "发布测试：刷新恢复待审批卡", "new", "", [], "high")
            card3 = f'.asst-approval[data-task-id="{t_ref["task_id"]}"]'
            pg.reload(wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1200)
            dismiss_overlays(pg)
            pg.wait_for_selector(card3, timeout=15000)
            ck("P9_reload_restores_pending_approval",
               "WorkBuddy" in pg.inner_text(card3) and "发布测试" in pg.inner_text(card3),
               pg.inner_text(card3).replace("\n", " | "))

            # 7) 刷新后进度条/审批卡仍能用：点击允许第三张卡并跑完
            pg.click(card3 + " .ap-allow")
            pg.wait_for_selector(card3, state="detached", timeout=10000)
            pg.wait_for_function(
                "(tid) => (document.getElementById('asstProgress').textContent || '').indexOf('任务完成：' + tid) >= 0",
                arg=t_ref["task_id"], timeout=15000)
            ck("P10_after_reload_approve_still_works", hub_status(t_ref["task_id"]) == "done",
               "status=" + hub_status(t_ref["task_id"]))

            ck("P11_no_page_js_errors", not errs, errs[:3])
            info.update({"page_errors": errs, "screenshot": str(shot_path) if shot_path.exists() else ""})
            browser.close()
    except Exception as exc:  # noqa: BLE001
        ck("PW_RUN", False, f"{type(exc).__name__}: {exc}")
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
    out_path = out_dir / f"frontend_pw_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "playwright(msedge headless) + real uvicorn + mock Hub",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "tasks": {"high_approved": t_high["task_id"], "low": t_low["task_id"], "rejected": t_rej["task_id"] if "t_rej" in locals() else "",
                  "reload_approved": t_ref["task_id"] if "t_ref" in locals() else ""},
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
            os.rmdir(str(_WEB_LINK))  # 只删 junction，不删目标 web/
    except Exception:
        pass
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if (not failed and RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())