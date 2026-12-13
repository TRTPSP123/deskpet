"""给插件/设置文档做落地核对的辅助接口：报"我们的记忆从哪来"。

用户文档里写的是"自动查 ~/.dsh/sessions，只读副本"。我们现在的记忆是自建 SQLite，
没有那条导入链。这个接口不假装有——它只如实报三件事：
  1. 文档里那个路径在不在、能不能读；
  2. 我们自己的记忆库在哪、多少条；
  3. 目前有没有"从 DSH 会话导入"这条链（没有就说没有）。
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter

from .. import db
from ..core.safe import log_exc as _log_exc

router = APIRouter()

_DOC_PATH_HINT = "~/.dsh/sessions"


def _doc_path() -> Path:
    """文档写的路径，用当前用户展开（Windows: C:\\Users\\<你>\\.dsh\\sessions）。"""
    return Path(os.path.expanduser(_DOC_PATH_HINT))


@router.get("/api/memory/source")
def memory_source():
    out = {
        "own": {"path": "", "messages": 0, "episodes": 0},
        "dsh_sessions": {"path": str(_doc_path()), "exists": False, "readable": False, "entries": 0},
        "import_chain": False,
        "note": "",
    }
    try:
        from .. import config as _cfg_pkg  # 仅为拿到同目录的 config 实例
    except Exception:
        _cfg_pkg = None
    try:
        from ..config import config
        out["own"]["path"] = str(config.db_path)
        con = db.get_conn()
        out["own"]["messages"] = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        out["own"]["episodes"] = con.execute(
            "SELECT COUNT(*) FROM episodes WHERE status='active'").fetchone()[0]
    except Exception as _exc:
        _log_exc("memory.source.own", _exc)

    p = _doc_path()
    try:
        out["dsh_sessions"]["exists"] = p.exists()
        if p.exists() and p.is_dir():
            out["dsh_sessions"]["readable"] = os.access(str(p), os.R_OK)
            try:
                out["dsh_sessions"]["entries"] = len(list(p.iterdir()))
            except OSError as _exc:
                _log_exc("memory.source.list", _exc)
    except OSError as _exc:
        _log_exc("memory.source.probe", _exc)

    if out["dsh_sessions"]["exists"]:
        out["note"] = "这个目录在，但「从 DSH 会话导入」这条链还没做——现在的记忆只来自本软件里的对话。"
    else:
        out["note"] = "没找到 ~/.dsh/sessions；本软件的对话也不需要它，记忆在本机自己的库里。"
    out["import_chain"] = False
    return out
