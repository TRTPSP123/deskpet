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
from ..memory import privacy

_local = threading.local()
_lock = threading.RLock()
# K604：两次「记进记忆」同时点会并发生成/重复追加；串行化后第二次读到新水位直接跳过
_memorize_lock = threading.Lock()
_SCHEMA_READY: set[str] = set()
MAX_MEMBERS = 8
MAX_USER_REPLIES = 4
MAX_TURNS = 6
_PLACEHOLDER_REPLIES = {"……", "…", "...", "嗯，我听着呢。", "嗯，我听着呢"}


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
            # K644：老群 members 里可能有重复 id（如 ["a","a","b"]），以前只在场舞台接口去重，
            # 群成员列表、自动聊人数、前端舞台仍会重复；这里统一去重并保持原顺序。
            out: list[str] = []
            for x in arr:
                s = str(x or "").strip()
                if s and s not in out:
                    out.append(s)
            return out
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
                        "display_avatar_url": it.get("display_avatar_url") or it.get("avatar_url") or "",
                        "aliases": list(it.get("aliases") or []),
                        "llm_effective": it.get("llm_effective") or "",
                        "exists": True})
        else:
            out.append({"id": mid, "name": "已删除的角色", "avatar_url": "",
                        "llm_effective": "", "exists": False})
    return out


def _msg_public(row) -> dict:
    try:
        meta = json.loads(row["meta"] or "{}")
        if not isinstance(meta, dict):
            meta = {"_legacy": meta}
    except Exception:
        meta = {}
    # K563 多线对话：把关系信息提升到顶层，同时兼容旧消息 meta={"reply_to":"user"}
    legacy = meta.get("reply_to") == "user"
    raw_rt = meta.get("reply_to")
    reply_to = int(raw_rt) if isinstance(raw_rt, int) and not isinstance(raw_rt, bool) and raw_rt > 0 else 0
    targets = [str(x) for x in (meta.get("targets") or []) if x] if isinstance(meta.get("targets"), list) else []
    target_names = [str(x) for x in (meta.get("target_names") or []) if x] if isinstance(meta.get("target_names"), list) else []
    if legacy:
        targets, target_names = ["user"], ["用户"]
    try:
        thread_root = int(meta.get("thread_root") or 0)
    except Exception:
        thread_root = 0
    out = {
        "id": int(row["id"]),
        "group_id": row["group_id"],
        "sender_type": row["sender_type"],
        "sender_id": row["sender_id"] or "",
        "sender_name": row["sender_name"] or ("用户" if row["sender_type"] == "user" else ""),
        "content": row["content"] or "",
        "created_at": int(row["created_at"] or 0),
        "meta": meta,
        "reply_to": reply_to,
        "reply_to_name": str(meta.get("reply_to_name") or ("用户" if legacy else "")),
        "targets": targets,
        "target_names": target_names,
        "thread_root": thread_root,
        "intent": str(meta.get("intent") or ""),
        "route": str(meta.get("route") or ("legacy_user_reply" if legacy else "")),
    }
    if legacy:
        out["legacy_reply_to"] = "user"
    return out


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
    lim = 200 if limit is None else int(limit)
    lim = max(1, min(lim, 500))
    mrows = conn.execute(
        "SELECT * FROM (SELECT * FROM group_messages WHERE group_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (gid, lim),
    ).fetchall()
    out = _group_public(row)
    out["messages"] = [_msg_public(r) for r in mrows]
    return out


def sync_action(gid: str, action: str, member_ids: list[str] | None = None) -> dict:
    """K640：窗口内同屏 2–3 个角色同步做同一个动作（一起跳 / 打招呼）。

    不跨到桌面、不改聊天记录；只返回同一时刻的事件，让群聊页舞台同步播放。
    """
    labels = {"jump": "一起蹦一下", "wave": "一起打个招呼"}
    act = str(action or "").strip().lower()
    if act not in labels:
        raise ValueError("动作只能是 jump 或 wave")
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    members = [m for m in (gro.get("members") or []) if m.get("exists")]
    if member_ids:
        # K645：逐项 trim；传了成员列表但规范化后为空，不能悄悄退化成全群一起动
        want = [str(x).strip() for x in member_ids if str(x).strip()]
        if not want:
            raise ValueError("选中的角色已经不在这个群里了")
        picked = [m for m in members if m["id"] in want]
        # K643：指定了角色但一个都不在场时，不能悄悄退化成「全群一起动」；
        # 直接告诉前端这个角色已经不在群里了（比如菜单打开后被删/移除）。
        if not picked:
            raise ValueError("选中的角色已经不在这个群里了")
        members = picked
    # K641：同一成员只出场一次（老群 members JSON 可能含重复 id），最多 3 个
    _seen_ids: set[str] = set()
    _deduped = []
    for _m in members:
        _mid = str(_m.get("id") or "")
        if _mid and _mid not in _seen_ids:
            _seen_ids.add(_mid)
            _deduped.append(_m)
    members = _deduped[:3]   # 同屏最多 3 个，避免小窗口挤成一团
    if not members:
        raise ValueError("群里还没有能出场的角色")
    now = _now_ms()
    return {
        "group_id": gid, "group_name": gro.get("name") or "群聊",
        "action": act, "label": labels[act], "at": now, "duration_ms": 900,
        "sync": True, "members": members,
        "note": "只在群聊窗口的小舞台里同步播放，不跳出应用窗口。",
    }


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
    nm = str(name or "").strip()
    if len(nm) > 30:
        raise ValueError("群名最多 30 个字")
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
        upd = conn.execute(
            "UPDATE chat_groups SET updated_at=?, last_message=?, last_sender=?, last_at=? WHERE id=?",
            (now, (content or "")[:160], sender_name or "", now, gid),
        )
        if upd.rowcount == 0:
            # K646：群已删/不存在时不落孤儿消息
            conn.rollback()
            raise ValueError("这个群不存在了")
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


_QUESTION_RE = re.compile(
    r"[?？]|(?:什么|啥|怎么|咋|如何|为什么|为啥|哪个|哪里|哪儿|谁|几|多少|吗|要不要|是不是|能不能|可不可以|行不行|好不好)"
)


def _looks_like_question(text: str) -> bool:
    """判断像不像提问；不用单字「呢」，避免把「我听着呢」误判成问句。"""
    return bool(_QUESTION_RE.search(str(text or "")))


def _sender_token(m: dict) -> str:
    if m.get("sender_type") == "user":
        return "user"
    return str(m.get("sender_id") or m.get("sender_name") or "")


def _sender_label(m: dict) -> str:
    if m.get("sender_type") == "user":
        return "用户"
    return str(m.get("sender_name") or m.get("sender_id") or "角色")


def _member_token_map(group_pub: dict) -> dict[str, dict]:
    return {str(m.get("id")): m for m in (group_pub.get("members") or []) if m.get("exists")}


def _target_label(token: str, group_pub: dict) -> str:
    if token == "user":
        return "用户"
    if token == "all":
        return "全体"
    m = _member_token_map(group_pub).get(token)
    return str(m.get("name") or token) if m else str(token)


def _mention_boundary_ok(token: str, rest: str) -> bool:
    """英文/数字/下划线结尾的名字后面不能紧跟同类字符：@all 不命中 @allison，@Tom 不命中 @Tommy。"""
    nxt = rest[len(token):len(token) + 1]
    return not (re.search(r"[A-Za-z0-9_]$", token) and nxt and re.search(r"[A-Za-z0-9_]", nxt))


def _explicit_mentions(text: str, group_pub: dict) -> tuple[list[str], list[str]]:
    """解析显式 @：@全体/@all 或 @角色名/@别名。返回 (token 列表, 显示名列表)。

    按最长可用项匹配并消费掉已匹配部分：同时有「阿」和「阿橘」时，@阿橘 只叫阿橘；
    @allison 不会命中 @all；支持 @阿橘 与 @ 阿橘 这种中间带空格的写法。
    """
    members = [m for m in group_pub.get("members") or [] if m.get("exists")]
    t = str(text or "").replace("＠", "@")
    if "@" not in t:
        return [], []
    norm = re.sub(r"\s+", "", t)
    pairs: list[tuple[str, dict | None]] = []
    for m in members:
        for nm in [m.get("name")] + list(m.get("aliases") or []):
            s = re.sub(r"\s+", "", str(nm or "").strip()).lstrip("@").casefold()
            if s:
                pairs.append((s, m))
    pairs.sort(key=lambda x: -len(x[0]))
    candidates: list[tuple[str, dict | None]] = [("全体", None), ("all", None)] + pairs
    candidates.sort(key=lambda x: -len(x[0]))  # 稳定排序：同长度时 @全体/@all 优先于角色名/别名（延续旧行为）
    ids: list[str] = []
    names: list[str] = []
    pos = 0
    while True:
        j = norm.find("@", pos)
        if j < 0:
            break
        rest = norm[j + 1:]
        rest_cf = rest.casefold()
        matched = None
        for tok, m in candidates:
            if rest_cf.startswith(tok) and _mention_boundary_ok(tok, rest_cf):
                matched = (tok, m)
                break
        if matched is None:
            pos = j + 1
            continue
        tok, m = matched
        if m is None:
            return ["all"], ["全体"]
        mid = str(m.get("id"))
        if mid not in ids:
            ids.append(mid)
            names.append(str(m.get("name") or mid))
        pos = j + 1 + len(tok)
    return ids, names


def _is_question_msg(m: dict) -> bool:
    return bool(m.get("intent") == "question" or _looks_like_question(m.get("content") or ""))


def _question_addressed_to(m: dict, me: str, group_pub: dict) -> bool:
    if _sender_token(m) == me:
        return False
    targets = list(m.get("targets") or [])
    if not targets:
        return True
    if "all" in targets or me in targets:
        return True
    # 旧消息没有 targets：用户公开提问算问大家
    if m.get("sender_type") == "user" and not m.get("route"):
        return True
    return False


def _is_placeholder_reply(m: dict) -> bool:
    """模型失败/空回复时的占位句，不算真的接了话。"""
    if m.get("sender_type") != "character":
        return False
    return str(m.get("content") or "").strip() in _PLACEHOLDER_REPLIES


def _answered_by(rows: list[dict], q: dict, me: str) -> dict | None:
    q_tok = _sender_token(q)
    for m in rows:
        if m.get("id", 0) <= q.get("id", 0):
            continue
        if m.get("sender_type") != "character" or m.get("sender_id") != me:
            continue
        if _is_placeholder_reply(m):
            continue
        if int(m.get("reply_to") or 0) == int(q.get("id") or 0):
            return m
        # 兼容旧消息（meta.reply_to="user"）或缺 reply_to 的数据
        mt = list(m.get("targets") or [])
        if not int(m.get("reply_to") or 0) and (q_tok in mt or "all" in mt):
            return m
    return None


def _pending_questions(rows: list[dict], member: dict, group_pub: dict) -> list[dict]:
    me = str(member["id"])
    out = []
    for q in rows:
        if not _is_question_msg(q):
            continue
        if not _question_addressed_to(q, me, group_pub):
            continue
        if _answered_by(rows, q, me):
            continue
        out.append(q)
    return out


def _my_questions(rows: list[dict], member: dict) -> list[dict]:
    me = str(member["id"])
    out = []
    for q in rows:
        if q.get("sender_type") != "character" or q.get("sender_id") != me:
            continue
        if not _is_question_msg(q):
            continue
        rep = None
        for m in rows:
            if m.get("id", 0) <= q.get("id", 0):
                continue
            if _sender_token(m) == me or _is_placeholder_reply(m):
                continue
            if int(m.get("reply_to") or 0) == int(q.get("id") or 0):
                rep = m
                break
            if str(q.get("id")) == str(m.get("thread_root") or "") and _sender_token(m) in (q.get("targets") or []):
                rep = m
                break
        out.append({"question": q, "reply": rep})
    return out


def _recent_other_lines(rows: list[dict], me: str, group_pub: dict, limit: int = 4) -> list[str]:
    out: list[str] = []
    for m in reversed(rows[-12:]):
        if _sender_token(m) == me:
            continue
        targets = [t for t in (m.get("targets") or []) if t != me]
        if not targets and not _is_question_msg(m):
            continue
        names = [(_target_label(t, group_pub)) for t in targets]
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if len(text) > 42:
            text = text[:42] + "…"
        tgt = ("→" + "、".join(names)) if names else ""
        out.append(f"#{m['id']} {_sender_label(m)}{tgt}：{text}")
        if len(out) >= limit:
            break
    return list(reversed(out))


def _addressing_block(group_pub: dict, member: dict, rows: list[dict], plan: dict | None = None) -> str:
    """给发言角色的「多线关系」提示：在回谁、问过啥、谁接了、还欠谁一句。"""
    me = str(member["id"])
    plan = plan or {}
    cur_rt = int(plan.get("reply_to") or 0)
    pending = [q for q in _pending_questions(rows, member, group_pub) if int(q.get("id") or 0) != cur_rt]
    my_qs = _my_questions(rows, member)
    lines = ["\n\n【群聊里的多线关系（先看这里）】"]
    cur = str(plan.get("current_desc") or "").strip()
    if cur:
        lines.append("- 你这轮正在回应：" + cur)
    if pending:
        lines.append("- 别人问过你、还等你回的（挑最该回的回，不用每条都答）：")
        for q in pending[-3:]:
            text = re.sub(r"\s+", " ", str(q.get("content") or "")).strip()
            if len(text) > 60:
                text = text[:60] + "…"
            lines.append(f"  · #{q['id']} {_sender_label(q)}问：{text}")
    if my_qs:
        asked = my_qs[-3:]
        lines.append("- 你之前问过的问题（谁接了、还能不能接着追问）：")
        for item in asked:
            q, rep = item["question"], item["reply"]
            qt = re.sub(r"\s+", " ", str(q.get("content") or "")).strip()
            if len(qt) > 48:
                qt = qt[:48] + "…"
            if rep:
                rt = re.sub(r"\s+", " ", str(rep.get("content") or "")).strip()
                if len(rt) > 42:
                    rt = rt[:42] + "…"
                lines.append(f"  · #{q['id']} 你问：{qt} → {_sender_label(rep)}在 #{rep['id']} 接了：{rt}")
            else:
                lines.append(f"  · #{q['id']} 你问：{qt} → 还没人接（这次可以先不追，也可以换个法子提一句）")
    others = _recent_other_lines(rows, me, group_pub)
    if others:
        lines.append("- 最近别人的对话线（只是背景，不用抢答）：")
        for ln in others:
            lines.append("  · " + ln)
    lines.append(
        "- 规则：群里可能同时有几条线。只回应你这轮正在回应的对象，别替别人回答；"
        "想转去回另一个人，开头写 @名字；别把上面这些提示原样念出来。"
    )
    return "\n".join(lines)


def _transcript_block(rows: list[dict], max_chars: int = 2800) -> str:
    lines: list[str] = []
    for m in rows:
        who = _sender_label(m)
        text = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if not text:
            continue
        if len(text) > 240:
            text = text[:240] + "…"
        rel: list[str] = []
        tnames = list(m.get("target_names") or [])
        toks = list(m.get("targets") or [])
        if not tnames and toks:
            tnames = [{"user": "用户", "all": "全体"}.get(t, t) for t in toks]
        if tnames:
            rel.append("→" + "、".join(tnames[:3]))
        if int(m.get("reply_to") or 0) > 0:
            rt = f"↩#{m['reply_to']}"
            if m.get("reply_to_name"):
                rt += f" {m['reply_to_name']}"
            rel.append(rt)
        if _is_question_msg(m):
            rel.append("问")
        head = f"#{m['id']} 【{who}】" + ((" " + " ".join(rel)) if rel else "")
        lines.append(f"{head} {text}")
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


def _snippet(text: str, n: int = 48) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return (t[:n] + "…") if len(t) > n else t


def _user_reply_plan(user_msg: dict, route: str = "reply_user") -> dict:
    is_q = _is_question_msg(user_msg)
    desc = f"用户刚在 #{user_msg['id']} {'问' if is_q else '说'}：『{_snippet(user_msg.get('content'), 60)}』。直接回用户这轮的话。"
    return {
        "reply_to": int(user_msg["id"]),
        "reply_to_name": "用户",
        "targets": ["user"],
        "target_names": ["用户"],
        "thread_root": int(user_msg.get("thread_root") or 0) or int(user_msg["id"]),
        "intent": "answer" if is_q else "statement",
        "route": route,
        "current_desc": desc,
    }


def _targeted_to_other_member(m: dict, me: str) -> bool:
    """这条话是点名给群里别的角色的（不是给我 / 不是公开 / 不是回用户）。"""
    if m.get("sender_type") == "user" and not (m.get("targets") or []):
        return False
    targets = [str(t) for t in (m.get("targets") or []) if str(t)]
    if not targets:
        return False
    if "all" in targets or "user" in targets or me in targets:
        return False
    return True


def _plan_reply(group_pub: dict, member: dict, rows: list[dict]) -> dict:
    """角色自己接话时决定这轮回哪条、走哪条线。"""
    me = str(member.get("id") or "")
    pending = _pending_questions(rows, member, group_pub)
    if pending:
        q = pending[-1]
        tok = _sender_token(q)
        nm = _sender_label(q)
        return {
            "reply_to": int(q["id"]),
            "reply_to_name": nm,
            "targets": [tok],
            "target_names": [nm],
            "thread_root": int(q.get("thread_root") or 0) or int(q["id"]),
            "intent": "answer",
            "route": "answer_pending_question",
            "current_desc": (
                f"{nm}在 #{q['id']} 问你：『{_snippet(q.get('content'), 60)}』。"
                "这是点名/问到你头上的问题，先直接回它；如果同时有人插了别的话，也可以先应一句再回。"
            ),
        }
    # K604：点名问别的角色的话别抢答，占位回复别接，顺着真正能接的那条线来
    target = next((m for m in reversed(rows)
                   if _sender_token(m) != me
                   and not _is_placeholder_reply(m)
                   and not _targeted_to_other_member(m, me)), None)
    if target is not None:
        tok = _sender_token(target)
        nm = _sender_label(target)
        is_q = _is_question_msg(target)
        is_user = target.get("sender_type") == "user"
        if is_user:
            route = "reply_user_question" if is_q else "reply_user"
        elif is_q:
            route = "continue_thread_answer"
        else:
            route = "continue_thread"
        desc = f"{nm}在 #{target['id']} {'问你' if is_q else '说'}：『{_snippet(target.get('content'), 60)}』。"
        return {
            "reply_to": int(target["id"]),
            "reply_to_name": nm,
            "targets": [tok],
            "target_names": [nm],
            "thread_root": int(target.get("thread_root") or 0) or int(target["id"]),
            "intent": "answer" if is_q else "statement",
            "route": route,
            "current_desc": desc + ("直接回这个问题。" if is_q else "顺着这条线接一句，别抢别人的话。"),
        }
    return {
        "reply_to": 0, "reply_to_name": "", "targets": ["all"], "target_names": ["全体"],
        "thread_root": 0, "intent": "statement", "route": "start_topic",
        "current_desc": ("群里最近没有点名到你、适合你插话的线，你自己起个新话头或随口说一句。"
                         if rows else "群里还没人说话，你起个头或随口打个招呼。"),
    }


def _final_meta(plan: dict, *, auto: bool = False, turn: int = 0) -> dict:
    meta = {
        "reply_to": int(plan.get("reply_to") or 0),
        "reply_to_name": str(plan.get("reply_to_name") or ""),
        "targets": list(plan.get("targets") or []),
        "target_names": list(plan.get("target_names") or []),
        "thread_root": int(plan.get("thread_root") or 0),
        "intent": str(plan.get("intent") or "statement"),
        "route": str(plan.get("route") or ""),
    }
    if auto:
        meta["auto"] = True
        meta["turn"] = int(turn or 1)
    return meta


def _character_reply(gid: str, group_pub: dict, member: dict, rows: list[dict],
                     hint: str = "", plan: dict | None = None) -> str:
    """用这个角色自己的人格/设置/模型生成一句群聊回复。"""
    cid = member["id"]
    name = member.get("name") or cid
    others = [m.get("name") or m.get("id") for m in group_pub.get("members") or [] if m.get("id") != cid]
    use_plan = plan if plan is not None else _plan_reply(group_pub, member, rows)
    try:
        with chars.use_context(cid):
            from ..llm import prompt as _prompt, client as _llm_client
            from . import writing_style as _ws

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
                + _ws.block()
                + _addressing_block(group_pub, member, rows, use_plan)
            )
            transcript = _transcript_block(rows)
            ask = f"\n\n【群里最近的对话】\n{transcript or '（群里还很安静）'}\n\n"
            if use_plan.get("current_desc"):
                ask += f"【你这轮要回谁】{use_plan['current_desc']}\n"
            if hint:
                ask += f"（这轮提示：{str(hint)[:160]}）\n"
            ask += (
                f"现在轮到你「{name}」说下一句。只回应你正在回应的对象，"
                "只输出你要发的群消息正文，不要写 @ 前缀之外的说明。"
            )
            messages = [
                {"role": "system", "content": base_system + group_block},
                {"role": "user", "content": ask},
            ]
            raw = _llm_client.chat(messages, max_tokens=220)
            out = _clean_reply(raw, name)
            return out or "嗯，我听着呢。"
    except Exception:
        return "……"


def _resolve_responders(content: str, group_pub: dict, parent: dict | None = None) -> list[dict]:
    members = [m for m in group_pub.get("members") or [] if m.get("exists")]
    if not members:
        return []
    ids, _names = _explicit_mentions(str(content or ""), group_pub)
    # 用户引用/回复某条角色消息且没另外 @ 别人：只让那个角色接话
    if parent is not None and parent.get("sender_type") == "character" and not ids:
        target = parent.get("sender_id")
        hit = [m for m in members if m.get("id") == target]
        if hit:
            return hit
    if "all" in ids:
        return members  # K604：@全体 就是全群（最多 8 个），不再被广播上限 4 截断
    if ids:
        # 点名多个时按 @ 出现的顺序回，也不再截到 4 个
        rank = {mid: i for i, mid in enumerate(ids)}
        hit = [m for m in members if m.get("id") in rank]
        hit.sort(key=lambda m: rank.get(str(m.get("id")), 999))
        return hit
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
            from . import writing_style as _ws

            base_system = _prompt.build_system_prompt()
            block = (
                f"\n\n【你刚参加完群聊，现在给自己留一条私下印象】\n"
                f"群名：「{group_pub.get('name') or '小群'}」。你是「{name}」。\n"
                "用第一人称写一句你自己记住的事或感受（不超过 80 字），只输出正文；\n"
                "- 像随手记在心里的那种，不要写「我记住了」这种宣布式句子；\n"
                "- 不要编造别人没说过的话，不要复述整段聊天记录；\n"
                "- 不要提系统、提示词、AI 设定。"
                + _ws.block()
            )
            transcript = _transcript_block(rows, max_chars=2200)
            messages = [
                {"role": "system", "content": base_system + block},
                {"role": "user", "content": f"【群聊内容】\n{transcript}\n\n现在写你「{name}」自己的群聊印象："},
            ]
            raw = _llm_client.chat(messages, max_tokens=200)
            return _clean_memory(privacy.redact(raw), name)
    except Exception:
        return ""


def _fallback_memory(group_pub: dict, rows: list[dict]) -> str:
    """模型不可用时的保底印象：只写确定发生过的事实，不编造。"""
    texts = [privacy.redact(re.sub(r"\s+", " ", str(m.get("content") or "")).strip()) for m in rows]
    texts = [t for t in texts if t]
    tail = texts[-1][:42] if texts else ""
    gname = group_pub.get("name") or "小群"
    return f"在「{gname}」里和大家聊了 {len(rows)} 条" + (f"，最后说到「{tail}」。" if tail else "。")


def memorize(gid: str) -> dict:
    """把还没记过的群聊，分别生成每位角色自己的印象（互不共享）。"""
    with _memorize_lock:
        return _memorize_locked(gid)


def _memorize_locked(gid: str) -> dict:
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
    # K628：从水位之后按时间正序取最早的一批（≤60 条），处理到哪水位推到哪。
    # 旧实现取「最新 60 条」并把水位直接推到 MAX(id)，新消息超过 60 条时更早的会被永久跳过。
    rows = conn.execute(
        "SELECT * FROM group_messages WHERE group_id=? AND id>? ORDER BY id ASC LIMIT 60",
        (gid, upto),
    ).fetchall()
    msgs = [_msg_public(r) for r in rows]
    if not msgs:
        return {"group": gro, "memories": [], "skipped": "没有新消息需要记", "remaining": 0}
    batch_end = int(msgs[-1]["id"])
    now = _now_ms()
    # K646：先把所有角色的印象生成完，落盘前在锁内确认群还活着，避免删群后仍写角色记忆
    drafts: list[tuple[dict, str]] = []
    for m in members:
        text = _memory_reply(gid, gro, m, msgs)
        if not text:
            text = _fallback_memory(gro, msgs)
        # K647：群聊印象也是长期记忆，落盘前统一脱敏并限长
        text = privacy.redact_clip(text, 160)
        drafts.append((m, text))
    out: list[dict] = []
    with _lock:
        alive = conn.execute("SELECT 1 FROM chat_groups WHERE id=?", (gid,)).fetchone()
        if not alive:
            raise ValueError("这个群不存在了")
        for m, text in drafts:
            chars.append_group_memory(m["id"], {
                "group_id": gid,
                "group_name": gro.get("name") or "群聊",
                "text": text,
                "message_count": len(msgs),
                "last_msg_id": batch_end,
                "created_at": now,
            })
            out.append({
                "character_id": m["id"],
                "character_name": m["name"],
                "text": text,
            })
        # 剩余数在落水位前再数一次：等模型期间新来的消息也要算进「还没记」
        remaining = int(conn.execute(
            "SELECT COUNT(*) FROM group_messages WHERE group_id=? AND id>?",
            (gid, batch_end),
        ).fetchone()[0] or 0)
        conn.execute("UPDATE chat_groups SET memory_upto=? WHERE id=?", (batch_end, gid))
        conn.commit()
    skipped = (f"已先记下较早的 {len(msgs)} 条，还有 {remaining} 条没记，再点一次继续" if remaining else "")
    return {"group": get_group(gid), "memories": out, "skipped": skipped,
            "remaining": remaining, "batch_count": len(msgs)}


def user_send(gid: str, content: str, reply_to: int = 0) -> dict:
    text = str(content or "").strip()
    if not text:
        raise ValueError("说点什么再发吧")
    if len(text) > 2000:
        raise ValueError("消息太长了，最多 2000 字")
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    parent: dict | None = None
    try:
        rt_id = int(reply_to or 0)
    except Exception:
        rt_id = 0
    if rt_id > 0:
        row = _conn().execute(
            "SELECT * FROM group_messages WHERE id=? AND group_id=?", (rt_id, gid)
        ).fetchone()
        if row is None:
            raise ValueError("要回复的那条消息不存在了")
        parent = _msg_public(row)
    m_ids, m_names = _explicit_mentions(text, gro)
    is_q = _looks_like_question(text)
    if parent is not None:
        p_tok, p_nm = _sender_token(parent), _sender_label(parent)
        if m_ids:
            targets, tnames = m_ids, m_names
        elif p_tok == "user":
            # K604：引用用户自己的消息且没另 @ 别人 = 公开接在这条下面，不是只给「用户」回
            targets, tnames = [], []
        else:
            targets, tnames = [p_tok], [p_nm]
        root = int(parent.get("thread_root") or 0) or int(parent["id"])
        user_meta = {
            "reply_to": int(parent["id"]), "reply_to_name": p_nm,
            "targets": targets, "target_names": tnames, "thread_root": root,
            "intent": "question" if is_q else "statement", "route": "user_quote",
        }
    else:
        user_meta = {
            "reply_to": 0, "reply_to_name": "", "targets": m_ids, "target_names": m_names,
            "thread_root": 0, "intent": "question" if is_q else "statement",
            "route": ("user_all" if "all" in m_ids else
                      ("user_mention" if m_ids else ("user_question" if is_q else "user_broadcast"))),
        }
    user_msg = _add_message(gid, "user", "user", "用户", text, user_meta)
    added = [user_msg]
    if parent is not None:
        reply_route = "reply_user_quote"
    elif "all" in m_ids:
        reply_route = "reply_user_all"
    elif m_ids:
        reply_route = "reply_user_mention"
    elif is_q:
        reply_route = "reply_user_question"
    else:
        reply_route = "reply_user"
    # 逐个角色回应：每个都看到前面角色刚说的话，形成你来我往
    for m in _resolve_responders(text, gro, parent=parent):
        rows = _recent_messages(gid, 40)
        plan = _user_reply_plan(user_msg, route=reply_route)
        reply = _character_reply(gid, gro, m, rows, plan=plan)
        added.append(_add_message(
            gid, "character", m["id"], m["name"], reply, _final_meta(plan)
        ))
    return {"group": get_group(gid), "messages": added}


def auto_chat(gid: str, turns: int = 2, starter_id: str = "", hint: str = "") -> dict:
    """让角色们自己聊几条（角色↔角色直接对话），有界轮数。"""
    gro = get_group(gid)
    if gro is None:
        raise ValueError("这个群不存在了")
    members = [m for m in gro.get("members") or [] if m.get("exists")]
    if len(members) < 2:
        raise ValueError("群里至少要有 2 个角色，它们才能互相聊起来")
    raw_turns = 2 if turns is None else turns
    try:
        n = int(raw_turns)
    except Exception:
        n = 2
    n = max(1, min(n, MAX_TURNS))
    starter_id = str(starter_id or "").strip()
    idx = 0
    if starter_id and any(m["id"] == starter_id for m in members):
        idx = next(i for i, m in enumerate(members) if m["id"] == starter_id)
    else:
        # 默认接在最后一个发言角色后面，让它回应对方，而不是自己接着说
        rows0 = _recent_messages(gid, 10)
        last_char = next((r["sender_id"] for r in reversed(rows0) if r["sender_type"] == "character"), "")
        if last_char and any(m["id"] == last_char for m in members):
            idx = (next(i for i, m in enumerate(members) if m["id"] == last_char) + 1) % len(members)
    added: list[dict] = []
    for t in range(n):
        m = members[(idx + t) % len(members)]
        rows = _recent_messages(gid, 40)
        plan = _plan_reply(gro, m, rows)
        reply = _character_reply(gid, gro, m, rows, hint=hint if t == 0 else "", plan=plan)
        if not reply:
            reply = "……"
        added.append(_add_message(
            gid, "character", m["id"], m["name"], reply,
            _final_meta(plan, auto=True, turn=t + 1),
        ))
    return {"group": get_group(gid), "messages": added}