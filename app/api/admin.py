"""本机管理接口：重建记忆层 / 查看状态 / 热加载 / 心跳 / 退出。

**只在本机可用**：`127.0.0.1` 之外的请求一律 403。
这个接口能重写记忆层，不能给手机、更不能给公网。

    GET  /api/admin/reindex                 看会得到什么（只读）
    POST /api/admin/reindex {"apply":true}  真跑（默认只重建 episodes）
    POST /api/admin/reindex/rollback/{id}   回滚某一次
    GET  /api/admin/status                  现状
    POST /api/admin/reload                  热加载记忆层模块
    POST /api/admin/ping                    页面心跳（关窗自动退出用）
    GET  /api/admin/idle                    多久没心跳了
    POST /api/admin/quit                    立刻退出
"""
from __future__ import annotations

import importlib
import os
import threading
import time
from typing import Any

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..memory import reindex
from .. import settings_store as settings
from ..version import VERSION

router = APIRouter()
_last_ping = {"ts": 0.0, "seen": False}
_lock = threading.Lock()


def _local(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    if host in ("127.0.0.1", "::1", "localhost"):
        return True
    raise HTTPException(403, "这个接口只允许在本机调用（127.0.0.1）")


class ReindexIn(BaseModel):
    apply: bool = False
    scopes: list[str] = ["episodes"]
    limit: int = 0
    days: int = 0
    allow_model: bool = False
    merge: bool = False


@router.get("/api/admin/status")
def admin_status(request: Request) -> dict:
    _local(request)
    out = reindex.status()
    out["version"] = VERSION
    return out


@router.get("/api/admin/reindex")
def admin_reindex_plan(request: Request, scopes: str = "episodes",
                       limit: int = 0, days: int = 0) -> dict:
    _local(request)
    return reindex.plan(tuple(s for s in scopes.split(",") if s), limit=limit, days=days)


@router.post("/api/admin/reindex")
def admin_reindex(request: Request, req: ReindexIn) -> dict:
    _local(request)
    if not req.apply:
        return reindex.plan(tuple(req.scopes), limit=req.limit, days=req.days)
    return reindex.run(tuple(req.scopes), limit=req.limit, allow_model=req.allow_model,
                       days=req.days, merge=req.merge)


@router.post("/api/admin/reindex/rollback/{run_id}")
def admin_reindex_rollback(request: Request, run_id: str) -> dict:
    _local(request)
    return reindex.rollback(run_id)


@router.post("/api/admin/reload")
def admin_reload(request: Request) -> dict[str, Any]:
    """热加载记忆层的规则模块（改了 tag_of / has_anchor / 去重 之后不用重装）。"""
    _local(request)
    mods = ("app.memory.tags", "app.memory.anchor", "app.memory.episode",
            "app.memory.pipeline", "app.memory.reindex", "app.memory.profile")
    done = []
    for name in mods:
        try:
            importlib.reload(importlib.import_module(name))
            done.append(name)
        except Exception as exc:  # noqa: BLE001
            done.append(f"{name}: {type(exc).__name__}: {exc}")
    return {"ok": True, "framework": reindex.FRAMEWORK_VER, "reloaded": done}


# ---------------- 心跳 / 退出（2026-11-22，"关掉就彻底关掉"） ----------------


# ── 备份：列表 + 打开文件夹（#14 的第一半：先让人看得见、够得着） ──────────
def _backup_dir() -> Path:
    # 快照目录叫 backup（单数），与 data/ 同级——见 app/core/backup.py:18。
    # 我第一版写成 data/../backups（复数），那是另一个空目录，列表只出来 1 项。
    from ..config import config
    return Path(config.data_dir).parent / "backup"


@router.get("/api/admin/backups")
def admin_backups(request: Request) -> dict:
    if not _local(request):
        raise HTTPException(403, "只允许本机访问")
    d = _backup_dir()
    items = []
    if d.exists():
        for sub in sorted(d.iterdir()):
            if not sub.is_dir():
                continue
            try:
                files = [f for f in sub.rglob("*") if f.is_file()]
                size = sum(f.stat().st_size for f in files)
                newest = max((f.stat().st_mtime for f in files), default=sub.stat().st_mtime)
            except Exception:
                size, newest = 0, 0
            items.append({"name": sub.name, "mb": round(size / 1048576, 1),
                          "when": int(newest * 1000), "files": len(files)})
    items.sort(key=lambda x: x["when"], reverse=True)
    try:
        from ..core.backup import _policy as _bk_policy

        pol = _bk_policy()
    except Exception:  # noqa: BLE001 - 策略读不到不该让列表失败
        pol = {}
    return {"dir": str(d), "count": len(items), "items": items[:20], "policy": pol}


def _verify_snapshot(name: str) -> dict:
    """校验一份快照能不能用（不还原）：完整性 + 关键表行数。

    抽出来给"单份校验"和"抽样校验"（#75）共用：同一套判据，别写两遍。
    """
    import shutil
    import sqlite3
    import tempfile

    root = _backup_dir()
    src = root / name / "deskpet.db"
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"这份快照里没有 deskpet.db（{name}）")

    tmp = Path(tempfile.mkdtemp(prefix="dp-verify-"))
    try:
        dst = tmp / "deskpet.db"
        shutil.copy2(src, dst)
        for suffix in ("-wal", "-shm"):
            side = root / name / ("deskpet.db" + suffix)
            if side.exists():
                shutil.copy2(side, tmp / ("deskpet.db" + suffix))
        con = sqlite3.connect("file:" + str(dst) + "?mode=ro", uri=True)
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]

        def _count(table):
            try:
                return int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except Exception:
                return -1

        out = {
            "ok": integrity == "ok",
            "name": name,
            "integrity": integrity,
            "mb": round(src.stat().st_size / 1048576, 2),
            "messages": _count("messages"),
            "episodes": _count("episodes"),
            "profile": _count("user_profile"),
        }
        con.close()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/api/admin/backup/verify")
def backup_verify(payload: dict = {}):
    """校验一份快照能不能用（不还原）；不给名字就查最新那份。"""
    name = str((payload or {}).get("name") or "").strip()
    if not name:
        root = _backup_dir()
        dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda d: d.stat().st_mtime, reverse=True)
        if not dirs:
            raise HTTPException(status_code=404, detail="还没有任何快照")
        name = dirs[0].name
    return _verify_snapshot(name)


@router.post("/api/admin/backup/sample")
def backup_sample(payload: dict = {}):
    """抽查最近 N 份快照（默认 3）：只读跑 integrity_check + 行数，不动任何东西。

    为什么要有：单份校验只能证明"最新那份没坏"，而备份最常见的失败是
    "某几份悄悄坏了、等到真要还原才发现"。抽样把这件事变成一分钟的例行检查。
    """
    n = int((payload or {}).get("n") or 3)
    n = max(1, min(10, n))
    root = _backup_dir()
    if not root.exists():
        return {"ok": False, "checked": 0, "items": [], "detail": "还没有备份目录"}
    dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda d: d.stat().st_mtime, reverse=True)[:n]
    items = []
    for d in dirs:
        try:
            items.append(_verify_snapshot(d.name))
        except HTTPException as e:
            items.append({"ok": False, "name": d.name, "integrity": str(e.detail)})
        except Exception as e:  # 坏到连打开都失败，也要如实列出来
            items.append({"ok": False, "name": d.name, "integrity": f"{type(e).__name__}: {e}"})
    good = sum(1 for x in items if x.get("ok"))
    return {"ok": good == len(items) and bool(items), "checked": len(items), "good": good, "items": items}


@router.post("/api/admin/backups/open")
def admin_backups_open(request: Request) -> dict:
    if not _local(request):
        raise HTTPException(403, "只允许本机访问")
    d = _backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        import os
        os.startfile(str(d))  # type: ignore[attr-defined]
        return {"ok": True, "dir": str(d)}
    except Exception as ex:
        raise HTTPException(400, f"打不开文件夹：{type(ex).__name__}")

def touch() -> None:
    """内部刷心跳：QQ 等后台通道收到消息时调，防 watchdog 把纯 QQ 场景误判为空闲退出。"""
    with _lock:
        _last_ping["ts"] = time.time()
        _last_ping["seen"] = True


def ping_state() -> dict:
    with _lock:
        return {"ts": _last_ping["ts"], "seen": _last_ping["seen"]}


def idle_seconds() -> float:
    st = ping_state()
    if not st["seen"]:
        return -1.0
    return time.time() - st["ts"]


@router.post("/api/admin/ping")
def admin_ping(request: Request) -> dict:
    _local(request)
    touch()
    return {"ok": True}


@router.get("/api/admin/idle")
def admin_idle(request: Request) -> dict:
    _local(request)
    return {"idle_seconds": round(idle_seconds(), 1)}


@router.post("/api/admin/quit")
def admin_quit(request: Request) -> dict:
    _local(request)
    # 先把响应发出去再死，不然前端只看到连接被重置。
    # 2026-12-07：不再裸 os._exit —— 那等于"不打招呼就走"，
    # 下次启动会把这次正常关窗误判成"被外部杀掉"。改走 lifecycle，留一行原因。
    from ..core import lifecycle

    threading.Timer(0.6, lambda: lifecycle.exit_now("请求 /api/admin/quit")).start()
    return {"ok": True, "message": "小桌要睡了"}


def watchdog(stop: threading.Event) -> None:
    """页面关了 120 秒就退出（只有曾经 ping 过才生效，避免无界面启动被秒杀）。"""
    while not stop.wait(30):
        try:
            if str(settings.get("app.exit_on_idle", "1")) == "0":
                continue
            if idle_seconds() >= 120:
                from ..core import lifecycle

                lifecycle.exit_now("页面关了 120 秒，自己收工")
        except Exception:  # noqa: BLE001 - 看门狗自己不能把进程搞崩
            continue

@router.post("/api/admin/restore")
def admin_restore(payload: dict) -> dict:
    """预约回滚：只写 pending 文件并让程序退出，真正的替换发生在下次启动（#14）。"""
    import json as _json
    import threading as _th
    import time as _time

    from ..config import config

    from fastapi import HTTPException

    name = str((payload or {}).get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="没给快照名")
    root = config.data_dir.parent / "backup"
    snap = root / name
    if snap.is_dir():
        if not (snap / "deskpet.db").exists():
            raise HTTPException(status_code=400, detail="这份快照里没有 deskpet.db")
    elif not snap.is_file():
        raise HTTPException(status_code=404, detail="找不到这份快照，可能已经被清理了")
    flag = config.data_dir / "restore.json"
    flag.write_text(
        _json.dumps({"snapshot": str(snap), "at": int(_time.time() * 1000)}, ensure_ascii=False),
        encoding="utf-8",
    )

    def _bye() -> None:
        _time.sleep(0.8)          # 先让这次 HTTP 响应发出去
        # 2026-12-07：改成留痕再退，理由同 admin_quit——这是有意的退出，不是意外。
        from ..core import lifecycle

        lifecycle.exit_now("预约回滚 %s，退出换库" % name)

    _th.Thread(target=_bye, daemon=True, name="deskpet-restore-quit").start()
    return {"ok": True, "will_restart": True, "snapshot": name}
