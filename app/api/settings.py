"""设置接口：前端只跟这一组打交道。

GET  /api/settings          拿 schema + 当前值（一次渲染整个面板）
POST /api/settings          改若干项（只认 schema 里的键）
POST /api/settings/clear-memory   清空记忆（危险操作，前端二次确认）
POST /api/settings/export-memory  导出数据库副本
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import os
import shutil
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Request
from typing import Optional
from pydantic import BaseModel

from .. import db, settings_store
from ..config import config

router = APIRouter()


def _client_is_local(request: Request) -> bool:
    from ..core import pairing
    host = request.client.host if request and request.client else ""
    return pairing.is_local_request(host, request.headers)


def _local_only(request: Request, action: str) -> None:
    """危险操作只允许电脑本机发起；配对手机也不能清库/搬库/导出整库。"""
    if not _client_is_local(request):
        raise HTTPException(status_code=403, detail=f"{action}只能在电脑本机操作")


class SettingsPatch(BaseModel):
    patch: dict


@router.get("/api/settings")
def get_settings() -> dict:
    # 公众版默认脱敏：secret 字段只返回“已配置/未配置”，不把 Key/Secret 原文交给浏览器。
    payload = settings_store.schema_payload(redact_secrets=True)
    try:
        from ..core import reaction_map as _rm
        payload = _rm.decorate_settings_payload(payload)
    except Exception:
        pass
    # 附带运行时健康信息，设置页直接用，不用另开接口
    try:
        from ..tools import webinfo
        health = webinfo.browser_health()
    except Exception:
        health = "未知"
    from ..tools import tunnel
    try:
        phone_url = tunnel.current_url()
    except Exception:
        phone_url = ""
    payload["runtime"] = {
        "data_dir": str(config.data_dir),
        "db_path": str(config.db_path),
        "backup_dir": str(config.data_dir.parent / "backup"),
        "search_health": health,
        "phone_url": phone_url,      # 手机端当前能用的地址（免费隧道会变）
    }
    # 明信片/邮票目录与缺图体检：设置页要明确显示「到底存在哪个文件夹」，
    # 不能只给一个复制按钮（2026-12-13 用户要求）。
    try:
        from . import postcard as _postcard
        media = _postcard.postcard_media_health()
        payload["runtime"]["postcard_dir"] = media.get("dir") or ""
        payload["runtime"]["postcard_health"] = {
            "postcards": media.get("postcards") or 0,
            "missing_image": media.get("missing_image") or 0,
            "missing_mini": media.get("missing_mini") or 0,
            "missing_stamp": media.get("missing_stamp") or 0,
            "legacy_dirs": media.get("legacy_dirs") or [],
        }
    except Exception as _exc:  # noqa: BLE001
        payload["runtime"]["postcard_dir"] = ""
        payload["runtime"]["postcard_health"] = {}
    # 花费：今日 + 历史总额（2026-12-01 用户要求把预算项改成实时花费展示）
    try:
        from ..core import billing
        payload["runtime"]["billing"] = {"today": billing.today(), "total": billing.totals()}
    except Exception:
        pass
    # 目录自动更新状态（音色/价格）
    try:
        from ..core import autocatalog
        payload["runtime"]["catalog"] = autocatalog.status()
    except Exception:
        pass
    return payload

# 开机自启：数据库是唯一真源，注册表由 Electron 外壳照着改（后端没有权限也不该碰注册表）。
# Electron 每次起来都会来读一次，所以"在手机上改了、下次开机才对"也是自洽的。
@router.get("/api/settings/autostart")
def get_autostart() -> dict:
    try:
        on = bool(settings_store.load().get("app.autostart"))
    except Exception as e:
        _log_exc("settings.get_autostart", e)
        on = False
    return {"on": on}


# 手动触发一次目录更新（设置面板的「立即更新」按钮）
@router.post("/api/settings/refresh-catalog")
def refresh_catalog() -> dict:
    try:
        from ..core import autocatalog
        result = autocatalog.refresh(force=True)
        return {"ok": True, "result": result, "status": autocatalog.status()}
    except Exception as e:
        _log_exc("settings.refresh_catalog", e)
        return {"ok": False, "error": f"{type(e).__name__}"}


@router.post("/api/settings")
def update_settings(req: SettingsPatch, request: Request) -> dict:
    patch = req.patch or {}
    # 秘密字段只允许电脑本机改；否则配对手机被偷/被借用时可以悄悄换掉 API Key。
    if not _client_is_local(request):
        secret_patch = [k for k in patch if k in settings_store.secret_keys()]
        if secret_patch:
            raise HTTPException(status_code=403, detail="密钥只能在电脑本机修改")
    rejected: dict = {}
    values = settings_store.save(patch, rejected=rejected)
    out = {"ok": True, "values": settings_store.redact_values(values)}
    if rejected:
        # 有键被本地闸门挡住：仍旧返回 ok（其它键已保存），但把原因说清楚
        out["ok"] = False
        out["rejected"] = rejected
        out["message"] = "有一条规矩没存下：它碰到了写死的边界（比如涉及伤害、违法，或改动太大）。"
    return out


PROFILE_KEYS = {
    "nickname": "user_nickname",
    "avatar": "user_avatar",
    "bot_nickname": "bot_nickname",
    "bot_avatar": "bot_avatar",
}


class MigrateIn(BaseModel):
    target: str


@router.post("/api/settings/migrate-data")
def migrate_data(req: MigrateIn, request: Request) -> dict:
    """把数据搬到新目录（2026-11-19）。

    规矩：**先复制、校验、再改配置**，任何一步失败都保持原位——
    宁可搬不成，也不能让它搬到一半、两边都不全（那才是真失忆）。
    """
    _local_only(request, "搬迁数据")
    import shutil
    import os
    from pathlib import Path
    import yaml

    target = (req.target or "").strip().strip('"')
    if not target:
        return {"ok": False, "error": "没填路径"}
    tdir = Path(target)
    # 拦住几个最容易出事的地方（用户文档 8.2）
    low = str(tdir).lower()
    bad = [
        (low.startswith(str(Path.home() / "desktop").lower()), "桌面不行，重装或清理容易没"),
        ("downloads" in low or "下载" in low, "下载文件夹不行，容易被清"),
        ("onedrive" in low or "dropbox" in low or "坚果云" in low or "nutstore" in low, "同步网盘不行——它会把你的记录悄悄传上云"),
        ("\temp" in low or "/tmp" in low, "临时目录不行"),
    ]
    for hit, why in bad:
        if hit:
            return {"ok": False, "error": why}

    try:
        tdir.mkdir(parents=True, exist_ok=True)
        probe = tdir / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception as e:
        return {"ok": False, "error": f"这个目录写不进去：{str(e)[:60]}"}

    src = Path(config.data_dir)
    # 保持原结构：DeskPetData/data/xxx.db —— 配置里 db 是相对路径 data/deskpet.db
    # 用户如果直接把目标填成 ...\DeskPetData，就别再套一层 DeskPetData。
    root = tdir if tdir.name.lower() == "deskpetdata" else (tdir / "DeskPetData")
    dest = root / "data"
    try:
        # K631：目标不能等于/包含/位于当前数据目录，否则复制会自己拷自己或覆盖源库。
        try:
            src_res = src.resolve()
            dest_res = dest.resolve()
        except OSError as e:
            return {"ok": False, "error": f"路径解析失败：{str(e)[:60]}"}
        if dest_res == src_res or src_res in dest_res.parents or dest_res in src_res.parents:
            return {"ok": False, "error": "新位置不能和当前数据目录相同或互为上下级，换个独立目录。"}
        dest.mkdir(parents=True, exist_ok=True)
        copied = []
        # 2026-12-13：以前只搬 files/persona，明信片、邮票、背景、语音包全留在老位置，
        # 表现就是「换了存储位置，信箱里的图全没了」。现在用户内容目录整包搬。
        keep_dirs = {"files", "persona", "postcards", "backgrounds", "voices",
                     "petpacks", "plugins", "fonts", "characters"}
        skip_files = {"deskpet.db", "deskpet.db-wal", "deskpet.db-shm"}
        for f in src.iterdir():
            if f.name in skip_files:
                continue
            if f.is_file():
                shutil.copy2(f, dest / f.name)
                copied.append(f.name)
            elif f.is_dir() and f.name in keep_dirs:
                shutil.copytree(f, dest / f.name, dirs_exist_ok=True)
                copied.append(f.name + "/")

        # 主库必须用 SQLite 在线 backup：直接 copy2 数据库和 WAL/SHM 会在写入中途
        # 拷出不一致的副本（WAL 与主库不配套、或漏掉还在 WAL 里的最新消息）。
        from .. import db as _db

        sdb, ddb = src / "deskpet.db", dest / "deskpet.db"
        if sdb.exists():
            # 暂存文件放在目标根目录下一层（与 dest 同卷），既保证 os.replace 原子，
            # 也避免搬迁中途失败时在 data/ 里留下半个主库。
            tmp_ddb = tdir / ".deskpet.db.migrating"
            try:
                with _db._lock:
                    if tmp_ddb.exists():
                        tmp_ddb.unlink()
                    src_conn = sqlite3.connect(str(sdb), timeout=15)
                    dst_conn = sqlite3.connect(str(tmp_ddb))
                    try:
                        src_conn.backup(dst_conn)
                        dst_conn.commit()
                    finally:
                        dst_conn.close()
                        src_conn.close()
                os.replace(tmp_ddb, ddb)
                # 清掉旧位置残留的 WAL/SHM，避免它们和新主库拼错
                for suffix in ("-wal", "-shm"):
                    try:
                        (dest / ("deskpet.db" + suffix)).unlink(missing_ok=True)
                    except OSError:
                        pass
                copied.append("deskpet.db")
            except Exception as e:
                try:
                    tmp_ddb.unlink(missing_ok=True)
                except OSError:
                    pass
                return {"ok": False, "error": f"数据库一致性复制失败：{str(e)[:60]}（原位置没动）"}
        if not ddb.exists() or (sdb.exists() and ddb.stat().st_size < sdb.stat().st_size):
            return {"ok": False, "error": "数据没搬全，已停手，原位置没动"}

        # 3) 校验新库能开、完整、消息条数一致（不直接信任文件大小）
        import sqlite3 as _sq
        src_conn = None
        dst_conn = None
        try:
            new_db = dest / "deskpet.db"
            dst_conn = _sq.connect(str(new_db))
            n_new = dst_conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            src_conn = _sq.connect(str(sdb))
            n_old = src_conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            if n_new < n_old:
                return {"ok": False, "error": f"新位置少 {n_old - n_new} 条消息，已停手（原位置没动）"}
            qc = dst_conn.execute("PRAGMA quick_check").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                return {"ok": False, "error": "新位置数据库完整性校验失败，已停手（原位置没动）"}
        except Exception as e:
            return {"ok": False, "error": f"新库校验失败：{str(e)[:60]}（原位置没动）"}
        finally:
            for _c in (dst_conn, src_conn):
                if _c is not None:
                    try:
                        _c.close()
                    except Exception:
                        pass

        # 3.5) 所有复制与校验都过了，最后才改配置（K631：校验失败时配置保持原样）
        from ..config import RES_DIR
        cfg_path = None
        for cand in [Path(os.environ.get("APPDATA", "")) / "DeskPet" / "config.yaml",
                     Path(RES_DIR) / "config.yaml"]:
            if cand.exists():
                cfg_path = cand
                break
        if cfg_path and cfg_path.exists():
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            raw.setdefault("data", {})["home"] = str(root)
            cfg_tmp = cfg_path.with_name(cfg_path.name + ".tmp")
            try:
                cfg_tmp.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
                os.replace(cfg_tmp, cfg_path)
            except Exception:
                try:
                    cfg_tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        # 4) 换连接：关旧库 → 改路径 → 重开（会自动跑 schema/迁移）
        try:
            _db.close_conn()
            config.data_dir = dest
            config.db_path = dest / "deskpet.db"
            try:
                _db.set_root_db_path(dest / "deskpet.db")
            except Exception:
                pass
            _db.get_conn()
            # 让明信片模块重新算目录，并把老位置剩下的图再搬一次（如果还有）
            try:
                from . import postcard as _pc
                _pc.reset_media_state()
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:
            return {"ok": False, "error": f"切换连接失败：{str(e)[:60]}；重启一次即可用新位置"}

        pc_src = src / "postcards"
        pc_dst = dest / "postcards"
        pc_n = len([x for x in pc_dst.iterdir() if x.is_file()]) if pc_dst.is_dir() else 0
        return {"ok": True, "path": str(root), "copied": len(copied),
                "restart": False, "moved": n_new, "postcard_files": pc_n,
                "note": "已经切到新位置，现在就能用；不用重启。明信片和邮票也一起搬了。"}
    except Exception as e:
        return {"ok": False, "error": f"搬迁失败：{str(e)[:80]}（原位置未改动）"}


@router.post("/api/settings/open-data-dir")
def open_data_dir(request: Request) -> dict:
    """在资源管理器里打开数据目录（不搬数据、不改路径，纯打开）。"""
    _local_only(request, "打开数据目录")
    import os
    import subprocess
    import sys
    d = str(config.data_dir)
    try:
        if sys.platform.startswith("win"):
            os.startfile(d)          # noqa: S606  —— 只是打开文件夹
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])
        return {"ok": True, "path": d}
    except Exception as e:
        return {"ok": False, "error": str(e)[:80], "path": d}


@router.get("/api/settings/profile")
def get_profile() -> dict:
    """两边的资料：你是谁、它是谁。头像存 base64，都在本机，不上传。"""
    conn = db.get_conn()
    out = {"nickname": "", "avatar": "", "bot_nickname": "", "bot_avatar": ""}
    marks = ",".join("?" * len(PROFILE_KEYS))
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE key IN ({marks})", tuple(PROFILE_KEYS.values())
    ).fetchall()
    rev = {v: k for k, v in PROFILE_KEYS.items()}
    for row in rows:
        out[rev.get(row["key"], "")] = row["value"] or ""
    return out


class ProfilePatch(BaseModel):
    """四个字段都是"可选"：没传 = 不动；传空串 = 清空。

    2026-11-21 修：以前用 `str = ""`，客户端只传头像时，名字会被一起改成空
    （我在接入真实头像时就踩了——只 POST 了 avatar/bot_avatar，结果"老板/小明"被清空）。
    """
    nickname: Optional[str] = None
    avatar: Optional[str] = None
    bot_nickname: Optional[str] = None
    bot_avatar: Optional[str] = None


@router.post("/api/settings/profile")
def save_profile(req: ProfilePatch) -> dict:
    """保存资料。头像 base64 超长会被拒（防止塞几 MB 进去）。"""
    for a in (req.avatar or "", req.bot_avatar or ""):
        if len(a) > 512 * 1024:
            return {"ok": False, "error": "头像太大，换张小点的图"}
    # K604：旧设置页改名也要走角色同款校验（12 字上限 / 重名 / 保留名），
    # 校验不过直接拒绝，别等写进库才让注册表出现超长或重名角色。
    norm_bot: Optional[str] = None
    if req.bot_nickname is not None:
        raw_bot = str(req.bot_nickname or "").strip()
        if raw_bot:
            from ..core import characters as _characters
            try:
                norm_bot = _characters.on_profile_name_changed(raw_bot)
            except _characters.CharacterError as exc:
                return {"ok": False, "error": str(exc)}
        else:
            norm_bot = ""
    conn = db.get_conn()
    with db._lock:
        for field, key in PROFILE_KEYS.items():
            val = getattr(req, field, None)
            if val is None:          # 没传这个字段 → 一个字都不动
                continue
            if field == "bot_nickname" and norm_bot is not None:
                val = norm_bot
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, val or ""),
            )
        conn.commit()
    return {"ok": True}


@router.get("/api/settings/memory-stats")
def memory_stats() -> dict:
    """清空前的体检：告诉用户到底要删掉什么，别让他闭着眼睛点确定。"""
    conn = db.get_conn()
    def _count(sql: str) -> int:
        try:
            return int(conn.execute(sql).fetchone()[0] or 0)
        except Exception:
            return 0
    first = None
    try:
        row = conn.execute("SELECT MIN(time) AS t FROM messages").fetchone()
        if row and row["t"]:
            import datetime
            first = datetime.datetime.fromtimestamp(row["t"] / 1000).strftime("%Y-%m-%d")
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('settings.py.L252', _exc)
    return {
        "messages": _count("SELECT COUNT(*) FROM messages"),
        "memories": _count("SELECT COUNT(*) FROM episodes") + _count("SELECT COUNT(*) FROM entity_cards") + _count("SELECT COUNT(*) FROM profile_cards"),
        "sessions": _count("SELECT COUNT(*) FROM sessions"),
        "since": first or "",
        "data_dir": str(config.data_dir),
    }


@router.post("/api/settings/clear-memory")
def clear_memory(request: Request) -> dict:
    """清空聊天记录与记忆。保留设置本身，否则用户会连自己的偏好一起丢。

    1) 先自动存一份快照——删完之后想反悔，还能从备份里捞回来；
    2) 再删表。
    """
    _local_only(request, "清空记忆")
    backup_path = ""
    try:
        from ..core import backup
        backup_path = backup.snapshot_data("before_clear")
    except Exception as _exc:  # K630：快照失败不能继续删库，否则用户反悔也捞不回来
        _log_exc('settings.py.L274', _exc)
        return {"ok": False, "error": "清空前自动快照失败，已中止，数据没有动", "backup": ""}
    conn = db.get_conn()
    failed: list[str] = []
    with db._lock:
        # 整轮清空必须同生共死：任何一张表删失败都回滚，别留下半清空状态却回 ok=True。
        try:
            for table in ("messages_fts", "messages", "episodes", "summaries",
                          "entity_cards", "profile_cards", "safety_events", "sessions"):
                try:
                    conn.execute(f"DELETE FROM {table}")
                except Exception as _exc:  # 留痕并记下失败表
                    if "no such table" in str(_exc).lower():
                        continue
                    _log_exc('settings.py.clear_memory', _exc)
                    failed.append(table)
            if failed:
                conn.rollback()
            else:
                conn.commit()
        except Exception as _exc:
            _log_exc('settings.py.clear_memory.tx', _exc)
            try:
                conn.rollback()
            except Exception:
                pass
            return {"ok": False, "error": "清空记忆失败，已回滚，数据没有动", "backup": backup_path}
    if failed:
        return {"ok": False, "backup": backup_path,
                "error": "清空记忆失败，已回滚，数据没有动（失败表：" + "、".join(failed) + "）"}
    return {"ok": True, "backup": backup_path}


@router.get("/api/settings/teaching")
def list_teaching() -> dict:
    """自动学会的说话规矩列表（给设置页展示 + 撤销）。"""
    try:
        from ..memory import teaching
        return {"ok": True, "items": teaching.recent(50)}
    except Exception as _exc:
        _log_exc("settings.py.L298", _exc)
        return {"ok": True, "items": []}


@router.post("/api/settings/teaching/revoke")
def revoke_teaching(req: dict) -> dict:
    """撤销一条自动学会的规矩。body: {"id": "..."} """
    try:
        from ..memory import teaching
        ok = teaching.revoke(str(req.get("id", "")))
        return {"ok": ok}
    except Exception as _exc:
        _log_exc("settings.py.L309", _exc)
        return {"ok": False}


@router.post("/api/settings/teaching/clear")
def clear_teaching() -> dict:
    """一键清空所有自动学会的规矩，保留用户手写内容。"""
    try:
        from ..memory import teaching
        n = teaching.clear_all()
        return {"ok": True, "removed": n}
    except Exception as _exc:
        _log_exc("settings.py.L320", _exc)
        return {"ok": False, "removed": 0}


@router.post("/api/settings/export-memory")
def export_memory(request: Request) -> dict:
    """把库文件导出成一份完整快照（同目录 deskpet-backup-*.db），换电脑时能带走。

    K629：旧实现直接 shutil.copy2(deskpet.db)；WAL 模式下已提交数据可能还在 -wal，
    实测导出文件只有 4KB、打开报 no such table: settings。改用 SQLite 在线 backup API
    在同一把写锁下生成一致副本，再原子替换到目标路径。
    """
    _local_only(request, "导出记忆库")
    src = db.root_db_path()
    if not src.exists():
        return {"ok": False, "error": "数据库文件不存在"}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = src.parent / f"deskpet-backup-{stamp}.db"
    tmp = dest.with_name(f".{dest.name}.tmp")
    try:
        conn = db.get_root_conn()
        with db._lock:
            if tmp.exists():
                tmp.unlink()
            dst = sqlite3.connect(str(tmp))
            try:
                conn.backup(dst)
                dst.commit()
            finally:
                dst.close()
        os.replace(tmp, dest)
        return {"ok": True, "path": str(dest)}
    except Exception as e:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        _log_exc("settings.py.L335", e)
        return {"ok": False, "error": f"{type(e).__name__}"}
