# -*- coding: utf-8 -*-
"""K694 前端真浏览器验收（Playwright + Edge + 临时 uvicorn 后端）。

覆盖：AI 工作台状态栏默认折叠/展开、任务折叠与删除、产物只显示进行中任务；
AI 设置里的总管接入向导（仅小布/小豆 + 未检测到/已检测到提示）；
存储位置可编辑并可迁移到新目录、重建 MCP 配置；自主探索 v2 记录卡渲染与反馈。
"""
from __future__ import annotations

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
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k694-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
(TMP / "appdata").mkdir(parents=True, exist_ok=True)
shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
OLD_CFG = TMP / "old-hub" / "workbench-hub.mcp.json"
OLD_DB = TMP / "old-hub" / "hub.sqlite3"
OLD_WS = TMP / "old-hub" / "hub-workspaces" / "deskpet"
NEW_WS = TMP / "D_drive_like" / "DeskPetData" / "hub-workspaces" / "deskpet"
OLD_CFG.parent.mkdir(parents=True, exist_ok=True)
OLD_WS.mkdir(parents=True, exist_ok=True)
OLD_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": "python", "args": [], "env": {
    "WORKBENCH_HUB_DB": str(OLD_DB), "WORKBENCH_HUB_WORKSPACE": str(OLD_WS)}}}}, ensure_ascii=False), encoding="utf-8")
(OLD_WS / "keep-me.txt").write_text("K694 migration keep-me", encoding="utf-8")

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(OLD_DB),
    "WORKBENCH_HUB_WORKSPACE": str(OLD_WS),
    "DESKPET_ASSISTANT_HUB_DB": str(OLD_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(OLD_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(OLD_WS),
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": s[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def main() -> int:
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    _cfg.data_dir.mkdir(parents=True, exist_ok=True)
    from app import settings_store
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.hub_config", str(OLD_CFG))
    settings_store.set("assistant.hub_db", str(OLD_DB))
    settings_store.set("assistant.workspace", str(OLD_WS))
    # 真实 Hub 数据库（用于迁移）
    import importlib.util
    spec = importlib.util.spec_from_file_location("k694_pw_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    hubm = importlib.util.module_from_spec(spec); spec.loader.exec_module(hubm)
    hub = hubm.Hub(OLD_DB)
    hub.dispatch_task("doubao", "历史迁移任务", "new", str(TMP / "task-ws"), [], "low")
    from app.main import app as fastapi_app
    import uvicorn
    port = _free_port()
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
    now = int(time.time() * 1000)
    state = {
        "enabled": True, "lead": "workbuddy", "lead_model": "GLM-4.6", "lead_effort": "",
        "available": {"ok": True}, "pending_approvals": [],
        "bubbles": [{"task_id": "task_active", "platform": "doubao", "title": "整理国内外新闻", "status": "running", "status_label": "进行中", "created_at": now - 60000, "updated_at": now}],
        "tasks": [
            {"thread_id": "th_active", "task_id": "task_active", "platform": "doubao", "title": "整理国内外新闻", "status": "running", "created_at": now - 60000, "updated_at": now},
            {"thread_id": "th_done", "task_id": "task_done", "platform": "doubao", "title": "写周报", "status": "done", "created_at": now - 86400000, "updated_at": now - 3600000},
            {"thread_id": "th_long", "task_id": "task_long", "platform": "doubao", "title": "长期跟踪任务", "status": "running", "created_at": now - 3 * 86400000, "updated_at": now},
        ],
        "workspace_memory": [
            {"task_id": "task_done", "thread_id": "th_done", "day_word": "昨天", "nickname": "小豆", "title": "写周报", "status_label": "完成", "reported": False, "created_at": now - 86400000},
            {"task_id": "task_active", "thread_id": "th_active", "day_word": "今天", "nickname": "小豆", "title": "整理国内外新闻", "status_label": "进行中", "reported": False, "created_at": now - 60000},
        ],
        "work_status": {},
    }
    artifacts = [
        {"id": "art_a", "task_id": "task_active", "platform": "doubao", "title": "active.md", "path": str(TMP / "active.md"), "exists": True, "size": 12, "created_at": now},
        {"id": "art_d", "task_id": "task_done", "platform": "doubao", "title": "done.md", "path": str(TMP / "done.md"), "exists": True, "size": 12, "created_at": now - 5000},
    ]
    deleted_bodies: list[dict] = []
    feedback_bodies: list[dict] = []
    overview = {
        "day": "2026-12-26", "enabled": True,
        "world": {"expression": "好奇", "text": "想弄明白长篇任务中断后怎么恢复", "energy": 0.72, "curiosity": 0.81, "social": 0.55, "micro_goal": None},
        "ticket": None, "lead": {"ready": False, "nickname": "小布"}, "counts": {}, "lead_chats": [], "lead_chat": None,
        "self_explore": {
            "enabled": True, "web_enabled": True, "daily_cap": 1, "auto_today": 1, "manual_today": 0,
            "interval_min": 180, "quiet_hours": [23, 7], "last_run_at": now - 1800000, "last_run_day": "2026-12-26",
            "cost_boundary": "每次最多 2 次搜索，带来源；只发通用查询词，不上传本机私密数据。",
            "today": [{
                "id": "ex1", "origin_label": "自动", "trigger_label": "挂心的问题", "topic": "长篇任务中断后如何恢复",
                "question": "子任务跨轮次中断后怎样避免丢结果？", "why": "昨天有任务卡在 running，它想找更稳的做法。",
                "online": True, "findings": "OpenAlex 返回了关于 agent memory 的论文。",
                "conclusion": "先落盘再汇报，并用心跳对账。", "suggestion": "把恢复流程写进工作区记忆。",
                "evidence": [{"title": "Paper A", "url": "https://example.org/a"}], "feedback": "", "open_question": "消费级热点覆盖仍弱",
            }],
        },
    }

    from playwright.sync_api import sync_playwright
    info: dict = {"url": url, "port": port}
    shot = OUT / "k694_frontend.png"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1180, "height": 900})
            ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def route_json(pattern, handler):
                pg.route(pattern, handler)

            def fulfill(route, obj, status=200):
                route.fulfill(status=status, content_type="application/json", body=json.dumps(obj, ensure_ascii=False))

            seen_status = []

            def on_status(route):
                seen_status.append(route.request.url)
                fulfill(route, state)

            def on_artifacts(route):
                fulfill(route, {"ok": True, "artifacts": artifacts})

            def on_delete(route):
                try:
                    body = route.request.post_data_json or {}
                except Exception:
                    body = {}
                deleted_bodies.append(body)
                tid = body.get("thread_id") or ""
                state["tasks"] = [r for r in state["tasks"] if (r.get("thread_id") or "") != tid and (r.get("task_id") or "") != (body.get("task_id") or "")]
                state["bubbles"] = [b for b in state["bubbles"] if (b.get("task_id") or "") not in (body.get("task_id") or "", body.get("thread_id") or "")]
                fulfill(route, {"ok": True})

            def on_setup(route):
                try:
                    body = route.request.post_data_json or {}
                except Exception:
                    body = {}
                lead = body.get("lead") or "workbuddy"
                if lead == "doubao":
                    fulfill(route, {"lead": "doubao", "lead_label": "小豆 · 豆包（ACP）", "enabled": False, "armed": False,
                                    "detected": True, "detection": {"detected": True, "state_label": "豆包 ACP CLI 已就绪", "cli_path": "C:\\fake\\doubao.cmd"},
                                    "prompt": "豆包接入指令：把这段粘贴给豆包", "missing": [], "login_state": "idle"})
                else:
                    fulfill(route, {"lead": "workbuddy", "lead_label": "小布 · WorkBuddy", "enabled": False, "armed": False,
                                    "detected": False, "detection": {"detected": False, "missing": ["未检测到 WorkBuddy CLI"], "install_guide": "先安装 WorkBuddy CLI 和 Node 后再回来复制指令"},
                                    "prompt": "WorkBuddy 接入指令：把这段粘贴给小布", "missing": ["未检测到 WorkBuddy CLI"], "login_state": "idle"})

            def on_overview(route):
                fulfill(route, overview)

            def on_feedback(route):
                try:
                    body = route.request.post_data_json or {}
                except Exception:
                    body = {}
                feedback_bodies.append(body)
                fulfill(route, {"ok": True})

            def on_msg(route):
                fulfill(route, {"ack": {"seq": 1}, "reply": {"seq": 2, "content": "ok", "source": "assistant_lead", "time": now}})

            def on_events(route):
                hello = {"type": "hello", **state, "approvals": []}
                route.fulfill(status=200, content_type="text/event-stream",
                              body="data: " + json.dumps(hello, ensure_ascii=False) + "\n\n")
            pg.route("**/api/assistant/events*", on_events)
            pg.route("**/api/assistant/status*", on_status)
            pg.route("**/api/assistant/artifacts?*", on_artifacts)
            pg.route("**/api/assistant/tasks/delete", on_delete)
            pg.route("**/api/assistant/setup/prepare", on_setup)
            pg.route("**/api/assistant/setup?*", on_setup)
            pg.route("**/api/autonomy/overview*", on_overview)
            pg.route("**/api/autonomy/explore/feedback", on_feedback)
            pg.route("**/api/message", on_msg)
            pg.on("dialog", lambda d: d.accept())

            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1200)
            # 关掉首次导览/形象引导遮罩（仅测试环境）
            for _ in range(8):
                clicked = False
                for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                    try:
                        loc = pg.locator(sel)
                        if loc.count() and loc.first.is_visible():
                            loc.first.click(timeout=1000); pg.wait_for_timeout(150); clicked = True
                    except Exception:
                        pass
                if not clicked:
                    break
            try:
                pg.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){var el=document.getElementById(id); if(el) el.classList.remove('on');}); document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); el.style.display='none'; }); }""")
            except Exception:
                pass
            pg.wait_for_timeout(500)
            pg.wait_for_selector("#assistantBar:not([hidden])", timeout=15000)
            pg.wait_for_timeout(1500)
            print("DEBUG status calls:", len(seen_status), seen_status[:3], flush=True)

            # 1) 状态栏默认折叠，只留第一行摘要
            bar_cls = pg.get_attribute("#assistantBar", "class") or ""
            body_hidden = pg.locator("#asstBarBody").is_hidden()
            aria0 = pg.get_attribute("#asstBarToggle", "aria-expanded")
            summary = pg.inner_text("#asstSummary")
            ck("K694-PW1 状态栏默认折叠且第一行显示总管正在干什么",
               "collapsed" in bar_cls and body_hidden and aria0 == "false" and "小布总管正让 小豆 进行中" in summary and "整理国内外新闻" in summary,
               {"cls": bar_cls, "body_hidden": body_hidden, "aria": aria0, "summary": summary})
            pg.click("#asstBarToggle")
            pg.wait_for_timeout(250)
            bar_cls2 = pg.get_attribute("#assistantBar", "class") or ""
            aria1 = pg.get_attribute("#asstBarToggle", "aria-expanded")
            body_vis = pg.locator("#asstBarBody").is_visible()
            ck("K694-PW2 点下拉展开可见任务/折叠区", "collapsed" not in bar_cls2 and body_vis and aria1 == "true",
               {"cls": bar_cls2, "aria": aria1, "visible": body_vis})

            # 2) 折叠区：已完成折叠保留、长期任务折叠、工作区记忆；展开后可点删除
            details = pg.locator("#asstFolds details.asst-fold")
            cnt = details.count()
            d0_open = details.nth(0).get_attribute("open")
            folds_txt = pg.inner_text("#asstFolds")
            ck("K694-PW3 已完成/长期任务/工作区记忆默认折叠",
               cnt >= 3 and d0_open is None and "已完成 / 已收尾的任务" in folds_txt and "长期任务" in folds_txt and "工作区记忆" in folds_txt and "（折叠保留）" in folds_txt,
               {"count": cnt, "open": d0_open, "text": folds_txt[:260]})
            details.nth(0).locator("summary").click()
            pg.wait_for_timeout(200)
            done_row = details.nth(0).locator(".asst-task-row").first
            ck("K694-PW4 展开已完成任务可见日期/员工/未汇报标记",
               done_row.is_visible() and "写周报" in done_row.inner_text() and "昨天" in done_row.inner_text() and "小豆" in done_row.inner_text() and "未汇报/待补报" in done_row.inner_text(),
               done_row.inner_text())
            # 产物只显示进行中任务
            art_txt = pg.inner_text("#asstArtifacts")
            ck("K694-PW5 产物区只显示进行中任务的文件，已完成任务文件不展示",
               "active.md" in art_txt and "done.md" not in art_txt and pg.locator("#asstArtifacts .asst-art-item").count() == 1,
               art_txt)
            # 删除已完成任务（真实点击 + 拦截端点）
            done_row.locator(".asst-task-del").click()
            pg.wait_for_timeout(500)
            ck("K694-PW6 点删除发出删除请求并移除任务",
               len(deleted_bodies) == 1 and deleted_bodies[0].get("thread_id") == "th_done" and "写周报" not in pg.inner_text("#asstFolds"),
               {"deleted": deleted_bodies, "folds": pg.inner_text("#asstFolds")[:160]})
            try:
                pg.screenshot(path=str(shot), full_page=False)
            except Exception:
                pass

            # 3) AI 工作台设置：向导只显示小布/小豆；未检测到/已检测到自动填指令
            pg.click("#asstCfgBtn")
            pg.wait_for_selector("#asstSetupWizard .asst-lead-chip", timeout=10000)
            pg.wait_for_timeout(700)
            wiz_txt = pg.inner_text("#asstSetupWizard")
            chips = pg.locator("#asstSetupWizard .asst-lead-chip")
            chip_labels = [chips.nth(i).inner_text() for i in range(chips.count())]
            ck("K694-PW7 总管接入向导只展示小布/小豆，不出现千问候选",
               chips.count() == 2 and "小布 · WorkBuddy" in wiz_txt and "小豆 · 豆包（ACP）" in wiz_txt and "小千" not in wiz_txt and "千问" not in wiz_txt,
               {"count": chips.count(), "labels": chip_labels})
            det_txt = pg.inner_text("#asstSetupDetect") if pg.locator("#asstSetupDetect").count() else ""
            prompt1 = pg.input_value("#asstSetupPrompt")
            ck("K694-PW8 未检测到 CLI 时显示未检测到和安装指引并填充指令",
               "未检测到" in det_txt and "安装" in det_txt and prompt1 == "WorkBuddy 接入指令：把这段粘贴给小布",
               {"det": det_txt[:180], "prompt": prompt1})
            pg.click('#asstSetupWizard [data-asst-lead="doubao"]')
            pg.wait_for_timeout(600)
            det2 = pg.inner_text("#asstSetupDetect") if pg.locator("#asstSetupDetect").count() else ""
            prompt2 = pg.input_value("#asstSetupPrompt")
            ck("K694-PW9 切到小豆后检测到本机 CLI 并自动填充对应指令",
               "已检测到" in det2 and "豆包接入脚本" not in det2 and "C:\\fake\\doubao.cmd" in det2 and prompt2 == "豆包接入指令：把这段粘贴给豆包",
               {"det": det2[:180], "prompt": prompt2})

            # 4) 存储位置可编辑 + 迁移保存真实生效
            pg.wait_for_selector("#asstStorageBox .asst-stor-row", timeout=10000)
            rows = pg.locator("#asstStorageBox .asst-stor-row")
            has_fields = all(pg.locator("#asstStor_" + k).count() == 1 for k in ("hub_config", "hub_db", "workspace", "hub_script"))
            stor_txt = pg.inner_text("#asstStorageBox")
            ck("K694-PW10 存储位置区列出 MCP 配置/账本/工作目录/脚本且可编辑",
               rows.count() == 4 and has_fields and "Hub MCP 配置文件" in stor_txt and "Hub 账本数据库" in stor_txt and "总管工作目录" in stor_txt and "保存并生效" in stor_txt,
               {"rows": rows.count(), "fields": has_fields, "text": stor_txt[:220]})
            pg.fill("#asstStor_workspace", str(NEW_WS))
            pg.click("#asstStorSave")
            pg.wait_for_selector("#asstStorMigrate", timeout=8000)
            mig_txt = pg.inner_text("#asstStorageBox")
            ck("K694-PW11 新目录为空且旧目录有数据时提示迁移选项，不静默丢数据",
               "把旧数据复制过去并保存" in mig_txt and "不迁移" in mig_txt and "keep-me" in mig_txt.lower() or "旧位置还有这些数据" in mig_txt,
               mig_txt[:260])
            pg.click("#asstStorMigrate")
            pg.wait_for_timeout(1500)
            notice = pg.inner_text("#asstStorageBox")
            new_ws_txt = pg.input_value("#asstStor_workspace")
            copied = (NEW_WS / "keep-me.txt").is_file() and (NEW_WS / "keep-me.txt").read_text(encoding="utf-8") == "K694 migration keep-me"
            new_db_exists = (NEW_WS.parent.parent / "hub-data" / "hub.sqlite3").is_file() or (NEW_WS.parent / "hub.sqlite3").is_file()
            ck("K694-PW12 点迁移后旧工作区数据复制到新目录并保存生效",
               copied and NEW_WS.is_dir() and new_ws_txt == str(NEW_WS),
               {"copied": copied, "ws_exists": NEW_WS.is_dir(), "input": new_ws_txt, "notice": notice[:220]})
            # 校验配置确实重建为新路径
            cfg_path_new = Path(pg.input_value("#asstStor_hub_config"))
            db_path_new = Path(pg.input_value("#asstStor_hub_db"))
            cfg_ok = False
            try:
                j = json.loads(cfg_path_new.read_text(encoding="utf-8"))
                envs = j.get("mcpServers", {}).get("workbench_hub", {}).get("env", {})
                cfg_ok = (Path(envs.get("WORKBENCH_HUB_WORKSPACE", "")).resolve() == NEW_WS.resolve()
                          and Path(envs.get("WORKBENCH_HUB_DB", "")).resolve() == db_path_new.resolve())
            except Exception as exc:
                envs = {"err": str(exc)}
            ws_root_new = NEW_WS.parent
            cfg_ok = False
            try:
                j = json.loads(cfg_path_new.read_text(encoding="utf-8"))
                envs = j.get("mcpServers", {}).get("workbench_hub", {}).get("env", {})
                cfg_ok = (Path(envs.get("WORKBENCH_HUB_WORKSPACE", "")).resolve() == ws_root_new.resolve()
                          and Path(envs.get("WORKBENCH_HUB_DB", "")).resolve() == db_path_new.resolve())
            except Exception as exc:
                envs = {"err": str(exc)}
            ck("K694-PW13 保存后 MCP 配置重建为新的 DB/工作区路径",
               cfg_ok,
               {"cfg": str(cfg_path_new), "want_ws_root": str(ws_root_new), "want_db": str(db_path_new),
                "env_ws": envs.get("WORKBENCH_HUB_WORKSPACE"), "env_db": envs.get("WORKBENCH_HUB_DB")})
            pg.click("#settingsClose")
            pg.wait_for_timeout(300)

            # 5) 自主探索 v2 记录卡渲染 + 反馈点击
            pg.click("#petStateBtn")
            pg.wait_for_selector("#pspExploreSec", timeout=10000)
            pg.wait_for_timeout(500)
            ex_txt = pg.inner_text("#pspExploreSec")
            ex_card = pg.locator(".psp-explore-run")
            ck("K694-PW14 自主探索区展示今日记录/选题原因/依据/来源/上次时间",
               ex_card.count() == 1 and "长篇任务中断后如何恢复" in ex_txt and "为什么挑这个" in ex_txt and "昨天有任务卡在 running" in ex_txt and "真实联网" in ex_txt and "Paper A" in ex_txt and "上次探索" in ex_txt and "自动1/1" in ex_txt,
               ex_txt[:320])
            pg.locator('.psp-explore-run [data-ex-fb="helpful"]').click()
            pg.wait_for_timeout(600)
            ck("K694-PW15 点探索反馈发出 feedback=helpful 请求",
               len(feedback_bodies) == 1 and feedback_bodies[0].get("run_id") == "ex1" and feedback_bodies[0].get("feedback") == "helpful",
               feedback_bodies)
            ck("K694-PW16 前端全程无页面 JS 报错", not errs, errs[:4])
            info.update({"deleted_bodies": deleted_bodies, "feedback_bodies": feedback_bodies, "page_errors": errs,
                         "screenshot": str(shot) if shot.exists() else ""})
            browser.close()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        ck("PW_RUN", False, f"{type(exc).__name__}: {exc}")
    finally:
        try: srv.should_exit = True
        except Exception: pass
        try: th.join(timeout=5)
        except Exception: pass
        try: shutil.rmtree(TMP, ignore_errors=True)
        except Exception: pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out = {"suite": "k694_frontend_pw", "passed": passed, "failed": len(failed), "total": len(RESULTS),
           "results": RESULTS, "info": info}
    (OUT / "k694_frontend_pw.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK694 FRONTEND PW: {passed}/{len(RESULTS)} passed, {len(failed)} failed", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())