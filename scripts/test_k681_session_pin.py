"""K681 专项验收：AI 管家会话按任务线程精准钉住（同一任务不再每说一句开一个新窗口）。

隔离环境（临时 APPDATA / DB / Hub / 工作区 / boards，绝不碰生产库与真实登录态）。覆盖：
A. sessions 新列 schema、旧库自动迁移、旧会话行保留
B. 新任务自动建会话并记住“为哪个任务而开”（thread_id/task_title/opened_task_id/last_task_id）
C. 同一任务多轮续派（task_ref=thread_id 或任一 task_id，含习惯性传 session="new"）复用同一会话；
   force_new 轮换新会话、轮换后后续续派用新会话；call_tool 透传 task_ref/force_new
D. 跨任务串台保护：未知 task_ref、task_ref 与 _thread_id/parent 冲突、显式 session 借用他任务会话、
   同线程换平台新开且回原平台复用原会话
E. resume_task 同天复用、跨天轮换一次后同天复用；旧版本无绑定会话被本次任务收养后可自动复用
F. list_sessions 字段与按任务/线程查询；get_task_card 的 session/sessions 字段与任务卡 Markdown
   「会话绑定任务」行；缺会话行容错；list_task_board 行的会话字段
G. TOOL_DEFS 新参数与描述；hub_bridge.task_board_rows / board_prompt_text 带会话号与新用法；
   lead ORCHESTRATOR_PROMPT / HUB_REMINDER 新口径与旧回归子串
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k681-"))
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
DAY2 = (_dt.date.fromisoformat(DAY1) + _dt.timedelta(days=1)).isoformat()
os.environ["WORKBENCH_HUB_TODAY"] = DAY1
os.environ["DESKPET_ASSISTANT_TODAY"] = DAY1


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_k681_hub", str(HUB_SCRIPT))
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


def _one(db_path: Path, sql: str, args: tuple = ()) -> dict:
    rows = _sql(db_path, sql, args)
    return rows[0] if rows else {}


def _count(db_path: Path, table: str) -> int:
    return int(_one(db_path, f"SELECT COUNT(*) n FROM {table}").get("n", 0))


def _day_ms(day: str) -> int:
    return int(_dt.datetime.strptime(day, "%Y-%m-%d").replace(hour=12).timestamp() * 1000)


def _raises(fn, needle: str) -> tuple[bool, str]:
    try:
        fn()
    except ValueError as e:
        return needle in str(e), str(e)
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    return False, "no-error"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    hubm = _load_hub()
    tools = {t["name"]: t for t in hubm.TOOL_DEFS}

    # ---------- A. schema / 旧库迁移 ----------
    dt_schema = tools["dispatch_task"]["inputSchema"]["properties"]
    ck("A1_tool_schema_new_params",
       "task_ref" in dt_schema and "force_new" in dt_schema
       and dt_schema["session"].get("default") == "auto"
       and "task_ref" in tools["dispatch_task"]["description"]
       and "force_new" in tools["dispatch_task"]["description"]
       and "复用" in tools["dispatch_task"]["description"]
       and "task_title" in tools["list_sessions"]["description"]
       and "会话" in tools["get_task_card"]["description"],
       {"dispatch_props": sorted(dt_schema.keys())})

    old_db = TMP / "k681-old-hub.sqlite3"
    conn = sqlite3.connect(str(old_db))
    conn.executescript("""
      CREATE TABLE sessions(
        session_id TEXT PRIMARY KEY, platform TEXT NOT NULL, alias TEXT DEFAULT '', title TEXT DEFAULT '',
        cwd TEXT DEFAULT '', remote_session_id TEXT DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
      );
      INSERT INTO sessions(session_id,platform,alias,title,cwd,remote_session_id,created_at,updated_at)
      VALUES('sess_old_pre','workbuddy','','旧版会话','','',1700000000000,1700000000000);
    """)
    conn.commit()
    conn.close()
    old_hub = hubm.Hub(old_db)
    old_scols = {r["name"] for r in _sql(old_db, "PRAGMA table_info(sessions)")}
    old_rows = old_hub.list_sessions("workbuddy")["sessions"]
    ck("A2_old_sessions_table_migrates_with_new_columns",
       {"thread_id", "task_title", "opened_task_id", "last_task_id", "reuse_count"} <= old_scols
       and len(old_rows) == 1 and old_rows[0]["session_id"] == "sess_old_pre"
       and old_rows[0]["thread_id"] == "" and old_rows[0]["task_title"] == ""
       and old_rows[0]["reuse_count"] == 0 and old_rows[0]["remote_ready"] is False
       and old_rows[0]["task_count"] == 0 and old_rows[0]["title"] == "旧版会话",
       {"scols": sorted(old_scols), "rows": old_rows})
    old_hub.conn.close()

    hub = hubm.Hub(HUB_DB)
    fresh_scols = {r["name"] for r in _sql(HUB_DB, "PRAGMA table_info(sessions)")}
    ck("A3_fresh_sessions_schema_has_binding_columns",
       {"thread_id", "task_title", "opened_task_id", "last_task_id", "reuse_count"} <= fresh_scols,
       sorted(fresh_scols))

    # ---------- B. 新任务绑定 ----------
    # K682 起项目名默认裁剪为“动作+对象”短名：prompt 仍是完整原话，task_title/session_task_title 用短名
    prompt1 = "整理本周周报并生成周报.md"
    title1 = "整理本周周报"
    r1 = hubm.call_tool(hub, "dispatch_task", {"platform": "workbuddy", "prompt": prompt1, "risk": "low"})
    tid1, sid1 = r1["task_id"], r1["session_id"]
    s1 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    card1 = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (tid1,))
    ck("B1_new_task_creates_session_bound_to_task",
       sid1.startswith("sess_") and r1["thread_id"] == tid1
       and r1["session_reused"] is False and r1["session_opened_for_task_id"] == tid1
       and r1["session_task_title"] == title1 and r1["session_reused_from_task_id"] == ""
       and s1.get("platform") == "workbuddy" and s1.get("thread_id") == tid1
       and s1.get("task_title") == title1 and s1.get("opened_task_id") == tid1
       and s1.get("last_task_id") == tid1 and int(s1.get("reuse_count") or 0) == 0
       and card1.get("session_id") == sid1,
       {"r1": r1, "s1": s1})
    # 首次派发后任务卡应已自动落盘并带会话绑定行（无需手动刷新）
    doc0 = (BOARD_DIR / "tasks" / f"{tid1}.md").read_text(encoding="utf-8", errors="replace")
    ck("B2_first_dispatch_auto_renders_card_binding",
       "会话绑定任务" in doc0 and f"为任务 {tid1} 而开" in doc0 and "已复用 0 次" in doc0
       and f"最近 session_id：{sid1}" in doc0,
       doc0[:360])

    # 重新渲染任务卡并核对绑定行
    hub._render_card_doc(tid1)
    doc1 = (BOARD_DIR / "tasks" / f"{tid1}.md").read_text(encoding="utf-8", errors="replace")
    ck("B3_card_doc_shows_opened_task_and_session",
       "会话绑定任务" in doc1 and f"《{title1}》" in doc1 and f"为任务 {tid1} 而开" in doc1
       and "已复用 0 次" in doc1 and "远程会话 未建立" in doc1 and f"最近 session_id：{sid1}" in doc1,
       doc1[:420])

    # ---------- C. 同一任务多轮续派复用同一会话 ----------
    r2 = hub.dispatch_task("workbuddy", "把周报里第二段改短一点", task_ref=tid1)
    s1b = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    ck("C1_task_ref_by_thread_reuses_session",
       r2["session_id"] == sid1 and r2["thread_id"] == tid1 and r2["session_reused"] is True
       and r2["session_opened_for_task_id"] == tid1 and r2["session_reused_from_task_id"] == tid1
       and r2["session_task_title"] == title1
       and _one(HUB_DB, "SELECT session_id FROM tasks WHERE id=?", (r2["task_id"],)).get("session_id") == sid1
       and _count(HUB_DB, "sessions") == 1
       and s1b.get("opened_task_id") == tid1 and s1b.get("last_task_id") == r2["task_id"]
       and int(s1b.get("reuse_count") or 0) == 1 and s1b.get("task_title") == title1,
       {"r2": r2, "s": s1b})

    r3 = hub.dispatch_task("workbuddy", "再补一个下阶段计划", session="new", task_ref=r2["task_id"])
    s1c = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    ck("C2_session_new_habit_still_reuses_when_task_ref_given",
       r3["session_id"] == sid1 and r3["thread_id"] == tid1 and r3["session_reused"] is True
       and r3["session_opened_for_task_id"] == tid1 and r3["session_reused_from_task_id"] == r2["task_id"]
       and r3["session_task_title"] == title1 and _count(HUB_DB, "sessions") == 1
       and s1c.get("opened_task_id") == tid1 and s1c.get("last_task_id") == r3["task_id"]
       and int(s1c.get("reuse_count") or 0) == 2,
       {"r3": r3, "s": s1c})

    r4 = hub.dispatch_task("workbuddy", "换个新窗口重做排版", task_ref=tid1, force_new=True)
    sid4 = r4["session_id"]
    s4 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid4,))
    ck("C3_force_new_rotates_session_but_keeps_thread",
       sid4 != sid1 and r4["thread_id"] == tid1 and r4["session_reused"] is False
       and r4["session_opened_for_task_id"] == r4["task_id"] and r4["session_reused_from_task_id"] == ""
       and r4["session_task_title"] == title1
       and s4.get("thread_id") == tid1 and s4.get("task_title") == title1
       and s4.get("opened_task_id") == r4["task_id"] and s4.get("last_task_id") == r4["task_id"]
       and int(s4.get("reuse_count") or 0) == 0
       and _one(HUB_DB, "SELECT session_id FROM task_cards WHERE thread_id=?", (tid1,)).get("session_id") == sid4
       and _count(HUB_DB, "sessions") == 2,
       {"r4": r4, "s4": s4})

    r5 = hub.dispatch_task("workbuddy", "新窗口里再改一下标题", task_ref=tid1)
    s4b = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid4,))
    ck("C4_after_rotation_auto_picks_new_session",
       r5["session_id"] == sid4 and r5["session_reused"] is True
       and r5["session_opened_for_task_id"] == r4["task_id"]
       and r5["session_reused_from_task_id"] == r4["task_id"]
       and r5["session_task_title"] == title1 and _count(HUB_DB, "sessions") == 2
       and int(s4b.get("reuse_count") or 0) == 1 and s4b.get("last_task_id") == r5["task_id"],
       {"r5": r5, "s4": s4b})

    r6 = hubm.call_tool(hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "再开一个窗口做备选稿", "task_ref": tid1, "force_new": True})
    sid6 = r6["session_id"]
    r7 = hub.dispatch_task("workbuddy", "备选稿继续补充一页", task_ref=tid1)
    ck("C5_call_tool_passes_task_ref_and_force_new",
       sid6 not in (sid1, sid4) and r6["thread_id"] == tid1 and r6["session_reused"] is False
       and r7["session_id"] == sid6 and r7["session_reused"] is True
       and r7["session_opened_for_task_id"] == r6["task_id"]
       and r7["session_reused_from_task_id"] == r6["task_id"]
       and _count(HUB_DB, "sessions") == 3,
       {"r6": r6, "r7": r7})

    # ---------- D. 跨任务串台保护 / 跨平台 ----------
    d1 = hub.dispatch_task("workbuddy", "独立任务：整理报销单", session="auto")
    tidB = d1["thread_id"]
    sidB = d1["session_id"]
    ck("D1_independent_task_gets_own_session",
       tidB == d1["task_id"] and tidB != tid1 and sidB not in (sid1, sid4, sid6)
       and d1["session_reused"] is False and d1["session_opened_for_task_id"] == d1["task_id"]
       and _one(HUB_DB, "SELECT thread_id FROM sessions WHERE session_id=?", (sidB,)).get("thread_id") == tidB,
       {"d1": d1})

    n_tasks, n_sess = _count(HUB_DB, "tasks"), _count(HUB_DB, "sessions")
    ok_m1, msg_m1 = _raises(
        lambda: hub.dispatch_task("workbuddy", "串台测试1", task_ref=tid1, _thread_id=tidB), "TASK_REF_MISMATCH")
    d2 = hub.dispatch_task("workbuddy", "B 线程第二步", task_ref=tidB)
    ok_m2, msg_m2 = _raises(
        lambda: hub.dispatch_task("workbuddy", "串台测试2", task_ref=tid1, parent_task_id=d2["task_id"]),
        "TASK_REF_MISMATCH")
    ck("D2_task_ref_conflict_rejected_without_side_effects",
       ok_m1 and ok_m2 and d2["session_id"] == sidB and d2["session_reused"] is True
       and _count(HUB_DB, "tasks") == n_tasks + 1 and _count(HUB_DB, "sessions") == n_sess,
       {"m1": msg_m1, "m2": msg_m2})

    n_tasks = _count(HUB_DB, "tasks")
    ok_u1, msg_u1 = _raises(
        lambda: hub.dispatch_task("workbuddy", "未知任务", task_ref="task_does_not_exist_k681"), "TASK_NOT_FOUND")
    ok_u2, msg_u2 = _raises(
        lambda: hub.dispatch_task("workbuddy", "把会话当任务", task_ref=sid1), "TASK_REF_NOT_TASK")
    ck("D3_unknown_or_session_task_ref_rejected",
       ok_u1 and ok_u2 and _count(HUB_DB, "tasks") == n_tasks,
       {"u1": msg_u1, "u2": msg_u2})

    n_tasks = _count(HUB_DB, "tasks")
    ok_x1, msg_x1 = _raises(
        lambda: hub.dispatch_task("workbuddy", "借用 A 的会话", session=sid1), "SESSION_TASK_MISMATCH")
    ok_x2, msg_x2 = _raises(
        lambda: hub.dispatch_task("workbuddy", "再借一次", session=sid1, parent_task_id=d2["task_id"]),
        "SESSION_TASK_MISMATCH")
    rA = hub.dispatch_task("workbuddy", "圈定回原任务会话", session=sid1, task_ref=tid1)
    ck("D4_foreign_session_id_rejected_same_thread_explicit_allowed",
       ok_x1 and ok_x2 and _count(HUB_DB, "tasks") == n_tasks + 1
       and rA["session_id"] == sid1 and rA["session_reused"] is True
       and rA["session_opened_for_task_id"] == tid1 and rA["thread_id"] == tid1
       and rA["session_task_title"] == title1,
       {"x1": msg_x1, "x2": msg_x2, "rA": rA})

    q1 = hub.dispatch_task("qoder_cn", "用千问继续检查这份周报", task_ref=tid1)
    sidQ = q1["session_id"]
    sQ = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sidQ,))
    card_q = _one(HUB_DB, "SELECT * FROM task_cards WHERE thread_id=?", (tid1,))
    ck("D5_same_thread_other_platform_opens_own_session",
       sidQ not in (sid1, sid4, sid6) and q1["thread_id"] == tid1 and q1["session_reused"] is False
       and sQ.get("platform") == "qoder_cn" and sQ.get("thread_id") == tid1
       and sQ.get("opened_task_id") == q1["task_id"] and sQ.get("task_title") == title1
       and card_q.get("platform") == "qoder_cn" and card_q.get("session_id") == sidQ,
       {"q1": q1, "sQ": sQ})

    w8 = hub.dispatch_task("workbuddy", "切回小布继续", task_ref=tid1)
    q2 = hub.dispatch_task("qoder_cn", "千问再补一句", task_ref=tid1)
    # 切回小布：最近一次用过的 workbuddy 绑定会话是刚显式盯回的 sid1（不是最新创建的 sid6）
    ck("D6_switch_back_to_platform_reuses_its_own_session",
       w8["session_id"] == sid1 and w8["session_reused"] is True
       and w8["session_opened_for_task_id"] == tid1
       and w8["session_reused_from_task_id"] == rA["task_id"]
       and w8["session_task_title"] == title1
       and q2["session_id"] == sidQ and q2["session_reused"] is True
       and q2["session_opened_for_task_id"] == q1["task_id"]
       and q2["session_reused_from_task_id"] == q1["task_id"]
       and _count(HUB_DB, "sessions") == 5,
       {"w8": w8, "q2": q2})

    # ---------- E. resume_task / 跨天轮换 / 旧会话收养 ----------
    e1 = hub.resume_task(w8["task_id"], "这轮再补一句")
    s1e = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid1,))
    ck("E1_same_day_resume_reuses_bound_session",
       e1["session_id"] == sid1 and e1["session_reused"] is True and e1["session_rotated"] is False
       and e1["thread_id"] == tid1 and e1["resumed_from"] == w8["task_id"]
       and e1["session_opened_for_task_id"] == tid1
       and e1["session_reused_from_task_id"] == w8["task_id"]
       and int(s1e.get("reuse_count") or 0) == 5 and s1e.get("last_task_id") == e1["task_id"],
       {"e1": e1, "s1": s1e})

    os.environ["WORKBENCH_HUB_TODAY"] = DAY2
    os.environ["DESKPET_ASSISTANT_TODAY"] = DAY2
    e2 = hub.resume_task(e1["task_id"], "第二天继续")
    sid9 = e2["session_id"]
    s9 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid9,))
    ck("E2_cross_day_resume_rotates_once_and_binds_new_session",
       e2["session_rotated"] is True and e2["session_reused"] is False and sid9 != sid6
       and e2["thread_id"] == tid1 and e2["session_opened_for_task_id"] == e2["task_id"]
       and e2["session_task_title"] == title1 and s9.get("thread_id") == tid1
       and s9.get("opened_task_id") == e2["task_id"] and s9.get("task_title") == title1
       and int(s9.get("reuse_count") or 0) == 0
       and _one(HUB_DB, "SELECT thread_id FROM sessions WHERE session_id=?", (sid1,)).get("thread_id") == tid1
       and _count(HUB_DB, "sessions") == 6,
       {"e2": e2, "s9": s9, "n_sessions": _count(HUB_DB, "sessions")})

    # 回到任务创建当天（现在与 old_day 同天）：跨天轮换出来的新会话应被同天续写直接复用
    os.environ["WORKBENCH_HUB_TODAY"] = DAY1
    os.environ["DESKPET_ASSISTANT_TODAY"] = DAY1
    e3 = hub.resume_task(e2["task_id"], "轮换后再补一句")
    s9b = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (sid9,))
    ck("E3_same_day_after_rotation_reuses_new_session",
       e3["session_id"] == sid9 and e3["session_reused"] is True and e3["session_rotated"] is False
       and e3["session_opened_for_task_id"] == e2["task_id"]
       and e3["session_reused_from_task_id"] == e2["task_id"]
       and int(s9b.get("reuse_count") or 0) == 1 and s9b.get("last_task_id") == e3["task_id"]
       and _count(HUB_DB, "sessions") == 6,
       {"e3": e3, "s9": s9b})

    legacy_sid = "sess_k681legacy"
    now_ms = int(time.time() * 1000)
    hub.conn.execute(
        "INSERT INTO sessions(session_id,platform,alias,title,cwd,remote_session_id,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (legacy_sid, "workbuddy", "", "旧版留下的会话", str(TMP / "ws-legacy"), "", now_ms, now_ms))
    hub.conn.commit()
    L1 = hub.dispatch_task("workbuddy", "旧会话接手续写周报", session=legacy_sid)
    tidL = L1["thread_id"]
    sL = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (legacy_sid,))
    ck("E4_legacy_unbound_session_adopted_by_task",
       tidL == L1["task_id"] and L1["session_id"] == legacy_sid and L1["thread_id"] == tidL
       and L1["session_reused"] is True and L1["session_opened_for_task_id"] == L1["task_id"]
       and L1["session_task_title"] == "旧会话接手续写周报"
       and sL.get("thread_id") == tidL and sL.get("task_title") == "旧会话接手续写周报"
       and sL.get("opened_task_id") == L1["task_id"] and sL.get("last_task_id") == L1["task_id"]
       and int(sL.get("reuse_count") or 0) == 1 and sL.get("title") == "旧版留下的会话",
       {"L1": L1, "sL": sL})

    L2 = hub.dispatch_task("workbuddy", "旧会话第二步", task_ref=tidL)
    sL2 = _one(HUB_DB, "SELECT * FROM sessions WHERE session_id=?", (legacy_sid,))
    ck("E5_adopted_legacy_session_reused_automatically",
       L2["session_id"] == legacy_sid and L2["session_reused"] is True
       and L2["session_opened_for_task_id"] == L1["task_id"]
       and L2["session_reused_from_task_id"] == L1["task_id"]
       and L2["session_task_title"] == "旧会话接手续写周报"
       and int(sL2.get("reuse_count") or 0) == 2
       and _count(HUB_DB, "sessions") == 7,
       {"L2": L2, "sL2": sL2})

    # ---------- F. list_sessions / get_task_card / 任务卡 / 总板行 ----------
    ls = hub.list_sessions("workbuddy", "")
    ls_q = hub.list_sessions("qoder_cn", "")
    rows_by_sid = {r["session_id"]: r for r in ls["sessions"]}
    rows_by_sid_q = {r["session_id"]: r for r in ls_q["sessions"]}
    need_keys = {"session_id", "platform", "alias", "title", "task_title", "thread_id", "opened_task_id",
                 "last_task_id", "cwd", "remote_session_id", "remote_ready", "reuse_count",
                 "task_count", "created_at", "updated_at"}
    r9 = rows_by_sid.get(sid9, {})
    ck("F1_list_sessions_exposes_task_binding_fields",
       need_keys <= set((ls["sessions"][0] if ls["sessions"] else {}).keys())
       and r9.get("thread_id") == tid1 and r9.get("task_title") == title1
       and r9.get("opened_task_id") == e2["task_id"] and r9.get("last_task_id") == e3["task_id"]
       and r9.get("reuse_count") == 1 and r9.get("task_count") == 2
       and r9.get("remote_ready") is False
       and rows_by_sid_q.get(sidQ, {}).get("platform") == "qoder_cn"
       and rows_by_sid_q.get(sidQ, {}).get("opened_task_id") == q1["task_id"]
       and rows_by_sid_q.get(sidQ, {}).get("reuse_count") == 1
       and rows_by_sid_q.get(sidQ, {}).get("task_count") == 2,
       {"sid9": r9, "sidQ": rows_by_sid_q.get(sidQ)})

    q_title = hub.list_sessions("workbuddy", "整理本周周报")
    q_thread = hub.list_sessions("workbuddy", tid1)
    q_task = hub.list_sessions("workbuddy", e2["task_id"])
    q_none = hub.list_sessions("workbuddy", "绝对不存在的关键词k681")
    ck("F2_list_sessions_query_by_title_thread_and_task",
       sid9 in {r["session_id"] for r in q_title["sessions"]}
       and {sid1, sid4, sid6, sid9} <= {r["session_id"] for r in q_thread["sessions"]}
       and [r["session_id"] for r in q_task["sessions"]] == [sid9]
       and q_none["sessions"] == []
       and all(r["thread_id"] == tid1 for r in q_thread["sessions"]),
       {"q_title": [r["session_id"] for r in q_title["sessions"]],
        "q_thread": [r["session_id"] for r in q_thread["sessions"]],
        "q_task": [r["session_id"] for r in q_task["sessions"]]})

    tc = hub.get_task_card(thread_id=tid1)
    cur = tc.get("session") or {}
    hist = tc.get("sessions") or []
    hist_ids = {r["session_id"] for r in hist}
    ck("F3_get_task_card_session_and_history",
       cur.get("session_id") == sid9 and cur.get("opened_task_id") == e2["task_id"]
       and cur.get("task_title") == title1 and cur.get("reuse_count") == 1
       and cur.get("thread_id") == tid1 and cur.get("task_count") == 2 and cur.get("remote_ready") is False
       and {sid1, sid4, sid6, sid9} <= hist_ids and len(hist) == 5
       and all("task_title" in r and "reuse_count" in r for r in hist),
       {"cur": cur, "hist_ids": sorted(hist_ids), "n": len(hist)})

    doc_tc = tc.get("doc_text") or ""
    doc_file = (BOARD_DIR / "tasks" / f"{tid1}.md").read_text(encoding="utf-8", errors="replace")
    ck("F4_task_card_doc_shows_session_binding",
       "会话绑定任务" in doc_tc and f"《{title1}》" in doc_tc
       and f"为任务 {e2['task_id']} 而开" in doc_tc and "已复用 1 次" in doc_tc
       and "本线程同平台共 4 个会话" in doc_tc and f"最近 session_id：{sid9}" in doc_tc
       and "会话绑定任务" in doc_file and doc_tc == doc_file,
       doc_tc[:520])

    tc_by_task = hub.get_task_card(task_id=e2["task_id"])
    orphan_th = "th_orphan_k681"
    hub.conn.execute(
        "INSERT INTO task_cards(thread_id,platform,title,goal,summary,status,root_task_id,latest_task_id,"
        "session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (orphan_th, "workbuddy", "孤儿卡片", "目标", "", "done", "", "", "sess_missing_k681", "",
         DAY1, "[]", "", now_ms, now_ms))
    hub.conn.commit()
    orphan = hub.get_task_card(orphan_th)
    ck("F5_get_task_card_tolerates_missing_or_orphan_session",
       (tc_by_task.get("session") or {}).get("session_id") == sid9
       and orphan.get("session") is None and orphan.get("sessions") == []
       and "会话绑定任务" in (orphan.get("doc_text") or "")
       and "会话记录缺失" in (orphan.get("doc_text") or ""),
       {"orphan_session": orphan.get("session"), "doc": (orphan.get("doc_text") or "")[:200]})
    hub.conn.execute("DELETE FROM task_cards WHERE thread_id=?", (orphan_th,))
    hub.conn.commit()

    board = hub.list_task_board("workbuddy", 50)
    bmap = {t["thread_id"]: t for t in board["tasks"]}
    bA, bB = bmap.get(tid1, {}), bmap.get(tidB, {})
    ck("F6_list_task_board_rows_include_session_fields",
       bA.get("session_task_title") == title1 and bA.get("session_thread_id") == tid1
       and bA.get("session_reuse_count") == 1 and bA.get("session_count") == 4
       and bA.get("latest_task_id") == e3["task_id"]
       and bB.get("session_task_title") == "独立任务：整理报销单"
       and bB.get("session_reuse_count") == 1 and bB.get("session_count") == 1,
       {"A": bA, "B": bB})

    # ---------- G. 提示词 / 总板注入 ----------
    from app.assistant import lead, hub_bridge
    op = lead.ORCHESTRATOR_PROMPT
    hr = lead.HUB_REMINDER
    ck("G1_lead_prompt_and_reminder_pin_session_to_task",
       all(k in op for k in ("task_ref=thread_id", "force_new=true", "绝不每说一句", "会话绑定任务",
                             "session=\"auto\"", "files=[本地文件绝对路径]",
                             "resume_task(task_id, prompt, files=[...])", "5 个附件", "80MB",
                             "不能替用户批准", "【本轮窗口附件】", "list_artifacts(task_id)",
                             "最多列 6 个", "不要每轮改写任务总结", "list_task_board"))
       and "approve_task" not in op and "session=\"new\" 或现有 session_id" not in op
       and all(k in hr for k in ("task_ref=thread_id", "禁止每句话", "force_new=true", "waiting_approval"))
       and "不能编造完成" in hr,
       {"op_len": len(op), "hr": hr})

    rows = hub_bridge.task_board_rows(50)
    rmap = {r["thread_id"]: r for r in rows}
    snap = hub_bridge.task_board_snapshot(12)
    smap = {r["thread_id"]: r for r in snap["recent"]}
    ck("G2_hub_bridge_rows_include_session_binding",
       rmap.get(tid1, {}).get("session_id") == sid9
       and rmap.get(tid1, {}).get("session_task_title") == title1
       and rmap.get(tid1, {}).get("session_reuse_count") == 1
       and smap.get(tid1, {}).get("session_id") == sid9
       and smap.get(tidB, {}).get("session_task_title") == "独立任务：整理报销单",
       {"rowA": rmap.get(tid1), "rowB": rmap.get(tidB)})

    bt = hub_bridge.board_prompt_text(12)
    ck("G3_board_prompt_text_shows_session_and_new_usage",
       "【任务总板】" in bt and f"｜会话 {sid9}" in bt and f"｜会话 {sidB}" in bt
       and "同一任务续派必须" in bt and "禁止每句话" in bt and "force_new=true" in bt
       and len(bt) <= 1600 and title1 in bt,
       {"len": len(bt), "text": bt[:700]})

    # 旧库只读兼容：task_board_rows 在缺绑定列时安全回落为空会话字段
    old_bridge_db = TMP / "k681-old-bridge.sqlite3"
    conn2 = sqlite3.connect(str(old_bridge_db))
    conn2.executescript("""
      CREATE TABLE sessions(session_id TEXT PRIMARY KEY, platform TEXT NOT NULL, alias TEXT DEFAULT '',
        title TEXT DEFAULT '', cwd TEXT DEFAULT '', remote_session_id TEXT DEFAULT '',
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT NOT NULL, session_id TEXT NOT NULL,
        parent_task_id TEXT DEFAULT '', prompt TEXT NOT NULL, cwd TEXT DEFAULT '', files_json TEXT DEFAULT '[]',
        status TEXT NOT NULL, requires_approval INTEGER DEFAULT 0, executor TEXT DEFAULT 'real',
        result TEXT DEFAULT '', error TEXT DEFAULT '', exit_code INTEGER DEFAULT 0,
        remote_session_id TEXT DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
      CREATE TABLE task_cards(thread_id TEXT PRIMARY KEY, platform TEXT NOT NULL, title TEXT DEFAULT '',
        goal TEXT DEFAULT '', summary TEXT DEFAULT '', status TEXT DEFAULT '', root_task_id TEXT DEFAULT '',
        latest_task_id TEXT DEFAULT '', session_id TEXT DEFAULT '', cwd TEXT DEFAULT '', day_key TEXT DEFAULT '',
        artifacts_json TEXT DEFAULT '[]', doc_path TEXT DEFAULT '', created_at INTEGER DEFAULT 0,
        updated_at INTEGER DEFAULT 0);
      INSERT INTO task_cards(thread_id,platform,title,status,latest_task_id,session_id,updated_at)
      VALUES('th_old_bridge','workbuddy','旧库任务','done','','sess_old',1700000000000);
    """)
    conn2.commit()
    conn2.close()
    old_env = os.environ.get("DESKPET_ASSISTANT_HUB_DB")
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(old_bridge_db)
    try:
        old_rows = hub_bridge.task_board_rows(10)
    finally:
        if old_env is not None:
            os.environ["DESKPET_ASSISTANT_HUB_DB"] = old_env
    ck("G4_hub_bridge_reads_old_db_without_binding_columns",
       len(old_rows) == 1 and old_rows[0]["thread_id"] == "th_old_bridge"
       and old_rows[0]["session_task_title"] == "" and old_rows[0]["session_reuse_count"] == 0
       and old_rows[0]["session_id"] == "",
       old_rows)

    # 大量任务时总板注入仍 ≤1600 字，且“同一任务续派/禁止每句话新开”的用法行不被截掉
    base_ms = int(time.time() * 1000) + 100000
    for i in range(20):
        hub.conn.execute(
            "INSERT INTO task_cards(thread_id,platform,title,goal,summary,status,root_task_id,latest_task_id,"
            "session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"th_k681_many_{i:02d}", "workbuddy",
             f"批量压力任务{i:02d}：整理一份很长的季度复盘材料并输出完整文档并附上全部数据明细和后续计划",
             "目标", "", "done", "", "", f"sess_many_{i:02d}", "", DAY1, "[]", "", base_ms + i, base_ms + i))
    hub.conn.commit()
    try:
        bt_many = hub_bridge.board_prompt_text(12)
    finally:
        hub.conn.execute("DELETE FROM task_cards WHERE thread_id LIKE 'th_k681_many_%'")
        hub.conn.commit()
    ck("G5_board_prompt_text_keeps_usage_within_budget_under_many_tasks",
       len(bt_many) <= 1600 and "【任务总板】共 23 个任务" in bt_many
       and "同一任务续派必须" in bt_many and "禁止每句话" in bt_many and "session 留空" in bt_many
       and "调用 list_task_board 查看）" in bt_many and "｜会话 sess_many_" in bt_many
       and bt_many.count("调用 list_task_board 查看）") == 1,
       {"len": len(bt_many), "tail": bt_many[-420:]})

    try:
        hub.conn.close()
    except Exception:
        pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"k681_session_pin_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "passed": passed, "total": len(RESULTS), "failed": len(failed), "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K681_RESULT {passed}/{len(RESULTS)} failed={len(failed)} -> {out_path}")
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())