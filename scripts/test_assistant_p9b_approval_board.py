"""K315d 验证：桌宠 UI 审批/拒绝/失败后任务卡与总板文件立即刷新（隔离临时库）。

覆盖：
D1 高风险任务派发后任务卡为待审批；
D2 桌宠 UI 拒绝 → 任务卡/总板立即显示已搁置；
D3 桌宠 UI 允许 → mock 执行完成 → 任务卡立即显示已完成 + 工作台回复（并登记 turn）；
D4 worker 失败 → 任务卡/总板立即显示失败；
D5 旧库无 task_cards 表时审批链路不报错（向后兼容）。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p9b-"))
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
BOARD_DIR = TMP / "boards"
WORKSPACES = TMP / "hub-workspaces"
os.environ["APPDATA"] = str(TMP / "appdata")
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
HUB_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": sys.executable,
                                                                  "args": [str(HUB_SCRIPT)]}}},
                              ensure_ascii=False), encoding="utf-8")
sys.path.insert(0, str(ROOT))
from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""))


def _doc(thread_id: str) -> str:
    p = BOARD_DIR / "tasks" / f"{thread_id}.md"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _index() -> str:
    p = BOARD_DIR / "index.md"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _wait_status(task_id: str, status: str, timeout_s: float = 8.0) -> str:
    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        conn = sqlite3.connect(str(HUB_DB), timeout=10)
        try:
            row = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            last = row[0] if row else ""
        finally:
            conn.close()
        if last == status:
            return last
        time.sleep(0.1)
    return last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    spec = importlib.util.spec_from_file_location("p9b_hub", str(HUB_SCRIPT))
    hubm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hubm)
    hub = hubm.Hub(HUB_DB)
    from app.assistant import hub_bridge as hb

    try:
        # D1 派发即渲染待审批
        t1 = hub.dispatch_task("qoder_cn", "高风险测试：拒绝审批路径", "new", str(TMP / "ws1"), [], "high")
        th1 = t1["thread_id"]
        d1 = _doc(th1)
        ck("D1_waiting_approval_card_rendered", t1["status"] == "waiting_approval" and "待审批" in d1,
           {"status": t1["status"], "head": d1[:180]})

        # D2 拒绝后立即刷新为已搁置
        r2 = hb.decide_approval(t1["task_id"], "reject", "测试拒绝")
        d2 = _doc(th1)
        i2 = _index()
        ck("D2_reject_refreshes_card_and_index",
           r2.get("status") == "cancelled" and "已搁置" in d2 and "已搁置" in i2,
           {"decide": r2, "doc_has": [x for x in ("待审批", "已搁置") if x in d2],
            "index_tail": i2[-160:]})

        # D3 允许后 mock 执行完成 → 任务卡立即显示已完成 + 工作台回复
        t2 = hub.dispatch_task("qoder_cn", "高风险测试：允许审批路径", "new", str(TMP / "ws2"), [], "high")
        th2 = t2["thread_id"]
        r3 = hb.decide_approval(t2["task_id"], "approve")
        st3 = _wait_status(t2["task_id"], "done")
        time.sleep(0.2)
        d3 = _doc(th2)
        turns3 = []
        conn = sqlite3.connect(str(HUB_DB), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            turns3 = [dict(r) for r in conn.execute(
                "SELECT role, content FROM task_turns WHERE thread_id=? ORDER BY id", (th2,)).fetchall()]
        finally:
            conn.close()
        ck("D3_approve_mock_done_refreshes_card",
           r3.get("status") == "queued" and st3 == "done" and "已完成" in d3
           and "MOCK:qoder_cn" in d3 and "审批已放行" in d3
           and any(t["role"] == "reply" and "MOCK:qoder_cn" in (t["content"] or "") for t in turns3)
           and "已完成" in _index(),
           {"decide": r3, "status": st3, "turns": turns3, "doc_tail": d3[-260:]})

        # D4 worker 失败后立即刷新为失败
        t3 = hub.dispatch_task("qoder_cn", "高风险测试：失败路径", "new", str(TMP / "ws3"), [], "high")
        th3 = t3["thread_id"]
        conn = sqlite3.connect(str(HUB_DB), timeout=10)
        try:
            conn.execute("UPDATE tasks SET status='queued' WHERE id=?", (t3["task_id"],))
            conn.commit()
        finally:
            conn.close()
        hb._mark_worker_failed(str(HUB_DB), t3["task_id"], "模拟执行失败")
        d4 = _doc(th3)
        ck("D4_worker_failed_refreshes_card",
           "失败" in d4 and "失败" in _index(), {"doc_tail": d4[-220:]})

        # D5 旧库无 task_cards 表：审批/拒绝兼容不报错
        old_db = TMP / "old_hub.sqlite3"
        c = sqlite3.connect(str(old_db))
        try:
            c.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, status TEXT, error TEXT, updated_at INTEGER)")
            c.execute("CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, type TEXT, detail TEXT, at INTEGER)")
            c.execute("INSERT INTO tasks(id,platform,status,error,updated_at) VALUES('task_old','qoder_cn','waiting_approval','',1)")
            c.commit()
        finally:
            c.close()
        old_env = os.environ.get("DESKPET_ASSISTANT_HUB_DB")
        os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(old_db)
        try:
            # hub_bridge._db_path() 读环境变量；_load_hub_module 已缓存沿用同一脚本
            r5 = hb.decide_approval("task_old", "reject")
            ok5 = r5.get("ok") and r5.get("status") == "cancelled"
        except Exception as exc:  # noqa: BLE001
            ok5 = False
            r5 = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            if old_env is None:
                os.environ.pop("DESKPET_ASSISTANT_HUB_DB", None)
            else:
                os.environ["DESKPET_ASSISTANT_HUB_DB"] = old_env
        ck("D5_legacy_db_without_cards_compatible", bool(ok5), r5)
    finally:
        try:
            hub.conn.close()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "temp Hub DB + mock execute_queued_task + hub_bridge approval",
        "total": len(RESULTS), "passed": passed, "failed": failed,
        "verdict": "PASS" if failed == 0 and RESULTS else "FAIL",
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "assistant_hub" / f"p9b_approval_board_verification_{args.tag}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n=== P9B-APPROVAL {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out_path} ===")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())