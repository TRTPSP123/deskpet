"""K321-K323 前端验收（Playwright/msedge）：昵称、状态气泡、小桌状态抽屉、小票处置、单独会话聊天、记忆跳转、手机 390 宽。"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-autonomy-pw-"))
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
CALLS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:360] if detail != "" else ""), flush=True)


def dismiss(page) -> None:
    for _ in range(8):
        clicked = False
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
            try:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click(timeout=900)
                    page.wait_for_timeout(150)
                    clicked = True
            except Exception:
                pass
        if not clicked:
            page.wait_for_timeout(120)
            if page.locator(".ob-mask").count() == 0:
                break
    try:
        page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on');
            document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store, db
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.lead", "workbuddy")
    settings_store.set("assistant.autonomy_enabled", "1")
    settings_store.set("assistant.autonomy_lead_chat", "1")
    settings_store.set("assistant.autonomy_daily", "2")

    # 造一个 Hub tasks 表（真实 Hub 旧探活任务 + 新正常任务）
    conn = sqlite3.connect(str(HUB_DB))
    conn.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    now = int(time.time() * 1000)
    rows = [
        ("probe1", "doubao", "Reply only OK.", "failed", now - 5000, now - 1000, "timeout"),
        ("normal1", "qwen_cn", "整理本周周报并生成周报.md", "waiting_approval", now - 30000, now - 2000, ""),
        ("normal2", "workbuddy", "把会议纪要整理成三栏表格", "running", now - 9000, now - 1000, ""),
    ]
    conn.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", rows)
    conn.commit(); conn.close()

    # 造一个活跃会话（页面若自己建会话也不受影响）
    dconn = db.get_conn()
    sid = "sid_pw_k322"
    dconn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)", (sid, now - 3600000, now - 3600000, "active"))
    dconn.commit()

    # K328：第二个会话预置「已收下的小票 + 上次请教失败」，用来验证面板的再问一次按钮
    from app.assistant import autonomy as _au
    _au._ensure(dconn)
    sid_retry = "sid_pw_k328_retry"
    dconn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                  (sid_retry, now - 3600000, now - 3600000, "active"))
    dconn.execute(
        "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, suggestion, "
        "status, created_at, updated_at, decided_at, lead_sent_at, announced_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("tk_pw_retry", sid_retry, _au.day_key(now), json.dumps(["想起：旧事"], ensure_ascii=False),
         json.dumps([{"kind": "recall", "kind_label": "回忆", "text": "旧事 e1"}], ensure_ascii=False),
         "想把这条旧事接着放在心里，别彻底忘了", "不用马上处理。", "accepted",
         now - 10000, now - 8000, now - 8000, 0, now - 10000))
    dconn.execute(
        "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
        "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("chat_pw_retry_fail", sid_retry, _au.day_key(now), "note", "tk_pw_retry", "workbuddy", "小布",
         "failed", "旧的小票提示", "", "timeout", now - 7000, now - 7000))
    # K329：再塞 5 条更新的普通闲聊，把失败的小票请教挤出 overview 的最近 4 条；
    # 前端必须靠后端新增的 ticket_chat 仍能显示失败原因与「再问一次」按钮。
    dconn.executemany(
        "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, status, "
        "prompt, reply, error, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(f"chat_pw_retry_fill{i}", sid_retry, _au.day_key(now), "chat", "", "workbuddy", "小布",
          "ok", f"随便聊聊 {i}", f"小布：普通闲聊回复 {i}", "", now - 6000 + i * 1000, now - 6000 + i * 1000)
         for i in range(5)])
    # K330：已收下但还没请教过的小票 + 空手帐，验证手动「问问小布」不会被这张票劫持成小票请教
    sid_chat = "sid_pw_k330_chat"
    dconn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                  (sid_chat, now - 3600000, now - 3600000, "active"))
    dconn.execute(
        "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, suggestion, "
        "status, created_at, updated_at, decided_at, lead_sent_at, announced_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("tk_pw_k330_chat", sid_chat, _au.day_key(now), json.dumps(["想起：旧事"], ensure_ascii=False),
         json.dumps([{"kind": "recall", "kind_label": "回忆", "text": "旧事 e1"}], ensure_ascii=False),
         "想把这条旧事接着放在心里", "不用马上处理。", "accepted",
         now - 9000, now - 7000, now - 7000, 0, now - 9000))
    dconn.commit()

    # 总管替身（不消耗真实模型/不要求登录）；校验 lane/internal
    from app.assistant import lead
    def fake_reply(session_id, content, attachments=None, *, lane="main", internal=False):
        CALLS.append({"session_id": session_id, "content": content[:180], "lane": lane, "internal": internal})
        txt = "小布：先把周报目录和文件名核对一遍，别急着自己改。"
        return {"ok": True, "reply": txt, "reply_text": txt}
    lead.generate_reply = fake_reply
    # 假设本机运行条件已满足，避免测试环境缺少配置把总管副标题变成离线诊断文案
    lead.check_available = lambda which=None: {"ok": True, "missing": [], "lead": which or "workbuddy"}

    from app.main import app as fastapi_app
    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    for _ in range(100):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.2); s.close(); break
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
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append("pageerror:" + str(e)))
            pg.on("console", lambda m: errs.append("console:" + m.text) if m.type == "error" else None)
            bad_resp: list[str] = []
            pg.on("response", lambda r: bad_resp.append(f"{r.status} {r.url}") if r.status >= 400 else None)
            pg.goto(base + "/index.html?v=20261221e", wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(900)
            dismiss(pg)
            pg.wait_for_timeout(2400)

            # 顶栏按钮存在可点，旧按钮仍在
            top = pg.evaluate("""() => {
              const b=document.getElementById('petStateBtn'), c=document.getElementById('asstCfgBtn');
              const r=b?b.getBoundingClientRect():null;
              return {btn:!!b, title:b?b.getAttribute('title'):'', visible:!!(b&&b.offsetParent!==null), w:r?r.width:0,
                      cfg:!!c, overflow: document.documentElement.scrollWidth - window.innerWidth};
            }""")
            info["top"] = top
            ck("P1_topbar_state_button", top["btn"] and top["visible"] and "小桌状态" in top["title"] and top["cfg"] and top["overflow"] <= 1, top)

            # 状态气泡（/api/assistant/status 合并 bubbles；不含探活任务）
            try:
                pg.wait_for_function("() => document.querySelectorAll('#asstBubbles .asst-bubble').length >= 1", timeout=8000)
            except Exception:
                pass
            bubbles = pg.evaluate("""() => ({
               bar: (()=>{const b=document.getElementById('assistantBar'); return b?b.className:''})(),
               items: Array.from(document.querySelectorAll('#asstBubbles .asst-bubble')).map(function(el){
                 return {cls: el.className, text: el.textContent};
               }),
               sub: (document.getElementById('asstSub')||{}).textContent || ''
            })""")
            info["bubbles"] = bubbles
            all_bubble_text = " ".join(x["text"] for x in bubbles["items"])
            ck("P2_task_bubbles_filter_and_nick",
               len(bubbles["items"]) >= 2 and "小千" in all_bubble_text and "小布" in all_bubble_text
               and "Reply only OK" not in all_bubble_text
               and any("待审批" in x["text"] for x in bubbles["items"]),
               bubbles)
            ck("P3_lead_subtitle_nick", "小布 · WorkBuddy 总管在线" in bubbles["sub"], bubbles["sub"])

            # 打开状态抽屉
            pg.click("#petStateBtn")
            pg.wait_for_selector("#petStatePanel:not(.hidden)", timeout=5000)
            pg.wait_for_function("() => { const b=document.getElementById('pspBody'); return b && b.textContent.includes('现在的小桌'); }", timeout=8000)
            opened = pg.evaluate("""() => ({
              title: (document.getElementById('pspTitle')||{}).textContent || '',
              sub: (document.getElementById('pspSub')||{}).textContent || '',
              body: (document.getElementById('pspBody')||{}).innerText || ''
            })""")
            info["opened"] = {"title": opened["title"], "sub": opened["sub"]}
            ck("P4_panel_opens_with_world_and_ticket_sections",
               "小桌状态" in opened["title"] and "自主探索" in opened["sub"] and "只记不做" in opened["sub"]
               and "现在的小桌" in opened["body"] and "今天的自由活动小票" in opened["body"]
               and "记忆核对（可看、可删）" in opened["body"], opened["sub"])

            # 点「让它转转」→ 生成手帐 + 小票
            pg.click("#pspTickBtn")
            pg.wait_for_function("() => { const b=document.getElementById('pspBody'); return b && (b.textContent.includes('收下，让总管出个主意') || b.textContent.includes('先搁置')); }", timeout=12000)
            after_tick = pg.evaluate("""() => ({
              body: (document.getElementById('pspBody')||{}).innerText || '',
              badge: (()=>{const x=document.getElementById('petStateBadge'); return x?x.textContent:''})(),
              badgeHidden: (()=>{const x=document.getElementById('petStateBadge'); return x?x.hidden:true})()
            })""")
            info["tick"] = {"badge": after_tick["badge"], "body_head": after_tick["body"][:400]}
            ck("P5_tick_creates_ticket_with_nick_and_buttons",
               "待确认：小千" in after_tick["body"] and "收下，让总管出个主意" in after_tick["body"]
               and "先搁置" in after_tick["body"] and "拒绝" in after_tick["body"]
               and "会把文件" not in after_tick["body"] and "不会自动改文件" in after_tick["body"]
               and after_tick["badge"] == "1" and not after_tick["badgeHidden"],
               info["tick"])
            pg.screenshot(path=str(shot_dir / f"k323_state_panel_{args.tag}.png"), full_page=False)

            # K327：点「先搁置」后仍可改主意收下（后端本来就允许 snoozed→accepted，前端补回按钮）
            pg.click('[data-psp-decide="snooze"]')
            pg.wait_for_function("() => document.querySelector('.psp-chip.psp-st-snoozed') && document.querySelector('[data-psp-decide=\"accept\"]')", timeout=8000)
            snoozed = pg.evaluate("""() => ({
              chip: (document.querySelector('.psp-chip.psp-st-snoozed')||{}).textContent || '',
              accept: !!document.querySelector('[data-psp-decide="accept"]'),
              reject: !!document.querySelector('[data-psp-decide="reject"]'),
              snoozeBtn: !!document.querySelector('[data-psp-decide="snooze"]'),
              badgeHidden: (()=>{const x=document.getElementById('petStateBadge'); return x?x.hidden:false})()
            })""")
            info["snoozed"] = snoozed
            ck("P5b_snoozed_can_accept_or_reject",
               snoozed["chip"] == "先搁置" and snoozed["accept"] and snoozed["reject"]
               and not snoozed["snoozeBtn"] and snoozed["badgeHidden"], snoozed)
            pg.screenshot(path=str(shot_dir / f"k327_snoozed_{args.tag}.png"), full_page=False)

            # 收下小票 → 异步问总管 → 显示小布回复
            pg.click('[data-psp-decide="accept"]')
            pg.wait_for_selector(".psp-chat.ok", timeout=12000)
            chat_html = pg.evaluate("""() => ({
              chat: (document.querySelector('.psp-chat.ok')||{}).innerText || '',
              chip: (document.querySelector('.psp-chip.psp-st-accepted')||{}).textContent || '',
              burst: (document.getElementById('pspBody')||{}).innerText || ''
            })""")
            info["accept"] = {"chip": chat_html["chip"], "chat": chat_html["chat"][:220], "calls": CALLS}
            ck("P6_accept_ticket_and_lead_reply",
               chat_html["chip"] == "已收下" and "小布" in chat_html["chat"]
               and "周报目录" in chat_html["chat"] and "小票请教" in chat_html["chat"]
               and len(CALLS) >= 1 and all(c["lane"] == "autonomy" and c["internal"] is True for c in CALLS)
               and any("我在翻今天的小票" in c["content"] for c in CALLS),
               info["accept"])

            # 手动「问问小布」按钮
            pg.wait_for_function("() => { const b=document.getElementById('pspChatBtn'); return b && !b.disabled && b.textContent.indexOf('问') >= 0; }", timeout=12000)
            n_before = len(CALLS)
            pg.click("#pspChatBtn")
            for _ in range(60):
                if len(CALLS) > n_before:
                    break
                pg.wait_for_timeout(150)
            pg.wait_for_timeout(800)
            last_call = CALLS[-1] if CALLS else {}
            ck("P7_manual_chat_isolated_lane",
               len(CALLS) > n_before and last_call.get("lane") == "autonomy" and last_call.get("internal") is True
               and ("翻自己的手帐" in last_call.get("content", "") or "主人现在没在电脑前" in last_call.get("content", "")),
               {"n_before": n_before, "n_after": len(CALLS), "last": last_call})

            # 收尾状态徽标变为 0 / 隐藏
            pg.wait_for_function("() => { const x=document.getElementById('petStateBadge'); return x && x.hidden; }", timeout=8000)
            ck("P8_badge_clears_after_decision", pg.evaluate("() => document.getElementById('petStateBadge').hidden"), "hidden")

            # 点「记忆与可核对」→ 独立 index 跳 /memory.html
            pg.click('[data-psp-go="memory"]')
            pg.wait_for_url(re.compile(r"memory\.html"), timeout=8000)
            ck("P9_go_memory_link", "memory.html" in pg.url, pg.url)
            ctx.close()

            # K328：已收下但上次请教失败的小票 → 面板显示再问一次，点后成功且按钮消失
            ctx4 = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            pg4 = ctx4.new_page()
            pg4.on("pageerror", lambda e: errs.append("retry-pageerror:" + str(e)))
            pg4.goto(base + "/index.html?v=20261221e", wait_until="domcontentloaded", timeout=30000)
            pg4.evaluate("() => { try { localStorage.setItem('deskpet_session_id', 'sid_pw_k328_retry'); } catch(e) {} }")
            pg4.reload(wait_until="domcontentloaded", timeout=30000)
            pg4.wait_for_timeout(900)
            dismiss(pg4)
            pg4.wait_for_timeout(2200)
            pg4.click("#petStateBtn")
            pg4.wait_for_function("""() => {
              const b=document.getElementById('pspBody'), n=document.getElementById('pspNoteBtn');
              return !!(b && document.querySelector('.psp-st-accepted') && n && !n.disabled);
            }""", timeout=12000)
            retry_before = pg4.evaluate("""() => {
              const sec=document.querySelector('.psp-ticket-sec'), n=document.getElementById('pspNoteBtn');
              return {chip:(sec&&sec.querySelector('.psp-chip')||{}).textContent||'', sec:(sec||{}).innerText||'',
                      btn:n?n.textContent:'', btnDisabled:n?!!n.disabled:true};
            }""")
            pg4.screenshot(path=str(shot_dir / f"k328_retry_ticket_{args.tag}.png"), full_page=False)
            n_before = len(CALLS)
            pg4.click("#pspNoteBtn")
            pg4.wait_for_function("""() => {
              const c=document.querySelector('.psp-chat.ok'), b=document.getElementById('pspNoteBtn'), sec=document.querySelector('.psp-ticket-sec');
              return !!(c && c.textContent.indexOf('周报目录') >= 0 && !b && sec && sec.innerText.indexOf('总管已经给了建议') >= 0);
            }""", timeout=15000)
            retry_after = pg4.evaluate("""() => {
              const sec=document.querySelector('.psp-ticket-sec'), c=document.querySelector('.psp-chat.ok');
              return {chip:(sec&&sec.querySelector('.psp-chip')||{}).textContent||'', sec:(sec||{}).innerText||'',
                      chat:(c||{}).innerText||'', noteBtn:!!document.getElementById('pspNoteBtn')};
            }""")
            pg4.screenshot(path=str(shot_dir / f"k328_retry_done_{args.tag}.png"), full_page=False)
            retry_last = CALLS[-1] if CALLS else {}
            info["retry"] = {"before": retry_before, "after": retry_after, "n_before": n_before,
                             "n_after": len(CALLS), "last": retry_last}
            ck("P6b_accepted_ticket_retry_after_failure",
               retry_before["chip"] == "已收下" and "上次没接通总管" in retry_before["sec"]
               and retry_before["btn"] == "再问一次小布" and not retry_before["btnDisabled"]
               and retry_after["chip"] == "已收下" and "总管已经给了建议" in retry_after["sec"]
               and not retry_after["noteBtn"] and "周报目录" in retry_after["chat"]
               and "小票请教" in retry_after["chat"]
               and len(CALLS) > n_before and retry_last.get("lane") == "autonomy"
               and retry_last.get("internal") is True and "我在翻今天的小票" in retry_last.get("content", ""),
               {"before": {"chip": retry_before["chip"], "btn": retry_before["btn"], "disabled": retry_before["btnDisabled"]},
                "after": {"chip": retry_after["chip"], "noteBtn": retry_after["noteBtn"]},
                "n_before": n_before, "n_after": len(CALLS), "last": retry_last})
            ctx4.close()

            # K330：已收下未请教小票存在时，手动「问问小布」仍走普通闲聊（且请求显式带 kind=chat）
            ctx6 = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            pg6 = ctx6.new_page()
            pg6.on("pageerror", lambda e: errs.append("chat-pageerror:" + str(e)))
            chat_req_bodies: list[dict] = []

            def _on_chat_req(req):
                if "/api/autonomy/chat" in req.url and req.method == "POST":
                    try:
                        chat_req_bodies.append(req.post_data_json or {})
                    except Exception:
                        chat_req_bodies.append({})

            pg6.on("request", _on_chat_req)
            pg6.goto(base + "/index.html?v=20261221e", wait_until="domcontentloaded", timeout=30000)
            pg6.evaluate("() => { try { localStorage.setItem('deskpet_session_id', 'sid_pw_k330_chat'); } catch(e) {} }")
            pg6.reload(wait_until="domcontentloaded", timeout=30000)
            pg6.wait_for_timeout(800)
            dismiss(pg6)
            pg6.wait_for_timeout(2000)
            pg6.click("#petStateBtn")
            pg6.wait_for_function("""() => {
              const b=document.getElementById('pspBody'), c=document.getElementById('pspChatBtn');
              return !!(b && b.textContent.indexOf('已收下') >= 0 && c && !c.disabled);
            }""", timeout=12000)
            chat_before = pg6.evaluate("""() => {
              const b=document.getElementById('pspBody'), c=document.getElementById('pspChatBtn');
              return {body:(b||{}).innerText||'', chatBtn:c?c.textContent:'', chatDisabled:c?!!c.disabled:true};
            }""")
            n_before = len(CALLS)
            pg6.click("#pspChatBtn")
            for _ in range(60):
                if len(CALLS) > n_before:
                    break
                pg6.wait_for_timeout(150)
            pg6.wait_for_timeout(700)
            last6 = CALLS[-1] if CALLS else {}
            chk_db = sqlite3.connect(str(TMP / "appdata" / "data" / "deskpet.db"))
            row_t6 = chk_db.execute("SELECT lead_sent_at FROM autonomy_tickets WHERE id='tk_pw_k330_chat'").fetchone()
            note_cnt6 = int(chk_db.execute(
                "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id='sid_pw_k330_chat' AND kind='note'"
            ).fetchone()[0])
            chk_db.close()
            info["manual_chat_k330"] = {
                "before": chat_before["chatBtn"], "chat_req": chat_req_bodies[-1] if chat_req_bodies else None,
                "last_call": last6, "lead_sent_at": int(row_t6[0] or 0) if row_t6 else -1, "note_cnt": note_cnt6,
            }
            ck("P6c_manual_chat_not_hijacked_by_untried_ticket",
               bool(chat_req_bodies) and chat_req_bodies[-1].get("kind") == "chat"
               and len(CALLS) > n_before and last6.get("lane") == "autonomy"
               and "翻自己的手帐" in last6.get("content", "")
               and "翻今天的小票" not in last6.get("content", "")
               and row_t6 is not None and int(row_t6[0] or 0) == 0 and note_cnt6 == 0,
               info["manual_chat_k330"])
            pg6.screenshot(path=str(shot_dir / f"k330_manual_chat_{args.tag}.png"), full_page=False)
            ctx6.close()

            # K330：轮询按 lead_timeout_s+20s 宽限等待（超过旧 62.5s 上限仍继续），超时后释放按钮并提示
            ctx5 = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            pg5 = ctx5.new_page()
            pg5.on("pageerror", lambda e: errs.append("poll-pageerror:" + str(e)))
            pg5.goto(base + "/index.html?v=20261221e", wait_until="domcontentloaded", timeout=30000)
            pg5.wait_for_timeout(700)
            dismiss(pg5)
            pg5.wait_for_timeout(1500)
            pg5.click("#petStateBtn")
            pg5.wait_for_selector("#petStatePanel:not(.hidden)", timeout=5000)
            pg5.wait_for_function("() => { const b=document.getElementById('pspBody'); return b && b.textContent.includes('现在的小桌'); }", timeout=8000)
            pg5.clock.install()
            poll_state = {"overview": 0, "chat": 0, "chat_body": None, "timeout_s": 120}
            pending_chat = {
                "id": "poll_k330", "session_id": "sid_poll_k330", "day": "2026-12-20", "kind": "chat",
                "ticket_id": "", "kind_label": "随便聊聊", "lead": "workbuddy", "lead_nickname": "小布",
                "status": "pending", "reply": "", "error": "", "created_at": 1797732000000, "updated_at": 1797732000000,
            }

            def poll_route(route):
                if "/api/autonomy/overview" in route.request.url:
                    poll_state["overview"] += 1
                    payload = {
                        "ok": True, "session_id": "sid_poll_k330", "day": "2026-12-20", "enabled": True,
                        "lead_chat_enabled": True, "lead_timeout_s": poll_state["timeout_s"], "nicknames": {},
                        "lead": {"id": "workbuddy", "nickname": "小布", "label": "WorkBuddy", "enabled": True, "ready": True},
                        "gate": {"paused": False, "focus": False, "fullscreen": False, "night": False},
                        "world": {"expression": "平静", "energy": 50, "curiosity": 50, "social": 50},
                        "ticket": None, "journal": [], "lead_chat": pending_chat, "lead_chats": [pending_chat],
                        "ticket_chat": None,
                        "counts": {"explored_today": 0, "manual_today": 0, "daily_cap": 2, "chat_today": 0,
                                   "accepted_waiting": 0, "journal_total": 0},
                    }
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps(payload, ensure_ascii=False))
                elif "/api/autonomy/chat" in route.request.url:
                    poll_state["chat"] += 1
                    try:
                        poll_state["chat_body"] = route.request.post_data_json
                    except Exception:
                        pass
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"ok": True, "queued": True, "kind": "chat"}))
                else:
                    route.continue_()

            pg5.route("**/api/autonomy/**", poll_route)
            pg5.evaluate("() => { const b=document.getElementById('pspChatBtn'); if (b) b.click(); }")
            for _ in range(40):
                pg5.wait_for_timeout(50)
                if poll_state["chat"] >= 1 and poll_state["overview"] >= 1:
                    break
            pg5.wait_for_timeout(200)
            # 70s 时旧实现（约 62.5s）已放弃轮询；新实现按 120+20s 宽限应仍在轮询
            pg5.clock.run_for(70000)
            pg5.wait_for_timeout(250)
            ov70 = poll_state["overview"]
            pg5.clock.run_for(5000)
            pg5.wait_for_timeout(250)
            ov75 = poll_state["overview"]
            still_polling = ov75 > ov70
            # 把后端超时改成 10s：下一拍 elapsed 已超过 10+20s 宽限 → 停止、释放按钮、提示
            poll_state["timeout_s"] = 10
            pg5.clock.run_for(5000)
            pg5.wait_for_timeout(300)
            expired_state = pg5.evaluate("""() => {
              const b=document.getElementById('pspBody'), btn=document.getElementById('pspChatBtn');
              return {text:b?b.innerText:'', btn:!!btn, disabled:btn?!!btn.disabled:true,
                      label:btn?btn.textContent:''};
            }""")
            ov_exp = poll_state["overview"]
            pg5.clock.run_for(5000)
            pg5.wait_for_timeout(250)
            ov_after = poll_state["overview"]
            info["poll_k330"] = {"ov70": ov70, "ov75": ov75, "ov_exp": ov_exp, "ov_after": ov_after,
                                 "still_polling": still_polling, "disabled": expired_state["disabled"],
                                 "label": expired_state["label"], "text": expired_state["text"][:260]}
            ck("P14_poll_waits_past_old_cap_and_releases_on_timeout",
               still_polling and ov_after == ov_exp
               and "先不干等" in expired_state["text"]
               and expired_state["btn"] and not expired_state["disabled"],
               info["poll_k330"])
            pg5.screenshot(path=str(shot_dir / f"k330_poll_expired_{args.tag}.png"), full_page=False)
            ctx5.close()

            # 手机 390×844 截图 + 顶栏不溢出
            ctx2 = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1)
            pg2 = ctx2.new_page()
            pg2.on("pageerror", lambda e: errs.append("m-pageerror:" + str(e)))
            pg2.goto(base + "/index.html?v=20261221e", wait_until="domcontentloaded", timeout=30000)
            pg2.wait_for_timeout(800)
            dismiss(pg2)
            pg2.wait_for_timeout(1800)
            mob = pg2.evaluate("""() => {
              const b=document.getElementById('petStateBtn');
              return {visible: !!(b&&b.offsetParent!==null), overflow: document.documentElement.scrollWidth - window.innerWidth,
                      topbarH: document.querySelector('.topbar').getBoundingClientRect().height,
                      name: (document.querySelector('.pet-name')||{}).textContent || ''};
            }""")
            pg2.click("#petStateBtn")
            pg2.wait_for_selector("#petStatePanel:not(.hidden)", timeout=5000)
            pg2.wait_for_timeout(900)
            mob2 = pg2.evaluate("""() => { const c=document.querySelector('.psp-card'), body=document.getElementById('pspBody');
              return {cardW: c.getBoundingClientRect().width, overflow: document.documentElement.scrollWidth - window.innerWidth,
                      bodyOverflowX: body.scrollWidth - body.clientWidth}; }""")
            info["mobile"] = {"top": mob, "panel": mob2}
            ck("P10_mobile_390_topbar_and_panel",
               mob["visible"] and mob["overflow"] <= 1 and mob2["cardW"] <= 390 and mob2["overflow"] <= 1
               and mob2["bodyOverflowX"] <= 1 and mob["topbarH"] <= 76,
               info["mobile"])
            pg2.screenshot(path=str(shot_dir / f"k323_state_panel_mobile_{args.tag}.png"), full_page=False)
            ctx2.close()

            # 壳子（shell.html）里：iframe 内打开状态抽屉 → 点记忆 → 壳切到 memory 页
            ctx3 = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            pg3 = ctx3.new_page()
            pg3.on("pageerror", lambda e: errs.append("shell-pageerror:" + str(e)))
            pg3.goto(base + "/shell.html", wait_until="domcontentloaded", timeout=30000)
            fr = pg3.frame_locator("#frame")
            fr.locator("#petStateBtn").wait_for(state="attached", timeout=12000)
            pg3.wait_for_timeout(800)
            fr.locator("#petStateBtn").evaluate("el => el.click()")
            fr.locator("#petStatePanel:not(.hidden)").wait_for(state="attached", timeout=6000)
            fr.locator('[data-psp-go="memory"]').evaluate("el => el.click()")
            pg3.wait_for_function("() => { const f=document.getElementById('frame'); return f && f.src.indexOf('memory.html') >= 0; }", timeout=8000)
            shell_res = pg3.evaluate("() => ({src: document.getElementById('frame').src, tab: (document.querySelector('.tab.on')||{}).textContent || ''})")
            ck("P13_shell_panel_switches_to_memory", "memory.html" in shell_res["src"], shell_res)
            ctx3.close()
            browser.close()

        # 记忆页对空库的 /api/memory/checkup 会预期返回 404（页面自己处理），不计为 JS/资源错误
        bad_resp_filtered = [x for x in bad_resp if "favicon.ico" not in x and "/api/memory/checkup" not in x]
        errs_filtered = [x for x in errs if "status of 404" not in x or bad_resp_filtered]
        ck("P11_no_js_errors", len(errs_filtered) == 0 and len(bad_resp_filtered) == 0,
           {"errs": errs_filtered[:8], "bad_resp": bad_resp_filtered[:8], "raw_404": [x for x in bad_resp if "favicon" in x]})

        # 壳子版本同步（避免旧 iframe 缓存）
        shell_txt = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
        ck("P12_shell_iframe_version", "/index.html?v=20261221e" in shell_txt, "v=20261221e")

        out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
               "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS, "info": info}
        (shot_dir / "k321_k323_frontend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SUMMARY {out['passed']}/{out['total']}")
        return 0 if out["ok"] else 1
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
