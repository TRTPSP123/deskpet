"""K334 前端验收（Playwright/msedge）：迷你窗改为「桌宠独立小窗 + 旁边对话侧栏」。

验证：
  M1 迷你窗正常态只有桌宠（无顶栏/气泡区/输入框），透明背景；
  M2 鼠标在桌宠上接管点击、空白处点击穿透（miniIgnore）；
  M3 单击桌宠弹菜单（打开对话框/提醒喝水/今日天气/回到房间/收进托盘）；
  M4 拖动桌宠不会误弹菜单，并调用拖动 IPC；
  M5 菜单「打开对话框」调用 miniShowChat；
  M6/M7 今日天气卡：未设城市引导回主窗口设置；有数据展示城市/温度/天气/湿度；
  M8 提醒喝水卡：未开启→开启定时→喝过了 ack→10 分钟后再提醒 snooze→关闭定时（真实后端接口）；
  M9 侧栏对话窗 mini_chat.html：独立无桌宠、历史消息、发送后收到回复并广播给桌宠；
  M10 桌宠跨窗收到气泡/情绪/说话条，迷你窗动作镜像 __miniState 仍保留；
  M10b 对话侧栏工作台状态条（待审批/进行中/回房间处理）；
  F1 无 JS 报错；另附版本/标题静态检查与桌面合成图。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k334-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")], check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []
SHOT = ROOT / "eval" / "mini_k334"


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:420] if detail != "" else ""), flush=True)


def wait_pet_rect(pet, left: float, right: float, timeout: int = 3000) -> None:
    """K477：等桌宠滑到目标位置（CSS transition 结束），不靠固定 sleep 碰运气。"""
    pet.wait_for_function(
        """([l, r]) => { const b = document.getElementById('petWrap').getBoundingClientRect();
        return Math.abs(b.left - l) <= 0.6 && Math.abs(b.right - r) <= 0.6; }""",
        arg=[left, right], timeout=timeout)


MOCK_PET = """
window.__calls = [];
window.deskpetWin = {
  isElectron: true,
  miniIgnore: function (v) { window.__calls.push(['ignore', !!v]); },
  miniDragStart: function () { window.__calls.push(['dragStart']); },
  miniDragMove: function () { window.__calls.push(['dragMove']); },
  miniDragEnd: function () { window.__calls.push(['dragEnd']); },
  miniShowChat: function () { window.__calls.push(['showChat']); },
  miniHideChat: function () { window.__calls.push(['hideChat']); },
  miniOpenRoom: function () { window.__calls.push(['openRoom']); },
  onMiniQuiet: function (cb) { window.__quietCb = cb; },
  onMiniEdge: function (cb) { window.__edgeCb = cb; },
  hideToTray: function () { window.__calls.push(['hideToTray']); },
  hideMiniWindow: function () { window.__calls.push(['hideMiniWindow']); }
};
"""

MOCK_CHAT = """
window.__chatCalls = [];
window.deskpetWin = {
  isElectron: true,
  miniHideChat: function () { window.__chatCalls.push('hideChat'); },
  miniOpenRoom: function () { window.__chatCalls.push('openRoom'); },
  miniShowChat: function () { window.__chatCalls.push('showChat'); },
  hideToTray: function () { window.__chatCalls.push('hideToTray'); }
};
"""


def make_bg(w, h):
    from PIL import Image
    img = Image.new("RGB", (w, h))
    px = img.load()
    top, bot = (237, 233, 250), (204, 216, 239)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3))
        for x in range(w):
            px[x, y] = c
    return img


def composite_pet(raw_path: Path, out_path: Path, size=(430, 460), pos=(65, 30)):
    from PIL import Image
    bg = make_bg(*size)
    im = Image.open(raw_path).convert("RGBA")
    bg.paste(im, pos, im)
    bg.save(out_path)


def composite_desktop(pet_raw: Path, chat_raw: Path, out_path: Path):
    from PIL import Image, ImageDraw
    bg = make_bg(960, 560)
    chat = Image.open(chat_raw).convert("RGBA")
    mask = Image.new("L", chat.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, chat.width - 1, chat.height - 1], radius=14, fill=255)
    bg.paste(chat, (250, 45), mask)
    pet = Image.open(pet_raw).convert("RGBA")
    bg.paste(pet, (548, 123), pet)
    bg.save(out_path)


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    SHOT.mkdir(parents=True, exist_ok=True)

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store as s
    s.set("reminder.water_on", "0")
    s.set("ui.focus_auto", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("ui.focus_until", "0")

    from app.main import app as fastapi_app
    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=0.2); c.close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    info: dict = {"base": base, "tmp": str(TMP), "tag": args.tag}
    errs: list[str] = []

    try:
        from playwright.sync_api import sync_playwright
        from PIL import Image
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 300, "height": 400}, device_scale_factor=1)

            # ---------- 桌宠小窗 ----------
            pet = ctx.new_page()
            pet.on("pageerror", lambda e: errs.append("pet:" + str(e)))
            pet.add_init_script(MOCK_PET)
            weather = {"mode": "no_city", "gets": 0, "fail_next": 0}
            music = {"mode": "none", "title": "晴天", "artist": "周杰伦", "app": "QQMusic.exe", "playing": True, "actions": [], "now_gets": 0, "control_posts": 0, "fail_next": 0}
            life = {
                "mode": "ok", "gets": 0, "nudge_posts": 0, "fail_next": 0, "nudge_fail_next": 0,
                "g1_status": "open", "g1_prog": 0, "g2_status": "open", "g2_prog": 0,
                "mood_label": "calm", "mood_text": "平静", "expression": "calm",
                "ritual_enabled": True, "ritual_fired": [],
                "focus": {"on": False, "minutes": 0, "left_sec": 0, "left_min": 0, "done_pending": False, "until": 0},
                "preference": "今天有点偏爱靠窗的亮光", "cooldown_until": 0,
                "nudge_reason": "ok", "focus_fail_next": 0,
            }
            walk = {
                "mode": "ok", "gets": 0, "walk_posts": 0, "fail_next": 0, "walk_fail_next": 0,
                "count": 0, "latest": None, "next_reason": "",
                "cd_until": 0, "cd_left": 0,
                "recent": [
                    {"id": "w_prev1", "day": "2026-12-20", "day_short": "12月20日", "seq": 1,
                     "title": "慢半拍的光", "detail": "它发现：下午的光比上午慢半拍。", "action": "peek",
                     "source": "桌边观察", "created_at": 1797728400000, "hm": "09:00"},
                    {"id": "w_prev2", "day": "2026-12-19", "day_short": "12月19日", "seq": 1,
                     "title": "写下一行就够", "detail": "它写下短短一行，纸面反而清爽了。", "action": "write",
                     "source": "小实验", "created_at": 1797642000000, "hm": "09:00"},
                ],
                "titles": ["把待办翻个面", "桌面上的路", "慢慢呼吸三次"],
            }
            book = {
                "gets": 0, "marks_posts": 0, "fail_next": 0, "mark_fail_next": 0,
                "days": ["2026-12-21", "2026-12-20", "2026-12-19"],
                "marks": {"2026-12-21": False, "2026-12-20": False, "2026-12-19": False},
            }

            def make_book(day_req=""):
                d = day_req if day_req in book["days"] else "2026-12-21"
                base = {"day": d, "bookmarked": bool(book["marks"].get(d)), "rituals": [],
                        "goals": [], "discoveries": [], "weekday": "", "day_short": "",
                        "is_today": d == "2026-12-21", "preference": "今天更愿意慢慢来，不急着一下子做完",
                        "note": "", "summary": {"goals_total": 0, "goals_done": 0, "goals_abandoned": 0,
                                                 "goals_open": 0, "rituals_done": 0, "walks_count": 0,
                                                 "has_any": False}}
                if d == "2026-12-21":
                    base.update({
                        "day_short": "12月21日", "weekday": "周一",
                        "preference": "今天更愿意慢慢来，不急着一下子做完",
                        "summary": {"goals_total": 2, "goals_done": 1, "goals_abandoned": 0,
                                    "goals_open": 1, "rituals_done": 1, "walks_count": 2, "has_any": True},
                        "goals": [
                            {"id": "bg1", "title": "认真伸几个懒腰", "action": "yawn", "status": "done",
                             "status_text": "做完了", "progress_ticks": 16, "target_ticks": 16},
                            {"id": "bg2", "title": "安静坐一会儿，听一会儿风扇声", "action": "sit", "status": "open",
                             "status_text": "还在手边", "progress_ticks": 5, "target_ticks": 18},
                        ],
                        "rituals": [{"id": "morning_peek", "label": "早上照个面", "hm": "08:30"}],
                        "discoveries": [
                            {"id": "bw1", "seq": 1, "title": "把待办翻个面",
                             "detail": "它把今天的小事翻到背面看了看，发现没做完的那面也没那么吓人。",
                             "action": "bored", "source": "小念头", "hm": "09:00"},
                            {"id": "bw2", "seq": 2, "title": "桌面上的路",
                             "detail": "它沿着桌边走了半圈，给每天看惯的地方换了个顺序。",
                             "action": "peek", "source": "小实验", "hm": "09:10"},
                        ],
                        "note": "今天它做完了 1 件小事，还有 1 件留在手边，在桌边转了 2 圈，带回《桌面上的路》，照面了 1 个小仪式。",
                    })
                elif d == "2026-12-20":
                    base.update({
                        "day_short": "12月20日", "weekday": "周日",
                        "preference": "今天有点偏爱靠窗的亮光",
                        "summary": {"goals_total": 2, "goals_done": 2, "goals_abandoned": 0,
                                    "goals_open": 0, "rituals_done": 1, "walks_count": 1, "has_any": True},
                        "goals": [
                            {"id": "bg3", "title": "看看窗边有没有新东西", "action": "look_around", "status": "done",
                             "status_text": "做完了", "progress_ticks": 18, "target_ticks": 18},
                            {"id": "bg4", "title": "把面前的小角落理一理", "action": "breathe", "status": "done",
                             "status_text": "做完了", "progress_ticks": 18, "target_ticks": 18},
                        ],
                        "rituals": [{"id": "afternoon_stretch", "label": "下午伸个懒腰", "hm": "15:00"}],
                        "discoveries": [
                            {"id": "bw0", "seq": 1, "title": "慢半拍的光",
                             "detail": "它发现：下午的光比上午慢半拍，适合把动作也放慢一点。",
                             "action": "peek", "source": "桌边观察", "hm": "10:05"},
                        ],
                        "note": "那天它做完了 2 件小事，在桌边转了 1 圈，带回《慢半拍的光》，照面了 1 个小仪式。",
                    })
                else:
                    base.update({
                        "day_short": "12月19日", "weekday": "周六",
                        "preference": "今天喜欢把小角落理得整整齐齐",
                        "note": "那天它没走远，安安静静待着，也算一天。",
                    })
                return {
                    "ok": True, "day": d, "now": 1797814800000, "is_today": d == "2026-12-21",
                    "entry": base, "days": list(book["days"]), "days_count": len(book["days"]),
                    "prev_day": {"2026-12-21": "2026-12-20", "2026-12-20": "2026-12-19", "2026-12-19": ""}.get(d, ""),
                    "next_day": {"2026-12-21": "", "2026-12-20": "2026-12-21", "2026-12-19": "2026-12-20"}.get(d, ""),
                    "limits_note": "小本只记桌边发生过的小事，不联网，也不替谁下结论。",
                    "updated_at": 1797814800000,
                }

            week = {
                "gets": 0, "fail_next": 0,
                "marks": {"2026-12-21": True, "2026-12-19": True},
            }

            # K437–K456 场合感礼仪 mock（默认 free，不影响前面 M1–M20 的气泡/未读用例）
            eti = {
                "gets": 0, "posts": 0, "fail_next": 0, "rule_fail_next": 0,
                "enabled": True, "scene": "free", "last_post": None,
                "rules": {"meeting": "yield", "fullscreen": "yield", "work": "quiet", "free": "free"},
            }
            ETI_META = [("meeting", "开会", "开会时先让路，不弹气泡也不出声。"),
                        ("fullscreen", "全屏看东西", "看全屏时先让路，退出后自己回来。"),
                        ("work", "写文档 / 干活", "写东西时安静陪着，不主动打扰。"),
                        ("free", "日常", "平常怎么陪，现在就怎么陪。")]

            def _eti_mode_label(m):
                return {"yield": "先让路", "quiet": "安静陪着", "free": "照常陪着"}.get(m, "照常陪着")

            # K457–K476 不记仇的小假期 mock（默认 normal，不影响前面的 M1–M21）
            grace = {
                "gets": 0, "away_posts": 0, "back_posts": 0,
                "fail_get": 0, "fail_action": 0, "last_action": None,
                "phase": "normal", "days": 0, "started_at": 0, "until": 0,
                "returned_at": 0, "returned_days": 0,
            }
            GRACE_NORMAL_LINE = "你出门几天，它不攒提醒、不追着补，回来也不用道歉。"
            GRACE_AWAY_LINE = "这几天它自己待着：不攒提醒，也不追着补小事。"
            GRACE_AWAY_SUB = "回来那天不用补，今天照常就行。"
            GRACE_RETURNED_LINE = "这几天它没攒提醒，也没记欠账；今天从零开始就好。"
            GRACE_WELCOME_LINE = "欢迎回来。这几天它没攒提醒，也没记欠账，今天从零开始就好。"
            GRACE_LIMITS = "小假期只在本地记一个到期时间，不联网、不调模型。"
            GRACE_T0 = 1797818400000

            def _grace_until_text(days):
                return {1: "12月22日 周二", 3: "12月24日 周四", 7: "12月28日 周一"}.get(int(days or 0), "")

            def make_grace():
                phase = grace.get("phase") or "normal"
                away = phase == "away"
                returned = phase == "returned"
                days = int(grace.get("days") or 0) if away else 0
                until = int(grace.get("until") or 0) if away else 0
                return {
                    "ok": True, "phase": phase, "active": away, "away": away, "welcome": returned,
                    "days": days, "started_at": int(grace.get("started_at") or 0) if away else 0,
                    "until": until, "until_text": _grace_until_text(days) if away else "",
                    "remaining_ms": (days * 86400000 if away else 0),
                    "remaining_text": (("还有 %d 天" % days) if away else ""),
                    "returned_at": int(grace.get("returned_at") or 0) if returned else 0,
                    "returned_days": int(grace.get("returned_days") or 0) if returned else 0,
                    "normal_line": GRACE_NORMAL_LINE, "away_line": GRACE_AWAY_LINE,
                    "away_sub": GRACE_AWAY_SUB, "returned_line": GRACE_RETURNED_LINE,
                    "welcome_line": GRACE_WELCOME_LINE if returned else "",
                    "limits_note": GRACE_LIMITS, "options": [1, 3, 7],
                    "updated_at": 1797814800000,
                }

            # K497–K516 安静一会儿 mock（默认 normal）
            quiet = {
                "gets": 0, "start_posts": 0, "stop_posts": 0,
                "fail_get": 0, "fail_action": 0, "last_action": None,
                "phase": "normal", "minutes": 0, "ended_minutes": 0,
                "until": 0, "ended_at": 0,
            }
            QUIET_NORMAL_LINE = "先忙你的。点一下，它安静一会儿，不冒泡、不催你。"
            QUIET_ACTIVE_LINE = "它先安静一会儿：不冒泡、不提醒，也不走开。"
            QUIET_ACTIVE_SUB = "到点自己恢复；急事点它、叫它，都还在。"
            QUIET_ENDED_LINE = "安静结束啦。刚才没攒提醒，接着照常就好。"
            QUIET_LIMITS = "只在本机记一个到期时间；不隐藏桌宠、不读屏、不联网、不调模型。"

            def _quiet_until_text(m):
                return {30: "14:10", 60: "14:40", 120: "15:40"}.get(int(m or 0), "")

            def _quiet_remaining_text(m):
                return {30: "还有 30 分钟", 60: "还有 1 小时", 120: "还有 2 小时"}.get(int(m or 0), "")

            def _quiet_label(m):
                return {30: "安静 30 分钟", 60: "安静 1 小时", 120: "安静 2 小时"}.get(int(m or 0), "")

            def make_quiet():
                ph = quiet.get("phase") or "normal"
                active = ph == "quiet"
                ended = ph == "ended"
                m = int(quiet.get("minutes") or 0) if active else 0
                em = int(quiet.get("ended_minutes") or 0) if ended else 0
                until = int(quiet.get("until") or 0) if active else 0
                return {
                    "ok": True, "phase": ph, "active": active, "ended": ended,
                    "minutes": m, "started_at": int(quiet.get("started_at") or 0) if active else 0,
                    "until": until, "until_text": _quiet_until_text(m) if active else "",
                    "remaining_ms": (m * 60000 if active else 0),
                    "remaining_text": _quiet_remaining_text(m) if active else "",
                    "ended_at": int(quiet.get("ended_at") or 0) if ended else 0,
                    "ended_minutes": em, "quiet_label": _quiet_label(m),
                    "normal_line": QUIET_NORMAL_LINE, "active_line": QUIET_ACTIVE_LINE,
                    "active_sub": QUIET_ACTIVE_SUB, "ended_line": QUIET_ENDED_LINE,
                    "limits_note": QUIET_LIMITS, "options": [30, 60, 120],
                    "option_items": [{"minutes": 30, "label": "安静 30 分", "short": "30 分钟"},
                                     {"minutes": 60, "label": "安静 1 时", "short": "1 小时"},
                                     {"minutes": 120, "label": "安静 2 时", "short": "2 小时"}],
                    "updated_at": 1797814800000,
                }

            def _eti_reason(scene, mode, enabled):
                if not enabled:
                    return "场合礼仪已关闭，按原来的方式陪着你。"
                if scene == "meeting":
                    return "你正在开会，它先不打扰。" if mode != "free" else "你在开会，不过你让它照常陪着。"
                if scene == "fullscreen":
                    return "你在全屏看东西，它先让路。" if mode != "free" else "你在全屏，不过你让它照常陪着。"
                if scene == "work":
                    return "你在写东西，它安静陪着。" if mode != "free" else "你在写东西，不过你让它照常陪着。"
                return "现在可以照常陪着。"

            def make_etiquette():
                scene = eti["scene"]
                mode = eti["rules"].get(scene, "free") if eti["enabled"] else "free"
                quiet = bool(eti["enabled"] and mode in ("yield", "quiet"))
                hide = bool(eti["enabled"] and mode == "yield")
                rows = []
                for sc, label, hint in ETI_META:
                    md = eti["rules"].get(sc, "free") if eti["enabled"] else "free"
                    rows.append({"scene": sc, "label": label, "mode": md, "mode_label": _eti_mode_label(md),
                                 "mode_hint": hint, "hide": bool(eti["enabled"] and md == "yield"),
                                 "quiet": bool(eti["enabled"] and md in ("yield", "quiet"))})
                scene_label = dict((a, b) for a, b, _ in ETI_META).get(scene, "日常")
                return {
                    "ok": True, "version": 1, "enabled": bool(eti["enabled"]),
                    "scene": scene, "scene_label": scene_label,
                    "mode": mode, "mode_label": _eti_mode_label(mode),
                    "hide": hide, "quiet": quiet, "reason": _eti_reason(scene, mode, eti["enabled"]),
                    "source": "local",
                    "privacy": "只看前台窗口的类别和是否全屏，不读标题和内容，也不上传。",
                    "limits_note": "开会、全屏时它会自动让路，结束后自己回来；写东西时安静陪着。",
                    "suppress": {k: quiet for k in ("proactive", "bubble", "sound", "reminder", "ambient", "autonomy")},
                    "rules": rows, "updated_at": 1797814800000,
                }

            def _wk_day(day, wd_short, wd, num, is_today=False, has_any=False, bookmarked=False,
                        goals_total=0, goals_done=0, goals_open=0, rituals=0, walks=0, note=""):
                return {
                    "day": day, "day_short": f"{int(day[5:7])}月{int(day[8:10])}日",
                    "day_num": num, "weekday_short": wd_short, "weekday": wd,
                    "is_today": is_today, "goals_total": goals_total, "goals_done": goals_done,
                    "goals_open": goals_open, "rituals_done": rituals, "walks_count": walks,
                    "has_any": has_any, "bookmarked": bookmarked,
                    "has_mark": bool(has_any or bookmarked), "note": note,
                }

            def make_week(end_req=""):
                e = end_req if end_req in ("2026-12-21", "2026-12-14", "2026-11-18") else "2026-12-21"
                if e == "2026-12-14":
                    days = [
                        _wk_day("2026-12-08", "二", "周二", "8"),
                        _wk_day("2026-12-09", "三", "周三", "9", has_any=True, goals_total=1, goals_done=1),
                        _wk_day("2026-12-10", "四", "周四", "10"),
                        _wk_day("2026-12-11", "五", "周五", "11"),
                        _wk_day("2026-12-12", "六", "周六", "12"),
                        _wk_day("2026-12-13", "日", "周日", "13"),
                        _wk_day("2026-12-14", "一", "周一", "14", has_any=True, goals_total=1,
                                goals_done=1, rituals=1, walks=2,
                                note="那天它做完了 1 件小事，在桌边转了 2 圈，带回《慢半拍的光》，照面了 1 个小仪式。"),
                    ]
                    return {
                        "ok": True, "now": 1797814800000, "today": "2026-12-21",
                        "end_day": "2026-12-14", "start_day": "2026-12-08", "is_current": False,
                        "range_text": "12月8日 – 12月14日", "days": days,
                        "totals": {"goals_total": 2, "goals_done": 2, "goals_abandoned": 0,
                                   "goals_open": 0, "rituals_done": 1, "walks_count": 2,
                                   "days_with_records": 2, "bookmarked_days": 0, "active_days": 2},
                        "has_any": True,
                        "summary": "这一周它做完了 2 件小事，在桌边转了 2 圈，带回 1 个小发现，照面了 1 个小仪式。",
                        "highlight": {"day": "2026-12-14", "day_short": "12月14日", "weekday": "周一",
                                      "reason": "这一周记得最多的一页。",
                                      "note": "那天它做完了 1 件小事，在桌边转了 2 圈，带回《慢半拍的光》，照面了 1 个小仪式。"},
                        "prev_end": "", "next_end": "2026-12-21",
                        "limits_note": "一周小历只把最近七天的小本收在一起，不排名，也不催你。",
                        "updated_at": 1797814800000,
                    }
                if e == "2026-11-18":
                    days = [
                        _wk_day("2026-11-12", "四", "周四", "12"),
                        _wk_day("2026-11-13", "五", "周五", "13"),
                        _wk_day("2026-11-14", "六", "周六", "14"),
                        _wk_day("2026-11-15", "日", "周日", "15"),
                        _wk_day("2026-11-16", "一", "周一", "16"),
                        _wk_day("2026-11-17", "二", "周二", "17"),
                        _wk_day("2026-11-18", "三", "周三", "18"),
                    ]
                    return {
                        "ok": True, "now": 1797814800000, "today": "2026-12-21",
                        "end_day": "2026-11-18", "start_day": "2026-11-12", "is_current": False,
                        "range_text": "11月12日 – 11月18日", "days": days,
                        "totals": {"goals_total": 0, "goals_done": 0, "goals_abandoned": 0,
                                   "goals_open": 0, "rituals_done": 0, "walks_count": 0,
                                   "days_with_records": 0, "bookmarked_days": 0, "active_days": 0},
                        "has_any": False,
                        "summary": "这一周的小本还是空白的，安安静静也算一周。",
                        "highlight": None, "prev_end": "", "next_end": "2026-12-21",
                        "limits_note": "一周小历只把最近七天的小本收在一起，不排名，也不催你。",
                        "updated_at": 1797814800000,
                    }
                bm21 = bool(week["marks"].get("2026-12-21"))
                bm19 = bool(week["marks"].get("2026-12-19"))
                bm = int(bm21) + int(bm19)
                days = [
                    _wk_day("2026-12-15", "二", "周二", "15", has_any=True, goals_total=1, goals_done=1, rituals=1),
                    _wk_day("2026-12-16", "三", "周三", "16"),
                    _wk_day("2026-12-17", "四", "周四", "17", has_any=True, walks=1),
                    _wk_day("2026-12-18", "五", "周五", "18", has_any=True, goals_total=2, goals_done=1, rituals=1),
                    _wk_day("2026-12-19", "六", "周六", "19", bookmarked=bm19,
                            note="那天它没走远，安安静静待着，也算一天。"),
                    _wk_day("2026-12-20", "日", "周日", "20", has_any=True, goals_total=2,
                            goals_done=2, rituals=1, walks=1),
                    _wk_day("2026-12-21", "一", "周一", "21", is_today=True, has_any=True, bookmarked=bm21,
                            goals_total=2, goals_done=1, goals_open=1, rituals=1, walks=2,
                            note="今天它做完了 1 件小事，还有 1 件留在手边，在桌边转了 2 圈，带回《桌面上的路》，照面了 1 个小仪式。"),
                ]
                tail = "，" + (f"给 {bm} 页折了角。" if bm else "。")
                summary = ("这一周它做完了 5 件小事，还有 1 件留在手边，在桌边转了 4 圈，"
                           "带回 4 个小发现，照面了 4 个小仪式" + tail)
                if bm21:
                    hl = {"day": "2026-12-21", "day_short": "12月21日", "weekday": "周一",
                          "reason": "你给它折过角。",
                          "note": "今天它做完了 1 件小事，还有 1 件留在手边，在桌边转了 2 圈，带回《桌面上的路》，照面了 1 个小仪式。"}
                elif bm19:
                    hl = {"day": "2026-12-19", "day_short": "12月19日", "weekday": "周六",
                          "reason": "你给它折过角。",
                          "note": "那天它没走远，安安静静待着，也算一天。"}
                else:
                    hl = None
                return {
                    "ok": True, "now": 1797814800000, "today": "2026-12-21",
                    "end_day": "2026-12-21", "start_day": "2026-12-15", "is_current": True,
                    "range_text": "12月15日 – 12月21日", "days": days,
                    "totals": {"goals_total": 7, "goals_done": 5, "goals_abandoned": 1,
                               "goals_open": 1, "rituals_done": 4, "walks_count": 4,
                               "days_with_records": 5, "bookmarked_days": bm,
                               "active_days": 5 + int(bm19)},
                    "has_any": True, "summary": summary, "highlight": hl,
                    "prev_end": "2026-12-14", "next_end": "",
                    "limits_note": "一周小历只把最近七天的小本收在一起，不排名，也不催你。",
                    "updated_at": 1797814800000,
                }

            def make_walk():
                cnt = int(walk["count"])
                latest = walk["latest"]
                return {
                    "ok": True, "day": "2026-12-21", "now": 1797814800000,
                    "today": {"count": cnt, "cap": 3, "left": max(0, 3 - cnt),
                              "latest": latest, "items": ([latest] if latest else [])},
                    "recent": list(walk["recent"]),
                    "stats": {"total": 3 + cnt, "days": 2 + (1 if cnt else 0),
                              "today_count": cnt, "cap": 3},
                    "cooldown": {"cooldown_until": int(walk["cd_until"]),
                                 "cooldown_left_sec": int(walk["cd_left"])},
                    "mood": {"mood_label": "calm", "mood_text": "平静", "expression": "calm",
                             "energy": 0.78, "rest": 0.35, "curiosity": round(0.55 - 0.05 * cnt, 2),
                             "competence": 0.5, "autonomy": round(0.5 + 0.025 * cnt, 2)},
                    "limits_note": "它只在桌边和手边转一转，不联网、不编外面的大事。",
                    "updated_at": 1797814800000,
                }

            def life_pct(prog, target, status):
                if status == "done":
                    return 100
                return int(round(100.0 * max(0, min(target, prog)) / target))

            def make_life():
                gs = []
                for gid, title, action, target, st_key, prog_key in [
                    ("g1", "在窗口边来回走两圈", "peek", 16, "g1_status", "g1_prog"),
                    ("g2", "慢慢眨几次眼，发会儿呆", "breathe", 16, "g2_status", "g2_prog"),
                ]:
                    status = life[st_key]
                    prog = int(life[prog_key])
                    pct = life_pct(prog, target, status)
                    if status == "done":
                        stext = "做完啦"
                    elif status == "abandoned":
                        stext = "没做完，算了"
                    else:
                        stext = f"做了个开头（{pct}%）"
                    gs.append({"id": gid, "title": title, "action": action, "status": status,
                               "status_text": stext, "progress_ticks": prog, "target_ticks": target,
                               "progress_pct": pct, "done": status == "done"})
                if life["mode"] == "empty":
                    gs = []
                stats = {"day": "2026-12-21", "total": len(gs),
                         "done": sum(1 for g in gs if g["status"] == "done"),
                         "abandoned": sum(1 for g in gs if g["status"] == "abandoned"),
                         "open": sum(1 for g in gs if g["status"] == "open")}
                return {
                    "ok": True, "day": "2026-12-21", "now": 1797814800000,
                    "goals": gs, "stats": stats,
                    "mood": {"mood_label": life["mood_label"], "mood_text": life["mood_text"],
                             "expression": life["expression"], "energy": 0.78, "valence": 0.05,
                             "arousal": 0.35, "curiosity": 0.55, "competence": 0.5, "autonomy": 0.52},
                    "ritual": {
                        "enabled": bool(life["ritual_enabled"]), "day": "2026-12-21", "minute": 540,
                        "slots": [
                            {"id": "morning_peek", "label": "早上照个面", "time": "08:30", "action_id": "idle",
                             "state": "missed", "fired_at": 0, "fired_hm": ""},
                            {"id": "afternoon_stretch", "label": "下午伸个懒腰", "time": "15:00", "action_id": "bored",
                             "state": "upcoming", "fired_at": 0, "fired_hm": ""},
                            {"id": "night_winddown", "label": "夜里收个尾", "time": "22:30", "action_id": "write",
                             "state": "upcoming", "fired_at": 0, "fired_hm": ""},
                        ],
                        "fired": list(life["ritual_fired"]),
                        "next": {"id": "afternoon_stretch", "label": "下午伸个懒腰", "time": "15:00",
                                 "action_id": "bored", "state": "upcoming", "fired_at": 0, "fired_hm": "",
                                 "tomorrow": False},
                    },
                    "focus": dict(life["focus"]),
                    "nudge": {"cooldown_until": int(life["cooldown_until"]), "cooldown_left_sec": 0},
                    "preference": life["preference"],
                    "limits_note": "不确定的事它会先问你；不会的事它会直接说不会。",
                    "updated_at": 1797814800000,
                }

            def music_now():
                if music["mode"] == "none":
                    return {"ok": True, "supported": True, "has_session": False, "playing": False,
                            "status": "none", "title": "", "artist": "", "app": "", "at": 0}
                return {"ok": True, "supported": True, "has_session": True, "playing": bool(music["playing"]),
                        "status": "playing" if music["playing"] else "paused", "title": music["title"],
                        "artist": music["artist"], "app": music["app"], "at": 0}

            def pet_route(route):
                u = urlparse(route.request.url)
                if u.path == "/api/petpack":
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"active": None}))
                elif u.path == "/api/music/now":
                    music["now_gets"] += 1
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(music_now(), ensure_ascii=False))
                elif u.path == "/api/music/control":
                    try:
                        act = json.loads(route.request.post_data or "{}").get("action", "")
                    except Exception:
                        act = ""
                    music["actions"].append(act)
                    music["control_posts"] += 1
                    if music.get("fail_next", 0) > 0:
                        music["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    if act == "next":
                        music.update(title="稻香", mode="playing", playing=True)
                    elif act == "prev":
                        music.update(title="晴天", mode="playing", playing=True)
                    elif act == "toggle":
                        music["playing"] = not music["playing"]
                    body = {"ok": True, "action": act, "performed": True, "now": music_now()}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/weather":
                    weather["gets"] += 1
                    if weather.get("fail_next", 0) > 0:
                        weather["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    if weather["mode"] == "no_city":
                        body = {"enabled": False, "city": "", "line": "", "data": None}
                    elif weather["mode"] == "ok2":
                        body = {
                            "enabled": True, "city": "合肥", "line": "合肥现在多云，15℃，湿度60%，风速8km/h",
                            "data": {"city": "合肥", "desc": "多云", "temp": 15, "feels": 17, "humidity": 60, "wind": 8},
                        }
                    else:
                        body = {
                            "enabled": True, "city": "合肥", "line": "合肥现在晴，12℃，湿度45%，风速6km/h",
                            "data": {"city": "合肥", "desc": "晴", "temp": 12, "feels": 11, "humidity": 45, "wind": 6},
                        }
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/pet/micro-life":
                    if route.request.method == "POST":
                        route.continue_()
                        return
                    life["gets"] += 1
                    if life.get("fail_next", 0) > 0:
                        life["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    if life["mode"] == "error":
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_life(), ensure_ascii=False))
                elif u.path == "/api/pet/micro-life/nudge":
                    life["nudge_posts"] += 1
                    if life.get("nudge_fail_next", 0) > 0:
                        life["nudge_fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    reason = life.get("nudge_reason", "ok")
                    if reason == "tired":
                        body = {"ok": True, "result": {"nudged": False, "reason": "tired", "advanced": 0, "done": 0,
                                                       "cooldown_until": 0, "cooldown_left_sec": 0},
                                "snapshot": make_life(), "line": "它现在有点累，先让它歇会儿。"}
                    elif reason == "cooldown":
                        body = {"ok": True, "result": {"nudged": False, "reason": "cooldown", "advanced": 0, "done": 0,
                                                       "cooldown_until": int(life["cooldown_until"]), "cooldown_left_sec": 120},
                                "snapshot": make_life(), "line": "它刚往前走了一小步，过 2 分钟再陪它吧。"}
                    else:
                        if life["g1_status"] == "open":
                            life["g1_prog"] = min(16, int(life["g1_prog"]) + 1)
                            if life["g1_prog"] >= 16:
                                life["g1_status"] = "done"
                        if life["g2_status"] == "open":
                            life["g2_prog"] = min(16, int(life["g2_prog"]) + 1)
                            if life["g2_prog"] >= 16:
                                life["g2_status"] = "done"
                        life["cooldown_until"] = int(time.time() * 1000) + 180000
                        body = {"ok": True,
                                "result": {"nudged": True, "reason": "ok", "advanced": 2, "done": 0,
                                           "cooldown_until": life["cooldown_until"], "cooldown_left_sec": 180},
                                "snapshot": make_life(), "line": "小桌记下了：你陪它做了一小步。"}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/pet/curiosity":
                    walk["gets"] += 1
                    if walk.get("fail_next", 0) > 0:
                        walk["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_walk(), ensure_ascii=False))
                elif u.path == "/api/pet/curiosity/walk":
                    walk["walk_posts"] += 1
                    if walk.get("walk_fail_next", 0) > 0:
                        walk["walk_fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    reason = walk.get("next_reason", "")
                    if reason == "tired":
                        walk["next_reason"] = ""
                        body = {"ok": True,
                                "result": {"walked": False, "reason": "tired", "discovery": None,
                                           "today_count": walk["count"], "cap": 3,
                                           "cooldown_until": 0, "cooldown_left_sec": 0},
                                "snapshot": make_walk(), "line": "它有点累了，先让它歇会儿。"}
                    elif reason == "cooldown":
                        walk["next_reason"] = ""
                        walk["cd_until"] = 1797815100000
                        walk["cd_left"] = 240
                        body = {"ok": True,
                                "result": {"walked": False, "reason": "cooldown", "discovery": None,
                                           "today_count": walk["count"], "cap": 3,
                                           "cooldown_until": int(walk["cd_until"]),
                                           "cooldown_left_sec": 240},
                                "snapshot": make_walk(), "line": "它刚转过一圈，过 4 分钟再去转转吧。"}
                    elif walk["count"] >= 3:
                        walk["next_reason"] = ""
                        body = {"ok": True,
                                "result": {"walked": False, "reason": "full", "discovery": None,
                                           "today_count": 3, "cap": 3,
                                           "cooldown_until": 0, "cooldown_left_sec": 0},
                                "snapshot": make_walk(), "line": "今天已经转了 3 圈，明天再让它去转转吧。"}
                    else:
                        walk["next_reason"] = ""
                        walk["count"] += 1
                        idx = min(len(walk["titles"]) - 1, walk["count"] - 1)
                        title = walk["titles"][idx]
                        walk["latest"] = {
                            "id": f"walk_20261221_{walk['count']:02d}", "day": "2026-12-21",
                            "day_short": "12月21日", "seq": walk["count"], "title": title,
                            "detail": "它把今天的小事翻到背面看了看，发现没做完的那面也没那么吓人。",
                            "action": "bored", "source": "小念头", "created_at": 1797814800000,
                            "hm": "09:00",
                        }
                        walk["cd_until"] = 1797815100000
                        walk["cd_left"] = 300
                        body = {"ok": True,
                                "result": {"walked": True, "reason": "ok", "discovery": walk["latest"],
                                           "today_count": walk["count"], "cap": 3,
                                           "cooldown_until": walk["cd_until"], "cooldown_left_sec": 300},
                                "snapshot": make_walk(), "line": "它转了一圈，带回来一个小发现。"}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/pet/daybook":
                    book["gets"] += 1
                    if book.get("fail_next", 0) > 0:
                        book["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    dq = parse_qs(u.query).get("day", [""])[0]
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_book(dq), ensure_ascii=False))
                elif u.path == "/api/pet/daybook/bookmark":
                    book["marks_posts"] += 1
                    if book.get("mark_fail_next", 0) > 0:
                        book["mark_fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    try:
                        payload = json.loads(route.request.post_data or "{}")
                    except Exception:
                        payload = {}
                    bday = str(payload.get("day", ""))
                    bon = bool(payload.get("bookmarked", True))
                    if bday in book["marks"]:
                        book["marks"][bday] = bon
                    body = {"ok": True, "day": bday, "bookmarked": bon,
                            "snapshot": make_book(bday),
                            "line": "给这页折了个角。" if bon else "折角展平了。"}
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/pet/weekbook":
                    week["gets"] += 1
                    if week.get("fail_next", 0) > 0:
                        week["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    eq = parse_qs(u.query).get("end", [""])[0]
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_week(eq), ensure_ascii=False))
                elif u.path == "/api/pet/etiquette":
                    eti["gets"] += 1
                    if eti.get("fail_next", 0) > 0:
                        eti["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_etiquette(), ensure_ascii=False))
                elif u.path == "/api/pet/etiquette/rule":
                    eti["posts"] += 1
                    try:
                        payload = json.loads(route.request.post_data or "{}")
                    except Exception:
                        payload = {}
                    eti["last_post"] = payload
                    if eti.get("rule_fail_next", 0) > 0:
                        eti["rule_fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    sc = str(payload.get("scene") or "")
                    md = str(payload.get("mode") or "")
                    if sc not in eti["rules"] or md not in ("yield", "quiet", "free"):
                        route.fulfill(status=400, content_type="application/json",
                                      body=json.dumps({"detail": "bad rule"}))
                        return
                    eti["rules"][sc] = md
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_etiquette(), ensure_ascii=False))
                elif u.path == "/api/pet/quiet":
                    quiet["gets"] += 1
                    if quiet.get("fail_get", 0) > 0:
                        quiet["fail_get"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_quiet(), ensure_ascii=False))
                elif u.path == "/api/pet/quiet/start":
                    quiet["start_posts"] += 1
                    try:
                        payload = json.loads(route.request.post_data or "{}")
                    except Exception:
                        payload = {}
                    quiet["last_action"] = payload
                    if quiet.get("fail_action", 0) > 0:
                        quiet["fail_action"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    try:
                        mn = int(payload.get("minutes"))
                    except Exception:
                        mn = 0
                    if mn not in (30, 60, 120):
                        route.fulfill(status=400, content_type="application/json",
                                      body=json.dumps({"detail": "minutes must be one of 30, 60, 120"}))
                        return
                    quiet["phase"] = "quiet"
                    quiet["minutes"] = mn
                    quiet["ended_minutes"] = 0
                    quiet["until"] = 1797814800000 + mn * 60000
                    quiet["ended_at"] = 0
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_quiet(), ensure_ascii=False))
                elif u.path == "/api/pet/quiet/stop":
                    quiet["stop_posts"] += 1
                    quiet["last_action"] = {}
                    if quiet.get("fail_action", 0) > 0:
                        quiet["fail_action"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    if quiet.get("phase") == "quiet":
                        quiet["ended_minutes"] = int(quiet.get("minutes") or 0)
                        quiet["ended_at"] = 1797814800000 + 1000
                        quiet["phase"] = "ended"
                        quiet["minutes"] = 0
                        quiet["until"] = 0
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_quiet(), ensure_ascii=False))
                elif u.path == "/api/pet/grace":
                    grace["gets"] += 1
                    if grace.get("fail_get", 0) > 0:
                        grace["fail_get"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_grace(), ensure_ascii=False))
                elif u.path == "/api/pet/grace/away":
                    grace["away_posts"] += 1
                    try:
                        payload = json.loads(route.request.post_data or "{}")
                    except Exception:
                        payload = {}
                    grace["last_action"] = payload
                    if grace.get("fail_action", 0) > 0:
                        grace["fail_action"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    try:
                        d = int(payload.get("days"))
                    except Exception:
                        d = 0
                    if d not in (1, 3, 7):
                        route.fulfill(status=400, content_type="application/json",
                                      body=json.dumps({"detail": "days must be one of 1, 3, 7"}))
                        return
                    grace["phase"] = "away"
                    grace["days"] = d
                    grace["started_at"] = GRACE_T0
                    grace["until"] = GRACE_T0 + d * 86400000
                    grace["returned_at"] = 0
                    grace["returned_days"] = 0
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_grace(), ensure_ascii=False))
                elif u.path == "/api/pet/grace/back":
                    grace["back_posts"] += 1
                    grace["last_action"] = {}
                    if grace.get("fail_action", 0) > 0:
                        grace["fail_action"] -= 1
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "mock boom"}))
                        return
                    if grace.get("phase") == "away":
                        grace["returned_days"] = int(grace.get("days") or 0)
                        grace["returned_at"] = 1797825600000
                        grace["phase"] = "returned"
                        grace["days"] = 0
                        grace["started_at"] = 0
                        grace["until"] = 0
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(make_grace(), ensure_ascii=False))
                elif u.path == "/api/focus/session":
                    if route.request.method != "POST":
                        route.continue_()
                        return
                    if life.get("focus_fail_next", 0) > 0:
                        life["focus_fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    try:
                        minutes = int(json.loads(route.request.post_data or "{}").get("minutes", 25))
                    except Exception:
                        minutes = 25
                    if minutes <= 0:
                        life["focus"] = {"on": False, "minutes": int((life["focus"] or {}).get("minutes") or 25),
                                         "left_sec": 0, "left_min": 0, "done_pending": False, "until": 0}
                    else:
                        life["focus"] = {"on": True, "minutes": minutes, "left_sec": minutes * 60,
                                         "left_min": minutes, "done_pending": False,
                                         "until": int(time.time() * 1000) + minutes * 60000}
                    body = {"ok": True, **life["focus"]}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
                elif u.path == "/api/focus/session/ack":
                    life["focus"] = {"on": False, "minutes": int((life["focus"] or {}).get("minutes") or 25),
                                     "left_sec": 0, "left_min": 0, "done_pending": False, "until": 0}
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
                elif u.path == "/api/settings":
                    raw = route.request.post_data or ""
                    if route.request.method == "POST" and "ui.rituals" in raw:
                        try:
                            patch = json.loads(raw).get("patch") or {}
                            val = str(patch.get("ui.rituals", "1")).lower()
                            life["ritual_enabled"] = val not in ("0", "false", "off", "no", "")
                        except Exception:
                            pass
                        route.fulfill(status=200, content_type="application/json",
                                      body=json.dumps({"ok": True}, ensure_ascii=False))
                    else:
                        route.continue_()
                else:
                    route.continue_()

            pet.route("**/api/weather", pet_route)
            pet.route("**/api/petpack*", pet_route)
            pet.route("**/api/music/now*", pet_route)
            pet.route("**/api/music/control", pet_route)
            pet.route("**/api/pet/micro-life*", pet_route)
            pet.route("**/api/pet/micro-life/nudge", pet_route)
            pet.route("**/api/pet/curiosity*", pet_route)
            pet.route("**/api/pet/curiosity/walk", pet_route)
            pet.route("**/api/pet/daybook*", pet_route)
            pet.route("**/api/pet/daybook/bookmark", pet_route)
            pet.route("**/api/pet/weekbook*", pet_route)
            pet.route("**/api/pet/etiquette*", pet_route)
            pet.route("**/api/pet/etiquette/rule", pet_route)
            pet.route("**/api/pet/grace*", pet_route)
            pet.route("**/api/pet/grace/away", pet_route)
            pet.route("**/api/pet/grace/back", pet_route)
            pet.route("**/api/pet/quiet*", pet_route)
            pet.route("**/api/pet/quiet/start", pet_route)
            pet.route("**/api/pet/quiet/stop", pet_route)
            pet.route("**/api/focus/session*", pet_route)
            pet.route("**/api/focus/session/ack", pet_route)
            pet.route("**/api/settings", pet_route)
            pet.goto(base + "/mini.html", wait_until="domcontentloaded", timeout=30000)
            pet.wait_for_function("() => window.__miniUiState && window.__miniState && document.getElementById('pet').complete", timeout=15000)
            pet.wait_for_timeout(700)

            # M1 正常态只有桌宠
            m1 = pet.evaluate("""() => {
              const cs = getComputedStyle(document.body);
              const r = document.getElementById('petWrap').getBoundingClientRect();
              const pr = document.getElementById('pet');
              return {bg: cs.backgroundColor, htmlBg: getComputedStyle(document.documentElement).backgroundColor,
                      menuHidden: document.getElementById('petMenu').hidden,
                      cardHidden: document.getElementById('miniCard').hidden,
                      bubbleHidden: document.getElementById('petBubble').hidden,
                      hasBubbles: !!document.getElementById('bubbles'), hasComposer: !!document.getElementById('composer'),
                      hasBar: !!document.getElementById('bar'),
                      wrapTitle: document.getElementById('petWrap').getAttribute('title'),
                      talking: document.getElementById('petWrap').classList.contains('talking'),
                      petWrap: [r.left, r.top, r.width, r.height], petSize: [pr.offsetWidth, pr.offsetHeight],
                      petSrc: pr.getAttribute('src'),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m1"] = m1
            ck("M1_pet_only_default", m1["bg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m1["htmlBg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m1["menuHidden"] and m1["cardHidden"] and m1["bubbleHidden"] and not m1["talking"]
               and m1["wrapTitle"] is None
               and not m1["hasBubbles"] and not m1["hasComposer"] and not m1["hasBar"]
               and m1["petSize"] == [190, 190] and m1["overflow"] <= 1, m1)
            raw_pet = SHOT / f"raw_pet_only_{args.tag}.png"
            pet.screenshot(path=str(raw_pet), omit_background=True)
            composite_pet(raw_pet, SHOT / f"k334_pet_only_{args.tag}.png")

            # M2 点击穿透：在桌宠上接管、空白处忽略
            pet.mouse.move(5, 5)
            pet.mouse.move(150, 300)
            pet.wait_for_timeout(120)
            calls_a = pet.evaluate("() => window.__calls.slice()")
            pet.mouse.move(5, 5)
            pet.wait_for_timeout(120)
            calls_b = pet.evaluate("() => window.__calls.slice()")
            info["m2"] = {"on_pet": calls_a[-1] if calls_a else None, "blank": calls_b[-1] if calls_b else None}
            ck("M2_click_through_hotzone",
               calls_a and calls_a[-1] == ["ignore", False] and calls_b and calls_b[-1] == ["ignore", True],
               info["m2"])

            # M3 单击桌宠弹菜单
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            m3 = pet.evaluate("""() => {
              const mr = document.getElementById('petMenu').getBoundingClientRect();
              const pr = document.getElementById('petWrap').getBoundingClientRect();
              return {
                items: Array.prototype.map.call(document.querySelectorAll('#petMenu button'), function (b) { return b.textContent.trim(); }),
                hidden: document.getElementById('petMenu').hidden,
                menuBottom: mr.bottom, petTop: pr.top,
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                calls: window.__calls.slice()
              };
            }""")
            info["m3"] = m3
            want_items = ["打开对话框", "听歌控制", "提醒喝水", "今日天气", "场合礼仪", "今天的小事", "小发现", "歇一歇", "回到房间", "收进托盘"]
            ck("M3_click_pet_opens_menu", not m3["hidden"] and len(m3["items"]) == 10
               and all(w in " ".join(m3["items"]) for w in want_items)
               and m3["menuBottom"] <= m3["petTop"] + 1 and m3["overflow"] <= 1
               and ["dragStart"] in m3["calls"] and ["dragEnd"] in m3["calls"], m3)
            raw_menu = SHOT / f"raw_menu_{args.tag}.png"
            pet.screenshot(path=str(raw_menu), omit_background=True)
            composite_pet(raw_menu, SHOT / f"k334_pet_menu_{args.tag}.png")

            # 再点一次桌宠关闭菜单
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => document.getElementById('petMenu').hidden", timeout=4000)

            # M4 拖动不误弹菜单
            pet.evaluate("() => { window.__calls = []; }")
            pet.mouse.move(150, 300)
            pet.mouse.down()
            pet.mouse.move(174, 314, steps=4)
            pet.mouse.up()
            pet.wait_for_timeout(150)
            m4 = pet.evaluate("() => ({calls: window.__calls.slice(), menuHidden: document.getElementById('petMenu').hidden})")
            info["m4"] = m4
            ck("M4_drag_moves_without_menu",
               ["dragStart"] in m4["calls"] and ["dragMove"] in m4["calls"] and ["dragEnd"] in m4["calls"]
               and m4["menuHidden"], m4)

            # M5 菜单 -> 打开对话框（含 K345 未读红点：对话窗不在前台时收到新消息标红，点开即清；在前台不标）
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '0'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '新消息来啦', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_function("() => window.__miniUnreadState && window.__miniUnreadState().count === 1 && window.__miniUnreadState().dot === true", timeout=3000)
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            m5_unread = pet.evaluate("() => ({state: window.__miniUnreadState(), cls: document.getElementById('miChat').className, text: document.getElementById('miChatTxt').textContent, aria: document.getElementById('miChat').getAttribute('aria-label')})")
            pet.evaluate("() => { window.__calls = []; }")
            pet.locator("#miChat").click()
            pet.wait_for_timeout(120)
            m5 = pet.evaluate("() => ({calls: window.__calls.slice(), menuHidden: document.getElementById('petMenu').hidden, unread: window.__miniUnreadState(), text: document.getElementById('miChatTxt').textContent})")
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '1'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '在对话窗里看到的消息', at: Date.now(), emotion: 'calm'})}));
            }""")
            pet.wait_for_timeout(150)
            m5_focused = pet.evaluate("() => window.__miniUnreadState()")
            m5["unread_before"] = m5_unread
            m5["focused"] = m5_focused
            info["m5"] = m5
            ck("M5_menu_open_chat_bridge", ["showChat"] in m5["calls"] and m5["menuHidden"]
               and m5_unread["state"]["count"] == 1 and m5_unread["state"]["dot"] is True
               and "has-unread" in m5_unread["cls"]
               and m5_unread["text"] == "打开对话框（1）" and "1 条未读" in m5_unread["aria"]
               and m5["text"] == "打开对话框"
               and m5["unread"]["count"] == 0 and m5["unread"]["dot"] is False
               and m5_focused["count"] == 0 and m5_focused["dot"] is False, m5)

            # M6 天气：未设城市
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWeather").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('miniCard').textContent.includes('还没设置城市')", timeout=5000)
            m6 = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              menuHidden: document.getElementById('petMenu').hidden,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m6"] = m6
            ck("M6_weather_no_city_guide", m6["title"] == "今日天气" and "还没设置城市" in m6["body"]
               and "回主窗口设置" in m6["acts"] and m6["menuHidden"] and m6["overflow"] <= 1, m6)
            raw_w6 = SHOT / f"raw_weather_nocity_{args.tag}.png"
            pet.screenshot(path=str(raw_w6), omit_background=True)
            composite_pet(raw_w6, SHOT / f"k334_weather_nocity_{args.tag}.png")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)

            # M7 天气：有数据 + 卡片热区
            weather["mode"] = "ok"
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWeather").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .wx-temp')", timeout=5000)
            m7 = pet.evaluate("""() => {
              const c = document.getElementById('miniCard').getBoundingClientRect();
              return {title: document.getElementById('mcTitle').textContent,
                      body: document.getElementById('mcBody').textContent,
                      temp: document.querySelector('#miniCard .wx-temp').textContent,
                      desc: document.querySelector('#miniCard .wx-desc').textContent,
                      acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                      cardRect: [c.left, c.top, c.width, c.height],
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m7"] = m7
            ck("M7_weather_ok_card", m7["title"] == "今日天气" and "合肥" in m7["body"] and "晴" in m7["body"]
               and m7["temp"] == "12°" and "湿度 45%" in m7["body"] and "刷新" in m7["acts"]
               and m7["overflow"] <= 1, m7)
            # 鼠标从空白处移到卡片上：点击穿透应重新接管
            pet.mouse.move(5, 5)
            pet.wait_for_timeout(100)
            cx = m7["cardRect"][0] + 120
            cy = m7["cardRect"][1] + 40
            pet.evaluate("() => { window.__calls = []; }")
            pet.mouse.move(cx, cy)
            pet.wait_for_timeout(120)
            card_ignore = pet.evaluate("() => window.__calls.slice(-1)[0] || null")
            info["m7_hot"] = card_ignore
            ck("M7b_card_is_hotzone", card_ignore == ["ignore", False], card_ignore)
            raw_w7 = SHOT / f"raw_weather_ok_{args.tag}.png"
            pet.screenshot(path=str(raw_w7), omit_background=True)
            composite_pet(raw_w7, SHOT / f"k334_weather_ok_{args.tag}.png")
            # M7f K342 天气卡「更新于 + 自动刷新」：静默刷新换成多云 15°；关卡片清掉定时器
            m7_updated = pet.evaluate("() => (document.querySelector('#miniCard .wx-updated') || {}).textContent || ''")
            gets_w0 = weather["gets"]
            weather["mode"] = "ok2"
            pet.evaluate("() => window.__miniPollWeather()")
            pet.wait_for_function("() => document.querySelector('#miniCard .wx-temp') && document.querySelector('#miniCard .wx-temp').textContent === '15°' && document.querySelector('#miniCard .wx-desc').textContent.includes('多云')", timeout=5000)
            m7f_ui = pet.evaluate("""() => ({
              temp: document.querySelector('#miniCard .wx-temp').textContent,
              desc: document.querySelector('#miniCard .wx-desc').textContent,
              meta: document.querySelector('#miniCard .wx-meta').textContent,
              updated: (document.querySelector('#miniCard .wx-updated') || {}).textContent || '',
              timer: window.__miniWeatherState().hasTimer,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            # M7h K352 手动刷新失败保留上次天气并给说明，不清空卡片
            weather["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => { const s = document.querySelector('#miniCard .wx-stale'); return s && s.textContent.includes('刚才没刷到'); }", timeout=4000)
            m7h = pet.evaluate("""() => ({
              temp: (document.querySelector('#miniCard .wx-temp') || {}).textContent || '',
              desc: (document.querySelector('#miniCard .wx-desc') || {}).textContent || '',
              stale: (document.querySelector('#miniCard .wx-stale') || {}).textContent || '',
              staleCount: document.querySelectorAll('#miniCard .wx-stale').length,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m7h"] = m7h
            ck("M7h_weather_refresh_failure_keeps_last",
               m7h["temp"] == "15°" and "多云" in m7h["desc"] and "刚才没刷到" in m7h["stale"]
               and m7h["staleCount"] == 1 and "刷新" in m7h["acts"] and m7h["overflow"] <= 1, m7h)
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            timer_after = pet.evaluate("() => window.__miniWeatherState().hasTimer")
            m7f = {"updated": m7_updated, "ui": m7f_ui, "gets": weather["gets"] - gets_w0, "timer_after": timer_after}
            info["m7f"] = m7f
            ck("M7f_weather_updated_line_and_auto_refresh",
               "更新于 " in m7_updated and "每 5 分钟自动刷新" in m7_updated
               and m7f_ui["temp"] == "15°" and "多云" in m7f_ui["desc"] and "湿度 60%" in m7f_ui["meta"]
               and "更新于 " in m7f_ui["updated"] and m7f_ui["timer"] is True
               and m7f["gets"] >= 1 and timer_after is False and m7f_ui["overflow"] <= 1, m7f)

            # M7c 听歌控制：无会话引导
            music["mode"] = "none"
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miMusic").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcBody').textContent.includes('现在没有正在播放的音乐')", timeout=5000)
            m7c = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              menuHidden: document.getElementById('petMenu').hidden,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m7c"] = m7c
            ck("M7c_music_no_session", m7c["title"] == "听歌控制" and "现在没有正在播放的音乐" in m7c["body"]
               and "刷新" in m7c["acts"] and m7c["menuHidden"] and m7c["overflow"] <= 1, m7c)

            # M7d 听歌控制：播放中显示歌名/歌手/软件，上一首/暂停/下一首真实 POST
            music.update(mode="playing", title="晴天", artist="周杰伦", app="QQMusic.exe", playing=True)
            music["actions"] = []
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-title') && document.querySelector('#miniCard .mu-title').textContent.includes('晴天')", timeout=5000)
            m7d0 = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              song: document.querySelector('#miniCard .mu-title').textContent,
              sub: document.querySelector('#miniCard .mu-sub').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })
            })""")
            raw_m = SHOT / f"raw_music_card_{args.tag}.png"
            pet.screenshot(path=str(raw_m), omit_background=True)
            composite_pet(raw_m, SHOT / f"k334_music_card_{args.tag}.png")
            pet.locator("#mcActs button", has_text="下一首").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-title') && document.querySelector('#miniCard .mu-title').textContent.includes('稻香')", timeout=5000)
            m7d1 = pet.evaluate("""() => ({song: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent})""")
            pet.locator("#mcActs button", has_text="暂停").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('已暂停')", timeout=5000)
            m7d2 = pet.evaluate("""() => ({state: document.querySelector('#miniCard .mu-state').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m7d = {"initial": m7d0, "after_next": m7d1, "after_pause": m7d2, "actions": music["actions"]}
            info["m7d"] = m7d
            ck("M7d_music_controls", m7d0["title"] == "听歌控制" and "晴天" in m7d0["song"]
               and "周杰伦" in m7d0["sub"] and "QQMusic.exe" in m7d0["sub"]
               and all(any(w in a for a in m7d0["acts"]) for w in ["上一首", "暂停", "下一首", "刷新"])
               and "稻香" in m7d1["song"] and "正在播放" in m7d1["state"]
               and "已暂停" in m7d2["state"] and any("播放" in a for a in m7d2["acts"])
               and m7d["actions"] == ["next", "toggle"] and m7d2["overflow"] <= 1, m7d)

            # M7g K346 听歌控制：请求中按钮禁用防连点；控制失败保留当前歌曲并给提示，按钮恢复可点
            pet.evaluate("""() => {
              const orig = window.fetch;
              window.__origFetch = orig;
              window.__releaseControl = null;
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/music/control') >= 0) {
                  return new Promise(function (resolve) {
                    window.__releaseControl = function () {
                      resolve(new Response(JSON.stringify({ok: true, action: 'toggle', performed: true,
                        now: {ok: true, supported: true, has_session: true, playing: true, status: 'playing',
                              title: '稻香', artist: '周杰伦', app: 'QQMusic.exe', at: 0}}),
                        {status: 200, headers: {'Content-Type': 'application/json'}}));
                    };
                  });
                }
                return orig.apply(this, arguments);
              };
            }""")
            pet.locator("#mcActs button", has_text="播放").click()
            pet.wait_for_function("() => window.__miniMusicState().busy === true", timeout=3000)
            m7g_busy = pet.evaluate("""() => ({state: window.__miniMusicState(),
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => window.__releaseControl && window.__releaseControl()")
            pet.wait_for_function("() => window.__miniMusicState().busy === false && document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('正在播放')", timeout=4000)
            m7g_after = pet.evaluate("""() => ({state: window.__miniMusicState(),
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => { window.fetch = window.__origFetch; }")
            cp0 = music["control_posts"]
            music["fail_next"] = 1
            pet.locator("#mcActs button", has_text="下一首").click()
            pet.wait_for_function("() => { const n = document.querySelector('#miniCard .mu-note'); return n && n.textContent.includes('刚才没切成'); }", timeout=4000)
            m7g_fail = pet.evaluate("""() => ({title: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent,
              note: document.querySelector('#miniCard .mu-note').textContent,
              busy: window.__miniMusicState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m7g = {"busy": m7g_busy, "after": m7g_after, "fail": m7g_fail,
                   "control_posts": music["control_posts"] - cp0, "fail_left": music["fail_next"]}
            info["m7g"] = m7g
            ck("M7g_music_busy_disable_and_error_keep",
               all(m7g_busy["disabled"]) and m7g_busy["state"]["busy"] is True
               and not any(m7g_after["disabled"]) and m7g_after["state"]["busy"] is False
               and "稻香" in m7g_fail["title"] and "正在播放" in m7g_fail["state"]
               and "刚才没切成" in m7g_fail["note"] and m7g_fail["busy"] is False
               and not any(m7g_fail["disabled"]) and m7g["control_posts"] >= 1
               and m7g["fail_left"] == 0 and m7g_fail["overflow"] <= 1, m7g)

            # M7e K338 听歌卡自动跟随外部切歌/暂停；关卡片后停止轮询
            gets_before = music["now_gets"]
            music.update(mode="playing", title="七里香", artist="周杰伦", app="QQMusic.exe", playing=False)
            pet.wait_for_function("() => { const t = document.querySelector('#miniCard .mu-title'); return t && t.textContent.includes('七里香') && document.querySelector('#miniCard .mu-state') && document.querySelector('#miniCard .mu-state').textContent.includes('已暂停'); }", timeout=9000)
            gets_auto = music["now_gets"]
            m7e_auto = pet.evaluate("""() => ({song: document.querySelector('#miniCard .mu-title').textContent,
              state: document.querySelector('#miniCard .mu-state').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            gets_closed = music["now_gets"]
            pet.wait_for_timeout(5600)
            gets_after = music["now_gets"]
            m7e = {"auto": m7e_auto, "gets_before": gets_before, "gets_auto": gets_auto,
                   "gets_closed": gets_closed, "gets_after": gets_after}
            info["m7e"] = m7e
            ck("M7e_music_auto_sync_and_stop",
               "七里香" in m7e_auto["song"] and "已暂停" in m7e_auto["state"]
               and any("播放" in a for a in m7e_auto["acts"])
               and gets_auto > gets_before and gets_after == gets_closed, m7e)
            music.update(title="晴天", playing=True)

            # M8 喝水提醒：真实后端 /api/pet/reminders/* + /api/settings
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWater").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcBody').textContent.includes('定时提醒还没开')", timeout=5000)
            w0 = pet.evaluate("() => ({title: document.getElementById('mcTitle').textContent, body: document.getElementById('mcBody').textContent, acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})")
            info["m8_disabled"] = w0
            ck("M8a_water_card_disabled", w0["title"] == "提醒喝水" and "定时提醒还没开" in w0["body"]
               and "开启定时提醒" in w0["acts"] and "我现在喝过啦" in w0["acts"], w0)

            pet.locator("#mcActs button", has_text="开启定时提醒").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('已开启喝水提醒') && document.getElementById('mcBody').textContent.includes('60 分钟')", timeout=5000)
            w1 = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})")
            st1 = get_json(base + "/api/pet/reminders/status")
            water_item = [x for x in st1.get("items", []) if x.get("kind") == "water"][0]
            info["m8_enabled"] = {"ui": w1, "setting": s.get("reminder.water_on"), "status": water_item}
            ck("M8b_water_enable_timer", str(s.get("reminder.water_on")).lower() in ("1", "true", "on")
               and "60 分钟" in w1["body"] and "10 分钟后再提醒" in w1["acts"] and "关闭定时" in w1["acts"]
               and "下次提醒：" in w1["body"] and re.search(r"下次提醒：\d{2}:\d{2}", w1["body"]) is not None
               and water_item.get("enabled") is True and water_item.get("next_at", 0) > int(time.time() * 1000), info["m8_enabled"])
            raw_w8 = SHOT / f"raw_water_enabled_{args.tag}.png"
            pet.screenshot(path=str(raw_w8), omit_background=True)
            composite_pet(raw_w8, SHOT / f"k334_water_card_{args.tag}.png")

            pet.locator("#mcActs button", has_text="我现在喝过啦").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('喝过啦')", timeout=5000)
            st2 = get_json(base + "/api/pet/reminders/status")
            wi2 = [x for x in st2.get("items", []) if x.get("kind") == "water"][0]
            info["m8_ack"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi2}
            ck("M8c_water_ack_restarts", "喝过啦" in info["m8_ack"]["ui"] and "上次喝过：" in info["m8_ack"]["ui"]
               and re.search(r"上次喝过：\d{2}:\d{2}", info["m8_ack"]["ui"]) is not None
               and wi2.get("pending") is False
               and int(wi2.get("last_done_at", 0)) > 0 and int(wi2.get("next_at", 0)) > int(time.time() * 1000), info["m8_ack"])

            pet.locator("#mcActs button", has_text="10 分钟后再提醒").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('10 分钟后再提醒你')", timeout=5000)
            st3 = get_json(base + "/api/pet/reminders/status")
            wi3 = [x for x in st3.get("items", []) if x.get("kind") == "water"][0]
            info["m8_snooze"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "item": wi3}
            ck("M8d_water_snooze", "10 分钟后再提醒你" in info["m8_snooze"]["ui"] and "下次提醒：" in info["m8_snooze"]["ui"]
               and wi3.get("pending") is True
               and int(wi3.get("snooze_until", 0)) > int(time.time() * 1000), info["m8_snooze"])

            # M8f K351 喝水卡打开期间自动刷新（30 秒轮询；这里用可见入口触发静默刷新）且关卡片清定时器
            before_f = pet.evaluate("() => document.getElementById('mcBody').textContent")
            wi_before = [x for x in get_json(base + "/api/pet/reminders/status").get("items", []) if x.get("kind") == "water"][0]
            pet.evaluate("() => fetch('/api/pet/reminders/ack', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({kind:'water'})}).then(function(r){return r.json();})")
            pet.evaluate("() => window.__miniWaterRefresh()")
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.indexOf('10 分钟后再提醒你') < 0 && document.getElementById('mcBody').textContent.includes('上次喝过：')", timeout=5000)
            after_f = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, state: window.__miniWaterState(), overflow: document.documentElement.scrollWidth - window.innerWidth})")
            wi_after = [x for x in get_json(base + "/api/pet/reminders/status").get("items", []) if x.get("kind") == "water"][0]
            m8f = {"before": before_f, "after": after_f, "last_before": wi_before.get("last_done_at"),
                   "last_after": wi_after.get("last_done_at")}
            info["m8f"] = m8f
            ck("M8f_water_auto_refresh_while_open",
               "10 分钟后再提醒你" in before_f and "上次喝过：" in after_f["body"]
               and after_f["state"]["hasTimer"] is True and after_f["overflow"] <= 1
               and int(wi_after.get("last_done_at", 0)) > int(wi_before.get("last_done_at", 0)), m8f)

            # M8h K354 喝水操作请求中按钮禁用防连点，完成恢复
            st_now = get_json(base + "/api/pet/reminders/status")
            pet.evaluate("""(st) => {
              const orig = window.fetch;
              window.__origFetchW = orig;
              window.__waterRelease = null;
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/pet/reminders/ack') >= 0) {
                  return new Promise(function (resolve) {
                    window.__waterRelease = function () {
                      resolve(new Response(JSON.stringify(st), {status: 200, headers: {'Content-Type': 'application/json'}}));
                    };
                  });
                }
                return orig.apply(this, arguments);
              };
            }""", st_now)
            pet.locator("#mcActs button", has_text="我现在喝过啦").click()
            pet.wait_for_function("() => window.__miniWaterState().busy === true", timeout=3000)
            m8h_busy = pet.evaluate("""() => ({busy: window.__miniWaterState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => window.__waterRelease && window.__waterRelease()")
            pet.wait_for_function("() => window.__miniWaterState().busy === false && document.getElementById('mcBody').textContent.includes('喝过啦')", timeout=4000)
            m8h_after = pet.evaluate("""() => ({busy: window.__miniWaterState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            pet.evaluate("() => { window.fetch = window.__origFetchW; }")
            m8h = {"busy": m8h_busy, "after": m8h_after}
            info["m8h"] = m8h
            ck("M8h_water_busy_disables_buttons",
               m8h_busy["busy"] is True and len(m8h_busy["disabled"]) >= 2 and all(m8h_busy["disabled"])
               and m8h_after["busy"] is False and not any(m8h_after["disabled"])
               and m8h_after["overflow"] <= 1, m8h)

            pet.locator("#mcActs button", has_text="关闭定时").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('已关闭定时喝水提醒')", timeout=5000)
            info["m8_disable"] = {"ui": pet.evaluate("() => document.getElementById('mcBody').textContent"), "setting": s.get("reminder.water_on")}
            ck("M8e_water_disable_timer", "已关闭定时喝水提醒" in info["m8_disable"]["ui"]
               and str(s.get("reminder.water_on", "")).strip().lower() in ("0", "false", "off", ""), info["m8_disable"])
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            info["m8_timer_after_close"] = pet.evaluate("() => window.__miniWaterState().hasTimer")
            ck("M8g_water_timer_stops_on_close", info["m8_timer_after_close"] is False, info["m8_timer_after_close"])

            # ---------- 侧栏对话窗 ----------
            chat_msgs = [
                {"role": "assistant", "content": "今天也要记得喝水呀。", "seq": 1, "bracket": "", "emotion": "happy"},
                {"role": "user", "content": "我在呢", "seq": 2},
            ]
            chat_state = {"settings_posts": [], "auto_play": False, "fail_next": 0, "message_posts": 0, "work_gets": 0,
                          "history_fail": 0, "current_fail": 0, "msg_gets": 0,
                          "work": {"enabled": True, "state": "idle", "label": "", "title": "",
                                   "status_label": "", "task_id": "", "nickname": ""}}

            chat = ctx.new_page()
            chat.on("pageerror", lambda e: errs.append("chat:" + str(e)))
            chat.add_init_script(MOCK_CHAT)
            chat.set_viewport_size({"width": 344, "height": 470})

            def chat_route(route):
                u = urlparse(route.request.url)
                path = u.path
                method = route.request.method
                if path == "/api/settings/profile":
                    body = {"bot_nickname": "汤圆", "bot_avatar": ""}
                elif path == "/api/settings":
                    if method == "POST":
                        data = json.loads(route.request.post_data or "{}")
                        chat_state["settings_posts"].append(data)
                        if "voice.autoplay" in (data.get("patch") or {}):
                            chat_state["auto_play"] = bool(data["patch"]["voice.autoplay"])
                        body = {"ok": True}
                    else:
                        body = {"values": {"voice.autoplay": chat_state["auto_play"]}}
                elif path == "/api/session/current":
                    if chat_state.get("current_fail", 0) > 0:
                        chat_state["current_fail"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    body = {"session_id": "k334-s1"}
                elif path == "/api/pet/work-status":
                    chat_state["work_gets"] += 1
                    body = chat_state["work"]
                elif path.startswith("/api/session/k334-s1/messages"):
                    chat_state["msg_gets"] += 1
                    if chat_state.get("history_fail", 0) > 0:
                        chat_state["history_fail"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    body = {"messages": chat_msgs[-8:]}
                elif path == "/api/message" and method == "POST":
                    chat_state["message_posts"] += 1
                    if chat_state.get("fail_next", 0) > 0:
                        chat_state["fail_next"] -= 1
                        route.fulfill(status=500, content_type="application/json", body="{}")
                        return
                    data = json.loads(route.request.post_data or "{}")
                    chat_msgs.append({"role": "user", "content": data.get("content", ""), "seq": 3})
                    reply = {"role": "assistant", "content": "收到啦，我陪你聊会儿。", "seq": 4,
                             "bracket": "", "emotion": "happy", "audio": ""}
                    chat_msgs.append(reply)
                    body = {"ok": True, "reply": reply}
                else:
                    route.continue_()
                    return
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

            chat.route("**/api/**", chat_route)
            chat.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat.wait_for_function("() => window.__miniChatState && window.__miniChatState().rows === 2 && window.__miniChatState().title === '汤圆'", timeout=10000)
            m9 = chat.evaluate("""() => ({
              state: window.__miniChatState(),
              hasPet: !!document.querySelector('#petWrap, #pet, #petVid'),
              composerVisible: !!document.querySelector('#composer') && getComputedStyle(document.getElementById('composer')).display !== 'none',
              barTitle: document.getElementById('bar').textContent.replace(/\\s+/g, ' ').trim(),
              work: window.__miniChatState().work,
              overflow: document.documentElement.scrollWidth - window.innerWidth,
              bg: getComputedStyle(document.body).backgroundColor
            })""")
            info["m9"] = m9
            ck("M9_chat_panel_standalone", not m9["hasPet"] and m9["composerVisible"]
               and m9["state"]["rows"] == 2 and "今天也要记得喝水呀。" in m9["state"]["bubbles"]
               and m9["work"]["hidden"] is True and m9["overflow"] <= 1 and m9["bg"] != "rgba(0, 0, 0, 0)", m9)

            chat.locator("#inp").fill("在吗")
            chat.locator("#inp").press("Enter")
            chat.wait_for_function("() => window.__miniChatState().rows === 4 && window.__miniChatState().bubbles.includes('收到啦，我陪你聊会儿。')", timeout=8000)
            m10 = chat.evaluate("() => ({state: window.__miniChatState(), say: localStorage.getItem('deskpet.mini.say')})")
            info["m10"] = {"rows": m10["state"]["rows"], "bubbles": m10["state"]["bubbles"], "say": m10["say"]}
            ck("M10_chat_send_reply_and_broadcast", m10["state"]["rows"] == 4 and m10["say"]
               and "收到啦，我陪你聊会儿。" in m10["say"], info["m10"])
            chat_shot = SHOT / f"k334_chat_panel_{args.tag}.png"
            chat.screenshot(path=str(chat_shot))
            composite_desktop(raw_pet, chat_shot, SHOT / f"k334_side_by_side_{args.tag}.png")

            # M10b K337 工作台状态条：待审批高亮→点条回房间；进行中；关闭后隐藏
            def read_work():
                return chat.evaluate("""() => ({
                  hidden: document.getElementById('workStrip').hidden,
                  cls: document.getElementById('workStrip').className,
                  label: document.getElementById('workLabel').textContent,
                  chip: document.getElementById('workChip').textContent,
                  chipHidden: document.getElementById('workChip').hidden,
                  time: document.getElementById('workTime').textContent,
                  timeHidden: document.getElementById('workTime').hidden,
                  title: document.getElementById('workTitle').textContent,
                  tip: document.getElementById('workStrip').title,
                  work: window.__miniChatState().work,
                  overflow: document.documentElement.scrollWidth - window.innerWidth
                })""")
            chat_state["work"] = {"enabled": True, "state": "waiting", "label": "小布等你点一下",
                                  "title": "整理本周周报并生成周报.md", "status_label": "待审批",
                                  "task_id": "t-wait", "nickname": "小布", "platform": "workbuddy",
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 32000,
                                  "waiting_count": 2, "working_count": 0,
                                  "active_items": [
                                    {"task_id": "t-wait", "title": "整理本周周报并生成周报.md", "nickname": "小布", "status": "waiting_approval", "status_label": "待审批"},
                                    {"task_id": "t-wait2", "title": "另一件等你确认的任务", "nickname": "小千", "status": "waiting_approval", "status_label": "待审批"}
                                  ]}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => !document.getElementById('workStrip').hidden && document.getElementById('workLabel').textContent === '小布等你点一下'", timeout=5000)
            w_wait = read_work()
            work_shot = SHOT / f"k334_chat_work_waiting_{args.tag}.png"
            chat.screenshot(path=str(work_shot))
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#workStrip").click()
            chat.wait_for_timeout(120)
            w_calls = chat.evaluate("() => window.__chatCalls.slice()")
            chat_state["work"] = {"enabled": True, "state": "working", "label": "小布正在干活",
                                  "title": "汇总今天的会议纪要", "status_label": "进行中",
                                  "task_id": "t-run", "nickname": "小布", "platform": "workbuddy",
                                  "platform_label": "WorkBuddy", "updated_at": 0, "elapsed_ms": 11000,
                                  "waiting_count": 0, "working_count": 3,
                                  "active_items": [
                                    {"task_id": "t-run", "title": "汇总今天的会议纪要", "nickname": "小布", "status": "running", "status_label": "进行中"},
                                    {"task_id": "t-run2", "title": "整理竞品对比表", "nickname": "小豆", "status": "running", "status_label": "进行中"}
                                  ]}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => document.getElementById('workLabel').textContent === '小布正在干活'", timeout=5000)
            w_run = read_work()
            chat_state["work"] = {"enabled": True, "state": "idle", "label": "", "title": "", "status_label": "", "task_id": "", "nickname": ""}
            chat.evaluate("() => window.__miniChatRefreshWork()")
            chat.wait_for_function("() => document.getElementById('workStrip').hidden", timeout=5000)
            w_idle = read_work()
            m10b = {"waiting": w_wait, "calls": w_calls, "working": w_run, "idle": w_idle}
            info["m10b"] = m10b
            ck("M10b_work_status_strip",
               w_wait["hidden"] is False and "st-waiting" in w_wait["cls"] and w_wait["chip"] == "待审批 2"
               and w_wait["time"] == "已用 32 秒" and w_wait["timeHidden"] is False
               and w_wait["title"] == "整理本周周报并生成周报.md" and "回房间处理" in w_wait["tip"]
               and "共 2 项待审批" in w_wait["tip"] and w_wait["work"].get("waiting_count") == 2
               and "还有 小千：另一件等你确认的任务" in w_wait["tip"]
               and w_wait["work"].get("active_items_count") == 2
               and "openRoom" in w_calls
               and w_run["hidden"] is False and "st-working" in w_run["cls"] and w_run["chip"] == "进行中 3"
               and w_run["time"] == "已用 11 秒" and "共 3 项进行中" in w_run["tip"]
               and "还有 小豆：整理竞品对比表" in w_run["tip"]
               and w_run["work"].get("working_count") == 3
               and w_run["title"] == "汇总今天的会议纪要"
               and w_idle["hidden"] is True and all(x["overflow"] <= 1 for x in (w_wait, w_run, w_idle)), m10b)

            # M10c K339 ↑/↓ 回捞历史输入（未发送草稿可恢复）
            inp_el = chat.locator("#inp")
            chat.evaluate("() => { window.__chatCalls = []; }")
            inp_el.fill("草稿别丢")
            inp_el.press("ArrowUp")
            h_up1 = inp_el.input_value()
            inp_el.press("ArrowDown")
            h_draft = inp_el.input_value()
            inp_el.fill("第二条")
            wg_before = chat_state["work_gets"]
            inp_el.press("Enter")
            chat.wait_for_function("() => window.__miniChatState().rows === 6 && window.__miniChatState().bubbles.includes('第二条')", timeout=8000)
            for _ in range(30):
                if chat_state["work_gets"] > wg_before:
                    break
                chat.wait_for_timeout(100)
            wg_after_send = chat_state["work_gets"]
            h_len = chat.evaluate("() => window.__miniChatState().historyLen")
            inp_el.press("ArrowUp"); h_up2 = inp_el.input_value()
            inp_el.press("ArrowUp"); h_up3 = inp_el.input_value()
            inp_el.press("ArrowDown"); h_down1 = inp_el.input_value()
            inp_el.press("ArrowDown"); h_down2 = inp_el.input_value()
            m10c = {"up1": h_up1, "draft": h_draft, "len": h_len, "up2": h_up2, "up3": h_up3,
                    "down1": h_down1, "down2": h_down2, "work_gets_before": wg_before,
                    "work_gets_after": wg_after_send, "overflow": chat.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")}
            info["m10c"] = m10c
            ck("M10c_input_history_recall",
               h_up1 == "在吗" and h_draft == "草稿别丢" and h_len == 2
               and h_up2 == "第二条" and h_up3 == "在吗" and h_down1 == "第二条" and h_down2 == ""
               and wg_after_send > wg_before and m10c["overflow"] <= 1, m10c)

            # M10d K340 发送失败给「再试一次」，点击原样重发、不重复气泡、成功清错误条
            chat_state["fail_next"] = 1
            posts_before = chat_state["message_posts"]
            inp_el.fill("这条会失败吗")
            inp_el.press("Enter")
            chat.wait_for_function("() => { const b = document.querySelector('.sys-retry .sys-btn'); return b && !window.__miniChatState().busy; }", timeout=10000)
            d_fail = chat.evaluate("""() => ({
              sys: (document.querySelector('.sys-retry') || {}).textContent || '',
              btn: (document.querySelector('.sys-retry .sys-btn') || {}).textContent || '',
              rows: window.__miniChatState().rows,
              typing: getComputedStyle(document.getElementById('typing')).display,
              sendDisabled: document.getElementById('send').disabled,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            chat.locator(".sys-retry .sys-btn").click()
            chat.wait_for_function("() => { const s = window.__miniChatState(); return !document.querySelector('.sys-retry') && s.rows === 8 && s.bubbles.filter(function (x) { return x.indexOf('收到啦') >= 0; }).length === 3; }", timeout=10000)
            d_ok = chat.evaluate("""() => ({
              rows: window.__miniChatState().rows,
              historyLen: window.__miniChatState().historyLen,
              bubbles: window.__miniChatState().bubbles,
              sysRetry: !!document.querySelector('.sys-retry'),
              userFailBubbles: window.__miniChatState().bubbles.filter(function (x) { return x === '这条会失败吗'; }).length,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            m10d = {"fail": d_fail, "ok": d_ok, "posts": chat_state["message_posts"] - posts_before}
            info["m10d"] = m10d
            ck("M10d_send_failure_retry",
               "没发出去" in d_fail["sys"] and d_fail["btn"] == "再试一次" and d_fail["typing"] == "none"
               and d_fail["sendDisabled"] is False and d_fail["overflow"] <= 1
               and d_ok["sysRetry"] is False and d_ok["historyLen"] == 3
               and d_ok["userFailBubbles"] == 1 and m10d["posts"] == 2
               and d_ok["overflow"] <= 1, m10d)

            # M10e K347 中文输入法组词中按 Enter / ↑ 不误发送、不抢历史
            posts_ime0 = chat_state["message_posts"]
            inp_el.fill("正在拼音")
            inp_el.evaluate("""el => {
              el.focus();
              el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', isComposing: true, keyCode: 229, bubbles: true, cancelable: true}));
              el.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp', code: 'ArrowUp', isComposing: true, keyCode: 229, bubbles: true, cancelable: true}));
            }""")
            chat.wait_for_timeout(250)
            m10e = chat.evaluate("""() => ({
              rows: window.__miniChatState().rows, busy: window.__miniChatState().busy,
              value: document.getElementById('inp').value,
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            m10e["posts"] = chat_state["message_posts"] - posts_ime0
            info["m10e"] = m10e
            ck("M10e_ime_composing_guard",
               m10e["value"] == "正在拼音" and m10e["rows"] == 8 and m10e["busy"] is False
               and m10e["posts"] == 0 and m10e["overflow"] <= 1, m10e)
            inp_el.fill("")

            # M10f K348 历史加载失败给「重新加载」入口：拉消息失败/拉会话失败都能点一下恢复
            def open_chat_page():
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errs.append("chat2:" + str(e)))
                pg.add_init_script(MOCK_CHAT)
                pg.set_viewport_size({"width": 344, "height": 470})
                pg.route("**/api/**", chat_route)
                return pg

            chat_state["history_fail"] = 1
            chat2 = open_chat_page()
            chat2.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat2.wait_for_function("() => { const r = document.querySelector('.hist-retry'); return r && r.textContent.includes('历史消息没加载出来'); }", timeout=10000)
            f_fail = chat2.evaluate("""() => ({text: (document.querySelector('.hist-retry') || {}).textContent || '',
              btn: (document.querySelector('.hist-retry .sys-btn') || {}).textContent || '',
              rows: window.__miniChatState().rows,
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            chat2.locator(".hist-retry .sys-btn").click()
            chat2.wait_for_function("() => window.__miniChatState().rows === 8 && !document.querySelector('.hist-retry')", timeout=8000)
            f_ok = chat2.evaluate("() => ({rows: window.__miniChatState().rows, retry: !!document.querySelector('.hist-retry'), bubbles: window.__miniChatState().bubbles, overflow: document.documentElement.scrollWidth - window.innerWidth})")
            chat2.close()
            chat_state["current_fail"] = 1
            chat3 = open_chat_page()
            chat3.goto(base + "/mini_chat.html", wait_until="domcontentloaded", timeout=30000)
            chat3.wait_for_function("() => { const r = document.querySelector('.hist-retry'); return r && r.textContent.includes('历史消息没加载出来'); }", timeout=10000)
            c_fail = chat3.evaluate("() => ((document.querySelector('.hist-retry .sys-btn') || {}).textContent || '')")
            chat3.locator(".hist-retry .sys-btn").click()
            chat3.wait_for_function("() => window.__miniChatState().rows === 8 && !document.querySelector('.hist-retry')", timeout=8000)
            c_ok = chat3.evaluate("() => ({rows: window.__miniChatState().rows, retry: !!document.querySelector('.hist-retry')})")
            chat3.close()
            m10f = {"msg_fail": f_fail, "msg_ok": f_ok, "cur_btn": c_fail, "cur_ok": c_ok}
            info["m10f"] = m10f
            ck("M10f_history_load_retry",
               "历史消息没加载出来" in f_fail["text"] and f_fail["btn"] == "重新加载" and f_fail["rows"] == 0
               and f_fail["overflow"] <= 1 and f_ok["rows"] == 8 and f_ok["retry"] is False
               and "今天也要记得喝水呀。" in f_ok["bubbles"] and f_ok["overflow"] <= 1
               and c_fail == "重新加载" and c_ok["rows"] == 8 and c_ok["retry"] is False, m10f)

            # M10g K349 对话窗回到前台立即刷新：focus 时马上拉工作状态和新消息
            wg_f0 = chat_state["work_gets"]; mg_f0 = chat_state["msg_gets"]
            chat.evaluate("() => window.dispatchEvent(new Event('focus'))")
            for _ in range(30):
                if chat_state["work_gets"] > wg_f0 and chat_state["msg_gets"] > mg_f0:
                    break
                chat.wait_for_timeout(100)
            m10g = {"work_delta": chat_state["work_gets"] - wg_f0, "msg_delta": chat_state["msg_gets"] - mg_f0,
                    "rows": chat.evaluate("() => window.__miniChatState().rows"),
                    "overflow": chat.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")}
            info["m10g"] = m10g
            ck("M10g_focus_refreshes_status_and_messages",
               m10g["work_delta"] >= 1 and m10g["msg_delta"] >= 1 and m10g["rows"] == 8
               and m10g["overflow"] <= 1, m10g)

            # M10h K350 超长链接/无空格文本在气泡内强制换行，不把对话窗撑出横向滚动
            long_url = "https://example.com/" + ("a" * 160) + "?x=" + ("b" * 80)
            inp_el.fill(long_url)
            inp_el.press("Enter")
            chat.wait_for_function("() => { const s = window.__miniChatState(); return s.rows === 8 && !s.busy && s.bubbles.some(function (x) { return x.indexOf('https://example.com/') === 0; }); }", timeout=8000)
            m10h = chat.evaluate("""() => {
              const me = Array.from(document.querySelectorAll('.row.me .bub')).pop();
              return {rows: window.__miniChatState().rows,
                      pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
                      bubOverflow: me ? me.scrollWidth - me.clientWidth : -1,
                      bubText: me ? me.textContent.slice(0, 40) : ''};
            }""")
            info["m10h"] = m10h
            ck("M10h_long_text_wrap_no_overflow",
               m10h["rows"] == 8 and m10h["pageOverflow"] <= 1 and m10h["bubOverflow"] <= 1
               and m10h["bubText"].startswith("https://example.com/"), m10h)

            # M11 桌宠收到对话窗广播：气泡 + 情绪（happy 内置差分）+ 说话条；并验证动作镜像仍保留
            pet.wait_for_function("() => { const s = window.__miniUiState(); return s.bubbleOpen && s.bubbleText.includes('收到啦'); }", timeout=5000)
            pet.wait_for_timeout(350)
            m11 = pet.evaluate("() => ({ui: window.__miniUiState(), mini: window.__miniState(), petSrc: document.getElementById('pet').getAttribute('src')})")
            info["m11"] = m11
            ck("M11_pet_bubble_and_emotion", m11["ui"]["bubbleOpen"] and "收到啦" in m11["ui"]["bubbleText"]
               and "happy" in (m11["petSrc"] or ""), m11)
            raw_b = SHOT / f"raw_pet_bubble_{args.tag}.png"
            pet.screenshot(path=str(raw_b), omit_background=True)
            composite_pet(raw_b, SHOT / f"k334_pet_bubble_{args.tag}.png")

            # 动作镜像 storage 广播：桌宠小窗照旧播主窗口动作素材
            chat.evaluate("""() => {
              localStorage.setItem('deskpet.pet.live', JSON.stringify({url:'/icons/avatar-bot-happy.png', loop:true, at:Date.now(), state:'happy'}));
              localStorage.setItem('deskpet.mini.talk', '1');
            }""")
            pet.wait_for_function("() => { const s = window.__miniState(); return s.live && s.live.url === '/icons/avatar-bot-happy.png' && (s.imgSrc || '').includes('avatar-bot-happy'); }", timeout=5000)
            pet.wait_for_function("() => window.__miniUiState().talking", timeout=3000)
            m12a = pet.evaluate("() => ({mini: window.__miniState(), talking: window.__miniUiState().talking})")
            chat.evaluate("() => localStorage.setItem('deskpet.mini.talk', '0')")
            pet.wait_for_function("() => !window.__miniUiState().talking", timeout=3000)
            m12 = {"live": m12a["mini"]["live"], "imgSrc": m12a["mini"]["imgSrc"], "talking_on": m12a["talking"],
                   "talking_off": pet.evaluate("() => window.__miniUiState().talking")}
            info["m12"] = m12
            ck("M12_pet_mirror_still_works", m12a["mini"]["live"] and m12a["mini"]["live"]["url"] == "/icons/avatar-bot-happy.png"
               and m12["talking_on"] is True and m12["talking_off"] is False, m12)

            # M13 对话窗按钮：声音开关写设置、收起只收对话窗、回房间、Esc 快捷收起（组词中不误触）
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#inp").evaluate("""el => el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', isComposing: true, bubbles: true, cancelable: true}))""")
            chat.wait_for_timeout(100)
            esc_ime_calls = chat.evaluate("() => window.__chatCalls.slice()")
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.keyboard.press("Escape")
            chat.wait_for_timeout(100)
            esc_calls = chat.evaluate("() => window.__chatCalls.slice()")
            info["m13_esc"] = {"ime": esc_ime_calls, "esc": esc_calls}
            ck("M13a_escape_hides_chat", esc_ime_calls == [] and "hideChat" in esc_calls, info["m13_esc"])
            chat.locator("#btnSound").click()
            chat.wait_for_timeout(150)
            chat.evaluate("() => { window.__chatCalls = []; }")
            chat.locator("#btnHide").click()
            chat.locator("#btnRoom").click()
            m13 = {"calls": chat.evaluate("() => window.__chatCalls.slice()"), "posts": chat_state["settings_posts"],
                   "autoPlay": chat.evaluate("() => window.__miniChatState().autoPlay")}
            info["m13"] = m13
            ck("M13_chat_buttons", "hideChat" in m13["calls"] and "openRoom" in m13["calls"]
               and any("voice.autoplay" in (p.get("patch") or {}) for p in m13["posts"]) and m13["autoPlay"] is True, m13)

            # M14 收起对话后只剩桌宠：气泡/说话点/菜单/卡片全部清掉，petWrap 无悬停提示
            chat.evaluate("""() => {
                localStorage.setItem('deskpet.mini.say', JSON.stringify({text:'收起来啦', emotion:'happy', at:Date.now(), seq:Date.now()}));
                localStorage.setItem('deskpet.mini.talk', '1');
            }""")
            pet.wait_for_function("() => { const s = window.__miniUiState(); return s.bubbleOpen && s.talking; }", timeout=3000)
            pet.evaluate("() => { if (typeof window.__quietCb === 'function') window.__quietCb(); else window.__miniQuiet(); }")
            pet.wait_for_timeout(150)
            m14 = pet.evaluate("""() => {
                const ui = window.__miniUiState();
                const stage = document.getElementById('stage');
                const visible = Array.from(stage.children).filter(function (el) {
                    return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
                }).map(function (el) { return el.id; });
                const tw = getComputedStyle(document.getElementById('miniTalk')).display;
                const pr = document.getElementById('pet').getBoundingClientRect();
                return {ui: ui, visible: visible, talkDisplay: tw,
                        wrapTitle: document.getElementById('petWrap').getAttribute('title'),
                        petVisible: pr.width > 0 && pr.height > 0,
                        bodyBg: getComputedStyle(document.body).backgroundColor,
                        overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m14"] = m14
            ck("M14_quiet_after_chat_close", (not m14["ui"]["menuOpen"]) and (not m14["ui"]["cardOpen"])
               and (not m14["ui"]["bubbleOpen"]) and (not m14["ui"]["talking"])
               and m14["visible"] == [] and m14["talkDisplay"] == "none" and m14["wrapTitle"] is None
               and m14["petVisible"] and m14["bodyBg"] in ("rgba(0, 0, 0, 0)", "transparent")
               and m14["overflow"] <= 1, m14)

            # ===== K357–K376 今天的小事（D2 小目标 + D3 小仪式/专注陪伴） =====
            # M15a 打开卡片：2 件小事 + 进度条 + 心情 + 小仪式 + 小偏好 + 专注入口
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miLife").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcTitle').textContent === '今天的小事' && document.querySelector('#miniCard .mg-title')", timeout=5000)
            m15a = pet.evaluate("""() => ({
              title: document.getElementById('mcTitle').textContent,
              body: document.getElementById('mcBody').textContent,
              goals: Array.from(document.querySelectorAll('#miniCard .mg-goal')).map(function (g) {
                return {id: g.getAttribute('data-goal-id'), title: g.querySelector('.mg-title').textContent,
                        chip: g.querySelector('.mg-chip').textContent, meta: g.querySelector('.mg-meta').textContent,
                        bar: g.querySelector('.mg-bar').getAttribute('role'),
                        now: g.querySelector('.mg-bar').getAttribute('aria-valuenow'),
                        label: g.querySelector('.mg-bar').getAttribute('aria-label'),
                        width: g.querySelector('.mg-bar i').style.width};
              }),
              mood: (document.querySelector('#miniCard .mg-mood') || {}).textContent || '',
              ritual: (document.querySelector('#miniCard .mg-ritual') || {}).textContent || '',
              pref: (document.querySelector('#miniCard .mg-pref') || {}).textContent || '',
              focus: (document.querySelector('#miniCard .mg-focus') || {}).textContent || '',
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              state: window.__miniLifeState(),
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m15a"] = m15a
            ck("M15a_life_card_open_content",
               m15a["title"] == "今天的小事" and len(m15a["goals"]) == 2
               and m15a["goals"][0]["title"] == "在窗口边来回走两圈"
               and m15a["goals"][0]["chip"] == "进行中" and m15a["goals"][0]["bar"] == "progressbar"
               and m15a["goals"][0]["now"] == "0" and m15a["goals"][0]["width"] == "0%"
               and "做了个开头（0%） · 0/16" in m15a["goals"][0]["meta"]
               and "心情 平静" in m15a["mood"] and "精力 78%" in m15a["mood"]
               and "好奇 55%" in m15a["mood"] and "胜任 50%" in m15a["mood"] and "自主 52%" in m15a["mood"]
               and "下一个小仪式：下午伸个懒腰 15:00" in m15a["ritual"]
               and "它今天的小偏好：今天有点偏爱靠窗的亮光" in m15a["pref"]
               and "想安静待会儿" in m15a["focus"]
               and all(any(w in a for a in m15a["acts"]) for w in ["陪它做一小步", "安静陪 25 分钟", "刷新", "关掉小仪式"])
               and m15a["state"]["hasTimer"] is True and m15a["state"]["lifeClass"] is True
               and m15a["state"]["goals"] == 2 and m15a["overflow"] <= 1, m15a)
            raw_life = SHOT / f"raw_life_card_{args.tag}.png"
            pet.screenshot(path=str(raw_life), omit_background=True)
            composite_pet(raw_life, SHOT / f"k334_life_card_{args.tag}.png")

            # M15b 静默刷新：数据变化才重绘；同签名再刷不重绘
            life["g1_prog"] = 8
            life["mood_label"] = "happy"; life["mood_text"] = "开心"; life["expression"] = "happy"
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.querySelector('#miniCard .mg-mood').textContent.includes('心情 开心') && document.querySelector('#miniCard .mg-goal .mg-meta').textContent.includes('8/16')", timeout=5000)
            rc1 = pet.evaluate("() => window.__miniLifeState().renderCount")
            g1 = life["gets"]
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_timeout(350)
            m15b = pet.evaluate("""() => ({rc: window.__miniLifeState().renderCount,
              mood: document.querySelector('#miniCard .mg-mood').textContent,
              meta: document.querySelector('#miniCard .mg-goal .mg-meta').textContent,
              now: document.querySelector('#miniCard .mg-goal .mg-bar').getAttribute('aria-valuenow'),
              width: document.querySelector('#miniCard .mg-goal .mg-bar i').style.width})""")
            m15b.update({"rc_before": rc1, "gets_delta": life["gets"] - g1})
            info["m15b"] = m15b
            ck("M15b_life_refresh_and_same_sig_skip",
               "心情 开心" in m15b["mood"] and "做了个开头（50%） · 8/16" in m15b["meta"]
               and m15b["now"] == "50" and m15b["width"] == "50%"
               and m15b["rc"] == m15b["rc_before"] and m15b["gets_delta"] >= 1, m15b)

            # M15c 陪它做一小步：成功推进 1 tick，进入 3 分钟冷却且按钮禁用
            np0 = life["nudge_posts"]
            pet.locator("#mcActs button", has_text="陪它做一小步").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('小桌记下了') && document.getElementById('mcBody').textContent.includes('9/16')", timeout=5000)
            m15c = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              goals: Array.from(document.querySelectorAll('#miniCard .mg-goal')).map(function (g) {
                return {meta: g.querySelector('.mg-meta').textContent, now: g.querySelector('.mg-bar').getAttribute('aria-valuenow')};
              }),
              state: window.__miniLifeState(),
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            m15c["nudge_posts"] = life["nudge_posts"] - np0
            m15c["compact"] = pet.evaluate("""() => { const c = document.getElementById('miniCard');
              return {scrollH: c.scrollHeight, clientH: c.clientHeight, h: c.getBoundingClientRect().height}; }""")
            info["m15c"] = m15c
            cd_btn = [b for b in m15c["acts"] if "再陪它" in b["t"]]
            ck("M15c_life_nudge_success_cooldown",
               m15c["nudge_posts"] == 1 and "小桌记下了：你陪它做了一小步。" in m15c["body"]
               and "做了个开头（56%） · 9/16" in m15c["goals"][0]["meta"] and m15c["goals"][0]["now"] == "56"
               and "做了个开头（6%） · 1/16" in m15c["goals"][1]["meta"]
               and len(cd_btn) == 1 and cd_btn[0]["d"] is True and "3 分钟" in cd_btn[0]["t"]
               and m15c["state"]["busy"] is False and m15c["overflow"] <= 1
               and m15c["compact"]["scrollH"] - m15c["compact"]["clientH"] <= 2
               and m15c["compact"]["h"] <= 250, m15c)
            raw_life2 = SHOT / f"raw_life_nudged_{args.tag}.png"
            pet.screenshot(path=str(raw_life2), omit_background=True)
            composite_pet(raw_life2, SHOT / f"k334_life_nudged_{args.tag}.png")

            # M15d 陪它做一小步：请求中禁按钮；精力不足温和拒绝并恢复按钮
            life["cooldown_until"] = 0
            life["g1_prog"] = 10
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '陪它做一小步'; })", timeout=5000)
            payload = {"ok": True, "result": {"nudged": True, "reason": "ok", "advanced": 2, "done": 0},
                       "snapshot": make_life(), "line": "小桌记下了：你陪它做了一小步。"}
            life["g2_prog"] = 2
            payload["snapshot"] = make_life()
            pet.evaluate("""(payload) => {
              const orig = window.fetch;
              window.__origFetchLife = orig;
              window.__lifePayload = payload;
              window.__lifeRelease = null;
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/pet/micro-life/nudge') >= 0) {
                  return new Promise(function (resolve) {
                    window.__lifeRelease = function () {
                      resolve(new Response(JSON.stringify(window.__lifePayload),
                        {status: 200, headers: {'Content-Type': 'application/json'}}));
                    };
                  });
                }
                return orig.apply(this, arguments);
              };
            }""", payload)
            pet.locator("#mcActs button", has_text="陪它做一小步").click()
            pet.wait_for_function("() => window.__miniLifeState().busy === true", timeout=3000)
            m15d_busy = pet.evaluate("""() => ({busy: window.__miniLifeState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.evaluate("() => window.__lifeRelease && window.__lifeRelease()")
            pet.wait_for_function("() => window.__miniLifeState().busy === false && document.querySelector('#miniCard .mg-goal .mg-meta').textContent.includes('10/16')", timeout=4000)
            pet.evaluate("() => { window.fetch = window.__origFetchLife; }")
            m15d_after = pet.evaluate("""() => ({busy: window.__miniLifeState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              meta: document.querySelector('#miniCard .mg-goal .mg-meta').textContent})""")
            life["cooldown_until"] = 0
            life["nudge_reason"] = "tired"
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '陪它做一小步'; })", timeout=4000)
            pet.locator("#mcActs button", has_text="陪它做一小步").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('有点累')", timeout=4000)
            m15d_tired = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              meta: document.querySelector('#miniCard .mg-goal .mg-meta').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              busy: window.__miniLifeState().busy})""")
            life["nudge_reason"] = "ok"; life["cooldown_until"] = 0
            m15d = {"busy": m15d_busy, "after": m15d_after, "tired": m15d_tired}
            info["m15d"] = m15d
            ck("M15d_life_nudge_busy_and_tired",
               all(m15d_busy["disabled"]) and m15d_busy["busy"] is True
               and m15d_after["busy"] is False and not any(m15d_after["disabled"])
               and "10/16" in m15d_after["meta"]
               and "它现在有点累，先让它歇会儿。" in m15d_tired["body"]
               and "10/16" in m15d_tired["meta"] and m15d_tired["busy"] is False
               and any(b["t"] == "陪它做一小步" and not b["d"] for b in m15d_tired["acts"]), m15d)

            # M15e 陪它做一小步失败：保留当前卡片、给可重试提示、按钮恢复
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_timeout(250)
            nposts_before = life["nudge_posts"]
            life["nudge_fail_next"] = 1
            pet.locator("#mcActs button", has_text="陪它做一小步").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('刚才没连上它')", timeout=4000)
            m15e = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              meta: document.querySelector('#miniCard .mg-goal .mg-meta').textContent,
              busy: window.__miniLifeState().busy,
              disabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m15e["nudge_posts"] = life["nudge_posts"] - nposts_before
            info["m15e"] = m15e
            ck("M15e_life_nudge_failure_keeps_card",
               "刚才没连上它，等会儿再试试。" in m15e["body"] and "10/16" in m15e["meta"]
               and m15e["busy"] is False and not any(m15e["disabled"])
               and m15e["nudge_posts"] == 1 and m15e["overflow"] <= 1, m15e)

            # M15f 关卡片清轮询定时器与卡片样式；重新打开可恢复
            before_timer = pet.evaluate("() => window.__miniLifeState().hasTimer")
            pet.locator("#mcClose").click()
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m15f = pet.evaluate("() => window.__miniLifeState()")
            m15f["before_timer"] = before_timer
            info["m15f"] = m15f
            ck("M15f_life_timer_clears_on_close",
               before_timer is True and m15f["hasTimer"] is False
               and m15f["lifeClass"] is False and m15f["mode"] == "", m15f)

            # M15g 首次失败给「重试」；手动刷新失败保留上次内容并加 stale 说明，成功后消失
            life["mode"] = "error"
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miLife").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没读到它今天的小事')", timeout=5000)
            m15g_err = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            life["mode"] = "ok"
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mg-goal') && document.querySelector('#miniCard .mg-title').textContent === '在窗口边来回走两圈'", timeout=5000)
            life["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => document.querySelector('#miniCard .mg-stale') && document.querySelector('#miniCard .mg-stale').textContent.includes('刚才没读到')", timeout=4000)
            m15g_stale = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              stale: document.querySelector('#miniCard .mg-stale').textContent,
              staleCount: document.querySelectorAll('#miniCard .mg-stale').length,
              goals: document.querySelectorAll('#miniCard .mg-goal').length,
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .mg-stale') && document.querySelector('#miniCard .mg-goal')", timeout=5000)
            m15g_after = pet.evaluate("() => ({stale: !!document.querySelector('#miniCard .mg-stale'), goals: document.querySelectorAll('#miniCard .mg-goal').length})")
            m15g = {"err": m15g_err, "stale": m15g_stale, "after": m15g_after}
            info["m15g"] = m15g
            ck("M15g_life_error_retry_and_stale_keep",
               "暂时没读到它今天的小事" in m15g_err["body"] and "重试" in m15g_err["acts"]
               and "刚才没读到，先看上次的。" in m15g_stale["stale"] and m15g_stale["staleCount"] == 1
               and m15g_stale["goals"] == 2 and "在窗口边来回走两圈" in m15g_stale["body"]
               and m15g_stale["overflow"] <= 1 and m15g_after["stale"] is False and m15g_after["goals"] == 2, m15g)

            # M15h 空态：没有目标不崩溃，给引导与刷新，不显示陪它按钮
            life["mode"] = "empty"
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('还没给自己挑小事')", timeout=4000)
            m15h = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              goals: document.querySelectorAll('#miniCard .mg-goal').length,
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            life["mode"] = "ok"
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .mg-goal').length === 2", timeout=4000)
            m15h["after_goals"] = pet.evaluate("() => document.querySelectorAll('#miniCard .mg-goal').length")
            info["m15h"] = m15h
            ck("M15h_life_empty_state",
               "它今天还没给自己挑小事。" in m15h["body"] and m15h["goals"] == 0
               and "刷新" in m15h["acts"] and "陪它做一小步" not in m15h["acts"]
               and m15h["overflow"] <= 1 and m15h["after_goals"] == 2, m15h)

            # M15i 做完 / 没做完状态：标签、进度、摘要同步
            life["g1_status"] = "done"; life["g1_prog"] = 16
            life["g2_status"] = "abandoned"; life["g2_prog"] = 3
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .mg-goal')[0].querySelector('.mg-chip').textContent === '做完啦'", timeout=4000)
            m15i = pet.evaluate("""() => ({
              summary: document.querySelector('#miniCard .mg-summary').textContent,
              goals: Array.from(document.querySelectorAll('#miniCard .mg-goal')).map(function (g) {
                return {chip: g.querySelector('.mg-chip').textContent, meta: g.querySelector('.mg-meta').textContent,
                        now: g.querySelector('.mg-bar').getAttribute('aria-valuenow'),
                        width: g.querySelector('.mg-bar i').style.width};
              }),
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              overflow: document.documentElement.scrollWidth - window.innerWidth
            })""")
            info["m15i"] = m15i
            ck("M15i_life_done_abandoned_states",
               "做完 1/2" in m15i["summary"]
               and m15i["goals"][0]["chip"] == "做完啦" and m15i["goals"][0]["now"] == "100" and m15i["goals"][0]["width"] == "100%"
               and "做完啦 · 16/16" in m15i["goals"][0]["meta"]
               and m15i["goals"][1]["chip"] == "算了" and m15i["goals"][1]["now"] == "19"
               and "没做完，算了 · 3/16" in m15i["goals"][1]["meta"]
               and any(b["t"] == "今天的小事都做完啦" and b["d"] for b in m15i["acts"]) is False
               and m15i["overflow"] <= 1, m15i)
            life["g1_status"] = "open"; life["g1_prog"] = 0
            life["g2_status"] = "open"; life["g2_prog"] = 0
            life["cooldown_until"] = 0
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .mg-goal')[0].querySelector('.mg-chip').textContent === '进行中'", timeout=4000)

            # M15j 安静陪 25 分钟：开始 → 倒计时 → 先到这里 → 回到未开始
            pet.locator("#mcActs button", has_text="安静陪 25 分钟").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('还剩 25 分钟')", timeout=4000)
            m15j_on = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              focus: window.__miniLifeState().focusOn, overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            pet.locator("#mcActs button", has_text="先到这里").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('想安静待会儿')", timeout=4000)
            m15j_off = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            m15j = {"on": m15j_on, "off": m15j_off, "focus": life["focus"]}
            info["m15j"] = m15j
            ck("M15j_life_focus_start_end",
               "好，这 25 分钟它安静陪着你。" in m15j_on["body"]
               and "先到这里" in m15j_on["acts"] and m15j_on["focus"] is True
               and "好，先到这里。" in m15j_off["body"] and "安静陪 25 分钟" in m15j_off["acts"]
               and m15j["focus"]["on"] is False and m15j_on["overflow"] <= 1, m15j)
            raw_life3 = SHOT / f"raw_life_focus_{args.tag}.png"
            pet.screenshot(path=str(raw_life3), omit_background=True)
            composite_pet(raw_life3, SHOT / f"k334_life_focus_{args.tag}.png")

            # M15k 专注开始失败：保留卡片给提示、按钮恢复可点
            life["focus_fail_next"] = 1
            pet.locator("#mcActs button", has_text="安静陪 25 分钟").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('刚才没开始成')", timeout=4000)
            m15k = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              busy: window.__miniLifeState().busy})""")
            info["m15k"] = m15k
            ck("M15k_life_focus_failure_recover",
               "刚才没开始成，等会儿再试试。" in m15k["body"] and "想安静待会儿" in m15k["body"]
               and m15k["busy"] is False
               and any(b["t"] == "安静陪 25 分钟" and not b["d"] for b in m15k["acts"]), m15k)

            # M15l 专注到点 done_pending：显示结束提醒 → 知道啦 → ack 清掉
            life["focus"] = {"on": False, "minutes": 25, "left_sec": 0, "left_min": 0, "done_pending": True, "until": 0}
            pet.evaluate("() => window.__miniLifeRefresh()")
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('安静陪结束了，起来走一走')", timeout=4000)
            m15l_before = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            pet.locator("#mcActs button", has_text="知道啦").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('起来走一走，喝口水吧') && Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '安静陪 25 分钟'; })", timeout=4000)
            m15l_after = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            m15l = {"before": m15l_before, "after": m15l_after, "focus": life["focus"]}
            info["m15l"] = m15l
            ck("M15l_life_focus_done_ack",
               "安静陪结束了，起来走一走。" in m15l_before["body"] and "知道啦" in m15l_before["acts"]
               and "起来走一走，喝口水吧。" in m15l_after["body"] and "安静陪 25 分钟" in m15l_after["acts"]
               and m15l["focus"]["done_pending"] is False, m15l)

            # M15m 小仪式开关：关掉后显示已关，打开后恢复下一个仪式
            pet.locator("#mcActs button", has_text="关掉小仪式").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('今日小仪式已关')", timeout=4000)
            m15m_off = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            pet.locator("#mcActs button", has_text="打开小仪式").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('下一个小仪式：下午伸个懒腰 15:00')", timeout=4000)
            m15m_on = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            m15m = {"off": m15m_off, "on": m15m_on, "enabled": life["ritual_enabled"]}
            info["m15m"] = m15m
            ck("M15m_life_ritual_toggle",
               "今日小仪式已关（回房间设置里可以再打开）。" in m15m_off["body"] and "打开小仪式" in m15m_off["acts"]
               and "好，先到这里" not in m15m_off["body"]
               and "下一个小仪式：下午伸个懒腰 15:00" in m15m_on["body"] and "关掉小仪式" in m15m_on["acts"]
               and m15m["enabled"] is True, m15m)

            # M15n 卡片紧凑无滚动 + 进度条无障碍属性
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .mu-note') && document.querySelectorAll('#miniCard .mg-goal').length === 2", timeout=4000)
            m15n = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const bars = Array.from(document.querySelectorAll('#miniCard .mg-bar'));
              return {scrollW: card.scrollWidth, clientW: card.clientWidth,
                      scrollH: card.scrollHeight, clientH: card.clientHeight,
                      cardH: card.getBoundingClientRect().height,
                      bars: bars.map(function (b) { return {role: b.getAttribute('role'), min: b.getAttribute('aria-valuemin'),
                        max: b.getAttribute('aria-valuemax'), now: b.getAttribute('aria-valuenow'), label: b.getAttribute('aria-label')}; }),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m15n"] = m15n
            ck("M15n_life_compact_no_scroll_and_aria",
               m15n["scrollW"] - m15n["clientW"] <= 1 and m15n["scrollH"] - m15n["clientH"] <= 2
               and m15n["overflow"] <= 1 and len(m15n["bars"]) == 2
               and all(b["role"] == "progressbar" and b["min"] == "0" and b["max"] == "100" and b["label"] for b in m15n["bars"]), m15n)

            # M15o Esc 收起卡片：回到只有桌宠，定时器清掉
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m15o = pet.evaluate("""() => {
              const ui = window.__miniUiState();
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {ui: ui, visible: visible, life: window.__miniLifeState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m15o"] = m15o
            ck("M15o_life_esc_closes_to_pet",
               not m15o["ui"]["cardOpen"] and not m15o["ui"]["menuOpen"] and m15o["visible"] == []
               and m15o["life"]["hasTimer"] is False and m15o["overflow"] <= 1, m15o)

            # M16 小窗自己的时间：心情同步切换表情；菜单打开时不抢动作，不冒泡不出声
            life["mood_label"] = "happy"; life["mood_text"] = "开心"; life["expression"] = "happy"
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeMood().expr === 'happy'", timeout=4000)
            pet.wait_for_timeout(150)
            m16_happy = pet.evaluate("""() => ({mood: window.__miniLifeMood(), state: window.__miniState(),
              ui: window.__miniUiState(), overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            life["mood_label"] = "down"; life["mood_text"] = "低落"; life["expression"] = "low"
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_timeout(250)
            m16_menu = pet.evaluate("() => ({mood: window.__miniLifeMood(), cur: window.__miniLifeMood().cur})")
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => document.getElementById('petMenu').hidden", timeout=4000)
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeMood().expr === 'low' && window.__miniLifeMood().cur === 'low'", timeout=4000)
            m16_low = pet.evaluate("() => ({mood: window.__miniLifeMood(), ui: window.__miniUiState(), state: window.__miniState()})")
            life["mood_label"] = "calm"; life["mood_text"] = "平静"; life["expression"] = "calm"
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeMood().expr === 'calm' && window.__miniLifeMood().cur === 'calm'", timeout=4000)
            m16 = {"happy": m16_happy, "menu": m16_menu, "low": m16_low}
            info["m16"] = m16
            ck("M16_ambient_mood_sync_silent",
               m16_happy["mood"]["expr"] == "happy" and m16_happy["mood"]["cur"] == "happy"
               and "happy" in m16_happy["state"]["imgSrc"]
               and not m16_happy["ui"]["bubbleOpen"] and not m16_happy["ui"]["cardOpen"] and m16_happy["overflow"] <= 1
               and m16_menu["mood"]["expr"] == "low" and m16_menu["mood"]["cur"] == "happy"
               and m16_low["mood"]["cur"] == "low" and not m16_low["ui"]["menuOpen"]
               and not m16_low["ui"]["bubbleOpen"] and "low" in m16_low["state"]["imgSrc"], m16)

            # M17 菜单小红点：做完小事或正在安静陪时显示；都恢复后隐藏
            life["g1_status"] = "done"; life["g1_prog"] = 16
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeState().badgeVisible === true", timeout=4000)
            m17_on = pet.evaluate("""() => ({life: window.__miniLifeState(),
              dotHidden: document.getElementById('miLifeDot').hidden,
              title: document.getElementById('miLife').title,
              aria: document.getElementById('miLifeDot').getAttribute('aria-label'),
              ui: window.__miniUiState()})""")
            life["g1_status"] = "open"; life["g1_prog"] = 0
            life["focus"] = {"on": True, "minutes": 25, "left_sec": 1200, "left_min": 20, "done_pending": False, "until": 0}
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeState().badgeVisible === true && document.getElementById('miLife').title.includes('安静陪')", timeout=4000)
            m17_focus = pet.evaluate("() => ({life: window.__miniLifeState(), title: document.getElementById('miLife').title})")
            life["focus"] = {"on": False, "minutes": 25, "left_sec": 0, "left_min": 0, "done_pending": False, "until": 0}
            pet.evaluate("() => window.__miniLifeRefreshAmbient()")
            pet.wait_for_function("() => window.__miniLifeState().badgeVisible === false", timeout=4000)
            m17_off = pet.evaluate("""() => ({life: window.__miniLifeState(),
              dotHidden: document.getElementById('miLifeDot').hidden,
              title: document.getElementById('miLife').title, ui: window.__miniUiState()})""")
            m17 = {"on": m17_on, "focus": m17_focus, "off": m17_off}
            info["m17"] = m17
            ck("M17_life_menu_badge",
               m17_on["life"]["badgeVisible"] is True and m17_on["dotHidden"] is False
               and "做完" in m17_on["title"] and "做完" in m17_on["aria"]
               and not m17_on["ui"]["bubbleOpen"]
               and m17_focus["life"]["badgeVisible"] is True and "安静陪" in m17_focus["title"]
               and m17_off["life"]["badgeVisible"] is False and m17_off["dotHidden"] is True
               and not m17_off["ui"]["bubbleOpen"], m17)

            # ===== K377–K396 小发现（自己的小时间 / 小本） =====
            walk.update({"count": 0, "latest": None, "cd_until": 0, "cd_left": 0,
                         "next_reason": "", "walk_posts": 0, "gets": 0, "fail_next": 0, "walk_fail_next": 0})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcTitle').textContent === '小发现' && document.getElementById('mcBody').textContent.includes('今天还没去转转')", timeout=5000)
            m18a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; });
              return {title: document.getElementById('mcTitle').textContent,
                body: document.getElementById('mcBody').textContent,
                acts: acts, menuHidden: document.getElementById('petMenu').hidden,
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height,
                state: window.__miniWalkState(), ui: window.__miniUiState()};
            }""")
            info["m18a"] = m18a
            ck("M18a_walk_empty_state_compact",
               m18a["title"] == "小发现" and "今天还没去转转" in m18a["body"]
               and "今日 0/3" in m18a["body"]
               and "小本里还夹着：12月20日《慢半拍的光》 · 12月19日《写下一行就够》" in m18a["body"]
               and "好奇 55%" in m18a["body"] and "精力 78%" in m18a["body"] and "自主 50%" in m18a["body"]
               and "它只在桌边和手边转一转，不联网、不编外面的大事。" in m18a["body"]
               and [x["t"] for x in m18a["acts"]] == ["让它自己转转", "翻翻小本", "刷新"]
               and not any(x["d"] for x in m18a["acts"]) and m18a["menuHidden"]
               and m18a["overflow"] <= 1 and m18a["scrollW"] - m18a["clientW"] <= 1
               and m18a["scrollH"] - m18a["clientH"] <= 2 and m18a["cardH"] <= 248
               and m18a["state"]["walkClass"] is True and m18a["state"]["hasTimer"] is True
               and m18a["state"]["mode"] == "walk", m18a)
            raw_walk0 = SHOT / f"raw_walk_empty_{args.tag}.png"
            pet.screenshot(path=str(raw_walk0), omit_background=True)
            composite_pet(raw_walk0, SHOT / f"k334_walk_empty_{args.tag}.png")

            # M18b 点「让它自己转转」：请求中禁所有按钮，成功后显示小发现 + 冷却禁用
            pet.evaluate("""() => {
              const of = window.fetch;
              window.__origFetch = of;
              window.fetch = function (u, o) {
                if (String(u).indexOf('/api/pet/curiosity/walk') >= 0) {
                  return new Promise(function (resolve, reject) {
                    setTimeout(function () { return of(u, o).then(resolve, reject); }, 400);
                  });
                }
                return of(u, o);
              };
            }""")
            pet.locator("#mcActs button", has_text="让它自己转转").click()
            pet.wait_for_function("() => window.__miniWalkState().busy === true", timeout=3000)
            m18b_busy = pet.evaluate("""() => ({busy: window.__miniWalkState().busy,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; })})""")
            pet.wait_for_function("() => window.__miniWalkState().busy === false && document.getElementById('mcBody').textContent.includes('《把待办翻个面》')", timeout=5000)
            pet.evaluate("() => { window.fetch = window.__origFetch; }")
            m18b_after = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; });
              return {body: document.getElementById('mcBody').textContent, acts: acts,
                state: window.__miniWalkState(), overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight, cardH: card.getBoundingClientRect().height};
            }""")
            m18b = {"busy": m18b_busy, "after": m18b_after}
            info["m18b"] = m18b
            ck("M18b_walk_action_busy_and_cooldown",
               m18b_busy["busy"] is True and len(m18b_busy["acts"]) == 3 and all(x["d"] for x in m18b_busy["acts"])
               and m18b_after["state"]["busy"] is False and m18b_after["state"]["count"] == 1
               and m18b_after["state"]["latestTitle"] == "把待办翻个面"
               and "它转了一圈，带回来一个小发现。" in m18b_after["body"]
               and "《把待办翻个面》" in m18b_after["body"] and "小念头 · 09:00" in m18b_after["body"]
               and "它把今天的小事翻到背面看了看" in m18b_after["body"]
               and "今日 1/3" in m18b_after["body"]
               and any(x["t"] == "刚转过，等会儿再来" and x["d"] for x in m18b_after["acts"])
               and any(x["t"] == "翻翻小本" and not x["d"] for x in m18b_after["acts"])
               and any(x["t"] == "刷新" and not x["d"] for x in m18b_after["acts"])
               and m18b_after["overflow"] <= 1 and m18b_after["scrollW"] - m18b_after["clientW"] <= 1
               and m18b_after["scrollH"] - m18b_after["clientH"] <= 2 and m18b_after["cardH"] <= 248, m18b)
            raw_walk1 = SHOT / f"raw_walk_done_{args.tag}.png"
            pet.screenshot(path=str(raw_walk1), omit_background=True)
            composite_pet(raw_walk1, SHOT / f"k334_walk_done_{args.tag}.png")

            # M18c 冷却到期后静默轮询恢复按钮，再转第二圈
            walk["cd_until"] = 0; walk["cd_left"] = 0
            pet.evaluate("() => window.__miniWalkRefresh()")
            pet.wait_for_function("() => Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '让它自己转转' && !b.disabled; })", timeout=4000)
            m18c_ready = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; })})")
            pet.locator("#mcActs button", has_text="让它自己转转").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('《桌面上的路》') && document.getElementById('mcBody').textContent.includes('今日 2/3')", timeout=5000)
            m18c_after = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, state: window.__miniWalkState()})")
            m18c = {"ready": m18c_ready, "after": m18c_after, "walk_posts": walk["walk_posts"]}
            info["m18c"] = m18c
            ck("M18c_cooldown_expires_and_second_walk",
               any(x["t"] == "让它自己转转" and not x["d"] for x in m18c_ready["acts"])
               and m18c_after["state"]["count"] == 2
               and m18c_after["state"]["latestTitle"] == "桌面上的路"
               and "今日 2/3" in m18c_after["body"] and m18c["walk_posts"] == 2, m18c)

            # M18d 手动刷新失败：保留上次内容 + 唯一提示；恢复后可刷新
            walk["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !!document.querySelector('#miniCard .mw-stale')", timeout=4000)
            m18d_stale = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              stale: document.querySelectorAll('#miniCard .mw-stale').length,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniWalkState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .mw-stale') && document.getElementById('mcBody').textContent.includes('《桌面上的路》')", timeout=4000)
            m18d = {"stale": m18d_stale, "stale_after": 0}
            info["m18d"] = m18d
            ck("M18d_refresh_failure_keeps_old_once",
               "刚才没读到，先看上次的。" in m18d_stale["body"] and "《桌面上的路》" in m18d_stale["body"]
               and m18d_stale["stale"] == 1 and m18d_stale["state"]["busy"] is False
               and any(x["t"] == "刷新" and not x["d"] for x in m18d_stale["acts"])
               and any(x["t"] == "刚转过，等会儿再来" and x["d"] for x in m18d_stale["acts"])
               and m18d_stale["state"]["count"] == 2, m18d)

            # M18e 服务端返回冷却：提示语 + 冷却禁用按钮，不丢上次内容
            walk["cd_until"] = 0; walk["cd_left"] = 0
            pet.evaluate("() => window.__miniWalkRefresh()")
            pet.wait_for_function("() => Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '让它自己转转' && !b.disabled; })", timeout=4000)
            walk["next_reason"] = "cooldown"
            pet.locator("#mcActs button", has_text="让它自己转转").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('过 4 分钟再去转转吧')", timeout=4000)
            m18e = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniWalkState()})""")
            info["m18e"] = m18e
            ck("M18e_server_cooldown_response",
               "它刚转过一圈，过 4 分钟再去转转吧。" in m18e["body"] and "《桌面上的路》" in m18e["body"]
               and any(x["t"] == "刚转过，等会儿再来" and x["d"] for x in m18e["acts"])
               and m18e["state"]["count"] == 2 and m18e["state"]["busy"] is False, m18e)

            # M18f 太累温和拒绝：提示 + 不进入冷却，按钮可再点
            walk["cd_until"] = 0; walk["cd_left"] = 0
            pet.evaluate("() => window.__miniWalkRefresh()")
            pet.wait_for_function("() => Array.from(document.querySelectorAll('#mcActs button')).some(function (b) { return b.textContent === '让它自己转转' && !b.disabled; })", timeout=4000)
            walk["next_reason"] = "tired"
            pet.locator("#mcActs button", has_text="让它自己转转").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('它有点累了，先让它歇会儿。')", timeout=4000)
            m18f = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniWalkState()})""")
            info["m18f"] = m18f
            ck("M18f_tired_soft_refusal_keeps_button",
               "它有点累了，先让它歇会儿。" in m18f["body"] and "《桌面上的路》" in m18f["body"]
               and any(x["t"] == "让它自己转转" and not x["d"] for x in m18f["acts"])
               and m18f["state"]["count"] == 2 and m18f["state"]["busy"] is False and m18f["state"]["stale"] is False, m18f)

            # M18g 每日 3 次上限：显示今日 3/3 + 禁用按钮
            walk["count"] = 3
            walk["latest"] = {"id": "walk_20261221_03", "day": "2026-12-21", "day_short": "12月21日",
                              "seq": 3, "title": "慢慢呼吸三次", "detail": "它数了三次呼吸，什么也没想。",
                              "action": "breathe", "source": "小实验", "created_at": 1797814800000, "hm": "09:10"}
            walk["cd_until"] = 0; walk["cd_left"] = 0
            posts_before = walk["walk_posts"]
            pet.evaluate("() => window.__miniWalkRefresh()")
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('《慢慢呼吸三次》') && document.getElementById('mcBody').textContent.includes('今日 3/3')", timeout=4000)
            m18g = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniWalkState()})""")
            m18g["posts"] = walk["walk_posts"]
            m18g["posts_before"] = posts_before
            info["m18g"] = m18g
            ck("M18g_daily_cap_full_disabled",
               "今日 3/3" in m18g["body"] and "《慢慢呼吸三次》" in m18g["body"]
               and "小实验 · 09:10" in m18g["body"]
               and any(x["t"] == "今天转够 3 次啦" and x["d"] for x in m18g["acts"])
               and any(x["t"] == "刷新" and not x["d"] for x in m18g["acts"])
               and m18g["state"]["count"] == 3 and m18g["posts"] == m18g["posts_before"], m18g)

            # M18h 首次加载失败 → 重试；Esc 收起清定时器与样式
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            walk.update({"count": 0, "latest": None, "cd_until": 0, "cd_left": 0, "fail_next": 1, "next_reason": ""})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没读到它的小发现')", timeout=4000)
            m18h_err = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              stale: document.querySelectorAll('#miniCard .mw-stale').length,
              state: window.__miniWalkState()})""")
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('今天还没去转转') && document.getElementById('mcBody').textContent.includes('今日 0/3')", timeout=4000)
            m18h_ok = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, state: window.__miniWalkState(), ui: window.__miniUiState()})")
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m18h_esc = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, state: window.__miniWalkState(), ui: window.__miniUiState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            m18h = {"err": m18h_err, "ok": m18h_ok, "esc": m18h_esc}
            info["m18h"] = m18h
            ck("M18h_first_load_fail_retry_and_esc_cleanup",
               "暂时没读到它的小发现。" in m18h_err["body"] and [x["t"] for x in m18h_err["acts"]] == ["重试"]
               and m18h_err["stale"] == 0
               and "今天还没去转转" in m18h_ok["body"] and m18h_ok["state"]["count"] == 0
               and m18h_ok["state"]["hasTimer"] is True and m18h_ok["state"]["walkClass"] is True
               and m18h_esc["visible"] == [] and not m18h_esc["ui"]["cardOpen"] and not m18h_esc["ui"]["menuOpen"]
               and m18h_esc["state"]["hasTimer"] is False and m18h_esc["state"]["walkClass"] is False
               and m18h_esc["state"]["mode"] == "" and m18h_esc["overflow"] <= 1, m18h)

            # ===== K397–K416 它的小本（按日一页 / 翻页 / 折角） =====
            book.update({"gets": 0, "marks_posts": 0, "fail_next": 0, "mark_fail_next": 0,
                         "marks": {"2026-12-21": False, "2026-12-20": False, "2026-12-19": False}})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => !document.getElementById('miniCard').hidden && document.getElementById('mcTitle').textContent === '小发现' && document.getElementById('mcBody').textContent.includes('今天还没去转转')", timeout=5000)
            pet.locator("#mcActs button", has_text="翻翻小本").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本' && document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天')", timeout=5000)

            # M19a 今天这一页：内容、摘要、导航、按钮、紧凑无溢出
            m19a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) {
                return {t: b.textContent, d: b.disabled, pr: b.getAttribute('aria-pressed')};
              });
              const nav = Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) {
                return {al: b.getAttribute('aria-label'), d: b.disabled};
              });
              return {title: document.getElementById('mcTitle').textContent,
                body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                acts: acts, nav: nav,
                menuHidden: document.getElementById('petMenu').hidden,
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height,
                state: window.__miniBookState(), walkState: window.__miniWalkState(),
                ui: window.__miniUiState()};
            }""")
            info["m19a"] = m19a
            ck("M19a_book_today_page_compact",
               m19a["title"] == "它的小本" and m19a["date"] == "12月21日 · 周一 · 今天"
               and "小事 1/2" in m19a["body"] and "小发现 2 圈" in m19a["body"] and "小仪式 1 个" in m19a["body"]
               and "今天它做完了 1 件小事，还有 1 件留在手边" in m19a["body"]
               and "小事：认真伸几个懒腰（做完了） · 安静坐一会儿，听一会儿风扇声（还在手边）" in m19a["body"]
               and "《把待办翻个面》" in m19a["body"] and "小念头 · 09:00" in m19a["body"]
               and "《桌面上的路》" in m19a["body"] and "它沿着桌边走了半圈" in m19a["body"]
               and "今天的小偏好：今天更愿意慢慢来，不急着一下子做完" in m19a["body"]
               and "小本只记桌边发生过的小事，不联网，也不替谁下结论。" in m19a["body"]
               and [x["t"] for x in m19a["acts"]] == ["给这页折个角", "这一周", "回到小发现", "刷新"]
               and all(not x["d"] for x in m19a["acts"]) and m19a["acts"][0]["pr"] == "false"
               and [x["d"] for x in m19a["nav"]] == [False, True]
               and m19a["nav"][0]["al"] == "前一天" and m19a["nav"][1]["al"] == "已经是最新的一页了"
               and m19a["menuHidden"] and m19a["overflow"] <= 1
               and m19a["scrollW"] - m19a["clientW"] <= 1 and m19a["scrollH"] - m19a["clientH"] <= 2
               and m19a["cardH"] <= 248 and m19a["state"]["mode"] == "book"
               and m19a["state"]["bookClass"] is True and m19a["state"]["hasTimer"] is True
               and m19a["state"]["day"] == "2026-12-21" and m19a["state"]["bookmarked"] is False
               and m19a["state"]["daysCount"] == 3 and m19a["walkState"]["hasTimer"] is False
               and m19a["walkState"]["walkClass"] is False, m19a)
            raw_today = SHOT / f"raw_book_today_{args.tag}.png"
            pet.screenshot(path=str(raw_today), omit_background=True)
            composite_pet(raw_today, SHOT / f"k334_book_today_{args.tag}.png")

            # M19b 折角：请求中全部按钮禁用；成功后折角态、文案与按钮切换
            pet.evaluate("""() => {
              const of = window.fetch;
              window.__origBookFetch = of;
              window.fetch = function (u, o) {
                if (String(u).indexOf('/api/pet/daybook/bookmark') >= 0) {
                  return new Promise(function (resolve, reject) {
                    setTimeout(function () { return of(u, o).then(resolve, reject); }, 400);
                  });
                }
                return of(u, o);
              };
            }""")
            pet.locator("#mcActs button", has_text="给这页折个角").click()
            pet.wait_for_function("() => window.__miniBookState().busy === true", timeout=3000)
            m19b_busy = pet.evaluate("""() => ({busy: window.__miniBookState().busy,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              nav: Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) { return b.disabled; })})""")
            pet.wait_for_function("() => window.__miniBookState().busy === false && window.__miniBookState().bookmarked === true && document.getElementById('mcBody').textContent.includes('给这页折了个角。')", timeout=5000)
            pet.evaluate("() => { window.fetch = window.__origBookFetch; }")
            m19b_after = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) {
                return {t: b.textContent, d: b.disabled, pr: b.getAttribute('aria-pressed')};
              });
              return {body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                acts: acts, state: window.__miniBookState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            m19b = {"busy": m19b_busy, "after": m19b_after, "marks_posts": book["marks_posts"]}
            info["m19b"] = m19b
            ck("M19b_bookmark_busy_and_marked_state",
               m19b_busy["busy"] is True and len(m19b_busy["acts"]) == 4 and all(x["d"] for x in m19b_busy["acts"])
               and len(m19b_busy["nav"]) == 2 and all(m19b_busy["nav"])
               and m19b_after["state"]["busy"] is False and m19b_after["state"]["bookmarked"] is True
               and m19b_after["date"].startswith("🔖 12月21日 · 周一 · 今天")
               and "给这页折了个角。" in m19b_after["body"] and "《桌面上的路》" in m19b_after["body"]
               and [x["t"] for x in m19b_after["acts"]] == ["把折角展平", "这一周", "回到小发现", "刷新"]
               and all(not x["d"] for x in m19b_after["acts"]) and m19b_after["acts"][0]["pr"] == "true"
               and m19b["marks_posts"] == 1 and m19b_after["overflow"] <= 1
               and m19b_after["scrollW"] - m19b_after["clientW"] <= 1
               and m19b_after["scrollH"] - m19b_after["clientH"] <= 2 and m19b_after["cardH"] <= 248, m19b)
            raw_marked = SHOT / f"raw_book_bookmarked_{args.tag}.png"
            pet.screenshot(path=str(raw_marked), omit_background=True)
            composite_pet(raw_marked, SHOT / f"k334_book_bookmarked_{args.tag}.png")

            # M19c 翻到前一天：只读历史页，前后导航都可用
            pet.locator("#miniCard .mb-nav button").first.click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月20日 · 周日') && document.getElementById('mcBody').textContent.includes('《慢半拍的光》')", timeout=5000)
            m19c = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; });
              const nav = Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) { return {al: b.getAttribute('aria-label'), d: b.disabled}; });
              return {body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                acts: acts, nav: nav, state: window.__miniBookState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            info["m19c"] = m19c
            ck("M19c_prev_day_read_and_navigation",
               m19c["date"] == "12月20日 · 周日" and m19c["state"]["day"] == "2026-12-20"
               and m19c["state"]["bookmarked"] is False
               and "小事 2/2" in m19c["body"] and "小发现 1 圈" in m19c["body"] and "小仪式 1 个" in m19c["body"]
               and "那天它做完了 2 件小事，在桌边转了 1 圈，带回《慢半拍的光》" in m19c["body"]
               and "小事：看看窗边有没有新东西（做完了） · 把面前的小角落理一理（做完了）" in m19c["body"]
               and "《慢半拍的光》" in m19c["body"] and "桌边观察 · 10:05" in m19c["body"]
               and "那天的小偏好：今天有点偏爱靠窗的亮光" in m19c["body"]
               and [x["t"] for x in m19c["acts"]] == ["给这页折个角", "这一周", "回到小发现", "刷新"]
               and [x["d"] for x in m19c["nav"]] == [False, False]
               and m19c["nav"][0]["al"] == "前一天" and m19c["nav"][1]["al"] == "后一天"
               and m19c["overflow"] <= 1 and m19c["scrollW"] - m19c["clientW"] <= 1
               and m19c["scrollH"] - m19c["clientH"] <= 2 and m19c["cardH"] <= 248, m19c)
            raw_past = SHOT / f"raw_book_past_{args.tag}.png"
            pet.screenshot(path=str(raw_past), omit_background=True)
            composite_pet(raw_past, SHOT / f"k334_book_past_{args.tag}.png")

            # M19d 空页（12月19日）：无压力文案、前一天禁用、后一天可用并能翻回今天
            pet.locator("#miniCard .mb-nav button").first.click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月19日 · 周六') && document.getElementById('mcBody').textContent.includes('这一天的小本没有夹小发现。')", timeout=5000)
            m19d_empty = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; });
              const nav = Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) { return {al: b.getAttribute('aria-label'), d: b.disabled}; });
              return {body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                acts: acts, nav: nav, state: window.__miniBookState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            raw_empty = SHOT / f"raw_book_empty_{args.tag}.png"
            pet.screenshot(path=str(raw_empty), omit_background=True)
            composite_pet(raw_empty, SHOT / f"k334_book_empty_{args.tag}.png")
            pet.locator("#miniCard .mb-nav button").nth(1).click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月20日 · 周日')", timeout=5000)
            pet.locator("#miniCard .mb-nav button").nth(1).click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天') && window.__miniBookState().bookmarked === true", timeout=5000)
            m19d_back = pet.evaluate("() => ({date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '', state: window.__miniBookState()})")
            m19d = {"empty": m19d_empty, "back": m19d_back}
            info["m19d"] = m19d
            ck("M19d_empty_day_and_nav_back_today",
               m19d_empty["date"] == "12月19日 · 周六" and m19d_empty["state"]["day"] == "2026-12-19"
               and "小事 0/0" in m19d_empty["body"] and "小发现 0 圈" in m19d_empty["body"]
               and "小仪式 0 个" in m19d_empty["body"]
               and "那天它没走远，安安静静待着，也算一天。" in m19d_empty["body"]
               and "这一天的小本没有夹小发现。" in m19d_empty["body"]
               and m19d_empty["acts"] == ["给这页折个角", "这一周", "回到小发现", "刷新"]
               and [x["d"] for x in m19d_empty["nav"]] == [True, False]
               and m19d_empty["nav"][0]["al"] == "没有更早的页了" and m19d_empty["overflow"] <= 1
               and m19d_empty["scrollW"] - m19d_empty["clientW"] <= 1
               and m19d_empty["scrollH"] - m19d_empty["clientH"] <= 2 and m19d_empty["cardH"] <= 248
               and m19d_back["date"].startswith("🔖 12月21日 · 周一 · 今天")
               and m19d_back["state"]["day"] == "2026-12-21" and m19d_back["state"]["bookmarked"] is True, m19d)

            # M19e 折角失败保留旧内容给提示；重试成功；可展平
            posts0 = book["marks_posts"]
            book["mark_fail_next"] = 1
            pet.locator("#mcActs button", has_text="把折角展平").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('刚才没折上，等会儿再试试。')", timeout=4000)
            m19e_fail = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled, pr: b.getAttribute('aria-pressed')}; }),
              state: window.__miniBookState(), stale: document.querySelectorAll('#miniCard .mb-stale').length})""")
            pet.locator("#mcActs button", has_text="把折角展平").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('折角展平了。') && window.__miniBookState().bookmarked === false", timeout=4000)
            m19e_off = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled, pr: b.getAttribute('aria-pressed')}; }),
              state: window.__miniBookState()})""")
            m19e = {"fail": m19e_fail, "off": m19e_off, "posts": book["marks_posts"] - posts0}
            info["m19e"] = m19e
            ck("M19e_bookmark_fail_keeps_old_then_retry_unmark",
               "刚才没折上，等会儿再试试。" in m19e_fail["body"] and "《桌面上的路》" in m19e_fail["body"]
               and m19e_fail["state"]["bookmarked"] is True and m19e_fail["state"]["busy"] is False
               and m19e_fail["stale"] == 0 and any(x["t"] == "把折角展平" and not x["d"] for x in m19e_fail["acts"])
               and m19e_off["state"]["bookmarked"] is False and m19e_off["state"]["busy"] is False
               and not m19e_off["date"].startswith("🔖")
               and "折角展平了。" in m19e_off["body"] and "《桌面上的路》" in m19e_off["body"]
               and [x["t"] for x in m19e_off["acts"]] == ["给这页折个角", "这一周", "回到小发现", "刷新"]
               and m19e_off["acts"][0]["pr"] == "false" and m19e["posts"] == 2, m19e)

            # M19f 手动刷新失败保留旧页 + 唯一 stale；恢复后清除；静默轮询同签名不重绘、变化才重绘
            rc0 = pet.evaluate("() => window.__miniBookState().renderCount")
            gets0 = book["gets"]
            pet.evaluate("() => window.__miniBookRefresh()")
            pet.wait_for_function("(n) => true", arg=gets0, timeout=1000)
            pet.wait_for_timeout(250)
            m19f_same = pet.evaluate("() => ({rc: window.__miniBookState().renderCount, gets: 0})")
            book["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !!document.querySelector('#miniCard .mb-stale')", timeout=4000)
            m19f_stale = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              stale: document.querySelectorAll('#miniCard .mb-stale').length,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniBookState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .mb-stale') && document.getElementById('mcBody').textContent.includes('《桌面上的路》')", timeout=4000)
            book["marks"]["2026-12-21"] = True
            rc1 = pet.evaluate("() => window.__miniBookState().renderCount")
            pet.evaluate("() => window.__miniBookRefresh()")
            pet.wait_for_function("() => window.__miniBookState().bookmarked === true && !document.querySelector('#miniCard .mb-stale')", timeout=4000)
            m19f_changed = pet.evaluate("() => ({rc: window.__miniBookState().renderCount, state: window.__miniBookState()})")
            m19f = {"same": m19f_same, "stale": m19f_stale, "changed": m19f_changed, "rc0": rc0, "rc1": rc1,
                    "gets": book["gets"] - gets0}
            info["m19f"] = m19f
            ck("M19f_refresh_failure_stale_and_silent_poll",
               m19f_same["rc"] == rc0 and m19f_stale["state"]["stale"] is True
               and "刚才没翻到，先看上次那页。" in m19f_stale["body"]
               and "《桌面上的路》" in m19f_stale["body"] and m19f_stale["stale"] == 1
               and m19f_stale["state"]["busy"] is False
               and any(x["t"] == "刷新" and not x["d"] for x in m19f_stale["acts"])
               and m19f_changed["state"]["bookmarked"] is True and m19f_changed["rc"] > rc1
               and m19f["gets"] >= 3, m19f)
            book["marks"]["2026-12-21"] = False
            pet.evaluate("() => window.__miniBookRefresh()")
            pet.wait_for_function("() => window.__miniBookState().bookmarked === false", timeout=4000)

            # M19g 首次加载失败：错误态唯一「重试」；重试成功恢复今天页
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('今天还没去转转')", timeout=5000)
            book["fail_next"] = 1
            pet.locator("#mcActs button", has_text="翻翻小本").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没翻到它的小本。')", timeout=4000)
            m19g_err = pet.evaluate("""() => ({body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              stale: document.querySelectorAll('#miniCard .mb-stale').length, state: window.__miniBookState()})""")
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天') && Array.from(document.querySelectorAll('#mcActs button')).some(function(b){ return b.textContent === '给这页折个角'; })", timeout=5000)
            m19g_ok = pet.evaluate("() => ({body: document.getElementById('mcBody').textContent, state: window.__miniBookState(), ui: window.__miniUiState(), acts: Array.from(document.querySelectorAll('#mcActs button')).map(function(b){ return b.textContent; })})")
            m19g = {"err": m19g_err, "ok": m19g_ok}
            info["m19g"] = m19g
            ck("M19g_first_load_fail_and_retry",
               "暂时没翻到它的小本。" in m19g_err["body"] and [x["t"] for x in m19g_err["acts"]] == ["重试"]
               and m19g_err["stale"] == 0 and m19g_err["state"]["mode"] == "book"
               and m19g_err["state"]["bookClass"] is True and m19g_err["state"]["busy"] is False
               and "12月21日 · 周一 · 今天" in m19g_ok["body"] and "《桌面上的路》" in m19g_ok["body"]
               and m19g_ok["state"]["hasTimer"] is True and m19g_ok["state"]["bookmarked"] is False
               and m19g_ok["ui"]["cardOpen"] is True, m19g)

            # M19h 回到小发现 & Esc 收起清理：只留桌宠、定时器与样式全清
            pet.locator("#mcActs button", has_text="回到小发现").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '小发现' && document.getElementById('mcBody').textContent.includes('今天还没去转转')", timeout=5000)
            m19h_back = pet.evaluate("() => ({state: window.__miniBookState(), walk: window.__miniWalkState(), title: document.getElementById('mcTitle').textContent})")
            pet.locator("#mcActs button", has_text="翻翻小本").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天')", timeout=5000)
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m19h_esc = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, state: window.__miniBookState(), walk: window.__miniWalkState(),
                      ui: window.__miniUiState(), overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            m19h = {"back": m19h_back, "esc": m19h_esc}
            info["m19h"] = m19h
            ck("M19h_back_to_walk_and_esc_cleanup",
               m19h_back["title"] == "小发现" and m19h_back["state"]["mode"] == "walk"
               and m19h_back["state"]["hasTimer"] is False and m19h_back["state"]["bookClass"] is False
               and m19h_back["walk"]["mode"] == "walk" and m19h_back["walk"]["hasTimer"] is True
               and m19h_back["walk"]["walkClass"] is True
               and m19h_esc["visible"] == [] and not m19h_esc["ui"]["cardOpen"] and not m19h_esc["ui"]["menuOpen"]
               and m19h_esc["state"]["hasTimer"] is False and m19h_esc["state"]["bookClass"] is False
               and m19h_esc["state"]["mode"] == "" and m19h_esc["walk"]["hasTimer"] is False
               and m19h_esc["overflow"] <= 1, m19h)

            # ===== K417–K436 它的一周（最近七天小历 / 汇总 / 最想留下的一页） =====
            week.update({"gets": 0, "fail_next": 0,
                         "marks": {"2026-12-21": True, "2026-12-19": True}})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '小发现'", timeout=5000)
            pet.locator("#mcActs button", has_text="翻翻小本").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本' && document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天')", timeout=5000)
            pet.locator("#mcActs button", has_text="这一周").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的一周' && document.getElementById('mcBody').textContent.includes('在桌边转了 4 圈')", timeout=5000)

            # M20a 当前周：7 天小历、汇总、折角标、最想留下的一页、导航、紧凑无溢出
            m20a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) {
                return {t: b.textContent, d: b.disabled};
              });
              const nav = Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) {
                return {al: b.getAttribute('aria-label'), d: b.disabled};
              });
              const days = Array.from(document.querySelectorAll('#miniCard .wb-day')).map(function (b) {
                return {day: b.dataset.day, al: b.getAttribute('aria-label'), cls: b.className,
                        d: b.disabled, wd: (b.querySelector('.wb-wd') || {}).textContent || '',
                        num: (b.querySelector('.wb-num') || {}).textContent || '',
                        dot: !!b.querySelector('.wb-dot')};
              });
              const pickEl = document.querySelector('#miniCard .wb-pick button');
              return {title: document.getElementById('mcTitle').textContent,
                body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                sum: (document.querySelector('#miniCard .wb-sum') || {}).textContent || '',
                acts: acts, nav: nav, days: days,
                pick: pickEl ? pickEl.textContent : '',
                pickDisabled: pickEl ? pickEl.disabled : null,
                dots: document.querySelectorAll('#miniCard .wb-dot').length,
                menuHidden: document.getElementById('petMenu').hidden,
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height,
                state: window.__miniWeekState(), bookState: window.__miniBookState(),
                walkState: window.__miniWalkState(), ui: window.__miniUiState()};
            }""")
            info["m20a"] = m20a
            ck("M20a_week_current_compact",
               m20a["title"] == "它的一周"
               and m20a["date"] == "12月15日 – 12月21日 · 最近七天"
               and m20a["sum"] == "这一周它做完了 5 件小事，还有 1 件留在手边，在桌边转了 4 圈，带回 4 个小发现，照面了 4 个小仪式，给 2 页折了角。"
               and len(m20a["days"]) == 7
               and [x["day"] for x in m20a["days"]] == [
                   "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18",
                   "2026-12-19", "2026-12-20", "2026-12-21"]
               and [x["wd"] for x in m20a["days"]] == ["二", "三", "四", "五", "六", "日", "一"]
               and [x["num"] for x in m20a["days"]] == ["15", "16", "17", "18", "19", "20", "21"]
               and all(not x["d"] for x in m20a["days"])
               and m20a["days"][0]["al"] == "12月15日 周二，有记录"
               and m20a["days"][1]["al"] == "12月16日 周三，空白页"
               and m20a["days"][4]["al"] == "12月19日 周六，折过角"
               and m20a["days"][6]["al"] == "12月21日 周一，今天，折过角"
               and ("today" in m20a["days"][6]["cls"]) and ("bookmarked" in m20a["days"][4]["cls"])
               and ("bookmarked" in m20a["days"][6]["cls"])
               and ("today" not in m20a["days"][5]["cls"])
               and [x["dot"] for x in m20a["days"]] == [True, False, True, True, True, True, True]
               and m20a["dots"] == 6
               and m20a["pick"] == "最想留下的一页：12月21日 周一 · 你给它折过角。"
               and m20a["pickDisabled"] is False
               and "一周小历只把最近七天的小本收在一起，不排名，也不催你。" in m20a["body"]
               and [x["t"] for x in m20a["acts"]] == ["回到小本", "刷新"]
               and all(not x["d"] for x in m20a["acts"])
               and m20a["nav"] == [{"al": "上一周", "d": False}, {"al": "已经是最新的一周了", "d": True}]
               and m20a["menuHidden"] and m20a["overflow"] <= 1
               and m20a["scrollW"] - m20a["clientW"] <= 1 and m20a["scrollH"] - m20a["clientH"] <= 2
               and m20a["cardH"] <= 248
               and m20a["state"]["mode"] == "week" and m20a["state"]["weekClass"] is True
               and m20a["state"]["hasTimer"] is True and m20a["state"]["daysCount"] == 7
               and m20a["state"]["endDay"] == "2026-12-21" and m20a["state"]["startDay"] == "2026-12-15"
               and m20a["state"]["isCurrent"] is True and m20a["state"]["prevEnd"] == "2026-12-14"
               and m20a["state"]["nextEnd"] == "" and m20a["state"]["highlightDay"] == "2026-12-21"
               and m20a["state"]["stale"] is False
               and m20a["bookState"]["hasTimer"] is False and m20a["bookState"]["bookClass"] is False
               and m20a["walkState"]["hasTimer"] is False and m20a["walkState"]["walkClass"] is False
               and m20a["ui"]["cardOpen"] is True, m20a)
            raw_week = SHOT / f"raw_week_current_{args.tag}.png"
            pet.screenshot(path=str(raw_week), omit_background=True)
            composite_pet(raw_week, SHOT / f"k334_week_current_{args.tag}.png")

            # M20b 点小历里的某一天 / 点最想留下的一页：跳到对应小本页并可返回一周
            pet.locator('#miniCard .wb-day[data-day="2026-12-20"]').click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本' && document.getElementById('mcBody').textContent.includes('12月20日 · 周日')", timeout=5000)
            m20b_book = pet.evaluate("""() => ({date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
              title: document.getElementById('mcTitle').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              state: window.__miniBookState(), weekState: window.__miniWeekState()})""")
            pet.locator("#mcActs button", has_text="这一周").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的一周' && window.__miniWeekState().mode === 'week' && window.__miniWeekState().daysCount === 7 && window.__miniWeekState().highlightDay === '2026-12-21'", timeout=5000)
            pet.locator("#miniCard .wb-pick button").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本' && document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天')", timeout=5000)
            m20b_jump = pet.evaluate("""() => ({date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
              title: document.getElementById('mcTitle').textContent,
              state: window.__miniBookState(), weekState: window.__miniWeekState()})""")
            m20b = {"book": m20b_book, "jump": m20b_jump}
            info["m20b"] = m20b
            ck("M20b_chip_and_highlight_jump_to_book",
               m20b_book["title"] == "它的小本" and m20b_book["date"] == "12月20日 · 周日"
               and m20b_book["state"]["mode"] == "book" and m20b_book["state"]["day"] == "2026-12-20"
               and m20b_book["state"]["bookClass"] is True and m20b_book["state"]["hasTimer"] is True
               and m20b_book["acts"] == ["给这页折个角", "这一周", "回到小发现", "刷新"]
               and m20b_book["weekState"]["mode"] == "book" and m20b_book["weekState"]["hasTimer"] is False
               and m20b_book["weekState"]["weekClass"] is False
               and m20b_jump["title"] == "它的小本" and "12月21日 · 周一 · 今天" in m20b_jump["date"]
               and m20b_jump["state"]["mode"] == "book" and m20b_jump["state"]["day"] == "2026-12-21"
               and m20b_jump["weekState"]["mode"] == "book" and m20b_jump["weekState"]["hasTimer"] is False, m20b)

            # M20c 翻到上一周：无折角回退到记得最多的一页、上一周禁用、下一周可用
            pet.locator("#mcActs button", has_text="这一周").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的一周' && window.__miniWeekState().isCurrent === true", timeout=5000)
            pet.locator("#miniCard .mb-nav button").first.click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月8日 – 12月14日') && document.getElementById('mcBody').textContent.includes('最想留下的一页：12月14日 周一')", timeout=5000)
            m20c = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const nav = Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) {
                return {al: b.getAttribute('aria-label'), d: b.disabled};
              });
              const pickEl = document.querySelector('#miniCard .wb-pick button');
              return {body: document.getElementById('mcBody').textContent,
                date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
                sum: (document.querySelector('#miniCard .wb-sum') || {}).textContent || '',
                nav: nav, pick: pickEl ? pickEl.textContent : '',
                dots: document.querySelectorAll('#miniCard .wb-dot').length,
                daysCount: document.querySelectorAll('#miniCard .wb-day').length,
                acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                state: window.__miniWeekState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            info["m20c"] = m20c
            ck("M20c_prev_week_fallback_highlight_and_nav",
               m20c["date"] == "12月8日 – 12月14日"
               and m20c["sum"] == "这一周它做完了 2 件小事，在桌边转了 2 圈，带回 1 个小发现，照面了 1 个小仪式。"
               and m20c["pick"] == "最想留下的一页：12月14日 周一 · 这一周记得最多的一页。"
               and m20c["daysCount"] == 7 and m20c["dots"] == 2
               and m20c["nav"] == [{"al": "没有更早的一周了", "d": True}, {"al": "下一周", "d": False}]
               and m20c["acts"] == ["回到小本", "刷新"]
               and m20c["state"]["endDay"] == "2026-12-14" and m20c["state"]["startDay"] == "2026-12-08"
               and m20c["state"]["isCurrent"] is False and m20c["state"]["prevEnd"] == ""
               and m20c["state"]["nextEnd"] == "2026-12-21"
               and m20c["state"]["highlightDay"] == "2026-12-14"
               and "不排名" in m20c["body"]
               and m20c["overflow"] <= 1 and m20c["scrollW"] - m20c["clientW"] <= 1
               and m20c["scrollH"] - m20c["clientH"] <= 2 and m20c["cardH"] <= 248, m20c)
            raw_week_past = SHOT / f"raw_week_past_{args.tag}.png"
            pet.screenshot(path=str(raw_week_past), omit_background=True)
            composite_pet(raw_week_past, SHOT / f"k334_week_past_{args.tag}.png")

            # M20d 下一周回到今天这周；回到小本落在该周结束日
            pet.locator("#miniCard .mb-nav button").nth(1).click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月15日 – 12月21日 · 最近七天') && window.__miniWeekState().isCurrent === true", timeout=5000)
            m20d_cur = pet.evaluate("""() => ({
              date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
              nav: Array.from(document.querySelectorAll('#miniCard .mb-nav button')).map(function (b) {
                return {al: b.getAttribute('aria-label'), d: b.disabled};
              }), state: window.__miniWeekState()})""")
            pet.locator("#mcActs button", has_text="回到小本").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本' && document.getElementById('mcBody').textContent.includes('12月21日 · 周一 · 今天')", timeout=5000)
            m20d_book = pet.evaluate("""() => ({
              date: (document.querySelector('#miniCard .mb-date') || {}).textContent || '',
              state: window.__miniBookState(), weekState: window.__miniWeekState()})""")
            m20d = {"cur": m20d_cur, "book": m20d_book}
            info["m20d"] = m20d
            ck("M20d_next_week_to_current_and_back_to_book",
               m20d_cur["date"] == "12月15日 – 12月21日 · 最近七天"
               and m20d_cur["nav"] == [{"al": "上一周", "d": False}, {"al": "已经是最新的一周了", "d": True}]
               and m20d_cur["state"]["isCurrent"] is True and m20d_cur["state"]["highlightDay"] == "2026-12-21"
               and m20d_book["state"]["mode"] == "book" and m20d_book["state"]["day"] == "2026-12-21"
               and "12月21日 · 周一 · 今天" in m20d_book["date"]
               and m20d_book["weekState"]["hasTimer"] is False and m20d_book["weekState"]["weekClass"] is False
               and m20d_book["weekState"]["mode"] == "book", m20d)

            # M20e 静默轮询：同签名不重绘；折角变化导致汇总与最想留下的一页变化才重绘
            pet.locator("#mcActs button", has_text="这一周").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的一周' && window.__miniWeekState().highlightDay === '2026-12-21'", timeout=5000)
            gets0 = week["gets"]
            rc0 = pet.evaluate("() => window.__miniWeekState().renderCount")
            pet.evaluate("() => window.__miniWeekRefresh()")
            pet.wait_for_timeout(300)
            m20e_same = pet.evaluate("() => ({rc: window.__miniWeekState().renderCount, h: window.__miniWeekState().highlightDay})")
            week["marks"]["2026-12-21"] = False
            pet.evaluate("() => window.__miniWeekRefresh()")
            pet.wait_for_function("() => window.__miniWeekState().highlightDay === '2026-12-19' && document.getElementById('mcBody').textContent.includes('给 1 页折了角。')", timeout=4000)
            m20e_changed = pet.evaluate("""() => ({
              rc: window.__miniWeekState().renderCount, state: window.__miniWeekState(),
              sum: (document.querySelector('#miniCard .wb-sum') || {}).textContent || '',
              pick: (document.querySelector('#miniCard .wb-pick button') || {}).textContent || '',
              cls21: (document.querySelector('#miniCard .wb-day[data-day="2026-12-21"]') || {}).className || '',
              cls19: (document.querySelector('#miniCard .wb-day[data-day="2026-12-19"]') || {}).className || ''})""")
            week["marks"]["2026-12-21"] = True
            pet.evaluate("() => window.__miniWeekRefresh()")
            pet.wait_for_function("() => window.__miniWeekState().highlightDay === '2026-12-21'", timeout=4000)
            m20e = {"same": m20e_same, "changed": m20e_changed, "rc0": rc0, "gets": week["gets"] - gets0}
            info["m20e"] = m20e
            ck("M20e_silent_poll_same_sig_and_changed_sig",
               m20e_same["rc"] == rc0 and m20e_same["h"] == "2026-12-21"
               and m20e_changed["rc"] > rc0
               and m20e_changed["state"]["highlightDay"] == "2026-12-19"
               and m20e_changed["sum"].endswith("照面了 4 个小仪式，给 1 页折了角。")
               and m20e_changed["pick"] == "最想留下的一页：12月19日 周六 · 你给它折过角。"
               and "bookmarked" not in m20e_changed["cls21"] and "bookmarked" in m20e_changed["cls19"]
               and m20e["gets"] >= 3, m20e)

            # M20f 手动刷新失败保留旧周 + 唯一 stale；恢复后清除
            week["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !!document.querySelector('#miniCard .wb-stale')", timeout=4000)
            m20f_stale = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              stale: document.querySelectorAll('#miniCard .wb-stale').length,
              pick: (document.querySelector('#miniCard .wb-pick button') || {}).textContent || '',
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniWeekState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .wb-stale') && window.__miniWeekState().highlightDay === '2026-12-21'", timeout=4000)
            m20f_ok = pet.evaluate("() => ({stale: document.querySelectorAll('#miniCard .wb-stale').length, state: window.__miniWeekState()})")
            m20f = {"stale": m20f_stale, "ok": m20f_ok}
            info["m20f"] = m20f
            ck("M20f_refresh_failure_stale_and_recover",
               "刚才没翻到，先看上次那周。" in m20f_stale["body"]
               and "这一周它做完了 5 件小事" in m20f_stale["body"]
               and m20f_stale["pick"] == "最想留下的一页：12月21日 周一 · 你给它折过角。"
               and m20f_stale["stale"] == 1 and m20f_stale["state"]["stale"] is True
               and m20f_stale["state"]["busy"] is False
               and m20f_stale["acts"] == [{"t": "回到小本", "d": False}, {"t": "刷新", "d": False}]
               and m20f_ok["stale"] == 0 and m20f_ok["state"]["stale"] is False
               and m20f_ok["state"]["highlightDay"] == "2026-12-21", m20f)

            # M20g 首次加载失败：错误态唯一「重试」；重试成功恢复一周
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miWalk").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '小发现'", timeout=5000)
            pet.locator("#mcActs button", has_text="翻翻小本").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '它的小本'", timeout=5000)
            week["fail_next"] = 1
            pet.locator("#mcActs button", has_text="这一周").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没翻到这一周的小本。')", timeout=4000)
            m20g_err = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              stale: document.querySelectorAll('#miniCard .wb-stale').length,
              state: window.__miniWeekState()})""")
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('12月15日 – 12月21日 · 最近七天') && document.querySelectorAll('#miniCard .wb-day').length === 7", timeout=5000)
            m20g_ok = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              state: window.__miniWeekState(), ui: window.__miniUiState()})""")
            m20g = {"err": m20g_err, "ok": m20g_ok}
            info["m20g"] = m20g
            ck("M20g_first_load_fail_and_retry",
               "暂时没翻到这一周的小本。" in m20g_err["body"]
               and m20g_err["acts"] == [{"t": "重试", "d": False}]
               and m20g_err["stale"] == 0 and m20g_err["state"]["mode"] == "week"
               and m20g_err["state"]["weekClass"] is True and m20g_err["state"]["busy"] is False
               and "在桌边转了 4 圈" in m20g_ok["body"]
               and m20g_ok["acts"] == ["回到小本", "刷新"]
               and m20g_ok["state"]["mode"] == "week" and m20g_ok["state"]["hasTimer"] is True
               and m20g_ok["state"]["weekClass"] is True and m20g_ok["state"]["daysCount"] == 7
               and m20g_ok["state"]["endDay"] == "2026-12-21" and m20g_ok["ui"]["cardOpen"] is True, m20g)

            # M20h Esc 收起清理：只留桌宠、周历/小本/小发现定时器与样式全清
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m20h = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, week: window.__miniWeekState(), book: window.__miniBookState(),
                      walk: window.__miniWalkState(), ui: window.__miniUiState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["m20h"] = m20h
            ck("M20h_esc_cleanup_only_pet",
               m20h["visible"] == [] and not m20h["ui"]["cardOpen"] and not m20h["ui"]["menuOpen"]
               and m20h["week"]["mode"] == "" and m20h["week"]["hasTimer"] is False
               and m20h["week"]["weekClass"] is False and m20h["week"]["stale"] is False
               and m20h["book"]["mode"] == "" and m20h["book"]["hasTimer"] is False
               and m20h["book"]["bookClass"] is False
               and m20h["walk"]["mode"] == "" and m20h["walk"]["hasTimer"] is False
               and m20h["walk"]["walkClass"] is False and m20h["overflow"] <= 1, m20h)

            # ===== K437–K456 场合感礼仪（此刻场合 + 四场合规则点按切换 + 自动安静门控） =====
            eti.update({"gets": 0, "posts": 0, "fail_next": 0, "rule_fail_next": 0,
                        "enabled": True, "scene": "meeting", "last_post": None,
                        "rules": {"meeting": "yield", "fullscreen": "yield", "work": "quiet", "free": "free"}})
            # 停掉 12 秒后台场合同步，避免与用例内手动改 mock 抢时序
            pet.evaluate("() => { try { Object.defineProperty(document, 'hidden', {value: true, configurable: true}); return document.hidden === true; } catch (e) { return false; } }")

            # M21a 菜单「场合礼仪」：此刻场合 + 四行规则 + 隐私/边界说明，紧凑无溢出
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miEtiquette").click()
            pet.wait_for_function("() => document.getElementById('mcTitle').textContent === '场合礼仪' && document.getElementById('mcBody').textContent.includes('此刻：开会')", timeout=5000)
            m21a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const rows = Array.from(document.querySelectorAll('#miniCard .eti-row')).map(function (r) {
                const b = r.querySelector('button');
                return {label: (r.querySelector('span') || {}).textContent || '',
                        text: b ? b.textContent : '', cls: b ? b.className : '',
                        scene: b ? b.dataset.scene : '', mode: b ? b.dataset.mode : '',
                        d: b ? b.disabled : null};
              });
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) {
                return {t: b.textContent, d: b.disabled, pr: b.getAttribute('aria-pressed')};
              });
              const badge = document.querySelector('#miniCard .eti-badge');
              return {title: document.getElementById('mcTitle').textContent,
                body: document.getElementById('mcBody').textContent,
                now: (document.querySelector('#miniCard .eti-now b') || {}).textContent || '',
                badge: badge ? badge.textContent : '', badgeCls: badge ? badge.className : '',
                why: (document.querySelector('#miniCard .eti-why') || {}).textContent || '',
                priv: (document.querySelector('#miniCard .eti-priv') || {}).textContent || '',
                limits: (document.querySelector('#miniCard .mb-limits') || {}).textContent || '',
                rows: rows, acts: acts,
                state: window.__miniEtiquetteState(), ui: window.__miniUiState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: card.scrollWidth, clientW: card.clientWidth,
                scrollH: card.scrollHeight, clientH: card.clientHeight,
                cardH: card.getBoundingClientRect().height,
                menuHidden: document.getElementById('petMenu').hidden};
            }""")
            info["m21a"] = m21a
            ck("M21a_etiquette_card_meeting_compact",
               m21a["title"] == "场合礼仪" and m21a["now"] == "此刻：开会"
               and m21a["badge"] == "先让路" and "yield" in m21a["badgeCls"]
               and "你正在开会" in m21a["why"]
               and [r["label"] for r in m21a["rows"]] == ["开会", "全屏看东西", "写文档 / 干活", "日常"]
               and [r["text"] for r in m21a["rows"]] == ["先让路 ›", "先让路 ›", "安静陪着 ›", "照常陪着 ›"]
               and [r["cls"] for r in m21a["rows"]] == ["m-yield", "m-yield", "m-quiet", "m-free"]
               and [r["scene"] for r in m21a["rows"]] == ["meeting", "fullscreen", "work", "free"]
               and all(not r["d"] for r in m21a["rows"])
               and "不读标题和内容，也不上传" in m21a["priv"]
               and "开会、全屏时它会自动让路" in m21a["limits"]
               and m21a["acts"] == [{"t": "刷新", "d": False, "pr": None}]
               and m21a["state"]["cardMode"] == "eti" and m21a["state"]["etiClass"] is True
               and m21a["state"]["hasTimer"] is True and m21a["state"]["scene"] == "meeting"
               and m21a["state"]["etiMode"] == "yield" and m21a["state"]["hide"] is True
               and m21a["state"]["quiet"] is True and m21a["state"]["rulesCount"] == 4
               and m21a["state"]["ambientQuiet"] is True
               and m21a["state"]["stale"] is False and m21a["ui"]["cardOpen"] is True
               and m21a["menuHidden"] and m21a["overflow"] <= 1
               and m21a["scrollW"] - m21a["clientW"] <= 1
               and m21a["scrollH"] - m21a["clientH"] <= 2
               and m21a["cardH"] <= 248, m21a)
            raw_eti = SHOT / f"raw_etiquette_card_{args.tag}.png"
            pet.screenshot(path=str(raw_eti), omit_background=True)
            composite_pet(raw_eti, SHOT / f"k334_etiquette_card_{args.tag}.png")

            # M21b 点按循环 yield→quiet→free→yield；请求中按钮禁用；POST 载荷正确
            p0 = eti["posts"]
            pet.evaluate("""() => {
              window.__etiRealFetch = window.fetch.bind(window);
              window.fetch = function (url, opts) {
                if (String(url).indexOf('/api/pet/etiquette/rule') >= 0) {
                  return new Promise(function (resolve, reject) {
                    setTimeout(function () { window.__etiRealFetch(url, opts).then(resolve, reject); }, 450);
                  });
                }
                return window.__etiRealFetch(url, opts);
              };
            }""")
            pet.locator('#miniCard .eti-row button[data-scene="meeting"]').click()
            pet.wait_for_function("() => window.__miniEtiquetteState().busy === true", timeout=2500)
            m21b_busy = pet.evaluate("""() => ({
              state: window.__miniEtiquetteState(),
              ruleDisabled: Array.from(document.querySelectorAll('#miniCard .eti-row button')).map(function (b) { return b.disabled; }),
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; })})""")
            pet.wait_for_function("() => window.__miniEtiquetteState().busy === false && window.__miniEtiquetteState().etiMode === 'quiet' && document.querySelector('#miniCard .eti-row button[data-scene=\"meeting\"]').textContent === '安静陪着 ›'", timeout=5000)
            pet.evaluate("() => { window.fetch = window.__etiRealFetch; }")
            m21b_quiet = pet.evaluate("""() => ({
              state: window.__miniEtiquetteState(),
              badge: (document.querySelector('#miniCard .eti-badge') || {}).textContent || '',
              why: (document.querySelector('#miniCard .eti-why') || {}).textContent || '',
              row: (document.querySelector('#miniCard .eti-row button[data-scene=\"meeting\"]') || {}).textContent || ''})""")
            pet.locator('#miniCard .eti-row button[data-scene="meeting"]').click()
            pet.wait_for_function("() => window.__miniEtiquetteState().etiMode === 'free' && window.__miniEtiquetteState().busy === false && document.querySelector('#miniCard .eti-row button[data-scene=\"meeting\"]').textContent === '照常陪着 ›'", timeout=5000)
            m21b_free = pet.evaluate("""() => ({
              state: window.__miniEtiquetteState(),
              badge: (document.querySelector('#miniCard .eti-badge') || {}).textContent || '',
              badgeCls: (document.querySelector('#miniCard .eti-badge') || {}).className || '',
              why: (document.querySelector('#miniCard .eti-why') || {}).textContent || '',
              rowCls: (document.querySelector('#miniCard .eti-row button[data-scene=\"meeting\"]') || {}).className || ''})""")
            pet.locator('#miniCard .eti-row button[data-scene="meeting"]').click()
            pet.wait_for_function("() => window.__miniEtiquetteState().etiMode === 'yield' && window.__miniEtiquetteState().busy === false && document.querySelector('#miniCard .eti-row button[data-scene=\"meeting\"]').textContent === '先让路 ›'", timeout=5000)
            m21b_back = pet.evaluate("""() => ({state: window.__miniEtiquetteState(),
              badge: (document.querySelector('#miniCard .eti-badge') || {}).textContent || ''})""")
            m21b = {"busy": m21b_busy, "quiet": m21b_quiet, "free": m21b_free, "back": m21b_back,
                    "posts": eti["posts"] - p0, "last_post": eti["last_post"]}
            info["m21b"] = m21b
            ck("M21b_rule_cycle_busy_and_post",
               m21b_busy["state"]["busy"] is True and all(m21b_busy["ruleDisabled"])
               and all(m21b_busy["actsDisabled"])
               and m21b["posts"] == 3
               and m21b["last_post"] == {"scene": "meeting", "mode": "yield"}
               and m21b_quiet["state"]["etiMode"] == "quiet" and m21b_quiet["state"]["hide"] is False
               and m21b_quiet["state"]["quiet"] is True and m21b_quiet["state"]["ambientQuiet"] is True
               and m21b_quiet["badge"] == "安静陪着" and "不打扰" in m21b_quiet["why"]
               and m21b_quiet["row"] == "安静陪着 ›"
               and m21b_free["state"]["etiMode"] == "free" and m21b_free["state"]["quiet"] is False
               and m21b_free["state"]["ambientQuiet"] is False and m21b_free["badge"] == "照常陪着"
               and "free" in m21b_free["badgeCls"] and "不过你让它照常陪着" in m21b_free["why"]
               and "m-free" in m21b_free["rowCls"]
               and m21b_back["state"]["etiMode"] == "yield" and m21b_back["state"]["hide"] is True
               and m21b_back["state"]["ambientQuiet"] is True and m21b_back["badge"] == "先让路", m21b)

            # M21c 保存失败：保留旧规则与旧现场，仅一条 stale 提示，按钮恢复可点
            p1 = eti["posts"]
            eti["rule_fail_next"] = 1
            pet.locator('#miniCard .eti-row button[data-scene="fullscreen"]').click()
            pet.wait_for_function("() => !!document.querySelector('#miniCard .eti-stale')", timeout=4000)
            m21c_fail = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              stale: document.querySelectorAll('#miniCard .eti-stale').length,
              staleText: (document.querySelector('#miniCard .eti-stale') || {}).textContent || '',
              fsRow: (document.querySelector('#miniCard .eti-row button[data-scene=\"fullscreen\"]') || {}).textContent || '',
              ruleDisabled: Array.from(document.querySelectorAll('#miniCard .eti-row button')).map(function (b) { return b.disabled; }),
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              state: window.__miniEtiquetteState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .eti-stale')", timeout=4000)
            m21c_ok = pet.evaluate("""() => ({stale: document.querySelectorAll('#miniCard .eti-stale').length,
              state: window.__miniEtiquetteState(),
              fsRow: (document.querySelector('#miniCard .eti-row button[data-scene=\"fullscreen\"]') || {}).textContent || ''})""")
            m21c = {"fail": m21c_fail, "ok": m21c_ok, "posts": eti["posts"] - p1}
            info["m21c"] = m21c
            ck("M21c_rule_save_failure_keeps_ui_and_stale",
               m21c["posts"] == 1 and m21c_fail["stale"] == 1
               and m21c_fail["staleText"] == "刚才没改成，先保留原来的。"
               and "此刻：开会" in m21c_fail["body"] and "你正在开会" in m21c_fail["body"]
               and m21c_fail["fsRow"] == "先让路 ›"
               and not any(m21c_fail["ruleDisabled"]) and not any(m21c_fail["actsDisabled"])
               and m21c_fail["state"]["busy"] is False and m21c_fail["state"]["stale"] is True
               and m21c_fail["state"]["etiMode"] == "yield" and m21c_fail["state"]["ambientQuiet"] is True
               and m21c_ok["stale"] == 0 and m21c_ok["state"]["stale"] is False
               and m21c_ok["fsRow"] == "先让路 ›", m21c)

            # M21d 刷新失败：保留旧状态 + stale；恢复后清掉
            g0 = eti["gets"]
            eti["fail_next"] = 1
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !!document.querySelector('#miniCard .eti-stale')", timeout=4000)
            m21d_fail = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              stale: document.querySelectorAll('#miniCard .eti-stale').length,
              staleText: (document.querySelector('#miniCard .eti-stale') || {}).textContent || '',
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniEtiquetteState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => !document.querySelector('#miniCard .eti-stale')", timeout=4000)
            m21d_ok = pet.evaluate("() => ({stale: document.querySelectorAll('#miniCard .eti-stale').length, state: window.__miniEtiquetteState()})")
            m21d = {"fail": m21d_fail, "ok": m21d_ok, "gets": eti["gets"] - g0}
            info["m21d"] = m21d
            ck("M21d_refresh_failure_keeps_last_and_recovers",
               m21d["gets"] >= 2 and m21d_fail["stale"] == 1
               and m21d_fail["staleText"] == "刚才没问到，先看上次的状态。"
               and "此刻：开会" in m21d_fail["body"] and "此刻开会" not in m21d_fail["body"]
               and all(not x["d"] for x in m21d_fail["acts"]) and m21d_fail["acts"][0]["t"] == "刷新"
               and m21d_fail["state"]["stale"] is True and m21d_fail["state"]["busy"] is False
               and m21d_ok["stale"] == 0 and m21d_ok["state"]["stale"] is False, m21d)

            # M21e 30 秒静默轮询：同签名不重绘；场景变化（会议→写文档）才重绘并更新 ambient
            rc0 = pet.evaluate("() => window.__miniEtiquetteState().renderCount")
            g1 = eti["gets"]
            pet.evaluate("() => window.__miniEtiquetteRefresh()")
            pet.wait_for_timeout(300)
            m21e_same = pet.evaluate("() => ({rc: window.__miniEtiquetteState().renderCount, state: window.__miniEtiquetteState()})")
            eti["scene"] = "work"
            pet.evaluate("() => window.__miniEtiquetteRefresh()")
            pet.wait_for_function("() => window.__miniEtiquetteState().scene === 'work' && document.getElementById('mcBody').textContent.includes('此刻：写文档 / 干活')", timeout=4000)
            m21e_work = pet.evaluate("""() => ({
              rc: window.__miniEtiquetteState().renderCount, state: window.__miniEtiquetteState(),
              badge: (document.querySelector('#miniCard .eti-badge') || {}).textContent || '',
              why: (document.querySelector('#miniCard .eti-why') || {}).textContent || ''})""")
            eti["scene"] = "meeting"
            pet.evaluate("() => window.__miniEtiquetteRefresh()")
            pet.wait_for_function("() => window.__miniEtiquetteState().scene === 'meeting' && document.getElementById('mcBody').textContent.includes('此刻：开会')", timeout=4000)
            m21e = {"same": m21e_same, "work": m21e_work, "rc0": rc0, "gets": eti["gets"] - g1}
            info["m21e"] = m21e
            ck("M21e_silent_poll_same_sig_then_work_redraw",
               m21e_same["rc"] == rc0 and m21e["gets"] >= 3
               and m21e_work["rc"] > rc0 and m21e_work["state"]["scene"] == "work"
               and m21e_work["state"]["etiMode"] == "quiet" and m21e_work["state"]["hide"] is False
               and m21e_work["state"]["quiet"] is True and m21e_work["state"]["ambientQuiet"] is True
               and m21e_work["badge"] == "安静陪着" and "写东西" in m21e_work["why"], m21e)

            # M21f 收起卡片后安静门控仍在：会议时不冒气泡/不涨未读；回日常后恢复
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '1'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '0'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '开会时别冒出来', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(250)
            m21f_quiet = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent,
              state: window.__miniEtiquetteState(), ui: window.__miniUiState(),
              visible: Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; })})""")
            eti["scene"] = "free"
            pet.evaluate("() => window.__miniEtiquetteSyncAmbient()")
            pet.wait_for_function("() => window.__miniEtiquetteState().ambientQuiet === false && window.__miniEtiquetteState().ambientScene === 'free'", timeout=4000)
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '自由啦', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(300)
            m21f_free = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent,
              state: window.__miniEtiquetteState(), overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m21f = {"quiet": m21f_quiet, "free": m21f_free}
            info["m21f"] = m21f
            ck("M21f_ambient_gate_after_close_and_release",
               m21f_quiet["state"]["cardMode"] == "" and m21f_quiet["state"]["hasTimer"] is False
               and m21f_quiet["state"]["etiClass"] is False and m21f_quiet["state"]["ambientQuiet"] is True
               and m21f_quiet["state"]["ambientScene"] == "meeting"
               and m21f_quiet["unread"]["count"] == 0 and m21f_quiet["unread"]["dot"] is False
               and m21f_quiet["bubbleHidden"] is True and m21f_quiet["visible"] == []
               and m21f_free["state"]["ambientQuiet"] is False and m21f_free["state"]["ambientScene"] == "free"
               and m21f_free["unread"]["count"] == 1 and m21f_free["unread"]["dot"] is True
               and m21f_free["bubbleHidden"] is False and "自由啦" in m21f_free["bubbleText"]
               and m21f_free["overflow"] <= 1, m21f)

            # M21g 首次加载失败：错误态只给「重试」，重试成功恢复四行规则；Esc 清理干净
            pet.evaluate("""() => {
              window.__etiRealFetch2 = window.fetch.bind(window);
              window.__etiFailOnce = true;
              window.fetch = function (url, opts) {
                if (window.__etiFailOnce && String(url).indexOf('/api/pet/etiquette') === 0 && String(url).indexOf('/rule') < 0) {
                  window.__etiFailOnce = false;
                  return Promise.resolve(new Response('{}', {status: 500, headers: {'Content-Type': 'application/json'}}));
                }
                return window.__etiRealFetch2(url, opts);
              };
            }""")
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miEtiquette").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没问到它现在在什么场合。')", timeout=4000)
            m21g_err = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniEtiquetteState()})""")
            pet.evaluate("() => { window.fetch = window.__etiRealFetch2; }")
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('此刻：日常') && document.querySelectorAll('#miniCard .eti-row').length === 4", timeout=5000)
            m21g_ok = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              state: window.__miniEtiquetteState(), ui: window.__miniUiState()})""")
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m21g_esc = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, state: window.__miniEtiquetteState(), ui: window.__miniUiState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            pet.evaluate("() => { try { delete document.hidden; } catch (e) {} }")
            eti["scene"] = "free"
            m21g = {"err": m21g_err, "ok": m21g_ok, "esc": m21g_esc}
            info["m21g"] = m21g
            ck("M21g_first_load_fail_retry_and_esc_cleanup",
               "暂时没问到它现在在什么场合。" in m21g_err["body"]
               and m21g_err["acts"] == [{"t": "重试", "d": False}]
               and m21g_err["state"]["cardMode"] == "eti" and m21g_err["state"]["etiClass"] is True
               and m21g_err["state"]["busy"] is False and m21g_err["state"]["stale"] is False
               and "此刻：日常" in m21g_ok["body"] and "不读标题和内容，也不上传" in m21g_ok["body"]
               and m21g_ok["acts"] == ["刷新"] and m21g_ok["state"]["scene"] == "free"
               and m21g_ok["state"]["rulesCount"] == 4 and m21g_ok["state"]["hasTimer"] is True
               and m21g_ok["state"]["ambientQuiet"] is False
               and m21g_esc["visible"] == [] and not m21g_esc["ui"]["cardOpen"] and not m21g_esc["ui"]["menuOpen"]
               and m21g_esc["state"]["cardMode"] == "" and m21g_esc["state"]["hasTimer"] is False
               and m21g_esc["state"]["etiClass"] is False and m21g_esc["overflow"] <= 1, m21g)

            # ===== K457–K476 不记仇的小假期（菜单第 10 项「歇几天」） =====
            # M22a 日常态：它不记欠账 + 照常徽标 + 1/3/7 天按钮 + 刷新，紧凑无溢出
            grace.update({"phase": "normal", "days": 0, "until": 0, "started_at": 0,
                          "returned_at": 0, "returned_days": 0, "fail_get": 0, "fail_action": 0})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miGrace").click()
            pet.wait_for_function("() => window.__miniGraceState && window.__miniGraceState().phase === 'normal' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '它不记欠账'", timeout=5000)
            m22a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const body = document.getElementById('mcBody');
              const acts = Array.from(document.querySelectorAll('#mcActs button')).map(function (b) {
                return {t: b.textContent, primary: b.className === 'primary', d: b.disabled, days: b.dataset.days || null, minutes: b.dataset.minutes || null};
              });
              return {
                title: document.getElementById('mcTitle').textContent,
                nowTitle: (body.querySelector('.grc-now b') || {}).textContent || '',
                badge: (body.querySelector('.grc-badge') || {}).textContent || '',
                badgeCls: (body.querySelector('.grc-badge') || {}).className || '',
                line: (body.querySelector('.grc-line') || {}).textContent || '',
                body: body.textContent, acts: acts,
                state: window.__miniGraceState(), ui: window.__miniUiState(),
                menuHidden: document.getElementById('petMenu').hidden,
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: body.scrollWidth - body.clientWidth,
                scrollH: body.scrollHeight - body.clientHeight,
                cardH: card.getBoundingClientRect().height,
              };
            }""")
            info["m22a"] = m22a
            ck("M22a_grace_normal_card_compact",
               m22a["title"] == "歇一歇" and m22a["nowTitle"] == "它不记欠账"
               and m22a["badge"] == "照常" and "grc-badge" in m22a["badgeCls"]
               and m22a["line"] == GRACE_NORMAL_LINE and "不攒提醒" in m22a["line"]
               and "本地记一个到期时间" in m22a["body"] and "不联网" in m22a["body"]
               and [a["t"] for a in m22a["acts"]] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"]
               and [a["minutes"] for a in m22a["acts"] if a["minutes"]] == ["30", "60", "120"]
               and [a["days"] for a in m22a["acts"] if a["days"]] == ["1", "3", "7"]
               and m22a["acts"][0]["primary"] is True and all(not a["d"] for a in m22a["acts"])
               and m22a["state"]["cardMode"] == "grace" and m22a["state"]["graceClass"] is True
               and m22a["state"]["hasTimer"] is True and m22a["state"]["phase"] == "normal"
               and m22a["state"]["ambientAway"] is False and m22a["state"]["stale"] is False
               and m22a["menuHidden"] and m22a["overflow"] <= 1
               and m22a["scrollW"] <= 1 and m22a["scrollH"] <= 2 and m22a["cardH"] <= 248, m22a)
            raw_grace_normal = SHOT / f"raw_grace_normal_{args.tag}.png"
            pet.screenshot(path=str(raw_grace_normal), omit_background=True)

            # M22b 点「歇 3 天」：请求中按钮禁用、旧 DOM 保留；成功切到小假期中 + 日期徽标 + 提前回来
            pet.evaluate("""() => {
              window.__grRealFetch = window.fetch.bind(window);
              window.__grHold = true;
              window.fetch = function (url, opts) {
                if (window.__grHold && String(url).indexOf('/api/pet/grace/away') === 0) {
                  window.__grHold = false;
                  return new Promise(function (res) {
                    setTimeout(function () { res(window.__grRealFetch(url, opts)); }, 500);
                  });
                }
                return window.__grRealFetch(url, opts);
              };
            }""")
            pet.locator("#mcActs button", has_text="歇 3 天").click()
            pet.wait_for_function("() => window.__miniGraceState().busy === true", timeout=2500)
            m22b_busy = pet.evaluate("""() => ({
              state: window.__miniGraceState(),
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              nowTitle: (document.querySelector('#mcBody .grc-now b') || {}).textContent || '',
              body: document.getElementById('mcBody').textContent})""")
            pet.wait_for_function("() => window.__miniGraceState().busy === false && window.__miniGraceState().phase === 'away' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '小假期中'", timeout=6000)
            pet.evaluate("() => { window.fetch = window.__grRealFetch; }")
            m22b_away = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const body = document.getElementById('mcBody');
              return {
                nowTitle: (body.querySelector('.grc-now b') || {}).textContent || '',
                badge: (body.querySelector('.grc-badge') || {}).textContent || '',
                badgeCls: (body.querySelector('.grc-badge') || {}).className || '',
                line: (body.querySelector('.grc-line') || {}).textContent || '',
                subs: Array.from(body.querySelectorAll('.grc-sub')).map(function (x) { return x.textContent; }),
                body: body.textContent,
                acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                state: window.__miniGraceState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: body.scrollWidth - body.clientWidth,
                scrollH: body.scrollHeight - body.clientHeight,
                cardH: card.getBoundingClientRect().height,
              };
            }""")
            m22b = {"busy": m22b_busy, "away": m22b_away,
                    "posts": grace["away_posts"], "last_action": grace["last_action"]}
            info["m22b"] = m22b
            ck("M22b_start_3d_busy_then_away_state",
               all(m22b_busy["actsDisabled"]) and m22b_busy["state"]["busy"] is True
               and m22b_busy["nowTitle"] == "它不记欠账" and "它不记欠账" in m22b_busy["body"]
               and m22b["posts"] == 1 and m22b["last_action"] == {"days": 3}
               and m22b_away["nowTitle"] == "小假期中" and m22b_away["badge"] == "12月24日 周四"
               and "away" in m22b_away["badgeCls"] and m22b_away["line"] == GRACE_AWAY_LINE
               and GRACE_AWAY_SUB in m22b_away["subs"] and "还有 3 天" in m22b_away["subs"]
               and m22b_away["acts"] == ["提前回来", "刷新"]
               and m22b_away["state"]["phase"] == "away" and m22b_away["state"]["days"] == 3
               and m22b_away["state"]["ambientAway"] is True and m22b_away["state"]["ambientPhase"] == "away"
               and m22b_away["state"]["stale"] is False
               and m22b_away["overflow"] <= 1 and m22b_away["scrollW"] <= 1
               and m22b_away["scrollH"] <= 2 and m22b_away["cardH"] <= 248, m22b)
            raw_grace_away = SHOT / f"raw_grace_away_{args.tag}.png"
            pet.screenshot(path=str(raw_grace_away), omit_background=True)

            # M22c 提前回来失败：旧现场保留 + 唯一 stale + 按钮恢复；再点成功 → 欢迎回来
            grace["fail_action"] = 1
            pet.locator("#mcActs button", has_text="提前回来").click()
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .grc-stale').length === 1", timeout=4000)
            m22c_fail = pet.evaluate("""() => ({
              stale: document.querySelectorAll('#miniCard .grc-stale').length,
              staleText: (document.querySelector('#miniCard .grc-stale') || {}).textContent || '',
              nowTitle: (document.querySelector('#mcBody .grc-now b') || {}).textContent || '',
              body: document.getElementById('mcBody').textContent,
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              state: window.__miniGraceState()})""")
            pet.locator("#mcActs button", has_text="提前回来").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'returned' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '欢迎回来'", timeout=5000)
            m22c_ok = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const body = document.getElementById('mcBody');
              return {
                nowTitle: (body.querySelector('.grc-now b') || {}).textContent || '',
                badge: (body.querySelector('.grc-badge') || {}).textContent || '',
                badgeCls: (body.querySelector('.grc-badge') || {}).className || '',
                line: (body.querySelector('.grc-line') || {}).textContent || '',
                stale: document.querySelectorAll('#miniCard .grc-stale').length,
                acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                state: window.__miniGraceState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollH: body.scrollHeight - body.clientHeight,
                cardH: card.getBoundingClientRect().height,
              };
            }""")
            m22c = {"fail": m22c_fail, "ok": m22c_ok, "back_posts": grace["back_posts"]}
            info["m22c"] = m22c
            ck("M22c_early_back_failure_keeps_ui_then_returned",
               m22c_fail["stale"] == 1 and m22c_fail["staleText"] == "刚才没改成，先保留原来的。"
               and m22c_fail["nowTitle"] == "小假期中" and "不攒提醒" in m22c_fail["body"]
               and all(not d for d in m22c_fail["actsDisabled"])
               and m22c_fail["state"]["busy"] is False and m22c_fail["state"]["phase"] == "away"
               and m22c_fail["state"]["ambientAway"] is True and m22c_fail["state"]["stale"] is True
               and m22c["back_posts"] == 2
               and m22c_ok["nowTitle"] == "欢迎回来" and m22c_ok["badge"] == "小假期结束"
               and "back" in m22c_ok["badgeCls"] and m22c_ok["line"] == GRACE_RETURNED_LINE
               and m22c_ok["stale"] == 0
               and m22c_ok["acts"] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"]
               and m22c_ok["state"]["phase"] == "returned" and m22c_ok["state"]["welcome"] is True
               and m22c_ok["state"]["returnedDays"] == 3
               and m22c_ok["state"]["ambientAway"] is False and m22c_ok["state"]["ambientPhase"] == "returned"
               and m22c_ok["overflow"] <= 1 and m22c_ok["scrollH"] <= 2 and m22c_ok["cardH"] <= 248,
               m22c)
            raw_grace_returned = SHOT / f"raw_grace_returned_{args.tag}.png"
            pet.screenshot(path=str(raw_grace_returned), omit_background=True)
            # 三态合成图：日常 / 小假期中 / 欢迎回来
            _raws = [raw_grace_normal, raw_grace_away, raw_grace_returned]
            _strip = make_bg(430 * 3, 460)
            for _i, _rp in enumerate(_raws):
                _panel = make_bg(430, 460)
                _im = Image.open(_rp).convert("RGBA")
                _panel.paste(_im, (65, 30), _im)
                _strip.paste(_panel, (430 * _i, 0))
            _strip.save(SHOT / f"k334_grace_card_{args.tag}.png")

            # M22d 欢迎回来态再歇 1 天：日期徽标 / 剩余 1 天 / 载荷正确；提前回来 returnedDays=1
            pet.locator("#mcActs button", has_text="歇 1 天").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'away' && window.__miniGraceState().days === 1 && document.querySelector('#mcBody .grc-badge').textContent === '12月22日 周二'", timeout=5000)
            m22d_away = pet.evaluate("""() => ({
              badge: document.querySelector('#mcBody .grc-badge').textContent,
              body: document.getElementById('mcBody').textContent,
              state: window.__miniGraceState()})""")
            m22d_last_action = grace["last_action"]
            pet.locator("#mcActs button", has_text="提前回来").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'returned' && window.__miniGraceState().returnedDays === 1", timeout=5000)
            m22d_back = pet.evaluate("() => window.__miniGraceState()")
            gets_before = grace["gets"]
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_timeout(250)
            m22d = {"away": m22d_away, "back": m22d_back, "last_action": m22d_last_action,
                    "away_posts": grace["away_posts"], "gets": grace["gets"] - gets_before}
            info["m22d"] = m22d
            ck("M22d_one_day_then_back_and_refresh",
               m22d_away["badge"] == "12月22日 周二" and "还有 1 天" in m22d_away["body"]
               and m22d_away["state"]["days"] == 1 and m22d_away["state"]["ambientAway"] is True
               and m22d["last_action"] == {"days": 1} and m22d["away_posts"] == 2
               and m22d_back["phase"] == "returned" and m22d_back["returnedDays"] == 1
               and m22d_back["ambientAway"] is False and m22d["gets"] >= 1, m22d)

            # M22e 30 秒静默轮询：同签名不重绘；欢迎期结束回日常才重绘
            rc0 = pet.evaluate("() => window.__miniGraceState().renderCount")
            gets0 = grace["gets"]
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_timeout(250)
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_timeout(250)
            m22e_same = pet.evaluate("() => ({rc: window.__miniGraceState().renderCount, state: window.__miniGraceState()})")
            grace["phase"] = "normal"
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_function("() => window.__miniGraceState().phase === 'normal' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '它不记欠账'", timeout=5000)
            m22e_normal = pet.evaluate("""() => ({
              rc: window.__miniGraceState().renderCount, state: window.__miniGraceState(),
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; })})""")
            m22e = {"same": m22e_same, "normal": m22e_normal, "rc0": rc0,
                    "gets": grace["gets"] - gets0}
            info["m22e"] = m22e
            ck("M22e_silent_poll_same_sig_then_redraw",
               m22e_same["rc"] == rc0 and m22e["gets"] >= 3
               and m22e_normal["rc"] > rc0 and m22e_normal["state"]["phase"] == "normal"
               and m22e_normal["state"]["ambientAway"] is False
               and m22e_normal["state"]["ambientPhase"] == "normal"
               and m22e_normal["acts"] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"], m22e)

            # M22f 收起卡片后 ambient 门控仍在：小假期中不冒气泡/不涨未读；回日常恢复；Esc 清理
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            grace.update({"phase": "away", "days": 3, "started_at": GRACE_T0, "until": GRACE_T0 + 3 * 86400000})
            pet.evaluate("() => window.__miniGraceSyncAmbient()")
            pet.wait_for_function("() => window.__miniGraceState().ambientAway === true", timeout=4000)
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '1'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.chatfocus', newValue: '0'}));
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '歇假中别冒出来', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(250)
            m22f_away = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent,
              state: window.__miniGraceState(), ui: window.__miniUiState(),
              visible: Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; })})""")
            grace["phase"] = "normal"
            pet.evaluate("() => window.__miniGraceSyncAmbient()")
            pet.wait_for_function("() => window.__miniGraceState().ambientAway === false && window.__miniGraceState().ambientPhase === 'normal'", timeout=4000)
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '照常啦', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(300)
            m22f_free = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent,
              state: window.__miniGraceState(), overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m22f = {"away": m22f_away, "free": m22f_free}
            info["m22f"] = m22f
            ck("M22f_ambient_gate_after_close_and_release",
               m22f_away["state"]["cardMode"] == "" and m22f_away["state"]["hasTimer"] is False
               and m22f_away["state"]["graceClass"] is False and m22f_away["state"]["ambientAway"] is True
               and m22f_away["state"]["ambientPhase"] == "away"
               and m22f_away["unread"]["count"] == 0 and m22f_away["unread"]["dot"] is False
               and m22f_away["bubbleHidden"] is True and m22f_away["visible"] == []
               and m22f_free["state"]["ambientAway"] is False and m22f_free["state"]["ambientPhase"] == "normal"
               and m22f_free["unread"]["count"] == 1 and m22f_free["unread"]["dot"] is True
               and m22f_free["bubbleHidden"] is False and "照常啦" in m22f_free["bubbleText"]
               and m22f_free["overflow"] <= 1, m22f)

            # M22g 首次加载失败：只给「重试」；重试成功恢复；刷新失败保留旧 DOM + 唯一 stale；Esc 清理
            grace.update({"phase": "normal", "days": 0, "until": 0, "started_at": 0,
                          "returned_at": 0, "returned_days": 0, "fail_get": 0, "fail_action": 0})
            pet.evaluate("""() => {
              window.__grRealFetch2 = window.fetch.bind(window);
              window.__grFailOnce = true;
              window.fetch = function (url, opts) {
                if (window.__grFailOnce && String(url).indexOf('/api/pet/grace') === 0
                    && String(url).indexOf('/away') < 0 && String(url).indexOf('/back') < 0) {
                  window.__grFailOnce = false;
                  return Promise.resolve(new Response('{}', {status: 500, headers: {'Content-Type': 'application/json'}}));
                }
                return window.__grRealFetch2(url, opts);
              };
            }""")
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miGrace").click()
            pet.wait_for_function("() => document.getElementById('mcBody').textContent.includes('暂时没问到它现在是不是在歇假。')", timeout=4000)
            m22g_err = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return {t: b.textContent, d: b.disabled}; }),
              state: window.__miniGraceState(), ui: window.__miniUiState()})""")
            pet.evaluate("() => { window.fetch = window.__grRealFetch2; }")
            pet.locator("#mcActs button", has_text="重试").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'normal' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '它不记欠账'", timeout=5000)
            m22g_ok = pet.evaluate("""() => ({
              body: document.getElementById('mcBody').textContent,
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              state: window.__miniGraceState()})""")
            grace["fail_get"] = 1
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .grc-stale').length === 1", timeout=4000)
            m22g_stale = pet.evaluate("""() => ({
              stale: document.querySelectorAll('#miniCard .grc-stale').length,
              staleText: (document.querySelector('#miniCard .grc-stale') || {}).textContent || '',
              nowTitle: (document.querySelector('#mcBody .grc-now b') || {}).textContent || '',
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              state: window.__miniGraceState()})""")
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .grc-stale').length === 0 && window.__miniGraceState().busy === false", timeout=5000)
            m22g_recover = pet.evaluate("() => window.__miniGraceState()")
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m22g_esc = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, state: window.__miniGraceState(), ui: window.__miniUiState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            m22g = {"err": m22g_err, "ok": m22g_ok, "stale": m22g_stale,
                    "recover": m22g_recover, "esc": m22g_esc}
            info["m22g"] = m22g
            ck("M22g_first_load_fail_retry_poll_stale_and_esc",
               "暂时没问到它现在是不是在歇假。" in m22g_err["body"]
               and m22g_err["acts"] == [{"t": "重试", "d": False}]
               and m22g_err["state"]["cardMode"] == "grace" and m22g_err["state"]["graceClass"] is True
               and m22g_err["state"]["busy"] is False and m22g_err["state"]["stale"] is False
               and "它不记欠账" in m22g_ok["body"]
               and m22g_ok["acts"] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"]
               and m22g_ok["state"]["hasTimer"] is True and m22g_ok["state"]["ambientAway"] is False
               and m22g_stale["stale"] == 1
               and m22g_stale["staleText"] == "刚才没问到，先看上次的状态。"
               and m22g_stale["nowTitle"] == "它不记欠账"
               and all(not d for d in m22g_stale["actsDisabled"])
               and m22g_stale["state"]["stale"] is True and m22g_stale["state"]["busy"] is False
               and m22g_recover["stale"] is False
               and m22g_esc["visible"] == [] and not m22g_esc["ui"]["cardOpen"]
               and not m22g_esc["ui"]["menuOpen"] and m22g_esc["state"]["cardMode"] == ""
               and m22g_esc["state"]["hasTimer"] is False
               and m22g_esc["state"]["graceClass"] is False and m22g_esc["overflow"] <= 1, m22g)

            # ===== K497–K516 安静一会儿：卡片第 10 项「歇一歇」里短时安静 =====
            quiet.update({"phase": "normal", "minutes": 0, "ended_minutes": 0, "until": 0,
                          "ended_at": 0, "fail_get": 0, "fail_action": 0})
            grace.update({"phase": "normal", "days": 0, "until": 0, "started_at": 0,
                          "returned_at": 0, "returned_days": 0, "fail_get": 0, "fail_action": 0})
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miGrace").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'normal' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '它不记欠账'", timeout=5000)

            # M24a 日常卡片：两行按钮（安静 3 档 + 歇假 3 档）+ 刷新，紧凑不溢出
            m24a = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const body = document.getElementById('mcBody');
              const qrow = document.querySelector('#mcActs .grc-quiet-row');
              const drow = document.querySelector('#mcActs .grc-grace-row');
              const btn = function (x) { return {t: x.textContent, minutes: x.dataset.minutes || null, days: x.dataset.days || null, d: x.disabled, primary: x.className === 'primary'}; };
              return {
                title: document.getElementById('mcTitle').textContent,
                qbtns: qrow ? Array.from(qrow.querySelectorAll('button')).map(btn) : [],
                dbtns: drow ? Array.from(drow.querySelectorAll('button')).map(btn) : [],
                acts: Array.from(document.querySelectorAll('#mcActs > button')).map(btn),
                body: body.textContent, state: window.__miniGraceState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: body.scrollWidth - body.clientWidth, scrollH: body.scrollHeight - body.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            info["m24a"] = m24a
            ck("M24a_quiet_normal_buttons_compact",
               m24a["title"] == "歇一歇"
               and [b["t"] for b in m24a["qbtns"]] == ["安静 30 分", "安静 1 时", "安静 2 时"]
               and [b["minutes"] for b in m24a["qbtns"]] == ["30", "60", "120"]
               and [b["t"] for b in m24a["dbtns"]] == ["歇 1 天", "歇 3 天", "歇 7 天"]
               and [b["days"] for b in m24a["dbtns"]] == ["1", "3", "7"]
               and [b["t"] for b in m24a["acts"]] == ["刷新"]
               and GRACE_NORMAL_LINE in m24a["body"] and "到点自己恢复" not in m24a["body"]
               and all(not b["d"] for b in m24a["qbtns"] + m24a["dbtns"] + m24a["acts"])
               and m24a["state"]["quietPhase"] == "normal" and m24a["state"]["ambientQuiet"] is False
               and m24a["overflow"] <= 1 and m24a["scrollW"] <= 1 and m24a["scrollH"] <= 2
               and m24a["cardH"] <= 248, m24a)

            # M24b 点「安静 1 时」：请求中全部禁用、旧 DOM 保留；成功切到安静中 + 到点徽标 + 提前结束
            pet.evaluate("""() => {
              window.__qRealFetch = window.fetch.bind(window);
              window.__qHold = true;
              window.fetch = function (url, opts) {
                if (window.__qHold && String(url).indexOf('/api/pet/quiet/start') >= 0) {
                  window.__qHold = false;
                  return new Promise(function (res) {
                    setTimeout(function () { res(window.__qRealFetch(url, opts)); }, 500);
                  });
                }
                return window.__qRealFetch(url, opts);
              };
            }""")
            pet.locator("#mcActs button", has_text="安静 1 时").click()
            pet.wait_for_function("() => window.__miniGraceState().busy === true", timeout=2500)
            m24b_busy = pet.evaluate("""() => ({
              state: window.__miniGraceState(),
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              nowTitle: (document.querySelector('#mcBody .grc-now b') || {}).textContent || '',
              body: document.getElementById('mcBody').textContent})""")
            pet.wait_for_function("() => window.__miniGraceState().quietActive === true && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静一会儿中'", timeout=6000)
            pet.evaluate("() => { window.fetch = window.__qRealFetch; }")
            m24b_on = pet.evaluate("""() => {
              const card = document.getElementById('miniCard');
              const body = document.getElementById('mcBody');
              return {
                nowTitle: (body.querySelector('.grc-now b') || {}).textContent || '',
                badge: (body.querySelector('.grc-badge') || {}).textContent || '',
                badgeCls: (body.querySelector('.grc-badge') || {}).className || '',
                line: (body.querySelector('.grc-line') || {}).textContent || '',
                subs: Array.from(body.querySelectorAll('.grc-sub')).map(function (x) { return x.textContent; }),
                body: body.textContent,
                acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                state: window.__miniGraceState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollW: body.scrollWidth - body.clientWidth, scrollH: body.scrollHeight - body.clientHeight,
                cardH: card.getBoundingClientRect().height};
            }""")
            m24b = {"busy": m24b_busy, "on": m24b_on, "posts": quiet["start_posts"], "last_action": quiet["last_action"]}
            info["m24b"] = m24b
            ck("M24b_start_60_busy_then_quiet_state",
               all(m24b_busy["actsDisabled"]) and m24b_busy["state"]["busy"] is True
               and m24b_busy["nowTitle"] == "它不记欠账" and "不攒提醒" in m24b_busy["body"]
               and m24b["posts"] == 1 and m24b["last_action"] == {"minutes": 60}
               and m24b_on["nowTitle"] == "安静一会儿中" and m24b_on["badge"] == "14:40"
               and "quiet" in m24b_on["badgeCls"] and m24b_on["line"] == QUIET_ACTIVE_LINE
               and QUIET_ACTIVE_SUB in m24b_on["subs"] and "还有 1 小时" in m24b_on["subs"]
               and m24b_on["acts"] == ["提前结束", "刷新"]
               and m24b_on["state"]["quietPhase"] == "quiet" and m24b_on["state"]["quietActive"] is True
               and m24b_on["state"]["quietMinutes"] == 60 and m24b_on["state"]["quietUntilText"] == "14:40"
               and m24b_on["state"]["ambientQuiet"] is True and m24b_on["state"]["ambientQuietPhase"] == "quiet"
               and m24b_on["state"]["stale"] is False
               and m24b_on["overflow"] <= 1 and m24b_on["scrollW"] <= 1 and m24b_on["scrollH"] <= 2
               and m24b_on["cardH"] <= 248, m24b)
            raw_quiet_active = SHOT / f"raw_quiet_active_{args.tag}.png"
            pet.screenshot(path=str(raw_quiet_active), omit_background=True)

            # M24c 收起卡片后安静门控仍在：不冒泡/不涨未读；结束后恢复
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            pet.evaluate("() => window.__miniQuietSyncAmbient()")
            pet.wait_for_function("() => window.__miniGraceState().ambientQuiet === true", timeout=4000)
            m24c_before = pet.evaluate("() => window.__miniUnreadState()")
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '安静中别冒泡', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(250)
            m24c_quiet = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent, state: window.__miniGraceState(),
              visible: Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; })})""")
            quiet.update({"phase": "ended", "minutes": 0, "ended_minutes": 60, "until": 0, "ended_at": 1797814800000 + 60000})
            pet.evaluate("() => window.__miniQuietSyncAmbient()")
            pet.wait_for_function("() => window.__miniGraceState().ambientQuiet === false && window.__miniGraceState().ambientQuietPhase === 'ended'", timeout=4000)
            pet.evaluate("""() => {
              window.dispatchEvent(new StorageEvent('storage', {key: 'deskpet.mini.say', newValue: JSON.stringify({text: '安静结束啦', at: Date.now(), emotion: 'happy'})}));
            }""")
            pet.wait_for_timeout(300)
            m24c_free = pet.evaluate("""() => ({
              unread: window.__miniUnreadState(), bubbleHidden: document.getElementById('petBubble').hidden,
              bubbleText: document.getElementById('petBubble').textContent, state: window.__miniGraceState(),
              overflow: document.documentElement.scrollWidth - window.innerWidth})""")
            m24c = {"before": m24c_before, "quiet": m24c_quiet, "free": m24c_free}
            info["m24c"] = m24c
            ck("M24c_ambient_gate_after_close_and_release",
               m24c_quiet["state"]["cardMode"] == "" and m24c_quiet["state"]["ambientQuiet"] is True
               and m24c_quiet["unread"] == m24c_before
               and m24c_quiet["bubbleHidden"] is True and m24c_quiet["visible"] == []
               and m24c_free["state"]["ambientQuiet"] is False
               and m24c_free["unread"]["count"] == m24c_before["count"] + 1 and m24c_free["unread"]["dot"] is True
               and m24c_free["bubbleHidden"] is False and "安静结束啦" in m24c_free["bubbleText"]
               and m24c_free["overflow"] <= 1, m24c)

            # M24d 再打开：刚结束态「安静结束啦 / 刚结束」，下方仍有安静与歇假按钮
            pet.mouse.click(150, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=4000)
            pet.locator("#miGrace").click()
            pet.wait_for_function("() => window.__miniGraceState().quietPhase === 'ended' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静结束啦'", timeout=5000)
            m24d = pet.evaluate("""() => {
              const card = document.getElementById('miniCard'), body = document.getElementById('mcBody');
              return {
                title: (body.querySelector('.grc-now b') || {}).textContent || '',
                badge: (body.querySelector('.grc-badge') || {}).textContent || '',
                badgeCls: (body.querySelector('.grc-badge') || {}).className || '',
                line: (body.querySelector('.grc-line') || {}).textContent || '',
                body: body.textContent,
                acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
                state: window.__miniGraceState(),
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                scrollH: body.scrollHeight - body.clientHeight, cardH: card.getBoundingClientRect().height};
            }""")
            info["m24d"] = m24d
            raw_quiet_ended = SHOT / f"raw_quiet_ended_{args.tag}.png"
            pet.screenshot(path=str(raw_quiet_ended), omit_background=True)
            ck("M24d_quiet_ended_card",
               m24d["title"] == "安静结束啦" and m24d["badge"] == "刚结束" and "quiet" in m24d["badgeCls"]
               and m24d["line"] == QUIET_ENDED_LINE and "不隐藏桌宠" in m24d["body"]
               and m24d["acts"] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"]
               and m24d["state"]["quietPhase"] == "ended" and m24d["state"]["quietEnded"] is True
               and m24d["state"]["ambientQuiet"] is False and m24d["state"]["stale"] is False
               and m24d["overflow"] <= 1 and m24d["scrollH"] <= 2 and m24d["cardH"] <= 248, m24d)

            # M24e 安静失败保留旧 DOM + 唯一 stale；重点 30 分成功；再「提前结束」→ 刚结束
            quiet["fail_action"] = 1
            pet.locator("#mcActs button", has_text="安静 30 分").click()
            pet.wait_for_function("() => document.querySelectorAll('#miniCard .grc-stale').length === 1", timeout=4000)
            m24e_fail = pet.evaluate("""() => ({
              stale: document.querySelectorAll('#miniCard .grc-stale').length,
              staleText: (document.querySelector('#miniCard .grc-stale') || {}).textContent || '',
              nowTitle: (document.querySelector('#mcBody .grc-now b') || {}).textContent || '',
              body: document.getElementById('mcBody').textContent,
              actsDisabled: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.disabled; }),
              state: window.__miniGraceState()})""")
            pet.locator("#mcActs button", has_text="安静 30 分").click()
            pet.wait_for_function("() => window.__miniGraceState().quietActive === true && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静一会儿中'", timeout=5000)
            m24e_on = pet.evaluate("""() => ({badge: document.querySelector('#mcBody .grc-badge').textContent,
              body: document.getElementById('mcBody').textContent, state: window.__miniGraceState()})""")
            m24e_last = quiet["last_action"]
            pet.locator("#mcActs button", has_text="提前结束").click()
            pet.wait_for_function("() => window.__miniGraceState().quietPhase === 'ended' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静结束啦'", timeout=5000)
            m24e_end = pet.evaluate("""() => {
              const card = document.getElementById('miniCard'), body = document.getElementById('mcBody');
              return {badge: document.querySelector('#mcBody .grc-badge').textContent, state: window.__miniGraceState(),
                      stale: document.querySelectorAll('#miniCard .grc-stale').length,
                      cardH: card.getBoundingClientRect().height, scrollH: body.scrollHeight - body.clientHeight}; }""")
            m24e = {"fail": m24e_fail, "on": m24e_on, "end": m24e_end,
                    "start_posts": quiet["start_posts"], "stop_posts": quiet["stop_posts"], "last_action": m24e_last}
            info["m24e"] = m24e
            ck("M24e_quiet_failure_stale_then_restart_and_stop",
               m24e_fail["stale"] == 1 and m24e_fail["staleText"] == "刚才没改成，先保留原来的。"
               and m24e_fail["nowTitle"] == "安静结束啦" and QUIET_ENDED_LINE in m24e_fail["body"]
               and all(not d for d in m24e_fail["actsDisabled"]) and m24e_fail["state"]["busy"] is False
               and m24e_fail["state"]["quietPhase"] == "ended"
               and m24e["start_posts"] == 3 and m24e["stop_posts"] == 1 and m24e["last_action"] == {"minutes": 30}
               and m24e_on["badge"] == "14:10" and m24e_on["state"]["quietActive"] is True
               and m24e_on["state"]["quietMinutes"] == 30 and QUIET_ACTIVE_LINE in m24e_on["body"]
               and m24e_end["badge"] == "刚结束" and m24e_end["state"]["quietPhase"] == "ended"
               and m24e_end["state"]["ambientQuiet"] is False and m24e_end["stale"] == 0
               and m24e_end["cardH"] <= 248 and m24e_end["scrollH"] <= 2, m24e)

            # M24f 小假期中卡片只给提前回来/刷新，不显示安静按钮；回来后恢复；回日常
            grace.update({"phase": "away", "days": 3, "started_at": GRACE_T0, "until": GRACE_T0 + 3 * 86400000})
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'away' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '小假期中'", timeout=5000)
            m24f_away = pet.evaluate("""() => ({
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              quietRows: document.querySelectorAll('#mcBody .grc-quiet-row').length,
              state: window.__miniGraceState()})""")
            pet.locator("#mcActs button", has_text="提前回来").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'returned' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '欢迎回来'", timeout=5000)
            m24f_back = pet.evaluate("""() => ({
              acts: Array.from(document.querySelectorAll('#mcActs button')).map(function (b) { return b.textContent; }),
              quietRows: document.querySelectorAll('#mcActs .grc-quiet-row button').length,
              state: window.__miniGraceState()})""")
            grace.update({"phase": "normal", "days": 0, "until": 0, "started_at": 0, "returned_at": 0, "returned_days": 0})
            quiet.update({"phase": "normal", "minutes": 0, "ended_minutes": 0, "until": 0, "ended_at": 0})
            pet.locator("#mcActs button", has_text="刷新").click()
            pet.wait_for_function("() => window.__miniGraceState().phase === 'normal' && window.__miniGraceState().quietPhase === 'normal' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '它不记欠账'", timeout=5000)
            m24f = {"away": m24f_away, "back": m24f_back}
            info["m24f"] = m24f
            ck("M24f_away_hides_quiet_buttons_then_back_restores",
               m24f_away["acts"] == ["提前回来", "刷新"] and m24f_away["quietRows"] == 0
               and m24f_away["state"]["ambientAway"] is True and m24f_away["state"]["ambientQuiet"] is False
               and m24f_back["acts"] == ["安静 30 分", "安静 1 时", "安静 2 时", "歇 1 天", "歇 3 天", "歇 7 天", "刷新"]
               and m24f_back["quietRows"] == 3 and m24f_back["state"]["ambientAway"] is False
               and m24f_back["state"]["welcome"] is True, m24f)

            # M24g 30 秒静默轮询：同签名不重绘；跨到安静中、再到刚结束都重绘；Esc 清理只留桌宠
            rc0 = pet.evaluate("() => window.__miniGraceState().renderCount")
            qgets0 = quiet["gets"]
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_timeout(250)
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_timeout(250)
            m24g_same = pet.evaluate("() => window.__miniGraceState()")
            quiet.update({"phase": "quiet", "minutes": 30, "until": 1797814800000 + 30 * 60000, "ended_minutes": 0, "ended_at": 0})
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_function("() => window.__miniGraceState().quietActive === true && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静一会儿中'", timeout=5000)
            m24g_on = pet.evaluate("() => ({rc: window.__miniGraceState().renderCount, state: window.__miniGraceState()})")
            quiet.update({"phase": "ended", "minutes": 0, "ended_minutes": 30, "until": 0, "ended_at": 1797814800000 + 30 * 60000 + 1000})
            pet.evaluate("() => window.__miniGraceRefresh()")
            pet.wait_for_function("() => window.__miniGraceState().quietPhase === 'ended' && document.querySelector('#mcBody .grc-now b') && document.querySelector('#mcBody .grc-now b').textContent === '安静结束啦'", timeout=5000)
            m24g_end = pet.evaluate("() => ({rc: window.__miniGraceState().renderCount, state: window.__miniGraceState()})")
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            m24g_esc = pet.evaluate("""() => {
              const visible = Array.from(document.getElementById('stage').children).filter(function (el) {
                return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none';
              }).map(function (el) { return el.id; });
              return {visible: visible, state: window.__miniGraceState(), ui: window.__miniUiState(),
                      overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            m24g = {"rc0": rc0, "same": m24g_same, "on": m24g_on, "end": m24g_end, "esc": m24g_esc,
                    "gets": quiet["gets"] - qgets0}
            info["m24g"] = m24g
            ck("M24g_silent_poll_same_then_quiet_transitions_and_esc",
               m24g_same["renderCount"] == rc0 and m24g["gets"] >= 3
               and m24g_on["rc"] > rc0 and m24g_on["state"]["quietActive"] is True
               and m24g_on["state"]["ambientQuiet"] is True
               and m24g_end["rc"] > m24g_on["rc"] and m24g_end["state"]["quietPhase"] == "ended"
               and m24g_end["state"]["ambientQuiet"] is False
               and m24g_esc["visible"] == [] and not m24g_esc["ui"]["cardOpen"]
               and not m24g_esc["ui"]["menuOpen"] and m24g_esc["state"]["cardMode"] == ""
               and m24g_esc["state"]["hasTimer"] is False and m24g_esc["state"]["graceClass"] is False
               and m24g_esc["overflow"] <= 1, m24g)
            grace.update({"phase": "normal", "days": 0, "until": 0, "started_at": 0, "returned_at": 0, "returned_days": 0})
            quiet.update({"phase": "normal", "minutes": 0, "ended_minutes": 0, "until": 0, "ended_at": 0})
            pet.evaluate("() => { window.__miniGraceSyncAmbient(); window.__miniQuietSyncAmbient(); }")
            pet.wait_for_timeout(200)

            # ===== K477 贴边躲一躲：只露 64px / 靠近探头 / 离开缩回 / 菜单与说话时保持整只 =====
            # 多页场景里 pet 可能不是前台页，CSS transition 会被浏览器挂起；先切到前台再按真实几何等待
            pet.bring_to_front()
            pet.mouse.move(290, 20)
            pet.evaluate("() => { try { localStorage.removeItem('deskpet.edge.hint'); } catch (e) {} }")
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'left', tucked: true})")
            wait_pet_rect(pet, -86, 114)
            pet.wait_for_timeout(80)
            m23a = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(), transform: t,
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100,
                bubbleHidden: document.getElementById('petBubble').hidden,
                bubbleText: document.getElementById('petBubble').textContent,
                bubbleRect: document.getElementById('petBubble').getBoundingClientRect().toJSON(),
                hint: localStorage.getItem('deskpet.edge.hint'),
                overflow: document.documentElement.scrollWidth - window.innerWidth}; }""")
            info["m23a"] = m23a
            ck("M23a_left_tuck_only_64px_and_first_hint",
               m23a["state"]["side"] == "left" and m23a["state"]["tucked"] is True
               and m23a["state"]["mainTucked"] is True and m23a["state"]["peeking"] is False
               and m23a["state"]["held"] is False and m23a["state"]["bubbleHold"] is False
               and "edge-left" in m23a["state"]["classes"] and "edge-tucked" in m23a["state"]["classes"]
               and m23a["state"]["rect"]["right"] == 114 and m23a["state"]["rect"]["left"] == -86
               and abs(m23a["tx"] + 136) <= 0.6
               and m23a["bubbleHidden"] is False and "碰一下我就出来" in m23a["bubbleText"]
               and m23a["bubbleRect"]["left"] >= 50 and m23a["bubbleRect"]["right"] <= 300
               and m23a["hint"] == "1" and m23a["overflow"] <= 1, m23a)
            pet.evaluate("() => { document.getElementById('petBubble').hidden = true; }")

            # M23b 鼠标靠近露出的 64px 就整只探头；停在贴边热区不缩回；移到别处 1.8s 自动缩回
            pet.mouse.move(120, 300)
            pet.wait_for_function("() => window.__miniEdgeState().peeking === true", timeout=3000)
            wait_pet_rect(pet, 50, 250)
            pet.wait_for_timeout(80)
            m23b_peek = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(), transform: t,
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100,
                lastIgnore: window.__calls.filter(function (c) { return c[0] === 'ignore'; }).slice(-1)[0] || null}; }""")
            pet.mouse.move(118, 300)
            pet.wait_for_timeout(250)
            m23b_stay = pet.evaluate("() => window.__miniEdgeState()")
            pet.mouse.move(290, 20)
            pet.wait_for_timeout(250)
            m23b_away = pet.evaluate("() => window.__miniEdgeState()")
            wait_pet_rect(pet, -86, 114, timeout=3500)
            pet.wait_for_timeout(80)
            m23b_retuck = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(),
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100}; }""")
            m23b = {"peek": m23b_peek, "stay": m23b_stay, "away": m23b_away, "retuck": m23b_retuck}
            info["m23b"] = m23b
            ck("M23b_hover_peeks_hot_stays_then_auto_retuck",
               m23b_peek["state"]["peeking"] is True and m23b_peek["state"]["tucked"] is False
               and m23b_peek["state"]["rect"]["left"] == 50 and m23b_peek["state"]["rect"]["right"] == 250
               and m23b_peek["state"]["timer"] is False and m23b_peek["lastIgnore"] == ["ignore", False]
               and abs(m23b_peek["tx"]) <= 0.6
               and m23b_stay["peeking"] is True and m23b_stay["tucked"] is False
               and m23b_stay["timer"] is False and m23b_stay["catch"] is True
               and m23b_away["peeking"] is True and m23b_away["tucked"] is False and m23b_away["timer"] is True
               and m23b_retuck["state"]["tucked"] is True and m23b_retuck["state"]["peeking"] is False
               and m23b_retuck["state"]["rect"]["right"] == 114 and m23b_retuck["state"]["rect"]["left"] == -86 and m23b_retuck["state"]["timer"] is False
               and abs(m23b_retuck["tx"] + 136) <= 0.6, m23b)

            # M23c 点露出的半边能弹菜单；菜单打开期间保持整只；Esc 后仍在边缘热区则继续探头，移开再缩回
            pet.mouse.click(80, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=3000)
            wait_pet_rect(pet, 50, 250)
            pet.wait_for_timeout(80)
            m23c_open = pet.evaluate("""() => ({state: window.__miniEdgeState(),
              menuOpen: !document.getElementById('petMenu').hidden,
              menuRect: document.getElementById('petMenu').getBoundingClientRect().toJSON(),
              calls: window.__calls.filter(function (c) { return c[0] === 'dragEnd'; }).length})""")
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('petMenu').hidden", timeout=3000)
            pet.wait_for_timeout(150)
            m23c_esc = pet.evaluate("() => ({state: window.__miniEdgeState(), menuOpen: !document.getElementById('petMenu').hidden})")
            pet.mouse.move(290, 20)
            pet.wait_for_timeout(250)
            m23c_away = pet.evaluate("() => window.__miniEdgeState()")
            wait_pet_rect(pet, -86, 114, timeout=3500)
            pet.wait_for_timeout(80)
            m23c_retuck = pet.evaluate("() => window.__miniEdgeState()")
            m23c = {"open": m23c_open, "esc": m23c_esc, "away": m23c_away, "retuck": m23c_retuck}
            info["m23c"] = m23c
            ck("M23c_sliver_click_menu_keeps_full_then_esc_retuck",
               m23c_open["menuOpen"] is True and m23c_open["state"]["held"] is True
               and m23c_open["state"]["tucked"] is False and m23c_open["state"]["peeking"] is True
               and m23c_open["state"]["rect"]["left"] == 50 and m23c_open["state"]["rect"]["right"] == 250
               and m23c_open["calls"] >= 1
               and m23c_open["menuRect"]["left"] >= 50 and m23c_open["menuRect"]["right"] <= 300
               and m23c_esc["menuOpen"] is False and m23c_esc["state"]["held"] is False
               and m23c_esc["state"]["peeking"] is True and m23c_esc["state"]["tucked"] is False
               and m23c_away["timer"] is True and m23c_retuck["tucked"] is True
               and m23c_retuck["rect"]["right"] == 114, m23c)

            # M23d 躲着时有新话要说：临时整只探出来（bubbleHold），清掉气泡后自动缩回
            pet.evaluate("""() => window.dispatchEvent(new StorageEvent('storage', {
              key: 'deskpet.mini.say',
              newValue: JSON.stringify({text: '贴着边也能说一句', at: Date.now(), emotion: 'happy'})}))""")
            pet.wait_for_function("() => { const b = document.getElementById('petBubble'); return !b.hidden && b.textContent.indexOf('贴着边也能说一句') >= 0; }", timeout=4000)
            wait_pet_rect(pet, 50, 250)
            pet.wait_for_timeout(80)
            m23d_talk = pet.evaluate("""() => ({state: window.__miniEdgeState(),
              bubble: document.getElementById('petBubble').textContent,
              bubbleRect: document.getElementById('petBubble').getBoundingClientRect().toJSON()})""")
            pet.evaluate("() => window.__miniQuiet()")
            wait_pet_rect(pet, -86, 114, timeout=3000)
            pet.wait_for_timeout(80)
            m23d_after = pet.evaluate("() => ({state: window.__miniEdgeState(), bubbleHidden: document.getElementById('petBubble').hidden})")
            m23d = {"talk": m23d_talk, "after": m23d_after}
            info["m23d"] = m23d
            ck("M23d_talk_peeks_temporarily_then_retucks",
               "贴着边也能说一句" in m23d_talk["bubble"] and m23d_talk["state"]["bubbleHold"] is True
               and m23d_talk["bubbleRect"]["left"] >= 50 and m23d_talk["bubbleRect"]["right"] <= 300
               and m23d_talk["state"]["held"] is True and m23d_talk["state"]["tucked"] is False
               and m23d_talk["state"]["rect"]["left"] == 50 and m23d_talk["state"]["rect"]["right"] == 250
               and m23d_after["bubbleHidden"] is True and m23d_after["state"]["bubbleHold"] is False
               and m23d_after["state"]["held"] is False and m23d_after["state"]["tucked"] is True
               and m23d_after["state"]["rect"]["right"] == 114, m23d)

            # M23e 右侧贴边对称：只露右缘 64px；鼠标在右缘热区→探头；离开→缩回
            pet.mouse.move(10, 20)
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'right', tucked: true})")
            wait_pet_rect(pet, 186, 386)
            pet.wait_for_timeout(80)
            m23e_tuck = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(), transform: t,
                petScale: getComputedStyle(document.getElementById('pet')).scale,
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100}; }""")
            pet.evaluate("""() => window.dispatchEvent(new StorageEvent('storage', {
              key: 'deskpet.mini.say',
              newValue: JSON.stringify({text: '右边也说一句', at: Date.now(), emotion: 'happy'})}))""")
            pet.wait_for_function("() => { const b = document.getElementById('petBubble'); return !b.hidden && b.textContent.indexOf('右边也说一句') >= 0; }", timeout=4000)
            wait_pet_rect(pet, 50, 250)
            pet.wait_for_timeout(80)
            m23e_talk = pet.evaluate("""() => ({state: window.__miniEdgeState(),
              bubble: document.getElementById('petBubble').textContent,
              bubbleRect: document.getElementById('petBubble').getBoundingClientRect().toJSON()})""")
            pet.evaluate("() => window.__miniQuiet()")
            wait_pet_rect(pet, 186, 386, timeout=3000)
            pet.wait_for_timeout(80)
            m23e_talk_after = pet.evaluate("() => window.__miniEdgeState()")
            pet.mouse.move(180, 300)
            pet.wait_for_function("() => window.__miniEdgeState().peeking === true", timeout=3000)
            wait_pet_rect(pet, 50, 250)
            pet.wait_for_timeout(80)
            m23e_peek = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(),
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100,
                lastIgnore: window.__calls.filter(function (c) { return c[0] === 'ignore'; }).slice(-1)[0] || null}; }""")
            pet.mouse.move(10, 20)
            pet.wait_for_timeout(250)
            m23e_away = pet.evaluate("() => window.__miniEdgeState()")
            wait_pet_rect(pet, 186, 386, timeout=3500)
            pet.wait_for_timeout(80)
            m23e_retuck = pet.evaluate("""() => { const t = getComputedStyle(document.getElementById('petWrap')).transform;
              return {state: window.__miniEdgeState(),
                tx: (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100}; }""")
            m23e = {"tuck": m23e_tuck, "talk": m23e_talk, "talkAfter": m23e_talk_after,
                    "peek": m23e_peek, "away": m23e_away, "retuck": m23e_retuck}
            info["m23e"] = m23e
            ck("M23e_right_side_symmetric",
               m23e_tuck["state"]["side"] == "right" and m23e_tuck["state"]["tucked"] is True
               and "edge-right" in m23e_tuck["state"]["classes"] and "edge-tucked" in m23e_tuck["state"]["classes"]
               and m23e_tuck["state"]["rect"]["left"] == 186 and m23e_tuck["state"]["rect"]["right"] == 386
               and abs(m23e_tuck["tx"] - 136) <= 0.6 and m23e_tuck["petScale"] == "-1 1"
               and m23e_peek["state"]["peeking"] is True and m23e_peek["state"]["catch"] is True
               and m23e_peek["state"]["rect"]["left"] == 50 and m23e_peek["state"]["rect"]["right"] == 250
               and m23e_peek["state"]["timer"] is False and m23e_peek["lastIgnore"] == ["ignore", False]
               and abs(m23e_peek["tx"]) <= 0.6
               and "右边也说一句" in m23e["talk"]["bubble"] and m23e["talk"]["state"]["bubbleHold"] is True
               and m23e["talk"]["bubbleRect"]["left"] >= 0 and m23e["talk"]["bubbleRect"]["right"] <= 250
               and m23e_talk_after["tucked"] is True and m23e_talk_after["rect"]["left"] == 186
               and m23e_away["timer"] is True and m23e_retuck["state"]["tucked"] is True
               and m23e_retuck["state"]["rect"]["left"] == 186 and abs(m23e_retuck["tx"] - 136) <= 0.6, m23e)

            # M23f 拖住露出的半边：拖动中恢复整只、不误弹菜单；拖走后收到取消贴边即恢复正常
            pet.mouse.move(10, 20)
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'left', tucked: true})")
            wait_pet_rect(pet, -86, 114)
            pet.wait_for_timeout(80)
            pet.mouse.move(80, 300)
            pet.mouse.down()
            pet.mouse.move(160, 300, steps=5)
            pet.wait_for_timeout(120)
            m23f_drag = pet.evaluate("""() => ({state: window.__miniEdgeState(),
              tx: (function () { const t = getComputedStyle(document.getElementById('petWrap')).transform;
                return (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100; })(),
              dragging: document.getElementById('petWrap').classList.contains('dragging'),
              menuHidden: document.getElementById('petMenu').hidden,
              calls: window.__calls.map(function (c) { return c[0]; }).slice(-12)})""")
            pet.mouse.up()
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: '', tucked: false})")
            pet.wait_for_timeout(200)
            m23f_free = pet.evaluate("""() => ({state: window.__miniEdgeState(),
              tx: (function () { const t = getComputedStyle(document.getElementById('petWrap')).transform;
                return (!t || t === 'none') ? 0 : Math.round(new DOMMatrixReadOnly(t).m41 * 100) / 100; })()})""")
            m23f = {"drag": m23f_drag, "free": m23f_free}
            info["m23f"] = m23f
            ck("M23f_drag_from_sliver_shows_full_and_unpin_clears_edge",
               m23f_drag["dragging"] is True and m23f_drag["menuHidden"] is True
               and m23f_drag["state"]["held"] is True and m23f_drag["state"]["tucked"] is False
               and m23f_drag["state"]["rect"]["left"] == 50 and m23f_drag["state"]["rect"]["right"] == 250
               and abs(m23f_drag["tx"]) <= 0.6
               and "dragStart" in m23f_drag["calls"] and "dragMove" in m23f_drag["calls"]
               and m23f_free["state"]["side"] == "" and m23f_free["state"]["tucked"] is False
               and "edge-left" not in m23f_free["state"]["classes"] and "edge-tucked" not in m23f_free["state"]["classes"]
               and m23f_free["state"]["rect"]["left"] == 50 and m23f_free["state"]["rect"]["right"] == 250
               and abs(m23f_free["tx"]) <= 0.6, m23f)

            # M23g 提示只弹一次；坏消息/未知边/未躲状态都安全回退，不把桌宠藏丢
            pet.mouse.move(290, 20)
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'left', tucked: true})")
            wait_pet_rect(pet, -86, 114)
            pet.wait_for_timeout(80)
            m23g_again = pet.evaluate("() => ({state: window.__miniEdgeState(), bubbleHidden: document.getElementById('petBubble').hidden})")
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'top', tucked: true})")
            pet.wait_for_timeout(250)
            m23g_bad = pet.evaluate("() => window.__miniEdgeState()")
            pet.evaluate("() => window.__edgeCb && window.__edgeCb(null)")
            pet.wait_for_timeout(200)
            m23g_null = pet.evaluate("() => window.__miniEdgeState()")
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'left', tucked: false})")
            pet.wait_for_timeout(250)
            m23g_out = pet.evaluate("() => window.__miniEdgeState()")
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: '', tucked: false})")
            pet.wait_for_timeout(200)
            m23g_clear = pet.evaluate("() => ({state: window.__miniEdgeState(), overflow: document.documentElement.scrollWidth - window.innerWidth})")
            m23g = {"again": m23g_again, "bad": m23g_bad, "null": m23g_null, "out": m23g_out, "clear": m23g_clear}
            info["m23g"] = m23g
            ck("M23g_hint_once_bad_payload_fail_safe",
               m23g_again["bubbleHidden"] is True and m23g_again["state"]["tucked"] is True
               and m23g_bad["side"] == "" and m23g_bad["tucked"] is False and "edge-left" not in m23g_bad["classes"]
               and m23g_null["side"] == "" and m23g_null["tucked"] is False
               and m23g_out["side"] == "left" and m23g_out["tucked"] is False
               and m23g_out["rect"]["left"] == 50 and m23g_out["rect"]["right"] == 250
               and "edge-left" in m23g_out["classes"] and "edge-tucked" not in m23g_out["classes"]
               and m23g_clear["state"]["side"] == "" and m23g_clear["state"]["tucked"] is False
               and m23g_clear["overflow"] <= 1, m23g)

            # M23h 贴边时打开卡片：卡片往屏幕内侧收 50px，不被左缘裁掉；Esc 后自动缩回
            pet.mouse.move(290, 20)
            pet.evaluate("() => window.__edgeCb && window.__edgeCb({edge: 'left', tucked: true})")
            wait_pet_rect(pet, -86, 114)
            pet.wait_for_timeout(80)
            pet.mouse.click(80, 300)
            pet.wait_for_function("() => !document.getElementById('petMenu').hidden", timeout=3000)
            pet.locator("#miGrace").click()
            pet.wait_for_function("() => window.__miniGraceState().cardMode === 'grace' && !document.getElementById('miniCard').hidden && document.querySelector('#mcBody .grc-now')", timeout=5000)
            pet.wait_for_timeout(200)
            m23h_card = pet.evaluate("""() => { const c = document.getElementById('miniCard'); const r = c.getBoundingClientRect();
              return {rect: r.toJSON(), scrollW: c.scrollWidth, clientW: c.clientWidth, text: c.textContent.slice(0, 120),
                state: window.__miniEdgeState(), cardMode: window.__miniGraceState().cardMode}; }""")
            pet.mouse.move(290, 20)
            pet.keyboard.press("Escape")
            pet.wait_for_function("() => document.getElementById('miniCard').hidden", timeout=3000)
            wait_pet_rect(pet, -86, 114, timeout=3500)
            pet.wait_for_timeout(80)
            m23h_after = pet.evaluate("() => ({state: window.__miniEdgeState(), visible: Array.from(document.getElementById('stage').children).filter(function (el) { return el.id !== 'petWrap' && !el.hidden && getComputedStyle(el).display !== 'none'; }).map(function (el) { return el.id; })})")
            m23h = {"card": m23h_card, "after": m23h_after}
            info["m23h"] = m23h
            ck("M23h_card_kept_inside_screen_when_docked_then_retuck",
               m23h_card["cardMode"] == "grace" and "它不记欠账" in m23h_card["text"]
               and m23h_card["rect"]["left"] >= 50 and m23h_card["rect"]["right"] <= 300
               and m23h_card["scrollW"] <= m23h_card["clientW"] + 1
               and m23h_card["state"]["tucked"] is False and m23h_card["state"]["held"] is True
               and m23h_after["state"]["tucked"] is True and m23h_after["state"]["rect"]["right"] == 114
               and m23h_after["visible"] == [], m23h)

            # 静态约定：壳体标题/版本、main.js IPC、新页面文件
            shell_txt = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
            main_txt = (ROOT / "electron" / "app" / "main.js").read_text(encoding="utf-8")
            pre_txt = (ROOT / "electron" / "app" / "preload.js").read_text(encoding="utf-8")
            mini_txt = (ROOT / "web" / "mini.html").read_text(encoding="utf-8")
            chat_txt = (ROOT / "web" / "mini_chat.html").read_text(encoding="utf-8")
            feat_txt = (ROOT / "app" / "api" / "features.py").read_text(encoding="utf-8")
            life_txt = (ROOT / "app" / "core" / "micro_life.py").read_text(encoding="utf-8")
            goals_txt = (ROOT / "app" / "core" / "micro_goals.py").read_text(encoding="utf-8")
            rituals_txt = (ROOT / "app" / "core" / "rituals.py").read_text(encoding="utf-8")
            walk_txt = (ROOT / "app" / "core" / "curiosity_walk.py").read_text(encoding="utf-8")
            book_txt = (ROOT / "app" / "core" / "daybook.py").read_text(encoding="utf-8")
            week_txt = (ROOT / "app" / "core" / "weekbook.py").read_text(encoding="utf-8")
            eti_txt = (ROOT / "app" / "core" / "context_etiquette.py").read_text(encoding="utf-8")
            grace_txt = (ROOT / "app" / "core" / "forgiving_absence.py").read_text(encoding="utf-8")
            eti_watch_txt = (ROOT / "electron" / "app" / "etiquette-watch.js").read_text(encoding="utf-8")
            s1 = {"title": "只留桌宠" in shell_txt and "点它打开菜单" in shell_txt,
                  "ver": "20261221h" in shell_txt and "20261221d" not in (ROOT / "web" / "shell.html").read_text(encoding="utf-8"),
                  "ipc": all(k in main_txt for k in ["mini:show-chat", "mini:hide-chat", "mini:open-room", "mini:drag-start", "mini:drag-move", "mini:drag-end", "mini:ignore", "mini:quiet"]),
                  "preload": all(k in pre_txt for k in ["miniShowChat", "miniHideChat", "miniOpenRoom", "miniIgnore", "miniDragStart", "miniDragMove", "miniDragEnd", "onMiniQuiet"]),
                  "quiet_main": "function hideMiniChat()" in main_txt and "mini:quiet" in main_txt,
                  "music_card": all(k in mini_txt for k in ["miMusic", "openMusicCard", "/api/music/now", "/api/music/control", "听歌控制"]),
                  "music_auto": all(k in mini_txt for k in ["musicPollTimer", "function pollMusic", "setInterval(pollMusic, 5000)", "musicSigOf", "clearInterval(musicPollTimer)"]),
                  "water_time": all(k in mini_txt for k in ["上次喝过：", "下次提醒：", "last_done_at", "snooze_until"]),
                  "water_auto": all(k in mini_txt for k in ["waterPollTimer", "function pollWater", "setInterval(pollWater, 30000)", "clearInterval(waterPollTimer)"]),
                  "water_busy": all(k in mini_txt for k in ["setWaterButtonsBusy", "window.__miniWaterState"]),
                  "weather_stale": all(k in mini_txt for k in ["lastWeather", "刚才没刷到", "wx-stale"]),
                  "weather_auto": all(k in mini_txt for k in ["weatherPollTimer", "function pollWeather", "setInterval(pollWeather, 300000)", "wx-updated", "更新于 ", "clearInterval(weatherPollTimer)"]),
                  "work_strip": all(k in chat_txt for k in ["workStrip", "/api/pet/work-status", "refreshWork", "workLabel", "点这里回房间处理"]),
                  "input_history": all(k in chat_txt for k in ["sentHistory", "histIdx", "histDraft", "ArrowUp", "ArrowDown"]),
                  "retry_send": all(k in chat_txt for k in ["addRetrySys", "再试一次", "isRetry"]),
                  "work_elapsed": all(k in chat_txt for k in ["workTime", "workFmtElapsed", "已用 ", "refreshWork();"]),
                  "work_counts": all(k in chat_txt for k in ["waiting_count", "working_count", "（共 ", " 项", "active_items", "还有 "]),
                  "unread_dot": all(k in mini_txt for k in ["miChatDot", "setUnread", "deskpet.mini.chatfocus", "has-unread"])
                                and all(k in chat_txt for k in ["markChatFocus", "deskpet.mini.chatfocus"]),
                  "unread_count": all(k in mini_txt for k in ["miChatTxt", "条未读新消息", "打开对话框"]),
                  "music_busy": all(k in mini_txt for k in ["setMusicButtonsBusy", "button:disabled", "刚才没切成", "lastMusic"]),
                  "ime_guard": "e.isComposing || e.keyCode === 229" in chat_txt,
                  "esc_hide": "e.key !== \"Escape\" || e.isComposing" in chat_txt and "miniHideChat" in chat_txt,
                  "history_retry": all(k in chat_txt for k in ["重新加载", "loadSessionAndRecent", "hist-retry"]),
                  "focus_refresh": "if (SID) poll();" in chat_txt and "refreshWork();" in chat_txt.split("window.addEventListener(\"focus\"")[1].split("});")[0],
                  "long_text_wrap": "overflow-wrap:anywhere" in chat_txt,
                  "life_backend": all(k in feat_txt for k in ['"/api/pet/micro-life"', '"/api/pet/micro-life/nudge"'])
                                and all(k in life_txt for k in ["def snapshot(", "def nudge("])
                                and all(k in goals_txt for k in ["def day_snapshot(", "NUDGE_COOLDOWN_MS"])
                                and "def today_status(" in rituals_txt,
                  "life_card": all(k in mini_txt for k in ["miLife", "openLifeCard", "/api/pet/micro-life", "/api/pet/micro-life/nudge",
                                                           "/api/focus/session", "陪它做一小步", "安静陪 25 分钟", "今天的小事",
                                                           "mg-stale", "card-life", "mg-summary", "今日小仪式已关"]),
                  "life_ambient": all(k in mini_txt for k in ["refreshAmbientLife", "__miniLifeMood", "updateLifeBadge",
                                                              "miLifeDot", "lifePollTimer", "setInterval(pollLife, 30000)",
                                                              "__miniQuiet", "clearLive();"]),
                  "walk_backend": all(k in feat_txt for k in ['"/api/pet/curiosity"', '"/api/pet/curiosity/walk"'])
                                  and all(k in walk_txt for k in ["def snapshot(", "def walk(", "WALK_COOLDOWN_MS",
                                                                  "DAILY_CAP", "LIMITS_NOTE", "curiosity_walks"]),
                  "walk_card": all(k in mini_txt for k in ["miWalk", "openWalkCard", "/api/pet/curiosity",
                                                           "/api/pet/curiosity/walk", "card-walk", "mw-note",
                                                           "mw-stale", "walkPollTimer", "setInterval(pollWalk, 30000)",
                                                           "小本里还夹着：", "它只在桌边和手边转一转"]),
                  "book_backend": all(k in feat_txt for k in ['"/api/pet/daybook"', '"/api/pet/daybook/bookmark"'])
                                  and all(k in book_txt for k in ["def snapshot(", "def set_bookmark(", "LIMITS_NOTE",
                                                                  "daybook_marks", "def available_days("]),
                  "book_card": all(k in mini_txt for k in ["openBookCard", "/api/pet/daybook", "/api/pet/daybook/bookmark",
                                                           "card-book", "mb-nav", "mb-stale", "bookPollTimer",
                                                           "setInterval(pollBook, 30000)", "给这页折个角",
                                                           "把折角展平", "回到小发现", "翻翻小本"]),
                  "week_backend": '"/api/pet/weekbook"' in feat_txt
                                  and all(k in week_txt for k in ["def snapshot(", "def _summary_for(", "def _day_score(",
                                                                  "WINDOW_DAYS", "WEEK_LIMITS_NOTE", "available_days("]),
                  "week_card": all(k in mini_txt for k in ["openWeekCard", "/api/pet/weekbook", "card-week",
                                                           "wb-days", "wb-day", "wb-pick", "wb-stale", "wb-sum",
                                                           "weekPollTimer", "setInterval(pollWeek, 30000)",
                                                           "最想留下的一页：", "__miniWeekState", "__miniWeekRefresh",
                                                           "回到小本", "这一周"]),
                  "etiquette_backend": all(k in feat_txt for k in ['"/api/pet/etiquette"', '"/api/pet/etiquette/rule"'])
                                       and all(k in eti_txt for k in ["def snapshot(", "def set_rule(", "def allows(",
                                                                       "def quiet_reason(", "PRIVACY_NOTE", "LIMITS_NOTE",
                                                                       "MEETING_EXES", "WORK_EXES", "AUTO_CHANNELS"]),
                  "etiquette_card": all(k in mini_txt for k in ["miEtiquette", "openEtiquetteCard", "/api/pet/etiquette",
                                                               "/api/pet/etiquette/rule", "card-eti", "eti-row", "eti-badge",
                                                               "eti-priv", "eti-stale", "etiPollTimer",
                                                               "setInterval(pollEtiquette, 30000)", "etiQuiet",
                                                               "window.__miniEtiquetteState", "window.__miniEtiquetteRefresh",
                                                               "window.__miniEtiquetteSyncAmbient", "安静陪着", "照常陪着"]),
                  "etiquette_electron": all(k in eti_watch_txt for k in ["function decide(", "function bypass(", "function normalize("])
                                        and all(k in main_txt for k in ["etiquette-watch", "startEtiquetteWatch",
                                                                        "/api/pet/etiquette", "etiquetteWatch.decide",
                                                                        "etiquetteWatch.bypass", "bypassEtiquetteIfHidden",
                                                                        "applyEtiquettePayload", "mini:quiet"]),
                  "grace_backend": all(k in feat_txt for k in ['"/api/pet/grace"', '"/api/pet/grace/away"', '"/api/pet/grace/back"'])
                                   and all(k in grace_txt for k in ["def snapshot(", "def start(", "def end_early(",
                                                                    "def allows(", "def quiet_reason(", "AWAY_DAYS",
                                                                    "WELCOME_WINDOW_MS", "NORMAL_LINE", "AWAY_LINE",
                                                                    "RETURNED_LINE", "WELCOME_LINE", "LIMITS_NOTE"])
                                   and all(k in (ROOT / "app" / "core" / "gentle_reminders.py").read_text(encoding="utf-8")
                                           for k in ["reset_for_grace", "forgiving_absence"])
                                   and all(k in (ROOT / "app" / "safety" / "frequency.py").read_text(encoding="utf-8")
                                           for k in ["forgiving_absence", 'allows("proactive")'])
                                   and all(k in (ROOT / "app" / "assistant" / "autonomy.py").read_text(encoding="utf-8")
                                           for k in ["grace_reason", 'gate.get("grace")'])
                                   and all(k in (ROOT / "app" / "tasks" / "presence_state.py").read_text(encoding="utf-8")
                                           for k in ["away_holiday", "grace_away", "grace_until_text"]),
                  "grace_card": all(k in mini_txt for k in ["miGrace", "openGraceCard", "/api/pet/grace",
                                                            "/api/pet/grace/away", "/api/pet/grace/back", "card-grace",
                                                            "grc-now", "grc-badge", "grc-line", "grc-stale",
                                                            "gracePollTimer", "setInterval(pollGrace, 30000)",
                                                            "graceAway", "window.__miniGraceState",
                                                            "window.__miniGraceRefresh", "window.__miniGraceSyncAmbient",
                                                            "它不记欠账", "小假期中", "欢迎回来", 'addAct("歇 " + n + " 天"', "提前回来"]),
                  "quiet_backend": all(k in feat_txt for k in ['"/api/pet/quiet"', '"/api/pet/quiet/start"', '"/api/pet/quiet/stop"', "class QuietStartIn"])
                                   and all(k in (ROOT / "app" / "core" / "quiet_spell.py").read_text(encoding="utf-8")
                                           for k in ["def snapshot(", "def start(", "def stop(", "def brief(",
                                                     "def allows(", "def quiet_reason(", "QUIET_MINUTES", "ENDED_WINDOW_MS",
                                                     "NORMAL_LINE", "ACTIVE_LINE", "ACTIVE_SUB", "ENDED_LINE", "LIMITS_NOTE"])
                                   and all(k in (ROOT / "app" / "core" / "gentle_reminders.py").read_text(encoding="utf-8")
                                           for k in ["quiet_spell.quiet_reason"])
                                   and all(k in (ROOT / "app" / "safety" / "frequency.py").read_text(encoding="utf-8")
                                           for k in ['quiet_spell.allows("proactive")'])
                                   and all(k in (ROOT / "app" / "assistant" / "autonomy.py").read_text(encoding="utf-8")
                                           for k in ["quiet_spell_reason", "quiet_spell.quiet_reason"])
                                   and all(k in (ROOT / "app" / "tasks" / "presence_state.py").read_text(encoding="utf-8")
                                           for k in ["quiet_spell", "quiet_until_text", "你说先安静一会儿"]),
                  "quiet_card": all(k in mini_txt for k in ["/api/pet/quiet", "/api/pet/quiet/start", "/api/pet/quiet/stop",
                                                           "quietActive", "quietSig", "quietSigOf", "applyQuietAmbient",
                                                           "syncQuietAmbient", "window.__miniQuietState",
                                                           "grc-quiet-row", "grc-acts-row", "grc-badge.quiet",
                                                           "安静一会儿中", "安静结束啦", "提前结束", "歇一歇",
                                                           "grc-now", "grc-stale"]),
                  "grace_10_items": "miGrace" in mini_txt and mini_txt.count('role="menuitem"') == 10,
                  "main_chat": "createMiniChat" in main_txt and "mini_chat.html" in main_txt and "miniChatWin.destroy()" in main_txt,
                  "edge_main": all(k in main_txt for k in ["edge-dock", "mini:edge", "dropOnEdge", "toggleTuck",
                                                           "restoreDock", "sendMiniEdge", "toggleMiniEdge", "miniDock",
                                                           "贴边躲一躲", "让它出来", "workDipForBounds"]),
                  "edge_preload": all(k in pre_txt for k in ["onMiniEdge", "mini:edge"]),
                  "edge_ui": all(k in mini_txt for k in ["onMiniEdge", "window.__miniEdgeState", "translateX(-136px)",
                                                         "translateX(136px)", "edge-left", "edge-right", "edge-tucked",
                                                         "deskpet.edge.hint", "碰一下我就出来", "EDGE_RETUCK_MS", "edgeCatch", "scale: -1 1"])}
            info["static"] = s1
            ck("S1_static_contracts", all(s1.values()), s1)

            ctx.close(); browser.close()

        ck("F1_no_js_errors", len(errs) == 0, errs[:8])
        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (SHOT / "k334_mini_layout_pw.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try: srv.should_exit = True
        except Exception: pass


if __name__ == "__main__":
    raise SystemExit(main())