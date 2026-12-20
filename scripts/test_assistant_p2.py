"""P2 桌宠端最小接入验收（隔离环境，不碰真实用户库/生产 Hub 账本）。

覆盖：
A. Hub execute_queued_task：必须 queued 才执行、不可绕过审批、mock 模式不调真实 CLI、CLI 入口可用；
B. 桌宠 hub_bridge + /api/assistant/*：待审批列表、拒绝、批准、非法 decision/任务、跨线程执行到 done；
C. LeadAdapter：关开关返回 None、未接入总管明确提示、WorkBuddy 解析/续写/自动重开会话（mock _run_workbuddy）；
D. reply.generate_reply 钩子：origin=self 走总管，origin!=self 不走；危机不走总管；
E. 前端静态检查（index.html 审批容器、app.js 启动遥测）；
F. 真实 uvicorn 下 SSE /api/assistant/events 收到 hello 与实时 approval.required。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import http.client
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p2-"))
os.environ["APPDATA"] = str(TMP / "appdata")
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(TMP / "hub.sqlite3"),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-workspaces"),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(TMP / "hub.sqlite3"),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(TMP / "hub.mcp.json"),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
}.items():
    os.environ[_k] = _v
(TMP / "hub.mcp.json").write_text(json.dumps({
    "mcpServers": {
        "workbench_hub": {
            "command": sys.executable,
            "args": [str(ROOT / "scripts" / "workbench_hub_mcp.py")],
            "env": {"WORKBENCH_HUB_MODE": "mock"},
        }
    }
}), encoding="utf-8")
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:240] if detail else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_p2_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _task_row(db_path: Path, tid: str) -> dict:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else {}
    finally:
        conn.close()


def _set_queued(db_path: Path, tid: str) -> None:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.execute("UPDATE tasks SET status='queued' WHERE id=?", (tid,))
    conn.commit()
    conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import db, settings_store
    from app.assistant import hub_bridge, lead
    from app.safety import rules
    from app.llm import reply as reply_mod

    hub_db = TMP / "hub.sqlite3"
    hubm = _load_hub()
    hub = hubm.Hub(hub_db)

    # ---------- A. execute_queued_task ----------
    low = hubm.call_tool(hub, "dispatch_task", {"platform": "qoder_cn", "prompt": "只回复 P2_MOCK_OK", "session": "new"})
    ck("A1_mock_low_done", low["status"] == "done" and low["mock"], low)
    high = hubm.call_tool(hub, "dispatch_task", {"platform": "qoder_cn", "prompt": "发送邮件给老板：测试高风险审批", "session": "new", "risk": "high"})
    ck("A2_high_waiting_approval", high["status"] == "waiting_approval" and high["requires_approval"], high)
    bypass = hubm.execute_queued_task(str(hub_db), high["task_id"])
    ck("A3_cannot_bypass_approval", (not bypass.get("ok")) and "STATUS_NOT_QUEUED" in bypass.get("error", ""), bypass)
    ck("A3b_still_waiting_after_bypass", _task_row(hub_db, high["task_id"])["status"] == "waiting_approval")
    _set_queued(hub_db, high["task_id"])
    ex = hubm.execute_queued_task(str(hub_db), high["task_id"])
    row = _task_row(hub_db, high["task_id"])
    ck("A4_mock_exec_ok_done", ex.get("ok") and ex.get("executor") == "mock" and row["status"] == "done", ex)
    ck("A4b_mock_result_recorded", "MOCK" in (row.get("result") or ""), (row.get("result") or "")[:160])
    again = hubm.execute_queued_task(str(hub_db), high["task_id"])
    ck("A5_reexec_rejected", (not again.get("ok")) and "STATUS_NOT_QUEUED:done" in again.get("error", ""), again)

    # CLI --execute-task
    high2 = hubm.call_tool(hub, "dispatch_task", {"platform": "workbuddy", "prompt": "付款 100 元给测试账户", "session": "new", "risk": "high"})
    _set_queued(hub_db, high2["task_id"])
    env = dict(os.environ)
    env["WORKBENCH_HUB_MODE"] = "mock"
    env["WORKBENCH_HUB_DB"] = str(hub_db)
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "workbench_hub_mcp.py"), "--execute-task", high2["task_id"]],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                          env={**env, "PYTHONUTF8": "1"})
    cli_ok = False
    try:
        cli_ok = bool(json.loads((proc.stdout or "").strip().splitlines()[-1]).get("ok"))
    except Exception:
        cli_ok = False
    ck("A6_cli_execute_task_ok", proc.returncode == 0 and cli_ok and _task_row(hub_db, high2["task_id"])["status"] == "done",
       f"rc={proc.returncode} out={proc.stdout[-200:]} err={proc.stderr[-200:]}")

    # ---------- B. 桌宠 API / hub_bridge ----------
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app
    client = TestClient(fastapi_app, client=("127.0.0.1", 45001))

    high3 = hubm.call_tool(hub, "dispatch_task", {"platform": "doubao", "prompt": "请仅回复 OK（P2 拒绝用例）删除测试标记", "session": "new", "risk": "high"})
    high4 = hubm.call_tool(hub, "dispatch_task", {"platform": "qoder_cn", "prompt": "请仅回复 OK（P2 批准用例）发送消息", "session": "new", "risk": "high"})
    pend = client.get("/api/assistant/approvals").json().get("approvals", [])
    pend_ids = {a["task_id"] for a in pend}
    ck("B1_approvals_list", high3["task_id"] in pend_ids and high4["task_id"] in pend_ids, sorted(pend_ids))
    st = client.get("/api/assistant/status?session_id=p2-sess").json()
    ck("B2_status_shape", st.get("lead") == "workbuddy" and st.get("enabled") is False and isinstance(st.get("pending_approvals"), list), list(st.keys()))

    bad = client.post(f"/api/assistant/approvals/{high3['task_id']}", json={"decision": "maybe"})
    ck("B3_bad_decision_409", bad.status_code == 409, bad.text[:200])
    nf = client.post("/api/assistant/approvals/task_not_exist", json={"decision": "approve"})
    ck("B4_not_found_404", nf.status_code == 404, nf.text[:200])

    rej = client.post(f"/api/assistant/approvals/{high3['task_id']}", json={"decision": "reject", "note": "p2 test"})
    ck("B5_reject_ok_cancelled", rej.status_code == 200 and rej.json().get("status") == "cancelled"
       and _task_row(hub_db, high3["task_id"])["status"] == "cancelled", rej.text[:200])
    rej2 = client.post(f"/api/assistant/approvals/{high3['task_id']}", json={"decision": "approve"})
    ck("B6_rejected_cannot_approve_409", rej2.status_code == 409, rej2.text[:200])

    apv = client.post(f"/api/assistant/approvals/{high4['task_id']}", json={"decision": "approve"})
    ck("B7_approve_returns_queued", apv.status_code == 200 and apv.json().get("status") == "queued", apv.text[:200])
    deadline = time.time() + 8
    while time.time() < deadline and _task_row(hub_db, high4["task_id"])["status"] not in ("done", "failed"):
        time.sleep(0.1)
    row4 = _task_row(hub_db, high4["task_id"])
    ck("B8_approved_task_reaches_done", row4["status"] == "done" and "MOCK:qoder_cn" in (row4.get("result") or ""),
       f"status={row4['status']} result={(row4.get('result') or '')[:120]}")
    pend2 = {a["task_id"] for a in client.get("/api/assistant/approvals").json().get("approvals", [])}
    ck("B9_resolved_removed_from_pending", high3["task_id"] not in pend2 and high4["task_id"] not in pend2)

    evs = hub_bridge.fetch_events_after(0, 500)
    ev_types = [e["event"] for e in evs if e["task_id"] in (high3["task_id"], high4["task_id"])]
    ck("B10_events_include_approved_rejected",
       "task.rejected" in ev_types and "task.approved" in ev_types and "task.started" in ev_types and "task.completed" in ev_types,
       ev_types)

    # ---------- C. LeadAdapter ----------
    settings_store.set("assistant.enabled", "0")
    ck("C1_disabled_returns_none", lead.generate_reply("p2-s", "你好") is None)
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "qwen")
    r_unknown = lead.generate_reply("p2-s", "你好")
    ck("C2_unknown_lead_msg", r_unknown is not None and "还没有接入" in r_unknown["reply"], r_unknown)
    settings_store.set("assistant.lead", "doubao")
    _old_doubao_exe = os.environ.get("DESKPET_ASSISTANT_DOUBAO_EXE")
    os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = str(TMP / "no-such-doubao.exe")
    try:
        r_doubao_bad = lead.generate_reply("p2-s", "你好")
        ck("C2b_doubao_unavailable_reports_missing",
           r_doubao_bad is not None and "起不来" in r_doubao_bad["reply"] and "豆包 CLI" in r_doubao_bad["reply"], r_doubao_bad)
    finally:
        if _old_doubao_exe is None:
            os.environ.pop("DESKPET_ASSISTANT_DOUBAO_EXE", None)
        else:
            os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = _old_doubao_exe
    settings_store.set("assistant.lead", "workbuddy")

    calls: list[dict] = []

    def fake_run(prompt: str, cwd: Path, remote: str):
        calls.append({"prompt": prompt, "cwd": str(cwd), "remote": remote})
        if len(calls) == 1:
            return {"reply": "第一轮回复", "session_id": "remote-A", "is_error": False, "parse_failed": False}
        if len(calls) == 2:
            return {"reply": "第二轮回复", "session_id": "remote-A", "is_error": False, "parse_failed": False}
        if len(calls) == 3:
            # 模拟续写失败（远程会话丢失且无 session_id）→ 应自动重开新会话
            return {"reply": "", "session_id": "", "is_error": True, "parse_failed": False}
        return {"reply": "重开成功", "session_id": "remote-B", "is_error": False, "parse_failed": False}

    orig_run = lead._run_workbuddy
    lead._run_workbuddy = fake_run
    try:
        r1 = lead.generate_reply("p2-lead-s", "第一句")
        ck("C3_first_turn_reply_and_remote_saved",
           r1["reply"] == "第一轮回复" and r1["source"] == "assistant_lead" and lead.get_remote_session("p2-lead-s", "workbuddy") == "remote-A",
           f"calls={len(calls)} remote={lead.get_remote_session('p2-lead-s', 'workbuddy')}")
        ck("C3b_first_prompt_has_orchestrator_rules", "workbench_hub" in calls[0]["prompt"] and calls[0]["prompt"].endswith("第一句")
           and calls[0]["remote"] == "", calls[0]["prompt"][:80])
        r2 = lead.generate_reply("p2-lead-s", "继续")
        ck("C4_second_turn_uses_resume_prompt", r2["reply"] == "第二轮回复" and calls[1]["remote"] == "remote-A"
           and calls[1]["prompt"].startswith(lead.HUB_REMINDER) and calls[1]["prompt"].endswith("继续"), calls[1])
        r3 = lead.generate_reply("p2-lead-s", "第三句")
        ck("C5_lost_remote_session_auto_reopens", r3["reply"] == "重开成功" and len(calls) == 4
           and calls[2]["remote"] == "remote-A" and calls[3]["remote"] == "" and "workbench_hub" in calls[3]["prompt"]
           and lead.get_remote_session("p2-lead-s", "workbuddy") == "remote-B",
           f"calls={len(calls)} remote={lead.get_remote_session('p2-lead-s', 'workbuddy')}")
    finally:
        lead._run_workbuddy = orig_run

    # 解析器
    wb_json = json.dumps({"type": "result", "subtype": "success", "session_id": "sess-123",
                          "result": "总管回复内容", "is_error": False}, ensure_ascii=False)
    p_ok = lead._parse_cli_result(wb_json, "", 0)
    ck("C6_parse_workbuddy_json", p_ok["reply"] == "总管回复内容" and p_ok["session_id"] == "sess-123" and not p_ok["is_error"], p_ok)
    p_arr = lead._parse_cli_result("log line\n" + json.dumps([{"type": "assistant", "message": {}}, {"type": "result", "result": "ok2", "session_id": "s2"}]), "", 0)
    ck("C7_parse_array_json_with_noise", p_arr["reply"] == "ok2" and p_arr["session_id"] == "s2", p_arr)

    # ---------- D. reply.generate_reply 钩子 ----------
    orig_crisis = rules.check_crisis
    orig_lead_gen = lead.generate_reply
    orig_detect = reply_mod.emotion_mod.detect_emotion
    hook_calls: list[tuple] = []

    def fake_lead_gen(sid, content):
        hook_calls.append((sid, content))
        return {"reply": "总管接管", "crisis": None, "source": "assistant_lead"}

    def stop_at_normal_path(*_a, **_k):
        raise RuntimeError("NORMAL_PATH_REACHED")

    try:
        rules.check_crisis = lambda content, sid: "none"
        lead.generate_reply = fake_lead_gen
        rr = reply_mod.generate_reply("p2-hook", "帮我派个活", origin="self")
        ck("D1_self_origin_goes_to_lead", rr.get("reply") == "总管接管" and len(hook_calls) == 1, rr)

        hook_calls.clear()
        reply_mod.emotion_mod.detect_emotion = stop_at_normal_path
        env_flag = None
        try:
            reply_mod.generate_reply("p2-hook", "非本人消息", origin="proactive")
        except RuntimeError as exc:
            env_flag = str(exc)
        ck("D2_other_origin_skips_lead", env_flag == "NORMAL_PATH_REACHED" and len(hook_calls) == 0,
           f"flag={env_flag} hook_calls={len(hook_calls)}")

        hook_calls.clear()
        rules.check_crisis = lambda content, sid: "high"
        env_flag = None
        try:
            reply_mod.generate_reply("p2-hook", "危机测试", origin="self")
        except RuntimeError as exc:
            env_flag = str(exc)
        ck("D3_crisis_skips_lead", env_flag == "NORMAL_PATH_REACHED" and len(hook_calls) == 0,
           f"flag={env_flag} hook_calls={len(hook_calls)}")
    finally:
        rules.check_crisis = orig_crisis
        lead.generate_reply = orig_lead_gen
        reply_mod.emotion_mod.detect_emotion = orig_detect

    # ---------- E. 前端静态检查 ----------
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
    ck("E1_html_has_assistant_bar", 'id="assistantBar"' in html and 'id="asstApprovals"' in html and 'id="asstProgress"' in html)
    ck("E2_js_wires_sse_and_approval_api",
       "/api/assistant/events" in js and "/api/assistant/approvals/" in js and "startAssistantTelemetry" in js
       and "asstDecide" in js and "approval.required" in js)
    ck("E3_js_boot_starts_telemetry", "setStatus(\"connecting\");\n    startAssistantTelemetry();" in js)
    ck("E4_no_approve_tool_for_lead_prompt",
       "不能替用户批准" in lead.ORCHESTRATOR_PROMPT and "approve_task" not in lead.ORCHESTRATOR_PROMPT)
    settings_store.set("assistant.enabled", "0")

    # ---------- F. 真实 uvicorn SSE ----------
    sse_info: dict = {"hello": False, "live_event": False, "lines": []}
    srv = None
    try:
        import uvicorn
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        srv = uvicorn.Server(cfg)
        th = threading.Thread(target=srv.run, daemon=True)
        th.start()
        for _ in range(80):
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        conn_h = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn_h.request("GET", "/api/assistant/events")
        resp = conn_h.getresponse()
        deadline = time.time() + 10
        triggered = False
        while time.time() < deadline:
            try:
                line = resp.readline()
            except socket.timeout:
                break
            if not line:
                break
            s = line.decode("utf-8", "replace").strip()
            if not s.startswith("data:"):
                continue
            payload = json.loads(s[5:].strip())
            if payload.get("type") == "hello":
                sse_info["hello"] = True
            if payload.get("type") == "hub_event":
                sse_info["lines"].append(payload.get("event"))
                if payload.get("event") == "approval.required":
                    sse_info["live_event"] = True
                    break
            if sse_info["hello"] and not triggered:
                triggered = True
                # 在读取循环里同步派发会阻塞当前线程读；放到后台线程
                def _fire():
                    time.sleep(0.2)
                    h2 = hubm.Hub(hub_db)
                    hubm.call_tool(h2, "dispatch_task", {"platform": "workbuddy", "prompt": "删除临时文件（SSE 实时事件用例）", "session": "new", "risk": "high"})
                _fire()
                time.sleep(1.0)
        conn_h.close()
    except Exception as exc:  # noqa: BLE001
        sse_info["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if srv is not None:
                srv.should_exit = True
        except Exception:
            pass
    # 为避免复杂匹配，SSE 只要求收到 hello + 任一 approval.required 实时事件
    sse_ok = bool(sse_info.get("hello")) and ("approval.required" in (sse_info.get("lines") or []))
    ck("F1_sse_hello_and_live_approval_required", sse_ok, sse_info)

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p2_verification_{args.tag}.json"
    payload = {
        "tag": args.tag,
        "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "env_note": "isolated temp APPDATA + temp Hub DB + WORKBENCH_HUB_MODE=mock (no real CLI, no production DB)",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "results": RESULTS,
        "hub_db": str(hub_db),
        "temp_dir": str(TMP),
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    if failed:
        for r in failed:
            print("FAILED:", r["name"], "|", r["detail"])
    try:
        hub.conn.close()
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())