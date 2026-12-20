"""K332 前端验收（Playwright/msedge）：全窗口拖放文件给 AI 工作台总管。"""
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k332-pw-"))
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
                 ("k332_t1", "workbuddy", "整理周报", "done", now_ms - 30000, now_ms - 2000, ""))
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
            ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');localStorage.setItem('shell.tabs', JSON.stringify(['chat','memory']));}catch(e){}")
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append("shell:" + str(e)))
            pg.goto(base + "/shell.html?freeze=1", wait_until="domcontentloaded", timeout=30000)
            fr = pg.frame_locator("#frame")
            fr.locator("#asstCfgBtn").wait_for(state="attached", timeout=15000)
            pg.wait_for_timeout(800)
            frame = [f for f in pg.frames if "index.html" in f.url][0]
            frame.on("pageerror", lambda e: errs.append("chat:" + str(e)))
            try: frame.add_style_tag(content=".ob-mask,#genderPick,#stylePick,#onboard{display:none!important}")
            except Exception: pass
            try:
                frame.locator("body").evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                    var el=document.getElementById(id); if(el) el.classList.remove('on'); });
                    document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }""")
            except Exception:
                pass
            wait_attach_visible(frame)
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => window.__shellSide.workStatus.loaded && window.__shellSide.workStatus.enabled", timeout=6000)

            # D1/D2 侧栏拖入：先出遮罩，再松手挂附件
            files1 = [{"name": "周报草稿.txt", "content": "周报内容"}]
            fire(pg, files1, "dragenter", "window")
            fire(pg, files1, "dragover", "window")
            pg.wait_for_function("() => { const m=document.getElementById('dropMask'); return m && !m.hidden; }", timeout=4000)
            d1 = pg.evaluate("""() => { const m=document.getElementById('dropMask');
              return {state:m.dataset.state, title:document.getElementById('dropTitle').textContent,
                      sub:document.getElementById('dropSub').textContent, hidden:m.hidden,
                      overflow:document.documentElement.scrollWidth-window.innerWidth}; }""")
            info["d1"] = d1
            ck("D1_shell_drag_mask", d1["state"] == "on" and not d1["hidden"]
               and d1["title"] == "松手，把文件交给小桌" and "最多 8 个" in d1["sub"] and d1["overflow"] <= 1, d1)
            pg.screenshot(path=str(shot_dir / f"k332_shell_drag_{args.tag}.png"), full_page=False)

            fire(pg, files1, "drop", "window")
            pg.wait_for_function("() => document.getElementById('dropMask').hidden", timeout=4000)
            frame.wait_for_function("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).some(function(e){return e.textContent==='周报草稿.txt';})", timeout=10000)
            names2 = pending_names(frame)
            whisper = pg.evaluate("() => { const w=document.getElementById('whisper'); return w && !w.hidden ? w.textContent : ''; }")
            up_files = [x.name for x in UPLOAD_DIR.rglob("*") if x.is_file()]
            info["d2"] = {"names": names2, "whisper": whisper, "uploads": up_files}
            ck("D2_shell_drop_attaches", "周报草稿.txt" in names2 and "收到附件啦" in whisper and len(up_files) >= 1, info["d2"])
            pg.screenshot(path=str(shot_dir / f"k332_shell_dropped_{args.tag}.png"), full_page=False)

            # D3 对话页任意位置拖入（不只输入栏）：body 上拖入 2 个文件
            files3 = [{"name": "会议纪要.txt", "content": "会议纪要内容"}, {"name": "预算表.csv", "content": "a,b\n1,2"}]
            frame.evaluate("() => { window.__k332DT = null; }")
            fire(frame, files3, "dragenter", "#messages")
            fire(frame, files3, "dragover", "#messages")
            frame.wait_for_function("() => { const m=document.getElementById('asstDropMask'); return m && !m.hidden; }", timeout=4000)
            d3 = frame.evaluate("""() => { const m=document.getElementById('asstDropMask');
              return {state:m.dataset.state, title:document.getElementById('asstDropTitle').textContent,
                      hidden:m.hidden, overflow:document.documentElement.scrollWidth-window.innerWidth}; }""")
            info["d3_mask"] = d3
            ck("D3_chat_anywhere_drag_mask", d3["state"] == "on" and not d3["hidden"]
               and d3["title"] == "松手，把文件交给小桌" and d3["overflow"] <= 1, d3)
            pg.screenshot(path=str(shot_dir / f"k332_chat_drag_{args.tag}.png"), full_page=False)
            fire(frame, files3, "drop", "#messages")
            frame.wait_for_function("() => document.getElementById('asstDropMask').hidden", timeout=4000)
            frame.wait_for_function("() => document.querySelectorAll('#asstPending .asst-file-chip').length >= 3", timeout=12000)
            names4 = pending_names(frame)
            info["d4"] = {"names": names4}
            ck("D4_chat_anywhere_drop_attaches", all(n in names4 for n in ("周报草稿.txt", "会议纪要.txt", "预算表.csv")), names4)

            # D5 在别的页（记忆页）从侧栏拖入 → 自动切回对话页并挂附件
            pg.locator('#navbar .tab[data-page="memory"]').click()
            pg.wait_for_function("() => { const f=document.getElementById('frame'); return f && /memory[.]html/.test(f.src); }", timeout=8000)
            pg.wait_for_timeout(500)
            files5 = [{"name": "跨页附件.txt", "content": "来自记忆页拖入"}]
            pg.evaluate("() => { window.__k332DT = null; }")
            fire(pg, files5, "dragenter", "window")
            fire(pg, files5, "drop", "window")
            pg.wait_for_function("() => { const f=document.getElementById('frame'); return f && /index[.]html[?]v=20261220o/.test(f.src); }", timeout=10000)
            pg.wait_for_timeout(900)
            frame2 = [f for f in pg.frames if "index.html" in f.url][-1]
            try: frame2.add_style_tag(content=".ob-mask,#genderPick,#stylePick,#onboard{display:none!important}")
            except Exception: pass
            frame2.locator("#asstAttachBtn").wait_for(state="visible", timeout=15000)
            frame2.wait_for_function("() => Array.from(document.querySelectorAll('#asstPending .asst-file-chip .nm')).some(function(e){return e.textContent==='跨页附件.txt';})", timeout=12000)
            names5 = pending_names(frame2)
            info["d5"] = {"names": names5, "url": frame2.url}
            ck("D5_cross_page_drop_returns_to_chat", "跨页附件.txt" in names5, info["d5"])
            pg.screenshot(path=str(shot_dir / f"k332_cross_page_{args.tag}.png"), full_page=False)

            # D6 未开启总管：拖入遮罩显示 off，松手提示但不挂附件
            s.set("assistant.enabled", "0")
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => window.__shellSide.workStatus.loaded && !window.__shellSide.workStatus.enabled", timeout=6000)
            files6 = [{"name": "不该上传.txt", "content": "x"}]
            pg.evaluate("() => { window.__k332DT = null; }")
            fire(pg, files6, "dragenter", "window")
            pg.wait_for_function("() => { const m=document.getElementById('dropMask'); return m && !m.hidden; }", timeout=4000)
            d6 = pg.evaluate("""() => ({state:document.getElementById('dropMask').dataset.state,
              title:document.getElementById('dropTitle').textContent, hidden:document.getElementById('dropMask').hidden})""")
            fire(pg, files6, "drop", "window")
            pg.wait_for_timeout(250)
            d6b = pg.evaluate("""() => ({state:document.getElementById('dropMask').dataset.state,
              title:document.getElementById('dropTitle').textContent, hidden:document.getElementById('dropMask').hidden})""")
            names6 = pending_names(frame2)
            info["d6"] = {"drag": d6, "drop": d6b, "names": names6}
            ck("D6_disabled_shows_hint_no_upload", d6["state"] == "off" and d6["title"] == "先开启 AI 工作台总管"
               and d6b["state"] == "off" and not d6b["hidden"] and "不该上传.txt" not in names6, info["d6"])
            pg.screenshot(path=str(shot_dir / f"k332_disabled_drop_{args.tag}.png"), full_page=False)
            pg.wait_for_timeout(2700)
            ck("D6b_disabled_hint_auto_hides", pg.evaluate("() => document.getElementById('dropMask').hidden"), "hidden")
            s.set("assistant.enabled", "1")

            # D7 手机 390 宽：拖入遮罩不横向溢出
            ctx2 = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1)
            ctx2.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1')}catch(e){}")
            pg2 = ctx2.new_page(); pg2.on("pageerror", lambda e: errs.append("mob:" + str(e)))
            pg2.goto(base + "/shell.html?freeze=1", wait_until="domcontentloaded", timeout=30000)
            pg2.frame_locator("#frame").locator("#asstCfgBtn").wait_for(state="attached", timeout=15000)
            pg2.wait_for_timeout(600)
            fm = [f for f in pg2.frames if "index.html" in f.url][0]
            try: fm.add_style_tag(content=".ob-mask,#genderPick,#stylePick,#onboard{display:none!important}")
            except Exception: pass
            pg2.evaluate("window.__shellSide.refreshWorkStatus()")
            pg2.wait_for_function("() => window.__shellSide.workStatus.loaded && window.__shellSide.workStatus.enabled", timeout=6000)
            files7 = [{"name": "手机拖入.txt", "content": "m"}]
            pg2.evaluate("() => { window.__k332DT = null; }")
            fire(pg2, files7, "dragenter", "window")
            pg2.wait_for_function("() => { const m=document.getElementById('dropMask'); return m && !m.hidden; }", timeout=4000)
            d7 = pg2.evaluate("""() => { const m=document.getElementById('dropMask'); const c=m.querySelector('.dm-card'); const r=c.getBoundingClientRect();
              return {overflow:document.documentElement.scrollWidth-window.innerWidth, cardW:Math.round(r.width), left:Math.round(r.left), right:Math.round(r.right)}; }""")
            info["d7"] = d7
            ck("D7_mobile_390_drop_mask_fits", d7["overflow"] <= 1 and d7["cardW"] <= 390 and d7["left"] >= 0 and d7["right"] <= 390, d7)
            pg2.screenshot(path=str(shot_dir / f"k332_mobile_drop_{args.tag}.png"), full_page=False)
            ctx2.close(); ctx.close(); browser.close()

        ck("F1_no_js_errors", len(errs) == 0, errs[:8])
        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (shot_dir / "k332_drop_pw.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try: conn.close()
        except Exception: pass
        try: srv.should_exit = True
        except Exception: pass


if __name__ == "__main__":
    raise SystemExit(main())
