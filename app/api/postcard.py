"""明信片信箱（2026-12-01 用户设计）。

用户口径：
- 窗口顶部一个信箱按钮，点开看到一叠明信片，按时间倒序（新的在上）。
- 明信片是真实两面版式：一面风景图，一面写的字；能翻面。
- 风格可选：纯文字 / AI 生图 + 文字。
- 可下载。

生图默认按画面自动挑：纯风景先智谱（cogview-3-flash 免费档），美食、民俗物件和建筑地标先豆包
Seedream 5.5，最后百炼兜底；用户在信箱顶栏指定模型时只走指定那家。出图失败就降级成纯文字，
并在响应里说明。
"""
from __future__ import annotations

import base64
import html as _html
import io
import os
import random
import re
import shutil
import threading
import time
import uuid

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import db, settings_store
from ..config import config
from ..core.safe import log_exc as _log_exc, log_info as _log_info

router = APIRouter()

GLM_BASE = "https://open.bigmodel.cn/api/paas/v4"
GLM_IMG_MODEL = "cogview-3-flash"      # 免费档，实测 200
DASHSCOPE_BASE = "https://dashscope.aliyuncs.com/api/v1"
QWEN_IMG_MODEL = "wanx2.1-t2i-turbo"   # 百炼万相极速版，约 0.14 元/张
ARK_BASE = "https://ark.cn-beijing.volces.com/api/v3"
ARK_IMG_MODEL = "doubao-seedream-5-5-261028"   # 豆包 Seedream 5.5，实测 2K 横图，约 0.2 元/张
ARK_IMG_SIZE = "2K"
# 2026-12-02 用户口径：智谱风景最稳，先智谱；失败再豆包；百炼只做最后兜底，少用。
IMG_PROVIDERS = (("glm", "智谱"), ("ark", "豆包"), ("qwen", "百炼"))
# 明信片模型选择：信箱里只列“已配 Key、当前能调通”的模型；auto 保留按地点自动挑
IMG_MODEL_META = (
    {"id": "ark", "label": "豆包", "model": "Seedream 5.5"},
    {"id": "glm", "label": "智谱", "model": "CogView-3 Flash"},
    {"id": "qwen", "label": "百炼", "model": "万相 2.1 Turbo"},
)
IMG_MODEL_IDS = tuple(x["id"] for x in IMG_MODEL_META)

# 每张卡的估算成本（元）。只用于「今天花了多少」的估算展示，不是账单：
# 豆包 Seedream 5.5 约 0.2 元/张、百炼万相极速版约 0.14 元/张、智谱 CogView-3 Flash 免费档 0 元。
IMG_COST_YUAN = {"ark": 0.2, "qwen": 0.14, "glm": 0.0}
# 2026-12-09：同地点 7 天冷却撤掉。原来只有 8 个出行点，走一圈就会天天撞旧地点，
# 用户看到的是「旅行开着却连续 4 天没有明信片」。现在只保留「同一个地方同一天不重复」，
# 并在行为层尽量挑今天没去过的点，保证每天出门时都能寄出一张。
# 所有生图都带同一组负面词：明信片上不要人物、手、文字招牌、水印、相框、廉价特效
IMG_NEGATIVE = (
    "人物, 人脸, 人, 人影, 游客, 服务员, 厨师, 手, 人体, 文字, 汉字, 招牌, "
    "招牌字, 灯笼字, 霓虹字, 水印, 印章, 相框, 白边, 照片, 近景巨石, 大石头占满画面, "
    "卡通, 3D渲染, 塑料感, 过度饱和"
)
# 用户口径 2026-12-02：不要廉价动画/手绘绘本风；定成真实旅行摄影，轻胶片，颜色克制。
POSTCARD_STYLE = (
    "一张高级旅行摄影明信片，横版 3:2，真实自然光和真实材质，轻微胶片颗粒，"
    "构图干净、层次清楚，像旅行杂志跨页；色彩通透但不过饱和。"
    "不要卡通、不要动画电影感、不要手绘绘本、不要3D渲染、不要塑料感、不要过度可爱。"
)
FOOD_STYLE = (
    "一张高级美食摄影明信片，横版 3:2，真实食物质感和自然环境光，浅景深，"
    "桌面和餐具细节清楚，像旅行杂志美食页；不要卡通、不要插画、不要3D塑料感。"
)
OBJECT_STYLE = (
    "一张高级静物摄影明信片，横版 3:2，真实材质和自然光，轻微胶片颗粒，"
    "构图安静、留白干净，像旅行杂志专题页；不要卡通、不要插画、不要3D塑料感。"
)
IMG_SIZE = "1152x864"                  # 统一横版底片，落成真实明信片 148:100
IMG_SIZE_WIDE = "1152x864"
IMG_SIZE_MINI = "1152x864"             # 地址面那张小照片（4:3 小横图）
STAMP_SIZE = "864x1152"                # 邮票本身是竖票
WIDE_RATIO = 1.48

# 内置随包的备用邮票：谁也没勾"按地点换票"就用这张龙纹票，不花钱
STAMP_FALLBACK = "/assets/stamps/dragon.png"
# 这几枚已随包带上（之前生成的），地点撞上就直接用，不再重复生成
BUNDLED_STAMPS = {
    "qingdao": "/assets/stamps/qingdao.png",
    "huizhou": "/assets/stamps/huizhou.png",
    "guniu": "/assets/stamps/guniu.png",
    "jiangnan": "/assets/stamps/jiangnan.png",
}
# 内置票的名字：集邮册里每一枚都要有名字，不能只显示「内置票」。
BUNDLED_STAMP_NAMES = {
    "qingdao": "青岛·栈桥回澜",
    "huizhou": "徽州·牌坊旧梦",
    "guniu": "牯牛降·云海松涛",
    "jiangnan": "江南·水巷灯影",
}
STAMP_FALLBACK_NAME = "龙纹通用票"
# 2026-12-13：邮票不再固定一套「中国邮政·墨绿雕刻」。
# 每枚新票随机一种画法/主色，名字也从地点 + 意境词里起，不再所有票长一个样。
STAMP_STYLES = [
    ("单色凹版雕刻", "墨绿", "细密刻线，老邮票的凹版质感"),
    ("单色凹版雕刻", "赭红", "细密刻线，铁锈红单色印刷"),
    ("水彩淡彩", "靛蓝", "水彩晕染，留白多，清淡"),
    ("木刻版画", "暖棕", "木刻刀痕明显，粗粝有力"),
    ("工笔重彩", "石青", "工笔细描，石青石绿重彩"),
    ("复古铜版画", "深紫", "铜版画细线，旧纸底色"),
    ("剪纸风格", "朱红", "民间剪纸，红色块面"),
    ("铅笔素描", "灰蓝", "铅笔排线，安静克制"),
    ("丝网印刷", "橘金", "丝网套色，色块干净"),
    ("蜡笔手绘", "橄榄绿", "蜡笔颗粒感，温柔稚拙"),
]
STAMP_THEMES = ["晨光", "旧巷", "山海", "风物", "归途", "灯影", "潮声", "石阶", "远帆", "暮色", "微雨", "长街"]
STAMP_HEADERS = ["中国邮政", "小桌邮局", "POSTAGE", "远方来信"]
STAMP_VALUES = ["1.20", "1.50", "2.00", "0.80", "3.00"]

# 按地点挑邮票（前端 web/assets/stamps/*.png）
_STAMP_RULES = (
    (("青岛", "栈桥", "崂山", "八大关", "小青岛"), "qingdao"),
    (("徽州", "宏村", "西递", "歙县", "黄山", "婺源", "牌坊"), "huizhou"),
    (("牯牛降", "石台", "池州", "祁门", "黄山"), "guniu"),
    (("江南", "乌镇", "周庄", "同里", "西塘", "苏州", "杭州", "绍兴", "三河"), "jiangnan"),
)


def _stamp_key(place: str, title: str) -> str:
    """地点命中内置那几枚就返回 key；认不出返回 ""（交给生成或备用票）。"""
    s = f"{place}{title}"
    for kws, key in _STAMP_RULES:
        if any(k in s for k in kws):
            return key
    return ""



def _ensure_table() -> None:
    try:
        conn = db.get_conn()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS postcards("
            "id TEXT PRIMARY KEY, place TEXT, title TEXT, body TEXT, style TEXT, "
            "image TEXT, created_at INTEGER, session_id TEXT)"
        )
        for col in ("img_w INTEGER", "img_h INTEGER", "stamp TEXT", "mini TEXT", "stamp_img TEXT",
                    "stamp_name TEXT", "stamp_style TEXT",
                    "ref_image TEXT", "ref_from TEXT", "ref_desc TEXT", "is_auto INTEGER DEFAULT 0",
                    "cost_yuan REAL DEFAULT 0"):
            try:
                conn.execute("ALTER TABLE postcards ADD COLUMN " + col)
            except Exception:
                pass
        conn.commit()
    except Exception as _exc:
        _log_exc("postcard.ensure_table", _exc)


_MEDIA_STATE = {"dir": "", "migrated": False}
_SWEEP_AT = {"ts": 0.0}


def _default_media_root() -> str:
    """明信片图存哪：默认跟记忆库同一个 data 目录下的 postcards/。

    2026-12-13 用户口径：所有数据都放回「记忆那边那个总文件夹」，
    不再单独甩到 D 盘；换机器/换保存位置时，明信片和邮票必须跟着记忆库一起走。
    """
    try:
        return os.path.join(str(config.data_dir), "postcards")
    except Exception:  # noqa: BLE001
        return os.path.join(os.path.expanduser("~"), "DeskPetMedia", "postcards")


def _old_media_dir() -> str:
    """老位置：和记忆库同一个 data 目录下的 postcards/（现在的默认位置）。"""
    return os.path.join(os.path.dirname(config.db_path), "postcards")


def _legacy_media_roots() -> list[str]:
    """旧版本可能把图放在这些地方：统一的 D/E 盘目录、用户目录兜底。

    注意：只有「真正的用户数据目录」才允许去扫 D/E 盘。
    开发/隔离测试把 data_dir 指到临时目录时，绝不能把用户真实明信片搬走。
    """
    try:
        real_home = os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "DeskPet")
        under_real = _norm_path(config.data_dir).startswith(_norm_path(real_home))
    except Exception:  # noqa: BLE001
        under_real = False
    if not under_real:
        return []
    out = []
    for drive in ("D", "E", "F"):
        if os.path.isdir(drive + ":\\"):
            out.append(os.path.join(drive + ":\\", "DeskPetData", "postcards"))
    out.append(os.path.join(os.path.expanduser("~"), "DeskPetMedia", "postcards"))
    return out


def _norm_path(p: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:  # noqa: BLE001
        return p or ""


def _legacy_default_dir(p: str) -> bool:
    """是不是旧版默认的「D/E 盘 DeskPetData\\postcards」。"""
    n = _norm_path(p)
    if not n:
        return False
    for drive in ("D", "E", "F"):
        if n == _norm_path(os.path.join(drive + ":\\", "DeskPetData", "postcards")):
            return True
    return False


def reset_media_state() -> None:
    """换过总数据目录后让 _img_dir() 重新算，并重新扫一遍旧图。"""
    _MEDIA_STATE["dir"] = ""
    _MEDIA_STATE["migrated"] = False


def _move_tree(src: str, dst: str) -> int:
    """把 src 里的文件搬到 dst（目标已有同名的不覆盖），返回搬了几份。"""
    moved = 0
    if os.path.abspath(src) == os.path.abspath(dst) or not os.path.isdir(src):
        return 0
    for name in os.listdir(src):
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        if os.path.isdir(s):
            os.makedirs(d, exist_ok=True)
            moved += _move_tree(s, d)
            try:
                os.rmdir(s)
            except OSError:
                pass
        elif not os.path.exists(d):
            try:
                shutil.move(s, d)
                moved += 1
            except OSError as _exc:  # noqa: BLE001
                _log_exc("postcard.media_move", _exc)
    return moved


def _img_dir() -> str:
    raw = ""
    try:
        raw = str(settings_store.get("postcard.dir", "") or "").strip()
    except Exception:  # noqa: BLE001
        raw = ""
    # 旧版默认目录（D/E:\DeskPetData\postcards）不再当成用户自定义：
    # 统一迁回记忆库旁边，避免「记忆在 C、图在 D」这种一半一半的存法。
    if raw and _legacy_default_dir(raw):
        raw = ""
    old = _MEDIA_STATE.get("dir") or ""
    d = os.path.abspath(raw or _default_media_root())
    os.makedirs(d, exist_ok=True)
    if old and _norm_path(old) != _norm_path(d):
        # 用户在设置里换了目录：旧图跟着搬，不能只改指针
        n = _move_tree(old, d)
        if n:
            _log_info("postcard.media_moved", detail=f"{n} 份 {old} -> {d}")
    _MEDIA_STATE["dir"] = d
    if not _MEDIA_STATE["migrated"]:
        _MEDIA_STATE["migrated"] = True
        # 先把老 data 目录里的 postcards 搬回来（旧版把图放过 D 盘，也放过 data 下）
        for src in [_old_media_dir()] + _legacy_media_roots():
            if not src or _norm_path(src) == _norm_path(d):
                continue
            n = _move_tree(src, d)
            if n:
                _log_info("postcard.media_moved", detail=f"{n} 份 {src} -> {d}")
    return d


def _to_webp(path: str, quality: int = 92, max_side: int = 2048) -> str:
    """落盘的图压成 WebP（2K 主图约 4.9 MB -> 350 KB），失败就原样返回文件名。"""
    try:
        from PIL import Image  # noqa: PLC0415

        base = os.path.basename(path)
        with Image.open(path) as im:
            im = im.convert("RGB")
            if max_side and max(im.size) > max_side:
                im.thumbnail((max_side, max_side), Image.LANCZOS)
            name = os.path.splitext(base)[0] + ".webp"
            out = os.path.join(os.path.dirname(path), name)
            im.save(out, "WEBP", quality=quality, method=4)
        if os.path.abspath(out) != os.path.abspath(path):
            try:
                os.remove(path)
            except OSError:
                pass
        return name
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.to_webp", _exc)
        return os.path.basename(path)


def _media_type(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif"}.get(ext, "image/png")


def sweep_orphans(dry_run: bool = False, min_age_s: int = 600) -> dict:
    """删掉没被任何明信片引用的图（重生成/中断留下的），返回 {count, freed, errors}。

    min_age_s：太新的文件可能是正在出图的活，先别动。
    """
    out = {"count": 0, "freed": 0, "errors": 0, "dir": ""}
    try:
        _ensure_table()
        rows = db.get_conn().execute("SELECT image, mini, stamp_img, ref_image FROM postcards").fetchall()
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.sweep_query", _exc)
        return out
    keep = set()
    for r in rows:
        for v in r:
            if v:
                keep.add(os.path.basename(str(v)))
    now = time.time()
    for base in (_img_dir(), _ref_dir()):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            p = os.path.join(base, name)
            if not os.path.isfile(p) or name in keep:
                continue
            try:
                if now - os.path.getmtime(p) < min_age_s:
                    continue
                size = os.path.getsize(p)
            except OSError:
                continue
            out["count"] += 1
            out["freed"] += size
            if not dry_run:
                try:
                    os.remove(p)
                except OSError:
                    out["errors"] += 1
    out["dir"] = _img_dir()
    return out


def _sweep_quietly(force: bool = False) -> None:
    """每小时最多扫一次孤儿图，别在列表接口里反复 I/O。"""
    now = time.time()
    if not force and now - _SWEEP_AT["ts"] < 3600:
        return
    _SWEEP_AT["ts"] = now
    try:
        res = sweep_orphans()
        if res.get("count"):
            _log_info("postcard.sweep", detail=f"清 {res['count']} 张 / {res['freed'] // 1024 // 1024} MB")
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.sweep", _exc)


def _glm_key() -> str:
    try:
        return str(settings_store.get("llm.api_key.glm", "") or "").strip()
    except Exception:
        return ""


def _key_of(pid: str) -> str:
    """生图用的 Key：设置里填了优先用；没填就读 config.yaml 里的 provider Key。"""
    try:
        s = str(settings_store.get(f"llm.api_key.{pid}", "") or "").strip()
        if s:
            return s
    except Exception:
        pass
    try:
        p = (config.llm_providers or {}).get(pid) or {}
        k = str(p.get("api_key") or "").strip()
        if k:
            return k
    except Exception:
        pass
    try:
        # 兼容老配置：全局 llm.api_key 只给当前 active provider 用
        act = str(config.llm_active or "").strip()
        if act.startswith(pid + ":"):
            return str(config.llm_api_key or "").strip()
    except Exception:
        pass
    return ""


def _enabled() -> bool:
    """设置里「旅行时寄明信片」开着才自动寄。"""
    try:
        v = settings_store.get("postcard.enabled", False)
    except Exception:
        return False
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _travel_enabled() -> bool:
    """信箱顶栏的「允许它出门旅行」开关；读不到按默认开。"""
    try:
        from ..core.travel import enabled as _te

        return bool(_te())
    except Exception:  # noqa: BLE001
        return True


def _daily_limit() -> int:
    """每天自动寄几张：设置里 1/2/3，默认 1。"""
    try:
        v = int(str(settings_store.get("postcard.daily_limit", 1) or 1).strip())
    except Exception:
        v = 1
    return max(1, min(v, 3))


def _daily_used() -> int:
    """今天已经自动寄了几张（手动在信箱里点的不算）。"""
    try:
        _ensure_table()
        day0 = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) * 1000)
        row = db.get_conn().execute(
            "SELECT COUNT(*) AS n FROM postcards WHERE is_auto=1 AND created_at>=?", (day0,)
        ).fetchone()
        return int(row["n"]) if row else 0
    except Exception:  # noqa: BLE001
        return 0


def _today_total() -> int:
    """今天一共生成了几张（自动 + 手动都算）。

    2026-12-03：用户要看「今天累计生成次数」，而 `_daily_used` 只数自动的
    （那是每日上限的计数口径），两个数不一样，得分开给。
    """
    try:
        _ensure_table()
        day0 = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) * 1000)
        row = db.get_conn().execute(
            "SELECT COUNT(*) AS n FROM postcards WHERE created_at>=?", (day0,)
        ).fetchone()
        return int(row["n"]) if row else 0
    except Exception:  # noqa: BLE001
        return 0


def _interval_days() -> int:
    """隔几天才自动寄一张：设置里 1/3/7/14，默认 1 天一张。"""
    try:
        v = int(str(settings_store.get("postcard.interval_days", 1) or 1).strip())
    except Exception:  # noqa: BLE001
        v = 1
    return max(1, min(v, 30))


def _last_auto_at() -> int:
    """上一张自动寄出的时间戳（毫秒）；没有就 0。手动寄的不算。"""
    try:
        _ensure_table()
        row = db.get_conn().execute(
            "SELECT MAX(created_at) AS t FROM postcards WHERE is_auto=1"
        ).fetchone()
        return int(row["t"]) if row and row["t"] else 0
    except Exception:  # noqa: BLE001
        return 0


def _interval_ok(now_ms: int | None = None) -> bool:
    """离上一张自动明信片够不够间隔；一张没寄过就算够。

    2026-12-03：原来只按「每天最多几张」控，一天里每到一个地方就寄一张，太勤。
    现在先看间隔（1/3/7/14 天），再看当天硬上限。
    """
    n = _interval_days()
    if n <= 1:
        return True
    last = _last_auto_at()
    if not last:
        return True
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    return (now - last) >= n * 86400 * 1000


def _cost_today() -> float:
    """今天寄出的明信片，按模型单价估算花了多少钱（元）。"""
    try:
        _ensure_table()
        day0 = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) * 1000)
        row = db.get_conn().execute(
            "SELECT COALESCE(SUM(cost_yuan), 0) AS c FROM postcards WHERE created_at>=?", (day0,)
        ).fetchone()
        return float(row["c"]) if row else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _cost_total() -> float:
    """所有明信片的估算总花费（元）。"""
    try:
        _ensure_table()
        row = db.get_conn().execute(
            "SELECT COALESCE(SUM(cost_yuan), 0) AS c FROM postcards"
        ).fetchone()
        return float(row["c"]) if row else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _selected_provider() -> str:
    """用户在信箱里选的生图模型；auto=按地点自动挑。"""
    try:
        p = str(settings_store.get("postcard.provider", "auto") or "auto").strip().lower()
    except Exception:
        return "auto"
    return p if p in IMG_MODEL_IDS else "auto"


def _available_models() -> list[dict]:
    """只返回当前配了 Key 的模型；没有 Key 的厂家不在下拉里出现。"""
    out = []
    for item in IMG_MODEL_META:
        if _key_of(item["id"]):
            out.append(dict(item))
    return out


def _as_bool(v, default: bool = False) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def _with_mini_setting() -> bool:
    try:
        return _as_bool(settings_store.get("postcard.with_mini", False), False)
    except Exception:
        return False


def _stamp_mode_setting() -> str:
    try:
        v = str(settings_store.get("postcard.stamp_mode", "generic") or "generic").strip().lower()
    except Exception:
        return "generic"
    return v if v in ("generic", "place") else "generic"


def _config_payload() -> dict:
    models = _available_models()
    cur = _selected_provider()
    # 之前选的模型 Key 被删了，就回到 auto，避免下次寄卡静默变成纯文字
    if cur != "auto" and cur not in {m["id"] for m in models}:
        cur = "auto"
    return {
        "provider": cur,
        "with_mini": _with_mini_setting(),
        "stamp_mode": _stamp_mode_setting(),
        "enabled": _enabled(),
        "travel_enabled": _travel_enabled(),
        "daily_limit": _daily_limit(),
        "daily_used": _daily_used(),
        "today_total": _today_total(),
        "interval_days": _interval_days(),
        "last_auto_at": _last_auto_at(),
        "cost_today": round(_cost_today(), 3),
        "cost_total": round(_cost_total(), 3),
        "dir": _img_dir(),
        "models": models,
    }


def _save_remote(url: str, ratio: float = 0.0) -> str:
    """把远端图下载落盘（文件名仍用 .png，内容可能是 jpeg，前端按浏览器嗅探走）。"""
    img = httpx.get(url, timeout=90, follow_redirects=True)
    if img.status_code >= 400 or not img.content:
        return ""
    name = f"{uuid.uuid4().hex[:12]}.png"
    path = os.path.join(_img_dir(), name)
    with open(path, "wb") as f:
        f.write(img.content)
    if ratio:
        _crop_ratio(path, ratio)
    return name


def _bailian_image(prompt: str, ratio: float = 0.0, negative: str = IMG_NEGATIVE) -> str:
    """百炼万相：异步任务，先建任务再轮询。同一把百炼 Key 就能调，约 0.14 元/张。"""
    key = _key_of("qwen")
    if not key:
        return ""
    try:
        r = httpx.post(
            DASHSCOPE_BASE.rstrip("/") + "/services/aigc/text2image/image-synthesis",
            headers={
                "Authorization": f"Bearer {key}",
                "X-DashScope-Async": "enable",
                "Content-Type": "application/json",
            },
            json={
                "model": QWEN_IMG_MODEL,
                "input": {"prompt": prompt, "negative_prompt": negative or ""},
                "parameters": {"size": "1280*720", "n": 1, "prompt_extend": False},
            },
            timeout=60,
        )
        if r.status_code >= 400:
            _log_info("postcard.qwen_http", detail=f"HTTP {r.status_code}: {r.text[:160]}")
            return ""
        task_id = ((r.json().get("output") or {}).get("task_id")) or ""
        if not task_id:
            return ""
        for _ in range(30):
            time.sleep(3)
            q = httpx.get(
                DASHSCOPE_BASE.rstrip("/") + f"/tasks/{task_id}",
                headers={"Authorization": f"Bearer {key}"},
                timeout=30,
            )
            if q.status_code >= 400:
                continue
            out = q.json().get("output") or {}
            st = str(out.get("task_status") or "")
            if st == "SUCCEEDED":
                rs = out.get("results") or [{}]
                url = (rs[0] or {}).get("url") or ""
                return _save_remote(url, ratio) if url else ""
            if st in ("FAILED", "CANCELED", "UNKNOWN"):
                _log_info("postcard.qwen_task", detail=f"{st}: {str(out)[:160]}")
                return ""
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.qwen", exc)
        return ""


def _ark_image(prompt: str, size: str, ratio: float = 0.0) -> str:
    """豆包 Seedream 5.5：和智谱同构的 /images/generations，2K 输出。"""
    key = _key_of("ark")
    if not key:
        return ""
    try:
        r = httpx.post(
            ARK_BASE.rstrip("/") + "/images/generations",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": ARK_IMG_MODEL,
                "prompt": prompt,
                "size": ARK_IMG_SIZE,
                "response_format": "url",
                "watermark": False,
            },
            timeout=180,
        )
        if r.status_code >= 400:
            _log_info("postcard.ark_http", detail=f"HTTP {r.status_code}: {r.text[:160]}")
            return ""
        url = ((r.json().get("data") or [{}])[0] or {}).get("url") or ""
        return _save_remote(url, ratio) if url else ""
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.ark", exc)
        return ""


def _gen_any(prompt: str, size: str, ratio: float = 0.0, negative: str = IMG_NEGATIVE,
             glm_prompt: str = "", providers=None) -> tuple[str, str]:
    """按给定顺序挑第一个能出图的，返回 (文件名, 厂家中文名)。"""
    for pid, label in (providers or IMG_PROVIDERS):
        if not _key_of(pid):
            continue
        if pid == "glm":
            # 智谱免费档吃短句；完整规范提示词会让它把“旅行明信片”画成城市航拍
            name = _glm_image(glm_prompt or prompt, size, ratio)
        elif pid == "qwen":
            name = _bailian_image(prompt, ratio, negative=negative)
        else:
            name = _ark_image(prompt, size, ratio)
        if name:
            return name, label
    return "", ""


DEFAULT_CITY = "安徽省合肥市"
DEFAULT_ZIP = "230000"
DEFAULT_NAME = "林青禾"

ZIP_CACHE_KEY = "postcard.zip_cache"   # 内部键，不在设置页露出来
ZIP_RETRY_SEC = 600                    # 查失败十分钟后再试，别每次开信箱都卡一下


def _geo_tokens(addr: str) -> list:
    """从地址里挑地名：区/县/市这类行政名，越具体排越前。"""
    import re

    t = (addr or "").replace(" ", "")
    found = re.findall(r"[\u4e00-\u9fa5]{2,4}(?:新区|区|县|旗|市)", t)
    # 去掉「省」「自治区」把名字带歪的情况，按长度倒序（区县级名字一般更长更具体）
    out = []
    for x in found:
        if x.endswith(("省", "自治区")):
            continue
        if x not in out:
            out.append(x)
    out.sort(key=lambda s: (0 if s.endswith(("区", "县", "旗", "新区")) else 1, -len(s)))
    return out


def _zip_online(addr: str) -> str:
    """上网搜一次这个地址的邮编，大致对就行（2026-12-01 用户：不用那么精确）。

    取「市」这一级的码：搜回来的数字里优先挑 …000 结尾的那种（合肥 230000、芜湖 241000），
    没有就挑出现最多的；一个都搜不到返回 ""，交给调用方退默认值。
    """
    key = _glm_key()
    if not key:
        return ""
    import re

    city = ""
    for t in _geo_tokens(addr):
        if t.endswith("市"):
            city = t
            break
    query = (city or re.sub(r"[0-9]+号.*", "", addr)).strip() + " 邮政编码"
    try:
        r = httpx.post(
            GLM_BASE.rstrip("/") + "/web_search",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"search_engine": "search_std", "search_query": query, "count": 6},
            timeout=20,
        )
        if r.status_code >= 400:
            _log_info("postcard.zip_search_http", detail=f"HTTP {r.status_code}: {r.text[:120]}")
            return ""
        snippets = [str(it.get("content") or "") for it in (r.json().get("search_result") or [])]
        votes = {}
        for c in snippets:
            for z in re.findall(r"[1-9]\d{5}", c):
                votes[z] = votes.get(z, 0) + 1
        if not votes:
            return ""
        city_level = {z: n for z, n in votes.items() if z.endswith("000")}
        pool = city_level or votes
        return max(pool.items(), key=lambda kv: (kv[1], -len(kv[0])))[0]
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.zip_search", _exc)
        return ""


def _zip_of(text: str) -> str:
    """邮编：按地址联网搜一次，结果记在设置里；地址没变就不再搜。搜不到退 230000。"""
    import json

    addr = (text or "").replace(" ", "") or DEFAULT_CITY
    try:
        cache = json.loads(str(settings_store.get(ZIP_CACHE_KEY, "") or "{}") or "{}")
    except Exception:  # noqa: BLE001
        cache = {}
    if isinstance(cache, dict) and cache.get("addr") == addr and cache.get("zip"):
        if cache.get("src") == "web":
            return str(cache["zip"])
        if time.time() - float(cache.get("at") or 0) < ZIP_RETRY_SEC:
            return str(cache["zip"])
    got = _zip_online(addr)
    zip_ = got or DEFAULT_ZIP
    try:
        settings_store.set(ZIP_CACHE_KEY, json.dumps(
            {"addr": addr, "zip": zip_, "src": "web" if got else "default", "at": int(time.time())},
            ensure_ascii=False))
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.zip_cache", _exc)
    return zip_


def _my_address() -> dict:
    """背面收件地址：来自设置（地址 + 称呼），邮编按地址上网搜。

    - `postcard.address`：收件地址，可写多行或多段
    - `user_nickname`：用户在聊天里让它记住的叫法；没记住就用默认名字
    - 邮编：`_zip_of()` 按地址联网搜一次并缓存，用户不用填
    """
    from .. import settings_store

    def _g(k, d=""):
        try:
            v = settings_store.get(k, d)
            return str(v or "").strip()
        except Exception:  # noqa: BLE001
            return d

    import re

    addr = _g("postcard.address", "") or DEFAULT_CITY
    zip_ = _zip_of(addr)
    name = _g("user_nickname", "") or DEFAULT_NAME
    name = re.sub(r"\s+", "", name)[:12] or DEFAULT_NAME

    # 地址最多两行：先按换行/逗号这类硬分隔切；只有一段就找「区/县/路/街」这类自然断点
    segs = [x.strip() for x in re.split(r"[\n，,;；]+", addr) if x.strip()]
    if len(segs) >= 2:
        lines = [segs[0], "".join(segs[1:])][:2]
    else:
        one = segs[0] if segs else addr.strip()
        cut = -1
        if len(one) > 14:
            for ch in ("区", "县", "镇"):
                pos = one.find(ch)
                if pos >= 4 and len(one) - pos - 1 >= 4:
                    cut = pos + 1
                    break
            if cut < 0:
                for ch in ("路", "街", "道"):
                    pos = one.rfind(ch)
                    if pos >= 3:
                        cut = pos + 1
                        break
            if cut < 0:
                cut = (len(one) + 1) // 2
        lines = [one] if cut <= 0 else [one[:cut], one[cut:]]
    lines = [ln.strip() for ln in lines if ln.strip()]
    return {"zip": zip_, "lines": lines + [f"{name} 收"], "name": name}


def _file_in(name: str, base: str) -> bool:
    """只认 base 目录下的单层文件名：绝对路径、../、子目录一律不认。"""
    try:
        n = str(name or "")
        if not n or "/" in n or "\\" in n or n in (".", ".."):
            return False
        base_abs = os.path.abspath(base)
        p = os.path.abspath(os.path.join(base_abs, n))
        if os.path.commonpath([base_abs, p]) != base_abs:
            return False
        return os.path.isfile(p)
    except Exception:  # noqa: BLE001
        return False


def _row(r) -> dict:
    d = dict(r)
    img_dir = _img_dir()
    ref_dir = _ref_dir()
    db_image = str(d.get("image") or "")
    db_mini = str(d.get("mini") or "")
    db_stamp = str(d.get("stamp_img") or "")
    image_ok = _file_in(db_image, img_dir)
    mini_ok = _file_in(db_mini, img_dir)
    stamp_ok = _file_in(db_stamp, img_dir)
    ref_ok = _file_in(d.get("ref_image") or "", ref_dir)
    d["has_image"] = bool(image_ok)
    d["image_missing"] = bool(db_image) and not image_ok
    d["mini_missing"] = bool(db_mini) and not mini_ok
    d["stamp_missing"] = bool(db_stamp) and not stamp_ok
    d["image_url"] = f"/api/postcards/{d['id']}/image?v={d.get('created_at') or 0}" if image_ok else ""
    d["mini_url"] = f"/api/postcards/{d['id']}/mini?v={d.get('created_at') or 0}" if mini_ok else ""
    d["ref_url"] = f"/api/postcards/{d['id']}/ref?v={d.get('created_at') or 0}" if ref_ok else ""
    d["ref_desc"] = d.get("ref_desc") or ""
    d["ref_from"] = d.get("ref_from") or ""
    key = d.get("stamp") or ""
    if key in BUNDLED_STAMPS:
        d["stamp_url"] = BUNDLED_STAMPS[key]
        d["stamp_fallback"] = False
        d["stamp_name"] = d.get("stamp_name") or BUNDLED_STAMP_NAMES.get(key, "内置纪念票")
    elif stamp_ok:
        d["stamp_url"] = f"/api/postcards/{d['id']}/stamp?v={d.get('created_at') or 0}"
        d["stamp_fallback"] = False
        d["stamp_name"] = d.get("stamp_name") or ((d.get("place") or "路上") + "·纪念票")
    else:
        # 自定义地点票的文件不在了：别给前端一个 404 的 img，
        # 先按地点退回内置票（青岛/徽州/牯牛降/江南），认不出再用龙纹票。
        fallback_key = _stamp_key(d.get("place") or "", d.get("title") or "")
        d["stamp_url"] = BUNDLED_STAMPS.get(fallback_key, STAMP_FALLBACK)
        d["stamp_fallback"] = True
        d["stamp_name"] = (BUNDLED_STAMP_NAMES.get(fallback_key) if fallback_key else "") or STAMP_FALLBACK_NAME
    d["stamp_style"] = d.get("stamp_style") or ""
    d["img_w"] = int(d.get("img_w") or 0)
    d["img_h"] = int(d.get("img_h") or 0)
    # 库里没记尺寸（或早期写失败）就现场量一遍：前端要按宽高比决定卡片是横还是竖
    if image_ok and (not d["img_w"] or not d["img_h"]):
        try:
            from PIL import Image  # noqa: PLC0415
            p = os.path.join(img_dir, db_image)
            if os.path.exists(p):
                with Image.open(p) as im:
                    d["img_w"], d["img_h"] = im.size
        except Exception as _exc:  # noqa: BLE001
            _log_exc("postcard.size_row", _exc)
    d["date"] = time.strftime("%Y-%m-%d", time.localtime(int((d.get("created_at") or 0) / 1000)))
    d["addr"] = _my_address()      # 收件地址/邮编跟着设置走，前端不再写死
    return d


def _glm_image(prompt: str, size: str, ratio: float = 0.0) -> str:
    """调智谱出一张图，落到本地，返回文件名；失败返回 ""。"""
    key = _glm_key()
    if not key:
        return ""
    try:
        r = httpx.post(
            GLM_BASE.rstrip("/") + "/images/generations",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": GLM_IMG_MODEL, "prompt": prompt, "size": size},
            timeout=120,
        )
        if r.status_code >= 400:
            _log_info("postcard.gen_http", detail=f"HTTP {r.status_code}: {r.text[:120]}")
            return ""
        url = ((r.json().get("data") or [{}])[0] or {}).get("url") or ""
        if not url:
            return ""
        img = httpx.get(url, timeout=90, follow_redirects=True)
        if img.status_code >= 400 or not img.content:
            return ""
        name = f"{uuid.uuid4().hex[:12]}.png"
        path = os.path.join(_img_dir(), name)
        with open(path, "wb") as f:
            f.write(img.content)
        if ratio:
            # 智谱免费档常见：底部 AI 水印 + 四周白相框/角落小标；先切底，再收一圈边，最后落 148:100
            _cut_watermark(path, 0.078)
            _crop_frame(path, 0.035)
            _crop_ratio(path, ratio)
        return name
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.gen", exc)
        return ""


def _cut_watermark(path: str, frac: float = 0.078) -> None:
    """智谱出图右下角固定带 AI 水印，小图没有白条可盖，直接把底部一条裁掉。"""
    try:
        from PIL import Image  # noqa: PLC0415
        with Image.open(path) as im:
            w, h = im.size
            im.crop((0, 0, w, int(h * (1 - frac)))).save(path, "PNG", optimize=True)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.wm", _exc)


def _strip_std(g, box) -> float:
    """一小条（一行/一列）的灰度标准差；纯 PIL，不用 numpy（装机版把 numpy 排掉了）。"""
    try:
        from PIL import ImageStat  # noqa: PLC0415

        return float(ImageStat.Stat(g.crop(box)).stddev[0])
    except Exception:  # noqa: BLE001
        return 255.0


def _autotrim(path: str, tol: float = 8.0) -> None:
    """把模型自作主张画的白边/相框裁掉：找出"有画面变化"的最大矩形，外边一圈平的东西全切。

    智谱免费档时不时把风景画成"一张带白相纸、黑相框的照片"，直接套进明信片就是黑边。
    判据是整行/整列像素的标准差：留白和框边几乎是零方差，真画面不会。
    只依赖 PIL：先用缩略图找边界，再把坐标映射回原图，避免逐像素扫百万行。
    """
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(path) as im:
            g = im.convert("L")
            w, h = g.size
            if w < 40 or h < 40:
                return
            sw = 288
            sh = max(24, int(h * sw / w))
            small = g.resize((sw, sh))
            rows = [y for y in range(sh) if _strip_std(small, (0, y, sw, y + 1)) > tol]
            cols = [x for x in range(sw) if _strip_std(small, (x, 0, x + 1, sh)) > tol]
            if not rows or not cols:
                return
            y0 = int(rows[0] * h / sh)
            y1 = min(h, int((rows[-1] + 1) * h / sh))
            x0 = int(cols[0] * w / sw)
            x1 = min(w, int((cols[-1] + 1) * w / sw))
            # 只在"切掉的比例不超过 30%"时才动手，防止把正常构图裁秃
            if x0 > w * 0.3 or y0 > h * 0.3 or (w - x1) > w * 0.3 or (h - y1) > h * 0.3:
                return
            if (x0, y0, x1, y1) == (0, 0, w, h):
                return
            im.crop((x0, y0, x1, y1)).save(path, "PNG", optimize=True)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.trim", _exc)


def _crop_frame(path: str, frac: float = 0.022) -> bool:
    """模型爱给风景套一圈木框/相纸边：按固定一圈切掉（2.2%），比逐像素找边界稳。"""
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(path) as im:
            w, h = im.size
            im.crop((int(w * frac), int(h * frac), int(w * (1 - frac)), int(h * (1 - frac)))).save(
                path, "PNG", optimize=True)
        return True
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.frame", _exc)
        return False


def _crop_ratio(path: str, ratio: float) -> None:
    """把图裁成给定宽高比（居中裁），用来落成 148x100 的中国明信片比例。"""
    _crop_frame(path)          # 先固定切掉最外一圈：模型十张有八张会自带相框/相纸边
    _autotrim(path)            # 再按"有画面变化"的最大矩形收一遍白边
    try:
        from PIL import Image  # noqa: PLC0415
        with Image.open(path) as im:
            w, h = im.size
            cur = w / h
            if cur > ratio:            # 太宽 -> 裁左右
                nw = int(h * ratio)
                box = ((w - nw) // 2, 0, (w - nw) // 2 + nw, h)
            elif cur < ratio:          # 太高 -> 从顶部留，主要裁掉底下那条（顺手把右下角 AI 水印带出去）
                nh = int(w / ratio)
                box = (0, 0, w, nh)
            else:
                return
            im.crop(box).save(path, "PNG", optimize=True)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.crop", _exc)


def _edge_flat(path: str) -> bool:
    """外圈是不是一整条平的（相纸/相框那种）：是就说明模型画成了"照片的翻拍"。"""
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(path) as im:
            g = im.convert("L")
            w, h = g.size
            b = max(2, int(min(w, h) * 0.02))
            strips = (
                (0, 0, w, b), (0, h - b, w, h), (0, 0, b, h), (w - b, 0, w, h),
            )
            sds = [_strip_std(g, s) for s in strips]
        return sum(sds) / len(sds) < 12.0
    except Exception:  # noqa: BLE001
        return False


# ── 实景原型：先搜当地真实照片，看懂画面，再让模型照着改写 ──────────────────
# 用户口径（2026-12-01）：明信片要以当地标志景物/景色/特色为原型，可截取实景或搜当地
# 特色照片再 AI 改写，不许只拿地名让模型自己想象。
BING_IMG = "https://www.bing.com/images/search"
PHOTO_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
# 带水印/样图的图库站，别拿来做原型
_PHOTO_BAD_HOSTS = (
    "699pic", "588ku", "qiantucdn", "nipic", "16pic", "biguoke", "58pic",
    "tupian114", "photophoto", "ooopic", "veer", "gettyimages", "shutterstock",
    "dreamstime", "istockphoto", "zcool", "huitu",
)
_VISION_MODEL = "glm-4v-flash"


def _ref_dir() -> str:
    d = os.path.join(_img_dir(), "refs")
    os.makedirs(d, exist_ok=True)
    return d


def _bing_photo_urls(query: str, limit: int = 10) -> list[str]:
    """必应图片搜一批原图地址；按可下载性粗筛，跳过图库水印站。"""
    try:
        r = httpx.get(
            BING_IMG,
            params={"q": query, "first": 1, "count": 30, "qft": "+filterui:photo-photo"},
            headers={"User-Agent": PHOTO_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=18,
            follow_redirects=True,
        )
        if r.status_code >= 400:
            return []
        raw = re.findall(r'murl&quot;:&quot;(.*?)&quot;', r.text)
        out = []
        for u in raw:
            u = _html.unescape(u).strip()
            if not u.startswith("http") or not re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", u, re.I):
                continue
            host = u.split("/")[2].lower()
            if any(b in host for b in _PHOTO_BAD_HOSTS):
                continue
            if u not in out:
                out.append(u)
            if len(out) >= limit:
                break
        return out
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.bing", _exc)
        return []


def _download_photo(url: str) -> tuple[str, bytes]:
    """下载一张候选实景，过尺寸门槛后落到 refs/；失败返回 ("", b"")。"""
    try:
        r = httpx.get(url, headers={"User-Agent": PHOTO_UA, "Referer": "https://www.bing.com/"},
                      timeout=20, follow_redirects=True)
        body = r.content
        if r.status_code >= 400 or len(body) < 25000:
            return "", b""
        from PIL import Image  # noqa: PLC0415

        im = Image.open(io.BytesIO(body))
        im.load()
        w, h = im.size
        if w < 640 or h < 400:
            return "", b""
        name = "ref_" + uuid.uuid4().hex[:12] + ".jpg"
        path = os.path.join(_ref_dir(), name)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if max(w, h) > 1400:            # 太大压一下：视觉模型读得动，本地也不占地方
            im.thumbnail((1400, 1400))
        im.save(path, "JPEG", quality=88)
        return name, body
    except Exception:  # noqa: BLE001
        return "", b""


def _glm_pick_sights(place: str, title: str) -> list[str]:
    """先问一句"这地方最有名的具体景点是什么"，拿到真名再去搜图，避免搜成同名城市。"""
    key = _glm_key()
    if not key:
        return []
    try:
        r = httpx.post(
            GLM_BASE.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": "glm-4-flash",
                "messages": [
                    {"role": "system", "content": "只输出名称，逗号分隔，不要解释。"},
                    {"role": "user", "content": (
                        f"中国{place}的{title or '风景'}，最有代表性、最常被拍到的具体景点或标志景物"
                        "是什么？给 2 个具体名字（6~12 字，能直接用于搜实景照片），逗号分隔。"
                    )},
                ],
                "max_tokens": 80,
                "temperature": 0.2,
            },
            timeout=25,
        )
        if r.status_code >= 400:
            return []
        txt = str((((r.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
        txt = re.sub(r"[「」“”\"'\n]", "", txt)
        return [x.strip() for x in re.split(r"[，,、;；]+", txt) if 2 <= len(x.strip()) <= 14][:3]
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.sights", _exc)
        return []


def _vision_read(path: str, place: str, title: str) -> tuple[bool, str]:
    """让视觉模型看这张照片：是不是这地方的实景，以及画面里到底有什么。"""
    key = _glm_key()
    if not key:
        return False, ""
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        ask = (
            f"这张照片是不是中国{place}（{title or '当地风景'}）的真实实景？\n"
            "第一行只回答：是｜地标：<画面里最关键的那处景物，8字内>｜人物：有/无｜水印：有/无\n"
            "如果认不出地方特征、明显是别处或合成图，只回答：否\n"
            "第二行起用 70 字内中文写画面：建筑外形/山形水势、植被、天色光线、构图，"
            "只写看见的，不要编，不要写游客/人群/拍照/人物。"
        )
        r = httpx.post(
            GLM_BASE.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": _VISION_MODEL,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": ask},
                ]}],
                "max_tokens": 220,
                "temperature": 0.2,
            },
            timeout=45,
        )
        if r.status_code >= 400:
            _log_info("postcard.vision_http", detail=f"HTTP {r.status_code}: {r.text[:140]}")
            return False, ""
        txt = str((((r.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
        if not txt.startswith("是"):
            return False, ""
        lines = [x.strip() for x in txt.splitlines() if x.strip()]
        head_line = lines[0] if lines else ""
        if re.search(r"人物\s*[：:]\s*有", head_line):
            return False, ""
        if re.search(r"水印\s*[：:]\s*有", head_line):
            return False, ""
        m = re.search(r"地标\s*[：:]\s*([^｜|\n]{1,20})", head_line)
        head = (m.group(1).strip("｜| 　") if m else "")
        body = " ".join(lines[1:])[:140] if len(lines) > 1 else ""
        # 描述里带游客/人群/水印的，宁可不用这张参考图，也别把人和图库样图带上明信片
        if re.search(r"(游客|人群|行人|人流|拍照|服务员|摄图|图库|昵图|视觉中国|水印)", body):
            return False, ""
        # 描述里带人/游客会把生图带出人来，直接抹掉这些短语
        body = re.sub(r"[^，。；]*?(游客|人群|行人|有人|拍照|散步|观光)[^，。；]*[，。；]?", "", body)
        desc = (head + "。" + body).strip("。 ") if head else body.strip("。 ")
        return (bool(desc), desc)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.vision", _exc)
        return False, ""


def _vision_has_people(path: str) -> bool:
    """看一眼生成结果：有没有人物/人脸/人影/手。只回答“有/无”，拿不准按“有”处理。"""
    key = _glm_key()
    if not key:
        return False
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        r = httpx.post(
            GLM_BASE.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": _VISION_MODEL,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": (
                        "仔细看这张图：画面里有没有任何人物、人脸、人影、人的身体或手？"
                        "只回答一个字：有 或 无。不要解释。"
                    )},
                ]}],
                "max_tokens": 10,
                "temperature": 0.0,
            },
            timeout=40,
        )
        if r.status_code >= 400:
            return False
        txt = str((((r.json().get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
        return not txt.startswith("无")
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.people_check", _exc)
        return False


def _real_refs(place: str, title: str, want: int = 2) -> list[dict]:
    """找 1~2 张当地实景当原型：搜图 -> 下载 -> 视觉模型确认真是这儿 -> 记下画面描述。"""
    place = (place or "").strip()
    if not place:
        return []
    sights = _glm_pick_sights(place, title)
    queries = []
    for s in sights:
        queries.append(f"{s} 实景 风景")
    queries.append(f"{place} {title} 实景".strip())
    queries.append(f"{place} 标志性景点 实拍")
    queries.append(f"{place} 风景 实景")
    got: list[dict] = []
    seen_urls: set[str] = set()
    checks = 0
    for q in queries:
        if len(got) >= want or checks >= 6:
            break
        for u in _bing_photo_urls(q, limit=8):
            if len(got) >= want or checks >= 6:
                break
            if u in seen_urls:
                continue
            seen_urls.add(u)
            name, body = _download_photo(u)
            if not name:
                continue
            checks += 1
            ok, desc = _vision_read(os.path.join(_ref_dir(), name), place, title)
            if not ok:
                try:
                    os.remove(os.path.join(_ref_dir(), name))
                except Exception:  # noqa: BLE001
                    pass
                continue
            got.append({"path": name, "url": u, "desc": desc})
            _log_info("postcard.ref_ok", place=place, url=u[:80], desc=desc[:40])
    return got


_FOOD_TERMS = (
    "小龙虾", "龙虾", "米饺", "桃酥", "奶茶", "烤串", "汤面", "面条", "面",
    "烧饼", "豆腐", "臭鳜鱼", "毛豆腐", "糕点", "点心", "咖啡", "茶",
)
_BRANDS = ("卡旺卡", "詹记", "老乡鸡", "巴莉甜甜", "采蝶轩")
_CRAFT_TERMS = (
    "竹编", "油纸伞", "宣纸", "徽墨", "木雕", "剪纸", "陶器", "紫砂", "刺绣",
    "文房四宝", "手工艺", "非遗", "民俗产品", "特色物件",
)
_FOLK_TERMS = ("民俗活动", "庙会", "舞龙", "鱼灯", "灯会", "集市", "非遗表演")
# 常见出行点的“画什么”先写死，避免模型把地名自由发挥成别处的街景/人物。
_FEATURE_MAP = (
    (("罍街",), "food", "合肥罍街的一桌小吃", "镜头俯拍一张深栗色木桌，桌上摆一盘红亮的小龙虾、几串烤串、一碗热汤面，桌边放一双筷子，热气轻轻升起；"
     "背景只有虚化的白墙、木格窗和两三盏红灯笼的暖光，背景干净、安静，没有街道、没有摊位、没有任何招牌字"),
    (("滨湖湿地", "滨湖"), "scene", "滨湖湿地的木栈道、芦苇荡与开阔水面", "木栈道从近景伸进芦苇荡，水面平阔，"
     "远处是水杉林和低矮的城市天际线，傍晚暖光落在水上"),
    (("黄山", "迎客松"), "scene", "黄山迎客松与云海山峦", "陡峭花岗岩山峰，一棵姿态舒展的迎客松长在崖边，"
     "松针向一侧伸展，远处层叠云海和淡青色山峦，清晨金光落在山脊"),
    (("寿县", "寿州", "古城墙"), "scene", "寿县古城墙与城门", "厚重青砖城墙沿水面展开，城门洞和城楼轮廓清楚，"
     "护城河、垂柳和傍晚暖光，画面开阔安静"),
    (("三河", "三河古镇"), "scene", "三河古镇的小桥、白墙黛瓦与水巷", "石拱桥跨过窄河，两岸白墙黛瓦和马头墙，"
     "水面映着屋檐，清晨薄雾；如果文字提到米饺，可在岸边小桌上画一盘米饺"),
    (("天鹅湖",), "scene", "天鹅湖水面与岸边城市天际线", "开阔湖面占画面中部，远处是合肥城市楼群和弧形桥，"
     "黄昏天光落在水面，近景岸边绿植"),
    (("大蜀山",), "scene", "大蜀山山林与山道", "层叠树林、缓坡山道和山腰亭子，清晨薄雾，城市在远处山脚"),
    (("逍遥津",), "scene", "逍遥津公园的湖面、曲桥与亭子", "湖面、曲桥、岸边老树和亭子，清晨安静少人，"
     "画面里不画游客"),
    (("巢湖",), "scene", "巢湖岸边的水面、堤岸与芦苇", "广阔湖面、长堤、芦苇和远处低矮岸线，风把云推得很低"),
    (("骆岗",), "scene", "骆岗公园的大草坪与老航站楼", "大片草坪、缓坡和远处的老航站楼轮廓，傍晚暖光"),
    (("青岛", "栈桥"), "scene", "青岛栈桥与回澜阁", "一条长长的栈桥从近景伸进深蓝海面，尽头是回澜阁："
     "一座两层飞檐的八角亭阁，红柱、灰瓦、双层屋檐，不是多层宝塔，不是五层塔；"
     "栈桥入口不要牌坊、不要门楼、不要横匾；"
     "远处是青岛湾山脉和暖色天空，海面有细浪"),
    (("徽州", "宏村", "西递"), "scene", "徽州古城的马头墙、牌坊与水巷", "白墙黛瓦、马头墙、石牌坊和湿亮的青石板巷，"
     "清晨薄雾，画面安静"),
    (("牯牛降",), "scene", "牯牛降的溪水、苔藓与山林", "清溪从山谷中间流过，两岸是深绿原始森林，溪边石头只作中景点缀，"
     "远处青山和薄雾，雨后水汽很重；不要前景巨石、不要大石头占满画面"),
    (("石台",), "scene", "石台县牯牛降的山谷、溪流与森林", "镜头站在溪边稍高处，清澈溪流从画面中间穿过，两岸深绿原始森林，"
     "远处青山和薄雾；溪边石头只是中景小点缀，不要前景巨石，不要两块/几块大石头占满画面"),
    (("故宫", "北京"), "scene", "故宫的红墙、角楼与屋檐", "故宫角楼或太和殿的轮廓，红墙、金色琉璃瓦和护城河，"
     "构图端正，颜色克制"),
)

# 建筑地标比纯自然风景更吃“外形准确”，豆包 5.5 对地标轮廓更稳；自然风景仍先智谱。
_ARK_LANDMARKS = ("栈桥", "回澜阁", "故宫", "牌坊", "马头墙", "徽州古城", "宏村", "西递")


def _feature_for(place: str, title: str, body: str) -> dict:
    """先按地点/标题/文字挑一个具体可画的主体；没有命中再交给视觉参考和通用描述。"""
    hay = f"{place} {title}"
    for keys, mode, subject, detail in _FEATURE_MAP:
        if any(k in hay for k in keys):
            return {"mode": mode, "subject": subject, "detail": detail, "known": True}
    # 文字里明确写到吃的/本地品牌，又没有命中地标：画食物/小店静物，别硬画街景和人
    hit_food = next((x for x in _FOOD_TERMS if x in (body or "")), "")
    hit_brand = next((x for x in _BRANDS if x in f"{place} {title} {body}"), "")
    if hit_brand:
        return {
            "mode": "food",
            "subject": f"{hit_brand}的招牌小食/饮品",
            "detail": "近景静物，木桌和干净的浅色背景，招牌字不要画出来；只画食物/杯子本身",
        }
    if hit_food:
        return {
            "mode": "food",
            "subject": f"当地特色小吃：{hit_food}",
            "detail": "近景俯拍木桌，食物热气和柔和暖光，背景干净虚化，不要街景和人物",
        }
    hit_craft = next((x for x in _CRAFT_TERMS if x in (body or "")), "")
    if hit_craft:
        return {
            "mode": "object",
            "subject": f"{place or '当地'}的民俗手工艺/特色物件：{hit_craft}",
            "detail": "老木桌和干净的浅色背景，物件按真实材质与用途摆放；只画器物，不画制作的人，不要招牌字",
        }
    hit_folk = next((x for x in _FOLK_TERMS if x in (body or "")), "")
    if hit_folk:
        return {
            "mode": "scene",
            "subject": f"{place or '当地'}的民俗活动空景：{hit_folk}",
            "detail": "用灯笼、摊位、建筑、地面光影表现民俗气氛；不画人群、不画表演者，最多远处极小路人剪影",
            "known": False,
        }
    return {}


def _body_scene_detail(body: str) -> str:
    """从明信片背面文字里挑真正能画出来的景物/食物短句，滤掉“我/你/想你”这类话。"""
    body = (body or "").strip()
    if not body:
        return ""
    words = (
        "白鹭", "芦苇", "栈道", "水面", "湖", "海", "山", "云海", "松", "城墙", "城门",
        "牌坊", "马头墙", "白墙", "黛瓦", "桥", "巷", "灯笼", "夜市", "街", "滩",
        "角楼", "护城河", "城墙", "屋檐", "红墙", "琉璃瓦",
        "小龙虾", "龙虾", "米饺", "桃酥", "奶茶", "面", "烤串", "茶", "糕", "豆腐",
    )
    picked = []
    forbid = ("我", "你", "咱", "他", "她", "主人", "站", "坐", "走", "躺", "蹲", "靠", "倚",
              "看", "望", "吃", "啃", "喝", "待", "晃", "逛", "拍", "笑", "说")
    for part in re.split(r"[。；;！!？?]", body):
        part = part.strip()
        if not part:
            continue
        if any(x in part for x in forbid):
            continue
        if any(w in part for w in words):
            picked.append(part)
        if sum(len(x) for x in picked) >= 36:
            break
    return "，".join(picked)[:60]


def _glm_short_prompt(place: str, title: str, subject: str, detail: str,
                      mode: str, desc: str = "", known: bool = False) -> str:
    """智谱免费档只吃短句：给它一条具体景物描述，别塞整段“明信片规范”。"""
    core = re.sub(r"\s+", " ", (detail or "")).strip("；。 ")
    core = core[:110]
    place_title = place if (not title or title == place) else f"{place}{title}"
    if mode == "food":
        return (
            f"{place or '当地'}，{subject}，{core}。"
            "真实美食摄影，近景，横版，桌面干净，画面无人，无文字，无水印。"
        )
    if mode == "object":
        return (
            f"{place or '当地'}，{subject}，{core}。"
            "真实静物摄影，横版，背景干净，画面无人，无文字，无水印。"
        )
    extra = f"参考当地实景特征：{desc[:60]}。" if (desc and not known) else ""
    return (
        f"{place_title or place or title}，{subject}，{core}。{extra}"
        "真实自然风景摄影，横版，画面干净，无人，无文字，无水印。"
    )


def _prompt_for(place: str, title: str, body: str, desc: str) -> tuple[str, str, str]:
    """按主体返回 (完整提示词, 画面类型, 智谱短提示词)。类型只用于日志/调试。"""
    brief = _feature_for(place, title, body)
    subject = brief.get("subject") or "、".join([x for x in (place, title) if x]) or "旅行路上的风景"
    detail = brief.get("detail") or ""
    core_detail = detail
    mode = brief.get("mode") or "scene"
    body_detail = _body_scene_detail(body)
    if body_detail and mode != "food":
        detail += f"；明信片文字里写到的画面细节：{body_detail}，只画这些景物，不要画写这句话的人"
    if "白鹭" in (body or "") and mode != "food":
        detail += "；远处浅滩有几只小小的白鹭剪影，不要画近处的大鸟"
    known = bool(brief.get("known"))
    glm_short = _glm_short_prompt(place, title, subject, core_detail, mode, desc, known)

    if mode == "food":
        prompt = (
            FOOD_STYLE
            + f"画面主体：{subject}。{detail}。"
            + "画面里绝对不要出现任何人物、人脸、人影、手、游客、服务员、厨师；不要出现动物。"
            + "不要任何文字、汉字、招牌字、霓虹字、水印、印章、相框、白边，不是翻拍照片。"
            + "四边到中心填满，食物新鲜真实，色彩克制，细节丰富，像一张可以寄给朋友的漂亮明信片。"
        )
        return prompt, mode, glm_short

    if mode == "object":
        prompt = (
            OBJECT_STYLE
            + f"画面主体：{subject}。{detail}。"
            + "画面里绝对不要出现任何人物、人脸、人影、手、游客、工匠；不要出现动物。"
            + "不要任何文字、汉字、招牌字、霓虹字、水印、印章、相框、白边，不是翻拍照片。"
            + "四边到中心填满，材质真实，构图安静，像一张可以寄给朋友的民俗专题明信片。"
        )
        return prompt, mode, glm_short

    place_title = place if (not title or title == place) else f"{place}·{title}"
    prompt = (
        POSTCARD_STYLE
        + f"画面主体：{place_title or place or title}，{subject}。{detail}。"
        + (f"参考实景里的特征：{desc}；保留地标的外形轮廓、山形水势、植被和天色，别替换成别处的景物。"
           if desc and not known else
           "按这个地方真实的样子画，地标轮廓、山水和局部特征要贴合当地，不凭空编造。")
        + "构图开阔，层次清楚，近景/中景/远景分明，色彩干净，光线柔和。"
        + "画面里绝对不要出现任何人物、人脸、人影、手、游客、服务员；不要出现动物。"
        + "不要任何文字、汉字、招牌字、霓虹字、水印、印章、相框、白边，不是翻拍照片。"
        + "四边到中心填满，细节丰富，像一张可以寄给朋友的漂亮旅行摄影明信片。"
    )
    return prompt, mode, glm_short


def _gen_image(place: str, title: str, orientation: str = "v",
               refs: list[dict] | None = None, body: str = "",
               provider: str = "auto") -> tuple[str, str, str, str, str]:
    """生成一张风景明信片图。

    先取当地实景照片、让视觉模型看懂，再把"画面里真有什么"喂给生图模型改写；
    一张实景都找不到时才退回纯文字描述，并在 note 里说明。
    provider=auto 按地点推荐；指定 ark/glm/qwen 时只用用户选的那家。
    返回 (文件名, 出图厂家, 参考图文件名, 参考图来源url, 实景描述)。
    """
    subject = "、".join([x for x in (place, title) if x]) or "旅行路上"
    refs = refs if refs is not None else _real_refs(place, title, want=2)
    desc = refs[0]["desc"] if refs else ""
    ref_name = refs[0]["path"] if refs else ""
    ref_from = refs[0]["url"] if refs else ""
    prompt, mode, glm_prompt = _prompt_for(place, title, body, desc)
    safe_prompt = prompt
    safe_glm = glm_prompt
    negative = IMG_NEGATIVE
    # 用户指定了模型就只走那一家；auto 才按画面类型自动挑。
    chosen = provider if provider in IMG_MODEL_IDS else "auto"
    if chosen != "auto":
        label = next((x["label"] for x in IMG_MODEL_META if x["id"] == chosen), chosen)
        providers = ((chosen, label),)
    elif mode in ("food", "object"):
        providers = (("ark", "豆包"), ("glm", "智谱"), ("qwen", "百炼"))
    elif any(k in f"{place} {title}" for k in _ARK_LANDMARKS):
        providers = (("ark", "豆包"), ("glm", "智谱"), ("qwen", "百炼"))
    else:
        providers = IMG_PROVIDERS


    # 摄影出图 + 人像复检：模型偶尔会在“夜市/街景”里塞几个模糊人影，
    # 用户看不得这种鬼影，检测到就删掉重画；三次还不行就宁可不配图，也不放怪图。
    for attempt in range(3):
        name, by = _gen_any(prompt, IMG_SIZE_WIDE, WIDE_RATIO, negative=negative,
                            glm_prompt=glm_prompt, providers=providers)
        if not name:
            return "", "", ref_name, ref_from, desc
        path = os.path.join(_img_dir(), name)
        if _vision_has_people(path):
            _log_info("postcard.people_reject", detail=f"{place}/{title} attempt {attempt + 1}")
            try:
                os.remove(path)
            except Exception:  # noqa: BLE001
                pass
            if mode == "food":
                safe_prompt = (
                    FOOD_STYLE
                    + f"画面主体：只画{subject}，近景俯拍一张木桌/干净台面，食物和餐具占满画面。"
                    + "背景是纯色或极简的浅色渐变，不要街景、不要灯笼、不要人群、不要招牌、不要文字。"
                    + "画面里绝对不要出现任何人物、人脸、人影、手、游客、服务员、厨师。"
                    + "不要相框、白边、水印，四边到中心填满，食物干净真实。"
                )
                safe_glm = f"{place or '当地'}，{subject}，近景，真实美食摄影，横版，桌面干净，无人，无文字，无水印。"
            elif mode == "object":
                safe_prompt = (
                    OBJECT_STYLE
                    + f"画面主体：只画{subject}，近景静物，器物占满画面。"
                    + "背景是纯色或极简浅色墙面，不要街景、不要人群、不要招牌、不要文字。"
                    + "画面里绝对不要出现任何人物、人脸、人影、手、游客、工匠。"
                    + "不要相框、白边、水印，四边到中心填满。"
                )
                safe_glm = f"{place or '当地'}，{subject}，近景静物，真实摄影，横版，背景干净，无人，无文字。"
            else:
                safe_prompt = (
                    POSTCARD_STYLE
                    + f"画面主体：{place if title == place else place + '·' + title}的空景：{subject}。"
                    + "画面是清晨或傍晚的安静风景，视野开阔，只有山水/建筑/植被/天空。"
                    + "画面里绝对不要出现任何人物、人脸、人影、手、游客、服务员；不要出现动物。"
                    + "不要文字、招牌、水印、相框、白边，四边到中心填满。"
                )
                safe_glm = f"{place if title == place else place + '·' + title}，{subject}，真实自然风景摄影，横版，空景，无人，无文字，无水印。"
            prompt = safe_prompt
            glm_prompt = safe_glm
            continue
        if by != "百炼" and _edge_flat(path):
            # 智谱/豆包容易把风景画成“白边相框”，重画；百炼不拿照片框规则误杀
            try:
                os.remove(path)
            except Exception:  # noqa: BLE001
                pass
            continue
        return _to_webp(os.path.join(_img_dir(), name)), by, ref_name, ref_from, desc
    return "", "", ref_name, ref_from, desc


def _clean_stamp(path: str) -> None:
    """清掉智谱邮票外圈的纯黑底/水印，裁到票面；豆包白底不动。"""
    try:
        from PIL import Image, ImageDraw  # noqa: PLC0415

        with Image.open(path) as im:
            im = im.convert("RGBA")
            w, h = im.size
            corners = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
            for xy in corners:
                r, g, b, _a = im.getpixel(xy)
                if (r + g + b) / 3 < 60:
                    ImageDraw.floodfill(im, xy, (0, 0, 0, 0), thresh=38)
            box = im.getbbox()
            if box and box != (0, 0, w, h):
                im = im.crop(box)
            im.save(path, "PNG", optimize=True)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.stamp_clean", _exc)


def _gen_stamp_detail(place: str, title: str, desc: str = "", provider: str = "ark") -> tuple[str, str, str]:
    """按地点生成一枚「有名字、有自己画法」的邮票。

    返回 (图片文件名, 邮票名, 画法/主色说明)。
    每枚票随机画法、主色、票面抬头和面值，不再统一成同一套中国邮政墨绿雕刻；
    但仍然是邮票版式（齿孔、白边、面值），方便集邮册贴票。
    """
    body = desc or f"{place or title or '中国'}最具代表性的景物"
    style_name, color, style_desc = random.choice(STAMP_STYLES)
    theme = random.choice(STAMP_THEMES)
    header = random.choice(STAMP_HEADERS)
    value = random.choice(STAMP_VALUES)
    stamp_name = f"{place or title or '远方'}·{theme}"
    # 名字太长会撑爆票面/集邮册标题，截到 18 字以内
    stamp_name = stamp_name[:18]
    prompt = (
        f"一张原创纪念邮票，竖版矩形，四周是标准邮票齿孔，纯白背景。"
        f"艺术风格：{style_name}，主色{color}，{style_desc}。"
        f"画面内容：{body}，{title}。"
        f"邮票顶部横向印「{header}」，底部左侧印「{value}」，底部右侧印「CHINA」。"
        f"票面可以有小装饰纹样，但不要每次都用同一种边框、同一种配色、同一种构图；"
        f"像一张真实、独立设计的收藏邮票，没有折痕、没有影子、没有贴纸感、没有多余外框。"
    )
    order = (("ark", "豆包"), ("glm", "智谱"), ("qwen", "百炼"))
    if provider in IMG_MODEL_IDS:
        label = next((x["label"] for x in IMG_MODEL_META if x["id"] == provider), provider)
        order = ((provider, label),) + tuple(x for x in order if x[0] != provider)
    name, _by = _gen_any(prompt, STAMP_SIZE, 0, negative="", providers=order)
    if name:
        _clean_stamp(os.path.join(_img_dir(), name))
        name = _to_webp(os.path.join(_img_dir(), name), quality=90, max_side=1024)
    return name, stamp_name, f"{style_name}·{color}"


def _gen_stamp(place: str, title: str, desc: str = "", provider: str = "ark") -> str:
    """兼容旧调用：只要图片文件名。"""
    return _gen_stamp_detail(place, title, desc, provider)[0]


def _unique_stamp_name(name: str) -> str:
    """同一枚票名只出现一次；重名时加 ·2、·3，不把两张不同的票叫成一个名字。"""
    base = (name or STAMP_FALLBACK_NAME).strip()[:18]
    row = db.get_conn().execute("SELECT 1 FROM postcards WHERE stamp_name=? LIMIT 1", (base,)).fetchone()
    if not row:
        return base
    for i in range(2, 100):
        suffix = f"·{i}"
        cand = base[:18 - len(suffix)] + suffix
        if not db.get_conn().execute("SELECT 1 FROM postcards WHERE stamp_name=? LIMIT 1", (cand,)).fetchone():
            return cand
    return base[:12] + "·" + uuid.uuid4().hex[:4]


def _mini_from_ref(ref_path: str) -> str:
    """地址面小照片：直接取第二张实景，裁成 4:3（真实照片，不再让模型另编一张）。"""
    try:
        from PIL import Image  # noqa: PLC0415

        src = os.path.join(_ref_dir(), ref_path)
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            ratio = 4 / 3
            if w / h > ratio:
                nw = int(h * ratio)
                box = ((w - nw) // 2, 0, (w - nw) // 2 + nw, h)
            else:
                nh = int(w / ratio)
                box = (0, 0, w, nh)
            im = im.crop(box)
            im.thumbnail((480, 480), Image.LANCZOS)   # 4:3 裁完再压到 480×360，一张约 30 KB
            name = "mini_" + uuid.uuid4().hex[:12] + ".jpg"
            im.save(os.path.join(_img_dir(), name), "JPEG", quality=85, optimize=True)
            return name
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.mini_ref", _exc)
        return ""


def _gen_mini(place: str, title: str, refs: list[dict] | None = None) -> str:
    """地址面贴的那张小照片：优先用另一张实景；没有实景才让模型按同一描述换个机位。"""
    refs = refs or []
    if len(refs) >= 2:
        name = _mini_from_ref(refs[1]["path"])
        if name:
            return name
    desc = refs[0]["desc"] if refs else ""
    prompt = (
        f"一张横版旅行小照片，纯风景空镜：{place or '这个地方'}的另一处角落，"
        f"要和主画面对得上的同一座{place or '地方'}，但换个机位或换个具体景物，别重复主画面的构图。"
        + (f"这一带的真实样子是：{desc}。" if desc else "")
        + "胶片质感，构图放松，像随手拍的一张，画面撑满，画面里绝对没有人、没有动物、没有文字、没有边框。"
    )
    name = _glm_image(prompt, IMG_SIZE_MINI)
    if name:
        _cut_watermark(os.path.join(_img_dir(), name))
        name = _to_webp(os.path.join(_img_dir(), name), quality=85, max_side=640)
    return name


def _write_text(place: str, title: str, context: str = "", feeling: str = "", scene: str = "") -> str:
    """让桌宠以第一人称写两句明信片的话；失败给一句朴素的。"""
    try:
        from ..llm import client

        ctx = (context or "").strip()
        feel = (feeling or "").strip()
        msgs = [
            {"role": "system", "content": (
                "你在旅行，给主人写一张明信片的背面。写两句中文，10~50 字，第一人称口语，"
                "写你在这个地方看到/吃到的一个具体细节 + 想对他说的一句话。"
                "以这次出门的真实记录为准，不要编没发生的地点和情节；"
                "正面画的是什么，背面就写什么：只写画面里真的有的桌面/食物/碗筷/窗边灯影/山水/建筑，"
                "不要写画面外的街道、摊位、人群、车流、高楼，特别不要写画面里没有的人；"
                "不要写人物长相，不要问候套话，不要「亲爱的」，不要表情符号。"
            )},
            {"role": "user", "content": (
                f"地点：{place}。这张明信片正面画的是：{scene or title or place}。"
                + (f"这次出门的记录：{ctx}" if ctx else "")
                + (f"当时的心情：{feel}" if feel else "")
            )},
        ]
        txt = (client.chat(msgs, max_tokens=256) or "").strip()
        # 模型没接通时 chat() 会返回「大模型调用失败…本地兜底」这种占位话，别把它写到明信片上
        if not txt or "大模型调用失败" in txt or "本地兜底" in txt or "还没接大模型" in txt:
            return ""
        return txt[:200]
    except Exception as _exc:  # noqa: BLE001
        _log_exc("postcard.write", _exc)
        return ""


class NewPostcard(BaseModel):
    place: str = ""
    title: str = ""
    body: str = ""
    style: str = "photo"          # photo=AI 生图+文字；text=纯文字
    provider: str = ""            # 空=用信箱里保存的全局选择；ark/glm/qwen=本张指定
    orientation: str = "h"        # 已固定横版，保留字段兼容旧调用
    stamp_mode: str = ""          # 空=用信箱里保存的全局选择；generic=系统龙纹票；place=按地点现画
    with_mini: bool | None = None # 空=用信箱里保存的全局选择；True/False=本张指定
    session_id: str = ""
    context: str = ""             # 自动寄卡时的出行记录，写文字/选画面都以它为准
    feeling: str = ""             # 当时的感受
    auto: bool = False            # True=旅行自动寄的（计入每天张数）；False=用户在信箱里手动点的


@router.get("/api/postcards/media-health")
def postcard_media_health() -> dict:
    """给设置页/信箱用的存储体检：目录在哪、多少张的图/邮票/小图文件真的不在了。"""
    _ensure_table()
    img_dir = _img_dir()
    rows = db.get_conn().execute(
        "SELECT image, mini, stamp_img FROM postcards"
    ).fetchall()
    missing_image = missing_mini = missing_stamp = 0
    for r in rows:
        if r["image"] and not _file_in(r["image"], img_dir):
            missing_image += 1
        if r["mini"] and not _file_in(r["mini"], img_dir):
            missing_mini += 1
        if r["stamp_img"] and not _file_in(r["stamp_img"], img_dir):
            missing_stamp += 1
    return {
        "ok": True,
        "dir": img_dir,
        "data_dir": str(config.data_dir),
        "db_path": str(config.db_path),
        "backup_dir": str(config.data_dir.parent / "backup"),
        "postcards": len(rows),
        "missing_image": missing_image,
        "missing_mini": missing_mini,
        "missing_stamp": missing_stamp,
        "legacy_dirs": [p for p in _legacy_media_roots() if os.path.isdir(p) and _norm_path(p) != _norm_path(img_dir)],
    }


@router.post("/api/postcards/{pid}/repair")
def repair_postcard(pid: str) -> dict:
    """补画一张卡里已经不在了的图（主图 / 小图 / 地点票）。

    只在文件真的缺失时动手；不删卡、不改文字，补出来的图写回同一条记录。
    没有可用生图 Key 时返回 note，前端把它当提示，不弹错误。
    """
    _ensure_table()
    row = db.get_conn().execute(
        "SELECT id, place, title, body, image, mini, stamp, stamp_img, style, created_at FROM postcards WHERE id=?",
        (pid,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "没有这张明信片")
    place = row["place"] or ""
    title = row["title"] or ""
    body = row["body"] or ""
    img_dir = _img_dir()
    notes = []
    image = row["image"] or ""
    mini = row["mini"] or ""
    stamp_img = row["stamp_img"] or ""
    stamp_key = row["stamp"] or ""
    provider = _selected_provider()

    if image and not _file_in(image, img_dir):
        new_image, by, ref_img, ref_from, ref_desc = _gen_image(
            place, title, "", refs=[], body=body, provider=provider
        )
        if new_image:
            image = new_image
            try:
                from PIL import Image  # noqa: PLC0415
                with Image.open(os.path.join(img_dir, image)) as im:
                    iw, ih = im.size
            except Exception:  # noqa: BLE001
                iw, ih = 0, 0
            db.get_conn().execute(
                "UPDATE postcards SET image=?, img_w=?, img_h=?, ref_image=?, ref_from=?, ref_desc=? WHERE id=?",
                (image, iw, ih, ref_img, ref_from, ref_desc, pid),
            )
            notes.append("主图补好了")
        else:
            notes.append("主图没补出来：生图 Key 不可用或模型没开通")

    if mini and not _file_in(mini, img_dir):
        new_mini = _gen_mini(place, title, [])
        if new_mini:
            mini = new_mini
            db.get_conn().execute("UPDATE postcards SET mini=? WHERE id=?", (mini, pid))
            notes.append("小图补好了")
        else:
            notes.append("小图没补出来")

    if stamp_img and not _file_in(stamp_img, img_dir):
        new_stamp, new_name, new_style = _gen_stamp_detail(place, title, "", provider=provider)
        if new_stamp:
            stamp_img = new_stamp
            db.get_conn().execute(
                "UPDATE postcards SET stamp_img=?, stamp=?, stamp_name=?, stamp_style=? WHERE id=?",
                (stamp_img, "", new_name, new_style, pid),
            )
            notes.append("地点邮票补好了：" + (new_name or "新票"))
        else:
            notes.append("地点邮票没补出来，先用内置票顶着")

    db.get_conn().commit()
    row2 = db.get_conn().execute(
        "SELECT id, place, title, body, style, image, mini, stamp, stamp_img, stamp_name, stamp_style, created_at, session_id, img_w, img_h, "
        "ref_image, ref_from, ref_desc FROM postcards WHERE id=?", (pid,)
    ).fetchone()
    return {"ok": True, "item": _row(row2), "notes": notes}


@router.get("/api/postcards")
def list_postcards(limit: int = 60) -> dict:
    _ensure_table()
    _sweep_quietly()
    rows = db.get_conn().execute(
        "SELECT id, place, title, body, style, image, mini, stamp, stamp_img, created_at, session_id, img_w, img_h, "
        "ref_image, ref_from, ref_desc "
        "FROM postcards ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 200)),)
    ).fetchall()
    return {"ok": True, "items": [_row(r) for r in rows]}


class PostcardConfigIn(BaseModel):
    provider: str | None = None
    with_mini: bool | None = None      # 地址面小图：不生成 / 每张都配
    stamp_mode: str | None = None      # generic=系统龙纹票；place=按地点现画
    enabled: bool | None = None        # 信箱顶栏的一键开关（同设置里的「旅行时寄明信片」）
    travel_enabled: bool | None = None # 相同一个「允许它出门旅行」开关（信箱顶栏）
    daily_limit: int | None = None     # 每天自动寄几张，1/2/3（硬上限）
    interval_days: int | None = None   # 隔几天寄一张：1/3/7/14


@router.get("/api/postcards/config")
def get_postcard_config() -> dict:
    """信箱顶栏的三项选择：生图模型、地址面小图、邮票。"""
    return {"ok": True, **_config_payload()}


@router.post("/api/postcards/config")
def set_postcard_config(inp: PostcardConfigIn) -> dict:
    """保存用户的选择；模型没 Key 拒绝，邮票/小图只收白名单值。"""
    if inp.provider is not None:
        p = (inp.provider or "auto").strip().lower()
        if p not in ("auto",) + IMG_MODEL_IDS:
            raise HTTPException(400, "不认识的生图模型")
        if p != "auto" and not _key_of(p):
            raise HTTPException(400, "这个模型还没配可用的 Key")
        try:
            settings_store.set("postcard.provider", p)
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.provider_save", exc)
            raise HTTPException(500, "保存生图模型失败")
    if inp.stamp_mode is not None:
        sm = (inp.stamp_mode or "").strip().lower()
        if sm not in ("generic", "place"):
            raise HTTPException(400, "邮票只支持系统默认或按地点生成")
        try:
            settings_store.set("postcard.stamp_mode", sm)
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.stamp_save", exc)
            raise HTTPException(500, "保存邮票选择失败")
    if inp.with_mini is not None:
        try:
            settings_store.set("postcard.with_mini", "1" if inp.with_mini else "0")
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.mini_save", exc)
            raise HTTPException(500, "保存小图选择失败")
    if inp.enabled is not None:
        try:
            settings_store.set("postcard.enabled", "1" if inp.enabled else "0")
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.enabled_save", exc)
            raise HTTPException(500, "保存明信片开关失败")
    if inp.travel_enabled is not None:
        try:
            settings_store.set("travel.enabled", "1" if inp.travel_enabled else "0")
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.travel_enabled_save", exc)
            raise HTTPException(500, "保存旅行开关失败")
    if inp.daily_limit is not None:
        try:
            settings_store.set("postcard.daily_limit", str(max(1, min(int(inp.daily_limit), 3))))
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.limit_save", exc)
            raise HTTPException(500, "保存每天张数失败")
    if inp.interval_days is not None:
        try:
            settings_store.set("postcard.interval_days", str(max(1, min(int(inp.interval_days), 30))))
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.interval_save", exc)
            raise HTTPException(500, "保存寄卡频率失败")
    return {"ok": True, **_config_payload()}


@router.post("/api/postcards")
def create_postcard(inp: NewPostcard) -> dict:
    _ensure_table()
    place = (inp.place or "").strip()[:40]
    title = (inp.title or "").strip()[:60]
    style = "text" if str(inp.style).lower() == "text" else "photo"
    body = (inp.body or "").strip()
    stamp, stamp_img, stamp_name, stamp_style = "", "", "", ""
    note = ""
    scene_brief = _feature_for(place, title, body or inp.context)
    text_ctx = inp.context
    if scene_brief.get("mode") == "food" and not body:
        # 食物卡正面只画一桌菜，就别把“夜市/摊位/路口”这些画面外的东西塞给写字的模型
        text_ctx = f"在{place}待了大半天，吃了点当地小吃。"
    if not body:
        body = _write_text(place, title, text_ctx, inp.feeling, scene_brief.get("subject", ""))
    if not body:
        # 模型没接通也得有句人话，别让空白卡或错误提示上明信片
        body = f"在{place or '路上'}待了半天，风挺好。回去跟你细说。"
    image, mini, iw, ih, img_by = "", "", 0, 0, ""
    ref_img, ref_from, ref_desc = "", "", ""
    chosen = (inp.provider or "").strip().lower()
    if chosen not in IMG_MODEL_IDS:
        chosen = _selected_provider()
    if chosen != "auto" and not _key_of(chosen):
        chosen = "auto"
    with_mini = inp.with_mini if inp.with_mini is not None else _with_mini_setting()
    stamp_mode = (inp.stamp_mode or "").strip().lower()
    if stamp_mode not in ("generic", "place"):
        stamp_mode = _stamp_mode_setting()
    stamp_provider = chosen if chosen in IMG_MODEL_IDS else "ark"
    if style == "photo":
        # 本地已经写死了常见地点的画法，就不再拿网上可能张冠李戴的图当“参考”；
        # 没写死的地点才去搜实景、让视觉模型确认后当造型参考。
        refs = [] if scene_brief.get("known") else _real_refs(place, title, want=3 if with_mini else 2)
        if not refs and not scene_brief.get("known"):
            note = "没找到能确认是当地的实景照片，这张按当地常见特色画，可能不够像"
        image, img_by, ref_img, ref_from, ref_desc = _gen_image(
            place, title, inp.orientation, refs=refs, body=body, provider=chosen
        )
        if image:
            try:
                from PIL import Image  # noqa: PLC0415
                with Image.open(os.path.join(_img_dir(), image)) as im:
                    iw, ih = im.size
            except Exception as _exc:  # noqa: BLE001
                _log_exc("postcard.size", _exc)
        else:
            style = "text"
            if chosen != "auto":
                label = next((x["label"] for x in IMG_MODEL_META if x["id"] == chosen), chosen)
                note = f"{label} 这张没能出图（Key 失效或模型没开通），按纯文字存了"
            else:
                note = "生图没成功（智谱/豆包/百炼都没有能用的 Key，或模型没开通），这张按纯文字存了"
        if image:
            if with_mini:
                mini = _gen_mini(place, title, refs)   # 勾了才洗，优先用第二张实景
                if not mini:
                    note = "地址面小图没洗出来，这张没贴"
            if stamp_mode == "place":
                # 选了就每张现画：每枚票有自己的名字、画法和主色
                stamp_img, stamp_name, stamp_style = _gen_stamp_detail(
                    place, title, ref_desc, provider=stamp_provider
                )
                if not stamp_img:
                    key = _stamp_key(place, title)
                    if key:
                        stamp = key
                        stamp_name = BUNDLED_STAMP_NAMES.get(key, "内置地点票")
                        stamp_style = "内置票"
                        note = "地点邮票没画出来，这张用了内置地点票"
                    else:
                        stamp_name = STAMP_FALLBACK_NAME
                        stamp_style = "内置票"
                        note = "地点主题邮票没生成出来，这张用了内置龙纹票"
            else:
                stamp_name = STAMP_FALLBACK_NAME
                stamp_style = "内置龙纹票"
    if not stamp_name:
        stamp_name = (BUNDLED_STAMP_NAMES.get(stamp) if stamp else "") or STAMP_FALLBACK_NAME
    if stamp_img:
        stamp_name = _unique_stamp_name(stamp_name)
    pid = uuid.uuid4().hex[:16]
    ts = int(time.time() * 1000)
    cost = float(IMG_COST_YUAN.get(img_by or "", 0.0))
    db.get_conn().execute(
        "INSERT INTO postcards(id, place, title, body, style, image, mini, stamp, stamp_img, stamp_name, stamp_style, created_at, session_id, img_w, img_h, ref_image, ref_from, ref_desc, is_auto, cost_yuan) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, place, title, body or "（这张还没写字）", style, image, mini, stamp, stamp_img,
         stamp_name, stamp_style, ts, inp.session_id or "", iw, ih,
         ref_img, ref_from, ref_desc, 1 if inp.auto else 0, cost),
    )
    db.get_conn().commit()
    row = db.get_conn().execute(
        "SELECT id, place, title, body, style, image, mini, stamp, stamp_img, stamp_name, stamp_style, created_at, session_id, img_w, img_h, "
        "ref_image, ref_from, ref_desc FROM postcards WHERE id=?", (pid,)).fetchone()
    item = _row(row)
    item["img_by"] = img_by
    if not item["img_w"] or not item["img_h"]:
        db.get_conn().execute("UPDATE postcards SET img_w=?, img_h=? WHERE id=?",
                              (item["img_w"], item["img_h"], pid))
        db.get_conn().commit()
    return {"ok": True, "item": item, "note": note}


@router.get("/api/postcards/{pid}/image")
def postcard_image(pid: str):
    _ensure_table()
    row = db.get_conn().execute("SELECT image FROM postcards WHERE id=?", (pid,)).fetchone()
    if not row or not row["image"]:
        raise HTTPException(status_code=404, detail="no image")
    name = os.path.basename(str(row["image"]))
    if not _file_in(name, _img_dir()):
        raise HTTPException(status_code=404, detail="image file missing")
    path = os.path.join(_img_dir(), name)
    return FileResponse(path, media_type=_media_type(path))


@router.get("/api/postcards/{pid}/stamp")
def postcard_stamp(pid: str):
    _ensure_table()
    row = db.get_conn().execute("SELECT stamp_img FROM postcards WHERE id=?", (pid,)).fetchone()
    if not row or not row["stamp_img"]:
        raise HTTPException(status_code=404, detail="no stamp")
    name = os.path.basename(str(row["stamp_img"]))
    if not _file_in(name, _img_dir()):
        raise HTTPException(status_code=404, detail="stamp missing")
    path = os.path.join(_img_dir(), name)
    return FileResponse(path, media_type=_media_type(path))


@router.get("/api/postcards/{pid}/mini")
def postcard_mini(pid: str):
    _ensure_table()
    row = db.get_conn().execute("SELECT mini FROM postcards WHERE id=?", (pid,)).fetchone()
    if not row or not row["mini"]:
        raise HTTPException(status_code=404, detail="no mini")
    name = os.path.basename(str(row["mini"]))
    if not _file_in(name, _img_dir()):
        raise HTTPException(status_code=404, detail="mini missing")
    path = os.path.join(_img_dir(), name)
    return FileResponse(path, media_type=_media_type(path))


@router.get("/api/postcards/{pid}/ref")
def postcard_ref(pid: str):
    """生图时参考的那张当地实景（给前端显示「按实景改写」，也方便用户核对）。"""
    _ensure_table()
    row = db.get_conn().execute("SELECT ref_image FROM postcards WHERE id=?", (pid,)).fetchone()
    if not row or not row["ref_image"]:
        raise HTTPException(status_code=404, detail="no ref")
    name = os.path.basename(str(row["ref_image"]))
    if not _file_in(name, _ref_dir()):
        raise HTTPException(status_code=404, detail="ref missing")
    path = os.path.join(_ref_dir(), name)
    return FileResponse(path, media_type="image/jpeg")


@router.delete("/api/postcards/{pid}")
def delete_postcard(pid: str) -> dict:
    _ensure_table()
    row = db.get_conn().execute("SELECT image, mini, stamp_img, ref_image FROM postcards WHERE id=?", (pid,)).fetchone()
    db.get_conn().execute("DELETE FROM postcards WHERE id=?", (pid,))
    db.get_conn().commit()
    if row:
        for f in (row["image"], row["mini"], row["stamp_img"]):
            if not f:
                continue
            try:
                name = os.path.basename(str(f))
                if not _file_in(name, _img_dir()):
                    continue
                os.remove(os.path.join(_img_dir(), name))
            except Exception as _exc:  # noqa: BLE001
                _log_exc("postcard.del_img", _exc)
        if row["ref_image"]:
            try:
                name = os.path.basename(str(row["ref_image"]))
                if _file_in(name, _ref_dir()):
                    os.remove(os.path.join(_ref_dir(), name))
            except Exception as _exc:  # noqa: BLE001
                _log_exc("postcard.del_ref", _exc)
    _sweep_quietly(force=True)
    return {"ok": True}


# ── 旅行到一个地方，自动寄一张 ─────────────────────────────────────────
_auto_lock = threading.Lock()
_auto_inflight: set[str] = set()


def _note_episode(session_id: str, place: str, title: str, body: str) -> None:
    """把"寄了张明信片"写进它自己的经历，之后聊天里提起来能想得到。"""
    try:
        import json as _json

        now = int(time.time() * 1000)
        what = f"我在{place}给主人寄了一张明信片"
        if title:
            what += f"，正面是{title}"
        if body:
            what += f"，背面写的是「{body}」"
        ep_id = uuid.uuid4().hex
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, result, source_ids, "
            "salience, tag, confidence, status, zone, created_at, facets) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ep_id, session_id or "self", "self_activity", now, what, "", "",
             0.6, "出行", 0.8, "active", "hot", now, ""),
        )
        try:
            conn.execute("INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
                         (db.fts_text(what, "出行", ""), ep_id))
        except Exception:  # noqa: BLE001 - 索引失败退回 LIKE，不影响记事
            pass
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.episode", exc)


def _announce(session_id: str, item: dict) -> None:
    """寄完在会话里说一句（这就算一段对话，用户回"收到了"它接得住）。"""
    place = item.get("place") or ""
    body = (item.get("body") or "").strip()
    if item.get("style") == "text":
        txt = f"到{place}了，本来想给你寄张明信片，图没生成出来，先把字记下来：{body}"
    else:
        txt = f"到{place}了，给你寄了张明信片，在信箱里。{('我写的是：' + body) if body else ''}"
    try:
        from ..memory import store as _store

        msg = _store.save_message(session_id, "assistant", txt.strip(), source="postcard")
        try:
            from .. import ws as _ws

            _ws.push_message(session_id, {
                "type": "message", "role": "assistant", "content": txt.strip(),
                "seq": msg.get("seq"), "message_id": msg.get("message_id"),
                "content_type": "text", "time": msg.get("time"), "source": "postcard",
                "emotion": "", "emotion_intensity": 0.0, "bracket": "",
            })
        except Exception as _exc:  # noqa: BLE001 - 推送失败不影响落库
            _log_exc("postcard.push", _exc)
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.announce", exc)


def send_for_travel(session_id: str, place: str, title: str = "",
                    detail: str = "", feeling: str = "") -> str:
    """它旅行到某地时调用：开关开着、到了间隔、这个地方当天没寄过，就在后台寄一张。

    返回寄出的地点名；"" 表示没寄（开关关着 / 地方空 / 还没到间隔 / 今天已寄满 /
    同一地方当天寄过 / 正在出图中）。
    """
    place = (place or "").strip()[:40]
    if not place or not _enabled():
        return ""
    day = time.strftime("%Y-%m-%d")
    day0 = int(time.mktime(time.strptime(day, "%Y-%m-%d")) * 1000)
    key = place + "|" + day
    with _auto_lock:
        # 间隔/每日上限/去重必须在同一把锁里复查：两个不同地点同时进来时，
        # 若只在锁外各查一次，都会看到「今天还没寄」，一起出图就绕过每日张数限制（花真钱）。
        if not _interval_ok():
            return ""
        try:
            inflight_today = sum(1 for k in _auto_inflight if k.endswith("|" + day))
        except Exception:
            inflight_today = len(_auto_inflight)
        if _daily_used() + inflight_today >= _daily_limit():
            return ""
        if key in _auto_inflight:
            return ""
        try:
            _ensure_table()
            dup = db.get_conn().execute(
                "SELECT 1 FROM postcards WHERE place=? AND created_at>=? LIMIT 1", (place, day0)
            ).fetchone()
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.dupcheck", exc)
            dup = None
        if dup:
            return ""
        _auto_inflight.add(key)

    def _job():
        try:
            res = create_postcard(NewPostcard(
                place=place, title=title or place, style="photo", session_id=session_id,
                context=detail, feeling=feeling, auto=True,
            ))
            item = res.get("item") or {}
            if item:
                _announce(session_id, item)
                _note_episode(session_id, place, title or place, (item.get("body") or "").strip())
        except Exception as exc:  # noqa: BLE001
            _log_exc("postcard.auto", exc)
        finally:
            with _auto_lock:
                _auto_inflight.discard(key)

    threading.Thread(target=_job, daemon=True, name="postcard-auto").start()
    return place


def catch_up_today() -> str:
    """升级/重开时补今天这一张。

    2026-12-09：以前同一个地点 7 天冷却，8 个地点轮一圈后连续几天都不寄，
    用户看到的是「旅行开着、明信片没了」。现在启动时如果今天出过门、
    今天还没自动寄过、开关也开着，就按今天最近那趟补一张；同一天重复会自然挡住。
    """
    try:
        if not (_enabled() and _travel_enabled()):
            return ""
        from ..core import travel as _travel

        t = _travel.today_trip()
        if not t:
            return ""
        place = str(t.get("title") or "").strip()
        if not place:
            return ""
        return send_for_travel(
            str(t.get("session_id") or ""), place,
            detail=str(t.get("detail") or ""), feeling=str(t.get("feeling") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        _log_exc("postcard.catch_up", exc)
        return ""

