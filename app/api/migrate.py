# -*- coding: utf-8 -*-
"""从别处搬记忆：把别的平台导出的对话，筛成事件（2026-11-22）。

两步，跟命令行脚本同一套判据（`scripts/import_history.py` 的 `load_any/plan/apply`）：
1. `POST /api/memory/import/preview?name=xxx.jsonl`：正文是文件原始字节 → 返回"能立几条、都长什么样"；
2. `POST /api/memory/import/apply`：把用户勾中的那几条真正写进 `episodes`（写前自动快照）。

为什么不直接收 multipart：那要额外装 `python-multipart`，而这里只需要原始字节 + 文件名，
少一个依赖就少一处打包事故。文件落到临时目录，用完即删。
"""
from __future__ import annotations

import importlib.util
import tempfile
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from ..core.http_limits import read_request_limited

router = APIRouter()

# K631：记忆导入预览 / CSV 导入的硬上限
MAX_IMPORT_PREVIEW_BYTES = 80 * 1024 * 1024
MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_CSV_ROWS = 20000

def _mod():
    from ..memory import importing

    return importing


def _plan_from_bytes(data: bytes, name: str, limit: int = 200, since: int = 0) -> dict:
    suffix = Path(name or "upload.jsonl").suffix.lower() or ".jsonl"
    if suffix not in (".jsonl", ".json", ".txt", ".zstd"):
        raise HTTPException(status_code=400, detail="只认 .jsonl / .json / .txt / .zstd")
    mod = _mod()
    tmp = Path(tempfile.mkdtemp(prefix="dp-import-")) / ("upload" + suffix)
    tmp.write_bytes(data)
    try:
        items = mod.load_any(str(tmp))
        cands = mod.plan(items, limit=limit)
    finally:
        try:
            tmp.unlink()
            tmp.parent.rmdir()
        except Exception:  # noqa: BLE001
            pass
    people = sum(1 for i in items if (i.get("role") == "user"))
    # #6 时间范围：老底本里翻三年前的碎事没意义，用户可以只搬"最近多久的"。
    # since<=0 表示不限；没有时间的条目在限定时一律保留（宁可多一条，也别把不带到时间的旧格式全丢了）。
    dropped = 0
    if since and since > 0:
        kept = []
        for c in cands:
            when = int(c.get("when") or 0)
            if when and when < since:
                dropped += 1
                continue
            kept.append(c)
        cands = kept
    # #5 预览按时间倒序：最近说的话排前面，一眼看到"最后聊的是什么"
    cands.sort(key=lambda c: int(c.get("when") or 0), reverse=True)
    return {"messages": len(items), "user_messages": people,
            "candidates": cands, "dropped_by_range": dropped}


@router.post("/api/memory/import/preview")
async def preview(request: Request, name: str = "upload.jsonl", since: int = 0) -> dict:
    # K631：分块读取，超 80MB 立刻停，不再先整包读进内存再判断。
    try:
        data = await read_request_limited(request, MAX_IMPORT_PREVIEW_BYTES, "文件")
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的")
    try:
        out = _plan_from_bytes(data, name, since=since)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"读不懂这个文件：{type(e).__name__}: {e}")
    out["file"] = name
    return out


class ApplyIn(BaseModel):
    texts: list[str] = []


@router.post("/api/memory/import/apply")
def apply(req: ApplyIn) -> dict:
    want = [t.strip() for t in (req.texts or []) if t and t.strip()]
    if not want:
        # 一条都没勾不是错误，别用 400 吓人
        return {"created": 0, "skipped": 0, "note": "一条都没选"}
    mod = _mod()
    from .. import db

    conn = db.get_conn()
    rows = conn.execute("SELECT what FROM episodes WHERE status='active'").fetchall()
    have = {r[0] for r in rows}

    cands = []
    # #7：跳过也要说清为什么——分别计数，别再只回一个"跳过 N"
    why = {"duplicate": 0, "instruction": 0, "weak": 0}
    for t in want[:200]:
        if t in have:
            why["duplicate"] += 1
            continue
        # 客户端传什么都再校验一次：宁可少导，不把指令句塞进记忆
        if mod.looks_like_instruction(t):
            why["instruction"] += 1
            continue
        tag = ""
        try:
            from ..memory.tags import tag_of

            tag = tag_of(t) or ""
        except Exception:  # noqa: BLE001
            tag = ""
        from ..memory.anchor import has_anchor
        from ..memory.episode import _is_preference

        pref = False
        try:
            pref = _is_preference(t)
        except Exception:  # noqa: BLE001
            pref = False
        if not (pref or has_anchor(t)):
            why["weak"] += 1
            continue
        cands.append({"text": t, "when": int(time.time() * 1000), "tag": tag,
                      "kind": "preference" if pref else "anchor",
                      "salience": 0.72 if pref else 0.8})
    if not cands:
        return {"created": 0, "skipped": len(want), "why": why,
                "note": "都已在记忆里，或不像值得记的事"}
    # #15 搬家前先拍快照：写进别人的记忆之前，先留个能退回去的点。
    # 快照失败不拦着导入（不然一个只读目录就能让人搬不了家），但必须如实告诉用户有没有备份。
    backed = False
    try:
        mod.snapshot()
        backed = True
    except Exception:  # noqa: BLE001
        pass
    created, skipped = mod.apply(cands, source="import")
    return {"created": created, "skipped": skipped + (len(want) - len(cands)),
            "why": why, "backed_up": backed}

# ---------------- 一键搬家：接对方底本（2026-11-22） ----------------

@router.get("/api/memory/migrate/detect")
def migrate_detect(dir: str = "") -> dict:
    """先替用户找：他平台把底本放哪了。找到就一个按钮，找不到再让他指。"""
    try:
        from ..memory import migrate_db

        return migrate_db.detect(extra_dir=dir)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"检测失败：{type(e).__name__}: {e}")


class MigrateIn(BaseModel):
    path: str
    title: str = ""


@router.post("/api/memory/migrate/import")
def migrate_import(req: MigrateIn) -> dict:
    """把对方底本整个接进来（只搬对话，画像我们自己的流水线会重新长）。"""
    try:
        from ..memory import migrate_db

        r = migrate_db.import_db(req.path, title=req.title)
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error") or "搬不了这个库")
        return r
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"搬家失败：{type(e).__name__}: {e}")

@router.post("/api/memory/migrate/pet")
def migrate_pet(payload: dict = Body(default={})) -> dict:
    """一键搬家：接大肥鱼 dsh-pet/memory.json（正文流水 → 我们的 messages）。

    不传 path 就按本机默认位置找；全程只读原件，不写回 ~/.dsh。
    """
    from ..memory import migrate_db as mdb   # 底本/大肥鱼这几个函数在 migrate_db，不在 importing
    path = str((payload or {}).get("path") or "")
    if not path:
        path = str(mdb.pet_memory_path())
    if not Path(path).is_file():
        raise HTTPException(status_code=404, detail="没找到 memory.json（可以先在设置里手动选路径）")
    out = mdb.import_pet_memory(path)
    if not out.get("ok"):
        raise HTTPException(status_code=400, detail=str(out.get("error") or "搬不了这个文件"))
    return out

@router.post("/api/memory/migrate/sessions")
def migrate_sessions(body: dict = Body(default_factory=dict)):
    """兜底搬家：把 ~/.dsh/sessions 里的旧会话也搬进来（只读，不动 ~/.dsh）。"""
    from ..memory import migrate_db as mdb

    try:
        out = mdb.import_sessions(str(body.get("dir") or ""))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"搬不了这些会话：{exc}")
    return out

# ---- #30 / #31：记忆 CSV 导出与导入（给"想自己拿走的用户"一条路） ----

_CSV_HEAD = "when,what,tag,salience,status,source_ids"


def _csv_escape(v) -> str:
    t = "" if v is None else str(v)
    if any(ch in t for ch in ',"\n\r'):
        t = '"' + t.replace('"', '""') + '"'
    return t


@router.get("/api/memory/export.csv")
def export_csv():
    """把 active 事件导成 CSV。只读，不改库。"""
    from .. import db
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT rowid AS rid, when_time, what, tag, salience, status, source_ids "
        "FROM episodes WHERE status='active' ORDER BY when_time DESC"
    ).fetchall()
    lines = [_CSV_HEAD]
    for r in rows:
        when = int(r["when_time"] or 0)
        iso = ""
        if when > 0:
            import datetime as _dt
            iso = _dt.datetime.fromtimestamp(when / 1000).strftime("%Y-%m-%d %H:%M")
        lines.append(",".join(_csv_escape(x) for x in (
            iso, r["what"], r["tag"] or "", r["salience"], r["status"], r["source_ids"] or "")))
    body = "\n".join(lines) + "\n"
    from fastapi.responses import Response
    return Response(content=body.encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="deskpet-memory.csv"'})


class CsvIn(BaseModel):
    text: str = ""


@router.post("/api/memory/import/csv")
def import_csv(req: CsvIn):
    """从导出的 CSV 搬回来：按 what 去重，写入 source_ids='csv'。

    K631：加 db._lock 串行整段导入并保证出错回滚；限制文本大小与行数；
    salience 校验有限值并夹紧到 0..1，坏值不再把 NaN/inf 写进库。
    """
    import csv as _csv
    import io as _io
    import math as _math
    from .. import db
    text = (req.text or "").lstrip("\ufeff")
    if not text.strip():
        raise HTTPException(status_code=400, detail="内容为空")
    if len(text.encode("utf-8")) > MAX_CSV_BYTES:
        raise HTTPException(status_code=413, detail=f"CSV 太大（上限 {MAX_CSV_BYTES // (1024 * 1024)}MB）")
    reader = _csv.DictReader(_io.StringIO(text))
    conn = db.get_conn()
    wrote = skipped = 0
    with db._lock:
        try:
            for row_no, row in enumerate(reader, 1):
                if row_no > MAX_CSV_ROWS:
                    raise HTTPException(status_code=413, detail=f"CSV 行数太多（上限 {MAX_CSV_ROWS} 行）")
                what = (row.get("what") or "").strip()
                if not what:
                    continue
                exists = conn.execute(
                    "SELECT 1 FROM episodes WHERE what=? AND status='active' LIMIT 1", (what,)).fetchone()
                if exists:
                    skipped += 1
                    continue
                when = 0
                iso = (row.get("when") or "").strip()
                if iso:
                    import datetime as _dt
                    try:
                        when = int(_dt.datetime.strptime(iso, "%Y-%m-%d %H:%M").timestamp() * 1000)
                    except Exception:  # noqa: BLE001
                        when = 0
                if not when:
                    import time as _time
                    when = int(_time.time() * 1000)
                try:
                    sal = float(row.get("salience") or 0.8)
                except Exception:  # noqa: BLE001
                    sal = 0.8
                if not _math.isfinite(sal):
                    sal = 0.8
                sal = max(0.0, min(1.0, sal))
                conn.execute(
                    "INSERT INTO episodes (session_id, when_time, what, tag, salience, status, source_ids, created_at) "
                    "VALUES (?,?,?,?,?, 'active', ?, ?)",
                    ("default", when, what, (row.get("tag") or ""), sal, "csv", when),
                )
                wrote += 1
            conn.commit()
            total = conn.execute("SELECT COUNT(*) FROM episodes WHERE status='active'").fetchone()[0]
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
    return {"ok": True, "written": wrote, "skipped": skipped, "active_total": total}
