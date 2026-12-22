# -*- coding: utf-8 -*-
"""K644 真机验收（Playwright + 路由桩）：群聊舞台重复成员去重 + 同步动作不把聊天滚动条拽到底。"""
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
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k644-shot-"))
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

OUT = ROOT / "eval" / "autonomy" / "k644_shots"
OUT.mkdir(parents=True, exist_ok=True)

GID = "g_k644stage"
MEMBERS_DUP = [
    {"id": "a", "name": "小桌", "avatar_url": "", "exists": True},
    {"id": "a", "name": "小桌", "avatar_url": "", "exists": True},
    {"id": "b", "name": "阿团", "avatar_url": "", "exists": True},
]
MEMBERS_UNIQ = [MEMBERS_DUP[0], MEMBERS_DUP[2]]
MSGS = [
    {"id": i, "sender_type": "char" if i % 2 else "user",
     "sender_id": "a" if i % 2 else "", "sender_name": "小桌" if i % 2 else "我",
     "content": f"第 {i} 条群聊记录：周末去巢湖边转了转，风挺大，回来带了个小东西。",
     "targets": ["all"], "target_names": ["全体"], "intent": "statement"}
    for i in range(1, 81)
]
MSGS[-1]["content"] += "（最新一条）"


def group_payload(with_messages: bool) -> dict:
    g = {"id": GID, "name": "K644 舞台测试群", "member_ids": ["a", "a", "b"],
         "members": MEMBERS_DUP, "created_at": 1, "updated_at": 2,
         "last_message": MSGS[-1]["content"], "last_sender": "小桌", "last_at": 2, "memory_upto": 0}
    if with_messages:
        g["messages"] = MSGS
    return g


def main() -> int:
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
    report = {"base": base, "checks": {}, "errors": [], "sync_requests": []}

    def handle_api(route):
        req = route.request
        path = urlparse(req.url).path
        method = req.method
        if path == "/api/characters" and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "items": []}))
        if path == "/api/groups" and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "groups": [group_payload(False)]}))
        if path == f"/api/groups/{GID}" and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "group": group_payload(True)}))
        if path == f"/api/groups/{GID}/sync-action" and method == "POST":
            body = json.loads(req.post_data or "{}")
            report["sync_requests"].append(body)
            act = body.get("action") or "jump"
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "group_id": GID, "group_name": "K644 舞台测试群", "action": act,
                "label": "一起蹦一下" if act == "jump" else "一起打个招呼", "at": int(time.time() * 1000),
                "duration_ms": 900, "sync": True, "members": MEMBERS_UNIQ, "note": "只在群聊窗口的小舞台里同步播放",
            }, ensure_ascii=False))
        return route.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1100, "height": 900}, device_scale_factor=1)
        ctx.route("**/api/**", handle_api)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: report["errors"].append(str(e)))
        pg.goto(base + "/group.html", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector(f".gitem[data-gid='{GID}']", timeout=10000)
        pg.locator(f".gitem[data-gid='{GID}']").click()
        pg.wait_for_selector("#stage.on .actor", timeout=10000)
        pg.wait_for_timeout(300)

        before = pg.evaluate("""() => {
            const box = document.getElementById('msgs');
            box.scrollTop = 0;
            return {
              actorCount: document.querySelectorAll('#stageActors .actor').length,
              actorIds: Array.from(document.querySelectorAll('#stageActors .actor')).map(x => x.getAttribute('data-cid')),
              memberChips: document.querySelectorAll('#gMembers .chip').length,
              scrollTop: box.scrollTop, scrollHeight: box.scrollHeight, clientHeight: box.clientHeight,
              text: document.getElementById('stageActors').innerText,
            };
        }""")
        pg.wait_for_timeout(100)
        before["scrollTop"] = pg.evaluate("document.getElementById('msgs').scrollTop")
        report["checks"]["before"] = before

        pg.locator("#btnJump").click()
        try:
            pg.wait_for_function("() => document.querySelectorAll('#stageActors .actor.jump').length >= 2", timeout=3000)
            anim_ok = True
        except Exception:
            anim_ok = False
        pg.wait_for_timeout(150)
        after = pg.evaluate("""() => {
            const box = document.getElementById('msgs');
            return {
              scrollTop: box.scrollTop,
              jumpCount: document.querySelectorAll('#stageActors .actor.jump').length,
              actorCount: document.querySelectorAll('#stageActors .actor').length,
              toast: document.getElementById('toast').textContent,
            };
        }""")
        after["anim_ok"] = anim_ok
        report["checks"]["after"] = after
        pg.screenshot(path=str(OUT / "k644_group_stage.png"), full_page=False)
        pg.close(); browser.close()

    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    b, a = report["checks"]["before"], report["checks"]["after"]
    ok = (b["actorCount"] == 2 and b["actorIds"] == ["a", "b"] and b.get("memberChips") == 2
          and b["scrollHeight"] > b["clientHeight"] + 50
          and a["anim_ok"] and a["jumpCount"] == 2 and a["actorCount"] == 2
          and a["scrollTop"] < 5 and "一起蹦一下" in a["toast"]
          and report["sync_requests"] == [{"action": "jump", "member_ids": []}]
          and not report["errors"])
    print("K644_SHOTS_OK" if ok else "K644_SHOTS_FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())