# -*- coding: utf-8 -*-
"""K657 真浏览器验收：专注舱独立页 / 主窗入口与状态条 / 迷你窗菜单入口 / 错误重试 / 390px 移动端。

运行：python -X utf8 scripts/test_k657_browser.py
输出：eval/autonomy/k657_browser.json + k657_focus_desktop.png / k657_focus_mobile.png /
      k657_shell_focus.png / k657_shell_strip.png / k657_mini_focus_menu.png
"""
from __future__ import annotations

import json
import os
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k657-pw-"))
DB_PATH = TMP / "appdata" / "data" / "deskpet.db"
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


HOOK_SCRIPT = """
try { localStorage.setItem("deskpet.tour.v1", "1"); } catch (e) {}
window.__k657hooks = { openFocus: [], openCare: [] };
window.__k657calls = [];
window.deskpetWin = {
  onOpenFocus: function (cb) { window.__k657hooks.openFocus.push(cb); },
  onOpenCare: function (cb) { window.__k657hooks.openCare.push(cb); },
  openFocus: function () { window.__k657calls.push("openFocus"); },
  openCare: function () { window.__k657calls.push("openCare"); },
  openRoom: function () { window.__k657calls.push("openRoom"); },
  miniOpenRoom: function () { window.__k657calls.push("miniOpenRoom"); }
};
"""


def _get_json(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def _post_json(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def _db_update(sql: str, params=()) -> None:
    conn = sqlite3.connect(str(DB_PATH), timeout=6)
    try:
        conn.execute("PRAGMA busy_timeout=6000")
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _settle_now() -> None:
    _db_update("UPDATE focus_timer_state SET ends_at = ? WHERE id = 1", (int(time.time() * 1000) - 1200,))


def focus_desktop_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/focus.html", wait_until="domcontentloaded")
    page.wait_for_function("document.getElementById('clock').textContent === '25:00' && document.getElementById('goalState').textContent === '完成 0%'")
    ck("专注舱首屏渲染：时钟/阶段/预设/循环点",
       page.locator("#phaseBadge").inner_text() == "专注"
       and page.locator("#cycleDots .cdot").count() == 4
       and page.locator("#cycleText").inner_text() == "本轮循环 0/4"
       and page.locator("#presetRow .chip").count() == 4
       and page.locator("#presetRow .chip.on").get_attribute("data-min") == "25"
       and page.locator("#startMain").inner_text() == "开始专注 25 分钟"
       and page.locator("#setupPanel").is_visible()
       and page.locator("#activePanel").is_hidden(),
       {"clock": page.locator("#clock").inner_text(), "start": page.locator("#startMain").inner_text()})
    ck("专注舱首屏统计空态与窄条",
       page.locator("#goalText").inner_text() == "今天已专注 0 / 100 分钟"
       and page.locator("#goalState").inner_text() == "完成 0%"
       and page.locator("#weekBars .wb").count() == 7
       and page.locator("#weekSummary").inner_text() == "这 7 天还没有记录，今天开一轮就有了。"
       and page.locator("#recentEmpty").is_visible()
       and page.locator("#recentList .rrow").count() == 0
       and page.locator("#notesCount").inner_text() == "0 张待看"
       and page.locator("#notesHint").inner_text().startswith("还没有小纸条"),
       {"goalState": page.locator("#goalState").inner_text(),
        "goal": page.locator("#goalText").inner_text(), "week": page.locator("#weekSummary").inner_text(),
        "bars": page.locator("#weekBars .wb").count(), "recentEmptyVis": page.locator("#recentEmpty").is_visible(),
        "recentRows": page.locator("#recentList .rrow").count(), "notesCount": page.locator("#notesCount").inner_text(),
        "hint": page.locator("#notesHint").inner_text()})
    ck("专注舱默认勾选 1 分钟呼吸且时长可调", page.locator("#breathOn").is_checked())
    # 预设 → 自定义
    page.locator('#presetRow .chip[data-min="45"]').click()
    ck("点 45 分钟预设：自定义框与按钮同步", page.locator("#customMin").input_value() == "45"
       and page.locator("#startMain").inner_text() == "开始专注 45 分钟"
       and page.locator('#presetRow .chip.on').get_attribute("data-min") == "45")
    page.locator("#customMin").fill("30")
    ck("输入 30 分钟：按钮文案更新且无预设高亮",
       page.locator("#startMain").inner_text() == "开始专注 30 分钟"
       and page.locator("#presetRow .chip.on").count() == 0,
       page.locator("#startMain").inner_text())
    page.locator("#taskInput").fill("写周报")
    # 呼吸引导：取消不开始
    page.locator("#startMain").click()
    page.wait_for_selector("#breathOverlay:not([hidden])")
    ck("开始前弹出 1 分钟呼吸引导", page.locator("#breathLeft").inner_text().startswith("还剩")
       and "吸气" in page.locator("#breathText").inner_text()
       and page.locator("#breathCircle").get_attribute("class").find("inhale") >= 0,
       {"left": page.locator("#breathLeft").inner_text(), "txt": page.locator("#breathText").inner_text()})
    page.locator("#breathCancel").click()
    page.wait_for_selector("#breathOverlay", state="hidden")
    st0 = _get_json(base, "/api/focus/timer")["state"]
    ck("呼吸引导点先不开始：不创建计时", st0["status"] == "idle", st0["status"])
    # 跳过呼吸开始专注
    page.locator("#startMain").click()
    page.wait_for_selector("#breathOverlay:not([hidden])")
    page.locator("#breathSkip").click()
    page.wait_for_selector("#activePanel:not([hidden])")
    page.wait_for_function("document.getElementById('stateTitle').textContent.indexOf('专注中') >= 0")
    api = _get_json(base, "/api/focus/timer")
    ck("跳过呼吸后进入专注中：30 分钟 + 任务写入后端",
       api["state"]["status"] == "running" and api["state"]["phase"] == "focus"
       and api["state"]["planned_sec"] == 1800 and api["state"]["task"] == "写周报"
       and "写周报" in page.locator("#taskShow").inner_text()
       and page.locator("#pauseBtn").inner_text() == "暂停"
       and page.locator("#endBtn").inner_text() == "提前收尾"
       and page.locator("#setupPanel").is_hidden(),
       {"planned": api["state"]["planned_sec"], "task": api["state"]["task"], "title": page.locator("#stateTitle").inner_text()})
    # 专注中写小纸条
    ck("专注中显示小纸条输入并隐藏列表", page.locator("#noteRow").is_visible()
       and page.locator("#notesList").is_hidden() and page.locator("#breakTips").is_hidden())
    page.locator("#noteInput").fill("回邮件，买咖啡豆")
    page.locator("#noteAddBtn").click()
    page.wait_for_function("document.getElementById('notesCount').textContent === '1 张待看'")
    ck("小纸条保存后清空输入并只显示已攒数量",
       page.locator("#noteInput").input_value() == ""
       and "已经攒了 1 张" in page.locator("#notesHint").inner_text(),
       page.locator("#notesHint").inner_text())
    page.screenshot(path=str(OUT / "k657_focus_desktop.png"), full_page=False)
    # 暂停 / 继续
    page.locator("#pauseBtn").click()
    page.wait_for_function("document.getElementById('pauseBtn').textContent === '继续'")
    paused_clock = page.locator("#clock").inner_text()
    time.sleep(1.3)
    api_p = _get_json(base, "/api/focus/timer")
    ck("暂停后时钟冻结、状态为 paused",
       page.locator("#clock").inner_text() == paused_clock
       and "已暂停" in page.locator("#stateTitle").inner_text()
       and api_p["state"]["status"] == "paused",
       {"clock": paused_clock, "api": api_p["state"]["status"]})
    page.locator("#pauseBtn").click()
    page.wait_for_function("document.getElementById('pauseBtn').textContent === '暂停'")
    c1 = page.locator("#clock").inner_text()
    time.sleep(1.4)
    c2 = page.locator("#clock").inner_text()
    ck("继续后时钟恢复走动", c2 != c1 and "专注中" in page.locator("#stateTitle").inner_text(), {"c1": c1, "c2": c2})
    # 到点结算：直接改库让本轮到点，页面轮询自动弹出庆祝
    _settle_now()
    page.wait_for_selector("#celebrate:not([hidden])", timeout=6000)
    cel = {
        "title": page.locator("#celTitle").inner_text(), "msg": page.locator("#celMsg").inner_text(),
        "reward": page.locator("#celReward").inner_text(), "notes": page.locator("#celNotes").inner_text(),
        "reflect": page.locator("#celReflect").is_visible(),
    }
    ck("到点自动弹出庆祝：30 分钟奖励 + 成就 + 小纸条 + 心得",
       cel["title"] == "这一轮专注完了" and "记了 30 分钟" in cel["msg"]
       and "+20 金币" in cel["reward"] and "+33 经验" in cel["reward"] and "安静陪你" in cel["reward"]
       and "1 张小纸条" in cel["notes"] and cel["reflect"] is True, cel)
    # 庆祝里写一句心得
    page.locator("#reflectInput").fill("这轮挺顺，没被消息打断。")
    page.locator("#reflectSave").click()
    page.wait_for_function("document.getElementById('reflectSave').textContent === '存好了'")
    api_n = _get_json(base, "/api/focus/timer")
    ck("庆祝里保存心得：后端最近记录带 note",
       api_n["recent"][0]["note"] == "这轮挺顺，没被消息打断。"
       and api_n["recent"][0]["minutes"] == 30 and api_n["recent"][0]["coins"] == 20,
       api_n["recent"][0])
    page.locator("#celebrateClose").click()
    page.wait_for_selector("#celebrate", state="hidden")
    # 自动切到短休息空闲
    page.wait_for_function("document.getElementById('phaseBadge').textContent === '短休息'")
    ck("专注结束自动切到短休息：可直接休息或直接再开专注",
       page.locator("#startMain").inner_text() == "开始短休息 5 分钟"
       and page.locator("#startFocusNow").is_visible()
       and page.locator("#breakTips").is_visible()
       and page.locator("#notesList .noterow").count() == 1,
       {"start": page.locator("#startMain").inner_text(), "notes": page.locator("#notesList .noterow").count()})
    ck("今日目标/周统计/近期记录即时更新",
       page.locator("#goalText").inner_text() == "今天已专注 30 / 100 分钟"
       and page.locator("#goalState").inner_text() == "完成 30%"
       and page.locator("#allSessions").inner_text() == "1" and page.locator("#allMinutes").inner_text() == "30"
       and page.locator("#weekBars .wb.today").count() == 1
       and page.locator("#weekBars .wb.today .wb-val").inner_text() == "30"
       and "共 30 分钟" in page.locator("#weekSummary").inner_text()
       and page.locator("#recentList .rrow").count() == 1
       and "写周报" in page.locator("#recentList .rrow .rtitle").inner_text()
       and "记 30 分钟" in page.locator("#recentList .rrow .rmeta").inner_text()
       and "心得：这轮挺顺" in page.locator("#recentList .rrow .rnote").inner_text(),
       {"goal": page.locator("#goalText").inner_text(), "week": page.locator("#weekSummary").inner_text(),
        "recent": page.locator("#recentList .rrow").inner_text()[:160]})
    # 休息时翻小纸条
    nrow = page.locator("#notesList .noterow").first
    ck("休息时展示小纸条内容与所属任务", "回邮件，买咖啡豆" in nrow.inner_text()
       and "专注：写周报" in nrow.inner_text(), nrow.inner_text())
    nrow.locator("button").click()
    page.wait_for_function("document.getElementById('notesCount').textContent === '0 张待看'")
    ck("点看过了：小纸条清零并提示", page.locator("#notesList .noterow").count() == 0
       and "手头没有小纸条" in page.locator("#notesHint").inner_text(),
       page.locator("#notesHint").inner_text())
    # 开始短休息并提前跳过
    page.locator("#startMain").click()
    page.wait_for_function("document.getElementById('phaseBadge').textContent === '短休息' && document.getElementById('activePanel').hidden === false")
    ck("开始短休息：按钮变跳过休息、喝水提醒可见",
       page.locator("#endBtn").inner_text() == "跳过休息"
       and page.locator("#breakTips").is_visible() and page.locator("#noteRow").is_hidden(),
       page.locator("#endBtn").inner_text())
    page.locator("#endBtn").click()
    page.wait_for_selector("#celebrate:not([hidden])")
    brk = {"title": page.locator("#celTitle").inner_text(), "msg": page.locator("#celMsg").inner_text(),
           "rw_hidden": page.locator("#celReward").is_hidden(), "rf_hidden": page.locator("#celReflect").is_hidden()}
    ck("跳过休息：弹出休息先到这儿且不发奖励/心得框", brk["title"] == "休息先到这儿"
       and brk["rw_hidden"] and brk["rf_hidden"] and brk["msg"] != "", brk)
    page.locator("#celebrateClose").click()
    page.wait_for_selector("#celebrate", state="hidden")
    # 提前收尾：不满 5 分钟不记时长
    page.locator("#breathOn").uncheck()
    page.locator("#customMin").fill("25")
    page.locator("#taskInput").fill("快速看一眼")
    page.locator("#startMain").click()
    page.wait_for_function("document.getElementById('stateTitle').textContent.indexOf('专注中') >= 0")
    page.locator("#endBtn").click()
    page.wait_for_selector("#celebrate:not([hidden])")
    e1 = {"title": page.locator("#celTitle").inner_text(), "msg": page.locator("#celMsg").inner_text(),
          "rw_hidden": page.locator("#celReward").is_hidden(), "rf": page.locator("#celReflect").is_visible()}
    ck("提前收尾不满 5 分钟：不记时长不扣东西、仍可写心得",
       e1["title"] == "提前收尾，也记下了" and "不到 5 分钟" in e1["msg"] and e1["rw_hidden"] and e1["rf"], e1)
    page.locator("#celebrateClose").click()
    page.wait_for_selector("#celebrate", state="hidden")
    # 提前收尾：满 10 分钟按一半折算 5 分钟 + 奖励
    page.locator("#taskInput").fill("写方案")
    page.locator("#startMain").click()
    page.wait_for_function("document.getElementById('stateTitle').textContent.indexOf('专注中') >= 0")
    now_ms = int(time.time() * 1000)
    _db_update("UPDATE focus_timer_state SET started_at = ?, run_started_at = ?, remaining_sec = 1500, ends_at = ? WHERE id = 1",
               (now_ms - 600000, now_ms - 600000, now_ms + 900000))
    page.wait_for_function("document.getElementById('clock').textContent.indexOf('15:') === 0 || document.getElementById('clock').textContent.indexOf('14:5') === 0", timeout=5000)
    page.locator("#endBtn").click()
    page.wait_for_selector("#celebrate:not([hidden])")
    e2 = {"msg": page.locator("#celMsg").inner_text(), "reward": page.locator("#celReward").inner_text()}
    ck("提前收尾满 10 分钟：按一半折算 5 分钟并发奖励",
       "按一半折算记了 5 分钟" in e2["msg"] and "+10 金币" in e2["reward"] and "+18 经验" in e2["reward"], e2)
    page.locator("#celebrateClose").click()
    page.wait_for_selector("#celebrate", state="hidden")
    page.wait_for_function("document.getElementById('recentList').querySelectorAll('.rrow').length >= 3")
    rec0 = page.locator("#recentList .rrow").first.inner_text()
    ck("近期记录出现提前收尾行（折算分钟 + 状态）",
       "写方案" in rec0 and "记 5 分钟" in rec0 and "提前收尾" in rec0, rec0[:180])
    # 补心得按钮
    page.locator("#recentList .rrow .rbtn").first.click()
    page.wait_for_selector("#recentNoteBox:not([hidden])")
    page.locator("#recentNoteInput").fill("下次先列提纲。")
    page.locator("#recentNoteSave").click()
    page.wait_for_selector("#recentNoteBox", state="hidden")
    page.wait_for_function("document.getElementById('recentList').querySelector('.rrow .rnote') !== null")
    ck("近期记录可补心得并显示", "心得：下次先列提纲。" in page.locator("#recentList .rrow .rnote").first.inner_text(),
       page.locator("#recentList .rrow").first.inner_text()[:200])
    # 设置保存
    page.locator("#prefsBox summary").click()
    page.locator("#prefsFocus").fill("40")
    page.locator("#prefsShort").fill("7")
    page.locator("#prefsLong").fill("20")
    page.locator("#prefsEvery").fill("3")
    page.locator("#prefsGoal").fill("50")
    page.locator("#prefsAuto").check()
    page.locator("#prefsSave").click()
    page.wait_for_function("document.getElementById('prefsMsg').textContent === '已保存'")
    page.wait_for_function("document.getElementById('goalText').textContent.indexOf('/ 50') >= 0")
    api_pr = _get_json(base, "/api/focus/timer")
    ck("设置保存：后端偏好写入并即时影响目标/时长/循环点",
       api_pr["prefs"]["focus_min"] == 40 and api_pr["prefs"]["short_break_min"] == 7
       and api_pr["prefs"]["long_break_min"] == 20 and api_pr["prefs"]["long_break_every"] == 3
       and api_pr["prefs"]["daily_goal_min"] == 50 and bool(api_pr["prefs"]["auto_next"]) is True
       and page.locator("#cycleDots .cdot").count() == 3
       and page.locator("#weekGoal").inner_text() == "每日目标 50 分钟"
       and page.locator("#goalText").inner_text().endswith("/ 50 分钟")
       and page.locator("#startMain").inner_text() == "开始专注 40 分钟",
       {"prefs": api_pr["prefs"], "start": page.locator("#startMain").inner_text(),
        "dots": page.locator("#cycleDots .cdot").count(), "weekGoal": page.locator("#weekGoal").inner_text(),
        "goalText": page.locator("#goalText").inner_text()})
    ck("专注舱桌面端无脚本错误", errs == [], errs[:5])
    ctx.close()
    return {"desktop_errors": errs[:5]}


def focus_error_retry_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    state = {"n": 0}

    def handler(route):
        state["n"] += 1
        if state["n"] == 1:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "error": "db busy"}, ensure_ascii=False))
        else:
            route.continue_()

    page.route("**/api/focus/timer", handler)
    page.goto(base + "/focus.html", wait_until="domcontentloaded")
    page.wait_for_selector("#err.on", timeout=5000)
    ck("专注舱读取失败显示错误条与重试按钮",
       "db busy" in page.locator("#errText").inner_text() and page.locator("#retryBtn").is_visible(),
       page.locator("#errText").inner_text())
    page.locator("#retryBtn").click()
    page.wait_for_function("document.getElementById('clock').textContent === '40:00'", timeout=6000)
    ck("点重试后恢复渲染且错误条消失", page.locator("#err").get_attribute("class").find("on") < 0
       and page.locator("#stateTitle").is_visible(), page.locator("#stateTitle").inner_text())
    ck("专注舱错误重试路径无脚本错误", errs == [], errs[:4])
    ctx.close()
    return {"requests": state["n"], "errors": errs[:4]}


def focus_mobile_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/focus.html", wait_until="domcontentloaded")
    page.wait_for_function("document.getElementById('clock').textContent !== ''")
    ov = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    cols = page.evaluate("getComputedStyle(document.querySelector('.timer-card')).gridTemplateColumns.split(' ').length")
    ck("390px 专注舱不横向溢出且主卡单列", ov <= 1 and cols == 1, {"overflow": ov, "cols": cols})
    ck("390px 专注舱预设/周柱/小纸条入口完整",
       page.locator("#presetRow .chip").count() == 4 and page.locator("#weekBars .wb").count() == 7
       and page.locator("#noteRow").count() == 1)
    page.screenshot(path=str(OUT / "k657_focus_mobile.png"), full_page=False)
    ck("专注舱移动端无脚本错误", errs == [], errs[:4])
    ctx.close()
    return {"overflow": ov, "errors": errs[:4]}


def shell_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_init_script(HOOK_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_selector("#navPomo", timeout=20000)
    # 首次运行的引导弹窗会挡住点击，先关掉（与真实用户点「知道了」一致）
    try:
        if page.locator("#tourModal").is_visible():
            page.locator("#tourClose").evaluate("e => e.click()")
            page.wait_for_selector("#tourModal", state="hidden", timeout=3000)
    except Exception:
        pass
    ck("主窗侧栏出现专注舱导航按钮",
       page.locator("#navPomo").is_visible() and page.locator("#navPomo").get_attribute("aria-label") == "专注舱",
       page.locator("#navPomo").get_attribute("title"))
    page.locator("#navPomo").click()
    page.wait_for_selector("#pomoPanel:not([hidden])")
    page.wait_for_function("document.getElementById('pomoFrame').src.indexOf('/focus.html?embed=1') >= 0")
    frame = page.frame_locator("#pomoFrame")
    frame.locator("#clock").wait_for(timeout=15000)
    ck("点击导航打开内嵌专注舱并加载独立页",
       frame.locator("#stateTitle").inner_text() != ""
       and frame.locator("#closeBtn").is_visible()
       and page.locator("#navPomo").get_attribute("aria-expanded") == "true",
       frame.locator("#stateTitle").inner_text())
    page.screenshot(path=str(OUT / "k657_shell_focus.png"), full_page=False)
    # 内嵌页关闭消息
    frame.locator("#closeBtn").click()
    page.wait_for_selector("#pomoPanel", state="hidden")
    ck("内嵌专注舱关闭按钮能关面板并清空 iframe",
       page.locator("#navPomo").get_attribute("aria-expanded") == "false"
       and "about:blank" in page.locator("#pomoFrame").get_attribute("src"),
       page.locator("#pomoFrame").get_attribute("src"))
    # 与养成面板互斥 + 旧专注面板入口
    page.locator("#navCare").click()
    page.wait_for_selector("#carePanel:not([hidden])")
    page.locator("#navPomo").evaluate("e => e.click()")
    page.wait_for_selector("#pomoPanel:not([hidden])")
    ck("打开专注舱时自动收起养成面板", page.locator("#carePanel").is_hidden()
       and page.locator("#navCare").get_attribute("aria-expanded") == "false")
    page.locator("#pomoClose").click()
    page.wait_for_selector("#pomoPanel", state="hidden")
    page.locator("#navFocus").click()
    page.wait_for_selector("#focusPanel:not([hidden])")
    page.locator("#fpOpenPomo").click()
    page.wait_for_selector("#pomoPanel:not([hidden])")
    ck("旧专注面板里的入口能切到专注舱", page.locator("#focusPanel").is_hidden())
    page.locator("#pomoClose").click()
    page.wait_for_selector("#pomoPanel", state="hidden")
    # Electron onOpenFocus 回调
    page.evaluate("window.__k657hooks.openFocus[0]()")
    page.wait_for_selector("#pomoPanel:not([hidden])")
    ck("Electron openFocus 回调能打开专注舱面板",
       page.locator("#navPomo").get_attribute("aria-expanded") == "true"
       and page.evaluate("window.__k657hooks.openFocus.length") >= 1)
    page.locator("#pomoClose").click()
    page.wait_for_selector("#pomoPanel", state="hidden")
    # 运行中：底部状态条
    st = _post_json(base, "/api/focus/timer/start", {"phase": "focus", "minutes": 1, "task": "主窗专注测试"})
    ck("测试前置：通过接口开始 1 分钟专注", st.get("ok") is True and st["state"]["status"] == "running", st.get("message"))
    page.wait_for_selector("#pomoStrip:not([hidden])", timeout=7000)
    strip = {
        "phase": page.locator("#pomoStripPhase").inner_text(),
        "clock": page.locator("#pomoStripClock").inner_text(),
        "task": page.locator("#pomoStripTask").inner_text(),
        "dp": page.locator("#pomoStrip").get_attribute("data-phase"),
    }
    # 低内存机器上页面轮询可能慢 1~3 秒，倒计时读数放宽到开始后 6 秒内
    ck("专注中主窗出现底部紧凑状态条",
       strip["phase"] == "专注" and strip["dp"] == "focus"
       and strip["clock"] in ("1:00", "0:59", "0:58", "0:57", "0:56", "0:55") and strip["task"] == "主窗专注测试", strip)
    page.screenshot(path=str(OUT / "k657_shell_strip.png"), full_page=False)
    page.locator("#pomoStrip").click()
    page.wait_for_selector("#pomoPanel:not([hidden])")
    ck("点状态条重新打开专注舱面板", page.locator("#pomoPanel").is_visible())
    page.locator("#pomoClose").click()
    page.wait_for_selector("#pomoPanel", state="hidden")
    # 旧专注面板同步专注舱状态
    page.locator("#navFocus").click()
    page.wait_for_selector("#focusPanel:not([hidden])")
    time.sleep(1.2)
    dbg = page.evaluate("window.__focusPanelDebug ? window.__focusPanelDebug() : null")
    fp = page.locator("#focusPanel").inner_text()
    ck("旧专注面板同步显示专注舱倒计时与任务且隐藏旧开始/停止按钮",
       "专注舱专注中" in fp and "还剩" in fp and "主窗专注测试" in fp
       and page.locator("#fpGo").is_hidden() and page.locator("#fpStop").is_hidden(),
       {"fp": fp[:230], "dbg": {"on": dbg.get("on") if dbg else None,
                                "snap_status": (dbg.get("snap") or {}).get("status") if dbg else None,
                                "state": (dbg.get("state") or "")[:120] if dbg else ""}})
    page.locator("#navFocus").click()
    page.wait_for_selector("#focusPanel", state="hidden")
    # 到点：主窗轮询拿到 last_event 并隐藏状态条（auto_next 已关）
    _settle_now()
    snap = None
    for _ in range(14):
        time.sleep(1.0)
        snap = page.evaluate("window.__pomoState()")
        if snap and snap.get("last_event") and "记了 1 分钟" in str(snap["last_event"].get("message") or ""):
            break
    ck("主窗轮询到点事件并切回空闲、状态条收起",
       bool(snap) and snap.get("status") == "idle"
       and (snap.get("last_event") or {}).get("type") == "phase_done"
       and "记了 1 分钟" in str((snap.get("last_event") or {}).get("message") or "")
       and (snap.get("last_event") or {}).get("next_phase") == "short_break"
       and page.locator("#pomoStrip").is_hidden(),
       {"status": snap.get("status") if snap else None,
        "msg": ((snap or {}).get("last_event") or {}).get("message", "")[:140],
        "strip_hidden": page.locator("#pomoStrip").is_hidden()})
    ck("主窗无脚本错误", errs == [], errs[:5])
    ctx.close()
    return {"errors": errs[:5], "strip": strip}


def mini_checks(browser, base: str) -> dict:
    ctx = browser.new_context(viewport={"width": 340, "height": 380})
    ctx.add_init_script(HOOK_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini.html", wait_until="domcontentloaded")
    page.wait_for_selector("#petWrap")
    page.locator("#petWrap").click(button="right")
    page.wait_for_selector("#petMenu:not([hidden])")
    ck("迷你窗菜单包含专注舱入口",
       page.locator("#miFocus").is_visible() and "专注舱" in page.locator("#miFocus").inner_text(),
       page.locator("#miFocus").inner_text())
    page.screenshot(path=str(OUT / "k657_mini_focus_menu.png"), full_page=False)
    page.locator("#miFocus").click()
    page.wait_for_selector("#petMenu", state="hidden")
    calls = page.evaluate("window.__k657calls")
    ck("迷你窗点专注舱：收起菜单并调用 Electron openFocus（不另开房间）",
       "openFocus" in calls and "openRoom" not in calls and page.locator("#miniCard").is_hidden(), calls)
    ck("迷你窗专注舱入口无脚本错误", errs == [], errs[:4])
    ctx.close()
    return {"calls": calls, "errors": errs[:4]}


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K657_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K657_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K657_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K657_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True)
            try:
                ev["desktop"] = focus_desktop_checks(browser, base)
                ev["error"] = focus_error_retry_checks(browser, base)
                ev["mobile"] = focus_mobile_checks(browser, base)
                # 主窗状态条测试用：关掉自动下一段，避免自然到点后自动进入短休息
                _post_json(base, "/api/focus/prefs", {"auto_next": False})
                ev["shell"] = shell_checks(browser, base)
                ev["mini"] = mini_checks(browser, base)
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
    failed = len(RESULTS) - passed
    out = {"suite": "k657_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k657_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK657 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())