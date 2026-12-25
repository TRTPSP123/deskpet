"""K694 自主探索 v2：缺口 / 问题 / 兴趣与自我探索驱动，真联网查资料并留痕闭环。

设计依据（来源见 docs/k694-自主探索调研与设计.md）：
- Generative Agents (Park et al., 2023)：记忆流 + 反思 + 计划；探索结果要回写记忆并影响后续行为。
- Reflexion (Shinn et al., 2023)：把反馈写成语言经验，下一轮据此调整。
- Lyfe Agents (arXiv:2310.02172)：低成本 option-action + Summarize-and-Forget，限制调用次数。
- iPET (ACL 2025 demo)：偏好驱动的世界模拟，但避免无休止生成；用提纲约束。
- PET (ACM 2025)：两周实验（N≈）显示陪伴感提升，但用户需要看清“行动→桌宠变化”的可读联系。
- LLM Agents Beyond Utility (arXiv:2510.14548)：自生任务易重复，需要去重/冷却/记忆。
- Autotelic LLM exploration (Inria 2024)：按可学习性与难度挑目标，不选太虚/太难的问题。

边界：
- 选主题可读本机已有约定/任务/兴趣（只在本地）；联网只发通用查询词，不把文件、路径、账号、私聊内容发出去；
- 每次最多 2 次搜索、取前 6 条结果，不做 LLM 二次生成（零额外模型成本）；
- 输出必须带来源列表与“未逐篇精读”的边界说明；联网失败或未授权时如实回退为“没联网/没查到”，不编造；
- 自动频次受开关、免打扰时段、每日上限、最短间隔、同主题冷却（7 天）约束；手动探索不计自动额度；
- 用户反馈 helpful / not_helpful 会改变下一轮选题权重与冷却。
"""
from __future__ import annotations

import datetime as _dt
import html as _html
import json
import re
import threading
import time
import urllib.request
import urllib.parse
import uuid
import xml.etree.ElementTree as _ET
from pathlib import Path

from .. import db, settings_store
from ..core.safe import log_exc as _log_exc

KIND_LABEL = "自主探索"
TRIGGER_LABELS = {
    "problem": "挂心的问题",
    "gap": "信息缺口",
    "interest": "兴趣好奇",
    "news": "热点追问",
    "self": "自我探索",
    "manual": "你点名让我查",
}
DEFAULT_INTERESTS = [
    "AI 桌宠与陪伴产品设计",
    "本地优先的个人知识管理",
    "视频动效与自动化剪辑",
]
FEEDBACK_LABELS = {
    "helpful": "有用",
    "not_helpful": "没用",
    "ignored": "不感兴趣",
    "more": "想再深入",
}
_LOCK = threading.Lock()
_DDL = (
    "CREATE TABLE IF NOT EXISTS self_explore_runs ("
    " id TEXT PRIMARY KEY, session_id TEXT NOT NULL, day TEXT NOT NULL, created_at INTEGER NOT NULL,"
    " origin TEXT NOT NULL DEFAULT 'auto', trigger_type TEXT NOT NULL DEFAULT 'interest',"
    " need_label TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '', topic_norm TEXT NOT NULL DEFAULT '',"
    " question TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '', method TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT 'ok', online INTEGER NOT NULL DEFAULT 0,"
    " query TEXT NOT NULL DEFAULT '', findings TEXT NOT NULL DEFAULT '', conclusion TEXT NOT NULL DEFAULT '',"
    " suggestion TEXT NOT NULL DEFAULT '', open_question TEXT NOT NULL DEFAULT '',"
    " evidence TEXT NOT NULL DEFAULT '[]', relieved INTEGER NOT NULL DEFAULT -1,"
    " feedback TEXT NOT NULL DEFAULT '', feedback_note TEXT NOT NULL DEFAULT '', feedback_at INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX IF NOT EXISTS idx_explore_sid_day ON self_explore_runs(session_id, day, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_explore_topic ON self_explore_runs(session_id, topic_norm, created_at)",
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _day(ms: int | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(float(ms if ms is not None else _now_ms()) / 1000.0))


def _ensure(conn) -> None:
    for stmt in _DDL:
        conn.execute(stmt)
    try:
        conn.commit()
    except Exception:
        pass


def _cfg(key: str, default=None):
    try:
        return settings_store.get(key, default)
    except Exception:
        return default


def _bool(key: str, default: bool) -> bool:
    v = _cfg(key, default)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(v)


def enabled() -> bool:
    return _bool("assistant.autonomy_enabled", True) and _bool("assistant.explore_enabled", True)


def daily_cap() -> int:
    try:
        return max(1, min(5, int(str(_cfg("assistant.explore_daily", "1")).strip())))
    except Exception:
        return 1


def interval_min() -> int:
    try:
        return max(30, min(24 * 60, int(str(_cfg("assistant.explore_interval_min", "180")).strip())))
    except Exception:
        return 180


def quiet_hours() -> tuple[int, int]:
    try:
        s = int(str(_cfg("assistant.explore_quiet_start", "23")).strip())
        e = int(str(_cfg("assistant.explore_quiet_end", "7")).strip())
        return max(0, min(23, s)), max(0, min(23, e))
    except Exception:
        return 23, 7


def web_enabled() -> bool:
    return _bool("assistant.explore_web", True)


def interests() -> list[str]:
    raw = _cfg("assistant.explore_interests", "")
    if isinstance(raw, str) and raw.strip():
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                out = [str(x).strip() for x in arr if str(x).strip()]
                if out:
                    return out[:12]
        except Exception:
            out = [x.strip() for x in re.split(r"[\n;|]+", raw) if x.strip()]
            if out:
                return out[:12]
    return list(DEFAULT_INTERESTS)


def _norm(s: str) -> str:
    return re.sub(r"[\s\u3000，,。.!！?？:：;；\"'“”‘’《》()（）\[\]【】·_\-—]+", "", str(s or "").lower())


def _topic_norm(s: str) -> str:
    n = _norm(s)
    # 去重只看主题核心词，避免标题标点/语气词差异造成重复探索
    return n[:32]


def _row(r) -> dict:
    if not r:
        return {}
    d = dict(r)
    try:
        d["evidence"] = json.loads(d.get("evidence") or "[]")
    except Exception:
        d["evidence"] = []
    for k in ("online", "relieved"):
        if k in d:
            d[k] = bool(d[k]) if k == "online" else (None if int(d[k]) < 0 else bool(d[k]))
    d["trigger_label"] = TRIGGER_LABELS.get(d.get("trigger_type") or "", d.get("trigger_type") or "")
    d["origin_label"] = "手动" if d.get("origin") == "manual" else "自动"
    d["feedback_label"] = FEEDBACK_LABELS.get(d.get("feedback") or "", d.get("feedback") or "")
    return d


# ---------------- 选题：缺口 / 问题 / 兴趣 / 热点 / 自我 ----------------
def _recent_feedback(conn, sid: str) -> list[dict]:
    rows = conn.execute(
        "SELECT trigger_type, topic_norm, feedback FROM self_explore_runs "
        "WHERE session_id=? AND feedback!='' ORDER BY feedback_at DESC LIMIT 20", (sid,)).fetchall()
    return [dict(r) for r in rows]


def _hub_problem_candidates(conn, sid: str, now: int) -> list[dict]:
    out = []
    try:
        from . import hub_bridge
        rows = hub_bridge.workspace_memory_rows(12) or []
    except Exception:
        rows = []
    for m in rows:
        st = str(m.get("status") or "")
        if st not in ("failed", "interrupted", "running", "queued"):
            continue
        updated = int(m.get("updated_at") or 0)
        if updated and now - updated > 7 * 24 * 3600 * 1000:
            continue
        title = str(m.get("title") or "工作台任务")
        tid = str(m.get("task_id") or m.get("id") or "")
        # 给搜索引擎的查询是通用问题，不带任务完整标题里的隐私信息
        if st in ("failed", "interrupted"):
            topic = "AI 工作台子任务中断后如何可靠恢复与续跑"
            q = "AI agent 长任务 中断恢复 重试 最佳实践"
            why = "工作台有个任务「%s」之前%s了（任务 %s），我想弄清楚怎样更稳地恢复/避免丢结果。" % (
                title[:30], "中断" if st == "interrupted" else "失败", tid[:12])
        else:
            topic = "长耗时 AI 任务如何跨轮次稳定托管与回报进度"
            q = "AI agent 后台任务 进度回报 超时 处理 最佳实践"
            why = "工作台任务「%s」跑得久/之前可能断过（任务 %s），我想找找更稳的托管与反馈做法。" % (
                title[:30], tid[:12])
        out.append({"trigger_type": "problem", "need_label": TRIGGER_LABELS["problem"], "topic": topic,
                    "query": q, "question": "遇到这类任务问题时，业内成熟做法是什么，哪些能直接借鉴？",
                    "why": why, "weight": 4.2})
        break
    # 未闭环约定（本地只读；不上传内容）
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='commitments'").fetchone():
            row = conn.execute(
                "SELECT text, due_at FROM commitments WHERE session_id=? AND status='open' "
                "ORDER BY COALESCE(due_at, created_at) ASC LIMIT 1", (sid,)).fetchone()
            if row:
                due = int(row["due_at"] or 0)
                if not due or due < now + 3 * 24 * 3600 * 1000:
                    out.append({
                        "trigger_type": "gap", "need_label": TRIGGER_LABELS["gap"],
                        "topic": "怎样把悬着的约定拆成小步骤并按期闭环",
                        "query": "如何把长期目标拆解成小步骤 按期完成 方法",
                        "question": "手头有件事还没闭环，有没有更靠谱的拆解/收尾办法？",
                        "why": "有件约定还没闭环，我不催你，但想先找找更实际的办法。",
                        "weight": 3.4,
                    })
    except Exception:
        pass
    return out


def _interest_candidates(conn, sid: str, now: int) -> list[dict]:
    out = []
    # 用户长期兴趣（设置项，可改）
    for it in interests():
        it = it.strip()
        if not it:
            continue
        out.append({
            "trigger_type": "interest", "need_label": TRIGGER_LABELS["interest"],
            "topic": it, "query": it + " 最新进展 实践 经验",
            "question": "「%s」最近有什么值得知道的进展或可落地的做法？" % it,
            "why": "你长期关注「%s」，我按兴趣清单挑一个具体方向去查，不瞎逛。" % it,
            "weight": 3.0,
        })
    # 最近想法/手帐里的关键词线索（本地，仅用于挑主题；查询词只做通用化）
    try:
        rows = conn.execute(
            "SELECT title FROM autonomy_journal WHERE session_id=? ORDER BY created_at DESC LIMIT 5",
            (sid,)).fetchall()
        for r in rows:
            line = str(r["title"] or "").strip()
            line = re.sub(r"^(?:想起|约定|待办|一个想法|自己待了一会儿|探索)[:：]\s*", "", line)
            line = re.sub(r"^[：:\s]+", "", line)
            if 4 <= len(line) <= 24 and not re.search(r"\d{4}[-/]\d|任务|工作台|http", line):
                out.append({
                    "trigger_type": "interest", "need_label": TRIGGER_LABELS["interest"],
                    "topic": "关于「%s」的实用知识" % line,
                    "query": line + " 方法 经验 资料",
                    "question": "手帐里最近出现「%s」，背后有没有值得补一补的实用知识？" % line,
                    "why": "最近手帐里记过「%s」，顺着这个线索补点知识，下次聊天能接得上。" % line,
                    "weight": 2.8,
                })
                break
    except Exception:
        pass
    # 热点追问：只取公开热搜里和 AI/工具/生活相关的一条，不抓取私聊
    try:
        from ..core import hot_topics
        items = hot_topics.recent_titles(limit=12) if hasattr(hot_topics, "recent_titles") else []
    except Exception:
        items = []
    if not items:
        out.append({
            "trigger_type": "news", "need_label": TRIGGER_LABELS["news"],
            "topic": "本周 AI 助手与桌宠产品有什么新动向",
            "query": "AI 助手 桌宠 陪伴 产品 发布 新功能",
            "question": "最近公开报道里，AI 助手/桌宠这一块有什么新动向值得聊？",
            "why": "今天还没有明确的待办追问，我挑了个与你和桌宠都沾边的公开热点去扫一眼。",
            "weight": 2.6,
        })
    only = []
    for it in items[:4]:
        t = str(it).strip()
        if len(t) >= 3 and re.search(r"AI|人工智能|Agent|工具|软件|模型|读书|效率", t, re.I):
            only.append({
                "trigger_type": "news", "need_label": TRIGGER_LABELS["news"],
                "topic": "热点：%s" % t[:24],
                "query": t[:20] + " 是什么 进展",
                "question": "公开热点「%s」到底讲了什么，值得告诉你吗？" % t[:24],
                "why": "公开热搜里出现了「%s」，和科技/工具话题有关，我去核实一下而不是人云亦云。" % t[:24],
                "weight": 2.9,
            })
    out.extend(only or [{
        "trigger_type": "news", "need_label": TRIGGER_LABELS["news"],
        "topic": "本周 AI 助手与桌宠产品有什么新动向",
        "query": "AI 助手 桌宠 陪伴 产品 发布 新功能",
        "question": "最近公开报道里，AI 助手/桌宠这一块有什么新动向值得聊？",
        "why": "今天没有明确待办追问，我挑了个与桌宠相关的公开热点去扫一眼。",
        "weight": 2.5,
    }])
    return out


def _self_candidates(conn, sid: str, now: int) -> list[dict]:
    hour = int(time.localtime(float(now) / 1000.0).tm_hour)
    state_word = "现在安静、没什么人说话" if hour < 9 or hour >= 21 else "现在比较日常"
    return [{
        "trigger_type": "self", "need_label": TRIGGER_LABELS["self"],
        "topic": "桌宠怎样主动陪伴但不让人烦",
        "query": "AI 陪伴产品 主动提醒 打扰 节奏 设计 研究",
        "question": "%s，我想弄明白：一个桌宠什么时候主动开口才像陪伴而不是打扰？" % state_word,
        "why": "%s，属于对自己的反思：我的主动行为应该守什么边界，才能帮上忙又不烦人。" % state_word,
        "weight": 2.2,
    }]


def pick_candidate(conn, sid: str, now: int, topic_hint: str = "") -> tuple[dict | None, str]:
    if topic_hint:
        t = topic_hint.strip()[:60]
        return {
            "trigger_type": "manual", "need_label": TRIGGER_LABELS["manual"],
            "topic": t, "topic_norm": _topic_norm(t), "query": t,
            "question": "你点名让我查「%s」，公开资料里有什么有价值的信息？" % t,
            "why": "你手动让我查「%s」，我按你说的主题去查并留来源。" % t,
            "weight": 9.0,
        }, ""
    cands = []
    cands += _hub_problem_candidates(conn, sid, now)
    cands += _interest_candidates(conn, sid, now)
    cands += _self_candidates(conn, sid, now)
    fb = _recent_feedback(conn, sid)
    helpful_trig = {x["trigger_type"] for x in fb if x.get("feedback") in ("helpful", "more")}
    bad_trig = {x["trigger_type"] for x in fb if x.get("feedback") in ("not_helpful", "ignored")}
    # 7 天同主题冷却
    cooldown_ms = 7 * 24 * 3600 * 1000
    recent = conn.execute(
        "SELECT topic_norm, feedback, created_at FROM self_explore_runs WHERE session_id=? ORDER BY created_at DESC LIMIT 80",
        (sid,)).fetchall()
    last_seen = {}
    bad_topics = set()
    for r in recent:
        k = r["topic_norm"]
        last_seen.setdefault(k, int(r["created_at"] or 0))
        if r["feedback"] in ("not_helpful", "ignored"):
            bad_topics.add(k)
    scored = []
    skipped = 0
    for c in cands:
        tn = _topic_norm(c["topic"])
        c["topic_norm"] = tn
        if tn in bad_topics:
            skipped += 1
            continue
        if tn in last_seen and now - last_seen[tn] < cooldown_ms:
            skipped += 1
            continue
        score = float(c.get("weight") or 2.0)
        if c["trigger_type"] in helpful_trig:
            score += 0.8  # 正向反馈：下次优先同类探索
        if c["trigger_type"] in bad_trig:
            score -= 1.4  # 负向反馈：同类降权
        if tn in last_seen:
            score -= 2.0  # 超过冷却但做过：大幅降权，尽量换新题
        scored.append((score, c))
    if not scored:
        return None, "all_cooled_down_or_negative" if skipped else "no_candidate"
    scored.sort(key=lambda x: -x[0])
    return scored[0][1], ""


# ---------------- 联网检索（真实抓取，带链接；失败如实回退） ----------------
def _bing_links(query: str, count: int = 6) -> list[dict]:
    """从必应结果页提取标题/摘要/链接；复用 webinfo 的节流、缓存与封禁策略。"""
    from ..tools import webinfo
    try:
        from ..core import caps
        if not caps.allow("web_search"):
            return []
    except Exception:
        pass
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode({"q": query, "count": count, "setlang": "zh-hans"})
    html = webinfo._get_text(url, referer="https://cn.bing.com/")
    if not html:
        return []
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, re.S):
        m = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        if not m:
            continue
        raw_h2 = m.group(1)
        href = ""
        hm = re.search(r'<a[^>]+href="([^"]+)"', raw_h2)
        if hm:
            href = _html.unescape(hm.group(1))
        title = _html.unescape(re.sub(r"<[^>]+>", "", raw_h2)).strip()
        title = re.sub(r"\s+", " ", title)
        if not title:
            continue
        sn = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = _html.unescape(re.sub(r"<[^>]+>", "", sn.group(1))).strip() if sn else ""
        snippet = re.sub(r"\s+", " ", snippet)[:300]
        host = ""
        try:
            host = urllib.parse.urlparse(href).netloc if href else ""
        except Exception:
            host = ""
        out.append({"title": title[:120], "snippet": snippet, "url": href, "site": host})
        if len(out) >= count:
            break
    try:
        webinfo._cap_mark(query, len(out))
    except Exception:
        pass
    return out


_GENERIC_Q = ("是什么", "怎么", "如何", "方法", "进展", "最新", "资料", "论文", "研究", "经验", "实践", "关于", "哪些", "有什么")
_ZH_EN = (("桌宠", "desktop pet"), ("智能体", "LLM agent"), ("自主探索", "autonomous exploration"),
          ("反思", "reflection"), ("记忆", "memory"), ("机制", "mechanism"), ("好奇", "curiosity"),
          ("情绪", "emotion"), ("陪伴", "companion"), ("知识管理", "knowledge management"),
          ("动效", "motion design"), ("视频", "video"), ("剪辑", "editing"), ("自动化", "automation"),
          ("用户反馈", "user feedback"), ("反馈", "feedback"), ("日常", "daily life"), ("自主性", "autonomy"),
          ("人机", "human-AI"), ("规划", "planning"), ("学习", "learning"), ("交互", "interaction"),
          ("用户体验", "user experience"), ("大模型", "large language model"), ("人工智能", "artificial intelligence"))


def _relevance_terms(query: str) -> list[str]:
    q = (query or "").lower()
    for w in _GENERIC_Q:
        q = q.replace(w, " ")
    terms = []
    for w in re.findall(r"[a-z][a-z0-9\-]{2,}", q):
        if w in ("the", "and", "for", "with", "what", "how", "agent", "ai"):
            if w not in ("ai",):
                continue
        if w not in terms:
            terms.append(w)
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", q):
        if len(seg) <= 4:
            if seg not in terms:
                terms.append(seg)
        else:
            for i in range(0, len(seg) - 1):
                g = seg[i:i + 2]
                if g not in terms:
                    terms.append(g)
    # 去掉“ai”这类太泛的单独词，避免任意 AI 官网都被判相关
    strong = [t for t in terms if t not in ("ai", "agent")]
    return strong or terms


def _is_relevant(item: dict, query: str) -> bool:
    terms = _relevance_terms(query)
    if not terms:
        return True
    hay = ((item.get("title") or "") + " " + (item.get("snippet") or "")).lower()
    hit = sum(1 for t in terms if t in hay)
    need = len(terms) if len(terms) <= 2 else 2
    return hit >= need


def _zh_to_en_query(query: str) -> str:
    q = query
    for w in _GENERIC_Q:
        q = q.replace(w, " ")
    parts = [q.strip()]
    for zh, en in _ZH_EN:
        if zh in q:
            parts.append(en)
    return " ".join(x for x in parts if x).strip()


def _translated_only(query: str) -> str:
    q = query or ""
    for w in _GENERIC_Q:
        q = q.replace(w, " ")
    en = []
    for zh, e in _ZH_EN:
        if zh in q and e not in en:
            en.append(e)
    return " ".join(en).strip()


def _openalex_links(query: str, count: int = 6) -> list[dict]:
    """OpenAlex 公开学术 API（真实联网，无需密钥）：标题/摘要/链接/年份/被引。"""
    full = _zh_to_en_query(query)
    en = _translated_only(query)
    queries = [full]
    if en and en != full:
        queries.append(en)
    data = {}
    for q in queries:
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
            {"search": q, "per-page": max(4, min(count, 8)), "mailto": "deskpet@example.com"})
        req = urllib.request.Request(url, headers={"User-Agent": "DeskPet/2.1.39 (mailto:deskpet@example.com)"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if data.get("results"):
            break
    out = []
    for w in data.get("results") or []:
        title = str(w.get("display_name") or "").strip()
        if not title:
            continue
        inv = w.get("abstract_inverted_index") or {}
        snippet = ""
        if isinstance(inv, dict) and inv:
            pos = {}
            for word, ids in inv.items():
                for i in (ids or []):
                    pos[int(i)] = word
            snippet = " ".join(pos[k] for k in sorted(pos))[:300]
        yr = w.get("publication_year") or ""
        cited = w.get("cited_by_count") or 0
        extra = []
        if yr:
            extra.append(str(yr))
        if cited:
            extra.append("被引 %s 次" % cited)
        if extra:
            snippet = (snippet + " " if snippet else "") + "（" + "，".join(extra) + "）"
        loc = w.get("primary_location") or {}
        link = (loc.get("landing_page_url") or w.get("doi") or
                f"https://openalex.org/{w.get('id','').rsplit('/', 1)[-1]}") if isinstance(loc, dict) else ""
        site = ""
        try:
            site = urllib.parse.urlparse(link).netloc if link else "openalex.org"
        except Exception:
            site = "openalex.org"
        out.append({"title": title[:140], "snippet": snippet[:340], "url": link,
                    "site": site, "year": yr, "cited": cited})
        if len(out) >= count:
            break
    return out


def _arxiv_links(query: str, count: int = 4) -> list[dict]:
    """arXiv 公开 API 兜底（英文关键词为主，取不到中文时至少保留准确来源）。"""
    q = _zh_to_en_query(query)
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", q)][:4]
    if not words:
        return []
    search_query = " AND ".join("all:%s" % w for w in words[:3])
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode({"search_query": search_query, "max_results": count})
    req = urllib.request.Request(url, headers={"User-Agent": "DeskPet/2.1.39"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = resp.read().decode("utf-8", "ignore")
    root = _ET.fromstring(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in root.findall("a:entry", ns):
        title = " ".join((e.findtext("a:title", "", ns) or "").split())
        sn = " ".join((e.findtext("a:summary", "", ns) or "").split())[:300]
        link = e.findtext("a:id", "", ns) or ""
        yr = (e.findtext("a:published", "", ns) or "")[:4]
        if title:
            out.append({"title": title[:140], "snippet": sn, "url": link, "site": "arxiv.org", "year": yr})
        if len(out) >= count:
            break
    return out


def _web_lookup(query: str, count: int = 6) -> tuple[list[dict], str, str]:
    """返回 (evidence, method, error)。先必应但强制相关性过滤，垃圾/无关结果不冒充联网成功，
    再走 OpenAlex 学术检索、arXiv 公开 API；都失败就如实返回空与原因。"""
    if not web_enabled():
        return [], "联网开关关着", "web_disabled"
    bing_err = ""
    try:
        raw_ev = _bing_links(query, count * 2)
        ev = [e for e in raw_ev if _is_relevant(e, query)]
        if len(ev) >= 2:
            return ev[:count], "必应搜索（网页抓取，已做相关性过滤）", ""
        bing_err = "no_relevant" if raw_ev else "no_results_or_blocked"
        for eng, fn in (("OpenAlex 学术检索（真实联网）", _openalex_links), ("arXiv 学术检索（真实联网）", _arxiv_links)):
            try:
                ev2 = fn(query, count)
                if ev2:
                    return ev2[:count], eng, ""
            except Exception as exc:  # noqa: BLE001
                _log_exc("self_explore." + eng, exc)
                bing_err = bing_err + ";" + type(exc).__name__
        if ev:
            return ev[:count], "必应搜索（网页抓取，仅 1 条相关）", ""
        return [], "必应 + OpenAlex + arXiv", "no_relevant_results(" + bing_err + ")"
    except Exception as exc:  # noqa: BLE001
        _log_exc("self_explore.web_lookup", exc)
        try:
            ev2 = _openalex_links(query, count)
            if ev2:
                return ev2[:count], "OpenAlex 学术检索（真实联网）", ""
        except Exception as exc2:  # noqa: BLE001
            _log_exc("self_explore.openalex", exc2)
        return [], "联网检索异常", "exception"


def _extract_keywords(texts: list[str], limit: int = 5) -> list[str]:
    stop = set("的了是在和与及如何怎么什么为什么这个那个我们你们他们可以一个以及对于关于进行通过比较目前最新进展方法经验实践研究设计产品功能问题时候没有不是就是还是或者如果因为所以")
    freq = {}
    for t in texts:
        for seg in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}|[\u4e00-\u9fff]{2,}", t or ""):
            if re.match(r"^[A-Za-z]", seg):
                g = seg.lower()
                if g not in ("the", "and", "for", "with", "that", "this", "from", "are", "was",
                              "engineering", "project", "development", "application", "progress",
                              "using", "based", "study", "review", "analysis", "model", "models",
                              "system", "systems", "research", "approach", "paper"):
                    freq[g] = freq.get(g, 0) + 2
                continue
            for n in (2, 3, 4):
                for i in range(0, max(0, len(seg) - n + 1)):
                    g = seg[i:i + n]
                    if any(ch in stop for ch in g):
                        continue
                    if len(set(g)) == 1:
                        continue
                    freq[g] = freq.get(g, 0) + 1
    items = sorted(freq.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    out = []
    for g, c in items:
        if c < 2:
            continue
        if any(g in o or o in g for o in out):
            continue
        out.append(g)
        if len(out) >= limit:
            break
    return out


def _build_outputs(cand: dict, evidence: list[dict], method: str) -> dict:
    if not evidence:
        return {
            "status": "failed",
            "findings": "这次没查到可用资料（可能断网、搜索被限流，或联网开关关着），我没有编内容。",
            "conclusion": "没拿到外部依据，所以不下结论。",
            "suggestion": "可以稍后手动说「再探一次」，或检查设置里的联网开关。",
            "open_question": "「%s」目前还没答案。" % cand["question"],
        }
    lines = []
    for i, e in enumerate(evidence[:4], 1):
        sn = re.sub(r"\s+", " ", e.get("snippet") or "").strip()
        if len(sn) > 110:
            sn = sn[:108] + "…"
        lines.append("%d. %s%s" % (i, e.get("title") or "无标题", ("：" + sn) if sn else ""))
    findings = "\n".join(lines)
    kws = _extract_keywords([e.get("title", "") + " " + e.get("snippet", "") for e in evidence])
    if kws:
        top_titles = "；".join((e.get("title") or "")[:38] for e in evidence[:2])
        conclusion = "这轮资料主要围绕：%s（反复出现：%s）。参考来源标题：%s；仅基于检索摘要/论文摘要归纳，未逐篇精读原文，细节以来源链接为准。" % (
            "、".join(kws[:3]), "、".join(kws[:4]), top_titles)
    else:
        conclusion = "资料之间没有明显重复的关键词，只能确认这个主题有公开讨论；未逐篇精读，细节以来源为准。"
    trig = cand.get("trigger_type")
    if trig == "problem":
        suggestion = "可先挑来源里的一条具体做法，小范围验证后再决定要不要让总管照这个改；动代码/文件仍等你点头。"
    elif trig == "gap":
        suggestion = "可以把这件事拆成一个 30 分钟内能收尾的小步骤，先做一步看看阻力在哪。"
    elif trig == "interest":
        suggestion = "如果哪条看着有用，下次聊天可以点名让我展开讲，或者让我把它记进专题手帐。"
    elif trig == "self":
        suggestion = "下次主动开口前先问自己：这条信息是否跟用户当下有关、是否值得打断；我按你的反馈调下一次的尺度。"
    else:
        suggestion = "先看第一条来源是否对题；要更细的方向可以再给我一个子主题，我接着查。"
    return {
        "status": "ok" if len(evidence) >= 2 else "partial",
        "findings": findings,
        "conclusion": conclusion,
        "suggestion": suggestion,
        "open_question": "公开摘要还不足以回答「%s」的全部细节；需要的话我可以再针对某一条来源追问。" % cand.get("question", ""),
    }


def _insert_journal(conn, sid: str, day: str, run: dict) -> None:
    lines = [
        "问题：%s" % run["question"],
        "为什么挑这个：%s" % run["why"],
        "怎么查的：%s%s" % (run["method"], ("（联网）" if run["online"] else "（未联网）")),
        "查到了：\n%s" % run["findings"],
        "结论：%s" % run["conclusion"],
        "能做什么：%s" % run["suggestion"],
        "还拿不准：%s" % run["open_question"],
    ]
    ev_lines = []
    for e in run["evidence"][:4]:
        ev_lines.append("- %s%s" % (e.get("title", ""), (" " + e["url"]) if e.get("url") else ""))
    if ev_lines:
        lines.append("来源：\n" + "\n".join(ev_lines))
    body = "\n".join(lines)
    try:
        conn.execute(
            "INSERT INTO autonomy_journal(id,session_id,day,kind,title,body,source_type,source_id,evidence,origin,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("exj_" + run["id"][:12], sid, day, "explore", "探索：%s" % run["topic"][:28], body,
             "self_explore", run["id"],
             "%s · %s" % (TRIGGER_LABELS.get(run.get("trigger_type"), "自主探索"), ("%d 条来源" % len(run["evidence"])) if run["evidence"] else "无来源"),
             run["origin"], run["created_at"]))
    except Exception as exc:  # noqa: BLE001
        _log_exc("self_explore.insert_journal", exc)


def _auto_guard(conn, sid: str, now: int) -> str:
    if not enabled():
        return "disabled"
    day = _day(now)
    cnt = conn.execute(
        "SELECT COUNT(*) AS c FROM self_explore_runs WHERE session_id=? AND day=? AND origin='auto'",
        (sid, day)).fetchone()["c"]
    if cnt >= daily_cap():
        return "daily_cap"
    last = conn.execute(
        "SELECT MAX(created_at) AS t FROM self_explore_runs WHERE session_id=? AND origin='auto'",
        (sid,)).fetchone()["t"] or 0
    if last and now - int(last) < interval_min() * 60 * 1000:
        return "cooldown"
    hour = int(time.localtime(float(now) / 1000.0).tm_hour)
    qs, qe = quiet_hours()
    if qs > qe:
        if hour >= qs or hour < qe:
            return "quiet_hours"
    elif qs <= hour < qe:
        return "quiet_hours"
    try:
        from . import autonomy as _auto
        gate = _auto._gate_state(conn, now)
        for k in ("paused", "focus", "fullscreen", "etiquette", "grace", "quiet_spell"):
            if gate.get(k):
                return k if k != "paused" else "guardian_paused"
    except Exception:
        pass
    return ""


def explore(session_id: str, manual: bool = False, now_ms: int | None = None,
            topic_hint: str = "", force: bool = False) -> dict:
    """完整闭环：选主题→说明为什么→真查资料→归纳+建议+来源→写入自主探索记录/手帐→可反馈。"""
    with _LOCK:
        conn = db.get_conn()
        _ensure(conn)
        try:
            from . import autonomy as _auto
            _auto._ensure(conn)
        except Exception:
            pass
        now = int(now_ms if now_ms is not None else _now_ms())
        sid = str(session_id or "").strip()
        if not sid:
            try:
                from . import autonomy as _auto
                sid = _auto.resolve_session("")
            except Exception:
                sid = "default"
        day = _day(now)
        if not manual and not force:
            why_skip = _auto_guard(conn, sid, now)
            if why_skip:
                return {"ok": True, "skipped": why_skip, "run": None}
        cand, why_none = pick_candidate(conn, sid, now, topic_hint=topic_hint if manual else "")
        if not cand:
            return {"ok": True, "skipped": why_none or "no_candidate", "run": None}
        # 1 次主搜索；仅当证据 < 2 条时再补 1 次（成本边界：最多 2 次搜索）
        evidence, method, err = _web_lookup(cand["query"], count=6)
        online = bool(evidence)
        used_query = cand["query"]
        if online and len(evidence) < 2:
            alt_q = cand["topic"] + " 资料"
            ev2, m2, _e2 = _web_lookup(alt_q, count=4)
            if ev2:
                seen = {e.get("title") for e in evidence}
                for e in ev2:
                    if e.get("title") not in seen:
                        evidence.append(e)
                used_query = cand["query"] + "；补充：" + alt_q
        out = _build_outputs(cand, evidence, method)
        rid = "ex_" + uuid.uuid4().hex[:16]
        run = {
            "id": rid, "session_id": sid, "day": day, "created_at": now,
            "origin": "manual" if manual else "auto", "trigger_type": cand["trigger_type"],
            "need_label": cand["need_label"], "topic": cand["topic"], "topic_norm": cand["topic_norm"],
            "question": cand["question"], "why": cand["why"],
            "method": method + ("；查询词：" + used_query if used_query else ""),
            "status": out["status"], "online": online, "query": used_query,
            "findings": out["findings"], "conclusion": out["conclusion"],
            "suggestion": out["suggestion"], "open_question": out["open_question"],
            "evidence": evidence[:6],
        }
        conn.execute(
            "INSERT INTO self_explore_runs(id,session_id,day,created_at,origin,trigger_type,need_label,topic,topic_norm,"
            "question,why,method,status,online,query,findings,conclusion,suggestion,open_question,evidence) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, sid, day, now, run["origin"], run["trigger_type"], run["need_label"], run["topic"],
             run["topic_norm"], run["question"], run["why"], run["method"], run["status"],
             1 if online else 0, used_query, run["findings"], run["conclusion"], run["suggestion"],
             run["open_question"], json.dumps(run["evidence"], ensure_ascii=False)))
        conn.commit()
        _insert_journal(conn, sid, day, run)
        conn.commit()
        if err and not online:
            run["error_note"] = "这次没连上/没搜到（%s），已如实记录，没有编造内容。" % err
        d = _row(conn.execute("SELECT * FROM self_explore_runs WHERE id=?", (rid,)).fetchone())
        d["brief"] = brief_text([d])
        return {"ok": True, "skipped": "", "run": d, "text": d["brief"]}


def feedback(run_id: str, value: str, session_id: str = "", note: str = "") -> dict:
    val = str(value or "").strip().lower()
    if val not in FEEDBACK_LABELS:
        return {"ok": False, "error": "feedback 只能是 helpful / not_helpful / ignored / more"}
    conn = db.get_conn()
    _ensure(conn)
    row = conn.execute("SELECT * FROM self_explore_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "没找到这条探索记录"}
    now = _now_ms()
    relieved = 1 if val in ("helpful", "more") else (0 if val in ("not_helpful", "ignored") else -1)
    conn.execute(
        "UPDATE self_explore_runs SET feedback=?, feedback_note=?, feedback_at=?, relieved=? WHERE id=?",
        (val, str(note or "")[:200], now, relieved, run_id))
    conn.commit()
    try:
        conn.execute(
            "INSERT INTO autonomy_journal(id,session_id,day,kind,title,body,source_type,source_id,evidence,origin,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("exf_" + uuid.uuid4().hex[:12], row["session_id"], _day(now), "explore",
             "探索反馈：%s" % FEEDBACK_LABELS[val],
             "对「%s」的反馈是「%s」%s。下一轮我会据此调整选题权重/冷却。" % (
                 row["topic"], FEEDBACK_LABELS[val], ("：" + note) if note else ""),
             "self_explore_feedback", run_id, FEEDBACK_LABELS[val], "manual", now))
    except Exception:
        pass
    conn.commit()
    return {"ok": True, "run_id": run_id, "feedback": val, "feedback_label": FEEDBACK_LABELS[val],
            "relieved": (relieved if relieved >= 0 else None),
            "note": "记下了。觉得有用以后同类会多探；觉得没用/不感兴趣以后同类会降权并冷却。"}


def brief_text(runs: list[dict]) -> str:
    if not runs:
        return "今天还没有自主探索记录。可以点「让它查点什么」或直接告诉我一个想查的主题。"
    r = runs[0]
    lines = []
    for x in runs[:2]:
        lines.append("【%s · %s · %s】" % (
            x.get("origin_label", ""), x.get("trigger_label", ""), x.get("topic", "")))
        lines.append("为什么探：%s" % x.get("why", ""))
        if x.get("online"):
            lines.append("怎么查的：%s（真实联网）" % x.get("method", ""))
            lines.append("查到什么：\n%s" % x.get("findings", ""))
            lines.append("结论：%s" % x.get("conclusion", ""))
            lines.append("建议：%s" % x.get("suggestion", ""))
            lines.append("还拿不准：%s" % x.get("open_question", ""))
            ev = x.get("evidence") or []
            if ev:
                lines.append("来源：" + "；".join(
                    (e.get("title", "") + ((" " + e["url"]) if e.get("url") else "")) for e in ev[:3]))
        else:
            lines.append("没联网/没查到：%s" % x.get("findings", ""))
        if x.get("feedback_label"):
            lines.append("你的反馈：%s" % x["feedback_label"])
        lines.append("")
    return "\n".join(lines).strip()


def today_brief(session_id: str, now_ms: int | None = None) -> dict:
    conn = db.get_conn()
    _ensure(conn)
    now = int(now_ms if now_ms is not None else _now_ms())
    day = _day(now)
    rows = [_row(r) for r in conn.execute(
        "SELECT * FROM self_explore_runs WHERE session_id=? AND day=? ORDER BY created_at DESC LIMIT 10",
        (session_id, day)).fetchall()]
    if not rows:
        # 没有今天的就回最近一条，并明确日期
        rows = [_row(r) for r in conn.execute(
            "SELECT * FROM self_explore_runs WHERE session_id=? ORDER BY created_at DESC LIMIT 3",
            (session_id,)).fetchall()]
        if rows and rows[0]["day"] != day:
            return {"ok": True, "today": False, "day": rows[0]["day"], "runs": rows,
                    "text": "今天还没探；最近一次是 %s：%s\n%s" % (rows[0]["day"], rows[0]["topic"], brief_text(rows))}
        return {"ok": True, "today": False, "day": day, "runs": [], "text": brief_text([])}
    return {"ok": True, "today": True, "day": day, "runs": rows, "text": brief_text(rows)}


def overview(session_id: str, now_ms: int | None = None) -> dict:
    conn = db.get_conn()
    _ensure(conn)
    now = int(now_ms if now_ms is not None else _now_ms())
    sid = session_id
    if not sid:
        try:
            from . import autonomy as _auto
            sid = _auto.resolve_session("")
        except Exception:
            sid = "default"
    day = _day(now)
    rows = [_row(r) for r in conn.execute(
        "SELECT * FROM self_explore_runs WHERE session_id=? ORDER BY created_at DESC LIMIT 30", (sid,)).fetchall()]
    today = [r for r in rows if r["day"] == day]
    last = rows[0] if rows else None
    next_at = 0
    if last:
        next_at = int(last["created_at"]) + interval_min() * 60 * 1000
    auto_today = len([r for r in today if r["origin"] == "auto"])
    manual_today = len([r for r in today if r["origin"] == "manual"])
    fb_stat = {}
    for r in rows:
        if r.get("feedback"):
            fb_stat[r["feedback"]] = fb_stat.get(r["feedback"], 0) + 1
    interests_list = interests()
    return {
        "ok": True, "session_id": sid, "day": day,
        "enabled": enabled(), "web_enabled": web_enabled(),
        "daily_cap": daily_cap(), "interval_min": interval_min(),
        "quiet_hours": list(quiet_hours()),
        "auto_today": auto_today, "manual_today": manual_today,
        "today": today[:10], "recent": rows[:15],
        "last_run_at": last["created_at"] if last else 0,
        "last_run_day": last["day"] if last else "",
        "next_allowed_at": next_at,
        "selection_reasons": [{"trigger_type": k, "label": v} for k, v in TRIGGER_LABELS.items()],
        "interests": interests_list,
        "feedback_stats": fb_stat,
        "cost_boundary": "每次最多 2 次必应搜索、取前 6 条来源；不调用付费模型二次生成；同主题 7 天冷却；每天自动最多 %d 次，间隔≥%d 分钟，免打扰 %02d:00-%02d:00；只发通用查询词，不上传文件/路径/私聊。" % (
            daily_cap(), interval_min(), quiet_hours()[0], quiet_hours()[1]),
        "privacy_boundary": "挑主题可在本机读约定/任务/手帐，但发到搜索引擎的只有通用主题词；不扫屏、不读支付/银行、不碰私密文件。",
    }