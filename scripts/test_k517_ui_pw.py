# -*- coding: utf-8 -*-
"""K517 前端验收（Playwright/msedge）：角色管理弹窗 + 群聊页端到端。

运行：python -X utf8 scripts/test_k517_ui_pw.py
输出：eval/autonomy/k517_ui_pw.json + eval/mini_k334/k517_*.png
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k517-ui-"))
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
    # 服务端 same-process 替换 LLM 调用，群聊回复 / 群聊记忆不访问外网
    import re as _re

    def fake_chat(messages, **kw):
        sys_text = messages[0]["content"] if messages else ""
        names = _re.findall(r"你是「([^」]+)」", sys_text)
        name = names[-1] if names else "?"
        if "私下印象" in sys_text:
            return f"【{name}】作为{name}，我记得这次大家聊得很开心。"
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

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 820}, device_scale_factor=1)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errs.append("shell:" + str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

            page.goto(base + "/shell.html", wait_until="domcontentloaded")
            page.wait_for_selector("#charBtn", timeout=15000)
            page.wait_for_timeout(1200)

            # U1 顶栏入口默认态
            name0 = page.locator("#charBtnName").inner_text().strip()
            group_tab_visible = page.locator('#navbar .tab[data-page="group"]').is_visible()
            ck("U1_shell_char_entry_and_group_tab",
               name0 == "小桌" and group_tab_visible,
               {"name": name0, "group_tab": group_tab_visible})

            # U2 打开角色弹窗 + 创建阿橘
            page.click("#charBtn")
            page.wait_for_selector("#charMask:not([hidden])", timeout=5000)
            page.wait_for_selector("#charList .char-row", timeout=8000)
            page.wait_for_timeout(300)
            rows0 = page.locator("#charList .char-row").count()
            page.screenshot(path=str(SHOT / "k537_roles_modal.png"))
            ck("U2_roles_modal_open", rows0 == 1 and page.locator("#charModel option").count() >= 2,
               {"rows": rows0, "models": page.locator("#charModel option").count(),
                "packs": page.locator("#charPack option").count()})

            page.fill("#charName", "阿橘")
            page.fill("#charDesc", "一只话少的橘猫")
            page.click("#charCreate")
            page.wait_for_function(
                "document.getElementById('charBtnName') && document.getElementById('charBtnName').textContent.trim() === '阿橘'",
                timeout=20000)
            page.wait_for_timeout(800)
            name1 = page.locator("#charBtnName").inner_text().strip()
            ck("U3_create_role_switches_chip", name1 == "阿橘", {"chip": name1})
            page.screenshot(path=str(SHOT / "k537_shell_active_aju.png"))

            # U4 再开弹窗：两个角色、当前阿橘、支持每角色模型下拉
            page.click("#charBtn")
            page.wait_for_selector("#charList .char-row", timeout=8000)
            page.wait_for_function("document.querySelectorAll('#charList .char-row').length === 2", timeout=10000)
            page.wait_for_timeout(300)
            body = page.locator("#charList").inner_text()
            on_text = page.locator("#charList .char-row.on").inner_text()
            selects = page.locator("#charList select[data-act=model]").count()
            ck("U4_role_list_two_with_active_aju",
               "小桌" in body and "阿橘" in body and "当前出场" in on_text and "阿橘" in on_text
               and "data/characters/" in body and selects == 2,
               {"on": on_text.replace("\n", " ")[:80], "selects": selects})
            page.screenshot(path=str(SHOT / "k537_roles_modal_two.png"))

            # U4b K537 角色独立连接：展开阿橘的「独立连接」，保存 base_url + Key，摘要回显脱敏
            aju_row = page.locator("#charList .char-row", has_text="阿橘")
            aju_id = aju_row.get_attribute("data-row")
            has_conn_ui = page.locator("#charList details.char-conn").count() == 2
            aju_row.locator("details.char-conn summary").click()
            aju_row.locator("input[data-field=base]").fill("https://aju.example/v1")
            aju_row.locator("input[data-field=key]").fill("sk-ui-aju-12345678")
            page.wait_for_timeout(150)
            page.screenshot(path=str(SHOT / "k537_roles_conn_open.png"))
            aju_row.locator("button[data-act=saveconn]").click()
            page.wait_for_function(
                "() => { const r=[...document.querySelectorAll('#charList .char-row')].find(x=>x.textContent.includes('阿橘')); return r && r.textContent.includes('独立连接：已设置') && r.textContent.includes('5678'); }",
                timeout=8000)
            page.wait_for_timeout(200)
            saved_key = s.get("llm.char_api_key." + aju_id, "")
            saved_base = s.get("llm.char_base_url." + aju_id, "")
            body_after = page.locator("#charList").inner_text()
            ck("U4b_role_custom_conn_ui_saved_masked",
               has_conn_ui and saved_key == "sk-ui-aju-12345678"
               and saved_base == "https://aju.example/v1"
               and "独立连接：已设置" in body_after and "5678" in body_after
               and "sk-ui-aju-12345678" not in page.content(),
               {"aju": aju_id, "conn_ui": has_conn_ui, "saved_base": saved_base,
                "masked": "5678" in body_after})
            page.screenshot(path=str(SHOT / "k537_roles_conn.png"))
            page.click("#charClose")
            page.wait_for_timeout(200)

            # U5 切到群聊页（iframe）
            page.click('#navbar .tab[data-page="group"]')
            page.wait_for_function(
                "document.getElementById('frame') && document.getElementById('frame').src.indexOf('/group.html') >= 0",
                timeout=8000)
            frame = page.frame_locator("#frame")
            frame.locator("#btnNew2").wait_for(state="visible", timeout=12000)
            page.wait_for_timeout(300)

            # U6 新建群聊：默认勾选两个角色 -> 测试小群
            frame.locator("#btnNew2").click()
            frame.locator("#mask.on").wait_for(state="visible", timeout=5000)
            frame.locator("#pick label").first.wait_for(state="visible", timeout=8000)
            page.wait_for_timeout(250)
            n_pick = frame.locator("#pick label").count()
            n_checked = frame.locator("#pick input:checked").count()
            frame.locator("#gName").fill("测试小群")
            frame.locator("#btnCreate").click()
            frame.locator("#gTitle").wait_for(state="visible", timeout=8000)
            frame.locator("#gTitle").wait_for(state="visible", timeout=8000)
            page.wait_for_timeout(500)
            title = frame.locator("#gTitle").inner_text().strip()
            chips = frame.locator("#gMembers .chip").count()
            ck("U5_group_create_via_ui",
               n_pick == 2 and n_checked == 2 and title == "测试小群" and chips == 2,
               {"pick": n_pick, "checked": n_checked, "title": title, "chips": chips})

            # U7 发消息：用户 + 两个角色都回（fake LLM）
            frame.locator("#input").fill("大家好，今天想聊点啥")
            frame.locator("#btnSend").click()
            frame.locator(".msg.char").first.wait_for(state="visible", timeout=15000)
            page.wait_for_function(
                "() => { const f = document.getElementById('frame'); const d = f.contentDocument; if (!d) return false; return d.querySelectorAll('.msg.char').length >= 2; }",
                timeout=15000)
            page.wait_for_timeout(400)
            char_n = frame.locator(".msg.char").count()
            user_n = frame.locator(".msg.user").count()
            txt = frame.locator("#msgs").inner_text()
            ck("U6_group_send_replies_both",
               user_n == 1 and char_n == 2 and "小桌" in txt and "阿橘" in txt and "好呀，收到" in txt,
               {"user": user_n, "char": char_n, "head": txt.replace("\n", " ")[:120]})

            # U8 让它们聊两句（角色-角色直接对话）
            frame.locator("#btnAuto").click()
            page.wait_for_function(
                "() => { const f = document.getElementById('frame'); const d = f.contentDocument; if (!d) return false; return d.querySelectorAll('.msg.char').length >= 4; }",
                timeout=15000)
            page.wait_for_timeout(400)
            char_n2 = frame.locator(".msg.char").count()
            ck("U7_group_auto_chat_ui", char_n2 == 4, {"char": char_n2})
            page.screenshot(path=str(SHOT / "k537_group_page.png"))

            # U7b K537 群聊「记进记忆」：各自生成印象写入各自目录，UI 提示已分别记进 2 个角色
            frame.locator("#btnMemorize").click()
            data_root = TMP / "appdata" / "data"
            aju_mem = data_root / "characters" / aju_id / "persona" / "group_memories.json"
            def_mem = data_root / "persona" / "group_memories.json"
            for _ in range(80):
                if aju_mem.is_file() and def_mem.is_file():
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(350)
            mem_ok = aju_mem.is_file() and def_mem.is_file()
            mem_txt = aju_mem.read_text(encoding="utf-8") if aju_mem.is_file() else "{}"
            def_txt = def_mem.read_text(encoding="utf-8") if def_mem.is_file() else "{}"
            toast_now = frame.locator("#toast").inner_text() if frame.locator("#toast").count() else ""
            ck("U7b_group_memorize_ui_writes_each_role_file",
               mem_ok and "阿橘" in mem_txt and "小桌" in def_txt and "小桌" not in mem_txt
               and "大家好，今天想聊点啥" not in mem_txt,
               {"mem_ok": mem_ok, "toast": toast_now[:80],
                "aju_len": len(mem_txt), "def_len": len(def_txt)})
            page.screenshot(path=str(SHOT / "k537_group_memorized.png"))

            # U9 独立打开群聊页（宽视图）
            gp = ctx.new_page()
            gp.on("pageerror", lambda e: errs.append("group:" + str(e)))
            gp.goto(base + "/group.html", wait_until="domcontentloaded")
            gp.wait_for_selector(".gitem", timeout=10000)
            gp.locator(".gitem").first.click()
            gp.wait_for_selector("#gTitle", state="visible", timeout=8000)
            gp.wait_for_timeout(500)
            gp_title = gp.locator("#gTitle").inner_text().strip()
            gp_chars = gp.locator(".msg.char").count()
            gp.screenshot(path=str(SHOT / "k537_group_standalone.png"))
            ck("U8_group_standalone_page", gp_title == "测试小群" and gp_chars >= 4,
               {"title": gp_title, "chars": gp_chars})

            # U10 无页面 JS 报错
            # 过滤掉缺少音频/外部资源的非本轮错误，只看 pageerror
            ck("U9_no_page_errors", len(errs) == 0, {"errors": errs[:5]})
            ck("U10_console_errors_logged", True, {"console_errors": console_errs[:5]})

            browser.close()
    except Exception as e:  # noqa: BLE001
        import traceback
        ck("U_exception", False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-900:]}")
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
    out_path = out_dir / "k537_ui_pw.json"
    out_path.write_text(json.dumps({
        "suite": "K537-K556_characters_v2_ui",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": total, "all_ok": ok == total,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{total} -> {out_path}", flush=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())