# -*- coding: utf-8 -*-
"""K655 真浏览器验收：主动开口回看页长列表分页加载更多 / 失败重试 / 去重 / 真实隔离服务。

运行：python -X utf8 scripts/test_k655_browser.py
输出：eval/autonomy/k655_browser.json + k655_history_loadmore.png
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k655-pw-"))
RESULTS: list[dict] = []
LOGS_BEFORE: set[str] = set()


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:3000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:280] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _summary_of(items: list[dict]) -> dict:
    allow = sum(1 for x in items if x.get("allow"))
    shadow = sum(1 for x in items if x.get("shadow"))
    m: dict[str, dict] = {}
    for x in items:
        pid = str(x.get("scene_prototype") or "gentle_default")
        lab = str(x.get("scene_label") or pid)
        e = m.setdefault(pid, {"id": pid, "label": lab, "count": 0})
        e["count"] += 1
    scenes = sorted(m.values(), key=lambda e: (-e["count"], e["id"]))
    times = [int(x.get("created_at") or 0) for x in items]
    return {"total": len(items), "allow": allow, "deny": len(items) - allow, "shadow": shadow,
            "scenes": scenes, "last_at": max(times) if times else 0}


SCENES = [
    ("active_chat", "正在聊", "对方正在聊或刚给过可接的话头"),
    ("work_focus", "专注工作", "对方正在忙手头的工作"),
    ("due_followup", "到期/纪念跟进", "到期提醒或纪念日由头"),
]


def _make_items(n: int, prefix: str = "m", t0: int = 1798010000000) -> list[dict]:
    ft = {"presence": "active", "hour": 15, "trigger": "contextual", "importance": 7,
          "memory_recency": 0.8, "confidence": 0.9}
    out: list[dict] = []
    for i in range(n - 1, -1, -1):
        pid, lab, why = SCENES[i % 3]
        allow = i % 3 == 0
        shadow = i % 5 == 0
        f = dict(ft)
        f.update({"scene_prototype": pid, "scene_prototype_label": lab, "scene_prototype_why": why})
        out.append({
            "id": "%s%02d" % (prefix, i), "session_id": "s-long", "rule_type": "contextual",
            "created_at": t0 + i * 1000, "allow": allow, "reason": "pass" if allow else "冷却中",
            "reasons": [] if allow else ["冷却中"], "human_reasons": [] if allow else ["距上次主动开口不到 90 秒"],
            "score": 79.0,
            "score_parts": {"importance": 28.0, "memory_recency": 24.0, "confidence": 27.0, "total": 79.0},
            "posture_card": "继续聊" if allow else "安静陪着", "shadow": shadow,
            "scene_prototype": pid, "scene_label": lab, "scene_why": why,
            "explanation": "说明-%s%02d：场景%s；结论%s" % (prefix, i, lab, "放行" if allow else "沉默"),
            "features": f,
        })
    return out


def _handler_for(items: list[dict], state: dict, reqs: list[dict]):
    def handler(route):
        u = urllib.parse.urlparse(route.request.url)
        qs = urllib.parse.parse_qs(u.query)
        try:
            limit = max(1, min(200, int((qs.get("limit") or ["50"])[0])))
        except Exception:
            limit = 50
        try:
            offset = max(0, int((qs.get("offset") or ["0"])[0]))
        except Exception:
            offset = 0
        reqs.append({"limit": limit, "offset": offset, "session_id": (qs.get("session_id") or [""])[0],
                     "raw": u.query})
        if state.get("fail_more") and offset > 0:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "items": [], "count": 0, "error": "db busy",
                                           "summary": _summary_of([]), "summary_scope": "items"},
                                          ensure_ascii=False))
            return
        page = items[offset:offset + limit]
        has_more = offset + limit < len(items)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "items": page, "count": len(page), "limit": limit,
                                       "offset": offset, "has_more": has_more,
                                       "summary": _summary_of(page), "summary_scope": "items"},
                                      ensure_ascii=False))
    return handler


def _long_list_checks(browser, base: str) -> dict:
    items = _make_items(55)
    state = {"fail_more": False}
    reqs: list[dict] = []
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.route(re.compile(r".*/api/proactive/audit.*"), _handler_for(items, state, reqs))
    page.goto(base + "/proactive.html?limit=20&session_id=s-long", wait_until="domcontentloaded")
    page.wait_for_selector(".entry")
    ck("长列表首屏 20 条", page.locator(".entry").count() == 20, page.locator(".entry").count())
    ck("首屏请求 limit=20/session_id 且无 offset", reqs and reqs[0]["limit"] == 20
       and reqs[0]["session_id"] == "s-long" and reqs[0]["offset"] == 0, reqs[:1])
    ck("首屏显示加载更多按钮", page.locator("#loadMoreWrap").is_visible()
       and page.locator("#loadMore").inner_text() == "加载更早的记录")
    ck("首屏汇总当前 20 条", page.locator("#stTotal").inner_text() == "20"
       and "当前显示 20 条" in page.locator("#listSub").inner_text()
       and "还有更早记录" in page.locator("#listSub").inner_text(), page.locator("#listSub").inner_text())
    first_exp = page.locator(".explain").first.inner_text()
    ck("首屏最新记录在最前", first_exp.startswith("说明-m54"), first_exp[:30])

    # 第一次加载更多：20 -> 40
    page.locator("#loadMore").click()
    page.wait_for_function("document.querySelectorAll('.entry').length === 40")
    ck("加载更多请求 offset=20", len(reqs) >= 2 and reqs[-1]["offset"] == 20 and reqs[-1]["limit"] == 20
       and reqs[-1]["session_id"] == "s-long", reqs[-2:])
    exp40 = page.locator(".explain").all_inner_texts()
    ids40 = [t.split("：")[0].replace("说明-", "") for t in exp40]
    ck("加载到 40 条且无重复", page.locator(".entry").count() == 40 and len(set(ids40)) == 40
       and ids40[0] == "m54" and ids40[-1] == "m15", {"first": ids40[0], "last": ids40[-1], "unique": len(set(ids40))})
    ck("合并后汇总按已加载 40 条重算", page.locator("#stTotal").inner_text() == "40"
       and page.locator("#stAllow").inner_text() == str(sum(1 for i in range(15, 55) if i % 3 == 0))
       and page.locator("#stShadow").inner_text() == str(sum(1 for i in range(15, 55) if i % 5 == 0))
       and "当前显示 40 条" in page.locator("#listSub").inner_text(),
       {k: page.locator("#" + k).inner_text() for k in ("stTotal", "stAllow", "stDeny", "stShadow")})
    page.locator("#loadMoreWrap").scroll_into_view_if_needed()
    page.screenshot(path=str(OUT / "k655_history_loadmore.png"), full_page=False)

    # 第二次加载更多：40 -> 55 结束
    page.locator("#loadMore").click()
    page.wait_for_function("document.querySelectorAll('.entry').length === 55")
    ck("第二次加载更多请求 offset=40", len(reqs) >= 3 and reqs[-1]["offset"] == 40, reqs[-1])
    exp55 = page.locator(".explain").all_inner_texts()
    ids55 = [t.split("：")[0].replace("说明-", "") for t in exp55]
    ck("加载到 55 条不重不漏", len(set(ids55)) == 55 and ids55[0] == "m54" and ids55[-1] == "m00",
       {"count": len(ids55), "unique": len(set(ids55)), "last": ids55[-1]})
    want = _summary_of(items)
    got = {k: page.locator("#" + k).inner_text() for k in ("stTotal", "stAllow", "stDeny", "stShadow")}
    ck("55 条汇总统计正确", got == {"stTotal": str(want["total"]), "stAllow": str(want["allow"]),
                                    "stDeny": str(want["deny"]), "stShadow": str(want["shadow"])}, got)
    chips = page.locator("#scenes .chip").all_inner_texts()
    ck("55 条场景分布 chips 正确", len(chips) == 3 and any("正在聊" in c and "×19" in c for c in chips)
       and any("专注工作" in c and "×18" in c for c in chips)
       and any("到期/纪念跟进" in c and "×18" in c for c in chips), chips)
    ck("到底后隐藏加载更多并提示已到最早", page.locator("#loadMoreWrap").is_hidden()
       and "当前显示 55 条" in page.locator("#listSub").inner_text()
       and "已到最早一条" in page.locator("#listSub").inner_text(), page.locator("#listSub").inner_text())
    last = page.locator(".entry").last
    last.locator("details summary").click()
    ck("追加后的旧记录细节仍可展开", last.locator("details").get_attribute("open") is not None
       and "importance" in last.locator("pre").inner_text())
    ck("长列表无页面脚本错误", errs == [], errs)
    ctx.close()

    # 加载更多失败 -> 保留已加载列表 -> 重试同一 offset -> 继续加载
    state2 = {"fail_more": True}
    reqs2: list[dict] = []
    ctx2 = browser.new_context(viewport={"width": 1280, "height": 900})
    page2 = ctx2.new_page()
    errs2: list[str] = []
    page2.on("pageerror", lambda e: errs2.append(str(e)))
    page2.route(re.compile(r".*/api/proactive/audit.*"), _handler_for(items, state2, reqs2))
    page2.goto(base + "/proactive.html?limit=20", wait_until="domcontentloaded")
    page2.wait_for_selector(".entry")
    page2.locator("#loadMore").click()
    page2.wait_for_selector("#err:not([hidden])")
    ck("加载更多失败保留已有 20 条", page2.locator(".entry").count() == 20
       and page2.locator("#stTotal").inner_text() == "20"
       and "db busy" in page2.locator("#errText").inner_text()
       and page2.locator("#loadMoreWrap").is_visible(), page2.locator("#errText").inner_text())
    ck("加载更多失败后按钮恢复可点", not page2.locator("#loadMore").is_disabled()
       and page2.locator("#loadMore").inner_text() == "加载更早的记录")
    state2["fail_more"] = False
    page2.locator("#retry").click()
    page2.wait_for_function("document.querySelectorAll('.entry').length === 40")
    ck("重试命中失败的那一页 offset=20 且横幅收起", reqs2[-1]["offset"] == 20
       and page2.locator("#err").is_hidden() and page2.locator(".entry").count() == 40,
       {"lastReq": reqs2[-1], "entries": page2.locator(".entry").count()})
    page2.locator("#loadMore").click()
    page2.wait_for_function("document.querySelectorAll('.entry').length === 55")
    ck("重试后继续加载到 55 条", reqs2[-1]["offset"] == 40 and page2.locator("#loadMoreWrap").is_hidden()
       and page2.locator("#stTotal").inner_text() == "55", reqs2[-1])
    ck("失败重试流程无页面脚本错误", errs2 == [], errs2)
    ctx2.close()

    # 新记录插入导致跨页重复时按 id 去重
    dedupe_state = {"phase": 0}
    dedupe_reqs: list[str] = []

    def dedupe_handler(route):
        dedupe_reqs.append(route.request.url)
        first = _make_items(3, "d")  # d02, d01, d00
        if "offset=3" in route.request.url:
            second = [first[2], _make_items(1, "e")[0]]  # d00 重复 + e00 新记录
            body = {"ok": True, "items": second, "count": 2, "limit": 3, "offset": 3,
                    "has_more": False, "summary": _summary_of(second), "summary_scope": "items"}
        else:
            body = {"ok": True, "items": first, "count": 3, "limit": 3, "offset": 0,
                    "has_more": True, "summary": _summary_of(first), "summary_scope": "items"}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    ctx3 = browser.new_context(viewport={"width": 1280, "height": 900})
    page3 = ctx3.new_page()
    page3.route(re.compile(r".*/api/proactive/audit.*"), dedupe_handler)
    page3.goto(base + "/proactive.html?limit=3", wait_until="domcontentloaded")
    page3.wait_for_selector(".entry")
    page3.locator("#loadMore").click()
    page3.wait_for_function("document.querySelector('#listSub').textContent.indexOf('4 条') >= 0")
    dexp = page3.locator(".explain").all_inner_texts()
    dids = [t.split("：")[0].replace("说明-", "") for t in dexp]
    ck("跨页重复 id 只保留一条且顺序正确", page3.locator(".entry").count() == 4 and dids == ["d02", "d01", "d00", "e00"], dids)
    ck("去重后到底隐藏按钮", page3.locator("#loadMoreWrap").is_hidden()
       and page3.locator("#stTotal").inner_text() == "4")
    ctx3.close()

    # 移动端 55 条不横向溢出
    ctx_m = browser.new_context(viewport={"width": 390, "height": 844})
    page_m = ctx_m.new_page()
    page_m.route(re.compile(r".*/api/proactive/audit.*"), _handler_for(items, {"fail_more": False}, []))
    page_m.goto(base + "/proactive.html?limit=50", wait_until="domcontentloaded")
    page_m.wait_for_selector(".entry")
    page_m.locator("#loadMore").click()
    page_m.wait_for_function("document.querySelectorAll('.entry').length === 55")
    overflow = page_m.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    ck("移动端 55 条无横向溢出", overflow <= 1, overflow)
    ctx_m.close()
    return {"pageerrors": errs + errs2, "requests": reqs[:5]}


def _real_service_checks(browser, base: str) -> dict:
    db_path = TMP / "appdata" / "data" / "deskpet.db"
    conn = sqlite3.connect(str(db_path))
    t0 = 1798020000000
    scenes = [("active_chat", "正在聊", "对方正在聊"), ("work_focus", "专注工作", "对方正在忙"),
              ("due_followup", "到期/纪念跟进", "到期由头")]
    for i in range(7):
        pid, lab, why = scenes[i % 3]
        f = {"importance": 7, "memory_recency": 0.8, "confidence": 0.9,
             "scene_prototype": pid, "scene_prototype_label": lab, "scene_prototype_why": why}
        conn.execute(
            "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, posture_card, "
            "shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("real%02d" % i, "k655-real", "contextual", 1 if i % 2 == 0 else 0,
             "pass" if i % 2 == 0 else "冷却中", 79.0, "继续聊", 1 if i == 0 else 0,
             json.dumps(f, ensure_ascii=False), json.dumps([] if i % 2 == 0 else ["冷却中"], ensure_ascii=False),
             t0 + i * 1000),
        )
    conn.commit()
    conn.close()
    ev: dict = {}

    def get(path: str) -> dict:
        with urllib.request.urlopen(base + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))

    a1 = get("/api/proactive/audit?limit=3&offset=0&session_id=k655-real")
    a2 = get("/api/proactive/audit?limit=3&offset=3&session_id=k655-real")
    a3 = get("/api/proactive/audit?limit=3&offset=6&session_id=k655-real")
    a4 = get("/api/proactive/audit?limit=3&offset=9&session_id=k655-real")
    ck("真实服务分页第一页", a1.get("ok") is True and a1.get("count") == 3 and a1.get("has_more") is True
       and a1.get("offset") == 0 and [x["id"] for x in a1["items"]] == ["real06", "real05", "real04"], a1.get("items"))
    ck("真实服务分页第二页", a2.get("count") == 3 and a2.get("has_more") is True
       and [x["id"] for x in a2["items"]] == ["real03", "real02", "real01"], [x["id"] for x in a2["items"]])
    ck("真实服务分页尾页", a3.get("count") == 1 and a3.get("has_more") is False
       and [x["id"] for x in a3["items"]] == ["real00"] and a3["summary"]["total"] == 1)
    ck("真实服务越界页为空", a4.get("ok") is True and a4.get("count") == 0 and a4.get("has_more") is False)
    clamp = get("/api/proactive/audit?limit=999&offset=-5&session_id=k655-real")
    ck("真实服务 limit/offset 夹紧", clamp.get("limit") == 200 and clamp.get("offset") == 0
       and clamp.get("count") == 7 and clamp.get("has_more") is False)
    other = get("/api/proactive/audit?limit=5&session_id=nobody-k655")
    ck("真实服务按会话过滤为空", other.get("ok") is True and other.get("count") == 0
       and other.get("summary", {}).get("total") == 0)
    ev["api"] = {"page1": [x["id"] for x in a1["items"]], "page2": [x["id"] for x in a2["items"]],
                 "page3": [x["id"] for x in a3["items"]], "clamp": {"limit": clamp.get("limit"), "offset": clamp.get("offset")}}

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    reqs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("request", lambda r: reqs.append(r.url) if "/api/proactive/audit" in r.url else None)
    page.goto(base + "/proactive.html?limit=3&session_id=k655-real", wait_until="domcontentloaded")
    page.wait_for_selector(".entry")
    ck("真实页面首屏 3 条", page.locator(".entry").count() == 3
       and page.locator(".explain").first.inner_text().startswith("场景：正在聊"), page.locator(".explain").first.inner_text()[:40])
    page.locator("#loadMore").click()
    page.wait_for_function("document.querySelectorAll('.entry').length === 6")
    page.locator("#loadMore").click()
    page.wait_for_function("document.querySelectorAll('.entry').length === 7")
    ck("真实页面加载更多 3→6→7 条", page.locator(".entry").count() == 7
       and page.locator("#stTotal").inner_text() == "7"
       and page.locator("#stAllow").inner_text() == "4"
       and page.locator("#loadMoreWrap").is_hidden())
    exp = page.locator(".explain").all_inner_texts()
    combos = page.locator(".entry").evaluate_all(
        "els => els.map(e => e.querySelector('.explain').innerText + '|' + e.querySelector('.time').innerText)")
    ck("真实页面顺序与去重正确", len(set(combos)) == 7 and exp[0].startswith("场景：正在聊")
       and page.locator(".time").last.inner_text() != "", page.locator(".time").first.inner_text())
    offsets = []
    for u in reqs:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        offsets.append(((qs.get("offset") or ["0"])[0], (qs.get("session_id") or [""])[0]))
    ck("真实页面请求 offset 依次 0/3/6 且带 session", [o[0] for o in offsets] == ["0", "3", "6"]
       and all(o[1] == "k655-real" for o in offsets), reqs)
    ck("真实页面无脚本错误", errs == [], errs)
    ctx.close()
    ev["urls"] = reqs
    return ev


def main() -> None:
    global LOGS_BEFORE
    logs_dir = ROOT / "logs"
    if logs_dir.exists():
        LOGS_BEFORE = {p.name for p in logs_dir.glob("crash-*.txt")}
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["K655_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K655_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K655_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K655_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", wrapper],
        cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    ev: dict = {}
    try:
        up = False
        for _ in range(80):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        if not up:
            raise RuntimeError("uvicorn test server did not start")
        # 等审计表初始化
        db_path = TMP / "appdata" / "data" / "deskpet.db"
        for _ in range(40):
            try:
                c = sqlite3.connect(str(db_path))
                ok = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='proactive_decision_audit'").fetchone()
                c.close()
                if ok:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                        args=["--disable-gpu", "--no-first-run", "--no-default-browser-check"])
            try:
                ev["longList"] = _long_list_checks(browser, base)
                ev["realService"] = _real_service_checks(browser, base)
            finally:
                browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(TMP, ignore_errors=True)
        if logs_dir.exists():
            for pth in logs_dir.glob("crash-*.txt"):
                if pth.name not in LOGS_BEFORE:
                    try:
                        pth.unlink()
                    except Exception:
                        pass

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = OUT / "k655_browser.json"
    out_path.write_text(json.dumps({
        "feature": "K655 browser: proactive audit history load-more, retry, dedupe, real isolated service",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS, "evidence": ev,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK655 browser: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()