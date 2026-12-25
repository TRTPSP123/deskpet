# -*- coding: utf-8 -*-
"""K668 真浏览器验收（Edge + Playwright + 临时 uvicorn）：

1. shell.html 主窗桌宠头顶状态小标：working/waiting 才显示，四类标签（查资料/写东西/用电脑/思考）逐一对；
   idle/done/禁用 → 隐藏；巡游（#facebox.roaming）→ 隐藏；pointer-events:none 不挡点击；位置在头像框顶部；
2. mini.html 迷你窗头顶状态小标：同上四类 + 隐藏规则 + 落在 300×400 窗口内、贴桌宠头顶；
3. proactive.html 主动开口回看页「今天还剩几次额度」：默认显示已用/上限/还剩次数与 token、「主动开口关着」标签；
   埋 2/5 次 → 还剩 3 次、token 1880；用完 → 还剩 0 次且 low 高亮；接口没有 budget/ok:false → 如实显示「暂时读不到」；打开主动开口 → 「关着」标签隐藏。

用法：python -X utf8 scripts/test_k668_browser.py
输出：eval/autonomy/k668_browser.json
      eval/autonomy/k668_head_badge.png / k668_mini_badge.png / k668_proactive_budget.png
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
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k668-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": s[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait(page, expr: str, pred, timeout: float = 8.0):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            last = page.evaluate(expr)
            if pred(last):
                return True, last
        except Exception:
            pass
        page.wait_for_timeout(180)
    return False, last


def _mk_work(state: str, activity: str, label: str, title: str = "") -> dict:
    return {"enabled": True, "state": state, "label": "总管正在干活" if state == "working" else "总管等你点一下",
            "title": title or ("任务：" + label), "task_id": "t-k668", "nickname": "总管",
            "platform": "doubao", "platform_label": "豆包", "status_label": "进行中",
            "updated_at": 1795500000000, "elapsed_ms": 12000,
            "activity": activity, "activity_label": label,
            "waiting_count": 1 if state == "waiting" else 0,
            "working_count": 1 if state == "working" else 0, "active_items": []}


SHELL_INFO_JS = """(() => {
  var b = document.getElementById('headStatusBadge');
  var t = document.getElementById('headStatusText');
  var f = document.getElementById('facebox');
  var m = document.getElementById('faceMenuBtn');
  if (!b || !t || !f) return null;
  var r = b.getBoundingClientRect(), fr = f.getBoundingClientRect();
  var mr = m ? m.getBoundingClientRect() : null;
  var cs = getComputedStyle(b);
  return { hidden: !!b.hidden, text: t.textContent, state: b.dataset.state || '', activity: b.dataset.activity || '',
    title: b.title || '', pe: cs.pointerEvents, display: cs.display,
    visible: !b.hidden && cs.display !== 'none' && r.width > 0 && r.height > 0,
    rect: { l: Math.round(r.left), r: Math.round(r.right), t: Math.round(r.top), b: Math.round(r.bottom), w: Math.round(r.width), h: Math.round(r.height), cx: Math.round(r.left + r.width / 2) },
    fb: { l: Math.round(fr.left), r: Math.round(fr.right), t: Math.round(fr.top), b: Math.round(fr.bottom), cx: Math.round(fr.left + fr.width / 2) },
    menu: mr ? { l: Math.round(mr.left), r: Math.round(mr.right), t: Math.round(mr.top), b: Math.round(mr.bottom) } : null,
    roaming: f.classList.contains('roaming'), wsAct: (window.__shellSide && window.__shellSide.workStatus) ? window.__shellSide.workStatus.activityLabel : null };
})()"""


def shell_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 1668, "height": 796})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
    page.wait_for_timeout(300)
    ok, _ = _wait(page, "typeof window.__shellSide === 'object' && typeof window.__shellSide.paintWorkPill === 'function'", lambda v: v is True, 8)
    ck("S0 shell.html 就绪且 __shellSide.paintWorkPill 可调", ok)

    info0 = page.evaluate(SHELL_INFO_JS)
    ck("S1 初始（无工作台任务）头顶小标隐藏", bool(info0) and info0["hidden"] is True and info0["visible"] is False, info0)

    def paint(d):
        page.evaluate("(d) => window.__shellSide.paintWorkPill(d)", d)
        page.wait_for_timeout(150)

    paint(_mk_work("working", "searching", "查资料", "帮我查一下桌宠热点资料"))
    i1 = page.evaluate(SHELL_INFO_JS)
    ck("S2 working+查资料：头顶小标可见、文字=查资料、位置在头像框顶部居中",
       bool(i1) and i1["visible"] and i1["text"] == "查资料" and i1["state"] == "working" and i1["activity"] == "searching"
       and abs(i1["rect"]["cx"] - i1["fb"]["cx"]) <= 3
       and i1["rect"]["l"] >= i1["fb"]["l"] and i1["rect"]["r"] <= i1["fb"]["r"]
       and i1["rect"]["t"] - i1["fb"]["t"] <= 24,
       {"rect": i1["rect"], "fb": i1["fb"]})
    ck("S3 小标不挡点击（pointer-events:none）且不压住右上角设置按钮",
       i1["pe"] == "none" and (i1["menu"] is None or i1["rect"]["r"] <= i1["menu"]["l"]), {"pe": i1["pe"], "rect": i1["rect"], "menu": i1["menu"]})
    ck("S4 小标 title 带活动名+任务标题，且 WORK_ST.activityLabel 同步",
       "查资料" in i1["title"] and "查资料" in (i1["wsAct"] or ""), {"title": i1["title"], "wsAct": i1["wsAct"]})
    page.locator("#facebox").screenshot(path=str(OUT / "k668_head_badge.png"))

    paint(_mk_work("waiting", "writing", "写东西", "帮我写一份周报"))
    i2 = page.evaluate(SHELL_INFO_JS)
    ck("S5 waiting+写东西：可见、文字=写东西、data-state=waiting、data-activity=writing",
       i2["visible"] and i2["text"] == "写东西" and i2["state"] == "waiting" and i2["activity"] == "writing", i2)

    paint(_mk_work("working", "computer", "用电脑", "用终端跑一下部署命令"))
    i3 = page.evaluate(SHELL_INFO_JS)
    ck("S6 working+用电脑：文字=用电脑", i3["visible"] and i3["text"] == "用电脑" and i3["activity"] == "computer", i3["text"])

    paint(_mk_work("working", "thinking", "思考", "整理一下今天的安排"))
    i4 = page.evaluate(SHELL_INFO_JS)
    ck("S7 working+思考：文字=思考", i4["visible"] and i4["text"] == "思考" and i4["activity"] == "thinking", i4["text"])

    paint({"enabled": True, "state": "idle", "label": "", "title": "", "task_id": "", "updated_at": 0, "activity": "", "activity_label": ""})
    i5 = page.evaluate(SHELL_INFO_JS)
    ck("S8 idle → 隐藏", i5["hidden"] is True and i5["visible"] is False, i5["hidden"])

    paint({"enabled": False, "state": "off", "label": "", "title": "", "task_id": "", "updated_at": 0, "activity": "", "activity_label": ""})
    i6 = page.evaluate(SHELL_INFO_JS)
    ck("S9 工作台未启用 → 隐藏", i6["hidden"] is True and i6["visible"] is False, i6["hidden"])

    paint(_mk_work("done", "computer", "用电脑", "刚跑完的脚本"))
    i7 = page.evaluate(SHELL_INFO_JS)
    ck("S10 done（刚忙完）→ 小标隐藏（交给侧栏胶囊/闪烁）", i7["hidden"] is True and i7["visible"] is False, i7["hidden"])

    # 巡游：跟头像框一起隐藏，不改巡游口径
    paint(_mk_work("working", "searching", "查资料", "帮我查一下资料"))
    page.evaluate("document.getElementById('facebox').classList.add('roaming')")
    page.wait_for_timeout(120)
    i8 = page.evaluate(SHELL_INFO_JS)
    page.evaluate("document.getElementById('facebox').classList.remove('roaming')")
    page.wait_for_timeout(120)
    i9 = page.evaluate(SHELL_INFO_JS)
    ck("S11 巡游时小标隐藏（display:none），回房间后恢复显示",
       i8["display"] == "none" and i8["visible"] is False and i9["visible"] is True,
       {"roam": i8["display"], "back": i9["visible"]})

    ck("S12 shell.html 全程 0 JS 报错", not errs, errs[:3])
    ctx.close()


MINI_INFO_JS = """(() => {
  var b = document.getElementById('miniWorkBadge');
  var t = document.getElementById('miniWorkText');
  var w = document.getElementById('petWrap');
  if (!b || !t || !w) return null;
  var r = b.getBoundingClientRect(), wr = w.getBoundingClientRect();
  var cs = getComputedStyle(b);
  return { hidden: !!b.hidden, text: t.textContent, state: b.dataset.state || '', activity: b.dataset.activity || '',
    pe: cs.pointerEvents, display: cs.display, visible: !b.hidden && cs.display !== 'none' && r.width > 0,
    rect: { l: Math.round(r.left), r: Math.round(r.right), t: Math.round(r.top), b: Math.round(r.bottom), w: Math.round(r.width), h: Math.round(r.height), cx: Math.round(r.left + r.width / 2) },
    wrap: { l: Math.round(wr.left), r: Math.round(wr.right), t: Math.round(wr.top), b: Math.round(wr.bottom), cx: Math.round(wr.left + wr.width / 2) },
    vw: window.innerWidth, vh: window.innerHeight,
    st: window.__miniWorkState ? window.__miniWorkState() : null };
})()"""


def mini_checks(browser, base: str):
    ctx = browser.new_context(viewport={"width": 300, "height": 400})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini.html", wait_until="domcontentloaded")
    ok, _ = _wait(page, "typeof window.__miniWorkPaint === 'function'", lambda v: v is True, 8)
    ck("M0 mini.html 就绪且 __miniWorkPaint 可调", ok)
    page.wait_for_timeout(500)
    m0 = page.evaluate(MINI_INFO_JS)
    ck("M1 初始（工作台关着）小标隐藏", bool(m0) and m0["hidden"] is True and m0["visible"] is False, m0)

    def paint(d):
        page.evaluate("(d) => window.__miniWorkPaint(d)", d)
        page.wait_for_timeout(120)

    paint(_mk_work("working", "searching", "查资料", "查一下资料"))
    m1 = page.evaluate(MINI_INFO_JS)
    ck("M2 working+查资料：可见、文字=查资料、贴在桌宠头顶中间、在 300×400 窗口内",
       m1["visible"] and m1["text"] == "查资料" and m1["state"] == "working" and m1["activity"] == "searching"
       and abs(m1["rect"]["cx"] - m1["wrap"]["cx"]) <= 3
       and m1["rect"]["t"] >= m1["wrap"]["t"] - 2 and m1["rect"]["t"] <= m1["wrap"]["t"] + 30
       and m1["rect"]["l"] >= 0 and m1["rect"]["r"] <= m1["vw"]
       and m1["st"] == {"state": "working", "activity": "searching", "label": "查资料", "enabled": True},
       {"rect": m1["rect"], "wrap": m1["wrap"], "st": m1["st"]})
    ck("M3 迷你窗小标不挡点击（pointer-events:none）", m1["pe"] == "none", m1["pe"])

    paint(_mk_work("waiting", "writing", "写东西", "写一份周报"))
    m2 = page.evaluate(MINI_INFO_JS)
    ck("M4 waiting+写东西：可见、文字=写东西、data-state=waiting",
       m2["visible"] and m2["text"] == "写东西" and m2["state"] == "waiting", {"text": m2["text"], "state": m2["state"]})

    paint(_mk_work("working", "computer", "用电脑", "跑一下部署命令"))
    m3 = page.evaluate(MINI_INFO_JS)
    ck("M5 working+用电脑：文字=用电脑", m3["visible"] and m3["text"] == "用电脑", m3["text"])
    page.locator("#petWrap").screenshot(path=str(OUT / "k668_mini_badge.png"))

    paint(_mk_work("working", "thinking", "思考", "整理一下"))
    m4 = page.evaluate(MINI_INFO_JS)
    ck("M6 working+思考：文字=思考", m4["visible"] and m4["text"] == "思考", m4["text"])

    paint({"enabled": True, "state": "idle", "label": "", "title": "", "task_id": "", "updated_at": 0, "activity": "", "activity_label": ""})
    m5 = page.evaluate(MINI_INFO_JS)
    ck("M7 idle → 隐藏", m5["hidden"] is True and m5["visible"] is False, m5["hidden"])

    paint({"enabled": False, "state": "off", "label": "", "title": "", "task_id": "", "updated_at": 0, "activity": "", "activity_label": ""})
    m6 = page.evaluate(MINI_INFO_JS)
    ck("M8 工作台未启用 → 隐藏", m6["hidden"] is True and m6["visible"] is False, m6["hidden"])

    paint(_mk_work("done", "computer", "用电脑", "刚跑完"))
    m7 = page.evaluate(MINI_INFO_JS)
    ck("M9 done → 隐藏", m7["hidden"] is True and m7["visible"] is False, m7["hidden"])

    ck("M10 mini.html 全程 0 JS 报错", not errs, errs[:3])
    ctx.close()


def _set_budget(db_path: Path, day: str, calls: int, limit_calls: int, tokens: int, limit_tokens: int) -> None:
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        conn.execute("INSERT OR REPLACE INTO m1_meta(key,value_json,updated_at) VALUES(?,?,?)",
                     (f"budget:{day}", json.dumps({"calls": calls, "tokens": tokens,
                                                   "limit_calls": limit_calls, "limit_tokens": limit_tokens}),
                      int(time.time() * 1000)))
        conn.commit()
    finally:
        conn.close()


def _set_consent(db_path: Path, enabled: bool) -> None:
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        conn.execute("INSERT OR REPLACE INTO m1_meta(key,value_json,updated_at) VALUES(?,?,?)",
                     ("proactive_consent", json.dumps({"proactive_enabled": enabled}), int(time.time() * 1000)))
        conn.commit()
    finally:
        conn.close()


BUDGET_JS = """(() => {
  var q = function (id) { return document.getElementById(id); };
  var off = q('budgetOff'), main = q('budgetMain');
  return { left: q('budgetLeft').textContent, calls: q('budgetCalls').textContent, tokens: q('budgetTokens').textContent,
    offHidden: off.hidden, offText: off.textContent, low: main.classList.contains('low'),
    boxVisible: !q('budgetBox').hidden && q('budgetBox').getBoundingClientRect().height > 20 };
})()"""


def proactive_checks(browser, base: str, db_path: Path):
    ctx = browser.new_context(viewport={"width": 1000, "height": 920})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    day = datetime.now().strftime("%Y-%m-%d")
    _set_budget(db_path, day, 0, 300, 0, 150000)
    _set_consent(db_path, False)

    def open_page():
        page.goto(base + "/proactive.html", wait_until="domcontentloaded")
        ok, _ = _wait(page, "document.getElementById('budgetCalls') ? document.getElementById('budgetCalls').textContent : ''",
                      lambda v: isinstance(v, str) and v.startswith("今天已用"), 8)
        page.wait_for_timeout(150)
        return ok

    ok0 = open_page()
    p0 = page.evaluate(BUDGET_JS)
    ck("P1 默认 0/300 次：回看页显示「还剩 300 次」「今天已用 0 / 300 次」+ token 150000",
       ok0 and p0["boxVisible"] and p0["left"] == "还剩 300 次" and p0["calls"] == f"今天已用 0 / 300 次（{day}）"
       and "还剩 150000" in p0["tokens"] and "已用 0 / 150000" in p0["tokens"]
       and p0["offHidden"] is False and p0["offText"] == "主动开口关着" and p0["low"] is False, p0)
    page.screenshot(path=str(OUT / "k668_proactive_budget.png"), clip={"x": 0, "y": 0, "width": 1000, "height": 420})

    _set_budget(db_path, day, 2, 5, 120, 2000)
    _set_consent(db_path, True)
    open_page()
    p1 = page.evaluate(BUDGET_JS)
    ck("P2 已用 2/5 次、120/2000 token：显示「还剩 3 次」+ token 1880，主动开口开着时隐藏「关着」标签",
       p1["left"] == "还剩 3 次" and p1["calls"] == f"今天已用 2 / 5 次（{day}）"
       and p1["tokens"] == "token 还剩 1880（已用 120 / 2000）" and p1["offHidden"] is True and p1["low"] is False, p1)

    _set_budget(db_path, day, 5, 5, 2000, 2000)
    open_page()
    p2 = page.evaluate(BUDGET_JS)
    ck("P3 用完额度（5/5）：显示「还剩 0 次」且 low 高亮", p2["left"] == "还剩 0 次" and p2["low"] is True, p2)

    # 接口缺 budget → 如实显示「暂时读不到」，不清空旧数据假装 0
    page.route("**/api/proactive/audit*", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "items": [], "count": 0, "limit": 50, "offset": 0,
                         "has_more": False, "summary": {"total": 0, "allow": 0, "deny": 0, "shadow": 0, "scenes": []}}, ensure_ascii=False)))
    page.click("#refresh")
    page.wait_for_timeout(500)
    p3 = page.evaluate(BUDGET_JS)
    ck("P4 接口没带 budget → 「— / 暂时读不到今天的额度」，不编 0",
       p3["left"] == "—" and p3["calls"] == "暂时读不到今天的额度" and p3["tokens"] == "" and p3["offHidden"] is True, p3)
    page.unroute("**/api/proactive/audit*")

    page.route("**/api/proactive/audit*", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "items": [], "count": 0, "limit": 50, "offset": 0, "has_more": False,
                         "summary": {"total": 0, "allow": 0, "deny": 0, "shadow": 0, "scenes": []},
                         "budget": {"ok": False, "day": "", "calls": 0, "limit_calls": 0, "remaining_calls": 0,
                                    "tokens": 0, "limit_tokens": 0, "remaining_tokens": 0, "enabled": False}}, ensure_ascii=False)))
    page.click("#refresh")
    page.wait_for_timeout(500)
    p4 = page.evaluate(BUDGET_JS)
    ck("P5 budget.ok=false → 同样如实显示「暂时读不到今天的额度」",
       p4["left"] == "—" and p4["calls"] == "暂时读不到今天的额度", p4)
    page.unroute("**/api/proactive/audit*")

    ck("P6 proactive.html 全程 0 JS 报错", not errs, errs[:3])
    ctx.close()


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    data_dir = TMP / "appdata" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", data_dir.parent / "web")  # DESKPET_DEV=1 时后端读 data_dir.parent/web
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K668_DATA_DIR"] = str(data_dir)
    env["K668_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K668_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K668_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        if not up:
            raise RuntimeError("uvicorn test server did not start")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                shell_checks(browser, base)
                mini_checks(browser, base)
                proactive_checks(browser, base, data_dir / "deskpet.db")
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k668_browser", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed, "total": total,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    OUT.joinpath("k668_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n== {passed}/{total} passed -> {OUT / 'k668_browser.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())