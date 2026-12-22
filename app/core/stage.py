"""关系阶段的推进器 + 语气提示 + 升级台词（台账 #44 / #45）。

背景（2026-11-23 检查）：`sessions.relationship_stage` 这一列以前**没有任何生产代码写**——
只有测试脚本手动 UPDATE 成 'close'。所以「语气随关系阶段联动」「阶段升级时说一句」
这两件事一直没有真实输入。这个模块补的就是那个缺失的写入方。

规则（只升不降，避免"吵一架就退回陌生人"这种不合理）：
- stranger → familiar：他发过 ≥30 条、且在 ≥3 个不同日子说过话
- familiar → close   ：他发过 ≥80 条、且在 ≥7 个不同日子说过话

所有数字都是"他主动发的消息"，不含桌宠自己的回复。
"""
from __future__ import annotations

import time

from .. import db
from .safe import log_exc

STAGES = ("stranger", "familiar", "close")

# (累计用户消息数, 有说话的不同的日子数)
THRESH = {
    "familiar": (30, 3),
    "close": (80, 7),
}

# 给提示词用的一句话（不解释机制，只给语感）
TONE = {
    "stranger": (
        "【关系·刚认识】说话客气、稳一点。"
        "**不许**用亲昵称呼、不许打趣、不许损他、不许打听私事（工资/感情/健康细节）。"
        "他问你怎么不说话，老实说在想事就好，别套近乎。"
    ),
    "familiar": (
        "【关系·熟了】说话可以随口一点、接他的话头。"
        "可以轻度调侃（如『你又来啦』），但仍要留分寸，别拿私事开涮。"
    ),
    "close": (
        "【关系·很熟】**这次必须带一点打趣或损他的味道**——"
        "像『就你事儿多』『又来烦我』这种，别一直客客客气的。"
        "可以直说他、说点重话，只要不是真冒犯。"
        "他问你怎么不说话，就用熟人的口吻怼一句（如『想你呢，不行啊』），"
        "别每次都『刚在想事走神了』。"
    ),
}

# 升级那一次说的话（只说一次，之后不再提"我们关系变了"）
LINES = {
    "familiar": "……嗯，跟你说话好像不用再端着了。",
    "close": "有些话我现在敢直接跟你说了，反正你也不会走。",
}


def _row(session_id: str) -> dict:
    try:
        r = db.get_conn().execute(
            "SELECT relationship_stage FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
    except Exception as _exc:
        log_exc("stage._row", _exc)
        return {}
    return dict(r) if r else {}


def current(session_id: str) -> str:
    st = str(_row(session_id).get("relationship_stage") or "stranger")
    return st if st in STAGES else "stranger"


def _stats(session_id: str) -> tuple[int, int]:
    """(他发的消息条数, 他说过话的不同日子数)"""
    try:
        conn = db.get_conn()
        n = conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' AND status='normal'",
            (session_id,),
        ).fetchone()["c"]
        d = conn.execute(
            "SELECT COUNT(DISTINCT date(time/1000,'unixepoch','localtime')) c "
            "FROM messages WHERE session_id=? AND role='user' AND status='normal'",
            (session_id,),
        ).fetchone()["c"]
        return int(n or 0), int(d or 0)
    except Exception as _exc:
        log_exc("stage._stats", _exc)
        return 0, 0


def _next(stage: str) -> str | None:
    i = STAGES.index(stage)
    return STAGES[i + 1] if i + 1 < len(STAGES) else None


def evaluate(session_id: str) -> dict:
    """够条件就往上推一档。返回 {changed, stage, from, stats}。"""
    try:
        cur = current(session_id)
        nxt = _next(cur)
        if not nxt:
            return {"changed": False, "stage": cur}
        msgs, days = _stats(session_id)
        need_msgs, need_days = THRESH.get(nxt, (10 ** 9, 10 ** 9))
        if msgs < need_msgs or days < need_days:
            return {"changed": False, "stage": cur,
                    "stats": {"msgs": msgs, "days": days, "need": [need_msgs, need_days]}}
        db.get_conn().execute(
            "UPDATE sessions SET relationship_stage=? WHERE id=?", (nxt, session_id)
        )
        db.get_conn().commit()
        print(f"[stage] {session_id[:8]} {cur} -> {nxt} (msgs={msgs}, days={days})", flush=True)
        return {"changed": True, "stage": nxt, "from": cur,
                "stats": {"msgs": msgs, "days": days}}
    except Exception as _exc:
        log_exc("stage.evaluate", _exc)
        return {"changed": False, "stage": "stranger"}


def tone_hint(session_id: str) -> str:
    st = current(session_id)
    return "\n\n【关系】" + TONE[st]


def _announced(session_id: str, stage: str) -> bool:
    """这一档的升级台词是不是已经说过（按 context_tag 查，重启也算数）。"""
    try:
        r = db.get_conn().execute(
            "SELECT 1 FROM messages WHERE session_id=? AND context_tag=? LIMIT 1",
            (session_id, "stage:" + stage),
        ).fetchone()
        return bool(r)
    except Exception as _exc:
        log_exc("stage._announced", _exc)
        return False


def announce(session_id: str, stage: str) -> bool:
    """升级那一次说一句（存成 proactive，走 WS 推给前端）。同档只一次。"""
    line = LINES.get(stage)
    if not line or _announced(session_id, stage):
        return False
    try:
        from ..memory import store
        msg = store.save_message(
            session_id, "proactive", line, context_tag="stage:" + stage
        )
        try:
            from ..ws import push_message
            push_message(session_id, {
                "type": "message", "role": "proactive", "content": line,
                "seq": msg.get("seq"), "message_id": msg.get("message_id"),
                "time": msg.get("time") or int(time.time() * 1000),
                "context_tag": "stage:" + stage,
            })
        except Exception as _exc:
            log_exc("stage.announce.push", _exc)
        return True
    except Exception as _exc:
        log_exc("stage.announce", _exc)
        return False


def evaluate_and_announce(session_id: str) -> dict:
    """回完一条消息后调一次：该升级就升级，升了就说那一句。"""
    r = evaluate(session_id)
    if r.get("changed"):
        announce(session_id, r["stage"])
    return r


def backfill() -> dict:
    """按历史消息把关系阶段补推一遍（只升不降）。启动时跑一次即可。"""
    from .. import db

    conn = db.get_conn()
    rows = [r["id"] for r in conn.execute("SELECT id FROM sessions")]
    changed = {}
    for sid in rows:
        try:
            info = evaluate(sid)
            if info.get("changed"):
                changed[info["stage"]] = changed.get(info["stage"], 0) + 1
        except Exception:  # noqa: BLE001
            continue
    return changed
