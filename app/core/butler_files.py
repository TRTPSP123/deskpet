"""K683 文件管家：搜索/打开、按类型整理、清理到可恢复回收站、复制/移动/粘贴。

安全边界：
- 不碰系统目录/盘符根目录/用户主目录整目录；不永久删除（清理=移入 .deskpet_trash）。
- 整理/清理先出计划，dry_run=False 才落盘；每次移动/清理写操作日志，可撤销（undo）。
- 重名不覆盖，自动加 (1)(2)；跨盘 move 用 shutil.move 兼容。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from ..config import config

PROTECTED_PARTS = {
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "appdata",
}
SKIP_DIR_NAMES = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "AppData",
    "Windows", "Program Files", "Program Files (x86)", "ProgramData",
    "$RECYCLE.BIN", "System Volume Information", ".deskpet_trash",
}

CATEGORY_EXTS = {
    "图片": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "heic", "raw", "tif", "tiff", "ico"},
    "视频": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "ts", "m4v"},
    "音乐": {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "ape"},
    "文档": {"doc", "docx", "pdf", "txt", "md", "rtf", "xls", "xlsx", "ppt", "pptx", "csv", "epub", "wps"},
    "压缩包": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz"},
    "安装包": {"exe", "msi", "apk", "dmg", "pkg"},
    "代码": {"py", "js", "ts", "tsx", "jsx", "html", "css", "json", "yml", "yaml", "xml", "sql",
             "sh", "bat", "ps1", "java", "c", "cpp", "go", "rs", "vue", "mjs"},
}
EXT_TO_CATEGORY = {ext: cat for cat, exts in CATEGORY_EXTS.items() for ext in exts}
JUNK_PATTERNS = (".tmp", ".temp", ".log", ".bak", ".old", "thumbs.db", ".ds_store")
JUNK_PREFIXES = ("~$", "~wrl")


def _norm(path: str) -> Path | None:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        return None
    raw = os.path.expandvars(os.path.expanduser(raw))
    try:
        p = Path(raw)
        if not p.is_absolute():
            # 相对路径按用户主目录解析，不按服务进程 cwd（可能是安装目录）
            p = Path.home() / p
        return p.resolve()
    except Exception:
        return None


def is_forbidden(path: Path) -> bool:
    try:
        p = path.resolve()
    except Exception:
        return True
    if str(p) == p.anchor or p.parent == p:  # 盘符根
        return True
    parts = [str(x).lower() for x in p.parts]
    if any(part in PROTECTED_PARTS for part in parts):
        return True
    try:
        if p == Path.home().resolve():  # 不整理整个用户主目录
            return True
    except Exception:
        pass
    return False


def _journal_dir() -> Path:
    d = Path(config.data_dir) / "butler" / "file_ops"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_journal(kind: str, folder: str, ops: list[dict]) -> str:
    op_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    rec = {"op_id": op_id, "kind": kind, "folder": folder, "at": int(time.time()), "ops": ops, "undone": False}
    (_journal_dir() / f"{op_id}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return op_id


def get_operation(op_id: str) -> dict | None:
    if not re.fullmatch(r"[0-9A-Za-z_]+", op_id or ""):
        return None
    p = _journal_dir() / f"{op_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def undo_operation(op_id: str) -> dict:
    rec = get_operation(op_id)
    if not rec:
        return {"ok": False, "error": "找不到操作记录"}
    if rec.get("undone"):
        return {"ok": False, "error": "这次操作已经撤销过了"}
    restored, failed = [], []
    for op in reversed(rec.get("ops", [])):
        src, dst = Path(op["src"]), Path(op["dst"])
        try:
            if not dst.exists():
                failed.append({"src": str(src), "dst": str(dst), "why": "目标已不在"})
                continue
            if src.exists():
                failed.append({"src": str(src), "dst": str(dst), "why": "原位置已有同名文件"})
                continue
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored.append(str(src))
        except Exception as exc:  # noqa: BLE001
            failed.append({"src": str(src), "dst": str(dst), "why": str(exc)})
    rec["undone"] = True
    rec["undone_at"] = int(time.time())
    try:
        (_journal_dir() / f"{op_id}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return {"ok": not failed, "op_id": op_id, "restored": restored, "failed": failed}


# ---------- 搜索 ----------
def default_search_roots() -> list[Path]:
    home = Path.home()
    out = []
    for name in ("Desktop", "Documents", "Downloads", "桌面", "文档", "下载"):
        p = home / name
        if p.exists() and p.is_dir() and p not in out:
            out.append(p)
    if not out:
        out.append(home)
    return out


def search_files(query: str, root: str = "", exts: list[str] | None = None,
                 limit: int = 30, max_depth: int = 6, max_scanned: int = 30000) -> dict:
    q = (query or "").strip().strip('"').strip("'")
    if not q:
        return {"ok": False, "error": "搜索词不能为空", "items": []}
    roots = []
    if root:
        rp = _norm(root)
        if not rp or not rp.exists() or not rp.is_dir():
            return {"ok": False, "error": f"目录不存在：{root}", "items": []}
        if is_forbidden(rp):
            return {"ok": False, "error": "这个目录受保护，不能直接搜索/整理", "items": []}
        roots = [rp]
    else:
        roots = default_search_roots()
    exts_norm = {e.lower().lstrip(".") for e in (exts or []) if e}
    q_cf = q.casefold()
    hits, scanned = [], 0
    for base in roots:
        base_depth = len(base.parts)
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            if len(cur.parts) - base_depth >= max_depth:
                dirnames[:] = []
            # 隐藏目录与常见大目录剪枝
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")]
            for name in filenames + dirnames:
                if name.startswith(".") or name.lower().startswith("~$"):
                    continue
                scanned += 1
                if scanned > max_scanned:
                    break
                p = cur / name
                if exts_norm and p.is_file() and p.suffix.lower().lstrip(".") not in exts_norm:
                    continue
                nm = name.casefold()
                if q_cf not in nm:
                    continue
                score = 0
                if nm == q_cf:
                    score = 3
                elif nm.startswith(q_cf):
                    score = 2
                else:
                    score = 1
                try:
                    st = p.stat()
                    size, mtime = st.st_size, st.st_mtime
                except Exception:
                    size, mtime = 0, 0
                hits.append({"path": str(p), "name": name, "is_dir": p.is_dir(),
                             "size": size, "mtime": int(mtime), "parent": str(cur), "score": score})
            if scanned > max_scanned:
                break
        if scanned > max_scanned:
            break
    hits.sort(key=lambda x: (-x["score"], -x["mtime"]))
    return {"ok": True, "query": q, "roots": [str(r) for r in roots], "scanned": scanned,
            "total": len(hits), "items": hits[:max(1, min(limit, 100))], "truncated": len(hits) > limit}


# ---------- 整理 ----------
def _dest_for(folder: Path, f: Path, mode: str) -> Path:
    if mode == "ext":
        sub = (f.suffix.lower().lstrip(".") or "无扩展名").upper()
        return folder / sub / f.name
    if mode == "date":
        try:
            y = time.strftime("%Y-%m", time.localtime(f.stat().st_mtime))
        except Exception:
            y = "未知日期"
        return folder / y / f.name
    ext = f.suffix.lower().lstrip(".")
    cat = EXT_TO_CATEGORY.get(ext, "其他")
    return folder / cat / f.name


def _unique_dest(dest: Path, reserved: set[str] | None = None) -> Path:
    reserved = reserved or set()
    if not dest.exists() and str(dest).lower() not in reserved:
        reserved.add(str(dest).lower())
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 10000):
        cand = dest.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists() and str(cand).lower() not in reserved:
            reserved.add(str(cand).lower())
            return cand
    raise RuntimeError("重名过多，无法放置")


def plan_organize(folder: str, mode: str = "type") -> dict:
    mode = mode if mode in ("type", "ext", "date") else "type"
    base = _norm(folder)
    if not base or not base.exists() or not base.is_dir():
        return {"ok": False, "error": f"目录不存在：{folder}", "ops": []}
    if is_forbidden(base):
        return {"ok": False, "error": "这个目录受保护，不能整理", "ops": []}
    ops, skipped = [], []
    reserved: set[str] = set()
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name.casefold())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "ops": []}
    for p in entries:
        if p.is_dir() or p.name.startswith(".") or p.name.lower().startswith("~$") or _is_junk(p.name):
            continue
        try:
            dest = _dest_for(base, p, mode)
            dest = _unique_dest(dest, reserved)
            ops.append({"src": str(p), "dst": str(dest), "category": dest.parent.name})
        except Exception as exc:  # noqa: BLE001
            skipped.append({"path": str(p), "why": str(exc)})
    return {"ok": True, "folder": str(base), "mode": mode, "ops": ops,
            "count": len(ops), "skipped": skipped,
            "preview": [{"name": Path(o["src"]).name, "to": o["category"]} for o in ops[:20]]}


def organize(folder: str, mode: str = "type", dry_run: bool = True) -> dict:
    plan = plan_organize(folder, mode)
    if not plan.get("ok"):
        return plan
    if dry_run:
        plan["dry_run"] = True
        return plan
    moved, errors = [], []
    for op in plan["ops"]:
        src, dst = Path(op["src"]), Path(op["dst"])
        try:
            if not src.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append(op)
        except Exception as exc:  # noqa: BLE001
            errors.append({"src": str(src), "why": str(exc)})
    op_id = _write_journal("organize", plan["folder"], moved) if moved else ""
    return {"ok": True, "dry_run": False, "folder": plan["folder"], "mode": plan["mode"],
            "moved": moved, "moved_count": len(moved), "errors": errors,
            "op_id": op_id, "by_category": _count_by(moved, "category")}


def _count_by(ops: list[dict], key: str) -> dict:
    out: dict[str, int] = {}
    for o in ops:
        k = str(o.get(key) or "其他")
        out[k] = out.get(k, 0) + 1
    return out


# ---------- 清理（移到回收站，不永久删） ----------
def _is_junk(name: str) -> bool:
    low = name.lower()
    if any(low == p or low.endswith(p) for p in JUNK_PATTERNS):
        return True
    return any(low.startswith(p) for p in JUNK_PREFIXES)


def _empty_dirs(base: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(base, topdown=False):
        cur = Path(dirpath)
        if cur == base:
            continue
        if any(part in SKIP_DIR_NAMES for part in cur.relative_to(base).parts):
            continue
        try:
            if not any(cur.iterdir()):
                out.append(cur)
        except Exception:
            pass
    return out


def plan_cleanup(folder: str, include_junk: bool = True) -> dict:
    base = _norm(folder)
    if not base or not base.exists() or not base.is_dir():
        return {"ok": False, "error": f"目录不存在：{folder}", "ops": []}
    if is_forbidden(base):
        return {"ok": False, "error": "这个目录受保护，不能清理", "ops": []}
    stamp = time.strftime("%Y%m%d_%H%M%S")
    trash_root = base / ".deskpet_trash" / stamp
    ops, empty_dirs = [], []
    if include_junk:
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")]
            cur = Path(dirpath)
            for name in filenames:
                if _is_junk(name):
                    src = cur / name
                    rel = src.relative_to(base)
                    dst = _unique_dest(trash_root / rel)
                    ops.append({"src": str(src), "dst": str(dst), "category": "垃圾文件"})
    empty = _empty_dirs(base)
    for d in empty:
        # 空目录在移动进回收站前列出来，仅做提示；只有含垃圾文件/空目录都可撤销放入回收站
        rel = d.relative_to(base)
        dst = _unique_dest(trash_root / "_empty_dirs" / rel)
        ops.append({"src": str(d), "dst": str(dst), "category": "空目录", "is_dir": True})
    return {"ok": True, "folder": str(base), "ops": ops, "count": len(ops),
            "junk_count": sum(1 for o in ops if o["category"] == "垃圾文件"),
            "empty_dir_count": sum(1 for o in ops if o["category"] == "空目录"),
            "preview": [{"name": Path(o["src"]).name, "category": o["category"]} for o in ops[:20]],
            "trash_dir": str(trash_root)}


def cleanup(folder: str, dry_run: bool = True, include_junk: bool = True) -> dict:
    plan = plan_cleanup(folder, include_junk=include_junk)
    if not plan.get("ok"):
        return plan
    if dry_run:
        plan["dry_run"] = True
        return plan
    moved, errors = [], []
    # 先移文件，再从深到浅移空目录
    ops = sorted(plan["ops"], key=lambda o: (1 if o.get("is_dir") else 0, -len(Path(o["src"]).parts)))
    trash_root = Path(plan["trash_dir"])
    for op in ops:
        src, dst = Path(op["src"]), Path(op["dst"])
        try:
            if not src.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append({"src": str(src), "dst": str(dst), "category": op["category"]})
        except Exception as exc:  # noqa: BLE001
            errors.append({"src": str(src), "why": str(exc)})
    op_id = _write_journal("cleanup", plan["folder"], moved) if moved else ""
    return {"ok": True, "dry_run": False, "folder": plan["folder"], "moved": moved,
            "moved_count": len(moved), "errors": errors, "op_id": op_id,
            "trash_dir": str(trash_root), "by_category": _count_by(moved, "category")}


# ---------- 复制 / 移动 / 粘贴 ----------
def _split_sources(sources) -> list[str]:
    if isinstance(sources, str):
        return [s.strip().strip('"') for s in sources.split("|") if s.strip()]
    return [str(s).strip().strip('"') for s in (sources or []) if str(s).strip()]


def transfer(action: str, sources, dest_dir: str) -> dict:
    act = (action or "").strip().lower()
    if act not in ("copy", "move"):
        return {"ok": False, "error": "只支持 copy(复制) / move(移动)"}
    dest = _norm(dest_dir)
    if not dest:
        return {"ok": False, "error": "没给目标文件夹"}
    if is_forbidden(dest) or dest.exists() and not dest.is_dir():
        return {"ok": False, "error": "目标目录不可用或受保护"}
    srcs = _split_sources(sources)
    if not srcs:
        return {"ok": False, "error": "没给要操作的文件/文件夹"}
    done, errors, reserved = [], [], set()
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"建不了目标目录：{exc}"}
    for raw in srcs:
        src = _norm(raw)
        if not src:
            errors.append({"src": raw, "why": "路径无效"})
            continue
        if not src.exists():
            errors.append({"src": str(src), "why": "不存在"})
            continue
        if is_forbidden(src) or src == dest or src in dest.parents:
            errors.append({"src": str(src), "why": "源路径受保护或会移进自身"})
            continue
        dst = _unique_dest(dest / src.name, reserved)
        try:
            if src.is_dir():
                if act == "copy":
                    shutil.copytree(str(src), str(dst))
                else:
                    shutil.move(str(src), str(dst))
            else:
                if act == "copy":
                    shutil.copy2(str(src), str(dst))
                else:
                    shutil.move(str(src), str(dst))
            done.append({"src": str(src), "dst": str(dst)})
        except Exception as exc:  # noqa: BLE001
            errors.append({"src": str(src), "why": str(exc)})
    op_id = _write_journal(act, str(dest), done) if act == "move" and done else ""
    return {"ok": not errors, "action": act, "dest": str(dest), "done": done,
            "done_count": len(done), "errors": errors, "op_id": op_id}