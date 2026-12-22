"""M2 主动开口的结构化由头层（K298 / 2026-12-19）。

规则：先有具体由头，再生候选；没有由头就不开口。
候选卡字段固定：kind / what / when / source / source_id / confidence / specific / session_id。
只读数据库，不写消息、不调模型；文本由确定性模板锚定候选事实生成（禁止自由发挥）。
"""
from __future__ import annotations

import datetime as _dt
import json
import re

_BARE = re.compile(
    r"^(?:在吗|在干嘛|在干什么|吃了吗|吃饭了吗|你好|嗨|哈喽|早上好|早安|上午好|中午好|下午好|晚上好|晚安|"
    r"今天怎么样|最近怎么样|想我了吗|在忙吗|忙不忙|？|\?|！|!|。|\.)[呀啊呢呐嘛吗？?！!。.~～\s]*$"
)
_NOISE = re.compile(r"^[\s，。！？、,.!?~…—\-]+$")
_QUESTION_OR_FRAGMENT = re.compile(
    r"(来着[？?]?$|你还记得|你记得吗|记得吗|你说什么|说过.{0,12}[吗么][？?]?$|"
    r"怎么样[？?]?$|查了[吗么][？?]?$|去了[吗么][？?]?$|多少钱[？?]?$)"
)
_FUTURE_CUE = re.compile(r"(下周|明天|后天|周末|下个月|明年|过几天|周[一二三四五六日天]|打算|准备|计划|约了|要去|想要|想学|想买|想换|要交|要去|报名了)")


def _is_future_plan(what: str) -> bool:
    return bool(_FUTURE_CUE.search(str(what or "")))


def is_specific(text: str, min_len: int = 6) -> bool:
    """是否是可以落到具体人/事/时间的由头（不是裸问候/纯标点）。"""
    t = re.sub(r"\s+", "", str(text or ""))
    if len(t) < min_len:
        return False
    if _BARE.match(t) or _NOISE.match(t):
        return False
    return bool(re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", t))


def is_event_statement(text: str, min_len: int = 6) -> bool:
    """适合当「事件/回忆」由头的具体陈述：再排除疑问句、回忆反问和半截因果从句。"""
    t = re.sub(r"\s+", "", str(text or ""))
    if not is_specific(t, min_len):
        return False
    if t.endswith(("？", "?")):
        return False
    if t.startswith(("因为", "所以", "但是", "然后")):
        return False
    return not bool(_QUESTION_OR_FRAGMENT.search(t))


def clean_what(text: str, limit: int = 28) -> str:
    t = str(text or "").strip().strip("「」\"'“”‘’ ")
    t = re.sub(r"\s+", " ", t)
    return t[:limit]


def _rel_when(now_ms: int, then_ms: int) -> str:
    try:
        then = _dt.datetime.fromtimestamp(int(then_ms) / 1000)
        now = _dt.datetime.fromtimestamp(int(now_ms) / 1000)
        days = (now.date() - then.date()).days
    except Exception:
        return ""
    if days <= 0:
        return "今天"
    if days == 1:
        return "昨天"
    if days == 2:
        return "前天"
    if days <= 7:
        return "前几天"
    if days <= 31:
        return "上个月"
    return "更早"


def make_card(kind: str, what: str, *, session_id: str = "", when: str = "",
              source: str = "", source_id: str = "", confidence: float = 0.85,
              specific: bool | None = None) -> dict:
    w = clean_what(what)
    return {
        "kind": str(kind or ""), "what": w, "when": str(when or ""),
        "source": str(source or ""), "source_id": str(source_id or ""),
        "confidence": round(float(confidence), 2),
        "specific": bool(is_specific(w) if specific is None else specific),
        "session_id": str(session_id or ""),
    }


def missing_card(reason: str = "no_concrete_reason") -> dict:
    """缺失由头的哨兵卡：specific=False，闸门据此拦截。"""
    return {"kind": "none", "what": "", "when": "", "source": reason, "source_id": "",
            "confidence": 0.0, "specific": False, "session_id": ""}


def exempt_card(kind: str, session_id: str = "") -> dict:
    """不依赖外部事实的主动类型（自状态/安全回访）：仍需走网关但由头由自身触发条件保证。"""
    return {"kind": kind, "what": kind, "when": "", "source": kind, "source_id": "",
            "confidence": 0.8, "specific": True, "session_id": str(session_id or "")}


def from_ctx(rule_type: str, ctx: dict | None, session_id: str = "") -> dict | None:
    """把 _due_event / _due_anniversary / _due_contextual 返回的 ctx 转成候选卡。"""
    if not isinstance(ctx, dict):
        return None
    what = clean_what(ctx.get("what") or "")
    if not is_specific(what):
        return None
    kind = {"event_due": "due_event", "anniversary": "anniversary",
            "contextual_followup": "contextual_followup"}.get(rule_type, rule_type)
    src = "episodes"
    return make_card(kind, what, session_id=session_id,
                     when=str(ctx.get("when") or ctx.get("due") or ""),
                     source=src, source_id=str(ctx.get("id") or ctx.get("source_id") or ""),
                     confidence=0.9 if kind in ("due_event", "contextual_followup") else 0.85)


def _episode_rows(conn, session_id: str, now_ms: int, *, days: int = 14,
                  require_unfinished: bool = False, lo_ms: int | None = None,
                  hi_ms: int | None = None) -> list:
    try:
        if require_unfinished and lo_ms is not None and hi_ms is not None:
            return conn.execute(
                "SELECT id, what, when_time, salience, unfinished FROM episodes "
                "WHERE status='active' AND session_id=? AND unfinished=1 "
                "AND when_time BETWEEN ? AND ? ORDER BY salience DESC, when_time DESC LIMIT 20",
                (session_id, lo_ms, hi_ms)).fetchall()
        since = now_ms - days * 24 * 3600 * 1000
        return conn.execute(
            "SELECT id, what, when_time, salience, unfinished FROM episodes "
            "WHERE status='active' AND session_id=? AND TRIM(COALESCE(what,''))!='' "
            "AND when_time>=? AND when_time<=? ORDER BY when_time DESC, salience DESC LIMIT 30",
            (session_id, since, now_ms)).fetchall()
    except Exception:
        return []


def _like_escape(s: str) -> str:
    return str(s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _mentioned_recently(conn, session_id: str, what: str, now_ms: int, hours: int = 48) -> bool:
    key = str(what or "").strip()[:8]
    if not key:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE session_id=? AND role='proactive' "
            "AND status='normal' AND time>=? AND content LIKE ? ESCAPE '\\' LIMIT 1",
            (session_id, now_ms - hours * 3600 * 1000, f"%{_like_escape(key)}%")).fetchone()
        return bool(row)
    except Exception:
        return False


def episode_cards(conn, session_id: str, now_ms: int, *, limit: int = 5) -> list[dict]:
    """本会话近 14 天、尚未在近 48 小时主动提过的具体事件 → 候选卡。"""
    out: list[dict] = []
    seen: set[str] = set()
    for r in _episode_rows(conn, session_id, now_ms):
        what = clean_what(r["what"])
        if not is_event_statement(what):
            continue
        key = what[:8]
        if key in seen or _mentioned_recently(conn, session_id, what, now_ms):
            continue
        seen.add(key)
        sal = 0.0
        try:
            sal = float(r["salience"] or 0)
        except Exception:
            pass
        card = make_card("episode_memory", what, session_id=session_id,
                         when=_rel_when(now_ms, int(r["when_time"] or 0)),
                         source="episodes", source_id=str(r["id"] or ""),
                         confidence=min(0.9, max(0.6, 0.65 + sal / 20.0)))
        out.append(card)
        if len(out) >= limit:
            break
    return out


def contextual_card(conn, session_id: str, now_ms: int) -> dict | None:
    """6~72 小时前未完成事件、近 24 小时未提过 → 情境跟进候选卡。"""
    lo = now_ms - 72 * 3600 * 1000
    hi = now_ms - 6 * 3600 * 1000
    for r in _episode_rows(conn, session_id, now_ms, require_unfinished=True, lo_ms=lo, hi_ms=hi):
        what = clean_what(r["what"], limit=16)
        if not is_event_statement(what):
            continue
        key = what[:8]
        try:
            hit = conn.execute(
                "SELECT 1 FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
                "AND time>=? AND content LIKE ? ESCAPE '\\' LIMIT 1",
                (session_id, now_ms - 24 * 3600 * 1000, f"%{_like_escape(key)}%")).fetchone()
        except Exception:
            hit = None
        if hit:
            continue
        return make_card("contextual_followup", what, session_id=session_id,
                         when=_rel_when(now_ms, int(r["when_time"] or 0)),
                         source="episodes", source_id=str(r["id"] or ""), confidence=0.9)
    return None


def thought_card(conn, session_id: str, now_ms: int) -> dict | None:
    """近 12 小时还没说过的深层想法（有具体内容才当由头）。"""
    try:
        rows = conn.execute(
            "SELECT id, spine, landing, conclusion, created_at FROM thoughts "
            "WHERE session_id=? AND tier='deep' AND IFNULL(spoken_at,0)=0 "
            "AND created_at>=? ORDER BY created_at DESC LIMIT 5",
            (session_id, now_ms - 12 * 3600 * 1000)).fetchall()
    except Exception:
        return None
    for r in rows:
        candidates = [r["spine"], r["conclusion"], r["landing"]]
        for txt in candidates:
            what = clean_what(txt)
            if is_specific(what):
                return make_card("thought", what, session_id=session_id,
                                 when=_rel_when(now_ms, int(r["created_at"] or 0)),
                                 source="thoughts", source_id=str(r["id"] or ""), confidence=0.75)
    return None


def pending_question_card(session_id: str, now_ms: int) -> dict | None:
    """它刚问过、对方还没回的具体问题 → 追问/给台阶的由头。"""
    try:
        from . import pursuit
        ex = pursuit.last_exchange(session_id)
    except Exception:
        return None
    if str(ex.get("role") or "") != "assistant":
        return None
    txt = str(ex.get("text") or "").strip()
    if not pursuit.has_question(txt):
        return None
    # 只取第一个问句，最多 60 字
    for i, ch in enumerate(txt):
        if ch in "？?":
            txt = txt[:i + 1]
            break
    txt = txt[:60].strip()
    if not is_specific(txt.rstrip("？?")):
        return None
    return make_card("pending_question", txt, session_id=session_id, when="刚才",
                     source="messages", source_id=str(ex.get("time") or ""), confidence=0.8)


def best_for(conn, session_id: str, rule_type: str, now_ms: int, ctx: dict | None = None) -> dict | None:
    """按触发类型挑一张最合适的由头卡；拿不到返回 None（→ 不开口）。"""
    rt = str(rule_type or "")
    if rt in ("event_due", "anniversary", "contextual_followup"):
        card = from_ctx(rt, ctx, session_id)
        if card:
            return card
        if rt == "contextual_followup":
            return contextual_card(conn, session_id, now_ms)
        return None
    if rt == "nudge":
        return pending_question_card(session_id, now_ms)
    if rt == "thought":
        return thought_card(conn, session_id, now_ms)
    if rt in ("out_switch", "new_topic", "followup_1", "idle", "daily_time"):
        cards = episode_cards(conn, session_id, now_ms, limit=1)
        if cards:
            return cards[0]
        if rt in ("out_switch",):
            return None
        return contextual_card(conn, session_id, now_ms) or thought_card(conn, session_id, now_ms)
    if rt == "selfstate":
        return exempt_card("selfstate", session_id)
    if rt in ("safety", "safety_followup"):
        return exempt_card("safety_followup", session_id)
    return None


def render(card: dict | None, rule_type: str) -> str:
    """按候选卡用确定性模板生成一句话（带具体事实；一个问句）。"""
    if not card or not card.get("specific"):
        return ""
    what = clean_what(card.get("what"))
    when = str(card.get("when") or "")
    kind = str(card.get("kind") or "")
    rt = str(rule_type or "")
    if kind == "pending_question":
        return what if what.endswith(("？", "?")) else what + "？"
    if kind == "due_event" or rt == "event_due":
        return f"你之前说「{what}」，明天就是了。我替你记着呢。"
    if kind == "anniversary" or rt == "anniversary":
        return f"今天是{when or '一年前'}你说「{what}」的日子，我记着呢。"
    if kind == "contextual_followup" or rt == "contextual_followup":
        return f"上次你说「{what}」，我一直记着。"
    if kind == "thought":
        return what
    if kind == "selfstate":
        return ""  # 自状态文本由 selfstate 模块生成
    if kind == "episode_memory":
        if rt == "out_switch":
            if _is_future_plan(what):
                return f"刚才那个不急。想起你之前说「{what}」，我替你记着呢。"
            return f"刚才那个不急。想起你之前说「{what}」，后来怎么样了？"
        if rt in ("new_topic", "followup_1"):
            if _is_future_plan(what):
                return f"你之前说「{what}」，我替你记着呢。"
            return f"想起你之前说「{what}」，后来怎么样了？"
        return f"上次你说「{what}」，突然想起来了。"
    return ""


def compact(card: dict | None) -> dict:
    if not isinstance(card, dict):
        return {}
    return {k: card.get(k) for k in ("kind", "what", "when", "source", "source_id", "confidence", "specific")}