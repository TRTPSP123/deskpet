"""数据快照。对应文档 13.2：更新前/导入前自动快照，防更新丢数据。"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time

from ..config import config

_BAD_REASON_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}


def _safe_reason(reason) -> str:
    """把 reason 收敛成单个安全目录名片段：去路径、清洗 Windows 非法字符、防保留名。"""
    raw = "" if reason is None else str(reason)
    # 只取最后一段，杜绝 ../ 或绝对路径逃出 backup 根目录
    base = raw.replace("\\", "/").rstrip("/").split("/")[-1] if raw.strip() else ""
    base = _BAD_REASON_CHARS.sub("_", base).strip(" ._")
    if not base:
        base = "update"
    if base.upper() in _WIN_RESERVED or base.upper().split(".")[0] in _WIN_RESERVED:
        base = f"backup_{base}"
    return base[:40]


def snapshot_data(reason: str = "update") -> str:
    """复制 deskpet.db + data/files/ 到 backup/<reason>_<时间戳>/，返回快照目录。"""
    from .. import db

    backup_root = config.data_dir.parent / "backup"
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = f"{_safe_reason(reason)}_{stamp}"
    target = backup_root / base
    n = 2
    while True:
        try:
            target.mkdir(parents=False, exist_ok=False)
            break
        except FileExistsError:
            target = backup_root / f"{base}_{n}"
            n += 1
    if config.db_path.exists():
        # 用 SQLite 在线备份而不是直接 copy2：只拷贝主库文件会漏掉已提交但还在 WAL 里的数据。
        dst = target / "deskpet.db"
        tmp_db = target / ".deskpet.db.tmp"
        try:
            with db._lock:
                src = sqlite3.connect(str(config.db_path), timeout=10)
                try:
                    out = sqlite3.connect(str(tmp_db))
                    try:
                        src.backup(out)
                    finally:
                        out.close()
                finally:
                    src.close()
            os.replace(tmp_db, dst)
        except Exception:
            try:
                tmp_db.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    files_dir = config.data_dir / "files"
    if files_dir.exists():
        shutil.copytree(files_dir, target / "files", dirs_exist_ok=True)
    return str(target)

# ---- 保留策略（2026-11-21，2026-11-22 可配置）----
# 起因：每次启动都留一份 startup_*，实测 4 天攒了 269 份 / 1.1GB。
# 磁盘不是无限的，改成"最近 N 份 + 最近 D 天每天 1 份"，其余删掉。
# 三个数都可以在设置里改（settings 的 backup.*），没设就用下面这套默认值。
_KEEP_RECENT = 10
_KEEP_DAYS = 7
_PRUNE_MIN = 30          # 少于这个数就不动，避免刚装就删


def _policy() -> dict:
    """读保留策略。settings 里没写就用默认值；写坏了也回默认，不让清理逻辑崩。"""
    p = {"keep_recent": _KEEP_RECENT, "keep_days": _KEEP_DAYS, "prune_min": _PRUNE_MIN}
    try:
        from .. import settings_store as _ss

        s = _ss.load() or {}
        for key, lo, hi in (("backup.keep_recent", 3, 200),
                            ("backup.keep_days", 1, 365),
                            ("backup.prune_min", 3, 500)):
            raw = s.get(key)
            if raw in (None, "") or isinstance(raw, bool):
                continue
            try:
                v = int(raw)
            except (TypeError, ValueError):
                continue
            p[key.split(".", 1)[1]] = max(lo, min(hi, v))
    except Exception:  # noqa: BLE001 - 策略读不到不该阻止备份
        pass
    return p


def _dir_size(p) -> int:
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def prune(reason: str = "startup", dry_run: bool = False, root=None) -> dict:
    """按保留策略清理某类快照。只清 `reason_*`，别的不动。

    root 默认是 AppData 下的 backup 目录；测试可以传临时目录。
    """
    import shutil
    from datetime import datetime

    root = root if root is not None else (config.data_dir.parent / "backup")
    pol = _policy()
    if not root.exists():
        return {"deleted": 0, "freed": 0, "kept": 0, "dry_run": dry_run, "policy": pol}
    snaps = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(reason + "_")]
    if len(snaps) <= pol["prune_min"]:
        return {"deleted": 0, "freed": 0, "kept": len(snaps), "dry_run": dry_run, "policy": pol}

    def mtime(d):
        try:
            return d.stat().st_mtime
        except OSError:
            return 0.0

    snaps.sort(key=mtime, reverse=True)
    keep = set(d.name for d in snaps[:pol["keep_recent"]])
    # 再按"每天留最新的一份"补进保留集（最近 keep_days 天）
    seen_days = set()
    for d in snaps:
        day = datetime.fromtimestamp(mtime(d)).strftime("%Y-%m-%d")
        if day not in seen_days and len(seen_days) < pol["keep_days"]:
            seen_days.add(day)
            keep.add(d.name)

    deleted = freed = failed = 0
    for d in snaps:
        if d.name in keep:
            continue
        size = _dir_size(d)
        if not dry_run:
            shutil.rmtree(d, ignore_errors=True)
            if d.exists():
                failed += 1
                continue
        deleted += 1
        freed += size
    out = {"deleted": deleted, "freed": freed, "kept": len(keep), "dry_run": dry_run, "policy": pol}
    if failed:
        out["failed"] = failed
    return out


_SNAP_RE = re.compile(r"^(.+)_\d{8}_\d{6}(?:_\d+)?$")


def prune_all(dry_run: bool = False, root=None) -> dict:
    """把每一类快照都按同一套策略过一遍，返回 {reason: 结果}。

    起因（2026-12-02）：`prune()` 只在启动时以 `"startup"` 调一次，`import_*` /
    `pre_import_*` / `before_clear_*` 这些类从创建起就没人清过——真机 backup 目录里
    11-22 的 7 份 `import_*` 一直留到 12-02（10 天，55 MB）。这里不发明新策略，
    只是把「按 reason 分组、组内套同一套策略」这件事做全，保证每一类都有上限。
    """
    root = root if root is not None else (config.data_dir.parent / "backup")
    reasons = set()
    if root.exists():
        for d in root.iterdir():
            if not d.is_dir():
                continue
            m = _SNAP_RE.match(d.name)
            if m:
                reasons.add(m.group(1))
    out = {}
    for r in sorted(reasons):
        out[r] = prune(r, dry_run=dry_run, root=root)
    return out

