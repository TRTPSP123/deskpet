"""画像 diff：他变了，你才说得出来。

对应记忆层 v3 第 6.3 节两条硬约束：
1. **只比慢变量、准事实**（婚姻、工作、常驻地、家庭结构、长期兴趣）；
   **心情/焦虑不做 diff** —— 那是波动，不是版本，一比就成硬凑；
2. **只陈述变化，不替他下好坏判断**：
   「之前你说还没结，现在都叫嫂子了」可以；「你比之前变好了」不许。

还有第三条（话术层）：附着在当前话头、不新起话题、不说「根据画像版本对比」；
**用户主动问才翻**，答完不追。
"""
from __future__ import annotations

import re
import time
import uuid

from .. import db

# 慢变量白名单（2026-11-19 修：原来是 dict 且"婚姻/工作"各写两次，
# 前面的被后面的覆盖——用列表，一类可有多条规则，不再互相覆盖）。
# 注意：实际 detect 走下面的 _CAT_PATTERNS；此表是给人看的白名单说明。
SLOW_VARS: list[tuple[str, tuple[str, ...], str]] = [
    ("婚姻", ("结婚了", "领证了", "办了婚礼", "结的婚"), "已婚"),
    ("婚姻", ("离婚了", "离了", "分手了"), "离异/分手"),
    ("工作", ("辞职了", "离职了", "不干了"), "离职中"),
    ("工作", ("入职了", "新工作", "上班了", "签了"), "有新工作"),
    ("工作", ("被裁了", "裁员"), "被裁"),
    ("住处", ("搬家了", "搬去", "搬到"), ""),
    ("家庭", ("怀孕了", "有孩子了", "生了"), "家庭结构变化"),
    ("兴趣", ("开始学", "最近迷上", "入坑"), ""),
    ("口味", ("现在能吃了", "改吃", "不吃了"), ""),
    ("作息", ("作息调了", "睡得早了"), ""),
    ("饮品", ("改喝茶", "不喝了"), ""),
    ("健康", ("住院", "手术", "出院"), ""),
]

_CAT_PATTERNS = [
    ("婚姻", re.compile(r"(结婚|领证|办婚礼|离婚|分手)")),
    ("工作", re.compile(r"(辞职|离职|入职|跳槽|被裁|换工作|新工作)")),
    ("住处", re.compile(r"(搬家|搬到|搬去|换房子)")),
    ("家庭", re.compile(r"(怀孕|生了|有孩子|爸妈搬来)")),
    ("兴趣", re.compile(r"(开始学|迷上|入坑|开始练)")),
    # 2026-11-26 第18轮：口味/作息这些慢变量变了也该留痕，
    # 否则 user_profile 直接覆盖旧值，"他什么时候变口味的"无从追溯。
    # 只认带变化标记的说法（现在/改/不…了/能…了），别把普通陈述当变化。
    ("口味", re.compile(r"(口味.{0,8}(变|改)|(现在|最近).{0,6}(能吃|能吃辣|口味)|不(能)?吃.{0,4}了|改吃)")),
    ("作息", re.compile(r"(作息.{0,6}(变|调|改)|(现在|最近).{0,6}(睡得|作息)|睡得(早|晚)了|熬(夜|到).{0,3}了)")),
    ("饮品", re.compile(r"(现在|最近).{0,6}(不喝|喝)|改(喝|喝茶)|不喝.{0,4}了")),
    ("健康", re.compile(r"(膝盖|身体|病).{0,8}(好|疼|好了|严重|查)|(住院|手术|出院)")),
]


_NEG_BEFORE = re.compile(r"(?:还没|没有|没|未|并不|不打算|不准备|不想|不会|不要|不再|不是)")


def _negated(text: str, pos: int) -> bool:
    """命中位置前面紧邻的是否定/未发生语境（「我没离婚」「还没辞职」）。"""
    prefix = text[max(0, pos - 6):pos]
    prefix = re.split(r"[，。！？；,.!?;\s]", prefix)[-1]
    prefix = prefix.replace("没想到", "").replace("没想", "")
    return bool(_NEG_BEFORE.search(prefix))


def detect(text: str) -> tuple[str, str] | None:
    """这句里有没有慢变量的变化？有就返回 (类别, 新值)。"""
    t = (text or "").strip()
    if not t or len(t) > 60:
        return None
    # 疑问句/权衡句不是既成变化（「我该不该辞职」「要不要离婚」）。
    if re.search(r"(该不该|要不要|是不是|会不会|能不能|想不想|是否)", t):
        return None
    if re.search(r"(吗|呢|[?？])\s*$", t):
        return None
    for cat, pat in _CAT_PATTERNS:
        m = pat.search(t)
        if not m:
            continue
        if _negated(t, m.start()):
            continue
        # 新值：把整句当依据，具体值留给原话
        return cat, t[:40]
    return None


def record(text: str) -> str | None:
    """记一条变化。同一类连着说同一件事，就不重复记（防刷屏）。"""
    hit = detect(text)
    if not hit:
        return None
    cat, new_val = hit
    conn = db.get_conn()
    now = int(time.time() * 1000)

    last = conn.execute(
        "SELECT new_value, said_at FROM profile_changes WHERE category=? ORDER BY said_at DESC LIMIT 1",
        (cat,),
    ).fetchone()
    # 上一次说的还是这件事（前 3 个字符重合）就不重复
    if last and (last["new_value"] or "")[:3] == new_val[:3]:
        return None

    old_val = last["new_value"] if last else ""
    with db._lock:
        conn.execute(
            "INSERT INTO profile_changes(id, category, old_value, new_value, source_text, said_at, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, cat, old_val or "", new_val, text[:120], now, now),
        )
        conn.commit()
    return cat


def ask_hint(query: str) -> str:
    """他主动问"我变了吗"时才翻账；不问就不提。"""
    q = query or ""
    if not re.search(r"(我[^，。？]{0,6}(变|改)了?|我以前(啥|什么)样|我跟以前|我最近[^，。？]{0,6}(不一样|变了))", q):
        return ""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT category, old_value, new_value FROM profile_changes ORDER BY said_at DESC LIMIT 5"
    ).fetchall()
    if not rows:
        return ""
    lines = []
    for r in rows:
        if r["old_value"]:
            lines.append(f"- {r['category']}：之前「{r['old_value'][:16]}」，现在「{r['new_value'][:16]}」")
        else:
            lines.append(f"- {r['category']}：{r['new_value'][:20]}")
    return (
        "\n\n【他问自己有没有变】下面是你记着的几件变化，挑一件说就行：\n"
        + "\n".join(lines)
        + "\n**只说变化本身，别评价好坏**（不许说「你变得更好了」）；"
          "**别说「根据画像记录」「对比之后」这类话**；说完就停，别追着问「还有呢」。"
    )
