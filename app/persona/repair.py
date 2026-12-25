# -*- coding: utf-8 -*-
"""拟人化·出错修复阶梯（K665，第五/六/八编 R52–R55、R85、R106 落地）。

三类「它对不住用户」的信号，从用户话里确定性识别（0 LLM，可单测）：
  misunderstood   理解失败：「你刚才不是这么说的」「你没听懂」「我说的是…」
  broken_promise  承诺违背：「你答应过我要…」「不是说好…」「你上次说要…」
  failed_exec     执行失败：「你根本没帮我查…」「你忘了」「白说了」

修复阶梯（Esterwood「three strikes」+ 第六轮三级阶梯，按 24h 窗口内同类次数升级）：
  1 级 承认     —— 轻承认 + 重说
  2 级 道歉+承诺 —— 道歉 + 承诺 + 当场补偿（重说/重做）
  3 级 自嘲+改变 —— 自嘲一句 + 表态改法

规则：
- 24h 内同类再次触发才升级；超过 24h 从 1 级重新计。
- 只做「前缀修补」：在原回复前加一句修复语，不改回复内容，不删信息。
- 开关 `chat.repair_ladder`（默认开）。
- 状态存会话库 `repair_state(session_id, kind, strikes, last_ts)`，读不到就按 1 级处理、不抛错。
"""
from __future__ import annotations

import re
import time

WINDOW_MS = 24 * 3600 * 1000
MAX_LEVEL = 3

KIND_LABELS = {
    "misunderstood": "理解失败",
    "broken_promise": "承诺违背",
    "failed_exec": "执行失败",
}

# 顺序即优先级：先认「承诺」，再「执行」，最后「理解」
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("broken_promise", re.compile(
        r"(你(说|答应)(过|了)?(要|会|帮我|我)|不是(说好|答应)|你答应我|你上次说(要|会|我)|说好的)")),
    ("failed_exec", re.compile(
        r"(你没(帮|给|做|查|记|提醒)|怎么没(帮|提醒|动静)|根本没|白说|你忘了|又忘了|没用啊)")),
    ("misunderstood", re.compile(
        r"(你(刚才|刚刚)?(不是|没)(这么|这样)说|你记错|你搞错|你理解错|你没听懂|不是这个意思|我说的是|听岔)")),
]

# 三级阶梯文案：[1级, 2级, 3级]
LADDER: dict[str, list[str]] = {
    "misunderstood": [
        "等下，我刚才说岔了——",
        "对不起，是我没听准，我重说：",
        "我这脑子……又听岔了，行，我改：",
    ],
    "broken_promise": [
        "等等，这事我确实答应过——",
        "对不起，是我没做到，我记着了，现在就补上：",
        "唉，又是我掉链子，行，这次我盯着办：",
    ],
    "failed_exec": [
        "嗯？我再核对一下——",
        "抱歉，刚才没办妥，我重新来：",
        "得，我又搞砸了，这次真办：",
    ],
}


def classify(user_text: str) -> str | None:
    """从用户这句话里判断属于哪类失败；没有信号返回 None。"""
    t = (user_text or "").strip()
    if not t:
        return None
    for kind, pat in _PATTERNS:
        if pat.search(t):
            return kind
    return None


def next_strikes(prev_strikes: int, prev_ts: int, now_ms: int) -> int:
    """24h 窗口内同类累加，超过窗口或没记录从 1 开始（纯函数，可单测）。"""
    try:
        if prev_strikes <= 0 or prev_ts <= 0:
            return 1
        if now_ms - prev_ts > WINDOW_MS:
            return 1
        return min(MAX_LEVEL, int(prev_strikes) + 1)
    except Exception:
        return 1


def level_prefix(kind: str, level: int) -> str:
    lv = max(1, min(MAX_LEVEL, int(level or 1)))
    return LADDER.get(kind, LADDER["misunderstood"])[lv - 1]


def _setting_on() -> bool:
    try:
        from .. import settings_store
        return settings_store.get_bool("chat.repair_ladder", True)
    except Exception:
        return True


def _load_state(conn, session_id: str, kind: str) -> tuple[int, int]:
    try:
        row = conn.execute(
            "SELECT strikes, last_ts FROM repair_state WHERE session_id=? AND kind=?",
            (session_id, kind),
        ).fetchone()
        if row is not None:
            return int(row["strikes"] or 0), int(row["last_ts"] or 0)
    except Exception:
        pass
    return 0, 0


def _save_state(conn, session_id: str, kind: str, strikes: int, ts: int) -> None:
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS repair_state("
            "session_id TEXT, kind TEXT, strikes INTEGER, last_ts INTEGER, PRIMARY KEY(session_id, kind))"
        )
        conn.execute(
            "INSERT INTO repair_state(session_id, kind, strikes, last_ts) VALUES(?,?,?,?) "
            "ON CONFLICT(session_id, kind) DO UPDATE SET strikes=excluded.strikes, last_ts=excluded.last_ts",
            (session_id, kind, int(strikes), int(ts)),
        )
        conn.commit()
    except Exception:
        pass


def apply(session_id: str, user_text: str, reply_text: str, *, now_ms: int | None = None,
          enabled: bool | None = None, persist: bool = True) -> tuple[str, dict | None]:
    """落地入口：返回 (修补后的回复, 修复信息或 None)。任何异常原样返回。"""
    try:
        reply = reply_text or ""
        if not reply.strip():
            return reply_text, None
        if enabled is None and not _setting_on():
            return reply_text, None
        if enabled is False:
            return reply_text, None
        kind = classify(user_text)
        if not kind:
            return reply_text, None
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        prev_strikes, prev_ts = 0, 0
        conn = None
        if persist:
            try:
                from .. import db
                conn = db.get_conn()
                prev_strikes, prev_ts = _load_state(conn, session_id, kind)
            except Exception:
                conn = None
        strikes = next_strikes(prev_strikes, prev_ts, now)
        prefix = level_prefix(kind, strikes)
        if persist and conn is not None:
            _save_state(conn, session_id, kind, strikes, now)
        info = {"kind": kind, "label": KIND_LABELS.get(kind, kind), "level": strikes}
        if prefix in reply:
            info["already"] = True
            return reply, info
        return prefix + reply, info
    except Exception:
        return reply_text, None