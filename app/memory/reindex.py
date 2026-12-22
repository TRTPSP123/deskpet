# -*- coding: utf-8 -*-
"""把"记忆"从底本重新长一遍。

底本 = `messages`（append-only，只软删不物理删）。
记忆 = `episodes` / `user_profile` / `thoughts` 等派生层，随时可以从底本重算。

这个模块只做两件事：
  1. `plan()`  只看不动：告诉你"如果现在重算，会得到多少条、哪些会变"。
  2. `run()`   真的重算：先快照 → 归档旧派生行 → 删掉 → 从底本重建 → 记一笔 run。

**它永远不写 `messages`，一条都不改。** 这是红线。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .. import db
from ..config import config

FRAMEWORK_VER = "mem-2026-11-21-1"
SCOPES = ("episodes", "profile")
_BACKUP_DIR = "backups"


# ── 工具 ────────────────────────────────────────────────────────────────
def _now_ms() -> int:
    return int(time.time() * 1000)


def _conn() -> sqlite3.Connection:
    return db.get_conn()


def _ensure_tables() -> None:
    c = _conn()
    c.execute(
        """CREATE TABLE IF NOT EXISTS reindex_runs(
               id TEXT PRIMARY KEY,
               started_at INTEGER NOT NULL,
               finished_at INTEGER,
               framework TEXT NOT NULL,
               scopes TEXT NOT NULL,
               stats TEXT,
               snapshot TEXT,
               created_ids TEXT,
               status TEXT DEFAULT 'running'
           )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS reindex_archive(
               run_id TEXT NOT NULL,
               tbl TEXT NOT NULL,
               payload TEXT NOT NULL
           )"""
    )
    c.commit()


def _snapshot(tag: str) -> str:
    """用 SQLite 官方 backup 接口做一致性快照（不是 cp）。"""
    d = config.data_dir / _BACKUP_DIR / f"reindex-{tag}"
    d.mkdir(parents=True, exist_ok=True)
    dst_path = d / "deskpet.db"
    src = _conn()
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
    return str(dst_path)


# ── 底本 → 候选 ──────────────────────────────────────────────────────────
def _user_messages(limit: int = 0, days: int = 0) -> list[dict]:
    sql = ("SELECT id, session_id, seq, content, time FROM messages "
           "WHERE role='user' AND status='normal' AND content<>''")
    args: list = []
    if days and days > 0:
        sql += " AND time >= ?"
        args.append(_now_ms() - days * 86400_000)
    sql += " ORDER BY time ASC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in _conn().execute(sql, args).fetchall()]



# 不是"他生活里的事"的几类：问新闻、让我去搜、给我定规矩
_NOT_MY_LIFE = (
    "搜一下", "搜一搜", "帮我搜", "你知道吗", "你知道么", "你怎么看",
    "热点", "新闻", "到底怎么回事",
)
_NOT_MY_LIFE_HEAD = ("叫我", "以后", "记住", "别记")


def _looks_like_my_life(text: str) -> bool:
    """一眼判断：这句是不是"关于他"的事，而不是问新闻/给我下规矩。"""
    t = (text or "").strip()
    if not t:
        return False
    if any(m in t for m in _NOT_MY_LIFE):
        return False
    if any(m in t[:6] for m in _NOT_MY_LIFE_HEAD):
        return False
    if "我" not in t and len(t) < 20:
        return False
    return True


def _episode_candidates(msgs: list[dict]) -> list[dict]:
    """复用既有判据：标签 + 锚点 + 去重 + 三条防呆。"""
    from . import anchor as _anchor
    from . import tags as _tags

    out, seen = [], set()
    for m in msgs:
        text = (m["content"] or "").strip()
        if not text or len(text) < 4:
            continue
        if not _looks_like_my_life(text):
            continue
        tag = ""
        try:
            tag = _tags.tag_of(text) or ""
        except Exception:
            tag = ""
        if not tag:
            continue
        # 偏好陈述（看什么剧/读什么书）没有生活锚点，但最常被问起——
        # 规则层也得收，否则"从底本重建"永远重建不出这类事（2026-11-22）
        try:
            from .episode import _is_preference as _is_pref
            _pref = _is_pref(text)
        except Exception:
            _pref = False
        if not _pref:
            try:
                if not _anchor.has_anchor(text):
                    continue
            except Exception:
                continue
        key = text.replace(" ", "")[:14]
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "id": f"re{abs(hash((m['id'], FRAMEWORK_VER))) % (1 << 40):x}",
            "session_id": m["session_id"],
            "who": "user",
            "when_time": m["time"],
            "what": text[:60],
            "result": "",
            "unfinished": 1 if any(w in text for w in ("还没", "打算", "要不要", "纠结")) else 0,
            "source_ids": f"msg:{m['id']}",
            "salience": 0.72 if _pref else 0.8,
            "confidence": 0.7,
            "tag": tag,
            "zone": "hot",
        })
    return out


def _profile_candidates(msgs: list[dict], allow_model: bool = False) -> list[dict]:
    """只跑规则层（不烧模型），把每句话能抽到的事实收集起来，取最后写的值。"""
    from . import user_profile as up

    facts: dict[tuple[str, str], dict] = {}
    for m in msgs:
        text = (m["content"] or "").strip()
        if not text:
            continue
        try:
            got = up._extract_by_rules(text)  # 私有但稳定：返回 (cat, facet, val, detail)
        except Exception:
            continue
        if not got and allow_model:
            try:
                got = up._extract_by_model(text)  # 只在规则抽不到时才问模型，省费用
            except Exception:
                got = []
        for cat, facet, val, detail in got:
            if facet != "配偶":
                try:
                    if not up._plausible(cat, facet, val):
                        continue
                except Exception:
                    continue
            facts[(cat, facet)] = {
                "category": cat, "facet": facet, "value": val,
                "detail_level": detail, "confidence": 0.85,
                "source_text": text[:200], "source_seq": m["seq"],
            }
    return list(facts.values())


def status() -> dict:
    _ensure_tables()
    c = _conn()
    q = lambda s, *a: c.execute(s, a).fetchone()[0]  # noqa: E731
    return {
        "framework": FRAMEWORK_VER,
        "messages": q("SELECT COUNT(*) FROM messages WHERE status='normal'"),
        "user_messages": q("SELECT COUNT(*) FROM messages WHERE role='user' AND status='normal'"),
        "episodes_active": q("SELECT COUNT(*) FROM episodes WHERE status='active'"),
        "profile_active": q("SELECT COUNT(*) FROM user_profile WHERE status='active'"),
        "runs": q("SELECT COUNT(*) FROM reindex_runs"),
    }


def plan(scopes=SCOPES, limit: int = 0, days: int = 0) -> dict:
    _ensure_tables()
    msgs = _user_messages(limit, days)
    out = {"framework": FRAMEWORK_VER, "messages": len(msgs), "scopes": {}}
    if "episodes" in scopes:
        eps = _episode_candidates(msgs)
        out["scopes"]["episodes"] = {
            "would_create": len(eps),
            "now_active": status()["episodes_active"],
            "samples": [{"what": e["what"], "tag": e["tag"]} for e in eps[-5:]],
        }
    if "profile" in scopes:
        pf = _profile_candidates(msgs)
        now_pf = status()["profile_active"]
        out["scopes"]["profile"] = {
            "would_create": len(pf),
            "now_active": now_pf,
            "warn": ("规则层重建比现在还少：模型抽到的那些值会丢，除非 allow_model=true"
                     if len(pf) < now_pf else ""),
            "samples": [{"facet": p["facet"], "value": p["value"]} for p in pf[-5:]],
        }
    return out


def _rebuild_scopes(c, run_id: str, scopes, msgs, merge: bool,
                    stats: dict, created: list) -> None:
    """归档旧派生行并从底本重建；异常由 run() 统一回滚。"""
    # 归档旧的派生行（不是删了就算，留着可回滚）
    if "episodes" in scopes:
        rows = [dict(r) for r in c.execute("SELECT * FROM episodes WHERE status='active'").fetchall()]
        for r in rows:
            c.execute("INSERT INTO reindex_archive(run_id,tbl,payload) VALUES(?,?,?)",
                      (run_id, "episodes", json.dumps(r, ensure_ascii=False)))
        c.execute("UPDATE episodes SET status='superseded' WHERE status='active'")
        c.commit()
        stats["archived_episodes"] = len(rows)

    if "profile" in scopes and not merge:
        rows = [dict(r) for r in c.execute("SELECT * FROM user_profile WHERE status='active'").fetchall()]
        for r in rows:
            c.execute("INSERT INTO reindex_archive(run_id,tbl,payload) VALUES(?,?,?)",
                      (run_id, "user_profile", json.dumps(r, ensure_ascii=False)))
        c.execute("UPDATE user_profile SET status='superseded' WHERE status='active'")
        c.commit()
        stats["archived_profile"] = len(rows)

    # 重建
    if "episodes" in scopes:
        eps = _episode_candidates(msgs)
        for e in eps:
            c.execute(
                """INSERT OR REPLACE INTO episodes(
                       id, session_id, who, when_time, what, result, unfinished,
                       source_ids, salience, confidence, version, zone, tag,
                       last_accessed_at, created_at, status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'active')""",
                (e["id"], e["session_id"], e["who"], e["when_time"], e["what"], "",
                 e["unfinished"], e["source_ids"], e["salience"], e["confidence"],
                 1, e["zone"], e["tag"], _now_ms(), _now_ms()),
            )
            created.append("ep:" + str(e["id"]))
        c.commit()
        stats["episodes_created"] = len(eps)

    if "profile" in scopes:
        pf = _profile_candidates(msgs, allow_model=allow_model)
        if merge:
            # 只补缺：库里已有的 (category,facet) 一律不动，绝不覆盖、绝不删除
            have = {(r["category"], r["facet"]) for r in c.execute(
                "SELECT category, facet FROM user_profile WHERE status='active'").fetchall()}
            pf = [p for p in pf if (p["category"], p["facet"]) not in have]
            stats["merged_only"] = True
        for p in pf:
            cur = c.execute(
                """INSERT INTO user_profile(
                       category, facet, value, detail_level, confidence,
                       source_text, source_seq, status, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?, 'active', ?, ?)""",
                (p["category"], p["facet"], p["value"], p["detail_level"],
                 p["confidence"], p["source_text"], p["source_seq"],
                 _now_ms(), _now_ms()),
            )
            # 记 rowid 才能只删本次新建的画像行；不能回滚时把整张 active 表清空。
            created.append(f"pf:{int(cur.lastrowid)}")
        c.commit()
        stats["profile_created"] = len(pf)


def run(scopes=SCOPES, limit: int = 0, allow_model: bool = False, days: int = 0,
        merge: bool = False) -> dict:
    """从底本重建派生层。先快照、再归档、再删、再建。"""
    _ensure_tables()
    scopes = tuple(s for s in scopes if s in SCOPES)
    if not scopes:
        return {"ok": False, "error": "没有要重建的层（可选 episodes / profile）"}

    msgs = _user_messages(limit, days)
    if not msgs:
        return {"ok": False, "error": "底本是空的，没什么可重建"}

    tag = time.strftime("%Y%m%d-%H%M%S")
    snap = _snapshot(tag)
    run_id = f"rx{_now_ms():x}"
    c = _conn()

    c.execute(
        "INSERT INTO reindex_runs(id,started_at,framework,scopes,snapshot,status) VALUES(?,?,?,?,?,?)",
        (run_id, _now_ms(), FRAMEWORK_VER, ",".join(scopes), snap, "running"),
    )
    c.commit()

    stats: dict[str, dict] = {}
    created: list[str] = []

    try:
        _rebuild_scopes(c, run_id, scopes, msgs, merge, stats, created)
    except Exception as exc:  # noqa: BLE001 - 中途失败必须恢复旧派生层，不能留半成品
        try:
            c.rollback()
        except Exception:
            pass
        try:
            rb = rollback(run_id)
        except Exception as rb_exc:  # noqa: BLE001
            rb = {"ok": False, "error": f"{type(rb_exc).__name__}: {rb_exc}"}
        return {"ok": False, "run_id": run_id, "snapshot": snap,
                "error": f"{type(exc).__name__}: {exc}",
                "rolled_back": bool(rb.get("ok")), "rollback": rb}

    c.execute(
        "UPDATE reindex_runs SET finished_at=?, stats=?, created_ids=?, status='done' WHERE id=?",
        (_now_ms(), json.dumps(stats, ensure_ascii=False),
         json.dumps(created, ensure_ascii=False), run_id),
    )
    c.commit()
    return {"ok": True, "run_id": run_id, "snapshot": snap, "stats": stats,
            "note": "底本没动；旧的派生行已归档，可用 rollback 回滚"}


def rollback(run_id: str) -> dict:
    _ensure_tables()
    c = _conn()
    with db._lock:
        row = c.execute("SELECT * FROM reindex_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "没有这次重建记录"}
        row = dict(row)
        if str(row.get("status") or "") == "rolled_back":
            return {"ok": False, "error": "这次重建已经回滚过了，不用再回滚一次"}
        try:
            created = json.loads(row.get("created_ids") or "[]")
            if not isinstance(created, list):
                created = []
            stats = json.loads(row.get("stats") or "{}")
            if not isinstance(stats, dict):
                stats = {}
        except Exception:
            return {"ok": False, "error": "这次重建的创建记录损坏，无法安全回滚"}
        scopes = {s.strip() for s in str(row.get("scopes") or "").split(",") if s.strip()}
        merge = bool(stats.get("merged_only"))

        ep_ids: list[str] = []
        pf_rowids: list[int] = []
        legacy_ep: list[str] = []
        legacy_pf: list[str] = []
        for item in created:
            s = str(item or "")
            if not s:
                continue
            if s.startswith("ep:"):
                ep_ids.append(s[3:])
            elif s.startswith("pf:"):
                try:
                    pf_rowids.append(int(s[3:].split(":", 1)[0]))
                except ValueError:
                    pass
            elif "/" in s:
                legacy_pf.append(s)
            else:
                legacy_ep.append(s)

        try:
            # 先删本次建出来的：按 scope / 本次 rowid 和 key 精确删，不能把无关 active 画像一锅端。
            if "episodes" in scopes:
                for eid in list(dict.fromkeys(ep_ids + legacy_ep)):
                    c.execute("DELETE FROM episodes WHERE id=?", (eid,))
            if "profile" in scopes:
                for rid in dict.fromkeys(pf_rowids):
                    c.execute("DELETE FROM user_profile WHERE rowid=?", (rid,))
                # 兼容旧版记录（created_ids 里存的是 category/facet 字符串）；
                # merge 旧记录没有归档，按 key 猜删可能误伤，跳过，只删上面能确认的 rowid。
                if not merge:
                    for key in dict.fromkeys(legacy_pf):
                        if "/" not in key:
                            continue
                        cat, facet = key.split("/", 1)
                        c.execute(
                            "DELETE FROM user_profile WHERE status='active' AND category=? AND facet=?",
                            (cat, facet),
                        )

            # 再把归档的放回去；整轮回滚在同一事务里，中途失败就全部撤销。
            back = 0
            for r in c.execute(
                "SELECT tbl,payload FROM reindex_archive WHERE run_id=? ORDER BY rowid", (run_id,)
            ).fetchall():
                tbl = str(r["tbl"] or "")
                if tbl not in ("episodes", "user_profile"):
                    raise ValueError(f"未知归档表：{tbl}")
                payload = json.loads(r["payload"])
                if not isinstance(payload, dict) or not payload:
                    raise ValueError("归档内容为空")
                cols = ",".join('"' + str(k).replace('"', '""') + '"' for k in payload.keys())
                qs = ",".join("?" * len(payload))
                c.execute(f"INSERT OR REPLACE INTO {tbl}({cols}) VALUES({qs})", list(payload.values()))
                back += 1
            cur = c.execute(
                "UPDATE reindex_runs SET status='rolled_back' WHERE id=? AND status<>'rolled_back'",
                (run_id,),
            )
            if int(cur.rowcount or 0) == 0:
                c.rollback()
                return {"ok": False, "error": "这次重建已经回滚过了，不用再回滚一次"}
            c.commit()
            return {"ok": True, "restored": back}
        except Exception as exc:  # noqa: BLE001
            try:
                c.rollback()
            except Exception:
                pass
            return {"ok": False, "error": f"回滚失败，已撤销本次回滚：{type(exc).__name__}"}


def diff(days: int = 30, limit: int = 0) -> dict:
    """只看不动：拿"最近 N 天重算出来的画像"跟"现在库里的"比一比。

    用途：决定要不要真的重建之前，先知道会不会把好数据弄丢。
    """
    _ensure_tables()
    msgs = _user_messages(limit, days)
    cand = {(p["category"], p["facet"]): p for p in _profile_candidates(msgs)}
    cur = {(r["category"], r["facet"]): dict(r) for r in _conn().execute(
        "SELECT category, facet, value, detail_level, confidence FROM user_profile "
        "WHERE status='active'").fetchall()}

    kept, conflict, new = [], [], []
    for k, c in cand.items():
        o = cur.get(k)
        if not o:
            new.append({"key": f"{k[0]}/{k[1]}", "value": c["value"]})
        elif (o["value"] or "") == (c["value"] or ""):
            kept.append({"key": f"{k[0]}/{k[1]}", "value": c["value"]})
        else:
            conflict.append({"key": f"{k[0]}/{k[1]}", "now": o["value"], "would": c["value"]})
    lost = [{"key": f"{k[0]}/{k[1]}", "value": v["value"]}
            for k, v in cur.items() if k not in cand]

    return {
        "days": days, "messages": len(msgs),
        "now_active": len(cur), "would_create": len(cand),
        "kept": kept, "conflict": conflict, "new": new, "lost": lost,
        "note": "lost = 现在有、但这次窗口里没重算出来的（可能是因为原话在窗口外，或规则抓不到）",
    }
