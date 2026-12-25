"""K322 桌宠自主探索：手帐 + 每日「自由活动小票」（2026-12-20）。

边界（用户确认的版本）：
- 只读本机已有数据（约定/任务板/回忆/想法/自身状态），不联网、不扫屏、不读用户文件；
- 只看、只记、只想：不自动改文件/代码，不自动派活；
- 想改什么先写进「每日自由活动小票」，由用户选择 接受 / 搁置 / 拒绝；
- 接受后也只把建议交给总管（独立会话 `autonomy::<sid>`，提示词禁止派活/改文件），
  真正动手永远等用户点头；
- 自动探索受开关、监护人暂停、免打扰、时段、每日上限、最短间隔约束；
- 无聊时找总管聊天默认每天最多 1 次，走独立远程会话，不污染主聊天上下文。

所有函数只操作当前配置的桌宠 SQLite；测试用 temp_db 隔离即可。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import threading
import time
import uuid

from .. import db, settings_store
from ..core.safe import log_exc as _log_exc
from . import lead, nicknames as _nick

KIND_LABELS = {
    "recall": "回忆",
    "promise": "约定",
    "todo": "待办",
    "idea": "想法",
    "observe": "观察",
    "lead_chat": "找总管",
    "lead_note": "给总管的小票",
    "explore": "自主探索",
}
TICKET_STATUS_LABELS = {
    "pending": "等你看",
    "accepted": "已收下",
    "rejected": "已拒绝",
    "snoozed": "先搁置",
}
_EXPLORE_KINDS = ("recall", "promise", "todo", "idea", "observe")

_TICK_LOCK = threading.Lock()
_LEAD_GUARD = threading.Lock()
_LEAD_INFLIGHT: set[str] = set()
_BG_LAST = {"db": "", "at": 0}

_DDL = (
    "CREATE TABLE IF NOT EXISTS autonomy_journal ("
    " id TEXT PRIMARY KEY, session_id TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,"
    " title TEXT NOT NULL, body TEXT NOT NULL, source_type TEXT NOT NULL DEFAULT '',"
    " source_id TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '',"
    " origin TEXT NOT NULL DEFAULT 'auto', created_at INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_autonomy_journal_sid_day ON autonomy_journal(session_id, day, created_at)",
    "CREATE TABLE IF NOT EXISTS autonomy_tickets ("
    " id TEXT PRIMARY KEY, session_id TEXT NOT NULL, day TEXT NOT NULL,"
    " looked_at TEXT NOT NULL DEFAULT '[]', evidence TEXT NOT NULL DEFAULT '[]',"
    " wanted_change TEXT NOT NULL DEFAULT '', suggestion TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,"
    " decided_at INTEGER NOT NULL DEFAULT 0, lead_sent_at INTEGER NOT NULL DEFAULT 0,"
    " announced_at INTEGER NOT NULL DEFAULT 0, UNIQUE(session_id, day))",
    "CREATE TABLE IF NOT EXISTS autonomy_lead_chats ("
    " id TEXT PRIMARY KEY, session_id TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'chat',"
    " ticket_id TEXT NOT NULL DEFAULT '', lead TEXT NOT NULL DEFAULT '', lead_nickname TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT 'pending',"
    " prompt TEXT NOT NULL DEFAULT '', reply TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',"
    " created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_autonomy_chats_sid_day ON autonomy_lead_chats(session_id, day, created_at)",
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def day_key(now_ms: int | None = None) -> str:
    ts = float(now_ms if now_ms is not None else _now_ms()) / 1000.0
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _ensure(conn) -> None:
    for stmt in _DDL:
        conn.execute(stmt)
    # K326 迁移：老库的 autonomy_journal 没有 origin（auto/manual），补列后历史条目按 auto 计。
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(autonomy_journal)").fetchall()}
        if "origin" not in cols:
            conn.execute("ALTER TABLE autonomy_journal ADD COLUMN origin TEXT NOT NULL DEFAULT 'auto'")
    except Exception as _exc:  # noqa: BLE001
        _log_exc("autonomy.ensure.migrate_origin", _exc)
    conn.commit()


def _cfg() -> dict:
    try:
        return settings_store.load()
    except Exception:
        return {}


def _flag(cfg: dict, key: str, default: bool) -> bool:
    val = cfg.get(key, default)
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(val)


def feature_enabled() -> bool:
    return _flag(_cfg(), "assistant.autonomy_enabled", True)


def lead_chat_enabled() -> bool:
    return _flag(_cfg(), "assistant.autonomy_lead_chat", True)


def _daily_cap() -> int:
    try:
        return max(1, min(6, int(str(_cfg().get("assistant.autonomy_daily", "2")).strip())))
    except Exception:
        return 2


def _has_table(conn, name: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except Exception:
        return False


def _get(row, key: str, default=None):
    if row is None:
        return default
    try:
        return row[key]
    except Exception:
        return default


def _clip(text: str, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: max(0, n - 1)].rstrip() + "…"


def resolve_session(session_id: str = "") -> str:
    conn = db.get_conn()
    sid = str(session_id or "").strip()
    if sid:
        row = conn.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone()
        if row:
            return sid
    row = conn.execute(
        "SELECT id FROM sessions WHERE status='active' ORDER BY last_active_at DESC LIMIT 1").fetchone()
    if not row:
        row = conn.execute("SELECT id FROM sessions ORDER BY last_active_at DESC LIMIT 1").fetchone()
    return str(row["id"]) if row else ""


def _session_row(conn, sid: str):
    return conn.execute(
        "SELECT id, status, last_active_at FROM sessions WHERE id=?", (sid,)).fetchone()


def world_snapshot(conn, now_ms: int) -> dict:
    """给状态面板/小票/总管对话用的一份可读状态快照（只读）。"""
    out = {
        "expression": "平静", "action": "breathe", "text": "", "mood_label": "平静",
        "energy": 0.78, "valence": 0.05, "arousal": 0.35, "social": 0.45, "rest": 0.35,
        "curiosity": 0.55, "competence": 0.5, "autonomy": 0.5, "micro_goal": None,
    }
    try:
        from ..core import world_state as _ws
        st = _ws.expression_state(conn, at_ms=now_ms) or {}
        for k in ("expression", "action", "text", "mood_label"):
            if st.get(k) is not None:
                out[k] = st.get(k)
        for k in ("energy", "valence", "arousal", "social", "rest", "curiosity", "competence", "autonomy"):
            try:
                out[k] = round(max(0.0, min(1.0, float(st.get(k, out[k])))), 2)
            except Exception:
                pass
        mg = st.get("micro_goal")
        if isinstance(mg, dict) and mg.get("title"):
            out["micro_goal"] = {
                "id": str(mg.get("id") or ""), "title": str(mg.get("title") or ""),
                "action": str(mg.get("action") or ""), "status": str(mg.get("status") or ""),
                "progress": float(mg.get("progress") or 0.0),
            }
    except Exception as _exc:  # noqa: BLE001
        _log_exc("autonomy.world_snapshot", _exc)
    return out


def _gate_state(conn, now_ms: int) -> dict:
    gate = {"paused": False, "focus": False, "fullscreen": False,
            "etiquette": False, "etiquette_reason": "", "grace": False,
            "grace_reason": "", "quiet_spell": False, "quiet_spell_reason": "",
            "quiet": False, "night": False}
    try:
        from ..core import guardian
        gate["paused"] = bool(guardian.is_paused())
    except Exception:
        pass
    try:
        from ..api import features as _features
        gate["focus"] = bool(_features.focus_on())
    except Exception:
        pass
    # K326：与主动消息/在场状态机一致——全屏自动安静（ui.focus_auto 开着且前台全屏）时
    # 不自动翻手帐、不找总管聊；手动点「让它转转」仍可强制翻（tick force=True 不走这里）。
    try:
        from ..safety.foreground import fullscreen_active
        gate["fullscreen"] = bool(_flag(_cfg(), "ui.focus_auto", True) and fullscreen_active())
    except Exception:
        pass
    # K437–K456：场合感礼仪——开会/写东西/全屏让路时，自动翻手帐和找总管都跳过；手动 force 不受影响。
    try:
        from ..core import context_etiquette
        gate["etiquette_reason"] = str(context_etiquette.quiet_reason() or "")
        gate["etiquette"] = bool(gate["etiquette_reason"])
    except Exception:
        pass
    # K457–K476：不记仇的小假期——期间自动翻手帐/闲聊跳过，手动 force 不受影响。
    try:
        from ..core import forgiving_absence
        gate["grace_reason"] = str(forgiving_absence.quiet_reason(now_ms) or "")
        gate["grace"] = bool(gate["grace_reason"])
    except Exception:
        pass
    # K497–K516：安静一会儿——期间自动翻手帐/闲聊跳过，手动 force 不受影响。
    try:
        from ..core import quiet_spell
        gate["quiet_spell_reason"] = str(quiet_spell.quiet_reason(now_ms) or "")
        gate["quiet_spell"] = bool(gate["quiet_spell_reason"])
    except Exception:
        pass
    hour = int(time.localtime(float(now_ms) / 1000.0).tm_hour)
    gate["night"] = hour < 7 or hour >= 23
    gate["quiet"] = bool(gate["paused"] or gate["focus"] or gate["fullscreen"]
                         or gate["etiquette"] or gate["grace"] or gate["quiet_spell"]
                         or gate["night"])
    return gate


def _journal_count_today(conn, sid: str, day: str, origin: str = "") -> int:
    """今日探索手帐条数；origin='auto' 只数自动探索（每日上限用），空串数全部。"""
    try:
        sql = ("SELECT COUNT(*) FROM autonomy_journal WHERE session_id=? AND day=? AND kind IN "
               "('recall','promise','todo','idea','observe')")
        args = [sid, day]
        if origin:
            sql += " AND origin=?"
            args.append(origin)
        return int(conn.execute(sql, tuple(args)).fetchone()[0])
    except Exception:
        return 0


def _last_explore_at(conn, sid: str, origin: str = "") -> int:
    """最近一次探索时间；origin='auto' 只看自动探索（自动冷却不受手动触发影响）。"""
    sql = ("SELECT MAX(created_at) AS t FROM autonomy_journal WHERE session_id=? AND kind IN "
           "('recall','promise','todo','idea','observe')")
    args = [sid]
    if origin:
        sql += " AND origin=?"
        args.append(origin)
    row = conn.execute(sql, tuple(args)).fetchone()
    return int(_get(row, "t", 0) or 0)


def _already_seen(conn, sid: str, source_type: str, source_id: str) -> bool:
    if not source_id:
        return False
    row = conn.execute(
        "SELECT 1 FROM autonomy_journal WHERE session_id=? AND source_type=? AND source_id=? LIMIT 1",
        (sid, source_type, source_id)).fetchone()
    return bool(row)


def _task_status_seen(conn, sid: str, task_id: str, evidence: str) -> bool:
    """K327：任务按「任务 id + 状态」去重——同一任务换了状态（如在进行→完成）可以再记一次。"""
    try:
        row = conn.execute(
            "SELECT 1 FROM autonomy_journal WHERE session_id=? AND source_type='task' "
            "AND source_id=? AND evidence=? LIMIT 1",
            (sid, task_id, _clip(evidence, 240))).fetchone()
        return bool(row)
    except Exception:
        return False


def _insert_journal(conn, sid: str, day: str, kind: str, title: str, body: str,
                    source_type: str = "", source_id: str = "", evidence: str = "",
                    now_ms: int | None = None, origin: str = "auto") -> dict:
    now = int(now_ms if now_ms is not None else _now_ms())
    jid = uuid.uuid4().hex[:16]
    origin = "manual" if str(origin or "").lower() == "manual" else "auto"
    conn.execute(
        "INSERT INTO autonomy_journal(id, session_id, day, kind, title, body, source_type, source_id, "
        "evidence, origin, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (jid, sid, day, kind, _clip(title, 80), str(body or "")[:600], source_type, source_id,
         _clip(evidence, 240), origin, now))
    conn.commit()
    return {"id": jid, "session_id": sid, "day": day, "kind": kind,
            "kind_label": KIND_LABELS.get(kind, kind), "title": _clip(title, 80),
            "body": str(body or "")[:600], "source_type": source_type, "source_id": source_id,
            "evidence": _clip(evidence, 240), "origin": origin, "created_at": now}


def _fmt_due(ms) -> str:
    try:
        t = int(ms or 0)
        if not t:
            return ""
        return time.strftime("%m月%d日 %H:%M", time.localtime(t / 1000.0))
    except Exception:
        return ""


def _candidate(conn, sid: str, now_ms: int) -> tuple[dict | None, str]:
    """挑一条今天最值得记的素材（确定性顺序：约定 → 待办 → 回忆 → 想法）。"""
    # 1) 还没闭环的约定
    if _has_table(conn, "commitments"):
        try:
            rows = conn.execute(
                "SELECT id, text, due_at, status FROM commitments WHERE session_id=? AND status='open' "
                "ORDER BY COALESCE(due_at, created_at) ASC LIMIT 12", (sid,)).fetchall()
            for r in rows:
                cid = str(_get(r, "id", ""))
                if _already_seen(conn, sid, "commitment", cid):
                    continue
                text = str(_get(r, "text", "") or "").strip()
                if not text:
                    continue
                due = _fmt_due(_get(r, "due_at", 0))
                body = f"翻到一条还没闭环的约定：「{text}」。"
                if due:
                    body += f"时间记在 {due}。"
                body += "这是你说过的，我记着，不催。"
                return {
                    "kind": "promise", "title": f"约定：{_clip(text, 26)}", "body": body,
                    "source_type": "commitment", "source_id": cid, "evidence": f"约定 {cid[:8]}",
                }, ""
        except Exception as _exc:  # noqa: BLE001
            _log_exc("autonomy.candidate.commitments", _exc)

    # 2) 任务板上的待办（只读 Hub tasks：待审批/失败优先，其后进行中/完成）
    try:
        from . import hub_bridge
        bubbles = hub_bridge.recent_task_bubbles(16) or []
    except Exception:
        bubbles = []
    priority = {"waiting_approval": 0, "failed": 1, "running": 2, "queued": 2, "done": 3, "cancelled": 4}
    bubbles = sorted(bubbles, key=lambda b: (priority.get(b.get("status"), 5), -int(b.get("updated_at") or 0)))
    for b in bubbles:
        tid = str(b.get("task_id") or "")
        if not tid:
            continue
        updated = int(b.get("updated_at") or 0)
        if updated and now_ms - updated > 30 * 24 * 3600 * 1000:
            continue
        st = str(b.get("status") or "")
        status_label = str(b.get("status_label") or st)
        evidence = f"任务 {tid} · {status_label}"
        if _task_status_seen(conn, sid, tid, evidence):
            continue
        nick = str(b.get("nickname") or _nick.nickname(str(b.get("platform") or "")))
        plat = str(b.get("platform_label") or "")
        title = str(b.get("title") or f"任务 {tid}")
        if st == "waiting_approval":
            body = f"任务板上，{plat} 的《{title}》停在「待审批」，在等你点允许或拒绝。我不会替你点。"
            ntitle = f"待确认：{nick}《{_clip(title, 20)}》"
        elif st == "failed":
            err = str(b.get("error") or "").strip()
            body = f"任务板上，{plat} 的《{title}》这次没做成" + (f"（{_clip(err, 80)}）" if err else "") + "。要不要复盘由你决定。"
            ntitle = f"没做成：{nick}《{_clip(title, 20)}》"
        elif st in ("running", "queued"):
            sec = max(0, int(b.get("elapsed_ms") or 0) // 1000)
            body = f"任务板上，{plat} 的《{title}》还在进行中，已经过了约 {max(1, sec // 60)} 分钟。我去看了一眼，没动它。"
            ntitle = f"在做：{nick}《{_clip(title, 20)}》"
        elif st == "done":
            body = f"任务板上，{plat} 的《{title}》已经完成。结果在文件卡片里，我没动它。"
            ntitle = f"做完了：{nick}《{_clip(title, 20)}》"
        else:
            body = f"任务板上，{plat} 的《{title}》现在是「{status_label or st}」。"
            ntitle = f"任务：{nick}《{_clip(title, 20)}》"
        return {
            "kind": "todo", "title": ntitle, "body": body,
            "source_type": "task", "source_id": tid, "evidence": evidence,
        }, ""

    # 3) 最近回忆
    if _has_table(conn, "episodes"):
        try:
            rows = conn.execute(
                "SELECT id, session_id, when_time, what, result, unfinished, tag FROM episodes "
                "WHERE (session_id=? OR session_id='self') AND status='active' AND TRIM(IFNULL(what,''))!='' "
                "ORDER BY COALESCE(created_at, when_time, 0) DESC LIMIT 24", (sid,)).fetchall()
            for r in rows:
                eid = str(_get(r, "id", ""))
                if _already_seen(conn, sid, "episode", eid):
                    continue
                what = str(_get(r, "what", "") or "").strip()
                if not what:
                    continue
                tag = str(_get(r, "tag", "") or "").strip()
                when = _fmt_due(_get(r, "when_time", 0))
                body = f"翻到一条旧事：{what}。"
                if when:
                    body += f"（记在 {when}"
                    body += f"，{tag}" if tag else ""
                    body += "）"
                if int(_get(r, "unfinished", 0) or 0):
                    body += "这件事当时还没完，我先在心里挂着。"
                elif str(_get(r, "result", "") or "").strip():
                    body += "后来" + _clip(str(_get(r, "result", "")), 60) + "。"
                return {
                    "kind": "recall", "title": f"想起：{_clip(what, 26)}", "body": body,
                    "source_type": "episode", "source_id": eid, "evidence": f"旧事 {eid[:8]}" + (f" · {tag}" if tag else ""),
                }, ""
        except Exception as _exc:  # noqa: BLE001
            _log_exc("autonomy.candidate.episodes", _exc)

    # 4) 最近还没对外说过的想法
    if _has_table(conn, "thoughts"):
        try:
            from ..memory import thoughts as _th
            rows = conn.execute(
                "SELECT * FROM thoughts WHERE session_id=? ORDER BY created_at DESC LIMIT 12", (sid,)).fetchall()
            for r in rows:
                tid = str(_get(r, "id", ""))
                if not tid or _already_seen(conn, sid, "thought", tid):
                    continue
                line = ""
                try:
                    line = _th.line_for(dict(r))
                except Exception:
                    line = ""
                if not line:
                    continue
                return {
                    "kind": "idea", "title": f"一个想法：{_clip(line, 24)}", "body": f"手帐里还躺着个想法：{line}。",
                    "source_type": "thought", "source_id": tid, "evidence": f"想法 {tid}"[:60],
                }, ""
        except Exception as _exc:  # noqa: BLE001
            _log_exc("autonomy.candidate.thoughts", _exc)

    return None, "no_material"


def _observe_inner(conn, sid: str, day: str, now_ms: int, origin: str = "auto") -> dict:
    cand, why = _candidate(conn, sid, now_ms)
    if cand:
        entry = _insert_journal(conn, sid, day, cand["kind"], cand["title"], cand["body"],
                                cand["source_type"], cand["source_id"], cand["evidence"], now_ms,
                                origin=origin)
        return {"ok": True, "created": entry, "skipped": ""}
    # 5) 实在没素材：每天记一条自身状态观察（不编造用户的事）
    source_id = f"self:{day}"
    if not _already_seen(conn, sid, "self", source_id):
        world = world_snapshot(conn, now_ms)
        goal = world.get("micro_goal") or {}
        body = f"我现在是「{world.get('expression')}」的样子，今天给自己挑的小事"
        if goal.get("title"):
            body += f"是「{goal.get('title')}」（进度 {int(round(float(goal.get('progress') or 0) * 100))}%）。"
        else:
            body += "还没定。"
        if world.get("text"):
            body += f"心里想的是：{world.get('text')}"
        entry = _insert_journal(
            conn, sid, day, "observe", "自己待了一会儿", body,
            "self", source_id, f"状态 {world.get('expression')} · {world.get('action')}", now_ms,
            origin=origin)
        return {"ok": True, "created": entry, "skipped": ""}
    # K329：没新素材且今天的自身状态观察也记过了，提示「都记过了」而不是误报「先记一笔状态」。
    return {"ok": True, "created": None, "skipped": "already_seen"}


def _ticket_row_to_dict(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    for k in ("looked_at", "evidence"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except Exception:
            d[k] = []
    d["status_label"] = TICKET_STATUS_LABELS.get(str(d.get("status") or ""), str(d.get("status") or ""))
    return d


def _ticket_for_day(conn, sid: str, day: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM autonomy_tickets WHERE session_id=? AND day=?", (sid, day)).fetchone()
    return _ticket_row_to_dict(row)


def _compose_ticket(entries: list[dict], world: dict) -> tuple[list[str], list[dict], str, str]:
    """把小票写成「翻了什么 + 想改什么 + 建议你怎么处置」；只基于真实条目。"""
    # K327：小票锚定「探索」条目（回忆/约定/待办/想法/观察），总管回话（lead_chat/lead_note）
    # 不能顶掉主条目——否则小票会退化成一句泛泛的「想记一笔自己的状态」。
    explore = [e for e in entries if str(e.get("kind") or "") in _EXPLORE_KINDS]
    entries = (explore or entries)[:4]
    looked = [str(e.get("title") or "") for e in entries]
    evidence = [{"kind": e.get("kind"), "kind_label": e.get("kind_label"),
                 "source": e.get("source_id"), "text": e.get("evidence") or e.get("title")}
                for e in entries]
    primary = entries[0] if entries else {}
    kind = str(primary.get("kind") or "observe")
    body = str(primary.get("body") or "")
    lead_name = _nick.lead_nickname(lead.lead_name())
    if kind == "todo":
        if "待审批" in body:
            wanted = "想提醒主人看一眼任务板上等你确认的那件事"
            suggestion = "去上面的审批卡点「允许执行」或「拒绝」；不用让我自己动，也不用总管替你点。"
        elif "没做成" in body:
            wanted = "想知道那件没做成的任务要不要复盘"
            suggestion = f"你自己判断要不要让 {lead_name} 复盘失败原因；要的话在聊天里说一声，我先不动。"
        elif "进行中" in body:
            wanted = "想记着任务板上还在跑的那件事，等结果出来"
            suggestion = "先不用做操作；等它跑完看文件卡片，如果卡太久再问总管。"
        elif "已经完成" in body:
            wanted = "想记住任务板上那件已经做完的事"
            suggestion = "有空看一眼结果或产物就行，不用马上做什么。"
        else:
            # K328：已搁置/取消/未知状态不再误写成「已经做完」。
            wanted = "想记着任务板上那件还没收尾的事"
            suggestion = "先不用做什么；要不要重新安排或放下，你自己决定。"
    elif kind == "promise":
        wanted = "想把这条约定记牢，到点别漏提醒"
        suggestion = "先什么都不用做；如果到点没收到提醒，再检查提醒开关或免打扰是不是开着。"
    elif kind == "recall":
        wanted = "想把这条旧事接着放在心里，别彻底忘了"
        suggestion = "不用马上处理；等哪天聊到相关话题，自然提一句就好。"
    elif kind == "idea":
        wanted = "想把刚才这个想法接着记在手帐里"
        suggestion = "先只收下想法、不用行动；真要做，再让总管拆成一个最小可验收的步骤。"
    else:
        term = str(world.get("expression") or "平静")
        wanted = f"想记一笔自己的状态（现在是「{term}」），今天自己待着也还行"
        suggestion = "不用回复，也不用安排任务；收下或忽略都可以。"
    return looked, evidence, wanted, suggestion


def ensure_ticket(session_id: str, now_ms: int | None = None, force: bool = False) -> dict | None:
    """按当天手帐生成/刷新「每日自由活动小票」。已经决定过的不再覆盖。"""
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    if not sid:
        return None
    now = int(now_ms if now_ms is not None else _now_ms())
    day = day_key(now)
    existing = _ticket_for_day(conn, sid, day)
    if existing and not force:
        return existing
    if existing and existing.get("status") in ("accepted", "rejected"):
        return existing
    # K328：直接查探索类手帐（最多 4 条），总管回话再多也挤不掉「它翻了什么」；
    # 只有当天一条探索手帐都没有时才回退到混合记录（兼容旧库/手工数据）。
    rows = conn.execute(
        "SELECT * FROM autonomy_journal WHERE session_id=? AND day=? AND kind IN "
        "('recall','promise','todo','idea','observe') ORDER BY created_at DESC LIMIT 4",
        (sid, day)).fetchall()
    if not rows:
        rows = conn.execute(
            "SELECT * FROM autonomy_journal WHERE session_id=? AND day=? AND kind IN "
            "('recall','promise','todo','idea','observe','lead_chat','lead_note') "
            "ORDER BY created_at DESC LIMIT 8", (sid, day)).fetchall()
    if not rows:
        return existing
    entries = [{"id": r["id"], "kind": r["kind"], "kind_label": KIND_LABELS.get(r["kind"], r["kind"]),
                "title": r["title"], "body": r["body"], "source_id": r["source_id"],
                "evidence": r["evidence"], "created_at": r["created_at"]} for r in rows]
    world = world_snapshot(conn, now)
    looked_at, evidence, wanted, suggestion = _compose_ticket(entries, world)
    if existing and existing.get("status") == "snoozed":
        # 用户搁置后，同一天又翻了新东西：保留搁置状态，只更新内容。
        tid = existing["id"]
        conn.execute(
            "UPDATE autonomy_tickets SET looked_at=?, evidence=?, wanted_change=?, suggestion=?, "
            "updated_at=? WHERE id=?",
            (json.dumps(looked_at, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False),
             wanted, suggestion, now, tid))
        conn.commit()
        return _ticket_for_day(conn, sid, day)
    digest = hashlib.sha1(f"{sid}|{day}".encode("utf-8")).hexdigest()[:12]
    tid = existing["id"] if existing else f"tkt_{digest}"
    if existing:
        conn.execute(
            "UPDATE autonomy_tickets SET looked_at=?, evidence=?, wanted_change=?, suggestion=?, "
            "updated_at=? WHERE id=?",
            (json.dumps(looked_at, ensure_ascii=False), json.dumps(evidence, ensure_ascii=False),
             wanted, suggestion, now, tid))
    else:
        conn.execute(
            "INSERT INTO autonomy_tickets(id, session_id, day, looked_at, evidence, wanted_change, "
            "suggestion, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (tid, sid, day, json.dumps(looked_at, ensure_ascii=False),
             json.dumps(evidence, ensure_ascii=False), wanted, suggestion, "pending", now, now))
    conn.commit()
    return _ticket_for_day(conn, sid, day)


def ticket_pending_today(session_id: str, now_ms: int | None = None) -> bool:
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    if not sid:
        return False
    t = _ticket_for_day(conn, sid, day_key(now_ms))
    return bool(t and t.get("status") == "pending" and not int(t.get("announced_at") or 0))


def ticket_line(session_id: str, now_ms: int | None = None) -> str:
    """主动消息里的一句小票通知（≤80 字，不提问、不施压）。"""
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    if not sid:
        return ""
    t = _ticket_for_day(conn, sid, day_key(now_ms))
    if not t or t.get("status") != "pending" or int(t.get("announced_at") or 0):
        return ""
    wanted = _clip(t.get("wanted_change") or "自己转了一圈", 34).rstrip("。")
    text = f"我今天自己翻了翻手帐，写了张小票：{wanted}。想看就点顶栏「小桌状态」。"
    if len(text) > 80:
        text = text[:79] + "。"
    return text


def mark_ticket_announced(session_id: str, now_ms: int | None = None) -> None:
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    if not sid:
        return
    now = int(now_ms if now_ms is not None else _now_ms())
    conn.execute(
        "UPDATE autonomy_tickets SET announced_at=? WHERE session_id=? AND day=? AND status='pending'",
        (now, sid, day_key(now)))
    conn.commit()


def tick(session_id: str = "", now_ms: int | None = None, force: bool = False,
         allow_lead: bool = True) -> dict:
    """自主探索一步：观察→写手帐→刷新当天小票→（可选）无聊时找总管聊两句。"""
    with _TICK_LOCK:
        conn = db.get_conn()
        _ensure(conn)
        sid = resolve_session(session_id)
        now = int(now_ms if now_ms is not None else _now_ms())
        day = day_key(now)
        if not sid:
            return {"ok": False, "skipped": "no_session", "created": None, "ticket": None}
        cfg = _cfg()
        if not _flag(cfg, "assistant.autonomy_enabled", True):
            return {"ok": True, "skipped": "disabled", "created": None, "ticket": _ticket_for_day(conn, sid, day)}
        skip_reason = ""
        if not force:
            gate = _gate_state(conn, now)
            if gate["paused"]:
                return {"ok": True, "skipped": "guardian_paused", "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate["focus"]:
                return {"ok": True, "skipped": "focus_on", "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate["fullscreen"]:
                return {"ok": True, "skipped": "fullscreen", "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate.get("etiquette"):
                return {"ok": True, "skipped": gate.get("etiquette_reason") or "etiquette",
                        "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate.get("grace"):
                return {"ok": True, "skipped": gate.get("grace_reason") or "grace_away",
                        "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate.get("quiet_spell"):
                return {"ok": True, "skipped": gate.get("quiet_spell_reason") or "quiet_spell",
                        "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if gate["night"]:
                return {"ok": True, "skipped": "night", "created": None, "ticket": _ticket_for_day(conn, sid, day)}
            if _journal_count_today(conn, sid, day, origin="auto") >= _daily_cap():
                # K329：探索到每日上限只停「翻手帐」，不挡住后台补问已收下的小票。
                skip_reason = "daily_cap"
            else:
                # K327：自动冷却只看自动探索；手动「让它转转」不重置自动探索的 20 分钟间隔。
                last = _last_explore_at(conn, sid, origin="auto")
                gap_ms = 20 * 60 * 1000
                if last and now - last < gap_ms:
                    # K329：冷却中同样只跳过观察，仍允许自动找总管（闲聊/补问有自己的闸门与每日上限）。
                    skip_reason = "cooldown"
        if skip_reason:
            observed = {"ok": True, "created": None, "skipped": skip_reason}
        else:
            # 手动「让它转转」记 manual，不占自动探索的每日名额（K326）。
            observed = _observe_inner(conn, sid, day, now, origin="manual" if force else "auto")
        from . import self_explore
        explore_res = {"ok": True, "skipped": "disabled", "run": None}
        if not skip_reason or skip_reason in ("cooldown", "daily_cap"):
            try:
                explore_res = self_explore.explore(sid, manual=bool(force), now_ms=now)
            except Exception as _exc:  # noqa: BLE001
                _log_exc("autonomy.tick.explore", _exc)
                explore_res = {"ok": False, "error": "exception", "run": None}
        created = observed.get("created")
        if not created and explore_res.get("run"):
            created = explore_res["run"]
        ticket = ensure_ticket(sid, now, force=bool(created)) if created else _ticket_for_day(conn, sid, day)
        chat = None
        if allow_lead:
            try:
                chat = chat_with_lead(sid, manual=False, blocking=False, now_ms=now)
            except Exception as _exc:  # noqa: BLE001
                _log_exc("autonomy.tick.chat", _exc)
                chat = {"ok": False, "error": "exception"}
        return {"ok": True, "skipped": skip_reason or ("" if created else (observed.get("skipped") or "no_new")),
                "created": created, "explore": explore_res, "ticket": ticket, "chat": chat}


def _chat_row_to_dict(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    return {
        "id": d.get("id"), "session_id": d.get("session_id"), "day": d.get("day"),
        "kind": d.get("kind"), "ticket_id": d.get("ticket_id") or "",
        "kind_label": ("小票请教" if d.get("kind") == "note" else "随便聊聊"),
        "lead": d.get("lead"), "lead_nickname": d.get("lead_nickname"),
        "status": d.get("status"), "reply": d.get("reply") or "",
        "error": d.get("error") or "", "created_at": d.get("created_at") or 0,
        "updated_at": d.get("updated_at") or 0,
    }


def _latest_chat(conn, sid: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM autonomy_lead_chats WHERE session_id=? ORDER BY created_at DESC LIMIT 1", (sid,)).fetchone()
    return _chat_row_to_dict(row)


def _recover_orphan_pending(conn, sid: str, now_ms: int) -> int:
    """K327：本进程没有在跑的总管对话、却仍标 pending 的记录（进程退出/崩溃遗留）。

    标记为 failed/interrupted，面板不再一直显示「它正在想…」，也允许马上重新提问。
    """
    # K328：检查 _LEAD_INFLIGHT 与标记遗留 pending 放在同一把锁里，避免刚开的新对话
    # 在「检查完→执行 UPDATE」的窗口里被误标成 interrupted。
    try:
        with _LEAD_GUARD:
            if sid in _LEAD_INFLIGHT:
                return 0
            cur = conn.execute(
                "UPDATE autonomy_lead_chats SET status='failed', error='interrupted', updated_at=? "
                "WHERE session_id=? AND status='pending'", (int(now_ms), sid))
            conn.commit()
            return int(cur.rowcount or 0)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return 0


def _chat_count_today(conn, sid: str, day: str, kind: str) -> int:
    # K327：进程重启遗留的 interrupted 不算用掉今天的聊天/请教名额。
    return int(conn.execute(
        "SELECT COUNT(*) FROM autonomy_lead_chats WHERE session_id=? AND day=? AND kind=? "
        "AND NOT (status='failed' AND error='interrupted')",
        (sid, day, kind)).fetchone()[0])


def _journal_for_chat(conn, sid: str, day: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM autonomy_journal WHERE session_id=? AND day=? AND kind IN "
        "('recall','promise','todo','idea','observe') ORDER BY created_at DESC LIMIT 3",
        (sid, day)).fetchall()
    return [dict(r) for r in rows]


def _build_lead_prompt(conn, sid: str, day: str, kind: str, ticket: dict | None, now: int) -> str:
    world = world_snapshot(conn, now)
    goal = (world.get("micro_goal") or {}).get("title") or ""
    if kind == "note" and ticket:
        ev_lines = []
        for e in (ticket.get("evidence") or [])[:4]:
            if isinstance(e, dict):
                ev_lines.append(f"- {e.get('kind_label') or e.get('kind') or ''}：{e.get('text') or ''}")
        ev_txt = "\n".join(ev_lines) or "- （无）"
        return (
            "我在翻今天的小票，这张是主人收下的：\n"
            f"我想改的：{ticket.get('wanted_change') or ''}\n"
            f"我的想法：{ticket.get('suggestion') or ''}\n"
            f"依据：\n{ev_txt}\n"
            "请只给我一个最小、可逆、可验收的第一步建议，并提醒我先写小票等主人点头；"
            "不要派活、不要改文件、不要执行命令。"
        )
    entries = _journal_for_chat(conn, sid, day)
    lines = [f"- [{e.get('kind')}] {e.get('title')}：{_clip(e.get('body') or '', 80)}" for e in entries]
    hand = "\n".join(lines) if lines else "- 今天手帐还是空的"
    goal_line = f"今天给自己挑的小事是「{goal}」。" if goal else ""
    return (
        "主人现在没在电脑前，我在翻自己的手帐：\n"
        f"{hand}\n"
        f"我现在是「{world.get('expression')}」的样子，{goal_line}"
        "有点闲，想跟你聊两句：你觉得我可以先记下或先弄明白哪件小事？"
        "只回一句；不要派活、不要改文件、不要执行命令。"
    )


def _lead_ready() -> tuple[str, str, str]:
    """返回 (lead, nickname, 错误码)。不在这里做耗时的 check_available（generate_reply 会做）。"""
    if not lead.is_enabled():
        return "", "", "assistant_disabled"
    name = lead.lead_name()
    if name not in ("workbuddy", "doubao"):
        return name, _nick.lead_nickname(name), "lead_unsupported"
    return name, _nick.lead_nickname(name), ""


def _next_untried_accepted_ticket(conn, sid: str):
    """K329：挑一张还没请教过、且没有失败/进行中记录的已收下小票。

    旧票如果已经失败过（非程序中断），自动路径应跳过它，改问更新的票；否则一张
    timeout 旧票会永远占住 lead_sent_at=0 的位置，把后面的票和普通闲聊全堵住。
    """
    return conn.execute(
        "SELECT t.* FROM autonomy_tickets t WHERE t.session_id=? AND t.status='accepted' "
        "AND t.lead_sent_at=0 AND NOT EXISTS ("
        " SELECT 1 FROM autonomy_lead_chats c WHERE c.session_id=t.session_id "
        " AND c.ticket_id=t.id AND c.kind='note' "
        " AND NOT (c.status='failed' AND c.error='interrupted')) "
        "ORDER BY t.updated_at ASC, t.created_at ASC LIMIT 1", (sid,)).fetchone()


def chat_with_lead(session_id: str = "", manual: bool = False, blocking: bool = False,
                   now_ms: int | None = None, kind: str = "", ticket_id: str = "") -> dict:
    """让小桌拿手帐里的小事找总管聊两句 / 把收下的小票交给总管出主意。

    永远走独立远程会话（lane="autonomy"）；总管只聊天给建议，不派活、不改文件。
    """
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    now = int(now_ms if now_ms is not None else _now_ms())
    day = day_key(now)
    kind = str(kind or "").strip().lower()
    ticket_id = str(ticket_id or "").strip()
    if ticket_id and not kind:
        kind = "note"
    if not sid:
        return {"ok": False, "error": "no_session"}
    # K327：先清理上次进程遗留的 pending，避免自动小票请教被 _has_chat_for_ticket 误判“已试过”。
    _recover_orphan_pending(conn, sid, now)
    cfg = _cfg()
    if not _flag(cfg, "assistant.autonomy_enabled", True):
        return {"ok": False, "error": "disabled"}
    lead_name, lead_nick, err = _lead_ready()
    if err:
        return {"ok": False, "error": err}
    ticket = None
    if not kind:
        # K330：用户手动点「问问小布」永远是普通闲聊，不被已收下未请教的小票劫持；
        # 只有自动路径（空闲补问）才自动挑一张已收下的小票去请教。
        if manual:
            kind = "chat"
        else:
            trow = _next_untried_accepted_ticket(conn, sid)
            if trow:
                ticket = _ticket_row_to_dict(trow)
                kind = "note"
            else:
                kind = "chat"
    elif kind == "note":
        if ticket_id:
            # K328：面板「再问一次」按 ticket_id 精确重试；只允许已收下的票，不替待确认/已拒绝的票越权请教。
            trow = conn.execute("SELECT * FROM autonomy_tickets WHERE id=? AND session_id=?",
                                (ticket_id, sid)).fetchone()
            ticket = _ticket_row_to_dict(trow)
            if not ticket:
                return {"ok": False, "error": "ticket_not_found"}
            if str(ticket.get("status") or "") != "accepted":
                return {"ok": False, "error": "ticket_not_accepted"}
        else:
            trow = _next_untried_accepted_ticket(conn, sid)
            ticket = _ticket_row_to_dict(trow)
            if not ticket:
                kind = "chat"
    else:
        kind = "chat"

    if not manual:
        if kind == "chat" and not _flag(cfg, "assistant.autonomy_lead_chat", True):
            return {"ok": True, "skipped": "lead_chat_disabled"}
        gate = _gate_state(conn, now)
        if gate["paused"]:
            return {"ok": True, "skipped": "guardian_paused"}
        if gate["focus"]:
            return {"ok": True, "skipped": "focus_on"}
        if gate["fullscreen"]:
            return {"ok": True, "skipped": "fullscreen"}
        if gate.get("etiquette"):
            return {"ok": True, "skipped": gate.get("etiquette_reason") or "etiquette"}
        if gate.get("grace"):
            return {"ok": True, "skipped": gate.get("grace_reason") or "grace_away"}
        if gate.get("quiet_spell"):
            return {"ok": True, "skipped": gate.get("quiet_spell_reason") or "quiet_spell"}
        hour = int(time.localtime(float(now) / 1000.0).tm_hour)
        if hour < 8 or hour >= 22:
            return {"ok": True, "skipped": "quiet_hours"}
        srow = _session_row(conn, sid)
        last_active = int(_get(srow, "last_active_at", 0) or 0)
        if last_active and now - last_active < 15 * 60 * 1000:
            return {"ok": True, "skipped": "user_active"}
        if kind == "chat":
            if _chat_count_today(conn, sid, day, "chat") >= 1:
                return {"ok": True, "skipped": "chat_daily_cap"}
            if not _journal_for_chat(conn, sid, day):
                return {"ok": True, "skipped": "no_material"}
        else:
            if _chat_count_today(conn, sid, day, "note") >= 3:
                return {"ok": True, "skipped": "note_daily_cap"}
            if ticket and _has_chat_for_ticket(conn, sid, ticket["id"]):
                return {"ok": True, "skipped": "ticket_already_tried"}

    # 同一会话只允许一个在跑的总管对话；K327：本进程没有在跑的 job 却仍 pending
    # 的记录（上次进程退出/崩溃遗留）直接标成 interrupted，不再把用户卡住 15 分钟。
    with _LEAD_GUARD:
        if sid in _LEAD_INFLIGHT:
            return {"ok": True, "skipped": "busy", "pending": True}
        last_pending = conn.execute(
            "SELECT id, created_at FROM autonomy_lead_chats WHERE session_id=? AND status='pending' "
            "ORDER BY created_at DESC LIMIT 1", (sid,)).fetchone()
        if last_pending:
            conn.execute(
                "UPDATE autonomy_lead_chats SET status='failed', error='interrupted', updated_at=? "
                "WHERE id=? AND status='pending'", (now, last_pending["id"]))
            conn.commit()
        # K330：同一张票已有成功/进行中的请教时，手动重试也不再重复调用总管；
        # 若票上的 lead_sent_at 因旧数据缺失为 0，顺手用成功记录的时间自愈。
        if kind == "note" and ticket:
            live_note = conn.execute(
                "SELECT status, updated_at FROM autonomy_lead_chats WHERE session_id=? AND ticket_id=? "
                "AND kind='note' AND status IN ('ok', 'pending') ORDER BY created_at DESC, id DESC LIMIT 1",
                (sid, ticket["id"])).fetchone()
            if live_note:
                if live_note["status"] == "ok" and not int(ticket.get("lead_sent_at") or 0):
                    sent_at = int(live_note["updated_at"] or now)
                    conn.execute(
                        "UPDATE autonomy_tickets SET lead_sent_at=?, updated_at=? WHERE id=? AND lead_sent_at=0",
                        (sent_at, now, ticket["id"]))
                    conn.commit()
                return {"ok": True, "skipped": "ticket_already_tried", "kind": "note"}
        _LEAD_INFLIGHT.add(sid)

    prompt = _build_lead_prompt(conn, sid, day, kind, ticket, now)
    chat_id = uuid.uuid4().hex[:16]
    ticket_for_job = ticket["id"] if (kind == "note" and ticket) else ""
    try:
        conn.execute(
            "INSERT INTO autonomy_lead_chats(id, session_id, day, kind, ticket_id, lead, lead_nickname, "
            "status, prompt, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (chat_id, sid, day, kind, ticket_for_job, lead_name, lead_nick, "pending", prompt[:2000], now, now))
        conn.commit()
    except Exception:
        with _LEAD_GUARD:
            _LEAD_INFLIGHT.discard(sid)
        raise

    def _job() -> None:
        _run_lead_job(chat_id, sid, prompt, kind, ticket_for_job, lead_name, lead_nick)

    if blocking:
        _job()
        row = conn.execute("SELECT * FROM autonomy_lead_chats WHERE id=?", (chat_id,)).fetchone()
        return {"ok": True, "chat": _chat_row_to_dict(row), "blocking": True, "kind": kind}
    t = threading.Thread(target=_job, name=f"autonomy-lead-{chat_id}", daemon=True)
    t.start()
    return {"ok": True, "queued": True, "chat_id": chat_id, "kind": kind}


def _has_chat_for_ticket(conn, sid: str, ticket_id: str) -> bool:
    """同一张票自动重试只试一次（避免总管不可用时每 10 分钟空转）。

    K327：因程序退出/重启被标成 interrupted 的记录不算“试过”，恢复后允许自动补问一次。
    """
    try:
        row = conn.execute(
            "SELECT 1 FROM autonomy_lead_chats WHERE session_id=? AND ticket_id=? "
            "AND NOT (status='failed' AND error='interrupted') LIMIT 1",
            (sid, str(ticket_id or ""))).fetchone()
        return bool(row)
    except Exception:
        return False


def _run_lead_job(chat_id: str, sid: str, prompt: str, kind: str, ticket_id: str,
                  lead_name: str, lead_nick: str) -> None:
    conn = db.get_conn()
    try:
        # 给自动去重一个稳定标记（不改发给总管的正文）
        res = lead.generate_reply(sid, prompt, lane="autonomy", internal=True)
        ok = bool(res and (res.get("ok") if "ok" in res else res.get("reply")))
        reply = str((res or {}).get("reply") or "").strip()
        if ok and reply:
            now2 = _now_ms()
            conn.execute(
                "UPDATE autonomy_lead_chats SET status='ok', reply=?, error='', updated_at=? WHERE id=?",
                (reply[:1500], now2, chat_id))
            if kind == "note" and ticket_id:
                conn.execute(
                    "UPDATE autonomy_tickets SET lead_sent_at=?, updated_at=? WHERE id=?",
                    (now2, now2, ticket_id))
            jkind = "lead_note" if kind == "note" else "lead_chat"
            jtitle = f"{lead_nick}回我了" + ("（小票请教）" if kind == "note" else "")
            _insert_journal(conn, sid, day_key(now2), jkind, jtitle, reply[:500],
                            "lead_chat", f"leadchat:{chat_id}", f"总管 {lead_nick} · {lead_name}", now2)
            conn.commit()
        else:
            err = str((res or {}).get("reply") or "no_reply")[:240]
            conn.execute(
                "UPDATE autonomy_lead_chats SET status='failed', error=?, updated_at=? WHERE id=?",
                (err, _now_ms(), chat_id))
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.execute(
                "UPDATE autonomy_lead_chats SET status='failed', error=?, updated_at=? WHERE id=?",
                (f"{type(exc).__name__}: {exc}"[:240], _now_ms(), chat_id))
            conn.commit()
        except Exception:
            pass
        _log_exc("autonomy.lead_job", exc)
    finally:
        with _LEAD_GUARD:
            _LEAD_INFLIGHT.discard(sid)


def decide_ticket(ticket_id: str, decision: str, session_id: str = "", now_ms: int | None = None) -> dict:
    """用户处置小票：accept（收下）/ snooze（先搁置）/ reject（拒绝）。接受后交给总管出主意。"""
    conn = db.get_conn()
    _ensure(conn)
    now = int(now_ms if now_ms is not None else _now_ms())
    d = str(decision or "").strip().lower()
    status = {"accept": "accepted", "accepted": "accepted", "ok": "accepted",
              "snooze": "snoozed", "snoozed": "snoozed", "later": "snoozed",
              "reject": "rejected", "rejected": "rejected", "no": "rejected"}.get(d, "")
    if not status:
        return {"ok": False, "error": "bad_decision"}
    row = conn.execute("SELECT * FROM autonomy_tickets WHERE id=?", (str(ticket_id or ""),)).fetchone()
    if not row:
        return {"ok": False, "error": "not_found"}
    t = _ticket_row_to_dict(row)
    if session_id and t.get("session_id") != session_id:
        return {"ok": False, "error": "session_mismatch"}
    cur = str(t.get("status") or "")
    if cur == status:
        return {"ok": True, "ticket": t, "unchanged": True}
    if cur in ("accepted", "rejected") and status != cur:
        return {"ok": False, "error": "already_decided", "ticket": t}
    # K330：用 WHERE status=旧值 做原子 CAS；并发 accept/reject 只有一个能落库，
    # 输的一方按最新状态返回 already_decided（同状态并发则幂等 unchanged，不重复问总管）。
    upd = conn.execute(
        "UPDATE autonomy_tickets SET status=?, decided_at=?, updated_at=? WHERE id=? AND status=?",
        (status, now, now, t["id"], cur))
    conn.commit()
    if int(upd.rowcount or 0) == 0:
        fresh = _ticket_for_day(conn, t["session_id"], t["day"])
        if fresh and str(fresh.get("status") or "") == status:
            return {"ok": True, "ticket": fresh, "unchanged": True}
        return {"ok": False, "error": "already_decided", "ticket": fresh}
    out = {"ok": True, "ticket": _ticket_for_day(conn, t["session_id"], t["day"])}
    if status == "accepted":
        try:
            out["chat"] = chat_with_lead(t["session_id"], manual=True, blocking=False,
                                         now_ms=now, kind="note", ticket_id=t["id"])
        except Exception as _exc:  # noqa: BLE001
            _log_exc("autonomy.decide.chat", _exc)
            out["chat"] = {"ok": False, "error": "exception"}
    return out


def tick_background(now_ms: int | None = None) -> dict:
    """主动调度器每分钟调用；内部按 10 分钟节流，挑最近活跃会话来探索。"""
    try:
        if not feature_enabled():
            return {"ok": True, "skipped": "disabled"}
        now = int(now_ms if now_ms is not None else _now_ms())
        try:
            from .. import config as _config
            dbp = str(_config.config.db_path)
        except Exception:
            dbp = ""
        if _BG_LAST["db"] == dbp and now - _BG_LAST["at"] < 10 * 60 * 1000:
            return {"ok": True, "skipped": "throttled"}
        _BG_LAST["db"] = dbp
        _BG_LAST["at"] = now
        sid = resolve_session("")
        if not sid:
            return {"ok": True, "skipped": "no_session"}
        return tick(sid, now_ms=now, force=False, allow_lead=True)
    except Exception as exc:  # noqa: BLE001
        _log_exc("autonomy.tick_background", exc)
        return {"ok": False, "error": "exception"}


def overview(session_id: str = "", now_ms: int | None = None) -> dict:
    conn = db.get_conn()
    _ensure(conn)
    sid = resolve_session(session_id)
    now = int(now_ms if now_ms is not None else _now_ms())
    day = day_key(now)
    cfg = _cfg()
    lead_name = lead.lead_name()
    journal_rows = []
    chats = []
    ticket = None
    ticket_chat_row = None
    counts = {"explored_today": 0, "manual_today": 0, "daily_cap": _daily_cap(), "chat_today": 0,
              "accepted_waiting": 0, "journal_total": 0}
    if sid:
        # K327：进程重启后遗留的 pending 总管对话先标 interrupted，面板不再卡在「它正在想…」。
        _recover_orphan_pending(conn, sid, now)
        # K326：面板标题是「今日手帐」，这里只回今天的条目；历史总条数放 counts.journal_total。
        journal_rows = conn.execute(
            "SELECT * FROM autonomy_journal WHERE session_id=? AND day=? ORDER BY created_at DESC LIMIT 20",
            (sid, day)).fetchall()
        chats = conn.execute(
            "SELECT * FROM autonomy_lead_chats WHERE session_id=? ORDER BY created_at DESC LIMIT 4",
            (sid,)).fetchall()
        ticket = _ticket_for_day(conn, sid, day)
        # K329：当前小票的最新请教记录单独查，避免被后续普通闲聊挤出最近 4 条，前端可稳定显示原因并重试。
        if ticket:
            ticket_chat_row = conn.execute(
                "SELECT * FROM autonomy_lead_chats WHERE session_id=? AND ticket_id=? AND kind='note' "
                "ORDER BY created_at DESC, id DESC LIMIT 1", (sid, ticket["id"])).fetchone()
        counts["explored_today"] = _journal_count_today(conn, sid, day, origin="auto")
        counts["manual_today"] = _journal_count_today(conn, sid, day, origin="manual")
        counts["chat_today"] = _chat_count_today(conn, sid, day, "chat")
        counts["accepted_waiting"] = int(conn.execute(
            "SELECT COUNT(*) FROM autonomy_tickets t WHERE t.session_id=? AND t.status='accepted' "
            "AND t.lead_sent_at=0 AND NOT EXISTS ("
            " SELECT 1 FROM autonomy_lead_chats c WHERE c.session_id=t.session_id "
            " AND c.ticket_id=t.id AND c.kind='note' "
            " AND NOT (c.status='failed' AND c.error='interrupted'))",
            (sid,)).fetchone()[0])
        counts["journal_total"] = int(conn.execute(
            "SELECT COUNT(*) FROM autonomy_journal WHERE session_id=?", (sid,)).fetchone()[0])
    journal = [{
        "id": r["id"], "kind": r["kind"], "kind_label": KIND_LABELS.get(r["kind"], r["kind"]),
        "title": r["title"], "body": r["body"], "source_type": r["source_type"],
        "source_id": r["source_id"], "origin": (_get(r, "origin", "auto") or "auto"),
        "created_at": r["created_at"],
    } for r in journal_rows]
    chat_list = [_chat_row_to_dict(r) for r in chats]
    gate = _gate_state(conn, now)
    lead_on = bool(lead.is_enabled())
    try:
        from . import self_explore as _se
        se_overview = _se.overview(sid, now)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("autonomy.overview.self_explore", _exc)
        se_overview = {"ok": False}
    return {
        "ok": True,
        "self_explore": se_overview,
        "session_id": sid,
        "day": day,
        "enabled": _flag(cfg, "assistant.autonomy_enabled", True),
        "lead_chat_enabled": _flag(cfg, "assistant.autonomy_lead_chat", True),
        # K330：前端轮询按总管真实超时等待，不再固定在约 62 秒就放弃。
        "lead_timeout_s": lead.timeout_s(),
        "nicknames": _nick.public_map(),
        "lead": {
            "id": lead_name, "nickname": _nick.lead_nickname(lead_name),
            "label": _nick.lead_label(lead_name), "enabled": lead_on,
            "ready": bool(lead_on and lead_name in ("workbuddy", "doubao")),
        },
        "gate": gate,
        "world": world_snapshot(conn, now),
        "ticket": ticket,
        "journal": journal,
        "lead_chat": chat_list[0] if chat_list else None,
        "lead_chats": chat_list,
        "ticket_chat": _chat_row_to_dict(ticket_chat_row),
        "counts": counts,
    }


def recent_offer_badge() -> int:
    """给顶栏/壳子用的小红点：待看小票数（不额外建表）。"""
    try:
        conn = db.get_conn()
        _ensure(conn)
        now = _now_ms()
        row = conn.execute(
            "SELECT COUNT(*) FROM autonomy_tickets WHERE day=? AND status='pending'",
            (day_key(now),)).fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0