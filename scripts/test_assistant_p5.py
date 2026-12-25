"""K309/P5 验证：小浣熊 Web 桥接外部 Python 子进程模式 + 总管提示词 + 打包配置（隔离临时库/桩页面）。

场景：打包后的 DeskPet 不含 playwright，Hub 应自动用外置 Python（F:\\AITools\\playwright-runtime 或
WORKBENCH_HUB_XHX_PYTHON）跑 scripts/xiaohuanxiong_web_bridge.py 子进程；本测试用本地桩页面模拟
小浣熊 DOM，强制 WORKBENCH_HUB_XHX_USE_SUBPROCESS=1 走子进程路径，验证派发、续写、取消与可用性。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p5-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
PROFILE = TMP / "xhx-profile"
for _k, _v in {
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_MODE": "real",
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "40",
    "WORKBENCH_HUB_XHX_PROFILE": str(PROFILE),
    "WORKBENCH_HUB_XHX_HEADLESS": "1",
    "WORKBENCH_HUB_XHX_CHANNEL": "msedge",
    "WORKBENCH_HUB_XHX_PYTHON": sys.executable,
    "WORKBENCH_HUB_XHX_USE_SUBPROCESS": "1",
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


HOME_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊P5桩-主页</title></head><body>
<div id="editor" class="ProseMirror" contenteditable="true" style="min-height:60px;border:1px solid #ccc"></div>
<button id="send" type="button" disabled onclick="send()"><svg class="lucide lucide-arrow-up" width="16" height="16"></svg></button>
<div id="toast"></div>
<script>
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  localStorage.setItem('xhx_pending_prompt', text);
  location.href='/work/chat/abcdef00-1111-2222-3333-444444444444?source=analysis';
}
</script></body></html>"""

CHAT_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊P5桩-会话</title></head><body>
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
    const d=document.createElement('div'); d.className='conversation-message group/message flex justify-start';
    const md=document.createElement('div'); md.className='markdown-body'; md.innerText='正在生成...'; d.appendChild(md);
    document.getElementById('msgs').appendChild(d);
  } else { addAssistant(pending, 'STUB_REPLY:', 900); }
}
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  hist.push({role:'user', text:text}); save(); renderAll();
  ed.innerText=''; upd();
  if(text.indexOf('FORCE_HANG')>=0){
    const d=document.createElement('div'); d.className='conversation-message group/message flex justify-start';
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

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass


def _load_hub():
    spec = importlib.util.spec_from_file_location("p5_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _task_row(tid: str) -> dict:
    c = sqlite3.connect(str(HUB_DB), timeout=10); c.row_factory = sqlite3.Row
    row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    evs = [dict(r) for r in c.execute("SELECT type, detail FROM events WHERE task_id=? ORDER BY id", (tid,)).fetchall()]
    c.close()
    d = dict(row) if row else {}
    d["events"] = evs
    return d


def _wait_terminal(tid: str, timeout=80.0) -> dict:
    t0 = time.time()
    row = {}
    while time.time() - t0 < timeout:
        row = _task_row(tid)
        if row.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(0.4)
    return row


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
        py = bridge.bridge_python()
        ck("P5_1_external_runtime_default_found",
           bool(py) and Path(py).exists() and Path(bridge.DEFAULT_RUNTIME_PYTHON).exists()
           and bridge.use_subprocess() is True,
           {"python": py, "default_runtime": bridge.DEFAULT_RUNTIME_PYTHON,
            "default_exists": Path(bridge.DEFAULT_RUNTIME_PYTHON).exists(),
            "use_subprocess": bridge.use_subprocess()})
        ck("P5_2_force_subprocess_mode", bridge.use_subprocess() is True, os.environ.get("WORKBENCH_HUB_XHX_USE_SUBPROCESS"))

        # 开发态（去掉强制子进程，本地有 playwright）应回到进程内模式
        old_force = os.environ.pop("WORKBENCH_HUB_XHX_USE_SUBPROCESS", None)
        old_home = os.environ.get("WORKBENCH_HUB_XHX_HOME", "")
        try:
            os.environ["WORKBENCH_HUB_XHX_HOME"] = "https://xiaohuanxiong.com/work/home"
            info_local = hubm._platform_available("xiaohuanxiong")
        finally:
            if old_force is not None:
                os.environ["WORKBENCH_HUB_XHX_USE_SUBPROCESS"] = old_force
            os.environ["WORKBENCH_HUB_XHX_HOME"] = old_home
        ck("P5_3_dev_local_mode_prefers_inprocess",
           info_local[0] is True and "外部 Python 子进程" not in str(info_local[1].get("note", "")),
           info_local)

        hub = hubm.Hub(HUB_DB)
        lw = hub.list_workbenches()
        xhx = next(w for w in lw["workbenches"] if w["platform"] == "xiaohuanxiong")
        ck("P5_4_list_workbenches_external_available",
           xhx["available"] is True and xhx["executor"] == "real" and "外部 Python 子进程" in (xhx.get("note") or ""),
           xhx)

        # 子进程模式：派发低风险 → done
        d1 = hub.dispatch_task("xiaohuanxiong", "SUB_ONE", "new", "", [], "low")
        t1 = _wait_terminal(d1["task_id"], 80)
        res1 = {}
        try:
            res1 = json.loads(t1.get("result") or "{}")
        except Exception:
            pass
        ck("P5_5_subprocess_dispatch_done",
           t1.get("status") == "done" and res1.get("ok") is True and res1.get("bridge") == "web"
           and "STUB_REPLY:SUB_ONE" in (res1.get("reply") or "")
           and res1.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444"
           and "/work/chat/" in (res1.get("chat_url") or ""),
           {"status": t1.get("status"), "error": (t1.get("error") or "")[:300],
            "result": {k: res1.get(k) for k in ("ok", "reply", "bridge", "remote_session_id", "chat_url")}})

        # 子进程模式：续写同会话
        r_task = hub.resume_task(d1["task_id"], "SUB_TWO")
        t2 = _wait_terminal(r_task["task_id"], 80)
        res2 = {}
        try:
            res2 = json.loads(t2.get("result") or "{}")
        except Exception:
            pass
        ck("P5_6_subprocess_resume_same_session",
           t2.get("status") == "done" and "STUB_REPLY2:SUB_TWO" in (res2.get("reply") or "")
           and res2.get("remote_session_id") == "abcdef00-1111-2222-3333-444444444444"
           and res2.get("resumed_remote_session") is True,
           {"status": t2.get("status"), "error": (t2.get("error") or "")[:300],
            "result": {k: res2.get(k) for k in ("ok", "reply", "remote_session_id", "resumed_remote_session")}})

        # 子进程模式：FORCE_HANG → cancel_task 应杀掉子进程树并留 worker_stopped_after_cancel
        h = hub.dispatch_task("xiaohuanxiong", "FORCE_HANG 持续生成", "new", "", [], "low")
        tid = h["task_id"]
        deadline = time.time() + 25
        started = False
        while time.time() < deadline:
            evs = [e["type"] for e in _task_row(tid).get("events", [])]
            if "task.started" in evs:
                started = True
                break
            time.sleep(0.2)
        time.sleep(3.0)  # 等子进程启动浏览器进入轮询
        with hubm.RUNNING_LOCK:
            has_proc = tid in hubm.RUNNING
        if not has_proc:
            try:
                _wp = int((_task_row(tid) or {}).get("worker_pid") or 0)
                has_proc = hubm._pid_alive(_wp) if _wp else False
            except Exception:
                has_proc = False
        cancel_res = hub.cancel_task(tid)
        deadline = time.time() + 35
        row_h = {}
        stopped = False
        while time.time() < deadline:
            row_h = _task_row(tid)
            if any(e["type"] == "task.cancelled" and "worker_stopped_after_cancel" in (e["detail"] or "")
                   for e in row_h.get("events", [])):
                stopped = True
                break
            time.sleep(0.4)
        time.sleep(1.0)
        with hubm.RUNNING_LOCK:
            still_run = dict(hubm.RUNNING)
            still_cancel = dict(hubm.RUNNING_CANCEL)
        ck("P5_7_subprocess_cancel_stops_worker",
           started and has_proc and cancel_res.get("changed") is True and row_h.get("status") == "cancelled"
           and stopped and not still_run and not still_cancel,
           {"started": started, "has_proc": has_proc, "cancel": cancel_res, "status": row_h.get("status"),
            "stopped": stopped, "events": [e["type"] + ":" + (e["detail"] or "")[:40] for e in row_h.get("events", [])],
            "still_run": list(still_run), "still_cancel": list(still_cancel)})

        # 坏解释器应清晰失败，不抛未捕获异常
        bad = bridge.check_external_available(r"C:\__no_such_python__\python.exe")
        ck("P5_8_bad_external_python_clear_fail", bad.get("ok") is False and bool(bad.get("missing")), bad)

        # 总管提示词已包含小浣熊与路由规则、且仍禁止替用户批准
        from app.assistant import lead
        p = lead.ORCHESTRATOR_PROMPT
        ck("P5_9_orchestrator_prompt_routes_xhx",
           "xiaohuanxiong" in p and "小浣熊当前不可用" not in p and "表格/数据分析/PPT" in p
           and "不能替用户批准" in p and "approve_task" not in p,
           p[:800])

        # 打包 spec 已把 Hub/Web 桥接脚本带进包内
        spec_txt = (ROOT / "packaging" / "deskpet.spec").read_text(encoding="utf-8")
        ck("P5_10_spec_bundles_hub_scripts",
           "workbench_hub_mcp.py" in spec_txt and "xiaohuanxiong_web_bridge.py" in spec_txt and '"scripts"' in spec_txt,
           "spec has scripts entries")
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck("P5_RUN", False, f"{type(exc).__name__}: {exc}")
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p5_verification_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "P5 subprocess web bridge (stub page + forced external python + real Hub) + prompt/spec checks",
        "python": os.environ.get("WORKBENCH_HUB_XHX_PYTHON", ""),
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "results": RESULTS,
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