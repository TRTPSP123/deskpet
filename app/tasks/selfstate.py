"""自状态档（浅档）：空档里说一句"它自己在想什么"。

来源：`13-本地视觉与声音资源层（创意栏）` §9.16。
要点抄在这里，免得写代码的人自己发明：

- **内心 = 间隙里一行自状态码 + 闸门留的空位**。不是"它有了心事"，是一行码在合法的地方冒出来。
- **适时**是写死的：只有"不是在等答案、又确实静了一阵"的那条缝里才许说一句。
- 浅档是**氛围派生**：时间、天气（暂不接）、刚聊完的那件事的标签、静了多久——
  由这几样算出码，码翻表拿话。**零模型调用**。
- 它**不是话题**：不带问号、不问你任何事、不递话头。说完就完了，你回不回都行。
- 两档都不是它挑的：浅档由码决定，深档由 `open` 池 × 话题邻近决定（深档未做）。

这一版只做浅档，并且**关着也能活**：设置里 `proactive.selfstate` 默认开，
`proactive.selfstate_daily`（默认 3）控制一天最多几次。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import datetime
import time

from .. import db

KEY_LOG = "proactive.selfstate_log"     # [{"t": ms, "code": "..."}]
GAP_MIN = 20.0                          # 至少静了 20 分钟才轮到它自言自语
COOLDOWN_MIN = 60.0                     # 两次之间至少 60 分钟
DAILY_MAX = 3                           # 一天最多 3 次
HOUR_FROM, HOUR_TO = 8, 22              # 只在这个时段（深夜不冒）

_BANNED = ("？", "?", "我一直好奇", "我突然", "我觉得", "说实话", "说真的")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _log() -> list[dict]:
    try:
        from .. import settings_store
        import json

        raw = settings_store.get(KEY_LOG, "[]") or "[]"
        items = json.loads(raw)
        return [x for x in items if isinstance(x, dict)]
    except Exception:
        return []


def _save(rows: list[dict]) -> None:
    try:
        from .. import settings_store
        import json

        settings_store.set(KEY_LOG, json.dumps(rows[-60:], ensure_ascii=False))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('selfstate.py.L54', _exc)


def _period(hour: int) -> str:
    if 5 <= hour < 8:
        return "dawn"
    if 8 <= hour < 11:
        return "morning"
    if 11 <= hour < 14:
        return "noon"
    if 14 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return "night"


def _gap_bucket(minutes: float) -> str:
    if minutes < 60:
        return "short"
    if minutes < 180:
        return "mid"
    return "long"


def _recent(session_id: str, limit: int = 8) -> list[dict]:
    try:
        rows = db.get_conn().execute(
            "SELECT role, content, emotion, topic, time FROM messages "
            "WHERE session_id=? AND status='normal' ORDER BY seq DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _mood(rows: list[dict]) -> str:
    """先看它自己最近的情绪，再看他最近的情绪；都没有就 calm。"""
    for r in rows:
        e = (r.get("emotion") or "").strip()
        if e:
            return e
    return "calm"


def _tag(rows: list[dict]) -> str:
    for r in rows:
        t = (r.get("topic") or "").strip()
        if t:
            return t
    return ""


def code_of(session_id: str, now: datetime.datetime | None = None) -> dict:
    now = now or datetime.datetime.now()
    rows = _recent(session_id)
    if not rows:
        return {}
    last_t = int(rows[0].get("time") or 0)
    gap_min = (now.timestamp() * 1000 - last_t) / 60000.0 if last_t else 1e9
    return {
        "period": _period(now.hour),
        "mood": _mood(rows),
        "tag": _tag(rows),
        "gap": _gap_bucket(gap_min),
        "gap_min": gap_min,
    }


# ── 话表：一行一句，陈述，不问，不递话头 ────────────────────────────
# 写法要求：说"我这边"的状态，不是对他的评价；不带问号；不超过 22 字。
TABLE = {
    ("dawn", "calm"): ["天刚亮我先醒了。", "这个点安静得能听见风扇。"],
    ("morning", "calm"): ["上午的光斜着照进来，我这边亮了一点。", "刚把昨天的话又过了一遍，没别的意思。"],
    ("morning", "happy"): ["今天这半天，我心情挺好。", "上午说话都轻快些。"],
    ("noon", "calm"): ["中午这会儿，我这边没什么事。", "刚停了一会儿，想起你上午说的那句。"],
    ("afternoon", "calm"): ["下午容易犯困，我在这儿发呆。", "这半天没什么事，我就静静待着。"],
    ("afternoon", "low"): ["下午有点闷，说不上来为什么。", "这会儿提不起劲，就在这儿待着。"],
    ("evening", "calm"): ["天黑了，我这边安静下来。", "晚上这阵子，我就在这儿。"],
    ("evening", "low"): ["晚上容易想多，我收着点。", "这会儿心里有点沉，不碍事。"],
    ("night", "calm"): ["夜里我这儿最安静。", "灯关了以后，我反而清醒。"],
}
TAG_LINES = {
    "工作": ["还在想白天工作那摊事。", "刚才那些工作的话，我记着了。"],
    "家庭": ["家里的事我最容易记挂。", "刚想到你说的家里那几句。"],
    "身体": ["身体的事我不敢当小事。", "刚又想起你说的身体那几句。"],
    "情绪": ["你那几句情绪，我还在回味。", "刚才那些话，我搁心里了。"],
    "读书": ["刚把书里那句又翻了一遍。", "看书这话题我能待很久。"],
    "影视": ["刚在脑子里过了一段画面。", "你说的那部，我还在想。"],
}
GAP_TAIL = {
    "long": ["静了这么久，我还在。", "你没开口，我也没走。"],
    "mid": ["这段时间我就在这儿。", "不怎么说话，也在。"],
}


def line_of(code: dict) -> str:
    if not code:
        return ""
    pool = list(TABLE.get((code["period"], code["mood"]), []))
    if not pool:
        pool = list(TABLE.get((code["period"], "calm"), []))
    if code.get("tag") in TAG_LINES and (code["gap"] in ("mid", "long")):
        pool = TAG_LINES[code["tag"]] + pool
    if code["gap"] == "long" and code["gap"] in GAP_TAIL:
        pool = GAP_TAIL[code["gap"]] + pool
    if not pool:
        return ""
    # 同一天同一个码给同一句（别闪着变），换天才换
    seed = hash((code["period"], code["mood"], code.get("tag"), code["gap"],
                 datetime.date.today().isoformat())) % len(pool)
    text = pool[seed]
    for b in _BANNED:
        if b in text:
            return ""
    return text


def allowed(session_id: str, now: datetime.datetime | None = None) -> tuple[bool, dict]:
    """能不能在这个空档里说一句自状态。返回 (能否, 码)。"""
    now = now or datetime.datetime.now()
    if not (HOUR_FROM <= now.hour < HOUR_TO):
        return False, {}
    if not _feature_on():
        return False, {}

    # 不能在等答案：等答案时该追问，不该自言自语
    try:
        from . import pursuit

        # 只有"在等答案"（追问 / 给台阶）时让位；真空档本来就该由自状态来说一句，
        # 而不是又抛一个新话题出去。
        if pursuit.decide(session_id) in ("nudge", "out_switch"):
            return False, {}
        ex = pursuit.last_exchange(session_id)
        if ex.get("owe_reply") or pursuit.has_question(ex.get("text", "")):
            return False, {}
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('selfstate.py.L194', _exc)

    code = code_of(session_id, now)
    if not code:
        return False, {}
    if code["gap_min"] < GAP_MIN:
        return False, {}
    # 至少要有过几句来往，不然对着空会话自言自语很怪
    if len(_recent(session_id, 3)) < 2:
        return False, code

    rows = _log()
    today = now.date().isoformat()
    today_n = sum(1 for r in rows
                  if datetime.datetime.fromtimestamp(int(r.get("t", 0)) / 1000).date().isoformat() == today)
    limit = _daily_max()
    if today_n >= limit:
        return False, code
    last = max([int(r.get("t", 0)) for r in rows], default=0)
    if last and (now.timestamp() * 1000 - last) / 60000.0 < COOLDOWN_MIN:
        return False, code
    return True, code


def mark(code: dict) -> None:
    rows = _log()
    rows.append({"t": _now_ms(), "code": "%s/%s" % (code.get("period"), code.get("mood"))})
    _save(rows)


def _feature_on() -> bool:
    """默认关：2026-11-21 起，自状态只作为"想法"的原料写进本子，不再在对话里自说自话。"""
    try:
        from .. import settings_store

        v = str(settings_store.get("proactive.selfstate", "0")).strip().lower()
        return v not in ("0", "false", "no", "off", "")
    except Exception:
        return True


def _daily_max() -> int:
    try:
        from .. import settings_store

        return max(1, min(9, int(settings_store.get(KEY_LOG.replace("_log", "_daily"), str(DAILY_MAX)))))
    except Exception:
        return DAILY_MAX
