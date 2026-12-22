"""情节抽取：salience + U 型三档门槛 + episode 写入。

对应文档 7.2。pinned（用户明确要求记住）置 1.0；未过门槛不抽取。
"""
from __future__ import annotations

import time
import uuid

from .. import db

THRESHOLDS = {"close": 0.20, "familiar": 0.38, "stranger": 0.60}


def _now_ms() -> int:
    return int(time.time() * 1000)


def get_stage(session_id: str) -> str:
    conn = db.get_conn()
    row = conn.execute(
        "SELECT relationship_stage FROM sessions WHERE id=?", (session_id,)
    ).fetchone()
    return row["relationship_stage"] if row else "stranger"


def passes_threshold(salience_val: float, session_id: str) -> bool:
    stage = get_stage(session_id)
    return salience_val >= THRESHOLDS.get(stage, 0.70)


def _is_asking_recall(text: str) -> bool:
    """他在问"你还记得…吗"——这是提问，不是他生活里的事，不该立成事件。"""
    t = (text or "").strip()
    if not t:
        return False
    if any(k in t for k in ("你还记得", "还记得吗", "记不记得", "我记得吗", "你记得吗")):
        return True
    # 没有"我"、又很短、还带问号/疑问词 —— 多半是提问（不是在说他的事）
    if len(t) <= 20 and "我" not in t:
        if any(k in t for k in ("?", "？", "吗", "怎么样", "是什么", "为什么", "多少", "哪", "谁", "几点")):
            return True
    return False



def rank_related(q: str, tag: str, rows: list[dict], n: int = 3,
                 threshold: float = 0.30) -> list[dict]:
    """给一句事件找"可能是同一件事"的其它事件（#28）。

    只做两件事：文本 2-gram 包含度 + 同标签小加成。不调模型、不联网，
    所以它永远给得出结果，也永远不会瞎编一条不存在的"后续"。
    低于 threshold 的一律不返回——宁可空着，也不硬凑。
    """
    q = (q or "").strip()
    if not q:
        return []
    out = []
    for r in rows:
        what = (r.get("what") or "").strip()
        if not what or what == q:
            continue
        score = _similar(q, what)
        if tag and r.get("tag") == tag:
            score = min(1.0, score + 0.05)
        if score < threshold:
            continue
        out.append({"what": what, "tag": r.get("tag") or "", "when": r.get("when_time") or 0,
                    "salience": r.get("salience") or 0, "zone": r.get("zone") or "",
                    "score": round(score, 3)})
    out.sort(key=lambda x: (-x["score"], -(x["when"] or 0)))
    return out[:n]


def _grams(text: str) -> set[str]:
    """只留字母数字和汉字再切 2-gram（标点不该造成差异）。"""
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _similar(a: str, b: str) -> float:
    """包含度：交集 / 较短那侧。短句被长句吃掉时是 1.0。"""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))



_PREF_VERB = ("我喜欢", "我最喜欢", "我很喜欢", "我最近在", "我最近喜欢", "最近看了",
              "刚看完", "一直在看", "我在看")
_PREF_WATCH = ("喜欢看", "在看", "在追", "在读", "在玩", "追完", "刚看完")
_PREF_NOUN = ("电视剧", "电影", "纪录片", "综艺", "动漫", "动画", "番", "小说", "书", "剧",
              "游戏", "歌", "乐队", "播客", "up主", "UP主")


def _is_preference(text: str) -> bool:
    """是不是"我喜欢/在看某作品"这类陈述。

    判据故意保守：要有偏好动词**并且**有作品类名词（或书名号），
    或者有"看/追/读/玩"这类动作 + 说了一个名字（「我最近喜欢看伟大的长征」），
    避免"我喜欢吃甜的"这种日常喜好也变成事件。
    """
    t = text or ""
    if not (any(v in t for v in _PREF_VERB) or any(v in t for v in _PREF_WATCH)):
        return False
    if any(n in t for n in _PREF_NOUN) or "《" in t or "》" in t:
        return True
    return any(v in t for v in _PREF_WATCH) and len(t) >= 8


# _recent_same 已移除（2026-11-26 审计：零调用，事件去重由 tags/rank 负责）。
def extract_episode(
    session_id: str, message_id: str, content: str, salience_val: float, pinned: bool = False
) -> bool:
    """过门槛或 pinned 才写入 episode；返回是否写入。"""
    # 直接脚本/测试调用也可能绕过 pipeline，这里再兜一层脱敏（幂等）
    from . import privacy
    content = privacy.redact(content)
    # 偏好类陈述（"我最近在看《伟大的长征》"）没有情绪，按普通门槛永远过不去，
    # 但它恰恰是"你记得我吗"最常被问的东西 → 单独给一个下限（2026-11-22）
    if _is_preference(content):
        salience_val = max(salience_val, 0.72)
    if not pinned and not passes_threshold(salience_val, session_id):
        return False
    # 提问永远不算事件（含 pinned：'记得'这种词会把它当'记住我'）
    if _is_asking_recall(content):
        return False
    conn = db.get_conn()
    now = _now_ms()
    # 同一句话不重复立事件（2026-11-21）：之前重复发同一句会立两条
    dup = conn.execute(
        "SELECT 1 FROM episodes WHERE status='active' AND what=? LIMIT 1", (content,)
    ).fetchone()
    if dup:
        return False

    # 近似重复也不立（2026-11-21，#68）：同一件事换句话再说是常事
    # （「我妈住院了」/「我妈住院做了个手术」），字面去重拦不住。
    # 判据与 `scripts/merge_duplicate_episodes.py` 一致：去标点后的 2-gram 包含度。
    try:
        recent = conn.execute(
            "SELECT what FROM episodes WHERE status='active' "
            "AND when_time > ? ORDER BY when_time DESC LIMIT 40",
            (now - 30 * 24 * 3600 * 1000,),
        ).fetchall()
        for r in recent:
            if _similar(content, r["what"] or "") >= 0.72:
                return False
    except Exception:  # noqa: BLE001 - 判重失败就按"没重复"处理，别把事吞掉
        pass
    ep_id = uuid.uuid4().hex
    who = "user" if any(w in content for w in ("我", "我的", "自己")) else None
    from .tags import tag_of
    tag = tag_of(content)
    try:
        from . import ladder as _ladder
        from ..core import due_date as _due
        import json as _json
        _fd = _ladder.facets_of(content)
        _due_day = _due.due_day_of(content, now)
        if _due_day:
            _fd["due"] = _due_day
        _facets = _json.dumps(_fd, ensure_ascii=False)
    except Exception:
        _facets = ""
    with db._lock:
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, "
            "tag, created_at, facets, confidence) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ep_id, session_id, who, now, content, message_id,
             1.0 if pinned else salience_val, tag, now, _facets, 0.9),
        )
        # #27 关键词索引：写一条事件就同步进 FTS（触发器做不到逐字空格）
        try:
            conn.execute(
                "INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
                (db.fts_text(content, tag), ep_id),
            )
        except Exception:  # noqa: BLE001 - 索引失败不影响记事，检索会退回 LIKE
            pass
        conn.commit()
    return True


def record_emotion_memory(message_id: str, content: str) -> None:
    """情绪记忆：五类标签 + 强度写入 emotion_memory（全局，单用户）。"""
    from ..persona import emotion as emotion_mod

    label, intensity = emotion_mod.detect_emotion(content)
    if label == "calm" and intensity == 0.0:
        return  # 无情绪不记
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        conn.execute(
            "INSERT INTO emotion_memory(id, trigger_text, emotion, intensity, source_msg_id, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (uuid.uuid4().hex, content, label, intensity, message_id, now),
        )
        conn.commit()


def search_episodes(q: str, limit: int = 20) -> list:
    """按关键词找事件（#27）。先走 FTS 索引，不可用时退回 LIKE 全表扫。"""
    q = (q or "").strip()
    if not q:
        return []
    conn = db.get_conn()
    phrase = db.fts_text(q)
    if phrase:
        try:
            rows = conn.execute(
                "SELECT e.* FROM episodes_fts f JOIN episodes e ON e.id = f.episode_id "
                "WHERE f.episodes_fts MATCH ? AND e.status = 'active' "
                "ORDER BY e.salience DESC LIMIT ?",
                ('"{}"'.format(phrase), int(limit)),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            pass
    # LIKE 里的 % / _ / \ 是通配符：用户搜「100%」「a_b」时必须按字面匹配。
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = "%{}%".format(esc)
    rows = conn.execute(
        "SELECT * FROM episodes WHERE status = 'active' "
        "AND (what LIKE ? ESCAPE '\\' OR tag LIKE ? ESCAPE '\\') "
        "ORDER BY salience DESC LIMIT ?",
        (like, like, int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]
