"""P3 健壮性验收（K306）：审计日志脱敏 + SSE 断线重放 + 并发审批 + 缺库/缺脚本故障 + 超时提示。

隔离环境：临时 APPDATA/桌宠 DB/临时 Hub DB；不碰真实库与生产 Hub。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import hashlib
import http.client
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p3r-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
MCP_CFG = TMP / "workbench-hub.mcp.json"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
}.items():
    os.environ[_k] = _v
# K681 旧夹具修复：临时 Hub MCP 配置原先写成 {}，在 check_available 校验下 T1 必被拦截；补上指向仓库脚本的 workbench_hub 条目
MCP_CFG.write_text(json.dumps({
    "mcpServers": {
        "workbench_hub": {
            "command": sys.executable,
            "args": [str(ROOT / "scripts" / "workbench_hub_mcp.py")],
            "env": {"WORKBENCH_HUB_DB": str(HUB_DB), "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
                    "WORKBENCH_HUB_MODE": "mock", "PYTHONUTF8": "1"},
        }
    }
}, ensure_ascii=False, indent=2), encoding="utf-8")
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:400] if detail else ""), flush=True)


def _load_hub():
    spec = importlib.util.spec_from_file_location("p3r_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SSEConn:
    def __init__(self, port: int, path: str, headers: dict | None = None):
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        self.conn.request("GET", path, headers=headers or {})
        self.resp = self.conn.getresponse()
        self.hello: dict | None = None
        self.events: list[dict] = []
        self.ids: list[int] = []

    def read_some(self, want_events: int | None = None, max_seconds: float = 6.0) -> None:
        end = time.time() + max_seconds
        while time.time() < end:
            if want_events is not None and len(self.events) >= want_events:
                break
            try:
                raw = self.resp.readline()
            except socket.timeout:
                break
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("id:"):
                try:
                    self.ids.append(int(line[3:].strip()))
                except Exception:
                    pass
            elif line.startswith("data:"):
                try:
                    d = json.loads(line[5:].strip())
                except Exception:
                    continue
                if d.get("type") == "hello":
                    self.hello = d
                elif d.get("type") == "hub_event":
                    self.events.append(d)

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import db, settings_store
    from app.assistant import hub_bridge, lead
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    hubm = _load_hub()
    hub = hubm.Hub(HUB_DB)

    # ---------- 1. 审计/事件脱敏 ----------
    secret_prompt = "我的 API key 是 sk-supersecret123456，密码：hunter2，手机 13812345678，身份证 340104199001011234，帮我查天气"
    d = hub.dispatch_task("qoder_cn", secret_prompt, "new", "", [], "low")
    ck("L1_mock_dispatch_done", d["status"] == "done", d)
    audits = [dict(r) for r in hub.conn.execute("SELECT tool, args_summary, result_summary FROM tool_audit ORDER BY rowid").fetchall()]
    last_audit = audits[-1] if audits else {}
    blob = (last_audit.get("args_summary", "") + "\n" + last_audit.get("result_summary", ""))
    ck("L2_audit_no_plain_secrets",
       "sk-supersecret123456" not in blob and "hunter2" not in blob and "13812345678" not in blob and "340104199001011234" not in blob,
       blob[:300])
    ck("L3_audit_contains_masks", "sk-***" in blob and "138****5678" in blob and "***ID***" in blob, blob[:300])
    ck("L4_redact_unit",
       hubm.redact_text("Authorization: Bearer abcdef123456 token=xyz987654321") .count("***") >= 2
       and "abcdef123456" not in hubm.redact_text("Authorization: Bearer abcdef123456")
       and "xyz987654321" not in hubm.redact_text("token=xyz987654321"),
       hubm.redact_text("Authorization: Bearer abcdef123456 token=xyz987654321"))

    # ---------- 2. 并发审批：两个请求同时 approve 只能成功一个 ----------
    h_task = hub.dispatch_task("qoder_cn", "删除测试并发审批任务", "new", "", [], "high")
    c1 = TestClient(fastapi_app, client=("127.0.0.1", 45101))
    c2 = TestClient(fastapi_app, client=("127.0.0.1", 45102))

    def _approve(client):
        r = client.post(f"/api/assistant/approvals/{h_task['task_id']}", json={"decision": "approve"})
        return r.status_code, r.text[:200]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(_approve, c1)
        f2 = ex.submit(_approve, c2)
        r1 = f1.result(timeout=20)
        r2 = f2.result(timeout=20)
    codes = sorted([r1[0], r2[0]])
    deadline = time.time() + 6
    row = {}
    while time.time() < deadline:
        conn = sqlite3.connect(str(HUB_DB), timeout=10)
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT status, result FROM tasks WHERE id=?", (h_task["task_id"],)).fetchone())
        conn.close()
        if row["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    approved_events = hub.conn.execute("SELECT COUNT(*) c FROM events WHERE task_id=? AND type='task.approved'",
                                       (h_task["task_id"],)).fetchone()["c"]
    ck("C1_concurrent_approve_one_wins", codes == [200, 409] and approved_events == 1,
       f"codes={codes} approved_events={approved_events} r1={r1} r2={r2}")
    ck("C2_approved_task_done_once", row.get("status") == "done" and "MOCK" in (row.get("result") or ""), row)

    # ---------- 3. 缺库 / 缺脚本故障 ----------
    old_db = os.environ["DESKPET_ASSISTANT_HUB_DB"]
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(TMP / "no-such-hub.sqlite3")
    st_missing = c1.get("/api/assistant/status?session_id=x")
    ap_missing = c1.get("/api/assistant/approvals")
    post_missing = c1.post("/api/assistant/approvals/task_x", json={"decision": "approve"})
    ck("F1_missing_hub_db_status_ok_empty",
       st_missing.status_code == 200 and st_missing.json().get("hub_db_exists") is False
       and st_missing.json().get("pending_approvals") == [] and ap_missing.json().get("approvals") == [],
       f"st={st_missing.status_code} ap={ap_missing.status_code}")
    ck("F2_missing_hub_db_post_clear_error",
       post_missing.status_code == 500 and (post_missing.json().get("detail") or {}).get("code") == "hub_db_missing",
       post_missing.text[:200])
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = old_db

    h_task2 = hub.dispatch_task("qoder_cn", "付款测试缺脚本回滚", "new", "", [], "high")
    old_script = os.environ["DESKPET_ASSISTANT_HUB_SCRIPT"]
    os.environ["DESKPET_ASSISTANT_HUB_SCRIPT"] = str(TMP / "no-such-hub-script.py")
    # hub_bridge 缓存过模块；缺脚本测试需要先清缓存
    hub_bridge._HUB_MOD = None
    post_missing2 = c1.post(f"/api/assistant/approvals/{h_task2['task_id']}", json={"decision": "approve"})
    conn = sqlite3.connect(str(HUB_DB), timeout=10)
    conn.row_factory = sqlite3.Row
    row2 = dict(conn.execute("SELECT status FROM tasks WHERE id=?", (h_task2["task_id"],)).fetchone())
    conn.close()
    ck("F3_missing_hub_script_rolls_back_to_waiting",
       post_missing2.status_code == 500 and (post_missing2.json().get("detail") or {}).get("code") == "hub_script_missing"
       and row2["status"] == "waiting_approval",
       f"resp={post_missing2.text[:160]} status={row2['status']}")
    os.environ["DESKPET_ASSISTANT_HUB_SCRIPT"] = old_script
    hub_bridge._HUB_MOD = None
    post_ok2 = c1.post(f"/api/assistant/approvals/{h_task2['task_id']}", json={"decision": "approve"})
    ck("F4_restored_script_approve_ok", post_ok2.status_code == 200 and post_ok2.json().get("status") == "queued", post_ok2.text[:160])
    deadline = time.time() + 6
    while time.time() < deadline:
        conn = sqlite3.connect(str(HUB_DB), timeout=10)
        conn.row_factory = sqlite3.Row
        row2b = dict(conn.execute("SELECT status FROM tasks WHERE id=?", (h_task2["task_id"],)).fetchone())
        conn.close()
        if row2b["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    ck("F5_restored_script_task_done", row2b["status"] == "done", row2b)

    # ---------- 4. 总管超时提示 ----------
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.timeout_s", "30")
    orig_run_w = lead._run_workbuddy
    lead._run_workbuddy = lambda prompt, cwd, remote: {"reply": "", "session_id": "", "is_error": True,
                                                       "timed_out": True, "parse_failed": False}
    try:
        rt = lead.generate_reply("p3r-timeout", "慢任务")
        ck("T1_lead_timeout_returns_friendly_message",
           rt is not None and "超过" in rt["reply"] and "30" in rt["reply"], rt)
    finally:
        lead._run_workbuddy = orig_run_w
    settings_store.set("assistant.enabled", "0")

    # ---------- 5. 前端/后端断线重放接线 ----------
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
    api_src = (ROOT / "app" / "api" / "assistant.py").read_text(encoding="utf-8", errors="replace")
    ck("S0_sse_replay_wiring",
       "lastEventId" in js and 'qs.push("after="' in js and "eid <= asst.lastEventId" in js
       and "_replay_start_id" in api_src and "last-event-id" in api_src and "yield _sse(row, eid" in api_src)

    # ---------- 6. 真实 uvicorn SSE：after=0 回放 + Last-Event-ID 重放 ----------
    srv = None
    sse_info: dict = {}
    try:
        import uvicorn
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
        cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        srv = uvicorn.Server(cfg)
        threading.Thread(target=srv.run, daemon=True).start()
        for _ in range(80):
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=0.2); s.close(); break
            except OSError:
                time.sleep(0.1)

        total_events = hub_bridge.max_event_id()
        # 6a. after=0 应回放全部历史事件，且带 id: 行
        sc1 = SSEConn(port, "/api/assistant/events?after=0")
        sc1.read_some(want_events=total_events, max_seconds=8.0)
        ck("S1_after_zero_replays_history_with_ids",
           bool(sc1.hello) and sc1.hello.get("replayed_from") == 0
           and len(sc1.events) >= total_events and len(sc1.ids) >= len(sc1.events)
           and min(sc1.ids) == 1 and sc1.ids == sorted(sc1.ids),
           f"hello_from={sc1.hello and sc1.hello.get('replayed_from')} events={len(sc1.events)} ids={len(sc1.ids)} total={total_events}")
        sc1.close()

        # 6b. Last-Event-ID 头：只补这之后的新事件
        since = hub_bridge.max_event_id()
        h_new = hub.dispatch_task("qoder_cn", "删除重放测试事件", "new", "", [], "high")
        sc2 = SSEConn(port, "/api/assistant/events", headers={"Last-Event-ID": str(since)})
        sc2.read_some(want_events=2, max_seconds=8.0)
        sc2.close()
        ck("S2_last_event_id_replays_only_new_events",
           bool(sc2.hello) and sc2.hello.get("replayed_from") == since
           and len(sc2.events) >= 2 and all(int(e.get("event_id", 0)) > since for e in sc2.events)
           and any(e.get("task_id") == h_new["task_id"] and e.get("event") == "approval.required" for e in sc2.events)
           and sc2.ids[:len(sc2.events)] == sorted(sc2.ids[:len(sc2.events)])
           and min(sc2.ids) > since,
           f"since={since} hello_from={sc2.hello and sc2.hello.get('replayed_from')} events={[(e.get('event_id'), e.get('event')) for e in sc2.events]} ids={sc2.ids}")

        # 6c. 非法 after 回退到“只推新事件”，不 500
        sc3 = SSEConn(port, "/api/assistant/events?after=not-a-number")
        sc3.read_some(want_events=None, max_seconds=1.5)
        sc3.close()
        ck("S3_invalid_after_graceful_tail",
           bool(sc3.hello) and sc3.hello.get("replayed_from") is None and len(sc3.events) == 0,
           f"hello_from={sc3.hello and sc3.hello.get('replayed_from')} events={len(sc3.events)}")
        sse_info = {"total_events": total_events, "since": since, "replayed_events": len(sc2.events)}
    except Exception as exc:  # noqa: BLE001
        ck("S_uvicorn_sse", False, f"{type(exc).__name__}: {exc}")
    finally:
        try:
            if srv is not None:
                srv.should_exit = True
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p3_robustness_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "robustness(mock Hub + real uvicorn SSE)",
        "env_note": "isolated temp APPDATA + temp Hub DB; no real CLI",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "results": RESULTS, "sse": sse_info,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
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
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())