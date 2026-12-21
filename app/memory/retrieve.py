"""检索与召回。对应文档 7.3。

流程：关键词召回（逐字实词交集≥3，过滤问句自召回）→ FTS5 → 合并重排 → 原文窗口
→ 召回情节/情绪/画像/摘要/词典 → 供上下文组装。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

from .. import db
from ..core import tokenizer
from . import privacy

STOP_CHARS = set("的了是在我你他她它你们有和就不都这那个啊吗呢吧么哦呀嗯很都还挺也就再又还")

# FTS 分词时要丢掉的高频虚词（否则 OR 查询会被「我」「的」「什么」这类词带跑）
STOP_WORDS = {
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "自己", "什么", "怎么", "怎么样",
    "的", "了", "是", "在", "有", "和", "与", "就", "不", "都", "也", "还", "又", "再",
    "这", "那", "这个", "那个", "吗", "呢", "吧", "啊", "呀", "哦", "过", "着", "得", "地",
    "一个", "一下", "一直", "现在", "可以", "因为", "所以", "但是", "如果",
}

# 重排权重（文档 7.3：关键词命中 + 显著度 + 时间近）
# score = WEIGHT_KEYWORD × 关键词命中数 + WEIGHT_SALIENCE × 显著度 + WEIGHT_TIME × 时间近(归一化)
# 相关性是检索第一目的，故关键词命中权重最高；显著度次之；时间仅作兜底排序。
WEIGHT_KEYWORD = 3.0
WEIGHT_SALIENCE = 2.0
WEIGHT_TIME = 1.0


def _real_chars(text: str) -> set[str]:
    out: set[str] = set()
    for c in text:
        if c.isspace():
            continue
        if "a" <= c <= "z" or "A" <= c <= "Z" or c.isdigit():
            continue
        if c in STOP_CHARS:
            continue
        out.add(c)
    return out


def keyword_recall(session_id: str, query: str, top: int = 2) -> list[dict]:
    """关键词召回：问句与原文逐字实词交集≥3 即召回，过滤问句自召回。"""
    q_chars = _real_chars(query)
    if len(q_chars) < 2:
        return []
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, seq, role, content, time FROM messages "
        "WHERE session_id=? AND status='normal' AND role='user' ORDER BY seq DESC LIMIT 200",
        (session_id,),
    ).fetchall()
    hits = []
    for r in rows:
        if r["content"] == query:
            continue
        inter = q_chars & _real_chars(r["content"])
        if len(inter) >= 3:
            hits.append((len(inter), r))
    hits.sort(key=lambda x: -x[0])
    return [dict(r) for _, r in hits[:top]]


def fts_search(session_id: str, query: str, top: int = 10, cross: bool = False) -> list[dict]:
    """FTS5（jieba 预分词）检索，按相关度排序。

    cross=True 时跨会话搜（排除当前会话），用于「昨天聊过的书今天就不记得」——
    原来只在会话内检索，一开新会话就等于失忆。

    2026-11-28 修：原来把每个词都引号包起来用空格连接，FTS5 是**隐式 AND**，
    长问句要求每个词都出现——实测「你还记得我说过想养猫吗」「我最近在忙什么」
    这类自然问法命中数全是 0，等于搜索形同虚设。现在改成：
    去掉虚词/单字 → 用 OR 拉候选（sqlite 里 rank 仍按词频排序）→
    再用实义字交集过滤，既保证召回，又不把一堆虚词匹配的垃圾塞进上下文。
    """
    conn = db.get_conn()
    words = [w for w in tokenizer.tokenize(query).split() if w.strip()]
    core = [w for w in words if len(w) >= 2 and w not in STOP_WORDS]
    words = core or [w for w in words if len(w) >= 1]
    if not words:
        return []
    q = " OR ".join('"{}"'.format(w.replace('"', "")) for w in words)
    limit = max(int(top) * 6, 40)

    def _run(match: str) -> list:
        if cross:
            return conn.execute(
                "SELECT m.id, m.seq, m.role, m.content, m.time, m.session_id FROM messages_fts f "
                "JOIN messages m ON m.id = f.message_id "
                "WHERE f.messages_fts MATCH ? AND m.session_id<>? AND m.status='normal' "
                "ORDER BY rank LIMIT ?",
                (match, session_id, limit),
            ).fetchall()
        return conn.execute(
            "SELECT m.id, m.seq, m.role, m.content, m.time, m.session_id FROM messages_fts f "
            "JOIN messages m ON m.id = f.message_id "
            "WHERE f.messages_fts MATCH ? AND m.session_id=? AND m.status='normal' "
            "ORDER BY rank LIMIT ?",
            (match, session_id, limit),
        ).fetchall()

    try:
        rows = _run(q)
    except Exception:
        rows = []
    # jieba 有时把「多肉」拆成「多 肉」，FTS 索引里也是单字；整词 MATCH 会 0 命中。
    # 空结果时用实义单字 OR 兜一次，再由下面的实义字交集过滤挡噪音。
    if not rows:
        chars = [c for c in _real_chars(query) if c.isalnum() or "\u4e00" <= c <= "\u9fff"]
        chars = chars[:12]
        if chars:
            q2 = " OR ".join('"{}"'.format(c.replace('"', "")) for c in chars)
            try:
                rows = _run(q2)
            except Exception:
                rows = []
    if not rows:
        return []
    q_chars = _real_chars(query)
    need = min(2, len(q_chars))     # 「猫」这种单字查询只要求 1 个交集
    kept = []
    for r in rows:
        if q_chars and len(q_chars & _real_chars(r["content"] or "")) < need:
            continue          # 只靠虚词撞上的，不要
        kept.append(dict(r))
        if len(kept) >= top:
            break
    return kept


def build_windows(session_id: str, msgs: list[dict], before: int = 2, after: int = 2) -> list[dict]:
    """给命中消息补原文窗口（前后 N 条），返回带窗口的原文列表。"""
    if not msgs:
        return []
    conn = db.get_conn()
    # 命中可能来自别的会话（跨会话召回），窗口要按每条消息自己的 session 取，
    # 否则会拿当前会话的 seq 去另一段对话里截。
    groups: dict[str, list[int]] = {}
    for m in msgs:
        sid = m.get("session_id") or session_id
        groups.setdefault(sid, []).append(m["seq"])
    out: list[dict] = []
    for sid, seqs in groups.items():
        lo = max(1, min(seqs) - before)
        hi = max(seqs) + after
        rows = conn.execute(
            "SELECT seq, role, content, time FROM messages "
            "WHERE session_id=? AND status='normal' AND seq BETWEEN ? AND ? ORDER BY seq ASC",
            (sid, lo, hi),
        ).fetchall()
        out.extend(dict(r) for r in rows)
    return out


def retrieve_context(session_id: str, query: str, depth: str = "shallow",
                     explain: bool = False) -> dict:
    """检索主入口：返回上下文组装的各片段。

    explain=True 时额外返回 ``debug``：每路召回的分数、命中词和原因。
    这些字段只给诊断接口/日志用，不进入正常提示词。
    """
    kw = keyword_recall(session_id, query)
    fts = fts_search(session_id, query)
    # 当前会话抓不到东西（新开会话、或话题是隔天聊的）→ 去别的会话捞
    # 用户关掉「跨会话记忆」时就不捞，各会话自己记自己
    try:
        from .. import settings_store
        # K630：同一坑——字符串 "0" 用 bool() 解析是 True，关掉跨会话记忆仍会跨会话捞。
        cross_ok = settings_store.get_bool("memory.cross_session", True)
    except Exception:
        cross_ok = True
    if cross_ok and len(kw) + len(fts) < 2:
        _cross = fts_search(session_id, query, cross=True)
        # 2026-11-25：跨会话捞回的必须和当前话题有实义字重叠。FTS 用 jieba 分词，
        # 「是不是长大之后痛苦就不会停了」会靠虚词匹配到无关的「相亲」旧事，
        # 于是无关的评测对话里冒出真实旧记忆。没有实义交集的直接丢掉。
        _qchars = _real_chars(query)
        if _qchars:
            _cross = [m for m in _cross
                      if len(_qchars & _real_chars(m.get("content", ""))) >= 2]
        fts = fts + _cross
    # 合并去重
    merged: dict[int, dict] = {}
    for m in kw + fts:
        merged.setdefault(m["seq"], m)
    ranked = list(merged.values())
    # 重排：score = 3×关键词命中数 + 2×显著度 + 1×时间近(归一化)
    q_chars = _real_chars(query)
    latest_seq = max((m.get("seq", 0) for m in ranked), default=1)

    def _score(m: dict) -> float:
        inter = len(q_chars & _real_chars(m.get("content", "")))
        sal = _salience_of(session_id, m.get("seq", 0))
        time_factor = m.get("seq", 0) / max(latest_seq, 1)
        return WEIGHT_KEYWORD * inter + WEIGHT_SALIENCE * sal + WEIGHT_TIME * time_factor

    ranked.sort(key=_score, reverse=True)

    debug: dict = {}
    if explain:
        window_debug = []
        for m in ranked[:4]:
            inter = len(q_chars & _real_chars(m.get("content", "")))
            sal = _salience_of(session_id, m.get("seq", 0))
            time_factor = m.get("seq", 0) / max(latest_seq, 1)
            window_debug.append({
                "id": m.get("id"),
                "seq": m.get("seq"),
                "role": m.get("role"),
                "content": privacy.redact(m.get("content", "") or ""),
                "score": round(_score(m), 4),
                "keyword_hits": inter,
                "salience": round(float(sal or 0), 4),
                "time_factor": round(time_factor, 4),
                "why": f"关键词命中 {inter} 个实义字；显著度 {float(sal or 0):.2f}；时间权重 {time_factor:.2f}",
            })
        debug["windows"] = window_debug

    windows = build_windows(session_id, ranked[:4])
    trace: list[str] = []
    episodes = recall_episodes(session_id, query, depth=depth, trace_out=trace)
    emotions = recall_emotions(query=query)
    profiles = recall_profiles(query)
    summaries = recall_summaries(session_id, query=query, explain=explain)
    lexicon = recall_lexicon(query)
    if explain:
        debug["episodes"] = [
            {
                "what": privacy.redact(e.get("what", "") or ""),
                "tag": e.get("tag", ""),
                "salience": e.get("salience"),
                "zone": e.get("zone", ""),
                "weight": e.get("_w"),
                "from_cold": bool(e.get("from_cold")),
                "clue": e.get("clue", ""),
                "why": (
                    "章节摘要：按时间段整体回答"
                    if e.get("is_chapter")
                    else (
                        f"冷区线索召回：命中「{e.get('clue')}」"
                        if e.get("from_cold")
                        else f"事件召回：显著度 {float(e.get('salience') or 0):.2f}，标签「{e.get('tag') or '无'}」"
                    )
                ),
            }
            for e in (episodes or [])[:5]
        ]
        debug["summaries"] = [
            {"summary": privacy.redact(s.get("summary", "") or ""), **(s.get("_why") or {})}
            for s in (summaries or [])
        ]
        debug["profiles"] = [
            {"type": p.get("type"), "key": p.get("key"), "value": p.get("value"),
             "why": f"查询命中领域词「{p.get('key')}」"}
            for p in (profiles or [])
        ]
        debug["lexicon"] = {
            "terms": [{"term": t.get("term"), "meaning": t.get("meaning"), "why": "查询命中个人词典"}
                      for t in (lexicon or {}).get("terms", [])],
            "corrections": [{"phrase": c.get("user_phrase"), "corrected_to": c.get("corrected_to"),
                             "why": "查询命中意图纠错"}
                            for c in (lexicon or {}).get("corrections", [])],
        }
        debug["episode_trace"] = trace
    result = {
        "session_id": session_id,   # 「还没想通」那段按会话取，必须带出去
        "windows": windows,
        "episodes": episodes,
        "emotions": emotions,
        "profiles": profiles,
        "summaries": summaries,
        "lexicon": lexicon,
    }
    if explain:
        result["debug"] = debug
    return result


def _salience_of(session_id: str, seq: int) -> float:
    """取某条消息对应情节的显著度（无情节记 0）。"""
    conn = db.get_conn()
    row = conn.execute(
        "SELECT e.salience FROM episodes e JOIN messages m ON m.id = e.source_ids "
        "WHERE m.seq=? AND e.session_id=? AND e.status='active' LIMIT 1",
        (seq, session_id),
    ).fetchone()
    return row["salience"] if row else 0.0


def recall_episodes(session_id: str, query: str, top: int = 5,
                    depth: str = "shallow", trace_out: list[str] | None = None) -> list[dict]:
    """事件召回：走分级检索（ladder），失败回退旧逻辑。

    对应 `整合版\17`：先筛到 40 条以内，再排序取 3~5 条；
    depth="deep" 时放开时间窗与件数（只在"全面分析"时用）。

    2026-11-28：问的是"这段时间"（最近怎么样 / 今年干了什么）时，
    先给一条章节层的范围摘要，再补具体事件——原来这类问题只能靠
    碰运气命中某条情节，答案经常是空的。
    """
    chapter = None
    try:
        from . import chapters
        chapter = chapters.recall_chapter(query)
    except Exception as _exc:  # 章节层失败不影响主检索
        _log_exc('retrieve.chapters', _exc)

    items: list[dict] = []
    try:
        from . import ladder
        got = ladder.search(session_id, query, depth=depth)
        if isinstance(got, dict) and "items" in got:
            if trace_out is not None:
                trace_out.extend(got.get("trace") or [])
            # 空结果就是"没想起来"，不再回退到旧的乱捞逻辑——
            # 旧逻辑会按显著度把最近几条旧事硬塞进来（问什么都答那条晚饭）。
            items = _fold_threads(got.get("items") or [], query)
    except Exception as _exc:  # 只有"检索挂了"才回退旧逻辑；空结果不回退
        _log_exc('retrieve.py.L184', _exc)
        items = _fold_threads(_recall_episodes_legacy(session_id, query, top), query)
    if chapter:
        items = [chapter] + [i for i in items if (i.get("what") or "") != chapter.get("what")]
    return items[:max(top, 1)]


def _fold_threads(items: list[dict], query: str = "") -> list[dict]:
    """同一话题命中了多条情节 → 收成一条线程摘要（细节不丢，留在 thread 里）。"""
    if not items:
        return items
    try:
        from . import threads

        return threads.dedupe(threads.collapse(items, query))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('retrieve.py.threads', _exc)
        return items


def _recall_episodes_legacy(session_id: str, query: str, top: int = 5) -> list[dict]:
    """旧逻辑（v3 原版）：同标签优先 + 显著度 + 时间。保留作回退。"""
    from .tags import tag_of
    conn = db.get_conn()
    qtag = tag_of(query)
    rows = conn.execute(
        "SELECT id, who, what, salience, tag, when_time FROM episodes "
        "WHERE session_id=? AND status='active' AND zone='hot' "
        "AND (valid_until IS NULL OR valid_until>?) "
        "ORDER BY salience DESC, created_at DESC LIMIT 40",
        (session_id, _now_ms()),
    ).fetchall()
    items = [dict(r) for r in rows]

    def _rank(e: dict) -> float:
        same = 1.0 if (qtag and e.get("tag") == qtag) else 0.0
        return same * 2.0 + float(e.get("salience") or 0) + (e.get("when_time") or 0) / 1e14

    items.sort(key=_rank, reverse=True)
    items = items[:top]
    # 热区不够 2 条时，用"最像线索的那个实词"去冷区捞一次（冷区记忆不该消失，只是不主动提）
    if len(items) < 2:
        try:
            from .dream import recall_by_clue

            seen = {e.get("id") for e in items}
            for clue in _clues(query):
                got = recall_by_clue(session_id, clue).get("episodes") or []
                for g in got:
                    if g.get("id") not in seen:
                        g = dict(g)
                        g["from_cold"] = True
                        g["clue"] = clue
                        items.append(g)
                        seen.add(g["id"])
                if len(items) >= 2:
                    break
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('retrieve.py.L227', _exc)
    return items[:top]


def _clues(query: str) -> list[str]:
    """把问句拆成"像线索的实词"，长的优先。

    「你还记得我妈住院那事儿吗」→ 剥掉"你还记得/记得吗/那事儿"→ 剩下"我妈住院"，
    再退一步还有"我妈""住院"可以试；整句拿去 LIKE 是永远匹配不上的。
    """
    import re as _re

    q = str(query or "")
    for junk in ("你还记得", "你记不记得", "记不记得", "还记得", "记得吗", "还记得吗",
                 "那事儿", "那事", "那件事", "那个事儿", "那个事", "这事儿", "的事",
                 "我们之前", "之前", "上次", "以前", "刚才", "说的", "是不是", "有没有"):
        q = q.replace(junk, " ")
    out: list[str] = []
    for chunk in _re.findall(r"[\u4e00-\u9fa5]{2,}", q):
        if chunk not in out:
            out.append(chunk)
        # 长片段再拆两字窗口，给短线索一次机会
        if len(chunk) >= 4:
            for i in range(0, len(chunk) - 1, 2):
                piece = chunk[i:i + 2]
                if piece not in out:
                    out.append(piece)
    out.sort(key=len, reverse=True)
    return [c for c in out if 2 <= len(c) <= 8][:6]


def recall_emotions(top: int = 3, query: str = "") -> list[dict]:
    """情绪记忆（全局，单用户）。

    2026-11-25：原来无脑取最近 3 条，把无关的旧事（如"膝盖疼"）当"最近情绪"
    注入，导致聊"不舒服"时硬串到膝盖。改成：只保留和当前话题有实义字交集的
    trigger_text；没有一条相关就返回空（宁可不提旧事，也别串味）。
    """
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT emotion, intensity, trigger_text FROM emotion_memory "
        "ORDER BY created_at DESC LIMIT 12",
    ).fetchall()
    if not rows:
        return []
    qc = _real_chars(query)
    if not qc:
        return [dict(r) for r in rows[:top]]
    related = [r for r in rows if len(qc & _real_chars(r["trigger_text"] or "")) >= 2]
    return [dict(r) for r in (related or [])[:top]]


def recall_profiles(query: str = "") -> list[dict]:
    """画像短卡（全局，单用户）。

    2026-11-26 第一批优化：原来每轮无条件取全部 domain 频次卡
    （「其他491次」这类对当前对话几乎没用的东西也塞进提示词）。
    现在只在 query 命中某个领域词时才取那张卡，没命中就不取。
    """
    if not query:
        return []
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT type, key, value FROM profile_cards WHERE status='active' ORDER BY rowid"
    ).fetchall()
    qc = _real_chars(query)
    if not qc:
        return []
    # 领域卡有价值的前提是这一轮真的聊到那个领域；实义字重合才留
    out = []
    for r in rows:
        key = r["key"] or ""
        if len(qc & _real_chars(key)) >= 1 or key in query:
            out.append(dict(r))
    return out[:3]


def recall_summaries(session_id: str, top: int = 2, query: str = "",
                     explain: bool = False) -> list[dict]:
    """取摘要：话题相关优先 + 时效衰减 + 去重（2026-11-25 摘要治理）。

    原来只按 to_seq DESC 取最新 2 条——不看当前话题，也不管是不是 7 天前的旧事，
    于是无关的陈旧摘要常被塞进提示词。这里不删任何真实数据，只改"取哪两条"：
    ①先按实义字相关度打分；②越旧分越低；③内容高度相似的只留一条。
    """
    conn = db.get_conn()
    # 多取一些候选再筛（单 session 最多见过 71 条，取 16 条足够）
    rows = conn.execute(
        "SELECT summary, created_at FROM summaries WHERE session_id=? AND status='active' "
        "ORDER BY to_seq DESC LIMIT 16",
        (session_id,),
    ).fetchall()
    if not rows:
        return []
    qc = _real_chars(query)
    now = int(__import__("time").time() * 1000)
    DAY = 24 * 3600 * 1000

    def _score(r) -> float:
        sc = 0.0
        if qc:
            sc += 3.0 * len(qc & _real_chars(r["summary"] or ""))
        age_day = (now - (r["created_at"] or now)) / DAY
        # 7 天内不扣分；越旧线性衰减，30 天后不再给时效分
        sc += max(0.0, 2.0 - max(0.0, age_day - 7) / 12.0)
        return sc

    ranked = sorted(rows, key=_score, reverse=True)
    picked: list[dict] = []
    seen: list[set[str]] = []
    for r in ranked:
        s = r["summary"] or ""
        chars = _real_chars(s)
        # 去重：和已选摘要实义字重合超过 60% 视为同一件事
        if any(len(chars & prev) / max(1, len(chars | prev)) > 0.6 for prev in seen):
            continue
        item = {"summary": s}
        if explain:
            age_day = max(0.0, (now - (r["created_at"] or now)) / DAY)
            item["_why"] = {
                "score": round(_score(r), 4),
                "overlap": len(qc & chars),
                "age_days": round(age_day, 1),
                "why": f"与查询重合 {len(qc & chars)} 个实义字；{age_day:.1f} 天前；"
                       f"{'仍在时效窗口' if age_day <= 7 else '按时效衰减'}",
            }
        picked.append(item)
        seen.append(chars)
        if len(picked) >= top:
            break
    return picked


def recall_lexicon(query: str = "", top: int = 3) -> dict:
    """个人词典/纠错：只在 query 真的提到那个词时才带出来。

    2026-11-26 第一批优化：原来每轮无脑取 top3 词条+top3 纠错塞进提示词，
    哪怕这一轮完全没提那些词——纯浪费 token，还可能带偏话题。
    """
    empty = {"terms": [], "corrections": []}
    if not query:
        return empty
    conn = db.get_conn()
    terms = conn.execute(
        "SELECT term, meaning FROM user_lexicon WHERE status='active' ORDER BY occurrences DESC LIMIT ?",
        (top * 3,),
    ).fetchall()
    corr = conn.execute(
        "SELECT user_phrase, corrected_to FROM intent_corrections WHERE status='active' "
        "ORDER BY occurrences DESC LIMIT ?",
        (top * 3,),
    ).fetchall()
    hit_terms = [dict(r) for r in terms if r["term"] and r["term"] in query][:top]
    hit_corr = [dict(r) for r in corr if r["user_phrase"] and r["user_phrase"][:8] in query][:top]
    return {"terms": hit_terms, "corrections": hit_corr}


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)
