"""人格卡版本链（台账 #43）。

以前 `persona_core.ensure()` 只会"生成一次、之后只读"，没有任何改动入口，
所以 `memory_versions` 里永远不会有它——版本链等于没启用。

这里补三件事：
- `save_patch()`：改字段时把「改前 / 改后」写进 `memory_versions`（memory_type='persona'）；
- `versions()`：列出历史改动（新的在前）；
- `rollback_to()`：回到某次改动之前的样子，并把这步也记成一条（可再回滚）。
"""
from __future__ import annotations

import json
import os
import uuid

from ..memory import version as _version

TYPE = "persona"
ID = "core"


def _valid_persona(d) -> bool:
    """回滚写入前校验历史值是不是一份像样的人格卡，防止坏 JSON 把 core.json 写废。"""
    if not isinstance(d, dict) or not d:
        return False
    from . import persona_core as pc

    base = str(d.get("base") or "")
    base_text = str(d.get("base_text") or "")
    valid_keys = {b["key"] for b in pc.BASES}
    valid_texts = {b["text"] for b in pc.BASES}
    if base and base not in valid_keys:
        return False
    if not base and base_text not in valid_texts:
        return False
    for k in ("fears", "likes", "cares"):
        if k in d:
            if not isinstance(d[k], list) or not all(isinstance(x, str) for x in d[k]):
                return False
    if d.get("reveal") is not None and not isinstance(d.get("reveal"), (int, float)):
        return False
    return True


def _write(d: dict) -> None:
    """原子写盘 + 让 ensure() 的缓存失效（下一读自然重载）。"""
    from . import persona_core as pc

    p = pc.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(d, ensure_ascii=False, indent=2)
    tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    pc.reset_for_test()


def save_patch(patch: dict, reason: str = "手动调整") -> dict:
    """合并改动并记一条版本。返回改后的完整表。"""
    from . import persona_core as pc

    old = pc.ensure()
    new = dict(old)
    for k, v in (patch or {}).items():
        if v is None:
            continue
        new[k] = v
    new["version"] = int(new.get("version") or pc.VERSION)
    if new == old:
        return old
    _write(new)
    _version.correct_memory(
        TYPE, ID,
        json.dumps(old, ensure_ascii=False),
        json.dumps(new, ensure_ascii=False),
        reason,
    )
    return new


def versions(limit: int = 50) -> list[dict]:
    """历史改动（新的在前）。老库里可能没有 persona 行，返回空表即可。"""
    from .. import db

    # K631：负 limit 会触发 SQLite LIMIT -1 返回整表，统一夹到 1..200。
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = 50
    n = max(1, min(n, 200))
    rows = db.get_conn().execute(
        "SELECT id, old_value, new_value, reason, status, created_at "
        "FROM memory_versions WHERE memory_type=? ORDER BY created_at DESC LIMIT ?",
        (TYPE, n),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["preview"] = _preview(d.get("new_value") or "")
        d.pop("old_value", None)
        d.pop("new_value", None)
        out.append(d)
    return out


def _preview(raw: str, n: int = 60) -> str:
    try:
        d = json.loads(raw)
    except Exception:
        return raw[:n]
    base = d.get("base_text") or d.get("base") or ""
    likes = "、".join((d.get("likes") or [])[:2])
    return f"{base}｜喜欢：{likes}"[:n]


def rollback_to(version_id: str) -> dict | None:
    """回到某次改动**之前**（用那条的 old_value），并把这步也记一条。"""
    from .. import db
    from . import persona_core as pc

    r = db.get_conn().execute(
        "SELECT old_value, new_value FROM memory_versions WHERE id=? AND memory_type=?",
        (version_id, TYPE),
    ).fetchone()
    if not r:
        return None
    try:
        target = json.loads(r["old_value"] or "{}")
    except Exception:
        return None
    if not _valid_persona(target):
        return None
    cur = pc.ensure()
    _write(target)
    _version.correct_memory(
        TYPE, ID,
        json.dumps(cur, ensure_ascii=False),
        json.dumps(target, ensure_ascii=False),
        "回滚到第 %s 条改动之前" % version_id[:8],
    )
    return target
