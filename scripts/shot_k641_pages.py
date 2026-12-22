# -*- coding: utf-8 -*-
"""K641 真机交互验收（隔离临时库）：设置页下拉真改映射 + 主界面反馈按钮真点击。"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k641-shot-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
(TMP / "appdata" / "web").parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(TMP / "appdata" / "web"), str(ROOT / "web")], check=True, capture_output=True)
sys.path.insert(0, str(ROOT))

from app.config import config as cfg
cfg.data_dir = TMP / "appdata" / "data"
cfg.data_dir.mkdir(parents=True, exist_ok=True)
cfg.db_path = cfg.data_dir / "deskpet.db"
cfg.llm_api_key = ""
cfg.llm_api_url = ""
cfg.llm_base_url = ""
cfg.llm_provider = "mock"
cfg.llm_active = ""

OUT = ROOT / "eval" / "autonomy" / "k641_shots"
OUT.mkdir(parents=True, exist_ok=True)


def seed():
    from app import db, settings_store
    from app.core import main_session
    db.get_conn()
    conn = db.get_conn()
    now = int(time.time() * 1000)
    sid = "sess-k641-chat"
    conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid, now, now))
    lines = [
        ("user", "今天忙完没？"),
        ("assistant", "忙完啦，刚坐下。你那边呢？"),
    ]
    for i, (role, content) in enumerate(lines, 1):
        conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                     (f"k641-m{i}", sid, i, role, content, now + i * 1000, "normal"))
    conn.commit()
    main_session.bind(sid)
    settings_store.set("app.gender_chosen", True)
    settings_store.set("app.style_chosen", True)
    return {"session": sid}


def main() -> int:
    info = seed()
    import uvicorn
    import app.main as main_mod
    from playwright.sync_api import sync_playwright

    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    srv = uvicorn.Server(uvicorn.Config(main_mod.app, host="127.0.0.1", port=port, log_level="error", access_log=False))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    report = {"base": base, "checks": {}, "pages": {}, "seed": info}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1000, "height": 860}, device_scale_factor=1)
        # 1) 设置页：直接改「白天空闲」下拉，看后端映射是否变化
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base + "/index.html?embed=settings", wait_until="networkidle", timeout=30000)
        pg.wait_for_timeout(900)
        try:
            if pg.locator(".ob-skip").first.is_visible():
                pg.locator(".ob-skip").first.click(timeout=2500)
                pg.wait_for_timeout(500)
        except Exception as exc:
            errs.append("ob:" + str(exc)[:100])
        try:
            if pg.locator("#setupSkip").is_visible():
                pg.locator("#setupSkip").click(timeout=2000)
                pg.wait_for_timeout(400)
        except Exception as exc:
            errs.append("skip:" + str(exc)[:100])
        pg.wait_for_selector(".pref-row", timeout=10000)
        row = pg.locator(".pref-row", has_text="白天空闲").first
        row.scroll_into_view_if_needed()
        pg.wait_for_timeout(400)
        sel = row.locator("select.pref-select").first
        sel.select_option("wave")
        pg.wait_for_timeout(900)
        snap1 = pg.evaluate("fetch('/api/pet/reaction-map',{cache:'no-store'}).then(r=>r.json())")
        it1 = next((x for x in (snap1.get("items") or []) if x["state"] == "free_day"), {})
        report["checks"]["settings_select_wave"] = {"action": it1.get("action"), "selected": sel.input_value()}
        shot1 = OUT / "k641_settings_map.png"
        pg.screenshot(path=str(shot1), full_page=False)
        sel.select_option("")
        pg.wait_for_timeout(900)
        snap2 = pg.evaluate("fetch('/api/pet/reaction-map',{cache:'no-store'}).then(r=>r.json())")
        it2 = next((x for x in (snap2.get("items") or []) if x["state"] == "free_day"), {})
        report["checks"]["settings_select_clear"] = {"action": it2.get("action"), "selected": sel.input_value()}
        report["pages"]["settings"] = {"shot": str(shot1), "errors": errs}
        pg.close()

        # 2) 主界面：真实点击最后一条回复的 👍，看 /api/pet/emotion/loop 是否记到反馈
        pg = ctx.new_page()
        errs2 = []
        pg.on("pageerror", lambda e: errs2.append(str(e)))
        pg.goto(base + "/", wait_until="networkidle", timeout=30000)
        pg.wait_for_timeout(1300)
        try:
            ob_skip = pg.locator(".ob-skip").first
            if ob_skip.is_visible():
                ob_skip.click(timeout=2500)
                pg.wait_for_timeout(700)
        except Exception as exc:
            errs2.append("obskip:" + str(exc)[:120])
        try:
            if pg.locator("#setupSkip").is_visible():
                pg.locator("#setupSkip").click(timeout=2000)
                pg.wait_for_timeout(500)
        except Exception as exc:
            errs2.append("skip:" + str(exc)[:120])
        pg.wait_for_timeout(700)
        try:
            fb = pg.locator(".msg .msg-meta .fb-btn").first
            fb.wait_for(state="visible", timeout=6000)
            n_btn = pg.locator(".msg .msg-meta .fb-btn").count()
            fb.click(timeout=3000)
            pg.wait_for_selector(".fb-done", timeout=5000)
            done_txt = pg.locator(".fb-done").first.inner_text()
            pg.wait_for_timeout(400)
            hist = pg.evaluate("fetch('/api/pet/emotion/loop?limit=20',{cache:'no-store'}).then(r=>r.json())")
            counts = hist.get("counts") or {}
            report["checks"]["chat_feedback_click"] = {"buttons": n_btn, "done": done_txt, "counts": counts}
        except Exception as exc:
            errs2.append("fb:" + str(exc)[:200])
            report["checks"]["chat_feedback_click"] = {"buttons": 0, "done": "", "counts": {}}
        shot2 = OUT / "k641_chat_feedback.png"
        pg.screenshot(path=str(shot2), full_page=False)
        report["pages"]["chat"] = {"shot": str(shot2), "errors": errs2}
        pg.close()
        browser.close()
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    ok = (report["checks"].get("settings_select_wave", {}).get("action") == "wave"
          and report["checks"].get("settings_select_clear", {}).get("action") == ""
          and report["checks"].get("chat_feedback_click", {}).get("buttons", 0) >= 3
          and bool(report["checks"].get("chat_feedback_click", {}).get("done"))
          and int((report["checks"].get("chat_feedback_click", {}).get("counts") or {}).get("feedback", 0)) >= 1
          and not report["pages"]["settings"]["errors"] and not report["pages"]["chat"]["errors"])
    print("K641_SHOTS_OK" if ok else "K641_SHOTS_FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())