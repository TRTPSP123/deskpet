"""日志写入器现在实际在用的上限 / 保留份数（#77）。

为什么单独放一个小模块：写入器住在 `run.py`，但打包后进程的 `__main__` 才是它，
`import run` 会再导入一份新的（拿不到 `_LOG_OUT`）。健康检查要报"真实在用的值"，
只能靠一个双方都能 import 的中间人。
"""
from __future__ import annotations

_state = {"max_mb": 0.0, "keep": 0, "path": ""}


def set_limits(max_bytes: int, keep: int, path: str = "") -> None:
    _state["max_mb"] = round(int(max_bytes) / 1048576, 2)
    _state["keep"] = int(keep)
    if path:
        _state["path"] = str(path)


def get() -> dict:
    return dict(_state)


def is_live() -> bool:
    return _state["max_mb"] > 0
