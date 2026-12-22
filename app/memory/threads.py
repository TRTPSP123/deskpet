"""记忆线程层（2026-11-28）：把零散情节聚成"线"，几十件事压成一句。

问题：情节层是一条条短句（实测均值 12 字，98 条 active），一周能长几十条。
到几百上千条时，"取哪 5 条塞进上下文"就变成了抽签——同一件事散在七八条里，
模型要么重复说、要么漏说，还占 token。

做法（对齐 H-MEM / LightMem / GAM 的分层索引思路，但不引入向量库）：
- 情节 episode：原始证据，永不丢，id 保留；
- 线程 thread：同一话题的情节聚成一条，带编号、件数、时间跨度、一句摘要；
- 检索时先命中线程就返回**摘要+件数**，需要细节再从 thread 里展开原文。

聚类是确定性的（标签 + 中文二元组 Jaccard + 时间邻近），不靠大模型，
所以快、可重复、零成本；摘要默认用抽取式，可选接模型润色。
"""
from __future__ import annotations

import json
import time
import uuid

from .. import db
from ..core import tokenizer

SIM_THRESHOLD = 0.28          # 二元组 Jaccard 到这条线就并进来
MIN_SHARED_GRAMS = 2          # 至少共享 2 个二元组才并（防止"昨天"这种词串起不相干的事）
MAX_THREADS = 60              # 线太多等于没聚，超了就并到最近的一条
MAX_THREAD_SIZE = 8           # 一条线最多收 8 件；满了另起一条"续"，不无限膨胀
SINGLETON_KEEP = 0.85         # 只有一条且显著度低于此值时不成线
SUMMARY_MAX = 180             # 摘要长度上限（字）
# 摘要里不优先选"纠正/语气"这类无信息量的句子
_META_START = ("你理解错", "我刚说", "我说的是", "不是那个意思", "你听错", "我指的不是")

# 标签里不要出现的时间词/数字（"今年·28"这种标签等于没说）
_LABEL_NOISE = {
    "今年", "今天", "昨天", "明天", "前天", "后天", "上周末", "上周", "本周", "这周", "下周",
    "上午", "下午", "晚上", "凌晨", "最近", "那天", "当时", "刚才", "现在", "目前",
    "月底", "月初", "年初", "年底", "明年", "去年", "前年", "一直", "已经", "其实",
    "有点", "比较", "特别", "非常", "真的", "觉得", "感觉", "知道", "记得", "说过",
    # 打招呼/口语碎片：不留神就会变成"你好·我养""个剧·那部"这种线名
    "你好", "我养", "那部", "个剧", "这部", "一部", "这个", "那个", "看了", "三遍",
}

# 判断"同一条线"时不算主题的词：时间、方位、口头语。两件不相干的事只共享
# "上上周末"也会被并到一起（实测南京那条线里混进了"去青岛"）。
_TOPIC_NOISE = _LABEL_NOISE | {
    "上上周末", "周末", "这周末", "下周末", "这半年", "上半年", "下半年",
    "时候", "有时", "平时", "最近", "后来", "以后", "之前", "当时",
    "这边", "那边", "这里", "那里", "一趟", "一次", "一下", "一点", "有点",
    "东西", "事情", "事儿", "朋友", "一起", "自己", "别人", "大家",
}

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS memory_threads(
      id TEXT PRIMARY KEY,
      label TEXT,
      tag TEXT,
      size INTEGER DEFAULT 0,
      salience REAL DEFAULT 0,
      summary TEXT,
      summary_mode TEXT DEFAULT 'auto',
      first_time INTEGER DEFAULT 0,
      last_time INTEGER DEFAULT 0,
      created_at INTEGER DEFAULT 0,
      updated_at INTEGER DEFAULT 0,
      status TEXT DEFAULT 'active'
    )
    """,
    "CREATE TABLE IF NOT EXISTS episode_threads(episode_id TEXT PRIMARY KEY, thread_id TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_threads_status ON memory_threads(status, last_time)",
)


def _now() -> int:
    return int(time.time() * 1000)


def ensure_table(conn=None) -> None:
    c = conn or db.get_conn()
    with db._lock:
        for sql in _DDL:
            c.execute(sql)
        c.commit()


def _bigrams(text: str) -> set[str]:
    t = "".join(ch for ch in (text or "") if not ch.isspace())
    # 时间/方位/口头语先摘掉：不然"上上周末去了趟南京"和"上上周末去了趟青岛"
    # 会靠"上上周末+去了"两个二元组并成一条线（真库踩过一次）
    for w in _TOPIC_NOISE:
        if w in t:
            t = t.replace(w, "")
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else set()


def _keywords(text: str, n: int = 3) -> list[str]:
    from .retrieve import STOP_WORDS

    words = [w for w in tokenizer.tokenize(text or "").split() if w.strip()]
    keep = [w for w in words if len(w) >= 2 and w not in STOP_WORDS]
    keep.sort(key=lambda w: -len(w))
    out: list[str] = []
    for w in keep:
        if w not in out:
            out.append(w)
        if len(out) >= n:
            break
    return out


def _summary(eps: list[dict], label: str, total: int | None = None) -> str:
    """抽取式摘要：按显著度+时间挑前 3 条，压成一句话。"""
    clean = [e for e in eps if (e.get("what") or "").strip()]
    # "你理解错了我说的不是成都"这种纠正句信息量为零，排到后面再取
    plain = [e for e in clean if not (e.get("what") or "").lstrip().startswith(_META_START)]
    pool = plain or clean
    picked: list[dict] = []
    for e in sorted(pool, key=lambda x: (-(x.get("salience") or 0), -(x.get("when_time") or 0))):
        g = _bigrams(e.get("what") or "")
        # 同一句话被记了三四遍（用户重复说/抽取重复），摘要里只留一条
        dup = False
        for k in picked:
            kg = _bigrams(k.get("what") or "")
            if g and kg and len(g & kg) / len(g | kg) >= 0.72:
                dup = True
                break
        if dup:
            continue
        picked.append(e)
        if len(picked) >= 3:
            break
    bits = [(e.get("what") or "").strip("。 ") for e in picked if (e.get("what") or "").strip()]
    if not bits:
        return ""
    body = "；".join(bits)
    head = f"关于{label}：" if label else ""
    n = total or len(eps)
    tail = f"（共 {n} 件）" if n <= len(eps) else f"（共 {n} 件，先记 %d 件要紧的）" % len(eps)
    s = head + body + tail
    if len(s) > SUMMARY_MAX:
        s = s[: SUMMARY_MAX - 1] + "…"
    return s


def _label_of(members: list[dict], tag: str) -> str:
    """标签：同 tag 占多数就用 tag，否则用出现最多的实词。"""
    if tag:
        n = sum(1 for m in members if (m.get("tag") or "") == tag)
        if n >= max(2, int(len(members) * 0.6)):
            return tag
    from collections import Counter

    cnt: Counter = Counter()
    for m in members:
        for w in _keywords(m.get("what") or "", 6):
            if w in _LABEL_NOISE or w.isdigit():
                continue
            cnt[w] += 1
    top = [w for w, c in cnt.most_common(3) if c >= 2] or [w for w, _ in cnt.most_common(2)]
    return "·".join(top[:2]) if top else (tag or "杂事")


def _centroid_of(g: dict) -> set[str]:
    """组的"重心"＝在组内至少一半成员里出现的二元组。

    以前是拿"全组词袋的并集"比，A 连 B、B 连 C 就会串成一条 21 件的大杂烩
    （实测"长沙·成都"把膝盖疼、副业客户、做梦全串进来了）。改成重心后，
    只有跟**多数成员**都对得上的才进线，串不成链。
    """
    n = len(g["members"])
    if n == 1:
        return set(g["grams"])
    floor = max(MIN_SHARED_GRAMS, (n + 1) // 2)
    return {w for w, c in g["counts"].items() if c >= floor}


def _group_topics(g: dict) -> set[str]:
    """组里过半成员都提到的实义词（≥2 字，去停用词和时间词）。

    只共享"青岛"一个二元组的两句话，按二元组算相似度是不够的（1 个交集
    过不了 MIN_SHARED_GRAMS=2），于是同城的十几件事会碎成好几条线。
    这里补一个词级视角：过半成员都提到同一个实义词，就算同一条线。
    时间词（上上周末/最近/今天）不算——"上上周末去了趟南京"和"上上周末
    去了趟青岛"共享的只有时间，不能因此并成一条。
    """
    from .retrieve import STOP_WORDS

    n = len(g["members"])
    if n < 2:
        return set()
    floor = (n + 1) // 2
    cnt: dict[str, int] = {}
    for m in g["members"]:
        words = {w for w in tokenizer.tokenize(m.get("what") or "").split()
                 if len(w) >= 2 and w not in STOP_WORDS and w not in _TOPIC_NOISE}
        for w in words:
            cnt[w] = cnt.get(w, 0) + 1
    return {w for w, c in cnt.items() if c >= floor}


def _absorb(a: dict, b: dict) -> None:
    a["members"].extend(b["members"])
    a["grams"] |= b["grams"]
    for w, c in b["counts"].items():
        a["counts"][w] = a["counts"].get(w, 0) + c
    if not a["tag"]:
        a["tag"] = b["tag"]


def _merge_groups(groups: list[dict]) -> list[dict]:
    """第二轮：把"同族但第一轮没并上"的线合起来。

    时间顺序聚类有个副作用：先出现的两条并了，后面语义相同的第三条
    却对不上新组的重心（我爸身体：怎么样+怎么了 并了，"到底如何"掉在外面）。
    这里按线重心再做一次合并：共享 ≥2 个二元组且相似度 ≥0.20，或者两组
    过半成员都提到同一个实义词（只共享"青岛"一个词的碎块）。合并后不超过 8 件。
    """
    changed = True
    while changed:
        changed = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                a, b = groups[i], groups[j]
                if len(a["members"]) + len(b["members"]) > MAX_THREAD_SIZE:
                    continue
                if a["tag"] and b["tag"] and a["tag"] != b["tag"]:
                    continue
                ca, cb = _centroid_of(a), _centroid_of(b)
                inter = ca & cb
                shared_topic = bool(_group_topics(a) & _group_topics(b))
                if len(inter) < MIN_SHARED_GRAMS:
                    # 只共享一个词（"青岛"）的同族碎块：过半成员都提到
                    # 同一个实义词才放宽。tag 不能当条件——真库里 tag 有脏数据
                    if not shared_topic:
                        continue
                else:
                    union = ca | cb
                    if not union or len(inter) / len(union) < 0.20:
                        # 二元组够，但只是勉强沾边时，仍要求同实义词
                        if not shared_topic:
                            continue
                _absorb(a, b)
                del groups[j]
                changed = True
                break
            if changed:
                break
    return groups       # {label, tag, members, grams, counts}


def rebuild() -> dict:
    """全量重建线程。量级是"千条情节"以内，一次几十毫秒，可以每次启动/每天跑。"""
    conn = db.get_conn()
    ensure_table(conn)
    rows = conn.execute(
        "SELECT id, what, tag, when_time, salience, facets FROM episodes "
        "WHERE status='active'"
    ).fetchall()
    eps = [dict(r) for r in rows if (r["what"] or "").strip()]
    eps.sort(key=lambda e: e.get("when_time") or 0)

    groups: list[dict] = []       # {label, tag, members, grams, counts}
    for e in eps:
        tag = (e.get("tag") or "").strip()
        text = e.get("what") or ""
        grams = _bigrams(text)
        best, best_sim = None, 0.0
        for g in groups:
            if len(g["members"]) >= MAX_THREAD_SIZE:
                continue                      # 满了另起一条，不让一条线无限膨胀
            cent = _centroid_of(g)
            shared = len(grams & cent)
            if shared < min(MIN_SHARED_GRAMS, len(cent), len(grams)):
                continue                      # 字面核心对不上，别硬并
            union = grams | cent
            sim = shared / len(union) if union else 0.0
            # 只按字面聚，不按 tag 硬捆：实测 tag 层有脏数据（电视剧被标成"感情"），
            # 按 tag 合会把不相干的事捆成一条线，摘要直接跑偏。
            if tag and g["tag"] == tag:
                sim += 0.06
            if sim > best_sim:
                best, best_sim = g, sim
        if best and best_sim >= SIM_THRESHOLD:
            best["members"].append(e)
            best["grams"] |= grams
            for w in grams:
                best["counts"][w] = best["counts"].get(w, 0) + 1
            if tag and not best["tag"]:
                best["tag"] = tag
        else:
            words = _keywords(text)
            groups.append({
                "label": ("·".join(words[:2]) if words else (tag or "杂事")),
                "tag": tag,
                "members": [e],
                "grams": grams,
                "counts": {w: 1 for w in grams},
            })

    # 第二轮：同族但第一次没并上的线合起来（时间顺序留下的碎块）
    groups = _merge_groups(groups)

    # 线太多了：保留最要紧的 60 条，剩下的不强行合并（合并只会造出大杂烩），
    # 它们仍在情节层按单条被召回，只是暂时没有线程摘要。
    if len(groups) > MAX_THREADS:
        groups.sort(key=lambda g: (-sum((m.get("salience") or 0) for m in g["members"]), -len(g["members"])))
        groups = groups[:MAX_THREADS]

    ts = _now()
    with db._lock:
        conn.execute("DELETE FROM episode_threads")
        conn.execute("UPDATE memory_threads SET status='archived', updated_at=?", (ts,))
        made = merged = 0
        used_labels: dict[str, int] = {}
        for g in groups:
            members = g["members"]
            if len(members) < 2:
                continue                       # 只有一件的"线"等于复制粘贴，不成线更干净
            total = len(members)
            kept_members = sorted(
                members, key=lambda m: (-(m.get("salience") or 0), -(m.get("when_time") or 0))
            )[:MAX_THREAD_SIZE]
            tid = "th_" + uuid.uuid4().hex[:10]
            times = [m.get("when_time") or 0 for m in kept_members]
            label = _label_of(kept_members, g["tag"])
            # 同名的线（"家庭"×3）会让用户分不清是哪一段，加序号区分
            n = used_labels.get(label, 0) + 1
            used_labels[label] = n
            if n > 1:
                label = f"{label}（{n}）"
            summ = _summary(kept_members, label, total=total)
            conn.execute(
                "INSERT OR REPLACE INTO memory_threads"
                "(id,label,tag,size,salience,summary,summary_mode,first_time,last_time,created_at,updated_at,status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,'active')",
                (tid, label, g["tag"] or "", total,
                 max((m.get("salience") or 0) for m in kept_members), summ, "auto",
                 min(times), max(times), ts, ts),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO episode_threads(episode_id, thread_id) VALUES(?,?)",
                [(m["id"], tid) for m in kept_members],
            )
            made += 1
            merged += len(kept_members)
        conn.commit()
    try:
        from .. import settings_store
        settings_store.set("threads.fingerprint", fingerprint())
    except Exception:
        pass
    return {"threads": made, "episodes_folded": merged, "episodes_total": len(eps)}


_POLISH_PROMPT = (
    "你在帮一个人整理自己的记忆。下面是一条记忆线里的几件事（都是他自己说过的话）。"
    "请用一句不超过 40 字的中文概括这条线，只写这些事共同指向的内容；"
    "不得添加任何没有提到的信息，不得评价，不得用第一人称。只输出这一句，不要解释。"
)


def _clean_polish(text: str) -> str:
    t = (text or "").strip().replace("\r", "").replace("\n", " ")
    t = t.strip("「」“”\"'《》 ")
    # 模型没接上/降级时的兜底话，不能写进摘要
    bad = ("兜底", "大模型调用失败", "我在的，你刚说", "作为AI", "无法", "抱歉")
    if not t or any(b in t for b in bad):
        return ""
    t = t.split("。")[0].strip()
    if len(t) > 60:
        t = t[:59] + "…"
    return t


def polish(limit: int = 6) -> dict:
    """给线程摘要做一次模型润色（2026-11-28）。

    抽取式摘要够真，但生硬（"关于我爸：我爸身体到底如何；还有我爸身体不太好…"）。
    每晚最多润 6 条，失败就保留抽取式——模型挂了不该让记忆消失。
    """
    from ..llm import client

    conn = db.get_conn()
    done = skipped = 0
    try:
        rows = conn.execute(
            "SELECT id, label, summary, size FROM memory_threads "
            "WHERE status='active' AND summary_mode='auto' AND size>=2 "
            "ORDER BY size DESC, last_time DESC LIMIT ?", (int(limit),)
        ).fetchall()
    except Exception:
        return {"polished": 0, "skipped": 0}
    for r in rows:
        try:
            mem = conn.execute(
                "SELECT e.what FROM episode_threads et JOIN episodes e ON e.id=et.episode_id "
                "WHERE et.thread_id=? ORDER BY e.salience DESC LIMIT 8", (r["id"],)
            ).fetchall()
            whats = [m["what"] for m in mem if (m["what"] or "").strip()]
            if len(whats) < 2:
                skipped += 1
                continue
            user = "线名：" + (r["label"] or "") + "\n事件：\n" + "\n".join("- " + w for w in whats)
            reply = client.chat([
                {"role": "system", "content": _POLISH_PROMPT},
                {"role": "user", "content": user},
            ])
            txt = _clean_polish(reply)
            if not txt:
                skipped += 1
                continue
            with db._lock:
                conn.execute(
                    "UPDATE memory_threads SET summary=?, summary_mode='llm', updated_at=? WHERE id=?",
                    (txt, _now(), r["id"]),
                )
                conn.commit()
            done += 1
        except Exception:
            skipped += 1
    return {"polished": done, "skipped": skipped}


def fingerprint() -> str:
    """情节层的"指纹"：条数 + 最大 rowid。变了才需要重建线程。"""
    try:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT COUNT(*) c, MAX(rowid) m FROM episodes WHERE status='active'"
        ).fetchone()
        return f"{row['c']}:{row['m']}"
    except Exception:
        return ""


_last_check = 0


def ensure_fresh(max_age_ms: int = 24 * 3600 * 1000) -> None:
    """线程表空了、超过一天没重建，或情节层指纹变了，就顺手重建一次。"""
    global _last_check
    now = _now()
    if now - _last_check < 60_000:
        return
    _last_check = now
    try:
        conn = db.get_conn()
        ensure_table(conn)
        n = conn.execute("SELECT COUNT(*) FROM memory_threads WHERE status='active'").fetchone()[0]
        last = conn.execute("SELECT MAX(updated_at) FROM memory_threads").fetchone()[0] or 0
        eps = conn.execute("SELECT COUNT(*) FROM episodes WHERE status='active'").fetchone()[0]
        current_fp = fingerprint()
        try:
            from .. import settings_store
            stored_fp = settings_store.get("threads.fingerprint", "") or ""
        except Exception:
            stored_fp = ""
        stale_fp = bool(stored_fp) and stored_fp != current_fp
        if stale_fp:
            rebuild()
        elif n == 0 or now - last > max_age_ms:
            if eps >= 4:
                rebuild()
        elif n > 0 and not stored_fp:
            try:
                settings_store.set("threads.fingerprint", current_fp)
            except Exception:
                pass
    except Exception:
        pass


def lookup(episode_ids: list[str]) -> dict[str, dict]:
    """episode_id → 线程摘要行。"""
    ids = [i for i in episode_ids if i]
    if not ids:
        return {}
    conn = db.get_conn()
    try:
        ensure_fresh()
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            "SELECT et.episode_id, t.id, t.label, t.size, t.salience, t.summary, t.first_time, t.last_time "
            f"FROM episode_threads et JOIN memory_threads t ON t.id=et.thread_id "
            f"WHERE et.episode_id IN ({placeholders}) AND t.status='active'",
            ids,
        ).fetchall()
    except Exception:
        return {}
    return {r["episode_id"]: dict(r) for r in rows}


def collapse(items: list[dict], query: str = "") -> list[dict]:
    """把"同一线程命中多条"的情况压成一条线程摘要。

    只有线程本身和查询沾边（实义字交集 ≥2）才折叠——否则会出现
    "问青岛却塞进来一条家庭摘要"这种串线，比不折叠更糟。
    """
    if not items:
        return items
    try:
        maps = lookup([i.get("id") for i in items])
    except Exception:
        return items
    if not maps:
        return items
    q_chars = _qchars(query)

    buckets: dict[str, list[int]] = {}
    for idx, it in enumerate(items):
        tid = (maps.get(it.get("id")) or {}).get("id")
        if tid:
            buckets.setdefault(tid, []).append(idx)
    multi = {tid: idxs for tid, idxs in buckets.items() if len(idxs) >= 2}
    if not multi:
        return items

    out: list[dict] = []
    dropped: set[int] = set()
    for tid, idxs in multi.items():
        head = maps[items[idxs[0]]["id"]]
        if q_chars:
            pool = (head.get("summary") or "") + (head.get("label") or "")
            if len(q_chars & _qchars(pool)) < 2:
                continue                    # 这条线和本次问的没关系，别硬塞
        best = max(idxs, key=lambda i: float(items[i].get("salience") or 0))
        # keywords 只给"选哪条记忆"用，不直接进提示词：模型润色后的摘要
        # 可能把"我爸"写成"父亲"，字面选记忆时会选不中，靠原始情节兜住
        _ev = " ".join((items[i].get("what") or "") for i in idxs)[:220]
        # 摘要给"这条线是什么"，details 给"具体记得哪两件"——只给摘要时，
        # 用户问"我爸身体到底怎么样"，模型只能答"记不清具体"，等于白记
        _details: list[str] = []
        for i in idxs:
            w = (items[i].get("what") or "").strip("。 ")
            if w and w not in _details and len(_details) < 2:
                _details.append(w[:28])
        out.append({
            "id": "thread:" + tid,
            "what": head.get("summary") or "",
            "tag": head.get("label") or "",
            "keywords": _ev,
            "details": "；".join(_details),
            "salience": float(head.get("salience") or 0),
            "when_time": head.get("last_time") or 0,
            "thread_ids": [items[i].get("id") for i in idxs],
            "thread_size": head.get("size") or len(idxs),
            "is_thread": True,
            "_rank": best,
        })
        dropped |= set(idxs)
    for idx, it in enumerate(items):
        if idx not in dropped:
            out.append(it)
    out.sort(key=lambda e: 0 if e.get("is_thread") else 1)
    for e in out:
        e.pop("_rank", None)
    return out


def dedupe(items: list[dict], threshold: float = 0.72) -> list[dict]:
    """召回结果里"几乎同一句话"的重复条目只留一条（同一件事被记了 3 遍的情况）。"""
    out: list[dict] = []
    for it in items:
        if it.get("is_thread"):
            out.append(it)
            continue
        g = _bigrams(it.get("what") or "")
        dup = False
        for k in out:
            if k.get("is_thread"):
                continue
            kg = _bigrams(k.get("what") or "")
            if not g or not kg:
                continue
            if len(g & kg) / len(g | kg) >= threshold:
                dup = True
                break
        if not dup:
            out.append(it)
    return out


def _qchars(text: str) -> set[str]:
    from .retrieve import STOP_CHARS

    return {c for c in (text or "") if not c.isspace() and c not in STOP_CHARS}


def stats() -> dict:
    conn = db.get_conn()
    try:
        ensure_table(conn)
        n = conn.execute("SELECT COUNT(*) FROM memory_threads WHERE status='active'").fetchone()[0]
        big = conn.execute(
            "SELECT label,size FROM memory_threads WHERE status='active' ORDER BY size DESC LIMIT 5"
        ).fetchall()
        return {"threads": n, "largest": [(r["label"], r["size"]) for r in big]}
    except Exception:
        return {"threads": 0, "largest": []}


if __name__ == "__main__":
    print(json.dumps(rebuild(), ensure_ascii=False))
    print(json.dumps(stats(), ensure_ascii=False))
