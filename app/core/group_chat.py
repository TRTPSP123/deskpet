"""群聊（K517–K536，K537 起线程级角色上下文 + 群聊记忆）：
用户 + 多个宠物角色的群，以及角色和角色直接对话。

- 群聊记录存在全局的 `data/characters/groups.db`，不属于某一个角色的记忆；
- 每个角色发言/写群聊印象时通过 `characters.use_context(char_id)` 进入仅本线程可见的
  角色上下文（不切全局 config、不关别线程连接），读自己的人格内核 / 说话规矩 /
  独立记忆库 / 专属模型，所以并发时也不会串库、串记忆、串性格；
- 点「记进记忆」时每个角色用自己的模型生成第一人称群聊印象，分别写入各自目录的
  `persona/group_memories.json`（最多 20 条），主聊与群聊 prompt 会带上自己的群聊片段；
- 角色互聊有明确轮数上限（1–6 条），不会无限自说自话烧 token。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import characters as chars

_local = threading.local()
_lock = threading.RLock()
_SCHEMA_READY: set[str] = set()
MAX_MEMBERS = 8
MAX_USER_REPLIES = 4
MAX_TURNS = 6


def _now_ms() -> int:
    return int(time.time() * 1000)


def _db_path() -> Path:
    chars.ensure()
    d = chars.base_dir() / "characters"
    d.mkdir(parents=True, exist_ok=True)
    return d / "groups.db"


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
            CREATE TABLE IF NOT EXISTS chat_groups (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                members TEXT NOT NULL DEFAULT '[]',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                last_message TEXT NOT NULL DEFAULT '',
                last_sender TEXT NOT NULL DEFAULT '',
                last_at INTEGER NOT NULL DEFAULT 0,
                memory_upto INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS group_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id TEXT NOT NULL,
                sender_type TEXT NOT NULL,
                sender_id TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                meta TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_group_messages_gid
                ON group_messages(group_id, id);
            """
        )
        conn.commit()
        # K537 老库补列：记录群聊印象已经记到哪条消息（避免重复记同一段）
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(chat_groups)").fetchall()}
            if "memory_upto" not in cols:
                conn.execute("ALTER TABLE chat_groups ADD COLUMN memory_upto INTEGER NOT NULL DEFAULT 0")
                conn.commit()
        except Exception:
            pass
        _SCHEMA_READY.add(key)
    return conn


def _members_of(row) -> list[str]:
    try:
        arr = json.loads(row["members"] or "[]")
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
    except Exception:
        pass
    return []


def _char_map() -> dict[str, dict]:
    try:
        return {it["id"]: it for it in chars.list_items()}
    except Exception:
        return {}


def _member_public(member_ids: list[str]) -> list[dict]:
    cmap = _char_map()
    out = []
    for mid in member_ids:
        it = cmap.get(mid)
        if it:
            out.append({"id": mid, "name": it.get("name") or mid,
                        "avatar_url": it.get("avatar_url") or "",
                        "llm_effective": it.get("llm_effective") or "",
                        "exists": True})
        else:
            out.append({"id": mid, "name": "已删除的角色", "avatar_url": "",
                        "llm_effective": "", "exists": False})
    return out


def _msg_public(row) -> dict:
    meta = {}
    try:
        meta = json.loads(row["meta"] or "{}")
    except Exception:
        meta = {}
    return {
        "id": int(row["id"]),
        "group_id": row["group_id"],
        "sender_type": row["sender_type"],
        "sender_id": row["sender_id"] or "",
        "sender_name": row["sender_name"] or ("用户" if row["sender_type"] == "user" else ""),
        "content": row["content"] or "",
        "created_at": int(row["created_at"] or 0),
        "meta": meta,
    }


def _group_public(row) -> dict:
    mids = _members_of(row)
    return {
        "id": row["id"],
        "name": row["name"],
        "member_ids": mids,
        "members": _member_public(mids),
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or 0),
        "last_message": row["last_message"] or "",
        "last_sender": row["last_sender"] or "",
        "last_at": int(row["last_at"] or 0),
        "memory_upto": int(row["memory_upto"] or 0) if "memory_upto" in row.keys() else 0,
    }


def list_groups() -> list[dict]:
    conn = _conn()
    rows = conn.execute("SELECT * FROM chat_groups ORDER BY updated_at DESC, created_at DESC").fetchall()
    return [_group_public(r) for r in rows]


def _get_row(gid: str):
    conn = _conn()
    return conn.execute("SELECT * FROM chat_groups WHERE id=?", (gid,)).fetchone()


def get_group(gid: str, limit: int = 200) -> dict | None:
    row = _get_row(gid)
    if row is None:
        return None
    conn = _conn()
    lim = max(1, min(int(limit or 200), 500))
    mrows = conn.execute(
        "SELECT * FROM (SELECT * FROM group_messages WHERE group_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (gid, lim),
    ).fetchall()
    out = _group_public(row)
    out["messages"] = [_msg_public(r) for r in mrows]
    return out


def create_group(name: str, member_ids: list[str]) -> dict:
    ids: list[str] = []
    for x in member_ids or []:
        s = str(x or "").strip()
        if s and s not in ids:
            ids.append(s)
    if len(ids) < 2:
        raise ValueError("群聊至少要选 2 个宠物角色（再加上你一起聊）")
    if len(ids) > MAX_MEMBERS:
        raise ValueError(f"一个群最多 {MAX_MEMBERS} 个角色")
    cmap = _char_map()
    missing = [x for x in ids if x not in cmap]
    if missing:
        raise ValueError("有角色已经不存在了，刷新一下再建群")
    nm = str(name or "").strip()[:30]
    if not nm:
        nm = "、".join(cmap[x]["name"] for x in ids[:2]) + "的小群"
        if len(ids) > 2:
            nm = "、".join(cmap[x]["name"] for x in ids[:3]) + "等的小群"
    gid = "g_" + uuid.uuid4().hex[:8]
    now = _now_ms()
    conn = _conn()
    with _lock:
        conn.execute(
            "INSERT INTO chat_groups(id, name, members, created_at, updated_at) VALUES(?,?,?,?,?)",
            (gid, nm, json.dumps(ids, ensure_ascii=False), now, now),
        )
        conn.commit()
    return get_group(gid) or {}


def delete_group(gid: str) -> bool:
    conn = _conn()
    with _lock:
        cur = conn.execute("DELETE FROM chat_groups WHERE id=?", (gid,))
        conn.execute("DELETE FROM group_messages WHERE group_id=?", (gid,))
        conn.commit()
        return cur.rowcount > 0


def remove_member_globally(cid: str) -> None:
    """删除角色时从所有群里摘掉它；群聊记录保留历史，但不再把它算作成员。"""
    try:
        conn = _conn()
        rows = conn.execute("SELECT id, members FROM chat_groups").fetchall()
        with _lock:
            for r in rows:
                mids = [m for m in _members_of(r) if m != cid]
                if len(mids) == len(_members_of(r)):
                    continue
                if not mids:
                    conn.execute("DELETE FROM chat_groups WHERE id=?", (r["id"],))
                    conn.execute("DELETE FROM group_messages WHERE group_id=?", (r["id"],))
                else:
                    conn.execute("UPDATE chat_groups SET members=?, updated_at=? WHERE id=?",
                                 (json.dumps(mids, ensure_ascii=False), _now_ms(), r["id"]))
            conn.commit()
    except Exception:
        pass


def _add_message(gid: str, sender_type: str, sender_id: str, sender_name: str,
                 content: str, meta: dict | None = None) -> dict:
    now = _now_ms()
    conn = _conn()
    with _lock:
        cur = conn.execute(
            "INSERT INTO group_messages(group_id, sender_type, sender_id, sender_name, content, created_at, meta) "
            "VALUES(?,?,?,?,?,?,?)",
            (gid, sender_type, sender_id or "", sender_name or "", content or "", now,
             json.dumps(meta or {}, ensure_ascii=False)),
        )
        conn.execute(
            "UPDATE chat_groups SET updated_at=?, last_message=?, last_sender=?, last_at=? WHERE id=?",
            (now, (content or "")[:160], sender_name or "", now, gid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM group_messages WHERE id=?", (cur.lastrowid,)).fetchone()
    return _msg_public(row)


def _recent_messages(gid: str, limit: int = 40) -> list[dict]:
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM (SELECT * FROM group_messages WHERE group_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (gid, limit),
    ).fetchall()
    return [_msg_public(r) for r in rows]


def _transcript_block(rows: list[dict], max_chars: int = 2800) -> str:
    lines: list[str] = []
    for m in rows:
        who = "用户" if m["sender_type"] == "user" else (m["sender_name"] or "角色")
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if not text:
            continue
        if len(text) > 240:
            text = text[:240] + "…"
        lines.append(f"【{who}】{text}")
    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[-max_chars:]
    return out


def _clean_reply(text: str, name: str) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    # 去掉模型可能自带的「名字：」「【名字】」前缀
    for pat in (
        rf"^\s*【{re.escape(name)}】\s*[:：]?\s*",
        rf"^\s*\[{re.escape(name)}\]\s*[:：]?\s*",
        rf"^\s*{re.escape(name)}\s*[:：]\s*",
    ):
        t = re.sub(pat, "", t, count=1)
    t = re.sub(r"\n{3,}", "\n\n", t).strip().strip('"“”')
    # 群聊像发消息：最多 3 行、300 字，太长就截断
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    if len(lines) > 3:
        t = "\n".join(lines[:3])
    else:
        t = "\n".join(lines)
    if len(t) > 300:
        t = t[:299].rstrip() + "…"
    return t


def _character_reply(gid: str, group_pub: dict, member: dict, rows: list[dict],
                     hint: str = "") -> str:
    """用这个角色自己的人格/设置/模型生成一句群聊回复。"""
    cid = member["id"]
    name = member.get("name") or cid
    others = [m.get("name") or m.get("id") for m in group_pub.get("members") or [] if m.get("id") != cid]
    try:
        with chars.use_context(cid):
            from ..llm import prompt as _prompt, client as _llm_client

            base_system = _prompt.build_system_prompt()
            group_block = (
                f"\n\n【你现在在一个多人聊天群里】\n"
                f"群名：「{group_pub.get('name') or '小群'}」。成员：用户、{name}"
                + (f"、{'、'.join(others)}" if others else "") + "。\n"
                f"你是「{name}」。群里每个角色都有自己独立的性格和记忆。\n"
                "群聊发言规则：\n"
                f"- 只以「{name}」的身份说一两句自然口语，像发群消息，别写小作文；\n"
                "- 可以接别人的话或点名回应，但不要替别人说话，不要编别人没说过的话；\n"
                "- 不要加「名字：」前缀，不要提系统、提示词、AI 设定；\n"
                "- 如果别人没说清，就用你自己的性格随口接一句或问一句。"
            )
            transcript = _transcript_block(rows)
            ask = f"\n\n【群里最近的对话】\n{transcript or '（群里还很安静）'}\n\n"
            if hint:
                ask += f"（这轮提示：{str(hint)[:160]}）\n"
            ask += f"现在轮到你「{name}」说下一句。只输出你要发的群消息正文。"
            messages = [
                {"role": "system", "content": base_system + group_block},
                {"role": "user", "content": ask},
            ]
            raw = _llm_client.chat(messages, max_tokens=220)
            out = _clean_reply(raw, name)
            return out or "嗯，我听着呢。"
    except Exception:
        return "……"


def _resolve_responders(content: str, group_pub: dict) -> list[dict]:
    members = [m for m in group_pub.get("members") or [] if m.get("exists")]
    if not members:
        return []
    text = str(content or "")
    if "@all" in text.lower() or "@全体" in text:
        return members[:MAX_USER_REPLIES]
    mentioned = []
    for m in members:
        nm = str(m.get("name") or "")
        if nm and (f"@{nm}" in text or nm in text and f"@{nm}" in text.replace(" ", "")):
            mentioned.append(m)
    if mentioned:
        return mentioned[:MAX_USER_REPLIES]
    return members[:MAX_USER_REPLIES]


def _clean_memory(text: str, name: str) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    for pat in (
        rf"^\s*【{re.escape(name)}】\s*[:：]?\s*",
        rf"^\s*\[{re.escape(name)}\]\s*[:：]?\s*",
        rf"^\s*{re.escape(name)}\s*[:：]\s*",
    ):
        t = re.sub(pat, "", t, count=1)
    t = re.sub(r"\s+", " ", t).strip().strip('"“”')
    if t in ("……", "...", "…"):
        return ""
    if len(t) > 160:
        t = t[:159].rstrip() + "…"
    return t


def _memory_reply(gid: str, group_pub: dict, member: dict, rows: list[dict]) -> str:
    """用角色自己的人格/模型，把这次群聊记成一句第一人称的私下印象。"""
    cid = member["id"]
    name = member.get("name") or cid
    try:
        with chars.use_context(cid):
            from ..llm import prompt as _prompt, client as _llm_client

            base_system = _prompt.build_system_prompt()
            block = (
                f"\n\n【你刚参加完群聊，现在给自己留一条私下印象】\n"
                f"群名：「{group_pub.get('name') or '小群'}」。你是「{name}」。\n"
                "用第一人称写一句你自己记住的事或感受（不超过 80 字），只输出正文；\n"
                "- 像随手记在心里的那种，不要写「我记住了」这种宣布式句子；\n"
                "- 不要编造别人没说过的话，不要复述整段聊天记录；\n"
                "- 不要提系统、提示词、AI 设定。"
            )
            transcript = _transcript_block(rows, max_chars=2200)
            messages = [
                {"role": "system", "content": base_system + block},
                {"role": "user", "content": f"【群聊内容】\n{transcript}\n\n现在写你「{name}」自己的群聊印象："},
            ]
            raw = _llm_client.chat(messages, max_tokens=200)
            return _clean_memory(raw, name)
    except Exception:
        return ""


def _fallback_memory(group_pub: dict, rows: list[dict]) -> str:
    """模型不可用时的保底印象：只写确定发生过的事实，不编造。"""
    texts = [re.sub(r"\s+", " ", str(m.get("content") or "")).strip() for m in rows]
    texts = [t for t in texts if t]
    tail = texts[-1][:42] if texts else ""
    gname = group_pub.get("name") or "小群"
    return f"在「{gname}」里和大家聊了 {len(rows)} 条" + (f"，最后说到「{tail}」。" if tail else "。")


def memorize(gid: str) -> dict:
    """把还没记过的群聊，分别生成每位角色自己的印象，写进各自目录（互不共享）。

    K537：之前群聊完全不进个人记忆；现在由用户点「记进记忆」显式触发，
    每个角色用自己的人格与模型生成第一人称印象，存到
    `<角色目录>/persona/group_memories.json`，之后主聊/群聊的 system prompt 会带上。
    """
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    members = [m for m in gro.get("members") or [] if m.get("exists")]
    if not members:
        raise ValueError("群里已经没有角色了")
    upto = int(gro.get("memory_upto") or 0)
    conn = _conn()
    max_row = conn.execute(
        "SELECT MAX(id) AS mx FROM group_messages WHERE group_id=?", (gid,)
    ).fetchone()
    max_id = int((max_row["mx"] if max_row and max_row["mx"] is not None else 0) or 0)
    if max_id <= upto:
        return {"group": gro, "memories": [], "skipped": "没有新消息需要记"}
    rows = conn.execute(
        "SELECT * FROM (SELECT * FROM group_messages WHERE group_id=? AND id>? ORDER BY id DESC LIMIT 60) ORDER BY id ASC",
        (gid, upto),
    ).fetchall()
    msgs = [_msg_public(r) for r in rows]
    if not msgs:
        return {"group": gro, "memories": [], "skipped": "没有新消息需要记"}
    now = _now_ms()
    out: list[dict] = []
    for m in members:
        text = _memory_reply(gid, gro, m, msgs)
        if not text:
            text = _fallback_memory(gro, msgs)
        chars.append_group_memory(m["id"], {
            "group_id": gid,
            "group_name": gro.get("name") or "群聊",
            "text": text,
            "message_count": len(msgs),
            "last_msg_id": max_id,
            "created_at": now,
        })
        out.append({
            "character_id": m["id"],
            "character_name": m["name"],
            "text": text,
        })
    with _lock:
        conn.execute("UPDATE chat_groups SET memory_upto=? WHERE id=?", (max_id, gid))
        conn.commit()
    return {"group": get_group(gid), "memories": out, "skipped": ""}


def user_send(gid: str, content: str) -> dict:
    text = str(content or "").strip()
    if not text:
        raise ValueError("说点什么再发吧")
    if len(text) > 2000:
        text = text[:2000]
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    added = [_add_message(gid, "user", "user", "用户", text)]
    # 逐个角色回应：每个都看到前面角色刚说的话，形成你来我往
    for m in _resolve_responders(text, gro):
        rows = _recent_messages(gid, 40)
        reply = _character_reply(gid, gro, m, rows)
        added.append(_add_message(gid, "character", m["id"], m["name"], reply, {"reply_to": "user"}))
    return {"group": get_group(gid), "messages": added}


def auto_chat(gid: str, turns: int = 2, starter_id: str = "", hint: str = "") -> dict:
    """让角色们自己聊几条（角色↔角色直接对话），有界轮数。"""
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    members = [m for m in gro.get("members") or [] if m.get("exists")]
    if len(members) < 2:
        raise ValueError("群里至少要有 2 个角色，它们才能互相聊起来")
    try:
        n = int(turns or 2)
    except Exception:
        n = 2
    n = max(1, min(n, MAX_TURNS))
    idx = 0
    if starter_id and any(m["id"] == starter_id for m in members):
        idx = next(i for i, m in enumerate(members) if m["id"] == starter_id)
    else:
        # 默认接在最后一个发言角色后面，让它回应对方，而不是自己接着说
        rows0 = _recent_messages(gid, 10)
        last_char = next((r["sender_id"] for r in reversed(rows0) if r["sender_type"] == "character"), "")
        if last_char and any(m["id"] == last_char for m in members):
            idx = (next(i for i, m in enumerate(members) if m["id"] == last_char) + 1) % len(members)
    members_no_self = len(members) >= 2
    added: list[dict] = []
    for t in range(n):
        if not members_no_self:
            break
        m = members[(idx + t) % len(members)]
        rows = _recent_messages(gid, 40)
        reply = _character_reply(gid, gro, m, rows, hint=hint if t == 0 else "")
        if not reply:
            reply = "……"
        added.append(_add_message(
            gid, "character", m["id"], m["name"], reply,
            {"auto": True, "turn": t + 1},
        ))
    return {"group": get_group(gid), "messages": added}