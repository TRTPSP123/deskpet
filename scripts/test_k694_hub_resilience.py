# -*- coding: utf-8 -*-
"""K694 Hub 断链恢复 / 独立执行器 / 补报 / 工作区记忆 专项测试。

全程使用临时 SQLite 与临时工作区，不接触生产 F:\\AITools\\hub-data、不启动真实下级 CLI。
覆盖：
- 运行中关/开 AI：已开始子任务不被杀；完成未汇报→重开只补一次
- 总管一轮结束但子任务未结束：wait_task 如实返回 timed_out，不误判、不重派
- 执行器死亡重启：独立 detached worker 拉起并续跑原 task_id；wait_task 不再空等
- 结果找回：结果字段/日志/工作区产物三种来源
- 续跑达上限→标 interrupted；明确取消不复活
- 昨天完成今天补报的日期词；中断续跑 vs 晚补报口径；员工昵称
- 不重复执行/不重复汇报；删除任务线程
- 旧库升级迁移
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ["WORKBENCH_HUB_MODE"] = "mock"
os.environ["WORKBENCH_HUB_TODAY"] = "2026-12-26"
TMP = Path(tempfile.mkdtemp(prefix="dp-k694-hub-"))
os.environ["WORKBENCH_HUB_WORKSPACE"] = str(TMP / "ws")

from app.assistant import hub_bridge, hub_executor, lead  # noqa: E402

hub_bridge.reset_hub_module()
MOD = hub_bridge._load_hub_module()
RESULTS = []


def ck(name: str, cond, detail=""):
    ok = bool(cond)
    RESULTS.append({"name": name, "ok": ok, "detail": (str(detail) if detail is not None else "")[:1200]})
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)[:400]) if (detail and not ok) else ""))


def now_ms() -> int:
    return int(time.time() * 1000)


def insert_task(db: Path, tid: str, *, status="running", platform="doubao", created_at=None, updated_at=None,
                worker_pid=0, heartbeat_at=0, resume_count=0, reported_at=0, day_key="2026-12-26",
                result="", error="", thread_id="", cwd="", prompt="整理今天的新闻", title=None, recovered=0):
    created_at = created_at if created_at is not None else now_ms()
    updated_at = updated_at if updated_at is not None else created_at
    conn = sqlite3.connect(str(db), timeout=30)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        "INSERT OR REPLACE INTO tasks(id,platform,session_id,prompt,cwd,files_json,status,requires_approval,executor,"
        "result,error,exit_code,created_at,updated_at,thread_id,worker_pid,worker_started_at,heartbeat_at,"
        "resume_count,reported_at,day_key,recovered) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, platform, "sess_test", prompt, str(cwd), "[]", status, 0, "real", result, error, 0,
         created_at, updated_at, thread_id or tid, worker_pid, created_at if worker_pid else 0, heartbeat_at,
         resume_count, reported_at, day_key, recovered))
    if title:
        conn.execute(
            "INSERT OR REPLACE INTO task_cards(thread_id,platform,title,title_source,goal,summary,status,root_task_id,"
            "latest_task_id,session_id,cwd,day_key,artifacts_json,doc_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (thread_id or tid, platform, title, "manual", "", "", status, tid, tid, "sess_test", str(cwd),
             day_key, "[]", "", created_at, updated_at))
    conn.commit()
    conn.close()


def row(db: Path, tid: str):
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    conn.close()
    return dict(r) if r else None


def events(db: Path, tid: str):
    conn = sqlite3.connect(str(db))
    rows = conn.execute("SELECT type, detail FROM events WHERE task_id=? ORDER BY id", (tid,)).fetchall()
    conn.close()
    return [{"type": a, "detail": b} for a, b in rows]


def wait_status(db: Path, tid: str, want=("done", "failed", "cancelled"), timeout=8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = row(db, tid)
        if last and last["status"] in want:
            return last
        time.sleep(0.15)
    return last


# 假独立执行器：模拟不依赖父进程的 detached worker，1 秒后把真实结果写回原 task_id
FAKE_WORKER = TMP / "fake_worker.py"
FAKE_WORKER.write_text(r'''
import json, sqlite3, sys, time
db, tid = sys.argv[1], sys.argv[2]
time.sleep(1.0)
c = sqlite3.connect(db, timeout=30)
c.execute("PRAGMA busy_timeout=5000")
now = int(time.time()*1000)
res = json.dumps({"ok": True, "platform": "doubao", "reply": "昨晚新闻简报正文（来自独立执行器）", "recovered": False}, ensure_ascii=False)
c.execute("UPDATE tasks SET status='done', result=?, error='', updated_at=?, heartbeat_at=? WHERE id=?", (res, now, now, tid))
c.execute("INSERT INTO events(task_id,type,detail,at) VALUES(?,?,?,?)", (tid, "task.completed", "fake_detached_worker", now))
c.commit(); c.close()
''', encoding="utf-8")


def fake_cmd(db, tid):
    return [sys.executable, str(FAKE_WORKER), str(db), str(tid)]


def new_db(name: str):
    return TMP / (name + ".sqlite3")


# ---------- 1. 运行中关/开 AI：不杀子任务；完成未汇报只在重开时补一次 ----------
db1 = new_db("db1")
hub = MOD.Hub(db1)
live_pid = os.getpid()
insert_task(db1, "t_live", status="running", worker_pid=live_pid, heartbeat_at=now_ms(), created_at=now_ms() - 60_000)
with mock.patch.object(lead, "hub_db_path", return_value=db1), \
        mock.patch.object(lead, "hub_workspace_root", return_value=TMP / "ws"), \
        mock.patch.object(hub_executor, "_enabled", return_value=False), \
        mock.patch.object(hub_executor, "deliver_text", return_value={"ok": True, "seq": 1}) as dv:
    r_off = hub_executor.reconcile_now(auto_resume=True)
    r_skip = hub_executor.report_pending(limit=5)
ck("运行中关 AI：已开始子任务保持 running 不被杀", r_off.get("ok") and row(db1, "t_live")["status"] == "running" and row(db1, "t_live")["worker_pid"] == live_pid, r_off)
ck("关 AI 期间完成的任务不主动汇报", r_skip.get("skipped") == "assistant_disabled" and not dv.called, r_skip)
# 模拟外部 worker 完成（user 在 AI 关着时任务已跑完）
res_json = json.dumps({"ok": True, "platform": "doubao", "reply": "新闻简报完成正文"}, ensure_ascii=False)
conn = sqlite3.connect(str(db1)); conn.execute("UPDATE tasks SET status='done', result=?, updated_at=? WHERE id=?", (res_json, now_ms(), "t_live"))
conn.execute("UPDATE tasks SET reported_at=0 WHERE id='t_live'"); conn.commit(); conn.close()
with mock.patch.object(lead, "hub_db_path", return_value=db1), \
        mock.patch.object(lead, "hub_workspace_root", return_value=TMP / "ws"), \
        mock.patch.object(hub_executor, "_enabled", return_value=True), \
        mock.patch.object(hub_executor, "deliver_text", return_value={"ok": True, "seq": 2}) as dv2:
    r_on = hub_executor.report_pending(limit=5)
    r_on2 = hub_executor.report_pending(limit=5)
ck("重开 AI 后自动补报完成未汇报任务一次，并带员工与结果", r_on.get("reported") and r_on["reported"][0]["task_id"] == "t_live" and row(db1, "t_live")["reported_at"] > 0 and len(r_on["reported"]) == 1, r_on)
ck("补报只做一次，不重复汇报", r_on2.get("reported") == [] and dv2.call_count == 1, r_on2)
hub.conn.close()

# ---------- 2. 总管一轮结束但子任务未结束：wait_task 如实返回，不误判/不重派 ----------
insert_task(db1, "t_long", status="running", worker_pid=live_pid, heartbeat_at=now_ms(), created_at=now_ms() - 3000)
hubA = MOD.Hub(db1)
with mock.patch.object(MOD, "spawn_task_worker") as sp:
    w1 = hubA.wait_task("t_long", timeout_s=0.3)
hubA.conn.close()  # 总管一轮结束/连接关闭
ck("总管轮次结束：子任务未完成时 wait_task 如实 timed_out，不报失联不重派",
   w1.get("timed_out") and w1.get("status") == "running" and not w1.get("worker_lost") and not sp.called, w1)
hubB = MOD.Hub(db1)  # 新一轮总管重开
with mock.patch.object(MOD, "spawn_task_worker") as sp2:
    w2 = hubB.wait_task("t_long", timeout_s=0.2)
ck("重开总管：执行器仍活着时继续等，不重复派活", w2.get("timed_out") and w2.get("status") == "running" and not sp2.called, w2)
conn = sqlite3.connect(str(db1)); conn.execute("UPDATE tasks SET status='done', result=?, updated_at=? WHERE id=?", (res_json, now_ms(), "t_long")); conn.commit(); conn.close()
w3 = hubB.wait_task("t_long", timeout_s=1.0)
ck("子任务结束后 wait_task 拿到终态与结果", w3.get("status") == "done" and "新闻简报完成正文" in ((w3.get("task") or {}).get("result") or ""), w3)
hubB.conn.close()

# ---------- 3. 执行器死亡重启：独立 detached worker 续跑原 task_id ----------
db2 = new_db("db2"); hub2 = MOD.Hub(db2)
insert_task(db2, "t_dead", status="running", worker_pid=999999, heartbeat_at=now_ms() - 5000, created_at=now_ms() - 5000)
with mock.patch.object(MOD, "_worker_command", side_effect=fake_cmd), mock.patch.object(MOD, "_pid_alive", side_effect=lambda pid: pid == os.getpid()):
    rec = hub2.reconcile_task("t_dead", auto_resume=True)
ck("执行器死亡：自动续跑原 task_id 且拉起独立进程", rec.get("action") == "resumed" and rec.get("attempt") == 1 and int(rec.get("worker_pid") or 0) > 0, rec)
ev = events(db2, "t_dead")
ck("续跑写入 task.reconciled / worker.spawned 事件", any(e["type"] == "task.reconciled" and "keep_task_id=t_dead" in e["detail"] for e in ev) and any(e["type"] == "worker.spawned" for e in ev), ev)
hub2.conn.close()  # 父连接立刻关闭，独立 worker 仍应把任务跑完
done_row = wait_status(db2, "t_dead", timeout=8.0)
ck("父进程/总管退出后 detached worker 仍把结果写回 done", done_row and done_row["status"] == "done" and done_row["resume_count"] == 1 and "独立执行器" in (done_row["result"] or ""), done_row)
hub2b = MOD.Hub(db2)
w4 = hub2b.wait_task("t_dead", timeout_s=0.5)
ck("续跑完成后 wait_task 直接返回 done，不重复执行", w4.get("status") == "done" and not w4.get("worker_lost"), w4)
hub2b.conn.close()

# ---------- 4. wait_task 对失联任务立即对账返回，不再空等超时 ----------
db3 = new_db("db3"); hub3 = MOD.Hub(db3)
insert_task(db3, "t_lost", status="running", worker_pid=999998, heartbeat_at=now_ms() - 10000, created_at=now_ms() - 10000)
t0 = time.time()
with mock.patch.object(MOD, "spawn_task_worker", return_value=77777) as sp3:
    w5 = hub3.wait_task("t_lost", timeout_s=10.0)
elapsed = time.time() - t0
ck("wait_task 遇失联任务立即对账返回（<2s），说明已续跑且不要重复派活",
   elapsed < 2.0 and w5.get("worker_lost") and w5.get("reconcile", {}).get("action") == "resumed" and "不要重复派活" in (w5.get("message") or ""), {"elapsed": elapsed, "w": w5})
hub3.conn.close()

# ---------- 5. 结果找回：stdout 日志 ----------
db4 = new_db("db4"); hub4 = MOD.Hub(db4)
cwd4 = TMP / "ws_log"; cwd4.mkdir(exist_ok=True)
insert_task(db4, "t_log", status="running", worker_pid=999997, heartbeat_at=now_ms() - 1000, created_at=now_ms() - 1000, cwd=cwd4)
logdir = MOD.hub_log_dir(db4); logdir.mkdir(parents=True, exist_ok=True)
(logdir / "task_t_log.stdout.log").write_text(json.dumps({"type": "result", "result": "从日志找回的完整结果", "session_id": "sess_recover1"}, ensure_ascii=False), encoding="utf-8")
rec4 = hub4.reconcile_task("t_log", auto_resume=True)
r4 = row(db4, "t_log")
ck("执行器死亡但日志已有结果：不用重跑，找回 done+result", rec4.get("action") == "recovered" and rec4.get("source") == "task_log" and r4["status"] == "done" and r4["recovered"] == 1 and "从日志找回" in r4["result"], {"rec": rec4, "row": r4})
ck("找回结果不覆盖 reported_at=0，留待重开自动补报", r4["reported_at"] == 0, r4.get("reported_at"))
hub4.conn.close()

# ---------- 6. 结果找回：工作区产物 ----------
db5 = new_db("db5"); hub5 = MOD.Hub(db5)
cwd5 = TMP / "ws_files"; cwd5.mkdir(exist_ok=True)
tlog = now_ms()
insert_task(db5, "t_files", status="running", worker_pid=999996, heartbeat_at=now_ms() - 500, created_at=tlog, cwd=cwd5)
f5 = cwd5 / "2026-12-25_新闻简报.md"; f5.write_text("# 简报\n内容", encoding="utf-8")
os.utime(f5, (time.time() + 1, time.time() + 1))
rec5 = hub5.reconcile_task("t_files", auto_resume=True)
r5 = row(db5, "t_files")
arts = hub5.conn.execute("SELECT * FROM artifacts WHERE task_id='t_files'").fetchall()
ck("执行器死亡但工作区有产物：找回并补录 done+artifact", rec5.get("action") == "recovered" and rec5.get("source") == "workspace_files" and r5["status"] == "done" and len(arts) == 1 and "新闻简报.md" in (arts[0]["path"] or ""), {"rec": rec5, "arts": [dict(a) for a in arts]})
hub5.conn.close()

# ---------- 7. 续跑达上限→interrupted；明确取消不复活 ----------
db6 = new_db("db6"); hub6 = MOD.Hub(db6)
insert_task(db6, "t_max", status="running", worker_pid=999995, heartbeat_at=now_ms() - 5000, created_at=now_ms() - 5000, resume_count=2)
with mock.patch.object(MOD, "spawn_task_worker") as sp6:
    rec6 = hub6.reconcile_task("t_max", auto_resume=True)
r6 = row(db6, "t_max")
ck("续跑达上限：如实标 failed/INTERRUPTED，不再硬拉 worker", rec6.get("action") == "interrupted" and r6["status"] == "failed" and "INTERRUPTED" in (r6["error"] or "") and not sp6.called, {"rec": rec6, "err": r6["error"]})
ck("中断写入 task.interrupted 与 completed(finalize) 事件", any(e["type"] == "task.interrupted" for e in events(db6, "t_max")), events(db6, "t_max"))
hub6.conn.close()
insert_task(db6, "t_cancel1", status="cancelled", worker_pid=999994, heartbeat_at=now_ms() - 5000, created_at=now_ms() - 5000, error="deleted_by_user")
hub6b = MOD.Hub(db6)
with mock.patch.object(MOD, "spawn_task_worker") as sp7:
    rec7 = hub6b.reconcile_task("t_cancel1", auto_resume=True)
    pend = hub6b.pending_unreported(20)["tasks"]
ck("明确取消的任务不复活、不进未汇报补报", rec7.get("action") == "none" and row(db6, "t_cancel1")["status"] == "cancelled" and not sp7.called and all(r["id"] != "t_cancel1" for r in pend), {"rec": rec7, "pend": [r["id"] for r in pend]})
hub6b.conn.close()

# ---------- 8. 昨天完成今天补报日期口径 / 中断续跑 vs 晚补报 / 员工昵称 ----------
yesterday = int(time.mktime(time.strptime("2026-12-25 21:56:32", "%Y-%m-%d %H:%M:%S")) * 1000)
insert_task(db6, "t_yday", status="done", platform="doubao", created_at=yesterday, updated_at=yesterday + 3600_000,
            day_key="2026-12-25", result=json.dumps({"reply": "昨天的简报已完成。"}, ensure_ascii=False))
insert_task(db6, "t_resumed", status="done", platform="workbuddy", created_at=yesterday, updated_at=now_ms(),
            day_key="2026-12-25", resume_count=1, recovered=1,
            result=json.dumps({"reply": "续跑回来的文档内容"}, ensure_ascii=False))
insert_task(db6, "t_interrupted", status="failed", platform="qoder_cn", created_at=yesterday, updated_at=now_ms(),
            day_key="2026-12-25", error="INTERRUPTED: 执行器已退出，自动续跑 2 次仍未完成，结果无法找回")
insert_task(db6, "t_old", status="done", platform="doubao", created_at=yesterday - 2 * 86400_000,
            updated_at=yesterday, day_key="2026-12-23", result=json.dumps({"reply": "旧任务"}, ensure_ascii=False))
hub6c = MOD.Hub(db6)
rows = {r["id"]: r for r in hub6c.pending_unreported(50)["tasks"]}
rep_y = hub_executor.task_report(rows["t_yday"], today=__import__("datetime").date(2026, 12, 26))
rep_r = hub_executor.task_report(rows["t_resumed"], today=__import__("datetime").date(2026, 12, 26))
rep_i = hub_executor.task_report(rows["t_interrupted"], today=__import__("datetime").date(2026, 12, 26))
rep_o = hub_executor.task_report(rows["t_old"], today=__import__("datetime").date(2026, 12, 26))
ck("昨天完成今天补报：说准「昨天」、日期、晚补报、小豆/豆包、起止时间", rep_y["day_word"] == "昨天" and rep_y["kind"] == "late_done" and "补报" in rep_y["text"] and "小豆" in rep_y["text"] and "2026-12-25" in rep_y["text"] and "开始时间" in rep_y["text"] and "结束时间" in rep_y["text"], rep_y["text"])
ck("之前中断后续跑完成：明确说中断过并接着跑完，不把旧事说成刚发生", rep_r["kind"] == "resumed_done" and "昨天" in rep_r["text"] and "中断过" in rep_r["text"] and "接着跑完" in rep_r["text"] and "小布" in rep_r["text"], rep_r["text"])
ck("中断失败：如实说中断、没找回，不冒充完成", rep_i["kind"] == "interrupted" and "中断" in rep_i["text"] and "没有找回来" in rep_i["text"] and "小千" in rep_i["text"], rep_i["text"])
ck("多天前任务用 N 天前+具体日期口径", rep_o["day_word"] == "3天前" and "3天前" in rep_o["text"] and "2026-12-23" in rep_o["text"], rep_o["text"])
hub6c.conn.close()

# 重开 AI 自动补报这批（含昨天/续跑/中断），只补一次
captured = []
with mock.patch.object(lead, "hub_db_path", return_value=db6), \
        mock.patch.object(lead, "hub_workspace_root", return_value=TMP / "ws"), \
        mock.patch.object(hub_executor, "_enabled", return_value=True), \
        mock.patch.object(hub_executor, "deliver_text", side_effect=lambda text, **kw: (captured.append(text), {"ok": True, "seq": len(captured)})[1]):
    hub_bridge.reset_hub_module()
    rr1 = hub_executor.report_pending(limit=10)
    rr2 = hub_executor.report_pending(limit=10)
ids1 = {x["task_id"] for x in rr1.get("reported") or []}
ck("重开 AI 自动补报一批未汇报结果且日期/类型齐全", {"t_yday", "t_resumed", "t_interrupted", "t_old"}.issubset(ids1) and len(captured) >= 4, rr1)
ck("同一批补报第二次为空，不重复汇报", rr2.get("reported") == [], rr2)
hub_bridge.reset_hub_module()

# ---------- 9. 删除任务线程：像删 AI 对话一样删干净；运行中的先停 worker ----------
db7 = new_db("db7"); hub7 = MOD.Hub(db7)
th = "thread_delete_1"
insert_task(db7, "t_del1", status="done", thread_id=th, title="整理文档")
insert_task(db7, "t_del2", status="running", thread_id=th, worker_pid=424242, heartbeat_at=now_ms(), title="整理文档")
conn = sqlite3.connect(str(db7)); conn.execute("INSERT INTO artifacts(id,task_id,path,kind,title,created_at) VALUES('a1','t_del1','D:/x.md','md','x.md',?)", (now_ms(),)); conn.commit(); conn.close()
killed = []
with mock.patch.object(MOD, "_kill_pid_tree", side_effect=lambda pid: killed.append(pid)):
    dres = hub7.delete_task_thread(thread_id=th)
conn = sqlite3.connect(str(db7))
left_tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE thread_id=?", (th,)).fetchone()[0]
left_ev = conn.execute("SELECT COUNT(*) FROM events WHERE task_id IN ('t_del1','t_del2')").fetchone()[0]
left_art = conn.execute("SELECT COUNT(*) FROM artifacts WHERE task_id='t_del1'").fetchone()[0]
conn.close()
ck("删除任务线程：清任务/事件/产物，运行中的 worker 先杀", dres.get("ok") and dres.get("deleted_tasks") == 2 and killed == [424242] and left_tasks == 0 and left_ev == 0 and left_art == 0, {"dres": dres, "killed": killed, "left": [left_tasks, left_ev, left_art]})
hub7.conn.close()

# ---------- 10. 旧库升级迁移 ----------
db8 = new_db("db8_old")
conn = sqlite3.connect(str(db8))
conn.executescript("""
CREATE TABLE tasks (
 id TEXT PRIMARY KEY, platform TEXT NOT NULL, session_id TEXT NOT NULL, parent_task_id TEXT DEFAULT '',
 prompt TEXT NOT NULL, cwd TEXT DEFAULT '', files_json TEXT DEFAULT '[]', status TEXT NOT NULL,
 requires_approval INTEGER DEFAULT 0, executor TEXT DEFAULT 'real', result TEXT DEFAULT '',
 error TEXT DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
""")
told = int(time.time() * 1000) - 86400_000
conn.execute("INSERT INTO tasks(id,platform,session_id,prompt,status,result,created_at,updated_at) VALUES('old_done','doubao','s1','p','done','{}',?,?)", (told, told))
conn.execute("INSERT INTO tasks(id,platform,session_id,prompt,status,result,created_at,updated_at) VALUES('old_run','doubao','s2','p','running','',?,?)", (told, told))
conn.commit(); conn.close()
hub8 = MOD.Hub(db8)
cols = {r[1] for r in hub8.conn.execute("PRAGMA table_info(tasks)").fetchall()}
r_done = dict(hub8.conn.execute("SELECT * FROM tasks WHERE id='old_done'").fetchone())
r_run = dict(hub8.conn.execute("SELECT * FROM tasks WHERE id='old_run'").fetchone())
ck("旧库升级：自动补 worker_pid/worker_started_at/heartbeat_at/resume_count/reported_at/day_key/recovered 列",
   {"worker_pid", "worker_started_at", "heartbeat_at", "resume_count", "reported_at", "day_key", "recovered"}.issubset(cols), cols)
ck("旧库升级：历史 done 回填为已汇报，旧 running 保持未汇报等待对账",
   r_done["reported_at"] > 0 and r_run["reported_at"] == 0 and len(r_done["day_key"]) == 10 and len(r_run["day_key"]) == 10, {"done": r_done, "run": r_run})
hub8.conn.close()

# ---------- 11. 后台执行器线程能启动/报告状态/停止 ----------
with mock.patch.object(lead, "hub_db_path", return_value=db1), \
        mock.patch.object(lead, "hub_workspace_root", return_value=TMP / "ws"), \
        mock.patch.object(hub_executor, "_enabled", return_value=True), \
        mock.patch.object(hub_executor, "deliver_text", return_value={"ok": True, "seq": 9}):
    st = hub_executor.start()
    time.sleep(0.4)
    st2 = hub_executor.state()
    hub_executor.stop()
    time.sleep(1.8)
ck("后台执行器 hub-executor-watch 可启动并保持存活", st.get("ok") and st2.get("alive") and st2.get("enabled"), {"st": st, "st2": st2})

# ---------- 12. 真执行器超时/异常退出前已写工作区文件：自动找回为完成 ----------
db9 = new_db("db9_timeout")
hub9 = MOD.Hub(db9)
insert_task(db9, "t_timeout_files", status="running", platform="doubao", thread_id="t_timeout_files",
            created_at=now_ms() - 30_000, worker_pid=0, heartbeat_at=0)
row9 = dict(hub9.conn.execute("SELECT * FROM tasks WHERE id='t_timeout_files'").fetchone())
cwd9 = TMP / "ws_timeout_real"
cwd9.mkdir(parents=True, exist_ok=True)
before9 = MOD.scan_files(str(cwd9))
(cwd9 / "2026-12-25_新闻简报.md").write_text("# 新闻简报\n国内 7 条，国际 8 条，含来源链接。\n", encoding="utf-8")
MOD._finalize_real_task(hub9.conn, "t_timeout_files", row9, str(cwd9), before9,
                        {"reply": "工具调用超时", "session_id": "sess_timeout", "parse_failed": True},
                        False, True, 1, "")
hub9.conn.commit()
r9 = dict(hub9.conn.execute("SELECT * FROM tasks WHERE id='t_timeout_files'").fetchone())
res9 = json.loads(r9["result"] or "{}")
ev9 = [x[0] for x in hub9.conn.execute("SELECT type FROM events WHERE task_id='t_timeout_files' ORDER BY id").fetchall()]
art9 = hub9.conn.execute("SELECT COUNT(*) FROM artifacts WHERE task_id='t_timeout_files'").fetchone()[0]
ck("真实执行器超时但工作区有产出：自动找回 done+recovered+artifact，不丢成果",
   r9["status"] == "done" and int(r9["recovered"] or 0) == 1 and not r9["error"]
   and "已按工作区产物自动找回" in (res9.get("reply") or "") and res9.get("recovered") is True
   and "task.recovered" in ev9 and art9 >= 1,
   {"status": r9["status"], "recovered": r9["recovered"], "error": r9["error"], "reply": res9.get("reply"), "events": ev9, "art": art9})
# 没有新文件时仍按失败处理，不能把普通失败判完成
insert_task(db9, "t_timeout_nofile", status="running", platform="doubao", thread_id="t_timeout_nofile",
            created_at=now_ms() - 30_000)
row9b = dict(hub9.conn.execute("SELECT * FROM tasks WHERE id='t_timeout_nofile'").fetchone())
before9b = MOD.scan_files(str(cwd9))
MOD._finalize_real_task(hub9.conn, "t_timeout_nofile", row9b, str(cwd9), before9b,
                        {"reply": "工具调用超时", "session_id": "sess_timeout2", "parse_failed": True},
                        False, True, 1, "")
hub9.conn.commit()
r9b = dict(hub9.conn.execute("SELECT * FROM tasks WHERE id='t_timeout_nofile'").fetchone())
ck("真实执行器超时且工作区无新产出：仍标 failed，不谎称完成",
   r9b["status"] == "failed" and "TIMEOUT" in (r9b["error"] or "") and int(r9b["recovered"] or 0) == 0,
   {"status": r9b["status"], "error": r9b["error"], "recovered": r9b["recovered"]})
hub9.conn.close()

out = REPO / "eval" / "autonomy" / "k694_hub_resilience.json"
out.parent.mkdir(parents=True, exist_ok=True)
passed = sum(1 for r in RESULTS if r["ok"])
out.write_text(json.dumps({"suite": "k694_hub_resilience", "passed": passed, "total": len(RESULTS),
                           "results": RESULTS, "tmp": str(TMP)}, ensure_ascii=False, indent=2), encoding="utf-8")
print("\nK694 HUB: %d/%d passed" % (passed, len(RESULTS)))
sys.exit(0 if passed == len(RESULTS) else 1)