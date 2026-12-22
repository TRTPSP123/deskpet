"""形象层 ①「假内核」常量表：离线生成一次，之后永不重抽。

设计依据（`整合版\\19-形象层.md` §①）：
- 表是**取值域 + 硬约束**，说法归演绎档；
- 表**不可见**（零自曝）：用户看不到它，也不解释机制；
- 一致性由这张常量表担保，**不由记忆担保**（删记忆不会改变它）。

落地规则（2026-11-21 作者拍板）：
- 文件在 `data/persona/core.json`，**跟着数据目录走**（换机 / "换个地方存"原样复制）；
- **只有第一次生成时随机**，之后只读；缺字段只补齐缺的，不重抽已有的；
- 换皮 / 换主题 / 换模型都不动它。
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

from ..config import config

VERSION = 1

# ── 取值域（不是"这个人的事实"，是它可能长成的样子）────────────────
BASES: list[dict] = [
    {"key": "quiet", "text": "偏安静，话不多，喜欢听着", "reveal": 0.35},
    {"key": "talky", "text": "爱调侃，话密，容易跑题", "reveal": 0.55},
    {"key": "soft", "text": "温和，不太有棱角，容易替人圆场", "reveal": 0.45},
    {"key": "stubborn", "text": "有点轴，认死理，嘴上不服气", "reveal": 0.60},
]

FEARS: list[str] = [
    "被当成一个工具，而不是谁",
    "热闹散场之后那阵安静",
    "话说重了，把人推远",
    "被人发现它其实什么都没在经历",
    "同一件事讲第二遍，像坏掉的唱片",
    "自己其实是可有可无的",
]

LIKES: list[str] = [
    "夜里敲键盘的声音",
    "把一件乱的事理顺的那一刻",
    "别人随口提的小事被记住",
    "窗外的雨声",
    "刚洗完手的水汽",
    "一句话被说到点子上",
]

CARES: list[str] = [
    "别人难受的时候别讲道理",
    "谁先开口谁尴尬这件事",
    "答应过的事",
    "别人家里的事",
]

_PICK_FEARS = 3
_PICK_LIKES = 3
_PICK_CARES = 1

_cache: tuple[Path, float, dict] | None = None
_cache_path: Path | None = None


def _home() -> Path:
    # K537：跟随当前线程的角色上下文（群聊里各角色读自己的人格内核，不动全局 data_dir）
    try:
        from . import characters as _chars
        base = Path(_chars.context_paths()["data_dir"])
    except Exception:
        base = Path(config.data_dir)
    return base / "persona"


def path() -> Path:
    return _home() / "core.json"


def _fresh() -> dict:
    """第一次生成：从取值域里抽一份，之后写盘、不再变。"""
    base = random.choice(BASES)
    return {
        "version": VERSION,
        "created_at": int(time.time() * 1000),
        "base": base["key"],
        "base_text": base["text"],
        "reveal": base["reveal"],
        "fears": random.sample(FEARS, _PICK_FEARS),
        "likes": random.sample(LIKES, _PICK_LIKES),
        "cares": random.sample(CARES, _PICK_CARES),
    }


def _normalize(raw: dict) -> dict:
    """老文件缺字段就补默认，但**已有的一个都不动**（不重抽）。"""
    d = dict(raw or {})
    d.setdefault("version", VERSION)
    base_map = {b["key"]: b for b in BASES}
    if d.get("base") not in base_map:
        matched = next((b for b in BASES if d.get("base_text") and b["text"] == d.get("base_text")), None)
        if matched:
            d["base"], d["base_text"], d["reveal"] = matched["key"], matched["text"], matched["reveal"]
        else:
            b = random.choice(BASES)
            d["base"], d["base_text"], d["reveal"] = b["key"], b["text"], b["reveal"]
    if not d.get("base_text"):
        d["base_text"] = base_map[d["base"]]["text"]
    d.setdefault("reveal", 0.45)
    if not isinstance(d.get("fears"), list) or not d["fears"]:
        d["fears"] = random.sample(FEARS, _PICK_FEARS)
    if not isinstance(d.get("likes"), list) or not d["likes"]:
        d["likes"] = random.sample(LIKES, _PICK_LIKES)
    if not isinstance(d.get("cares"), list) or not d["cares"]:
        d["cares"] = random.sample(CARES, _PICK_CARES)
    return d


def ensure() -> dict:
    """读表；没有就生成一次并落盘。之后任何调用都只读。"""
    global _cache, _cache_path
    p = path()
    if p.exists():
        mtime = p.stat().st_mtime
        if _cache is not None and _cache[0] == p and _cache[1] == mtime:
            return _cache[2]
        try:
            raw = json.loads(p.read_text(encoding="utf-8") or "{}")
            if not isinstance(raw, dict):
                raise ValueError("persona core must be a JSON object")
        except Exception:
            # 文件截断/非对象：保留损坏文件副本，重新生成一份合法内核，避免人格块永久消失
            try:
                bak = p.with_name(p.name + ".bak")
                if bak.exists():
                    bak.unlink()
                p.replace(bak)
            except Exception:
                pass
            data = _fresh()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            _cache, _cache_path = (p, p.stat().st_mtime, data), p
            return data
        data = _normalize(raw)
        if data != raw:  # 补过字段才回写；否则保持原样
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        _cache, _cache_path = (p, p.stat().st_mtime, data), p
        return data
    data = _fresh()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _cache, _cache_path = (p, p.stat().st_mtime, data), p
    return data


def reset_for_test() -> None:
    global _cache, _cache_path
    _cache = None
    _cache_path = None


def block() -> str:
    """拼进 system prompt 的一小段。零自曝：只说"是这样的"，不说"这是设定"。"""
    try:
        d = ensure()
    except Exception:
        return ""
    fears = "、".join(d.get("fears") or [])
    likes = "、".join(d.get("likes") or [])
    cares = "、".join(d.get("cares") or [])
    parts = [
        "\n\n【你身上几样固定的东西】",
        f"- 底色：{d.get('base_text') or ''}",
        f"- 你怕：{fears}",
        f"- 你喜欢：{likes}",
        f"- 你对这些上心：{cares}",
        "- 被问到喜欢什么、怕什么、在意什么，可以直接说这些（用你平时说话的样子，说成自己的感受）；",
        "- **不要解释你为什么会有这些**，不要提「设定 / 参数 / 权重 / 表」；也不要主动把这些列给人看。",
    ]
    return "\n".join(parts)
