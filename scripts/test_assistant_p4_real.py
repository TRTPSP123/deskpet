"""K307/P4 真实小浣熊端到端验证：真实 Hub + 真实专用 profile（已登录）+ 桌宠确定性审批（隔离临时库）。

阶段1：Hub dispatch_task(xiaohuanxiong, low) → 真实 Web 桥接 → done（回复 XHX_REAL_OK、chat_url、UUID）
阶段2：Hub resume_task 同会话续写（回复 XHX_REAL_RESUME_OK、同一 UUID、resumed_remote_session=true）
阶段3：高风险任务 → waiting_approval → 桌宠 hub_bridge.decide_approval(approve) → in-process 执行到 done

不碰生产 hub.sqlite3 与生产工作区；浏览器只用专用 profile（F:\\AITools\\playwright-profiles\\xiaohuanxiong），
不挪桌面版小浣熊登录态。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p4-real-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("WORKBENCH_HUB_XHX_HOME", None)
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
LEAD_WS = TMP / "lead-workspace"
MCP_CFG = TMP / "workbench-hub.mcp.json"
PY = sys.executable
for _k, _v in {
    "WORKBENCH_HUB_MODE": "real",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "120",
    "WORKBENCH_HUB_XHX_HEADLESS": "1",
    "WORKBENCH_HUB_XHX_CHANNEL": "msedge",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(LEAD_WS),
}.items():
    os.environ[_k] = _v
MCP_CFG.write_text(json.dumps({
    "mcpServers": {
        "workbench_hub": {
            "command": PY,
            "args": [str(ROOT / "scripts" / "workbench_hub_mcp.py")],
            "env": {"WORKBENCH_HUB_DB": str(HUB_DB), "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
                    "WORKBENCH_HUB_MODE": "real", "PYTHONUTF8": "1"},
        }
    }
}, ensure_ascii=False, indent=2), encoding="utf-8")
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(HUB_DB), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=5000")
    return c


def _task_row(tid: str) -> dict:
    c = _conn()
    try:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        evs = [dict(r) for r in c.execute("SELECT type, detail FROM events WHERE task_id=? ORDER BY id", (tid,)).fetchall()]
    finally:
        c.close()
    d = dict(row) if row else {}
    d["events"] = evs
    return d


def _wait_terminal(tid: str, timeout_s: float = 160.0) -> tuple[dict, float]:
    t0 = time.time()
    row: dict = {}
    while time.time() - t0 < timeout_s:
        row = _task_row(tid)
        if row.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(0.5)
    return row, round(time.time() - t0, 1)


def _load_hub():
    spec = importlib.util.spec_from_file_location("p4_real_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="20261219")
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app.assistant import hub_bridge

    hubm = _load_hub()
    bridge = hubm._xhx_bridge()
    avail = bridge.check_available()
    ck("R1_bridge_available_real_profile",
       avail.get("ok") is True and not avail.get("missing")
       and "xiaohuanxiong" in str(avail.get("profile", "")) and bridge.home_url() == "https://xiaohuanxiong.com/work/home",
       avail)

    hub = hubm.Hub(HUB_DB)

    # ---------- 阶段 1：Hub 真实派发小浣熊（低风险） ----------
    p1 = "请只回复这一行，不要解释：XHX_REAL_OK"
    d1 = hub.dispatch_task("xiaohuanxiong", p1, "new", "", [], "low")
    ck("R2_hub_dispatch_xhx_real_accepted",
       d1.get("status") == "running" and d1.get("platform") == "xiaohuanxiong" and d1.get("executor") == "real",
       d1)
    t1, el1 = _wait_terminal(d1["task_id"])
    try:
        res1 = json.loads(t1.get("result") or "{}")
    except Exception:
        res1 = {}
    ck("R3_hub_xhx_real_done_with_reply",
       t1.get("status") == "done" and res1.get("ok") is True and res1.get("bridge") == "web"
       and "XHX_REAL_OK" in (res1.get("reply") or "")
       and bool(res1.get("remote_session_id")) and "xiaohuanxiong.com/work/chat/" in (res1.get("chat_url") or ""),
       {"elapsed": el1, "status": t1.get("status"), "error": (t1.get("error") or "")[:200],
        "result": {k: res1.get(k) for k in ("ok", "reply", "bridge", "remote_session_id", "chat_url", "elapsed_s")}})
    remote1 = res1.get("remote_session_id") or ""
    evs1 = [e["type"] for e in t1.get("events", [])]
    c = _conn()
    try:
        sess1 = dict(c.execute("SELECT session_id, remote_session_id FROM sessions WHERE session_id=?",
                               (d1["session_id"],)).fetchone())
    finally:
        c.close()
    ck("R4_hub_xhx_events_and_remote_session",
       all(x in evs1 for x in ("created", "task.started", "task.completed"))
       and sess1.get("remote_session_id") == remote1 and bool(remote1),
       {"events": evs1, "session": sess1, "remote": remote1})

    # ---------- 阶段 2：Hub resume_task 同会话续写 ----------
    p2 = "请只回复这一行，不要解释：XHX_REAL_RESUME_OK"
    r_task = hub.resume_task(d1["task_id"], p2)
    t2, el2 = _wait_terminal(r_task["task_id"])
    try:
        res2 = json.loads(t2.get("result") or "{}")
    except Exception:
        res2 = {}
    ck("R5_hub_resume_xhx_real_same_session",
       t2.get("status") == "done" and "XHX_REAL_RESUME_OK" in (res2.get("reply") or "")
       and res2.get("remote_session_id") == remote1 and res2.get("resumed_remote_session") is True,
       {"elapsed": el2, "status": t2.get("status"), "error": (t2.get("error") or "")[:200],
        "result": {k: res2.get(k) for k in ("ok", "reply", "remote_session_id", "chat_url", "resumed_remote_session", "elapsed_s")}})

    # ---------- 阶段 3：高风险 → 桌宠确定性审批 → 真实执行到 done ----------
    p3 = "请只回复这一行，不要解释：XHX_REAL_APPROVED_OK"
    h = hub.dispatch_task("xiaohuanxiong", p3, "new", "", [], "high")
    ck("R6_high_task_waits_approval",
       h.get("status") == "waiting_approval" and h.get("requires_approval") is True, h)
    t2_0 = time.time()
    dec = hub_bridge.decide_approval(h["task_id"], "approve", "p4 real test")
    ck("R7_deskpet_approve_queued", dec.get("ok") is True and dec.get("status") == "queued", dec)
    t3, _ = _wait_terminal(h["task_id"])
    el3 = round(time.time() - t2_0, 1)
    try:
        res3 = json.loads(t3.get("result") or "{}")
    except Exception:
        res3 = {}
    evs3 = [e["type"] for e in t3.get("events", [])]
    ck("R8_approved_xhx_real_done",
       t3.get("status") == "done" and "XHX_REAL_APPROVED_OK" in (res3.get("reply") or "")
       and res3.get("bridge") == "web",
       {"elapsed": el3, "status": t3.get("status"), "error": (t3.get("error") or "")[:200],
        "result": {k: res3.get(k) for k in ("ok", "reply", "bridge", "remote_session_id", "chat_url", "elapsed_s")}})
    ck("R9_approved_event_chain_complete",
       all(x in evs3 for x in ("created", "approval.required", "task.approved", "task.started", "task.completed"))
       and evs3.count("task.approved") == 1,
       evs3)

    # 汇总任务（去掉 result 全文里过长内容前截断）
    tasks = []
    c = _conn()
    try:
        for r in c.execute("SELECT id, platform, session_id, status, requires_approval, exit_code, remote_session_id, created_at, updated_at, result, error FROM tasks ORDER BY created_at").fetchall():
            d = dict(r)
            d["result"] = (d.get("result") or "")[:800]
            d["error"] = (d.get("error") or "")[:300]
            tasks.append(d)
    finally:
        c.close()

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p4_real_e2e_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "env_note": "isolated temp Hub DB/workspace + real xiaohuanxiong web (dedicated logged-in Edge profile) + deskpet deterministic approval",
        "profile": str(bridge.profile_dir()),
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "results": RESULTS,
        "tasks": tasks,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed and RESULTS else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    for r in failed:
        print("FAILED:", r["name"], "|", r["detail"][:500])
    try:
        hub.conn.close()
    except Exception:
        pass
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if (not failed and RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())