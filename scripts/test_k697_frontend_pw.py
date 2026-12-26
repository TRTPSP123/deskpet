# -*- coding: utf-8 -*-
"""K697 前端真浏览器验收（Playwright + Edge + 临时 uvicorn 后端 + 真 Hub 临时库）。

覆盖：工作区记忆结构化卡片（续跑/找回/已汇报标记、回复摘要、继续追问回填输入框）；
工作记忆 2.0 面板：列表/置顶/新增/敏感拦截/编辑/搜索+任务命中/简报/周回顾/体检/导出/删除。
状态接口用 mock，笔记 CRUD/简报/体检/导出走真实 FastAPI + 临时 Hub DB。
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k697-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
(TMP / "appdata").mkdir(parents=True, exist_ok=True)
shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
HUB_DB = TMP / "hub.sqlite3"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-workspaces" / "deskpet"),
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "WORKBENCH_HUB_TODAY": "2026-12-26",
    "DESKPET_ASSISTANT_TODAY": "2026-12-26",
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": s[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def _seed_task(hub, tid, *, prompt, status="done", day="2026-12-26", created_ms=None, updated_ms=None):
    now_ms = int(time.time() * 1000)
    created = created_ms if created_ms is not None else now_ms - 3600_000
    updated = updated_ms if updated_ms is not None else now_ms - 1800_000
    th = f"th_{tid}"
    hub.conn.execute(
        "INSERT OR REPLACE INTO tasks(id,platform,session_id,prompt,status,result,error,created_at,updated_at,"
        "thread_id,reported_at,resume_count,recovered,day_key,executor) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, "workbuddy", f"sid_{tid}", prompt, status, "周报草稿已写好", "", created, updated,
         th, 0, 0, 0, day, "mock"))
    hub.conn.execute(
        "INSERT OR REPLACE INTO task_cards(thread_id,platform,title,goal,summary,status,root_task_id,latest_task_id,"
        "session_id,day_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (th, "workbuddy", "写周报", prompt, "", status, tid, tid, f"sid_{tid}", day, created, updated))
    hub.conn.commit()


def main() -> int:
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    _cfg.data_dir.mkdir(parents=True, exist_ok=True)
    from app import settings_store
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.hub_db", str(HUB_DB))
    settings_store.set("assistant.workspace", str(TMP / "hub-workspaces" / "deskpet"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("k697_pw_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    hubm = importlib.util.module_from_spec(spec); spec.loader.exec_module(hubm)
    hub = hubm.Hub(HUB_DB)
    _seed_task(hub, "task_done", prompt="写周报")
    from app.assistant import work_memory
    work_memory.remember({"kind": "preference", "title": "周报模板偏好",
                          "content": "周报开头先写本周结论，再列风险和下周计划。", "tags": ["周报", "写作"],
                          "importance": 5, "pinned": True, "source": "user"})
    work_memory.remember({"kind": "constraint", "title": "周五前交周报",
                          "content": "每周五 16:00 前把周报发给组长。", "importance": 4, "source": "user"})
    work_memory.remember({"kind": "fact", "title": "客户 A 的时区",
                          "content": "客户 A 在柏林，会议按北京时间 16:00 后约。", "importance": 3, "source": "user"})
    work_memory.remember({"kind": "question", "title": "预算口径待确认",
                          "content": "Q4 预算是否含外包费用还没定。", "importance": 3, "source": "user"})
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
    base_state = {
        "enabled": True, "lead": "workbuddy", "lead_model": "GLM-4.6", "lead_effort": "",
        "available": {"ok": True}, "pending_approvals": [],
        "bubbles": [{"task_id": "task_active", "platform": "doubao", "title": "整理国内外新闻", "status": "running",
                     "status_label": "进行中", "created_at": now - 60000, "updated_at": now}],
        "tasks": [
            {"thread_id": "th_active", "task_id": "task_active", "platform": "doubao", "title": "整理国内外新闻",
             "status": "running", "created_at": now - 60000, "updated_at": now},
            {"thread_id": "th_done", "task_id": "task_done", "platform": "workbuddy", "title": "写周报",
             "status": "done", "created_at": now - 86400000, "updated_at": now - 3600000},
            {"thread_id": "th_long", "task_id": "task_long", "platform": "doubao", "title": "长期跟踪任务",
             "status": "running", "created_at": now - 3 * 86400000, "updated_at": now},
        ],
        "workspace_memory": [
            {"task_id": "task_done", "thread_id": "th_done", "day_word": "昨天", "nickname": "小布", "title": "写周报",
             "status": "done", "status_label": "已完成（中断后续跑完成）", "reported": False, "resume_count": 1,
             "recovered": 0, "flags": ["中断过", "续跑完成", "未汇报"], "artifacts_count": 1,
             "reply_summary": "周报草稿已写好，放在产物里", "created_at": now - 86400000, "updated_at": now - 3600000},
            {"task_id": "task_active", "thread_id": "th_active", "day_word": "今天", "nickname": "小豆",
             "title": "整理国内外新闻", "status": "running", "status_label": "进行中", "reported": False,
             "flags": ["已汇报"], "created_at": now - 60000, "updated_at": now},
        ],
        "work_status": {},
    }

    from playwright.sync_api import sync_playwright
    shot = OUT / "k697_frontend.png"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1180, "height": 980})
            ctx.grant_permissions(["clipboard-read", "clipboard-write"])
            ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.on("dialog", lambda d: d.accept())

            def fulfill(route, obj, status=200):
                route.fulfill(status=status, content_type="application/json", body=json.dumps(obj, ensure_ascii=False))

            def on_status(route):
                st = dict(base_state)
                try:
                    st["workspace_notes"] = work_memory.list_notes(limit=30).get("notes") or []
                    st["memory_stats"] = work_memory.stats()
                except Exception:
                    pass
                fulfill(route, st)

            def on_events(route):
                hello = {"type": "hello", **on_status_state(), "approvals": []}
                route.fulfill(status=200, content_type="text/event-stream",
                              body="data: " + json.dumps(hello, ensure_ascii=False) + "\n\n")

            def on_status_state():
                st = dict(base_state)
                try:
                    st["workspace_notes"] = work_memory.list_notes(limit=30).get("notes") or []
                    st["memory_stats"] = work_memory.stats()
                except Exception:
                    pass
                return st

            def on_artifacts(route):
                fulfill(route, {"ok": True, "artifacts": []})

            def on_msg(route):
                fulfill(route, {"ack": {"seq": 1}, "reply": {"seq": 2, "content": "ok", "source": "assistant_lead", "time": now}})

            pg.route("**/api/assistant/events*", on_events)
            pg.route("**/api/assistant/status*", on_status)
            pg.route("**/api/assistant/artifacts?*", on_artifacts)
            pg.route("**/api/message", on_msg)
            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(1200)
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
            pg.wait_for_timeout(1200)
            pg.click("#asstBarToggle")
            pg.wait_for_selector("#asstWorkMem:not([hidden])", timeout=8000)
            pg.wait_for_function("document.querySelectorAll('#wmNoteList .wm-note').length >= 4", timeout=8000)
            pg.wait_for_timeout(300)

            # 1) 工作记忆面板可见 + 统计 + 笔记列表结构
            wm_text = pg.inner_text("#asstWorkMem")
            note_cards = pg.locator("#wmNoteList .wm-note")
            first_text = note_cards.nth(0).inner_text()
            ck("K697-PW1 展开状态栏显示工作记忆面板与 4 条真实笔记",
               pg.locator("#asstWorkMem").is_visible() and note_cards.count() == 4
               and "工作记忆 2.0" in wm_text and "笔记 4" in wm_text and "置顶 1" in wm_text
               and "待确认 1" in wm_text,
               {"count": note_cards.count(), "stats": pg.inner_text("#wmStats"), "toast": pg.inner_text("#wmToast")})
            ck("K697-PW2 置顶笔记排第一且展示类型/来源/重要性/版本/标签",
               "pinned" in (note_cards.nth(0).get_attribute("class") or "")
               and "周报模板偏好" in first_text and "偏好" in first_text and "你要求记住" in first_text
               and "重要性 5/5" in first_text and "v1" in first_text and "#周报" in first_text
               and "已置顶" in first_text and "编辑" in first_text and "删除" in first_text,
               first_text[:500])

            # 2) 工作区记忆结构化卡片 + 继续追问
            folds = pg.locator("#asstFolds details.asst-fold")
            folds.nth(2).locator("summary").click()
            pg.wait_for_timeout(250)
            cards = pg.locator("#asstFolds .asst-mem-card")
            card_txt = cards.nth(0).inner_text() if cards.count() else ""
            ck("K697-PW3 工作区记忆折叠内是结构化任务卡（续跑/未汇报/产物/结果摘要）",
               cards.count() == 2 and "写周报" in card_txt and "小布" in card_txt and "昨天" in card_txt
               and "中断后续跑 1 次" in card_txt and "中断过" in card_txt and "续跑完成" in card_txt
               and "未汇报" in card_txt and "产物 1 个" in card_txt and "结果：周报草稿已写好" in card_txt
               and "继续追问" in card_txt,
               {"count": cards.count(), "card": card_txt[:600]})
            pg.locator("#asstFolds .asst-mem-followup").first.click()
            pg.wait_for_timeout(200)
            inp_val = pg.input_value("#input")
            ck("K697-PW4 点继续追问把任务标题回填输入框", inp_val == "关于《写周报》继续：", inp_val)
            pg.fill("#input", "")

            # 3) 新增工作笔记（决策 + 标签 + 置顶）
            pg.click("#wmAddBtn")
            pg.wait_for_selector("#wmForm:not([hidden])", timeout=3000)
            pg.select_option("#wmKind", "decision")
            pg.fill("#wmTitle", "发布节奏决定")
            pg.fill("#wmContent", "桌宠改动攒几天再批量发版，不逐次上传。")
            pg.fill("#wmTags", "发版,节奏")
            pg.select_option("#wmImp", "4")
            pg.check("#wmPinned")
            pg.click("#wmSaveBtn")
            pg.wait_for_function("document.querySelectorAll('#wmNoteList .wm-note').length >= 5", timeout=8000)
            pg.wait_for_timeout(350)
            list_txt = pg.inner_text("#wmNoteList")
            saved = work_memory.list_notes(query="发布节奏", limit=10).get("notes") or []
            ck("K697-PW5 表单新增工作笔记成功并落库（类型/标签/置顶/版本 v1）",
               "发布节奏决定" in list_txt and "决定" in list_txt and "#发版" in list_txt and "手动记录" in list_txt
               and any(n.get("title") == "发布节奏决定" and n.get("kind") == "decision" and n.get("pinned")
                       and n.get("importance") == 4 and n.get("tags") == ["发版", "节奏"] for n in saved)
               and "已保存工作笔记" in pg.inner_text("#wmToast"),
               {"toast": pg.inner_text("#wmToast"), "saved": saved[:1]})

            # 4) 敏感内容拦截：表单保留并报错，笔记数不变
            pg.click("#wmAddBtn")
            pg.wait_for_selector("#wmForm:not([hidden])", timeout=3000)
            pg.fill("#wmTitle", "一条不该存的东西")
            pg.fill("#wmContent", "我的密码是 abc12345，帮我记一下")
            pg.click("#wmSaveBtn")
            pg.wait_for_function("document.querySelector('#wmFormErr') && document.querySelector('#wmFormErr').textContent.trim().length > 0", timeout=6000)
            err_txt = pg.inner_text("#wmFormErr")
            n_after_sens = pg.locator("#wmNoteList .wm-note").count()
            ck("K697-PW6 敏感内容在前端可见报错且不落库",
               pg.locator("#wmForm").is_visible() and n_after_sens == 5
               and any(k in err_txt for k in ("密码", "密钥", "敏感", "不能存")),
               {"err": err_txt, "count": n_after_sens})
            pg.click("#wmCancelBtn")
            pg.wait_for_timeout(150)

            # 5) 编辑笔记（版本 v2）
            target = pg.locator("#wmNoteList .wm-note", has_text="发布节奏决定").first
            target.locator(".wm-edit").click()
            pg.wait_for_selector("#wmForm:not([hidden])", timeout=3000)
            cur = pg.input_value("#wmContent")
            pg.fill("#wmContent", cur + "（K697 编辑验收）")
            pg.click("#wmSaveBtn")
            pg.wait_for_function("document.querySelector('#wmNoteList') && document.querySelector('#wmNoteList').innerText.indexOf('K697 编辑验收') >= 0", timeout=8000)
            pg.wait_for_timeout(250)
            edited = pg.locator("#wmNoteList .wm-note", has_text="发布节奏决定").first.inner_text()
            ck("K697-PW7 编辑笔记生成 v2 且列表展示更新内容",
               "K697 编辑验收" in edited and "v2" in edited and any(
                   n.get("title") == "发布节奏决定" and n.get("version") == 2 and "K697 编辑验收" in n.get("content", "")
                   for n in (work_memory.list_notes(query="发布节奏", limit=10).get("notes") or [])),
               edited[:500])

            # 6) 置顶/取消置顶
            c2 = pg.locator("#wmNoteList .wm-note", has_text="周五前交周报").first
            c2.locator(".wm-pin").click()
            pg.wait_for_function("(() => { const c = Array.from(document.querySelectorAll('#wmNoteList .wm-note')).find(x => x.innerText.indexOf('周五前交周报') >= 0); return c && c.classList.contains('pinned'); })()", timeout=8000)
            pinned_db = any(n.get("title") == "周五前交周报" and n.get("pinned")
                            for n in (work_memory.list_notes(query="周五前交周报", limit=5).get("notes") or []))
            ck("K697-PW8 置顶按钮生效并写回数据库", pinned_db and "已置顶" in pg.inner_text("#wmNoteList .wm-note:has-text('周五前交周报')"),
               {"pinned_db": pinned_db})

            # 7) 统一搜索：笔记 + 任务命中
            pg.fill("#wmSearch", "周报")
            pg.press("#wmSearch", "Enter")
            pg.wait_for_function("document.querySelectorAll('#wmNoteList .wm-note').length === 2 && !document.querySelector('#wmTaskHits').hidden", timeout=8000)
            stxt = pg.inner_text("#wmNoteList")
            hits_txt = pg.inner_text("#wmTaskHits")
            ck("K697-PW9 统一搜索同时命中工作笔记与任务记忆",
               "周报模板偏好" in stxt and "周五前交周报" in stxt and "客户 A 的时区" not in stxt
               and "匹配的任务记忆" in hits_txt and "写周报" in hits_txt and "周报" in hits_txt,
               {"notes": stxt[:300], "hits": hits_txt[:300]})
            hits_txt2 = pg.inner_text("#wmTaskHits")
            ck("K697-PW9b 搜索结果里的任务记忆显示状态与汇报标记",
               "写周报" in hits_txt2 and ("已完成" in hits_txt2 or "完成" in hits_txt2)
               and any(k in hits_txt2 for k in ("已汇报", "没汇报", "未汇报")),
               hits_txt2[:300])

            # 8) 无结果提示 + 清空筛选
            pg.fill("#wmSearch", "绝对搜不到的词xyz")
            pg.press("#wmSearch", "Enter")
            pg.wait_for_function("document.querySelector('#wmNoteList') && document.querySelector('#wmNoteList').innerText.indexOf('没有匹配的工作笔记') >= 0", timeout=8000)
            empty_txt = pg.inner_text("#wmNoteList")
            pg.click("#wmClearBtn")
            pg.wait_for_function("document.querySelectorAll('#wmNoteList .wm-note').length === 5", timeout=8000)
            ck("K697-PW10 无结果给明确提示，清空筛选恢复全部笔记",
               "没有匹配的工作笔记" in empty_txt and pg.locator("#wmNoteList .wm-note").count() == 5,
               {"empty": empty_txt[:120], "count": pg.locator("#wmNoteList .wm-note").count()})

            # 9) 今日简报 / 周回顾 / 记忆体检 / 导出 + 复制
            pg.click("#wmBriefBtn")
            pg.wait_for_function("document.querySelector('#wmOut') && !document.querySelector('#wmOut').hidden && document.querySelector('#wmOutText').textContent.indexOf('正在生成') < 0", timeout=8000)
            brief_title = pg.inner_text("#wmOutTitle"); brief_txt = pg.inner_text("#wmOutText")
            ck("K697-PW11 今日工作简报在面板输出并带日期",
               "今日工作简报" in brief_title and "2026-12-26" in brief_title and len(brief_txt) > 30
               and ("简报" in brief_txt or "完成" in brief_txt or "任务" in brief_txt),
               {"title": brief_title, "head": brief_txt[:260]})
            pg.click("#wmReviewBtn")
            pg.wait_for_function("document.querySelector('#wmOutTitle').textContent.indexOf('回顾') >= 0 && document.querySelector('#wmOutText').textContent.indexOf('正在生成') < 0", timeout=8000)
            rev_title = pg.inner_text("#wmOutTitle"); rev_txt = pg.inner_text("#wmOutText")
            ck("K697-PW12 近 7 天工作回顾输出复盘结构",
               "近 7 天工作回顾" in rev_title and ("2026-12-20" in rev_title or "~" in rev_title)
               and ("工作记忆" in rev_txt or "失败" in rev_txt or "任务" in rev_txt),
               {"title": rev_title, "head": rev_txt[:260]})
            pg.click("#wmHealthBtn")
            pg.wait_for_function("document.querySelector('#wmOutTitle').textContent.indexOf('体检') >= 0 && document.querySelector('#wmOutText').textContent.indexOf('健康分') >= 0", timeout=8000)
            h_title = pg.inner_text("#wmOutTitle"); h_txt = pg.inner_text("#wmOutText")
            ck("K697-PW13 记忆体检输出健康分与只读说明",
               "工作记忆体检" in h_title and "/100" in h_title and "健康分：" in h_txt and "只读体检" in h_txt
               and "检查范围" in h_txt,
               {"title": h_title, "head": h_txt[:300]})
            pg.click("#wmExportBtn")
            pg.wait_for_function("document.querySelector('#wmOutTitle').textContent.indexOf('导出') >= 0 && document.querySelector('#wmOutText').textContent.indexOf('# 工作记忆导出') >= 0", timeout=8000)
            e_title = pg.inner_text("#wmOutTitle"); e_txt = pg.inner_text("#wmOutText")
            ck("K697-PW14 导出工作记忆 Markdown 并包含笔记正文",
               "工作记忆导出" in e_title and "工作记忆_2026-12-26.md" in e_title
               and "# 工作记忆导出 · 2026-12-26" in e_txt and "周报模板偏好" in e_txt and "发布节奏决定" in e_txt,
               {"title": e_title, "head": e_txt[:240]})
            pg.click("#wmOutCopy")
            pg.wait_for_timeout(350)
            toast_copy = pg.inner_text("#wmToast")
            ck("K697-PW15 输出区可一键复制并给出提示", "已复制" in toast_copy, toast_copy)

            # 10) 删除笔记：确认后从列表与数据库消失
            pg.locator("#wmNoteList .wm-note", has_text="客户 A 的时区").first.locator(".wm-del").click()
            pg.wait_for_function("document.querySelectorAll('#wmNoteList .wm-note').length === 4", timeout=8000)
            pg.wait_for_timeout(300)
            remain_txt = pg.inner_text("#wmNoteList")
            audit = work_memory.audit(limit=20).get("audit") or []
            ck("K697-PW16 删除笔记后列表消失且数据库不再返回、审计有 forget 记录",
               "客户 A 的时区" not in remain_txt and not (work_memory.list_notes(query="时区", limit=5).get("notes") or [])
               and any(a.get("action") == "forget" for a in audit),
               {"count": pg.locator("#wmNoteList .wm-note").count(), "audit_actions": [a.get("action") for a in audit]})

            pg.locator("#asstWorkMem").scroll_into_view_if_needed()
            pg.screenshot(path=str(shot), full_page=False)

            # 11) 面板顶部视觉证据（统计/工具条/搜索/笔记列表）
            pg.evaluate("""() => { const b = document.getElementById('asstWorkMem'); if (b) b.scrollTop = 0; const bar = document.getElementById('assistantBar'); if (bar) bar.scrollIntoView({block:'start'}); }""")
            pg.wait_for_timeout(200)
            shot_top = OUT / "k697_frontend_top.png"
            pg.screenshot(path=str(shot_top), full_page=False)
            ck("K697-PW17 前端全程无页面 JS 报错", not errs, errs)
            browser.close()
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass

    ok = sum(1 for r in RESULTS if r["ok"]); total = len(RESULTS)
    out_json = OUT / "k697_frontend_pw.json"
    out_json.write_text(json.dumps({"passed": ok, "total": total, "results": RESULTS, "screenshot": str(shot)},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK697 FRONTEND PW: {ok}/{total} passed", flush=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())