# -*- coding: utf-8 -*-
"""一键搬家：把别处那个桌宠的"底本"数据库整个接进来（2026-11-22）。

对方（DeepSeek 上的那个桌宠）跟我们**同一个架构**：所有对话都在一份底本库里，
只是它先跑了一段时间。所以搬家不是"导格式"，是**把底本接过来**：

1. 找到它默认放数据的位置（用户自己多半不知道在哪，先替它找）；
2. 把它底本里的对话按原时间写进我们的 `messages`（一个会话，`source='import'`）；
3. 之后交给我们自己的流水线：切事件、建画像、跑日记——**画像不用导，是我们从底本里长出来的**。

找不到就退回"让用户挑文件夹"：他平台里能看出文件在哪，选中即可。
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Dict, List

# 先替用户找这几个地方（DeepSeek 桌宠典型落点；找不到再让他自己指）
_CANDIDATE_DIRS = [
    r"%APPDATA%\DeepSeek",
    r"%LOCALAPPDATA%\DeepSeek",
    r"%USERPROFILE%\.deepseek",
    r"%USERPROFILE%\DeepSeek",
    r"%APPDATA%\deskpet-migration",
]

# 底本里可能叫这些名字
_DB_NAMES = ("deskpet.db", "messages.db", "chat.db", "conversation.db", "data.db", "history.db")

# 对方底本里"对话表"可能叫这些
_MSG_TABLES = ("messages", "message", "chat_messages", "conversations", "dialogues")

MAX_DB_MB = 512


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


def _probe_db(path: Path) -> Dict:
    """看这个 db 里有没有像"对话"的表；有就报能搬多少条。"""
    out = {"path": str(path), "mb": round(path.stat().st_size / 1048576, 1), "tables": [], "messages": 0}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        cur = con.cursor()
        tables = [r[0] for r in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        out["tables"] = tables
        for t in tables:
            if t.lower() not in _MSG_TABLES:
                continue
            cols = [r[1].lower() for r in cur.execute(f"PRAGMA table_info({t})").fetchall()]
            if any(c in cols for c in ("content", "text", "body")):
                try:
                    out["messages"] = int(cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                except Exception:  # noqa: BLE001
                    out["messages"] = 0
                out["table"] = t
                out["cols"] = cols
                break
        con.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out



_SOUL_DIRS = (
    # 注意：%APPDATA%\dafeiyu-pet 是用户自己以前的项目，不是 DeepSeek 的"大肥鱼"，
    # 不能当成搬家来源（2026-11-22 被用户当面纠正）。
    "%APPDATA%\\大肥鱼桌宠\\soul-data",
    "%USERPROFILE%\\.dsh\\dsh-pet",
    "%USERPROFILE%\\.dsh\\bili-duty\\long-term-memory",
)
_SOUL_GLOBS = ("soul_*.json", "memory.json", "dafeiyu.json")


def _probe_soul(path) -> dict:
    """读"灵魂档"：里面是它自己的记忆（不是原样对话）。只报数量，不读正文。"""
    import json as _json

    try:
        d = _json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(d, dict):
        return {}
    mem = d.get("memory") or {}
    items = mem.get("memories") if isinstance(mem, dict) else None
    n = len(items) if isinstance(items, list) else 0
    return {
        "path": str(path),
        "kind": "soul",
        "name": str(d.get("name") or ""),
        "id": str(d.get("id") or ""),
        "memories": n,
        "keys": [k for k in ("personality", "values", "background", "region", "relations") if k in d],
    }


_DSH_HOME_ENV = "DSH_HOME"


def dsh_home() -> Path:
    """DSH 根：显式环境变量优先，否则 ~/.dsh（与校准说明一致）。"""
    v = os.environ.get(_DSH_HOME_ENV, "").strip()
    if v:
        return Path(v)
    return Path(os.path.expanduser("~")) / ".dsh"


def pet_memory_path(dsh=None) -> Path:
    return Path(dsh or dsh_home()) / "dsh-pet" / "memory.json"


def session_dirs(dsh=None) -> list:
    root = Path(dsh or dsh_home())
    return [
        root / "sessions",
        root / "storages" / "session_projcache" / "sessions",
    ]


# 只做旁证、不进对话底本（校准说明第 3 节）
_SIDECAR = (
    ("dsh-pet", "main-config.jsonc"),
    ("dsh-pet", "main-config.json"),
    ("dsh-pet", "main-animation"),
    ("fish-memory", ""),
    ("bili-duty", ""),
    ("douyin-all", "soul"),
)


def _probe_pet_memory(path: Path) -> Dict:
    """大肥鱼的 memory.json：user/assistant 正文流水。只报条数，不读正文。"""
    try:
        msgs = load_pet_memory(path)
    except Exception:  # noqa: BLE001
        return {}
    if not msgs:
        return {}
    return {
        "path": str(path),
        "kind": "pet-memory",
        "messages": len(msgs),
        "first_time": msgs[0].get("time") or 0,
        "last_time": msgs[-1].get("time") or 0,
    }


def load_pet_memory(path) -> list:
    """认几种长得像"对话流水"的写法；认不出就抛 ValueError（由上层报"结构不认识"）。"""
    import json as _json

    raw = Path(path).read_text(encoding="utf-8-sig")
    try:
        d = _json.loads(raw)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"不是合法 JSON：{e}")

    rows = None
    if isinstance(d, list):
        rows = d
    elif isinstance(d, dict):
        for k in ("messages", "history", "turns", "dialogue", "chat", "records", "data"):
            if isinstance(d.get(k), list):
                rows = d[k]
                break
    if rows is None:
        raise ValueError("没找到对话数组（messages/history/turns/…）")

    out = []
    for r in rows:
        if isinstance(r, str):
            out.append({"role": "user", "content": r, "time": 0})
            continue
        if not isinstance(r, dict):
            continue
        role = str(r.get("role") or r.get("sender") or r.get("from") or "").lower()
        text = r.get("content") or r.get("text") or r.get("message") or ""
        if not isinstance(text, str):
            # 有的版本 content 是 [{type:text,text:...}]
            if isinstance(text, list):
                text = "".join(str(x.get("text") or "") for x in text if isinstance(x, dict))
            else:
                text = str(text or "")
        text = text.strip()
        if not text:
            # 也有 user/assistant 成对写成一条的
            u, a = r.get("user"), r.get("assistant")
            if isinstance(u, str) and u.strip():
                out.append({"role": "user", "content": u.strip(), "time": 0})
            if isinstance(a, str) and a.strip():
                out.append({"role": "assistant", "content": a.strip(), "time": 0})
            continue
        if role not in ("user", "assistant", "human", "ai", "bot", "system"):
            role = "assistant" if r.get("assistant") else "user"
        if role == "human":
            role = "user"
        if role in ("ai", "bot"):
            role = "assistant"
        if role == "system":
            continue
        t = r.get("time") or r.get("ts") or r.get("timestamp") or 0
        try:
            t = int(t)
        except Exception:  # noqa: BLE001
            t = 0
        if t and t < 10_000_000_000:
            t *= 1000
        out.append({"role": role, "content": text, "time": t})
    return out


def _probe_json(path) -> Dict:
    """对话/记忆 JSON：只报条数，不读正文。结构不认识就给 0，等用户给样本校准。"""
    import json as _json

    try:
        d = _json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}
    n = 0
    shape = ""
    if isinstance(d, list):
        n, shape = len(d), "list"
    elif isinstance(d, dict):
        for k in ("messages", "turns", "history", "memories", "dialogue", "records"):
            v = d.get(k)
            if isinstance(v, list):
                n, shape = len(v), k
                break
        if not shape:
            shape = "dict:" + ",".join(list(d.keys())[:4])
    return {"path": str(path), "messages": n, "shape": shape}


def detect(extra_dir: str = "") -> Dict:
    """返回 {found:[...], scanned:[...]}。找到的按消息数从多到少排。"""
    dirs = list(_CANDIDATE_DIRS)
    if extra_dir:
        dirs.insert(0, extra_dir)
    found, scanned = [], []
    for d in dirs:
        root = _expand(d)
        if not root.exists():
            scanned.append({"dir": str(root), "exists": False})
            continue
        scanned.append({"dir": str(root), "exists": True})
        for name in _DB_NAMES:
            for p in root.rglob(name):
                if p.is_file() and p.stat().st_size <= MAX_DB_MB * 1048576:
                    info = _probe_db(p)
                    if info.get("messages"):
                        found.append(info)
    found.sort(key=lambda x: -x.get("messages", 0))
    # 主底本：dsh-pet\memory.json（正文流水）
    pet = []
    mem_path = pet_memory_path(extra_dir or None)
    if mem_path.is_file():
        info = _probe_pet_memory(mem_path)
        if info:
            pet.append(info)
        else:
            pet.append({"path": str(mem_path), "kind": "pet-memory", "messages": 0,
                        "error": "找到了，但结构不认识（按 messages/history/turns 都读不出）"})

    # 兜底底本：~/.dsh 下的会话事件日志（zstd），只报目录在不在
    sessions = []
    for d in session_dirs(extra_dir or None):
        if d.is_dir():
            n = len(list(d.rglob("session*.jsonl.zstd")))
            sessions.append({"dir": str(d), "sessions": n})

    # 旁证：存在即列出路径，不当对话底本
    sidecar = []
    root = Path(extra_dir or dsh_home())
    for sub, name in _SIDECAR:
        q = root / sub / name if name else root / sub
        if q.exists():
            sidecar.append(str(q))

    return {
        "dsh_home": str(root),
        "found": found,          # 旧式 sqlite 底本（基本只用于测试）
        "pet": pet,              # ← 大肥鱼主底本
        "sessions": sessions,    # 兜底
        "sidecar": sidecar,      # 旁证，不解析
        "scanned": scanned,
    }


def import_db(db_path: str, title: str = "") -> Dict:
    """把对方底本的对话搬进我们的 messages（保留原时间），返回搬了多少条。"""
    from .. import db as _db
    from ..memory import store

    src = Path(db_path)
    if not src.exists():
        return {"ok": False, "error": "文件不存在"}
    info = _probe_db(src)
    table = info.get("table")
    cols = info.get("cols") or []
    if not table:
        return {"ok": False, "error": "这个库里没找到对话表"}

    def pick(*names):
        for n in names:
            if n in cols:
                return n
        return ""

    c_role = pick("role", "sender", "from", "is_user")
    c_text = pick("content", "text", "body", "message")
    c_time = pick("time", "ts", "timestamp", "created_at", "created")
    c_who = pick("who", "name", "author")

    conn_src = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5)
    rows = conn_src.execute(
        f"SELECT * FROM {table} ORDER BY {c_time or 'rowid'} ASC").fetchall()
    names = [d[0] for d in conn_src.execute(f"SELECT * FROM {table} LIMIT 1").description]
    conn_src.close()
    idx = {n: i for i, n in enumerate(names)}

    sid = store.create_session("default")
    from ..core.seq import next_seq

    conn = _db.get_conn()
    imported = 0
    with _db._lock:
        for r in rows:
            raw_role = str(r[idx[c_role]]).lower() if c_role else "user"
            role = "assistant" if raw_role in ("assistant", "ai", "bot") else "user"
            text = str(r[idx[c_text]] or "").strip()
            if not text:
                continue
            t = r[idx[c_time]] if c_time else int(time.time() * 1000)
            try:
                t = int(t)
            except Exception:  # noqa: BLE001
                t = int(time.time() * 1000)
            if t and t < 10_000_000_000:
                t *= 1000
            mid = "im" + "%014x" % (abs(hash((str(src), imported))) % (1 << 56))
            seq = next_seq(sid)
            conn.execute(
                "INSERT OR IGNORE INTO messages(id, session_id, seq, role, content, content_type,"
                " input_mode, client_msg_id, time, source, origin, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, sid, seq, role, text, "text", "text", "import-%d" % imported, t,
                 source, "import", "ok"),
            )
            conn.execute("INSERT OR IGNORE INTO messages_fts(message_id, search_text) VALUES(?,?)",
                         (mid, text))
            imported += 1
        conn.commit()
    return {"ok": True, "session_id": sid, "messages": imported, "source": str(src), "title": title}

def import_messages(msgs: list, source: str = "import:pet-memory") -> Dict:
    """把一批 {role,content,time} 写进我们的 messages（保留原时间），返回写了多少。"""
    from .. import db as _db
    from ..core.seq import next_seq
    from ..memory import store

    if not msgs:
        return {"ok": True, "messages": 0, "skipped": 0}

    sid = store.create_session("default")
    conn = _db.get_conn()
    wrote = skipped = 0
    with _db._lock:
        for m in msgs:
            role = m.get("role") or "user"
            text = (m.get("content") or m.get("text") or "").strip()
            if not text:
                skipped += 1
                continue
            # 同文同角色、且库里已有 → 跳过（重复导入不叠加）
            dup = conn.execute(
                "SELECT 1 FROM messages WHERE role=? AND content=? LIMIT 1", (role, text)
            ).fetchone()
            if dup:
                skipped += 1
                continue
            t = int(m.get("time") or 0) or int(time.time() * 1000)
            mid = "im" + "%014x" % (abs(hash((source, wrote))) % (1 << 56))
            seq = next_seq(sid)
            conn.execute(
                "INSERT OR IGNORE INTO messages(id, session_id, seq, role, content, content_type,"
                " input_mode, client_msg_id, time, source, origin, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, sid, seq, role, text, "text", "text", "%s-%d" % (_run_tag(), wrote), t,
                 "import", "import", "ok"),
            )
            conn.execute("INSERT OR IGNORE INTO messages_fts(message_id, search_text) VALUES(?,?)",
                         (mid, text))
            wrote += 1
        conn.commit()
    return {"ok": True, "session_id": sid, "messages": wrote, "skipped": skipped, "source": source}


def _run_tag() -> str:
    """同一次导入共享一个前缀；跨次导入不撞车（撞了 INSERT OR IGNORE 会静默丢）。"""
    import time as _t
    return "import-%s" % _t.strftime("%y%m%d%H%M%S")


def import_pet_memory(path: str = "") -> Dict:
    """接大肥鱼的 dsh-pet/memory.json：正文流水 -> 我们的 messages。全程只读原件。"""
    src = Path(path) if path else pet_memory_path()
    if not src.is_file():
        return {"ok": False, "error": "没找到 memory.json（可以先在设置里手动选路径）"}
    try:
        msgs = load_pet_memory(src)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"这个结构还不认识：{e}"}
    if not msgs:
        return {"ok": False, "error": "文件是空的，或者里面没有能识别的对话"}
    return import_messages(msgs, source="import:dsh-pet")

def import_sessions(dir_path: str = "", limit_mb: int = 256, include_dev: bool = False) -> Dict:
    """兜底：把 ~/.dsh/sessions 里的旧会话（jsonl.zstd / jsonl）也搬进来。

    只读；不写回 ~/.dsh；不动 seq（我们自己的 seq 由 store 分配）。
    单个文件超过 limit_mb 就跳过，避免一口气读几百兆。
    """
    from .importing import load_any, is_dev_workspace as _dev_ws

    if dir_path:
        roots = [Path(dir_path)]
    else:
        roots = [Path(d["dir"]) if isinstance(d, dict) else Path(d) for d in session_dirs()]
    seen, files = set(), []
    for root in roots:
        if not root.exists():
            continue
        for f in sorted(root.rglob("session*.jsonl*")):
            if not include_dev and _dev_ws(str(f)):
                continue
            if f in seen:
                continue
            seen.add(f)
            try:
                if f.stat().st_size > limit_mb * 1024 * 1024:
                    continue
            except OSError:
                continue
            files.append(f)

    total = skipped = 0
    per = []
    for f in files:
        try:
            msgs = load_any(str(f))
        except Exception as e:  # noqa: BLE001
            per.append({"file": str(f), "error": str(e)[:120]})
            continue
        if not msgs:
            continue
        res = import_messages(msgs, source="import:dsh-sessions")
        w, sk = int(res.get("messages") or 0), int(res.get("skipped") or 0)
        total += w
        skipped += sk
        per.append({"file": str(f), "messages": len(msgs), "written": w, "skipped": sk})
    return {"ok": True, "files": len(files), "messages": total, "skipped": skipped, "detail": per}

