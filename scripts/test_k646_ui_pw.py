# -*- coding: utf-8 -*-
"""K646 真机验收（Playwright + 路由桩）。

验证 6 个前端缺陷：
- R05 记忆页压缩预览/列表 500 时显示错误、按钮禁用，不再伪装成“待压缩 0 条”
- R06 记忆页压缩预览/列表并发加载，旧响应晚到不能覆盖新预览/新列表
- R17 群聊页按群 busy：A 群发送挂起时切 B 群仍可输入/发送，A 返回不影响 B 的忙碌态
- R18 新建群成功清掉旧群 replyTo，新群里发送不再带旧 reply_to
- R19 删旧群请求挂起→切到新群→旧删群成功/失败都不劫持当前群、不跳滚动、错误 toast 带旧群名
- R20 群聊页切群保留草稿；旧群发送失败后切回原群文字还在，且不丢当前群草稿

输出：eval/autonomy/k646_shots/report.json + 6 张截图
运行：python -X utf8 scripts/test_k646_ui_pw.py
"""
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k646-ui-"))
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

OUT = ROOT / "eval" / "autonomy" / "k646_shots"
OUT.mkdir(parents=True, exist_ok=True)

G1, G2, G3 = "g_k646_ui_a", "g_k646_ui_b", "g_k646_ui_c"
MEMS1 = [
    {"id": "a", "name": "小桌", "avatar_url": "", "exists": True},
    {"id": "b", "name": "阿团", "avatar_url": "", "exists": True},
]
MEMS2 = [
    {"id": "b", "name": "阿团", "avatar_url": "", "exists": True},
    {"id": "c", "name": "小满", "avatar_url": "", "exists": True},
]


def msgs_of(gid: str, tag: str, n: int = 70):
    return [
        {"id": i, "sender_type": "char" if i % 2 else "user",
         "sender_id": "a" if i % 2 else "", "sender_name": "小桌" if i % 2 else "我",
         "content": f"{tag} 第 {i} 条：{gid} 周末去巢湖边转了转，风挺大，回来带了个小东西。",
         "targets": ["all"], "target_names": ["全体"], "intent": "statement"}
        for i in range(1, n + 1)
    ]


def group_payload(gid: str, name: str, members, messages=None) -> dict:
    g = {"id": gid, "name": name, "member_ids": [m["id"] for m in members],
         "members": [dict(m) for m in members], "created_at": 1, "updated_at": 2,
         "last_message": "最后一条", "last_sender": members[0]["name"], "last_at": 2,
         "memory_upto": 0}
    if messages is not None:
        g["messages"] = [dict(m) for m in messages]
    return g


def make_preview(pending: int, item_prefix: str) -> dict:
    return {
        "ok": True, "session_id": "default", "pending_count": pending,
        "batch_count": min(pending, 80), "shown_count": min(pending, 12),
        "more_count": max(0, pending - 12), "kept_count": 2, "kept_shown_count": 2,
        "can_compress": True, "remaining_count": max(0, pending - min(pending, 80)),
        "will_compress": [
            {"id": f"{item_prefix}-{i}", "seq": i, "role": "user" if i % 2 else "assistant",
             "content": f"{item_prefix}原话第 {i} 条", "time": 1, "pinned": False}
            for i in range(1, min(pending, 12) + 1)
        ],
        "kept": [
            {"id": f"k-{item_prefix}-{i}", "seq": i, "role": "user",
             "content": f"保留原话第 {i} 条", "time": 1, "pinned": True}
            for i in range(1, 3)
        ],
        "draft_summary": "- 摘要草稿",
    }


def make_list(items) -> dict:
    return {
        "ok": True, "count": len(items),
        "active_count": sum(1 for x in items if x["status"] == "active"),
        "reverted_count": 0, "needs_rebuild_count": 0, "deprecated_count": 0,
        "items": items,
    }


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

    groups_state = {
        G1: group_payload(G1, "K646 甲群", MEMS1, msgs_of(G1, "甲群")),
        G2: group_payload(G2, "K646 乙群", MEMS2, msgs_of(G2, "乙群")),
    }
    sent_bodies = []
    mem_state = {"mode": "normal"}
    P_INIT = make_preview(12, "初始")
    L_INIT = make_list([
        {"id": "s-init", "status": "active", "status_label": "生效中",
         "from_seq": 1, "to_seq": 5, "source_count": 5, "created_at": 1, "summary": "初始摘要"}
    ])
    P_FRESH = make_preview(77, "新预览")
    L_FRESH = make_list([
        {"id": "s-fresh", "status": "active", "status_label": "生效中",
         "from_seq": 10, "to_seq": 20, "source_count": 11, "created_at": 10, "summary": "新摘要内容"}
    ])
    P_STALE = make_preview(3, "旧响应")
    L_STALE = make_list([
        {"id": "s-stale", "status": "active", "status_label": "生效中",
         "from_seq": 1, "to_seq": 3, "source_count": 3, "created_at": 1, "summary": "旧摘要内容"}
    ])

    def handle_api(route):
        req = route.request
        path = urlparse(req.url).path
        method = req.method
        if path == "/api/memory/galaxy" and method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"profile": [], "gaps": [], "threads": [], "thread_folded": 0}))
        if path.startswith("/api/memory/candidates") and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
        if path.startswith("/api/memory/claims") and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
        if path.startswith("/api/memory/checkup") and method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"counts": {}}))
        if path == "/api/memory/compression/preview" and method == "GET":
            if mem_state["mode"] == "error":
                return route.fulfill(status=500, content_type="application/json",
                                     body=json.dumps({"detail": "模拟压缩预览故障"}, ensure_ascii=False))
            payload = P_FRESH if mem_state["mode"] == "fresh" else P_INIT
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(payload, ensure_ascii=False))
        if path == "/api/memory/compression/list" and method == "GET":
            if mem_state["mode"] == "error":
                return route.fulfill(status=500, content_type="application/json",
                                     body=json.dumps({"detail": "模拟压缩列表故障"}, ensure_ascii=False))
            payload = L_FRESH if mem_state["mode"] == "fresh" else L_INIT
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(payload, ensure_ascii=False))
        if path == "/api/characters" and method == "GET":
            items = [
                {"id": "a", "name": "小桌", "avatar_url": "", "active": True,
                 "is_default": True, "llm_active": "", "llm_effective_ready": True},
                {"id": "b", "name": "阿团", "avatar_url": "", "active": False,
                 "is_default": False, "llm_active": "", "llm_effective_ready": True},
            ]
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "items": items}, ensure_ascii=False))
        if path == "/api/groups" and method == "GET":
            summaries = []
            for gid, g in groups_state.items():
                s = {k: v for k, v in g.items() if k != "messages"}
                summaries.append(s)
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "groups": summaries}, ensure_ascii=False))
        if path == "/api/groups" and method == "POST":
            body = json.loads(req.post_data or "{}")
            ids = body.get("member_ids") or ["a", "b"]
            members = [dict(m, exists=True) for m in MEMS1 if m["id"] in ids]
            if len(members) < 2:
                members = [dict(m, exists=True) for m in MEMS1]
            g = group_payload(G3, body.get("name") or "K646 丙群", members, [])
            groups_state[G3] = g
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "group": g}, ensure_ascii=False))
        if path.startswith("/api/groups/") and method == "GET":
            gid = path.split("/api/groups/", 1)[1].split("/", 1)[0]
            g = groups_state.get(gid)
            if not g:
                return route.fulfill(status=404, content_type="application/json",
                                     body=json.dumps({"detail": "群不存在"}, ensure_ascii=False))
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "group": g}, ensure_ascii=False))
        if path.startswith("/api/groups/") and method == "DELETE":
            gid = path.split("/api/groups/", 1)[1].split("/", 1)[0]
            existed = groups_state.pop(gid, None) is not None
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": existed}, ensure_ascii=False))
        if path.startswith("/api/groups/") and path.endswith("/messages") and method == "POST":
            gid = path.split("/api/groups/", 1)[1].split("/", 1)[0]
            sent_bodies.append({"gid": gid, "body": json.loads(req.post_data or "{}")})
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "group": None}, ensure_ascii=False))
        return route.continue_()

    report = {"base": base, "checks": {}, "errors": [], "screenshots": []}

    def shot(page, name):
        p = OUT / name
        page.screenshot(path=str(p), full_page=False)
        report["screenshots"].append(name)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1120, "height": 920}, device_scale_factor=1)
        ctx.route("**/api/**", handle_api)

        # ============ 记忆页：R05 / R06 ============
        pm = ctx.new_page()
        pm.on("pageerror", lambda e: report["errors"].append("memory:" + str(e)))
        pm.goto(base + "/memory.html", wait_until="networkidle", timeout=30000)
        pm.wait_for_selector("#compPreview .comp-item", timeout=10000)
        pm.wait_for_selector("#compList .comp-card", timeout=10000)
        before_error = pm.evaluate("""() => ({
            count: document.getElementById('compCount').innerText,
            disabled: document.getElementById('compApplyBtn').disabled
        })""")
        mem_state["mode"] = "error"
        pm.click("#compPreviewBtn")
        pm.wait_for_function("() => document.getElementById('compPreview').innerText.indexOf('模拟压缩预览故障') >= 0", timeout=5000)
        pm.wait_for_function("() => document.getElementById('compCount').innerText.indexOf('读取失败') >= 0", timeout=5000)
        err_state = pm.evaluate("""() => ({
            preview: document.getElementById('compPreview').innerText,
            count: document.getElementById('compCount').innerText,
            list: document.getElementById('compList').innerText,
            disabled: document.getElementById('compApplyBtn').disabled,
            oldChecked: document.querySelectorAll('#compPreview input[data-mid]').length
        })""")
        pm.evaluate("document.getElementById('compPreview').scrollIntoView({block:'start'})")
        pm.wait_for_timeout(120)
        shot(pm, "k646_memory_error.png")
        report["checks"]["memory_error"] = {"before": before_error, "after": err_state}

        # R06：旧请求挂起 → 再发新请求拿新数据 → 旧响应回来不能盖新数据
        mem_state["mode"] = "fresh"
        pm.evaluate("""([pStale, lStale]) => {
            window.__stalePv = null; window.__staleLs = null;
            var of = window.fetch;
            var pvUsed = false, lsUsed = false;
            window.fetch = function(path, opts){
                var u = String(path);
                if (!pvUsed && u.indexOf('/api/memory/compression/preview') >= 0) {
                    pvUsed = true;
                    return new Promise(function(resolve){
                        window.__stalePv = function(){
                            resolve({ok:true, status:200, json:function(){ return Promise.resolve(pStale); }});
                        };
                    });
                }
                if (!lsUsed && u.indexOf('/api/memory/compression/list') >= 0) {
                    lsUsed = true;
                    return new Promise(function(resolve){
                        window.__staleLs = function(){
                            resolve({ok:true, status:200, json:function(){ return Promise.resolve(lStale); }});
                        };
                    });
                }
                return of(path, opts);
            };
        }""", [P_STALE, L_STALE])
        pm.click("#compPreviewBtn")  # seq 2：挂起
        pm.wait_for_function("() => !!window.__stalePv && !!window.__staleLs", timeout=4000)
        pm.click("#compPreviewBtn")  # seq 3：拿新数据
        pm.wait_for_function("() => document.getElementById('compPreview').innerText.indexOf('新预览原话第 1 条') >= 0", timeout=6000)
        pm.wait_for_function("() => document.getElementById('compCount').innerText.indexOf('待压缩 77 条') >= 0", timeout=6000)
        pm.wait_for_function("() => document.getElementById('compList').innerText.indexOf('新摘要内容') >= 0", timeout=6000)
        fresh_before = pm.evaluate("""() => ({
            preview: document.getElementById('compPreview').innerText,
            count: document.getElementById('compCount').innerText,
            list: document.getElementById('compList').innerText,
            disabled: document.getElementById('compApplyBtn').disabled
        })""")
        pm.evaluate("() => { window.__stalePv(); window.__staleLs(); }")
        pm.wait_for_timeout(350)
        fresh_after = pm.evaluate("""() => ({
            preview: document.getElementById('compPreview').innerText,
            count: document.getElementById('compCount').innerText,
            list: document.getElementById('compList').innerText,
            disabled: document.getElementById('compApplyBtn').disabled
        })""")
        pm.evaluate("document.getElementById('compPreview').scrollIntoView({block:'start'})")
        pm.wait_for_timeout(100)
        shot(pm, "k646_memory_stale.png")
        report["checks"]["memory_stale"] = {"before_stale": fresh_before, "after_stale": fresh_after}
        pm.close()

        # ============ 群聊页：R17 / R18 / R19 / R20 ============
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: report["errors"].append("group:" + str(e)))
        pg.goto(base + "/group.html", wait_until="networkidle", timeout=30000)
        pg.wait_for_selector(f".gitem[data-gid='{G1}']", timeout=10000)
        pg.evaluate("""() => {
            window.__intercept = null;
            window.__pendingSends = {};
            window.__pendingDels = {};
            (function(){
                var of = window.fetch;
                window.fetch = function(path, opts){
                    if (window.__intercept) {
                        var r = window.__intercept(String(path), (opts && opts.method) || 'GET', opts, of);
                        if (r) return r;
                    }
                    return of(path, opts);
                };
            })();
        }""")

        # ---- R17 按群 busy ----
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_selector("#stage.on .actor", timeout=5000)
        pg.evaluate("""() => {
            window.__intercept = function(url, method, opts, of){
                if (method === 'POST' && url.indexOf('/api/groups/g_k646_ui_a/messages') >= 0) {
                    return new Promise(function(resolve, reject){
                        window.__pendingSends.a = {go: function(){ of(url, opts).then(resolve, reject); }, reject: reject};
                    });
                }
                if (method === 'POST' && url.indexOf('/api/groups/g_k646_ui_b/messages') >= 0) {
                    return new Promise(function(resolve, reject){
                        window.__pendingSends.b = {go: function(){ of(url, opts).then(resolve, reject); }, reject: reject};
                    });
                }
                return null;
            };
        }""")
        pg.fill("#input", "A群发送挂起中")
        pg.click("#btnSend")
        pg.wait_for_function("() => !!window.__pendingSends.a", timeout=3000)
        a_busy = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputDisabled: document.getElementById('input').disabled,
            sendDisabled: document.getElementById('btnSend').disabled,
            typing: document.querySelector('.typing') ? document.querySelector('.typing').innerText : ''
        })""")
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        pg.wait_for_timeout(150)
        b_idle = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputDisabled: document.getElementById('input').disabled,
            sendDisabled: document.getElementById('btnSend').disabled,
            autoDisabled: document.getElementById('btnAuto').disabled,
            memorizeDisabled: document.getElementById('btnMemorize').disabled,
            typing: document.querySelector('.typing') ? document.querySelector('.typing').innerText : ''
        })""")
        pg.fill("#input", "B群自己的消息")
        pg.click("#btnSend")
        pg.wait_for_function("() => !!window.__pendingSends.b", timeout=3000)
        b_busy = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputDisabled: document.getElementById('input').disabled,
            sendDisabled: document.getElementById('btnSend').disabled,
            typing: document.querySelector('.typing') ? document.querySelector('.typing').innerText : ''
        })""")
        # A 先回来：B 的忙碌态不能被一起清掉
        pg.evaluate("() => window.__pendingSends.a.go()")
        pg.wait_for_timeout(450)
        after_a_done = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputDisabled: document.getElementById('input').disabled,
            sendDisabled: document.getElementById('btnSend').disabled,
            typing: document.querySelector('.typing') ? document.querySelector('.typing').innerText : '',
            toast: document.getElementById('toast').innerText
        })""")
        shot(pg, "k646_group_multi_busy.png")
        pg.evaluate("() => window.__pendingSends.b.go()")
        pg.wait_for_function("() => !document.getElementById('input').disabled", timeout=5000)
        after_b_done = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputDisabled: document.getElementById('input').disabled,
            sendDisabled: document.getElementById('btnSend').disabled,
            typing: document.querySelector('.typing') ? document.querySelector('.typing').innerText : '',
            inputValue: document.getElementById('input').value
        })""")
        pg.evaluate("() => { window.__intercept = null; }")
        report["checks"]["group_busy"] = {"a_busy": a_busy, "b_idle": b_idle, "b_busy": b_busy,
                                           "after_a_done": after_a_done, "after_b_done": after_b_done}

        # ---- R20 切群保草稿 + 旧群失败文字保留 ----
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        pg.fill("#input", "A群草稿未发")
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        b_empty = pg.input_value("#input")
        pg.fill("#input", "B群草稿")
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        a_restored = pg.input_value("#input")
        # A 发一条会失败的请求 → 切 B → A 失败 → 切回 A 文字还在，B 草稿没丢
        pg.evaluate("""() => {
            window.__intercept = function(url, method, opts, of){
                if (method === 'POST' && url.indexOf('/api/groups/g_k646_ui_a/messages') >= 0) {
                    return new Promise(function(resolve, reject){
                        window.__pendingSends.failA = {reject: reject};
                    });
                }
                return null;
            };
        }""")
        pg.fill("#input", "A群失败文字")
        pg.click("#btnSend")
        pg.wait_for_function("() => !!window.__pendingSends.failA", timeout=3000)
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        b_during_fail = pg.input_value("#input")
        pg.evaluate("() => window.__pendingSends.failA.reject(new Error('A群模拟发送失败'))")
        pg.wait_for_timeout(350)
        b_after_fail = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            inputValue: document.getElementById('input').value,
            toast: document.getElementById('toast').innerText
        })""")
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        a_after_fail = pg.input_value("#input")
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        pg.wait_for_timeout(100)
        b_draft_kept = pg.input_value("#input")
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        shot(pg, "k646_group_draft.png")
        pg.evaluate("() => { window.__intercept = null; }")
        report["checks"]["group_draft"] = {
            "b_empty_on_first_switch": b_empty, "a_restored": a_restored,
            "b_during_fail": b_during_fail, "b_after_fail": b_after_fail,
            "a_after_fail": a_after_fail, "b_draft_kept": b_draft_kept
        }

        # ---- R18 新建群清 replyTo ----
        pg.click(".replybtn")
        reply_before = pg.evaluate("() => ({display: getComputedStyle(document.getElementById('replyBar')).display, text: document.getElementById('replyText').innerText})")
        pg.click("#btnNew2")
        pg.wait_for_selector("#pick input[type=checkbox]", timeout=5000)
        pg.fill("#gName", "K646 丙群")
        pg.click("#btnCreate")
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('丙群') >= 0", timeout=5000)
        pg.wait_for_timeout(200)
        c_state = pg.evaluate("""() => ({
            title: document.getElementById('gTitle').textContent,
            replyDisplay: getComputedStyle(document.getElementById('replyBar')).display,
            replyText: document.getElementById('replyText').innerText,
            inputValue: document.getElementById('input').value,
            maskOn: document.getElementById('mask').classList.contains('on')
        })""")
        sent_before_c = len(sent_bodies)
        pg.fill("#input", "新群第一句")
        pg.click("#btnSend")
        pg.wait_for_function("() => !document.getElementById('input').disabled && document.getElementById('input').value === ''", timeout=5000)
        pg.wait_for_timeout(250)
        c_bodies = sent_bodies[sent_before_c:]
        pg.evaluate("document.getElementById('msgs').scrollIntoView({block:'end'})")
        shot(pg, "k646_group_reply_reset.png")
        report["checks"]["group_reply_reset"] = {"reply_before": reply_before, "c_state": c_state, "c_bodies": c_bodies}

        # ---- R19 删旧群成功返回不劫持当前群 ----
        pg.locator(f".gitem[data-gid='{G1}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('甲群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        pg.evaluate("""() => {
            window.__intercept = function(url, method, opts, of){
                if (method === 'DELETE' && url.indexOf('/api/groups/g_k646_ui_a') >= 0) {
                    return new Promise(function(resolve, reject){
                        window.__pendingDels.a = {go: function(){ of(url, opts).then(resolve, reject); }, reject: reject};
                    });
                }
                return null;
            };
        }""")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#btnDelGroup")
        pg.wait_for_function("() => !!window.__pendingDels.a", timeout=3000)
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        pg.wait_for_timeout(200)
        pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            b.scrollTop = 0;
            document.getElementById('toast').textContent = '';
            return b.scrollTop;
        }""")
        pg.evaluate("() => window.__pendingDels.a.go()")
        pg.wait_for_timeout(500)
        del_success = pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            return {title: document.getElementById('gTitle').textContent, scrollTop: b.scrollTop,
                    toast: document.getElementById('toast').innerText,
                    topVisible: getComputedStyle(document.getElementById('top')).display,
                    g1Gone: !document.querySelector(".gitem[data-gid='g_k646_ui_a']")};
        }""")
        shot(pg, "k646_group_del_switch.png")
        report["checks"]["group_del_switch"] = {"after_success": del_success}

        # ---- R19 删旧群失败返回：当前群不跳滚动，toast 标明旧群名 ----
        pg.locator(f".gitem[data-gid='{G2}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('乙群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        pg.evaluate("""() => {
            window.__intercept = function(url, method, opts, of){
                if (method === 'DELETE' && url.indexOf('/api/groups/g_k646_ui_b') >= 0) {
                    return new Promise(function(resolve, reject){
                        window.__pendingDels.b = {reject: reject};
                    });
                }
                return null;
            };
        }""")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#btnDelGroup")
        pg.wait_for_function("() => !!window.__pendingDels.b", timeout=3000)
        pg.locator(f".gitem[data-gid='{G3}']").click()
        pg.wait_for_function("() => document.getElementById('gTitle').textContent.indexOf('丙群') >= 0", timeout=5000)
        pg.wait_for_timeout(120)
        pg.evaluate("""() => {
            const b = document.getElementById('msgs'); b.scrollTop = 0;
            document.getElementById('toast').textContent = '';
        }""")
        pg.evaluate("() => window.__pendingDels.b.reject(new Error('旧群模拟删除失败'))")
        pg.wait_for_timeout(350)
        del_fail = pg.evaluate("""() => {
            const b = document.getElementById('msgs');
            return {title: document.getElementById('gTitle').textContent, scrollTop: b.scrollTop,
                    toast: document.getElementById('toast').innerText};
        }""")
        pg.evaluate("() => { window.__intercept = null; }")
        report["checks"]["group_del_fail"] = {"after_fail": del_fail}
        pg.close()
        browser.close()

    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)

    me = report["checks"]["memory_error"]
    ms = report["checks"]["memory_stale"]
    gb = report["checks"]["group_busy"]
    gd = report["checks"]["group_draft"]
    gr = report["checks"]["group_reply_reset"]
    gs = report["checks"]["group_del_switch"]["after_success"]
    gf = report["checks"]["group_del_fail"]["after_fail"]

    ok_mem_err = (
        me["before"]["disabled"] is False and "待压缩 12 条" in me["before"]["count"]
        and me["after"]["disabled"] is True and "模拟压缩预览故障" in me["after"]["preview"]
        and "读取失败" in me["after"]["count"] and "模拟压缩列表故障" in me["after"]["list"]
        and me["after"]["oldChecked"] == 0
    )
    ok_mem_stale = (
        "新预览原话第 1 条" in ms["before_stale"]["preview"] and "待压缩 77 条" in ms["before_stale"]["count"]
        and "新摘要内容" in ms["before_stale"]["list"]
        and "新预览原话第 1 条" in ms["after_stale"]["preview"] and "待压缩 77 条" in ms["after_stale"]["count"]
        and "新摘要内容" in ms["after_stale"]["list"]
        and "旧响应原话" not in ms["after_stale"]["preview"]
        and "旧摘要内容" not in ms["after_stale"]["list"] and "待压缩 3 条" not in ms["after_stale"]["count"]
    )
    ok_busy = (
        gb["a_busy"]["inputDisabled"] and gb["a_busy"]["sendDisabled"] and "甲群" in gb["a_busy"]["title"]
        and gb["b_idle"]["inputDisabled"] is False and gb["b_idle"]["sendDisabled"] is False
        and gb["b_idle"]["autoDisabled"] is False and gb["b_idle"]["memorizeDisabled"] is False
        and "乙群" in gb["b_idle"]["title"] and not gb["b_idle"]["typing"]
        and gb["b_busy"]["inputDisabled"] and gb["b_busy"]["sendDisabled"] and "想怎么接话" in gb["b_busy"]["typing"]
        and gb["after_a_done"]["inputDisabled"] and gb["after_a_done"]["sendDisabled"]
        and "想怎么接话" in gb["after_a_done"]["typing"] and "乙群" in gb["after_a_done"]["title"]
        and gb["after_b_done"]["inputDisabled"] is False and gb["after_b_done"]["sendDisabled"] is False
        and not gb["after_b_done"]["typing"] and gb["after_b_done"]["inputValue"] == ""
    )
    ok_draft = (
        gd["b_empty_on_first_switch"] == "" and gd["a_restored"] == "A群草稿未发"
        and gd["b_during_fail"] == "B群草稿"
        and gd["b_after_fail"]["inputValue"] == "B群草稿" and "乙群" in gd["b_after_fail"]["title"]
        and gd["a_after_fail"] == "A群失败文字"
        and gd["b_draft_kept"] == "B群草稿"
    )
    ok_reply = (
        gr["reply_before"]["display"] == "flex"
        and gr["c_state"]["title"] == "K646 丙群"
        and gr["c_state"]["replyDisplay"] == "none" and gr["c_state"]["replyText"] == ""
        and gr["c_state"]["inputValue"] == "" and gr["c_state"]["maskOn"] is False
        and len(gr["c_bodies"]) == 1
        and gr["c_bodies"][0]["body"].get("content") == "新群第一句"
        and "reply_to" not in gr["c_bodies"][0]["body"]
    )
    ok_del = (
        "乙群" in gs["title"] and gs["scrollTop"] < 5 and gs["topVisible"] == "flex"
        and gs["g1Gone"] is True and not gs["toast"]
        and "丙群" in gf["title"] and gf["scrollTop"] < 5
        and "K646 乙群" in gf["toast"] and "旧群模拟删除失败" in gf["toast"]
    )
    ok = (ok_mem_err and ok_mem_stale and ok_busy and ok_draft and ok_reply and ok_del
          and not report["errors"])
    report["verdict"] = {
        "memory_error": ok_mem_err, "memory_stale": ok_mem_stale, "group_busy": ok_busy,
        "group_draft": ok_draft, "group_reply_reset": ok_reply, "group_del_switch": ok_del,
        "errors": report["errors"], "ok": ok,
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["verdict"], ensure_ascii=False, indent=2), flush=True)
    print("K646_UI_PW_OK" if ok else "K646_UI_PW_FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())