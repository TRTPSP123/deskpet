# -*- coding: utf-8 -*-
"""拟人化·自我参照召回（K666，第四/五编 R56–R57、R65、R70 落地）。

做什么：回复前从「一周以前的用户消息」里挑一条，给模型一句提示（extra_hint），
让它有机会像人一样突然想起来（「你上次说要去合肥出差来着」）；带频控，避免每句都「我记得」。

规则（第六轮参数表）：
- 旧记忆：用户消息、>7 天前、有效字数 ≥8、状态正常、24h 内没被用过。
- 频控：任意连续 5 轮里最多注入 2 次（每轮最多 1 条 hint）。
- 24h 内同一条旧记忆不复用。
- 开关 `chat.self_ref`（默认开）。
- 读不到库/没旧记忆 → 返回 None，不抛错。

落库：`self_ref_rounds(session_id, ts, given)` 记每轮是否注入；`self_ref_log(session_id, msg_id, ts)` 记用过的记忆。
"""
from __future__ import annotations

import re
import time

OLD_MIN_DAYS = 7.0
WINDOW_ROUNDS = 5
MAX_IN_WINDOW = 2
REUSE_BLOCK_MS = 24 * 3600 * 1000
MIN_CHARS = 8

_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:…~～\-—\"'“”‘’（）()《》【】\[\]]+")


def _setting_on() -> bool:
    try:
        from .. import settings_store
        return settings_store.get_bool("chat.self_ref", True)
    except Exception:
        return True


def _ensure_tables(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS self_ref_rounds("
        "session_id TEXT, ts INTEGER, given INTEGER)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS self_ref_log("
        "session_id TEXT, msg_id TEXT, ts INTEGER)"
    )


def quota_allow(given_flags_last4: list[int]) -> bool:
    """纯函数：最近 4 轮是否已用满（连续 5 轮 ≤2 次）。"""
    used = sum(1 for g in (given_flags_last4 or []) if g)
    return used < MAX_IN_WINDOW


def _recent_rounds(conn, session_id: str) -> list[int]:
    rows = conn.execute(
        "SELECT given FROM self_ref_rounds WHERE session_id=? ORDER BY rowid DESC LIMIT ?",
        (session_id, WINDOW_ROUNDS - 1),
    ).fetchall()
    return [int(r["given"] or 0) for r in reversed(rows)]


def _record_round(conn, session_id: str, ts: int, given: int) -> None:
    conn.execute("INSERT INTO self_ref_rounds(session_id, ts, given) VALUES(?,?,?)",
                 (session_id, int(ts), int(given)))
    # 只留最近 50 轮，防表无限涨
    conn.execute(
        "DELETE FROM self_ref_rounds WHERE session_id=? AND rowid NOT IN "
        "(SELECT rowid FROM self_ref_rounds WHERE session_id=? ORDER BY rowid DESC LIMIT 50)",
        (session_id, session_id),
    )


def _pick_old_message(conn, session_id: str, now_ms: int) -> dict | None:
    cutoff = now_ms - int(OLD_MIN_DAYS * 86400 * 1000)
    try:
        rows = conn.execute(
            "SELECT id, content, time FROM messages WHERE session_id=? AND role='user' "
            "AND time < ? AND status='normal' ORDER BY time DESC LIMIT 80",
            (session_id, cutoff),
        ).fetchall()
    except Exception:
        rows = conn.execute(
            "SELECT id, content, time FROM messages WHERE session_id=? AND role='user' "
            "AND time < ? ORDER BY time DESC LIMIT 80",
            (session_id, cutoff),
        ).fetchall()
    if not rows:
        return None
    # 24h 内用过的 msg_id 不复用
    used_ids: set[str] = set()
    try:
        for r in conn.execute(
            "SELECT msg_id FROM self_ref_log WHERE session_id=? AND ts > ?",
            (session_id, now_ms - REUSE_BLOCK_MS),
        ).fetchall():
            used_ids.add(str(r["msg_id"]))
    except Exception:
        pass
    ranked: list[dict] = []
    for r in rows:
        content = str(r["content"] or "").strip()
        if len(_PUNCT_RE.sub("", content)) < MIN_CHARS:
            continue
        if str(r["id"]) in used_ids:
            continue
        age_days = max(0.0, (now_ms - int(r["time"] or 0)) / 86400000.0)
        ranked.append({"msg_id": str(r["id"]), "content": content, "age_days": round(age_days, 1)})
    if not ranked:
        return None
    # 「低预期」不好直接算：取最早的一条（最容易被忘、提起来最有惊喜）
    return ranked[-1]


def build_hint(session_id: str, *, now_ms: int | None = None, enabled: bool | None = None,
               persist: bool = True) -> dict | None:
    """返回 {'msg_id','text','age_days','hint'} 或 None。任何异常返回 None。"""
    try:
        if not session_id:
            return None
        if enabled is None and not _setting_on():
            return None
        if enabled is False:
            return None
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        from .. import db
        conn = db.get_conn()
        _ensure_tables(conn)
        allowed = quota_allow(_recent_rounds(conn, session_id))
        picked = _pick_old_message(conn, session_id, now) if allowed else None
        if picked is None:
            if persist:
                _record_round(conn, session_id, now, 0)
                conn.commit()
            return None
        snippet = picked["content"].strip().replace("\n", " ")[:24]
        age = picked["age_days"]
        hint = (f"（心里想起来：大约{age:.0f}天前对方说过「{snippet}…」；"
                f"如果跟现在的话头接得上，可以自然提一句，接不上就别硬提，不要复述整句。）")
        if persist:
            _record_round(conn, session_id, now, 1)
            conn.execute("INSERT INTO self_ref_log(session_id, msg_id, ts) VALUES(?,?,?)",
                         (session_id, picked["msg_id"], now))
            conn.commit()
        return {"msg_id": picked["msg_id"], "text": snippet, "age_days": age, "hint": hint}
    except Exception:
        return None