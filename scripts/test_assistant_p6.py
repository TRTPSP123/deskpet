"""K311/P6 验证：小浣熊 Web 桥接附件上传（本地桩页面，隔离临时库/临时 profile）。

覆盖：
- 桥接 validate_files：不存在 / 超数量 / 超总大小 快速失败（不启动浏览器）
- Hub 进程内模式：带附件派发 → 页面真实 file input 收到文件、助手回复含文件名与文件内容
- Hub 子进程模式：带附件派发 → --file 参数透传、助手回复含文件名与内容
- 相对路径附件按任务 cwd 解析
- resume_task 带附件续写
- 可用性 note 不再写“文件上传暂未支持”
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p6-"))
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
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:500] if detail else ""), flush=True)


HOME_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊P6桩-主页</title></head><body>
<div data-chat-composer="true" style="border:1px solid #ddd;padding:8px">
  <div id="chips" style="white-space:pre-wrap;color:#2a7"></div>
  <input id="filein" type="file" multiple style="display:none" onchange="onFiles(event)">
  <div id="editor" class="ProseMirror" contenteditable="true" style="min-height:60px;border:1px solid #ccc"></div>
  <button id="send" type="button" disabled onclick="send()"><svg class="lucide lucide-arrow-up" width="16" height="16"></svg></button>
</div>
<script>
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function onFiles(ev){
  const fs=Array.from(ev.target.files||[]);
  if(!fs.length) return;
  const out=new Array(fs.length); let done=0;
  fs.forEach(function(f, i){
    const r=new FileReader();
    r.onload=function(){
      out[i]={name:f.name, text:String(r.result||'')};
      done++;
      if(done===fs.length){
        window.__attached=out;
        document.getElementById('chips').innerText = out.map(function(x){ return x.name+' ('+x.text.length+' B)'; }).join('\n');
      }
    };
    r.readAsText(f);
  });
}
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  localStorage.setItem('xhx_pending_prompt', text);
  localStorage.setItem('xhx_pending_files', JSON.stringify(window.__attached||[]));
  location.href='/work/chat/abcdef00-1111-2222-3333-444444444444?source=analysis';
}
</script></body></html>"""

CHAT_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>小浣熊P6桩-会话</title></head><body>
<div id="msgs"></div>
<div data-chat-composer="true" style="border:1px solid #ddd;padding:8px">
  <div id="chips" style="white-space:pre-wrap;color:#2a7"></div>
  <input id="filein" type="file" multiple style="display:none" onchange="onFiles(event)">
  <div id="editor" class="ProseMirror" contenteditable="true" style="min-height:40px;border:1px solid #ccc"></div>
  <button id="send" type="button" disabled onclick="send()"><svg class="lucide lucide-arrow-up" width="16" height="16"></svg></button>
</div>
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
function addAssistant(reply, delay){
  const d=document.createElement('div'); d.className='conversation-message group/message flex justify-start';
  const md=document.createElement('div'); md.className='markdown-body'; md.innerText='正在生成...'; d.appendChild(md);
  document.getElementById('msgs').appendChild(d);
  setTimeout(function(){
    md.innerText=reply;
    const b=document.createElement('button'); b.setAttribute('aria-label','复制回复'); d.appendChild(b);
    hist.push({role:'assistant', text:reply, done:true}); save();
  }, delay);
}
function fileMarker(files){
  if(!files || !files.length) return ' |FILES:none';
  return ' |FILES:' + files.map(function(f){ return f.name; }).join('+')
       + ' |CONTENT:' + files.map(function(f){ return f.text; }).join('+');
}
renderAll();
const pending=localStorage.getItem('xhx_pending_prompt');
if(pending){
  let pf=[]; try{ pf=JSON.parse(localStorage.getItem('xhx_pending_files')||'[]'); }catch(e){ pf=[]; }
  localStorage.removeItem('xhx_pending_prompt');
  localStorage.removeItem('xhx_pending_files');
  const reply='STUB_REPLY:' + pending + fileMarker(pf);
  hist.push({role:'user', text:pending}); save(); renderAll();
  addAssistant(reply, 900);
}
const ed=document.getElementById('editor'), btn=document.getElementById('send');
function upd(){ btn.disabled = !(ed.innerText||'').trim(); }
ed.addEventListener('input', upd); upd();
function onFiles(ev){
  const fs=Array.from(ev.target.files||[]);
  if(!fs.length) return;
  const out=new Array(fs.length); let done=0;
  fs.forEach(function(f, i){
    const r=new FileReader();
    r.onload=function(){
      out[i]={name:f.name, text:String(r.result||'')};
      done++;
      if(done===fs.length){
        window.__attached=out;
        document.getElementById('chips').innerText = out.map(function(x){ return x.name+' ('+x.text.length+' B)'; }).join('\n');
      }
    };
    r.readAsText(f);
  });
}
function send(){
  const text=(ed.innerText||'').trim(); if(!text) return;
  const att=window.__attached||[];
  hist.push({role:'user', text:text}); save(); renderAll();
  ed.innerText=''; upd();
  addAssistant('STUB_REPLY2:' + text + fileMarker(att), 800);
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
    spec = importlib.util.spec_from_file_location("p6_hub", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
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


def _wait_terminal(tid: str, timeout=85.0) -> dict:
    t0 = time.time()
    row = {}
    while time.time() - t0 < timeout:
        row = _task_row(tid)
        if row.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(0.4)
    return row


def _parse_result(row: dict) -> dict:
    try:
        return json.loads(row.get("result") or "{}")
    except Exception:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="20261219")
    args = ap.parse_args()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ["WORKBENCH_HUB_XHX_HOME"] = f"http://127.0.0.1:{port}/work/home"
    hub = None

    try:
        hubm = _load_hub()
        bridge = hubm._xhx_bridge()

        # 1) 桥接前置校验：不存在的文件快速失败，不启动浏览器
        t0 = time.time()
        res_missing = bridge.run_task("读取附件", timeout_s=20, files=[str(TMP / "nope.txt")])
        ck("P6_1_missing_file_fast_fail",
           res_missing.get("ok") is False and str(res_missing.get("error", "")).startswith("FILE_NOT_FOUND")
           and res_missing.get("attached_files") == 0 and (time.time() - t0) < 5.0,
           res_missing)

        # 2) 数量上限 >5
        many = []
        for i in range(6):
            p = TMP / f"many_{i}.txt"
            p.write_text(f"M{i}", encoding="utf-8")
            many.append(str(p))
        res_many = bridge.run_task("读取附件", timeout_s=20, files=many)
        ck("P6_2_too_many_files_rejected",
           res_many.get("ok") is False and str(res_many.get("error", "")).startswith("TOO_MANY_FILES"),
           res_many)

        # 3) 总大小上限（临时调小阈值，避免写 80MB 文件）
        old_max = bridge.MAX_TOTAL_BYTES
        try:
            bridge.MAX_TOTAL_BYTES = 10
            a = TMP / "big_a.txt"; a.write_text("123456", encoding="utf-8")
            b = TMP / "big_b.txt"; b.write_text("123456", encoding="utf-8")
            res_big = bridge.run_task("读取附件", timeout_s=20, files=[str(a), str(b)])
        finally:
            bridge.MAX_TOTAL_BYTES = old_max
        ck("P6_3_total_size_limit_rejected",
           res_big.get("ok") is False and str(res_big.get("error", "")).startswith("FILES_TOO_LARGE"),
           res_big)

        # 准备测试附件
        fa = TMP / "alpha.txt"; fa.write_text("AAA111", encoding="utf-8")
        fb = TMP / "beta.txt"; fb.write_text("BBB222", encoding="utf-8")
        fc = TMP / "gamma.txt"; fc.write_text("GAMMA333", encoding="utf-8")
        fd = TMP / "delta.txt"; fd.write_text("DELTA444", encoding="utf-8")

        # 4) note 文案更新
        notes = []
        old_force = os.environ.pop("WORKBENCH_HUB_XHX_USE_SUBPROCESS", None)
        old_home = os.environ.get("WORKBENCH_HUB_XHX_HOME", "")
        try:
            os.environ["WORKBENCH_HUB_XHX_HOME"] = "https://xiaohuanxiong.com/work/home"
            avail_local = hubm._platform_available("xiaohuanxiong")
        finally:
            if old_force is not None:
                os.environ["WORKBENCH_HUB_XHX_USE_SUBPROCESS"] = old_force
            os.environ["WORKBENCH_HUB_XHX_HOME"] = old_home
        notes.append(avail_local[1].get("note", "") if isinstance(avail_local, tuple) else "")
        notes.append(hubm.PLATFORMS["xiaohuanxiong"].get("note", ""))
        ck("P6_4_notes_updated_file_upload_supported",
           all("支持附件" in n for n in notes) and all("暂未支持" not in n for n in notes if n),
           notes)

        hub = hubm.Hub(HUB_DB)
        lw = hub.list_workbenches()
        xhx = next(w for w in lw["workbenches"] if w["platform"] == "xiaohuanxiong")
        ck("P6_5_list_workbenches_note_updated",
           "支持附件" in (xhx.get("note") or "") and "暂未支持" not in (xhx.get("note") or ""), xhx)

        # 5) 进程内模式：开发态系统 Python 有 playwright → 直接线程内跑桥接
        old_force = os.environ.pop("WORKBENCH_HUB_XHX_USE_SUBPROCESS", None)
        try:
            inproc_ready = bridge.use_subprocess() is False
        except Exception:
            inproc_ready = False
        ck("P6_6_inprocess_mode_ready", inproc_ready, {"use_subprocess": bridge.use_subprocess()})
        d1 = hub.dispatch_task("xiaohuanxiong", "读取附件内容", "new", "", [str(fa), str(fb)], "low")
        t1 = _wait_terminal(d1["task_id"], 85)
        r1 = _parse_result(t1)
        reply1 = r1.get("reply") or ""
        ck("P6_7_inprocess_dispatch_with_two_files",
           t1.get("status") == "done" and r1.get("ok") is True and r1.get("attached_files") == 2
           and "STUB_REPLY:" in reply1 and "|FILES:alpha.txt+beta.txt" in reply1
           and "|CONTENT:AAA111+BBB222" in reply1,
           {"status": t1.get("status"), "error": (t1.get("error") or "")[:300],
            "reply": reply1[:500],
            "result": {k: r1.get(k) for k in ("ok", "attached_files", "remote_session_id", "chat_url")}})
        if old_force is not None:
            os.environ["WORKBENCH_HUB_XHX_USE_SUBPROCESS"] = old_force

        # 6) 子进程模式：强制外部 Python → --file 参数透传
        os.environ["WORKBENCH_HUB_XHX_USE_SUBPROCESS"] = "1"
        d2 = hub.dispatch_task("xiaohuanxiong", "读取附件内容", "new", "", [str(fc)], "low")
        t2 = _wait_terminal(d2["task_id"], 85)
        r2 = _parse_result(t2)
        reply2 = r2.get("reply") or ""
        started_evs = [e.get("detail", "") for e in t2.get("events", []) if e.get("type") == "task.started"]
        ck("P6_8_subprocess_dispatch_with_file",
           t2.get("status") == "done" and r2.get("ok") is True and r2.get("attached_files") == 1
           and "|FILES:gamma.txt" in reply2 and "|CONTENT:GAMMA333" in reply2
           and any("files=1" in s for s in started_evs),
           {"status": t2.get("status"), "error": (t2.get("error") or "")[:300],
            "reply": reply2[:500], "started_events": started_evs,
            "result": {k: r2.get(k) for k in ("ok", "attached_files", "remote_session_id", "bridge")}})

        # 7) 子进程模式：resume_task 带附件续写
        r_task = hub.resume_task(d2["task_id"], "继续读附件", [str(fd)])
        t3 = _wait_terminal(r_task["task_id"], 85)
        r3 = _parse_result(t3)
        reply3 = r3.get("reply") or ""
        ck("P6_9_subprocess_resume_with_file",
           t3.get("status") == "done" and "STUB_REPLY2:" in reply3
           and "|FILES:delta.txt" in reply3 and "|CONTENT:DELTA444" in reply3
           and r3.get("resumed_remote_session") is True and r3.get("attached_files") == 1,
           {"status": t3.get("status"), "error": (t3.get("error") or "")[:300],
            "reply": reply3[:500],
            "result": {k: r3.get(k) for k in ("ok", "attached_files", "resumed_remote_session")}})

        # 8) 相对路径附件按任务 cwd 解析（进程内模式）
        os.environ.pop("WORKBENCH_HUB_XHX_USE_SUBPROCESS", None)
        rel_cwd = HUB_WS / "xhx_rel"
        rel_cwd.mkdir(parents=True, exist_ok=True)
        (rel_cwd / "rel.txt").write_text("REL555", encoding="utf-8")
        d4 = hub.dispatch_task("xiaohuanxiong", "读取相对路径附件", "new", str(rel_cwd), ["rel.txt"], "low")
        t4 = _wait_terminal(d4["task_id"], 85)
        r4 = _parse_result(t4)
        reply4 = r4.get("reply") or ""
        ck("P6_10_relative_file_resolved_by_cwd",
           t4.get("status") == "done" and "|FILES:rel.txt" in reply4 and "|CONTENT:REL555" in reply4
           and r4.get("attached_files") == 1,
           {"status": t4.get("status"), "error": (t4.get("error") or "")[:300],
            "reply": reply4[:500],
            "result": {k: r4.get(k) for k in ("ok", "attached_files")}})

        # 9) MCP 工具 schema 的 resume_task 已允许 files
        tools = {t["name"]: t for t in hubm.TOOL_DEFS}
        rt_props = (tools.get("resume_task", {}).get("inputSchema", {}) or {}).get("properties", {})
        ck("P6_11_resume_task_schema_accepts_files", "files" in rt_props, list(rt_props))

        # 10) 总管提示词已告知 files 用法与小浣熊附件限制，仍禁止替用户批准
        from app.assistant import lead
        p = lead.ORCHESTRATOR_PROMPT
        ck("P6_12_orchestrator_prompt_mentions_files",
           "files=[本地文件绝对路径]" in p and "resume_task(task_id, prompt, files=[...])" in p
           and "5 个附件" in p and "80MB" in p and "不能替用户批准" in p and "approve_task" not in p,
           p[:1000])
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck("P6_RUN", False, f"{type(exc).__name__}: {exc}")
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"p6_verification_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "P6 xhx web bridge file upload (stub page + real Hub inprocess/subprocess + validation checks)",
        "python": sys.executable,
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