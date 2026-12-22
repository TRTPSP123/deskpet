"""主动搭话的"追一个答案"状态机（2026-11-20 用户重定）。

用户的抱怨（原话大意）：
- 正常聊天时它还在不停主动发起，像"两个脑子同时对话"；
- 主动搭话永远一个套路：我觉得 / 我一直好奇 → 抛一个问题，吃的来回问，像社区大妈。

用户定的规矩：
1. **只在"它问了你、你还没回"的时候追**，而且 10 秒没回才动；
2. 第一次追：追问这个问题的本身，或者干脆一个问号（目的是想听到答案）；
3. 第二次追：给台阶（"不想说就先放着"）+ 换一个话题（**同一个问题最多追两次**）；
4. 一条主动消息里**只能有一个问题**，其余应当是承接/收尾/陈述；
5. 追到的答案要认账——用户回了，先接住答案，别再问下一个。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import json
import time

from .. import db

ASK_MARKS = ("？", "?", "吗", "呢", "么")
NUDGE_GAP = 10.0        # 第一条追问的等待
SECOND_GAP = 10.0       # 第二次追（给台阶+换话题）再等
COLD_TOPIC_GAP = 90.0   # 不是在等答案时，真空档才起新话题
MAX_PURSuit = 2         # 同一个问题最多追两次


def _now_ms() -> int:
    return int(time.time() * 1000)


def has_question(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if "？" in t or "?" in t:
        return True
    return t.endswith(("吗", "呢", "么"))


def question_count(text: str) -> int:
    return (text or "").count("？") + (text or "").count("?")


def last_exchange(session_id: str) -> dict:
    """找"它说的、还没被你回的那句"作为锚点，并数它之后追了几次。

    注意（2026-11-20 修）：尾巴上连续几条 proactive 是**追问**，不是新问题。
    原写法把最后一条当成锚点，`attempts` 永远算成 0，于是每 10 秒又追一次、
    可以无限追下去。现在回溯到"第一条 proactive 之前的那句"当锚点。
    """
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT seq, role, content, time FROM messages "
        "WHERE session_id=? AND status='normal' ORDER BY seq DESC LIMIT 40",
        (session_id,),
    ).fetchall()
    if not rows:
        return {"role": "", "text": "", "time": 0, "attempts": 0, "owe_reply": False}

    last = rows[0]
    if last["role"] == "user":
        return {"role": "user", "text": last["content"] or "", "time": int(last["time"] or 0),
                "attempts": 0, "owe_reply": True}

    # 从尾巴往前跳过连续的 proactive，第一条非 proactive 就是锚点
    attempts = 0
    anchor = None
    for r in rows:
        if r["role"] == "proactive":
            attempts += 1
            continue
        anchor = r
        break
    if anchor is None:
        # 整个窗口都是 proactive：拿最早那条当锚点，attempts 记已追的次数
        anchor = rows[-1]
        attempts = max(0, attempts - 1)

    pro_times = [int(r["time"] or 0) for r in rows[:attempts]] if attempts else []
    return {
        "role": anchor["role"],
        "text": anchor["content"] or "",
        "time": int(anchor["time"] or 0),
        "attempts": attempts,
        "last_proactive_at": max(pro_times) if pro_times else int(anchor["time"] or 0),
        "owe_reply": False,
    }


def decide(session_id: str, now_ms: int | None = None) -> str:
    """返回 'nudge' | 'out_switch' | 'new_topic' | ''（''＝什么都不该发）。"""
    now = now_ms or _now_ms()
    ex = last_exchange(session_id)
    if ex["owe_reply"] or not ex["role"]:
        return ""            # 还轮不到它说话
    elapsed = (now - ex["time"]) / 1000.0 if ex["time"] else 1e9

    if has_question(ex["text"]):
        if ex["attempts"] == 0:
            return "nudge" if elapsed >= NUDGE_GAP else ""
        if ex["attempts"] == 1:
            gap2 = (now - int(ex.get("last_proactive_at") or 0)) / 1000.0
            return "out_switch" if gap2 >= SECOND_GAP else ""
        return ""            # 追过两次，这个问题就此作废，等他主动开口
    # 不是在等答案：只有真空档才开新话题
    if elapsed >= COLD_TOPIC_GAP and ex["text"]:
        return "new_topic"
    return ""


# ── 话题台账：同一件事别反复拿出来问 -------------------------------
TOPIC_KEY = "proactive.recent_topics"
TOPIC_TTL_H = 12


def _load_topics() -> list[dict]:
    try:
        from .. import settings_store

        raw = settings_store.get(TOPIC_KEY, "[]") or "[]"
        items = json.loads(raw)
        return [x for x in items if isinstance(x, dict)]
    except Exception:
        return []


def _save_topics(items: list[dict]) -> None:
    try:
        from .. import settings_store

        settings_store.set(TOPIC_KEY, json.dumps(items[-30:], ensure_ascii=False))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('pursuit.py.L133', _exc)


def topic_key(text: str) -> str:
    """粗略归一：去标点、去套话、去人称与语气词，取前 8 个实字。

    只求"同一件事换个说法也能撞上"——比如
    「你平时除了看书，还爱干点啥？」与「除了看书你还爱干点什么吗」都要归成同一个 key。
    """
    t = (text or "").strip()
    for ch in "？?！!，,。.、~～ ":
        t = t.replace(ch, "")
    for w in ("你有没有", "你平时", "你最近", "你觉得", "是不是", "什么", "怎么", "为什么",
              "啥", "点儿", "一点"):
        t = t.replace(w, "")
    for ch in "你我他她它还也都就才的吗呢吧啊呀哈嘛":
        t = t.replace(ch, "")
    return t[:8]


def recent_topic_keys(hours: float = TOPIC_TTL_H) -> set[str]:
    cut = _now_ms() - int(hours * 3600 * 1000)
    return {x.get("k", "") for x in _load_topics() if int(x.get("t", 0)) >= cut}


def remember_topic(text: str) -> None:
    k = topic_key(text)
    if not k:
        return
    items = _load_topics()
    items.append({"k": k, "t": _now_ms(), "text": (text or "")[:60]})
    _save_topics(items)


def avoid_block() -> str:
    """给提示词用：最近问过的事，别再问一遍（只取 TOPIC_TTL_H 内的新鲜话题）。"""
    cut = _now_ms() - int(TOPIC_TTL_H * 3600 * 1000)
    fresh: list[dict] = []
    for x in _load_topics():
        if not x.get("k"):
            continue
        try:
            if int(x.get("t", 0) or 0) < cut:
                continue
        except Exception:
            continue
        fresh.append(x)
    keys = [str(x.get("k", "")) for x in fresh[-8:]]
    if not keys:
        return ""
    return "、".join(keys)


# ── 追问 / 给台阶的现成话（规则级，不烧模型） -----------------------
_NUDGES = [
    "？",
    "不想说就先放着",
    "我问得太突然了吧",
    "哎，你还没答我呢",
]
_OUT_SWITCH = [
    "行，那这个先搁着。我就是突然想起，今天好像还没正经聊过你喜欢的事。",
    "算了不追了。刚忙着别的，回过神来发现自己还在这儿等你想词儿。",
]


def nudge_text(session_id: str) -> str:
    ex = last_exchange(session_id)
    idx = (hash(ex["text"]) if ex["text"] else 0) % len(_NUDGES)
    return _NUDGES[abs(idx) % len(_NUDGES)]


def out_switch_fallback(session_id: str) -> str:
    ex = last_exchange(session_id)
    idx = (hash(ex["text"]) if ex["text"] else 0) % len(_OUT_SWITCH)
    return _OUT_SWITCH[abs(idx) % len(_OUT_SWITCH)]


def answer_note(session_id: str) -> str:
    """他这句是不是在回答你上一个问题——给上下文加一句提醒，别装没听见。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT role, content, seq FROM messages WHERE session_id=? AND status='normal' "
        "ORDER BY seq DESC LIMIT 4", (session_id,),
    ).fetchall()
    rows = list(reversed(rows))
    if len(rows) < 2 or rows[-1]["role"] != "user":
        return ""
    for r in reversed(rows[:-1]):
        if r["role"] in ("assistant", "proactive") and has_question(r["content"] or ""):
            return ("【他这句可能是在回答你上面那个问题】先接住他的答案（哪怕答得敷衍、答非所问），"
                    "别当他没说、别马上追问下一件事；他要是明显换了话题，就顺着他的新话题走。")
    return ""


# ── 同题判定：换个说法也算同一件事（2026-11-22，#37） ─────────────
def _bigrams(text: str) -> set:
    t = "".join(ch for ch in (text or "") if not ch.isspace())
    return {t[i:i + 2] for i in range(max(0, len(t) - 1))}


_STOP = {"什么", "怎么", "怎么样", "要不要", "是不是", "可以", "我们", "你们", "他们",
         "这个", "那个", "一下", "有点", "还是", "就是", "也是", "不是", "没有", "觉得"}


def _tokens(text: str) -> list:
    try:
        import jieba
    except Exception:
        return []
    return [w for w in jieba.lcut(text or "") if len(w) >= 2 and w not in _STOP]


def same_topic(a: str, b: str, th: float = 0.32) -> bool:
    """同一个话题的判定：先看 2-gram 重合，再看实词重合（短句靠后者）。"""
    ba, bb = _bigrams(a), _bigrams(b)
    if ba and bb:
        hit = len(ba & bb)
        if hit / max(1, min(len(ba), len(bb))) >= th:
            return True
    ta, tb = _tokens(a), _tokens(b)
    if ta and tb:
        shared = set(ta) & set(tb)
        if len(shared) >= 2:
            return True
        if len(shared) == 1 and min(len(ta), len(tb)) <= 4:
            return True
    return False


def is_repeated(text: str, th: float = 0.32) -> bool:
    """这句话是不是最近 12 小时已经说过的话题（含换皮说法）。"""
    k = topic_key(text)
    if k in recent_topic_keys():
        return True
    for x in _load_topics():
        try:
            if int(x.get("t", 0)) < _now_ms() - TOPIC_TTL_H * 3600_000:
                continue
        except Exception:
            continue
        if x.get("k") == k:
            return True
        if same_topic(text, str(x.get("text") or ""), th):
            return True
    return False
