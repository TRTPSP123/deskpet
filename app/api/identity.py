"""DeskPet 统一身份快照（K669）。

主人反馈：头像这里系统默认、那里小灰球、换个框又成了别的；背景也各页各画一套。
这里给出「唯一口径」——所有页面（聊天 / 朋友圈 / 群聊 / 社交 / 养成 / 迷你窗 / 桌宠窗）
都读这一份：

- user.display_avatar  ：上传的 user_avatar → 系统默认 /icons/avatar-user.png
- pet.display_avatar   ：上传的 bot_avatar → 按性别+长相取系统默认
- background.effective ：本页上传 → 另一页上传（一张图全站生效）→ 按 pet.gender 取内置男女背景
- pet_window.avatar_url：桌宠角色窗（会播动画的那个框）的优先链
                          形象包动画 → 形象包封面 → pet.display_avatar
"""
from __future__ import annotations

import hashlib
import json
import re

from fastapi import APIRouter

from .. import db
from ..core import characters, petpack
from . import backgrounds as bg_api

router = APIRouter()

USER_DEFAULT_AVATAR = "/icons/avatar-user.png"
_VIDEO_RE = re.compile(r"\.(webm|mp4|mov|m4v)(\?|$)", re.I)

_KEYS = (
    "user_nickname", "user_avatar",
    "bot_nickname", "bot_avatar",
    "pet.gender", "pet.look", "chat.avatar_face",
)


def bot_default_avatar(gender: str, look: str, expr: str = "") -> str:
    fem = gender == "female"
    stem = "/icons/avatar-bot-f" if fem else "/icons/avatar-bot"
    look_s = str(look or "1")
    if look_s and look_s != "1":
        stem += "-" + look_s
    if expr and expr != "calm":
        stem += "-" + expr
    return stem + ".png"


def _read_settings(keys=_KEYS) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        marks = ",".join("?" * len(keys))
        rows = db.get_conn().execute(
            f"SELECT key, value FROM settings WHERE key IN ({marks})", tuple(keys)
        ).fetchall()
        for r in rows:
            out[str(r["key"])] = "" if r["value"] is None else str(r["value"])
    except Exception:
        pass
    return out


def _is_video(url: str) -> bool:
    return bool(url and _VIDEO_RE.search(url))


def _pet_window(pet: dict) -> dict:
    out = {
        "pack": None,
        "animation_url": "",
        "cover_url": "",
        "avatar_url": pet["display_avatar"],
        "source": pet["source"],
    }
    try:
        active = petpack.get_active()
    except Exception:
        active = None
    if not active:
        return out
    try:
        pub = active.public()
    except Exception:
        return out
    states = pub.get("state_urls") or {}
    idle = str(states.get("idle") or states.get("calm") or "")
    anim = idle if _is_video(idle) else ""
    if not anim:
        for a in (pub.get("animation_items") or []):
            u = str(a.get("url") or "")
            if _is_video(u):
                anim = u
                break
    cover = str(pub.get("cover_url") or "")
    out["pack"] = {"id": pub.get("id") or getattr(active, "id", ""),
                   "name": pub.get("name") or getattr(active, "name", "")}
    out["animation_url"] = anim
    out["cover_url"] = cover
    if anim:
        out["avatar_url"] = anim
        out["source"] = "pack_animation"
    elif cover:
        out["avatar_url"] = cover
        out["source"] = "pack_cover"
    return out


def identity_payload() -> dict:
    s = _read_settings()
    gender = "female" if (s.get("pet.gender") or "").strip().lower() == "female" else "male"
    look = str(s.get("pet.look") or "1")
    face_raw = (s.get("chat.avatar_face") or "").strip().lower()
    face = face_raw not in ("0", "false", "off", "no")
    user_up = s.get("user_avatar") or ""
    bot_up = s.get("bot_avatar") or ""

    user = {
        "nickname": s.get("user_nickname") or "",
        "avatar": user_up,
        "default_avatar": USER_DEFAULT_AVATAR,
        "display_avatar": user_up or USER_DEFAULT_AVATAR,
        "source": "uploaded" if user_up else "default",
    }
    bot_default = bot_default_avatar(gender, look)
    pet = {
        "nickname": s.get("bot_nickname") or "",
        "avatar": bot_up,
        "default_avatar": bot_default,
        "display_avatar": bot_up or bot_default,
        "gender": gender,
        "look": look,
        "face": face,
        "source": "uploaded" if bot_up else "default",
    }
    bg = bg_api.effective_payload(gender=gender)
    pw = _pet_window(pet)
    # K670：带上当前出场角色 id/名字——前端发现角色变了就整页重载，换成该角色自己的整套界面。
    char_info = {"id": characters.active_id(), "name": ""}
    try:
        it = characters.active_item()
        char_info["name"] = str(it.get("name") or it.get("nickname") or "")
    except Exception:
        pass
    rev_src = "|".join([
        char_info["id"],
        str(len(user["display_avatar"])), user["display_avatar"][-48:],
        str(len(pet["display_avatar"])), pet["display_avatar"][-48:],
        bot_default, bg["default_url"],
        json.dumps(bg["effective"], sort_keys=True),
        json.dumps(pw, sort_keys=True, ensure_ascii=False),
    ])
    rev = hashlib.sha1(rev_src.encode("utf-8")).hexdigest()[:12]
    return {
        "ok": True,
        "rev": rev,
        "character": char_info,
        "user": user,
        "pet": pet,
        "background": bg,
        "pet_window": pw,
    }


@router.get("/api/identity")
def get_identity() -> dict:
    return identity_payload()