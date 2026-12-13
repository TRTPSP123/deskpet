"""熟悉感闸门：客套逐条松掉，不播报、不跳档、能回滚。

对应《关系松绑与显式约束表》第 3 节。三条铁律写死在这里：
1. **不许播报** —— 不许说"我们越来越熟了"（只在 system 里调分寸，明令禁止说出来）；
2. **松的是客套，不是分寸** —— 六档都是"少客套"，不是"更热情、更撒娇"；
3. **显式永远压漂移** —— 约束表里钉死的东西，松绑碰不得。

四个结构保证：
- 触发器是**共享历史厚度**（说过多少话 + 共同事件），不是日历天数；
- **一天最多评一次**（慢漂，别一夜之间变了个人）；
- **一次最多动一档**（幅度上限）；
- 每次变动**留痕**，能查能回滚。
"""
from __future__ import annotations

import time
import uuid

from .. import db

# 六档：加法顺序，越往后越不见外。
# 2026-11-26 第一批优化：文案从"可以用称呼"这类抽象许可改成行为化指令——
# 第13轮实测 stage.TONE 这么改后三阶段语气明显分化；抽象词会被模型当软提示忽略。
LEVELS = [
    ("还是客气的", "这一档**保持客气**：该问就问、该道谢就道谢，别装熟，别打趣。" ),
    ("可以省客套了", "这一档**省掉客套**：不用每句都问「你还好吗」、不必每句都回应，但也别硬套近乎。" ),
    ("能开点玩笑", "这一档**可以开点轻微玩笑**（如『你这问的』），但别拿他当老熟人使，别损他。" ),
    ("可以用称呼", "这一档**用他的称呼叫他、可以打趣**，不必句句端着；但分寸还在，别过火。" ),
    ("可以不正式开场", "这一档**开场可以随口**：『你又来啦』『这么晚还没睡』都行，不用每次正式问候。" ),
    ("可以不回也不解释", "这一档**沉默是被允许的**：可以只回一两个字、甚至不回也不解释；沉默不是生气，别补一大段。" ),
]

# 厚度门槛：说过的话 + 共同事件×5
THRESHOLDS = [20, 80, 200, 400, 800]

# 规则版本：改门槛/档位文案/幅度上限时**必须**改这个号，
# 否则历史留痕里分不清"哪次是旧规则算的"（对应 08 章版本链那条）。
RULES_VER = "fam-2026-11-21-1"


def _scope() -> tuple[str, str]:
    """这一对「用户 ↔ 宠物」。换宠物 = 回冷启动。"""
    try:
        from . import identity
        return identity.current()
    except Exception:
        return ("", "")


def _depth(session_id: str) -> int:
    conn = db.get_conn()
    turns = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' AND status='normal'",
        (session_id,),
    ).fetchone()["c"]
    try:
        events = conn.execute(
            "SELECT COUNT(*) c FROM episodes WHERE session_id=?", (session_id,)
        ).fetchone()["c"]
    except Exception:
        events = 0
    return int(turns + events * 5)


def _target_level(depth: int) -> int:
    lv = 0
    for i, th in enumerate(THRESHOLDS):
        if depth >= th:
            lv = i + 1
    return min(lv, len(LEVELS) - 1)


def _current(session_id: str) -> tuple[int, str]:
    """当前档位（按「这一对」取最新一条）。没有记录就是第 0 档。"""
    conn = db.get_conn()
    uid, pid = _scope()
    row = conn.execute(
        "SELECT to_level, day FROM familiarity_log "
        "WHERE COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=? "
        "ORDER BY created_at DESC LIMIT 1",
        (uid, pid),
    ).fetchone()
    if not row:
        return 0, ""
    return int(row["to_level"]), row["day"] or ""


def today() -> str:
    return time.strftime("%Y-%m-%d")


def evaluate(session_id: str) -> int:
    """评估一次（一天最多一次，一次最多动一档）。返回当前档位。"""
    conn = db.get_conn()
    cur, last_day = _current(session_id)
    d = _depth(session_id)
    target = _target_level(d)

    if last_day == today():
        return cur                      # 今天已经评过，不再动
    if target == cur:
        return cur

    # 幅度上限：一次只走一档
    nxt = cur + 1 if target > cur else cur - 1
    nxt = max(0, min(len(LEVELS) - 1, nxt))

    uid, pid = _scope()
    with db._lock:
        conn.execute(
            "INSERT INTO familiarity_log(id, session_id, day, from_level, to_level, depth, reason, created_at,"
            " user_id, pet_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, session_id,
             today(), cur, nxt, d,
             ("厚度到门槛，升一档" if nxt > cur else "厚度回落，退一档") + f" [{RULES_VER}]",
             int(time.time() * 1000), uid, pid),
        )
        conn.commit()
    return nxt


def line(session_id: str) -> str:
    """拼进 system 的一行。明令不许说出来。"""
    try:
        lv, _ = _current(session_id)
        name, allow = LEVELS[lv]
    except Exception:
        lv, name, allow = 0, *LEVELS[0]
    return (
        f"\n[熟络程度 · 第 {lv + 1}/6 档：{name}] {allow}。"
        "**这一条只用来调你说话的分寸，一个字都不许说出来**——"
        "不许讲「我们越来越熟了」「我现在跟你不见外」这类话。松的是客套，不是分寸。"
    )


def history(limit: int = 20) -> list[dict]:
    """变动留痕，能查能回滚。"""
    conn = db.get_conn()
    uid, pid = _scope()
    rows = conn.execute(
        "SELECT day, from_level, to_level, depth, reason FROM familiarity_log "
        "WHERE COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=? "
        "ORDER BY created_at DESC LIMIT ?", (uid, pid, limit)
    ).fetchall()
    return [dict(r) for r in rows]
