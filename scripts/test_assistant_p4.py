"""K307 小浣熊 Web 桥接（P4）验证：本地桩页面 + 真实 Hub/桌宠审批链路（隔离临时库）。

说明：桩页面模拟小浣熊工作台的 ProseMirror 编辑器、发送按钮、会话页助手消息动作条
（复制回复/重新生成）与“对话次数超限，请登录后继续使用”提示；真实站点登录后联调另测。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p4-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
MCP_CFG = TMP / "workbench-hub.mcp.json"
PROFILE = TMP / "xhx-profile"
MCP_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": "python", "args": []}}}), encoding="utf-8")
for _k, _v in {
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "40",
    "WORKBENCH_HUB_XHX_PROFILE": str(PROFILE),
    "WORKBENCH_HUB_XHX_HEADLESS": "1",
    "WORKBENCH_HUB_XHX_CHANNEL": "msedge",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


HOME_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊桩-主页</title></head><body>
<div id="editor" class="ProseMirror" contenteditable="true" style="min-height:60px;border:1px solid #ccc"></div>
<button id="send" type="button" disabled onclick="send()"><svg class="lucide lucide-arrow-up" width="16" height="16"></svg></button>
<div id="toast"></div>
<script>
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  if(text.indexOf('FORCE_LOGIN')>=0){ document.getElementById('toast').innerText='对话次数超限，请登录后继续使用'; return; }
  localStorage.setItem('xhx_pending_prompt', text);
  location.href='/work/chat/abcdef00-1111-2222-3333-444444444444?source=analysis';
}
</script></body></html>"""

CHAT_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊桩-会话</title></head><body>
<div id="msgs"></div>
<div id="editor" class="ProseMirror" contenteditable="true" style="min-height:40px;border:1px solid #ccc"></div>
<button id="send" type="button" disabled onclick="send()"><svg class="lucide lucide-arrow-up" width="16" height="16"></svg></button>
<div id="toast"></div>
<script>
const CHAT='abcdef00-1111-2222-3333-444444444444';
let hist=[]; try{ hist=JSON.parse(localStorage.getItem('xhx_hist_'+CHAT)||'[]'); }catch(e){ hist=[]; }
function save(){ localStorage.setItem('xhx_hist_'+CHAT, JSON.stringify(hist)); }
function renderAll(){
  const box=document.getElementById('msgs'); box.innerHTML='';
  hist.forEach(function(m){
    const d=document.createElement('div');
    d.className = m.role==='user' ? 'conversation-message group/message w-full flex justify-end mb-4' : 'conversation-message group/message flex justify-start';
    const md=document.createElement('div'); md.className='markdown-body'; md.innerText=m.text; d.appendChild(md);
    if(m.role==='assistant' && m.done){ const b=document.createElement('button'); b.setAttribute('aria-label','复制回复'); d.appendChild(b); }
    box.appendChild(d);
  });
}
function addAssistant(prompt, prefix, delay){
  const d=document.createElement('div'); d.className='conversation-message group/message flex justify-start';
  const md=document.createElement('div'); md.className='markdown-body'; md.innerText='正在生成...'; d.appendChild(md);
  document.getElementById('msgs').appendChild(d);
  setTimeout(function(){
    const t=prefix+prompt; md.innerText=t;
    const b=document.createElement('button'); b.setAttribute('aria-label','复制回复'); d.appendChild(b);
    hist.push({role:'assistant', text:t, done:true}); save();
  }, delay);
}
renderAll();
const pending=localStorage.getItem('xhx_pending_prompt');
if(pending){
  localStorage.removeItem('xhx_pending_prompt');
  hist.push({role:'user', text:pending}); save(); renderAll();
  if(pending.indexOf('FORCE_HANG')>=0){
    const d=document.createElement('div'); d.className='conversation-message group/message justify-start';
    const md=document.createElement('div'); md.className='markdown-body'; md.innerText='正在生成...'; d.appendChild(md);
    document.getElementById('msgs').appendChild(d);
  } else { addAssistant(pending, 'STUB_REPLY:', 900); }
}
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  if(text.indexOf('FORCE_LOGIN')>=0){ document.getElementById('toast').innerText='对话次数超限，请登录后继续使用'; return; }
  hist.push({role:'user', text:text}); save(); renderAll();
  ed.innerText=''; upd();
  if(text.indexOf('FORCE_HANG')>=0){
    const d=document.createElement('div'); d.className='conversation-message group/message justify-start';
    const md=document.createElement('div'); md.className='markdown-body'; md.innerText='正在生成...'; d.appendChild(md);
    document.getElementById('msgs').appendChild(d);
  } else { addAssistant(text, 'STUB_REPLY2:', 800); }
}
</script></body></html>"""


class _StubHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/work/home") or self.path == "/":
            body = HOME_HTML
        elif self.path.startswith("/work/chat/"):
            body = CHAT_HTML
        else:
            self.send_response(404); self.end_headers(); return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def _load_hub():
    spec = importlib.util.spec_from_file_location("p4_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _task_row(hubm, tid: str) -> dict:
    c = sqlite3.connect(str(HUB_DB), timeout=10); c.row_factory = sqlite3.Row
    row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    evs = [dict(r) for r in c.execute("SELECT type, detail FROM events WHERE task_id=? ORDER BY id", (tid,)).fetchall()]
    c.close()
    d = dict(row) if row else {}
    d["events"] = evs
    return d


def _wait_done(hubm, tid: str, timeout=30.0) -> dict:
    return hubm.Hub(HUB_DB).wait_task(tid, timeout)["task"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="20261219")
    args = ap.parse_args()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ["WORKBENCH_HUB_XHX_HOME"] = f"http://127.0.0.1:{port}/work/home"

    try:
        hubm = _load_hub()
        bridge = hubm._xhx_bridge()
        avail = bridge.check_available()
        ck("P4_1_bridge_check_available", avail.get("ok") is True and not avail.get("missing"), avail)
        ck("P4_2_stub_env_used", bridge.home_url() == f"http://127.0.0.1:{port}/work/home" and str(bridge.profile_dir()) == str(PROFILE),
           f"home={bridge.home_url()} profile={bridge.profile_dir()}")

        # mock 模式：小浣熊现在应可派（mock 结果）
        os.environ["WORKBENCH_HUB_MODE"] = "mock"
        hub = hubm.Hub(HUB_DB)
        lw = hub.list_workbenches()
        xhx = next(w for w in lw["workbenches"] if w["platform"] == "xiaohuanxiong")
        ck("P4_3_list_workbenches_xhx_available", xhx["available"] is True and xhx["executor"] == "mock" and "Playwright" in (xhx.get("note") or ""), xhx)
        d_mock = hub.dispatch_task("xiaohuanxiong", "MOCK_XHX_TASK", "new", "", [], "low")
        ck("P4_4_mock_dispatch_xhx_done", d_mock["status"] == "done" and d_mock["mock"] is True, d_mock)

        os.environ["WORKBENCH_HUB_MODE"] = "real"
        lw2 = hub.list_workbenches()
        xhx2 = next(w for w in lw2["workbenches"] if w["platform"] == "xiaohuanxiong")
        ck("P4_5_list_workbenches_xhx_real", xhx2["available"] is True and xhx2["executor"] == "real", xhx2)

        # 直接桥接：新建 + 续写
        r1 = bridge.run_task("STUB_ONE", timeout_s=15)
        ck("P4_6_bridge_new_task_stub_ok",
           r1.get("ok") is True and "STUB_REPLY:STUB_ONE" in (r1.get("reply") or "")
           and r1.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444" and "/work/chat/" in (r1.get("chat_url") or ""),
           {k: r1.get(k) for k in ("ok", "reply", "remote_session_id", "chat_url", "elapsed_s", "error")})
        r2 = bridge.run_task("STUB_TWO", timeout_s=15, resume_session_id="abcdef00-1111-2222-3333-444444444444")
        ck("P4_7_bridge_resume_same_chat_stub_ok",
           r2.get("ok") is True and "STUB_REPLY2:STUB_TWO" in (r2.get("reply") or "")
           and r2.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444",
           {k: r2.get(k) for k in ("ok", "reply", "remote_session_id", "chat_url", "elapsed_s", "error")})

        # Hub 真实 real 模式：dispatch_task(xiaohuanxiong) 走 Web 桥接
        d1 = hub.dispatch_task("xiaohuanxiong", "HUB_STUB_ONE", "new", "", [], "low")
        ck("P4_8_hub_dispatch_xhx_accepted", d1["status"] == "running" and d1["platform"] == "xiaohuanxiong", d1)
        t1 = _wait_done(hubm, d1["task_id"], 30)
        res1 = json.loads(t1.get("result") or "{}")
        ck("P4_9_hub_xhx_task_done_with_reply",
           t1.get("status") == "done" and res1.get("ok") is True and res1.get("bridge") == "web"
           and "STUB_REPLY:HUB_STUB_ONE" in (res1.get("reply") or "")
           and res1.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444" and "/work/chat/" in (res1.get("chat_url") or ""),
           {"status": t1.get("status"), "result": {k: res1.get(k) for k in ("ok", "reply", "bridge", "remote_session_id", "chat_url")}, "error": t1.get("error")})
        ck("P4_10_hub_xhx_events_and_remote_session",
           [e["type"] for e in t1["events"]][:3] == ["created", "task.started", "task.completed"]
           or ("task.started" in [e["type"] for e in t1["events"]] and "task.completed" in [e["type"] for e in t1["events"]]),
           [(e["type"], e["detail"]) for e in t1["events"]])
        c = sqlite3.connect(str(HUB_DB)); c.row_factory = sqlite3.Row
        sess = dict(c.execute("SELECT session_id, remote_session_id FROM sessions WHERE session_id=?", (d1["session_id"],)).fetchone())
        c.close()
        ck("P4_11_hub_session_remote_set", sess["remote_session_id"] == "abcdef00-1111-2222-3333-444444444444", sess)

        # resume_task 同会话续写
        r_task = hub.resume_task(d1["task_id"], "HUB_STUB_TWO")
        t2 = _wait_done(hubm, r_task["task_id"], 30)
        res2 = json.loads(t2.get("result") or "{}")
        ck("P4_12_hub_resume_xhx_same_remote",
           t2.get("status") == "done" and "STUB_REPLY2:HUB_STUB_TWO" in (res2.get("reply") or "")
           and res2.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444" and res2.get("resumed_remote_session") is True,
           {"status": t2.get("status"), "reply": res2.get("reply"), "remote": res2.get("remote_session_id"), "resumed": res2.get("resumed_remote_session")})

        # 高风险：走桌宠 hub_bridge 确定性审批 → in-process execute_queued_task → Web 桥接
        from app.config import config as _cfg
        _cfg.data_dir = TMP / "appdata" / "data"
        _cfg.db_path = _cfg.data_dir / "deskpet.db"
        from app.assistant import hub_bridge
        hub_bridge._HUB_MOD = None
        h = hub.dispatch_task("xiaohuanxiong", "删除小浣熊高风险审批测试任务", "new", "", [], "high")
        ck("P4_13_hub_xhx_high_waits_approval", h["status"] == "waiting_approval" and h["requires_approval"] is True, h)
        dec = hub_bridge.decide_approval(h["task_id"], "approve", "p4 test")
        ck("P4_14_deskpet_approve_queued", dec.get("ok") is True and dec.get("status") == "queued", dec)
        t3 = _wait_done(hubm, h["task_id"], 30)
        res3 = json.loads(t3.get("result") or "{}")
        ck("P4_15_approved_xhx_task_done",
           t3.get("status") == "done" and "STUB_REPLY:删除小浣熊高风险审批测试任务" in (res3.get("reply") or "")
           and [e["type"] for e in t3["events"]].count("task.approved") == 1,
           {"status": t3.get("status"), "reply": res3.get("reply"), "events": [e["type"] for e in t3["events"]]})

        # 登录/额度提示快速失败
        r_login = bridge.run_task("FORCE_LOGIN 请回复", timeout_s=12)
        ck("P4_16_bridge_login_required_fast_fail",
           r_login.get("ok") is False and r_login.get("login_required") is True and not r_login.get("timed_out")
           and "LOGIN_REQUIRED" in (r_login.get("error") or "") and float(r_login.get("elapsed_s") or 99) < 12,
           {k: r_login.get(k) for k in ("ok", "login_required", "timed_out", "error", "elapsed_s")})
        h_login = hub.dispatch_task("xiaohuanxiong", "FORCE_LOGIN 测试派发", "new", "", [], "low")
        t_login = _wait_done(hubm, h_login["task_id"], 30)
        res_login = json.loads(t_login.get("result") or "{}")
        ck("P4_17_hub_login_required_reported",
           t_login.get("status") == "failed" and "LOGIN_REQUIRED" in (t_login.get("error") or "")
           and res_login.get("login_required") is True,
           {"status": t_login.get("status"), "error": (t_login.get("error") or "")[:160], "login_required": res_login.get("login_required")})

        # 取消：FORCE_HANG 永不完成，cancel_task 应让浏览器线程尽快停止并留痕
        h_hang = hub.dispatch_task("xiaohuanxiong", "FORCE_HANG 一直生成", "new", "", [], "low")
        deadline = time.time() + 15
        started = False
        while time.time() < deadline:
            evs = [e["type"] for e in _task_row(hubm, h_hang["task_id"]).get("events", [])]
            if "task.started" in evs:
                started = True
                break
            time.sleep(0.2)
        time.sleep(2.0)  # 等浏览器启动并进入等待回复循环
        cancel_res = hub.cancel_task(h_hang["task_id"])
        deadline = time.time() + 30
        cancelled_event = False
        row_hang = {}
        while time.time() < deadline:
            row_hang = _task_row(hubm, h_hang["task_id"])
            if any(e["type"] == "task.cancelled" and "worker_stopped_after_cancel" in (e["detail"] or "") for e in row_hang.get("events", [])):
                cancelled_event = True
                break
            time.sleep(0.5)
        with hubm.RUNNING_LOCK:
            still_running = dict(hubm.RUNNING_CANCEL)
        ck("P4_18_hub_cancel_xhx_worker_stops",
           started and cancel_res.get("changed") is True and row_hang.get("status") == "cancelled" and cancelled_event and not still_running,
           {"started": started, "cancel_res": cancel_res, "status": row_hang.get("status"), "event": cancelled_event,
            "events": [e["type"] + ":" + (e["detail"] or "")[:40] for e in row_hang.get("events", [])], "still_running": list(still_running)})
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck("P4_RUN", False, f"{type(exc).__name__}: {exc}")
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p4_verification_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "P4 xiaohuanxiong web bridge (local stub page + real Playwright/Edge + real Hub/deskpet approval)",
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "note": "桩页面模拟小浣熊 DOM；真实站点访客额度已用尽，真实登录联调另见 p4_real_probe",
        "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed and RESULTS else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    for r in failed:
        print("FAILED:", r["name"], "|", r["detail"])
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if (not failed and RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())