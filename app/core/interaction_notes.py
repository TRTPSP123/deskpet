# -*- coding: utf-8 -*-
"""互动记账（J3）：摸头 / 戳 / 点脚 / 拎起来 / 甩出去。

主人刚才在桌宠卡片上做了这些动作，先在本机记一小会儿；等下一次聊天组装上下文时
交给模型顺口带一句（例如「刚才你摸了我好几下」），然后清空。

口径：
- 只记动作类型与次数，不记时间线、不记按键内容、不记屏幕；
- 30 分钟没说话就自动过期，不攒成一堆旧账；
- 文件就在数据目录下，用户可以随时删（pet_interactions.json）。
"""
from __future__ import annotations

import json
import os
import threading
import time

from ..config import config

# 动作 -> 中文叫法（给提示词用，不直接展示给用户）
KINDS = {
    "pet": "摸头",
    "poke": "戳了一下",
    "tail": "点了点脚",
    "lift": "拎起来",
    "throw": "甩出去",
    "double": "双击逗了一下",
}

MAX_AGE_MS = 30 * 60 * 1000
MAX_PER_KIND = 30
_LOCK = threading.Lock()


def _path():
    return config.data_dir / "pet_interactions.json"


def _empty() -> dict:
    return {"counts": {}, "last": 0}


def _load() -> dict:
    try:
        p = _path()
        if not p.exists():
            return _empty()
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty()
        if not isinstance(raw.get("counts"), dict):
            return _empty()
        counts = raw["counts"]
        raw_last = raw.get("last", 0)
        if isinstance(raw_last, bool) or raw_last is None or raw_last == "":
            return _empty()
        try:
            last = int(raw_last)
        except (TypeError, ValueError, OverflowError):
            return _empty()
        now = int(time.time() * 1000)
        if last <= 0:
            return _empty()
        if last > now + 60 * 1000:
            return _empty()
        if (now - last) > MAX_AGE_MS:
            return _empty()
        clean = {}
        for k, v in counts.items():
            if k in KINDS:
                if isinstance(v, bool):
                    continue
                try:
                    n = int(v)
                except Exception:
                    n = 0
                if n > 0:
                    clean[k] = min(MAX_PER_KIND, n)
        if not clean:
            return _empty()
        return {"counts": clean, "last": last}
    except Exception:
        return _empty()


def _save(data: dict) -> None:
    tmp = None
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        try:
            if tmp is not None and tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def record(kind: str, n: int = 1) -> dict:
    """记一次互动。非法 kind 忽略；返回当前累计。"""
    kind = str(kind or "").strip().lower()
    if kind not in KINDS:
        return {"ok": False, "total": 0}
    try:
        n = max(1, min(5, int(n or 1)))
    except Exception:
        n = 1
    now = int(time.time() * 1000)
    with _LOCK:
        data = _load()
        counts = data.get("counts") or {}
        counts[kind] = min(MAX_PER_KIND, int(counts.get(kind) or 0) + n)
        data["counts"] = counts
        data["last"] = now
        _save(data)
        total = sum(int(v or 0) for v in counts.values())
    return {"ok": True, "total": total}


def snapshot() -> dict:
    """只读查看当前攒着的互动（测试/排查用）。"""
    with _LOCK:
        return _load()


def take_block() -> str:
    """取走攒着的互动并清空，返回给系统提示词的一句话；没有就返回空串。"""
    with _LOCK:
        data = _load()
        counts = data.get("counts") or {}
        if not counts:
            return ""
        parts = []
        for k, label in KINDS.items():
            n = int(counts.get(k) or 0)
            if n > 0:
                parts.append(f"{label}×{n}" if n > 1 else label)
        _save(_empty())
    if not parts:
        return ""
    return (
        "\n\n【刚才的互动】主人刚才在桌宠卡片上做了这些动作："
        + "、".join(parts)
        + "。这是真的发生的（不是聊天里说的）。"
        "如果这一轮话题自然，可以在开头顺口带一句（比如「刚才你摸了我好几下」），"
        "只说一次、别展开、别每轮都提；如果他在说正事或情绪很重，就先不提。"
        "别编造这里没有的互动。"
    )