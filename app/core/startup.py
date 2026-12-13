"""冷启动耗时（#83）：从进程起来到 /api/health 能回 200 用了多久。

`run.py` 在就绪那一刻写一笔，健康检查把它报出来。这样"最近是不是越起越慢"
不用凭感觉——装完新版顺手看一眼就行。历史留在 `logs/startup.log`。
"""
from __future__ import annotations

_state = {"ms": 0, "at": "", "port": 0, "history": []}


def record(ms: int, port: int = 0, at: str = "") -> None:
    _state["ms"] = int(ms)
    _state["port"] = int(port)
    if at:
        _state["at"] = at


def get() -> dict:
    return {"ms": _state["ms"], "at": _state["at"], "port": _state["port"]}


def parse_log(text: str, limit: int = 10) -> list[dict]:
    """把 startup.log 读成最近 N 条（新→旧），给健康页看趋势用。"""
    out = []
    for ln in reversed(text.splitlines()):
        parts = ln.strip().split()
        if len(parts) < 4:
            continue
        try:
            ms = int(parts[-1].rstrip("ms"))
        except ValueError:
            continue
        out.append({"at": " ".join(parts[:2]), "build": parts[2], "ms": ms})
        if len(out) >= limit:
            break
    return out
