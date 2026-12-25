"""能力授权三态（A 栏，2026-11-21）。

三栏判断法里 A 栏的定义：**能不能对外做一件活**。
规矩（照 08 章抄）：

1. **表由我们定**——注册表写死在代码里，模型不能新增能力种类；
2. **开关由用户拨**——三态：`off` 关 / `once` 仅这次 / `on` 保持可用；
3. **闸门由代码落**——每次真的要用，都先问一次 `allow()`，用完把 `once` 收回；
4. **模型一寸不碰**——它不能给自己开权限，也读不到这张表。

「仅这次」的含义：**派活才动，办完就收**；不是"打开一次就一直开着"。
"""
from __future__ import annotations

import math
import time
import uuid

from .. import db

# 注册表：id -> (人话名字, 一句话说清会连到哪、走谁的账)
REGISTRY = {
    "web_search": ("联网搜索", "去公开网页搜一下（必应/百度），走你自己的网络"),
    "open_link": ("打开网页", "在浏览器里打开一个链接给你看"),
    "weather": ("天气", "查你所在城市的天气（免费接口，不定位）"),
    "tts": ("朗读", "把回复念出来（走你填的语音服务）"),
    "clipboard_read": ("读剪贴板", "读你复制的内容——默认关，开了才会看"),
}

STATES = ("off", "once", "on")

# 没写过行时的默认值：**已经能用的保持能用**，只有新增的敏感能力默认关。
# （2026-11-21 修正：一开始全默认 off，等于把用户原来能用的联网搜索一夜之间关掉了。）
DEFAULT_STATE = {
    "web_search": "on",
    "open_link": "on",
    "weather": "on",
    "tts": "on",
    "clipboard_read": "off",
}


def _now() -> int:
    return int(time.time() * 1000)


def _conn():
    return db.get_conn()


def _key(key) -> str:
    if isinstance(key, str):
        return key
    if key is None:
        return ""
    return str(key)


def _norm_state(value) -> str:
    if isinstance(value, str):
        v = value.strip().lower()
        if v in STATES:
            return v
    return "off"


def _safe_uses(value) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        f = float(value)
        if not math.isfinite(f):
            return 0
        return max(0, int(f))
    except (TypeError, ValueError, OverflowError):
        return 0


def _row(key: str):
    return _conn().execute("SELECT * FROM capabilities WHERE key=?", (key,)).fetchone()


def state_of(key: str) -> str:
    k = _key(key)
    r = _row(k)
    if r:
        return _norm_state(r["state"])
    return DEFAULT_STATE.get(k, "off")


def all_states() -> list[dict]:
    out = []
    for k, (name, desc) in REGISTRY.items():
        r = _row(k)
        out.append({
            "key": k, "name": name, "desc": desc,
            "state": _norm_state(r["state"]) if r else DEFAULT_STATE.get(k, "off"),
            "uses": _safe_uses(r["uses"]) if r else 0,
            "last_used_at": r["last_used_at"] if r else None,
        })
    return out


def set_state(key: str, state: str, why: str = "user") -> str:
    if not isinstance(key, str) or key not in REGISTRY:
        raise ValueError("没有这个能力")
    if not isinstance(state, str):
        raise ValueError("三态只有 off/once/on")
    state_norm = state.strip().lower()
    if state_norm not in STATES:
        raise ValueError("三态只有 off/once/on")
    if isinstance(why, str):
        why_s = why.strip()
    elif why is None:
        why_s = ""
    else:
        why_s = str(why).strip()
    if not why_s:
        why_s = "user"
    detail = f"{state_norm} by {why_s}"[:200]
    c = _conn()
    with db._lock:
        c.execute(
            "INSERT INTO capabilities(key, state, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
            (key, state_norm, _now()),
        )
        c.execute("INSERT INTO cap_audit(id, key, action, detail, created_at) VALUES(?,?,?,?,?)",
                  (uuid.uuid4().hex, key, "grant", detail, _now()))
        c.commit()
    return state_norm


def allow(key: str) -> bool:
    """真要用之前问一句。`once` 在**用完之后**收回，不是用之前。"""
    k = _key(key)
    if k not in REGISTRY:
        return False
    return state_of(k) in ("once", "on")


def mark_used(key: str, detail: str = "") -> None:
    """记一次使用；如果是 `once`，用完就收回 off。"""
    k = _key(key)
    if k not in REGISTRY:
        return
    if isinstance(detail, str):
        detail_s = detail
    elif detail is None:
        detail_s = ""
    else:
        detail_s = str(detail)
    c = _conn()
    now = _now()
    with db._lock:
        cur = c.execute("SELECT state FROM capabilities WHERE key=?", (k,)).fetchone()
        if cur is not None:
            c.execute("UPDATE capabilities SET uses=COALESCE(uses,0)+1, last_used_at=? WHERE key=?",
                      (now, k))
            cur_state = _norm_state(cur["state"])
        else:
            # K630：默认开启的能力（web_search 等）从来没写过 capabilities 行，
            # 原 UPDATE 命中 0 行，导致用量统计永远 uses=0 / last_used_at=None。
            cur_state = _norm_state(DEFAULT_STATE.get(k, "off"))
            c.execute(
                "INSERT INTO capabilities(key, state, uses, last_used_at, updated_at) "
                "VALUES(?,?,?,?,?)",
                (k, cur_state, 1, now, now),
            )
        c.execute("INSERT INTO cap_audit(id, key, action, detail, created_at) VALUES(?,?,?,?,?)",
                  (uuid.uuid4().hex, k, "use", detail_s[:200], now))
        if cur_state == "once":
            c.execute("UPDATE capabilities SET state='off', updated_at=? WHERE key=?", (now, k))
            c.execute("INSERT INTO cap_audit(id, key, action, detail, created_at) VALUES(?,?,?,?,?)",
                      (uuid.uuid4().hex, k, "revoke", "once 用完自动收回", now))
        c.commit()


def audit(limit: int = 50) -> list[dict]:
    # K631：负 limit 会返回整表，统一夹到 1..200。
    if isinstance(limit, bool):
        n = 50
    else:
        try:
            n = int(limit)
        except (TypeError, ValueError, OverflowError):
            n = 50
    n = max(1, min(n, 200))
    rows = _conn().execute(
        "SELECT key, action, detail, created_at FROM cap_audit ORDER BY created_at DESC LIMIT ?",
        (n,),
    ).fetchall()
    return [dict(r) for r in rows]
