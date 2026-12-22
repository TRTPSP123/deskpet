"""删除机制：范围解析 + 软删/硬删 + 依赖追踪 + 局部重建。对应文档第 10 节。

- 软删：messages.status='deleted'，内容保留可审计，默认不召回；
- 依赖追踪：按 source_ids 反查衍生记忆（episode/summary），来源全删→deprecated、部分删→needs_review/needs_rebuild；
- 硬删：物理清除原文与衍生，写 deletion_audit。

2026-12-05 补两件事：
1. 硬删原来只删数据库行，`data/voices/` 里的音频文件会留在盘上。
   用户翻文件夹能翻到，那不叫删除，叫藏起来。现在一起清。
2. 新增按「记忆节点」删除：星图上的一颗星是 episode，
   删星之前必须把它拆回原话，否则原文还躺在聊天记录里。
"""
from __future__ import annotations

import datetime
import json
import os
import time
import uuid
from pathlib import Path

from .. import db
from ..config import config

_TABLE = {"episode": "episodes", "summary": "summaries"}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _voices_dir() -> Path:
    """音频都落在 data/voices 下，和数据库同级（api/voice.py 也是这么取的）。"""
    try:
        return Path(config.db_path).parent / "voices"
    except Exception:
        return Path("voices")


def sweep_orphan_voices(max_age_hours: int = 24, dry_run: bool = False) -> dict:
    """清掉 data/voices 里没有任何消息引用的音频文件。

    2026-12-07（缺陷库 2.3.7）：硬删只删了库里的行，盘上的音频一直留着。时间一长
    voices 目录里全是孤儿——占地倒是小事，主要是"我明明删了，文件夹里还在"，
    对删除权的承诺是打折的。复核时实测 101 个文件 / 78 条消息引用，约 23 个孤儿。

    两条保命规则：
    1. 只删 **不被任何 messages.audio 引用** 的文件；
    2. 只删 mtime 超过 max_age_hours 的——刚写进来的那一刻可能还没落库，
       马上扫会误伤正在生成的那一条。
    """
    vd = _voices_dir()
    empty = {"scanned": 0, "orphans": 0, "deleted": 0, "freed_mb": 0.0, "dry_run": dry_run}
    if not vd.is_dir():
        return empty
    try:
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT DISTINCT audio FROM messages WHERE audio IS NOT NULL AND audio != ''"
        ).fetchall()
        alive = {(str(r["audio"] or "").strip().lower()) for r in rows}
    except Exception:
        # 查不到引用就先不动手——宁可不删，也不能把还在用的音频删了
        return {**empty, "error": "查不到 messages.audio，本次不清理"}
    cutoff = time.time() - max_age_hours * 3600
    scanned = orphans = deleted = 0
    freed = 0.0
    names: list[str] = []
    for p in vd.iterdir():
        try:
            if not p.is_file():
                continue
            scanned += 1
            if p.name.strip().lower() in alive:
                continue
            st = p.stat()
            if st.st_mtime > cutoff:
                continue
            orphans += 1
            if len(names) < 10:
                names.append(p.name)
            if dry_run:
                continue
            p.unlink()
            deleted += 1
            freed += st.st_size
        except Exception:
            continue
    return {"scanned": scanned, "orphans": orphans, "deleted": deleted,
            "freed_mb": round(freed / 1048576, 2), "names": names, "dry_run": dry_run}


def _audio_names_of(conn, message_ids: list[str]) -> list[str]:
    """查出这些消息挂的音频文件名。

    只取 basename：万一某条记录里被写进了 `../`，也不能让它删到目录外面去。
    """
    if not message_ids:
        return []
    marks = ",".join("?" for _ in message_ids)
    try:
        rows = conn.execute(f"SELECT audio FROM messages WHERE id IN ({marks})", list(message_ids)).fetchall()
    except Exception:
        return []  # 老库还没补 audio 列
    names: list[str] = []
    for r in rows:
        try:
            name = (r["audio"] or "").strip()
        except Exception:
            name = ""
        if name:
            base = os.path.basename(name)
            if base and base not in names:
                names.append(base)
    return names


def _parse_time(query: str) -> tuple[int, int] | None:
    """从模糊请求里解析时间范围（昨天/今天）。"""
    now = datetime.datetime.now()
    today = datetime.datetime.combine(now.date(), datetime.time.min)
    if "昨天" in query:
        start = today - datetime.timedelta(days=1)
        return (int(start.timestamp() * 1000), int(today.timestamp() * 1000))
    if "今天" in query:
        return (int(today.timestamp() * 1000), int((today + datetime.timedelta(days=1)).timestamp() * 1000))
    return None


def _extract_keyword(query: str) -> str:
    """去掉时间词/语气词后的关键词片段。"""
    for w in ("昨天", "今天", "删掉", "删除", "那段", "那段话", "聊", "的", "请", "帮我把", "把"):
        query = query.replace(w, "")
    return query.strip()


def _like(s: str) -> str:
    raw = str(s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{raw}%"


def preview_delete(session_id: str, query: str) -> dict:
    """解析删除范围，返回可删条目列表（默认不勾选）。"""
    time_range = _parse_time(query)
    keyword = _extract_keyword(query)
    conn = db.get_conn()

    sql = "SELECT id, seq, role, content, time FROM messages WHERE session_id=? AND status='normal'"
    args: list = [session_id]
    if time_range:
        sql += " AND time BETWEEN ? AND ?"
        args += list(time_range)
    if keyword:
        sql += " AND content LIKE ? ESCAPE '\\'"
        args.append(_like(keyword))
    sql += " ORDER BY seq ASC LIMIT 100"
    rows = conn.execute(sql, args).fetchall()

    items = [
        {"message_id": r["id"], "seq": r["seq"], "role": r["role"], "content": r["content"][:50], "selected": False}
        for r in rows
    ]
    return {"query": query, "count": len(items), "items": items}


def confirm_delete(session_id: str, message_ids: list[str], hard: bool = False) -> dict:
    """执行删除：软删/硬删 + 依赖追踪 + 索引清理 + 音频文件清理。"""
    conn = db.get_conn()
    now = _now_ms()
    ids_set = set(message_ids)
    affected: list[dict] = []
    audio_names: list[str] = []

    with db._lock:
        if hard:
            # 删行之前先把文件名记下来，删完就查不到了
            audio_names = _audio_names_of(conn, message_ids)
        # 1. 软删原文（硬删则物理清除）
        #    2026-12-06：这里原来直接 return len(message_ids)，是"打算删几条"
        #    不是"真删掉几条"。传进来一个不存在的 id 也会报 deleted=1，
        #    界面就会把一行没删掉的东西从眼前抹掉。改成按 rowcount 实数。
        deleted = 0
        not_found: list[str] = []
        for mid in message_ids:
            if hard:
                cur = conn.execute("DELETE FROM messages WHERE id=? AND session_id=?", (mid, session_id))
            else:
                cur = conn.execute(
                    "UPDATE messages SET status='deleted' WHERE id=? AND session_id=?", (mid, session_id)
                )
            if cur.rowcount:
                deleted += 1
            else:
                not_found.append(mid)
        # 2. 依赖追踪：反查衍生
        derived = _find_derived(conn, ids_set)
        for d in derived:
            src = set(_split_source_ids(d["source_ids"]))
            table = _TABLE.get(d["type"])
            if not table:
                continue
            if src.issubset(ids_set):
                # 来源全删
                if hard:
                    conn.execute(f"DELETE FROM {table} WHERE id=?", (d["id"],))
                    affected.append({"type": d["type"], "id": d["id"], "action": "hard_delete"})
                else:
                    conn.execute(f"UPDATE {table} SET status='deprecated' WHERE id=?", (d["id"],))
                    affected.append({"type": d["type"], "id": d["id"], "action": "deprecated"})
            else:
                # 部分删
                new_status = "needs_rebuild" if d["type"] == "summary" else "needs_review"
                conn.execute(f"UPDATE {table} SET status=? WHERE id=?", (new_status, d["id"]))
                affected.append({"type": d["type"], "id": d["id"], "action": new_status})
        # 3. 索引清理
        for mid in message_ids:
            conn.execute("DELETE FROM messages_fts WHERE message_id=?", (mid,))
        # 3.5 记忆 3+2：同步清掉派生 schema/intent 里失效的证据指针（清空则过期）
        try:
            from . import evolve as _evolve
            tokens = list(message_ids) + ["msg:" + m for m in message_ids]
            tokens += [d["id"] for d in derived] + ["episode:" + d["id"] for d in derived if d.get("type") == "episode"]
            _evolve.forget_evidence(conn, tokens, now_ms=now)
        except Exception:
            pass
        # 4. 审计
        conn.execute(
            "INSERT INTO deletion_audit(id, target_type, target_ids, mode, affected_memories, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                uuid.uuid4().hex,
                "messages",
                ",".join(message_ids),
                "hard" if hard else "soft",
                str(len(affected)),
                now,
            ),
        )
        conn.commit()

    # 5. 硬删才动文件，而且必须放在 commit 之后
    #    顺序不能反：文件先删了、库没删成，就是"记录还在但播不出声"；
    #    库删了文件还在，最多留个孤儿文件，不会丢东西。
    files_deleted = 0
    if hard and audio_names:
        vdir = _voices_dir()
        for name in audio_names:
            try:
                p = vdir / name
                if p.is_file():
                    p.unlink()
                    files_deleted += 1
            except Exception:
                pass  # 删不掉不算失败，孤儿文件留给下次清理

    return {"deleted": deleted, "not_found": not_found, "affected": affected, "files_deleted": files_deleted}


def _find_derived(conn, ids_set: set[str]) -> list[dict]:
    derived = []
    for typ, table in _TABLE.items():
        for row in conn.execute(f"SELECT id, source_ids FROM {table} WHERE status='active'").fetchall():
            src = set(_split_source_ids(row["source_ids"]))
            if src & ids_set:
                derived.append({"type": typ, "id": row["id"], "source_ids": row["source_ids"]})
    return derived


# ---------- 按「记忆节点」删除（2026-12-05 新增） ----------

def _norm_message_token(token: str) -> str:
    """source_ids 里混着几种写法，统一成裸 id。

    实测库里同时存在：32 位裸 id、`msg:` + 32 位、16 位截断、6 位垃圾。
    写 source_ids 的代码改过好几版，历史数据回填不了，只能读的时候兼容。
    """
    t = (token or "").strip()
    if t.lower().startswith("msg:"):
        t = t[4:]
    # 2026-12-15：JSON 数组写法漏出来的引号/方括号也一并剥掉，
    # 否则 ["abc"] 解出来是 `"abc"` 这种带引号的串，查 messages 永远查不到。
    return t.strip().strip("\"'[] \t\r\n")


def _split_source_ids(raw: str) -> list[str]:
    """把 source_ids 字段拆成裸 token 列表。

    2026-12-15 修（缺陷：星图「让它忘掉」预览恒为空）：
    这一列现在主要写 **JSON 数组字符串**（`["a", "b"]`），但老库和老代码里
    还留着逗号拼接（`a,b`）、单条裸 id（`4ca83871...`）、导入标记（`import`）。
    原来一律 `raw.split(",")`，遇到 JSON 数组会拆出 `["a"` 和 `"b"]` 这种残渣，
    查 messages 全查不到——表现就是 count=0 且 missing 等于引用条数，
    用户以为「这颗星没有原话」，其实只是格式没认出来。
    """
    s = (raw or "").strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return [str(x) for x in arr if str(x).strip()]
        except Exception:
            # 半截 JSON / 单引号写法：退回按逗号剥壳
            pass
        s = s.strip("[]")
    out: list[str] = []
    for tok in s.split(","):
        t = _norm_message_token(tok)
        if t:
            out.append(t)
    return out


def _find_node_row(conn, node_id: str, kind: str):
    """按 hex id 或 rowid 找节点行。

    星图接口返回给前端的 id 是 episodes.rowid（数字），不是 id（32 位 hex）。
    两种都得认，否则前端点了「忘掉」会找不到人。
    """
    table = _TABLE.get(kind)
    if not table:
        return None
    try:
        row = conn.execute(
            f"SELECT rowid AS rid, source_ids FROM {table} WHERE id=?", (node_id,)
        ).fetchone()
    except Exception:
        row = None
    if row:
        return row
    if str(node_id).isdigit():
        try:
            return conn.execute(
                f"SELECT rowid AS rid, source_ids FROM {table} WHERE rowid=?", (int(node_id),)
            ).fetchone()
        except Exception:
            return None
    return None


def _find_message_by_prefix(conn, token: str):
    """老库里存着 16 位截断 id（如 e625ae42752e4b0a），全等匹配永远落空。

    2026-12-15 补：对「看起来像 id 前缀」的 token 再做一次唯一前缀匹配，
    只认恰好命中一条的情况——命中两条以上宁可算 missing，也不猜。
    """
    t = (token or "").strip().lower()
    if not (8 <= len(t) < 32):
        return None
    if any(ch not in "0123456789abcdef" for ch in t):
        return None
    try:
        rows = conn.execute("SELECT id FROM messages WHERE id LIKE ?", (t + "%",)).fetchall()
    except Exception:
        return None
    if rows and len(rows) == 1:
        return rows[0]
    return None


def resolve_node(node_id: str, kind: str = "episode") -> dict:
    """把一个记忆节点拆回它背后的原始消息。

    星图上的一颗星是 episode，聊天记录里的一条是 message——粒度不一样。
    删星之前必须先把星拆回原话：只删星、原文还在聊天记录里，等于没删干净。

    kind: message / episode / summary / diary
    日记的主键是 (session_id, day)，约定 node_id 写成 "session_id|day"。

    返回 {ids: 能对上的 message id, missing: 对不上的条数}。
    missing 不是错误——消息可能早被删了，或来自旧库迁移。实测 163 个引用里
    有 30 个指向的消息已经不在了；不能因为原话丢了就不让删星。
    """
    kind = (kind or "episode").strip().lower()
    if kind == "message":
        return {"ids": [node_id], "missing": 0}

    conn = db.get_conn()
    tokens: list[str] = []
    if kind in ("episode", "summary"):
        row = _find_node_row(conn, node_id, kind)
        raw = (row["source_ids"] if row else "") or ""
        tokens = _split_source_ids(raw)
    elif kind == "diary":
        if "|" not in node_id:
            return {"ids": [], "missing": 0}
        sid, day = node_id.split("|", 1)
        try:
            row = conn.execute(
                "SELECT source_ids FROM diaries WHERE session_id=? AND day=?", (sid, day)
            ).fetchone()
        except Exception:
            return {"ids": [], "missing": 0}
        raw = (row["source_ids"] if row else "") or ""
        tokens = _split_source_ids(raw)
    else:
        return {"ids": [], "missing": 0}

    ids: list[str] = []
    missing = 0
    for tok in tokens:
        t = _norm_message_token(tok)
        if not t:
            continue
        try:
            r = conn.execute("SELECT id FROM messages WHERE id=?", (t,)).fetchone()
        except Exception:
            r = None
        if not r:
            r = _find_message_by_prefix(conn, t)
        if r:
            if r["id"] not in ids:
                ids.append(r["id"])
        else:
            missing += 1
    return {"ids": ids, "missing": missing}


def resolve_node_messages(node_id: str, kind: str = "episode") -> list[str]:
    """只要原话 id 的简版，给预览接口用。"""
    return resolve_node(node_id, kind)["ids"]


def _note_diary_suppressed(conn, session_id: str, day: str, reason: str = "user") -> None:
    """给被删掉的日记留一块墓碑。

    2026-12-07 补（缺陷库 2.3.5）：删掉当天的日记之后，`diary.build()` 下次打开这一页
    会重新生成一篇——库里没记录，它以为那天还没写。用户看到的就是"删了又长出来"。
    墓碑表记下 (session_id, day)，build() 读到就直接返回空，不再现编。

    用 CREATE TABLE IF NOT EXISTS 而不是等迁移脚本：老库第一次删日记时自己就把表建出来，
    不会因为"忘了跑迁移"又在用户机器上炸一次。
    """
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS diary_suppress("
            " session_id TEXT NOT NULL, day TEXT NOT NULL,"
            " reason TEXT, created_at INTEGER,"
            " PRIMARY KEY(session_id, day))"
        )
        conn.execute(
            "INSERT OR REPLACE INTO diary_suppress(session_id, day, reason, created_at)"
            " VALUES(?,?,?,?)",
            (session_id, day, reason, _now_ms()),
        )
    except Exception:
        pass


def _drop_node_row(conn, node_id: str, kind: str, hard: bool) -> bool:
    """删节点本身（星图上那颗星 / 日记那一条）。"""
    try:
        with db._lock:
            if kind in ("episode", "summary"):
                table = _TABLE.get(kind)
                row = _find_node_row(conn, node_id, kind)
                if not table or not row:
                    return False
                rid = row["rid"]
                if hard:
                    cur = conn.execute(f"DELETE FROM {table} WHERE rowid=?", (rid,))
                else:
                    cur = conn.execute(f"UPDATE {table} SET status='deprecated' WHERE rowid=?", (rid,))
            elif kind == "diary" and "|" in node_id:
                sid, day = node_id.split("|", 1)
                # 先立墓碑再删行：删了不立，下次打开就会重新长一篇出来
                _note_diary_suppressed(conn, sid, day)
                cur = conn.execute("DELETE FROM diaries WHERE session_id=? AND day=?", (sid, day))
            else:
                return False
            conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


def delete_by_node(node_id: str, kind: str = "episode", hard: bool = True) -> dict:
    """按记忆节点删除：节点本身 + 它背后能找回的原话和音频。

    为什么要连节点一起删：只删原话不删星，星图上那颗星还亮着，
    点开是空的——比不删更让人困惑。
    """
    kind = (kind or "episode").strip().lower()
    info = resolve_node(node_id, kind)
    ids: list[str] = info["ids"]
    conn = db.get_conn()

    node_deleted = _drop_node_row(conn, node_id, kind, hard)
    try:
        from . import evolve as _evolve
        _evolve.forget_evidence(conn, [node_id, f"{kind}:{node_id}"])
        conn.commit()
    except Exception:
        pass

    if not ids:
        return {
            "ok": node_deleted,
            "node": node_id,
            "kind": kind,
            "node_deleted": node_deleted,
            "deleted": 0,
            "files_deleted": 0,
            "missing": info["missing"],
            "affected": [],
        }

    # 星图是跨会话的，按每条消息自己的 session_id 分组删
    marks = ",".join("?" for _ in ids)
    try:
        rows = conn.execute(
            f"SELECT id, session_id FROM messages WHERE id IN ({marks})", list(ids)
        ).fetchall()
    except Exception:
        rows = []

    groups: dict[str, list[str]] = {}
    for r in rows:
        groups.setdefault(r["session_id"] or "", []).append(r["id"])

    total = 0
    files = 0
    affected: list[dict] = []
    for sid, mids in groups.items():
        res = confirm_delete(sid, mids, hard=hard)
        total += int(res.get("deleted", 0))
        files += int(res.get("files_deleted", 0))
        affected.extend(res.get("affected", []))

    return {
        "ok": True,
        "node": node_id,
        "kind": kind,
        "node_deleted": node_deleted,
        "deleted": total,
        "files_deleted": files,
        "missing": info["missing"],
        "affected": affected,
    }


def delete_diary(session_id: str, day: str, with_messages: bool = False) -> dict:
    """撕掉某一篇日记（日记页「撕掉这一页」的底）。

    2026-12-16：删除权第 4 处入口。跟 `delete_by_node(..., "diary")` 的区别：
    - 这里连 `diary_marks`（划线/批注）和 `diary_archive` 一起清；不然页没了，
      批注还悬在「批注」面板里，点开是空的。
    - 默认**只撕这一页**：立墓碑 `diary_suppress` + 删 diaries 行，`diary.build()`
      以后不会再重写这一天；那天的聊天记录原样保留。
    - `with_messages=True` 才把写进这页的原话（以及带语音的音频文件）一起删，
      走现成的 `delete_by_node`（它先解析 source_ids 再删，顺序不能反）。
    """
    sid = (session_id or "").strip()
    d = (day or "").strip()
    if not sid or not d:
        return {"ok": False, "error": "缺少会话或日期", "diary_deleted": False,
                "marks_deleted": 0, "archive_deleted": 0,
                "deleted": 0, "files_deleted": 0, "missing": 0}
    node_id = sid + "|" + d

    res = {
        "node_deleted": False, "deleted": 0, "files_deleted": 0,
        "missing": 0, "affected": [],
    }
    if with_messages:
        res = delete_by_node(node_id, "diary", hard=True)
    else:
        res = {"node_deleted": _drop_node_row(db.get_conn(), node_id, "diary", True),
               "deleted": 0, "files_deleted": 0, "missing": 0, "affected": []}

    marks_deleted = 0
    archive_deleted = 0
    try:
        conn = db.get_conn()
        with db._lock:
            cur = conn.execute("DELETE FROM diary_marks WHERE day=?", (d,))
            marks_deleted = cur.rowcount or 0
            try:
                cur = conn.execute("DELETE FROM diary_archive WHERE day=?", (d,))
                archive_deleted = cur.rowcount or 0
            except Exception:  # 老库可能没有这张表
                archive_deleted = 0
            conn.commit()
    except Exception:
        pass

    return {
        "ok": True,
        "node": node_id,
        "day": d,
        "kind": "diary",
        "with_messages": bool(with_messages),
        "diary_deleted": bool(res.get("node_deleted")),
        "marks_deleted": marks_deleted,
        "archive_deleted": archive_deleted,
        "deleted": int(res.get("deleted", 0) or 0),
        "files_deleted": int(res.get("files_deleted", 0) or 0),
        "missing": int(res.get("missing", 0) or 0),
        "affected": res.get("affected", []),
    }
