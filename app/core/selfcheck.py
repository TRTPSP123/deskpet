"""启动自检（#71）：把"能不能跑起来"的三件事在启动时验一遍，写在日志里也给 health 读。

三件事：
1. 库：能打开、能读、关键表在（messages/episodes/user_profile/settings）
2. 模型：有没有可用 key（不看值，只报有/没有）
3. 隧道：当前能不能拿到公网地址（拿不到不算错，只是"出门不可用"）

设计口径：
- **只读**，不改任何数据、不建表（建表交给 db.get_conn）
- 任何一项失败都不阻止启动（桌宠要尽量能开），但结果要留下
- 结果暴露在 /api/health 的 `selfcheck` 里，前端"体检页"直接展示
"""
from __future__ import annotations

import copy
import time
from typing import Any

_LAST: dict[str, Any] = {"at": 0.0, "ms": 0, "db": None, "model": None, "tunnel": None}


def _check_db() -> dict:
    from .. import db

    t0 = time.perf_counter()
    try:
        conn = db.get_conn()
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        need = {"messages", "episodes", "user_profile", "settings"}
        missing = sorted(need - tables)
        n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        return {
            "ok": not missing,
            "ms": int((time.perf_counter() - t0) * 1000),
            "messages": n,
            "missing": missing,
        }
    except Exception as exc:  # 自检本身不许抛
        return {"ok": False, "ms": int((time.perf_counter() - t0) * 1000),
                "reason": f"{type(exc).__name__}: {exc}"[:160]}


def _check_model() -> dict:
    t0 = time.perf_counter()
    try:
        from ..llm import client as llm_client

        # 复用它自己的判据（base_url / api_key / model 三样齐了才算"能跑"），
        # 别自己再推一遍 key 存在哪 —— key 可能在 settings 的 llm.api_key.<provider>，
        # 也可能在 config.yaml，之前自己实现判据误报过"没 key"。
        cur = {}
        try:
            raw_cur = llm_client.current_model()
            cur = raw_cur if isinstance(raw_cur, dict) else {}
        except Exception:
            cur = {}
        has = False
        fn = getattr(llm_client, "has_usable_model", None)
        if callable(fn):
            try:
                has = bool(fn())
            except Exception:
                has = False
        if not has:
            has = bool(cur.get("base_url")) and bool(cur.get("api_key")) \
                and bool(str(cur.get("model") or "").strip())
        provider = str(cur.get("provider") or "").strip()
        if not provider:
            key = str(cur.get("key") or "")
            provider = key.split(":", 1)[0] if ":" in key else ""
        return {
            "ok": has,
            "ms": int((time.perf_counter() - t0) * 1000),
            "provider": provider[:80],
            "model": str(cur.get("model") or ""),
            "host": str(cur.get("host") or ""),
        }
    except Exception as exc:
        return {"ok": False, "ms": 0, "reason": f"{type(exc).__name__}: {exc}"[:160]}


def _check_tunnel() -> dict:
    t0 = time.perf_counter()
    try:
        from ..tools import tunnel

        url = ""
        try:
            url = tunnel.current_url() or ""
        except Exception:
            url = ""
        return {
            "ok": True,          # 隧道不通不算启动失败
            "available": bool(url),
            "url": url,
            "ms": int((time.perf_counter() - t0) * 1000),
        }
    except Exception as exc:
        return {"ok": True, "available": False, "ms": 0,
                "reason": f"{type(exc).__name__}: {exc}"[:160]}


def run() -> dict:
    """跑一遍并把结果记进模块级 _LAST；返回结果。"""
    t0 = time.perf_counter()
    out = {"db": _check_db(), "model": _check_model(), "tunnel": _check_tunnel()}
    out["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out["ms"] = int((time.perf_counter() - t0) * 1000)
    _LAST.update(out)

    bad = [k for k in ("db", "model") if not out[k].get("ok")]
    tail = f"db={'ok' if out['db'].get('ok') else 'BAD'} " \
           f"model={'ok' if out['model'].get('ok') else 'none'} " \
           f"tunnel={'on' if out['tunnel'].get('available') else 'off'}"
    if bad:
        print(f"[selfcheck] {tail}  <-- {','.join(bad)} 有问题（不阻止启动）")
    else:
        print(f"[selfcheck] {tail}")
    return copy.deepcopy(_LAST)


def last() -> dict:
    return copy.deepcopy(_LAST)
