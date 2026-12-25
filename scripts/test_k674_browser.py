# -*- coding: utf-8 -*-
"""K674 真浏览器验收（Edge + Playwright + 临时 uvicorn + 临时数据目录）：

1. 后端真实接口：/api/growth/life-events、/api/growth/milestones、/api/memory/provenance/recent；
2. 聊天页（/api/message 用 route 拦截）：长回复画成 3 个气泡、动作栏只挂第一条、
   最后一条挂「为什么提这个」；点开展示“你告诉我的 / 我猜的”来源；
3. 历史接口：种子一条带 provenance 的助手消息，GET messages 返回 bubbles + has_memory_why；
4. memory.html：mock 里程碑/最近出处返回，页面渲染出时间线与来源卡，全程 0 JS 报错；
5. 截图存 eval/autonomy/k674_chat_bubbles.png / k674_memory_ui.png。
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k674-pw-"))
RESULTS: list[dict] = []
FULL_REPLY = (
    "你刚才说没事的时候把手机扣桌上了。行，我不追问。"
    "但你要真想骂两句就骂，我听着，不急着给你出主意。"
    "今天到底哪件事最让你窝火？"
)
BUBBLES = [
    {"text": "你刚才说没事的时候把手机扣桌上了。行，我不追问。", "delay_ms": 0,
     "action": "托着腮", "emotion": "calm", "voice": False},
    {"text": "但你要真想骂两句就骂，我听着，不急着给你出主意。", "delay_ms": 760,
     "action": "", "emotion": "", "voice": False},
    {"text": "今天到底哪件事最让你窝火？", "delay_ms": 760,
     "action": "", "emotion": "", "voice": False},
]
MEMORY_WHY = {
    "count": 2, "audit_id": "aud_shape", "note": "这是这一轮真的塞进提示词的记忆。",
    "items": [
        {"id": "c1", "type": "claim", "text": "你喜欢喝冰美式", "source_label": "你告诉我的",
         "time_text": "2026-12-24", "permission": "可自然使用", "editable": True,
         "editable_hint": "可在“它记得的你”里改或删"},
        {"id": "c2", "type": "claim", "text": "最近可能压力大", "source_label": "我猜的",
         "time_text": "2026-12-20", "permission": "可自然使用", "editable": True,
         "editable_hint": "可在“它记得的你”里核对或删"},
    ],
}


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


def _get_json(url: str):
    with urllib.request.urlopen(url, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    data_dir = TMP / "appdata" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", data_dir.parent / "web")
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K674_DATA_DIR"] = str(data_dir)
    env["K674_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K674_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K674_PORT"]), log_level="warning")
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

        # ---- 真实后端接口 ----
        try:
            life = _get_json(base + "/api/growth/life-events?limit=2")
            ck("B1 /api/growth/life-events 返回 1~2 条有来源候选",
               life.get("ok") is True and 1 <= len(life.get("items") or []) <= 2
               and all(x.get("source") and x.get("text") for x in life["items"]), life)
        except Exception as exc:
            ck("B1 /api/growth/life-events 返回 1~2 条有来源候选", False, str(exc))
        try:
            ms = _get_json(base + "/api/growth/milestones")
            ck("B2 /api/growth/milestones 可访问且结构正确",
               ms.get("ok") is True and isinstance(ms.get("items"), list), ms)
        except Exception as exc:
            ck("B2 /api/growth/milestones 可访问且结构正确", False, str(exc))
        try:
            pr = _get_json(base + "/api/memory/provenance/recent?limit=5")
            ck("B3 /api/memory/provenance/recent 可访问且结构正确",
               pr.get("ok") is True and isinstance(pr.get("items"), list), pr)
        except Exception as exc:
            ck("B3 /api/memory/provenance/recent 可访问且结构正确", False, str(exc))

        # 种子一条历史消息 + provenance，验证历史接口补 bubbles/has_memory_why
        try:
            dbp = data_dir / "deskpet.db"
            conn = sqlite3.connect(str(dbp), timeout=10)
            now = int(time.time() * 1000)
            conn.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at, persona_id) VALUES(?,?,?,?)",
                         ("k674_seed", now, now, "default"))
            conn.execute(
                "INSERT OR REPLACE INTO messages(id, session_id, seq, role, content, content_type, time, status, source) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("m_seed_a", "k674_seed", 2, "assistant", FULL_REPLY, "text", now, "normal", ""),
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS memory_provenance(message_id TEXT PRIMARY KEY, session_id TEXT, "
                "audit_id TEXT, items_json TEXT, created_at INTEGER)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO memory_provenance(message_id, session_id, audit_id, items_json, created_at) "
                "VALUES(?,?,?,?,?)",
                ("m_seed_a", "k674_seed", "aud_seed", json.dumps(MEMORY_WHY["items"], ensure_ascii=False), now),
            )
            conn.commit()
            conn.close()
            hist = _get_json(base + "/api/session/k674_seed/messages?recent=1&limit=5")
            hm = (hist.get("messages") or [])[-1] if hist.get("messages") else {}
            ck("B4 历史接口给助手消息补 bubbles（3 条）与 has_memory_why",
               hm.get("id") == "m_seed_a" and len(hm.get("bubbles") or []) == 3
               and "".join(hm["bubbles"]) == FULL_REPLY and hm.get("has_memory_why") is True, hm)
        except Exception as exc:
            ck("B4 历史接口给助手消息补 bubbles（3 条）与 has_memory_why", False, str(exc))
        try:
            conn = sqlite3.connect(str(data_dir / "deskpet.db"), timeout=10)
            conn.execute("DELETE FROM messages WHERE session_id='k674_seed'")
            conn.execute("DELETE FROM sessions WHERE id='k674_seed'")
            try:
                conn.execute("DELETE FROM memory_provenance WHERE session_id='k674_seed'")
            except Exception:
                pass
            conn.commit()
            conn.close()
        except Exception as exc:
            print("seed cleanup failed", exc)

        # ---- 浏览器 ----
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                ctx = browser.new_context(viewport={"width": 700, "height": 1100})
                pg = ctx.new_page()
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                # 聊天发送走 WS 优先；测试里把 WebSocket 占住不连，让它走可拦截的 HTTP 回包
                pg.add_init_script("""(function(){
                    function FakeWS(u){ this.url=u; this.readyState=0; }
                    FakeWS.CONNECTING=0; FakeWS.OPEN=1; FakeWS.CLOSING=2; FakeWS.CLOSED=3;
                    FakeWS.prototype.send=function(){}; FakeWS.prototype.close=function(){}; FakeWS.prototype.addEventListener=function(){};
                    window.WebSocket=FakeWS;
                })();""")
                sent = []

                def handle_message(route):
                    try:
                        body = route.request.post_data_json or {}
                    except Exception:
                        body = {}
                    sent.append(body)
                    now = int(time.time() * 1000)
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ack": {"client_msg_id": str(body.get("client_msg_id") or ""), "seq": 100, "message_id": "m_u1"},
                        "reply": {
                            "seq": 101, "message_id": "m_a1", "content": FULL_REPLY,
                            "content_type": "text", "audio": "", "audio_ms": 0, "time": now,
                            "source": "", "emotion": "calm", "emotion_intensity": 0.2,
                            "bracket": "托着腮", "bubbles": BUBBLES, "memory_why": MEMORY_WHY,
                            "pace_ms": 0, "repair": None,
                        },
                    }, ensure_ascii=False))

                pg.route("**/api/message", handle_message)
                pg.goto(base + "/index.html?test=1", wait_until="domcontentloaded", timeout=30000)
                pg.wait_for_timeout(1200)
                # 跳过引导
                for _ in range(6):
                    clicked = False
                    for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                        try:
                            loc = pg.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(timeout=1000)
                                pg.wait_for_timeout(180)
                                clicked = True
                        except Exception:
                            pass
                    if not clicked:
                        pg.wait_for_timeout(150)
                        if pg.locator(".ob-mask").count() == 0:
                            break
                try:
                    pg.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                        var el=document.getElementById(id); if(el) el.classList.remove('on');
                        document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
                except Exception:
                    pass
                pg.fill("#input", "今天真的累死了")
                pg.click("#sendBtn")
                # 等 3 个气泡都渲染出来（队列节奏 0.7~2.5s/段）
                deadline = time.time() + 16
                while time.time() < deadline:
                    n = pg.locator('#messages .msg.assistant').count()
                    if n >= 3:
                        break
                    pg.wait_for_timeout(200)
                msgs = pg.locator("#messages .msg.assistant")
                texts = [msgs.nth(i).locator(".bubble").inner_text() for i in range(msgs.count())]
                seqs = [msgs.nth(i).get_attribute("data-seq") for i in range(msgs.count())]
                ck("C1 长回复渲染成 3 个独立气泡且文字完整",
                   msgs.count() == 3 and texts == [b["text"] for b in BUBBLES],
                   {"n": msgs.count(), "seqs": seqs, "texts": texts, "sent": len(sent)})
                brackets = [msgs.nth(i).locator(".msg-bracket").count() for i in range(msgs.count())]
                ck("C2 动作栏只挂第一口气泡，后续不重复", brackets == [1, 0, 0], brackets)
                why_btns = pg.locator("#messages .msg.assistant .why-btn")
                ck("C3 只在最后一段挂 1 个“为什么提这个”按钮", why_btns.count() == 1, why_btns.count())
                if why_btns.count():
                    why_btns.first.click()
                    pg.wait_for_timeout(350)
                    panel = pg.locator("#messages .why-panel")
                    ptxt = panel.inner_text() if panel.count() else ""
                    ck("C4 点开面板显示“你告诉我的 / 我猜的”两条来源与改删入口",
                       panel.count() == 1 and "你告诉我的" in ptxt and "我猜的" in ptxt
                       and "你喜欢喝冰美式" in ptxt and "去“它记得的你”核对" in ptxt, ptxt[:300])
                else:
                    ck("C4 点开面板显示“你告诉我的 / 我猜的”两条来源与改删入口", False, "no button")
                try:
                    pg.screenshot(path=str(OUT / "k674_chat_bubbles.png"), full_page=False)
                except Exception as exc:
                    print("chat screenshot failed", exc)
                ck("C5 聊天页全程 0 JS 报错", not errs, errs[:3])
                ctx.close()

                # ---- memory.html ----
                ctx2 = browser.new_context(viewport={"width": 900, "height": 1200})
                pg2 = ctx2.new_page()
                errs2: list[str] = []
                pg2.on("pageerror", lambda e: errs2.append(str(e)))
                now = int(time.time() * 1000)

                def route_ms(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": True, "count": 2, "items": [
                            {"id": "first_chat", "kind": "first", "title": "第一次搭上话",
                             "detail": "从这里开始。", "day": "2026-11-25", "at": now - 86400000},
                            {"id": "turns_100", "kind": "turns", "title": "聊到第 100 句",
                             "detail": "", "day": "2026-12-24", "at": now},
                        ]}, ensure_ascii=False))

                def route_prov(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": True, "count": 1, "items": [
                            {"message_id": "m_a1", "session_id": "s", "audit_id": "aud",
                             "created_at": now, "count": 2, "items": MEMORY_WHY["items"]},
                        ]}, ensure_ascii=False))

                pg2.route("**/api/growth/milestones*", route_ms)
                pg2.route("**/api/memory/provenance/recent*", route_prov)
                pg2.goto(base + "/memory.html", wait_until="domcontentloaded", timeout=30000)
                pg2.wait_for_timeout(1800)
                ms_n = pg2.locator("#milestones .ms-item").count()
                ms_txt = pg2.inner_text("#milestones") if ms_n else ""
                ck("M1 里程碑时间线渲染出 2 条（含“第一次搭上话”“聊到第 100 句”）",
                   ms_n == 2 and "第一次搭上话" in ms_txt and "聊到第 100 句" in ms_txt, ms_txt[:200])
                prov_n = pg2.locator("#provenance .prov-card").count()
                prov_txt = pg2.inner_text("#provenance") if prov_n else ""
                ck("M2 最近记忆出处渲染来源标签（你告诉我的 / 我猜的）",
                   prov_n == 1 and "你告诉我的" in prov_txt and "我猜的" in prov_txt, prov_txt[:200])
                ck("M3 memory.html 全程 0 JS 报错", not errs2, errs2[:3])
                try:
                    pg2.screenshot(path=str(OUT / "k674_memory_ui.png"), full_page=False)
                except Exception as exc:
                    print("memory screenshot failed", exc)
                ctx2.close()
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
    out = {"suite": "k674_browser", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed, "total": total,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    OUT.joinpath("k674_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n== {passed}/{total} passed -> {OUT / 'k674_browser.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())