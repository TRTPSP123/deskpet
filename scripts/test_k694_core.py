# -*- coding: utf-8 -*-
"""K694 专项单测：新闻口语/按需文档、存储路径、向导探测、总管切换、书库、自主探索、媒体意图/发现。
运行：python -X utf8 scripts/test_k694_core.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k694-core-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ.pop("DESKPET_LLM_API_KEY", None)
for _k in ("DESKPET_ASSISTANT_HUB_DB", "DESKPET_ASSISTANT_HUB_CONFIG", "DESKPET_ASSISTANT_WORKSPACE",
           "DESKPET_ASSISTANT_HUB_SCRIPT", "WORKBENCH_HUB_DB", "WORKBENCH_HUB_WORKSPACE"):
    os.environ.pop(_k, None)
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402

app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
app_cfg.llm_provider = "mock"
app_cfg.llm_active = ""

from app import db, settings_store  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:220] if detail != "" else ""), flush=True)


def test_news():
    from app.core import daily_paper as dp
    with mock.patch.object(dp, "_report_addr", return_value="报告老板"):
        _t1, txt, _meta = dp._morning_content("2026-12-26", {"items": [], "sources": []})
    ck("早报口语稿称呼开头", txt.startswith("报告老板") and ("口头" in txt or "汇报" in txt), txt[:100])
    ck("早报口语稿无 Markdown 列表/编号", "- " not in txt and "1." not in txt and "**" not in txt)
    with mock.patch.object(dp, "_report_addr", return_value="报告王总"):
        _t2, txt2, _m2 = dp._evening_content("2026-12-26", {"items": []})
    ck("晚报口语稿称呼开头", txt2.startswith("报告王总"), txt2[:80])
    # 模型输出不以称呼开头时自动补；提示词要求秘书口吻
    seen = {}

    def fake_writer(kind, title, draft):
        seen["args"] = (kind, title)
        return "今天有几条重要新闻想跟您汇报一下，我先挑两件最要紧的跟您说说，其余的简单带过。"
    out = dp._llm_polish("morning", "早报", "草稿", llm_writer=fake_writer, address="报告老板")
    ck("模型润色：输出不以称呼开头时自动补称呼", "报告老板" in out and out.startswith("报告老板"), out[:60])
    cap = {}

    class FakeClient:
        @staticmethod
        def has_llm():
            return True

        @staticmethod
        def chat(messages, max_tokens=900):
            cap["prompt"] = messages[-1]["content"]
            return "今天有几条重要新闻想跟您汇报一下，我先挑两件最要紧的跟您说说，其余的简单带过。"
    with mock.patch("app.llm.client.has_llm", return_value=True), mock.patch("app.llm.client.chat", side_effect=FakeClient.chat):
        out2 = dp._llm_polish("morning", "早报", "草稿", llm_writer=None, address="报告老板")
    ck("模型润色提示词要求秘书口吻且自动补称呼", out2.startswith("报告老板") and "秘书" in cap.get("prompt", "") and "不要用" in cap.get("prompt", ""), out2[:60])
    # 按需文档：只有明确要文档时才调用派活；成功取回
    fake_task = {"id": "task_doc1", "status": "done", "reply_text": "已生成早报.md"}
    arts = [{"path": "D:\\x\\早报.md", "title": "早报.md"}]
    with mock.patch("app.assistant.hub_bridge.dispatch_document_task", return_value={"ok": True, "task_id": "task_doc1", "platform": "doubao"}) as md, \
            mock.patch("app.assistant.hub_bridge.task_by_id", return_value=fake_task), \
            mock.patch("app.assistant.hub_bridge.list_task_artifacts", return_value=arts):
        r = dp.request_document({"title": "早报_2026-12-26", "content": "报告老板……", "day": "2026-12-26", "kind": "morning"}, platform="doubao", timeout_s=1)
    ck("按需文档：派给指定工作台并取回产物", r.get("ok") and r.get("platform") == "doubao" and r.get("task_id") == "task_doc1" and r.get("artifacts") and md.called, r)
    with mock.patch("app.assistant.hub_bridge.dispatch_document_task", return_value={"ok": False, "error": "no_available_workbench"}):
        r2 = dp.request_document({"title": "晚报_2026-12-26", "content": "x", "day": "2026-12-26", "kind": "evening"}, platform="", timeout_s=1)
    ck("按需文档：工作台不可用如实回退本地并标明不是工作台生成", r2.get("platform") == "local" and r2.get("status") == "local_fallback" and Path(r2.get("local_path", "")).is_file() and "不是工作台生成" in (r2.get("note") or ""), r2)
    # 早报指令：普通只要口语，不要文档
    from app.core import butler_commands as bc, pc_control
    mock_paper = {"ok": True, "title": "早报_2026-12-26", "text": "报告老板，今天口头汇报一下。", "content": "报告老板，今天口头汇报一下。", "kind": "morning", "day": "2026-12-26", "source": "local"}
    with mock.patch.object(bc.daily_paper, "get_paper", return_value=None), \
            mock.patch.object(bc.daily_paper, "generate_paper", return_value=mock_paper), \
            mock.patch.object(bc.daily_paper, "collect_news", return_value={"items": []}), \
            mock.patch.object(bc.daily_paper, "request_document") as rd:
        rr = bc.handle("来份今天的早报")
    ck("普通早报只口语汇报不生成文档", rr and rr.get("action") == "paper_morning" and not rd.called and "报告老板" in rr.get("reply", ""), rr)
    with mock.patch.object(bc.daily_paper, "get_paper", return_value=mock_paper), \
            mock.patch.object(bc.daily_paper, "request_document", return_value={"ok": True, "platform": "doubao", "task_id": "task_doc1", "artifacts": [{"path": "D:\\x\\早报.md"}]}) as rd2:
        rr2 = bc.handle("把今天的早报整理成文档，让小豆做")
    ck("明确要文档才派小豆生成并取回", rr2 and rr2.get("action") == "paper_morning_doc" and rd2.called and "早报.md" in rr2.get("reply", ""), rr2)


def test_storage():
    from app.assistant import storage, lead, hub_bridge
    from app.assistant import setup_wizard as sw
    store = settings_store
    old_config = TMP / "old" / "mcp.json"
    old_db = TMP / "old" / "hub.sqlite3"
    old_ws = TMP / "old" / "hub-workspaces" / "deskpet"
    old_ws.mkdir(parents=True, exist_ok=True)
    old_config.parent.mkdir(parents=True, exist_ok=True)
    old_config.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": "python", "args": [], "env": {}}}}), encoding="utf-8")
    c = sqlite3.connect(str(old_db)); c.execute("CREATE TABLE t(x)"); c.execute("INSERT INTO t VALUES(1)"); c.commit(); c.close()
    (old_ws / "old_task.txt").write_text("old data", encoding="utf-8")
    for k, v in {"assistant.hub_config": str(old_config), "assistant.hub_db": str(old_db),
                 "assistant.workspace": str(old_ws), "assistant.hub_script": ""}.items():
        store.set(k, v)
    new_root = TMP / "F_drive_new"
    payload = {"hub_config": str(new_root / "hub-data" / "workbench-hub.mcp.json"),
               "hub_db": str(new_root / "hub-data" / "hub.sqlite3"),
               "workspace": str(new_root / "hub-workspaces" / "deskpet"),
               "hub_script": ""}
    r0 = storage.apply(payload)
    ck("存储位置：旧目录有数据且未选迁移时提示而不是静默丢弃", (not r0.get("ok")) and r0.get("need_migration") and Path(old_db).is_file() and (old_ws / "old_task.txt").is_file(), r0)
    r1 = storage.apply(payload, migrate=True)
    ck("存储位置：迁移后写入新目录且旧文件保留", r1.get("ok") and (new_root / "hub-data" / "hub.sqlite3").is_file() and (new_root / "hub-workspaces" / "deskpet" / "old_task.txt").is_file() and Path(old_db).is_file(), r1)
    eff = storage.effective()
    ck("存储位置：生效路径立即切到新目录", Path(eff["hub_db"]) == new_root / "hub-data" / "hub.sqlite3" and Path(eff["workspace"]) == new_root / "hub-workspaces" / "deskpet", eff)
    cfg = json.loads((new_root / "hub-data" / "workbench-hub.mcp.json").read_text(encoding="utf-8"))
    env = cfg["mcpServers"]["workbench_hub"]["env"]
    ck("存储位置：MCP 配置自动重建 WORKBENCH_HUB_DB/WORKSPACE", env.get("WORKBENCH_HUB_DB") == str(new_root / "hub-data" / "hub.sqlite3") and env.get("WORKBENCH_HUB_WORKSPACE", "").startswith(str(new_root)), env)
    ck("存储位置：进程环境同步新路径", os.environ.get("WORKBENCH_HUB_DB") == str(new_root / "hub-data" / "hub.sqlite3"), os.environ.get("WORKBENCH_HUB_DB"))
    r_bad = storage.apply({"hub_config": "relative\\x.json", "hub_db": str(new_root / "a.db"), "workspace": str(new_root / "ws"), "hub_script": ""}, keep_old=True)
    ck("存储位置：相对路径校验拒绝", not r_bad.get("ok") and any("绝对路径" in e for e in r_bad.get("errors", [])), r_bad)
    r_keep = storage.apply({"hub_config": str(TMP / "keep" / "mcp.json"), "hub_db": str(TMP / "keep" / "hub.sqlite3"),
                            "workspace": str(TMP / "keep" / "ws" / "deskpet"), "hub_script": ""}, keep_old=True)
    ck("存储位置：不迁移直接切换保留旧数据", r_keep.get("ok") and Path(eff["hub_db"]).is_file() and (new_root / "hub-workspaces" / "deskpet" / "old_task.txt").is_file(), r_keep)


def test_wizard_and_lead():
    from app.assistant import setup_wizard as sw, lead
    with mock.patch.object(lead, "doubao_exe", return_value=str(TMP / "no_doubao.exe")), \
            mock.patch.object(lead, "hub_config_path", return_value=TMP / "no_cfg.json"):
        d = sw.detect_runtime("doubao")
        p = sw._build_prompt("doubao", "nonce123", {})
    ck("向导：未检测到豆包时明确提示并给安装指引", d["detected"] is False and "未检测到" in d["state_label"] and "doubao" in d["install_guide"].lower() and "npm install" in d["install_guide"], d)
    ck("向导：未检测到时接入指令不写开发机绝对路径", "E:\\" not in p and "C:\\Users" not in p and "npm install" in p, p[:200])
    with mock.patch.object(lead, "doubao_exe", return_value=sys.executable), \
            mock.patch.object(lead, "hub_config_path", return_value=TMP / "fake_cfg.json"), \
            mock.patch.object(lead, "hub_script_path", return_value=Path(sys.executable)):
        (TMP / "fake_cfg.json").write_text("{}", encoding="utf-8")
        d2 = sw.detect_runtime("doubao")
        p2 = sw._build_prompt("doubao", "n1", {})
    ck("向导：检测到豆包后提示已自动填好并用真实路径", d2["detected"] is True and "已检测到" in d2["state_label"] and "已检测到豆包 CLI" in p2, d2)
    st = sw.status("doubao")
    ck("向导：status 带探测字段且只列小布/小豆", ("detection" in st) and ("detect_state" in st) and set(sw.LEADS.keys()) == {"workbuddy", "doubao"}, list(sw.LEADS.keys()))
    # 总管切换
    from app.core import butler_commands as bc
    old = str(settings_store.get("assistant.lead", "workbuddy") or "workbuddy")
    with mock.patch.object(bc.pc_control, "assistant_enabled", return_value=False):
        r1 = bc.handle("以后让小豆当总管")
        r2 = bc.handle("换小千当总管")
        r3 = bc.handle("现在总管是谁")
        r4 = bc.handle("小布、小豆、小千、小浣分别是谁")
    ck("总管：切小豆持久化", r1 and r1.get("action") == "assistant_lead_switched" and settings_store.get("assistant.lead", "") == "doubao", r1)
    ck("总管：小千不能当总管并说明仍可点名", r2 and r2.get("action") == "assistant_lead_rejected" and "小千" in r2.get("reply", ""), r2)
    ck("总管：问总管是谁回答当前小豆", r3 and "小豆" in r3.get("reply", ""), r3)
    ck("总管：员工简称介绍含小布/小豆/小千/小浣", r4 and r4.get("action") == "assistant_staff_intro" and all(n in r4.get("reply", "") for n in ("小布", "小豆", "小千", "小浣")), r4)
    settings_store.set("assistant.lead", old)


def test_library():
    from app.core import book_library as bl, butler_commands as bc
    root = TMP / "books"
    (root / "精排").mkdir(parents=True)
    (root / "合集").mkdir(parents=True)
    (root / "精排" / "三体 - 刘慈欣.epub").write_bytes(b"epubdata")
    (root / "精排" / "三体 - 刘慈欣.pdf").write_bytes(b"pdfdata")
    (root / "合集" / "《三体Ⅱ·黑暗森林》 刘慈欣.mobi").write_bytes(b"mobi")
    (root / "harry potter.txt").write_text("x", encoding="utf-8")
    r = bl.set_roots([str(root)])
    res = bl.scan_sync([str(root)])
    ck("书库：首次扫描入库并识别格式", res.get("added", 0) >= 4 and bl.stats()["books"] >= 4, res)
    s = bl.search_books("三体")
    ck("书库：书名检索命中并列出多版本/格式", len(s["matches"]) >= 2 and any(x["title"] == "三体" for x in s["matches"]), s["matches"][:2])
    v = bl.find_versions("三体")
    ck("书库：同名多版本/格式分别列出", v["groups"] and len(v["groups"][0]["items"]) >= 2, v["groups"][:1])
    sa = bl.search_books("刘慈欣")
    ck("书库：作者检索命中", len(sa["matches"]) >= 2, len(sa["matches"]))
    ck("书库：标点/繁简/子标题容忍（三体II黑暗森林）", bool(bl.search_books("三体II 黑暗森林")["matches"]))
    ck("书库：模糊匹配（三休）", bool(bl.search_books("三休 刘慈欣")["matches"]) or bool(bl.search_books("三休")["matches"]))
    nf = bl.search_books("不存在的书XYZ")
    ck("书库：未找到如实说明扫描范围不编造", "没找到" in bl.format_search_reply(nf) and "books" in bl.format_search_reply(nf), bl.format_search_reply(nf)[:120])
    rec = bl.recommend_books("三体")
    ck("书库：按主题推荐命中书库真实书目", rec.get("ok") and rec["books"] and all(Path(b["path"]).is_file() for b in rec["books"]), rec.get("books", [])[:1])
    rec2 = bl.recommend_books("")
    ck("书库：无主题也能从已索引真实书目轮换推荐", rec2.get("ok") and rec2["books"], [b["title"] for b in rec2.get("books", [])])
    bad = bl.add_root(str(TMP / "no_such_dir_xyz"))
    ck("书库：根目录不可用降级报错不崩", bad.get("ok") is False and "不存在" in bad.get("error", ""), bad)
    # 增量：新增文件后只新增/更新，不重复
    (root / "新书 测试.pdf").write_bytes(b"new")
    res2 = bl.scan_sync([str(root)])
    ck("书库：增量扫描只加新文件", res2["added"] == 1 and res2["scanned"] >= 5 and bl.stats()["books"] == res["added"] + 1, res2)
    (root / "harry potter.txt").write_text("changed content", encoding="utf-8")
    res3 = bl.scan_sync([str(root)])
    ck("书库：修改文件按 mtime/size 更新不重复入库", res3["updated"] == 1 and bl.stats()["books"] == res2["added"] + res["added"], res3)
    # 指令路由
    with mock.patch.object(bc.book_library, "search_books", return_value=s), mock.patch.object(bc.book_library, "get_roots", return_value=[str(root)]):
        cc = bc.handle("我书库里有没有《三体》这本书")
        ck("指令：电脑/书库有没有《X》走书库检索", cc and cc.get("action") == "library_search" and "三体" in cc.get("reply", ""), cc)
    with mock.patch.object(bc.book_library, "recommend_books", return_value=rec):
        cr = bc.handle("帮我推荐本书")
        ck("指令：推荐书", cr and cr.get("action") == "library_recommend", cr)
    with mock.patch.object(bc.book_library, "open_book", return_value={"ok": True, "path": str(root / "精排" / "三体 - 刘慈欣.epub"), "note": "已用系统默认阅读器打开《三体》（epub）。"}):
        co = bc.handle("打开《三体》")
        ck("指令：打开书调用默认阅读器", co and co.get("action") == "library_open" and "三体" in co.get("reply", ""), co)
    bl.set_roots([str(root)])


def test_self_explore():
    from app.assistant import self_explore as se, autonomy
    sid = "sess_explore_test"
    settings_store.set("assistant.autonomy_enabled", "1")
    settings_store.set("assistant.explore_enabled", "1")
    settings_store.set("assistant.explore_web", "1")
    settings_store.set("assistant.explore_daily", "1")
    settings_store.set("assistant.explore_interval_min", "180")
    settings_store.set("assistant.explore_quiet_start", "23")
    settings_store.set("assistant.explore_quiet_end", "7")
    fake_ev = [
        {"title": "AI 陪伴产品设计研究", "snippet": "主动提醒需要控制频率，避免打扰用户，强调可解释与可关闭。", "url": "https://example.org/a", "site": "example.org"},
        {"title": "桌宠主动交互节奏实践", "snippet": "把用户反馈写进记忆，能减少打扰并提升陪伴感。", "url": "https://example.org/b", "site": "example.org"},
    ]
    now = int(time.time() * 1000)
    noon = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(now / 1000)) + " 13:00:00", "%Y-%m-%d %H:%M:%S"))) * 1000
    with mock.patch.object(se, "_web_lookup", return_value=(fake_ev, "mock 联网检索", "")):
        r = se.explore(sid, manual=True, now_ms=noon, topic_hint="AI 陪伴产品如何主动不打扰")
    run = r.get("run") or {}
    ck("自主探索：手动跑通闭环并说明为什么选这个", r.get("ok") and run.get("origin") == "manual" and run.get("trigger_type") == "manual" and run.get("why") and run.get("question"), r.get("text", "")[:180])
    ck("自主探索：产出发现+结论+建议+来源+边界", run.get("online") and len(run.get("evidence") or []) == 2 and run.get("findings") and run.get("conclusion") and run.get("suggestion") and run.get("open_question"), run.get("findings", "")[:100])
    conn = db.get_conn()
    jr = conn.execute("SELECT * FROM autonomy_journal WHERE session_id=? AND kind='explore' ORDER BY created_at DESC LIMIT 1", (sid,)).fetchone()
    ck("自主探索：结果记入手帐/档案并可观测", jr is not None and run.get("id") in (jr["source_id"] or "") and "来源" in jr["body"], dict(jr) if jr else None)
    ov = se.overview(sid, noon)
    ck("自主探索：入口可观测今日记录/上次时间/频次/边界", ov["manual_today"] == 1 and ov["last_run_at"] == run.get("created_at") and ov["cost_boundary"] and ov["privacy_boundary"] and ov["selection_reasons"], ov.get("cost_boundary", "")[:120])
    brief = se.today_brief(sid, noon)
    ck("自主探索：能回答今天探了什么/结论/依据", "为什么探" in brief["text"] and "来源" in brief["text"] and "结论" in brief["text"], brief["text"][:160])
    # 去重冷却：同主题 7 天内不再自动选中
    c1, _ = se.pick_candidate(conn, sid, noon)
    ck("自主探索：自动选题有去重与冷却（同主题不重复）", c1 is None or se._topic_norm(c1["topic"]) != run["topic_norm"], c1.get("topic") if c1 else "none")
    # 反馈：not_helpful 写入并降权
    fb = se.feedback(run["id"], "not_helpful", note="太泛了")
    row = conn.execute("SELECT feedback, relieved FROM self_explore_runs WHERE id=?", (run["id"],)).fetchone()
    ck("自主探索：用户反馈写入并影响记忆", fb.get("ok") and row["feedback"] == "not_helpful" and int(row["relieved"]) == 0, fb)
    fb2 = se.feedback(run["id"], "helpful")
    row2 = conn.execute("SELECT feedback, relieved FROM self_explore_runs WHERE id=?", (run["id"],)).fetchone()
    ck("自主探索：有用反馈标记缓解/解决", fb2.get("ok") and row2["feedback"] == "helpful" and int(row2["relieved"]) == 1, fb2)
    # 自动频次/免打扰：晚上 23:30 跳过
    night = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(now / 1000)) + " 23:30:00", "%Y-%m-%d %H:%M:%S"))) * 1000
    with mock.patch.object(se, "_web_lookup", return_value=(fake_ev, "mock", "")):
        rn = se.explore(sid, manual=False, now_ms=night)
    ck("自主探索：免打扰时段自动跳过", rn.get("skipped") == "quiet_hours", rn)
    with mock.patch.object(se, "_web_lookup", return_value=([], "联网检索异常", "no_results_or_blocked")):
        rf = se.explore(sid, manual=True, now_ms=noon, topic_hint="断网测试主题")
    rf_run = rf.get("run") or {}
    ck("自主探索：联网失败如实记录不编造来源", rf_run.get("status") == "failed" and rf_run.get("online") is False and not rf_run.get("evidence") and "没有编" in rf_run.get("findings", ""), rf_run.get("findings", ""))
    settings_store.set("assistant.explore_enabled", "0")
    ck("自主探索：关闭开关后自动不跑", se.enabled() is False and se.explore(sid, manual=False, now_ms=noon).get("skipped") == "disabled")
    settings_store.set("assistant.explore_enabled", "1")
    # 自然语言
    from app.core import butler_commands as bc
    with mock.patch("app.assistant.self_explore.today_brief", return_value=brief):
        rb = bc.handle("你今天探索了什么", session_id=sid)
    ck("自主探索：聊天里问今天探索了什么能说清依据", rb and rb.get("action") == "self_explore_brief" and "为什么探" in rb.get("reply", ""), rb)


def test_media_unit():
    from app.core import pc_control, butler_commands as bc, media_ui, media_ocr
    fake_app = TMP / "FakeApps" / "TencentVideo" / "qqlive.exe"
    fake_app.parent.mkdir(parents=True)
    fake_app.write_bytes(b"x")
    with mock.patch.object(pc_control, "_fixed_drives", return_value=["C", "D"]), \
            mock.patch.object(pc_control.shutil, "which", return_value=None), \
            mock.patch.object(pc_control, "_uri_handler_exe", return_value=""), \
            mock.patch.object(pc_control, "_app_paths_exe", return_value=""), \
            mock.patch.object(pc_control, "_uninstall_exe", return_value=""), \
            mock.patch.object(pc_control, "_glob_common_dirs", return_value=str(fake_app)):
        pc_control._DISCOVERY_CACHE.clear()
        found = pc_control._find_media_app("tencentvideo")
    ck("媒体：多盘发现补上 C 盘以外客户端", found and Path(found).name.lower() == "qqlive.exe", found)
    with mock.patch.object(pc_control, "_find_media_app", return_value=""), \
            mock.patch.object(pc_control, "_open_url", return_value=True) as ot, \
            mock.patch.object(media_ui, "search_and_play") as sp:
        r = pc_control.search_media("video", "庆余年", "tencentvideo", auto_play=True)
    ck("媒体：客户端未安装时明确回退网页并告知", r.get("ok") and r.get("mode") == "web" and r.get("fallback") and "网页版" in r.get("note", "") and ot.called and not sp.called, r)
    with mock.patch.object(pc_control, "_find_media_app", return_value=str(fake_app)), \
            mock.patch.object(pc_control, "_launch_and_wait", return_value={"ok": True, "action": "launched"}), \
            mock.patch.object(pc_control, "_proc_names_for", return_value=["qqlive.exe"]), \
            mock.patch.object(media_ui, "search_and_play", return_value={"ok": True, "status": "playing", "played": True, "index": 0, "title": "庆余年 第1集", "results": ["庆余年 第1集"], "signals": {"evidence": ["paused_button"]}}), \
            mock.patch.object(pc_control, "_verify_playback", return_value={"verified": True, "evidence": ["暂停按钮"]}), \
            mock.patch.object(pc_control, "_client_windows", return_value=["QQLive|1|腾讯视频"]), \
            mock.patch.object(media_ocr, "available", return_value=False), \
            mock.patch.object(pc_control, "open_target", side_effect=AssertionError("不该开浏览器")):
        r2 = pc_control.search_media("video", "庆余年", "tencentvideo", auto_play=True)
    ck("媒体：已装客户端时仅走客户端搜索+点播放，不开浏览器", r2.get("ok") and r2.get("mode") == "client" and r2.get("played") and r2.get("status") == "playing" and not r2.get("fallback") and r2.get("playback_verified"), r2)
    ctx = pc_control.load_media_context()
    ck("媒体：记录最近搜索上下文供追问", ctx.get("query") == "庆余年" and ctx.get("service") == "tencentvideo" and ctx.get("mode") == "client", ctx)
    with mock.patch.object(pc_control, "_launch_and_wait", return_value={"ok": True, "action": "activated"}), \
            mock.patch.object(pc_control, "_proc_names_for", return_value=["qqlive.exe"]), \
            mock.patch.object(media_ui, "play_from_context", return_value={"ok": True, "status": "playing", "played": True, "title": "庆余年 第2集", "result_count": 1, "picked": {"name": "庆余年 第2集"}, "signals": {"pause_button": True}}), \
            mock.patch.object(media_ocr, "available", return_value=False), \
            mock.patch.object(pc_control, "_verify_playback", return_value={"verified": True, "evidence": ["进度条"]}), \
            mock.patch.object(pc_control, "_confirm_smtc", return_value=False):
        r3 = pc_control.play_from_context(index=1)
    ck("媒体：追问第二个能接着同一客户端上下文", r3.get("ok") and r3.get("status") == "playing" and r3.get("played"), r3)
    with mock.patch.object(pc_control, "_find_media_app", return_value=str(fake_app)), \
            mock.patch.object(pc_control, "_launch_and_wait", return_value={"ok": True}), \
            mock.patch.object(pc_control, "_proc_names_for", return_value=["qqlive.exe"]), \
            mock.patch.object(media_ui, "search_and_play", return_value={"ok": True, "status": "ok", "played": False, "paywall": False, "login_required": False, "results": [], "signals": {}}):
        pass
    # 意图路由
    with mock.patch.object(bc.pc_control, "search_media", return_value=r2) as sm:
        ri = bc.handle("打开腾讯视频搜索庆余年并播放")
    ck("媒体意图：腾讯视频搜索并播放→auto_play=True 且指定 tencentvideo", ri and ri.get("action") == "media_search" and sm.call_args.kwargs.get("auto_play") is True and sm.call_args.args[2] == "tencentvideo", sm.call_args if sm.called else None)
    with mock.patch.object(bc.pc_control, "search_media", return_value=r2) as sm2:
        ri2 = bc.handle("在QQ音乐听周杰伦的晴天")
    ck("媒体意图：QQ音乐=音乐不是腾讯视频", sm2.called and sm2.call_args.args[0] == "music" and sm2.call_args.args[2] == "qqmusic" and sm2.call_args.kwargs.get("auto_play") is True, sm2.call_args if sm2.called else None)
    ri3 = bc.handle("打开腾讯和QQ")
    ck("媒体意图：腾讯+QQ 歧义先问不误开", ri3 and ri3.get("action") == "media_clarify", ri3)
    with mock.patch.object(bc.pc_control, "play_from_context", return_value={"ok": True, "status": "playing", "note": "已接着上次搜索点播放第 2 个。"}) as pfc:
        ri4 = bc.handle("点第二个")
    ck("媒体意图：点第二个→play_from_context(index=1)", ri4 and ri4.get("action") == "media_followup" and pfc.call_args.kwargs.get("index") == 1, ri4)
    with mock.patch.object(bc.pc_control, "open_media_app", return_value={"ok": True, "mode": "client", "note": "已打开腾讯视频客户端"}) as oma:
        ri5 = bc.handle("打开腾讯视频")
    ck("媒体意图：打开腾讯视频走客户端入口", ri5 and oma.called and "客户端" in ri5.get("reply", ""), ri5)


def main():
    tests = [test_news, test_storage, test_wizard_and_lead, test_library, test_self_explore, test_media_unit]
    for fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            ck("EXCEPTION " + fn.__name__, False, f"{type(exc).__name__}: {exc}")
    ok = sum(1 for r in RESULTS if r["ok"])
    print(f"\nK694 CORE: {ok}/{len(RESULTS)} passed")
    out = ROOT / "eval" / "autonomy" / "k694_core.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ok": ok == len(RESULTS), "passed": ok, "total": len(RESULTS), "results": RESULTS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    sys.exit(0 if ok == len(RESULTS) else 1)


if __name__ == "__main__":
    main()