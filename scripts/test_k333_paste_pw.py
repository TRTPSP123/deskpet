"""K333 前端验收（Playwright/msedge）：粘贴截图/文件给 AI 工作台总管 + 修复总管开启时旧粘贴预览串台。"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k333-pw-"))
HUB_DB = TMP / "assistant" / "hub-data" / "hub.sqlite3"
UPLOAD_DIR = TMP / "assistant" / "hub-data" / "uploads"
HUB_DB.parent.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ["DESKPET_ASSISTANT_HUB_CONFIG"] = str(TMP / "assistant" / "hub-data" / "workbench-hub.mcp.json")
os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(HUB_DB)
os.environ["DESKPET_ASSISTANT_UPLOAD_DIR"] = str(UPLOAD_DIR)
os.environ["DESKPET_ASSISTANT_WORKSPACE"] = str(TMP / "assistant" / "hub-workspaces" / "deskpet")
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")], check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:420] if detail != "" else ""), flush=True)


FIRE_JS = """([files, type, targetSel]) => {
  if (!window.__k332DT) window.__k332DT = new DataTransfer();
  if (type === 'dragenter') {
    window.__k332DT = new DataTransfer();
    files.forEach(function (f) {
      window.__k332DT.items.add(new File([f.content], f.name, { type: f.type || 'text/plain' }));
    });
  }
  var dt = window.__k332DT;
  var ev = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt });
  var target = targetSel === 'window' ? window : (targetSel ? document.querySelector(targetSel) : document.body);
  if (targetSel === 'window') window.dispatchEvent(ev);
  else target.dispatchEvent(ev);
  return { files: dt.files ? dt.files.length : 0 };
}"""


def fire(ctx, files, type_, target_sel="body"):
    # ctx is Playwright Page or Frame
    return ctx.evaluate(FIRE_JS, [files, type_, target_sel])


def wait_attach_visible(frame, timeout=15000):
    frame.locator("#asstAttachBtn").wait_for(state="visible", timeout=timeout)


def pending_names(frame):
    return frame.evaluate("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).map(function (e) { return e.textContent; })")



def paste_js(files, target_sel, text=None):
    return """([files, targetSel, text]) => {
      var dt = new DataTransfer();
      var TINY_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
      (files || []).forEach(function (f) {
        var body = /^image[/]/i.test(f.type || '') && f.content === 'img' ? Uint8Array.from(atob(TINY_PNG), function(c){return c.charCodeAt(0);}) : f.content;
        dt.items.add(new File([body], f.name, { type: f.type || 'text/plain' }));
      });
      if (text !== null && text !== undefined) dt.setData('text/plain', text);
      var ev = new Event('paste', { bubbles: true, cancelable: true });
      Object.defineProperty(ev, 'clipboardData', { value: dt });
      var target = targetSel === 'window' ? window : document.querySelector(targetSel);
      if (targetSel === 'window') window.dispatchEvent(ev);
      else target.dispatchEvent(ev);
      return { notCanceled: !ev.defaultPrevented, prevented: ev.defaultPrevented, files: dt.files.length };
    }"""


def paste(ctx, files, target_sel, text=None):
    return ctx.evaluate(paste_js(files, target_sel, text), [files, target_sel, text])


DROP_JS = """([files, targetSel]) => {
  var dt = new DataTransfer();
  var TINY_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
  files.forEach(function (f) {
    var body = /^image[/]/i.test(f.type || '') && f.content === 'img' ? Uint8Array.from(atob(TINY_PNG), function(c){return c.charCodeAt(0);}) : f.content;
    dt.items.add(new File([body], f.name, { type: f.type || 'text/plain' }));
  });
  var ev = new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt });
  var target = targetSel === 'window' ? window : document.querySelector(targetSel);
  if (targetSel === 'window') window.dispatchEvent(ev);
  else target.dispatchEvent(ev);
  return { files: dt.files.length };
}"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store as s
    s.set("assistant.enabled", "1")
    s.set("assistant.lead", "workbuddy")
    s.set("ui.focus_auto", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("ui.focus_until", "0")

    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(HUB_DB))
    conn.executescript("""
      CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    conn.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?,?,?)",
                 ("k333_t1", "workbuddy", "整理周报", "done", now_ms - 30000, now_ms - 2000, ""))
    conn.commit()

    from app.main import app as fastapi_app
    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=0.2); c.close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    shot_dir = ROOT / "eval" / "assistant_hub"; shot_dir.mkdir(parents=True, exist_ok=True)
    info: dict = {"base": base, "tmp": str(TMP), "upload_dir": str(UPLOAD_DIR)}
    errs: list[str] = []

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append("shell:" + str(e)))
            pg.goto(base + "/shell.html?freeze=1", wait_until="domcontentloaded", timeout=30000)
            pg.frame_locator("#frame").locator("#asstCfgBtn").wait_for(state="attached", timeout=15000)
            pg.wait_for_timeout(800)
            frame = [f for f in pg.frames if "index.html" in f.url][0]
            frame.on("pageerror", lambda e: errs.append("chat:" + str(e)))
            try: frame.add_style_tag(content=".ob-mask,#genderPick,#stylePick,#onboard{display:none!important}")
            except Exception: pass
            wait_attach_visible(frame)
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => window.__shellSide.workStatus.loaded && window.__shellSide.workStatus.enabled", timeout=6000)

            # P1 对话页输入框粘贴截图（总管已开）→ 走总管附件，旧本地粘贴预览不出现
            r1 = paste(frame, [{"name": "会议截图.png", "content": "img", "type": "image/png"}], "#input")
            frame.wait_for_function("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).some(function(e){return e.textContent==='会议截图.png';})", timeout=10000)
            p1 = frame.evaluate("""() => ({names:Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).map(function(e){return e.textContent;}),
              pastePrev: window.__pastePrev ? window.__pastePrev.shown() : false,
              title: (document.getElementById('asstAttachBtn')||{}).title || '',
              whisper: (function(){ const w=document.querySelector('#whisper'); return w && !w.hidden ? w.textContent : ''; })()})""")
            pg.wait_for_timeout(350)
            whisper1 = pg.evaluate("() => { const w=document.getElementById('whisper'); return w && !w.hidden ? w.textContent : ''; }")
            up1 = [x.name for x in UPLOAD_DIR.rglob("*") if x.is_file()]
            info["p1"] = {"prevented": r1["prevented"], **p1, "whisper_shell": whisper1, "uploads": up1}
            ck("P1_chat_input_paste_image_to_assistant", r1["prevented"] and "会议截图.png" in p1["names"]
               and not p1["pastePrev"] and "粘贴截图" in p1["title"] and "收到附件啦" in whisper1 and len(up1) >= 1, info["p1"])
            pg.screenshot(path=str(shot_dir / f"k333_chat_paste_{args.tag}.png"), full_page=False)

            # P2 纯文字粘贴不劫持（不被当成附件）
            before2 = pending_names(frame)
            r2 = paste(frame, [], "#input", text="普通文字不应该变成附件")
            frame.wait_for_timeout(300)
            after2 = pending_names(frame)
            p2 = frame.evaluate("() => ({pastePrev: window.__pastePrev ? window.__pastePrev.shown() : false})")
            info["p2"] = {"notCanceled": r2["notCanceled"], "before": before2, "after": after2, **p2}
            ck("P2_chat_paste_text_not_hijacked", r2["notCanceled"] and before2 == after2 and not p2["pastePrev"], info["p2"])

            # P3 消息区粘贴多个文件
            r3 = paste(frame, [{"name": "清单.txt", "content": "a"}, {"name": "预算.csv", "content": "b,c"}], "#messages")
            frame.wait_for_function("() => document.querySelectorAll('#asstPending .asst-file-chip').length >= 3", timeout=12000)
            names3 = pending_names(frame)
            info["p3"] = {"prevented": r3["prevented"], "names": names3}
            ck("P3_chat_messages_paste_multiple_files", r3["prevented"] and all(n in names3 for n in ("会议截图.png", "清单.txt", "预算.csv")), info["p3"])

            # P4 外壳侧栏/顶栏粘贴截图 → 转给对话页成为附件
            r4 = paste(pg, [{"name": "侧栏截图.png", "content": "img", "type": "image/png"}], "window")
            frame.wait_for_function("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).some(function(e){return e.textContent==='侧栏截图.png';})", timeout=12000)
            names4 = pending_names(frame)
            pg.wait_for_timeout(350)
            whisper4 = pg.evaluate("() => { const w=document.getElementById('whisper'); return w && !w.hidden ? w.textContent : ''; }")
            info["p4"] = {"prevented": r4["prevented"], "names": names4, "whisper": whisper4}
            ck("P4_shell_sidebar_paste_routes_to_chat", r4["prevented"] and "侧栏截图.png" in names4 and "收到附件啦" in whisper4, info["p4"])
            pg.screenshot(path=str(shot_dir / f"k333_shell_paste_{args.tag}.png"), full_page=False)

            # P5 总管开启时把图片拖到输入框：旧的本地粘贴预览不应串出来（K333 Bug修复）
            frame.evaluate(DROP_JS, [[{"name": "拖入导航图.png", "content": "img", "type": "image/png"}], "#input"])
            frame.wait_for_function("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).some(function(e){return e.textContent==='拖入导航图.png';})", timeout=12000)
            p5 = frame.evaluate("() => ({pastePrev: window.__pastePrev ? window.__pastePrev.shown() : false, names:Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).map(function(e){return e.textContent;})})")
            info["p5"] = p5
            ck("P5_input_drop_image_no_old_preview_when_assistant_on", "拖入导航图.png" in p5["names"] and not p5["pastePrev"], p5)

            # P6 未开启总管：外壳粘贴显示 off 提示，不上传
            s.set("assistant.enabled", "0")
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => window.__shellSide.workStatus.loaded && !window.__shellSide.workStatus.enabled", timeout=6000)
            before6 = pending_names(frame)
            r6 = paste(pg, [{"name": "不该粘贴.png", "content": "x", "type": "image/png"}], "window")
            pg.wait_for_function("() => { const m=document.getElementById('dropMask'); return m && !m.hidden; }", timeout=4000)
            p6 = pg.evaluate("""() => ({state:document.getElementById('dropMask').dataset.state,
              title:document.getElementById('dropTitle').textContent, sub:document.getElementById('dropSub').textContent,
              hidden:document.getElementById('dropMask').hidden})""")
            pg.wait_for_timeout(250)
            after6 = pending_names(frame)
            info["p6"] = {"prevented": r6["prevented"], **p6, "before": before6, "after": after6}
            ck("P6_disabled_shell_paste_shows_off_hint", r6["prevented"] and p6["state"] == "off" and p6["title"] == "先开启 AI 工作台总管"
               and "粘贴截图" in p6["sub"] and not p6["hidden"] and before6 == after6, info["p6"])
            pg.screenshot(path=str(shot_dir / f"k333_disabled_paste_hint_{args.tag}.png"), full_page=False)
            pg.wait_for_timeout(2700)
            ck("P6b_disabled_hint_auto_hides", pg.evaluate("() => document.getElementById('dropMask').hidden"), "hidden")

            # P7 未开启总管时，对话页输入框粘贴图片仍保留原「粘贴预览」行为，不被新逻辑劫持
            pg_dis = ctx.new_page(); pg_dis.on("pageerror", lambda e: errs.append("disabled-chat:" + str(e)))
            pg_dis.goto(base + "/index.html?v=20261220s", wait_until="domcontentloaded", timeout=30000)
            pg_dis.wait_for_timeout(700)
            try: pg_dis.add_style_tag(content=".ob-mask,#genderPick,#stylePick,#onboard{display:none!important}")
            except Exception: pass
            pg_dis.wait_for_function("() => { const b=document.getElementById('asstAttachBtn'); return !!(b && b.hidden); }", timeout=8000)
            r7 = paste(pg_dis, [{"name": "旧预览.png", "content": "img", "type": "image/png"}], "#input")
            pg_dis.wait_for_timeout(300)
            p7 = pg_dis.evaluate("""() => ({pastePrev: window.__pastePrev ? window.__pastePrev.shown() : false,
              pending: Array.from(document.querySelectorAll('#asstPending .asst-file-chip')).length})""")
            info["p7"] = {"prevented": r7["prevented"], **p7}
            ck("P7_disabled_chat_paste_keeps_old_preview", r7["prevented"] and p7["pastePrev"] and p7["pending"] == 0, info["p7"])
            pg_dis.screenshot(path=str(shot_dir / f"k333_disabled_preview_{args.tag}.png"), full_page=False)
            pg_dis.close()
            s.set("assistant.enabled", "1")

            ctx.close(); browser.close()

        ck("F1_no_js_errors", len(errs) == 0, errs[:8])
        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (shot_dir / "k333_paste_pw.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try: conn.close()
        except Exception: pass
        try: srv.should_exit = True
        except Exception: pass


if __name__ == "__main__":
    raise SystemExit(main())
