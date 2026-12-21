# -*- coding: utf-8 -*-
"""K557–K583 前端验收（Playwright/msedge）：角色身份/性格编辑、群聊多线回复、社交动态页。

运行：python -X utf8 scripts/test_k557_social_ui_pw.py
输出：eval/autonomy/k557_social_ui_pw.json + eval/mini_k334/k557_*.png
"""
from __future__ import annotations

import json
import os
import re as _re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import urlopen, Request

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k557-ui-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")],
               check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []
SHOT = ROOT / "eval" / "mini_k334"


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def main() -> int:
    SHOT.mkdir(parents=True, exist_ok=True)
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.data_dir.mkdir(parents=True, exist_ok=True)
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    _cfg.llm_api_key = ""
    _cfg.llm_base_url = ""
    _cfg.llm_providers = {}
    from app import settings_store as s
    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-test-ui")
    s.set("voice.autoplay", "0")
    s.set("proactive.quiet_respect", "0")

    from app.main import app as fastapi_app
    from app.llm import client as llm_client
    from app.core import characters as ch
    from app.core import social as so

    def fake_chat(messages, **kw):
        sys_text = messages[0]["content"] if messages else ""
        user_text = messages[-1]["content"] if messages else ""
        if "私下印象" in sys_text:
            names = _re.findall(r"你是「([^」]+)」", sys_text)
            name = names[-1] if names else "角色"
            return f"【{name}】这次群里聊了吃啥，挺热闹。"
        if "你刷到" in user_text:
            return "看着挺舒服。"
        if "刚结伴去了一趟" in user_text:
            return "一起去了趟，走了不少路，吃了点东西，回来挺高兴。"
        if "你现在不是在跟用户聊天" in sys_text:
            if "刚私下找你发来一句" in user_text:
                return "还行，老样子。你呢？"
            return "今天天气不错，你出门没？"
        return "好呀，收到～"

    llm_client.chat = fake_chat

    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(120):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=0.2); c.close(); break
        except OSError:
            time.sleep(0.1)
    base = f"http://127.0.0.1:{port}"
    errs: list[str] = []
    console_errs: list[str] = []

    def get_json(path: str):
        with urlopen(base + path, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 860}, device_scale_factor=1)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errs.append("shell:" + str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
            page.on("dialog", lambda d: d.accept())

            page.goto(base + "/shell.html", wait_until="domcontentloaded")
            page.wait_for_selector("#charBtn", timeout=15000)
            page.wait_for_timeout(1000)

            # ---------- U1 壳入口：社交 tab 默认可见 ----------
            social_tab = page.locator('#navbar .tab[data-page="social"]')
            ck("U1_shell_social_tab_default_visible",
               social_tab.is_visible() and page.locator('#navbar .tab[data-page="group"]').is_visible()
               and page.locator("#charBtnName").inner_text().strip() == "小桌",
               {"social": social_tab.is_visible(), "group": page.locator('#navbar .tab[data-page="group"]').is_visible()})

            # ---------- U2 创建角色时填身份卡 + 性格五维 + 喜欢/不喜欢 ----------
            page.click("#charBtn")
            page.wait_for_selector("#charMask:not([hidden])", timeout=5000)
            page.wait_for_selector("#charList .char-row", timeout=8000)
            page.locator("#charMore summary").click()
            page.fill("#charName", "阿橘")
            page.fill("#charDesc", "一只话少的橘猫")
            page.fill("#charNickname", "橘座")
            page.select_option("#charAgeStage", "成年")
            page.fill("#charAge", "3")
            page.select_option("#charGender", "男")
            page.select_option("#charPronoun", "他")
            page.fill("#charSelfCall", "本喵")
            page.fill("#charCallUser", "你")
            page.select_option("#charAddressStyle", "nickname")
            page.fill("#charAliases", "小橘、橘座")
            page.evaluate("""() => {
              const v = document.getElementById('cpExtra');
              v.value = '0.2';
              v.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            page.evaluate("""() => {
              const v = document.getElementById('cpAgree');
              v.value = '0.4';
              v.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            page.fill("#cpLikes", "晒太阳、小鱼干")
            page.fill("#cpDislikes", "吵闹")
            page.wait_for_timeout(150)
            page.screenshot(path=str(SHOT / "k557_roles_create_more.png"))
            page.click("#charCreate")
            page.wait_for_function(
                "document.getElementById('charBtnName') && document.getElementById('charBtnName').textContent.trim() === '阿橘'",
                timeout=20000)
            page.wait_for_timeout(900)
            chars1 = get_json("/api/characters")["items"]
            aju = next((c for c in chars1 if c["name"] == "阿橘"), {})
            aju_id = aju.get("id", "")
            pers = aju.get("personality") or {}
            ck("U2_create_role_with_identity_personality",
               bool(aju_id) and aju.get("nickname") == "橘座" and aju.get("age_stage") == "成年"
               and aju.get("age") == "3" and aju.get("gender") == "男" and aju.get("pronoun") == "他"
               and aju.get("self_call") == "本喵" and aju.get("call_user") == "你"
               and aju.get("address_style") == "nickname" and aju.get("aliases") == ["小橘", "橘座"]
               and abs(float(pers.get("extraversion", -1)) - 0.2) < 1e-6
               and abs(float(pers.get("agreeableness", -1)) - 0.4) < 1e-6
               and pers.get("likes") == ["晒太阳", "小鱼干"] and pers.get("dislikes") == ["吵闹"],
               {"id": aju_id, "nickname": aju.get("nickname"), "aliases": aju.get("aliases"),
                "pers": {k: pers.get(k) for k in ("extraversion", "agreeableness", "likes", "dislikes")}})
            page.screenshot(path=str(SHOT / "k557_shell_active_aju.png"))

            # ---------- U3 角色弹窗内编辑身份与性格 ----------
            page.click("#charBtn")
            page.wait_for_selector("#charList .char-row", timeout=8000)
            page.wait_for_function("document.querySelectorAll('#charList .char-row').length === 2", timeout=10000)
            page.wait_for_timeout(300)
            aju_row = page.locator(f'#charList .char-row[data-row="{aju_id}"]')
            summary_txt = aju_row.locator("details.char-persona summary").inner_text()
            ck("U3_persona_summary_shows_identity_and_custom",
               all(k in summary_txt for k in ("昵称 橘座", "成年", "3 岁", "男", "代词 他", "性格已自定义")),
               summary_txt)
            aju_row.locator("details.char-persona summary").click()
            wrap = aju_row.locator(f'details.char-persona[data-persona="{aju_id}"]')
            ck("U3b_persona_form_prefilled",
               wrap.locator('[data-pf="nickname"]').input_value() == "橘座"
               and wrap.locator('[data-pf="age_stage"]').input_value() == "成年"
               and wrap.locator('[data-pf="age"]').input_value() == "3"
               and wrap.locator('[data-pf="gender"]').input_value() == "男"
               and wrap.locator('[data-pf="pronoun"]').input_value() == "他"
               and wrap.locator('[data-pf="self_call"]').input_value() == "本喵"
               and wrap.locator('[data-pf="call_user"]').input_value() == "你"
               and wrap.locator('[data-pf="address_style"]').input_value() == "nickname"
               and "小橘" in wrap.locator('[data-pf="aliases"]').input_value()
               and "橘座" in wrap.locator('[data-pf="aliases"]').input_value()
               and "晒太阳" in wrap.locator('[data-pf="likes"]').input_value()
               and "吵闹" in wrap.locator('[data-pf="dislikes"]').input_value()
               and abs(float(wrap.locator('[data-pf-dim="extraversion"]').input_value()) - 0.2) < 1e-6,
               {"nickname": wrap.locator('[data-pf="nickname"]').input_value(),
                "extra": wrap.locator('[data-pf-dim="extraversion"]').input_value(),
                "likes": wrap.locator('[data-pf="likes"]').input_value()})
            wrap.locator('[data-pf="call_user"]').fill("老板")
            wrap.locator('[data-act="savepersona"]').click()
            page.wait_for_function(
                "() => (document.getElementById('charTip')||{}).textContent.includes('身份与性格已保存')", timeout=8000)
            page.wait_for_timeout(350)
            aju2 = next((c for c in get_json("/api/characters")["items"] if c["id"] == aju_id), {})
            p2 = aju2.get("personality") or {}
            ck("U3c_save_persona_partial_keeps_custom_dims",
               aju2.get("call_user") == "老板" and abs(float(p2.get("extraversion", -1)) - 0.2) < 1e-6
               and p2.get("likes") == ["晒太阳", "小鱼干"],
               {"call_user": aju2.get("call_user"), "extra": p2.get("extraversion"), "likes": p2.get("likes")})
            page.screenshot(path=str(SHOT / "k557_roles_persona.png"))

            # 默认角色（自动推导性格）只改昵称，不应被打成「自定义性格」或覆盖内核爱好
            def_row = page.locator('#charList .char-row[data-row="default"]')
            def_row.locator("details.char-persona summary").click()
            dwrap = def_row.locator('details.char-persona[data-persona="default"]')
            dwrap.locator('[data-pf="nickname"]').fill("桌桌")
            dwrap.locator('[data-act="savepersona"]').click()
            page.wait_for_function(
                "() => (document.getElementById('charTip')||{}).textContent.includes('身份与性格已保存')", timeout=8000)
            page.wait_for_timeout(350)
            def2 = next((c for c in get_json("/api/characters")["items"] if c["id"] == "default"), {})
            dp = def2.get("personality") or {}
            ck("U3d_identity_only_save_keeps_auto_personality",
               def2.get("nickname") == "桌桌"
               and not any(isinstance(dp.get(k), (int, float)) for k in ("extraversion", "agreeableness", "sensitivity", "curiosity", "orderliness"))
               and def2.get("personality_effective", {}).get("source") == "derived"
               and "likes" not in dp,
               {"nickname": def2.get("nickname"), "pers_keys": sorted(dp.keys()),
                "source": def2.get("personality_effective", {}).get("source")})
            page.click("#charClose")
            page.wait_for_timeout(200)

            # ---------- U4 群聊多线：提问标签、引用块、回复只让一个角色接 ----------
            page.click('#navbar .tab[data-page="group"]')
            page.wait_for_function(
                "document.getElementById('frame') && document.getElementById('frame').src.indexOf('/group.html') >= 0",
                timeout=8000)
            frame = page.frame_locator("#frame")
            frame.locator("#btnNew2").wait_for(state="visible", timeout=12000)
            page.wait_for_timeout(300)
            frame.locator("#btnNew2").click()
            frame.locator("#mask.on").wait_for(state="visible", timeout=5000)
            frame.locator("#pick label").first.wait_for(state="visible", timeout=8000)
            page.wait_for_timeout(250)
            frame.locator("#gName").fill("多线测试群")
            frame.locator("#btnCreate").click()
            frame.locator("#gTitle").wait_for(state="visible", timeout=8000)
            page.wait_for_timeout(500)
            frame.locator("#input").fill("你们今天吃啥了？")
            frame.locator("#btnSend").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelectorAll('.msg.char').length >= 2 && !d.querySelector('.typing'); }",
                timeout=15000)
            page.wait_for_timeout(400)
            user_n1 = frame.locator(".msg.user").count()
            char_n1 = frame.locator(".msg.char").count()
            q_tag = frame.locator(".msg .tag.q").count()
            ref_tags = frame.locator(".msg .tag.ref").count()
            tgt_tags = frame.locator(".msg .tag").count()
            quotes = frame.locator(".msg .quote").count()
            replybtns = frame.locator(".msg .replybtn").count()
            ck("U4_group_question_renders_tags_and_quotes",
               user_n1 == 1 and char_n1 == 2 and q_tag >= 1 and ref_tags >= 2 and tgt_tags >= 3
               and quotes >= 2 and replybtns >= 3,
               {"user": user_n1, "char": char_n1, "q": q_tag, "ref": ref_tags, "tags": tgt_tags,
                "quote": quotes, "reply": replybtns})
            # 点阿橘那条的「回复」→ 出现回复条 → 发送后只让阿橘接话
            aju_msg = frame.locator(".msg.char").filter(has_text="阿橘").first
            aju_msg.locator(".replybtn").click()
            frame.locator("#replyBar").wait_for(state="visible", timeout=3000)
            bar_txt = frame.locator("#replyText").inner_text()
            ck("U5_replybar_shows_target", "只让 阿橘 接话" in bar_txt, bar_txt)
            page.screenshot(path=str(SHOT / "k557_group_replybar.png"))
            frame.locator("#input").fill("那你呢？")
            frame.locator("#btnSend").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelectorAll('.msg.user').length >= 2 && !d.querySelector('.typing'); }",
                timeout=15000)
            page.wait_for_timeout(400)
            user_n2 = frame.locator(".msg.user").count()
            char_n2 = frame.locator(".msg.char").count()
            last_msg = frame.locator(".msg").last
            last_txt = last_msg.inner_text()
            bar_hidden = not frame.locator("#replyBar").is_visible()
            ck("U5b_quote_reply_only_target_role",
               user_n2 == 2 and char_n2 == char_n1 + 1 and "阿橘" in last_txt
               and "回复 #" in last_txt and bar_hidden,
               {"user": user_n2, "char": char_n2, "last": last_txt.replace("\n", " ")[:160], "bar_hidden": bar_hidden})
            # 取消回复按钮：点一条消息回复再取消，条消失
            frame.locator(".msg.char .replybtn").first.click()
            frame.locator("#replyBar").wait_for(state="visible", timeout=3000)
            frame.locator("#btnCancelReply").click()
            page.wait_for_timeout(200)
            ck("U5c_cancel_reply_hides_bar", not frame.locator("#replyBar").is_visible())
            page.screenshot(path=str(SHOT / "k557_group_thread.png"))

            # 独立打开群聊宽视图检查多线标签
            gp = ctx.new_page()
            gp.on("pageerror", lambda e: errs.append("group:" + str(e)))
            gp.goto(base + "/group.html", wait_until="domcontentloaded")
            gp.wait_for_selector(".gitem", timeout=10000)
            gp.locator(".gitem").first.click()
            gp.wait_for_selector("#gTitle", state="visible", timeout=8000)
            gp.wait_for_timeout(500)
            gp_quotes = gp.locator(".msg .quote").count()
            gp_screenshot = SHOT / "k557_group_standalone.png"
            gp.screenshot(path=str(gp_screenshot))
            ck("U5d_group_standalone_shows_quotes",
               gp.locator("#gTitle").inner_text().strip() == "多线测试群" and gp_quotes >= 2
               and gp.locator(".msg .tag.ref").count() >= 2,
               {"quote": gp_quotes, "title": gp.locator("#gTitle").inner_text().strip()})
            gp.close()

            # ---------- U6 社交页 ----------
            so.reset_social()
            # 种一条阿橘的朋友圈，验证朋友圈聚合卡片
            now_ms = int(time.time() * 1000)
            aconn = sqlite3.connect(str(Path(aju["db_path"])), timeout=5.0)
            aconn.execute(
                "INSERT INTO moments(content, mood, source_type, source_ref, time_slot, created_at) VALUES(?,?,?,?,?,?)",
                ("阿橘今天在窗台晒了一下午太阳。", "happy", "manual", "k557ui", "day", now_ms - 600_000),
            )
            aconn.commit()
            aconn.close()
            # 给阿橘一点情绪 + 关系，检查卡片渲染
            so.set_relation(aju_id, "default", familiarity=0.7, affection=0.82, trust=0.75, rapport=0.7)
            so.set_relation("default", aju_id, familiarity=0.6, affection=0.6, trust=0.55, rapport=0.5)
            so.apply_mood(aju_id, "annoyed", 0.5, "群里话说一半被打断了", now=now_ms)

            page.click('#navbar .tab[data-page="social"]')
            page.wait_for_function(
                "document.getElementById('frame') && document.getElementById('frame').src.indexOf('/social.html') >= 0",
                timeout=8000)
            sframe = page.frame_locator("#frame")
            sframe.locator("#charCards .charcard").first.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(500)
            cards = sframe.locator("#charCards .charcard").count()
            card_text = sframe.locator("#charCards").inner_text()
            rel_pairs = sframe.locator("#relList .relpair").count()
            rel_dirs = sframe.locator("#relList .reldir").count()
            rel_txt = sframe.locator("#relList").inner_text()
            moment_cards = sframe.locator("#momentList .moment").count()
            moment_txt = sframe.locator("#momentList").inner_text()
            ck("U6_social_page_chars_mood_relations_moments",
               cards == 2 and "阿橘" in card_text and "昵称 橘座" in card_text
               and "有点烦" in card_text and "群里话说一半被打断了" in card_text
               and rel_pairs == 1 and rel_dirs == 2 and "阿橘 看 小桌" in rel_txt and "小桌 看 阿橘" in rel_txt
               and "关系很铁" in rel_txt and "关系挺好" in rel_txt
               and moment_cards == 1 and "窗台晒了一下午太阳" in moment_txt,
               {"cards": cards, "rel_pairs": rel_pairs, "rel_dirs": rel_dirs,
                "moment_cards": moment_cards, "rel_head": rel_txt.replace("\n", " ")[:120]})
            auto_checked = sframe.locator("#autoToggle").is_checked()
            page.screenshot(path=str(SHOT / "k557_social_page.png"))
            ck("U6b_social_auto_toggle_on_by_default", auto_checked, {"checked": auto_checked})

            # 手动「让他们活动一下」：强制私下聊，UI 出现事件，toast 有内容
            sframe.locator("#btnTick").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelectorAll('#eventList .ev').length >= 1; }",
                timeout=12000)
            page.wait_for_timeout(400)
            ev_txt = sframe.locator("#eventList").inner_text()
            toast_txt = sframe.locator("#toast").inner_text()
            ck("U7_social_tick_creates_event_ui",
               sframe.locator("#eventList .ev").count() >= 1
               and ("私下聊几句" in ev_txt or "点赞" in ev_txt or "评论" in ev_txt)
               and ("聊了几句" in toast_txt or "朋友圈" in toast_txt),
               {"toast": toast_txt[:120], "ev": ev_txt.replace("\n", " ")[:160]})

            # 自动开关 UI ↔ API
            sframe.locator("#autoToggle").click()
            page.wait_for_timeout(500)
            auto_after = page.evaluate("fetch('/api/social').then(r=>r.json()).then(d=>d.auto_enabled)")
            state_txt = sframe.locator("#autoState").inner_text()
            ck("U8_social_auto_toggle_persists", auto_after is False and "已暂停" in state_txt,
               {"auto": auto_after, "state": state_txt[:80]})
            sframe.locator("#autoToggle").click()
            page.wait_for_timeout(500)
            auto_back = page.evaluate("fetch('/api/social').then(r=>r.json()).then(d=>d.auto_enabled)")
            ck("U8b_social_auto_toggle_back_on", auto_back is True, {"auto": auto_back})

            # 清空动态：事件清空，关系仍在
            sframe.locator("#btnClear").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelectorAll('#eventList .ev').length === 0; }",
                timeout=8000)
            page.wait_for_timeout(250)
            ck("U9_social_clear_events_keeps_relations",
               sframe.locator("#eventList .ev").count() == 0 and sframe.locator("#relList .relpair").count() == 1
               and "关系很铁" in sframe.locator("#relList").inner_text(),
               {"ev": sframe.locator("#eventList .ev").count(), "rels": sframe.locator("#relList .relpair").count()})

            # 重置：情绪回平静，关系回默认
            sframe.locator("#btnReset").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelector('#charCards') && !d.querySelector('#charCards').textContent.includes('有点烦'); }",
                timeout=8000)
            page.wait_for_timeout(300)
            after_reset_cards = sframe.locator("#charCards").inner_text()
            after_reset_rel = sframe.locator("#relList").inner_text()
            ck("U10_social_reset_clears_mood_and_relations",
               "有点烦" not in after_reset_cards and "关系很铁" not in after_reset_rel
               and "还不太熟" in after_reset_rel,
               {"cards": after_reset_cards.replace("\n", " ")[:120], "rel": after_reset_rel.replace("\n", " ")[:100]})

            # 结伴旅行卡片：造强互相好感 + 外向，强制 travel 动作，刷新后 UI 显示旅行中
            ch.update_character("default", personality={"extraversion": 0.85, "agreeableness": 0.8,
                                                       "sensitivity": 0.4, "curiosity": 0.7, "orderliness": 0.5})
            ch.update_character(aju_id, personality={"extraversion": 0.8, "agreeableness": 0.75,
                                                    "sensitivity": 0.4, "curiosity": 0.7, "orderliness": 0.5,
                                                    "likes": ["晒太阳", "小鱼干"], "dislikes": ["吵闹"]})
            for a_, b_ in ((aju_id, "default"), ("default", aju_id)):
                so.set_relation(a_, b_, familiarity=0.9, affection=0.95, trust=0.9, rapport=0.85)
            tr = page.evaluate("fetch('/api/social/tick',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({force:true,action:'travel_together'})}).then(r=>r.json())")
            sframe.locator("#btnRefresh").click()
            page.wait_for_function(
                "() => { const f=document.getElementById('frame'); const d=f && f.contentDocument; return d && d.querySelectorAll('#tripList .trip').length >= 1; }",
                timeout=10000)
            page.wait_for_timeout(300)
            trip_txt = sframe.locator("#tripList").inner_text()
            ck("U11_social_trip_card_rendered",
               tr.get("accepted") is True and tr.get("done") is True
               and sframe.locator("#tripList .trip").count() == 1
               and "旅行中" in trip_txt and tr.get("destination", "@@") in trip_txt
               and "阿橘" in trip_txt and "小桌" in trip_txt,
               {"api": {k: tr.get(k) for k in ("accepted", "destination", "member_names", "story")},
                "ui": trip_txt.replace("\n", " ")[:160]})
            page.screenshot(path=str(SHOT / "k557_social_trip.png"))

            # 独立打开社交页宽视图 + JS 报错检查
            sp = ctx.new_page()
            sp.on("pageerror", lambda e: errs.append("social:" + str(e)))
            sp.goto(base + "/social.html", wait_until="domcontentloaded")
            sp.wait_for_selector("#charCards .charcard", timeout=10000)
            sp.wait_for_timeout(500)
            sp.screenshot(path=str(SHOT / "k557_social_standalone.png"))
            ck("U12_social_standalone_page", sp.locator("#charCards .charcard").count() == 2
               and sp.locator("#tripList .trip").count() >= 1,
               {"cards": sp.locator("#charCards .charcard").count(), "trips": sp.locator("#tripList .trip").count()})
            sp.close()

            ck("U13_no_page_errors", len(errs) == 0, {"errors": errs[:6]})
            ck("U14_console_errors_logged", True, {"console_errors": console_errs[:6]})
            browser.close()
    except Exception as e:  # noqa: BLE001
        import traceback
        ck("U_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1200:]}")
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass
        try:
            subprocess.run(["cmd", "/c", "rmdir", str(_WEB_LINK)], capture_output=True, text=True)
        except Exception:
            pass
        shutil.rmtree(TMP, ignore_errors=True)

    ok = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "k557_social_ui_pw.json"
    out_path.write_text(json.dumps({
        "suite": "K557-K583_social_v3_ui",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": total, "all_ok": ok == total,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{total} -> {out_path}", flush=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())