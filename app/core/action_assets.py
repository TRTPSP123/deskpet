# -*- coding: utf-8 -*-
"""动作素材槽（2026-11-22）。

为什么单独一个模块：插件文档 P1 要的是"一张 `动作 id → 素材` 的表 + 缺素材静默跳过"。
把它做成代码里的表、而不是散落在前端，是为了三件事：
1. 素材一张张到的时候，只改这里，不动前端；
2. 缺素材时**静默跳过**（返回空串），界面不出现裂图、也不报错；
3. 以后要扩到两三百个动作名，加一行即可，不用改调用方。

约定：
- 素材放在 `web/img/actions/` 下，PNG（带 alpha 也行），建议 96×96 或 64×64；
- 文件名小写连字符，同一动作可以有多个变体（`-1`、`-2`…），按动作 id 的哈希稳定轮换；
- **找不到就返回空串**，前端据此不画图。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

# 动作 id → 变体文件名（不含目录）。加素材 = 在这里多写一个文件名。
_TABLE: Dict[str, List[str]] = {
    "idle": [],
    "read": [],
    "tv": [],
    "desk": [],
    "write": [],
    "bored": [],
    "bubble": [],
}

# 可选外挂表：素材方给的批量清单可以放在这里，不用改代码
_EXTRA = Path(__file__).resolve().parent.parent / "data" / "action_assets.json"


def _load_extra() -> None:
    try:
        if _EXTRA.exists():
            data = json.loads(_EXTRA.read_text(encoding="utf-8"))
            for k, v in (data or {}).items():
                if isinstance(v, list):
                    _TABLE.setdefault(k, []).extend([str(x) for x in v])
                elif isinstance(v, str):
                    _TABLE.setdefault(k, []).append(v)
    except Exception:  # noqa: BLE001 - 外挂表坏了就当没有
        pass


_load_extra()


def _web_root() -> Path:
    """素材目录：源码跑用仓库 web，装好的用运行目录 web（与 app.js 同一份）。"""
    try:
        from ..config import config as _cfg

        for p in (Path(_cfg.data_dir) / "web", Path(__file__).resolve().parent.parent.parent / "web"):
            if p.exists():
                return p
    except Exception:  # noqa: BLE001
        pass
    return Path(__file__).resolve().parent.parent.parent / "web"


def variants(action_id: str) -> List[str]:
    """表里写了的以表为准；表里没写就去目录里找 `<id>-*.png`。

    这样素材方**只要把文件丢进 `web/img/actions/` 就生效**，不用等我改代码，
    也照样满足"缺素材静默跳过"（找不到就是空列表）。
    """
    aid = action_id or ""
    declared = list(_TABLE.get(aid, []))
    if declared:
        return declared
    if not aid:
        return []
    root = _web_root() / "img" / "actions"
    try:
        return sorted(p.name for p in root.glob(aid + "-*.png"))
    except Exception:  # noqa: BLE001
        return []


def path(action_id: str, key: str = "") -> str:
    """返回可直接放进 <img src> 的 URL；没有素材就是空串。"""
    names = variants(action_id)
    if not names:
        return ""
    root = _web_root() / "img" / "actions"
    exist = [n for n in names if (root / n).exists()]
    if not exist:
        return ""
    if key:
        idx = sum(ord(c) for c in key) % len(exist)
    else:
        idx = 0
    return "/img/actions/" + exist[idx]


def missing() -> Dict[str, int]:
    """给体检/素材核对用：每个动作声明了几个变体、实际有几个在盘上。"""
    root = _web_root() / "img" / "actions"
    out: Dict[str, int] = {}
    for k, names in _TABLE.items():
        out[k] = sum(1 for n in names if (root / n).exists())
    return out
