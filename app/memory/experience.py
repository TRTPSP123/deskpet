# -*- coding: utf-8 -*-
"""经历记忆的“留名淡忘”（2026-12-04 用户拍板）。

它自己去过的地方、看过的剧，属于“经历记忆”：
- 近期（默认 14 天）保留完整细节：去了哪、做了什么、观感如何；
- 过了窗口只留一个根：地点名 / 作品名，细节清掉，不再主动提；
- 用户后来问起，只承认“记得名字，细节忘了”；若明确问作品讲什么，
  可以查公开资料回答，但不能把公开资料冒充成“我自己看过的记忆”。

实现只动派生层（episodes / activity_log），不动聊天原文，也不改用户数据。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import db

_TZ = timezone(timedelta(hours=8))
DETAIL_DAYS = 14          # 经历细节保留窗口（天）
ACTIVITY_KEEP_DAYS = 30   # 非经历类行为日志保留天数（只用于省盘，不影响记忆）
EXPERIENCE_TAGS = ("影视", "出行")

_TV_RE = re.compile(r"《([^》]{1,40})》")
_TRAVEL_RE = re.compile(r"去了([^。，,]{1,30})")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _facets(raw: Any) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        got = json.loads(raw or "{}")
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _name_of(what: str, tag: str) -> str:
    """从一条经历里抽“根”：作品名 / 地点名。抽不出就不动它。"""
    text = str(what or "")
    if tag == "影视":
        m = _TV_RE.search(text)
        if m:
            return m.group(1).strip().strip("《》 「」\"'“”")
        # 没有书名号的老记录：只认“我看了/我看过”后面那一小段，别把整句当名字
        m = re.search(r"我(?:看了|看过|在追)([^。，,]{1,24})", text)
        return m.group(1).strip("《》 「」\"'“”") if m else ""
    if tag == "出行":
        m = _TRAVEL_RE.search(text)
        if m:
            return m.group(1).strip("。，, ")
        # 明信片记录没有“去了”，但地点就在“我在X给主人寄了…”里。
        # “我出门待了大半天”没有地点名：没有根就不压，避免把整句删成空。
        m = re.search(r"我在([^，。]{1,30}?)(?:给主人)?寄了?一张明信片", text)
        return m.group(1).strip("。，, ") if m else ""
    return ""


def anchor_of(ep: dict) -> dict:
    """读一条 episode 的“只剩名字”标记；没有就返回空 dict。

    facets 可能在线程折叠/导入时丢掉，所以再加一层文本前缀兜底。
    """
    f = _facets(ep.get("facets"))
    if f.get("_anchor"):
        return {"name": str(f.get("_name") or ""), "kind": str(f.get("_kind") or "")}
    text = str(ep.get("what") or "")
    m = re.match(r"我只看过《([^》]{1,40})》，具体剧情已经记不清了", text)
    if m:
        return {"name": m.group(1), "kind": "影视"}
    m = re.match(r"我只记得去过([^。，,]{1,30})，当天的细节已经记不清了", text)
    if m:
        return {"name": m.group(1), "kind": "出行"}
    return {}


def _anchor_text(name: str, tag: str) -> str:
    if tag == "影视":
        return f"我只看过《{name}》，具体剧情已经记不清了"
    return f"我只记得去过{name}，当天的细节已经记不清了"


def _update_fts(conn, ep_id: str, what: str, tag: str) -> None:
    """episode 的 what 变了，FTS 行也要跟着换；否则搜旧标题还能搜到，搜新说法搜不到。"""
    if not ep_id:
        return
    try:
        conn.execute("DELETE FROM episodes_fts WHERE episode_id=?", (ep_id,))
        conn.execute(
            "INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
            (db.fts_text(what, tag), ep_id),
        )
    except Exception:
        # 索引失败不影响“留名”本身；检索会退回 LIKE
        pass


def compress_old_experiences(now_ts: int | None = None, days: int = DETAIL_DAYS) -> dict:
    """把超过窗口的自造经历压成“只有名字的根”，并清掉旧行为细节。

    返回 {"compressed": n, "activity_cleared": n, "activity_pruned": n}。
    可重复调用：已经带 `_anchor` 的不会重复压。
    """
    now_ts = int(now_ts or _now_ms())
    cutoff = now_ts - int(days) * 86400_000
    conn = db.get_conn()
    compressed = 0
    cleared = 0
    pruned = 0
    with db._lock:
        rows = conn.execute(
            "SELECT rowid AS _rid, id, what, tag, when_time, facets FROM episodes "
            "WHERE status='active' AND who='self_activity' AND tag IN ('影视','出行') "
            "AND when_time IS NOT NULL AND when_time < ? ORDER BY when_time ASC",
            (cutoff,),
        ).fetchall()
        for r in rows:
            old = dict(r)
            if anchor_of(old):
                continue
            name = _name_of(old.get("what") or "", old.get("tag") or "")
            if not name:
                continue
            tag = old.get("tag") or ""
            new_what = _anchor_text(name, tag)
            f = _facets(old.get("facets"))
            f.update({"_anchor": True, "_name": name, "_kind": tag, "_anchor_at": now_ts})
            conn.execute(
                "UPDATE episodes SET what=?, result='', facets=?, zone='cold' WHERE rowid=?",
                (new_what, json.dumps(f, ensure_ascii=False), old["_rid"]),
            )
            _update_fts(conn, old.get("id") or "", new_what, tag)
            compressed += 1

        # 行为日志：经历只留 title（地点/片名），其它细节清空；碎片行为过 30 天直接删
        cutoff_day = (datetime.now(_TZ) - timedelta(days=int(days))).strftime("%Y-%m-%d")
        cur = conn.execute(
            "UPDATE activity_log SET detail='', feeling='' "
            "WHERE day < ? AND kind IN ('tv','travel') AND (detail!='' OR feeling!='')",
            (cutoff_day,),
        )
        cleared = cur.rowcount or 0
        prune_day = (datetime.now(_TZ) - timedelta(days=ACTIVITY_KEEP_DAYS)).strftime("%Y-%m-%d")
        cur = conn.execute(
            "DELETE FROM activity_log WHERE day < ? AND kind NOT IN ('tv','travel')",
            (prune_day,),
        )
        pruned = cur.rowcount or 0
        conn.commit()
    return {"compressed": compressed, "activity_cleared": cleared, "activity_pruned": pruned}


_CONTENT_Q = re.compile(r"(讲什么|讲的什么|剧情|内容|介绍|演什么|说什么|好看吗|怎么样|是什么剧|什么电影)")


def _looks_like_meta(text: str) -> bool:
    """豆瓣的 intro 有时只是一行“地区 / 类型 / 导演 / 演员”，不是剧情。"""
    s = str(text or "").strip()
    if not s:
        return True
    if len(s) >= 120:
        return False
    return (" / " in s) and ("。" not in s) and ("，" not in s)


def public_info_for_query(query: str, episodes: list[dict]) -> tuple[str, str]:
    """用户明确追问旧作品“讲什么”时，查一次公开资料；查不到就空着。

    只对带“只剩名字”标记的经历生效，且只在问题里出现内容类追问时触发。
    返回 (资料块, 来源)；资料块会明确写“公开资料，不是你自己的记忆”。
    """
    q = str(query or "")
    if not q or not _CONTENT_Q.search(q):
        return "", ""
    anchors = []
    for e in episodes or []:
        a = anchor_of(e)
        if a.get("name"):
            anchors.append(a)
    if not anchors:
        return "", ""
    # 一轮最多查一条，别把一次聊天拖成搜索请求风暴
    a = anchors[0]
    name = a["name"]
    try:
        from .. import settings_store
        # K630：搜索开关存的是 "0"/"1"；bool("0") 是 True，关掉联网搜索也照样查。
        if not settings_store.get_bool("search.enabled", True):
            return "", ""
    except Exception:
        pass
    try:
        from ..tools import webinfo
    except Exception:
        return "", ""
    hit = None
    source = "web:douban"
    try:
        hits = webinfo.douban_search(name, 1)
        if hits:
            hit = hits[0]
    except Exception:
        hit = None
    # 豆瓣只给“地区 / 类型 / 主演”这种一行元信息时，再查一次剧情简介，
    # 否则用户问“讲什么”，回答里只有类型和演员，等于没回答。
    if not hit or _looks_like_meta((hit.get("intro") or hit.get("meta") or "")):
        try:
            web_hits = webinfo.search_web(f"{name} 剧情简介", 5) or []
            best = None
            best_score = -1
            for h in web_hits:
                title = str(h.get("title") or "")
                sn = str(h.get("snippet") or "").strip()
                if len(sn) < 30:
                    continue
                if name not in (title + sn):
                    continue
                score = len(sn)
                if any(k in sn for k in ("剧情", "故事", "讲述", "谜题", "命运", "案件", "家庭", "人生")):
                    score += 80
                if "豆瓣" in title:
                    score -= 30
                if "百科" in title:
                    score += 20
                if any(k in title for k in ("腾讯视频", "爱奇艺", "优酷", "芒果")):
                    score += 20
                if any(k in title for k in ("意思", "解释", "词语")):
                    score -= 100
                if score > best_score:
                    best_score = score
                    best = h
            if best:
                hit = {"title": name,
                       "intro": (best.get("snippet") or "")[:220], "meta": "网页搜索"}
                source = "web:search"
        except Exception:
            pass
    if not hit:
        try:
            hits = webinfo.search_web(f"{name} 剧情简介", 3)
            if hits:
                hit = {"title": hits[0].get("title") or name,
                       "intro": (hits[0].get("snippet") or "")[:220], "meta": "网页搜索"}
                source = "web:search"
        except Exception:
            hit = None
    if not hit:
        return "", ""
    intro = (hit.get("intro") or hit.get("meta") or "").strip()
    if not intro:
        return "", ""
    block = (
        "\n\n【旧作品的公开资料（不是你自己的记忆）】\n"
        f"- {hit.get('title') or name}：{intro}\n"
        "这条资料是刚查的公开介绍，只能用来回答“它讲什么”；"
        "不要说成“我看过/我记得剧情”，也不许补资料里没有的人物和情节。"
    )
    return block, source
