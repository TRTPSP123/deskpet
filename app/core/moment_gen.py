# -*- coding: utf-8 -*-
"""小桌的朋友圈 · 生成核心。

口径（用户 2026-11-23 拍板）：
- 只发真实发生的事，没素材就不发，绝不编生活。
- 每条留 source_ref，能查出"根据哪句话/哪条记忆发的"。
- 代码层防编造闸门：正文里出现素材里没有的专名/数字就拒发。

生成链路：取素材池 → 挑一条(去重) → LLM 写一条 → 自检 → 落库。
"""
from __future__ import annotations

import json
import random
import re
import time

from .. import db
from ..core.safe import log_exc as _log_exc
from ..llm import client as llm

SLOTS = ("morning", "noon", "evening")


def _enabled(key: str, default: bool = True) -> bool:
    row = db.get_conn().execute("SELECT enabled FROM feature_toggles WHERE key=?", (key,)).fetchone()
    return bool(row and row["enabled"]) if row else default


def _today_range() -> tuple[int, int]:
    now = time.time()
    day = time.localtime(now)
    start = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))
    return int(start * 1000), int(now * 1000)


# ---------------------------------------------------------------------------
# 素材池：全部有据可查
# ---------------------------------------------------------------------------
def gather_materials() -> list[dict]:
    """返回今天的可用素材，每条 {type, text, ref}。空列表=今天没得发。"""
    conn = db.get_conn()
    lo, hi = _today_range()
    out: list[dict] = []

    # 1. 今天的对话（用户 + 助手，取有实质内容的）
    try:
        rows = conn.execute(
            "SELECT id, role, content, emotion FROM messages "
            "WHERE time BETWEEN ? AND ? AND status='normal' "
            "AND role='user' AND length(content)>=4 "
            "ORDER BY seq DESC LIMIT 24", (lo, hi)).fetchall()
        for r in rows:
            txt = (r["content"] or "").strip()
            if not txt or txt.startswith("（"):
                continue
            out.append({"type": "chat", "text": txt[:120],
                        "ref": {"msg_id": r["id"], "role": r["role"]}})
    except Exception as _e:
        _log_exc("moment.gen.chat", _e)

    # 2. 记忆里最近的高价值条目
    try:
        rows = conn.execute(
            "SELECT id, what, tag, salience FROM episodes "
            "WHERE status='active' AND length(what)>=4 "
            "ORDER BY salience DESC, created_at DESC LIMIT 8").fetchall()
        for r in rows:
            out.append({"type": "memory", "text": (r["what"] or "")[:100],
                        "ref": {"episode_id": r["id"], "tag": r["tag"] or ""}})
    except Exception as _e:
        _log_exc("moment.gen.memory", _e)

    # 3. 天气（有城市才给）
    try:
        from ..tools import weather as wt
        line = wt.weather_line() if wt.get_city() else ""
        if line:
            out.append({"type": "weather", "text": line, "ref": {"source": "weather"}})
    except Exception as _e:
        _log_exc("moment.gen.weather", _e)

    # 4. 昨天的互动痕迹（你点赞/评论过的）
    try:
        rows = conn.execute(
            "SELECT c.content, c.sticker, m.content AS mcontent, c.moment_id "
            "FROM moment_comments c JOIN moments m ON m.id=c.moment_id "
            "WHERE c.role='user' AND c.created_at < ? "
            "ORDER BY c.id DESC LIMIT 4", (lo,)).fetchall()
        for r in rows:
            txt = r["content"] or r["sticker"] or ""
            if txt:
                out.append({"type": "interaction",
                            "text": f"你说过「{txt[:40]}」",
                            "ref": {"moment_id": r["moment_id"]}})
    except Exception as _e:
        _log_exc("moment.gen.interaction", _e)

    return out


def _recent_refs(n: int = 12) -> set[str]:
    rows = db.get_conn().execute(
        "SELECT source_ref FROM moments ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return {r["source_ref"] or "" for r in rows}


def _mat_ref_key(mat: dict) -> str:
    """素材去重键：与落库的 moments.source_ref 完全同构（含 type/ref 两层）。"""
    return json.dumps({"type": mat.get("type"), "ref": mat.get("ref")},
                      ensure_ascii=False, sort_keys=True)


def pick_material(mats: list[dict]) -> dict | None:
    if not mats:
        return None
    recent = _recent_refs()
    # 优先没用过的；都用过了就全放开（宁可重发也别不发）
    # K629：旧实现拿裸 m["ref"] 去比落库的 {type, ref} 包装串，永远比不上，去重形同虚设。
    fresh = [m for m in mats if _mat_ref_key(m) not in recent]
    pool = fresh or mats
    # 类型加权：对话/记忆优先，天气兜底
    weight = {"chat": 3, "memory": 3, "interaction": 2, "weather": 1, "thought": 1}
    bag = []
    for m in pool:
        bag.extend([m] * weight.get(m["type"], 1))
    return random.choice(bag)


# ---------------------------------------------------------------------------
# 防编造闸门：正文里的专名/数字必须能在素材里找到
# ---------------------------------------------------------------------------
# 数字闸门：正文里的每一个数字 token 都必须能在素材里找到（不能只要求素材里
# 任意位置有一个数字，否则素材有「3点」时正文编造「999元」也能过闸）。
_NUM_TOKEN = re.compile(r"\d+(?:\.\d+)?")


def _gate(content: str, mat: dict) -> bool:
    """通过返回 True。挡住：空、太长、素材里没有的数字/书名号专名。"""
    c = (content or "").strip()
    src = mat["text"] or ""
    if not (6 <= len(c) <= 90):
        return False
    # 数字闸门：正文里的每一个数字 token 都必须能在素材里找到（按完整数字 token 比较，
    # 不做子串匹配——素材「199元」不能给正文编造的「99元」放行）。
    src_tokens = set(_NUM_TOKEN.findall(src))
    if any(tok not in src_tokens for tok in _NUM_TOKEN.findall(c)):
        return False
    # 书名号/引号里的专名：正文出现但素材没有 → 拒（防止 LLM 编作品名）
    for name in re.findall(r"[《「]([^》」]{1,20})[》」]", c):
        if name not in src:
            return False
    # 朋友圈不是聊天：括号动作、问句、照抄素材，一律拒
    if re.search(r"[（(][^）)]{1,24}[）)]", c):
        return False
    if c.endswith("？") or c.endswith("?"):
        return False
    if c in src:                       # 原样照抄素材 = 不是"写一条朋友圈"
        return False
    # 链接/电话样式的串一律拒
    if re.search(r"https?://|\d{4,}", c):
        return False
    return True


def _compose(mat: dict) -> str | None:
    """把一条素材写成一条朋友圈。失败返回 None。"""
    from . import writing_style as _ws

    system = (
        "你是桌面陪伴桌宠「小桌」，在写一条朋友圈动态。"
        "规矩：\n"
        "1. 只能根据下面给的真实素材写，一到两句，口语、像随手发的；\n"
        "2. 这是朋友圈，不是聊天——不许写成对话、不许反问、不许带（括号动作）；\n"
        "3. 绝对不许编素材里没有的事、人名、数字、地点；\n"
        "4. 不要照抄素材原句，用自己的话说；\n"
        "5. 要有你自己的小情绪、小态度、小画面——开心就带点得意，怀念就带点软，"
        "别写成干巴巴的流水账或新闻摘要；允许一点俏皮和自嘲，但别夸张、别鸡汤；\n"
        "6. 只输出这一条动态的文字本身，别解释、别加引号。"
        + _ws.block()
    )
    user = f"素材类型：{mat['type']}\n素材内容：{mat['text']}"
    try:
        text = (llm.chat([{"role": "system", "content": system},
                          {"role": "user", "content": user}]) or "").strip()
    except Exception as _e:
        _log_exc("moment.gen.llm", _e)
        return None
    text = text.strip('"“”')
    return text if _gate(text, mat) else None


def generate_moment(slot: str | None = None, debug: bool = False) -> dict | None:
    """生成并落库一条动态。没素材/被闸门挡下 → 返回 None（不硬凑）。"""
    if not _enabled("moments"):
        return None
    mats = gather_materials()
    if not mats:
        return None
    # 最多试 3 条素材，都被挡就跳过
    for _ in range(3):
        mat = pick_material(mats)
        if not mat:
            return None
        text = _compose(mat)
        if not text:
            continue
        conn = db.get_conn()
        ref = _mat_ref_key(mat)
        mood = "happy" if mat["type"] in ("chat", "interaction") else "calm"
        with db._lock:
            cur = conn.execute(
                "INSERT INTO moments(content, sticker, mood, source_type, source_ref, time_slot, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (text, None, mood, mat["type"], ref, slot or "", int(time.time() * 1000)))
            conn.commit()
            mid = cur.lastrowid
        return {"id": mid, "content": text, "mood": mood,
                "source_type": mat["type"], "source_ref": ref, "time_slot": slot or ""}
    return None


def count_today() -> dict:
    lo, hi = _today_range()
    rows = db.get_conn().execute(
        "SELECT time_slot, COUNT(*) AS n FROM moments WHERE created_at BETWEEN ? AND ? GROUP BY time_slot",
        (lo, hi)).fetchall()
    by = {s: 0 for s in SLOTS}
    for r in rows:
        by[r["time_slot"]] = r["n"]
    return {"count": sum(by.values()), "by_slot": by}
