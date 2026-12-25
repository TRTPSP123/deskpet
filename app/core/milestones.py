# -*- coding: utf-8 -*-
"""K674 关系里程碑：把“我们一起经过了什么”记成可回看的时间线。

- 只记真实发生过的事（由消息/熟悉度/阶段推导），不编造、不计分、不做好感度数值；
- 幂等：同一里程碑只记一次（INSERT OR IGNORE），重复调用不会刷屏；
- 关系是全局的（跨会话），里程碑按当前角色库记录，不按单个会话重复记；
- 只读消息与关系状态，不修改消息；回填只在确有历史时补记。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from .. import db

_TZ = timezone(timedelta(hours=8))
_TURN_STEPS = (10, 50, 100, 200, 500)

_DDL = """
CREATE TABLE IF NOT EXISTS milestones(
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  day TEXT NOT NULL DEFAULT '',
  at INTEGER NOT NULL DEFAULT 0,
  evidence_json TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_milestones_at ON milestones(at);
CREATE INDEX IF NOT EXISTS idx_milestones_kind ON milestones(kind);
"""

def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is None or isinstance(now_ms, bool):
        return int(time.time() * 1000)
    try:
        return int(now_ms)
    except (TypeError, ValueError):
        return int(time.time() * 1000)


def _day(ts: int) -> str:
    try:
        return datetime.fromtimestamp(int(ts) / 1000.0, _TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _conn(conn=None):
    c = conn if conn is not None else db.get_conn()
    # K677：不用 id(c) 记忆建表状态——连接关闭后 id 会被复用，曾导致新连接跳过建表。
    try:
        exists = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='milestones'"
        ).fetchone()
    except Exception:
        exists = None
    if not exists:
        with db._lock:
            c.executescript(_DDL)
            c.commit()
    return c


def record(conn, session_id: str, mid: str, kind: str, title: str, *,
           detail: str = "", at: int | None = None, evidence: dict | None = None) -> bool:
    """幂等记一条；返回是否新插入。空 id/空 kind/空白 title 拒绝落库。"""
    try:
        mid_s = str(mid or "").strip()
        kind_s = str(kind or "").strip()
        title_s = str(title or "").strip()
        if not mid_s or not kind_s or not title_s:
            return False
        c = _conn(conn)
        ts = _now_ms(at)
        ev = evidence if isinstance(evidence, dict) else {}
        try:
            ev_json = json.dumps(ev, ensure_ascii=False)[:2000]
        except Exception:
            ev_json = "{}"
        with db._lock:
            cur = c.execute(
                "INSERT OR IGNORE INTO milestones(id, session_id, kind, title, detail, day, at, "
                "evidence_json, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (mid_s, str(session_id or ""), kind_s, title_s,
                 str(detail or "")[:300], _day(ts), ts, ev_json, ts),
            )
            c.commit()
            return bool(cur.rowcount)
    except Exception:
        return False


def _user_count(conn) -> int:
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM messages WHERE role='user' AND status='normal'").fetchone()
        return int(row["n"] or 0)
    except Exception:
        return 0


def _nth_user_time(conn, n: int) -> int:
    try:
        row = conn.execute(
            "SELECT time FROM messages WHERE role='user' AND status='normal' ORDER BY seq ASC LIMIT 1 OFFSET ?",
            (max(0, int(n) - 1),),
        ).fetchone()
        return int(row["time"] or 0) if row else 0
    except Exception:
        return 0


def _first_user_time(conn) -> int:
    try:
        row = conn.execute(
            "SELECT MIN(time) AS t FROM messages WHERE role='user' AND status='normal'"
        ).fetchone()
        return int(row["t"] or 0) if row else 0
    except Exception:
        return 0


def _relationship(conn, session_id: str) -> tuple[int, str]:
    lv, name, stg = 0, "", "stranger"
    try:
        from . import familiarity as _fam
        lv, name = _fam._current(session_id)
    except Exception:
        pass
    try:
        from . import stage as _stage
        stg = _stage.current(session_id)
    except Exception:
        pass
    return int(lv or 0), str(name or ""), str(stg or "stranger")


def _record_relationship(conn, session_id: str, at: int) -> None:
    lv, name, stg = _relationship(conn, session_id)
    if lv >= 1:
        record(conn, session_id, f"fam_level_{lv}", "relationship",
               f"熟络到第 {lv + 1}/6 档「{name or '更熟了'}」", at=at,
               evidence={"familiarity_level": lv})
    if stg in ("familiar", "close"):
        label = {"familiar": "从生人变成熟人", "close": "处成了自己人"}.get(stg, stg)
        record(conn, session_id, f"stage_{stg}", "relationship", label, at=at,
               evidence={"stage": stg})


def _record_turns(conn, session_id: str) -> None:
    n = _user_count(conn)
    for step in _TURN_STEPS:
        if n >= step:
            ts = _nth_user_time(conn, step) or _first_user_time(conn)
            record(conn, session_id, f"turns_{step}", "turns",
                   f"聊到第 {step} 句", at=ts, evidence={"user_messages": step})


def observe_round(session_id: str, user_text: str = "", reply_text: str = "",
                  now_ms: int | None = None, conn=None) -> list[dict]:
    """每轮回复后调用：检查首次聊天/道谢/道歉/晚安/喜欢与句数节点，幂等。"""
    try:
        c = _conn(conn)
        sid = str(session_id or "")
        now = _now_ms(now_ms)
        u = str(user_text or "")
        r = str(reply_text or "").strip()
        added: list[dict] = []

        def rec(mid, kind, title, detail="", at=None, evidence=None):
            if record(c, sid, mid, kind, title, detail=detail, at=at or now, evidence=evidence):
                added.append({"id": mid, "kind": kind, "title": title})
                return True
            return False

        # 首次对话（用第一条用户消息的真实时间）
        first_t = _first_user_time(c) or now
        if u.strip() or _user_count(c) > 0:
            rec("first_chat", "first", "第一次搭上话", "从这里开始，这个角色有了跟你的第一句。", at=first_t)

        if "晚安" in u:
            rec("first_goodnight", "first", "第一次互相说晚安", at=now)
        if any(k in u for k in ("谢谢", "感谢", "多谢")):
            if any(k in r for k in ("不客气", "客气啥", "应该的", "举手之劳", "小意思", "不用谢")):
                rec("first_thanks", "first", "第一次被道谢，说了不客气", at=now)
        if any(k in u for k in ("对不起", "抱歉", "我错了")):
            if any(k in r for k in ("没事", "没关系", "不怪你", "别道歉", "算什么")):
                rec("first_apology", "first", "第一次被道歉，我说没事", at=now)
        if any(k in u for k in ("喜欢你", "爱你", "想你了")):
            rec("first_like", "first", "第一次说喜欢我", "这句我记着。", at=now)

        _record_turns(c, sid)
        # 熟悉度/阶段走全局关系库；当外部传入独立临时连接（离线演练）时跳过，避免串库
        try:
            if c is db.get_conn():
                _record_relationship(c, sid, now)
        except Exception:
            pass
        return added
    except Exception:
        return []


def on_memory_used(session_id: str, count: int, now_ms: int | None = None, conn=None) -> bool:
    """当本轮真的用上了记忆，第一次记一条（不记录具体隐私内容）。"""
    try:
        if isinstance(count, bool) or count is None:
            return False
        n = int(count)
        if n <= 0:
            return False
        c = _conn(conn)
        return record(c, session_id, "first_memory_used", "memory",
                      "第一次翻出你以前说过的事",
                      detail="后面还会慢慢记住更多。", at=_now_ms(now_ms),
                      evidence={"count": n})
    except Exception:
        return False


def backfill(conn=None, now_ms: int | None = None) -> dict:
    """按已有消息补齐历史里程碑；幂等，可重复调用。"""
    c = _conn(conn)
    now = _now_ms(now_ms)
    sessions = []
    try:
        sessions = [r["session_id"] for r in c.execute(
            "SELECT session_id, MIN(time) AS t FROM messages WHERE role='user' AND status='normal' "
            "GROUP BY session_id ORDER BY t ASC"
        ).fetchall() if r["session_id"]]
    except Exception:
        pass
    before = 0
    try:
        before = int(c.execute("SELECT COUNT(*) AS n FROM milestones").fetchone()["n"] or 0)
    except Exception:
        pass
    for sid in sessions:
        _record_turns(c, sid)
        # K677：外部独立连接（离线演练/测试）不查全局关系库，避免串库
        try:
            if c is db.get_conn():
                _record_relationship(c, sid, now)
        except Exception:
            pass
        ft = _first_user_time(c) or now
        record(c, sid, "first_chat", "first", "第一次搭上话",
               detail="从这里开始，这个角色有了跟你的第一句。", at=ft)
    try:
        after = int(c.execute("SELECT COUNT(*) AS n FROM milestones").fetchone()["n"] or 0)
    except Exception:
        after = before
    return {"ok": True, "sessions": len(sessions), "added": max(0, after - before), "total": after}


def list_milestones(conn=None, session_id: str = "", limit: int = 50) -> list[dict]:
    """按时间正序返回（时间线读起来更顺；限制条数时取最近的）。"""
    try:
        c = _conn(conn)
        k = 50 if limit is None or isinstance(limit, bool) else max(1, min(200, int(limit)))
    except Exception:
        return []
    try:
        if session_id:
            rows = c.execute(
                "SELECT * FROM (SELECT rowid AS _rid, * FROM milestones WHERE session_id=? "
                "ORDER BY at DESC, created_at DESC, rowid DESC LIMIT ?) "
                "ORDER BY at ASC, created_at ASC, _rid ASC",
                (str(session_id), k),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM (SELECT rowid AS _rid, * FROM milestones "
                "ORDER BY at DESC, created_at DESC, rowid DESC LIMIT ?) "
                "ORDER BY at ASC, created_at ASC, _rid ASC",
                (k,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("_rid", None)
            try:
                d["evidence"] = json.loads(d.pop("evidence_json", "{}") or "{}")
            except Exception:
                d["evidence"] = {}
            out.append(d)
        return out
    except Exception:
        return []