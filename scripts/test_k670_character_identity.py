# -*- coding: utf-8 -*-
"""K670 验收：多角色各自一套头像/背景 + 切换角色全站（含独立窗口）整套更换。

用户补充口径：
1) 没上传 → 按当前角色性别取系统默认（男默认男、女默认女），切换性别默认跟着换；
2) 上传头像/背景后立即生效；
3) 每个角色都能上传自己的头像和背景（两套界面，互不串）；
4) 切换当前角色 = 整个全局更换（聊天/朋友圈/设置/养成/迷你窗等全部换成该角色的）。

覆盖：
- 后端：角色级设置隔离（user_avatar / bot_avatar / pet.gender / background.* 写各自库）、
  新角色不继承旧角色上传、跨角色共用同一张素材时清理不误删、删除素材清空所有角色引用；
- 浏览器（Edge + 临时 uvicorn）：默认角色（男、上传 U1/B1、上传背景 PNG1）与第二角色
  （女 look2、上传 U2/B2、上传背景 PNG2）两套界面；在壳里点「切换」后，壳/聊天/朋友圈/
  迷你窗全部换成第二角色；再点切回默认，独立窗口也自动跟着换回；0 JS 报错、截图对比。
"""
from __future__ import annotations

import base64
import io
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
import uuid
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
REAL = Path(os.environ["APPDATA"]) / "DeskPet" / "data"
TMP = Path(tempfile.mkdtemp(prefix="dp-k670t-"))
WORK = TMP / "work"
DATA = WORK / "data"
WEB = WORK / "web"

SYS_USER = "/icons/avatar-user.png"
SYS_M = "/icons/avatar-bot.png"
SYS_F2 = "/icons/avatar-bot-f-2.png"
BG_M = "/img/empty-chat.png"
BG_F = "/img/empty-chat-f.webp"

RESULTS: list[dict] = []
_BASE = ""


def norm(src) -> str:
    s = "" if src is None else str(src)
    if _BASE and s.startswith(_BASE):
        s = s[len(_BASE):]
    return re.sub(r"\?t=\d+$", "", s)


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:260]})


def make_avatar(color: tuple[int, int, int], label: str) -> str:
    im = Image.new("RGB", (256, 256), color)
    d = ImageDraw.Draw(im)
    d.ellipse((36, 36, 220, 220), fill=(255, 255, 255))
    d.text((112, 118), label, fill=color)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def make_png(color: tuple[int, int, int]) -> bytes:
    im = Image.new("RGB", (640, 360), color)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def copy_real(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL / "deskpet.db", dst / "deskpet.db")
    for name in ("petpack_active.json", "backgrounds_index.json"):
        if (REAL / name).exists():
            shutil.copy2(REAL / name, dst / name)
    (dst / "backgrounds").mkdir(exist_ok=True)
    if (REAL / "backgrounds").exists():
        for f in (REAL / "backgrounds").glob("*"):
            if f.is_file():
                shutil.copy2(f, dst / "backgrounds" / f.name)
    ap = REAL / "petpacks" / "pack_0f891642"
    if ap.exists():
        shutil.copytree(ap, dst / "petpacks" / "pack_0f891642")
    if (REAL / "petpacks" / "active.json").exists():
        shutil.copy2(REAL / "petpacks" / "active.json", dst / "petpacks" / "active.json")
    (dst / "characters").mkdir(exist_ok=True)
    for f in (REAL / "characters").glob("*"):
        if f.is_file() and f.name != "registry.json":
            shutil.copy2(f, dst / "characters" / f.name)


def set_setting(db: Path, key: str, value) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()
    conn.close()


def get_setting(db: Path, key: str):
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return None if row is None else row[0]
    finally:
        conn.close()


def seed_chat_and_moments(db: Path, sid: str, user_text: str, bot_text: str, moment_text: str) -> None:
    conn = sqlite3.connect(str(db))
    now = int(time.time() * 1000)
    conn.execute(
        "INSERT OR REPLACE INTO sessions(id,created_at,last_active_at,persona_id,relationship_stage,status) "
        "VALUES(?,?,?,?,?,?)", (sid, now, now, "default", "stranger", "active"))
    rows = [
        (uuid.uuid4().hex, sid, 1, "user", user_text, "text", "text", str(now), "normal", "user"),
        (uuid.uuid4().hex, sid, 2, "assistant", bot_text, "text", "text", str(now + 1500), "normal", "self"),
    ]
    conn.executemany(
        "INSERT INTO messages(id,session_id,seq,role,content,content_type,input_mode,time,status,origin) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
    conn.execute(
        "INSERT INTO moments(content,sticker,mood,source_type,source_ref,time_slot,created_at) "
        "VALUES(?,?,?,?,?,?,?)", (moment_text, None, "calm", "manual", None, "manual", now))
    conn.commit()
    conn.close()
    set_setting(db, "chat.main_session", sid)


def start_server(data_dir: Path) -> tuple[subprocess.Popen, str]:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K670_DATA_DIR"] = str(data_dir)
    env["K670_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K670_DATA_DIR"])
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K670_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(160):
        if proc.poll() is not None:
            raise RuntimeError("server died")
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                if r.status == 200:
                    return proc, base
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("server timeout")


def http_json(url: str, obj=None, method: str | None = None):
    data = None
    headers = {}
    if obj is not None:
        data = json.dumps(obj).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method or ("POST" if obj is not None else "GET"))
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def http_upload(url: str, png_bytes: bytes, slot: str):
    boundary = "----k670" + uuid.uuid4().hex
    parts = [
        ("--" + boundary + "\r\n").encode(),
        b'Content-Disposition: form-data; name="slot"\r\n\r\n' + slot.encode() + b"\r\n",
        ("--" + boundary + "\r\n").encode(),
        b'Content-Disposition: form-data; name="file"; filename="bg_test.png"\r\nContent-Type: image/png\r\n\r\n',
        png_bytes + b"\r\n",
        ("--" + boundary + "--\r\n").encode(),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + boundary}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


SHELL_AUDIT = """(() => {
  const q = sel => { const e = document.querySelector(sel); return e ? (e.tagName === 'IMG' ? (e.currentSrc || e.src) : e.textContent.trim()) : null; };
  return {
    chipImg: q('#charBtnAv img'),
    face: q('#face'),
    petCharId: window.PET ? PET.charId : null,
    petName: window.PET ? PET.name : null,
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    petGender: window.PET ? PET.gender : null,
  };
})()"""

FRAME_AUDIT = """(() => {
  const pseudo = getComputedStyle(document.documentElement, '::before').backgroundImage || '';
  const avs = Array.from(document.querySelectorAll('.msg .avatar img')).map(i => ({src: i.currentSrc || i.src, msg: (i.closest('.msg') || {}).className || ''}));
  return {
    avs, pseudo,
    bgSource: document.documentElement.getAttribute('data-dp-bg-source'),
    bgUrl: document.documentElement.getAttribute('data-dp-bg-url'),
    petCharId: window.PET ? PET.charId : null,
    petName: window.PET ? PET.name : null,
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    petUserUrl: (window.PET && PET.userAvatarUrl) ? PET.userAvatarUrl() : null,
  };
})()"""

MOMENTS_AUDIT = """(() => {
  const pseudo = getComputedStyle(document.documentElement, '::before').backgroundImage || '';
  const ava = Array.from(document.querySelectorAll('.ava')).slice(0, 2).map(e => getComputedStyle(e).backgroundImage || e.style.backgroundImage || '');
  return {
    pseudo, ava,
    bgSource: document.documentElement.getAttribute('data-dp-bg-source'),
    bgUrl: document.documentElement.getAttribute('data-dp-bg-url'),
    petCharId: window.PET ? PET.charId : null,
    petName: window.PET ? PET.name : null,
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    title: document.title,
    avaCount: document.querySelectorAll('.ava').length,
  };
})()"""

MINI_AUDIT = """(() => {
  const img = document.getElementById('pet');
  const vid = document.getElementById('petVid') || document.querySelector('video');
  return {
    imgSrc: img ? (img.getAttribute('src') || '') : '',
    imgOff: img ? img.classList.contains('off') : null,
    vidSrc: vid ? (vid.currentSrc || vid.src) : null,
    vidOn: vid ? vid.classList.contains('on') : null,
  };
})()"""


def main() -> int:
    copy_real(DATA)
    shutil.copytree(ROOT / "web", WEB)
    db_default = DATA / "deskpet.db"
    U1 = make_avatar((196, 96, 60), "甲")
    B1 = make_avatar((36, 132, 128), "宠")
    U2 = make_avatar((60, 90, 200), "乙")
    B2 = make_avatar((200, 150, 30), "花")
    assert len({U1, B1, U2, B2}) == 4
    PNG1 = make_png((210, 120, 80))
    PNG2 = make_png((60, 130, 190))
    PNG_S = make_png((120, 180, 90))
    PNG_M = make_png((160, 90, 180))

    # 默认角色（男、上传 U1/B1、无背景）
    for k, v in [("user_avatar", U1), ("bot_avatar", B1), ("user_nickname", "主人"),
                 ("bot_nickname", "小明"), ("pet.gender", "male"), ("pet.look", "1"),
                 ("background.chat", ""), ("background.moments", "")]:
        set_setting(db_default, k, v)

    global _BASE
    proc, base = start_server(DATA)
    _BASE = base
    out: dict = {"phases": {}, "errors": []}
    try:
        # ---------- 后端 1：默认角色 ----------
        i0 = http_json(base + "/api/identity")
        c0 = i0.get("character") or {}
        check("default identity.character.id == default", c0.get("id") == "default", json.dumps(c0, ensure_ascii=False))
        check("default identity user/pet == U1/B1", i0["user"]["display_avatar"] == U1 and i0["pet"]["display_avatar"] == B1)
        check("default identity bg = male default",
              i0["background"]["default_url"] == BG_M and i0["background"]["sources"]["background.chat"] == "default",
              json.dumps(i0["background"].get("sources"), ensure_ascii=False))

        # ---------- 后端 2：新角色独立一套（不继承旧上传/背景） ----------
        c2 = http_json(base + "/api/characters", {"name": "阿花", "activate": False, "petpack_id": "system"})
        c2id = (c2.get("character") or {}).get("id")
        check("second character created", bool(c2id), str(c2id))
        db_c2 = DATA / "characters" / c2id / "deskpet.db"
        http_json(base + f"/api/characters/{c2id}/activate", {})
        i2a = http_json(base + "/api/identity")
        check("switch c2 -> identity.character.id == c2", (i2a.get("character") or {}).get("id") == c2id, str((i2a.get("character") or {}).get("id")))
        check("new role does NOT inherit old user/bot uploads",
              i2a["user"]["avatar"] == "" and i2a["pet"]["avatar"] == "" and i2a["user"]["display_avatar"] == SYS_USER and i2a["pet"]["display_avatar"] == SYS_M,
              f"user={i2a['user']['source']} pet={i2a['pet']['source']}")
        check("new role does NOT inherit old uploaded background",
              i2a["background"]["sources"]["background.chat"] == "default" and i2a["background"]["default_url"] == BG_M,
              json.dumps(i2a["background"].get("sources"), ensure_ascii=False))

        # 给第二角色上传自己的头像/背景 + 改女 look2
        http_json(base + "/api/settings/profile", {"avatar": U2, "bot_avatar": B2, "nickname": "阿花的人", "bot_nickname": "阿花"})
        http_json(base + "/api/settings", {"patch": {"pet.gender": "female", "pet.look": "2"}})
        up2 = http_upload(base + "/api/backgrounds/upload", PNG2, "chat")
        bg2_id = (up2.get("background") or {}).get("id")
        bg2_url = (up2.get("background") or {}).get("url")
        i2 = http_json(base + "/api/identity")
        check("c2 identity user U2 / pet B2 / nickname 阿花",
              i2["user"]["display_avatar"] == U2 and i2["pet"]["display_avatar"] == B2 and i2["pet"]["nickname"] == "阿花")
        check("c2 identity gender female & custom bg effective chat+moments",
              i2["pet"]["gender"] == "female" and i2["background"]["effective"]["background.chat"] == bg2_url
              and i2["background"]["effective"]["background.moments"] == bg2_url,
              json.dumps({"g": i2["pet"]["gender"], "src": i2["background"].get("sources")}, ensure_ascii=False))
        check("c2 DB stores its own user_avatar/bot_avatar/background.chat",
              get_setting(db_c2, "user_avatar") == U2 and get_setting(db_c2, "bot_avatar") == B2
              and get_setting(db_c2, "background.chat") == bg2_id)
        check("default DB untouched by c2 writes",
              get_setting(db_default, "user_avatar") == U1 and get_setting(db_default, "bot_avatar") == B1
              and (get_setting(db_default, "background.chat") or "") == "")

        # 切回默认：默认仍是自己的一套
        http_json(base + "/api/characters/default/activate", {})
        i1 = http_json(base + "/api/identity")
        check("switch back default -> default keeps U1/B1/male default bg",
              (i1.get("character") or {}).get("id") == "default" and i1["user"]["display_avatar"] == U1
              and i1["pet"]["display_avatar"] == B1 and i1["background"]["default_url"] == BG_M
              and i1["background"]["sources"]["background.chat"] == "default",
              json.dumps({"id": (i1.get("character") or {}).get("id"), "src": i1["background"].get("sources")}, ensure_ascii=False))

        # 再切 c2：c2 仍是自己上传的那套
        http_json(base + f"/api/characters/{c2id}/activate", {})
        i2b = http_json(base + "/api/identity")
        check("switch c2 again -> c2 keeps U2/B2/female uploaded bg",
              i2b["user"]["display_avatar"] == U2 and i2b["pet"]["display_avatar"] == B2
              and i2b["background"]["effective"]["background.chat"] == bg2_url)

        # ---------- 后端 3：无上传时按性别默认 & 改性别默认立刻换 ----------
        http_json(base + "/api/settings/profile", {"avatar": "", "bot_avatar": "", "nickname": "", "bot_nickname": "阿花"})
        http_json(base + f"/api/backgrounds/{bg2_id}", method="DELETE")
        http_json(base + "/api/settings", {"patch": {"pet.gender": "female", "pet.look": "2"}})
        i2f = http_json(base + "/api/identity")
        check("c2 no upload female look2 -> system female look2 avatar + female default bg",
              i2f["user"]["display_avatar"] == SYS_USER and i2f["pet"]["display_avatar"] == SYS_F2
              and i2f["background"]["default_url"] == BG_F and i2f["background"]["effective"]["background.chat"] == BG_F,
              json.dumps({"user": i2f["user"]["display_avatar"], "pet": i2f["pet"]["display_avatar"], "bg": i2f["background"]["default_url"]}, ensure_ascii=False))
        http_json(base + "/api/settings", {"patch": {"pet.gender": "male", "pet.look": "1"}})
        i2m = http_json(base + "/api/identity")
        check("c2 change gender to male -> default avatar/bg immediately male",
              i2m["pet"]["display_avatar"] == SYS_M and i2m["background"]["default_url"] == BG_M
              and i2m["background"]["effective"]["background.chat"] == BG_M)

        # 上传后立刻生效
        http_json(base + "/api/settings/profile", {"avatar": U2, "bot_avatar": B2, "nickname": "阿花的人", "bot_nickname": "阿花"})
        up_tmp = http_upload(base + "/api/backgrounds/upload", PNG2, "chat")
        check("c2 upload avatar/bg takes effect immediately",
              http_json(base + "/api/identity")["pet"]["display_avatar"] == B2
              and http_json(base + "/api/identity")["background"]["sources"]["background.chat"] == "upload")

        # ---------- 后端 4：素材库共享但引用隔离；删除/清理不误伤另一角色 ----------
        http_json(base + "/api/characters/default/activate", {})
        up_s = http_upload(base + "/api/backgrounds/upload", PNG_S, "chat")
        sid = (up_s.get("background") or {}).get("id")
        http_json(base + f"/api/characters/{c2id}/activate", {})
        http_json(base + f"/api/backgrounds/{up_tmp['background']['id']}", method="DELETE")
        up_s2 = http_upload(base + "/api/backgrounds/upload", PNG_S, "chat")
        check("same image uploaded by c2 dedups to same asset id", up_s2.get("duplicate") is True and (up_s2.get("background") or {}).get("id") == sid)
        http_json(base + "/api/characters/default/activate", {})
        up_m = http_upload(base + "/api/backgrounds/upload", PNG_M, "chat")
        mid = (up_m.get("background") or {}).get("id")
        sid_file = next((DATA / "backgrounds").glob(f"{sid}.*"), None)
        check("replacing default bg does NOT delete asset still used by c2",
              sid_file is not None and sid_file.exists(), str(sid_file))
        check("c2 still references shared asset after default switched away",
              get_setting(db_c2, "background.chat") == sid and (get_setting(db_default, "background.chat") == mid))
        dl_shared = http_json(base + f"/api/backgrounds/{sid}", method="DELETE")
        check("deleting shared asset clears refs in both roles & removes file",
              (get_setting(db_c2, "background.chat") or "") == "" and sid_file and not sid_file.exists()
              and dl_shared.get("ok") is True,
              f"c2={get_setting(db_c2, 'background.chat')!r} file={sid_file.exists() if sid_file else None}")

        # ---------- 准备浏览器最终两套界面 ----------
        # 默认角色：男 look1、U1/B1、上传背景 PNG1
        http_json(base + "/api/characters/default/activate", {})
        http_json(base + "/api/settings/profile", {"avatar": U1, "bot_avatar": B1, "nickname": "主人", "bot_nickname": "小明"})
        http_json(base + "/api/settings", {"patch": {"pet.gender": "male", "pet.look": "1"}})
        if mid:
            http_json(base + f"/api/backgrounds/{mid}", method="DELETE")
        up_d = http_upload(base + "/api/backgrounds/upload", PNG1, "chat")
        d_bg_id = (up_d.get("background") or {}).get("id")
        d_bg_url = (up_d.get("background") or {}).get("url")
        seed_chat_and_moments(db_default, "k670d", "在吗？今天总算忙完了。", "在的，先喝口水歇会儿，慢慢说。", "今天把房间收拾了一遍，舒服。")

        # 第二角色：女 look2、U2/B2、上传背景 PNG2
        http_json(base + f"/api/characters/{c2id}/activate", {})
        http_json(base + "/api/settings/profile", {"avatar": U2, "bot_avatar": B2, "nickname": "阿花的人", "bot_nickname": "阿花"})
        http_json(base + "/api/settings", {"patch": {"pet.gender": "female", "pet.look": "2"}})
        up_c = http_upload(base + "/api/backgrounds/upload", PNG2, "chat")
        c_bg_id = (up_c.get("background") or {}).get("id")
        c_bg_url = (up_c.get("background") or {}).get("url")
        seed_chat_and_moments(db_c2, "k670c2", "阿花，新房间还习惯吗？", "习惯呀，窗外能看到树。", "今天搬进新房间啦，换了张喜欢的背景。")
        # 浏览器从默认角色开始
        http_json(base + "/api/characters/default/activate", {})
        ident_final_d = http_json(base + "/api/identity")
        check("final default setup: U1/B1 + own uploaded bg PNG1",
              ident_final_d["pet"]["display_avatar"] == B1 and ident_final_d["background"]["effective"]["background.chat"] == d_bg_url)
        out["phases"]["final_setup"] = {"c2id": c2id, "d_bg": d_bg_url, "c_bg": c_bg_url, "d_bg_id": d_bg_id, "c_bg_id": c_bg_id}

        # ---------- 浏览器：同一 context 多窗口（壳 + 朋友圈独立页 + 迷你窗） ----------
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            ctx = browser.new_context(viewport={"width": 1440, "height": 860})
            page = ctx.new_page()
            errs: list[str] = []
            page.on("pageerror", lambda e: errs.append("shell:" + str(e)))

            def dismiss(pg):
                pg.wait_for_timeout(1700)
                try:
                    pg.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                except Exception:
                    pass
                pg.wait_for_timeout(200)
                try:
                    sk = pg.frame_locator("#frame").locator(".ob-skip")
                    if sk.count():
                        sk.first.click(timeout=1500)
                except Exception:
                    pass
                pg.wait_for_timeout(450)

            def shell_audit(pg, tag):
                pg.wait_for_timeout(900)
                res = {"shell": pg.evaluate(SHELL_AUDIT)}
                try:
                    res["frame"] = pg.frame_locator("#frame").locator("body").evaluate(FRAME_AUDIT)
                except Exception as exc:
                    res["frame_err"] = str(exc)[:120]
                pg.screenshot(path=str(OUT / f"k670_{tag}_shell.png"))
                return res

            page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
            dismiss(page)

            # 独立窗口 1：朋友圈
            pm = ctx.new_page()
            pm.on("pageerror", lambda e: errs.append("moments:" + str(e)))
            pm.goto(base + "/moments.html", wait_until="domcontentloaded")
            pm.wait_for_timeout(1500)

            # 独立窗口 2：迷你窗
            pn = ctx.new_page()
            pn.on("pageerror", lambda e: errs.append("mini:" + str(e)))
            pn.goto(base + "/mini.html", wait_until="domcontentloaded")
            pn.wait_for_timeout(1900)

            # 切角色前：默认角色（小明 / B1 / U1 / 男 / 上传背景 PNG1）
            d_shell = shell_audit(page, "role1")
            d_mom = pm.evaluate(MOMENTS_AUDIT)
            pm.screenshot(path=str(OUT / "k670_role1_moments.png"))
            d_mini = pn.evaluate(MINI_AUDIT)
            out["phases"]["role1"] = {"shell": d_shell, "moments": d_mom, "mini": d_mini}
            sh, fr = d_shell.get("shell", {}), d_shell.get("frame", {})
            check("role1 shell chip == B1 & PET char default & name 小明",
                  sh.get("chipImg") == B1 and sh.get("petCharId") == "default" and sh.get("petName") == "小明",
                  json.dumps({k: (str(v)[:40] if k == 'chipImg' else v) for k, v in sh.items()}, ensure_ascii=False))
            check("role1 chat bg == uploaded PNG1 (upload) & PET default",
                  fr.get("bgSource") == "upload" and fr.get("bgUrl") == d_bg_url and fr.get("petCharId") == "default",
                  f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            davs = fr.get("avs") or []
            check("role1 chat bubbles user==U1 and pet==B1",
                  any("user" in str(a.get("msg")) and norm(a.get("src")) == U1 for a in davs)
                  and any("user" not in str(a.get("msg")) and norm(a.get("src")) == B1 for a in davs),
                  json.dumps([(a.get("msg", "")[:24], norm(a.get("src"))[:30]) for a in davs], ensure_ascii=False))
            check("role1 moments bg PNG1 / title 小明 / ava B1",
                  d_mom.get("bgSource") == "shared_upload" and d_mom.get("bgUrl") == d_bg_url and "小明" in str(d_mom.get("title"))
                  and bool(d_mom.get("ava")) and all(B1[:100] in str(x) for x in d_mom.get("ava") or []),
                  f"bg={d_mom.get('bgSource')} title={d_mom.get('title')} ava={len(d_mom.get('ava') or [])}")
            check("role1 mini has role-window pack/animation or B1 identity",
                  bool(d_mini.get("vidOn")) or norm(d_mini.get("imgSrc")) == B1, json.dumps(d_mini, ensure_ascii=False)[:180])

            # 在壳里真实点击「切换」→ 第二角色阿花（女 look2 / U2 / B2 / 上传背景 PNG2）
            page.locator("#charBtn").click(timeout=4000)
            page.wait_for_selector("#charMask:not([hidden])", timeout=5000)
            page.wait_for_timeout(500)
            page.locator(f'button[data-act="switch"][data-id="{c2id}"]').first.click(timeout=4000)
            page.wait_for_timeout(2600)  # 壳 180ms 后 reload + 取新身份
            try:
                dismiss(page)
            except Exception:
                pass
            # 等独立窗口收到广播后自动重载到新角色
            for _ in range(16):
                try:
                    if "阿花" in pm.title() and (pn.evaluate("(window.__miniState && window.__miniState().imgSrc) || ''").startswith("data:image")):
                        break
                except Exception:
                    pass
                pm.wait_for_timeout(300)
            page.wait_for_timeout(900)

            c_shell = shell_audit(page, "role2")
            c_mom = pm.evaluate(MOMENTS_AUDIT)
            pm.screenshot(path=str(OUT / "k670_role2_moments.png"))
            c_mini = pn.evaluate(MINI_AUDIT)
            pn.screenshot(path=str(OUT / "k670_role2_mini.png"))
            out["phases"]["role2"] = {"shell": c_shell, "moments": c_mom, "mini": c_mini}
            sh, fr = c_shell.get("shell", {}), c_shell.get("frame", {})
            check("switch UI -> role2 shell chip == B2 & PET char c2 & name 阿花",
                  sh.get("chipImg") == B2 and sh.get("petCharId") == c2id and sh.get("petName") == "阿花",
                  json.dumps({"chip": str(sh.get('chipImg'))[:30], "char": sh.get("petCharId"), "name": sh.get("petName")}, ensure_ascii=False))
            check("switch UI -> role2 shell #face shows B2 (no pack -> uploaded avatar)", norm(sh.get("face")) == B2, str(sh.get("face"))[:60])
            check("switch UI -> role2 chat bg == uploaded PNG2 (upload) & PET c2",
                  fr.get("bgSource") == "upload" and fr.get("bgUrl") == c_bg_url and fr.get("petCharId") == c2id,
                  f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            cavs = fr.get("avs") or []
            check("switch UI -> role2 chat bubbles user==U2 and pet==B2",
                  any("user" in str(a.get("msg")) and norm(a.get("src")) == U2 for a in cavs)
                  and any("user" not in str(a.get("msg")) and norm(a.get("src")) == B2 for a in cavs),
                  json.dumps([(a.get("msg", "")[:24], norm(a.get("src"))[:30]) for a in cavs], ensure_ascii=False))
            check("switch UI -> standalone moments auto-switched: bg PNG2 / title 阿花 / ava B2 / PET c2",
                  c_mom.get("bgSource") == "shared_upload" and c_mom.get("bgUrl") == c_bg_url and "阿花" in str(c_mom.get("title"))
                  and bool(c_mom.get("ava")) and all(B2[:100] in str(x) for x in c_mom.get("ava") or [])
                  and c_mom.get("petCharId") == c2id,
                  f"bg={c_mom.get('bgSource')} {c_mom.get('bgUrl')} title={c_mom.get('title')} char={c_mom.get('petCharId')} ava={len(c_mom.get('ava') or [])}")
            check("switch UI -> standalone mini auto-reloaded to B2 avatar",
                  norm(c_mini.get("imgSrc")) == B2 and c_mini.get("vidOn") is not True,
                  json.dumps(c_mini, ensure_ascii=False)[:200])

            # 再切回默认角色：所有窗口整套换回
            page.locator("#charBtn").click(timeout=4000)
            page.wait_for_selector("#charMask:not([hidden])", timeout=5000)
            page.wait_for_timeout(450)
            page.locator('button[data-act="switch"][data-id="default"]').first.click(timeout=4000)
            page.wait_for_timeout(2600)
            try:
                dismiss(page)
            except Exception:
                pass
            for _ in range(16):
                try:
                    if "小明" in pm.title():
                        break
                except Exception:
                    pass
                pm.wait_for_timeout(300)
            page.wait_for_timeout(800)
            b_shell = shell_audit(page, "back1")
            b_mom = pm.evaluate(MOMENTS_AUDIT)
            b_mini = pn.evaluate(MINI_AUDIT)
            out["phases"]["back_default"] = {"shell": b_shell, "moments": b_mom, "mini": b_mini}
            sh, fr = b_shell.get("shell", {}), b_shell.get("frame", {})
            check("switch back default -> shell chip B1 & PET default & name 小明",
                  sh.get("chipImg") == B1 and sh.get("petCharId") == "default" and sh.get("petName") == "小明",
                  json.dumps({"chip": str(sh.get('chipImg'))[:24], "char": sh.get("petCharId"), "name": sh.get("petName")}, ensure_ascii=False))
            check("switch back default -> chat bg PNG1 again",
                  fr.get("bgSource") == "upload" and fr.get("bgUrl") == d_bg_url and fr.get("petCharId") == "default",
                  f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            check("switch back default -> standalone moments back to 小明/PNG1/B1",
                  "小明" in str(b_mom.get("title")) and b_mom.get("bgUrl") == d_bg_url
                  and bool(b_mom.get("ava")) and all(B1[:100] in str(x) for x in b_mom.get("ava") or []),
                  f"title={b_mom.get('title')} bg={b_mom.get('bgUrl')}")
            check("switch back default -> mini back to default role window (pack or B1)",
                  bool(b_mini.get("vidOn")) or norm(b_mini.get("imgSrc")) == B1, json.dumps(b_mini, ensure_ascii=False)[:180])

            out["errors"] = errs[:10]
            check("no page JS errors across shell/moments/mini", not errs, "; ".join(errs[:3]))
            ctx.close()
            browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    summary = {"passed": passed, "failed": len(failed), "total": len(RESULTS), "checks": RESULTS, "errors": out.get("errors", [])}
    (OUT / "k670_test_result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), "utf-8")
    (OUT / "k670_after.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"K670: {passed}/{len(RESULTS)} passed, {len(failed)} failed")
    for r in failed:
        print("FAIL:", r["name"], "|", r["detail"])
    return 0 if not failed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)