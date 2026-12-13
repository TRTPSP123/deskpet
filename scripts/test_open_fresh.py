"""开屏三件事的验收（2026-12-01 用户反馈）：

1. 选了女生，开屏**不能**先闪一张男头像 / 男生的空态插画；
2. 上次会话是昨天的，打开要开一个新的，不能一点开就是很早以前的对话；
3. 今天聊过的会话要接上，开屏落在最后一屏（recent=1 取最后 N 条）。

跑法（开发服务已在 8600）：
    python scripts/test_open_fresh.py
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
# 开发态数据在项目 data/，安装态在 %APPDATA%\DeskPet\data —— 两边都能跑
_DEV_DB = Path(__file__).resolve().parents[1] / "data" / "deskpet.db"
_APPDATA_DB = Path(os.path.expandvars(r"%APPDATA%\DeskPet\data\deskpet.db"))
# DESKPET_TEST_DB=appdata 可以强制测安装版（两边库不是同一个，别指错）
if os.environ.get("DESKPET_TEST_DB") == "appdata":
    DB = _APPDATA_DB
else:
    DB = _DEV_DB if _DEV_DB.exists() else _APPDATA_DB

results: list[tuple[bool, str]] = []


def ck(name: str, ok: bool, detail: str = "") -> None:
    results.append((ok, name))
    print(f"{'✅' if ok else '❌'} {name}" + (f" — {detail}" if detail else ""))


def new_session() -> str:
    r = httpx.post(f"{BASE}/api/session", json={"persona_id": "default"}, timeout=10)
    return r.json()["session_id"]


def add_msg(sid: str, role: str, content: str, when_ms: int) -> None:
    conn = sqlite3.connect(DB)
    with conn:
        n = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE session_id=?", (sid,)).fetchone()[0]
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
            (f"tof-{uuid.uuid4().hex[:12]}", sid, role, content, when_ms, "normal", n),
        )
    conn.close()


def drop(sid: str) -> None:
    conn = sqlite3.connect(DB)
    with conn:
        conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
    conn.close()


# 女生视角：把"当前性别"临时设成 female（用户真实就是这个设置），测完还原
_orig = httpx.get(f"{BASE}/api/settings", timeout=10).json().get("values", {})
_orig_gender = _orig.get("pet.gender")
httpx.post(f"{BASE}/api/settings", json={"patch": {"pet.gender": "female"}}, timeout=10)

YDAY = int((time.time() - 86400) * 1000)
NOW = int(time.time() * 1000)

old_sid = new_session()
add_msg(old_sid, "user", "昨天说的话，不该在开屏第一眼看到", YDAY)
add_msg(old_sid, "assistant", "昨天的回复", YDAY + 1000)

today_sid = new_session()
for i in range(3):
    add_msg(today_sid, "user" if i % 2 == 0 else "assistant", f"今天的第 {i + 1} 句", NOW - (3 - i) * 1000)

try:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)

        # ---------- 1. 女生：首屏不许出现男图 ----------
        ctx = browser.new_context(viewport={"width": 980, "height": 760})
        page = ctx.new_page()
        reqs: list[str] = []
        page.on("request", lambda r: reqs.append(r.url))
        page.add_init_script(
            "localStorage.setItem('deskpet_prefs_cache', JSON.stringify("
            "{'pet.gender':'female','pet.look':'1','app.gender_chosen':true}));"
            "localStorage.setItem('deskpet_session_id', %r);" % today_sid
        )
        # 把设置接口掐掉：这时只有 localStorage 里的缓存可用。
        # 如果头像仍然是女生、且一次都没请求男生图，就证明首帧用的是缓存，不是"等接口回来再改"。
        page.route("**/api/settings*", lambda r: r.abort())
        page.goto(f"{BASE}/index.html", wait_until="domcontentloaded")
        page.wait_for_timeout(2000)

        male_hits = [u for u in reqs if "/icons/avatar-bot" in u and "avatar-bot-f" not in u]
        ck("女生开屏：一次都没请求过男生头像", not male_hits, str(male_hits[:3]))

        top = page.eval_on_selector("#topAvatar img", "e => e.getAttribute('src')")
        ck("顶栏头像是女生图", "avatar-bot-f" in (top or ""), str(top))

        empty_src = page.eval_on_selector("#chatEmpty img", "e => e.getAttribute('src')")
        ck("空态插画走女生版", (empty_src or "").endswith("empty-chat-f.webp"), str(empty_src))
        ck("设置接口不通时，仍然按缓存画成女生（不是先男后女）", not male_hits,
           str(male_hits[:3]))
        ck("空态插画确实加载出来了",
           page.evaluate("() => { const i = document.querySelector('#chatEmpty img'); "
                         "return !!(i && i.naturalWidth > 0 && getComputedStyle(i).visibility !== 'hidden'); }"))

        # ---------- 1b. 壳页面：性别文字 + 立绘 ----------
        pageS = ctx.new_page()
        pageS.route("**/api/settings*", lambda r: r.abort())
        pageS.goto(f"{BASE}/shell.html", wait_until="domcontentloaded")
        pageS.wait_for_timeout(1500)
        ck("壳页面：性别文字是女生（不闪男生）",
           pageS.eval_on_selector("#genderText", "e => e.textContent.trim()") == "女生")
        face = pageS.eval_on_selector("#face", "e => e.getAttribute('src') || ''")
        ck("壳页面：立绘是女生图", "avatar-bot-f" in face, face)

        # ---------- 2. 昨天的会话 → 开新会话 ----------
        page2 = ctx.new_page()
        page2.add_init_script(
            "localStorage.setItem('deskpet_session_id', %r);" % old_sid
        )
        page2.goto(f"{BASE}/index.html", wait_until="domcontentloaded")
        page2.wait_for_timeout(2000)
        sid2 = page2.evaluate("() => localStorage.getItem('deskpet_session_id')")
        ck("昨天聊的会话：开屏另起新的", sid2 != old_sid, f"{sid2} vs {old_sid}")
        cnt2 = page2.evaluate("() => document.querySelectorAll('#messages > *').length")
        ck("新会话首屏是空的（不会顶出昨天的内容）", cnt2 == 0, f"{cnt2} 条")
        ck("空态在", page2.evaluate("() => !document.getElementById('chatEmpty').hidden"))

        # ---------- 3. 今天的会话 → 接着聊 ----------
        page3 = ctx.new_page()
        page3.add_init_script(
            "localStorage.setItem('deskpet_session_id', %r);" % today_sid
        )
        page3.goto(f"{BASE}/index.html", wait_until="domcontentloaded")
        page3.wait_for_timeout(2000)
        sid3 = page3.evaluate("() => localStorage.getItem('deskpet_session_id')")
        ck("今天聊过的会话：不新建", sid3 == today_sid, str(sid3))
        cnt3 = page3.evaluate("() => document.querySelectorAll('#messages > *').length")
        ck("今天的消息都渲染出来", cnt3 >= 3, f"{cnt3} 条")
        at_bottom = page3.evaluate(
            "() => { const m = document.getElementById('messages'); "
            "return m.scrollHeight - m.scrollTop - m.clientHeight < 40; }")
        ck("开屏停在最后一屏（不是顶部）", at_bottom)

        browser.close()

    # ---------- 4. recent=1 取的是最后 N 条 ----------
    r = httpx.get(f"{BASE}/api/session/{today_sid}/messages?after_seq=0&limit=2&recent=1", timeout=10)
    msgs = r.json().get("messages", [])
    ck("recent=1 返回最后 2 条", len(msgs) == 2 and msgs[-1]["content"].endswith("3 句"),
       str([m["content"] for m in msgs]))

    r2 = httpx.get(f"{BASE}/api/session/{old_sid}/brief", timeout=10)
    b = r2.json()
    ck("brief 能报出条数和时间", b.get("messages") == 2 and b.get("last_at") == YDAY + 1000, str(b))
finally:
    if _orig_gender:
        httpx.post(f"{BASE}/api/settings", json={"patch": {"pet.gender": _orig_gender}}, timeout=10)
    for sid in (old_sid, today_sid):
        try:
            drop(sid)
        except Exception as e:  # noqa: BLE001
            print("清理失败", sid, e)

bad = [n for ok, n in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} 通过" + ("" if not bad else "；失败：" + " / ".join(bad)))
raise SystemExit(1 if bad else 0)
