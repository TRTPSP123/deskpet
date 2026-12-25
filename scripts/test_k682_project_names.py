"""K682 专项验收：AI 管家项目/任务短名（具体、简洁、好找）+ 按名字检索 + 改名。

隔离环境（临时 APPDATA / DB / 工作区 / boards，不碰生产库）。覆盖：
A. 标题规范化纯函数：口语壳清理、多行取首行、长度≤18、幂等、手工名保留/截断、模糊命中质量
B. dispatch_task 新建自动短名、同名编号 ·2、续派沿用原名、显式 title、续派改名、超长保护
C. rename_task 工具（按 thread/task）、同步任务卡/全部会话/总板/文档、重复名编号、空名/不存在报错、不改任务与会话数
D. search_tasks：按短名整句/关键词/线程ID/中英混合/模糊命中，title_hit 与排序，无结果
E. 旧库 task_cards 无 title_source 列自动加列并规范化旧长标题；manual 标题不被覆盖；旧会话 task_title 同步
F. get_task_card/list_task_board/list_sessions/任务卡 Markdown/审计/TOOL_DEFS/总管提示词/总板注入口径
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TMP = Path(tempfile.mkdtemp(prefix="dp-k682-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
BOARD_DIR = TMP / "boards"
WORKSPACES = TMP / "hub-workspaces"

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(WORKSPACES),
    "WORKBENCH_HUB_BOARD_DIR": str(BOARD_DIR),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
}.items():
    os.environ[_k] = _v
HUB_CFG.write_text(json.dumps({
    "mcpServers": {"workbench_hub": {"command": PY, "args": [str(HUB_SCRIPT)], "env": {
        "WORKBENCH_HUB_DB": str(HUB_DB), "WORKBENCH_HUB_MODE": "mock",
        "WORKBENCH_HUB_WORKSPACE": str(WORKSPACES), "WORKBENCH_HUB_BOARD_DIR": str(BOARD_DIR)}}}
}, ensure_ascii=False, indent=2), encoding="utf-8")
sys.path.insert(0, str(ROOT))
from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []
DAY1 = time.strftime("%Y-%m-%d")
os.environ["WORKBENCH_HUB_TODAY"] = DAY1
os.environ["DESKPET_ASSISTANT_TODAY"] = DAY1


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_k682_hub", str(HUB_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _one(db_path: Path, sql: str, args: tuple = ()):
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute(sql, args).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def _all(db_path: Path, sql: str, args: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def _count(db_path: Path, table: str, where: str = "", args: tuple = ()) -> int:
    sql = f"SELECT COUNT(*) AS n FROM {table}" + (f" WHERE {where}" if where else "")
    r = _one(db_path, sql, args)
    return int((r or {}).get("n") or 0)


def _raises(fn, *args, **kw) -> str:
    try:
        fn(*args, **kw)
        return ""
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def ct(hubm, hub, name: str, args: dict) -> dict:
    try:
        return hubm.call_tool(hub, name, args)
    except Exception as e:
        return {"__error__": f"{type(e).__name__}: {e}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=time.strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    hubm = _load_hub()
    hub = hubm.Hub(HUB_DB)

    # ---------- A. 标题规范化纯函数 ----------
    cases = [
        ("整理本周周报并生成周报.md", "整理本周周报"),
        ("帮我整理本周周报并生成周报.md", "整理本周周报"),
        ("请帮我整理本周周报并生成周报.md", "整理本周周报"),
        ("麻烦帮我整理本周周报，然后生成周报.md", "整理本周周报"),
        ("继续修复登录接口报错，并补单测", "修复登录接口报错"),
        ("请帮我整理一下本周的周报吧，谢谢！", "整理本周的周报"),
        ("帮我整理一下那个本周的周报并生成文件.md", "整理本周的周报"),
        ("调研13万星开源AI配音工具，评估方言、克隆、情绪控制", "调研13万星开源AI配音工具"),
        ("修复 v2.3 API 鉴权超时", "修复 v2.3 API 鉴权超时"),
        ("K681：AI管家会话按任务精准钉住", "K681：AI管家会话按任务精准钉住"),
        ("查一下桌宠热点资料", "查桌宠热点资料"),
        ("给我写一封邮件发给张三", "给我写一封邮件发给张三"),
    ]
    got = [(src, hubm.make_task_title(src)) for src, _ in cases]
    ck("A1_auto_title_cleans_shell_keeps_action_object",
       all(exp == act for (_, exp), (_, act) in zip(cases, got)),
       {"mismatch": [(s, e, a) for (s, e), (_, a) in zip(cases, got) if e != a]})

    ml = hubm.make_task_title("整理本周周报\n详细要求：\n1. 汇总数据\n2. 生成 PDF")
    ml2 = hubm.make_task_title("1. 生成早报\n2. 发到桌面")
    ml3 = hubm.make_task_title("## 修复登录接口\n附加说明很多很多")
    ck("A2_multiline_uses_first_line_and_strips_list_markdown",
       ml == "整理本周周报" and ml2 == "生成早报" and ml3 == "修复登录接口",
       {"ml": ml, "ml2": ml2, "ml3": ml3})

    empties = ["", "   ", "\n\n", "？？？", "！", "请", "那个", "一下", "。。。"]
    empt = [(x, hubm.make_task_title(x)) for x in empties]
    ck("A3_empty_or_meaningless_falls_back_to_unnamed",
       all(v == "未命名任务" for _, v in empt), empt)

    longs = [
        "那个桌宠热点站每天 10:37 的日更闭环还可以再优化一下",
        "把《猜猜我有多爱你》做成抖音竖屏绘本视频并发布到抖音和小红书两个平台",
        "调研13万星开源AI配音工具，评估方言、克隆、情绪控制、商用协议与接入成本，判断是否可接入绘本/漫剧配音管线",
        "帮我把 F 盘桌宠热点站每天的简报和策划整理成一份可以发给团队看的周报文档并附上全部证据截图",
    ]
    lout = [(x, hubm.make_task_title(x)) for x in longs]
    ck("A4_auto_title_never_exceeds_18_chars_and_no_ugly_tail",
       all(2 <= len(t) <= 18 for _, t in lout)
       and all(not t.endswith(("。", "，", "！", "？", "；", "…", ".", " ", ",")) for _, t in lout)
       and all("并生成" not in t and "然后" not in t for _, t in lout),
       lout)

    idem = [(s, t, hubm.make_task_title(t)) for s, t in got + lout]
    ck("A5_auto_title_is_idempotent",
       all(t2 == t for _, t, t2 in idem),
       [(s, t, t2) for s, t, t2 in idem if t2 != t])

    manual_cases = [
        ("  《整理本周周报》  ", "整理本周周报"),
        ("“修复登录接口报错”。", "修复登录接口报错"),
        ("日报：早报与晚报", "日报：早报与晚报"),
        ("### 桌宠AI管家", "桌宠AI管家"),
    ]
    mout = [(x, hubm.clean_manual_title(x)) for x, _ in manual_cases]
    mlong = hubm.clean_manual_title("一个特别特别特别长的项目名字" * 4)
    ck("A6_manual_title_trims_wrappers_keeps_content_and_caps_24",
       all(exp == act for (_, exp), (_, act) in zip(manual_cases, mout))
       and 2 <= len(mlong) <= 24,
       {"mout": mout, "mlong": mlong, "mlen": len(mlong)})

    q = hubm._term_match_quality
    ck("A7_term_match_quality_exact_fuzzy_and_miss",
       q("周报", "整理本周周报") == 1.0
       and q("周报整理", "整理本周周报") == 0.45
       and q("k682", "task k682 title") == 1.0
       and q("登录接口", "修复登录接口报错") == 1.0
       and q("蓝牙耳机", "整理本周周报") == 0.0
       and q("x", "整理本周周报") == 0.0
       and q("会话按任务", "K681：AI管家会话按任务钉住") == 1.0
       and q("周报k", "整理本周周报 k") == 0.8
       and q("会话钉住", "K681：AI管家会话按任务钉住") == 0.45,
       {"zhengli": q("周报整理", "整理本周周报"), "miss": q("蓝牙耳机", "整理本周周报")})

    # ---------- B. dispatch_task 自动短名 / 同名编号 / 显式与续派改名 ----------
    r1 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "帮我整理本周周报并生成周报.md\n详细要求：汇总本周所有任务和产物", "risk": "low"})
    t1, th1, sid1 = r1["task_id"], r1["thread_id"], r1["session_id"]
    c1 = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    s1 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    ck("B1_dispatch_auto_short_title_sync_session_and_card",
       r1.get("task_title") == "整理本周周报" and r1.get("title_source") == "auto"
       and s1.get("task_title") == "整理本周周报" and s1.get("title") == "整理本周周报"
       and s1.get("thread_id") == th1 and c1.get("title") == "整理本周周报"
       and c1.get("title_source") == "auto" and len(c1.get("goal") or "") > 20
       and "汇总本周所有任务" in (c1.get("goal") or ""),
       {"r1": {k: r1.get(k) for k in ("task_title", "title_source", "thread_id", "session_id")},
        "card": {"title": c1.get("title"), "goal": c1.get("goal")}, "sess": s1.get("task_title")})

    r2 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "请帮我整理本周周报并输出文档", "risk": "low"})
    c2 = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (r2["thread_id"],))
    ck("B2_duplicate_auto_title_gets_numeric_suffix_and_new_thread_session",
       r2["thread_id"] != th1 and r2["session_id"] != sid1
       and r2.get("task_title") == "整理本周周报·2" and c2.get("title") == "整理本周周报·2"
       and c2.get("title_source") == "auto",
       {"r2_title": r2.get("task_title"), "th": r2["thread_id"], "sid": r2["session_id"]})

    r3 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "继续补充：把周报导出为 PDF 并发到群里", "task_ref": th1, "risk": "low"})
    c1b = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    ck("B3_continuation_keeps_original_short_title_and_reuses_session",
       r3.get("task_title") == "整理本周周报" and r3.get("session_reused") is True
       and r3["session_id"] == sid1 and c1b.get("title") == "整理本周周报"
       and c1b.get("title_source") == "auto",
       {"task_title": r3.get("task_title"), "reused": r3.get("session_reused")})

    r4 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "修复登录接口鉴权超时问题，并补上回归测试", "title": "修复登录接口超时", "risk": "low"})
    th4, sid4 = r4["thread_id"], r4["session_id"]
    c4 = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th4,))
    s4 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid4,))
    ck("B4_explicit_title_is_manual_and_keeps_full_prompt",
       r4.get("task_title") == "修复登录接口超时" and r4.get("title_source") == "manual"
       and c4.get("title") == "修复登录接口超时" and c4.get("title_source") == "manual"
       and s4.get("task_title") == "修复登录接口超时" and s4.get("title") == "修复登录接口超时"
       and "回归测试" in (c4.get("goal") or "")
       and "回归测试" in (_one(HUB_DB, "SELECT prompt FROM tasks WHERE id=?", (r4["task_id"],)) or {}).get("prompt", ""),
       {"r4": {k: r4.get(k) for k in ("task_title", "title_source", "thread_id", "session_id")},
        "goal": c4.get("goal")})

    r5 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "改成同时校验 access token 和 refresh token", "task_ref": th4,
        "title": "登录鉴权修复", "risk": "low"})
    c4b = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th4,))
    s4b = _all(HUB_DB, "SELECT * FROM sessions WHERE thread_id=?", (th4,))
    ck("B5_continuation_with_title_renames_thread_and_all_bound_sessions",
       r5.get("task_title") == "登录鉴权修复" and r5.get("title_source") == "manual"
       and c4b.get("title") == "登录鉴权修复" and c4b.get("title_source") == "manual"
       and s4b and all(s.get("task_title") == "登录鉴权修复" for s in s4b)
       and r5["thread_id"] == th4 and r5["session_id"] == sid4 and r5.get("session_reused") is True,
       {"r5": {k: r5.get(k) for k in ("task_title", "title_source", "session_reused")}, "sessions": s4b})

    r6 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "再加一个过期自动续期的边界用例", "task_ref": th4, "risk": "low"})
    c4c = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th4,))
    ck("B6_continuation_without_title_keeps_manual_rename",
       r6.get("task_title") == "登录鉴权修复" and r6.get("title_source") == "manual"
       and c4c.get("title") == "登录鉴权修复" and r6.get("session_reused") is True,
       {"task_title": r6.get("task_title"), "source": r6.get("title_source")})

    r7 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "整理本周周报并做一份图表版", "title": "整理本周周报", "risk": "low"})
    ck("B7_duplicate_manual_title_also_gets_unique_suffix",
       r7.get("task_title") == "整理本周周报·3" and r7["thread_id"] not in (th1, r2["thread_id"], th4),
       {"title": r7.get("task_title"), "th": r7["thread_id"]})

    long_manual = "超长项目名" * 8
    r8 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "做一个测试项目", "title": long_manual, "risk": "low"})
    ck("B8_overlong_manual_title_capped_at_24_and_card_matches",
       r8.get("task_title") and 2 <= len(r8["task_title"]) <= 24
       and _one(HUB_DB, "SELECT title FROM task_cards WHERE thread_id=?", (r8["thread_id"],))["title"] == r8["task_title"],
       {"len": len(r8.get("task_title") or ""), "title": r8.get("task_title")})

    r9 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "把 v2.3 版本 API 鉴权模块的文档补齐", "title": "修复 v2.3 API 鉴权超时", "risk": "low"})
    ck("B9_mixed_latin_number_title_preserved",
       r9.get("task_title") == "修复 v2.3 API 鉴权超时" and r9.get("title_source") == "manual",
       {"title": r9.get("task_title")})

    # ---------- C. rename_task 工具 ----------
    n_tasks_before = _count(HUB_DB, "tasks")
    n_sess_before = _count(HUB_DB, "sessions")
    rn1 = ct(hubm, hub, "rename_task", {"thread_id": th1, "title": "  改名后的周报项目  "})
    c1c = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    s1c = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    doc1 = (BOARD_DIR / "tasks" / f"{th1}.md").read_text(encoding="utf-8", errors="replace")
    ck("C1_rename_task_by_thread_syncs_card_sessions_doc",
       rn1.get("ok") is True and rn1.get("title") == "改名后的周报项目"
       and int(rn1.get("renamed_sessions") or 0) >= 1
       and c1c.get("title") == "改名后的周报项目" and c1c.get("title_source") == "manual"
       and s1c.get("task_title") == "改名后的周报项目" and s1c.get("title") == "整理本周周报"
       and f"# 任务卡：改名后的周报项目" in doc1,
       {"rn1": rn1, "card": c1c.get("title"), "sess_task_title": s1c.get("task_title")})

    rn2 = ct(hubm, hub, "rename_task", {"task_id": r3["task_id"], "title": "周报导出与分发"})
    c1d = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    s1d = _all(HUB_DB, "SELECT * FROM sessions WHERE thread_id=?", (th1,))
    ck("C2_rename_task_by_task_id_resolves_same_thread_and_updates_all_sessions",
       rn2.get("ok") is True and rn2.get("thread_id") == th1 and rn2.get("title") == "周报导出与分发"
       and c1d.get("title") == "周报导出与分发"
       and s1d and all(s.get("task_title") == "周报导出与分发" for s in s1d),
       {"rn2": rn2, "titles": [s.get("task_title") for s in s1d]})

    e1 = _raises(hub.rename_task, th1, "", "   ")
    e2 = _raises(hub.rename_task, "th_k682_not_exist", "", "不存在的项目")
    e3 = _raises(hub.rename_task, "", "", "没有指定线程")
    e4 = _raises(hub.rename_task, "th_k682_not_exist", r3["task_id"], "错配")
    ck("C3_rename_task_rejects_empty_unknown_and_missing_refs_cleanly",
       "EMPTY_TITLE" in e1 and "TASK_CARD_NOT_FOUND" in e2 and "MISSING_THREAD_OR_TASK_ID" in e3
       and "TASK_CARD_NOT_FOUND" in e4,
       {"e1": e1, "e2": e2, "e3": e3, "e4": e4})

    rn3 = ct(hubm, hub, "rename_task", {"thread_id": th4, "title": "周报导出与分发"})
    c4d = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th4,))
    ck("C4_rename_task_duplicate_name_gets_suffix_without_touching_other_card",
       rn3.get("title") == "周报导出与分发·2" and c4d.get("title") == "周报导出与分发·2"
       and _one(HUB_DB, "SELECT title FROM task_cards WHERE thread_id=?", (th1,))["title"] == "周报导出与分发",
       {"rn3": rn3})

    rn4 = ct(hubm, hub, "rename_task", {"thread_id": th4, "title": "（超长名字）" + "很长的项目名称" * 9 + "。"})
    ck("C5_rename_task_manual_title_trimmed_and_capped_24",
       rn4.get("ok") is True and 2 <= len(rn4.get("title") or "") <= 24
       and not (rn4.get("title") or "").endswith("。") and " " not in (rn4.get("title") or ""),
       {"title": rn4.get("title"), "len": len(rn4.get("title") or "")})

    ck("C6_rename_does_not_create_tasks_or_sessions",
       _count(HUB_DB, "tasks") == n_tasks_before and _count(HUB_DB, "sessions") == n_sess_before,
       {"tasks": (_count(HUB_DB, "tasks"), n_tasks_before), "sessions": (_count(HUB_DB, "sessions"), n_sess_before)})

    # 刷新（同步/总板/取卡）不得把 manual 标题改回自动名
    hub._refresh_cards_from_tasks()
    hubm._sync_card_from_tasks(hub.conn, th1)
    hub.list_task_board()
    c1e = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    ck("C7_manual_title_survives_refresh_and_card_sync",
       c1e.get("title") == "周报导出与分发" and c1e.get("title_source") == "manual"
       and _one(HUB_DB, "SELECT task_title FROM sessions WHERE session_id=?", (sid1,))["task_title"] == "周报导出与分发",
       {"card": c1e.get("title"), "source": c1e.get("title_source")})

    # ---------- D. search_tasks 按名字找 ----------
    s1r = hub.search_tasks("周报导出与分发")
    s2r = hub.search_tasks(th1)
    s3r = hub.search_tasks("周报")
    s4r = hub.search_tasks("周报整理")
    s5r = hub.search_tasks("登录 接口")
    s6r = hub.search_tasks("完全不存在关键词xyz")
    s7r = hub.search_tasks("v2.3 api")
    s8r = hub.search_tasks("")
    ck("D1_search_by_exact_project_name_ranks_first_with_title_hit",
       s1r["tasks"] and s1r["tasks"][0]["thread_id"] == th1 and s1r["tasks"][0]["title_hit"] is True
       and s1r["tasks"][0]["title"] == "周报导出与分发" and s1r["tasks"][0]["score"] > 15,
       {"top": s1r["tasks"][0] if s1r["tasks"] else None})
    ck("D2_search_by_thread_id_finds_task",
       s2r["tasks"] and s2r["tasks"][0]["thread_id"] == th1 and s2r["tasks"][0]["score"] > 5,
       {"top": {k: s2r["tasks"][0].get(k) for k in ("thread_id", "title", "score")} if s2r["tasks"] else None})
    ck("D3_search_by_keyword_finds_title_matches_and_suffix_variants",
       len(s3r["tasks"]) >= 3 and all("周报" in t["title"] for t in s3r["tasks"][:3])
       and any(t["title"] == "周报导出与分发" for t in s3r["tasks"])
       and any(t["title"].startswith("整理本周周报") for t in s3r["tasks"]),
       {"titles": [t["title"] for t in s3r["tasks"]]})
    ck("D4_search_tolerates_reordered_chinese_query_words",
       s4r["tasks"] and any(t["title"].startswith("整理本周周报") for t in s4r["tasks"])
       and s4r["tasks"][0]["title"].startswith("整理本周周报"),
       {"titles": [t["title"] for t in s4r["tasks"]]})
    ck("D5_search_multi_terms_and_mixed_case_latin",
       s5r["tasks"] and any(t["thread_id"] == th4 for t in s5r["tasks"])
       and s7r["tasks"] and s7r["tasks"][0]["thread_id"] == r9["thread_id"] and s7r["tasks"][0]["title_hit"] is True,
       {"login": [t["title"] for t in s5r["tasks"]], "api": [t["title"] for t in s7r["tasks"]]})
    ck("D6_search_no_match_returns_zero_and_empty_query_lists_all",
       s6r["total_matches"] == 0 and s8r["total_matches"] >= 6 and len(s8r["tasks"]) <= 10,
       {"none": s6r["total_matches"], "all": s8r["total_matches"]})
    ck("D7_search_results_include_title_source_and_note_contract",
       all("title_source" in t and "title_hit" in t for t in s3r["tasks"])
       and "短名" in (s1r.get("note") or "") and "rename_task" in (s1r.get("note") or ""),
       {"note": s1r.get("note")})

    # 名称里带空格/英文的项目：短语整体命中优先于分词命中
    r10 = ct(hubm, hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "整理本周周报并生成英文版", "title": "Weekly Report 整理", "risk": "low"})
    sw = hub.search_tasks("Weekly Report 整理")
    ck("D8_search_phrase_with_space_and_english_ranks_exact_title_first",
       sw["tasks"] and sw["tasks"][0]["thread_id"] == r10["thread_id"]
       and sw["tasks"][0]["title_hit"] is True and sw["tasks"][0]["score"] > 25,
       {"top": {k: sw["tasks"][0].get(k) for k in ("thread_id", "title", "score", "title_hit")} if sw["tasks"] else None})

    # ---------- E. 旧库迁移：自动加列、旧长标题规范化、manual 不动 ----------
    legacy_db = TMP / "legacy_hub.sqlite3"
    conn = sqlite3.connect(str(legacy_db), timeout=15)
    conn.executescript("""
      CREATE TABLE task_cards(thread_id TEXT PRIMARY KEY, platform TEXT NOT NULL, title TEXT DEFAULT '',
        goal TEXT DEFAULT '', summary TEXT DEFAULT '', status TEXT DEFAULT '', root_task_id TEXT DEFAULT '',
        latest_task_id TEXT DEFAULT '', session_id TEXT DEFAULT '', cwd TEXT DEFAULT '', day_key TEXT DEFAULT '',
        artifacts_json TEXT DEFAULT '[]', doc_path TEXT DEFAULT '', created_at INTEGER DEFAULT 0,
        updated_at INTEGER DEFAULT 0);
      INSERT INTO task_cards(thread_id,platform,title,goal,status,latest_task_id,session_id,updated_at)
      VALUES('th_legacy_auto','workbuddy',
        '帮我整理一下那个本周的周报并生成文件.md，另外把关键数据做成图表方便开会使用',
        '帮我整理一下那个本周的周报并生成文件.md，另外把关键数据做成图表方便开会使用',
        'done','','',1700000000000);
    """)
    conn.commit()
    conn.close()
    hub_legacy = hubm.Hub(legacy_db)
    lcols = {r["name"] for r in _all(legacy_db, "PRAGMA table_info(task_cards)")}
    lc = _one(legacy_db, "SELECT * FROM task_cards WHERE thread_id=?", ("th_legacy_auto",))
    ck("E1_legacy_db_without_title_source_column_migrates_and_shortens_auto_title",
       "title_source" in lcols and lc.get("title_source") == "auto"
       and 2 <= len(lc.get("title") or "") <= 18 and lc.get("title") == "整理本周的周报"
       and lc.get("goal") == "帮我整理一下那个本周的周报并生成文件.md，另外把关键数据做成图表方便开会使用",
       {"cols": sorted(lcols), "title": lc.get("title")})

    hub_legacy.conn.execute(
        "INSERT INTO task_cards(thread_id,platform,title,title_source,goal,status,updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("th_legacy_manual", "workbuddy", "用户亲手起的长名字——不能随便改掉", "manual", "随便什么目标", "done", 1700000000001))
    hub_legacy.conn.commit()
    changed_n = hub_legacy._normalize_legacy_titles()
    lm = _one(legacy_db, "SELECT * FROM task_cards WHERE thread_id=?", ("th_legacy_manual",))
    ck("E2_normalizer_keeps_manual_title_untouched",
       changed_n == 0 and lm.get("title") == "用户亲手起的长名字——不能随便改掉" and lm.get("title_source") == "manual",
       {"changed": changed_n, "title": lm.get("title")})
    hub_legacy.conn.close()

    old_long = "帮我整理本周周报并生成周报.md"
    hub.conn.execute("UPDATE task_cards SET title=?, title_source='auto' WHERE thread_id=?", (old_long, th1))
    hub.conn.execute("UPDATE sessions SET task_title=? WHERE thread_id=?", (old_long, th1))
    hub.conn.commit()
    _dbg_changed = hub._normalize_legacy_titles()
    c1f = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    s1f = _all(HUB_DB, "SELECT * FROM sessions WHERE thread_id=?", (th1,))
    ck("E3_legacy_auto_title_rewrite_syncs_sessions_task_title",
       c1f.get("title") == "整理本周周报" and c1f.get("title_source") == "auto"
       and s1f and all(s.get("task_title") == "整理本周周报" for s in s1f),
       {"card": c1f.get("title"), "sessions": [s.get("task_title") for s in s1f],
        "changed": _dbg_changed})
    # 恢复一个手动名用于后续断言
    hub.rename_task(thread_id=th1, title="周报导出与分发")

    # ---------- F. 文档/总板/列表/接口/提示词 ----------
    tc = hub.get_task_card(thread_id=th1)
    ck("F1_get_task_card_exposes_title_source_and_renders_short_name",
       tc["card"].get("title") == "周报导出与分发" and tc["card"].get("title_source") == "manual"
       and tc["doc_text"].startswith("# 任务卡：周报导出与分发")
       and tc["doc_path"] and Path(tc["doc_path"]).exists(),
       {"title": tc["card"].get("title"), "source": tc["card"].get("title_source")})

    bd = hub.list_task_board(limit=100)
    bt = [t["title"] for t in bd["tasks"]]
    ck("F2_task_board_rows_expose_short_titles_and_title_source",
       all(2 <= len(t) <= 24 for t in bt)
       and all("title_source" in t and t["title_source"] in ("auto", "manual") for t in bd["tasks"])
       and any(t["title"] == "周报导出与分发" and t["title_source"] == "manual" for t in bd["tasks"])
       and "短名" in (bd.get("note") or "") and "rename_task" in (bd.get("note") or ""),
       {"titles": bt})

    lsx = hub.list_sessions("workbuddy", "周报导出与分发")
    ck("F3_list_sessions_query_finds_renamed_project_sessions",
       lsx["sessions"] and all(s.get("task_title") == "周报导出与分发" for s in lsx["sessions"])
       and all(s.get("thread_id") == th1 for s in lsx["sessions"]),
       {"sessions": [(s.get("session_id"), s.get("task_title")) for s in lsx["sessions"]]})

    audits = _all(HUB_DB, "SELECT tool,args_summary FROM tool_audit WHERE tool='rename_task'")
    ck("F4_rename_task_is_audited",
       len(audits) >= 2 and any("周报导出与分发" in (a.get("args_summary") or "") for a in audits),
       {"n": len(audits)})

    defs = {d["name"]: d for d in hubm.TOOL_DEFS}
    disp_props = defs["dispatch_task"]["inputSchema"]["properties"]
    ck("F5_tool_defs_add_title_and_rename_task_with_clear_contract",
       "title" in disp_props and "名字" in disp_props["title"].get("description", "")
       and "rename_task" in defs and "title" in defs["rename_task"]["inputSchema"]["properties"]
       and "thread_id" in defs["rename_task"]["inputSchema"]["properties"]
       and "短名" in defs["search_tasks"].get("description", ""),
       {"dispatch_title_desc": disp_props.get("title", {}).get("description", "")[:120]})

    from app.assistant import lead as lead_mod, hub_bridge
    prompt = getattr(lead_mod, "ORCHESTRATOR_PROMPT", "")
    reminder = getattr(lead_mod, "HUB_REMINDER", "")
    bt_prompt = hub_bridge.board_prompt_text(12)
    ck("F6_lead_prompt_reminder_and_board_injection_teach_short_names",
       "title" in prompt and "动作+对象短名" in prompt and "rename_task" in prompt
       and "search_tasks(query=项目名关键词)" in prompt
       and "动作+对象短名" in reminder and "rename_task" in reminder
       and "≤18字" in bt_prompt and "rename_task(thread_id,title)" in bt_prompt
       and len(bt_prompt) <= 1600,
       {"prompt_len": len(prompt), "rem_len": len(reminder), "board_len": len(bt_prompt)})

    # 总板注入在大量长短名混排下仍 ≤1600 且规则行完整
    base_ms = int(time.time() * 1000) + 200000
    for i in range(25):
        hub.conn.execute(
            "INSERT INTO task_cards(thread_id,platform,title,title_source,goal,summary,status,root_task_id,"
            "latest_task_id,session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"th_k682_many_{i:02d}", "workbuddy", f"批量任务{i:02d}整理周报图表", "auto", "目标", "",
             "done", "", "", f"sess_k682_many_{i:02d}", "", DAY1, "[]", "", base_ms + i, base_ms + i))
    hub.conn.commit()
    try:
        bt_many = hub_bridge.board_prompt_text(12)
    finally:
        hub.conn.execute("DELETE FROM task_cards WHERE thread_id LIKE 'th_k682_many_%'")
        hub.conn.commit()
    ck("F7_board_prompt_keeps_short_name_rule_under_many_tasks",
       len(bt_many) <= 1600 and "≤18字" in bt_many and "rename_task(thread_id,title)" in bt_many
       and "同一任务续派必须" in bt_many and bt_many.count("调用 list_task_board 查看）") == 1,
       {"len": len(bt_many), "tail": bt_many[-260:]})

    try:
        hub.conn.close()
    except Exception:
        pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"k682_project_names_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "passed": passed, "total": len(RESULTS), "failed": len(failed), "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K682_RESULT {passed}/{len(RESULTS)} failed={len(failed)} -> {out_path}")
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())