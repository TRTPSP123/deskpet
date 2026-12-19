"""P2 真实端到端验证（真实 WorkBuddy 总管 + 真实 Hub + 真实 Qoder CN 子任务；隔离临时库）。

阶段1：lead.generate_reply（与桌宠 reply 钩子同一入口）→ WorkBuddy 总管 → MCP dispatch qoder_cn → 文件落盘；
阶段2：Hub 建一个高风险任务 → 桌宠 hub_bridge.decide_approval 放行 → 后台真实执行到 done。
不碰生产 hub.sqlite3 与生产工作区。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p2-real-"))
os.environ["APPDATA"] = str(TMP / "appdata")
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


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


def _rows(db_path: Path, sql: str, params=()) -> list[dict]:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    from app.assistant import hub_bridge, lead

    spec = importlib.util.spec_from_file_location("p2_real_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    hubm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hubm)
    hub = hubm.Hub(HUB_DB)

    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.timeout_s", "150")
    sid = "p2-real-sess"

    # ---------- 阶段 1：真实总管 → Hub → Qoder ----------
    t0 = time.time()
    res = lead.generate_reply(
        sid,
        "请派一个低风险任务给 Qoder CN：让它在工作目录创建文件 p2_deskpet_real.txt，"
        "文件内容只写 P2_REAL_OK 这一行。完成后告诉我结果和文件路径，不要做别的事。",
    )
    dt1 = round(time.time() - t0, 1)
    ck("R1_lead_returns_reply", bool(res and (res.get("reply") or "").strip()),
       f"elapsed={dt1}s reply={(res or {}).get('reply', '')[:500]}")
    ck("R2_lead_reply_mentions_result", bool(res and ("P2_REAL_OK" in res.get("reply", "") or "完成" in res.get("reply", "") or "成功" in res.get("reply", ""))),
       (res or {}).get("reply", "")[:500])
    remote = lead.get_remote_session(sid, "workbuddy")
    ck("R3_remote_lead_session_saved", bool(remote), remote)

    tasks = _rows(HUB_DB, "SELECT id,platform,status,prompt,result,error,cwd,remote_session_id FROM tasks ORDER BY created_at")
    q_tasks = [t for t in tasks if t["platform"] == "qoder_cn"]
    ck("R4_hub_has_qoder_task_done", any(t["status"] == "done" for t in q_tasks),
       [(t["id"], t["status"], (t["error"] or "")[:120]) for t in tasks])
    ok_task = next((t for t in q_tasks if t["status"] == "done"), None)
    ck("R5_qoder_result_contains_token", bool(ok_task and "P2_REAL_OK" in (ok_task["result"] or "")),
       ((ok_task or {}).get("result") or "")[:500])
    target = None
    for _root in TMP.parent.glob(TMP.name + "*"):
        target = next(iter(_root.rglob("p2_deskpet_real.txt")), None)
        if target:
            break
    # 总管 LLM 传入的 cwd 可能把目录名里的下划线写成连字符，故按临时目录名前缀在父目录内查找实际落盘文件
    ck("R6_file_created_with_token", bool(target and target.exists() and "P2_REAL_OK" in target.read_text(encoding="utf-8", errors="replace")),
       f"path={target} exists={bool(target and target.exists())}")

    # ---------- 阶段 2：高风险任务 → 桌宠确定性放行 → 真实 Qoder 执行到 done ----------
    h = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn",
        "prompt": "请只回复 P2_APPROVAL_REAL 这一行，不要修改或创建任何文件，不要执行其他操作。",
        "session": "new", "risk": "high",
    })
    ck("R7_high_task_waiting_approval", h.get("status") == "waiting_approval" and h.get("requires_approval"), h)
    tid = h["task_id"]
    t1 = time.time()
    dec = hub_bridge.decide_approval(tid, "approve", "p2 real test")
    ck("R8_approve_returns_queued", dec.get("ok") and dec.get("status") == "queued", dec)
    deadline = time.time() + 150
    row = {}
    while time.time() < deadline:
        r = _rows(HUB_DB, "SELECT * FROM tasks WHERE id=?", (tid,))
        row = r[0] if r else {}
        if row.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(0.5)
    dt2 = round(time.time() - t1, 1)
    ck("R9_approved_task_real_done", row.get("status") == "done" and "P2_APPROVAL_REAL" in (row.get("result") or ""),
       f"elapsed={dt2}s status={row.get('status')} err={(row.get('error') or '')[:200]} result={(row.get('result') or '')[:500]}")
    evs = [e["type"] for e in _rows(HUB_DB, "SELECT type FROM events WHERE task_id=? ORDER BY id", (tid,))]
    ck("R10_event_chain_complete",
       all(x in evs for x in ("approval.required", "task.approved", "task.started", "task.completed")), evs)

    # 清理临时目录（保留证据 JSON 在项目 eval 下）
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p2_real_e2e_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "env_note": "isolated temp Hub DB/workspace + real WorkBuddy Lead + real Qoder CN",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "results": RESULTS,
        "tasks": tasks,
        "phase2_task": row,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    try:
        hub.conn.close()
    except Exception:
        pass
    try:
        for _root in TMP.parent.glob(TMP.name + "*"):
            shutil.rmtree(_root, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())