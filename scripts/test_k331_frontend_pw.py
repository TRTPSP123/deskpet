"""K331 前端验收（Playwright/msedge）：桌宠侧栏工作状态胶囊 + 喝水/起身轻提醒。"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k331-pw-"))
HUB_DB = TMP / "assistant" / "hub-data" / "hub.sqlite3"
HUB_DB.parent.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ["DESKPET_ASSISTANT_HUB_CONFIG"] = str(TMP / "assistant" / "hub-data" / "workbench-hub.mcp.json")
os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(HUB_DB)
os.environ["DESKPET_ASSISTANT_WORKSPACE"] = str(TMP / "assistant" / "hub-workspaces" / "deskpet")
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")], check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:360] if detail != "" else ""), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store as s
    from app.core import gentle_reminders as gr
    s.set("assistant.enabled", "1")
    s.set("assistant.lead", "workbuddy")
    s.set("ui.focus_auto", "0")
    s.set("proactive.quiet_respect", "0")
    s.set("ui.focus_until", "0")
    for k in gr.KINDS:
        for suf in ("on", "next_at", "pending", "snooze_until", "last_done_at"):
            s.set(f"reminder.{k}_{suf}", "0")
    s.set("reminder.water_minutes", "30")
    s.set("reminder.stand_minutes", "30")

    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(HUB_DB))
    conn.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    conn.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
                 ("k331_wait", "qwen_cn", "整理本周周报并生成周报.md", "waiting_approval",
                  now_ms - 30000, now_ms - 2000, ""))
    conn.commit()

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
    shot_dir = ROOT / "eval" / "autonomy"; shot_dir.mkdir(parents=True, exist_ok=True)
    info: dict = {"base": base, "tmp": str(TMP)}
    errs: list[str] = []

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1')}catch(e){}")
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append("shell-pageerror:" + str(e)))
            pg.goto(base + "/shell.html?freeze=1", wait_until="domcontentloaded", timeout=30000)
            fr = pg.frame_locator("#frame")
            fr.locator("#asstCfgBtn").wait_for(state="attached", timeout=15000)
            pg.wait_for_timeout(700)
            # 首次导览弹窗会挡住点击：测试里先关掉（JS 与真人路径一样点 ×）
            try:
                if pg.locator("#tourModal").is_visible():
                    pg.click("#tourClose", timeout=2000)
            except Exception:
                pass
            # 清掉首次引导遮罩，避免挡住后续设置面板截图/点击
            try:
                fr.locator("body").evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                    var el=document.getElementById(id); if(el) el.classList.remove('on'); });
                    document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }""")
            except Exception:
                pass

            # 1) 待审批任务 → 侧栏状态胶囊
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => { const p=document.getElementById('workPill'); return p && !p.hidden; }", timeout=8000)
            w1 = pg.evaluate("""() => { const p=document.getElementById('workPill');
              return {state:p.dataset.state, label:document.getElementById('workLabel').textContent,
                      title:document.getElementById('workTitle').textContent,
                      hidden:p.hidden, titleAttr:p.title,
                      faceWorking:document.getElementById('facebox').classList.contains('work-working'),
                      overflow:document.documentElement.scrollWidth-window.innerWidth}; }""")
            info["waiting"] = w1
            ck("W1_work_pill_waiting", w1["state"] == "waiting" and not w1["hidden"]
               and w1["label"] == "小千等你点一下" and "整理本周周报" in w1["title"]
               and not w1["faceWorking"] and w1["overflow"] <= 1 and "AI 工作台设置" in w1["titleAttr"], w1)
            pg.screenshot(path=str(shot_dir / f"k331_work_waiting_{args.tag}.png"), full_page=False)

            # 2) 点状态胶囊 → 打开 AI 工作台设置（不再去总设置里翻）
            pg.click("#workPill")
            pg.wait_for_timeout(900)
            opened = pg.evaluate("""() => { const f=document.getElementById('frame'); let r={};
              try { const d=f.contentDocument; const p=d.getElementById('settingsPanel');
                const t=d.querySelector('#settingsPanel .settings-title');
                r={src:f.src, panelVisible:!!(p && !p.classList.contains('hidden')),
                   title:t?t.textContent:'', mode:p?p.className:''}; } catch(e){ r={err:String(e)}; }
              return r; }""")
            info["open_settings"] = opened
            ck("W2_work_pill_opens_assistant_settings",
               opened.get("panelVisible") and opened.get("title") == "AI 工作台设置"
               and "assistant-only" in opened.get("mode", ""), opened)
            # 关掉设置面板
            try:
                fr.locator("#settingsClose").evaluate("el => el.click()")
            except Exception:
                pass
            pg.wait_for_timeout(400)

            # 3) 运行中 → working；完成后 → done + 闪一下再自动收回；停用总管 → 隐藏
            conn.execute("UPDATE tasks SET status='running', prompt=?, updated_at=? WHERE id='k331_wait'",
                         ("把会议纪要整理成三栏表格", int(time.time() * 1000) - 1000))
            conn.commit()
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => document.getElementById('workPill').dataset.state === 'working'", timeout=6000)
            w2 = pg.evaluate("""() => ({state:document.getElementById('workPill').dataset.state,
              label:document.getElementById('workLabel').textContent,
              title:document.getElementById('workTitle').textContent,
              faceWorking:document.getElementById('facebox').classList.contains('work-working')})""")
            info["working"] = w2
            ck("W3_work_pill_working_links_face", w2["state"] == "working" and w2["label"] == "小千正在干活"
               and "会议纪要" in w2["title"] and w2["faceWorking"], w2)
            pg.screenshot(path=str(shot_dir / f"k331_work_working_{args.tag}.png"), full_page=False)

            conn.execute("UPDATE tasks SET status='done', updated_at=? WHERE id='k331_wait'",
                         (int(time.time() * 1000) - 1000,))
            conn.commit()
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => document.getElementById('workPill').dataset.state === 'done'", timeout=6000)
            w3 = pg.evaluate("""() => ({state:document.getElementById('workPill').dataset.state,
              label:document.getElementById('workLabel').textContent,
              flash:document.getElementById('facebox').classList.contains('work-flash'),
              faceWorking:document.getElementById('facebox').classList.contains('work-working')})""")
            info["done"] = w3
            ck("W4_work_pill_done_flash", w3["state"] == "done" and w3["label"] == "小千刚忙完"
               and w3["flash"] and not w3["faceWorking"], w3)
            pg.wait_for_timeout(1400)
            flash_off = pg.evaluate("() => !document.getElementById('facebox').classList.contains('work-flash')")
            s.set("assistant.enabled", "0")
            pg.evaluate("window.__shellSide.refreshWorkStatus()")
            pg.wait_for_function("() => document.getElementById('workPill').hidden", timeout=6000)
            hidden = pg.evaluate("() => document.getElementById('workPill').hidden")
            info["done_off"] = {"flash_off": flash_off, "hidden": hidden}
            ck("W5_flash_ends_and_disabled_hides", flash_off and hidden, info["done_off"])
            s.set("assistant.enabled", "1")

            # 4) 喝水轻提醒：到点冒泡 → 点「喝过了」收起并重新计时
            s.set("reminder.water_on", "1")
            s.set("reminder.water_next_at", str(int(time.time() * 1000) - 1000))
            s.set("reminder.water_pending", "0")
            s.set("reminder.water_snooze_until", "0")
            pg.evaluate("window.__shellSide.refreshReminders()")
            pg.wait_for_function("() => { const b=document.getElementById('reminderBubble'); return b && !b.hidden; }", timeout=8000)
            r1 = pg.evaluate("""() => { const b=document.getElementById('reminderBubble');
              return {kind:b.dataset.kind, title:document.getElementById('reminderTitle').textContent,
                      text:document.getElementById('reminderText').textContent,
                      cta:document.getElementById('reminderAck').textContent,
                      snooze:document.getElementById('reminderSnooze').textContent, hidden:b.hidden,
                      overflow:document.documentElement.scrollWidth-window.innerWidth}; }""")
            info["water"] = r1
            ck("R1_water_bubble_shows", r1["kind"] == "water" and not r1["hidden"] and r1["title"] == "喝口水"
               and "两口水" in r1["text"] and r1["cta"] == "喝过了" and r1["snooze"] == "等会儿"
               and r1["overflow"] <= 1, r1)
            pg.screenshot(path=str(shot_dir / f"k331_reminder_water_{args.tag}.png"), full_page=False)

            pg.click("#reminderAck")
            pg.wait_for_function("() => document.getElementById('reminderBubble').hidden", timeout=6000)
            st_ack = pg.evaluate("""() => fetch('/api/pet/reminders/status', {cache:'no-store'}).then(r => r.json())""")
            water_item = [x for x in st_ack.get("items", []) if x.get("kind") == "water"][0]
            info["ack"] = {"status": st_ack, "item": water_item}
            now2 = int(time.time() * 1000)
            ck("R2_ack_hides_and_restarts", st_ack.get("reminders") == [] and not water_item["pending"]
               and water_item["last_done_at"] > 0 and water_item["next_at"] > now2, info["ack"])

            # 5) 起身轻提醒：点「等会儿」→ 收起，后端记 snoozed 10 分钟
            s.set("reminder.stand_on", "1")
            s.set("reminder.stand_next_at", str(int(time.time() * 1000) - 1000))
            s.set("reminder.stand_pending", "0")
            pg.evaluate("window.__shellSide.refreshReminders()")
            pg.wait_for_function("() => document.getElementById('reminderBubble').dataset.kind === 'stand'", timeout=8000)
            r2 = pg.evaluate("""() => ({kind:document.getElementById('reminderBubble').dataset.kind,
              title:document.getElementById('reminderTitle').textContent,
              cta:document.getElementById('reminderAck').textContent})""")
            ck("R3_stand_bubble_shows", r2["kind"] == "stand" and r2["title"] == "起来走两步"
               and r2["cta"] == "起来走过了", r2)
            pg.screenshot(path=str(shot_dir / f"k331_reminder_stand_{args.tag}.png"), full_page=False)
            pg.click("#reminderSnooze")
            pg.wait_for_function("() => document.getElementById('reminderBubble').hidden", timeout=6000)
            st_sn = pg.evaluate("""() => fetch('/api/pet/reminders/status', {cache:'no-store'}).then(r => r.json())""")
            stand_item = [x for x in st_sn.get("items", []) if x.get("kind") == "stand"][0]
            ck("R4_snooze_10_suppresses", st_sn.get("reminders") == []
               and stand_item["suppressed"] == "snoozed"
               and stand_item["snooze_until"] > int(time.time() * 1000),
               {"status": st_sn.get("quiet"), "item": stand_item})

            # 6) 安静压住（专注/别打扰）→ 不出气泡；解除后补冒
            now3 = int(time.time() * 1000)
            s.set("reminder.stand_snooze_until", "0")
            s.set("reminder.stand_pending", "0")
            s.set("reminder.stand_next_at", str(now3 - 1000))
            s.set("ui.focus_until", str(now3 + 10 * 60000))
            pg.evaluate("window.__shellSide.refreshReminders()")
            pg.wait_for_timeout(600)
            q = pg.evaluate("""() => ({hidden:document.getElementById('reminderBubble').hidden,
              quiet:document.getElementById('reminderBubble').dataset.kind || ''})""")
            st_q = pg.evaluate("""() => fetch('/api/pet/reminders/status', {cache:'no-store'}).then(r => r.json())""")
            s.set("ui.focus_until", "0")
            pg.evaluate("window.__shellSide.refreshReminders()")
            pg.wait_for_function("() => !document.getElementById('reminderBubble').hidden && document.getElementById('reminderBubble').dataset.kind === 'stand'", timeout=8000)
            info["quiet"] = {"ui": q, "status": st_q}
            ck("R5_quiet_suppresses_then_releases", q["hidden"] and st_q.get("quiet") == "focus"
               and st_q.get("reminders") == [] and not pg.evaluate("document.getElementById('reminderBubble').hidden"), info["quiet"])

            # 7) 手机 390 宽：侧栏不横向溢出
            ctx2 = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1)
            ctx2.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1')}catch(e){}")
            pg2 = ctx2.new_page()
            pg2.goto(base + "/shell.html?freeze=1", wait_until="domcontentloaded", timeout=30000)
            pg2.frame_locator("#frame").locator("#asstCfgBtn").wait_for(state="attached", timeout=15000)
            pg2.wait_for_timeout(500)
            pg2.evaluate("window.__shellSide.refreshWorkStatus()")
            pg2.evaluate("window.__shellSide.refreshReminders()")
            pg2.wait_for_timeout(700)
            mob = pg2.evaluate("""() => { const p=document.getElementById('workPill'), b=document.getElementById('reminderBubble');
              const side=document.getElementById('side');
              return {overflow:document.documentElement.scrollWidth-window.innerWidth,
                      sideOverflow: side ? side.scrollWidth - side.clientWidth : 0,
                      sideW: side ? side.getBoundingClientRect().width : 0,
                      sideChildren: side ? Array.from(side.children).map(function(el){ var r=el.getBoundingClientRect(); return {id:el.id||el.className, w:Math.round(r.width), right:Math.round(r.right), sw:el.scrollWidth}; }) : [],
                      workW: p ? p.getBoundingClientRect().width : 0,
                      workRight: p ? p.getBoundingClientRect().right : 0,
                      remW: b && !b.hidden ? b.getBoundingClientRect().width : 0,
                      remRight: b && !b.hidden ? b.getBoundingClientRect().right : 0,
                      sideRight: side ? side.getBoundingClientRect().right : 0,
                      remVisible: b ? !b.hidden : false}; }""")
            info["mobile"] = mob
            # 注：#stats 是旧卡片，窄屏本来就有 6px 内宽；这里核对页面无横向溢出、新增两元素不越界
            ck("M1_mobile_390_no_overflow", mob["overflow"] <= 1
               and mob["workW"] <= 390 and mob["remW"] <= 390 and mob["remVisible"]
               and mob["workRight"] <= mob["sideRight"] and mob["remRight"] <= mob["sideRight"], mob)
            pg2.screenshot(path=str(shot_dir / f"k331_shell_mobile_{args.tag}.png"), full_page=False)
            ctx2.close()
            ctx.close()
            browser.close()

        ck("F1_no_js_errors", len(errs) == 0, errs[:8])
        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (shot_dir / "k331_frontend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            srv.should_exit = True
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
