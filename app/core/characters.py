"""多宠物角色（K517–K536）：每个角色一套独立的人格、记忆与数据目录。

设计口径（2026-12-21 用户拍板）：
- 「家」暂不做；先把多角色 / 双宠做扎实：
  1. 可以创建多个宠物角色，列表里随时切换当前出场角色；
  2. 每个角色单独一套记忆（会话/消息/事件/日记/画像/人格内核/说话规矩/主会话绑定），
     新建角色放 `data/characters/<id>/` 自己的文件夹里；默认角色沿用原来的 `data/`；
  3. 模型连接（提供商 / API Key / base_url）全软件共用一套，存全局根库；
     每个角色可选单独覆盖模型，留空就跟随主设置——同模型不会串记忆和性格，
     因为每次请求只带当前角色自己的 prompt 与上下文；
  4. 群聊里多个角色各自带着自己的人格与模型说话，角色之间可以直接对话。

实现要点：切换角色 = 热切换 config.data_dir / config.db_path + 关旧连接 + 重开新库。
所有 role 数据都在各自目录，根库只保留全局设置与注册表。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ..config import config

DEFAULT_ID = "default"
_LOCK = threading.RLock()
_TEMP_ID: str | None = None
_CID_RE = re.compile(r"^[a-z0-9_]{1,48}$")
_MAX_NAME = 12


class CharacterError(Exception):
    """用户能看懂的一句话错误。"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def base_dir() -> Path:
    """角色数据的大本营（= 根库所在的数据目录，首次调用时锁定）。"""
    from .. import db

    return db.root_db_path().parent


def _characters_root() -> Path:
    d = base_dir() / "characters"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _registry_path() -> Path:
    return _characters_root() / "registry.json"


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8") or "{}")
    except Exception:
        return {}


def _write_json(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _root_setting(key: str, default: str = "") -> str:
    """直接读根库 settings 表（此时不依赖 settings_store 的分流状态）。"""
    try:
        from .. import db

        p = db.root_db_path()
        if not p.exists():
            return default
        conn = sqlite3.connect(str(p), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row and row["value"] is not None else default
        finally:
            conn.close()
    except Exception:
        return default


def _default_name_from_db() -> str:
    n = _root_setting("bot_nickname", "").strip()
    return n or "小桌"


def _fresh_registry() -> dict:
    now = _now_ms()
    return {
        "version": 1,
        "active": DEFAULT_ID,
        "items": [{
            "id": DEFAULT_ID,
            "name": _default_name_from_db(),
            "created_at": now,
            "dir": ".",
            "description": "默认角色，沿用原来的 data/ 目录",
            "llm_active": "",
            "petpack_id": "",
        }],
    }


def ensure() -> dict:
    """读注册表；没有就建一份（默认角色=当前主库的角色）。"""
    with _LOCK:
        from .. import db

        db.root_db_path()  # 先把根库路径锁死，后面切角色不会把大本营带着跑
        p = _registry_path()
        reg = _read_json(p)
        if not isinstance(reg.get("items"), list) or not reg["items"]:
            reg = _fresh_registry()
            _write_json(p, reg)
            return reg
        changed = False
        items = [it for it in reg["items"] if isinstance(it, dict) and it.get("id")]
        default_it = next((it for it in items if it.get("id") == DEFAULT_ID), None)
        if default_it is None:
            now = _now_ms()
            default_it = {
                "id": DEFAULT_ID, "name": _default_name_from_db(), "created_at": now,
                "dir": ".", "description": "默认角色，沿用原来的 data/ 目录",
                "llm_active": "", "petpack_id": "",
            }
            items.insert(0, default_it)
            changed = True
        # 默认角色的显示名以根库 bot_nickname 为准（旧界面在设置里改名时这里跟着同步）
        root_name = _default_name_from_db()
        if root_name and default_it.get("name") != root_name:
            default_it["name"] = root_name
            changed = True
        for it in items:
            it.setdefault("created_at", _now_ms())
            it.setdefault("dir", "." if it["id"] == DEFAULT_ID else f"characters/{it['id']}")
            it.setdefault("description", "")
            it.setdefault("llm_active", "")
            it.setdefault("petpack_id", "")
        active = str(reg.get("active") or DEFAULT_ID)
        if active not in {it["id"] for it in items}:
            active = DEFAULT_ID
            changed = True
        reg = {"version": 1, "active": active, "items": items}
        if changed or len(items) != len(reg.get("items") or []):
            _write_json(p, reg)
        return reg


def _save_registry(reg: dict) -> None:
    _write_json(_registry_path(), reg)


def active_id() -> str:
    try:
        return str(ensure().get("active") or DEFAULT_ID)
    except Exception:
        return DEFAULT_ID


def context_id() -> str:
    """当前正在使用的角色上下文（临时群聊生成时可能是别的角色）。"""
    if _TEMP_ID is not None:
        return _TEMP_ID
    return active_id()


def _raw_item(cid: str) -> dict | None:
    reg = ensure()
    return next((it for it in reg["items"] if it.get("id") == cid), None)


def paths_for(cid: str) -> dict:
    """返回某角色的两个核心路径：数据目录与独立数据库。"""
    ensure()
    if cid == DEFAULT_ID:
        from .. import db

        root_db = db.root_db_path()
        return {"data_dir": root_db.parent, "db_path": root_db, "folder": root_db.parent}
    if not _CID_RE.match(str(cid or "")):
        raise CharacterError("角色 ID 不合法")
    folder = _characters_root() / cid
    return {"data_dir": folder, "db_path": folder / "deskpet.db", "folder": folder}


def _char_folder(cid: str) -> Path:
    if cid == DEFAULT_ID:
        return base_dir()
    return _characters_root() / cid


def _pack_active_file(cid: str) -> Path:
    return _char_folder(cid) / "petpack_active.json"


def _read_char_pack_id(cid: str) -> str:
    """读取某角色当前形象包 id（空字符串=系统形象）。"""
    cid = str(cid or DEFAULT_ID)
    p = _pack_active_file(cid)
    if p.exists():
        try:
            return str(_read_json(p).get("id") or "").strip()
        except Exception:
            return ""
    if cid == DEFAULT_ID:
        try:
            from . import petpack

            legacy = petpack.PACK_ROOT / "active.json"
            if legacy.exists():
                return str(_read_json(legacy).get("id") or "").strip()
        except Exception:
            return ""
    return ""


def _write_char_pack_id(cid: str, pack_id: str) -> None:
    pack_id = str(pack_id or "").strip()
    if pack_id and pack_id not in ("system", "__system__"):
        try:
            from . import petpack

            if not (petpack.PACK_ROOT / pack_id / "manifest.json").is_file():
                raise CharacterError(f"形象包「{pack_id}」还没导入。")
        except CharacterError:
            raise
        except Exception:
            raise CharacterError("读取形象库失败")
    else:
        pack_id = ""
    folder = _char_folder(cid)
    folder.mkdir(parents=True, exist_ok=True)
    p = _pack_active_file(cid)
    body = json.dumps({"id": pack_id}, ensure_ascii=False)
    p.write_text(body, encoding="utf-8")
    if cid == DEFAULT_ID:
        try:
            from . import petpack

            legacy = petpack.PACK_ROOT / "active.json"
            if pack_id:
                legacy.write_text(body, encoding="utf-8")
            else:
                legacy.unlink(missing_ok=True)
        except Exception:
            pass


def _pack_cover_url(pack_id: str) -> str:
    if not pack_id:
        return ""
    try:
        from . import petpack

        manifest_path = petpack.PACK_ROOT / pack_id / "manifest.json"
        if not manifest_path.is_file():
            return ""
        m = _read_json(manifest_path)
        cover = str(m.get("cover") or "").strip()
        return f"/petpacks/{pack_id}/{cover}" if cover else ""
    except Exception:
        return ""


def _public_item(it: dict, active: str) -> dict:
    cid = it.get("id") or DEFAULT_ID
    folder = _char_folder(cid)
    pack_id = _read_char_pack_id(cid)
    llm_active = str(it.get("llm_active") or "").strip()
    effective = llm_active
    if not effective:
        try:
            from .. import settings_store

            effective = str(settings_store.get("llm.active", "") or config.llm_active or "")
        except Exception:
            effective = ""
    return {
        "id": cid,
        "name": str(it.get("name") or ("小桌" if cid == DEFAULT_ID else "新角色")),
        "description": str(it.get("description") or ""),
        "created_at": int(it.get("created_at") or 0),
        "is_default": cid == DEFAULT_ID,
        "active": cid == active,
        "folder": str(folder),
        "folder_label": "data（默认目录）" if cid == DEFAULT_ID else f"data/characters/{cid}",
        "db_path": str(paths_for(cid)["db_path"]),
        "petpack_id": pack_id,
        "avatar_url": _pack_cover_url(pack_id),
        "llm_active": llm_active,
        "llm_effective": effective,
        "llm_effective_label": _model_label(effective),
    }


def _model_label(key: str) -> str:
    if not key:
        return "跟随主设置"
    try:
        from ..llm import client as _llm_client

        meta = next((m for m in _llm_client.MODELS if m.get("key") == key), None)
        return str((meta or {}).get("label") or key)
    except Exception:
        return key


def list_items() -> list[dict]:
    reg = ensure()
    active = str(reg.get("active") or DEFAULT_ID)
    return [_public_item(it, active) for it in reg.get("items") or []]


def active_item() -> dict:
    reg = ensure()
    cid = str(reg.get("active") or DEFAULT_ID)
    it = next((x for x in reg["items"] if x.get("id") == cid), None)
    if it is None:
        it = next(x for x in reg["items"] if x.get("id") == DEFAULT_ID)
        cid = DEFAULT_ID
    return _public_item(it, cid)


def get_item(cid: str) -> dict:
    reg = ensure()
    it = next((x for x in reg["items"] if x.get("id") == cid), None)
    if it is None:
        raise CharacterError("找不到这个角色")
    return _public_item(it, str(reg.get("active") or DEFAULT_ID))


def current_llm_override() -> str:
    """当前上下文的角色是否指定了专属模型；空串=跟随主设置。"""
    try:
        cid = context_id()
        it = _raw_item(cid)
        return str((it or {}).get("llm_active") or "").strip()
    except Exception:
        return ""


def _read_legacy_settings(db_path: Path, keys: list[str]) -> dict:
    out: dict[str, str] = {}
    try:
        if not Path(db_path).exists():
            return out
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            marks = ",".join("?" * len(keys))
            for r in conn.execute(
                f"SELECT key, value FROM settings WHERE key IN ({marks})", tuple(keys)
            ).fetchall():
                out[str(r["key"])] = "" if r["value"] is None else str(r["value"])
        finally:
            conn.close()
    except Exception:
        pass
    return out


def _seed_new_character_db(cid: str, name: str, source_db: Path | None) -> None:
    """建独立库并铺上角色自己的初始资料；记忆从空开始，人格内核重新抽一份。"""
    from .. import db
    from . import persona_core

    paths = paths_for(cid)
    folder = paths["data_dir"]
    (folder / "persona").mkdir(parents=True, exist_ok=True)
    db.init_db_file(paths["db_path"])

    # 外观/说话气质可以从当前角色继承，方便新角色先长得像「同一只桌宠的另一个」
    inherit_keys = ["pet.gender", "pet.look", "chat.avatar_face", "chat.face",
                    "app.gender_chosen", "app.style_chosen"]
    inherited = _read_legacy_settings(source_db, inherit_keys) if source_db else {}
    conn = sqlite3.connect(str(paths["db_path"]), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
        rows = dict(inherited)
        rows["bot_nickname"] = name
        rows.setdefault("bot_avatar", "")
        for k, v in rows.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, str(v)),
            )
        conn.commit()
    finally:
        conn.close()

    # 人格内核：每个角色首次创建就抽一份固定的，之后只读、不跟别的角色共享
    core_path = folder / "persona" / "core.json"
    if not core_path.exists():
        core = persona_core._fresh()
        core_path.write_text(json.dumps(core, ensure_ascii=False, indent=2), encoding="utf-8")

    # 记忆从空白开始：会话/消息/事件/日记等表都在新库里，天然隔离


def create_character(name: str, petpack_id: str = "", llm_active: str = "",
                     description: str = "", activate: bool = False) -> dict:
    name = str(name or "").strip()
    if not name:
        raise CharacterError("给新角色起个名字吧")
    if len(name) > _MAX_NAME:
        raise CharacterError(f"名字最多 {_MAX_NAME} 个字")
    desc = str(description or "").strip()[:80]
    llm_active = str(llm_active or "").strip()
    if llm_active and (":" not in llm_active or len(llm_active) > 120):
        raise CharacterError("模型格式不对（应该像 provider:model）")

    with _LOCK:
        reg = ensure()
        if any(str(it.get("name") or "").strip().casefold() == name.casefold()
               for it in reg["items"]):
            raise CharacterError(f"已经有一个叫「{name}」的角色了，换个名字")
        if len(reg["items"]) >= 12:
            raise CharacterError("角色太多了（最多 12 个），先删掉不用的再建")

        cid = "c_" + uuid.uuid4().hex[:8]
        while any(it.get("id") == cid for it in reg["items"]):
            cid = "c_" + uuid.uuid4().hex[:8]

        cur_id = active_id()
        cur_paths = paths_for(cur_id)
        source_db = Path(cur_paths["db_path"])
        source_pack = _read_char_pack_id(cur_id)

        _seed_new_character_db(cid, name, source_db)
        requested_pack = str(petpack_id or "").strip()
        if requested_pack in ("", "__inherit__"):
            chosen_pack = source_pack
        elif requested_pack in ("system", "__system__"):
            chosen_pack = ""
        else:
            chosen_pack = requested_pack
        _write_char_pack_id(cid, chosen_pack)

        item = {
            "id": cid,
            "name": name,
            "created_at": _now_ms(),
            "dir": f"characters/{cid}",
            "description": desc,
            "llm_active": llm_active,
            "petpack_id": chosen_pack,
        }
        _write_json(_char_folder(cid) / "meta.json", {
            "id": cid, "name": name, "description": desc,
            "created_at": item["created_at"], "folder": "characters/" + cid,
        })
        reg["items"].append(item)
        _save_registry(reg)
        if activate:
            switch_to(cid)
        return get_item(cid)


def _update_char_db_name(cid: str, name: str) -> None:
    db_path = paths_for(cid)["db_path"]
    if not Path(db_path).exists():
        return
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('bot_nickname', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (name,),
        )
        conn.commit()
    finally:
        conn.close()


def _update_meta(cid: str, patch: dict) -> None:
    p = _char_folder(cid) / "meta.json"
    meta = _read_json(p)
    meta.update(patch)
    _write_json(p, meta)


def update_character(cid: str, *, name: str | None = None, petpack_id: str | None = None,
                     llm_active: str | None = None, description: str | None = None) -> dict:
    with _LOCK:
        reg = ensure()
        it = next((x for x in reg["items"] if x.get("id") == cid), None)
        if it is None:
            raise CharacterError("找不到这个角色")
        if name is not None:
            n = str(name).strip()
            if not n:
                raise CharacterError("名字不能为空")
            if len(n) > _MAX_NAME:
                raise CharacterError(f"名字最多 {_MAX_NAME} 个字")
            dup = any(x.get("id") != cid and str(x.get("name") or "").strip().casefold() == n.casefold()
                      for x in reg["items"])
            if dup:
                raise CharacterError(f"已经有一个叫「{n}」的角色了")
            it["name"] = n
            _update_char_db_name(cid, n)
            _update_meta(cid, {"name": n})
        if description is not None:
            d = str(description).strip()[:80]
            it["description"] = d
            _update_meta(cid, {"description": d})
        if llm_active is not None:
            v = str(llm_active).strip()
            if v in ("inherit", "__inherit__", "auto"):
                v = ""
            if v and (":" not in v or len(v) > 120):
                raise CharacterError("模型格式不对（应该像 provider:model）")
            it["llm_active"] = v
        if petpack_id is not None:
            _write_char_pack_id(cid, petpack_id)
            it["petpack_id"] = _read_char_pack_id(cid)
        _save_registry(reg)
        return get_item(cid)


def on_profile_name_changed(name: str) -> None:
    """旧界面的「叫它什么」改的是当前角色的 bot_nickname，同步注册表。"""
    n = str(name or "").strip()
    if not n:
        return
    try:
        with _LOCK:
            reg = ensure()
            cid = str(reg.get("active") or DEFAULT_ID)
            it = next((x for x in reg["items"] if x.get("id") == cid), None)
            if it is None:
                return
            it["name"] = n[:80]
            _save_registry(reg)
            if cid != DEFAULT_ID:
                _update_meta(cid, {"name": n[:80]})
    except Exception:
        pass


def delete_character(cid: str) -> dict:
    if cid == DEFAULT_ID:
        raise CharacterError("默认角色不能删")
    with _LOCK:
        reg = ensure()
        it = next((x for x in reg["items"] if x.get("id") == cid), None)
        if it is None:
            raise CharacterError("找不到这个角色")
        if str(reg.get("active") or DEFAULT_ID) == cid:
            switch_to(DEFAULT_ID)
        folder = _char_folder(cid)
        moved_to = ""
        if folder.exists():
            trash = _characters_root() / ".trash"
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{cid}-{int(time.time())}"
            try:
                shutil.move(str(folder), str(target))
                moved_to = str(target)
            except Exception as e:
                raise CharacterError(f"删不掉这个角色的文件夹：{str(e)[:60]}")
        reg = ensure()
        reg["items"] = [x for x in reg["items"] if x.get("id") != cid]
        _save_registry(reg)
        try:
            from . import group_chat as _gc

            _gc.remove_member_globally(cid)
        except Exception:
            pass
        return {"id": cid, "moved_to": moved_to}


def _apply_paths(target_dir: Path, target_db: Path) -> None:
    """把运行时上下文切到指定角色的数据目录 / 独立库。"""
    from .. import db

    target_dir = Path(target_dir)
    target_db = Path(target_db)
    try:
        db.get_conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        pass
    db.close_conn()
    target_dir.mkdir(parents=True, exist_ok=True)
    config.data_dir = target_dir
    config.db_path = target_db
    db.get_conn()
    try:
        from . import persona_core
        persona_core.reset_for_test()
    except Exception:
        pass
    try:
        from ..api import postcard
        postcard.reset_media_state()
    except Exception:
        pass


def switch_to(cid: str) -> dict:
    """切换当前出场角色：热切到它自己的数据目录与库，并写入注册表 active。"""
    with _LOCK:
        reg = ensure()
        it = next((x for x in reg["items"] if x.get("id") == cid), None)
        if it is None:
            raise CharacterError("找不到这个角色")
        p = paths_for(cid)
        try:
            same = (Path(config.db_path).resolve() == Path(p["db_path"]).resolve()
                    and Path(config.data_dir).resolve() == Path(p["data_dir"]).resolve())
        except Exception:
            same = False
        if not same:
            _apply_paths(p["data_dir"], p["db_path"])
        if str(reg.get("active") or DEFAULT_ID) != cid:
            reg["active"] = cid
            _save_registry(reg)
        return get_item(cid)


def restore_active() -> dict:
    """启动时按注册表把上下文切回上次选中的角色（默认角色就是原位，无需切换）。"""
    with _LOCK:
        reg = ensure()
        cid = str(reg.get("active") or DEFAULT_ID)
        if cid != DEFAULT_ID:
            p = paths_for(cid)
            if Path(p["db_path"]).exists():
                _apply_paths(p["data_dir"], p["db_path"])
            else:
                reg["active"] = DEFAULT_ID
                _save_registry(reg)
                cid = DEFAULT_ID
        return get_item(cid)


@contextlib.contextmanager
def temporary_use(cid: str):
    """临时切到某角色上下文（群聊发言用），结束后切回原来的角色。

    注意：整段持有全局 _LOCK，群聊中多个角色顺序发言，不会同时切换串库。
    """
    global _TEMP_ID
    with _LOCK:
        reg = ensure()
        if not any(x.get("id") == cid for x in reg["items"]):
            raise CharacterError("找不到这个角色")
        old_dir = Path(config.data_dir)
        old_db = Path(config.db_path)
        old_temp = _TEMP_ID
        try:
            _TEMP_ID = cid
            p = paths_for(cid)
            try:
                same = (old_db.resolve() == Path(p["db_path"]).resolve()
                        and old_dir.resolve() == Path(p["data_dir"]).resolve())
            except Exception:
                same = False
            if not same:
                _apply_paths(p["data_dir"], p["db_path"])
            yield get_item(cid)
        finally:
            _TEMP_ID = old_temp
            try:
                same = (Path(config.db_path).resolve() == old_db.resolve()
                        and Path(config.data_dir).resolve() == old_dir.resolve())
            except Exception:
                same = False
            if not same:
                _apply_paths(old_dir, old_db)


def reset_for_tests() -> None:
    """测试隔离用：清空临时上下文标记（不删注册表/文件）。"""
    global _TEMP_ID
    _TEMP_ID = None