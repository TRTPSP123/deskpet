"""DeskPet 本地素材包：扫描、导入、激活。

版权口径：这里只处理“用户自己提供的本地素材”。不联网、不代下、不内置
第三方动画；导入页负责提示用户确认使用权。素材包可以是一个普通文件夹
（里面放 webm/gif/png 都可以），也可以是带 manifest.json 的 petpack。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from ..config import config

# 形象库是全局共用的素材库（大文件不按角色复制）；「当前用哪套形象」按角色独立，
# 存在各自数据目录下的 petpack_active.json。默认角色沿用旧 petpacks/active.json 兜底。
PACK_ROOT: Path = config.data_dir / "petpacks"
PACK_ROOT.mkdir(parents=True, exist_ok=True)
_LEGACY_ACTIVE_FILE = PACK_ROOT / "active.json"


def _active_file() -> Path:
    return Path(config.data_dir) / "petpack_active.json"


def _is_root_data_dir() -> bool:
    try:
        return Path(config.data_dir).resolve() == PACK_ROOT.parent.resolve()
    except Exception:
        return False
# 随包分发的形象包（装完就有，来源见各包 manifest 的 license 字段）
BUILTIN_ROOT: Path = Path(__file__).resolve().parent.parent / "data" / "builtin_pets"

VIDEO_EXT = {".webm", ".mp4", ".mov", ".m4v", ".gif", ".apng"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MEDIA_EXT = VIDEO_EXT | IMAGE_EXT
MAX_FILES = 300
MAX_BYTES = 500 * 1024 * 1024

# DSH 动画 id -> DeskPet 动作状态（和 tools/petpack_build.js 保持一致）
STATE_ANIM = {
    "idle": "breathing", "calm": "breathing",
    "listen": "attentive_listening", "chat": "attentive_listening",
    "bubble": "attentive_listening", "think": "deep_thought",
    "work": "coding", "write": "taking_notes", "desk": "taking_notes",
    "read": "taking_notes", "web": "deep_thought", "phone": "looking_around",
    "tv": "looking_around", "game": "gaming_rage", "bored": "looking_around",
    "travel": "floating_steps", "sleep": "quick_nap", "tired": "quick_nap",
    "low": "quick_nap", "sad": "quick_nap", "wake": "startled_awake",
    "stretch": "big_stretch", "greet": "arrival_wave", "wave": "cheerful_wave",
    "happy": "happy_hop", "excited": "happy_hop", "laugh": "ticklish_giggle",
    "shy": "shy_surprise", "surprised": "shy_surprise", "angry": "tsundere_pout",
    "drag": "dragged_in_midair", "drop": "turn_into_ball", "eat": "eating_snacks",
    "food": "eating_snacks", "pet": "petting_a_cat", "music": "carefree_humming",
    "magic": "card_magic", "festival": "setting_off_fireworks",
    "poke": "jump_scare", "celebrate": "happy_hop",
}
STATE_LABELS = {
    "idle": "待机", "calm": "平静", "listen": "侧耳听", "chat": "聊天", "bubble": "说话",
    "think": "思考", "work": "工作", "write": "记录", "desk": "在桌前", "read": "阅读",
    "web": "刷网页", "phone": "看手机", "tv": "看电视", "game": "打游戏", "bored": "发呆",
    "travel": "出门走走", "sleep": "睡觉", "tired": "累了", "low": "低落", "sad": "难过",
    "wake": "惊醒", "stretch": "伸懒腰", "greet": "打招呼", "wave": "挥手", "happy": "开心",
    "excited": "兴奋", "laugh": "笑", "shy": "害羞", "surprised": "惊讶", "angry": "生气",
    "drag": "被拖拽", "drop": "变成球", "eat": "吃东西", "food": "吃东西", "pet": "撸猫",
    "music": "哼歌", "magic": "变魔术", "festival": "过节", "poke": "被戳", "celebrate": "庆祝",
}

# 2026-12-07：自动扫包时用来"按名字猜动作类型"的关键词。
# 只是粗猜，猜不到的一律当待机，绝不再拿第一段素材顶所有状态。
_STATE_KEYWORDS = [
    # K692：补齐带剧情/主题名的包（例如「新娘/皇后/烟花/蛋糕/花瓣/魔法」），
    # 避免用户导入的成套动画因为名字都不在旧词表里而全部退化到同一段。
    ("idle", ("idle", "breath", "stand", "loop", "empress", "queen", "待机", "呼吸", "皇后")),
    ("happy", ("happy", "joy", "celebrat", "bounce", "jump", "hop", "laugh", "dance", "bride", "sparkler", "cake", "舞", "开心", "笑", "跳", "蹦", "新娘")),
    ("sad", ("sad", "cry", "fear", "tear", "low", "难过", "哭", "怕", "委屈")),
    ("angry", ("angry", "rage", "mad", "生气", "怒")),
    ("think", ("think", "ponder", "思考", "想")),
    ("chat", ("talk", "chat", "speak", "point", "指", "say", "说", "讲", "说话", "聊天")),
    ("sleep", ("sleep", "nap", "doze", "睡", "困")),
    ("greet", ("wave", "hello", "hi", "turn", "招手", "打招呼", "转身")),
    ("wave", ("wave", "hello", "turn", "招手", "打招呼", "挥手")),
    ("eat", ("eat", "food", "cake", "吃", "零食", "蛋糕")),
    ("drag", ("drag", "grab", "拖", "抓")),
    ("excited", ("pop", "excited", "sparkler", "firework", "兴奋", "弹跳", "烟花", "礼花")),
    ("magic", ("magic", "魔法", "魔术")),
    ("festival", ("festival", "sparkler", "firework", "烟花", "礼花", "节日")),
    ("celebrate", ("celebrate", "firework", "蛋糕", "庆祝", "烟花")),
    # K663：calm 放最后，避免 "fan/摇" 这类宽泛词抢在更明确的情绪词前面
    ("calm", ("calm", "fan", "sway", "petal", "扇", "摇", "peaceful", "安静", "花瓣")),
]


def _anim_family(anim_id: str) -> str:
    """动作家族名：petball_t_bounce_v0/_v1/_v2 都归到 petball_t_bounce。"""
    return re.sub(r"[_-]v\d+$", "", str(anim_id or ""), flags=re.I).strip()



class PetPackError(Exception):
    """用户能看懂的一句话错误。"""


@dataclass
class PackInfo:
    id: str
    name: str
    path: Path
    manifest: dict[str, Any]
    active: bool = False
    warnings: list[str] | None = None
    mp4: dict[str, Any] | None = None

    def public(self) -> dict[str, Any]:
        m = dict(self.manifest)
        m["id"] = self.id
        m["name"] = self.name
        m["cover_url"] = f"/petpacks/{self.id}/{str(m.get('cover') or '')}" if m.get("cover") else ""
        states = {}
        states_rel = {}
        for key, rel in (m.get("states") or {}).items():
            if rel:
                states_rel[key] = str(rel)
                states[key] = f"/petpacks/{self.id}/{rel}"
        m["state_urls"] = states
        anims = []
        for a in m.get("animations") or []:
            item = dict(a)
            if item.get("file"):
                item["url"] = f"/petpacks/{self.id}/{item['file']}"
            if item.get("preview"):
                item["preview_url"] = f"/petpacks/{self.id}/{item['preview']}"
            anims.append(item)
        m["animation_items"] = anims
        # 2026-12-07：包里常混一张封面/头像静态图。只要有会动的素材，状态里就别再挂静态图 ——
        # 否则角色会在"动作"和"图片"之间来回闪（主人点名说别扭）。只在读的时候修，不动 manifest。
        moving_files = [
            str(a.get("file") or "")
            for a in anims
            if str(a.get("file") or "")
            and str(a.get("type") or "") != "image"
            and Path(str(a.get("file"))).suffix.lower() not in IMAGE_EXT
        ]
        if moving_files:
            moving_names = {Path(f).name for f in moving_files}

            def _still(rel: str) -> bool:
                return bool(rel) and Path(rel).suffix.lower() in IMAGE_EXT

            fallback = ""
            for key in ("idle", "calm", "stand"):
                rel = states_rel.get(key) or ""
                if rel and not _still(rel) and Path(rel).name in moving_names:
                    fallback = rel
                    break
            if not fallback:
                for a in anims:
                    f = str(a.get("file") or "")
                    if f in moving_files and any(
                        kw in (str(a.get("id") or "") + " " + str(a.get("name") or "")).lower()
                        for kw in ("idle", "待机", "calm")
                    ):
                        fallback = f
                        break
            if not fallback:
                fallback = moving_files[0]
            changed = False
            for key, rel in list(states_rel.items()):
                if _still(rel):
                    states_rel[key] = fallback
                    states[key] = f"/petpacks/{self.id}/{fallback}"
                    changed = True
            if changed:
                m["states"] = states_rel
        m["active"] = self.active
        m["path"] = str(self.path)
        if self.warnings:
            m["warnings"] = self.warnings
        if self.mp4 is not None:
            m["mp4"] = self.mp4
        return m


# 2026-12-06：形象包的动画是 webm（VP9 带透明），iPhone / Safari 基本播不了，得配一份 mp4。
# 这里负责"要么转好，要么如实说出来"——不能让用户导完包、在手机上看到一片空白还不知道为什么。
_FFMPEG_CACHE: str | None = None


def _find_ffmpeg() -> str:
    """找一个能用的 ffmpeg，找不到返回空串。只认固定几个位置，不瞎猜。"""
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE is not None:
        return _FFMPEG_CACHE
    exe_dir = Path(sys.executable).resolve().parent
    cands = [
        os.environ.get("DESKPET_FFMPEG") or "",
        str(exe_dir / "ffmpeg.exe"),
        str(exe_dir / "_internal" / "ffmpeg.exe"),
        str(exe_dir / "ffmpeg"),
        str(exe_dir / "_internal" / "ffmpeg"),
    ]
    found = ""
    for c in cands:
        if c and Path(c).is_file():
            found = c
            break
    if not found:
        found = shutil.which("ffmpeg") or ""
    _FFMPEG_CACHE = found
    return found


def _mp4_status(pack_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """数一下包里有多少 webm 还没配同名 mp4。只统计，不转。"""
    total = 0
    missing = 0
    for a in manifest.get("animations") or []:
        rel = str(a.get("file") or "")
        if not rel.lower().endswith(".webm"):
            continue
        total += 1
        if not (pack_dir / rel).with_suffix(".mp4").is_file():
            missing += 1
    return {"total": total, "missing": missing, "ffmpeg": bool(_find_ffmpeg())}


def _ensure_mp4(pack_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """把缺的 mp4 补上。有 ffmpeg 就当场转，没有就如实报告缺多少。"""
    st = _mp4_status(pack_dir, manifest)
    st["converted"] = 0
    st["failed"] = 0
    if not st["missing"]:
        return st
    ff = _find_ffmpeg()
    if not ff:
        return st
    for a in manifest.get("animations") or []:
        rel = str(a.get("file") or "")
        if not rel.lower().endswith(".webm"):
            continue
        src = pack_dir / rel
        dst = src.with_suffix(".mp4")
        if dst.is_file() or not src.is_file():
            continue
        try:
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-i", str(src), "-an",
                 "-c:v", "libx264", "-profile:v", "main", "-level", "3.1",
                 "-pix_fmt", "yuv420p", "-crf", "24", "-preset", "veryfast",
                 "-vf", "setsar=1", "-movflags", "+faststart", str(dst)],
                capture_output=True, timeout=90,
            )
            if dst.is_file() and dst.stat().st_size > 512:
                st["converted"] += 1
                st["missing"] -= 1
            else:
                st["failed"] += 1
        except Exception:
            st["failed"] += 1
    return st


def _slug(value: str, fallback: str = "") -> str:
    s = re.sub(r"[^0-9a-zA-Z_\-]+", "_", str(value or "")).strip("_-")
    return s[:48] or fallback


def _pack_id_base(value: str, fallback_name: str = "") -> str:
    """给素材包取一个稳定、不会撞车的目录名。

    2026-12-08 主人报「小煤球被火柴人顶掉了」：以前中文包名会被清洗成空串，
    再兜底成固定的 "pet"，于是每导一个中文名形象都覆盖同一个目录。
    纯中文名现在用内容哈希生成 pack_xxxxxxxx，绝不再落到固定的 pet。
    """
    s = _slug(value, "")
    if s:
        return s
    raw = str(fallback_name or value or "pack")
    return "pack_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def _unique_pack_id(base: str) -> str:
    """同名/同哈希的包也不覆盖旧包，自动加 _2、_3；形象库应该能无限加。"""
    base = _pack_id_base(base, base)
    candidate = base
    n = 2
    while (PACK_ROOT / candidate).exists() or (PACK_ROOT / (candidate + ".tmp")).exists():
        suffix = "_" + str(n)
        candidate = base[:max(1, 48 - len(suffix))] + suffix
        n += 1
    return candidate


def _is_media(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in MEDIA_EXT


def _rel_under(root: Path, child: Path) -> str:
    try:
        return child.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        return ""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_rel(rel: str, root: Path) -> Path | None:
    """把 manifest 里的相对路径落成真实路径，拒绝绝对路径和 ..。"""
    if not rel or not isinstance(rel, str):
        return None
    p = Path(rel.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts:
        return None
    full = root / p
    try:
        return full if full.resolve().is_file() else None
    except Exception:
        return None


def _guess_name_from_client_js(src: Path) -> dict[str, str]:
    """从 DSH 的 lib/client.js 读 id -> nameZh；读不到就返回空。"""
    out: dict[str, str] = {}
    try:
        text = (src / "lib" / "client.js").read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"id:\s*'([^']+)'[\s\S]{0,420}?nameZh:\s*'([^']+)'", text):
            out[m.group(1)] = re.sub(r"\s+", " ", m.group(2)).strip()
    except Exception:
        pass
    return out


def _cover_from(src: Path, media_files: Iterable[Path]) -> Path | None:
    candidates = [
        src / "assets" / "thumb" / "poster" / "icon.png",
        src / "assets" / "thumb" / "poster" / "idle.png",
        src / "cover.png", src / "cover.jpg", src / "cover.webp",
        src / "avatar.png", src / "avatar.webp",
    ]
    for p in candidates:
        if p.is_file():
            return p
    for p in media_files:
        if p.suffix.lower() in IMAGE_EXT:
            return p
    return None


# 这些名字/路径一看就是截图、封面、前后对照，不是动作（2026-12-05）
_STILL_NAME_HINTS = (
    "debug", "screenshot", "screen-shot", "截图", "preview", "poster",
    "contact-", "bracket", "chatlog", "cover", "对比", "对照",
)
_STILL_ENDS = ("-before", "-after", "_before", "_after", "before", "after")
_STILL_DIRS = ("poster", "posters", "preview", "previews", "screenshot",
               "screenshots", "截图", "封面")


def _looks_like_still(p: Path, src: Path) -> bool:
    """一个媒体文件像不像「截图/封面/对照图」，而不是动作序列。"""
    stem = p.stem.lower()
    if any(h in stem for h in _STILL_NAME_HINTS):
        return True
    if any(stem.endswith(h) for h in _STILL_ENDS):
        return True
    rel = _rel_under(src, p) or ""
    dirs = [x.lower() for x in rel.split("/")[:-1]]
    if any(d in _STILL_DIRS for d in dirs):
        return True
    # DSH 的 assets/thumb/<分类>/ 是正常结构；只有 thumb 下一层是 poster/preview 才算图
    if "thumb" in dirs:
        i = dirs.index("thumb")
        if i + 1 < len(dirs) and dirs[i + 1] in _STILL_DIRS:
            return True
    return False


def _auto_manifest(src: Path, pack_id: str, name: str | None = None) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    media: list[Path] = []
    for p in src.rglob("*"):
        if len(media) >= MAX_FILES:
            warnings.append(f"文件超过 {MAX_FILES} 个，已只取前 {MAX_FILES} 个。")
            break
        if _is_media(p):
            media.append(p)
    if not media:
        raise PetPackError("这个文件夹里没找到 webm / mp4 / gif / png / webp 素材。")

    # 封面先在「全量」里挑，避免封面被下面的过滤筛掉
    cover = _cover_from(src, media)
    cover_rel = _rel_under(src, cover) if cover else ""

    names = _guess_name_from_client_js(src)
    anims: list[dict[str, Any]] = []
    used_files: set[str] = set()
    skipped = 0
    for p in media:
        rel = _rel_under(src, p)
        if not rel or rel in used_files:
            continue
        if cover_rel and rel == cover_rel:
            continue
        # 2026-12-05 主人问「怎么把截图也导进去了」：文件夹里混的调试图、封面图、
        # 前后对照图、联系人头像，都不是动作，别当动画收进来。
        if _looks_like_still(p, src):
            skipped += 1
            continue
        used_files.add(rel)
        # 分类：DSH 结构的 assets/thumb/<分类>/<文件>；普通文件夹取父目录名
        parts = Path(rel).parts
        category = "misc"
        if "thumb" in parts:
            i = parts.index("thumb")
            if i + 1 < len(parts) - 1:
                category = parts[i + 1]
        elif len(parts) >= 2:
            category = parts[-2]
        stem = p.stem
        anims.append({
            "id": stem,
            "name": names.get(stem) or stem,
            "category": category,
            "file": rel,
            "type": "image" if p.suffix.lower() in IMAGE_EXT else "video",
            "path": p,
            "loop": False,
        })
    if skipped:
        warnings.append(f"跳过了 {skipped} 张看起来是截图/封面/对照图的图片，没当成动作。")
    if not anims:
        raise PetPackError("过滤掉截图和封面之后，这个文件夹里没有可用的动作素材了。")

    # DSH 结构：按 id 映射 DeskPet 动作。普通文件夹：按家族名 + 文件名关键词粗映射。
    # 2026-12-07（主人导了"小煤球"）：以前每个状态只认"第一段命中的动作"，
    # 没命中的状态统一兜底到第一段素材 → 30 多段动作，画面永远是那一段跳。
    # 现在按"家族"分组（petball_t_bounce_v0/_v1/_v2 算同一段动作的三个版本），
    # 每个状态先去找对应家族，找不到就回到 idle 家族，而不是随便挑第一段。
    states: dict[str, str] = {}
    state_labels: dict[str, str] = {}
    by_id = {a["id"]: a for a in anims}
    families: dict[str, dict] = {}
    for a in anims:
        fam = _anim_family(a["id"])
        families.setdefault(fam, a)
    for state, anim_id in STATE_ANIM.items():
        a = by_id.get(anim_id)
        if a:
            states[state] = a["file"]
            state_labels[state] = a["name"]
    if not states:
        for state, keys in _STATE_KEYWORDS:
            for fam, a in families.items():
                blob = (fam + " " + str(a.get("name") or "") + " " + str(a.get("category") or "")).lower()
                if any(str(k).lower() in blob for k in keys):
                    states[state] = a["file"]
                    state_labels[state] = a["name"]
                    break
    # 兜底一律用 idle 家族（没有 idle 才退最长一段——最长通常是完成度最高的常驻动作），
    # 别把"聊天/工作"都画成跳，更别把一段生气的当待机。
    idle_file = states.get("idle") or ""
    if not idle_file:
        for fam, a in families.items():
            if any(k in fam.lower() for k in ("idle", "breath", "stand", "待机", "呼吸")):
                idle_file = a["file"]
                break
    if not idle_file:
        idle_file = max((a for a in anims), key=lambda a: a["path"].stat().st_size).get("file") or ""
    fallback = idle_file or (anims[0]["file"] if anims else "")
    for state, label in STATE_LABELS.items():
        if state not in states and fallback:
            states[state] = fallback
            state_labels.setdefault(state, label)
    # K663：包小、动作少，猜完仍只有一段在顶所有状态 → 提前告诉用户去哪改，别等他来问"为什么一直同一段"。
    distinct = {v for v in states.values() if v}
    if len(anims) <= 6 and len(distinct) <= 1 and len(anims) >= 2:
        warnings.append(
            f"这个包只有 {len(anims)} 段动画，名字猜不出各状态该播哪段，"
            "现在所有状态都指向同一段。不对的话去「形象设置 → 动作管理」重新指一下状态。"
        )

    manifest = {
        "schema": "deskpet.petpack/1",
        "id": _pack_id_base(pack_id, name or src.name),
        "name": (name or src.name or "我的桌宠").strip()[:60],
        "version": "1.0.0",
        "author": "本地导入",
        "source": "用户提供的本地文件夹",
        "license": "请确认你拥有这些素材的使用权；DeskPet 不随安装包分发第三方素材。",
        "cover": cover_rel,
        "cover_mode": "single",
        "canvas": {"width": 640, "height": 360},
        "states": states,
        "state_labels": state_labels,
        "animations": [
            {k: v for k, v in a.items() if k != "path"} for a in anims
        ],
    }
    return manifest, warnings


def scan_pack(raw_path: str, name: str | None = None) -> tuple[dict[str, Any], list[str], str]:
    """扫描一个文件夹，返回 (manifest, warnings, normalized_path)。不复制文件。"""
    if not raw_path or not str(raw_path).strip():
        raise PetPackError("请选择一个素材文件夹。")
    src = Path(str(raw_path).strip().strip('"'))
    try:
        src = src.expanduser().resolve()
    except Exception:
        raise PetPackError("这个路径读不到。")
    if not src.is_dir():
        raise PetPackError("这不是一个文件夹。请选解压后的素材目录，不是压缩包。")

    # 粗略大小保护，避免用户误选整个盘
    total = 0
    count = 0
    for p in src.rglob("*"):
        if p.is_file():
            count += 1
            try:
                total += p.stat().st_size
            except OSError:
                pass
        if count > 20000 or total > 2 * 1024 * 1024 * 1024:
            raise PetPackError("文件夹太大（超过 2GB 或 2 万个文件），请只放素材目录。")

    manifest_path = src / "manifest.json"
    if manifest_path.is_file():
        manifest = _read_json(manifest_path)
        if manifest.get("schema") != "deskpet.petpack/1":
            raise PetPackError("manifest.json 不是 DeskPet 素材包格式。")
        # 校验文件都在；缺文件只警告，不阻断导入（用户可能只放了一部分）
        warnings: list[str] = []
        for a in manifest.get("animations") or []:
            if not _safe_rel(str(a.get("file") or ""), src):
                warnings.append(f"缺少动画文件：{a.get('file')}")
        for key, rel in (manifest.get("states") or {}).items():
            if not _safe_rel(str(rel), src):
                warnings.append(f"缺少状态文件：{key} -> {rel}")
        if manifest.get("cover") and not _safe_rel(str(manifest["cover"]), src):
            manifest["cover"] = ""
            warnings.append("封面文件缺失，已回退系统封面。")
        return manifest, warnings, str(src)

    manifest, warnings = _auto_manifest(src, _pack_id_base(name or src.name, name or src.name), name)
    return manifest, warnings, str(src)


def _copy_pack(src: Path, manifest: dict[str, Any], pack_id: str) -> Path:
    dst = PACK_ROOT / pack_id
    tmp = PACK_ROOT / (pack_id + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    copied: dict[str, str] = {}
    # 动画：内部统一放 animations/<分类>/<文件名>。
    # 兼容两种情况：manifest 里已经是 animations/...，或自动扫描出的 assets/thumb/...
    for a in manifest.get("animations") or []:
        rel = str(a.get("file") or "")
        full = _safe_rel(rel, src)
        if not full:
            continue
        inside = rel.replace("\\", "/").lstrip("/")
        if inside.startswith("animations/"):
            inside = inside[len("animations/"):]
        elif inside.startswith("assets/thumb/"):
            inside = inside[len("assets/thumb/"):]
        else:
            inside = Path(inside).name
        # 防重名：同一目录/文件只保留一份
        target_rel = "animations/" + inside
        if target_rel in copied:
            continue
        target = tmp / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(full, target)
        copied[rel] = target_rel
    # 封面
    cover_rel = str(manifest.get("cover") or "")
    cover_src = _safe_rel(cover_rel, src) if cover_rel else None
    if cover_src:
        ext = cover_src.suffix.lower()
        manifest["cover"] = "cover" + ext
        shutil.copy2(cover_src, tmp / manifest["cover"])
    else:
        manifest["cover"] = ""
    # 说明文件（如果来源包有）
    for fname in ("ASSET-LICENSE.md", "THIRD_PARTY_ASSETS.md", "LICENSE", "ATTRIBUTION.md", "README.md"):
        f = src / fname
        if f.is_file():
            shutil.copy2(f, tmp / fname)
    # 把 file 路径重写成新路径；并只保留已复制文件
    new_anims = []
    for a in manifest.get("animations") or []:
        rel = str(a.get("file") or "")
        if rel in copied:
            item = dict(a)
            item["file"] = copied[rel]
            new_anims.append(item)
    manifest["animations"] = new_anims
    manifest["id"] = pack_id
    # states 也要重写：原 rel -> 新 rel；找不到的丢到 idle（不是第一段素材）
    fallback = ""
    for _key in ("idle", "calm"):
        _rel = str((manifest.get("states") or {}).get(_key) or "")
        if _rel in copied:
            fallback = copied[_rel]
            break
    if not fallback:
        fallback = new_anims[0]["file"] if new_anims else ""
    new_states: dict[str, str] = {}
    for key, rel in (manifest.get("states") or {}).items():
        rel = str(rel or "")
        if rel in copied:
            new_states[key] = copied[rel]
        elif fallback:
            new_states[key] = fallback
    manifest["states"] = new_states
    (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    # 2026-12-08（主人：小煤球被覆盖没了）：绝不为了导入新包去删旧包。
    # 目标目录已存在说明前面取 id 时漏了，直接报错让用户换个名字，旧数据保住。
    if dst.exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise PetPackError("形象库里已经有同名包了，换个名字再导入（旧包不会动）。")
    tmp.rename(dst)
    return dst


def import_pack(raw_path: str, name: str | None = None) -> PackInfo:
    manifest, warnings, src_str = scan_pack(raw_path, name)
    src = Path(src_str)
    pack_id = _unique_pack_id(_pack_id_base(str(manifest.get("id") or name or src.name), name or src.name))
    if not pack_id:
        raise PetPackError("素材包 id 不合法。")
    dst = _copy_pack(src, manifest, pack_id)
    # 重新读复制后的 manifest（路径已改写）
    m = _read_json(dst / "manifest.json")
    # 补 mp4：iPhone / Safari 只认这个。有 ffmpeg 就当场转，没有就如实告诉用户缺多少。
    mp4 = _ensure_mp4(dst, m)
    if mp4.get("missing") and not mp4.get("ffmpeg"):
        warnings.append(
            f"这个包有 {mp4['missing']} 段动画还没转成 mp4。iPhone 和 Safari 播不了 webm，只能显示封面静帧。"
            "在装了 ffmpeg 的电脑上重新导入一次就会自动转，也可以让做包的人先转好 mp4。"
        )
    elif mp4.get("failed"):
        warnings.append(f"有 {mp4['failed']} 段动画转 mp4 失败（ffmpeg 报错），这些在 iPhone 上会退成封面。")
    set_active(pack_id)
    return PackInfo(pack_id, str(m.get("name") or name or pack_id), dst, m,
                    active=True, warnings=warnings, mp4=mp4)


def _active_id() -> str:
    # 新角色目录里有自己的 petpack_active.json 就只认它（空 id 表示系统形象）；
    # 没有这个文件时，旧默认角色回退读 petpacks/active.json（兼容老数据）。
    p = _active_file()
    if p.exists():
        try:
            data = _read_json(p)
            return _slug(str(data.get("id") or ""), "")
        except Exception:
            return ""
    if _is_root_data_dir():
        try:
            data = _read_json(_LEGACY_ACTIVE_FILE)
            # 2026-12-08（主人：切不回系统形象）：没激活必须是空字符串，不能兜底成某个包
            return _slug(str(data.get("id") or ""), "")
        except Exception:
            return ""
    return ""


def set_active(pack_id: str) -> None:
    pack_id = _slug(pack_id, "")
    p = _active_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    if pack_id:
        if not (PACK_ROOT / pack_id / "manifest.json").is_file():
            raise PetPackError("这个素材包还没导入。")
        body = json.dumps({"id": pack_id}, ensure_ascii=False)
        p.write_text(body, "utf-8")
        if _is_root_data_dir():
            _LEGACY_ACTIVE_FILE.write_text(body, "utf-8")
    else:
        # 显式写空，不能删文件——删了会回退读到旧的 legacy active.json，又切不回系统形象
        p.write_text(json.dumps({"id": ""}, ensure_ascii=False), "utf-8")
        if _is_root_data_dir():
            _LEGACY_ACTIVE_FILE.unlink(missing_ok=True)


def seed_builtin() -> list[str]:
    """把随安装包分发的形象包铺进用户目录（只补缺，不覆盖）。

    2026-12-15（主人：装完看不到形象，视频里演的角色等于不存在）：
    原来只有「本地导入」一条路，形象包只活在开发者自己的机器上，新装的人打开
    小桌看见的是系统默认长相，得自己去找到包再导入。随包分发的这几套放在
    app/data/builtin_pets/<pack_id>/，启动时补一次：
      - 目标目录已有 manifest.json 就跳过（用户可能改过绑定，不许覆盖）；
      - 一个都没有时，把第一个内置包设为激活，保证装完就是片子里那个角色。
    内置包只挑 states 真正用到的几条动画，不是完整 33 条——包体要控。
    """
    seeded: list[str] = []
    if not BUILTIN_ROOT.is_dir():
        return seeded
    for src in sorted(BUILTIN_ROOT.iterdir(), key=lambda p: p.name.lower()):
        if not src.is_dir() or not (src / "manifest.json").is_file():
            continue
        dst = PACK_ROOT / src.name
        if (dst / "manifest.json").is_file():
            continue
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
            seeded.append(src.name)
        except Exception:  # noqa: BLE001
            # 铺不进去不能让启动失败——形象是锦上添花，不是命门
            continue
    if seeded and not _active_id():
        try:
            set_active(seeded[0])
        except Exception:  # noqa: BLE001
            pass
    return seeded


def list_packs() -> list[PackInfo]:
    active = _active_id()
    out: list[PackInfo] = []
    if not PACK_ROOT.exists():
        return out
    for d in sorted(PACK_ROOT.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        mp = d / "manifest.json"
        if not mp.is_file():
            continue
        m = _read_json(mp)
        if not m:
            continue
        out.append(PackInfo(d.name, str(m.get("name") or d.name), d, m, active=(d.name == active),
                            mp4=_mp4_status(d, m)))
    return out


def _heal_degenerate(pack_dir: Path, manifest: dict[str, Any]) -> str | None:
    """K663：读激活形象时自愈——states 完全退化（所有状态指向同一个文件）且包里有 ≥2 段动画，
    说明是旧版导入时把所有状态兜底到第一段的包，按（扩展过的）名字关键词重猜一次并落盘。
    只动派生的 states/state_labels，不碰用户手动保存的点击绑定；状态本来就是按动作重算的。"""
    anims = manifest.get("animations") or []
    if len(anims) < 2:
        return None
    st = manifest.get("states") or {}
    files = {str(v) for v in st.values() if v}
    if len(files) > 1:
        return None
    _rebuild_states(manifest, pack_dir)
    try:
        _save_manifest(pack_dir, manifest)
    except OSError:
        return None
    return "这个形象以前所有状态都指向同一段动画，已按动画名字重新分配；不对的话去「形象设置 → 动作管理」改。"


def get_active() -> PackInfo | None:
    aid = _active_id()
    if not aid:
        return None
    d = PACK_ROOT / aid
    mp = d / "manifest.json"
    if not mp.is_file():
        return None
    m = _read_json(mp)
    heal_note = _heal_degenerate(d, m)
    warnings = None
    if heal_note:
        warnings = [heal_note]
    return PackInfo(aid, str(m.get("name") or aid), d, m, active=True, mp4=_mp4_status(d, m),
                    warnings=warnings)


def reset_active() -> None:
    set_active("")


def delete_pack(pack_id: str) -> None:
    """删掉一个已导入的素材包（2026-12-05 主人要：形象栏不能只能导入不能删）。

    正在用的那个先摘掉 active，再删目录，免得前端指着一个不存在的文件夹。
    """
    pid = _slug(pack_id, "")
    if not pid:
        raise PetPackError("没指定要删哪个。")
    d = PACK_ROOT / pid
    try:
        d.resolve().relative_to(PACK_ROOT.resolve())
    except Exception:
        raise PetPackError("这个名字不合法。")
    if not d.is_dir():
        raise PetPackError("这个素材包已经不在库里了。")
    if _active_id() == pid:
        try:
            set_active("")
        except Exception:
            pass
    shutil.rmtree(d, ignore_errors=True)
    if d.exists():
        raise PetPackError("删不掉，可能文件正被占用，关掉软件再试一次。")


# ===== 单个形象的动作管理（2026-12-07 主人要：打开形象能看到所有动作，能删能加）=====

def _pack_manifest(pack_id: str) -> tuple[Path, dict[str, Any]]:
    pid = _slug(pack_id, "")
    if not pid:
        raise PetPackError("没指定是哪个形象。")
    d = PACK_ROOT / pid
    mp = d / "manifest.json"
    if not mp.is_file():
        raise PetPackError("这个形象已经不在库里了，刷新一下再试。")
    return d, _read_json(mp)


def _save_manifest(pack_dir: Path, manifest: dict[str, Any]) -> None:
    (pack_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8"
    )


def _longest_anim_file(manifest: dict[str, Any], pack_dir: Path | None = None) -> str:
    """K663：没有 idle 关键词可猜时，选「文件最大」的那段当待机——最长的那段通常是
    完成度最高的常驻动作（如扇扇子/站立呼吸），比随便拿第一段（可能是生气/大哭）当待机靠谱。"""
    anims = manifest.get("animations") or []
    best = ""
    best_n = -1
    for a in anims:
        rel = str(a.get("file") or "")
        if not rel:
            continue
        n = -1
        if pack_dir is not None:
            try:
                p = pack_dir / rel.replace("\\", "/")
                if p.is_file():
                    n = p.stat().st_size
            except OSError:
                n = -1
        if n > best_n:
            best, best_n = rel, n
    return best or (str(anims[0].get("file") or "") if anims else "")


def _rebuild_states(manifest: dict[str, Any], pack_dir: Path | None = None) -> None:
    """按现有动作重算 states：删了哪段，引用它的状态就落到 idle，不留死链。"""
    anims = manifest.get("animations") or []
    fams: dict[str, dict] = {}
    for a in anims:
        fams.setdefault(_anim_family(str(a.get("id") or "")), a)
    states: dict[str, str] = {}
    labels: dict[str, str] = {}
    for state, keys in _STATE_KEYWORDS:
        for fam, a in fams.items():
            blob = (fam + " " + str(a.get("name") or "") + " " + str(a.get("category") or "")).lower()
            if any(str(k).lower() in blob for k in keys):
                states[state] = str(a.get("file") or "")
                labels[state] = str(a.get("name") or fam)
                break
    idle = states.get("idle") or ""
    if not idle:
        for fam, a in fams.items():
            if any(k in fam.lower() for k in ("idle", "breath", "stand", "待机", "呼吸")):
                idle = str(a.get("file") or "")
                break
    fallback = idle or _longest_anim_file(manifest, pack_dir)
    if not fallback:
        manifest["states"] = {}
        manifest["state_labels"] = {}
        return
    for state, label in STATE_LABELS.items():
        states.setdefault(state, fallback)
        labels.setdefault(state, label)
    manifest["states"] = states
    manifest["state_labels"] = labels


def list_animations(pack_id: str) -> dict[str, Any]:
    """给"动作管理"面板用：这个形象里现在有哪些动作/图片，各多大。"""
    d, m = _pack_manifest(pack_id)
    items = []
    for a in m.get("animations") or []:
        rel = str(a.get("file") or "")
        if not rel:
            continue
        p = d / rel
        items.append({
            "id": str(a.get("id") or ""),
            "name": str(a.get("name") or a.get("id") or rel),
            "file": rel,
            "url": f"/petpacks/{d.name}/{rel}",
            "category": str(a.get("category") or ""),
            "type": str(a.get("type") or ("image" if p.suffix.lower() in IMAGE_EXT else "video")),
            "bytes": p.stat().st_size if p.is_file() else 0,
            "exists": p.is_file(),
        })
    # 按分类、再按名字排，面板里看着有秩序
    items.sort(key=lambda x: (x["category"].lower(), x["name"].lower()))
    return {
        "ok": True,
        "pack": {"id": d.name, "name": str(m.get("name") or d.name)},
        "count": len(items),
        "items": items,
        "states": len(m.get("states") or {}),
    }


def save_bindings(pack_id: str, bindings: dict[str, str]) -> dict[str, Any]:
    """保存点击触发绑定（2026-12-12）。

    存 manifest 的 state_bindings，不写 states —— _rebuild_states() 会把 states
    重算并覆盖；绑定是独立的叠加层。只允许四个槽：头/身/尾/双击。
    """
    d, m = _pack_manifest(pack_id)
    slots = ("head", "body", "tail", "dbl")
    files = {str(a.get("file") or "").replace("\\", "/") for a in (m.get("animations") or [])}
    ids = {str(a.get("id") or "") for a in (m.get("animations") or [])}
    states = m.get("states") or {}
    clean: dict[str, str] = {}
    for slot in slots:
        raw = str((bindings or {}).get(slot) or "").strip()
        if not raw:
            clean[slot] = ""
            continue
        if raw.startswith("state:"):
            if raw[6:] not in states:
                raise PetPackError("这个内置状态不在形象里，换一个动作。")
        elif raw.startswith("file:"):
            rel = raw[5:].replace("\\", "/").lstrip("/")
            if rel not in files:
                raise PetPackError("这段动作已经不在形象里了，重新选一个。")
            raw = "file:" + rel
        elif raw.startswith("anim:"):
            if raw[5:] not in ids:
                raise PetPackError("这段动作已经不在形象里了，重新选一个。")
        else:
            raise PetPackError("绑定格式不对。")
        clean[slot] = raw
    m["state_bindings"] = clean
    _save_manifest(d, m)
    return {"ok": True, "bindings": clean}


def _pack_target(d: Path, rel: str) -> Path | None:
    """把 manifest 里的相对路径解析为包内文件；K631 防 ../ 与符号链接逃逸出包目录。"""
    try:
        raw = str(rel or "").replace("\\", "/").lstrip("/")
        if not raw or ".." in Path(raw).parts or Path(raw).is_absolute():
            return None
        base = d.resolve()
        target = (base / raw).resolve()
        if base not in target.parents:
            return None
        return target
    except Exception:
        return None


def delete_animations(pack_id: str, files: list[str]) -> dict[str, Any]:
    """删掉指定的动作文件（连同同名 mp4 预览），并把 manifest/状态一起修好。

    K631：只允许动包目录内的文件；先暂存改名→保存 manifest→再真正删除，
    中途失败可回滚，不会出现 manifest 还指着已删文件或部分删除的半残状态。
    """
    import uuid as _uuid

    d, m = _pack_manifest(pack_id)
    if not files:
        raise PetPackError("没选要删的动作。")
    anims = m.get("animations") or []
    keep, removed = [], []
    wanted = {str(f).replace("\\", "/").lstrip("/") for f in files}
    for a in anims:
        rel = str(a.get("file") or "").replace("\\", "/")
        if rel in wanted:
            removed.append(rel)
        else:
            keep.append(a)
    if not removed:
        raise PetPackError("这些动作不在这个形象里，可能已经删过了。")
    if not keep:
        raise PetPackError("至少要留一段动作，否则这个形象就空了。")
    targets: list[tuple[str, Path]] = []
    for rel in removed:
        fp = _pack_target(d, rel)
        if fp is None:
            raise PetPackError(f"动作路径不合法：{rel}")
        targets.append((rel, fp))
        mp4 = _pack_target(d, str(Path(rel).with_suffix(".mp4")))
        if mp4 is not None and mp4 != fp:
            targets.append((str(Path(rel).with_suffix(".mp4")), mp4))
    staged: list[tuple[Path, Path]] = []
    try:
        for rel, fp in targets:
            if not fp.exists():
                continue
            tmp = fp.with_name(fp.name + ".del-" + _uuid.uuid4().hex[:8])
            os.replace(fp, tmp)
            staged.append((fp, tmp))
    except OSError as e:
        for orig, tmp in reversed(staged):
            try:
                os.replace(tmp, orig)
            except OSError:
                pass
        raise PetPackError(f"删不掉动作文件（{e}），可能正被播放，关掉窗口再试。")
    try:
        m["animations"] = keep
        # 删掉的动作如果还被点击绑定引用，槽位清空，避免点上去指向不存在的文件。
        sb = m.get("state_bindings")
        if isinstance(sb, dict):
            removed_ids = {str(a.get("id") or "") for a in anims if str(a.get("file") or "").replace("\\", "/") in removed}
            for slot, raw in list(sb.items()):
                val = str(raw or "")
                rel = val[5:].replace("\\", "/").lstrip("/") if val.startswith("file:") else ""
                aid = val[5:] if val.startswith("anim:") else ""
                if (rel and rel in removed) or (aid and aid in removed_ids):
                    sb[slot] = ""
        _rebuild_states(m, d)
        _save_manifest(d, m)
    except Exception as e:
        for orig, tmp in reversed(staged):
            try:
                os.replace(tmp, orig)
            except OSError:
                pass
        if isinstance(e, PetPackError):
            raise
        raise PetPackError(f"保存形象配置失败，动作没有删：{e}")
    for _orig, tmp in staged:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True, "removed": removed, "left": len(keep), "states": m.get("states") or {}}


def add_animations(pack_id: str, uploads: list[tuple[str, bytes]]) -> dict[str, Any]:
    """往这个形象里加动作/图片：文件名当动作名，自动猜分类，跟现有动作一起轮播。

    K631：先整体校验（格式/单文件 60MB/总数 MAX_FILES/总大小 MAX_BYTES）再落盘；
    任何一步失败回滚已写文件，不留孤儿文件。
    """
    d, m = _pack_manifest(pack_id)
    if not uploads:
        raise PetPackError("没收到要加的文件。")
    anims = list(m.get("animations") or [])
    used = {str(a.get("file") or "").replace("\\", "/") for a in anims}
    accepted: list[tuple[str, str, bytes]] = []
    for fname, data in uploads:
        fname = str(fname or "")
        ext = Path(fname).suffix.lower()
        if ext not in MEDIA_EXT:
            continue
        if len(data) > 60 * 1024 * 1024:
            raise PetPackError(f"{fname} 超过 60MB，太大了，压一压再加。")
        accepted.append((fname, ext, data))
    if not accepted:
        raise PetPackError("这些文件都不是支持的格式（webm/mp4/gif/png/jpg/webp）。")
    if len(anims) + len(accepted) > MAX_FILES:
        raise PetPackError(f"动作数量超过上限（最多 {MAX_FILES} 个），先删几段再加。")
    existing_bytes = 0
    try:
        for p in d.rglob("*"):
            if p.is_file():
                existing_bytes += p.stat().st_size
    except OSError:
        existing_bytes = 0
    incoming_bytes = sum(len(data) for _f, _e, data in accepted)
    if existing_bytes + incoming_bytes > MAX_BYTES:
        raise PetPackError(f"形象包总大小超过上限（{MAX_BYTES // (1024 * 1024)}MB），先删几段再加。")
    planned: list[tuple[str, str, str, bytes]] = []
    for fname, ext, data in accepted:
        stem = re.sub(r"[^\w\-.\u4e00-\u9fff]+", "_", Path(fname).stem)[:60] or "anim"
        base = stem
        n = 2
        while True:
            rel = f"animations/{stem}{ext}"
            if rel not in used and not (d / rel).exists():
                break
            stem = f"{base}_{n}"
            n += 1
        used.add(rel)
        planned.append((rel, stem, ext, data))
    written: list[Path] = []
    added: list[str] = []
    try:
        for rel, stem, ext, data in planned:
            target = d / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written.append(target)
            kind = "image" if ext in IMAGE_EXT else "video"
            # 分类沿用"用户加的"，动作池/巡游会把它当普通动作用
            anims.append({
                "id": stem,
                "name": stem,
                "category": "自定义",
                "file": rel,
                "type": kind,
                "loop": False,
            })
            added.append(rel)
        m["animations"] = anims
        _rebuild_states(m, d)
        _save_manifest(d, m)
    except Exception as e:
        for fp in written:
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
        if isinstance(e, PetPackError):
            raise
        raise PetPackError(f"保存动作失败：{e}")
    return {"ok": True, "added": added, "total": len(anims), "states": m.get("states") or {}}
