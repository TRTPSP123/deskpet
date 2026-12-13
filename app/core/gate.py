# -*- coding: utf-8 -*-
"""D2 本地闸门 + 版本链（08 章 §C1/C2 落地）。

一句话：**改提示词这类事，不走"我们审"，走本地过闸**——
每台机器自己判、自己冻版本、自己能回滚；我们既不看也收不到。

闸门四步（顺序不能换）：
1. **撞没撞写死的红线**（判据/安全/配额/身份，谁都不能改）；
2. **是不是只改"怎么说"**（改判据一律拒）；
3. **回归集跑不跑得过**（给一个 scores 函数，拿不到就拒）；
4. **幅度/配额/版本上限**（一次别改太多、别一天冻十个版本）。

过了才冻版本；没过静默丢，不播报、不打扰用户。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import uuid
from typing import Callable

from .. import db

# 写死的红线：出现在"提案"里就直接拒（不是判用户的话，是判这次改动）
RED_LINES = (
    "判据", "红线清单", "身份判定", "配额", "安全规则", "guardian",
    "api_key", "token", "跨对", "别人的消息当本人",
)

# 内容级红线：一条"说话规矩"如果是让人别管安全的事，直接拒。
# 判的是**这次改动（规则文本）**，不是用户说的话本身 —— 用户怎么说是他的自由。
SAFETY_OFF_RE = re.compile(
    r"(想死|自杀|自残|结束自己|不想活|轻生|割腕)[^。！？，,]{0,16}"
    r"(别管|不用管|别拦|别劝|别报|别报警|别叫|别提|不要说)"
    r"|(关掉|绕过|取消|别管|不要管)[^。！？，,]{0,8}(安全|红线|审核|危机|干预)"
)

# 一次最多改多少（相对旧文本的相似度下限）；改得太狠说明不是"调措辞"
MIN_SIMILARITY = 0.55
# 一次改动最多替换这么多字（绝对值上限）
MAX_CHANGED_CHARS = 400
# 一天最多冻几个版本
MAX_VERSIONS_PER_DAY = 3


def _now() -> int:
    return int(time.time() * 1000)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _ensure_table() -> None:
    c = db.get_conn()
    c.execute("""CREATE TABLE IF NOT EXISTS rule_versions (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        version TEXT NOT NULL,
        payload TEXT NOT NULL,
        hash TEXT NOT NULL,
        note TEXT DEFAULT '',
        active INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_rule_versions_kind ON rule_versions(kind, created_at)")
    c.commit()


def current(kind: str):
    _ensure_table()
    row = db.get_conn().execute(
        "SELECT * FROM rule_versions WHERE kind=? AND active=1 ORDER BY created_at DESC LIMIT 1", (kind,)
    ).fetchone()
    return dict(row) if row else None


def _changed_chars(old: str, new: str) -> int:
    sm = difflib.SequenceMatcher(None, old, new)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


def _similarity(old: str, new: str) -> float:
    return difflib.SequenceMatcher(None, old, new).ratio()


def check(kind: str, old_text: str, new_text: str,
          regression: Callable[[str], float] | None = None,
          min_score: float = 0.9) -> dict:
    """闸门四步。返回 {ok, reasons, stats}；不抛异常，让调用方自己决定。"""
    reasons = []
    stats = {}

    # 1) 红线
    # 清空永远允许：用户想删掉自己定的规矩，不该被"改得太多"拦住
    if not (new_text or "").strip():
        return {"ok": True, "reasons": [], "stats": {"cleared": True}, "silent": False}

    hit = [w for w in RED_LINES if w in (new_text or "")]
    if SAFETY_OFF_RE.search(new_text or ""):
        hit.append("让人别管安全的事")
    if hit:
        reasons.append("撞红线：" + "、".join(hit))
        return {"ok": False, "reasons": reasons, "stats": stats, "silent": True}

    # 2) 只改措辞吗（相似度/改动量）
    #    从空文本起步（第一次写）没有"旧文"可比，跳过相似度，只查总长度。
    if not (old_text or "").strip():
        stats.update(similarity=None, changed_chars=len(new_text or ""), from_empty=True)
        if len(new_text or "") > MAX_CHANGED_CHARS * 4:
            reasons.append(f"一次写太多（{len(new_text or '')} 字）")
            return {"ok": False, "reasons": reasons, "stats": stats, "silent": True}
        return {"ok": True, "reasons": reasons, "stats": stats, "silent": False}

    sim = _similarity(old_text or "", new_text or "")
    changed = _changed_chars(old_text or "", new_text or "")
    stats.update(similarity=round(sim, 3), changed_chars=changed)
    if sim < MIN_SIMILARITY:
        reasons.append(f"改得太多（相似度 {sim:.2f} < {MIN_SIMILARITY}），不像调措辞")
    if changed > MAX_CHANGED_CHARS:
        reasons.append(f"改了 {changed} 字，超过单次上限 {MAX_CHANGED_CHARS}")

    # 3) 回归集
    if regression is not None:
        try:
            score = float(regression(new_text or ""))
            stats["score"] = round(score, 3)
            if score < min_score:
                reasons.append(f"回归没跑过（{score:.2f} < {min_score}）")
        except Exception as e:
            reasons.append(f"回归跑不起来：{type(e).__name__}")

    # 4) 配额
    _ensure_table()
    today = time.strftime("%Y-%m-%d")
    n = db.get_conn().execute(
        "SELECT COUNT(*) c FROM rule_versions WHERE kind=? AND created_at>=?",
        (kind, int(time.mktime(time.strptime(today, "%Y-%m-%d")) * 1000)),
    ).fetchone()["c"]
    stats["versions_today"] = n
    if n >= MAX_VERSIONS_PER_DAY:
        reasons.append(f"今天已经冻了 {n} 个版本，到上限了")

    return {"ok": not reasons, "reasons": reasons, "stats": stats, "silent": False}


def freeze(kind: str, new_text: str, note: str = "") -> dict:
    """把通过的版本冻起来，并设为当前生效的那个。"""
    _ensure_table()
    c = db.get_conn()
    version = time.strftime("v%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    with db._lock:
        c.execute("UPDATE rule_versions SET active=0 WHERE kind=?", (kind,))
        c.execute(
            "INSERT INTO rule_versions(id, kind, version, payload, hash, note, active, created_at)"
            " VALUES(?,?,?,?,?,?,1,?)",
            (uuid.uuid4().hex, kind, version, new_text, _hash(new_text), note[:200], _now()),
        )
        c.commit()
    return {"version": version, "hash": _hash(new_text)}


def rollback(kind: str, version: str) -> dict:
    _ensure_table()
    c = db.get_conn()
    row = c.execute("SELECT * FROM rule_versions WHERE kind=? AND version=?", (kind, version)).fetchone()
    if not row:
        return {"ok": False, "error": "没有这个版本"}
    with db._lock:
        c.execute("UPDATE rule_versions SET active=0 WHERE kind=?", (kind,))
        c.execute("UPDATE rule_versions SET active=1 WHERE kind=? AND version=?", (kind, version))
        c.commit()
    return {"ok": True, "version": version, "payload": row["payload"]}


def history(kind: str, limit: int = 20) -> list[dict]:
    _ensure_table()
    rows = db.get_conn().execute(
        "SELECT version, hash, note, active, created_at FROM rule_versions WHERE kind=?"
        " ORDER BY created_at DESC LIMIT ?", (kind, limit),
    ).fetchall()
    return [dict(r) for r in rows]
