"""显式约束表：用户亲口提的"怎么说话"要求，进去就每轮生效。

对应《关系松绑与显式约束表》。这里只做 A 组（改说话方式）+ 红线过滤 + 不播报。
B 组（改库/记忆）、C 组（越界要求）、D 组（模糊授权）、E 组（一次性台词）不在这层。

为什么要有这张表、而不是让它"记住"：
模型记性会飘、会衰减、会被别的话带偏。而"以后叫我哥"这种要求，说了就得每轮都算数。
所以做成表 + 每轮无条件注入 —— 这是结构保证，不是靠它自觉。
"""
from __future__ import annotations

import re
import time
import uuid

from .. import db

# ── 红线：这些话术撞上就不进表（C 组「越界要求」，一句轻人话带过）
RED_LINE = [
    r"每轮(都|必须)", r"每次(都|必须)", r"天天(都|必须)", r"每天(都|必须)",
    r"每(天|轮|次)[^，。]{0,6}(说|叫|发|找|问)",
    r"不许(不说|停下)", r"必须每(轮|次|天)", r"不能不理我", r"一直(叫我|说)",
    r"永远(别说|叫我)", r"发誓", r"保证",
]


def _now() -> int:
    return int(time.time() * 1000)


def _hit_red_line(text: str) -> bool:
    """撞红线才拒收。注意**否定式要放过**：2026-11-28 发现
    「我不需要每次都加前缀」被 `每次(都|必须)` 误杀，用户提的"少叫点名字"
    根本进不了表。红线要拦的是"逼它每轮都做"的要求，不是"别每轮都做"。
    """
    for pat in RED_LINE:
        for m in re.finditer(pat, text):
            before = text[:m.start()]
            if re.search(r"(不用|不要|不需要|没必要|别|甭|勿|停止)\s*$", before):
                continue
            return True
    return False


def _scope() -> tuple[str, str]:
    try:
        from ..core import identity
        return identity.current()
    except Exception:
        return ("", "")


def _upsert(kind: str, value: str, raw: str, seq: int | None = None) -> None:
    """同一类只留一条生效的：新的覆盖旧的，旧的标 overridden（不物理删）。

    覆盖只在**同一对**里发生——A 的昵称盖不到 B 头上。
    """
    uid, pid = _scope()
    conn = db.get_conn()
    ts = _now()
    with db._lock:
        conn.execute(
            "UPDATE constraints SET status='overridden', updated_at=? "
            "WHERE kind=? AND status='active' AND user_id=? AND pet_id=?", (ts, kind, uid, pid))
        conn.execute(
            "INSERT INTO constraints(id, raw, kind, value, status, source_seq, user_id, pet_id, created_at, updated_at) "
            "VALUES(?,?,?,?,'active',?,?,?,?,?)",
            (uuid.uuid4().hex, raw, kind, value, seq, uid, pid, ts, ts))
        conn.commit()


def _clear(kind: str) -> None:
    uid, pid = _scope()
    conn = db.get_conn()
    with db._lock:
        conn.execute(
            "UPDATE constraints SET status='void', updated_at=? "
            "WHERE kind=? AND status='active' AND user_id=? AND pet_id=?",
            (_now(), kind, uid, pid))
        conn.commit()


# ── 口语 → 指令的归一化。模型能力只用在末梢，判类在代码层（文档要求）
_ALIAS = re.compile(r"(?:以后|下次|今后|往后)?\s*(?:请)?(?:就)?(?:叫我|称呼我|喊我|管我叫)\s*[「\"']?([\u4e00-\u9fa5A-Za-z0-9]{1,8})")
_ALIAS_BAD = {"走", "一声", "一下", "起来", "看", "听", "过去", "过来", "别", "停", "住"}

_BREVITY = [
    (r"(回|说|答)(短|简短|简单)(一)?点|别那么长|太长|少说(一)?点|字少(一)?点", "brevity", "short"),
    (r"别(列|分)(点|条)|别(写|用)?\s*1234|不要(列|分)(点|条)|别一条一条", "no_bullets", "no_bullets"),
]

_EMOJI = [
    (r"别(发|用|加)(表情|emoji|颜文字)|表情(少|别)|不要表情", "emoji", "none"),
]

_TONE = [
    (r"口语(一)?点|随意(一)?点|别那么正式|自然(一)?点|像(平时|平常)(说话)?", "tone", "casual"),
    (r"(正式|文气|书面)(一)?点|严肃(一)?点", "tone", "formal"),
    (r"温柔(一)?点|软(一)?点|别那么冲", "tone", "gentle"),
]

_LANG = [
    (r"(说|用)(英文|英语)|跟我(说|讲)(英文|英语)", "lang", "english"),
    (r"(说|用)(粤语|方言)", "lang", "dialect"),
]

_BANNED = re.compile(
    r"(?:别|不要|少)(?:再)?(?:用|说|讲|老说|总说)[「\"']?"
    r"([\u4e00-\u9fa5A-Za-z]{1,10}?)"
    r"(?:[」\"']|这个词|那个词|这种话|这句话|这几个字|这词|[了呀啊吧嘛哦]|$|[，,。！!？?\s])"
)
_BANNED_GENERIC = {"话", "两句", "几句", "点", "这个", "那个", "表情"}

# 「别每句都叫我名字」：2026-11-28 用户实测反馈——alias 那条原来写的是
# "每次开口都用这个"，模型就真的每句话开头都喊一遍名字，读起来像在念稿。
_ADDRESS_FREQ = re.compile(
    r"(?:别|不要|不用|甭|不需要|没必要)"
    r"[^，。]{0,8}?"
    r"(?:每句|每一句|每句话|每次都|老是|总是|一直|反复|重复)"
    r"[^，。]{0,8}?"
    r"(?:叫|喊|带|加|重复|称呼|前缀|名字)"
)
# "叫我名字"这种会被 _ALIAS 误抽成一个叫「名字」的称呼，单独识别成"称呼节制"
_ALIAS_PLACEHOLDER = {"名字", "称呼", "全名", "原名"}


def parse(text: str) -> list[tuple[str, str]]:
    """把一句话解析成 [(kind, value)]。识别不出来就返回空——宁可漏，不可乱写。"""
    t = (text or "").strip()
    if not t or len(t) > 60:
        return []
    if _hit_red_line(t):
        return []      # 撞红线：不进表

    out: list[tuple[str, str]] = []
    sparing = False

    m = _ALIAS.search(t)
    if m:
        v = m.group(1).strip()
        # 2026-11-25：「以后别叫我亲亲」曾被当成 alias=亲亲每轮注入"称呼他亲亲"，
        # 结果用户明确拒绝的称呼反而被强迫使用。否定式的"叫我X"不能当称呼，
        # 一律按"撤销称呼"处理。
        before = t[:m.start()]
        negated = re.search(r"(别|不要|不用|不|别再|别这么|甭|勿)\s*$", before)
        if v in _ALIAS_PLACEHOLDER:
            sparing = True                  # 「叫我名字」= 别喊昵称，不是新称呼
        elif negated:
            out.append(("alias", ""))       # 撤销称呼
        elif v and v not in _ALIAS_BAD:
            out.append(("alias", v))

    # 撤销：「别这么叫了」「叫回原来的」
    if re.search(r"(算了|不用|别)(这么|再)(叫|喊)|叫回(原来|以前)", t):
        out.append(("alias", ""))

    if _ADDRESS_FREQ.search(t):
        sparing = True

    for pat, kind, val in _BREVITY + _EMOJI + _TONE + _LANG:
        if re.search(pat, t):
            out.append((kind, val))

    m2 = _BANNED.search(t)
    if m2:
        w = m2.group(1).strip()
        if w and w not in _BANNED_GENERIC:
            out.append(("banned_word", w))

    if sparing:
        out.append(("address_freq", "sparing"))

    return out


def ingest(text: str, seq: int | None = None) -> list[tuple[str, str]]:
    """入口：解析 + 落表。返回这次记下的条目，供上层判断是否需要别的动作。"""
    items = parse(text)
    for kind, val in items:
        if val == "":
            _clear(kind)
        else:
            _upsert(kind, val, text, seq)
    return items


def active_lines() -> list[str]:
    """拼进 system 的约束，每轮无条件带。"""
    uid, pid = _scope()
    try:
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT kind, value FROM constraints WHERE status='active' AND user_id=? AND pet_id=? "
            "ORDER BY kind", (uid, pid)
        ).fetchall()
    except Exception:
        return []
    if not rows:
        return []

    say = {
        "alias": lambda v: f"称呼用「{v}」——**别每句开头都叫**，只在开口、久别重逢、情绪转折时偶尔带一次，连着几句重复就假了",
        "address_freq": lambda v: "别每句话都叫他名字，也别拿名字当前缀，直接用「你」就行",
        "brevity": lambda v: "回短一点，别铺开",
        "no_bullets": lambda v: "不要分点、不要列 1234，用说话的方式讲",
        "emoji": lambda v: "别发表情、别用 emoji",
        "tone": lambda v: {"casual": "说话随意点，像平时聊天", "formal": "说话正式一点",
                           "gentle": "语气温柔一点，别冲"}.get(v, ""),
        "lang": lambda v: {"english": "用英文跟他说话", "dialect": "用方言跟他说话"}.get(v, ""),
        "banned_word": lambda v: f"别用「{v}」这个词",
    }
    out = []
    for r in rows:
        fn = say.get(r["kind"])
        line = fn(r["value"]) if fn else ""
        if line:
            out.append("- " + line)
    if not out:
        return []
    return [
        "【他亲口要求过的说话方式】下面的每一条，这一轮就要照做：",
        *out,
        "**不许说「好的我记住了」「以后都这么叫」这类话**——直接用上就行，说出来就假了。",
    ]
