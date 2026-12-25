"""角色社交引擎（K570 起）：没人找他们时，角色之间按性格和关系自己来往。

不是均匀随机，也不是强制剧情：
- 关系是多维、可不对称的（熟悉 / 好感 / 信任 / 默契），会随私聊、朋友圈互动、结伴旅行慢慢变；
- 谁主动找谁看性格（活泼外向的更常串门，冷淡话少的很少主动）+ 关系 + 未聊完的话题；
- 允许「这次什么都不做」，也允许邀请被婉拒；
- 有原因、有期限的负面情绪（烦 / 气 / 别扭 / 低落），会衰减，不越界不病理化；
- 生成文字统一走 writing_style 的大白话白描口径；模型不可用时用确定性口语兜底。

存储：`<角色根目录>/characters/social.db`（跨角色共享的社交账本，不改各角色自己的记忆库）。
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import characters as chars
from . import writing_style as ws

_local = threading.local()
_lock = threading.RLock()
_tick_guard = threading.Lock()   # K628：tick 单飞，防后台调度/手动触发并发重复动作
_SCHEMA_READY: set[str] = set()

MOODS = ("calm", "happy", "annoyed", "angry", "sulky", "low", "sad")
MOOD_LABELS = {
    "calm": "平静", "happy": "高兴", "annoyed": "有点烦", "angry": "生气",
    "sulky": "闹别扭", "low": "没劲", "sad": "难过",
}
_MOOD_HOURS = {"calm": 0, "happy": 3.0, "annoyed": 2.0, "angry": 1.0, "sulky": 3.0, "low": 5.0, "sad": 6.0}

# 目的地、主题、天数（都是普通周末能去的地方，不写攻略腔）
TRIP_PLANS = (
    ("杭州西湖", "看水发呆", 2),
    ("苏州平江路", "逛吃两日", 2),
    ("南京夫子庙", "逛吃两日", 2),
    ("成都玉林路", "逛吃两日", 2),
    ("厦门鼓浪屿", "看海发呆", 2),
    ("青岛栈桥", "看海发呆", 1),
    ("大理古城", "慢慢逛两天", 2),
    ("长沙橘子洲", "逛吃两日", 2),
)

DM_MOTIVES = ("greeting", "share", "care", "continue")
_MOMENT_FALLBACK_COMMENTS = ("这个不错。", "哈哈，挺好。", "看着就舒服。", "可以啊。", "我也想去。")


def _now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def _db_path() -> Path:
    chars.ensure()
    d = chars.base_dir() / "characters"
    d.mkdir(parents=True, exist_ok=True)
    return d / "social.db"


def _conn() -> sqlite3.Connection:
    p = _db_path()
    key = str(p.resolve())
    conn = getattr(_local, "conn", None)
    gen = getattr(_local, "gen", None)
    if conn is not None and gen != key:
        try:
            conn.close()
        except Exception:
            pass
        conn = None
    if conn is None:
        conn = sqlite3.connect(str(p), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        _local.conn = conn
        _local.gen = key
    if key not in _SCHEMA_READY:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS social_relations (
                owner_id TEXT NOT NULL,
                peer_id TEXT NOT NULL,
                familiarity REAL NOT NULL DEFAULT 0.18,
                affection REAL NOT NULL DEFAULT 0.15,
                trust REAL NOT NULL DEFAULT 0.15,
                rapport REAL NOT NULL DEFAULT 0.10,
                unfinished INTEGER NOT NULL DEFAULT 0,
                unfinished_topic TEXT NOT NULL DEFAULT '',
                last_talk_at INTEGER NOT NULL DEFAULT 0,
                last_like_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (owner_id, peer_id)
            );
            CREATE TABLE IF NOT EXISTS social_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL DEFAULT '',
                sender_id TEXT NOT NULL,
                recipient_id TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_social_messages_pair
                ON social_messages(sender_id, recipient_id, id);
            CREATE TABLE IF NOT EXISTS social_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                actor_id TEXT NOT NULL DEFAULT '',
                target_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                meta TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_social_events_created
                ON social_events(created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS social_moment_actions (
                owner_id TEXT NOT NULL,
                moment_id INTEGER NOT NULL,
                actor_id TEXT NOT NULL,
                liked INTEGER NOT NULL DEFAULT 0,
                comment TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                PRIMARY KEY (owner_id, moment_id, actor_id)
            );
            CREATE TABLE IF NOT EXISTS social_trips (
                id TEXT PRIMARY KEY,
                destination TEXT NOT NULL,
                theme TEXT NOT NULL DEFAULT '',
                member_ids TEXT NOT NULL DEFAULT '[]',
                declined_ids TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'ongoing',
                story TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                started_at INTEGER NOT NULL DEFAULT 0,
                ends_at INTEGER NOT NULL DEFAULT 0,
                meta TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS social_moods (
                character_id TEXT PRIMARY KEY,
                mood TEXT NOT NULL DEFAULT 'calm',
                intensity REAL NOT NULL DEFAULT 0.0,
                cause TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0,
                decay_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS social_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.commit()
        _SCHEMA_READY.add(key)
    return conn


def _state_get(key: str, default: str = "") -> str:
    try:
        row = _conn().execute("SELECT value FROM social_state WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default
    except Exception:
        return default


def _state_set(key: str, value: str) -> None:
    conn = _conn()
    with _lock:
        conn.execute(
            "INSERT INTO social_state(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        conn.commit()


def _state_int(key: str, default: int = 0) -> int:
    try:
        return int(float(_state_get(key, str(default)) or default))
    except Exception:
        return default


def _setting_num(key: str, default: float) -> float:
    try:
        return float(_state_get(f"setting.{key}", str(default)) or default)
    except Exception:
        return float(default)


def set_setting(key: str, value) -> None:
    _state_set(f"setting.{key}", str(value))


def is_auto_enabled() -> bool:
    # K631：统一用 to_bool 解析，避免 "false"/"off" 被当成开启。
    try:
        from .. import settings_store as _ss
        return _ss.to_bool(_state_get("auto_enabled", "1"), True)
    except Exception:
        return _state_get("auto_enabled", "1") != "0"


def set_auto_enabled(enabled: bool) -> bool:
    _state_set("auto_enabled", "1" if enabled else "0")
    return is_auto_enabled()


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(v)))


def _parse_json(text: str, default):
    try:
        v = json.loads(text or "")
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


# ---------------------------------------------------------------------------
# 角色与性格
# ---------------------------------------------------------------------------
def _char_items() -> list[dict]:
    try:
        return [it for it in chars.list_items() if it.get("id")]
    except Exception:
        return []


def traits_of(item_or_cid) -> dict:
    """给调度/提示词用的性格画像（数值只做权重，不进模型提示词）。"""
    if isinstance(item_or_cid, dict):
        item = item_or_cid
    else:
        cid = str(item_or_cid or "")
        item = next((x for x in _char_items() if x.get("id") == cid), {"id": cid})
    p = chars.personality_profile(item)
    d = p["dims"]
    extra = float(d.get("extraversion", 0.5))
    agree = float(d.get("agreeableness", 0.5))
    sens = float(d.get("sensitivity", 0.5))
    curious = float(d.get("curiosity", 0.5))
    order = float(d.get("orderliness", 0.5))
    soc = _clamp(0.55 * extra + 0.25 * agree + 0.20 * curious)
    return {
        "extraversion": extra, "agreeableness": agree, "sensitivity": sens,
        "curiosity": curious, "orderliness": order,
        "sociability": round(soc, 4),
        "expression": dict(p.get("expression") or {}),
        "social": dict(p.get("social") or {}),
        "likes": list(p.get("likes") or []),
        "dislikes": list(p.get("dislikes") or []),
        "source": p.get("source") or "derived",
    }


def _shared_likes(a: dict, b: dict) -> int:
    la = {str(x) for x in (traits_of(a).get("likes") or [])}
    lb = {str(x) for x in (traits_of(b).get("likes") or [])}
    return len(la & lb)


def shared_likes(a: dict, b: dict) -> int:
    return _shared_likes(a, b)


# ---------------------------------------------------------------------------
# 关系
# ---------------------------------------------------------------------------
def _rel_row_to_dict(row) -> dict:
    return {
        "owner_id": row["owner_id"],
        "peer_id": row["peer_id"],
        "familiarity": round(float(row["familiarity"]), 4),
        "affection": round(float(row["affection"]), 4),
        "trust": round(float(row["trust"]), 4),
        "rapport": round(float(row["rapport"]), 4),
        "unfinished": bool(row["unfinished"]),
        "unfinished_topic": row["unfinished_topic"] or "",
        "last_talk_at": int(row["last_talk_at"] or 0),
        "last_like_at": int(row["last_like_at"] or 0),
        "updated_at": int(row["updated_at"] or 0),
    }


def _default_relation(owner_id: str, peer_id: str) -> dict:
    return {
        "owner_id": owner_id, "peer_id": peer_id,
        "familiarity": 0.18, "affection": 0.15, "trust": 0.15, "rapport": 0.10,
        "unfinished": False, "unfinished_topic": "", "last_talk_at": 0,
        "last_like_at": 0, "updated_at": 0,
    }


def get_relation(owner_id: str, peer_id: str) -> dict:
    row = _conn().execute(
        "SELECT * FROM social_relations WHERE owner_id=? AND peer_id=?", (owner_id, peer_id)
    ).fetchone()
    return _rel_row_to_dict(row) if row is not None else _default_relation(owner_id, peer_id)


def _ensure_relation(owner_id: str, peer_id: str, now: int = 0) -> dict:
    conn = _conn()
    with _lock:
        conn.execute(
            "INSERT OR IGNORE INTO social_relations(owner_id, peer_id, updated_at) VALUES(?,?,?)",
            (owner_id, peer_id, now or _now_ms()),
        )
        conn.commit()
    return get_relation(owner_id, peer_id)


def set_relation(owner_id: str, peer_id: str, **fields) -> dict:
    """测试/初始化用：直接设某一方向的四个维度或未完成话题。"""
    if not owner_id or not peer_id or owner_id == peer_id:
        raise ValueError("关系两端要是两个不同的角色")
    now = int(fields.pop("now", 0) or _now_ms())
    _ensure_relation(owner_id, peer_id, now)
    allowed = {"familiarity", "affection", "trust", "rapport"}
    sets: list[str] = []
    vals: list = []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k}=?")
            vals.append(_clamp(float(v)))
        elif k == "unfinished":
            sets.append("unfinished=?")
            vals.append(1 if v else 0)
        elif k == "unfinished_topic":
            sets.append("unfinished_topic=?")
            vals.append(str(v or "")[:100])
        elif k == "last_talk_at":
            sets.append("last_talk_at=?")
            vals.append(int(v or 0))
        elif k == "last_like_at":
            sets.append("last_like_at=?")
            vals.append(int(v or 0))
    sets.append("updated_at=?")
    vals.append(now)
    with _lock:
        conn = _conn()
        conn.execute(
            f"UPDATE social_relations SET {', '.join(sets)} WHERE owner_id=? AND peer_id=?",
            (*vals, owner_id, peer_id),
        )
        conn.commit()
    return get_relation(owner_id, peer_id)


def _bump_direction(owner_id: str, peer_id: str, now: int, *, fam=0.0, aff=0.0, trust=0.0,
                    rap=0.0, talk=False, like=False, unfinished=None, topic=None) -> dict:
    cur = _ensure_relation(owner_id, peer_id, now)
    nf = _clamp(cur["familiarity"] + fam)
    na = _clamp(cur["affection"] + aff)
    nt = _clamp(cur["trust"] + trust)
    nr = _clamp(cur["rapport"] + rap)
    unf = cur["unfinished"] if unfinished is None else bool(unfinished)
    top = cur["unfinished_topic"] if topic is None else str(topic or "")[:100]
    if not unf and unfinished is not False:
        top = ""
    if unfinished is False:
        top = ""
    conn = _conn()
    with _lock:
        conn.execute(
            "UPDATE social_relations SET familiarity=?, affection=?, trust=?, rapport=?, "
            "unfinished=?, unfinished_topic=?, last_talk_at=?, last_like_at=?, updated_at=? "
            "WHERE owner_id=? AND peer_id=?",
            (nf, na, nt, nr, 1 if unf else 0, top,
             now if talk else cur["last_talk_at"],
             now if like else cur["last_like_at"], now, owner_id, peer_id),
        )
        conn.commit()
    return get_relation(owner_id, peer_id)


def update_relationship(a_id: str, b_id: str, now: int, *, fam=0.05, aff_ab=0.04, aff_ba=0.03,
                        trust=0.03, rap=0.03, talk=True) -> tuple[dict, dict]:
    """双向往来：A 看 B、B 看 A 分别按对方性格小幅不等地涨。"""
    if not a_id or not b_id or a_id == b_id:
        return get_relation(a_id, b_id), get_relation(b_id, a_id)
    ta = traits_of(a_id)
    tb = traits_of(b_id)
    ra = _bump_direction(
        a_id, b_id, now,
        fam=fam * (0.75 + 0.5 * tb["extraversion"]),
        aff=aff_ab * (0.70 + 0.6 * tb["agreeableness"]),
        trust=trust * (0.75 + 0.5 * tb["agreeableness"]),
        rap=rap * (0.75 + 0.5 * tb["curiosity"]),
        talk=talk,
    )
    rb = _bump_direction(
        b_id, a_id, now,
        fam=fam * 0.92 * (0.75 + 0.5 * ta["extraversion"]),
        aff=aff_ba * (0.70 + 0.6 * ta["agreeableness"]),
        trust=trust * 0.92 * (0.75 + 0.5 * ta["agreeableness"]),
        rap=rap * 0.92 * (0.75 + 0.5 * ta["curiosity"]),
        talk=talk,
    )
    return ra, rb


def relation_label(rel: dict) -> str:
    f = float(rel.get("familiarity") or 0)
    a = float(rel.get("affection") or 0)
    t = float(rel.get("trust") or 0)
    r = float(rel.get("rapport") or 0)
    avg = (a + t + r) / 3.0
    if f < 0.25 and avg < 0.25:
        return "还不太熟"
    if avg >= 0.72:
        return "关系很铁"
    if avg >= 0.52:
        return "关系挺好"
    if avg >= 0.34:
        return "处得还行"
    if f >= 0.45:
        return "认识挺久，但不算太亲近"
    return "普通认识"


def _pair_mutual(a_id: str, b_id: str) -> float:
    ra = get_relation(a_id, b_id)
    rb = get_relation(b_id, a_id)
    return (float(ra["affection"]) + float(rb["affection"])) / 2.0


# ---------------------------------------------------------------------------
# 情绪（有原因、有强度、会衰减）
# ---------------------------------------------------------------------------
def _mood_row_to_dict(row) -> dict:
    mood = str(row["mood"] or "calm")
    return {
        "character_id": row["character_id"], "mood": mood,
        "label": MOOD_LABELS.get(mood, mood),
        "intensity": round(float(row["intensity"] or 0), 3),
        "cause": row["cause"] or "",
        "updated_at": int(row["updated_at"] or 0),
        "decay_at": int(row["decay_at"] or 0),
        "active": mood != "calm",
    }


def get_mood(character_id: str, now: int | None = None) -> dict:
    now = int(now if now is not None else _now_ms())
    row = _conn().execute("SELECT * FROM social_moods WHERE character_id=?", (character_id,)).fetchone()
    if row is None:
        return {"character_id": character_id, "mood": "calm", "label": MOOD_LABELS["calm"],
                "intensity": 0.0, "cause": "", "updated_at": 0, "decay_at": 0, "active": False}
    d = _mood_row_to_dict(row)
    if d["active"] and d["decay_at"] > 0 and now >= d["decay_at"]:
        return apply_mood(character_id, "calm", 0.0, "", now=now)
    return d


def apply_mood(character_id: str, mood: str, intensity: float = 0.5, cause: str = "",
               now: int | None = None, duration_ms: int | None = None) -> dict:
    mood = str(mood or "calm")
    if mood not in MOODS:
        raise ValueError(f"不认识的情绪：{mood}")
    now = int(now if now is not None else _now_ms())
    inten = _clamp(float(intensity or 0.0))
    if mood == "calm" or inten <= 0.0:
        mood, inten, cause, decay_at = "calm", 0.0, "", 0
    else:
        inten = max(0.1, inten)  # 有情绪时至少给一点强度，避免「挂着情绪但其实没事」
        dur = int(duration_ms) if duration_ms is not None else int(
            _MOOD_HOURS.get(mood, 2.0) * (0.65 + 0.7 * inten) * 3600_000
        )
        decay_at = now + max(60_000, dur)
    conn = _conn()
    with _lock:
        conn.execute(
            "INSERT INTO social_moods(character_id, mood, intensity, cause, updated_at, decay_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(character_id) DO UPDATE SET "
            "mood=excluded.mood, intensity=excluded.intensity, cause=excluded.cause, "
            "updated_at=excluded.updated_at, decay_at=excluded.decay_at",
            (character_id, mood, round(inten, 3), str(cause or "")[:120], now, decay_at),
        )
        conn.commit()
    row = conn.execute("SELECT * FROM social_moods WHERE character_id=?", (character_id,)).fetchone()
    return _mood_row_to_dict(row)


def clear_mood(character_id: str, now: int | None = None) -> dict:
    return apply_mood(character_id, "calm", 0.0, "", now=now)


def decay_moods(now: int | None = None) -> int:
    now = int(now if now is not None else _now_ms())
    rows = _conn().execute(
        "SELECT character_id FROM social_moods WHERE mood!='calm' AND decay_at>0 AND decay_at<=?",
        (now,),
    ).fetchall()
    for r in rows:
        apply_mood(r["character_id"], "calm", 0.0, "", now=now)
    return len(rows)


def mood_block(character_id: str, now: int | None = None) -> str:
    m = get_mood(character_id, now=now)
    if not m.get("active") or m["mood"] == "calm":
        return ""
    cause = (m.get("cause") or "").strip()
    why = f"因为{cause}" if cause else ""
    mood = m["mood"]
    if mood == "happy":
        line = f"你现在心情不错{('，' + cause) if cause else ''}，说话可以轻快一点，但别刻意卖萌。"
    elif mood == "annoyed":
        line = f"你现在有点烦{('，' + why) if why else ''}。可以直说有点烦，但别骂人、别阴阳怪气个没完。"
    elif mood == "angry":
        line = f"你现在正在生气{('，' + why) if why else ''}。脾气上来可以顶一句、把话说重一点，但别搞人身攻击、别威胁、别翻旧账没完。"
    elif mood == "sulky":
        line = f"你现在有点闹别扭/赌气{('，' + why) if why else ''}。可能嘴上说没事、回得短，或者憋不住问一句，但别冷暴力、别死缠烂打。"
    elif mood == "low":
        line = f"你现在有点低落、没劲{('，' + why) if why else ''}。可以少说话、直说提不起劲，但别装病、别把「治好你」压给别人。"
    else:
        line = f"你现在有点难过{('，' + why) if why else ''}。可以直说难受，但别拿难过逼别人就范，也别碰自伤/轻生这种话。"
    return (
        "\n\n【你此刻的情绪（自然带出来，别演过头）】\n"
        + "- " + line + "\n"
        "- 情绪是按你性格来的，过一阵会缓下来；不羞辱人、不威胁离开、不拿情绪拿捏别人、"
        "不碰自伤/轻生/离家出走这种话。"
    )


# ---------------------------------------------------------------------------
# 事件 / 消息
# ---------------------------------------------------------------------------
def _event_public(row) -> dict:
    meta = _parse_json(row["meta"] or "{}", {})
    return {
        "id": int(row["id"]), "event_id": row["event_id"], "kind": row["kind"],
        "actor_id": row["actor_id"] or "", "target_id": row["target_id"] or "",
        "title": row["title"] or "", "content": row["content"] or "",
        "meta": meta, "created_at": int(row["created_at"] or 0),
    }


def _record_event(kind: str, actor_id: str, target_id: str, title: str, content: str,
                  meta: dict | None, now: int, event_id: str | None = None) -> dict:
    event_id = str(event_id or "").strip() or ("ev_" + uuid.uuid4().hex[:12])
    conn = _conn()
    with _lock:
        cur = conn.execute(
            "INSERT INTO social_events(event_id, kind, actor_id, target_id, title, content, meta, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (event_id, kind, actor_id or "", target_id or "", title or "", content or "",
             json.dumps(meta or {}, ensure_ascii=False), now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM social_events WHERE id=?", (cur.lastrowid,)).fetchone()
    out = _event_public(row)
    out["meta"].setdefault("event_id", event_id)
    return out


def list_events(limit: int = 50, kind: str = "") -> list[dict]:
    lim = max(1, min(int(limit or 50), 200))
    conn = _conn()
    if kind:
        rows = conn.execute(
            "SELECT * FROM social_events WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, lim)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM social_events ORDER BY id DESC LIMIT ?", (lim,)
        ).fetchall()
    return [_event_public(r) for r in rows]


def _insert_message(event_id: str, sender_id: str, recipient_id: str, content: str, now: int) -> int:
    conn = _conn()
    with _lock:
        cur = conn.execute(
            "INSERT INTO social_messages(event_id, sender_id, recipient_id, content, created_at) "
            "VALUES(?,?,?,?,?)",
            (event_id, sender_id, recipient_id, content, now),
        )
        conn.commit()
        return int(cur.lastrowid)


def _messages_public(rows) -> list[dict]:
    return [
        {"id": int(r["id"]), "event_id": r["event_id"] or "",
         "sender_id": r["sender_id"], "recipient_id": r["recipient_id"],
         "content": r["content"], "created_at": int(r["created_at"] or 0)}
        for r in rows
    ]


def recent_pair_messages(a_id: str, b_id: str, limit: int = 8) -> list[dict]:
    lim = max(1, min(int(limit or 8), 30))
    rows = _conn().execute(
        "SELECT * FROM (SELECT * FROM social_messages WHERE "
        "(sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?) "
        "ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (a_id, b_id, b_id, a_id, lim),
    ).fetchall()
    return _messages_public(rows)


def list_messages(limit: int = 80) -> list[dict]:
    lim = max(1, min(int(limit or 80), 200))
    rows = _conn().execute(
        "SELECT * FROM social_messages ORDER BY id DESC LIMIT ?", (lim,)
    ).fetchall()
    return list(reversed(_messages_public(rows)))


# ---------------------------------------------------------------------------
# LLM 生成与口语兜底
# ---------------------------------------------------------------------------
def _clean_generated(text: str, name: str, max_chars: int = 120) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    for pat in (
        rf"^\s*【{re.escape(name)}】\s*[:：]?\s*",
        rf"^\s*\[{re.escape(name)}\]\s*[:：]?\s*",
        rf"^\s*{re.escape(name)}\s*[:：]\s*",
    ):
        t = re.sub(pat, "", t, count=1)
    t = ws.clean_text(t, max_chars=max_chars)
    if t in ("……", "...", "…", "嗯", "哦"):
        return ""
    return t


def _social_llm(cid: str, name: str, system_extra: str, user_prompt: str, max_chars: int = 120) -> str:
    try:
        with chars.use_context(cid):
            from ..llm import prompt as _prompt, client as _llm_client
            base = _prompt.build_system_prompt()
            system = (
                base
                + f"\n\n【你现在不是在跟用户聊天，是按自己的性子跟别人来往】\n你是「{name}」。"
                + system_extra
                + mood_block(cid)
                + ws.block()
            )
            msgs = [
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ]
            raw = _llm_client.chat(msgs, max_tokens=220)
            return _clean_generated(raw, name, max_chars=max_chars)
    except Exception:
        return ""


def _relation_prompt(a_item: dict, b_item: dict, rel: dict) -> str:
    bname = str(b_item.get("name") or "对方")
    lines = [f"你跟「{bname}」的关系：{relation_label(rel)}。按这个亲疏自然说话，不要报数字。"]
    if rel.get("unfinished") and rel.get("unfinished_topic"):
        lines.append(f"你们上次聊到「{str(rel['unfinished_topic'])[:60]}」还没聊完，可以接着问。")
    if _shared_likes(a_item, b_item):
        lines.append("你们有些共同爱好，聊起来可以带一句。")
    return "\n".join(lines)


def _name_of(cid: str, items: list[dict] | None = None) -> str:
    items = items if items is not None else _char_items()
    it = next((x for x in items if x.get("id") == cid), None)
    return str((it or {}).get("name") or cid)


# ---------------------------------------------------------------------------
# 权重：谁主动、找谁
# ---------------------------------------------------------------------------
def mood_factor(character_id: str, now: int | None = None) -> float:
    """负面情绪时主动社交/互动意愿下降；高兴时略高。"""
    m = get_mood(character_id, now=now)
    if not m.get("active"):
        return 1.0
    return {
        "happy": 1.15,
        "annoyed": 0.65,
        "sulky": 0.60,
        "angry": 0.40,
        "low": 0.45,
        "sad": 0.40,
    }.get(str(m.get("mood") or "calm"), 1.0)


def actor_weight(item: dict, now: int | None = None) -> float:
    t = traits_of(item)
    # 0.08 + 2.4 * 社交度^1.4：安静的约 0.8，活泼的约 2.5，差三倍左右
    w = 0.08 + 2.4 * (t["sociability"] ** 1.4)
    return max(0.01, w * mood_factor(str(item.get("id") or ""), now=now))


def pick_dm_actor(items: list[dict], rng: random.Random | None = None, now: int | None = None) -> dict:
    rng = rng or random.Random()
    pairs = [(actor_weight(it, now=now), it) for it in items]
    return _weighted_pick_obj(pairs, rng)


def partner_weight(actor_id: str, peer: dict, now: int, rel: dict | None = None) -> float:
    rel = rel or get_relation(actor_id, str(peer.get("id")))
    rev = get_relation(str(peer.get("id")), actor_id)
    actor_item = next((x for x in _char_items() if x.get("id") == actor_id), {"id": actor_id})
    shared = _shared_likes(actor_item, peer)
    aff = float(rel.get("affection") or 0.0)
    w = (
        0.16
        + 2.4 * (aff ** 1.6)
        + (0.90 if rel.get("unfinished") else 0.0)
        + 0.35 * min(shared, 3)
        + 0.30 * (float(rev.get("affection") or 0.0) ** 1.2)
        + 0.15 * float(rel.get("trust") or 0.0)
    )
    last = int(rel.get("last_talk_at") or 0)
    if last > 0:
        gap_h = max(0.0, (now - last) / 3600_000.0)
        if gap_h < 3:
            w *= 0.10
        elif gap_h < 12:
            w *= 0.45
    else:
        w *= 1.05
    return max(0.01, w)


def pick_dm_partner(items: list[dict], actor_id: str, now: int, rng: random.Random | None = None) -> dict | None:
    rng = rng or random.Random()
    cands = [it for it in items if it.get("id") != actor_id]
    if not cands:
        return None
    pairs = [(partner_weight(actor_id, it, now), it) for it in cands]
    return _weighted_pick_obj(pairs, rng)


def _weighted_pick_obj(pairs: list[tuple[float, object]], rng: random.Random):
    total = sum(max(0.0, float(w)) for w, _ in pairs)
    if total <= 0 or not pairs:
        return None
    r = rng.random() * total
    acc = 0.0
    for w, obj in pairs:
        acc += max(0.0, float(w))
        if r <= acc:
            return obj
    return pairs[-1][1]


def _weighted_action(actions: list[tuple[float, str]], rng: random.Random) -> str:
    return str(_weighted_pick_obj([(w, a) for w, a in actions], rng) or actions[0][1])


# ---------------------------------------------------------------------------
# 私聊
# ---------------------------------------------------------------------------
def _dm_motive(actor_item: dict, peer_item: dict, rel: dict, rng: random.Random) -> str:
    if rel.get("unfinished") and rel.get("unfinished_topic"):
        if rng.random() < 0.72:
            return "continue"
    t = traits_of(actor_item)
    w_share = 0.28 + 0.30 * t["curiosity"]
    w_care = 0.16 + 0.34 * t["agreeableness"]
    w_greet = max(0.16, 1.0 - w_share - w_care)
    return _weighted_action([(w_greet, "greeting"), (w_share, "share"), (w_care, "care")], rng)


def _dm_fallback_a(actor_name: str, peer_name: str, motive: str, topic: str) -> str:
    if motive == "continue" and topic:
        return f"对了，上次说到「{topic[:24]}」，后来你咋想的？"
    if motive == "care":
        return f"{peer_name}，你今天还好吧？别太累了。"
    if motive == "share":
        return f"{peer_name}，刚闲着没事，突然想起你。最近有啥好玩的吗？"
    return f"{peer_name}，在干嘛呢？"


def _dm_fallback_b(actor_name: str, motive: str) -> str:
    if motive == "continue":
        return "我想了想，还是按之前说的来吧，不用折腾了。"
    if motive == "care":
        return "我还行，谢谢你问。你也别太累。"
    if motive == "share":
        return "我这边也没啥大事，就那样。你最近怎么样？"
    return "还行，老样子。你呢？"


def _dm_lines(actor: dict, peer: dict, rel: dict, motive: str, now: int) -> tuple[str, str, bool, bool]:
    a_name = str(actor.get("name") or actor["id"])
    b_name = str(peer.get("name") or peer["id"])
    topic = str(rel.get("unfinished_topic") or "")
    rel_block = _relation_prompt(actor, peer, rel)
    if motive == "continue":
        ask_a = (
            f"你们上次聊到「{topic[:80]}」还没聊完。现在你找{b_name}接着问一句，看对方后来咋想的。"
            "用一两句大白话，像发消息，别重复整段，不加名字前缀、不加引号或动作括号。"
        )
    elif motive == "care":
        ask_a = f"你想起{b_name}，想问问对方最近咋样、累不累。写一两句大白话，像发消息，不加名字前缀、不加引号或动作括号。"
    elif motive == "share":
        ask_a = (
            f"你闲着没事想找{b_name}分享一句近况或随口说件小事。写一两句大白话，像发消息；"
            "没具体素材就说得自然一点，别编人名和数字，不加名字前缀、不加引号或动作括号。"
        )
    else:
        ask_a = f"你闲着没事，想找{b_name}随口打个招呼。写一两句大白话，像发消息，不加名字前缀、不加引号或动作括号。"
    line_a = _social_llm(actor["id"], a_name, "\n" + rel_block + "\n" + ask_a, ask_a, max_chars=100)
    used_fallback_a = not bool(line_a)
    if not line_a:
        line_a = _dm_fallback_a(a_name, b_name, motive, topic)
    # 对方回应时看到的是 A 刚发来的话，关系也按 B 自己的视角给
    rel_b = get_relation(peer["id"], actor["id"])
    rel_b_block = _relation_prompt(peer, actor, rel_b)
    ask_b = (
        f"{a_name}刚私下找你发来一句：「{line_a}」\n"
        "按你自己的性格回一句，大白话，像平时发消息；不加名字前缀、不加引号或动作括号，"
        "可以同意、可以敷衍、也可以反问一句。"
    )
    line_b = _social_llm(peer["id"], b_name, "\n" + rel_b_block + "\n" + ask_b, ask_b, max_chars=100)
    used_fallback_b = not bool(line_b)
    if not line_b:
        line_b = _dm_fallback_b(a_name, motive)
    return line_a, line_b, used_fallback_a, used_fallback_b


def dm_chat(now: int | None = None, rng: random.Random | None = None,
            actor_id: str = "", partner_id: str = "") -> dict:
    now = int(now if now is not None else _now_ms())
    rng = rng or random.Random()
    items = _char_items()
    if len(items) < 2:
        return {"ok": True, "done": False, "action": "", "skipped": "角色不够，至少 2 个角色才谈得上串门"}
    by_id = {it["id"]: it for it in items}
    actor = by_id.get(actor_id) if actor_id else pick_dm_actor(items, rng, now=now)
    if actor is None:
        return {"ok": True, "done": False, "action": "", "skipped": "没找到发起聊天的角色"}
    peer = None
    if partner_id:
        peer = by_id.get(partner_id)
    if peer is None or peer.get("id") == actor.get("id"):
        peer = pick_dm_partner(items, str(actor["id"]), now, rng)
    if peer is None:
        return {"ok": True, "done": False, "action": "", "skipped": "没有合适的聊天对象"}
    a_id, b_id = str(actor["id"]), str(peer["id"])
    rel = get_relation(a_id, b_id)
    motive = _dm_motive(actor, peer, rel, rng)
    topic_before = str(rel.get("unfinished_topic") or "")
    line_a, line_b, fb_a, fb_b = _dm_lines(actor, peer, rel, motive, now)
    event_id = "ev_" + uuid.uuid4().hex[:12]
    _insert_message(event_id, a_id, b_id, line_a, now)
    _insert_message(event_id, b_id, a_id, line_b, now + 1)
    # 关系变化（按对方性格略有不对称）
    update_relationship(a_id, b_id, now, fam=0.06, aff_ab=0.05, aff_ba=0.035, trust=0.03, rap=0.04, talk=True)
    # 未完成话题：B 最后一句是问句 → 留个扣子；接着聊且这次没新问题 → 清掉
    unf = False
    topic = ""
    if _looks_question(line_b):
        unf, topic = True, line_b
    elif _looks_question(line_a) and motive != "continue":
        # A 问了、B 只回了一句；如果 B 的话很短，也算没聊透
        if len(line_b) <= 10:
            unf, topic = True, line_a
    if unf:
        _bump_direction(a_id, b_id, now, unfinished=True, topic=topic)
        _bump_direction(b_id, a_id, now, unfinished=True, topic=topic)
    elif motive == "continue":
        _bump_direction(a_id, b_id, now, unfinished=False, topic="")
        _bump_direction(b_id, a_id, now, unfinished=False, topic="")
    stored_unf = bool(get_relation(a_id, b_id).get("unfinished"))
    stored_topic = str(get_relation(a_id, b_id).get("unfinished_topic") or "")
    # 写完 unfinished 后再取一次，返回值反映最新状态
    new_rel = get_relation(a_id, b_id)
    rev_rel = get_relation(b_id, a_id)
    title = f"{actor.get('name')}找{peer.get('name')}聊了几句"
    content = f"{actor.get('name')}：{line_a}\n{peer.get('name')}：{line_b}"
    event = _record_event("dm_chat", a_id, b_id, title, content, {
        "event_id": event_id, "motive": motive,
        "messages": [
            {"sender_id": a_id, "sender_name": actor.get("name"), "recipient_id": b_id, "content": line_a},
            {"sender_id": b_id, "sender_name": peer.get("name"), "recipient_id": a_id, "content": line_b},
        ],
        "used_fallback": bool(fb_a or fb_b),
        "unfinished": stored_unf, "unfinished_topic": stored_topic,
        "previous_topic": topic_before,
    }, now, event_id=event_id)
    return {
        "ok": True, "done": True, "action": "dm_chat", "skipped": "",
        "actor_id": a_id, "actor_name": actor.get("name"),
        "partner_id": b_id, "partner_name": peer.get("name"),
        "motive": motive, "lines": [line_a, line_b],
        "used_fallback": bool(fb_a or fb_b),
        "unfinished": stored_unf, "unfinished_topic": stored_topic,
        "relation": new_rel, "reverse_relation": rev_rel,
        "event": event,
    }


def _looks_question(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    return t.endswith("？") or t.endswith("?") or bool(
        re.search(r"(?:吗|呢|咋样|怎么样|为啥|为什么|啥|什么|怎么)[？?]?$", t)
    ) or ("？" in t or "?" in t)


# ---------------------------------------------------------------------------
# 朋友圈互动（只读各角色自己的 moments，不直接改人家的库）
# ---------------------------------------------------------------------------
def collect_moments(limit: int = 40) -> list[dict]:
    """汇总每个角色自己库里的朋友圈动态（只读）。"""
    lim = max(1, min(int(limit or 40), 100))
    items = _char_items()
    out: list[dict] = []
    for it in items:
        cid = str(it.get("id") or "")
        p = Path(str(it.get("db_path") or ""))
        if not cid or not p.is_file():
            continue
        conn = None
        try:
            uri = p.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1.5)
            conn.row_factory = sqlite3.Row
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "moments" not in tables:
                continue
            rows = conn.execute(
                "SELECT id, content, mood, created_at FROM moments ORDER BY created_at DESC, id DESC LIMIT ?",
                (lim,),
            ).fetchall()
            for r in rows:
                content = str(r["content"] or "").strip()
                if not content:
                    continue
                out.append({
                    "id": int(r["id"]), "owner_id": cid,
                    "owner_name": str(it.get("name") or cid),
                    "owner_avatar_url": str(it.get("avatar_url") or ""),
                    "owner_display_avatar_url": str(it.get("display_avatar_url") or it.get("avatar_url") or ""),
                    "content": content, "mood": str(r["mood"] or ""),
                    "created_at": int(r["created_at"] or 0),
                })
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    out.sort(key=lambda m: (m["created_at"], m["id"]), reverse=True)
    return out[:lim]


def _moment_actions_map() -> dict[tuple, list[dict]]:
    rows = _conn().execute("SELECT * FROM social_moment_actions ORDER BY created_at ASC, rowid ASC").fetchall()
    out: dict[tuple, list[dict]] = {}
    for r in rows:
        key = (r["owner_id"], int(r["moment_id"]))
        out.setdefault(key, []).append({
            "actor_id": r["actor_id"], "liked": bool(r["liked"]),
            "comment": r["comment"] or "", "created_at": int(r["created_at"] or 0),
        })
    return out


def moments_feed(limit: int = 30) -> list[dict]:
    """给社交页用：聚合朋友圈 + 角色们的点赞/评论（角色名从当前注册表补）。"""
    items = _char_items()
    names = {it["id"]: str(it.get("name") or it["id"]) for it in items}
    acts = _moment_actions_map()
    out = []
    for m in collect_moments(limit=limit):
        ms = []
        for a in acts.get((m["owner_id"], int(m["id"])), []):
            ms.append({**a, "actor_name": names.get(a["actor_id"], a["actor_id"])})
        m2 = dict(m)
        m2["likes"] = [a for a in ms if a["liked"]]
        m2["comments"] = [a for a in ms if a["comment"]]
        out.append(m2)
    return out


def _moment_candidates(items: list[dict], now: int) -> list[tuple[float, dict, dict]]:
    moments = collect_moments(limit=40)
    if not moments:
        return []
    acted = {(r["owner_id"], int(r["moment_id"]), r["actor_id"])
             for r in _conn().execute("SELECT owner_id, moment_id, actor_id FROM social_moment_actions").fetchall()}
    cutoff = now - 14 * 86400_000
    cands: list[tuple[float, dict, dict]] = []
    for m in moments:
        created = int(m.get("created_at") or 0)
        if created <= 0 or created < cutoff:
            continue
        owner_id = m["owner_id"]
        owner_item = next((it for it in items if it.get("id") == owner_id), None)
        if owner_item is None:
            continue
        age_h = max(0.0, (now - created) / 3600_000.0)
        freshness = 1.0 / (1.0 + age_h / 24.0)
        for actor in items:
            if actor["id"] == owner_id:
                continue
            if (owner_id, int(m["id"]), actor["id"]) in acted:
                continue
            tr = traits_of(actor)
            rel = get_relation(str(actor["id"]), owner_id)
            aff = float(rel.get("affection") or 0.0)
            rel_w = 0.10 + 2.4 * (aff ** 1.5) + 0.25 * tr["curiosity"] + 0.15 * tr["agreeableness"]
            w = max(0.0001, actor_weight(actor, now=now) * rel_w * freshness)
            cands.append((w, actor, m))
    return cands


def _moment_comment(actor: dict, owner: dict, moment: dict, now: int) -> tuple[str, bool]:
    a_name = str(actor.get("name") or actor["id"])
    o_name = str(owner.get("name") or owner["id"])
    rel = get_relation(str(actor["id"]), str(owner["id"]))
    text = str(moment.get("content") or "")[:120]
    ask = (
        f"你刷到{o_name}发的朋友圈：「{text}」\n"
        "按你自己的性格随口留一句评论，大白话、口语，不超过 40 字；"
        "别写括号动作，别编对方没发过的事，可以只回一句短的，别写「首先」「总之」。"
    )
    raw = _social_llm(str(actor["id"]), a_name, "\n" + _relation_prompt(actor, owner, rel),
                      ask, max_chars=40)
    if raw:
        return ws.clean_text(raw, max_chars=40), True
    # 兜底：按性格选一句不冒犯的短评
    tr = traits_of(actor)
    idx = int((tr["agreeableness"] + tr["extraversion"]) * 2.5) % len(_MOMENT_FALLBACK_COMMENTS)
    if tr["extraversion"] < 0.35:
        idx = min(idx, 2)
    return _MOMENT_FALLBACK_COMMENTS[idx], False


def _moment_owner_of(owner_id: str) -> dict:
    return next((it for it in _char_items() if it.get("id") == owner_id), {"id": owner_id, "name": owner_id})


def moments_interact(now: int | None = None, rng: random.Random | None = None) -> dict:
    now = int(now if now is not None else _now_ms())
    rng = rng or random.Random()
    items = _char_items()
    if len(items) < 2:
        return {"ok": True, "done": False, "action": "", "skipped": "角色不够，没法互相看朋友圈"}
    cands = _moment_candidates(items, now)
    if not cands:
        return {"ok": True, "done": False, "action": "", "skipped": "还没有可互动的新朋友圈"}
    picked = _weighted_pick_obj([(w, (actor, m)) for w, actor, m in cands], rng)
    if not picked:
        return {"ok": True, "done": False, "action": "", "skipped": "这次没挑到想互动的朋友圈"}
    actor, moment = picked
    owner = _moment_owner_of(moment["owner_id"])
    tr = traits_of(actor)
    like_p = _clamp(0.55 + 0.30 * tr["agreeableness"] + 0.10 * tr["extraversion"], 0.35, 0.95)
    comment_p = _clamp(0.30 + 0.40 * tr["curiosity"] + 0.25 * tr["agreeableness"], 0.15, 0.9)
    liked = rng.random() < like_p
    comment = ""
    used_fallback = False
    if rng.random() < comment_p:
        comment, ok_llm = _moment_comment(actor, owner, moment, now)
        if not ok_llm:
            used_fallback = True
    if not liked and not comment:
        liked = True
    a_id, o_id = str(actor["id"]), str(owner["id"])
    conn = _conn()
    with _lock:
        conn.execute(
            "INSERT INTO social_moment_actions(owner_id, moment_id, actor_id, liked, comment, created_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(owner_id, moment_id, actor_id) DO UPDATE SET "
            "liked=excluded.liked, comment=excluded.comment, created_at=excluded.created_at",
            (o_id, int(moment["id"]), a_id, 1 if liked else 0, comment, now),
        )
        conn.commit()
    _bump_direction(
        a_id, o_id, now,
        fam=0.025, aff=0.02, trust=0.01, rap=0.02, like=bool(liked),
    )
    kind = "moments_comment" if comment else "moments_like"
    if comment and liked:
        title = f"{actor.get('name')}给{owner.get('name')}的朋友圈点赞并留了句评论"
    elif comment:
        title = f"{actor.get('name')}评论了{owner.get('name')}的朋友圈"
    else:
        title = f"{actor.get('name')}给{owner.get('name')}的朋友圈点了个赞"
    event = _record_event(kind, a_id, o_id, title, comment or "点了个赞。", {
        "owner_id": o_id, "owner_name": owner.get("name"),
        "moment_id": int(moment["id"]),
        "moment_snippet": str(moment.get("content") or "")[:80],
        "liked": bool(liked), "comment": comment, "used_fallback": used_fallback,
    }, now)
    return {
        "ok": True, "done": True, "action": "moments_interact", "skipped": "",
        "kind": kind, "actor_id": a_id, "actor_name": actor.get("name"),
        "owner_id": o_id, "owner_name": owner.get("name"),
        "moment_id": int(moment["id"]), "moment_snippet": str(moment.get("content") or "")[:80],
        "liked": bool(liked), "comment": comment, "used_fallback": used_fallback,
        "event": event,
    }


# ---------------------------------------------------------------------------
# 结伴旅行
# ---------------------------------------------------------------------------
def _trip_public(row) -> dict:
    meta = _parse_json(row["meta"] or "{}", {})
    member_ids = _parse_json(row["member_ids"] or "[]", [])
    declined_ids = _parse_json(row["declined_ids"] or "[]", [])
    items = _char_items()
    names = {it["id"]: it.get("name") for it in items}
    return {
        "id": row["id"], "destination": row["destination"], "theme": row["theme"] or "",
        "member_ids": [str(x) for x in member_ids],
        "member_names": [str(names.get(str(x)) or x) for x in member_ids],
        "declined_ids": [str(x) for x in declined_ids],
        "declined_names": [str(names.get(str(x)) or x) for x in declined_ids],
        "status": row["status"], "story": row["story"] or "",
        "created_at": int(row["created_at"] or 0),
        "started_at": int(row["started_at"] or 0),
        "ends_at": int(row["ends_at"] or 0),
        "meta": meta,
    }


def _expire_trips(now: int) -> None:
    conn = _conn()
    with _lock:
        conn.execute(
            "UPDATE social_trips SET status='ended' WHERE status='ongoing' AND ends_at>0 AND ends_at<=?",
            (now,),
        )
        conn.commit()


def active_trip(now: int | None = None) -> dict | None:
    now = int(now if now is not None else _now_ms())
    _expire_trips(now)
    row = _conn().execute(
        "SELECT * FROM social_trips WHERE status='ongoing' AND ends_at>? ORDER BY created_at DESC, id DESC LIMIT 1",
        (now,),
    ).fetchone()
    return _trip_public(row) if row is not None else None


def list_trips(limit: int = 20, now: int | None = None) -> list[dict]:
    now = int(now if now is not None else _now_ms())
    _expire_trips(now)
    lim = max(1, min(int(limit or 20), 100))
    rows = _conn().execute("SELECT * FROM social_trips ORDER BY created_at DESC, id DESC LIMIT ?", (lim,)).fetchall()
    return [_trip_public(r) for r in rows]


def _trip_candidates(items: list[dict], now: int) -> list[dict]:
    if len(items) < 2 or active_trip(now) is not None:
        return []
    out = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            aff = _pair_mutual(str(a["id"]), str(b["id"]))
            if aff < 0.50:
                continue
            ta, tb = traits_of(a), traits_of(b)
            score = aff * 1.6 + 0.25 * (ta["extraversion"] + tb["extraversion"]) + 0.15 * min(
                _shared_likes(a, b), 2
            )
            out.append({"a": a, "b": b, "aff": aff, "score": max(0.05, score)})
    return out


def _will_accept_trip(invitee: dict, inviter_id: str, rng: random.Random, mutual_aff: float,
                      now: int | None = None) -> bool:
    t = traits_of(invitee)
    # 正在烦/低落时不太想出门；关系铁 + 不算太宅 → 基本会去；关系一般/很宅 → 容易婉拒
    m = get_mood(str(invitee.get("id") or ""), now=now)
    if m.get("active") and m["mood"] in ("annoyed", "angry", "sulky", "low", "sad"):
        return False
    if mutual_aff >= 0.80 and t["extraversion"] >= 0.55:
        return True
    if mutual_aff <= 0.30 or t["extraversion"] <= 0.15:
        return False
    p = _clamp(0.20 + 0.55 * mutual_aff + 0.35 * t["extraversion"], 0.05, 0.92)
    return rng.random() < p


def _trip_story(dest: str, theme: str, members: list[dict], initiator_id: str, now: int) -> tuple[str, bool]:
    names = [str(m.get("name") or m.get("id")) for m in members]
    ask = (
        f"你们{('、'.join(names))}刚结伴去了一趟「{dest}」，主要就是{theme}。"
        "用第一人称或你们的口吻，写两三句大白话记录这趟出行，不超过 100 字；"
        "写实际干了啥、累不累、高不高兴，别写攻略、别煽情、别编太细的店名和人名。只输出正文。"
    )
    raw = _social_llm(initiator_id, str(members[0].get("name") or initiator_id), "\n" + ask, ask, max_chars=110)
    if raw:
        return raw, True
    return (
        f"跟{('、'.join(names[1:])) if len(names) > 1 else '自己'}去了{dest}，主要就是{theme}。"
        "走了不少路，吃了点东西，没出啥岔子，回来有点累但挺高兴。",
        False,
    )


def plan_trip(now: int | None = None, rng: random.Random | None = None) -> dict:
    now = int(now if now is not None else _now_ms())
    rng = rng or random.Random()
    items = _char_items()
    if len(items) < 2:
        return {"ok": True, "done": False, "action": "", "skipped": "角色不够，凑不齐结伴旅行"}
    if active_trip(now) is not None:
        return {"ok": True, "done": False, "action": "", "skipped": "已经在旅行中了，先回来再说"}
    cands = _trip_candidates(items, now)
    if not cands:
        return {"ok": True, "done": False, "action": "", "skipped": "最近没有哪两个角色熟到想一起出门"}
    chosen = _weighted_pick_obj([(c["score"] ** 2, c) for c in cands], rng)
    a, b = chosen["a"], chosen["b"]
    ta, tb = traits_of(a), traits_of(b)
    # 更外向/更愿意张罗的那个当发起人
    w_a = (0.12 + ta["extraversion"]) * mood_factor(str(a["id"]), now=now)
    w_b = (0.12 + tb["extraversion"]) * mood_factor(str(b["id"]), now=now)
    if rng.random() <= w_a / (w_a + w_b):
        initiator, partner = a, b
    else:
        initiator, partner = b, a
    mutual_aff = chosen["aff"]
    accept = _will_accept_trip(partner, str(initiator["id"]), rng, mutual_aff, now=now)
    dest, theme, days = TRIP_PLANS[rng.randrange(len(TRIP_PLANS))]
    refused: list[dict] = []
    members: list[dict] = [initiator]
    if not accept:
        refused.append(partner)
        nm = str(partner.get("name") or partner["id"])
        cause = f"约{nm}一起去{dest}，被婉拒了"
        mood = "annoyed" if traits_of(initiator)["agreeableness"] < 0.5 else "sulky"
        apply_mood(str(initiator["id"]), mood, 0.42, cause, now=now)
        title = f"{initiator.get('name')}约{nm}去{dest}，没约成"
        event = _record_event("travel_declined", str(initiator["id"]), str(partner["id"]), title, cause, {
            "destination": dest, "theme": theme, "inviter_id": initiator["id"],
            "inviter_name": initiator.get("name"), "declined_id": partner["id"],
            "declined_name": nm, "declined_ids": [partner["id"]], "declined_names": [nm],
            "mood": mood, "mood_intensity": 0.42,
        }, now)
        return {
            "ok": True, "done": True, "action": "travel_together", "skipped": "",
            "accepted": False, "initiator_id": initiator["id"], "initiator_name": initiator.get("name"),
            "destination": dest, "theme": theme, "member_ids": [initiator["id"]],
            "member_names": [initiator.get("name")],
            "declined_ids": [partner["id"]], "declined_names": [nm],
            "story": "", "mood": get_mood(str(initiator["id"]), now=now), "event": event,
        }
    members.append(partner)
    # 最多再叫一个跟两个人都熟、且愿意出门的第三人
    third_best = None
    for c in items:
        if c["id"] in (initiator["id"], partner["id"]):
            continue
        aff_c = (_pair_mutual(str(initiator["id"]), str(c["id"])) + _pair_mutual(str(partner["id"]), str(c["id"]))) / 2.0
        if aff_c >= 0.65 and traits_of(c)["extraversion"] >= 0.35:
            if third_best is None or aff_c > third_best[0]:
                third_best = (aff_c, c)
    if third_best is not None:
        aff_c, c = third_best
        if _will_accept_trip(c, str(initiator["id"]), rng, aff_c, now=now):
            members.append(c)
        else:
            refused.append(c)
    member_ids = [str(m["id"]) for m in members]
    member_names = [str(m.get("name") or m["id"]) for m in members]
    refused_ids = [str(m["id"]) for m in refused]
    refused_names = [str(m.get("name") or m["id"]) for m in refused]
    story, used_llm = _trip_story(dest, theme, members, str(initiator["id"]), now)
    trip_id = "trip_" + uuid.uuid4().hex[:10]
    ends_at = now + int(days) * 86400_000
    conn = _conn()
    with _lock:
        # 两个线程可能同时通过了开头的 active_trip 检查并在等模型写故事；落库前再查一次，避免并发开出两趟旅行
        if conn.execute("SELECT 1 FROM social_trips WHERE status='ongoing' AND ends_at>? LIMIT 1",
                        (now,)).fetchone() is not None:
            return _skip("已经在旅行中了，等这趟回来再说", "travel_together")
        conn.execute(
            "INSERT INTO social_trips(id, destination, theme, member_ids, declined_ids, status, story, "
            "created_at, started_at, ends_at, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (trip_id, dest, theme, json.dumps(member_ids, ensure_ascii=False),
             json.dumps(refused_ids, ensure_ascii=False), "ongoing", story,
             now, now, ends_at,
             json.dumps({"days": days, "used_llm_story": used_llm,
                         "initiator_id": initiator["id"]}, ensure_ascii=False)),
        )
        conn.commit()
    for i in range(len(member_ids)):
        for j in range(i + 1, len(member_ids)):
            update_relationship(member_ids[i], member_ids[j], now,
                                fam=0.12, aff_ab=0.06, aff_ba=0.06, trust=0.05, rap=0.08, talk=True)
    happy_cause = f"跟{('、'.join(n for n in member_names if n != initiator.get('name')))}去{dest}玩了一趟"
    for m in members:
        apply_mood(str(m["id"]), "happy", 0.55, happy_cause, now=now)
    title = f"{'、'.join(member_names)}结伴去{dest}了"
    event = _record_event("travel_together", str(initiator["id"]), ",".join(member_ids), title, story, {
        "trip_id": trip_id, "destination": dest, "theme": theme, "days": days,
        "member_ids": member_ids, "member_names": member_names,
        "declined_ids": refused_ids, "declined_names": refused_names,
        "used_llm_story": used_llm, "ends_at": ends_at,
    }, now)
    row = conn.execute("SELECT * FROM social_trips WHERE id=?", (trip_id,)).fetchone()
    return {
        "ok": True, "done": True, "action": "travel_together", "skipped": "",
        "accepted": True, "trip_id": trip_id, "destination": dest, "theme": theme,
        "member_ids": member_ids, "member_names": member_names,
        "declined_ids": refused_ids, "declined_names": refused_names,
        "story": story, "trip": _trip_public(row),
        "moods": {m["id"]: get_mood(str(m["id"]), now=now) for m in members},
        "event": event,
    }


# ---------------------------------------------------------------------------
# 用户空闲检测 / tick 调度
# ---------------------------------------------------------------------------
def _last_user_activity_ms(items: list[dict]) -> int:
    latest = 0
    for it in items:
        p = Path(str(it.get("db_path") or ""))
        if not p.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
            row = conn.execute("SELECT MAX(time) AS mx FROM messages WHERE role='user'").fetchone()
            if row and row[0]:
                latest = max(latest, int(row[0]))
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    # 群聊里用户刚说的话也算「用户还在」
    try:
        gp = chars.base_dir() / "characters" / "groups.db"
        if gp.is_file():
            conn = sqlite3.connect(gp.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
            try:
                row = conn.execute(
                    "SELECT MAX(created_at) AS mx FROM group_messages WHERE sender_type='user'"
                ).fetchone()
                if row and row[0]:
                    latest = max(latest, int(row[0]))
            finally:
                conn.close()
    except Exception:
        pass
    return latest


def _maybe_ambient_mood(items: list[dict], now: int, rng: random.Random) -> None:
    """偶尔一次没来由的轻度没劲（短、会散），不是天天都有。

    不覆盖已经有的情绪，也不挑正在结伴旅行的人——刚出门就被抽到「没劲」很出戏。
    """
    last = _state_int("last_ambient_mood_at")
    if last and now - last < 6 * 3600_000:
        return
    p = _setting_num("ambient_low_prob", 0.08)
    if rng.random() >= p:
        _state_set("last_ambient_mood_at", str(now))
        return
    trip = active_trip(now)
    busy = set(trip.get("member_ids") or []) if trip else set()
    pool = [
        it for it in items
        if str(it.get("id") or "") not in busy
        and not get_mood(str(it.get("id") or ""), now=now).get("active")
    ]
    if not pool:
        _state_set("last_ambient_mood_at", str(now))
        return
    _state_set("last_ambient_mood_at", str(now))
    pairs = [(0.2 + traits_of(it)["sensitivity"], it) for it in pool]
    chosen = _weighted_pick_obj(pairs, rng)
    if not chosen:
        return
    cause = "今天就是有点没劲，也说不上具体为啥"
    apply_mood(str(chosen["id"]), "low", 0.35, cause, now=now)
    _record_event("mood", str(chosen["id"]), "", f"{chosen.get('name')}今天有点没劲", cause, {
        "mood": "low", "intensity": 0.35, "cause": cause,
    }, now)


def _skip(reason: str, action: str = "") -> dict:
    return {"ok": True, "done": False, "action": action, "skipped": reason, "reason": reason}


def tick(force: bool = False, now: int | None = None, rng: random.Random | None = None,
         action: str | None = None, idle_minutes: int | None = None) -> dict:
    """社交引擎主入口（单飞：同一时刻只允许一轮活动，后台调度和手动按钮撞上时后到者直接跳过）。

    force=False：受「自动开关 / 用户是否空闲 / 全局冷却 / 这次做不做」门控；
    force=True ：手动「让他们活动一下」，跳过门控直接选一个能做的小动作。
    """
    # K628：tick 内含模型调用，两个线程同时进来会各自选动作并双双落库
    # （同一对角色重复私聊、朋友圈重复点赞评论、关系双倍上涨）；后台 3 分钟调度和
    # 手动按钮可能并发，这里用非阻塞锁保证单飞，后到的一轮明确返回 skipped。
    if not _tick_guard.acquire(blocking=False):
        out = _skip("大家正在活动，等这回结束再说", str(action or "").strip())
        out["forced"] = bool(force)
        return out
    try:
        return _tick_locked(force=force, now=now, rng=rng, action=action, idle_minutes=idle_minutes)
    finally:
        _tick_guard.release()


def _tick_locked(force: bool = False, now: int | None = None, rng: random.Random | None = None,
                 action: str | None = None, idle_minutes: int | None = None) -> dict:
    now = int(now if now is not None else _now_ms())
    rng = rng if rng is not None else random.Random()
    items = _char_items()
    _expire_trips(now)
    decay_moods(now)
    if len(items) < 2:
        return _skip("角色不够，至少 2 个角色才谈得上互相来往")
    if not force:
        if not is_auto_enabled():
            return _skip("自动社交已暂停")
        im = int(idle_minutes if idle_minutes is not None else _setting_num("idle_minutes", 60))
        last_user = _last_user_activity_ms(items)
        if last_user and now - last_user < im * 60_000:
            return _skip(f"用户刚说过话，{im} 分钟内先不打扰")
        min_interval = _setting_num("min_interval_min", 30)
        last_tick = _state_int("last_tick_at")
        if last_tick and now - last_tick < min_interval * 60_000:
            return _skip("刚活动过，先歇一会儿")
        p = _clamp(_setting_num("tick_probability", 0.45), 0.0, 1.0)
        if rng.random() > p:
            _state_set("last_tick_at", str(now))
            return _skip("这次大家各干各的，没特意找谁")
    act = str(action or "").strip()
    if not act:
        avail: list[tuple[float, str]] = [(44.0, "dm_chat")]
        if _moment_candidates(items, now):
            avail.append((30.0, "moments_interact"))
        if _trip_candidates(items, now):
            avail.append((12.0, "travel_together"))
        act = _weighted_action(avail, rng)
    if act in ("dm_chat", "dm"):
        out = dm_chat(now=now, rng=rng)
    elif act in ("moments_interact", "moments"):
        out = moments_interact(now=now, rng=rng)
    elif act in ("travel_together", "travel"):
        out = plan_trip(now=now, rng=rng)
    else:
        return _skip(f"不认识的社交动作：{act}")
    if out.get("done"):
        _state_set("last_tick_at", str(now))
        _state_set("last_action_at", str(now))
        if not force:
            _maybe_ambient_mood(items, now, rng)
    else:
        _state_set("last_tick_at", str(now))
    out.setdefault("skipped", "")
    out["forced"] = bool(force)
    return out


# ---------------------------------------------------------------------------
# 汇总 / 重置 / 清理
# ---------------------------------------------------------------------------
def summary() -> dict:
    now = _now_ms()
    decay_moods(now)
    items = _char_items()
    names = {it["id"]: str(it.get("name") or it["id"]) for it in items}
    chars_out = []
    for it in items:
        tr = traits_of(it)
        p = chars.personality_profile(it)
        chars_out.append({
            "id": it["id"], "name": names[it["id"]],
            "avatar_url": it.get("avatar_url") or "",
            "display_avatar_url": it.get("display_avatar_url") or it.get("avatar_url") or "",
            "nickname": it.get("nickname") or "",
            "age_stage": it.get("age_stage") or "",
            "gender": it.get("gender") or "",
            "description": it.get("description") or "",
            "traits": tr,
            "personality_effective": p,
            "mood": get_mood(it["id"], now=now),
        })
    relations = []
    rows = _conn().execute("SELECT * FROM social_relations ORDER BY updated_at DESC").fetchall()
    seen = set()
    for r in rows:
        d = _rel_row_to_dict(r)
        if d["owner_id"] not in names or d["peer_id"] not in names:
            continue
        d["owner_name"] = names[d["owner_id"]]
        d["peer_name"] = names[d["peer_id"]]
        d["label"] = relation_label(d)
        relations.append(d)
        seen.add((d["owner_id"], d["peer_id"]))
    # 未互动过的角色也给出默认关系，页面不至于空
    for a in items:
        for b in items:
            if a["id"] == b["id"] or (a["id"], b["id"]) in seen:
                continue
            d = _default_relation(a["id"], b["id"])
            d.update({"owner_name": names[a["id"]], "peer_name": names[b["id"]],
                      "label": relation_label(d)})
            relations.append(d)
    trips = list_trips(20, now=now)
    return {
        "ok": True,
        "auto_enabled": is_auto_enabled(),
        "idle_minutes": int(_setting_num("idle_minutes", 60)),
        "min_interval_min": int(_setting_num("min_interval_min", 30)),
        "tick_probability": _setting_num("tick_probability", 0.45),
        "last_tick_at": _state_int("last_tick_at"),
        "last_action_at": _state_int("last_action_at"),
        "now": now,
        "characters": chars_out,
        "relations": relations,
        "events": list_events(40),
        "messages": list_messages(80),
        "trips": trips,
        "active_trip": next((t for t in trips if t["status"] == "ongoing" and t["ends_at"] > now), None),
        "moments": moments_feed(limit=20),
    }


def clear_events() -> dict:
    conn = _conn()
    with _lock:
        conn.execute("DELETE FROM social_events")
        conn.execute("DELETE FROM social_messages")
        conn.execute("DELETE FROM social_moment_actions")
        conn.commit()
    return {"ok": True}


def reset_social() -> dict:
    """重置关系/情绪/事件/旅行/朋友圈互动；自动社交开关保持用户当前设置，其余回到初始。"""
    conn = _conn()
    with _lock:
        row = conn.execute("SELECT value FROM social_state WHERE key='auto_enabled'").fetchone()
        prev_auto = row["value"] if row is not None else None
        for t in ("social_relations", "social_messages", "social_events",
                  "social_moment_actions", "social_trips", "social_moods", "social_state"):
            conn.execute(f"DELETE FROM {t}")
        if prev_auto is not None:
            conn.execute("INSERT INTO social_state(key, value) VALUES('auto_enabled', ?)", (str(prev_auto),))
        conn.commit()
    return {"ok": True}


def remove_member_globally(cid: str) -> None:
    try:
        conn = _conn()
        with _lock:
            conn.execute("DELETE FROM social_relations WHERE owner_id=? OR peer_id=?", (cid, cid))
            conn.execute("DELETE FROM social_moods WHERE character_id=?", (cid,))
            conn.execute("DELETE FROM social_moment_actions WHERE actor_id=? OR owner_id=?", (cid, cid))
            rows = conn.execute("SELECT id, member_ids, declined_ids FROM social_trips").fetchall()
            for r in rows:
                mids = [str(x) for x in _parse_json(r["member_ids"] or "[]", []) if str(x) != cid]
                dids = [str(x) for x in _parse_json(r["declined_ids"] or "[]", []) if str(x) != cid]
                if len(mids) < 2:
                    conn.execute("UPDATE social_trips SET status='ended' WHERE id=?", (r["id"],))
                conn.execute(
                    "UPDATE social_trips SET member_ids=?, declined_ids=? WHERE id=?",
                    (json.dumps(mids, ensure_ascii=False), json.dumps(dids, ensure_ascii=False), r["id"]),
                )
            conn.commit()
    except Exception:
        pass