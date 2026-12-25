"""记忆管理接口：删除 / 导出 / 导入。对应文档第 10 节 + 13.4。"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import asyncio
import io
import json
import os
import shutil
import sqlite3
import time
import uuid
import zipfile

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from .. import db
from ..config import config
from ..memory import deletion

router = APIRouter()


def _local_only(request: Request, action: str) -> None:
    """删除/导入/导出整库只允许电脑本机；配对的手机不能远程清库。"""
    from ..core import pairing
    host = request.client.host if request and request.client else ""
    if not pairing.is_local_request(host, request.headers):
        raise HTTPException(status_code=403, detail=f"{action}只能在电脑本机操作")

@router.get("/api/memory/episodes/search")
def episodes_search(q: str = "", limit: int = 20) -> dict:
    """按关键词找事件（#27）。走 FTS 索引，索引不可用时退回 LIKE。"""
    from ..memory import episode as _ep

    q = (q or "").strip()
    if not q:
        return {"query": "", "items": [], "reason": "关键词为空"}
    try:
        items = _ep.search_episodes(q, limit=max(1, min(50, int(limit))))
    except Exception as e:  # noqa: BLE001
        return {"query": q, "items": [], "reason": "搜索失败：%s" % type(e).__name__}
    return {
        "query": q,
        "items": [
            {"id": it.get("id"), "what": it.get("what"), "tag": it.get("tag"),
             "salience": it.get("salience"), "when": it.get("when_time"),
             "zone": it.get("zone")}
            for it in items
        ],
        "reason": "",
    }



class DeletePreviewIn(BaseModel):
    session_id: str
    query: str


class DeleteConfirmIn(BaseModel):
    session_id: str
    message_ids: list[str]
    hard: bool = False


class NodePreviewIn(BaseModel):
    node_id: str
    kind: str = "episode"


class NodeDeleteIn(BaseModel):
    node_id: str
    kind: str = "episode"
    hard: bool = True


@router.get("/api/memory/search")
def search_memory(q: str = "", limit: int = 20) -> dict:
    """按词搜自己说过/它说过的话（#48）。

    走 FTS5 的 messages_fts；只搜正常状态的消息，被删/静音的不返回。
    q 少于 2 个字直接返回空——一个字的查询等于全表扫，没意义。
    """
    q = (q or "").strip()
    if len(q) < 2:
        return {"query": q, "hits": []}
    limit = max(1, min(int(limit or 20), 50))
    try:
        rows = db.get_conn().execute(
            "SELECT m.id, m.seq, m.session_id, m.role, m.content, m.time "
            "FROM messages_fts f JOIN messages m ON m.id = f.message_id "
            "WHERE messages_fts MATCH ? AND m.status = 'normal' "
            "ORDER BY m.time DESC LIMIT ?",
            (q, limit),
        ).fetchall()
    except Exception as _exc:
        _log_exc("memory.search", _exc)
        return {"query": q, "hits": [], "error": "搜索暂时不可用"}
    return {"query": q, "hits": [dict(r) for r in rows]}


@router.get("/api/memory/why")
def memory_why(request: Request, q: str = "", session_id: str = "",
               depth: str = "shallow") -> dict:
    """召回诊断：说明这一轮为什么想起某条记忆。

    只给本机调试/排查用，不进入正常对话提示词，也不改变召回顺序。
    返回 windows/episodes/summaries 的分数、命中词和原因。
    """
    _local_only(request, "查看召回诊断")
    q = (q or "").strip()
    if len(q) < 2:
        return {"query": q, "session_id": session_id, "error": "查询至少 2 个字"}
    depth = "deep" if str(depth).lower() == "deep" else "shallow"
    if not session_id:
        row = db.get_conn().execute(
            "SELECT id FROM sessions ORDER BY last_active_at DESC LIMIT 1"
        ).fetchone()
        session_id = row["id"] if row else ""
    if not session_id:
        return {"query": q, "session_id": "", "error": "还没有会话"}
    from ..memory import retrieve

    try:
        ctx = retrieve.retrieve_context(session_id, q, depth=depth, explain=True)
    except Exception as _exc:
        _log_exc("memory.why", _exc)
        return {"query": q, "session_id": session_id, "error": "诊断暂时不可用"}
    return {
        "query": q,
        "session_id": session_id,
        "depth": depth,
        "counts": {
            "windows": len(ctx.get("windows") or []),
            "episodes": len(ctx.get("episodes") or []),
            "summaries": len(ctx.get("summaries") or []),
        },
        "debug": ctx.get("debug") or {},
    }


@router.post("/api/memory/delete/preview")
def delete_preview(req: DeletePreviewIn, request: Request) -> dict:
    _local_only(request, "删除记忆")
    return deletion.preview_delete(req.session_id, req.query)


@router.post("/api/memory/delete/confirm")
def delete_confirm(req: DeleteConfirmIn, request: Request) -> dict:
    _local_only(request, "删除记忆")
    return deletion.confirm_delete(req.session_id, req.message_ids, req.hard)


@router.post("/api/memory/node/preview")
def node_preview(req: NodePreviewIn, request: Request) -> dict:
    """删之前先看清楚：这个节点背后是哪几句话，有没有带音频。

    星图上点一颗星说"让它忘掉"，用户有权利先看见到底要删掉什么。
    """
    _local_only(request, "删除记忆")
    info = deletion.resolve_node(req.node_id, req.kind)
    ids = info["ids"]
    if not ids:
        return {
            "node_id": req.node_id,
            "kind": req.kind,
            "count": 0,
            "has_audio": 0,
            "missing": info["missing"],
            "items": [],
        }
    conn = db.get_conn()
    marks = ",".join("?" for _ in ids)
    try:
        rows = conn.execute(
            f"SELECT id, seq, role, content, time, audio FROM messages WHERE id IN ({marks}) ORDER BY time ASC",
            list(ids),
        ).fetchall()
    except Exception:
        rows = []
    items = []
    audio_count = 0
    for r in rows:
        try:
            has_audio = bool((r["audio"] or "").strip())
        except Exception:
            has_audio = False
        if has_audio:
            audio_count += 1
        items.append(
            {
                "message_id": r["id"],
                "seq": r["seq"],
                "role": r["role"],
                "content": (r["content"] or "")[:60],
                "time": r["time"],
                "has_audio": has_audio,
            }
        )
    return {
        "node_id": req.node_id,
        "kind": req.kind,
        "count": len(items),
        "has_audio": audio_count,
        "missing": info["missing"],
        "items": items,
    }


@router.post("/api/memory/delete/node")
def delete_node(req: NodeDeleteIn, request: Request) -> dict:
    """删掉一个记忆节点（星图上的一颗星、日记的一条），连同它背后的原话和音频。"""
    _local_only(request, "删除记忆")
    return deletion.delete_by_node(req.node_id, req.kind, hard=req.hard)


@router.get("/api/memory/export")
def export_memory(request: Request) -> Response:
    """导出记忆包：manifest.json + deskpet.db + persona/。"""
    _local_only(request, "导出记忆包")
    # K630：WAL 模式下直接 zf.write(config.db_path) 会漏掉还在 -wal 里的最新写入；
    # 先用 SQLite 在线 backup 出一份一致副本再打包，临时文件无论成败都删掉。
    tmp_db = None
    config.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        if config.db_path.exists():
            tmp_db = config.data_dir / f".export-memory-{uuid.uuid4().hex}.db"
            with db._lock:
                src = db.get_conn()
                dst = sqlite3.connect(str(tmp_db))
                try:
                    src.backup(dst)
                    dst.commit()
                finally:
                    dst.close()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            manifest = {"version": "2.0", "exported_at": int(time.time() * 1000)}
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            if tmp_db is not None:
                zf.write(tmp_db, "deskpet.db")
            persona_dir = config.persona_default.parent
            for p in persona_dir.glob("*.md"):
                zf.write(p, f"persona/{p.name}")
        buf.seek(0)
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": "attachment; filename=deskpet-memory.zip"},
        )
    finally:
        if tmp_db is not None:
            try:
                tmp_db.unlink(missing_ok=True)
            except Exception:
                pass


MAX_IMPORT_BYTES = 300 * 1024 * 1024
MAX_IMPORT_DB_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
_REQUIRED_IMPORT_TABLES = {"messages", "sessions"}


def _validate_import_zip(zf: zipfile.ZipFile):
    """校验记忆包并返回解压到临时路径的 db（调用方负责清理）。

    K630：原来只看 zip 里有没有这两个文件名，垃圾 db/坏 manifest 也会被放到
    pending 并在重启时直接替换主库。现在必须：manifest 是合法 JSON 对象、
    deskpet.db 能被 SQLite 打开且通过 quick_check、含核心表、大小受限。
    """
    names = set(zf.namelist())
    if "manifest.json" not in names or "deskpet.db" not in names:
        raise HTTPException(status_code=400, detail="记忆包缺少 manifest.json 或 deskpet.db")
    try:
        minfo = zf.getinfo("manifest.json")
        if minfo.file_size > MAX_MANIFEST_BYTES:
            raise HTTPException(status_code=400, detail="manifest.json 过大")
        info = zf.getinfo("deskpet.db")
        if info.file_size > MAX_IMPORT_DB_BYTES:
            raise HTTPException(status_code=400, detail="记忆包里的数据库太大，已拒绝导入")
        # 不直接 zf.read(manifest)：zip 头里的 file_size 可以伪造，按启动前上限流式读，
        # 超一个字节就停，避免小压缩包解压出几百 MB 把内存打爆。
        with zf.open("manifest.json") as mf:
            raw_manifest = mf.read(MAX_MANIFEST_BYTES + 1)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="记忆包内容读取失败")
    if len(raw_manifest) > MAX_MANIFEST_BYTES:
        raise HTTPException(status_code=400, detail="manifest.json 过大")
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="manifest.json 不是合法 JSON")
    if not isinstance(manifest, dict):
        raise HTTPException(status_code=400, detail="manifest.json 格式不正确")

    config.data_dir.mkdir(parents=True, exist_ok=True)
    tmp_db = config.data_dir / f".import-check-{uuid.uuid4().hex}.db"
    try:
        total = 0
        with zf.open("deskpet.db") as src, open(tmp_db, "wb") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMPORT_DB_BYTES:
                    raise HTTPException(status_code=400, detail="记忆包里的数据库太大，已拒绝导入")
                dst.write(chunk)
        try:
            conn = sqlite3.connect(str(tmp_db))
            try:
                qc = conn.execute("PRAGMA quick_check").fetchone()
                if not qc or str(qc[0]).lower() != "ok":
                    raise HTTPException(status_code=400, detail="deskpet.db 已损坏，无法导入")
                tables = {
                    str(r[0]) for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if not _REQUIRED_IMPORT_TABLES.issubset(tables):
                    raise HTTPException(
                        status_code=400, detail="deskpet.db 缺少核心数据表（messages/sessions）")
            finally:
                conn.close()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail=f"deskpet.db 不是有效的 SQLite 记忆库：{type(exc).__name__}") from exc
    except Exception:
        try:
            tmp_db.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return tmp_db


def _validate_import_path(path) -> Path:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="不是有效的记忆包 zip")
    with zf:
        return _validate_import_zip(zf)


@router.post("/api/memory/import")
async def import_memory(request: Request, file: UploadFile = File(...)) -> dict:
    """导入记忆包：校验 manifest/数据库 → 快照当前数据 → 落待导入目录，重启后生效。"""
    _local_only(request, "导入记忆包")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    tmp_zip = config.data_dir / f".import-upload-{uuid.uuid4().hex}.zip"
    tmp_db = None
    try:
        # 分块落临时文件：以前 file.read(300MB+1) 一次性读进内存，大包会直接顶高内存。
        total = 0
        with open(tmp_zip, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMPORT_BYTES:
                    raise HTTPException(status_code=413, detail="记忆包过大")
                out.write(chunk)

        # 解压/查库是阻塞操作，放线程池里跑，别把整个服务的事件循环卡住。
        tmp_db = await asyncio.to_thread(_validate_import_path, tmp_zip)
        try:
            # 快照当前数据到 backup（导入前防丢数据）；快照失败则中止，不动现有 pending
            from ..core import backup
            try:
                backup.snapshot_data("pre_import")
            except Exception as exc:
                raise HTTPException(
                    status_code=500, detail=f"导入前自动快照失败，已中止：{type(exc).__name__}") from exc

            # 校验通过后才原子替换待导入 db，避免坏包覆盖之前排队的好包
            pending = config.data_dir / "import"
            pending.mkdir(parents=True, exist_ok=True)
            os.replace(tmp_db, pending / "deskpet.db")
            tmp_db = None
        finally:
            if tmp_db is not None:
                try:
                    tmp_db.unlink(missing_ok=True)
                except Exception:
                    pass
    finally:
        try:
            tmp_zip.unlink(missing_ok=True)
        except Exception:
            pass

    return {"ok": True, "msg": "记忆包已就绪，重启服务后生效", "backup": "pre_import 快照已存 backup/ 目录"}


@router.get("/api/memory/timeline")
def timeline(tag: str = "", limit: int = 30) -> dict:
    """按标签翻时间线（2026-11-19，记忆层 v3）。

    回忆的入口是「那本书」「那个人」「那趟出差」，不是「去年三月」——
    所以这里按标签查，时间只负责排序（近的在前）。
    标签留空就返回所有标签的计数，当成"抽屉目录"。
    """
    from ..memory.tags import all_tags
    conn = db.get_conn()

    if not tag:
        rows = conn.execute(
            "SELECT tag, COUNT(*) c FROM episodes WHERE status='active' AND tag!='' "
            "GROUP BY tag ORDER BY c DESC"
        ).fetchall()
        return {"tags": [{"tag": r["tag"], "count": r["c"]} for r in rows],
                "all_tags": all_tags()}

    # 注意：episodes.id 有大量 NULL（写入路径只给 rowid），所以这里统一用 rowid 当 id 返回，
    # 否则前端拿到的 id 是 null，点开详情/以后做"从这条删掉"都会失准。
    # K630：负数 LIMIT 在 SQLite 里等价于 LIMIT -1（返回整表），统一夹紧。
    limit = max(1, min(int(limit or 30), 200))
    rows = conn.execute(
        "SELECT rowid AS rid, what, tag, when_time, salience, source_ids FROM episodes "
        "WHERE status='active' AND tag=? ORDER BY when_time DESC LIMIT ?",
        (tag, limit),
    ).fetchall()
    return {
        "tag": tag,
        "items": [
            {"id": r["rid"], "what": r["what"], "when": r["when_time"],
             "salience": r["salience"],
             "source": (r["source_ids"] or ""),
             "imported": (r["source_ids"] or "") == "import"}
            for r in rows
        ],
    }


@router.get("/api/memory/changes")
def changes(limit: int = 20) -> dict:
    """画像变更记录（慢变量）。他问"我变了吗"时前端也能翻。"""
    conn = db.get_conn()
    limit = max(1, min(int(limit or 20), 200))
    rows = conn.execute(
        "SELECT category, old_value, new_value, said_at FROM profile_changes "
        "ORDER BY said_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return {"items": [dict(r) for r in rows]}


class GapFocusIn(BaseModel):
    cat: str = ""
    facet: str = ""


@router.post("/api/memory/gap/focus")
def gap_focus(req: GapFocusIn) -> dict:
    """把某个空缺标成"下次可以聊这个"。

    只写一个设置项，不改任何记忆；清空就传空 facet。
    """
    from .. import settings_store

    if not req.facet:
        settings_store.set("proactive.focus_gap", "")
        return {"ok": True, "focus": ""}
    val = f"{req.cat}|{req.facet}"
    settings_store.set("proactive.focus_gap", val)
    return {"ok": True, "focus": val}


@router.get("/api/memory/message/{msg_id}")
def get_message(msg_id: str) -> dict:
    """按 id 取一条原话（给事件卡片的"看原话"用，只读）。"""
    row = db.get_conn().execute(
        "SELECT id, session_id, seq, role, content, time, status FROM messages "
        "WHERE id=? AND status='normal'",
        (msg_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "没有这条消息")
    return {
        "id": row["id"], "session": row["session_id"] or "", "seq": row["seq"],
        "role": row["role"] or "", "content": row["content"] or "",
        "time": row["time"], "status": row["status"] or "",
    }


@router.get("/api/memory/stats/tags")
def stats_tags() -> dict:
    """按标签统计记了多少事（只算 active），给"我这半年都记了什么"这种问题用。

    星图自己也能数，但那是把 400 条事件扔到前端再数；这个接口直接给聚合结果，
    省得每次点开标签都要前端重算一遍。
    """
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT tag, zone, COUNT(*) AS n FROM episodes "
        "WHERE status='active' AND tag!='' GROUP BY tag, zone"
    ).fetchall()
    buckets: dict[str, dict] = {}
    for r in rows:
        tag = (r["tag"] or "").strip()
        if not tag:
            continue
        item = buckets.setdefault(tag, {"tag": tag, "count": 0, "hot": 0, "cold": 0, "frozen": 0})
        n = int(r["n"] or 0)
        item["count"] += n
        zone = (r["zone"] or "hot").strip()
        if zone == "cold":
            item["cold"] += n
        elif zone == "frozen":
            item["frozen"] += n
        else:
            item["hot"] += n
    items = sorted(buckets.values(), key=lambda x: (-x["count"], x["tag"]))
    return {"total": sum(i["count"] for i in items), "items": items}


@router.get("/api/memory/galaxy")
def galaxy(limit: int = 400) -> dict:
    """记忆星图的全部原料：事件 + 画像 + 标签目录。

    数据分两种来源（只读，不动库）：
      · episodes 里已经有「标签 + 时间」的真实事件 → 直接用；
      · 还没攒够（老版本没跑抽取、或只有测试残留）→ 从历史消息里
        用受控词表 tag_of() 现算一份出来，让星图先有真实的星空。
    返回值里 `source` 说明这批是从哪来的，前端照实写。
    """
    from ..memory.tags import all_tags, tag_of

    conn = db.get_conn()
    prof_rows = conn.execute(
        "SELECT rowid AS pid, category, facet, value, detail_level, confidence, source_seq "
        "FROM user_profile WHERE status='active' ORDER BY category, facet"
    ).fetchall()
    profile = [
        {
            "category": r["category"] or "", "facet": r["facet"] or "",
            "value": r["value"] or "", "level": r["detail_level"] or 1,
            "confidence": r["confidence"] if r["confidence"] is not None else 0.5,
            "pid": r["pid"],
            "seq": r["source_seq"] or 0,
        }
        for r in prof_rows
    ]

    ep = conn.execute(
        "SELECT rowid AS rid, what, tag, when_time, salience, zone, unfinished, "
        "       session_id, source_ids, confidence, facets "
        "FROM episodes WHERE status='active' AND tag!='' AND when_time IS NOT NULL "
        "      AND what NOT LIKE '记忆%' "
        "ORDER BY when_time ASC LIMIT ?",
        (max(1, min(2000, limit)),),
    ).fetchall()

    def _evidence(raw) -> list:
        """把 source_ids 拆成 id 列表。

        历史数据里这个字段有三种写法：JSON 数组、"a,b" 逗号串、空。
        这里只做"能拆就拆"，拆不出来就当没有依据——不猜。
        """
        if not raw:
            return []
        if isinstance(raw, (list, tuple)):
            return [str(x) for x in raw if str(x).strip()]
        text = str(raw).strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                data = json.loads(text)
                return [str(x) for x in data if str(x).strip()]
            except Exception:  # noqa: BLE001 - 拆不出来就当中没有
                return []
        return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]

    def _pack(rows):
        def _anchor_of(row):
            try:
                from ..memory import experience
                return bool(experience.anchor_of(dict(row)))
            except Exception:
                return False
        return [
            {
                "id": r["rid"], "what": r["what"] or "", "tag": r["tag"] or "",
                "when": r["when_time"],
                "salience": r["salience"] if r["salience"] is not None else 0.5,
                "zone": r["zone"] or "hot", "pending": bool(r["unfinished"]),
                "confidence": r["confidence"] if r["confidence"] is not None else 0.5,
                "source": (r["source_ids"] or ""),
                "imported": (r["source_ids"] or "") == "import",
                "session": r["session_id"] or "", "sources": r["source_ids"] or "",
                "evidence": _evidence(r["source_ids"]),
                "anchor": bool(_anchor_of(dict(r))),
            }
            for r in rows
        ]

    real_events = _pack(ep)          # 真正抽取出来的"事"
    events = list(real_events)
    source = "episodes"

    if len(events) < 30:
        rows = conn.execute(
            "SELECT id, content, time, session_id FROM messages "
            "WHERE role='user' AND status='normal' AND content!='' AND time IS NOT NULL "
            "ORDER BY time DESC LIMIT 4000"
        ).fetchall()
        built = []
        for r in rows:
            text = (r["content"] or "").strip()
            if not text:
                continue
            tag = tag_of(text)
            if not tag:
                continue
            built.append({
                "id": r["id"], "what": text[:60], "tag": tag, "when": r["time"],
                "salience": 0.58, "zone": "hot", "pending": False,
                "confidence": 0.7, "session": r["session_id"] or "", "sources": "",
                "evidence": [r["id"]],
            })
        built.reverse()
        if built:
            events = built[-max(1, min(600, limit)):]
            source = "messages"

    # 它还没问过的东西：给星图一句"下次可以往这儿聊"
    try:
        from ..memory import user_profile as _up

        gaps = [{"cat": c, "facet": f, "hint": h} for c, f, h in _up.gaps(8)]
    except Exception:
        gaps = []

    # 记忆线程：让"几十件事并成几条线"可见，而不是只存在于检索内部
    try:
        th_rows = conn.execute(
            "SELECT label, size, summary, first_time, last_time, summary_mode "
            "FROM memory_threads WHERE status='active' "
            "ORDER BY size DESC, last_time DESC LIMIT 30"
        ).fetchall()
        threads = [
            {"label": r["label"] or "", "size": int(r["size"] or 0),
             "summary": r["summary"] or "", "first": r["first_time"] or 0,
             "last": r["last_time"] or 0, "mode": r["summary_mode"] or "auto"}
            for r in th_rows
        ]
        folded = conn.execute(
            "SELECT COUNT(*) c FROM episode_threads et JOIN memory_threads t "
            "ON t.id=et.thread_id WHERE t.status='active'"
        ).fetchone()["c"]
    except Exception:
        threads, folded = [], 0

    return {
        "events": events,
        "real": real_events,
        "profile": profile,
        "tags": all_tags(),
        "source": source,
        "gaps": gaps,
        "threads": threads,
        "thread_folded": folded,
    }


def _latest_session() -> str:
    try:
        row = db.get_conn().execute(
            """SELECT s.id,
                      (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id AND m.status = 'normal') AS n
                 FROM sessions s
               WHERE s.id NOT LIKE 't-%'
                ORDER BY n DESC, s.last_active_at DESC
                LIMIT 1"""
        ).fetchone()
        if row:
            return row["id"]
        row = db.get_conn().execute(
            "SELECT id FROM sessions ORDER BY last_active_at DESC LIMIT 1"
        ).fetchone()
        return row["id"] if row else ""
    except Exception:
        return ""


@router.get("/api/memory/diary")
def diary(date: str = "", session_id: str = "") -> dict:
    """这一天的本子：私人随手记，当天生成一次后冻结只读。

    - 素材只来自当天 episodes + 当天用户说过的话；
    - 没素材也写，写短一点；
    - 需要模型时用一次 chat()，没有可用模型就退回规则成文。
    """
    from ..memory import diary as _diary
    sid = session_id or _latest_session()
    try:
        return _diary.build(sid, date or None)
    except Exception as exc:  # 日记是锦上添花，不能拖垮星图
        return {"date": date, "empty": True, "text": "", "paragraphs": [],
                "events": [], "error": f"{type(exc).__name__}: {exc}"}


class DiaryTearIn(BaseModel):
    day: str
    session_id: str = ""
    with_messages: bool = False


@router.post("/api/memory/diary/tear")
def diary_tear(req: DiaryTearIn, request: Request) -> dict:
    """撕掉这一页（2026-12-16）：日记本里的删除权入口。

    默认只删日记本身并立墓碑，这一天不会再被重写；把「写进这页的原话」
    也一起删掉要用户显式勾选（with_messages=true），带语音的连音频一起清。
    """
    _local_only(request, "删除日记")
    sid = (req.session_id or "").strip() or _latest_session()
    return deletion.delete_diary(sid, req.day, with_messages=bool(req.with_messages))


@router.get("/api/memory/diary/index")
def diary_index(limit: int = 120) -> dict:
    """目录：写过的那几天（日期倒序）+ 标题。"""
    try:
        rows = db.get_conn().execute(
            """SELECT day, title, text, LENGTH(text) AS n
                 FROM diaries
                WHERE text IS NOT NULL AND text != ''
                ORDER BY day DESC LIMIT ?""",
            (max(1, min(365, limit)),),
        ).fetchall()
        from ..memory import diary as _diary
        items = []
        for r in rows:
            title = (r["title"] or "").strip()
            if not title:
                # 目录里缺标题就先用规则起一个（不烧模型），点开那页时若已有更好标题会被覆盖
                title = _diary._title_rule(r["text"] or "", [])
                try:
                    _diary._set_title_by_day(r["day"], title)
                except Exception as _exc:  # 留痕，不再静默
                    _log_exc('memory.py.L321', _exc)
            items.append({"day": r["day"], "title": title, "chars": r["n"]})
        return {"items": items}
    except Exception as exc:
        return {"items": [], "error": f"{type(exc).__name__}: {exc}"}


@router.get("/api/memory/mood/calendar")
def mood_calendar(month: str = "") -> dict:
    """心情日历（J6）：某个月每天按聊天情绪词汇总的颜色 + 已写日记的天。只读本地。"""
    from ..memory import mood_calendar as _mc
    try:
        return _mc.calendar(month)
    except Exception as exc:
        return {"month": month, "days": {}, "diaries": {}, "labels": {},
                "error": f"{type(exc).__name__}: {exc}"}


@router.get("/api/memory/then")
def memory_then(day: str = "", years: int = 10) -> dict:
    """往年今天（J7）：往年同月同日的事件 / 日记 / 原话；只在用户点开时读，不主动提醒。"""
    from ..memory import then_day as _td
    try:
        return _td.then_today(day, years=years)
    except Exception as exc:
        return {"day": day, "items": [], "count": 0, "error": f"{type(exc).__name__}: {exc}"}


class MarkIn(BaseModel):
    day: str
    start: int
    end: int
    snippet: str = ""
    color: str = "gold"
    note: str = ""


@router.get("/api/memory/diary/marks")
def diary_marks(day: str) -> dict:
    try:
        rows = db.get_conn().execute(
            """SELECT id, start_off, end_off, snippet, color, note, created_at
                 FROM diary_marks WHERE day = ? ORDER BY start_off ASC""",
            (day,),
        ).fetchall()
        return {"day": day, "marks": [
            {"id": r["id"], "start": r["start_off"], "end": r["end_off"],
             "snippet": r["snippet"], "color": r["color"], "note": r["note"]}
            for r in rows
        ]}
    except Exception as exc:
        return {"day": day, "marks": [], "error": f"{type(exc).__name__}: {exc}"}


@router.post("/api/memory/diary/mark")
def diary_mark_add(mk: MarkIn) -> dict:
    import datetime as _dt
    import time as _t
    import uuid

    # day 是日记本的主键维度、start/end 会按字符偏移拿去切片；非法值一旦落库就会
    # 让批注挂到不存在的日子，或把超长范围写进目录。这里按真实日期和合理区间拦。
    try:
        _dt.date.fromisoformat(str(mk.day or ""))
    except ValueError:
        return {"ok": False, "error": "day 必须是 YYYY-MM-DD 的真实日期"}
    if mk.start < 0 or mk.end <= mk.start:
        return {"ok": False, "error": "range"}
    if mk.end - mk.start > 20000:
        return {"ok": False, "error": "range too large"}
    mid = uuid.uuid4().hex[:16]
    try:
        conn = db.get_conn()
        with db._lock:
            conn.execute(
                """INSERT INTO diary_marks(id, day, start_off, end_off, snippet, color, note, created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (mid, mk.day, mk.start, mk.end, mk.snippet[:200], mk.color[:16], mk.note[:400],
                 int(_t.time() * 1000)),
            )
            conn.commit()
        return {"ok": True, "id": mid}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.delete("/api/memory/diary/mark/{mid}")
def diary_mark_del(mid: str) -> dict:
    try:
        conn = db.get_conn()
        with db._lock:
            conn.execute("DELETE FROM diary_marks WHERE id = ?", (mid,))
            conn.commit()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/api/memory/diary/marks/all")
def diary_marks_all(limit: int = 300) -> dict:
    try:
        rows = db.get_conn().execute(
            """SELECT id, day, start_off, end_off, snippet, color, note, created_at
                 FROM diary_marks ORDER BY day DESC, start_off ASC LIMIT ?""",
            (max(1, min(1000, limit)),),
        ).fetchall()
        return {"items": [
            {"id": r["id"], "day": r["day"], "start": r["start_off"], "end": r["end_off"],
             "snippet": r["snippet"], "color": r["color"], "note": r["note"],
             "created_at": r["created_at"]}
            for r in rows
        ]}
    except Exception as exc:
        return {"items": [], "error": f"{type(exc).__name__}: {exc}"}

@router.get("/api/memory/diary/gaps")
def diary_gaps(days: int = 14) -> dict:
    """哪些天有对话、但本子空着（2026-11-21 加）。

    只读、不改任何东西：它只是把"可能有话没写下来"的日子列出来。
    门槛给 20 句——太少的日子本来就不值得单独写一篇。
    """
    import datetime as _dt

    days = max(1, min(int(days or 14), 90))
    conn = db.get_conn()
    since = int((_dt.datetime.now() - _dt.timedelta(days=days)).timestamp() * 1000)
    rows = conn.execute(
        "SELECT date(time/1000,'unixepoch','localtime') d, COUNT(*) n FROM messages "
        "WHERE role='user' AND status='normal' AND time>=? GROUP BY d ORDER BY d DESC", (since,)
    ).fetchall()
    have = {r[0] for r in conn.execute(
        "SELECT day FROM diaries WHERE day >= date('now','localtime', ?)", (f"-{days} day",)
    ).fetchall()}
    out = [{"day": r["d"], "messages": r["n"]} for r in rows if r["n"] >= 20 and r["d"] not in have]
    return {"days": days, "gaps": out, "min_messages": 20}


@router.get("/api/memory/checkup")
def checkup():
    """记忆体检：统计 + 可疑项。只读，不改任何东西。

    逻辑在 app/memory/checkup.py（不在 scripts/ 里——scripts 不进安装包，
    接口 import 脚本在装机版会 500，这个坑在 import_history 上踩过）。
    """
    from ..memory import checkup as _chk
    try:
        return _chk.checkup(_chk.live_db())
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="找不到记忆库（还没有数据？）")
    except Exception as exc:
        log_exc("memory.checkup", exc)
        raise HTTPException(status_code=500, detail=f"体检失败：{type(exc).__name__}")


class ProfileFixIn(BaseModel):
    pid: int
    action: str = "wrong"      # wrong = 这条不对；active = 反悔，恢复


@router.post("/api/memory/profile/fix")
def profile_fix(req: ProfileFixIn) -> dict:
    """对某条画像说"这不是我"。只改 status，不物理删——说错了还能改回来。"""
    act = (req.action or "").strip()
    if act not in ("wrong", "active"):
        raise HTTPException(status_code=400, detail="action 只能是 wrong 或 active")
    conn = db.get_conn()
    with db._lock:
        row = conn.execute(
            "SELECT id, value FROM user_profile WHERE rowid=?", (int(req.pid),)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="没有这条画像（可能已经被改过）")
        old_value = row["value"] or ""
        # 记版本要用真主键（user_profile.id 是 uuid），用 rowid 回滚会 UPDATE 0 行
        mem_id = row["id"] or str(req.pid)
        cur = conn.execute(
            "UPDATE user_profile SET status=?, updated_at=? WHERE rowid=?",
            (act, int(time.time() * 1000), int(req.pid)))
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="没有这条画像（可能已经被改过）")
    vid = ""
    try:
        from ..memory import version as _ver
        vid = _ver.log_change("profile", mem_id, old_value, "",
                              "用户说不是我" if act == "wrong" else "撤销标记")
    except Exception as exc:
        _log_exc("memory.profile_fix.log", exc)
    return {"ok": True, "pid": req.pid, "status": act, "vid": vid}


class VersionRollbackIn(BaseModel):
    vid: str


@router.get("/api/memory/versions")
def memory_versions(limit: int = 20) -> dict:
    """最近的手动修正记录（只读，给撤销用）。"""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, memory_type, memory_id, old_value, new_value, reason, status, created_at "
        "FROM memory_versions ORDER BY created_at DESC LIMIT ?", (max(1, min(100, limit)),)
    ).fetchall()
    return {"items": [
        {"vid": r["id"], "type": r["memory_type"], "mid": r["memory_id"],
         "old": r["old_value"], "new": r["new_value"], "reason": r["reason"],
         "status": r["status"], "at": r["created_at"]} for r in rows]}


@router.post("/api/memory/versions/rollback")
def memory_version_rollback(req: VersionRollbackIn, request: Request) -> dict:
    _local_only(request, "回滚记忆版本")
    from ..memory import version as _ver
    out = _ver.rollback_version((req.vid or "").strip())
    if not out.get("ok"):
        raise HTTPException(status_code=404 if out.get("reason") == "not_found" else 400,
                            detail="撤销失败：" + str(out.get("reason")))
    return out


@router.get("/api/memory/episodes/related")
def episodes_related(q: str = "", tag: str = "", n: int = 3) -> dict:
    """#28 相似事件推荐：给"这件事"找几条可能是同一件事的其它记录。

    纯本地算（2-gram 包含度 + 同标签小加成），不调模型、不联网；
    宁可返回空列表，也不硬凑一条不存在的"后续"。
    """
    q = (q or "").strip()
    if not q:
        return {"query": "", "items": [], "reason": "没给要查的内容"}
    n = max(1, min(5, int(n or 3)))
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT what, tag, when_time, salience, zone FROM episodes "
        "WHERE status='active' ORDER BY COALESCE(when_time,0) DESC LIMIT 500"
    ).fetchall()
    from ..memory.episode import rank_related

    items = rank_related(q, tag, [dict(r) for r in rows], n=n)
    return {"query": q, "tag": tag or "", "items": items,
            "scanned": len(rows), "reason": "" if items else "没有足够像的事"}

@router.get("/api/memory/candidates")
def memory_candidates(status: str = "pending", limit: int = 100) -> dict:
    """待确认候选记忆（低置信/模型推断/未决冲突），只读，给设置页确认/否认用。"""
    from ..memory import candidates as _cand
    rows = _cand.list_candidates(db.get_conn(), status=(status or None))
    out = []
    for r in rows[:max(1, min(200, int(limit or 100)))]:
        try:
            payload = json.loads(r.get("payload") or "{}")
        except Exception:
            payload = {}
        fields = _cand.profile_fields_from_payload(payload)
        out.append({
            "id": r.get("id"), "kind": r.get("kind"), "text": r.get("text"),
            "evidence_quote": r.get("evidence_quote") or "",
            "confidence": r.get("confidence"), "importance": r.get("importance"),
            "source_kind": r.get("source_kind"), "principal": r.get("principal"),
            "status": r.get("status"), "created_at": r.get("created_at"),
            "payload": payload,
            "category": fields.get("category", ""),
            "facet": fields.get("facet", ""),
            "value": fields.get("value", ""),
            "needs_facet": (r.get("kind") in ("profile", "preference")
                            and not fields.get("facet", "")),
        })
    return {"items": out, "count": len(out)}


class CandidateResolveIn(BaseModel):
    id: str
    action: str = "approve"   # approve / reject
    category: str = ""
    facet: str = ""
    value: str = ""


_REASON_ZH = {
    "not_found": "这条候选已经不在了",
    "not_pending": "这条候选已经处理过了",
    "profile_needs_facet": "确认这条画像前，先填一个标签（如 口味 / 职业 / 家乡）",
    "empty_value": "这条记忆没有内容",
    "bad_action": "不支持的处理方式",
}


@router.post("/api/memory/candidates/resolve")
def memory_candidate_resolve(req: CandidateResolveIn, request: Request) -> dict:
    """用户确认/否认候选记忆（本机限定）。"""
    _local_only(request, "处理待确认记忆")
    from ..memory import candidates as _cand
    with db._lock:
        out = _cand.resolve_candidate(
            db.get_conn(), (req.id or "").strip(), req.action,
            facet=req.facet or "", category=req.category or "", value=req.value or "",
        )
    if not out.get("ok"):
        code = 404 if out.get("reason") == "not_found" else 400
        reason = str(out.get("reason") or "unknown")
        raise HTTPException(status_code=code,
                            detail=_REASON_ZH.get(reason, "处理失败：" + reason))
    return out


# ===================== M1：记忆核对 / 许可门 / 状态核表达层 =====================

class ClaimUpdateIn(BaseModel):
    id: str
    action: str = "update"          # update / delete / close / pin
    content: str = ""
    permission: str = ""
    summary: str = ""


class LockIn(BaseModel):
    scope_type: str = "topic"
    scope_key: str = ""
    raw_text: str = ""
    locked_until: int | None = None


class LockReleaseIn(BaseModel):
    id: str


class ConsentIn(BaseModel):
    enabled: bool = False
    reason: str = "user_closed"


@router.get("/api/memory/claims")
def m1_claims_list(status: str = "active", limit: int = 120) -> dict:
    """记忆核对列表：claim + 来源标签 + 许可 + 当前锁；给最小核对 UI。"""
    from ..memory import m1_claims as _c
    conn = db.get_conn()
    claims = _c.list_claims(conn, status=None if status == "all" else (status or "active"),
                            limit=max(1, min(300, int(limit or 120))))
    out = []
    for c in claims:
        out.append({
            "id": c["id"], "kind": c.get("kind"), "content": c.get("content"),
            "summary": c.get("summary"), "source_type": c.get("source_type"),
            "source_label": {"user_stated": "他亲口说过", "user_corrected": "他纠正过（当前事实）",
                             "model_inferred": "模型推断（不确定）", "system_rule": "约定规则"}.get(
                                 str(c.get("source_type")), str(c.get("source_type"))),
            "permission": c.get("permission"), "status": c.get("status"),
            "sensitivity": c.get("sensitivity"), "topic_key": c.get("topic_key"),
            "pinned_by_user": c.get("pinned_by_user"), "use_count": c.get("use_count"),
            "updated_at": c.get("updated_at"),
        })
    return {"items": out, "locks": _c.list_locks(conn, active_only=True)}


@router.post("/api/memory/claims/update")
def m1_claims_update(req: ClaimUpdateIn, request: Request) -> dict:
    """≤2 次点击的核对动作：编辑 / 关闭（不再使用）/ 删除 / 置顶；本机限定，当次立即生效。"""
    _local_only(request, "修改记忆")
    from ..memory import m1_claims as _c
    conn = db.get_conn()
    cid = (req.id or "").strip()
    cur = _c.get_claim(conn, cid)
    if not cur or cur.get("status") == "deleted":
        raise HTTPException(status_code=404, detail="这条记忆不存在或已删除")
    act = (req.action or "update").lower()
    if act == "delete":
        ok = _c.delete_claim(conn, cid)
        _c._audit(conn, rule_type="user_claim_action", reason="deleted", allow=1, shadow=0)
        return {"ok": bool(ok), "id": cid, "effective": "immediate",
                "feedback": "已删除，这次会话起不再使用这条记忆。"}
    if act == "close":
        _c.update_claim(conn, cid, permission="retain")
        _c.add_lock(conn, scope_type="topic", scope_key=str(cur.get("topic_key") or cur.get("content") or ""),
                    raw_text="closed_claim:" + cid)
        _c._audit(conn, rule_type="user_claim_action", reason="closed", allow=1, shadow=0)
        return {"ok": True, "id": cid, "effective": "immediate",
                "feedback": "已关闭这条记忆，这次会话起不再提它。"}
    if act == "pin":
        _c.update_claim(conn, cid, pinned_by_user=0 if cur.get("pinned_by_user") else 1)
        _c._audit(conn, rule_type="user_claim_action", reason="pin_toggled", allow=1, shadow=0)
        return {"ok": True, "id": cid, "effective": "immediate",
                "feedback": "已更新置顶状态；置顶记忆不会被自动整理删除或覆盖。"}
    # update / edit
    fields = {}
    if (req.content or "").strip():
        fields["content"] = req.content.strip()
        fields["source_type"] = "user_corrected" if cur.get("content") != req.content.strip() else cur.get("source_type")
    if (req.permission or "").strip():
        if req.permission not in _c.PERMISSIONS:
            raise HTTPException(status_code=400, detail="permission 不合法")
        fields["permission"] = req.permission
    if (req.summary or "").strip():
        fields["summary"] = req.summary.strip()
    updated = _c.update_claim(conn, cid, **fields)
    if not updated:
        raise HTTPException(status_code=400, detail="记忆内容不能为空或包含注入标记")
    _c._audit(conn, rule_type="user_claim_action", reason="edited", allow=1, shadow=0)
    return {"ok": True, "id": cid, "claim": updated, "effective": "immediate",
            "feedback": "已保存修改，这次会话起按新版本使用。"}


@router.get("/api/memory/permissions")
def m1_permissions_list() -> dict:
    from ..memory import m1_claims as _c
    from ..core import m1 as _m1
    conn = db.get_conn()
    _m1.ensure_default_nofirst_config(conn)
    return {"locks": _c.list_locks(conn, active_only=False),
            "locks_active": _c.list_locks(conn, active_only=True),
            "proactive_consent": _m1._meta_get(conn, "proactive_consent", None),
            "budget": _m1.budget_status(),
            "version_lock": _m1.version_lock_status(conn)}


@router.post("/api/memory/permissions/lock")
def m1_permissions_lock(req: LockIn, request: Request) -> dict:
    _local_only(request, "添加边界")
    from ..memory import m1_claims as _c
    lid = _c.add_lock(db.get_conn(), scope_type=req.scope_type or "topic",
                      scope_key=req.scope_key, raw_text=req.raw_text, locked_until=req.locked_until)
    return {"ok": True, "id": lid, "effective": "immediate", "feedback": "已记下，以后不会再提这个话题。"}


@router.post("/api/memory/permissions/release")
def m1_permissions_release(req: LockReleaseIn, request: Request) -> dict:
    _local_only(request, "解除边界")
    from ..memory import m1_claims as _c
    ok = _c.release_lock(db.get_conn(), req.id)
    return {"ok": ok, "effective": "immediate", "feedback": "已解除这条边界。"}


@router.get("/api/memory/proactive-consent")
def m1_consent_get() -> dict:
    from ..core import m1 as _m1
    conn = db.get_conn()
    return {"consent": _m1.ensure_default_nofirst_config(conn)}


@router.post("/api/memory/proactive-consent")
def m1_consent_set(req: ConsentIn, request: Request) -> dict:
    """M1 不启用主动；只提供默认否路径与用户撤回入口（当次生效、不惩罚）。"""
    _local_only(request, "设置主动权限")
    from ..core import m1 as _m1
    from ..memory import m1_claims as _c
    conn = db.get_conn()
    cur = _m1.ensure_default_nofirst_config(conn)
    if not req.enabled:
        return _c.close_proactive_permission(conn, reason=req.reason or "user_closed")
    cur["proactive_enabled"] = False
    cur["requested_enabled"] = True
    _m1._meta_set(conn, "proactive_consent", cur)
    return {"ok": True, "proactive_enabled": False, "effective": "deferred",
            "feedback": "已记下你的选择；M1 阶段主动开口仍关闭，不会弹窗逼你选。"}


@router.get("/api/world/state")
def m1_world_state() -> dict:
    """状态核表达层：无 LLM 也返回动作/表情/短句（影子期不隐藏表达）。"""
    from ..core import world_state as _ws
    return _ws.expression_state(db.get_conn())


@router.post("/api/world/tick")
def m1_world_tick(request: Request) -> dict:
    _local_only(request, "推进状态核")
    from ..core import world_state as _ws
    r = _ws.tick(db.get_conn())
    return {"ok": True, "stepped": r.get("stepped"), "state": r.get("state"),
            "expression": _ws.choose_behavior(r["state"])}


@router.post("/api/memory/night/cleanup")
def m1_night_cleanup(request: Request) -> dict:
    """夜间整理 M1 最小版：只合并/过期 open loops，不调 LLM、不写日记。"""
    _local_only(request, "整理记忆")
    from ..memory import m1_claims as _c
    return {"ok": True, "stats": _c.merge_expire_open_loops(db.get_conn())}


# ── K640：记忆压缩透明可撤销 + Markdown 导出 ────────────────────────────────

class CompressionApplyIn(BaseModel):
    session_id: str = ""
    message_ids: list[str] | None = None
    use_llm: bool = True


@router.get("/api/memory/compression/preview")
def compression_preview(session_id: str = "") -> dict:
    """压缩前预览：保留清单 + 待压缩原话 + 摘要草稿，不写库。"""
    from ..memory import summarize as _sum
    try:
        return _sum.preview(session_id)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "can_compress": False,
                "will_compress": [], "kept": [], "draft_summary": ""}


@router.post("/api/memory/compression/apply")
def compression_apply(req: CompressionApplyIn, request: Request) -> dict:
    """确认压缩：生成摘要并保留 source_ids；原始消息一条不删。"""
    _local_only(request, "压缩记忆")
    from ..memory import summarize as _sum
    try:
        return _sum.compress(req.session_id, message_ids=req.message_ids, use_llm=req.use_llm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        # K645：真正的服务端异常必须返回 500，不能 200 + ok=false 让前端当成成功
        raise HTTPException(status_code=500, detail=f"压缩失败：{type(exc).__name__}: {exc}") from exc


@router.get("/api/memory/compression/list")
def compression_list(session_id: str = "", limit: int = 50) -> dict:
    from ..memory import summarize as _sum
    try:
        return _sum.list_compressions(session_id, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "items": [], "count": 0}


@router.post("/api/memory/compression/{summary_id}/undo")
def compression_undo(summary_id: str, request: Request) -> dict:
    """撤销一条压缩摘要：不再参与召回，原文仍在，可回看。"""
    _local_only(request, "撤销记忆压缩")
    from ..memory import summarize as _sum
    try:
        return _sum.undo_summary(summary_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="找不到这条摘要") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/memory/compression/{summary_id}/sources")
def compression_sources(summary_id: str) -> dict:
    """原话回看：按摘要 source_ids 取回原文（被删的条目会明确标出）。"""
    from ..memory import summarize as _sum
    try:
        return _sum.sources(summary_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="找不到这条摘要") from exc


@router.get("/api/memory/export-bundle")
def memory_export_bundle(request: Request) -> Response:
    """K679 关系数据离场包：只读导出 JSON（经历/画像/记下来的事/日记/承诺）。

    来自 2026-12-25 热点策划 `relationship-departure-bundle`（QClaw 停运留 3 个月备份窗口）。
    默认强制脱敏，不含配置/API key/原始聊天消息；manifest 带 counts 与可离线复算的 checksum。
    """
    _local_only(request, "导出关系数据离场包")
    from ..memory import portability as _portability
    try:
        bundle = _portability.build_bundle(db.get_conn())
        text = json.dumps(bundle, ensure_ascii=False, indent=2)
    except Exception as exc:
        _log_exc("memory.export_bundle", exc)
        raise HTTPException(status_code=500, detail=f"离场包生成失败：{type(exc).__name__}") from exc
    return Response(
        content=text,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={_portability.BUNDLE_FILENAME}"},
    )


@router.get("/api/memory/export.md")
def memory_export_markdown(request: Request, session_id: str = "", include_sources: bool = True) -> Response:
    """导出可带走的 Markdown 记忆（画像/情节/压缩摘要/日记/纪念品）。"""
    _local_only(request, "导出 Markdown 记忆")
    from ..memory import summarize as _sum
    md = _sum.export_markdown(session_id, include_sources=include_sources)
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=deskpet-memory.md"},
    )


@router.get("/api/memory/data-card")
def memory_data_card() -> dict:
    """K667 关系数据透明卡（只读）：记得什么 / 改过什么 / 会不会传出去 / 怎么删。

    只读汇总，不改任何表；任何一张表缺失都只记 0，不报 500。
    """
    from ..memory import data_card as _dc
    try:
        return _dc.build(db.get_conn())
    except Exception as exc:
        log_exc("memory.data_card", exc)
        raise HTTPException(status_code=500, detail=f"透明卡生成失败：{type(exc).__name__}")


@router.get("/api/memory/about-me")
def memory_about_me() -> dict:
    """K668「小桌对你的认识」可读视图（只读 JSON，含 markdown）。

    画像 = user_profile active、记下来的事 = memory_claims active，条数与 /api/memory/data-card 的
    counts.profiles / counts.claims 一一对应；每条带来源与更新时间。
    """
    from ..memory import knowledge_view as _kv
    try:
        return _kv.build(db.get_conn())
    except Exception as exc:
        log_exc("memory.about_me", exc)
        raise HTTPException(status_code=500, detail=f"「小桌对你的认识」生成失败：{type(exc).__name__}")


@router.get("/api/memory/about-me.md")
def memory_about_me_markdown() -> Response:
    """K668「小桌对你的认识」可读 Markdown（两节：画像 / 记下来的事；只读）。"""
    from ..memory import knowledge_view as _kv
    try:
        md = _kv.render_markdown(db.get_conn())
    except Exception as exc:
        log_exc("memory.about_me_md", exc)
        raise HTTPException(status_code=500, detail=f"「小桌对你的认识」生成失败：{type(exc).__name__}")
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=deskpet-about-me.md"},
    )


# ---- K674 记忆出处（按回复查“为什么提这个”） ---------------------------------

@router.get("/api/memory/provenance")
def memory_provenance(request: Request, message_id: str = "") -> dict:
    """查某条助手回复当时真的用了哪些记忆；查不到返回空，不编。"""
    _local_only(request, "查看记忆出处")
    mid = str(message_id or "").strip()
    if not mid:
        return {"ok": False, "error": "missing message_id", "items": [], "count": 0}
    try:
        from ..memory import provenance as _prov
        rec = _prov.get(db.get_conn(), mid)
    except Exception as exc:
        _log_exc("memory.provenance", exc)
        rec = None
    if not rec:
        return {"ok": True, "message_id": mid, "items": [], "count": 0,
                "note": "这条回复当时没有用到记忆，或记录已清理。"}
    return {"ok": True, "message_id": mid, "session_id": rec.get("session_id", ""),
            "audit_id": rec.get("audit_id", ""), "count": rec.get("count", 0),
            "items": rec.get("items") or [], "created_at": rec.get("created_at", 0),
            "note": "这是当时真的塞进提示词的记忆；来源分开标，可去“它记得的你”里改或删。"}


@router.get("/api/memory/provenance/recent")
def memory_provenance_recent(request: Request, session_id: str = "", limit: int = 10) -> dict:
    """最近几条用过记忆的回复（记忆页“最近想起”用）。"""
    _local_only(request, "查看记忆出处")
    try:
        from ..memory import provenance as _prov
        rows = _prov.recent(db.get_conn(), session_id=session_id, limit=limit)
    except Exception as exc:
        _log_exc("memory.provenance_recent", exc)
        rows = []
    return {"ok": True, "count": len(rows), "items": rows}
