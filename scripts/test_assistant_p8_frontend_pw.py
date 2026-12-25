"""K314 前端点击级验收（Playwright + Edge headless）：窗口附件上传 / 消息带上附件 / 产物卡片打开位置与下载。

隔离环境：临时 APPDATA、临时桌宠 DB、临时 mock Hub DB、临时上传目录；/api/message 用 route 拦截，
不触发真实总管 CLI；上传与产物接口走真实本地 uvicorn。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p8pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
MCP_CFG = TMP / "workbench-hub.mcp.json"
UPLOADS = TMP / "uploads"
ART_DIR = TMP / "artifacts"
ART_DIR.mkdir(parents=True, exist_ok=True)
ART_FILE = ART_DIR / "report.md"
ART_FILE.write_text("# K314 前端产物测试\n", encoding="utf-8")

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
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
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:320] if detail != "" else ""), flush=True)


def _hub():
    spec = importlib.util.spec_from_file_location("p8_pw_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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

    hubm = _hub()
    hub = hubm.Hub(HUB_DB)
    t_low = hub.dispatch_task("workbuddy", "生成前端产物测试文件", "new", str(TMP / "task-ws"), [], "low")
    # 等 mock 任务完成（立即 done）
    conn = sqlite3.connect(str(HUB_DB), timeout=10)
    conn.execute("INSERT INTO artifacts(id, task_id, path, kind, title, created_at) VALUES(?,?,?,?,?,?)",
                 ("art_pw_1", t_low["task_id"], str(ART_FILE), "file", "report.md", int(time.time() * 1000)))
    # K694：产物区只展示“进行中任务”的文件，已完成任务的产物折叠在任务列表里；
    # 这里把测试任务置为进行中，继续覆盖产物卡片打开位置/下载。
    conn.execute("UPDATE tasks SET status='running', worker_pid=0, updated_at=? WHERE id=?",
                 (int(time.time() * 1000), t_low["task_id"]))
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
    shot_path = ROOT / "eval" / "assistant_hub" / f"k314_frontend_upload_artifacts_{args.tag}.png"
    info: dict = {"url": url, "port": port}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 620, "height": 1100}, accept_downloads=True)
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

            # 拦截 /api/message，避免真实总管 CLI；记录前端发上来的 JSON
            sent_bodies: list[dict] = []

            def handle_message(route):
                try:
                    body = route.request.post_data_json or {}
                except Exception:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                sent_bodies.append(body)
                now = int(time.time() * 1000)
                cid = str(body.get("client_msg_id") or "")
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ack": {"client_msg_id": cid, "seq": 1, "message_id": "m-user-1"},
                    "reply": {"seq": 2, "message_id": "m-asst-1", "content": "已收到附件，正在派给总管。",
                              "content_type": "text", "audio": "", "audio_ms": 0, "time": now,
                              "source": "assistant_lead", "emotion": "calm", "emotion_intensity": 0.0},
                }, ensure_ascii=False))

            pg.route("**/api/message", handle_message)

            # K694：产物区只展示“进行中任务”的文件；测试任务 dispatch 后为 done，
            # 这里用状态接口把它标成进行中，仍走真实 artifacts 接口和真实打开/下载。
            def handle_status(route):
                now_ms = int(time.time() * 1000)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "enabled": True, "lead": "workbuddy", "available": {"ok": True}, "pending_approvals": [],
                    "bubbles": [{"task_id": t_low["task_id"], "platform": "workbuddy", "title": "生成前端产物测试文件",
                                 "status": "running", "status_label": "进行中", "created_at": now_ms - 1000, "updated_at": now_ms}],
                    "tasks": [], "workspace_memory": [], "work_status": {},
                }, ensure_ascii=False))
            pg.route("**/api/assistant/status*", handle_status)
            open_calls: list[str] = []

            def handle_open(route):
                open_calls.append(route.request.url)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))

            pg.route("**/api/assistant/artifacts/*/open", handle_open)

            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1000)
            dismiss(pg)

            pg.wait_for_selector("#assistantBar:not([hidden])", timeout=15000)
            pg.wait_for_selector("#asstAttachBtn", state="attached", timeout=15000)
            # 620px 视口走紧凑布局：次要按钮收在「⋯」里，先展开再点回形针
            compact = not pg.locator("#asstAttachBtn").is_visible()
            if compact:
                pg.click("#moreBtn")
                pg.wait_for_timeout(250)
            ck("PW1_assistant_bar_and_attach_button_reachable",
               pg.locator("#asstAttachBtn").is_visible() and pg.locator("#assistantBar").is_visible(),
               {"compact_layout": compact})

            # 1) 产物卡片从 /api/assistant/artifacts 首屏加载（K694：状态栏默认折叠，先点开）
            if pg.locator("#asstBarBody").is_hidden():
                pg.click("#asstBarToggle")
                pg.wait_for_timeout(250)
            pg.wait_for_selector("#asstArtifacts:not([hidden]) .asst-art-item", timeout=15000)
            art_txt = pg.inner_text("#asstArtifacts")
            ck("PW2_recent_artifact_card_rendered",
               "进行中任务的产出文件（1）" in art_txt and "report.md" in art_txt and "WorkBuddy" in art_txt
               and pg.locator("#asstArtifacts .asst-art-item").count() == 1,
               art_txt.replace("\n", " | "))

            # 2) 点回形针 → 文件选择器 → 选文件 → 真实上传接口 → pending chip
            upload_src = TMP / "前端上传 测试.txt"
            upload_src.write_text("K314 前端上传正文", encoding="utf-8")
            with pg.expect_file_chooser(timeout=5000) as fc_info:
                pg.click("#asstAttachBtn")
            fc_info.value.set_files(str(upload_src))
            pg.wait_for_selector("#asstPending:not([hidden]) .asst-file-chip", timeout=15000)
            pend_txt = pg.inner_text("#asstPending")
            pending_files = list(UPLOADS.rglob("*"))
            uploaded_file = [f for f in pending_files if f.is_file()]
            ck("PW3_attach_button_uploads_to_managed_dir_and_shows_chip",
               "前端上传 测试.txt" in pend_txt and len(uploaded_file) == 1
               and uploaded_file[0].read_text(encoding="utf-8") == "K314 前端上传正文"
               and str(uploaded_file[0].resolve()).startswith(str(UPLOADS.resolve())),
               {"pending": pend_txt, "uploaded": [str(f) for f in uploaded_file]})

            # 3) 输入文字并发送：请求 JSON 带 attachments，窗口气泡带附件 chip，pending 清空
            pg.fill("#input", "请整理这份附件")
            pg.click("#sendBtn")
            deadline = time.time() + 10
            while time.time() < deadline and not sent_bodies:
                pg.wait_for_timeout(100)
            pg.wait_for_timeout(300)
            body0 = sent_bodies[0] if sent_bodies else {}
            atts0 = body0.get("attachments") or []
            msg_files = pg.locator("#messages .msg.user .msg-file")
            ck("PW4_send_message_payload_includes_attachments",
               len(sent_bodies) == 1 and body0.get("content") == "请整理这份附件"
               and len(atts0) == 1 and atts0[0].get("name") == upload_src.name
               and Path(atts0[0].get("path", "")).resolve() == uploaded_file[0].resolve()
               and int(atts0[0].get("size") or 0) == upload_src.stat().st_size,
               {"body": body0})
            ck("PW5_sent_bubble_shows_file_chip_and_pending_cleared",
               msg_files.count() >= 1 and "前端上传 测试.txt" in msg_files.first.inner_text()
               and pg.locator("#asstPending").is_hidden(),
               {"chips": msg_files.count(), "pending_hidden": pg.locator("#asstPending").is_hidden()})
            ck("PW6_assistant_reply_rendered",
               "已收到附件，正在派给总管。" in pg.inner_text("#messages"),
               pg.inner_text("#messages")[-160:].replace("\n", " | "))

            try:
                pg.screenshot(path=str(shot_path), full_page=False)
            except Exception as exc:  # noqa: BLE001
                print("screenshot failed", exc)

            # 4) 产物卡片「打开位置」调用鉴权后的 /open 接口
            item = pg.locator("#asstArtifacts .asst-art-item").first
            btns = item.locator(".asst-art-actions button")
            ck("PW7_artifact_item_has_two_action_buttons", btns.count() == 2,
               [btns.nth(i).inner_text() for i in range(btns.count())])
            item.locator(".asst-art-actions button").nth(0).click()
            deadline = time.time() + 6
            while time.time() < deadline and not open_calls:
                pg.wait_for_timeout(100)
            ck("PW8_artifact_open_button_calls_api", len(open_calls) == 1 and "/art_pw_1/open" in open_calls[0],
               open_calls)

            # 5) 产物卡片「下载」：fetch blob → 浏览器下载 report.md
            dl_ok = False
            dl_name = ""
            dl_bytes = b""
            try:
                with pg.expect_download(timeout=8000) as dl_info:
                    item.locator(".asst-art-actions button").nth(1).click()
                dl = dl_info.value
                dl_name = dl.suggested_filename
                dl_path = Path(TMP / "downloaded.bin")
                dl.save_as(str(dl_path))
                dl_bytes = dl_path.read_bytes()
                dl_ok = dl_name == "report.md" and dl_bytes == ART_FILE.read_bytes()
            except Exception as exc:  # noqa: BLE001
                dl_name = f"ERR:{type(exc).__name__}:{exc}"
            ck("PW9_artifact_download_button_saves_file", dl_ok,
               {"name": dl_name, "bytes": len(dl_bytes)})

            # 6) 刷新后产物卡片仍能恢复（来自 /api/assistant/artifacts）
            pg.reload(wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(900)
            dismiss(pg)
            if pg.locator("#asstBarBody").is_hidden():
                pg.click("#asstBarToggle")
                pg.wait_for_timeout(250)
            pg.wait_for_selector("#asstArtifacts:not([hidden]) .asst-art-item", timeout=15000)
            ck("PW10_artifact_card_restored_after_reload",
               pg.locator("#asstArtifacts .asst-art-item").count() == 1
               and "report.md" in pg.inner_text("#asstArtifacts"))

            # 7) 总管关闭时按钮隐藏（前后端状态联动，避免非总管模式误显示）
            # 这里只验证当前开启时可见、无 JS 报错；关闭分支由后端设置与 asstRender 静态逻辑覆盖。
            ck("PW11_no_page_js_errors", not errs, errs[:4])
            info.update({"page_errors": errs, "screenshot": str(shot_path) if shot_path.exists() else "",
                         "sent_bodies": sent_bodies, "open_calls": open_calls,
                         "download": {"name": dl_name, "bytes": len(dl_bytes)}})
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
    out_path = out_dir / f"p8_files_frontend_pw_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "playwright(msedge headless) + real uvicorn + mock Hub + intercepted /api/message",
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
    return 0 if (not failed and RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())