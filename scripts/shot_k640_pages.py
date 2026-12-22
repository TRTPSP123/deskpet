# -*- coding: utf-8 -*-
"""K640 页面真机截图：纪念品页、记忆压缩区块（隔离临时库，不动生产数据）。"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k640-shot-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
(TMP / "appdata" / "web").parent.mkdir(parents=True, exist_ok=True)
import subprocess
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

OUT = ROOT / "eval" / "autonomy" / "k640_shots"
OUT.mkdir(parents=True, exist_ok=True)


def seed():
    from app import db
    from app.memory import summarize
    from app.core import souvenirs, group_chat
    db.get_conn()
    conn = db.get_conn()
    fake = {
        "a": {"id": "a", "name": "小桌", "avatar_url": "", "aliases": []},
        "b": {"id": "b", "name": "阿团", "avatar_url": "", "aliases": []},
        "c": {"id": "c", "name": "汤圆", "avatar_url": "", "aliases": []},
    }
    group_chat._char_map = lambda: fake
    gconn = group_chat._conn()
    nowg = int(time.time() * 1000)
    gconn.execute("INSERT OR REPLACE INTO chat_groups(id, name, members, created_at, updated_at, last_message, last_sender, last_at) VALUES(?,?,?,?,?,?,?,?)",
                  ("g_shot", "周末小分队", json.dumps(["a", "b", "c"]), nowg, nowg, "今晚一起看什么？", "阿团", nowg))
    gconn.commit()
    now = int(time.time() * 1000)
    sid = "sess-k640-shot"
    conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)", (sid, now, now))
    lines = [
        ("user", "今天去巢湖边走了走，风挺大但挺舒服。"),
        ("assistant", "听起来不错，湖边风大记得把外套拉好。"),
        ("user", "回来路上买了一袋糖炒栗子。"),
        ("assistant", "热乎的栗子最适合这种天气了。"),
        ("user", "明天想早点起，把拖了两天的报告写完。"),
        ("assistant", "那今晚别熬太晚，明天上午写效率高。"),
        ("user", "嗯，你帮我记着点。"),
        ("assistant", "好，我记着呢。"),
    ]
    for i, (role, content) in enumerate(lines, 1):
        conn.execute("INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                     (f"shot-m{i}", sid, i, role, content, now + i * 1000, "normal"))
    conn.execute("INSERT INTO episodes(id, session_id, what, source_ids, salience, confidence, status, when_time, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 ("shot-ep1", sid, "约好明天早点起写报告", "shot-m5", 1.0, 0.9, "active", now, now))
    conn.commit()
    summarize.compress(sid, use_llm=False)
    souvenirs.settle_trip({"id": "shot-trip-1", "title": "巢湖边", "detail": "看水", "day": "2026-12-22"}, now=now)
    souvenirs.settle_trip({"id": "shot-trip-2", "title": "老城古街", "detail": "逛小摊", "day": "2026-12-20"}, now=now - 86400000)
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
    report = {"base": base, "pages": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 960, "height": 900}, device_scale_factor=1)
        for name, path, wait_sel in [
            ("souvenirs", "/souvenirs.html", ".card"),
            ("memory", "/memory.html", "#compBlock, .comp-wrap, #compList, .comp-card, #compPreview, #compPreviewBtn"),
            ("group", "/group.html", "#stage"),
        ]:
            pg = ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e, arr=errs: arr.append(str(e)))
            pg.goto(base + path, wait_until="networkidle", timeout=30000)
            try:
                pg.wait_for_selector(wait_sel, timeout=5000)
            except Exception:
                pg.wait_for_timeout(1800)
            pg.wait_for_timeout(700)
            if name == "group":
                try:
                    pg.get_by_text("周末小分队", exact=True).first.click(timeout=3000)
                    pg.wait_for_timeout(900)
                    pg.locator("#btnJump").first.click(timeout=3000)
                    pg.wait_for_timeout(350)
                except Exception as exc:
                    errs.append("interact:" + str(exc)[:160])
            shot = OUT / f"k640_{name}.png"
            pg.screenshot(path=str(shot), full_page=True)
            body = pg.inner_text("body")[:1200]
            report["pages"][name] = {"shot": str(shot), "errors": errs, "text_head": body}
            print(name, "shot", shot, "errors", errs, flush=True)
            pg.close()
        browser.close()
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())