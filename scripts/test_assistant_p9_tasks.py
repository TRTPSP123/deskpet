"""K315 自动化验证：总管日常任务记忆、任务卡/平台总控板、先问清再确认、跨天归档轮换、桌宠极简登记。

隔离环境（临时 APPDATA / DB / Hub / 工作区 / boards，绝不碰生产库与真实登录态）。
覆盖：
A. Hub 新表/迁移/旧库回填；工具 schema
B. mock 任务派发 → 任务卡/turn/总板/搜索/任务卡详情/产物路径
C. 待确认问题持久化、跨 Hub 实例可读、过期/清除
D. 审批拒绝/取消状态同步到任务卡
E. 跨天：昨日原始 turn 压缩为日终总结并删除原文；任务卡文档归档；resume_task 新开子会话并带任务卡摘要+路径
F. 总管按天会话轮换、任务总板与待确认问题注入、旧提示词兼容串
G. 桌宠极简任务登记（只存日期/任务/状态）与普通聊天注入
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p9-"))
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
# 开发态 DATA_HOME 默认是仓库目录；测试必须把桌宠 DB 也指到临时目录，绝不碰开发/用户数据
from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:280] if detail != "" else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_p9_hub", str(HUB_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sql(db_path: Path, sql: str, args: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _exec(db_path: Path, sql: str, args: tuple = ()) -> None:
    conn = sqlite3.connect(str(db_path), timeout=15)
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def _day_ms(day: str) -> int:
    return int(_dt.datetime.strptime(day, "%Y-%m-%d").replace(hour=12).timestamp() * 1000)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    hubm = _load_hub()
    tools = {t["name"]: t for t in hubm.TOOL_DEFS}

    # ---------- A. schema / 旧库迁移 ----------
    need_tools = {"list_task_board", "get_task_card", "search_tasks", "ask_task_clarification",
                  "clear_task_clarification"}
    ck("A1_new_tools_schema", need_tools.issubset(tools)
       and "platform" in tools["list_task_board"]["inputSchema"]["properties"]
       and "candidate_thread_ids" in tools["ask_task_clarification"]["inputSchema"]["properties"],
       sorted(tools.keys()))

    old_db = TMP / "old-hub.sqlite3"
    conn = sqlite3.connect(str(old_db))
    conn.executescript("""
      CREATE TABLE tasks(
        id TEXT PRIMARY KEY, platform TEXT NOT NULL, session_id TEXT NOT NULL, parent_task_id TEXT DEFAULT '',
        prompt TEXT NOT NULL, cwd TEXT DEFAULT '', files_json TEXT DEFAULT '[]', status TEXT NOT NULL,
        requires_approval INTEGER DEFAULT 0, executor TEXT DEFAULT 'real', result TEXT DEFAULT '',
        error TEXT DEFAULT '', exit_code INTEGER DEFAULT 0, remote_session_id TEXT DEFAULT '',
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
      );
      INSERT INTO tasks(id,platform,session_id,parent_task_id,prompt,status,created_at,updated_at)
      VALUES('old_task','workbuddy','s1','','旧任务：整理月度清单','done',1700000000000,1700000000000);
      INSERT INTO tasks(id,platform,session_id,parent_task_id,prompt,status,created_at,updated_at)
      VALUES('old_child','workbuddy','s1','old_task','继续补充清单','done',1700000001000,1700000001000);
    """)
    conn.commit()
    conn.close()
    old_hub = hubm.Hub(old_db)
    old_cols = {r["name"] for r in _sql(old_db, "PRAGMA table_info(tasks)")}
    old_cards = _sql(old_db, "SELECT * FROM task_cards ORDER BY thread_id")
    ck("A2_old_db_thread_and_card_backfill",
       "thread_id" in old_cols and len(old_cards) == 1 and old_cards[0]["thread_id"] == "old_task"
       and _sql(old_db, "SELECT COUNT(*) n FROM task_cards")[0]["n"] == 1
       and all(_sql(old_db, "SELECT thread_id FROM tasks WHERE id=?", (tid,))[0]["thread_id"] == "old_task"
               for tid in ("old_task", "old_child")),
       {"cols": sorted(old_cols), "cards": old_cards})
    old_board = json.loads(json.dumps(old_hub.list_task_board()))
    ck("A3_old_card_listed",
       old_board.get("total_tasks") == 1 and old_board["tasks"][0]["thread_id"] == "old_task",
       old_board.get("tasks"))
    old_hub.conn.close()

    # ---------- B. mock 任务全流程 ----------
    os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-19"
    os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-19"
    hub = hubm.Hub(HUB_DB)
    d1 = hubm.call_tool(hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "整理本周周报并生成周报.md", "session": "new", "risk": "low"})
    th1 = d1.get("thread_id")
    card1 = _sql(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (th1,))
    turns1 = _sql(HUB_DB, "SELECT role,content,day_key FROM task_turns WHERE thread_id=? ORDER BY id", (th1,))
    ck("B1_dispatch_creates_card_and_turns",
       bool(th1) and len(card1) == 1 and card1[0]["title"].startswith("整理本周周报")
       and card1[0]["status"] == "done" and len(turns1) == 2
       and turns1[0]["role"] == "instruction" and turns1[1]["role"] == "reply"
       and "MOCK:workbuddy" in turns1[1]["content"],
       {"thread": th1, "turns": turns1})

    art_path = TMP / "out" / "周报.md"
    art_path.parent.mkdir(parents=True, exist_ok=True)
    art_path.write_text("本周周报内容", encoding="utf-8")
    _exec(HUB_DB, "INSERT INTO artifacts(id,task_id,path,kind,title,created_at) VALUES(?,?,?,?,?,?)",
          ("art_p9_1", d1["task_id"], str(art_path), "md", "周报.md", _day_ms("2026-12-19")))

    d2 = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn", "prompt": "修复登录接口报错", "session": "new", "risk": "low"})
    th2 = d2.get("thread_id")
    ck("B2_two_threads_distinct", th1 != th2 and len(_sql(HUB_DB, "SELECT * FROM task_cards")) == 2, [th1, th2])

    board = hub.list_task_board()
    bp = Path(board["board_dir"])
    idx_text = (bp / "index.md").read_text(encoding="utf-8")
    wb_text = (bp / "workbuddy.md").read_text(encoding="utf-8")
    card_doc = bp / "tasks" / f"{th1}.md"
    ck("B3_board_files_and_counts",
       board["total_tasks"] == 2 and board["counts"]["done"] == 2
       and board["counts_by_platform"].get("workbuddy") == 1 and board["counts_by_platform"].get("qoder_cn") == 1
       and "整理本周周报" in idx_text and "修复登录接口" in idx_text
       and "WorkBuddy" in wb_text and "已完成" in wb_text and card_doc.exists(),
       {"counts": board["counts"], "files": sorted(p.name for p in bp.rglob("*"))})

    s1 = hub.search_tasks("周报")
    s2 = hub.search_tasks("登录接口", platform="qoder_cn")
    s3 = hub.search_tasks("完全不存在关键词xyz")
    ck("B4_search_tasks",
       s1["total_matches"] >= 1 and s1["tasks"][0]["thread_id"] == th1 and s1["tasks"][0]["score"] > 0
       and s2["total_matches"] >= 1 and s2["tasks"][0]["thread_id"] == th2
       and s3["total_matches"] == 0,
       {"周报": s1["total_matches"], "接口": s2["total_matches"], "none": s3["total_matches"]})

    detail = hub.get_task_card(thread_id=th1)
    detail_by_task = hub.get_task_card(task_id=d1["task_id"])
    ck("B5_get_task_card_paths_and_doc",
       detail["card"]["thread_id"] == th1 and detail["card"]["status"] == "done"
       and any(a["path"] == str(art_path) and a["exists"] for a in detail["artifacts"])
       and "日终总结归档" in detail["doc_text"] and "周报.md" in detail["doc_text"]
       and detail_by_task["card"]["thread_id"] == th1 and Path(detail["doc_path"]).exists(),
       {"artifacts": detail["artifacts"], "doc_path": detail["doc_path"]})

    # ---------- C. 待确认问题持久化 ----------
    ask = hubm.call_tool(hub, "ask_task_clarification", {
        "question": "你说的是 WorkBuddy 今天做的《整理本周周报》吗？",
        "candidate_thread_ids": [th1, th2]})
    ck("C1_ask_persisted_with_candidates",
       ask.get("ok") and ask.get("id") and len(ask.get("candidates") or []) == 2
       and ask["candidates"][0]["title"].startswith("整理本周周报"),
       ask)
    hub2 = hubm.Hub(HUB_DB)
    board2 = hub2.list_task_board()
    pc = board2.get("pending_clarification") or {}
    ck("C2_pending_visible_across_hub_instance",
       pc.get("id") == ask["id"] and "整理本周周报" in pc.get("question", ""),
       pc)
    clr = hub2.clear_task_clarification()
    ck("C3_clear_clarification", clr.get("cleared") == 1 and hub.list_task_board().get("pending_clarification") is None, clr)
    hub.ask_task_clarification("过期测试问题？", [th1])
    _exec(HUB_DB, "UPDATE task_clarifications SET expires_at=? WHERE resolved=0", (1,))
    ck("C4_expired_clarification_ignored", hub.get_pending_clarification() is None,
       _sql(HUB_DB, "SELECT id,resolved FROM task_clarifications ORDER BY id DESC LIMIT 1"))

    # ---------- D. 审批拒绝/取消状态同步 ----------
    d3 = hubm.call_tool(hub, "dispatch_task", {
        "platform": "doubao", "prompt": "高风险测试：发送邮件给客户", "session": "new", "risk": "high"})
    th3 = d3["thread_id"]
    c3 = _sql(HUB_DB, "SELECT status FROM task_cards WHERE thread_id=?", (th3,))[0]["status"]
    from app.assistant import hub_bridge
    rej = hub_bridge.decide_approval(d3["task_id"], "reject", "p9 test")
    c4 = _sql(HUB_DB, "SELECT status FROM task_cards WHERE thread_id=?", (th3,))[0]["status"]
    ck("D1_reject_syncs_card_status",
       d3["status"] == "waiting_approval" and c3 == "waiting_approval"
       and rej.get("status") == "cancelled" and c4 == "cancelled",
       {"before": c3, "after": c4, "rej": rej})
    _exec(HUB_DB, "UPDATE tasks SET status='failed' WHERE id=?", (d2["task_id"],))
    b_after = hub.list_task_board()
    ck("D2_external_status_refresh",
       any(t["thread_id"] == th2 and t["status"] == "failed" for t in b_after["tasks"]),
       [t["status"] for t in b_after["tasks"]])

    # ---------- E. 跨天归档 + 新子会话 ----------
    # 冻结日期环境下把首任务时间戳对齐到“昨天”，模拟真实跨天
    _exec(HUB_DB, "UPDATE tasks SET created_at=?, updated_at=? WHERE id=?",
          (_day_ms("2026-12-19"), _day_ms("2026-12-19"), d1["task_id"]))
    old_sessions = _sql(HUB_DB, "SELECT COUNT(*) n FROM sessions")[0]["n"]
    os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-20"
    os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-20"
    hub3 = hubm.Hub(HUB_DB)
    old_turns = _sql(HUB_DB, "SELECT COUNT(*) n FROM task_turns WHERE thread_id=? AND day_key='2026-12-19'",
                     (th1,))[0]["n"]
    sums = _sql(HUB_DB, "SELECT * FROM task_day_summaries WHERE thread_id=? AND day_key='2026-12-19'", (th1,))
    card_after = _sql(HUB_DB, "SELECT summary FROM task_cards WHERE thread_id=?", (th1,))[0]
    doc_after = (BOARD_DIR / "tasks" / f"{th1}.md").read_text(encoding="utf-8")
    ck("E1_yesterday_compacted_and_raw_turns_pruned",
       old_turns == 0 and len(sums) == 1 and "工作台反馈" in sums[0]["summary"]
       and "MOCK:workbuddy" in sums[0]["summary"] and "周报.md" in sums[0]["summary"]
       and card_after["summary"] and "2026-12-19" in doc_after and "日终总结归档" in doc_after,
       {"old_turns": old_turns, "summary": sums[0]["summary"][:300], "card_summary": card_after["summary"][:160]})

    old_sid = _sql(HUB_DB, "SELECT session_id FROM tasks WHERE id=?", (d1["task_id"],))[0]["session_id"]
    r1 = hub3.resume_task(d1["task_id"], "再加一列本月合计")
    new_row = _sql(HUB_DB, "SELECT * FROM tasks WHERE id=?", (r1["task_id"],))[0]
    new_turns = _sql(HUB_DB, "SELECT role,content,day_key FROM task_turns WHERE task_id=? ORDER BY id",
                     (r1["task_id"],))
    new_sessions = _sql(HUB_DB, "SELECT COUNT(*) n FROM sessions")[0]["n"]
    ck("E2_cross_day_resume_rotates_session_with_card_handoff",
       r1.get("session_rotated") is True and r1["thread_id"] == th1 and r1["session_id"] != old_sid
       and new_row["parent_task_id"] == d1["task_id"] and new_row["thread_id"] == th1
       and "【跨天任务卡接续】" in new_row["prompt"] and str(art_path) in new_row["prompt"]
       and "2026-12-19" in new_row["prompt"] and "再加一列本月合计" in new_row["prompt"]
       and new_sessions == old_sessions + 1
       and any(t["role"] == "instruction" and t["content"] == "再加一列本月合计" for t in new_turns),
       {"new_task": new_row["id"], "old_sid": old_sid, "new_sid": r1["session_id"],
        "prompt_head": new_row["prompt"][:220], "turns": new_turns})

    r2 = hub3.resume_task(r1["task_id"], "同一天再改一下标题")
    ck("E3_same_day_resume_reuses_session",
       r2.get("session_rotated") is False and r2["session_id"] == r1["session_id"]
       and r2["thread_id"] == th1 and r2["resumed_from"] == r1["task_id"],
       {"sid": r2["session_id"], "rotated": r2.get("session_rotated")})

    # 日终总结后再次跨天，任务卡保留多天归档
    os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-21"
    os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-21"
    hub4 = hubm.Hub(HUB_DB)
    sums2 = _sql(HUB_DB, "SELECT day_key FROM task_day_summaries WHERE thread_id=? ORDER BY day_key", (th1,))
    ck("E4_multi_day_summaries_kept",
       [s["day_key"] for s in sums2] == ["2026-12-19", "2026-12-20"],
       [s["day_key"] for s in sums2])

    # ---------- F. 总管按天轮换 + 总板/待确认注入 + 提示词兼容 ----------
    from app import settings_store
    from app.assistant import lead
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-20"
    os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-20"
    hub.ask_task_clarification("你说的是《整理本周周报》这个任务吗？", [th1])
    calls = []

    def fake_run(prompt: str, cwd: Path, remote: str):
        calls.append({"prompt": prompt, "remote": remote})
        return {"reply": f"总管回复{len(calls)}", "session_id": f"remote-day{len(calls)}",
                "is_error": False, "parse_failed": False}

    orig_run = lead._run_workbuddy
    lead._run_workbuddy = fake_run
    try:
        rr1 = lead.generate_reply("p9-sess", "第一句")
        c1 = calls[0]
        ck("F1_day1_fresh_prompt_with_board_and_clarification",
           c1["remote"] == "" and c1["prompt"].startswith(lead.ORCHESTRATOR_PROMPT[:20])
           and c1["prompt"].endswith("第一句")
           and "【任务总板】" in c1["prompt"] and "整理本周周报" in c1["prompt"]
           and "【待确认问题】" in c1["prompt"] and "整理本周周报》这个任务吗" in c1["prompt"]
           and lead.get_remote_session("p9-sess", "workbuddy") == "remote-day1",
           c1["prompt"][:400] + " ... " + c1["prompt"][-160:])
        rr2 = lead.generate_reply("p9-sess", "继续")
        c2 = calls[1]
        ck("F2_same_day_uses_reminder_remote_and_ends_user_text",
           c2["remote"] == "remote-day1" and c2["prompt"].startswith(lead.HUB_REMINDER)
           and c2["prompt"].endswith("继续") and "【任务总板】" in c2["prompt"],
           c2["prompt"][:240])
        # 用户确认后清除待确认
        hub.clear_task_clarification()
        ck("F3_clear_after_confirm", hub.list_task_board().get("pending_clarification") is None)

        os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-21"
        os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-21"
        old_remote_next_day = lead.get_remote_session("p9-sess", "workbuddy")
        rr3 = lead.generate_reply("p9-sess", "新一天")
        c3 = calls[2]
        stored_rows = _sql(Path(app_cfg.db_path),
                           "SELECT deskpet_session_id,remote_session_id FROM assistant_lead_sessions "
                           "WHERE lead='workbuddy' AND deskpet_session_id LIKE 'p9-sess::%'")
        ck("F4_next_day_starts_new_control_session",
           old_remote_next_day == "" and c3["remote"] == ""
           and not c3["prompt"].startswith(lead.HUB_REMINDER)
           and c3["prompt"].endswith("新一天")
           and lead.get_remote_session("p9-sess", "workbuddy") == "remote-day3"
           and len(stored_rows) == 1 and stored_rows[0]["deskpet_session_id"].endswith("2026-12-21"),
           {"old_remote_next_day": old_remote_next_day, "remote_arg": c3["remote"], "rows": stored_rows})
    finally:
        lead._run_workbuddy = orig_run

    p = lead.ORCHESTRATOR_PROMPT
    ck("F5_prompt_regression_and_new_rules",
       "files=[本地文件绝对路径]" in p and "resume_task(task_id, prompt, files=[...])" in p
       and "5 个附件" in p and "80MB" in p and "不能替用户批准" in p and "approve_task" not in p
       and "【本轮窗口附件】" in p and "list_artifacts(task_id)" in p and "最多列 6 个" in p
       and all(k in p for k in ("search_tasks", "get_task_card", "ask_task_clarification",
                                "clear_task_clarification", "list_task_board", "不要每轮改写任务总结")),
       "prompt_len=%d" % len(p))

    # ---------- G. 桌宠极简任务登记 ----------
    from app.assistant import task_memory
    from app.core import context as ctx_mod
    from app.memory import store as msg_store
    # 定位临时 deskpet 数据库（config.data_dir 在 APPDATA 下）
    desk_db = Path(app_cfg.db_path)
    sync_n = task_memory.sync_task_ledger()
    rows = _sql(desk_db, "SELECT * FROM assistant_task_ledger ORDER BY thread_id")
    cols = {r["name"] for r in _sql(desk_db, "PRAGMA table_info(assistant_task_ledger)")}
    ck("G1_ledger_only_minimal_fields",
       sync_n >= 2 and cols == {"thread_id", "platform", "title", "status", "status_label",
                                "started_day", "updated_at", "synced_at"}
       and any(r["thread_id"] == th1 and "周报" in r["title"] for r in rows)
       and all("goal" not in r and "summary" not in r for r in rows),
       {"sync_n": sync_n, "cols": sorted(cols), "rows": rows[:3]})
    block = task_memory.ledger_block(20)
    ck("G2_ledger_block_is_compact_and_no_details",
       "【工作任务登记·只记状态】" in block
       and "整理本周周报" in block and "WorkBuddy" in block
       and ("已完成" in block or "进行中" in block)
       and "不要编" in block and str(art_path) not in block and "周报内容" not in block and "MOCK:" not in block,
       block[:400])
    msg_store.create_session("p9-chat")
    msg_store.save_message("p9-chat", "user", "在吗")
    msgs = ctx_mod.build_messages("p9-chat", degraded=True)
    sys_text = msgs[0]["content"] if msgs else ""
    ck("G3_context_injects_ledger",
       "【工作任务登记·只记状态】" in sys_text and "整理本周周报" in sys_text,
       "sys_len=%d" % len(sys_text))

    try:
        hub.conn.close()
        hub2.conn.close()
        hub3.conn.close()
        hub4.conn.close()
    except Exception:
        pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p9_tasks_verification_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "passed": passed, "total": len(RESULTS), "failed": len(failed), "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"P9_RESULT {passed}/{len(RESULTS)} failed={len(failed)} -> {out_path}")
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())