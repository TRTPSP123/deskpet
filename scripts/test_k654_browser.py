# -*- coding: utf-8 -*-
"""K654 真浏览器验收：主动开口回看页 / 纯图片动作包巡游 / 隐藏暂停视频运行态。

运行：python -X utf8 scripts/test_k654_browser.py
输出：eval/autonomy/k654_browser.json + k654_audit_page*.png
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zlib
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k654-pw-"))
RESULTS: list[dict] = []
LOGS_BEFORE: set[str] = set()


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _png_data_url(w: int, h: int, rgb: tuple[int, int, int]) -> str:
    raw = b"".join(b"\x00" + bytes(rgb + (255,)) * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _audit_fixture() -> tuple[list[dict], dict]:
    t0 = 1798005000000
    feats_a = {"presence": "active", "hour": 15, "trigger": "contextual", "importance": 7,
               "memory_recency": 0.8, "confidence": 0.9, "minutes_since_last": 999,
               "today_count": 0, "ignored_streak": 0, "fullscreen": False, "receptive": True,
               "user_stopped": False, "dont_mention": False, "has_concrete_reason": True,
               "scene_prototype": "active_chat", "scene_prototype_label": "正在聊",
               "scene_prototype_why": "对方正在聊或刚给过可接的话头"}
    feats_b = {"presence": "focus", "hour": 15, "trigger": "contextual", "importance": 7,
               "memory_recency": 0.8, "confidence": 0.9, "minutes_since_last": 0.3,
               "today_count": 1, "ignored_streak": 0, "fullscreen": False, "receptive": True,
               "user_stopped": True, "dont_mention": False, "has_concrete_reason": True,
               "scene_prototype": "boundary_quiet", "scene_prototype_label": "用户边界静默",
               "scene_prototype_why": "用户说过别提或已叫停"}
    feats_c = {"presence": "idle", "hour": 10, "trigger": "due_event", "importance": 9,
               "memory_recency": 0.4, "confidence": 0.9, "minutes_since_last": 30,
               "today_count": 2, "ignored_streak": 1, "fullscreen": False, "receptive": False,
               "user_stopped": False, "dont_mention": False, "has_concrete_reason": True,
               "scene_prototype": "due_followup", "scene_prototype_label": "到期/纪念跟进",
               "scene_prototype_why": "到期提醒或纪念日由头"}
    items = [
        {
            "id": "a1", "session_id": "s-demo", "rule_type": "contextual", "created_at": t0 + 3000,
            "allow": True, "reason": "pass", "reasons": [], "human_reasons": [],
            "score": 79.0, "score_parts": {"importance": 28.0, "memory_recency": 24.0, "confidence": 27.0, "total": 79.0},
            "posture_card": "继续聊", "shadow": False, "scene_prototype": "active_chat", "scene_label": "正在聊",
            "scene_why": "对方正在聊或刚给过可接的话头",
            "explanation": '场景：正在聊；<img src=x onerror="window.__xss=1"> 结论：放行；原因：所有闸门通过；分数 79.0；姿态：继续聊',
            "features": feats_a,
        },
        {
            "id": "a2", "session_id": "s-demo", "rule_type": "contextual", "created_at": t0 + 2000,
            "allow": False, "reason": "场域拦截:focus", "reasons": ["场域拦截:focus", "用户叫停/收尾", "冷却中"],
            "human_reasons": ["正在专注，不打扰", "用户叫停过，不主动开口", "距上次主动开口不到 90 秒"],
            "score": 79.0, "score_parts": {"importance": 28.0, "memory_recency": 24.0, "confidence": 27.0, "total": 79.0},
            "posture_card": "安静陪着", "shadow": True, "scene_prototype": "boundary_quiet", "scene_label": "用户边界静默",
            "scene_why": "用户说过别提或已叫停",
            "explanation": "场景：用户边界静默（用户说过别提或已叫停）；结论：沉默；原因：正在专注，不打扰；用户叫停过，不主动开口；距上次主动开口不到 90 秒；分数 79.0；姿态：安静陪着（影子评估，未影响真实发送）",
            "features": feats_b,
        },
        {
            "id": "a3", "session_id": "s-other", "rule_type": "event_due", "created_at": t0 + 1000,
            "allow": False, "reason": "不在到期窗口", "reasons": ["不在到期窗口"], "human_reasons": ["还没到该提醒的时间窗"],
            "score": 87.0, "score_parts": {"importance": 36.0, "memory_recency": 12.0, "confidence": 27.0, "total": 75.0},
            "posture_card": "安静陪着", "shadow": False, "scene_prototype": "due_followup", "scene_label": "到期/纪念跟进",
            "scene_why": "到期提醒或纪念日由头",
            "explanation": "场景：到期/纪念跟进（到期提醒或纪念日由头）；结论：沉默；原因：还没到该提醒的时间窗；分数 87.0；姿态：安静陪着",
            "features": feats_c,
        },
    ]
    summary = {
        "total": 3, "allow": 1, "deny": 2, "shadow": 1, "last_at": t0 + 3000,
        "scenes": [
            {"id": "active_chat", "label": "正在聊", "count": 1},
            {"id": "boundary_quiet", "label": "用户边界静默", "count": 1},
            {"id": "due_followup", "label": "到期/纪念跟进", "count": 1},
        ],
    }
    return items, summary


def _audit_page_checks(browser, base: str) -> dict:
    items, summary = _audit_fixture()
    state = {"mode": "normal"}
    requests: list[str] = []
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page_errors: list[str] = []
    page.on("pageerror", lambda e: page_errors.append(str(e)))

    def handler(route):
        requests.append(route.request.url)
        if state["mode"] == "error":
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "items": [], "count": 0, "error": "db down",
                                           "summary": {"total": 0, "allow": 0, "deny": 0, "shadow": 0, "scenes": []}}))
        elif state["mode"] == "empty":
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "items": [], "count": 0, "limit": 50,
                                           "summary": {"total": 0, "allow": 0, "deny": 0, "shadow": 0, "scenes": [], "last_at": 0},
                                           "summary_scope": "items"}))
        else:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "items": items, "count": len(items), "limit": 200,
                                           "summary": summary, "summary_scope": "items"}, ensure_ascii=False))

    page.route(re.compile(r".*/api/proactive/audit.*"), handler)
    page.goto(base + "/proactive.html?limit=999&session_id=demo-session", wait_until="domcontentloaded")
    page.wait_for_selector(".entry")
    ck("审计页正常渲染 3 条", page.locator(".entry").count() == 3)
    ck("审计页请求参数夹紧/传会话", bool(requests) and "limit=200" in requests[0] and "session_id=demo-session" in requests[0], requests[:1])
    ck("审计页显示会话限定提示", page.locator("#scopeNote").is_visible())
    stats = {k: page.locator("#" + k).inner_text() for k in ("stTotal", "stAllow", "stDeny", "stShadow")}
    ck("审计页统计数字正确", stats == {"stTotal": "3", "stAllow": "1", "stDeny": "2", "stShadow": "1"}, stats)
    chips = page.locator("#scenes .chip").all_inner_texts()
    ck("审计页场景分布 chips", len(chips) == 3 and any("正在聊" in c for c in chips) and any("用户边界静默" in c for c in chips), chips)
    ck("审计页三因子拆解卡片", page.locator(".part").count() == 9
       and page.locator(".entry").first.locator(".pv").all_inner_texts() == ["+28.0", "+24.0", "+27.0"],
       page.locator(".entry").first.locator(".pv").all_inner_texts())
    ck("审计页分值差异提示", "略有差异" in page.locator(".entry").nth(2).locator(".partnote").inner_text(),
       page.locator(".entry").nth(2).locator(".partnote").inner_text())
    first = page.locator(".entry").first
    first.locator("details summary").click()
    ck("审计页展开细节", first.locator("details").get_attribute("open") is not None
       and first.locator(".featgrid div").count() >= 8 and "importance" in first.locator("pre").inner_text())
    ck("审计页放行/影子标记", "放行" in first.locator(".badge").first.inner_text()
       and "影子评估" in page.locator(".entry").nth(1).inner_text())
    ck("审计页拦截原因人话化", "正在专注，不打扰" in page.locator(".entry").nth(1).inner_text())
    ck("审计页 XSS 按纯文本显示", page.evaluate("typeof window.__xss === 'undefined'")
       and page.locator(".entry img").count() == 0
       and "<img" in first.locator(".explain").inner_text(), first.locator(".explain").inner_text()[:120])
    page.screenshot(path=str(OUT / "k654_audit_page.png"), full_page=True)

    # 刷新触发重新请求
    n_before = len(requests)
    page.locator("#refresh").click()
    page.wait_for_function("(n) => true", arg=n_before)
    page.wait_for_timeout(250)
    ck("审计页刷新重新拉取", len(requests) > n_before, len(requests))

    # 错误态 + 重试恢复
    state["mode"] = "error"
    page.locator("#refresh").click()
    page.wait_for_selector("#err:not([hidden])")
    ck("审计页错误横幅", "db down" in page.locator("#errText").inner_text()
       and page.locator("#errText").is_visible() and page.locator("#stTotal").inner_text() == "0")
    ck("审计页错误空态", "暂时读不到审计记录" in page.locator("#list").inner_text())
    state["mode"] = "normal"
    page.locator("#retry").click()
    page.wait_for_selector(".entry")
    page.wait_for_function("document.querySelector('#err').hidden === true")
    ck("审计页重试恢复", page.locator(".entry").count() == 3 and page.locator("#err").is_hidden())

    # 空态
    state["mode"] = "empty"
    page.locator("#refresh").click()
    page.wait_for_function("document.querySelectorAll('.entry').length === 0")
    ck("审计页空状态", "还没有主动开口审计记录" in page.locator("#list").inner_text()
       and page.locator("#sceneBox").is_hidden() and page.locator("#stTotal").inner_text() == "0")
    ck("审计页无脚本错误", page_errors == [], page_errors)
    ctx.close()

    # 移动端不横向溢出
    ctx_m = browser.new_context(viewport={"width": 390, "height": 844})
    page_m = ctx_m.new_page()
    page_m.route(re.compile(r".*/api/proactive/audit.*"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "items": items, "count": len(items), "limit": 50,
                         "summary": summary, "summary_scope": "items"}, ensure_ascii=False)))
    page_m.goto(base + "/proactive.html", wait_until="domcontentloaded")
    page_m.wait_for_selector(".entry")
    overflow = page_m.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    ck("审计页移动端无横向溢出", overflow <= 1, overflow)
    page_m.screenshot(path=str(OUT / "k654_audit_page_mobile.png"), full_page=True)
    ctx_m.close()
    return {"pageerrors": page_errors, "screenshot": "k654_audit_page.png"}


def _image_pack() -> dict:
    u1 = _png_data_url(64, 64, (124, 92, 255))
    u2 = _png_data_url(64, 64, (72, 190, 140))
    u3 = _png_data_url(64, 64, (245, 160, 70))
    return {
        "ok": True,
        "active": {
            "id": "k654_imgpack", "name": "纯图片测试包", "active": True,
            "state_urls": {"idle": u1, "happy": u2, "think": u3, "chat": u2, "sleep": u3},
            "animation_items": [
                {"id": "walk", "name": "walk 走", "category": "moves", "url": u1, "type": "image"},
                {"id": "jump", "name": "jump 跳", "category": "moves", "url": u2, "type": "image"},
                {"id": "look", "name": "look 张望", "category": "daily", "url": u3, "type": "image"},
                {"id": "idle", "name": "idle 待机", "category": "daily", "url": u1, "type": "image"},
            ],
        },
        "system": {"id": "system", "name": "小桌（系统形象）", "cover": "", "note": ""},
    }


def _pure_image_roam_checks(browser, base: str) -> dict:
    pack = _image_pack()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.route(re.compile(r".*/api/petpack$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(pack, ensure_ascii=False)))
    page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
    page.wait_for_function("window.__petActionState && window.__petActionState().animCount === 4", timeout=15000)
    page.evaluate("() => window.__petTest.playState('idle', true)")
    page.wait_for_function("(() => { const i = document.querySelector('#frames img'); if (!i || !i.complete || !i.naturalWidth) return false; const r = document.querySelector('#frames').getBoundingClientRect(); return r.width > 0 && r.height > 0; })()", timeout=8000)
    page.wait_for_timeout(300)
    pre = page.evaluate("() => ({state: window.__petActionState(), err: window.__packErr || '', img: !!document.querySelector('#frames img')})")
    ck("纯图片包加载成功", pre["state"]["animCount"] == 4 and pre["img"] and not pre["err"], pre)
    res = page.evaluate("""async () => {
      const box = document.getElementById('frames');
      const t0 = performance.now();
      const samples = [], events = [];
      let prev = {moving:false, index:-1};
      const ok = window.__petTest.startRoam();
      const startedAt = Math.round(performance.now() - t0);
      return await new Promise(resolve => {
        const iv = setInterval(() => {
          const st = window.__petActionState();
          const r = box.getBoundingClientRect();
          const s = {t: Math.round(performance.now() - t0), moving: st.roamMoving, index: st.roamIndex,
            left: Math.round(r.left), top: Math.round(r.top), right: Math.round(r.right), bottom: Math.round(r.bottom),
            w: Math.round(r.width), h: Math.round(r.height),
            imgs: document.querySelectorAll('#petRoamLayer #frames img').length,
            vids: document.querySelectorAll('#petRoamLayer #frames video').length};
          samples.push(s);
          if (st.roamMoving && !prev.moving) events.push({t: s.t, kind: 'moving_start', index: st.roamIndex, left: s.left, top: s.top});
          if (st.roamIndex !== prev.index) events.push({t: s.t, kind: 'step', index: st.roamIndex});
          prev = {moving: st.roamMoving, index: st.roamIndex};
          if (performance.now() - t0 >= 8000) {
            clearInterval(iv);
            resolve({ok, startedAt, samples, events, final: window.__petActionState()});
          }
        }, 100);
      });
    }""")
    samples = res["samples"]
    in_bounds = [s for s in samples if s["left"] >= 0 and s["top"] >= 0 and s["right"] <= 1280 and s["bottom"] <= 900]
    moving = [e for e in res["events"] if e["kind"] == "moving_start"]
    steps = [e for e in res["events"] if e["kind"] == "step"]
    ck("纯图片包可启动巡游", res["ok"] is True and res["startedAt"] < 200, res)
    ck("纯图片巡游 8 秒采样", len(samples) >= 60, len(samples))
    ck("纯图片巡游全程在窗口内", len(in_bounds) == len(samples) and all(s["w"] > 0 and s["h"] > 0 for s in samples),
       {"sample": len(samples), "bad": [s for s in samples if s not in in_bounds][:3]})
    ck("纯图片位移已发生且不空等视频探测", len(moving) >= 1 and moving[0]["t"] <= 1500, moving[:4])
    ck("纯图片巡游推进到后续落点", any(s["index"] >= 1 for s in steps), steps[:6])
    ck("纯图片巡游 DOM 无 video", any(s["imgs"] > 0 and s["vids"] == 0 for s in samples),
       {"imgMax": max(s["imgs"] for s in samples), "vidMax": max(s["vids"] for s in samples)})
    ck("纯图片巡游无页面错误", errs == [], errs)
    ctx.close()
    return {"samples": len(samples), "events": res["events"], "range": {
        "minLeft": min(s["left"] for s in samples), "maxRight": max(s["right"] for s in samples),
        "minTop": min(s["top"] for s in samples), "maxBottom": max(s["bottom"] for s in samples)},
        "pageerrors": errs}


def _hidden_power_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
    page.wait_for_function("window.__petActionState && window.__petActionState().animCount >= 1", timeout=15000)
    page.evaluate("() => window.__petTest.playState('idle', true)")
    page.wait_for_selector("#frames video", state="attached", timeout=10000)
    page.wait_for_function("(() => { const v = document.querySelector('#frames video'); return v && !v.paused && v.readyState >= 2; })()", timeout=12000)
    before = page.evaluate("() => { const v = document.querySelector('#frames video'); return {paused: v.paused, readyState: v.readyState, state: window.__petActionState(), power: window.__petPower}; }")
    ck("隐藏前主壳视频在播", before["paused"] is False and before["readyState"] >= 2, before)

    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(350)
    hid = page.evaluate("""() => {
      const vs = Array.from(document.querySelectorAll('video'));
      return {n: vs.length, allPaused: vs.every(v => v.paused), marked: vs.filter(v => v.dataset.petPowerPaused === '1').length,
        power: Object.assign({}, window.__petPower)};
    }""")
    ck("隐藏后所有视频暂停并标记", hid["n"] >= 1 and hid["allPaused"] and hid["marked"] >= 1 and hid["power"]["hidden"] is True
       and hid["power"]["hiddenPaused"] >= 1, hid)

    # 隐藏期间强制重建待机视频：新视频也不得偷偷起播
    page.evaluate("() => window.__petTest.playState('idle', true)")
    page.wait_for_timeout(600)
    newv = page.evaluate("""() => {
      const vs = Array.from(document.querySelectorAll('video'));
      const v = document.querySelector('#frames video');
      return {n: vs.length, allPaused: vs.every(v => v.paused), marked: vs.filter(v => v.dataset.petPowerPaused === '1').length,
        newPaused: v ? v.paused : null, newAutoplay: v ? v.autoplay : null,
        power: Object.assign({}, window.__petPower)};
    }""")
    ck("隐藏期间新建视频被延迟播放", newv["n"] >= 1 and newv["allPaused"] and newv["marked"] >= 1
       and newv["newPaused"] is True and newv["newAutoplay"] is False and newv["power"]["deferredPlays"] >= 1, newv)

    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(900)
    vis = page.evaluate("""() => {
      const vs = Array.from(document.querySelectorAll('video'));
      return {n: vs.length, playing: vs.filter(v => !v.paused).length, marked: vs.filter(v => v.dataset.petPowerPaused === '1').length,
        power: Object.assign({}, window.__petPower)};
    }""")
    ck("恢复可见后视频续播并清标记", vis["n"] >= 1 and vis["playing"] >= 1 and vis["marked"] == 0
       and vis["power"]["hidden"] is False and vis["power"]["hiddenPaused"] == 0, vis)
    ck("隐藏暂停全程无页面错误", errs == [], errs)
    ctx.close()
    return {"before": before, "hidden": hid, "newWhileHidden": newv, "visible": vis, "pageerrors": errs}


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
    env["K654_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K654_PORT"] = str(port)
    # 开发态外部前端目录 = data_dir.parent / web；把当前 web 复制到临时目录，
    # 这样既走最新明文页面，又不碰真实数据目录。
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    # 开发态 config 默认指向项目 data/；这里在导入 app.main 之前把库切到临时目录，
    # 避免浏览器验收读写真实桌宠数据。
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K654_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K654_PORT"]), log_level="warning")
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
        with urllib.request.urlopen(base + "/api/proactive/audit?limit=5", timeout=3) as r:
            live = json.loads(r.read().decode("utf-8"))
        ck("真实服务审计 API 返回结构", live.get("ok") is True and live.get("count") == 0
           and isinstance(live.get("items"), list) and live.get("summary", {}).get("total") == 0
           and live.get("summary_scope") == "items", live)
        with urllib.request.urlopen(base + "/health.html", timeout=3) as r:
            hhtml = r.read().decode("utf-8")
        ck("真实服务体检页带入口", 'href="/proactive.html"' in hhtml and "主动开口回看" in hhtml)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                        args=["--disable-gpu", "--autoplay-policy=no-user-gesture-required",
                                              "--no-first-run", "--no-default-browser-check"])
            try:
                ev["auditPage"] = _audit_page_checks(browser, base)
                ev["imageRoam"] = _pure_image_roam_checks(browser, base)
                ev["hiddenPower"] = _hidden_power_checks(browser, base)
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
        # 只清理本次测试期间新产生的崩溃日志，不动历史文件
        if logs_dir.exists():
            for pth in logs_dir.glob("crash-*.txt"):
                if pth.name not in LOGS_BEFORE:
                    try:
                        pth.unlink()
                    except Exception:
                        pass

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = OUT / "k654_browser.json"
    out_path.write_text(json.dumps({
        "feature": "K654 browser: proactive audit panel / pure-image roam / hidden video pause",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS, "evidence": ev,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK654 browser: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()