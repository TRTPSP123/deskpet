# -*- coding: utf-8 -*-
"""分级记忆检索（L0–L3）与权重衰减。

设计见 `整合版\\17-记忆扩容后的检索与遗忘线.md`。

一句话：**先把候选筛到 40 条以内，再谈排序。**
本模块只读，不写库；遗忘线（zone 变更）由 maintenance 调用 weight() 决定。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Iterable

from .. import db

# ── 预算（可配，先用拍出来的数） ─────────────────────────────
MAX_CANDIDATES = 40          # L1 粗筛上限
SHALLOW_TOP = 3              # 日常引用件数
DEEP_TOP = 30                # 深想引用件数
DEEP_CANDIDATES = 400
SHALLOW_DAYS = 90            # 浅层默认只看近 90 天（点名老事除外）
HOT_LINE = 0.30              # 低于此值 → 沉冷
HALF_LIFE_DAYS = 60.0
COLD_CAP = 20000             # 冷区容量上限
HOT_CAP = 800                # 热区容量上限


def _cfg(key: str, default):
    """参数可配：settings 里有就用，没有就用默认（不写死）。"""
    try:
        from .. import settings_store
        raw = settings_store.get(key)
        if raw is None or str(raw).strip() == "":
            return default
        return type(default)(float(raw)) if isinstance(default, float) else int(float(raw))
    except Exception:
        return default


def params() -> dict:
    return {
        "half_life_days": _cfg("memory.half_life_days", HALF_LIFE_DAYS),
        "hot_line": _cfg("memory.hot_line", HOT_LINE),
        "hot_cap": _cfg("memory.hot_cap", HOT_CAP),
        "cold_cap": _cfg("memory.cold_cap", COLD_CAP),
    }

# ── facet 词表（规则优先；认不出就退回粗筛，不算错） ───────────
KIN = {
    "妻子": ["老婆", "媳妇", "妻子", "爱人", "太太"],
    "丈夫": ["老公", "丈夫", "先生", "爱人"],
    "母亲": ["妈", "母亲", "老妈", "娘"],
    "父亲": ["爸", "父亲", "老爸"],
    "子女": ["女儿", "闺女", "儿子", "孩子", "娃"],
    "兄弟": ["哥", "弟", "哥哥", "弟弟", "兄弟"],
    "姐妹": ["姐", "妹", "姐姐", "妹妹", "姐妹"],
    "祖辈": ["奶奶", "外婆", "姥姥", "爷爷", "外公", "姥爷"],
    "其他亲属": ["姑姑", "姑妈", "姨妈", "舅舅", "叔叔", "伯伯", "表哥", "表姐", "堂哥", "堂姐", "侄子", "侄女", "外甥"],
}

# 哪一边：母亲系 / 父亲系 / 配偶系
SIDE_MOTHER = ["我妈", "我母亲", "我妈那边", "姥姥", "外婆", "姥爷", "外公", "舅舅", "姨妈", "姨"]
SIDE_FATHER = ["我爸", "我父亲", "我爸那边", "奶奶", "爷爷", "姑姑", "叔叔", "伯伯", "堂"]
SIDE_SPOUSE = ["我老婆", "我老公", "我媳妇", "我妻子", "我丈夫", "岳父", "岳母", "婆婆", "公公"]

# 性质
LIFE_WORDS = ["结婚", "婚礼", "生孩子", "出生", "去世", "走了", "住院", "手术", "搬家", "换工作", "辞职", "入职", "毕业", "买房", "考试"]
CONFLICT_WORDS = ["吵架", "吵了", "闹", "生气", "冷战", "翻脸", "闹掰"]
PROMISE_WORDS = ["答应", "说好", "约好", "承诺"]
PENDING_WORDS = ["还没", "没想好", "要不要", "纠结", "打算", "准备", "下次"]

TIME_BUCKETS = [(7, "本周"), (31, "本月"), (366, "今年"), (366 * 3, "近三年")]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _days(ms: int | None, now: int) -> float:
    if not ms:
        return 365 * 5.0
    return max(0.0, (now - int(ms)) / 86400_000)


def decay(days: float, life_event: bool = False, half_life: float | None = None) -> float:
    if life_event:
        return 1.0
    return 0.5 ** (days / (half_life or HALF_LIFE_DAYS))


def is_life_event(e: dict) -> bool:
    text = str(e.get("what") or "")
    if any(w in text for w in LIFE_WORDS):
        return True
    return float(e.get("salience") or 0) >= 0.9 and (e.get("tag") or "") in ("家庭", "感情", "身体", "工作")


def weight(e: dict, now: int | None = None) -> float:
    """权重 = 显著度 × 时间衰减 × 复述加成 × 置信度 + 状态加成（3.0 公式）。

    - 用户 Pin / 禁区永不衰减；边界锁 1.0
    - pending 衰减慢 +0.15；promise 到期前不衰减 +0.20，逾期逐日升（封顶 +0.5）
    - scar 180 天半衰期 +0.20；archived 不参与检索
    - 旧代码读不存在的 `mentions` 列，3.0 统一读 `hits`（兼容旧字典）
    """
    now = now or _now_ms()
    state = str(e.get("state") or "normal")
    if state == "archived":
        return 0.0
    if state == "boundary" or int(e.get("pinned_by_user") or 0):
        return 1.0

    d = _days(e.get("when_time"), now)
    p = params()
    half_life = float(p["half_life_days"])
    state_boost = 0.0
    due_at = e.get("due_at")
    if state == "pending":
        half_life = 90.0
        state_boost = 0.15
    elif state == "promise":
        if due_at and now < int(due_at):
            half_life = float("inf")
            state_boost = 0.20
        elif due_at:
            overdue_days = max(0.0, (now - int(due_at)) / 86400_000)
            state_boost = min(0.5, 0.20 + 0.10 * overdue_days)
        else:
            half_life = float("inf")
            state_boost = 0.20
    elif state == "scar":
        half_life = 180.0
        state_boost = 0.20

    decay_factor = 1.0 if is_life_event(e) or half_life == float("inf") else 0.5 ** (d / half_life)
    conf = max(0.5, min(1.0, float(e.get("confidence") if e.get("confidence") is not None else 0.5)))
    hits = int(e.get("hits") if e.get("hits") is not None else (e.get("mentions") or 0))
    base = float(e.get("salience") or 0.5) * decay_factor * (1.0 + 0.15 * min(max(hits, 0), 5)) * conf
    if e.get("unfinished") and state == "normal":
        base += 0.15
    base += state_boost
    return round(base, 4)


# ── facet ────────────────────────────────────────────────
def facets_of(text: str) -> dict:
    """从一句话/一条事件里抽 facet。认不出就给空，不猜。"""
    t = str(text or "")
    f: dict[str, Any] = {}
    for who, words in KIN.items():
        if any(w in t for w in words):
            f["who"] = who
            break
    if any(w in t for w in SIDE_SPOUSE):
        f["side"] = "配偶系"
    elif any(w in t for w in SIDE_MOTHER):
        f["side"] = "母系"
    elif any(w in t for w in SIDE_FATHER):
        f["side"] = "父系"
    if any(w in t for w in LIFE_WORDS):
        f["nature"] = "人生节点"
    elif any(w in t for w in CONFLICT_WORDS):
        f["nature"] = "冲突"
    elif any(w in t for w in PROMISE_WORDS):
        f["nature"] = "约定"
    if any(w in t for w in PENDING_WORDS):
        f["state"] = "还没完"
    return f


def _facets_cached(e: dict) -> dict:
    """优先用写入时存下的 facets；没有（老数据）就现算。"""
    raw = e.get("facets") or ""
    if raw:
        try:
            got = json.loads(raw)
            if isinstance(got, dict):
                return got
        except Exception:  # 无害：读不到/写不进就用默认，下次再试
            pass
    return facets_of(f"{e.get('who') or ''} {e.get('what') or ''}")


def _query_facets(query: str) -> dict:
    """问题里的 facet 线索（比事件少，只取 who/side/nature）。"""
    f = facets_of(query)
    f.pop("state", None)
    return f


# ── 检索 ─────────────────────────────────────────────────
def _load(session_id: str | None, limit: int, now: int, days: int | None,
          like: str | None = None) -> list[dict]:
    """session_id=None 表示**跨会话全库**（用于"本会话不够时补几条"）。

    like 给了就按内容筛（跨会话补漏用）：只按时间取最近 40 条，
    老记忆永远排不进来——「问青岛」在 98 条情节里根本捞不到那条青岛。

    2026-11-28 续：原来是 `what LIKE '%词%'` 全表扫。episodes_fts 早就建好了
    （逐字空格 + phrase 匹配，语义和子串包含一致），几万条时 LIKE 会明显变慢，
    这里优先走 FTS，索引不可用才退回 LIKE。
    """
    conn = db.get_conn()
    where = ["status='active'", "COALESCE(state,'normal')!='archived'"]
    args: list[Any] = []
    if session_id:
        where.append("session_id=?")
        args.append(session_id)
    if days:
        where.append("(when_time IS NULL OR when_time>=?)")
        args.append(now - days * 86400_000)
    if like:
        phrase = db.fts_text(like)
        if phrase:
            where.append("id IN (SELECT episode_id FROM episodes_fts WHERE episodes_fts MATCH ?)")
            args.append('"{}"'.format(phrase))
        else:
            where.append("what LIKE ?")
            args.append(f"%{like}%")
    _cols = ("id, who, what, tag, when_time, salience, zone, unfinished, source_ids, "
             "extraction_strength, facets, confidence, state, hits, source_kind, principal, "
             "pinned_by_user, emotion, emotion_intensity, valence, arousal")
    sql = (f"SELECT rowid AS _rid, {_cols} FROM episodes WHERE " + " AND ".join(where))
    sql += (" ORDER BY salience DESC, when_time DESC LIMIT ?" if like
            else " ORDER BY when_time IS NULL, when_time DESC, salience DESC LIMIT ?")
    args.append(limit)
    try:
        rows = conn.execute(sql, tuple(args)).fetchall()
    except Exception:
        # FTS 挂了（索引损坏/尚未回填）就退回原来的 LIKE，别让补漏整个失败
        if not like:
            raise
        like_sql = (f"SELECT rowid AS _rid, {_cols} FROM episodes "
                    "WHERE status='active' AND COALESCE(state,'normal')!='archived'"
                    + (" AND session_id=?" if session_id else "")
                    + (" AND (when_time IS NULL OR when_time>=?)" if days else "")
                    + " AND what LIKE ? ORDER BY salience DESC, when_time DESC LIMIT ?")
        like_args: list[Any] = []
        if session_id:
            like_args.append(session_id)
        if days:
            like_args.append(now - days * 86400_000)
        like_args.extend([f"%{like}%", limit])
        rows = conn.execute(like_sql, tuple(like_args)).fetchall()
    return [dict(r) for r in rows]


def _matches(e: dict, qf: dict) -> bool:
    """问题里点名的 facet，事件必须对得上（对不上就排出，宁可少给）。"""
    if not qf:
        return True
    ef = e.get("_facets") or {}
    for k, v in qf.items():
        if k == "who":
            # 「其他亲属」是泛指：只要"哪一边"对得上就算命中（"我姑姑" vs "我爸的姑姑"）
            if v == "其他亲属":
                if qf.get("side") and ef.get("side") != qf["side"]:
                    return False
                continue
            if ef.get("who") != v:
                return False
        if k == "side" and ef.get("side") != v:
            return False
        if k == "nature" and ef.get("nature") != v:
            return False
    return True


def _switch(key: str, default: bool = True) -> bool:
    """读设置里的开关；没存过就按默认。设置里存在但 ladder 一直没读——这就是 #16 的真问题。"""
    try:
        from .. import settings_store as _st
        # K630：用 get_bool 解析 "0"/"1"，避免 bool("0") == True 导致关不掉。
        return _st.get_bool(key, default)
    except Exception:
        return default


def search(session_id: str, query: str, depth: str = "shallow",
           now: int | None = None, clues: Iterable[str] | None = None) -> dict:
    """五步：粗筛 → facet 精筛 → 时间/权重排序 → 预算截断 → 冷区兜底。

    返回 {items, trace}；`trace` 是给人看的筛选过程（"因为哪些条件"）。
    """
    now = now or _now_ms()
    deep = depth == "deep"
    limit = DEEP_CANDIDATES if deep else MAX_CANDIDATES
    days = None if deep else SHALLOW_DAYS
    trace: list[str] = [f"depth={depth}", f"窗口={'不限' if days is None else str(days) + '天'}"]

    from .tags import tag_of
    qtag = tag_of(query) or ""
    qf = _query_facets(query)
    q_clean = _strip_question(query)
    trace.append(f"qtag={qtag or '-'} facets={qf or '-'} q='{q_clean}'")

    cand = _load(session_id, limit, now, days)
    if not cand and not deep:
        trace.append("90 天内没有候选 → 放开时间窗重试")
        cand = _load(session_id, limit, now, None)
    if not cand and _switch("memory.cross_session"):
        # 本会话一条都没有：跨会话补（记忆不该被会话边界切死）
        # 设置里有关掉跨会话的开关，以前 ladder 不读它（等于关不掉）——现在读了。
        cand = _load(None, limit, now, days or None)
        if cand:
            # 2026-11-25：跨会话补的必须是和当前话题沾边的。全新会话里这条
            # 会把最近的真实旧事（如"相亲"）全捞进来，导致无关对话里冒出相亲。
            # 用实义字交集过滤，宁可少给也别串味。
            _STOP = set("的了是在我有个不也很就都还啊吧呀呢吗这那之与他她它你我们上下里中大小一二三四五六七八九十什么怎样为把被到从对给和或者而且然后所以因为如果意思心觉感真可会想说看")
            def _chars(t: str) -> set[str]:
                return {c for c in (t or "")
                        if ("\u4e00" <= c <= "\u9fff" or c.isalnum()) and c not in _STOP}
            qc = _chars(query)
            if qc:
                cand = [e for e in cand if len(qc & _chars(e.get("what", ""))) >= 2]
            trace.append(f"L1b 本会话为空 → 跨会话取 {len(cand)} 条（按话题过滤后）")
    trace.append(f"L1 候选 {len(cand)} 条")
    if not cand:
        return {"items": [], "trace": trace}

    own = {e.get("id") for e in _load(session_id, limit, now, None)} if session_id else set()
    for e in cand:
        e["_facets"] = _facets_cached(e)
        e["_w"] = weight(e, now)
        if own and e.get("id") not in own:
            e["_other"] = True

    kept = [e for e in cand if _matches(e, qf)]
    trace.append(f"L2 facet 过滤后 {len(kept)} 条")

    # 词面相似度提到前面：跨会话补漏也要用它筛，不能只按 facet
    def _bg(t) -> set:
        t = "".join(ch for ch in str(t or "") if ch.strip())
        return {t[i:i + 2] for i in range(len(t) - 1)}

    _qb = _bg(q_clean)

    def _overlap(e: dict) -> float:
        if not _qb:
            return 0.0
        wb = _bg(e.get("what"))
        if not wb:
            return 0.0
        return min(1.0, len(_qb & wb) / float(len(_qb)))

    # 二元组对不上时还有一层"实义字"兜底：「想养猫」vs「养了只猫叫团团」，
    # 共享的二元组是 0（"养猫"在句子里被"了只"隔开），但实义字有"养、猫"两个。
    # 只对 2 字以上的实义字交集生效，且只在词面全空时启用，避免回到"什么都能沾边"。
    _STOPC = set("的了是在我有个不也很就都还啊吧呀呢吗这那之与他她它你我们上下里中"
                 "大小一二三四五六七八九十什么怎样为把被到从对给和或者而且然后所以因为"
                 "如果意思心觉感真可会想说看过今明天昨最近现")

    def _chars_of(t) -> set:
        return {c for c in str(t or "")
                if ("\u4e00" <= c <= "\u9fff" or c.isalnum()) and c not in _STOPC}

    _qc = _chars_of(q_clean)

    def _cshare(e: dict) -> int:
        return len(_qc & _chars_of(e.get("what")))

    # 2026-11-21：会话是有边界的，但记忆不该被会话切死——本会话不足 2 条时补别处的
    # 2026-11-28：判断依据从"条数"改成"**沾边的条数**"。会话里躺着 4 条晚饭记录，
    # 条数够 2 但一条都不沾边，原来就不触发跨会话补漏，于是老记忆永远捞不回来。
    _rel_count = sum(1 for e in kept if (not _qb) or _overlap(e) > 0)
    if _rel_count < 2 and _switch("memory.cross_session"):
        try:
            have = {e.get("id") for e in kept}
            # 2026-11-28：跨会话补漏不能再"只取最近 40 条"——老记忆永远排不进来。
            # 改成拿问句里的实词去全库 LIKE 命中（98 条量级毫秒级），
            # 再按词面相似度 + 原有权重排序。
            others: list[dict] = []
            seen_what: set[str] = set()
            for c in _clues(q_clean)[:4]:
                for e in _load(None, 20, now, days, like=c):
                    if e.get("id") in have:
                        continue
                    k = str(e.get("what") or "")
                    if not k or k in seen_what:
                        continue
                    seen_what.add(k)
                    others.append(e)
            for e in others:
                e["_facets"] = _facets_cached(e)
                e["_w"] = weight(e, now)
                e["_other"] = True
            _f = [e for e in others if _matches(e, qf)]
            # 2026-11-25：原来 `others = _f or others`——一个都不匹配时还硬塞 8 条，
            # 于是无关的评测对话里冒出真实的旧事（"相亲"串味）。
            # 2026-11-28：光 facet 也不够。「问青岛」时 facet 为空，照样把最近的晚饭塞进来。
            # 现在跨会话只收**词面对得上**的；一条都对不上就空着，让它老实说"不记得"。
            _f = [e for e in _f if _overlap(e) > 0 or _cshare(e) >= 2] if _qb else _f
            others = _f[:4]
            # 最后一道：FTS/二元组都够不着时（"想养猫" vs "养了只猫叫团团"），
            # 用实义字交集在库里扫一遍；几百到几千条是毫秒级，只在"一无所获"时才走。
            if not others and len(_qc) >= 2:
                rows = db.get_conn().execute(
                    "SELECT rowid AS _rid, id, who, what, tag, when_time, salience, zone, "
                    "unfinished, source_ids, extraction_strength, facets, confidence, state, hits, "
                    "source_kind, principal, pinned_by_user, emotion, emotion_intensity, valence, arousal "
                    "FROM episodes WHERE status='active' AND COALESCE(state,'normal')!='archived' "
                    "ORDER BY salience DESC LIMIT 400"
                ).fetchall()
                pool = [dict(r) for r in rows
                        if r["id"] not in have and _cshare(dict(r)) >= 2]
                pool.sort(key=lambda e: (-_cshare(e), -(e.get("salience") or 0)))
                for e in pool[:4]:
                    e["_facets"] = _facets_cached(e)
                    e["_w"] = weight(e, now)
                    e["_other"] = True
                if pool:
                    others = pool[:4]
                    trace.append(f"L2b' 实义字兜底补 {len(others)} 条")
            if others:
                kept = kept + others
                trace.append(f"L2b 本会话不足 → 跨会话补 {len(others)} 条（词面对齐）")
        except Exception as _exc:  # 留痕，不再静默
            from ..core.safe import log_exc as _log_exc

            _log_exc('ladder.cross_session', _exc)
    if not kept and qf:
        trace.append("facet 全不匹配 → 退回未过滤集（宁可多给一条，也别装作没听见）")
        kept = cand

    # 2026-11-28：相关性从"加分项"改成"门槛 + 主项"。
    # 原来 rank 里 overlap 只是乘在权重上的小加成，显著度高、时间近的旧事
    # 会把真正相关的那条挤掉——实测「青岛」「南京」「升职」问回来都是同一条晚饭。
    if _qb and kept:
        _rel = [e for e in kept if _overlap(e) > 0]
        if not _rel and len(_qc) >= 2:
            _rel = [e for e in kept if _cshare(e) >= 2]
        if _rel:
            kept = _rel
            trace.append(f"L2c 词面相关性过滤 → {len(kept)} 条")
        elif len([c for c in q_clean if "\u4e00" <= c <= "\u9fff"]) >= 2:
            trace.append("L2c 没有一条沾边 → 返回空（宁可说不记得，别拿旧事凑数）")
            kept = []

    def rank(e: dict) -> float:
        same = 1.0 if (qtag and e.get("tag") == qtag) else 0.0
        pen = 0.30 if e.get("_other") else 0.0
        ov = _overlap(e)
        if ov <= 0 and _qc:
            ov = min(0.8, _cshare(e) / float(len(_qc)))
        return 3.0 * ov + 1.2 * same + 1.0 * e["_w"] - pen + \
            (0.1 if e.get("unfinished") else 0.0) + (float(e.get("when_time") or 0) / 1e14)

    kept.sort(key=rank, reverse=True)
    top = SHALLOW_TOP if not deep else DEEP_TOP
    items = kept[:top]
    trace.append(f"预算截断 → {len(items)} 条（上限 {top}）")

    # 冷区：只在不够用时按线索捞（冷区记忆不该消失，只是不主动提）
    if len(items) < 2 and not deep:
        try:
            from .dream import recall_by_clue
            got_clues = list(clues or [])
            if not got_clues:
                got_clues = _clues(q_clean)
            # 按"那句话"去重：episodes 的 id 常为空、线索召回又只带 rowid，
            # 光按 id 去重会把同一条记忆捞两遍（2026-11-21 抓到）。
            seen = {str(i.get("what") or "") for i in items}
            for c in got_clues:
                got = recall_by_clue(session_id, c).get("episodes") or []
                for g in got:
                    _k = str(g.get("what") or "")
                    if _k and _k not in seen:
                        g = dict(g)
                        g["from_cold"] = True
                        g["clue"] = c
                        g["_w"] = weight(g, now)
                        g["_facets"] = _facets_cached(g)
                        items.append(g)
                        seen.add(_k)
                        trace.append(f"冷区按线索「{c}」捞到 1 条")
                if len(items) >= 2:
                    break
        except Exception as ex:  # 冷区失败绝不能影响主流程
            trace.append(f"冷区兜底失败：{type(ex).__name__}")

        # 线索全不中时再兜一次：拿"最重的、还没被捞出来的"冷区记忆补位。
        # 冷区记忆不该消失，只是不主动提——但真问起来了，别装作没这回事。
        # 这一步会让"问一句不相干的"也捞回一条不相关的往事，所以做成可关（#16）：
        # 设置里的 `mem.recall_fallback`（默认开），关掉就是宁缺勿滥。
        _fb = _switch("mem.recall_fallback")
        if _fb and len(items) < 2:
            try:
                conn = db.get_conn()
                rows = conn.execute(
                    "SELECT rowid AS rid, what, salience, zone, tag FROM episodes "
                    "WHERE session_id=? AND status='active' AND zone='cold' "
                    "ORDER BY salience DESC LIMIT 5", (session_id,)
                ).fetchall()
                for r in rows:
                    _k = str(r["what"] or "")
                    if not _k or _k in seen:
                        continue
                    with db._lock:
                        conn.execute(
                            "UPDATE episodes SET extraction_strength=1.0, zone='hot', last_accessed_at=? "
                            "WHERE rowid=?", (now, r["rid"]))
                        conn.commit()
                    items.append({"id": r["rid"], "what": r["what"], "salience": r["salience"],
                                  "zone": r["zone"], "tag": r["tag"], "from_cold": True,
                                  "clue": "(显著度兜底)", "_w": float(r["salience"] or 0)})
                    trace.append(f"冷区兜底（按显著度）捞回 1 条：{_k[:12]}")
                    break
            except Exception as ex:
                trace.append(f"显著度兜底失败：{type(ex).__name__}")

    # 被想起来的冷区记忆要回到热区：它已经在对话里被用到了，再当"不主动提"就自相矛盾。
    # 用 rowid 定位（episodes.id 大量为 NULL，按 id 更新会静默失败——这里踩过一次）。
    hot_ids = [i.get("_rid") for i in items if i.get("zone") == "cold" and i.get("_rid")]
    if hot_ids:
        try:
            conn = db.get_conn()
            qs = ",".join("?" * len(hot_ids))
            with db._lock:
                conn.execute(
                    f"UPDATE episodes SET zone='hot', extraction_strength=1.0, last_accessed_at=? "
                    f"WHERE rowid IN ({qs})", (now, *hot_ids))
                conn.commit()
            trace.append(f"冷区被想起来 → 回到热区 {len(hot_ids)} 条")
        except Exception as ex:
            trace.append(f"冷区回热失败：{type(ex).__name__}")

    for i in items:
        i.pop("_facets", None)
        i.pop("_rid", None)
    return {"items": items, "trace": trace, "depth": depth}


# ── 线索拆词（与 retrieve 保持一份实现） ─────────────────────
_STRIP = r"(你还记得|还记不记得|记得吗|还记得吗|吗|呢|吧|么|嘛|那事儿|那件事|那次|那个事|的事儿|的事|上次|以前|之前|刚才|刚刚)"
_PUNCT = r"[\s，。！？、；：,.!?;:\"'“”‘’（）()《》【】…—-]+"

# 问句里的"脚手架"：这些词不携带有用信息，却会把不相干的句子拉进来。
# 实测「你还记得我说过想养猫吗」因为共享一个"我说"，把"我说的是长沙"排到了第一。
_Q_NOISE = re.compile(
    r"(你还记得|还记不记得|你记得|记得吗|我说过|我跟你说过|我说|上次|上一次|"
    r"之前|以前|那时候|那件事|这件事|那个事|怎么回事|叫什么|是什么|"
    r"今天|昨天|明天|最近|现在|目前|帮我|你能|可不可以|能不能|请问|麻烦|"
    r"怎么样|什么|吗|呢|吧|嘛|啊|呀)"
)


def _strip_question(q: str) -> str:
    """去掉问句脚手架，只留实义部分（用于词面匹配和线索拆词）。"""
    t = str(q or "")
    t = _Q_NOISE.sub(" ", t)
    return t.strip() or str(q or "")



def _clues(query: str) -> list[str]:
    t = re.sub(_PUNCT, " ", str(query or ""))
    t = re.sub(_STRIP, " ", t)
    out, cur = [], ""
    for ch in t:
        if "\u4e00" <= ch <= "\u9fa5":
            cur += ch
        else:
            if 2 <= len(cur) <= 8:
                out.append(cur)
            cur = ""
    if 2 <= len(cur) <= 8:
        out.append(cur)
    out.sort(key=len, reverse=True)
    # 2026-11-21：只给整段没用。问句常是"我养的那只猫"，而事件写的是"我养了只猫叫豆豆"——
    # 整段 LIKE 匹配不上，得让它也试试短词（2–3 字 n-gram），否则冷区永远捞不回来。
    grams = []
    for run in out:
        for n in (2, 3):
            for i in range(0, max(len(run) - n + 1, 0)):
                g = run[i:i + n]
                if g not in grams and g not in out:
                    grams.append(g)
    # 长的先试（整段更像），短的后补；总量封顶，别把冷区扫一遍
    return (out + grams)[:14]


# ── 遗忘线用 ─────────────────────────────────────────────
# archive_candidates 已移除（2026-11-26 审计：零调用，冷区归档实际在 maintenance.py）。
