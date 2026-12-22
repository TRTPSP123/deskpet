# -*- coding: utf-8 -*-
"""K645 真机验收（Playwright + 路由桩）：群聊切群旧回调保滚动/不串 toast + 记忆压缩新文案/状态标签。"""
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k645-ui-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
(TMP / "appdata" / "web").parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(TMP / "appdata" / "web"), str(ROOT / "web")],
               check=True, capture_output=True)
sys.path.insert(0, str(ROOT))

from app.config import config as cfg  # noqa: E402

cfg.data_dir = TMP / "appdata" / "data"
cfg.data_dir.mkdir(parents=True, exist_ok=True)
cfg.db_path = cfg.data_dir / "deskpet.db"
cfg.llm_api_key = ""
cfg.llm_api_url = ""
cfg.llm_base_url = ""
cfg.llm_provider = "mock"
cfg.llm_active = ""

OUT = ROOT / "eval" / "autonomy" / "k645_shots"
OUT.mkdir(parents=True, exist_ok=True)

G1, G2 = "g_k645_ui_a", "g_k645_ui_b"
MEMS1 = [
    {"id": "a", "name": "小桌", "avatar_url": "", "exists": True},
    {"id": "b", "name": "阿团", "avatar_url": "", "exists": True},
]
MEMS2 = [
    {"id": "b", "name": "阿团", "avatar_url": "", "exists": True},
    {"id": "c", "name": "小满", "avatar_url": "", "exists": True},
]


def msgs_of(tag: str, n: int = 70):
    return [
        {"id": i, "sender_type": "char" if i % 2 else "user",
         "sender_id": "a" if i % 2 else "", "sender_name": "小桌" if i % 2 else "我",
         "content": f"{tag} 第 {i} 条：周末去巢湖边转了转，风挺大，回来带了个小东西。",
         "targets": ["all"], "target_names": ["全体"], "intent": "statement"}
        for i in range(1, n + 1)
    ]


def group_payload(gid: str, name: str, members, messages=None) -> dict:
    g = {"id": gid, "name": name, "member_ids": [m["id"] for m in members],
         "members": members, "created_at": 1, "updated_at": 2,
         "last_message": "最后一条", "last_sender": members[0]["name"], "last_at": 2, "memory_upto": 0}
    if messages is not None:
        g["messages"] = messages
    return g


def main() -> int:
    import uvicorn
    import app.main as main_mod
    from playwright.sync_api import sync_playwright

    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    srv = uvicorn.Server(uvicorn.Config(main_mod.app, host="127.0.0.1", port=port,
                                        log_level="error", access_log=False))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    M1 = msgs_of("A群", 70)
    M2 = msgs_of("B群", 70)
    G1_PAYLOAD = group_payload(G1, "K645 甲群", MEMS1, M1)
    G2_PAYLOAD = group_payload(G2, "K645 乙群", MEMS2, M2)
    preview_payload = {
        "ok": True, "session_id": "default", "pending_count": 150, "batch_count": 80,
        "shown_count": 30, "more_count": 120, "kept_count": 35, "kept_shown_count": 30,
        "can_compress": True, "remaining_count": 70,
        "will_compress": [
            {"id": f"m{i}", "seq": i, "role": "user" if i % 2 else "assistant",
             "content": f"待压缩原话第 {i} 条", "time": 1, "pinned": False} for i in range(1, 31)
        ],
        "kept": [
            {"id": f"k{i}", "seq": i, "role": "user", "content": f"重要原话第 {i} 条",
             "time": 1, "pinned": True} for i in range(1, 31)
        ],
        "draft_summary": "- 摘要草稿",
    }
    list_payload = {
        "ok": True, "count": 4, "active_count": 1, "reverted_count": 1,
        "needs_rebuild_count": 1, "deprecated_count": 1,
        "items": [
            {"id": "s-nr", "status": "needs_rebuild", "status_label": "待重建",
             "from_seq": 1, "to_seq": 5, "source_count": 5, "created_at": 1, "summary": "待重建摘要"},
            {"id": "s-dp", "status": "deprecated", "status_label": "已失效",
             "from_seq": 6, "to_seq": 10, "source_count": 5, "created_at": 2, "summary": "已失效摘要"},
            {"id": "s-rv", "status": "reverted", "status_label": "已撤销",
             "from_seq": 11, "to_seq": 15, "source_count": 5, "created_at": 3, "summary": "已撤销摘要"},
            {"id": "s-ac", "status": "active", "status_label": "生效中",
             "from_seq": 16, "to_seq": 20, "source_count": 5, "created_at": 4, "summary": "生效摘要"},
        ],
    }
    report = {"base": base, "checks": {}, "errors": []}

    def handle_api(route):
        req = route.request
        path = urlparse(req.url).path
        method = req.method
        if path == "/api/characters" and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "items": []}))
        if path == "/api/groups" and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "groups": [group_payload(G1, "K645 甲群", MEMS1),
                                        group_payload(G2, "K645 乙群", MEMS2)]}, ensure_ascii=False))
        if path == f"/api/groups/{G1}" and method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "group": G1_PAYLOAD}, ensure_ascii=False))
        if path == f"/api/groups/{G2}" and method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "group": G2_PAYLOAD}, ensure_ascii=False))
        if path == "/api/memory/compression/preview" and method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(preview_payload, ensure_ascii=False))
        if path == "/api/memory/compression/list" and method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(list_payload, ensure_ascii=False))
        return route.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1100, "height": 900}, device_scale_factor=1)
        ctx.route("**/api/**", handle_api)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: report["errors"].append("group:" + str(e)))
        pg.goto(base + "/group.html", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector(f".gitem[data-gid='{G1}']", timeout=10000)
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_selector("#stage.on .actor", timeout=10000)
        pg.wait_for_timeout(200)
        g_before = pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            b.scrollTop = 0;
            return {scrollTop: b.scrollTop, scrollHeight: b.scrollHeight, clientHeight: b.clientHeight};
        }""")

        # 场景 1：A 群发送挂起 → 切到 B 群（滚到顶部）→ A 成功返回，B 不能被拽到底
        pg.evaluate("""() => {
            (function(){
                var of = window.fetch;
                window.__sendPending = null;
                window.fetch = function(path, opts){
                    if (String(path).indexOf('/api/groups/g_k645_ui_a/messages') >= 0 && opts && opts.method === 'POST') {
                        return new Promise(function(resolve, reject){ window.__sendPending = {resolve: resolve, reject: reject}; });
                    }
                    return of(path, opts);
                };
            })();
        }""")
        pg.fill("#input", "A群延迟消息")
        pg.click("#btnSend")
        pg.wait_for_function("() => !!window.__sendPending", timeout=3000)
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        pg.wait_for_timeout(150)
        b_top = pg.evaluate("""() => { const b = document.getElementById('msgs'); b.scrollTop = 0; return b.scrollTop; }""")
        # 让 A 群请求成功返回；当前视图已是 B 群，B 群应保持滚动位置与标题
        pg.evaluate("""() => window.__sendPending.resolve({
            ok: true, json: function(){ return Promise.resolve({ok: true, group: null}); }
        })""")
        pg.wait_for_timeout(350)
        after_success = pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            return {title: document.getElementById('gTitle').textContent, scrollTop: b.scrollTop,
                    scrollHeight: b.scrollHeight, clientHeight: b.clientHeight,
                    toast: document.getElementById('toast').textContent};
        }""")

        # 场景 2：B 群发送挂起 → 切回 A 群 → B 失败返回，A 不跳底、不弹 B 的失败 toast
        pg.evaluate("""() => {
            (function(){
                var of = window.fetch;
                window.__sendPending2 = null;
                window.fetch = function(path, opts){
                    if (String(path).indexOf('/api/groups/g_k645_ui_b/messages') >= 0 && opts && opts.method === 'POST') {
                        return new Promise(function(resolve, reject){ window.__sendPending2 = {resolve: resolve, reject: reject}; });
                    }
                    return of(path, opts);
                };
            })();
        }""")
        pg.fill("#input", "B群延迟消息")
        pg.click("#btnSend")
        pg.wait_for_function("() => !!window.__sendPending2", timeout=3000)
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_timeout(150)
        pg.evaluate("""() => {
            const b = document.getElementById('msgs'); b.scrollTop = 0;
            document.getElementById('toast').textContent = '';
        }""")
        pg.evaluate("() => window.__sendPending2.reject(new Error('B群旧请求失败'))")
        pg.wait_for_timeout(350)
        after_fail = pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            return {title: document.getElementById('gTitle').textContent, scrollTop: b.scrollTop,
                    scrollHeight: b.scrollHeight, toast: document.getElementById('toast').textContent};
        }""")
        pg.screenshot(path=str(OUT / "k645_group_switch.png"), full_page=False)
        report["checks"]["group"] = {"before": g_before, "after_success": after_success,
                                      "after_fail": after_fail, "b_top": b_top}
        pg.close()

        # 记忆页：待压缩 150 条文案、保留前 30 条提示、四种摘要状态标签
        pm = ctx.new_page()
        pm.on("pageerror", lambda e: report["errors"].append("memory:" + str(e)))
        pm.goto(base + "/memory.html", wait_until="networkidle", timeout=30000)
        pm.wait_for_selector("#compPreview .comp-item", timeout=10000)
        pm.wait_for_selector("#compList .comp-card", timeout=10000)
        mem = pm.evaluate("""() => ({
            preview: document.getElementById('compPreview').innerText,
            count: document.getElementById('compCount').innerText,
            badges: Array.from(document.querySelectorAll('#compList .comp-badge')).map(x => x.innerText),
            undoButtons: document.querySelectorAll('#compList button[data-op="undo"]').length
        })""")
        pm.evaluate("document.getElementById('compPreview').scrollIntoView({block:'start'})")
        pm.wait_for_timeout(100)
        pm.screenshot(path=str(OUT / "k645_memory_ui.png"), full_page=False)
        report["checks"]["memory"] = mem
        pm.close()
        browser.close()

    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    g = report["checks"]["group"]
    m = report["checks"]["memory"]
    ok_group = (g["before"]["scrollHeight"] > g["before"]["clientHeight"] + 50
                and g["after_success"]["scrollTop"] < 5
                and g["after_success"]["title"].find("乙群") >= 0
                and g["after_fail"]["scrollTop"] < 5
                and g["after_fail"]["title"].find("甲群") >= 0
                and "B群旧请求失败" not in g["after_fail"]["toast"])
    ok_mem = ("未列出" in m["preview"] and "下一批" not in m["preview"]
              and "这里只列前 30 条" in m["preview"]
              and "当前列出前 30 条" in m["count"] and "未列出" in m["count"]
              and m["badges"] == ["待重建", "已失效", "已撤销", "生效中"]
              and m["undoButtons"] == 1)
    ok = ok_group and ok_mem and not report["errors"]
    print("K645_UI_PW_OK" if ok else "K645_UI_PW_FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())