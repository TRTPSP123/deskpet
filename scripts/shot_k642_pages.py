# -*- coding: utf-8 -*-
"""K642 真机验收（隔离临时库）：记忆页 35 条待压缩 -> 透明提示前 30 条/剩 5 条 -> 真点确认压缩 -> 剩 5 条。"""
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k642-shot-"))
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

OUT = ROOT / "eval" / "autonomy" / "k642_shots"
OUT.mkdir(parents=True, exist_ok=True)


def seed():
    from app import db
    db.get_conn()
    conn = db.get_conn()
    now = int(time.time() * 1000)
    sid = "sess-k642-mem"
    conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid, now, now))
    for i in range(1, 36):
        conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                     (f"k642-m{i}", sid, i, "user", f"第{i}句：周末去巢湖边转了转，风挺大。", now + i * 1000, "normal"))
    conn.commit()
    return {"session": sid, "messages": 35}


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
    report = {"base": base, "checks": {}, "errors": [], "seed": info}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1100, "height": 900}, device_scale_factor=1)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: report["errors"].append(str(e)))
        pg.goto(base + "/memory.html", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#compPreview input[data-mid]", timeout=10000)
        pg.wait_for_timeout(500)
        before = {
            "count_text": pg.locator("#compCount").inner_text(),
            "preview_text": pg.locator("#compPreview").inner_text()[:900],
            "checkboxes": pg.locator("#compPreview input[data-mid]").count(),
            "apply_disabled": pg.locator("#compApplyBtn").is_disabled(),
        }
        report["checks"]["before"] = before
        box = pg.locator("#compPreview")
        box.scroll_into_view_if_needed()
        pg.wait_for_timeout(300)
        shot1 = OUT / "k642_memory_before.png"
        pg.screenshot(path=str(shot1), full_page=False)
        pg.locator("#compApplyBtn").click()
        pg.wait_for_function("() => { const el=document.getElementById('compCount'); return el && el.textContent.indexOf('待压缩 5 条') >= 0; }", timeout=15000)
        pg.wait_for_timeout(500)
        after = {
            "count_text": pg.locator("#compCount").inner_text(),
            "preview_text": pg.locator("#compPreview").inner_text()[:900],
            "checkboxes": pg.locator("#compPreview input[data-mid]").count(),
            "cards": pg.locator("#compList .comp-card").count(),
        }
        report["checks"]["after"] = after
        shot2 = OUT / "k642_memory_after.png"
        pg.screenshot(path=str(shot2), full_page=False)
        pg.close()
        browser.close()
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    b = report["checks"].get("before", {})
    a = report["checks"].get("after", {})
    ok = ("待压缩 35 条" in b.get("count_text", "") and "当前列出前 30 条" in b.get("count_text", "")
          and "其余 5 条下一批" in b.get("count_text", "") and b.get("checkboxes") == 30
          and "压缩后剩余 5 条可下一批继续" in b.get("preview_text", "")
          and a.get("checkboxes") == 5 and a.get("cards", 0) >= 1 and "待压缩 5 条" in a.get("count_text", "")
          and not report["errors"])
    print("K642_SHOTS_OK" if ok else "K642_SHOTS_FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())