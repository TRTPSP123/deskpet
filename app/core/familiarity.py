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

import math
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
RULES_VER = "fam-2026-12-18-m1"


def _scope() -> tuple[str, str]:
    """这一对「用户 ↔ 宠物」。换宠物 = 回冷启动。"""
    try:
        from . import identity
        return identity.current()
    except Exception:
        return ("", "")


def _safe_int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None or value == "":
        return int(default)
    try:
        f = float(value)
        if not math.isfinite(f):
            return int(default)
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _clamp_level(value) -> int:
    return max(0, min(len(LEVELS) - 1, _safe_int(value, 0)))


def _depth(session_id: str) -> int:
    """M1：熟悉度厚度按全局历史计算，不再只看当前会话。

    修复前 `_depth(session_id)` 只数当前会话消息，隔天在新会话打开会把档位退回去。
    现在由 user_state 持有全局关系档（relationship_profile），这里只读它。
    """
    from . import user_state
    conn = db.get_conn()
    uid, pid = _scope()
    prof = user_state.ensure_relationship_profile(conn, uid, pid)
    return max(0, _safe_int((prof or {}).get("familiarity_depth"), 0))


def _target_level(depth: int) -> int:
    d = max(0, _safe_int(depth, 0))
    lv = 0
    for i, th in enumerate(THRESHOLDS):
        if d >= th:
            lv = i + 1
    return min(lv, len(LEVELS) - 1)


def _current(session_id: str) -> tuple[int, str]:
    """当前档位：唯一读全局关系档 relationship_profile（user_state 持有）。"""
    conn = db.get_conn()
    uid, pid = _scope()
    try:
        from . import user_state
        prof = user_state.ensure_relationship_profile(conn, uid, pid)
        return _clamp_level((prof or {}).get("familiarity_level")), str((prof or {}).get("last_eval_day") or "")
    except Exception:
        pass
    row = conn.execute(
        "SELECT to_level, day FROM familiarity_log "
        "WHERE COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=? "
        "ORDER BY created_at DESC LIMIT 1",
        (uid, pid),
    ).fetchone()
    if not row:
        return 0, ""
    return _clamp_level(row["to_level"]), row["day"] or ""


def today() -> str:
    return time.strftime("%Y-%m-%d")


def evaluate(session_id: str) -> int:
    """评估一次（一天最多一次，一次最多动一档）。返回当前档位。

    M1：厚度永远读全局历史；档位与厚度存 user_state.relationship_profile（唯一归属），
    不再因换会话/隔天重开而退回旧档。
    """
    from . import user_state
    conn = db.get_conn()
    uid, pid = _scope()
    cur, last_day = _current(session_id)
    prof = user_state.ensure_relationship_profile(conn, uid, pid, seed_level=cur, seed_day=last_day)
    global_depth = user_state.global_dimensional_depth(conn)
    # 厚度变化先写回全局关系档（即使今天已评过，也让快照读到最新厚度）
    if int(prof.get("familiarity_depth") or 0) != global_depth:
        user_state.save_relationship_profile(
            conn, uid, pid, int(prof.get("familiarity_level") or cur), global_depth,
            str(prof.get("last_eval_day") or last_day))
        prof = user_state.get_relationship_profile(conn, uid, pid) or prof
    cur = int(prof.get("familiarity_level") or cur)
    last_day = str(prof.get("last_eval_day") or last_day)
    if last_day == today():
        return cur                      # 今天已经评过，不再动
    target = _target_level(global_depth)
    if target == cur:
        # 档位未变不写 last_eval_day：同一天稍后厚度过线仍可正常升一档
        user_state.save_relationship_profile(conn, uid, pid, cur, global_depth, last_day)
        return cur
    # 幅度上限：一次只走一档
    nxt = cur + 1 if target > cur else cur - 1
    nxt = max(0, min(len(LEVELS) - 1, nxt))
    with db._lock:
        conn.execute(
            "INSERT INTO familiarity_log(id, session_id, day, from_level, to_level, depth, reason, created_at,"
            " user_id, pet_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, session_id, today(), cur, nxt, global_depth,
             ("厚度到门槛，升一档" if nxt > cur else "厚度回落，退一档") + f" [{RULES_VER}]",
             int(time.time() * 1000), uid, pid),
        )
        conn.commit()
    user_state.save_relationship_profile(conn, uid, pid, nxt, global_depth, today())
    return nxt


def line(session_id: str) -> str:
    """拼进 system 的一行。明令不许说出来。"""
    try:
        lv, _ = _current(session_id)
        lv = _clamp_level(lv)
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
    # K631：负 limit 会返回整表，统一夹到 1..200。
    n = 20 if (limit is None or isinstance(limit, bool)) else _safe_int(limit, 20)
    n = max(1, min(n, 200))
    rows = conn.execute(
        "SELECT day, from_level, to_level, depth, reason FROM familiarity_log "
        "WHERE COALESCE(user_id,'')=? AND COALESCE(pet_id,'')=? "
        "ORDER BY created_at DESC LIMIT ?", (uid, pid, n)
    ).fetchall()
    return [dict(r) for r in rows]
