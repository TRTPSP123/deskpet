"""K694 本地书库管家：可配置根目录、增量索引、书名/作者/版本检索、推荐与打开。

安全边界：只读扫描与读取文件名/轻量元数据，不修改/删除/上传书籍内容；打开文件走本机默认阅读器。
"""
from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .. import settings_store

ROOTS_KEY = "butler.library.roots"
BOOK_EXTS = {"pdf", "epub", "mobi", "azw3", "azw", "txt", "docx", "chm", "fb2", "djvu"}
_SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", ".git", "node_modules", "__pycache__", ".deskpet_trash"}
_LOCK = threading.Lock()
_SCAN_THREAD: threading.Thread | None = None
_STOP_FLAG = threading.Event()
_STATUS = {"running": False, "scanned": 0, "added": 0, "updated": 0, "removed": 0,
           "current_root": "", "started_at": 0, "finished_at": 0, "last_error": "",
           "roots": [], "done_roots": [], "budget_limited": False}

# 轻量繁→简容错映射（常用字；不是完整 OpenCC，够书名检索用）
_TRAD = str.maketrans({
    "書": "书", "電": "电", "國": "国", "學": "学", "說": "说", "龍": "龙", "劍": "剑", "愛": "爱",
    "夢": "梦", "貓": "猫", "錢": "钱", "東": "东", "時": "时", "間": "间", "門": "门", "風": "风",
    "雲": "云", "紅": "红", "樓": "楼", "記": "记", "傳": "传", "語": "语", "詩": "诗", "經": "经",
    "兒": "儿", "張": "张", "劉": "刘", "陳": "陈", "楊": "杨", "黃": "黄", "趙": "赵", "孫": "孙",
    "馬": "马", "鳥": "鸟", "魚": "鱼", "車": "车", "畫": "画", "樂": "乐", "醫": "医", "藥": "药",
    "與": "与", "為": "为", "這": "这", "個": "个", "們": "们", "無": "无", "發": "发", "開": "开",
    "關": "关", "長": "长", "萬": "万", "億": "亿", "廣": "广", "華": "华", "漢": "汉", "滿": "满",
    "細": "细", "節": "节", "總": "总", "統": "统", "實": "实", "戰": "战", "爭": "争", "軍": "军",
    "師": "师", "義": "义", "禮": "礼", "禪": "禅", "緣": "缘", "斷": "断", "橋": "桥", "島": "岛",
})


def _data_dir() -> Path:
    try:
        import app.config as _ac
        dd = Path(getattr(_ac.config, "data_dir", "") or "")
        if str(dd) not in ("", "."):
            return dd.parent / "assistant"
        return Path(_ac.DATA_HOME) / "assistant"
    except Exception:
        return Path.home() / ".deskpet" / "assistant"


def db_path() -> Path:
    return _data_dir() / "book_library.sqlite3"


def _conn() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT UNIQUE NOT NULL,
            root TEXT NOT NULL DEFAULT '',
            rel_dir TEXT NOT NULL DEFAULT '',
            filename TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL DEFAULT '',
            ext TEXT NOT NULL DEFAULT '',
            size INTEGER NOT NULL DEFAULT 0,
            mtime REAL NOT NULL DEFAULT 0,
            collection TEXT NOT NULL DEFAULT '',
            norm_title TEXT NOT NULL DEFAULT '',
            norm_author TEXT NOT NULL DEFAULT '',
            indexed_at INTEGER NOT NULL DEFAULT 0
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_books_ext ON books(ext)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_books_title ON books(norm_title)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_books_author ON books(norm_author)")
    conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    return conn


def _norm(s: str) -> str:
    s = str(s or "").translate(_TRAD).lower()
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[《》〈〉【】\[\]（）()「」『』《》\"'“”‘’·•.,，。!！?？:：;；_\-—–~/\\|]+", "", s)
    return s


def _split_title_author(filename: str) -> tuple[str, str]:
    stem = Path(filename).stem
    stem = re.sub(r"\((?:z-lib\.org|zlib|libgen|www\..*?)\)", "", stem, flags=re.I).strip()
    title, author = stem, ""
    m = re.search(r"《([^》]{1,80})》", stem)
    if m:
        title = m.group(1).strip()
        rest = (stem[:m.start()] + " " + stem[m.end():]).strip()
        am = re.search(r"(?:作者|著|by)[：:\s]*([^\s]{1,24})", rest, re.I)
        if am:
            author = am.group(1)
    else:
        for sep in (" - ", "—", " – ", "－", "_"):
            if sep in stem:
                a, b = stem.split(sep, 1)
                if 1 <= len(b.strip()) <= 20 and len(a.strip()) >= 2:
                    title, author = a.strip(), b.strip()
                    break
        am = re.search(r"[\[【]([^\]】]{1,16})[\]】]\s*$", title)
        if am and not author:
            title = title[:am.start()].strip()
            author = am.group(1).strip()
    title = re.sub(r"\s*[\(（]\s*(?:精校|精排|全本|完结|校对|珍藏|典藏|epub|pdf|mobi|azw3)[^)）]*[\)）]\s*$", "", title, flags=re.I).strip()
    title = re.sub(r"\s+", " ", title).strip(" ._-")
    author = re.sub(r"^(?:作者|著)[：:\s]*", "", author).strip(" ._-_")
    return (title or stem or filename, author)


def _epub_meta(path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            opf = next((n for n in names if n.lower().endswith(".opf")), "")
            if not opf:
                cont = next((n for n in names if n.lower() == "meta-inf/container.xml"), "")
                if cont:
                    xml = z.read(cont)
                    root = ET.fromstring(xml)
                    for el in root.iter():
                        if el.tag.endswith("rootfile") and el.attrib.get("full-path"):
                            opf = el.attrib["full-path"]
                            break
            if not opf:
                return "", ""
            xml = z.read(opf)
            root = ET.fromstring(xml)
            title = author = ""
            for el in root.iter():
                tag = el.tag.split("}")[-1].lower()
                if tag == "title" and not title and (el.text or "").strip():
                    title = el.text.strip()
                elif tag in ("creator", "author") and not author and (el.text or "").strip():
                    author = el.text.strip()
            return title[:100], author[:60]
    except Exception:
        return "", ""


def _docx_meta(path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("docProps/core.xml")
            root = ET.fromstring(xml)
            title = author = ""
            for el in root.iter():
                tag = el.tag.split("}")[-1].lower()
                if tag == "title" and not title and (el.text or "").strip():
                    title = el.text.strip()
                elif tag in ("creator", "lastmodifiedby") and not author and (el.text or "").strip():
                    author = el.text.strip()
            return title[:100], author[:60]
    except Exception:
        return "", ""


def _meta_for(path: Path) -> tuple[str, str]:
    title, author = _split_title_author(path.name)
    ext = path.suffix.lower().lstrip(".")
    if ext == "epub":
        t2, a2 = _epub_meta(path)
        title = t2 or title
        author = a2 or author
    elif ext == "docx":
        t2, a2 = _docx_meta(path)
        title = t2 or title
        author = a2 or author
    return title[:160], author[:80]


def default_roots() -> list[str]:
    out = []
    for p in (r"G:\书", r"F:\书"):
        if Path(p).is_dir():
            out.append(p)
    if not out:
        for ch in "FGH":
            cand = Path(f"{ch}:\\书")
            if cand.is_dir():
                out.append(str(cand))
    return out


def get_roots() -> list[str]:
    raw = ""
    try:
        raw = str(settings_store.get(ROOTS_KEY, "") or "").strip()
    except Exception:
        raw = ""
    roots: list[str] = []
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                roots = [str(x) for x in data if str(x).strip()]
        except Exception:
            roots = [x.strip() for x in re.split(r"[\n;|]+", raw) if x.strip()]
    if not roots:
        roots = default_roots()
    return roots


def set_roots(roots: list[str]) -> dict:
    clean = []
    for r in roots:
        r = str(r or "").strip().strip('"')
        if r and r not in clean:
            clean.append(r)
    try:
        settings_store.set(ROOTS_KEY, json.dumps(clean, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "roots": clean}


def add_root(path: str) -> dict:
    p = Path(str(path or "").strip().strip('"'))
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": f"目录不存在或不可用：{p}"}
    roots = get_roots()
    if str(p) in roots:
        return {"ok": True, "roots": roots, "already": True}
    roots.append(str(p))
    return set_roots(roots)


def remove_root(path: str) -> dict:
    p = str(Path(str(path or "").strip().strip('"')))
    roots = get_roots()
    new = [r for r in roots if os.path.normcase(str(Path(r))) != os.path.normcase(p)]
    res = set_roots(new)
    return {**res, "removed": len(roots) - len(new)}


def _stack_key(root: str) -> str:
    return "scan_stack:" + root


def _scan_root(conn: sqlite3.Connection, root: str, max_seconds: float | None = None) -> dict:
    """用可持久化的目录栈扫描一个根目录（增量：按 path+mtime+size 判断）。"""
    t0 = time.time()
    rootp = Path(root)
    stat = {"root": root, "scanned": 0, "added": 0, "updated": 0, "removed": 0, "ok": True, "error": ""}
    if not rootp.is_dir():
        stat["ok"] = False
        stat["error"] = "目录不可用"
        return stat
    rk = _stack_key(root)
    row = conn.execute("SELECT value FROM meta WHERE key=?", (rk,)).fetchone()
    stack = json.loads(row["value"]) if row else [str(rootp)]
    seen_dirs = set()
    now = int(time.time() * 1000)
    batch = 0
    while stack:
        if _STOP_FLAG.is_set():
            break
        d = stack.pop()
        if d in seen_dirs or Path(d).name in _SKIP_DIRS:
            continue
        seen_dirs.add(d)
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for ent in entries:
            try:
                if ent.is_dir(follow_symlinks=False):
                    if ent.name not in _SKIP_DIRS:
                        stack.append(ent.path)
                    continue
                if not ent.is_file(follow_symlinks=False):
                    continue
                ext = Path(ent.name).suffix.lower().lstrip(".")
                if ext not in BOOK_EXTS:
                    continue
                st = ent.stat()
                size, mtime = int(st.st_size), float(st.st_mtime)
                path = ent.path
                old = conn.execute("SELECT id,size,mtime FROM books WHERE path=?", (path,)).fetchone()
                if old and int(old["size"]) == size and abs(float(old["mtime"]) - mtime) < 0.001:
                    stat["scanned"] += 1
                    continue
                title, author = _meta_for(Path(path))
                rel = ""
                coll = ""
                try:
                    rp = Path(rel_path := os.path.relpath(path, root))
                    rel = str(rp.parent) if str(rp.parent) != "." else ""
                    coll = rp.parts[0] if len(rp.parts) > 1 else ""
                except Exception:
                    rel = ""
                    coll = ""
                vals = (root, rel, ent.name, title, author, ext, size, mtime, coll,
                        _norm(title), _norm(author), now, path)
                if old:
                    conn.execute(
                        "UPDATE books SET root=?,rel_dir=?,filename=?,title=?,author=?,ext=?,size=?,mtime=?,"
                        "collection=?,norm_title=?,norm_author=?,indexed_at=? WHERE path=?", vals)
                    stat["updated"] += 1
                else:
                    conn.execute(
                        "INSERT INTO books(path,root,rel_dir,filename,title,author,ext,size,mtime,collection,"
                        "norm_title,norm_author,indexed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (path, root, rel, ent.name, title, author, ext, size, mtime, coll,
                         _norm(title), _norm(author), now))
                    stat["added"] += 1
                stat["scanned"] += 1
                batch += 1
                if batch >= 150:
                    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (rk, json.dumps(stack, ensure_ascii=False)))
                    conn.commit()
                    batch = 0
                    time.sleep(0.01)  # 限速，别把大盘拖死
                if max_seconds and time.time() - t0 >= max_seconds:
                    _STATUS["budget_limited"] = True
                    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (rk, json.dumps(stack, ensure_ascii=False)))
                    conn.commit()
                    return stat
            except OSError:
                continue
        # 每处理完一个目录更新栈
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (rk, json.dumps(stack, ensure_ascii=False)))
        conn.commit()
    # 根扫描完成：清掉游标，删除这个根下不存在的条目（只在这个根扫描完整结束时）
    conn.execute("DELETE FROM meta WHERE key=?", (rk,))
    try:
        existing = conn.execute("SELECT id,path FROM books WHERE root=?", (root,)).fetchall()
        for row in existing:
            if not Path(row["path"]).is_file():
                conn.execute("DELETE FROM books WHERE id=?", (row["id"],))
                stat["removed"] += 1
    except Exception:
        pass
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (f"root_done:{root}", json.dumps({"at": int(time.time() * 1000), "scanned": stat["scanned"]})))
    conn.commit()
    return stat


def _scan_worker(roots: list[str], max_seconds_per_root: float | None, limit_total_seconds: float | None) -> None:
    t_start = time.time()
    conn = _conn()
    try:
        for root in roots:
            if _STOP_FLAG.is_set():
                break
            if limit_total_seconds and time.time() - t_start >= limit_total_seconds:
                _STATUS["budget_limited"] = True
                break
            _STATUS["current_root"] = root
            res = _scan_root(conn, root, max_seconds=max_seconds_per_root)
            _STATUS["scanned"] += res.get("scanned", 0)
            _STATUS["added"] += res.get("added", 0)
            _STATUS["updated"] += res.get("updated", 0)
            _STATUS["removed"] += res.get("removed", 0)
            if not res.get("ok"):
                _STATUS["last_error"] = f"{root}: {res.get('error')}"
            else:
                if root not in _STATUS["done_roots"]:
                    _STATUS["done_roots"].append(root)
    except Exception as exc:  # noqa: BLE001
        _STATUS["last_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            conn.close()
        except Exception:
            pass
        _STATUS["running"] = False
        _STATUS["finished_at"] = int(time.time() * 1000)
        _STATUS["current_root"] = ""


def start_background_scan(roots: list[str] | None = None, max_seconds_per_root: float | None = None,
                          limit_total_seconds: float | None = None) -> dict:
    """启动/继续后台增量扫描（返回当前状态，不阻塞）。"""
    global _SCAN_THREAD
    roots = [str(r) for r in (roots or get_roots())]
    with _LOCK:
        if _SCAN_THREAD is not None and _SCAN_THREAD.is_alive():
            return {"ok": True, "already_running": True, **_STATUS}
        _STOP_FLAG.clear()
        _STATUS.update({"running": True, "scanned": 0, "added": 0, "updated": 0, "removed": 0,
                        "current_root": "", "started_at": int(time.time() * 1000), "finished_at": 0,
                        "last_error": "", "roots": roots, "done_roots": [], "budget_limited": False})
        _SCAN_THREAD = threading.Thread(target=_scan_worker, args=(roots, max_seconds_per_root, limit_total_seconds),
                                        name="deskpet-book-scan", daemon=True)
        _SCAN_THREAD.start()
    return {"ok": True, "started": True, **_STATUS}


def scan_sync(roots: list[str] | None = None, max_seconds: float | None = None) -> dict:
    """同步扫描（测试/小目录/用户明确要求立刻更新时用）；大书库建议 start_background_scan。"""
    roots = [str(r) for r in (roots or get_roots())]
    conn = _conn()
    total = {"ok": True, "roots": roots, "scanned": 0, "added": 0, "updated": 0, "removed": 0,
             "errors": [], "budget_limited": False}
    t0 = time.time()
    try:
        for root in roots:
            left = None
            if max_seconds:
                left = max(0.1, max_seconds - (time.time() - t0))
                if time.time() - t0 >= max_seconds:
                    total["budget_limited"] = True
                    break
            res = _scan_root(conn, root, max_seconds=left)
            for k in ("scanned", "added", "updated", "removed"):
                total[k] += res.get(k, 0)
            if not res.get("ok"):
                total["errors"].append(f"{root}: {res.get('error')}")
            if left and time.time() - t0 >= max_seconds:
                total["budget_limited"] = True
    finally:
        conn.close()
    total["indexed"] = stats().get("books", 0)
    return total


def wait_scan(timeout_s: float = 5.0) -> dict:
    th = _SCAN_THREAD
    if th is not None:
        th.join(timeout=max(0.1, timeout_s))
    return scan_status()


def scan_status() -> dict:
    st = dict(_STATUS)
    st["thread_alive"] = bool(_SCAN_THREAD is not None and _SCAN_THREAD.is_alive())
    st["indexed"] = stats().get("books", 0)
    return st


def stats() -> dict:
    try:
        conn = _conn()
        try:
            n = conn.execute("SELECT COUNT(*) AS c FROM books").fetchone()["c"]
            by_ext = {r["ext"]: r["c"] for r in conn.execute(
                "SELECT ext, COUNT(*) AS c FROM books GROUP BY ext ORDER BY c DESC").fetchall()}
            by_root = {r["root"]: r["c"] for r in conn.execute(
                "SELECT root, COUNT(*) AS c FROM books GROUP BY root ORDER BY c DESC").fetchall()}
            last = conn.execute("SELECT value FROM meta WHERE key='last_scan'").fetchone()
            return {"books": int(n), "by_ext": by_ext, "by_root": by_root,
                    "db": str(db_path()), "roots": get_roots(),
                    "last_scan": json.loads(last["value"]) if last else {}}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"books": 0, "by_ext": {}, "by_root": {}, "db": str(db_path()), "roots": get_roots(),
                "error": str(exc)}


def ensure_seeded(max_seconds: float = 2.0) -> None:
    """第一次用书库：建库并快速同步扫一点（限时），扫不完就转后台，不卡死对话。"""
    try:
        conn = _conn()
        cnt = conn.execute("SELECT COUNT(*) AS c FROM books").fetchone()["c"]
        conn.close()
        if cnt > 0:
            return
        roots = get_roots()
        if not roots:
            return
        res = scan_sync(roots, max_seconds=max_seconds)
        if res.get("budget_limited"):
            start_background_scan()
    except Exception:
        pass


def _row_to_dict(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "path": r["path"], "root": r["root"], "rel_dir": r["rel_dir"],
            "filename": r["filename"], "title": r["title"], "author": r["author"], "ext": r["ext"],
            "size": int(r["size"] or 0), "mtime": float(r["mtime"] or 0), "collection": r["collection"],
            "norm_title": r["norm_title"], "norm_author": r["norm_author"]}


def search_books(query: str, author: str = "", limit: int = 10, formats: list[str] | None = None) -> dict:
    q = str(query or "").strip().strip("《》\"“”' ")
    nq = _norm(q)
    na = _norm(author)
    ensure_seeded()
    conn = _conn()
    try:
        rows = [_row_to_dict(r) for r in conn.execute("SELECT * FROM books").fetchall()]
        fmts = {f.lower().lstrip(".") for f in (formats or []) if f}
        scored = []
        for b in rows:
            if fmts and b["ext"] not in fmts:
                continue
            nt, nau = b["norm_title"], b["norm_author"]
            score = 0.0
            how = ""
            if na and na not in nau:
                continue
            if nq:
                if nt == nq:
                    score, how = 1000, "书名完全匹配"
                elif nq in nt or (len(nt) >= 2 and nt in nq):
                    score, how = 520, "书名包含"
                elif nq in _norm(b["filename"]) or nq in _norm(b["rel_dir"]) or nq in _norm(b["collection"]):
                    score, how = 340, "路径/合集匹配"
                elif nau and (nq in nau or nq == nau):
                    score, how = 300, "作者匹配"
                else:
                    ratio = difflib.SequenceMatcher(None, nq, nt).ratio()
                    typo_ok = (len(nq) == 2 and len(nt) <= 8 and ratio >= 0.5 and any(ch in nt for ch in nq))
                    if (len(nq) >= 2 and ratio >= 0.72) or typo_ok:
                        score, how = 200 * max(ratio, 0.5), "模糊匹配（%.0f%%）" % (max(ratio, 0.5) * 100)
                    else:
                        tokens = [t for t in re.split(r"[\s,，、]+", q) if t]
                        hits = sum(1 for t in tokens if _norm(t) and (_norm(t) in nt or _norm(t) in nau))
                        if len(tokens) >= 2 and hits >= max(1, len(tokens) // 2):
                            score, how = 90 * hits, "多词匹配"
            else:
                score, how = 1, "全部书籍"
            if score > 0:
                if na and na in nau:
                    score += 80
                b["score"] = score
                b["match_how"] = how
                scored.append(b)
        scored.sort(key=lambda x: (-x["score"], x["title"], x["path"]))
        top = scored[:max(1, min(int(limit or 10), 50))]
        groups: dict[str, list[dict]] = {}
        for b in scored[:200]:
            groups.setdefault(b["norm_title"], []).append(b)
        versions = []
        for k, items in groups.items():
            if len({x["path"] for x in items}) > 1 and len(items) >= 1:
                versions.append({"title": items[0]["title"], "items": items[:10]})
        versions.sort(key=lambda g: -len(g["items"]))
        return {"ok": True, "query": q, "author": author, "matches": top, "total_matches": len(scored),
                "versions": versions[:8], "roots": get_roots(), "indexed": len(rows),
                "scan": scan_status() if _STATUS.get("running") else None}
    finally:
        conn.close()


def find_versions(query: str, author: str = "") -> dict:
    res = search_books(query, author=author, limit=20)
    qn = _norm(query)
    items = [m for m in res.get("matches", []) if qn and (qn in m["norm_title"])]
    if not items:
        items = res.get("matches", [])
    by_title: dict[str, list[dict]] = {}
    for b in items:
        by_title.setdefault(b["norm_title"], []).append(b)
    return {"ok": True, "query": query, "total": len(items), "roots": res.get("roots", []),
            "indexed": res.get("indexed", 0),
            "groups": [{"title": v[0]["title"], "items": v} for v in by_title.values()][:10]}


def recommend_books(topic: str = "", limit: int = 5) -> dict:
    topic = str(topic or "").strip()
    ensure_seeded()
    if topic:
        res = search_books(topic, limit=limit)
        if res.get("matches"):
            # 按书名去重，优先完整匹配
            out, seen = [], set()
            for m in res["matches"]:
                key = (m["norm_title"], m["ext"])
                if key in seen:
                    continue
                seen.add(key)
                out.append(m)
                if len(out) >= limit:
                    break
            return {"ok": True, "topic": topic, "based_on": "搜索命中", "books": out,
                    "indexed": res.get("indexed", 0), "roots": res.get("roots", [])}
    conn = _conn()
    try:
        rows = [_row_to_dict(r) for r in conn.execute(
            "SELECT * FROM books WHERE length(title) BETWEEN 2 AND 42 ORDER BY indexed_at DESC LIMIT 500").fetchall()]
    finally:
        conn.close()
    if not rows:
        return {"ok": False, "error": "书库还没索引到书", "indexed": 0, "roots": get_roots(),
                "scan": scan_status()}
    # 按天轮换 + 主题词命中优先；不随机编造不存在的书
    day_seed = int(datetime.date.today().strftime("%Y%m%d"))
    def keyf(b):
        h = (hash((b["path"], day_seed)) & 0xffff)
        return (0 if (topic and _norm(topic) in _norm(b["title"] + b["collection"])) else 1, h)
    rows.sort(key=keyf)
    out, seen = [], set()
    for b in rows:
        k = (b["norm_title"], b["ext"])
        if k in seen:
            continue
        seen.add(k)
        out.append(b)
        if len(out) >= limit:
            break
    return {"ok": True, "topic": topic, "based_on": ("按主题从书库挑的" if topic else "今天从书库里轮换挑的"),
            "books": out, "indexed": len(rows), "roots": get_roots()}


def open_book(query: str = "", path: str = "") -> dict:
    match = None
    if path:
        p = Path(path)
        if p.is_file():
            match = {"path": str(p), "title": p.stem, "ext": p.suffix.lstrip(".").lower()}
        else:
            return {"ok": False, "error": f"文件不存在：{path}"}
    else:
        res = search_books(query, limit=3)
        if not res.get("matches"):
            return {"ok": False, "error": "没找到这本书", "indexed": res.get("indexed", 0), "roots": res.get("roots", [])}
        match = res["matches"][0]
    p = Path(match["path"])
    if not p.is_file():
        return {"ok": False, "error": f"文件已经不在了：{p}"}
    try:
        if os.name == "nt":
            os.startfile(str(p))  # noqa: S606 - 用户明确要求打开本地书籍
        elif hasattr(os, "uname") and os.uname().sysname == "Darwin":
            import subprocess
            subprocess.Popen(["open", str(p)])
        else:
            import subprocess
            subprocess.Popen(["xdg-open", str(p)])
        return {"ok": True, "opened": True, "book": match, "path": str(p),
                "note": "已用系统默认阅读器打开《%s》（%s）。" % (match.get("title") or p.stem, p.suffix.lstrip("."))}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"打开失败：{exc}", "path": str(p), "book": match}


def format_search_reply(res: dict, limit: int = 5) -> str:
    q = res.get("query", "")
    matches = res.get("matches") or []
    if not matches:
        roots = "、".join(res.get("roots") or []) or "（未配置根目录）"
        st = res.get("scan") or scan_status()
        extra = ""
        if st.get("running"):
            extra = "（后台还在继续扫，已索引 %d 本，等扫完可以再问我一次）" % (st.get("indexed") or res.get("indexed") or 0)
        return "在已扫描的 %d 本书里没找到《%s》%s。扫描范围：%s。没编造，可能还没扫到或书库里确实没有。" % (
            res.get("indexed", 0), q, extra, roots)
    lines = []
    shown = matches[:limit]
    versions = res.get("versions") or []
    for i, b in enumerate(shown, 1):
        who = (" · " + b["author"]) if b.get("author") else ""
        lines.append("%d. 《%s》%s [%s] %s" % (
            i, b["title"], who, b["ext"].upper(), _fmt_size(b.get("size", 0))))
        lines.append("   路径：%s" % b["path"])
    more = res.get("total_matches", 0) - len(shown)
    if more > 0:
        lines.append("……还有 %d 条相关结果，可以补全书名/作者或问「有哪些版本」。" % more)
    if versions:
        multi = [g for g in versions if len(g["items"]) > 1]
        if multi:
            v0 = multi[0]
            fmts = "、".join(sorted({x["ext"].upper() for x in v0["items"]}))
            lines.append("同名多版本：《%s》有 %d 个版本/格式（%s），要全部列出来就说「有哪些版本」。" % (
                v0["title"], len(v0["items"]), fmts))
    return "\n".join(lines)


def format_versions_reply(res: dict) -> str:
    groups = res.get("groups") or []
    if not groups:
        return "在已扫描的 %d 本书里没找到《%s》的版本信息（扫描范围：%s）。" % (
            res.get("indexed", 0), res.get("query", ""), "、".join(res.get("roots") or []))
    lines = []
    for g in groups[:3]:
        items = g["items"]
        lines.append("《%s》共 %d 个版本/文件：" % (g["title"], len(items)))
        for b in items[:8]:
            lines.append("- [%s] %s · %s" % (b["ext"].upper(), _fmt_size(b.get("size", 0)), b["path"]))
    return "\n".join(lines)


def format_recommend_reply(res: dict) -> str:
    if not res.get("ok"):
        return "书库现在还没索引到书（根目录：%s）。可以直接说「扫描书库」，我先建索引再给你推荐。" % (
            "、".join(res.get("roots") or []) or "未配置")
    books = res.get("books") or []
    if not books:
        return "没找到符合「%s」的书，可以换个关键词（比如作者名/题材）。" % res.get("topic", "")
    lines = ["从你书库里挑了 %d 本（%s，已索引 %d 本）：" % (
        len(books), res.get("based_on") or "书库轮换", res.get("indexed", 0))]
    for i, b in enumerate(books, 1):
        lines.append("%d. 《%s》%s [%s] — %s" % (
            i, b["title"], (" · " + b["author"]) if b.get("author") else "", b["ext"].upper(), b["path"]))
    lines.append("想看哪本就说「打开《书名》」，我直接用默认阅读器给你打开。")
    return "\n".join(lines)


def _fmt_size(n: int) -> str:
    n = float(n or 0)
    if n >= 1024 ** 3:
        return "%.2f GB" % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "%.1f MB" % (n / 1024 ** 2)
    if n >= 1024:
        return "%.0f KB" % (n / 1024)
    return "%.0f B" % n