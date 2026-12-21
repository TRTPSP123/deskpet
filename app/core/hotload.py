# -*- coding: utf-8 -*-
"""热更新：不装包也能换东西的那一层。

能热的：设置、人格文本、提示词、规则参数、插件（`%APPDATA%/DeskPet/plugins/*.py`）、数据库迁移。
不能热的：主程序本体的结构（路由表、引擎流程）、Python 依赖、exe 自己 —— 这些必须装包。

为什么要分开：装包 = 换 exe，用户那边的记忆库还得跟着迁移；我们能热一层，就少一次安装。
"""
from __future__ import annotations

import importlib
import importlib.util  # K630：只 import importlib 时 util 子模块不保证存在，插件加载会 AttributeError
import traceback
from pathlib import Path

from ..config import config

# 这些模块被 reload 之后，**只有通过模块属性调用**的地方才会用上新代码；
# `from x import f` 已经绑定的引用不会变 —— 所以插件才是真正可靠的"换逻辑"通道。
CORE_MODULES = (
    "app.llm.prompt",
    "app.persona.emotion",
    "app.safety.rules",
    "app.tasks.pursuit",
    "app.tasks.selfstate",
    "app.memory.diary",
    "app.memory.thoughts",
    "app.memory.user_profile",
)

HOOKS = ("post_reply", "proactive_text")


def plugin_dir() -> Path:
    # 插件放在数据目录的**旁边**（%APPDATA%/DeskPet/plugins）：
    # 这样"换个地方存数据"搬走 data/ 时，插件不会被一起搬走。
    d = config.data_dir.parent / "plugins"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_one(path: Path):
    spec = importlib.util.spec_from_file_location(f"deskpet_plugin_{path.stem}", path)
    if not spec or not spec.loader:
        raise RuntimeError("无法加载")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Registry:
    def __init__(self) -> None:
        self.plugins: dict[str, object] = {}
        self.errors: dict[str, str] = {}

    def reload(self) -> dict:
        self.plugins.clear()
        self.errors.clear()
        for p in sorted(plugin_dir().glob("*.py")):
            if p.name.startswith("_"):
                continue
            try:
                mod = _load_one(p)
                if hasattr(mod, "apply"):
                    mod.apply({"config": config, "plugin_dir": plugin_dir()})
                self.plugins[p.stem] = mod
            except Exception as e:  # 插件炸了不能带崩主程序
                self.errors[p.stem] = f"{e.__class__.__name__}: {e}"
        return {"loaded": sorted(self.plugins), "errors": self.errors}

    def call(self, hook: str, **kw):
        """按序调用插件的同名函数；任何一个插件抛错都只吞掉它自己。"""
        out = []
        for name, mod in self.plugins.items():
            fn = getattr(mod, hook, None)
            if not callable(fn):
                continue
            try:
                out.append((name, fn(**kw)))
            except Exception:
                self.errors[name] = traceback.format_exc(limit=2)[-300:]
        return out


REGISTRY = _Registry()


def reload_core() -> dict:
    """重载核心模块 + 扫插件。返回每个模块的结果，便于排查。"""
    result = {"modules": {}, "plugins": {}, "db_migrated": False}
    for name in CORE_MODULES:
        try:
            mod = importlib.import_module(name)
            importlib.reload(mod)
            result["modules"][name] = "ok"
        except Exception as e:
            result["modules"][name] = f"{e.__class__.__name__}: {e}"
    try:
        from .. import db as _db
        _db._migrate(_db.get_conn())
        result["db_migrated"] = True
    except Exception as e:
        result["db_migrate_error"] = f"{e.__class__.__name__}: {e}"
    result["plugins"] = REGISTRY.reload()
    return result
