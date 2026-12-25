# -*- coding: utf-8 -*-
"""K669 验收：全站头像统一 + 男女内置背景统一 + 自上传优先。

- 后端：/api/identity、/api/backgrounds、/api/characters、/api/groups、/api/social 字段
- 浏览器（Edge 无头）：改前基线 k669_before.json 对照改后全站逐项核对
  1) 上传头像 U/B + 女生 look2：所有普通头像位 = 上传图；桌宠角色窗 = 角色形象包动画（#face 兜底 = 上传 B）
  2) 换头像 U2/B2 + 上传背景：全站跟着换；聊天/朋友圈都用上传背景
  3) 清空上传 + 男生：全站回系统男头像 + 男背景 /img/empty-chat.png
  4) 女生 look2（无上传）：全站回系统女 look2 头像 + 女背景 /img/empty-chat-f.webp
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k669t-"))
WORK = TMP / "work"
DATA = WORK / "data"
WEB = WORK / "web"

U_HINT = "data:image/jpeg;base64,"
U_GENDER_FEMALE_BG = "/img/empty-chat-f.webp"
U_GENDER_MALE_BG = "/img/empty-chat.png"
U_SYS_M = "/icons/avatar-bot.png"
U_SYS_F2 = "/icons/avatar-bot-f-2.png"
U_SYS_USER = "/icons/avatar-user.png"

RESULTS: list[dict] = []
_BASE = ""


def norm(src) -> str:
    s = "" if src is None else str(src)
    if _BASE and s.startswith(_BASE):
        s = s[len(_BASE):]
    s = re.sub(r"\?t=\d+$", "", s)
    return s


def is_avatar_img(src) -> bool:
    s = norm(src)
    return s.startswith("data:image/") or "/icons/avatar-" in s


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:240]})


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
    ap = REAL / "petpacks" / "pack_0f891642"
    if ap.exists():
        shutil.copytree(ap, dst / "petpacks" / "pack_0f891642")
    if (REAL / "petpacks" / "active.json").exists():
        shutil.copy2(REAL / "petpacks" / "active.json", dst / "petpacks" / "active.json")
    (dst / "characters").mkdir(exist_ok=True)
    for f in (REAL / "characters").glob("*"):
        if f.is_file():
            shutil.copy2(f, dst / "characters" / f.name)


def set_setting(db: Path, key: str, value) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()
    conn.close()


def start_server(data_dir: Path, web_dir: Path) -> tuple[subprocess.Popen, str]:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K669_DATA_DIR"] = str(data_dir)
    env["K669_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K669_DATA_DIR"])
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K669_PORT"]), log_level="warning")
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
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def http_upload(url: str, png_bytes: bytes, slot: str):
    boundary = "----k669" + uuid.uuid4().hex
    parts = []
    parts.append(("--" + boundary + "\r\n").encode())
    parts.append(b'Content-Disposition: form-data; name="slot"\r\n\r\n' + slot.encode() + b"\r\n")
    parts.append(("--" + boundary + "\r\n").encode())
    parts.append(b'Content-Disposition: form-data; name="file"; filename="bg_test.png"\r\nContent-Type: image/png\r\n\r\n')
    parts.append(png_bytes + b"\r\n")
    parts.append(("--" + boundary + "--\r\n").encode())
    body = b"".join(parts)
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + boundary}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


SHELL_AUDIT = """(() => {
  const s = x => x || '';
  const q = sel => { const e = document.querySelector(sel); return e ? (e.tagName === 'IMG' ? (e.currentSrc || e.src) : e.textContent.trim()) : null; };
  const faceboxImgs = Array.from(document.querySelectorAll('#facebox img')).map(i => i.currentSrc || i.src);
  const vids = Array.from(document.querySelectorAll('#facebox video')).map(v => ({src: v.currentSrc || v.src, cls: v.className, w: Math.round(v.getBoundingClientRect().width)}));
  return {
    chipImg: q('#charBtnAv img'), chipText: q('#charBtnAv'),
    face: q('#face'), faceboxImgs, vids,
    petAvatarLen: (window.PET && PET.avatar || '').length,
    petUserLen: (window.PET && PET.userAvatar || '').length,
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    petData: !!(window.PET && PET.data),
    petGender: window.PET ? PET.gender : null,
    petName: window.PET ? PET.name : null,
  };
})()"""

FRAME_AUDIT = """(() => {
  const pseudo = getComputedStyle(document.documentElement, '::before').backgroundImage || '';
  const avs = Array.from(document.querySelectorAll('.avatar img')).map(i => ({src: i.currentSrc || i.src, msg: (i.closest('.msg') || {}).className || ''}));
  const empty = document.querySelector('#chatEmpty img');
  return {
    avs, pseudo,
    bgSource: document.documentElement.getAttribute('data-dp-bg-source'),
    bgUrl: document.documentElement.getAttribute('data-dp-bg-url'),
    chatEmptyImgDisplay: empty ? getComputedStyle(empty).display : 'no-el',
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    petUserUrl: (window.PET && PET.userAvatarUrl) ? PET.userAvatarUrl() : null,
    bodyBgImg: getComputedStyle(document.body).backgroundImage,
    htmlBgImg: getComputedStyle(document.documentElement).backgroundImage,
    title: document.title,
  };
})()"""

GROUP_AUDIT = """(() => {
  const srcs = sel => Array.from(document.querySelectorAll(sel)).map(i => i.currentSrc || i.src);
  const avs = Array.from(document.querySelectorAll('.msg .av')).map(e => { const i = e.querySelector('img'); return {src: i ? (i.currentSrc || i.src) : '', msg: (e.closest('.msg') || {}).className || '', text: (e.textContent || '').trim()}; });
  return {chips: srcs('.chip .mini-av img'), actors: srcs('.actor .face img'), avs};
})()"""

SOCIAL_AUDIT = """(() => {
  const srcs = sel => Array.from(document.querySelectorAll(sel)).slice(0, 4).map(i => i.currentSrc || i.src);
  const textAvs = Array.from(document.querySelectorAll('.av')).filter(e => !e.querySelector('img')).map(e => (e.textContent || '').trim());
  return {cards: srcs('.charcard .chead .av img'), moments: srcs('.moment .mhead .av img'), textAvs: textAvs.slice(0, 8)};
})()"""

MOMENTS_AUDIT = """(() => {
  const pseudo = getComputedStyle(document.documentElement, '::before').backgroundImage || '';
  const ava = Array.from(document.querySelectorAll('.ava')).slice(0, 2).map(e => getComputedStyle(e).backgroundImage || e.style.backgroundImage || '');
  return {
    pseudo, ava,
    bgSource: document.documentElement.getAttribute('data-dp-bg-source'),
    bgUrl: document.documentElement.getAttribute('data-dp-bg-url'),
    bodyBgImg: getComputedStyle(document.body).backgroundImage,
    petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null,
    title: document.title,
    avaCount: document.querySelectorAll('.ava').length,
  };
})()"""

CARE_AUDIT = """(() => {
  const im = document.getElementById('petImg');
  return {petImg: im ? (im.currentSrc || im.src) : null, petAvatarUrl: (window.PET && PET.avatarUrl) ? PET.avatarUrl() : null};
})()"""

MINI_AUDIT = """(() => {
  const img = document.getElementById('pet');
  const vid = document.getElementById('petVid') || document.querySelector('video');
  const menuAv = document.querySelector('.menu-avatar img, #miniCard img');
  return {
    pet: img ? (img.currentSrc || img.src) : null,
    petOff: img ? img.classList.contains('off') : null,
    vidSrc: vid ? (vid.currentSrc || vid.src) : null,
    vidOn: vid ? vid.classList.contains('on') : null,
  };
})()"""


def main() -> int:
    copy_real(DATA)
    shutil.copytree(ROOT / "web", WEB)
    db = DATA / "deskpet.db"
    U = make_avatar((196, 96, 60), "客")
    B = make_avatar((36, 132, 128), "宠")
    U2 = make_avatar((60, 90, 200), "新")
    B2 = make_avatar((200, 150, 30), "新")  # same length? JPEG size may differ; compare exact strings anyway
    assert len({U, B, U2, B2}) == 4
    set_setting(db, "user_avatar", U)
    set_setting(db, "bot_avatar", B)
    set_setting(db, "user_nickname", "老板")
    set_setting(db, "bot_nickname", "小明")
    set_setting(db, "pet.gender", "female")
    set_setting(db, "pet.look", "2")
    set_setting(db, "background.chat", "")
    set_setting(db, "background.moments", "")

    global _BASE
    proc, base = start_server(DATA, WEB)
    _BASE = base
    out: dict = {"phases": {}, "errors": []}
    try:
        # ---------- 0) 后端接口 ----------
        ident = http_json(base + "/api/identity")
        bgs = http_json(base + "/api/backgrounds")
        chars = http_json(base + "/api/characters")
        check("identity.user.display_avatar == U", ident.get("user", {}).get("display_avatar") == U, str(ident.get("user", {}).get("source")))
        check("identity.pet.display_avatar == B", ident.get("pet", {}).get("display_avatar") == B, str(ident.get("pet", {}).get("source")))
        check("identity.pet.nickname == 小明", ident.get("pet", {}).get("nickname") == "小明", str(ident.get("pet", {}).get("nickname")))
        check("identity.pet.gender == female", ident.get("pet", {}).get("gender") == "female", str(ident.get("pet", {}).get("gender")))
        ibg = ident.get("background") or {}
        check("identity.background.gender == female", ibg.get("gender") == "female", str(ibg.get("gender")))
        check("identity.background.default_url == female bg", ibg.get("default_url") == U_GENDER_FEMALE_BG, str(ibg.get("default_url")))
        check("identity bg effective chat/moments == female default",
              ibg.get("effective", {}).get("background.chat") == U_GENDER_FEMALE_BG
              and ibg.get("effective", {}).get("background.moments") == U_GENDER_FEMALE_BG,
              json.dumps(ibg.get("effective"), ensure_ascii=False))
        check("identity bg sources == default",
              ibg.get("sources", {}).get("background.chat") == "default"
              and ibg.get("sources", {}).get("background.moments") == "default",
              json.dumps(ibg.get("sources"), ensure_ascii=False))
        check("backgrounds catalog has gender/default/effective",
              bgs.get("gender") == "female" and bgs.get("default_url") == U_GENDER_FEMALE_BG
              and bgs.get("effective", {}).get("background.chat") == U_GENDER_FEMALE_BG
              and bgs.get("defaults") == {"male": U_GENDER_MALE_BG, "female": U_GENDER_FEMALE_BG},
              json.dumps({"gender": bgs.get("gender"), "default_url": bgs.get("default_url")}, ensure_ascii=False))
        pw = ident.get("pet_window") or {}
        check("identity.pet_window.source == pack_animation", pw.get("source") == "pack_animation", str(pw.get("source")))
        check("identity.pet_window.animation_url has chroma_bride", "chroma_bride" in str(pw.get("animation_url")), str(pw.get("animation_url")))
        items = chars.get("items") or chars.get("characters") or []
        c0 = next((x for x in items if x.get("id") == "default"), None) or (items[0] if items else {})
        check("characters default display_avatar_url == B", c0.get("display_avatar_url") == B, str(c0.get("display_avatar_url", ""))[:40])

        # 建一个群（至少 2 个角色才能建群；先建个不激活的第二角色）+ 一条用户消息，供群聊页面头像验收
        c2 = http_json(base + "/api/characters", {"name": "阿花", "activate": False})
        c2id = (c2.get("character") or {}).get("id")
        check("second character created", bool(c2id), str(c2id))
        g = http_json(base + "/api/groups", {"name": "头像验收群", "member_ids": ["default", c2id]})
        gid = (g.get("group") or g).get("id") or g.get("id")
        check("group created", bool(gid), str(gid))
        if gid:
            http_json(base + f"/api/groups/{gid}/messages", {"content": "头像验收：这是我的消息。"})
        g2 = http_json(base + f"/api/groups/{gid}") if gid else {}
        gm = ((g2.get("group") or g2).get("members") or [])
        gm_default = next((m for m in gm if m.get("id") == "default"), {})
        check("group default member display_avatar_url == B", gm_default.get("display_avatar_url") == B, str(gm_default.get("display_avatar_url", ""))[:40])
        check("group all members have image display_avatar_url", bool(gm) and all(str(m.get("display_avatar_url") or "").startswith("/icons/") or str(m.get("display_avatar_url") or "").startswith("data:image/") for m in gm), json.dumps([str(m.get("display_avatar_url", ""))[:24] for m in gm], ensure_ascii=False))

        # 上传背景（chat）→ 两页共用（shared_upload），删掉 → 回退到女性默认背景
        png = make_png((180, 90, 140))
        up = http_upload(base + "/api/backgrounds/upload", png, "chat")
        up_url = (up.get("background") or {}).get("url")
        up_id = (up.get("background") or {}).get("id")
        check("upload background returns effective chat == upload", up.get("effective", {}).get("background.chat") == up_url and bool(up_url), str(up_url))
        check("upload background effective moments == shared upload", up.get("effective", {}).get("background.moments") == up_url and up.get("sources", {}).get("background.moments") == "shared_upload", json.dumps(up.get("sources"), ensure_ascii=False))
        dl = http_json(base + f"/api/backgrounds/{up_id}", method="DELETE")
        check("delete background -> back to female default", dl.get("effective", {}).get("background.chat") == U_GENDER_FEMALE_BG and dl.get("sources", {}).get("background.chat") == "default", json.dumps(dl.get("sources"), ensure_ascii=False))

        # ---------- 浏览器 ----------
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])

            def dismiss(page):
                page.wait_for_timeout(1800)
                try:
                    page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                except Exception:
                    pass
                page.wait_for_timeout(250)
                try:
                    sk = page.frame_locator("#frame").locator(".ob-skip")
                    if sk.count():
                        sk.first.click(timeout=1500)
                except Exception:
                    pass
                page.wait_for_timeout(500)

            def audit_shell_suite(page, tag: str, seed_msgs: bool, first: bool = False) -> dict:
                ctx_res: dict = {}
                page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
                dismiss(page)
                if first:
                    try:
                        fr0 = page.frame_locator("#frame").locator("body")
                        ctx_res["empty_chat_img_display"] = fr0.evaluate("(() => { const i = document.querySelector('#chatEmpty img'); return i ? getComputedStyle(i).display : 'no-el'; })()")
                        ctx_res["empty_chat_bg"] = fr0.evaluate(FRAME_AUDIT)
                    except Exception as exc:
                        ctx_res["empty_err"] = str(exc)[:120]
                if seed_msgs:
                    try:
                        sid = page.frame_locator("#frame").locator("body").evaluate("localStorage.getItem('deskpet_session_id')")
                        if sid:
                            conn = sqlite3.connect(str(db))
                            now = str(int(time.time() * 1000))
                            rows = [
                                (uuid.uuid4().hex, sid, 1, "user", "在吗？我刚忙完，过来看看你。", "text", "text", now, "normal", "user"),
                                (uuid.uuid4().hex, sid, 2, "assistant", "在的，今天累不累？先歇一会儿，想聊什么我都听着。", "text", "text", str(int(now) + 1500), "normal", "self"),
                            ]
                            conn.executemany(
                                "INSERT INTO messages(id,session_id,seq,role,content,content_type,input_mode,time,status,origin) VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
                            conn.commit()
                            conn.close()
                            page.reload(wait_until="domcontentloaded")
                            dismiss(page)
                    except Exception as exc:
                        ctx_res["seed_err"] = str(exc)[:140]
                page.wait_for_timeout(900)
                ctx_res["shell"] = page.evaluate(SHELL_AUDIT)
                try:
                    ctx_res["frame"] = page.frame_locator("#frame").locator("body").evaluate(FRAME_AUDIT)
                except Exception as exc:
                    ctx_res["frame_err"] = str(exc)[:120]
                page.screenshot(path=str(OUT / f"k669_after_{tag}_chat.png"))
                # 群聊页
                try:
                    page.locator('#navbar .tab[data-page="group"]').click(timeout=3000)
                    page.wait_for_timeout(1500)
                    try:
                        page.frame_locator("#frame").locator(".gitem").first.click(timeout=1500)
                        page.wait_for_timeout(700)
                    except Exception:
                        pass
                    ctx_res["group"] = page.frame_locator("#frame").locator("body").evaluate(GROUP_AUDIT)
                    page.screenshot(path=str(OUT / f"k669_after_{tag}_group.png"))
                except Exception as exc:
                    ctx_res["group_err"] = str(exc)[:140]
                # 社交页
                try:
                    page.locator('#navbar .tab[data-page="social"]').click(timeout=3000)
                    page.wait_for_timeout(1600)
                    ctx_res["social"] = page.frame_locator("#frame").locator("body").evaluate(SOCIAL_AUDIT)
                    page.screenshot(path=str(OUT / f"k669_after_{tag}_social.png"))
                except Exception as exc:
                    ctx_res["social_err"] = str(exc)[:140]
                # 朋友圈（独立页）
                try:
                    page.goto(base + "/moments.html", wait_until="domcontentloaded")
                    page.wait_for_timeout(1400)
                    ctx_res["moments"] = page.evaluate(MOMENTS_AUDIT)
                    page.screenshot(path=str(OUT / f"k669_after_{tag}_moments.png"))
                except Exception as exc:
                    ctx_res["moments_err"] = str(exc)[:140]
                # 养成页
                try:
                    page.goto(base + "/care.html?embed=1", wait_until="domcontentloaded")
                    page.wait_for_timeout(1300)
                    ctx_res["care"] = page.evaluate(CARE_AUDIT)
                    page.screenshot(path=str(OUT / f"k669_after_{tag}_care.png"))
                except Exception as exc:
                    ctx_res["care_err"] = str(exc)[:140]
                return ctx_res

            ctx = browser.new_context(viewport={"width": 1440, "height": 860})
            page = ctx.new_page()
            errs: list[str] = []
            page.on("pageerror", lambda e: errs.append(str(e)))

            # 阶段 1：上传头像 U/B + 女生 look2（默认背景）
            p1 = audit_shell_suite(page, "p1", seed_msgs=True, first=True)
            out["phases"]["p1"] = p1
            sh, fr, gp, so, mo, ca = p1.get("shell", {}), p1.get("frame", {}), p1.get("group", {}), p1.get("social", {}), p1.get("moments", {}), p1.get("care", {})
            check("p1 shell chip img == B", sh.get("chipImg") == B, f"len={len(sh.get('chipImg') or '')} text={sh.get('chipText')}")
            check("p1 shell #face fallback == B (pack has no cover)", norm(sh.get("face")) == B, f"face={norm(sh.get('face'))[:60]} len={len(norm(sh.get('face')) or '')}")
            check("p1 shell role window pack video present", any("chroma_bride" in str(v.get("src")) for v in (sh.get("vids") or [])), json.dumps(sh.get("vids") or [], ensure_ascii=False)[:160])
            check("p1 shell PET.data loaded", bool(sh.get("petData")) and sh.get("petName") == "小明", str(sh.get("petName")))
            check("p1 chat bg source == default", fr.get("bgSource") == "default", str(fr.get("bgSource")))
            check("p1 chat bg url == female default", fr.get("bgUrl") == U_GENDER_FEMALE_BG and U_GENDER_FEMALE_BG in str(fr.get("pseudo")), str(fr.get("bgUrl")))
            check("p1 chat empty illustration hidden (no duplicate)", p1.get("empty_chat_img_display") == "none", str(p1.get("empty_chat_img_display")))
            avs = [a for a in (fr.get("avs") or []) if str(a.get("msg") or "").strip()]
            user_avs = [norm(a.get("src")) for a in avs if "user" in str(a.get("msg"))]
            bot_avs = [norm(a.get("src")) for a in avs if "user" not in str(a.get("msg"))]
            check("p1 chat user bubbles == U", bool(user_avs) and all(s == U for s in user_avs), f"n={len(user_avs)}")
            check("p1 chat pet bubbles == B", bool(bot_avs) and all(s == B for s in bot_avs), f"n={len(bot_avs)}")
            gchips = [norm(s) for s in gp.get("chips") or []]
            gactors = [norm(s) for s in gp.get("actors") or []]
            check("p1 group member chips use image avatars (default=B)", bool(gchips) and gchips[0] == B and all(is_avatar_img(s) for s in gchips), json.dumps([s[:34] for s in gchips], ensure_ascii=False))
            check("p1 group stage actors use image avatars (default=B)", bool(gactors) and gactors[0] == B and all(is_avatar_img(s) for s in gactors), json.dumps([s[:34] for s in gactors], ensure_ascii=False))
            gavs = gp.get("avs") or []
            g_user = [norm(a.get("src")) for a in gavs if "user" in str(a.get("msg"))]
            g_bot = [norm(a.get("src")) for a in gavs if "user" not in str(a.get("msg")) and a.get("src")]
            check("p1 group user bubble == U", bool(g_user) and all(s == U for s in g_user), f"n={len(g_user)}")
            check("p1 group pet bubble == B (default char; 2nd char own avatar is image)", bool(g_bot) and B in g_bot and all(is_avatar_img(s) for s in g_bot), f"n={len(g_bot)}")
            so_cards = [norm(s) for s in so.get("cards") or []]
            check("p1 social char cards use image avatars (default=B, no letter avatars)", bool(so_cards) and so_cards[0] == B and all(is_avatar_img(s) for s in so_cards) and not so.get("textAvs"), json.dumps({"cards": [s[:34] for s in so_cards], "text": so.get("textAvs")}, ensure_ascii=False))
            check("p1 social moment owners == B", bool(so.get("moments")) and all(norm(s) == B for s in so.get("moments") or []), f"n={len(so.get('moments') or [])}")
            check("p1 moments bg == female default", mo.get("bgSource") == "default" and mo.get("bgUrl") == U_GENDER_FEMALE_BG and U_GENDER_FEMALE_BG in str(mo.get("pseudo")), f"{mo.get('bgSource')} {mo.get('bgUrl')}")
            check("p1 moments .ava uses uploaded B", bool(mo.get("ava")) and all(B[:120] in str(x) for x in mo.get("ava") or []), f"n={len(mo.get('ava') or [])}")
            check("p1 moments title uses pet name 小明", "小明" in str(mo.get("title")), str(mo.get("title")))
            check("p1 care #petImg == B", ca.get("petImg") == B, str(ca.get("petImg", ""))[:40])

            # 迷你窗 + 语音预览
            ctx2 = browser.new_context(viewport={"width": 420, "height": 760})
            p2 = ctx2.new_page()
            p2.on("pageerror", lambda e: errs.append("mini:" + str(e)))
            p2.goto(base + "/mini.html", wait_until="domcontentloaded")
            p2.wait_for_timeout(1900)
            out["phases"]["p1_mini"] = p2.evaluate(MINI_AUDIT)
            p2.screenshot(path=str(OUT / "k669_after_p1_mini.png"))
            ctx2.close()
            mi = out["phases"]["p1_mini"]
            check("p1 mini role window plays pack animation", bool(mi.get("vidOn")) and "chroma_bride" in str(mi.get("vidSrc")), json.dumps(mi, ensure_ascii=False)[:160])

            ctx3 = browser.new_context(viewport={"width": 1440, "height": 860})
            p3 = ctx3.new_page()
            p3.on("pageerror", lambda e: errs.append("voice:" + str(e)))
            p3.goto(base + "/voice-light.html", wait_until="domcontentloaded")
            p3.wait_for_timeout(1900)
            vl = p3.evaluate("""(() => { const im=document.getElementById('petFace'); const v=document.getElementById('petFaceVid'); const box=document.getElementById('petBox'); return {img: im?im.currentSrc||im.src:null, imgHidden: im?im.hidden:null, vid: v?v.currentSrc||v.src:null, vidHidden: v?v.hidden:null, kind: box?box.dataset.kind:null, petAv: window.PET&&PET.avatarUrl?PET.avatarUrl():null}; })()""")
            out["phases"]["p1_voice_light"] = vl
            check("p1 voice-light role window (pack or uploaded) not hardcoded male default",
                  (vl.get("kind") == "pack") or "chroma_bride" in str(vl.get("vid")) or vl.get("img") == B,
                  json.dumps(vl, ensure_ascii=False)[:200])
            ctx3.close()

            # 阶段 2：换头像 U2/B2 + 上传背景 → 全站跟着换
            http_json(base + "/api/settings/profile", {"avatar": U2, "bot_avatar": B2, "nickname": "老板", "bot_nickname": "小明"})
            up2 = http_upload(base + "/api/backgrounds/upload", png, "chat")
            up2_url = (up2.get("background") or {}).get("url")
            up2_id = (up2.get("background") or {}).get("id")
            p2s = audit_shell_suite(page, "p2", seed_msgs=False)
            out["phases"]["p2"] = p2s
            sh, fr, gp, so, mo, ca = p2s.get("shell", {}), p2s.get("frame", {}), p2s.get("group", {}), p2s.get("social", {}), p2s.get("moments", {}), p2s.get("care", {})
            check("p2 shell chip img == B2 after avatar change", sh.get("chipImg") == B2, f"len={len(sh.get('chipImg') or '')}")
            check("p2 shell #face == B2", norm(sh.get("face")) == B2, f"len={len(norm(sh.get('face')) or '')}")
            p2avs = [a for a in (fr.get("avs") or []) if str(a.get("msg") or "").strip()]
            check("p2 chat user bubbles == U2", all(norm(a.get("src")) == U2 for a in p2avs if "user" in str(a.get("msg"))) and any("user" in str(a.get("msg")) for a in p2avs), f"n={len(p2avs)}")
            check("p2 chat pet bubbles == B2", all(norm(a.get("src")) == B2 for a in p2avs if "user" not in str(a.get("msg"))) and any("user" not in str(a.get("msg")) for a in p2avs), f"n={len(p2avs)}")
            check("p2 chat bg == uploaded & source upload", fr.get("bgSource") == "upload" and fr.get("bgUrl") == up2_url and up2_url in str(fr.get("pseudo")), f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            check("p2 moments bg == same uploaded background", mo.get("bgSource") == "shared_upload" and mo.get("bgUrl") == up2_url and up2_url in str(mo.get("pseudo")), f"{mo.get('bgSource')} {mo.get('bgUrl')}")
            check("p2 moments ava == B2", bool(mo.get("ava")) and all(B2[:120] in str(x) for x in mo.get("ava") or []), f"n={len(mo.get('ava') or [])}")
            check("p2 care #petImg == B2", ca.get("petImg") == B2, str(ca.get("petImg", ""))[:40])
            p2chips = [norm(s) for s in gp.get("chips") or []]
            p2actors = [norm(s) for s in gp.get("actors") or []]
            check("p2 group chips/actors use image avatars (default=B2)", bool(p2chips) and p2chips[0] == B2 and all(is_avatar_img(s) for s in p2chips) and bool(p2actors) and p2actors[0] == B2 and all(is_avatar_img(s) for s in p2actors), json.dumps([s[:34] for s in p2chips], ensure_ascii=False))
            p2cards = [norm(s) for s in so.get("cards") or []]
            check("p2 social cards follow new avatar (default=B2)", bool(p2cards) and p2cards[0] == B2 and all(is_avatar_img(s) for s in p2cards) and not so.get("textAvs"), json.dumps([s[:34] for s in p2cards], ensure_ascii=False))

            # 阶段 3：清空上传 + 男生 → 系统男头像 + 男背景
            if up2_id:
                http_json(base + f"/api/backgrounds/{up2_id}", method="DELETE")
            http_json(base + "/api/settings/profile", {"avatar": "", "bot_avatar": "", "nickname": "老板", "bot_nickname": "小明"})
            http_json(base + "/api/settings", {"patch": {"pet.gender": "male", "pet.look": "1"}})
            p3s = audit_shell_suite(page, "p3", seed_msgs=False)
            out["phases"]["p3"] = p3s
            sh, fr, gp, so, mo, ca = p3s.get("shell", {}), p3s.get("frame", {}), p3s.get("group", {}), p3s.get("social", {}), p3s.get("moments", {}), p3s.get("care", {})
            check("p3 shell chip == system male avatar", norm(sh.get("chipImg")) == U_SYS_M, str(sh.get("chipImg")))
            check("p3 shell #face == system male avatar", norm(sh.get("face")) == U_SYS_M, str(sh.get("face")))
            p3avs = [a for a in (fr.get("avs") or []) if str(a.get("msg") or "").strip()]
            check("p3 chat user bubbles == system user avatar", all(norm(a.get("src")) == U_SYS_USER for a in p3avs if "user" in str(a.get("msg"))) and any("user" in str(a.get("msg")) for a in p3avs), f"n={len(p3avs)}")
            check("p3 chat pet bubbles == system male avatar", all(norm(a.get("src")) == U_SYS_M for a in p3avs if "user" not in str(a.get("msg"))) and any("user" not in str(a.get("msg")) for a in p3avs), f"n={len(p3avs)}")
            check("p3 chat bg == male default", fr.get("bgSource") == "default" and fr.get("bgUrl") == U_GENDER_MALE_BG and U_GENDER_MALE_BG in str(fr.get("pseudo")), f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            check("p3 moments bg == male default", mo.get("bgSource") == "default" and mo.get("bgUrl") == U_GENDER_MALE_BG and U_GENDER_MALE_BG in str(mo.get("pseudo")), f"{mo.get('bgSource')} {mo.get('bgUrl')}")
            check("p3 moments ava == system male avatar", bool(mo.get("ava")) and all(U_SYS_M[:60] in str(x) for x in mo.get("ava") or []), str(mo.get("ava"))[:120])
            check("p3 care #petImg == system male avatar", norm(ca.get("petImg")) == U_SYS_M, str(ca.get("petImg")))
            p3chips = [norm(s) for s in gp.get("chips") or []]
            p3actors = [norm(s) for s in gp.get("actors") or []]
            check("p3 group chips/actors == system avatars by gender (no letters)", bool(p3chips) and p3chips[0] == U_SYS_M and all(s in (U_SYS_M, U_SYS_F2) for s in p3chips) and bool(p3actors) and p3actors[0] == U_SYS_M and all(s in (U_SYS_M, U_SYS_F2) for s in p3actors), json.dumps([s[:34] for s in p3chips], ensure_ascii=False))
            p3cards = [norm(s) for s in so.get("cards") or []]
            check("p3 social cards == system avatars by gender (no letters)", bool(p3cards) and p3cards[0] == U_SYS_M and all(s in (U_SYS_M, U_SYS_F2) for s in p3cards) and not so.get("textAvs"), json.dumps({"cards": [s[:34] for s in p3cards], "text": so.get("textAvs")}, ensure_ascii=False)[:160])

            # 阶段 4：女生 look2（无上传）→ 系统女 look2 头像 + 女背景
            http_json(base + "/api/settings", {"patch": {"pet.gender": "female", "pet.look": "2"}})
            p4s = audit_shell_suite(page, "p4", seed_msgs=False)
            out["phases"]["p4"] = p4s
            sh, fr, gp, so, mo, ca = p4s.get("shell", {}), p4s.get("frame", {}), p4s.get("group", {}), p4s.get("social", {}), p4s.get("moments", {}), p4s.get("care", {})
            check("p4 shell chip == system female look2 avatar", norm(sh.get("chipImg")) == U_SYS_F2, str(sh.get("chipImg")))
            check("p4 shell #face == system female look2 avatar", norm(sh.get("face")) == U_SYS_F2, str(sh.get("face")))
            p4avs = [a for a in (fr.get("avs") or []) if str(a.get("msg") or "").strip()]
            check("p4 chat pet bubbles == system female look2 avatar", all(norm(a.get("src")) == U_SYS_F2 for a in p4avs if "user" not in str(a.get("msg"))) and any("user" not in str(a.get("msg")) for a in p4avs), f"n={len(p4avs)}")
            check("p4 chat bg == female default", fr.get("bgSource") == "default" and fr.get("bgUrl") == U_GENDER_FEMALE_BG and U_GENDER_FEMALE_BG in str(fr.get("pseudo")), f"{fr.get('bgSource')} {fr.get('bgUrl')}")
            check("p4 moments bg == female default", mo.get("bgSource") == "default" and mo.get("bgUrl") == U_GENDER_FEMALE_BG and U_GENDER_FEMALE_BG in str(mo.get("pseudo")), f"{mo.get('bgSource')} {mo.get('bgUrl')}")
            check("p4 care #petImg == system female look2 avatar", norm(ca.get("petImg")) == U_SYS_F2, str(ca.get("petImg")))
            p4chips = [norm(s) for s in gp.get("chips") or []]
            p4actors = [norm(s) for s in gp.get("actors") or []]
            check("p4 group chips/actors use female look2 (default) + image avatars", bool(p4chips) and p4chips[0] == U_SYS_F2 and all(s in (U_SYS_F2, U_SYS_M) for s in p4chips) and bool(p4actors) and p4actors[0] == U_SYS_F2 and all(s in (U_SYS_F2, U_SYS_M) for s in p4actors), json.dumps([s[:34] for s in p4chips], ensure_ascii=False))
            p4cards = [norm(s) for s in so.get("cards") or []]
            check("p4 social cards == system female look2 avatar (no letters)", bool(p4cards) and all(s == U_SYS_F2 for s in p4cards) and not so.get("textAvs"), json.dumps({"cards": [s[:34] for s in p4cards], "text": so.get("textAvs")}, ensure_ascii=False)[:160])

            out["errors"] = errs[:10]
            check("no page JS errors in shell pages", not errs, "; ".join(errs[:3]))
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
    (OUT / "k669_test_result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), "utf-8")
    (OUT / "k669_after.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"K669: {passed}/{len(RESULTS)} passed, {len(failed)} failed")
    for r in failed:
        print("FAIL:", r["name"], "|", r["detail"])
    return 0 if not failed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)