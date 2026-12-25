"""K640：状态→动作反应映射（OpenPets Reaction Mapping 思路的本地轻量版）。

- 状态来自动作表的判定轴：说话中 / 刚聊完 / 睡觉时段 / 写日记 / 话题标签 / 下午无聊 /
  情绪低 / 白天自由活动 / 夜间待机 / 出门在外；
- 用户可在设置里为每个状态指定一个动作；留空则按默认动作；
- 每次 /api/pet/action 或 /api/presence/action 真正命中状态时累加触发次数（同一状态
  10 分钟内只记一次，避免 30 秒轮询把次数刷虚）；
- 设置页改的是单项键 `avatar.map.<state>`（权威，显式空值=恢复默认）；旧版
  `avatar.reaction_map` JSON 仍同步写入并在单项键未写过时作为兼容回退；
- 映射不改动作表默认值。
"""
from __future__ import annotations

import json
import math
import time
from typing import Any

from .. import db

SETTING_KEY = "avatar.reaction_map"
DEDUPE_SECONDS = 600

# 状态 key、设置项、中文名；顺序就是设置页顺序
STATES: list[dict[str, str]] = [
    {"state": "speaking", "key": "avatar.map.speaking", "label": "正在说话"},
    {"state": "after_chat", "key": "avatar.map.after_chat", "label": "刚聊完"},
    {"state": "sleep", "key": "avatar.map.sleep", "label": "睡觉时段"},
    {"state": "write", "key": "avatar.map.write", "label": "深夜写日记"},
    {"state": "topic", "key": "avatar.map.topic", "label": "聊到读书/影视/工作"},
    {"state": "bored", "key": "avatar.map.bored", "label": "下午空窗"},
    {"state": "low_mood", "key": "avatar.map.low_mood", "label": "情绪低落"},
    {"state": "free_day", "key": "avatar.map.free_day", "label": "白天空闲"},
    {"state": "idle_night", "key": "avatar.map.idle_night", "label": "夜间待机"},
    {"state": "travel", "key": "avatar.map.travel", "label": "出门在外"},
]
STATE_BY_KEY = {s["key"]: s["state"] for s in STATES}
STATE_LABEL = {s["state"]: s["label"] for s in STATES}


def _options() -> list[tuple[str, str]]:
    from ..tasks import action as _action
    return [("", "按默认动作")] + list(_action.ACTIONS.items())


def schema_items() -> list[dict]:
    """给 settings_store.SCHEMA 用的设置项。"""
    opts = _options()
    out = []
    for s in STATES:
        out.append({
            "key": s["key"],
            "label": s["label"],
            "type": "select",
            "default": "",
            "options": opts,
            "desc": "这个状态下想让它做什么动作。留空=按默认；改完下一次轮询生效。",
        })
    return out


def _conn():
    conn = db.get_conn()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS action_state_stats ("
        "state TEXT PRIMARY KEY,"
        "triggered INTEGER NOT NULL DEFAULT 0,"
        "last_at INTEGER NOT NULL DEFAULT 0,"
        "last_action TEXT NOT NULL DEFAULT ''"
        ")"
    )
    return conn


def get_map() -> dict[str, str]:
    """返回 {state: action_id}，只保留合法且非空的值。

    K641 修复：设置页下拉改的是 SCHEMA 里的单项键 `avatar.map.<state>`（走通用
    POST /api/settings），不是 `avatar.reaction_map` JSON。此前这里只读 JSON，
    导致在设置页选了动作后实际不生效。现在以单项键为准（显式空值=恢复默认），
    单项键从未写过时才回退到 JSON，兼容旧数据和 /api/pet/reaction-map 写入。
    """
    from ..tasks import action as _action
    from ..settings_store import get as _get
    try:
        raw = _get(SETTING_KEY, "")
        data = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except Exception:
        data = {}
    out: dict[str, str] = {}
    if isinstance(data, dict):
        for st, act in data.items():
            if st in STATE_LABEL and isinstance(act, str) and act in _action.ACTIONS:
                out[st] = act
    for s in STATES:
        try:
            # 注意 get(key, None)：数据库里没这行返回 None；显式存成空串返回 ""。
            val = _get(s["key"], None)
        except Exception:
            continue
        if val is None:
            continue
        val = str(val).strip()
        if val in _action.ACTIONS:
            out[s["state"]] = val
        elif val in ("", "default"):
            out.pop(s["state"], None)      # 设置页选「按默认动作」时清掉 JSON 里的旧值
        else:
            out.pop(s["state"], None)      # 非法值不生效，也不回落到旧 JSON
    return out


def _safe_int(value, default: int = 0) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            out = float(value)
        except (TypeError, ValueError):
            return int(default)
        return int(out) if math.isfinite(out) else int(default)


def set_mapping(state: str, action_id: str) -> dict:
    """改一个状态的映射；action_id 为空或 'default' 表示恢复默认。"""
    from ..tasks import action as _action
    state = state.strip() if isinstance(state, str) else ""
    if state not in STATE_LABEL:
        raise ValueError("unknown_state")
    action_id = str(action_id if action_id is not None else "").strip()
    if action_id in ("", "default"):
        action_id = ""
    elif action_id not in _action.ACTIONS:
        raise ValueError("unknown_action")
    data = get_map()
    if action_id:
        data[state] = action_id
    else:
        data.pop(state, None)
    from ..settings_store import set as _set
    # K647：单项键才是权威；先写单项键，失败就整次放弃，避免 JSON 改了却实际不生效
    s = next((x for x in STATES if x["state"] == state), None)
    if s:
        _set(s["key"], action_id)
    # 旧版 JSON 同步写入；单项键已权威，JSON 失败不会让映射回退旧值
    try:
        _set(SETTING_KEY, json.dumps(data, ensure_ascii=False))
    except Exception:
        pass
    return snapshot()


def override_for(state: str) -> str:
    state = state.strip() if isinstance(state, str) else ""
    if not state:
        return ""
    return get_map().get(state, "")


def apply_to_decision(info: dict) -> dict:
    """把动作表返回的默认判定套上用户映射；保留 state / default_id 便于前端核对。

    K646：重复调用保持幂等——不覆盖第一次记下的 default_id，也不重复追加映射说明。
    """
    out = dict(info) if isinstance(info, dict) else {}
    state = str(out.get("state") or "").strip() or _state_from_id(out.get("id", ""))
    out["state"] = state
    out["default_id"] = str(out.get("default_id") or out.get("id") or "")
    base_why = str(out.get("why") or "")
    marker = "（按你的映射改成「"
    if marker in base_why:
        base_why = base_why.split(marker, 1)[0]
    act = override_for(state)
    if act:
        from ..tasks import action as _action
        out["id"] = act
        out["name"] = _action.ACTIONS.get(act, act)
        out["overridden"] = True
        out["why"] = base_why + marker + f"{_action.ACTIONS.get(act, act)}」）"
    else:
        out["overridden"] = False
        out["why"] = base_why
    return out


def _state_from_id(aid: str) -> str:
    """兼容手写 info（只给了 id）时推断状态。"""
    aid = str(aid or "").strip()
    if aid == "bubble":
        return "speaking"
    if aid == "desk":
        return "after_chat"
    if aid == "sleep":
        return "sleep"
    if aid == "write":
        return "write"
    if aid == "bored":
        return "bored"
    if aid == "travel":
        return "travel"
    if aid in ("read", "tv"):
        return "topic"
    if aid == "idle":
        return "idle_night"
    return "free_day"


def record_trigger(state: str, action_id: str, *, now: int | None = None) -> dict:
    """记录一次状态命中；同状态 10 分钟内只 +1。"""
    state = state.strip() if isinstance(state, str) else ""
    if state not in STATE_LABEL:
        return {}
    try:
        ts = int(now if now is not None else time.time())
    except (TypeError, ValueError, OverflowError):
        ts = int(time.time())
    conn = _conn()
    with db._lock:
        row = conn.execute(
            "SELECT triggered, last_at FROM action_state_stats WHERE state=?", (state,)
        ).fetchone()
        count = _safe_int(row["triggered"], 0) if row else 0
        last = _safe_int(row["last_at"], 0) if row else 0
        # K647：用“是否首次落库”判断，显式 now=0 也能正确计一次；时钟回拨/满 10 分钟仍计新一次
        counted = (row is None) or (ts < last) or (ts - last >= DEDUPE_SECONDS)
        if counted:
            count += 1
            conn.execute(
                "INSERT INTO action_state_stats(state, triggered, last_at, last_action) "
                "VALUES(?,?,?,?) ON CONFLICT(state) DO UPDATE SET "
                "triggered=excluded.triggered, last_at=excluded.last_at, last_action=excluded.last_action",
                (state, count, ts, str(action_id or "")),
            )
        else:
            conn.execute(
                "UPDATE action_state_stats SET last_action=? WHERE state=?", (str(action_id or ""), state)
            )
        conn.commit()
    return {"state": state, "triggered": count, "last_at": ts if counted else last}


def stats() -> dict[str, dict]:
    try:
        conn = _conn()
        rows = conn.execute(
            "SELECT state, triggered, last_at, last_action FROM action_state_stats"
        ).fetchall()
        out = {}
        for r in rows:
            st = str(r["state"] or "")
            if not st:
                continue
            out[st] = {"triggered": _safe_int(r["triggered"], 0),
                       "last_at": _safe_int(r["last_at"], 0),
                       "last_action": str(r["last_action"] or "")}
        return out
    except Exception:
        return {}


def snapshot() -> dict:
    from ..tasks import action as _action
    from ..settings_store import get as _get
    cur = get_map()
    st = stats()
    rows = []
    for s in STATES:
        info = st.get(s["state"]) or {}
        rows.append({
            "state": s["state"], "label": s["label"], "key": s["key"],
            "action": cur.get(s["state"], ""),
            "action_label": _action.ACTIONS.get(cur.get(s["state"], ""), "") if cur.get(s["state"]) else "",
            "triggered": int(info.get("triggered") or 0),
            "last_at": int(info.get("last_at") or 0),
            "last_action": info.get("last_action") or "",
        })
    return {"ok": True, "items": rows, "actions": list(_action.ACTIONS.items()),
            "note": "留空=按默认动作；同一状态 10 分钟内只记 1 次触发。"}


def decorate_settings_payload(payload: dict) -> dict:
    """在 /api/settings 的映射项 label 后追加「触发 N 次」，设置页零改动可读。"""
    try:
        st = stats()
        for g in payload.get("groups") or []:
            for it in g.get("items") or []:
                state = STATE_BY_KEY.get(it.get("key") or "")
                if not state:
                    continue
                n = int((st.get(state) or {}).get("triggered") or 0)
                base = str(it.get("label") or "")
                if "（触发 " not in base:
                    it["label"] = f"{base}（触发 {n} 次）"
                # 从 JSON 映射回填当前值，防止单独 settings 行与 JSON 不一致
                cur = get_map().get(state, "")
                values = payload.get("values")
                if isinstance(values, dict) and cur:
                    values[it["key"]] = cur
    except Exception:
        pass
    return payload