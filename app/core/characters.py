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
_CTX = threading.local()   # K537：角色上下文只属于当前线程，不切全局 config、不影响别线程
_CID_RE = re.compile(r"^[a-z0-9_]{1,48}$")
_MAX_NAME = 12

# K557 身份卡与结构化性格核（都可选、可留空，留空不强行编造）
PERSONALITY_DIMS = ("extraversion", "agreeableness", "sensitivity", "curiosity", "orderliness")
PERSONALITY_EXPRESSION = ("verbosity", "directness", "humor", "gentleness")
PERSONALITY_SOCIAL = ("initiative", "slow_warm", "forgiving", "interrupt_tolerance")
_AGE_STAGES = {
    "": "", "幼年": "幼年", "少年": "少年", "青年": "青年", "成年": "成年", "长辈": "长辈",
    "child": "幼年", "teen": "少年", "young": "青年", "adult": "成年", "elder": "长辈",
}
_GENDERS = {
    "": "", "未设定": "未设定", "女": "女", "男": "男", "其他": "其他",
    "female": "女", "f": "女", "male": "男", "m": "男", "other": "其他", "nonbinary": "其他",
}
_PRONOUNS = {"": "", "他": "他", "她": "她", "ta": "TA", "TA": "TA", "只叫名字": "只叫名字"}
_ADDRESS_STYLES = {
    "": "", "auto": "auto", "name": "name", "nickname": "nickname",
    "自动": "auto", "叫名字": "name", "叫昵称": "nickname",
}
_RESERVED_ALIASES = {"全体", "全体成员", "all", "用户", "user"}
_BASE_TRAITS = {
    "quiet": {"extraversion": 0.25, "agreeableness": 0.50, "sensitivity": 0.55, "curiosity": 0.40, "orderliness": 0.55},
    "talky": {"extraversion": 0.85, "agreeableness": 0.60, "sensitivity": 0.45, "curiosity": 0.80, "orderliness": 0.35},
    "soft": {"extraversion": 0.45, "agreeableness": 0.85, "sensitivity": 0.65, "curiosity": 0.50, "orderliness": 0.55},
    "stubborn": {"extraversion": 0.50, "agreeableness": 0.35, "sensitivity": 0.45, "curiosity": 0.40, "orderliness": 0.70},
}


def _clip01(v, field: str) -> float:
    try:
        f = float(v)
    except Exception:
        raise CharacterError(f"性格数值「{field}」要是 0 到 1 之间的数字")
    if f != f:  # NaN
        raise CharacterError(f"性格数值「{field}」要是 0 到 1 之间的数字")
    return max(0.0, min(1.0, f))


def _norm_personality(raw) -> dict:
    """规整结构化性格：5 个倾向 + 表达 + 社交边界 + 喜欢/不喜欢。传 {} 表示清空回默认。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise CharacterError("性格格式不对")
    out: dict = {}
    for k in PERSONALITY_DIMS:
        if k in raw and raw[k] not in (None, ""):
            out[k] = _clip01(raw[k], k)
    for grp_name, keys in (("expression", PERSONALITY_EXPRESSION), ("social", PERSONALITY_SOCIAL)):
        src = raw.get(grp_name)
        if isinstance(src, dict):
            g = {}
            for k in keys:
                if k in src and src[k] not in (None, ""):
                    g[k] = _clip01(src[k], f"{grp_name}.{k}")
            if g:
                out[grp_name] = g
    for lk in ("likes", "dislikes"):
        if lk in raw and raw[lk] is not None:
            arr = raw[lk]
            if isinstance(arr, str):
                arr = re.split(r"[,，、;；\n]+", arr)
            if not isinstance(arr, list):
                raise CharacterError(f"{lk} 要是列表或逗号分隔的文字")
            items: list[str] = []
            for x in arr:
                s = str(x or "").strip()[:20]
                if s and s not in items:
                    items.append(s)
            out[lk] = items[:6]
    return out


def _norm_aliases(raw, canonical: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[,，、;；\s]+", raw)
    if not isinstance(raw, list):
        raise CharacterError("别名格式不对")
    out: list[str] = []
    seen: set[str] = set()
    for x in raw:
        s = str(x or "").strip().lstrip("@＠").strip()[:12]
        cf = s.casefold()
        if not s or cf == str(canonical or "").strip().casefold() or cf in seen:
            continue
        if cf in _RESERVED_ALIASES:
            raise CharacterError(f"别名不能叫「{s}」（群聊里 @全体 / @all / @用户 有专门意思），换一个")
        seen.add(cf)
        out.append(s)
    if len(out) > 5:
        raise CharacterError("别名最多 5 个")
    return out


def _norm_identity_field(field: str, value):
    if value is None:
        return None
    s = str(value).strip()
    if field in ("nickname", "self_call", "call_user"):
        if "\n" in s or "\r" in s:
            raise CharacterError(f"{field} 不能换行")
        if len(s) > 12:
            raise CharacterError("称呼最多 12 个字")
        return s
    if field == "age_stage":
        if s not in _AGE_STAGES:
            raise CharacterError("年龄感只能是 幼年/少年/青年/成年/长辈，或留空")
        return _AGE_STAGES[s]
    if field == "age":
        if not s:
            return ""
        m = re.match(r"^(\d{1,3})\s*岁?$", s)
        if not m:
            raise CharacterError("年龄要么留空，要么填 1–999 的数字")
        return m.group(1)
    if field == "gender":
        if s not in _GENDERS:
            raise CharacterError("性别只能选 未设定/女/男/其他，或留空")
        return _GENDERS[s]
    if field == "pronoun":
        if s.lower() == "ta":
            return "TA"
        if s not in _PRONOUNS:
            raise CharacterError("第三人称只能填 他/她/TA/只叫名字，或留空")
        return _PRONOUNS[s]
    if field == "address_style":
        if s not in _ADDRESS_STYLES:
            raise CharacterError("称呼风格只能选 自动/叫名字/叫昵称，或留空")
        return _ADDRESS_STYLES[s]
    return s


def _check_alias_conflicts(reg: dict, cid: str, aliases: list[str]) -> None:
    used: dict[str, str] = {}
    for it in reg.get("items") or []:
        iid = str(it.get("id") or "")
        if iid == cid:
            continue
        for nm in [it.get("name") or ""] + list(it.get("aliases") or []):
            s = str(nm or "").strip().casefold()
            if s:
                used[s] = iid
    for a in aliases:
        if a.strip().casefold() in used:
            raise CharacterError(f"别名「{a}」和别的角色重名了，换一个")


def _check_name_conflicts(reg: dict, cid: str, name: str) -> None:
    cf = str(name or "").strip().casefold()
    if not cf:
        return
    if cf in _RESERVED_ALIASES:
        raise CharacterError(f"名字不能叫「{name}」（群聊里 @全体 / @all / @用户 有专门意思），换一个")
    for it in reg.get("items") or []:
        iid = str(it.get("id") or "")
        if iid == cid:
            continue
        if str(it.get("name") or "").strip().casefold() == cf:
            raise CharacterError(f"已经有一个叫「{name}」的角色了，换个名字")
        if any(str(a or "").strip().casefold() == cf for a in (it.get("aliases") or [])):
            raise CharacterError(f"「{name}」已经是别的角色的别名了，换一个")


def _core_json_of(cid: str) -> dict:
    try:
        p = _char_folder(cid) / "persona" / "core.json"
        if p.is_file():
            return _read_json(p)
    except Exception:
        pass
    return {}


def personality_profile(cid_or_item) -> dict:
    """返回角色实际生效的性格画像：显式设置优先，缺的按人格内核底色 + 角色描述推导。"""
    if isinstance(cid_or_item, dict):
        item = cid_or_item
        cid = str(item.get("id") or DEFAULT_ID)
    else:
        cid = str(cid_or_item or DEFAULT_ID)
        try:
            item = _raw_item(cid) or {}
        except Exception:
            item = {}
    core = _core_json_of(cid)
    base_key = str(core.get("base") or "")
    if base_key not in _BASE_TRAITS:
        if base_key == "quiet":
            base_key = "quiet"
        else:
            base_key = "talky" if base_key == "talky" else (base_key or "soft")
    base = dict(_BASE_TRAITS.get(str(core.get("base") or ""), {}) or {})
    if not base:
        base = {"extraversion": 0.5, "agreeableness": 0.55, "sensitivity": 0.5, "curiosity": 0.5, "orderliness": 0.5}
    custom = _norm_personality(item.get("personality") or {})
    dims = dict(base)
    for k in PERSONALITY_DIMS:
        if k in custom:
            dims[k] = custom[k]
    # 描述关键词只作轻微修正（显式性格值不被描述覆盖）
    desc = str(item.get("description") or "")
    adj = {"extraversion": 0.0, "agreeableness": 0.0, "sensitivity": 0.0, "curiosity": 0.0, "orderliness": 0.0}
    for words, key, delta in (
        (("活泼", "外向", "热情", "话痨", "开朗", "社牛"), "extraversion", 0.22),
        (("冷淡", "安静", "话少", "高冷", "内向", "慢热"), "extraversion", -0.22),
        (("敏感", "多愁", "玻璃心", "细心"), "sensitivity", 0.18),
        (("暴躁", "急脾气", "毒舌", "直率"), "agreeableness", -0.14),
        (("温柔", "体贴", "柔软", "暖心"), "agreeableness", 0.16),
        (("好奇", "爱问", "爱折腾"), "curiosity", 0.16),
        (("有条理", "认真", "靠谱", "自律"), "orderliness", 0.16),
    ):
        if any(w in desc for w in words):
            adj[key] += delta
    for k in PERSONALITY_DIMS:
        if k not in custom:
            dims[k] = round(max(0.05, min(0.95, dims[k] + adj[k])), 3)
    expr = {
        "verbosity": round(max(0.0, min(1.0, 0.15 + 0.7 * dims["extraversion"])), 3),
        "directness": 0.5,
        "humor": round(max(0.0, min(1.0, 0.25 + 0.45 * dims["extraversion"] + 0.3 * dims["curiosity"])), 3),
        "gentleness": round(max(0.0, min(1.0, dims["agreeableness"])), 3),
    }
    expr.update(custom.get("expression") or {})
    soc = {
        "initiative": round(max(0.0, min(1.0, 0.15 + 0.75 * dims["extraversion"])), 3),
        "slow_warm": round(max(0.0, min(1.0, 0.65 - 0.4 * dims["extraversion"] + 0.2 * dims["sensitivity"])), 3),
        "forgiving": round(max(0.0, min(1.0, dims["agreeableness"])), 3),
        "interrupt_tolerance": round(max(0.0, min(1.0, 0.9 - 0.55 * dims["sensitivity"])), 3),
    }
    soc.update(custom.get("social") or {})
    likes = list(custom.get("likes") if "likes" in custom else (core.get("likes") or []))
    return {
        "dims": dims,
        "expression": expr,
        "social": soc,
        "likes": likes[:6],
        "dislikes": list(custom.get("dislikes") or [])[:6],
        "source": "custom" if any(k in custom for k in PERSONALITY_DIMS) else "derived",
        "base": str(core.get("base") or ""),
        "base_text": str(core.get("base_text") or ""),
    }


def _level_word(v: float, high: str, mid: str, low: str) -> str:
    if v >= 0.68:
        return high
    if v <= 0.34:
        return low
    return mid


def identity_block(cid: str | None = None) -> str:
    """给提示词用的身份卡 + 性格自然语言描述（不暴露分数，不重复自报）。"""
    try:
        cid = str(cid or context_id())
        item = _raw_item(cid)
        if not item:
            return ""
        p = personality_profile(item)
        d = p["dims"]
        e = p["expression"]
        s = p["social"]
        name = str(item.get("name") or "小桌")
        lines = ["\n\n【你的身份和性格（只作背景，别一次全背出来）】"]
        ident = [f"你的名字是「{name}」"]
        if item.get("nickname"):
            ident.append(f"熟人会叫你「{item['nickname']}」")
        if item.get("age_stage") or item.get("age"):
            age_bits = []
            if item.get("age_stage"):
                age_bits.append(f"年龄感偏{item['age_stage']}")
            if item.get("age"):
                age_bits.append(f"自己说 {item['age']} 岁")
            ident.append("，".join(age_bits))
        if item.get("gender") and item.get("gender") != "未设定":
            g = f"性别：{item['gender']}"
            if item.get("pronoun"):
                g += f"，第三人称用「{item['pronoun']}」"
            ident.append(g)
        elif item.get("pronoun"):
            ident.append(f"第三人称用「{item['pronoun']}」")
        if item.get("self_call"):
            ident.append(f"你平时自称「{item['self_call']}」")
        if item.get("call_user"):
            ident.append(f"你平时叫用户「{item['call_user']}」")
        style_line = {
            "name": "称呼别人：直接叫名字就行，别随便给人起外号",
            "nickname": "称呼别人：不熟先叫名字，熟一点可以叫对方的小名/昵称",
            "auto": "称呼别人：看关系亲疏来，不熟叫名字，熟了可以叫小名/昵称",
        }.get(str(item.get("address_style") or ""), "")
        if style_line:
            ident.append(style_line)
        lines.append("- 身份：" + "；".join(ident) + "。这些只在相关时自然用上，别主动反复报年龄、性别。")
        lines.append(
            "- 性格："
            + f"外向度{_level_word(d['extraversion'], '偏高，爱主动找人说话', '中等', '偏低，不太主动找人')}；"
            + f"亲和度{_level_word(d['agreeableness'], '偏高，容易替人着想', '中等', '偏低，有点轴、不太顺着人')}；"
            + f"敏感度{_level_word(d['sensitivity'], '偏高，别人语气变一点就能察觉', '中等', '偏低，很多事不往心里去')}；"
            + f"好奇心{_level_word(d['curiosity'], '强，爱问东问西', '一般', '偏弱，对不熟的事兴趣不大')}；"
            + f"条理性{_level_word(d['orderliness'], '强，喜欢有条理', '一般', '偏低，比较随性')}。"
        )
        lines.append(
            "- 说话和社交："
            + _level_word(e["verbosity"], "话比较多", "话量适中", "话偏少")
            + "，" + _level_word(e["directness"], "说话直接", "说话还算直接", "说话比较委婉")
            + "，" + _level_word(s["slow_warm"], "有点慢热", "熟起来不算慢", "比较自来熟")
            + "，" + _level_word(s["interrupt_tolerance"], "讨厌别人打断", "被打断会有点在意，见好就收", "别人插话不太介意")
            + f"；主动程度{_level_word(s['initiative'], '高', '一般', '低')}，"
            + f"记不记仇：{_level_word(s['forgiving'], '不太记仇', '看情况', '会记一阵子')}。"
        )
        bits = []
        if p.get("likes"):
            bits.append("喜欢：" + "、".join(p["likes"][:4]))
        if p.get("dislikes"):
            bits.append("不喜欢：" + "、".join(p["dislikes"][:4]))
        if bits:
            lines.append("- " + "；".join(bits) + "。")
        return "\n".join(lines)
    except Exception:
        return ""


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
        raw_items = reg["items"]
        changed = len(raw_items) != len([it for it in raw_items if isinstance(it, dict) and it.get("id")])
        items = [it for it in raw_items if isinstance(it, dict) and it.get("id")]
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
            defaults = {
                "created_at": _now_ms(),
                "dir": "." if it["id"] == DEFAULT_ID else f"characters/{it['id']}",
                "description": "",
                "llm_active": "",
                "petpack_id": "",
                "nickname": "",
                "age_stage": "",
                "age": "",
                "gender": "",
                "pronoun": "",
                "self_call": "",
                "call_user": "",
                "address_style": "",
                "aliases": [],
                "personality": {},
            }
            for k, v in defaults.items():
                if k not in it:
                    it[k] = v
                    # K629：旧实现只补在内存里不打 changed，没落盘；补齐字段/剔除脏条目都写回。
                    changed = True
        active = str(reg.get("active") or DEFAULT_ID)
        if active not in {it["id"] for it in items}:
            active = DEFAULT_ID
            changed = True
        reg = {"version": 1, "active": active, "items": items}
        if changed:
            _write_json(p, reg)
        return reg


def _save_registry(reg: dict) -> None:
    _write_json(_registry_path(), reg)


def active_id() -> str:
    try:
        return str(ensure().get("active") or DEFAULT_ID)
    except Exception:
        return DEFAULT_ID


def _thread_cid() -> str:
    return str(getattr(_CTX, "cid", "") or "")


def context_id() -> str:
    """当前线程正在使用的角色上下文（群聊生成时是发言角色，其余线程仍是出场角色）。"""
    cid = _thread_cid()
    if cid:
        return cid
    return active_id()


def context_paths() -> dict:
    """当前线程上下文对应的数据目录 / 数据库路径（db.get_conn 与 persona_core 用）。

    普通线程没有临时上下文时直接用 config.data_dir/config.db_path（已由 switch_to 切到出场角色）；
    群聊线程临时处于某角色上下文时，走该角色自己的目录与库，不去动 config。
    """
    cid = _thread_cid()
    if cid:
        return paths_for(cid)
    return {"data_dir": Path(config.data_dir), "db_path": Path(config.db_path),
            "folder": Path(config.data_dir)}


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


def _check_pack_importable(pack_id: str) -> None:
    """只校验不落盘，保证创建/更新角色在失败时不留半截修改。"""
    pack_id = str(pack_id or "").strip()
    if not pack_id or pack_id in ("system", "__system__"):
        return
    try:
        from . import petpack

        if not (petpack.PACK_ROOT / pack_id / "manifest.json").is_file():
            raise CharacterError(f"形象包「{pack_id}」还没导入。")
    except CharacterError:
        raise
    except Exception:
        raise CharacterError("读取形象库失败")


def _write_char_pack_id(cid: str, pack_id: str) -> None:
    pack_id = str(pack_id or "").strip()
    _check_pack_importable(pack_id)
    if not pack_id or pack_id in ("system", "__system__"):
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


def _root_set_str(key: str, value: str) -> None:
    from .. import db

    conn = db.get_root_conn()
    with db._lock:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        conn.commit()


def _root_del_str(key: str) -> None:
    from .. import db

    conn = db.get_root_conn()
    with db._lock:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
        conn.commit()


def _role_cred_keys(cid: str) -> tuple[str, str]:
    return f"llm.char_api_key.{cid}", f"llm.char_base_url.{cid}"


def _read_role_cred(cid: str) -> tuple[str, str]:
    try:
        from .. import settings_store

        k, b = _role_cred_keys(cid)
        return (str(settings_store.get(k, "") or "").strip(),
                str(settings_store.get(b, "") or "").strip())
    except Exception:
        return "", ""


def _mask_key(key: str) -> str:
    k = str(key or "")
    if not k:
        return ""
    return "••••" + k[-4:] if len(k) >= 8 else "已保存"


def _valid_llm_active(v: str) -> str:
    v = str(v or "").strip()
    if v in ("inherit", "__inherit__", "auto"):
        return ""
    if not v:
        return ""
    if ":" not in v or len(v) > 120:
        raise CharacterError("模型格式不对（应该像 provider:model）")
    prov, _, mid = v.partition(":")
    prov, mid = prov.strip(), mid.strip()
    if not prov or not mid:
        raise CharacterError("模型格式不对（应该像 provider:model）")
    allowed: set[str] = set()
    try:
        from ..llm import client as _llm_client

        allowed |= {str(m.get("key", "")).split(":", 1)[0] for m in _llm_client.MODELS if m.get("key")}
    except Exception:
        pass
    try:
        allowed |= set((config.llm_providers or {}).keys())
    except Exception:
        pass
    try:
        from ..api.onboarding import PROVIDERS as _PROVIDERS

        allowed |= {str(x.get("id") or "") for x in _PROVIDERS}
    except Exception:
        pass
    if allowed and prov not in allowed:
        raise CharacterError(f"不认识的模型提供商「{prov}」，检查一下模型选择")
    return f"{prov}:{mid}"


def _char_display_avatar(cid: str, pack_id: str) -> str:
    """K669 角色头像统一口径：自己上传的 bot_avatar → 形象包封面 → 按性别/长相的系统默认。"""
    try:
        vals = _read_legacy_settings(
            paths_for(cid)["db_path"], ["bot_avatar", "pet.gender", "pet.look"]
        )
    except Exception:
        vals = {}
    up = str(vals.get("bot_avatar") or "").strip()
    if up:
        return up
    cover = _pack_cover_url(pack_id)
    if cover:
        return cover
    fem = str(vals.get("pet.gender") or "").strip().lower() == "female"
    look = str(vals.get("pet.look") or "1")
    stem = "/icons/avatar-bot-f" if fem else "/icons/avatar-bot"
    if look and look != "1":
        stem += "-" + look
    return stem + ".png"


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
    ready = False
    key_source = "none"
    try:
        from ..llm import client as _llm_client

        m = _llm_client.current_model(cid=cid, override=llm_active)
        effective = str(m.get("key") or effective or "")
        ready = bool(m.get("ready"))
        key_source = str(m.get("key_source") or "none")
    except Exception:
        pass
    role_key, role_base = _read_role_cred(cid)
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
        "display_avatar_url": _char_display_avatar(cid, pack_id),
        "llm_active": llm_active,
        "llm_effective": effective,
        "llm_effective_label": _model_label(effective),
        "llm_effective_ready": ready,
        "llm_key_source": key_source,
        "llm_has_custom_key": bool(role_key),
        "llm_custom_key_hint": _mask_key(role_key),
        "llm_custom_base_url": role_base,
        # K557 身份卡与结构化性格（都可选、可留空）
        "nickname": str(it.get("nickname") or ""),
        "age_stage": str(it.get("age_stage") or ""),
        "age": str(it.get("age") or ""),
        "gender": str(it.get("gender") or ""),
        "pronoun": str(it.get("pronoun") or ""),
        "self_call": str(it.get("self_call") or ""),
        "call_user": str(it.get("call_user") or ""),
        "address_style": str(it.get("address_style") or ""),
        "aliases": list(it.get("aliases") or []),
        "personality": _norm_personality(it.get("personality") or {}),
        "personality_effective": personality_profile(it),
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


# K680：照 CHI 2027「关系作者（relationship authoring）」研究给写角色卡的人看的 5 条实话。
# 只读常量，不落库、不进提示词、不随角色导出；接口每次返回同一份。
AUTHOR_NOTES: tuple[str, ...] = (
    "角色卡能决定它叫什么、怎么称呼你、说话啥脾气，以及你给它立的规矩；它照着这些来，但不会一字不差地背台词。",
    "具体每句话是模型临场发挥出来的，会受你当下说的话、它记得的事和模型状态影响；同一个角色，两次回答可以不一样。",
    "别人把角色带进自己的对话后，你看不到私聊，角色也不会把别人的私聊带回来；角色卡不是监控器。",
    "模型的行为边界、内容安全和未成年人保护由平台和模型负责，不能把责任全推给写角色卡的作者。",
    "随时改设定：名字、称呼、性格、简介都可以调，也随时能删掉角色；改完下一轮对话就按新设定来。",
)


def author_notes() -> list[str]:
    """K680：关系作者须知（只读 5 条，返回副本，调用方改不动常量）。"""
    return list(AUTHOR_NOTES)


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
                     description: str = "", activate: bool = False,
                     nickname: str = "", age_stage: str = "", age="", gender: str = "",
                     pronoun: str = "", self_call: str = "", call_user: str = "",
                     address_style: str = "", aliases=None, personality: dict | None = None) -> dict:
    name = str(name or "").strip()
    if not name:
        raise CharacterError("给新角色起个名字吧")
    if len(name) > _MAX_NAME:
        raise CharacterError(f"名字最多 {_MAX_NAME} 个字")
    desc = str(description or "").strip()[:80]
    llm_active = _valid_llm_active(llm_active)
    id_fields = {
        "nickname": _norm_identity_field("nickname", nickname or ""),
        "age_stage": _norm_identity_field("age_stage", age_stage or ""),
        "age": _norm_identity_field("age", age if age is not None else ""),
        "gender": _norm_identity_field("gender", gender or ""),
        "pronoun": _norm_identity_field("pronoun", pronoun or ""),
        "self_call": _norm_identity_field("self_call", self_call or ""),
        "call_user": _norm_identity_field("call_user", call_user or ""),
        "address_style": _norm_identity_field("address_style", address_style or ""),
    }
    alias_list = _norm_aliases(aliases, name)
    pers = _norm_personality(personality) if personality is not None else {}
    requested_pack = str(petpack_id or "").strip()
    if requested_pack not in ("", "__inherit__"):
        _check_pack_importable(requested_pack)

    with _LOCK:
        reg = ensure()
        _check_name_conflicts(reg, "", name)
        if len(reg["items"]) >= 12:
            raise CharacterError("角色太多了（最多 12 个），先删掉不用的再建")
        _check_alias_conflicts(reg, "", alias_list)

        cid = "c_" + uuid.uuid4().hex[:8]
        while any(it.get("id") == cid for it in reg["items"]):
            cid = "c_" + uuid.uuid4().hex[:8]

        cur_id = active_id()
        cur_paths = paths_for(cur_id)
        source_db = Path(cur_paths["db_path"])
        source_pack = _read_char_pack_id(cur_id)

        folder = _char_folder(cid)
        try:
            _seed_new_character_db(cid, name, source_db)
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
                **id_fields,
                "aliases": alias_list,
                "personality": pers,
            }
            _write_json(folder / "meta.json", {
                "id": cid, "name": name, "description": desc,
                "created_at": item["created_at"], "folder": "characters/" + cid,
                **id_fields, "aliases": alias_list, "personality": pers,
            })
            reg["items"].append(item)
            _save_registry(reg)
        except Exception:
            # 创建中途出错别留孤儿目录（不在注册表里、用户也删不掉）：整目录清掉再报错
            try:
                if folder.exists():
                    shutil.rmtree(folder, ignore_errors=True)
            except Exception:
                pass
            try:
                reg["items"] = [x for x in reg.get("items") or [] if x.get("id") != cid]
            except Exception:
                pass
            raise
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
                     llm_active: str | None = None, description: str | None = None,
                     llm_api_key: str | None = None, llm_base_url: str | None = None,
                     llm_conn_clear: bool = False, nickname: str | None = None,
                     age_stage: str | None = None, age=None, gender: str | None = None,
                     pronoun: str | None = None, self_call: str | None = None,
                     call_user: str | None = None, address_style: str | None = None,
                     aliases=None, personality: dict | None = None) -> dict:
    with _LOCK:
        reg = ensure()
        it = next((x for x in reg["items"] if x.get("id") == cid), None)
        if it is None:
            raise CharacterError("找不到这个角色")

        # 1) 先把所有输入校验、归整完，任何一项不合法都不落半截修改
        new_name: str | None = None
        if name is not None:
            n = str(name).strip()
            if not n:
                raise CharacterError("名字不能为空")
            if len(n) > _MAX_NAME:
                raise CharacterError(f"名字最多 {_MAX_NAME} 个字")
            _check_name_conflicts(reg, cid, n)
            new_name = n
        eff_name = new_name if new_name is not None else str(it.get("name") or "")

        new_desc: str | None = None
        if description is not None:
            new_desc = str(description).strip()[:80]

        meta_patch: dict = {}
        ident_new: dict[str, str] = {}
        for field, val in (("nickname", nickname), ("age_stage", age_stage), ("age", age),
                           ("gender", gender), ("pronoun", pronoun), ("self_call", self_call),
                           ("call_user", call_user), ("address_style", address_style)):
            if val is not None:
                nv = _norm_identity_field(field, val)
                ident_new[field] = nv
                meta_patch[field] = nv

        new_aliases: list[str] | None = None
        if aliases is not None:
            new_aliases = _norm_aliases(aliases, eff_name)
        elif new_name is not None:
            # 改成自己原来的别名时，把重名的旧别名摘掉，避免自己 @ 自己出现两条
            new_aliases = [a for a in (it.get("aliases") or [])
                           if str(a or "").strip().casefold() != new_name.casefold()]
        if new_aliases is not None:
            _check_alias_conflicts(reg, cid, new_aliases)
            meta_patch["aliases"] = new_aliases

        new_pers: dict | None = None
        if personality is not None:
            new_pers = _norm_personality(personality)
            meta_patch["personality"] = new_pers

        new_llm_active: str | None = None
        if llm_active is not None:
            new_llm_active = _valid_llm_active(llm_active)
        if petpack_id is not None:
            _check_pack_importable(petpack_id)

        key_k, base_k = _role_cred_keys(cid)
        key_change: str | None = None
        base_change: str | None = None
        if llm_conn_clear:
            key_change, base_change = "", ""
        else:
            if llm_api_key is not None:
                v = str(llm_api_key).strip()
                if "\n" in v or "\r" in v or len(v) > 400:
                    raise CharacterError("Key 太长了，检查一下有没有复制多行")
                key_change = v
            if llm_base_url is not None:
                b = str(llm_base_url).strip()
                if b and (not b.startswith("http://") and not b.startswith("https://")):
                    raise CharacterError("接口地址要以 http:// 或 https:// 开头")
                if len(b) > 300:
                    raise CharacterError("接口地址太长了")
                base_change = b

        # 2) 校验全过再统一落盘（meta.json / 独立库 / 注册表 / 根库连接）
        if new_name is not None:
            it["name"] = new_name
            meta_patch["name"] = new_name
            _update_char_db_name(cid, new_name)
        if new_desc is not None:
            it["description"] = new_desc
            meta_patch["description"] = new_desc
        for field, nv in ident_new.items():
            it[field] = nv
        if new_aliases is not None:
            it["aliases"] = new_aliases
        if new_pers is not None:
            it["personality"] = new_pers
        if meta_patch:
            _update_meta(cid, meta_patch)
        if new_llm_active is not None:
            it["llm_active"] = new_llm_active
        if petpack_id is not None:
            _write_char_pack_id(cid, petpack_id)
            it["petpack_id"] = _read_char_pack_id(cid)
        # K537 角色级独立连接（可选）：Key / base_url 存根库，不进角色库、不回传明文
        if key_change is not None:
            if key_change:
                _root_set_str(key_k, key_change)
            else:
                _root_del_str(key_k)
        if base_change is not None:
            if base_change:
                _root_set_str(base_k, base_change)
            else:
                _root_del_str(base_k)
        _save_registry(reg)
        return get_item(cid)


def on_profile_name_changed(name: str) -> str:
    """旧界面的「叫它什么」改的是当前角色的 bot_nickname，同步注册表。

    K604：以前这里直接 n[:80] 落注册表，绕过 12 字上限 / 重名 / 保留名检查，
    会把群聊 @ 最长匹配和角色列表的约束弄坏。现在校验不过直接抛 CharacterError，
    由 settings 接口返回 ok:false，不写半截。返回归整后的名字。
    """
    n = str(name or "").strip()
    if not n:
        return ""
    if len(n) > _MAX_NAME:
        raise CharacterError(f"名字最多 {_MAX_NAME} 个字")
    with _LOCK:
        reg = ensure()
        cid = str(reg.get("active") or DEFAULT_ID)
        it = next((x for x in reg["items"] if x.get("id") == cid), None)
        if it is None:
            return ""
        _check_name_conflicts(reg, cid, n)
        if str(it.get("name") or "") == n:
            return n
        _update_char_db_name(cid, n)
        if cid != DEFAULT_ID:
            _update_meta(cid, {"name": n})
        it["name"] = n
        _save_registry(reg)
        return n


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
        # 删角色要把文件夹移走：无论删的是不是当前出场角色，都可能还有本进程缓存的
        # 角色库连接（群聊/社交/提示词读取留下的）。Windows 上未关句柄会移不动，统一收掉。
        try:
            from .. import db

            db.close_conn()
        except Exception:
            pass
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
        # 角色独立模型连接随角色一起清掉，不在根库留孤儿 Key
        try:
            key_k, base_k = _role_cred_keys(cid)
            _root_del_str(key_k)
            _root_del_str(base_k)
        except Exception:
            pass
        try:
            from . import group_chat as _gc

            _gc.remove_member_globally(cid)
        except Exception:
            pass
        try:
            from . import social as _social

            _social.remove_member_globally(cid)
        except Exception:
            pass
            pass
        return {"id": cid, "moved_to": moved_to}


def _apply_paths(target_dir: Path, target_db: Path) -> None:
    """把运行时上下文切到指定角色的数据目录 / 独立库（作用于当前线程后续 get_conn）。"""
    from .. import db

    target_dir = Path(target_dir)
    target_db = Path(target_db)
    target_dir.mkdir(parents=True, exist_ok=True)
    # K537：连接按「线程 + 库路径」分桶，切出场角色只需改当前路径，不再全局 close_conn；
    # 否则切角色瞬间会打断群聊线程 / 后台线程正在用的连接。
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


_GROUP_MEM_MAX = 20


def group_memories_path(cid: str | None = None) -> Path:
    """某角色的「群聊印象」文件（每个角色自己的目录，跟个人记忆一起走）。"""
    cid = str(cid or context_id())
    return _char_folder(cid) / "persona" / "group_memories.json"


def group_memories(cid: str | None = None, limit: int = 3) -> list[dict]:
    p = group_memories_path(cid)
    if not p.exists():
        return []
    data = _read_json(p)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out = [x for x in items if isinstance(x, dict) and str(x.get("text") or "").strip()]
    out.sort(key=lambda x: int(x.get("created_at") or 0))
    if limit and limit > 0:
        out = out[-limit:]
    return out


def append_group_memory(cid: str, entry: dict) -> list[dict]:
    """把一条群聊印象追加进该角色自己的文件，最多保留最近 20 条。"""
    p = group_memories_path(cid)
    items = group_memories(cid, limit=0)
    rec = {
        "group_id": str(entry.get("group_id") or ""),
        "group_name": str(entry.get("group_name") or "群聊"),
        "text": str(entry.get("text") or "").strip()[:300],
        "message_count": int(entry.get("message_count") or 0),
        "last_msg_id": int(entry.get("last_msg_id") or 0),
        "created_at": int(entry.get("created_at") or _now_ms()),
    }
    # K604：同一批群聊消息（group_id + last_msg_id 相同）重试时覆盖旧记录，不重复追加。
    # memorize 中途失败后 memory_upto 未推进，重跑时之前成功的角色不会再叠一条。
    if rec["group_id"] and rec["last_msg_id"] > 0:
        items = [x for x in items
                 if not (str(x.get("group_id") or "") == rec["group_id"]
                         and int(x.get("last_msg_id") or 0) == rec["last_msg_id"])]
    items.append(rec)
    items = items[-_GROUP_MEM_MAX:]
    _write_json(p, {"version": 1, "items": items})
    return items


def current_group_memory_block(limit: int = 3, max_chars: int = 620) -> str:
    """拼进当前角色 system prompt 的最近群聊印象（只读当前线程角色自己的文件）。"""
    try:
        items = group_memories(None, limit=limit)
    except Exception:
        return ""
    if not items:
        return ""
    lines: list[str] = []
    for it in items:
        text = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()
        if not text:
            continue
        try:
            day = time.strftime("%m-%d", time.localtime(int(it.get("created_at") or 0) / 1000))
        except Exception:
            day = ""
        gname = str(it.get("group_name") or "群聊")
        lines.append(f"- 「{gname}」{('（' + day + '）') if day else ''}：{text}")
    if not lines:
        return ""
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[-max_chars:]
    return (
        "\n\n【你记得的群聊片段】这是你自己在群里参与后留下的印象，只属于你：\n"
        + body
        + "\n（只有聊到相关人或事时自然提起，不要主动复述，也不要把别的角色没说过的话安到他们头上。）"
    )


@contextlib.contextmanager
def use_context(cid: str):
    """在当前线程临时进入某角色上下文（群聊发言 / 群聊记忆用）。

    K537：不切全局 config.data_dir/db_path，不关别人的连接，也不持全局锁等模型；
    本线程的 db.get_conn / settings_store / persona_core / llm.current_model 自动跟随 cid。
    """
    with _LOCK:
        reg = ensure()
        if not any(x.get("id") == cid for x in reg["items"]):
            raise CharacterError("找不到这个角色")
        it = get_item(cid)
    old = getattr(_CTX, "cid", None)
    _CTX.cid = cid
    try:
        yield it
    finally:
        if old is None:
            try:
                delattr(_CTX, "cid")
            except Exception:
                _CTX.cid = None
        else:
            _CTX.cid = old


@contextlib.contextmanager
def temporary_use(cid: str):
    """兼容旧调用名；语义已改为线程本地上下文（见 use_context）。"""
    with use_context(cid) as it:
        yield it


def reset_for_tests() -> None:
    """测试隔离用：清空当前线程临时上下文（不删注册表/文件）。"""
    try:
        delattr(_CTX, "cid")
    except Exception:
        _CTX.cid = None