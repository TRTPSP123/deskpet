"""K301 桌宠助理·工作台任务中心最小验证原型（隔离 SQLite，不写真实 DeskPet 库）。

验证四件事：
1. 一条自然语言指令 → 生成 TaskSpec（任务契约）并路由到对应工作台；
2. 任务状态机 queued → running → done/failed，整个过程写 task_events 账本；
3. 危险动作（发送/发布/付款/删除/提交表单）先停在 waiting_approval，必须人工确认才继续；
4. 适配器接口可插拔：MockAdapter 用于链路自测；WorkBuddy/Qoder CN 官方 CLI 适配器按 PATH 探测，
   未安装时如实返回 unavailable（不假装打通）；豆包/小浣熊 GUI 适配器明确标注未实现。

用法：python scripts/assistant_hub_mvp.py --selftest [--out eval/assistant_hub/mvp_selftest_20261219.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DANGEROUS = ("发送邮件", "发邮件", "发送消息", "发布", "付款", "支付", "删除", "提交表单", "下单", "转账")

ROUTES = [
    ("qoder_cn", r"(代码|编程|python|javascript|脚本|调试|重构|写一个.*函数|单元测试|bug|报错|接口开发)"),
    ("xiaohuanxiong", r"(excel|表格|数据分析|图表|透视表|统计|清洗数据|数据看板|经营分析)"),
    ("workbuddy", r"(周报|日报|ppt|演示文稿|会议纪要|文档|汇报|方案|调研报告|总结成文档)"),
    ("doubao", r".*"),
]


def now_ms() -> int:
    return int(time.time() * 1000)


def route(command: str) -> str:
    t = (command or "").lower()
    for name, pat in ROUTES:
        if re.search(pat, t, re.I):
            return name
    return "doubao"


def needs_approval(command: str) -> bool:
    return any(w in (command or "") for w in DANGEROUS)


class AdapterUnavailable(RuntimeError):
    pass


class MockAdapter:
    """仅用于链路自测：不调用任何真实工作台，不消耗积分。"""
    name = "mock"

    def dispatch(self, task: dict) -> dict:
        return {
            "status": "done", "adapter": "mock", "mock": True,
            "result": f"[MOCK:{task['target']}] 已收到任务：{task['command']}",
            "artifact": "", "cost": 0,
        }


class WorkBuddyCliAdapter:
    """官方 CLI 适配器（待安装并登录后生效）：codebuddy -p <prompt> --output-format json。"""
    name = "workbuddy_cli"
    exe_names = ["codebuddy", "cbc"]

    def dispatch(self, task: dict) -> dict:
        exe = next((shutil.which(x) for x in self.exe_names if shutil.which(x)), None)
        if not exe:
            raise AdapterUnavailable("CLI_NOT_INSTALLED: PATH 上未找到 codebuddy/cbc")
        p = subprocess.run([exe, "-p", task["command"], "--output-format", "json"],
                           capture_output=True, text=True, timeout=task.get("timeout_s", 300))
        if p.returncode != 0:
            return {"status": "failed", "adapter": self.name, "error": (p.stderr or p.stdout)[:500]}
        return {"status": "done", "adapter": self.name, "result": p.stdout[:4000]}


class QoderCliAdapter:
    """官方 CLI 适配器（待安装并登录后生效）：qodercn -p -o json <prompt>。"""
    name = "qoder_cn_cli"
    exe_names = ["qodercn", "qoder"]

    def dispatch(self, task: dict) -> dict:
        exe = next((shutil.which(x) for x in self.exe_names if shutil.which(x)), None)
        if not exe:
            raise AdapterUnavailable("CLI_NOT_INSTALLED: PATH 上未找到 qodercn/qoder")
        p = subprocess.run([exe, "-p", "-o", "json", task["command"]],
                           capture_output=True, text=True, timeout=task.get("timeout_s", 300))
        if p.returncode != 0:
            return {"status": "failed", "adapter": self.name, "error": (p.stderr or p.stdout)[:500]}
        return {"status": "done", "adapter": self.name, "result": p.stdout[:4000]}


class GuiAdapter:
    """豆包 / 小浣熊暂无官方外部任务接口：GUI/浏览器适配器留到下一步真实探测再实现。"""
    name = "gui"

    def dispatch(self, task: dict) -> dict:
        raise AdapterUnavailable("GUI_ADAPTER_NOT_IMPLEMENTED: 需先做桌面/浏览器自动化的能力验证")


SCHEMA = """
CREATE TABLE IF NOT EXISTS wb_tasks (
  id TEXT PRIMARY KEY, command TEXT, target TEXT, adapter TEXT, status TEXT,
  requires_approval INTEGER DEFAULT 0, result TEXT, error TEXT,
  created_at INTEGER, updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS wb_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, event TEXT, detail TEXT, at INTEGER
);
"""


class TaskHub:
    def __init__(self, db_path: str | Path, adapter_mode: str = "auto"):
        self.db_path = str(db_path)
        self.adapter_mode = adapter_mode
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _event(self, tid: str, event: str, detail: str = ""):
        self.conn.execute("INSERT INTO wb_events(task_id,event,detail,at) VALUES(?,?,?,?)",
                          (tid, event, detail, now_ms()))

    def _adapter_for(self, target: str):
        if self.adapter_mode == "mock":
            return MockAdapter()
        if target == "workbuddy":
            return WorkBuddyCliAdapter()
        if target == "qoder_cn":
            return QoderCliAdapter()
        return GuiAdapter()

    def submit(self, command: str, target: str | None = None) -> dict:
        tid = hashlib.sha1(f"{command}|{time.time_ns()}".encode()).hexdigest()[:12]
        target = target or route(command)
        approval = 1 if needs_approval(command) else 0
        status = "waiting_approval" if approval else "queued"
        now = now_ms()
        self.conn.execute(
            "INSERT INTO wb_tasks(id,command,target,adapter,status,requires_approval,result,error,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (tid, command, target, "", status, approval, "", "", now, now))
        self._event(tid, "created", f"target={target} approval={approval}")
        self.conn.commit()
        task = dict(self.conn.execute("SELECT * FROM wb_tasks WHERE id=?", (tid,)).fetchone())
        if approval:
            return task
        return self._run(task)

    def _run(self, task: dict) -> dict:
        tid = task["id"]
        adapter = self._adapter_for(task["target"])
        self.conn.execute("UPDATE wb_tasks SET status='running', adapter=?, updated_at=? WHERE id=?",
                          (adapter.name, now_ms(), tid))
        self._event(tid, "dispatched", f"adapter={adapter.name}")
        self.conn.commit()
        try:
            res = adapter.dispatch(task)
            status = res.get("status", "done")
            result = json.dumps(res, ensure_ascii=False)
            err = res.get("error", "")
        except AdapterUnavailable as e:
            status, result, err = "failed", "", str(e)
        except Exception as e:  # 超时/进程失败等
            status, result, err = "failed", "", f"{type(e).__name__}: {e}"[:500]
        self.conn.execute("UPDATE wb_tasks SET status=?, result=?, error=?, updated_at=? WHERE id=?",
                          (status, result, err, now_ms(), tid))
        self._event(tid, status, err[:200])
        self.conn.commit()
        return dict(self.conn.execute("SELECT * FROM wb_tasks WHERE id=?", (tid,)).fetchone())

    def approve(self, task_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM wb_tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise KeyError(f"task not found: {task_id}")
        task = dict(row)
        if task["status"] != "waiting_approval":
            return task
        self.conn.execute("UPDATE wb_tasks SET status='queued', updated_at=? WHERE id=?", (now_ms(), task_id))
        self._event(task_id, "approved", "human_approved")
        self.conn.commit()
        task["status"] = "queued"
        self._run(task)
        return self.get(task_id)

    def get(self, task_id: str) -> dict:
        t = dict(self.conn.execute("SELECT * FROM wb_tasks WHERE id=?", (task_id,)).fetchone())
        t["events"] = [dict(r) for r in self.conn.execute(
            "SELECT event,detail,at FROM wb_events WHERE task_id=? ORDER BY id", (task_id,)).fetchall()]
        return t


def selftest(out_path: str | None = None) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="deskpet_hub_mvp_"))
    db = tmp / "hub_test.db"
    hub = TaskHub(db, adapter_mode="mock")
    cases = [
        ("把今天的会议记录整理成周报 PPT", "workbuddy", "done"),
        ("帮我把这个 Excel 做数据分析和图表", "xiaohuanxiong", "done"),
        ("帮我修复这个 Python 脚本的 bug 并跑单元测试", "qoder_cn", "done"),
        ("帮我想想周末适合做什么", "doubao", "done"),
        ("帮我发送邮件给老板并提交表单", "doubao", "waiting_approval"),
    ]
    results = []
    for cmd, exp_target, exp_status in cases:
        t = hub.submit(cmd)
        ok = t["target"] == exp_target and t["status"] == exp_status
        if exp_status == "waiting_approval":
            t2 = hub.approve(t["id"])
            ok = ok and t2["status"] == "done" and any(e["event"] == "approved" for e in t2["events"])
        results.append({
            "command": cmd, "expected_target": exp_target, "actual_target": t["target"],
            "expected_status": exp_status, "actual_status": t["status"], "passed": ok,
            "adapter": t["adapter"], "task_id": t["id"],
        })
    # 真实适配器探测（不调用、不产生副作用）：仅检查 CLI 是否存在
    real_probe = {
        "workbuddy_cli_on_path": next((shutil.which(x) for x in ["codebuddy", "cbc"] if shutil.which(x)), None),
        "qoder_cn_cli_on_path": next((shutil.which(x) for x in ["qodercn", "qoder"] if shutil.which(x)), None),
        "doubao_adapter": "gui_not_implemented",
        "xiaohuanxiong_adapter": "gui_not_implemented",
    }
    # 验证真实模式的失败回执是诚实的（使用独立临时库，不调用外网/不吃积分；若 CLI 真存在则跳过）
    real_mode = {}
    if not real_probe["workbuddy_cli_on_path"]:
        hub2 = TaskHub(tmp / "hub_real_test.db", adapter_mode="auto")
        t = hub2.submit("把今天的会议记录整理成周报 PPT")
        real_mode["workbuddy_without_cli"] = {"status": t["status"], "error": t["error"], "adapter": t["adapter"]}
    report = {
        "kind": "ASSISTANT_HUB_MVP_SELFTEST", "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mock_only": True, "real_task_dispatch_verified": False,
        "passed": sum(1 for r in results if r["passed"]), "total": len(results),
        "results": results, "real_adapter_probe": real_probe, "real_mode_spotcheck": real_mode,
        "note": "demo 使用 MockAdapter 验证路由/状态机/审批/账本；真实工作台调用尚未打通，不计作集成成功。",
    }
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["out"] = str(p)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="桌宠工作台任务中心最小验证原型")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "eval" / "assistant_hub" / "mvp_selftest_20261219.json"))
    a = ap.parse_args(argv)
    if a.selftest:
        rep = selftest(a.out)
        print(json.dumps({k: rep[k] for k in ("kind", "passed", "total", "mock_only",
                                               "real_task_dispatch_verified", "real_adapter_probe",
                                               "real_mode_spotcheck", "out")}, ensure_ascii=False))
        return 0 if rep["passed"] == rep["total"] else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())