"""服务入口：装配 FastAPI 应用、路由、静态前端、可选鉴权、优雅停机。

对应文档 3/4/6：本地服务是唯一真相源；/api/health 探活；退出时落盘完整。
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .api import support as support_api, pairing as _pairing_api  # noqa: E402
from .api import memory_source as memory_source_api  # noqa: E402
from .api import migrate as migrate_api  # noqa: E402
from .api import moments as moments_api  # noqa: E402
from .api import hot_topics as hot_topics_api  # noqa: E402
from .api import proactive_audit as proactive_audit_api  # noqa: E402
from .api import pet_care as pet_care_api  # noqa: E402
from .api import focus_timer as focus_timer_api  # noqa: E402
from .api import persona as persona_api  # noqa: E402
from .api import share as share_api  # noqa: E402
from .api import butler as butler_api  # noqa: E402
from .api import postcard as postcard_api  # noqa: E402
from .api import fonts as fonts_api  # noqa: E402
from .api import backgrounds as backgrounds_api  # noqa: E402
from .api import identity as identity_api  # noqa: E402
from .api import channel as channel_api  # noqa: E402
from .api import chatlog as chatlog_api  # noqa: E402
from .api import petpack as petpack_api  # noqa: E402
from .api import characters as characters_api  # noqa: E402
from .api import groups as groups_api  # noqa: E402
from .api import social as social_api  # noqa: E402
from .api import assistant as assistant_api  # noqa: E402
from .api import autonomy as autonomy_api  # noqa: E402
from .api import growth as growth_api  # noqa: E402
from .api import (admin as admin_api,
    activity,
    caps, safety,
    features,
    health,
    memory,
    message,
    onboarding,
    session,
    stats as stats_api,
    settings as settings_api,
    voice,
    weather,
)
from .config import RES_DIR, config
from .version import VERSION as _APP_VERSION
from .web_bundle import external_web_ready as _external_web_ready_impl
from .web_bundle import external_web_wins as _external_web_wins
from .ws import bind_loop, router as ws_router

# 打包后前端随包走只读资源目录；开发态即项目根/web
# 前端优先用外部目录（热更新用）：%APPDATA%/DeskPet/web
# 有就用外部的，没有就用包里内置的 —— 以后改界面不用重装，替换文件刷新即可
_WEB_BUILTIN = RES_DIR / "web"
_WEB_EXTERNAL = config.data_dir.parent / "web"
_WEB_PAK = RES_DIR / "web.pak"
_WEB_PAK_KEY = b"DeskPet-2.1.0-2026-12-release"


def _unpack_web_pak():
    """发布版前端包还原：XOR 解密 + 解压到 LOCALAPPDATA 运行时目录。

    返回还原后的目录；任何异常都返回 None，由调用方回落明文目录，
    保证页面打不开时不是白屏而是还能用。
    """
    try:
        import hashlib
        import io
        import shutil
        import zipfile
        from pathlib import Path

        raw = _WEB_PAK.read_bytes()
        key = _WEB_PAK_KEY
        buf = bytearray(len(raw))
        for i, b in enumerate(raw):
            buf[i] = b ^ key[i % len(key)]
        if bytes(buf[:2]) != b"PK":
            print("[web] pak 头校验失败，回落明文目录", flush=True)
            return None
        base = os.environ.get("LOCALAPPDATA") or str(config.data_dir.parent)
        target = Path(base) / "DeskPet" / "runtime" / "web"
        digest = hashlib.sha1(bytes(buf)).hexdigest()
        marker = target / ".pak_ok"
        if marker.exists() and (target / "index.html").exists():
            try:
                if marker.read_text(encoding="utf-8").strip() == digest:
                    return target
            except Exception:
                pass
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(bytes(buf))) as z:
            z.extractall(target)
        marker.write_text(digest, encoding="utf-8")
        print("[web] pak 已还原到", target, flush=True)
        return target
    except Exception as exc:
        print("[web] pak 还原失败:", exc, flush=True)
        return None


_DEV_MODE = os.environ.get("DESKPET_DEV") == "1"
def _external_web_ready() -> bool:
    return _external_web_ready_impl(_WEB_EXTERNAL)

def _external_web_newer_than_pak() -> bool:
    """热更新目录比 web.pak 新时优先用它（K326：按 .hot_update.json 版本/时间判定）。

    不再用单个文件的 mtime 猜：没有来源标记的历史外部目录、以及热更版本低于
    当前程序版本时，一律让新的 web.pak 生效，避免装完新版仍被旧外部界面盖住。
    具体规则见 app/web_bundle.py；DESKPET_DEV=1 的开发强制外部目录仍走上面的分支。
    """
    return _external_web_wins(_WEB_EXTERNAL, _WEB_PAK, _APP_VERSION)

if _DEV_MODE and _external_web_ready():
    # 开发/热更新模式：显式设置 DESKPET_DEV=1 时强制用外部明文目录
    WEB_DIR = _WEB_EXTERNAL
elif _external_web_newer_than_pak():
    # 热更新目录比安装包里的 web.pak 新：跟 tools_release.py hot 的语义一致
    WEB_DIR = _WEB_EXTERNAL
elif _WEB_PAK.exists():
    # 发布模式：用加密包还原出的目录
    WEB_DIR = _unpack_web_pak() or _WEB_BUILTIN
elif _external_web_ready():
    WEB_DIR = _WEB_EXTERNAL
else:
    WEB_DIR = _WEB_BUILTIN

# 可选访问令牌：设置了 DESKPET_ACCESS_TOKEN 时，除健康检查与静态资源外均需携带
ACCESS_TOKEN = os.environ.get("DESKPET_ACCESS_TOKEN", "")


def _apply_pending_restore() -> None:
    """启动时若存在待回滚快照，则在打开数据库之前把库换回去（#14）。"""
    import json as _json
    import shutil as _shutil
    import time as _time

    flag = config.data_dir / "restore.json"
    if not flag.exists():
        return
    try:
        info = _json.loads(flag.read_text(encoding="utf-8"))
        snap = Path(str(info.get("snapshot") or ""))
        # 快照是目录（backup/<note>_<时间戳>/deskpet.db），也可能是单个 .db 文件
        if snap.is_dir():
            snap = snap / "deskpet.db"
        if not snap.exists():
            flag.unlink(missing_ok=True)
            return
        # 先把当前库另存一份，回滚错了还能退回来
        safe_dir = config.data_dir.parent / "backup"
        safe_dir.mkdir(parents=True, exist_ok=True)
        stamp = _time.strftime("%Y%m%d_%H%M%S")
        if config.db_path.exists():
            # K631：和导入的 K630 修复对齐——用 sqlite backup 读，才能把上次异常退出
            # 留在 -wal 里的已提交数据一起带进安全备份；直接 copy2 只拷主文件会丢最近记录。
            safe = safe_dir / f"pre-restore_{stamp}.db"
            try:
                import sqlite3 as _sqlite3
                _src = _sqlite3.connect(str(config.db_path))
                _dst = _sqlite3.connect(str(safe))
                try:
                    _src.backup(_dst)
                    _dst.commit()
                finally:
                    _dst.close()
                    _src.close()
            except Exception:
                _shutil.copy2(config.db_path, safe)
        # 覆盖：连 -wal / -shm 一起清掉，否则会读到旧页
        for suffix in ("-wal", "-shm"):
            p = Path(str(config.db_path) + suffix)
            if p.exists():
                p.unlink(missing_ok=True)
        _shutil.copy2(snap, config.db_path)
    except Exception as _exc:  # 回滚失败也不能让程序起不来
        from .core.safe import log_exc as _log_exc

        _log_exc("restore.apply", _exc)
    finally:
        flag.unlink(missing_ok=True)

def _apply_pending_import() -> None:
    """启动时若存在待导入记忆包，则替换数据库（导入的两段式后半段）。

    K630：替换前先给当前库留一份一致备份，并清掉旧的 -wal/-shm；
    否则上次异常退出残留的旧 WAL 会被套到新库上，导致新数据丢失或库损坏。
    """
    import shutil
    import sqlite3
    import time

    pending = config.data_dir / "import" / "deskpet.db"
    if not pending.exists():
        return
    if config.db_path.exists():
        try:
            safe_dir = config.data_dir.parent / "backup"
            safe_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            safe = safe_dir / f"pre-import-apply_{stamp}.db"
            try:
                src = sqlite3.connect(str(config.db_path))
                dst = sqlite3.connect(str(safe))
                try:
                    src.backup(dst)
                    dst.commit()
                finally:
                    dst.close()
                    src.close()
            except Exception:
                shutil.copy2(config.db_path, safe)
        except Exception:
            pass
    for suffix in ("-wal", "-shm"):
        p = Path(str(config.db_path) + suffix)
        if p.exists():
            p.unlink(missing_ok=True)
    shutil.move(str(pending), str(config.db_path))
    for suffix in ("-wal", "-shm"):
        p = Path(str(pending) + suffix)
        if p.exists():
            p.unlink(missing_ok=True)
    shutil.rmtree(config.data_dir / "import", ignore_errors=True)


def _quiet_asyncio_noise() -> None:
    """把 Windows 上客户端拔线产生的 ConnectionResetError 静音（2026-11-25）。

    这类报错来自 asyncio 的 _ProactorBasePipeTransport._call_connection_lost，
    不是我们的代码，既不影响功能也没法处理，只会把日志刷满。
    """
    import asyncio as _aio

    try:
        loop = _aio.get_running_loop()
    except Exception:
        return

    def _handler(_loop, context):
        exc = context.get("exception")
        text = f"{context.get('message') or ''} {exc or ''}"
        if isinstance(exc, ConnectionResetError) or "10054" in text or "_ProactorBasePipeTransport" in text:
            return
        _loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _quiet_asyncio_noise()  # 静音 WS 断连噪声（见函数注释）
    bind_loop(asyncio.get_running_loop())   # 后台线程（重试补发/计费提醒）要推 WS
    # 未捕获异常写本地文件（#72）——尽量早装，后面任何一步崩了都有记录
    from .core import crashlog

    crashlog.install()
    try:
        from .core import stage as _stage

        _st = _stage.backfill()
        if _st:
            from .core.safe import log_info as _log_info

            _log_info("stage.backfill", **{k: v for k, v in _st.items()})
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc

        _log_exc("stage.backfill", _exc)
    _apply_pending_restore()
    _apply_pending_import()
    # 启动即初始化数据库（建表、WAL、默认开关）
    db.get_conn()
    # K517 多角色：读角色注册表，切回上次出场的角色（默认角色原位不动）
    try:
        from .core import characters as _characters

        _characters.ensure()
        _characters.restore_active()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc

        _log_exc("characters.restore_active", _exc)
    # 2026-12-15：把随包分发的形象包铺到用户目录（只补缺，不覆盖用户改动）
    try:
        from .core import petpack as _petpack

        _seeded = _petpack.seed_builtin()
        if _seeded:
            from .core.safe import log_info as _log_info

            _log_info("petpack.seed_builtin", seeded=_seeded)
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc

        _log_exc("petpack.seed_builtin", _exc)
    # 启动自检（#71）：库/模型/隧道三项，只读、不阻止启动，结果进 health
    try:
        from .core import selfcheck

        selfcheck.run()
    except Exception as _exc:
        from .core.safe import log_exc as _log_exc

        _log_exc("selfcheck.run", _exc)
    # M1：D0 版本锁（人格基线 G / prompt / 模型 / 参数；已锁只校验不覆盖）+ 默认否配置路径
    try:
        from .core import m1 as _m1
        from . import db as _db
        _m1.lock_versions(_db.get_conn())
        _m1.ensure_default_nofirst_config(_db.get_conn())
    except Exception as _exc:
        from .core.safe import log_exc as _log_exc
        _log_exc("m1.lock_versions", _exc)
    # 启动快照（防更新丢数据，对应文档 13.2）
    from .core import backup

    backup.snapshot_data("startup")
    # 启动快照越攒越多（实测 4 天 269 份 / 1.1GB），留完顺手按策略清旧。
    # 2026-12-02：原来只清 startup，import/pre_import/before_clear 这几类没人清过，
    # 改成每类都过一遍同一套策略（组内仍受 prune_min 兜底，不会刚装就删）。
    try:
        backup.prune_all()
    except Exception as _exc:
        from .core.safe import log_exc as _log_exc

        _log_exc("backup.prune", _exc)
    # 记下"上次跑的是哪个版本"，升级后第一次启动就能说一句（#91）
    try:
        from . import version as _ver
        from . import settings_store as _ss

        _prev = _ss.get("app.last_version", "")
        if _prev and _prev != _ver.VERSION:
            _ver.UPGRADED_FROM = _prev
        _ss.set("app.last_version", _ver.VERSION)
    except Exception as _exc:
        from .core.safe import log_exc as _log_exc

        _log_exc("version.track", _exc)
    # 启动主动消息定时任务（规则式主动 + 安全回访 + 做梦）
    from .tasks import proactive
    from .tasks import retry_queue

    proactive.start_scheduler()
    # M1 状态核后台 tick（3 分钟一次，0 LLM；启动补算上限在 world_state 内）
    from .tasks import world_tick as _world_tick
    _world_tick.start_scheduler()
    retry_queue.start_worker()
    # 小桌的朋友圈：早中晚随机发真实动态
    from .tasks import moment_scheduler
    moment_scheduler.start_scheduler()
    # 角色自主社交：按性格和关系自己串门、点赞评论、结伴旅行（带空闲门控与随机跳过）
    try:
        from .tasks import social_scheduler
        social_scheduler.start_scheduler()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc
        _log_exc("social.start", _exc)
    # 桌宠日常行为日志：白天轮换空闲行为（看剧/出门/浏览…），给日记和谈资攒素材
    from .memory import activity as _activity_sched
    _activity_sched.start_scheduler()
    # 记忆 3+2：夜间整理 schema/intent（幂等；只写派生结论，不改 RAW/FACT）
    try:
        from .memory import evolve as _memory_evolve
        _memory_evolve.start_scheduler()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc
        _log_exc("memory.evolve.start", _exc)
    # 2026-12-09：升级/重开时补今天这张明信片（只有在今天出过门、还没寄过时才补）
    try:
        from .api import postcard as _pc
        _pc.catch_up_today()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc
        _log_exc("postcard.catch_up_startup", _exc)
    # 长稳监测（CMP-08）：每小时记一行内存/库大小
    from .tasks import memwatch

    memwatch.start()
    # 聊天通道（2026-12-01）：四态单选，一次只走一条；开/关改设置即时生效
    from .tasks import channel as _channel
    _channel.start()

    # 目录自动更新（2026-12-01）：音色库/价格每周联网抓官方页，失败保留旧数据
    try:
        from .core import autocatalog
        autocatalog.start()
    except Exception as _exc:
        from .core.safe import log_exc as _log_exc
        _log_exc('autocatalog.start', _exc)

    # K694：Hub 子任务后台托管/对账 + 未汇报结果补报（跨总管轮次与 AI 开关存活）
    try:
        from .assistant import hub_executor as _hub_exec
        _hub_exec.start()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc
        _log_exc("assistant.hub_executor.start", _exc)

    # 「关掉就彻底关掉」（2026-11-22）：页面每 20 秒 ping 一次，
    # 120 秒没心跳就自己退出——否则用户关了网页，进程还在后台挂着。
    import threading as _th

    from .api import admin as _admin
    _stop_evt = _th.Event()
    _th.Thread(target=_admin.watchdog, args=(_stop_evt,), daemon=True,
               name="deskpet-watchdog").start()
    yield
    # 优雅停机：关闭连接落盘
    _stop_evt.set()
    try:
        from .core import lifecycle as _lifecycle
        _lifecycle.flush_pending_annotations()
    except Exception as _exc:  # noqa: BLE001
        from .core.safe import log_exc as _log_exc
        _log_exc("main.shutdown_flush_annotations", _exc)
    try:
        from .core import autocatalog
        autocatalog.stop()
    except Exception:
        pass
    _channel.stop()
    try:
        from .assistant import hub_executor as _hub_exec
        _hub_exec.stop()
    except Exception:
        pass
    memwatch.stop()
    db.close_conn()


app = FastAPI(title="AI 对话桌宠 V2", lifespan=lifespan)

# 跨域只放行"自己人"：localhost / 本机回环 / 局域网私有网段 / 内网穿透隧道。
# 2026-11-19 之前是 allow_origins=["*"]——任何网页都能跨域读记忆、发消息（09 §F21）。
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=(
        r"^https?://("
        r"localhost|127\.0\.0\.1|\[::1\]|"
        r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
        r"192\.168\.\d{1,3}\.\d{1,3}|"
        r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
        r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|"
        r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(cpolar\.cn|trycloudflare\.com|ngrok-free\.app)"
        r")(:\d+)?$"
    ),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 不需要令牌的 API：健康检查、配对本身、手机端查询自己是否已配对
_OPEN_API = ("/api/health", "/api/pair/claim", "/api/pair/state")

# 即使配对手机拿到了令牌，也不允许远程执行的"伤库/搬库/导整库"操作。
# 这些操作只对电脑本机开放，避免手机丢失/令牌泄露时把记忆整个清掉或带走。
_LOCAL_ONLY_PREFIXES = (
    "/api/admin",
    "/api/memory/import",
    "/api/memory/export",
    "/api/memory/delete",
    "/api/memory/migrate",
    "/api/memory/versions/rollback",
    "/api/settings/migrate-data",
    "/api/settings/clear-memory",
    "/api/settings/export-memory",
    "/api/settings/open-data-dir",
    "/api/petpack/import",
    "/api/petpack/scan",
    # 密钥/模型配置：配对手机也不能改 Key、换模型地址或触发体检（防止被借用后盗刷/改通道）
    "/api/onboarding/llm",
    "/api/onboarding/test",
    "/api/onboarding/skip",
    "/api/onboarding/models/discover",
    "/api/onboarding/models/fitness",
    "/api/onboarding/models/check",
    "/api/voice/check",
    "/api/voice/voiceprint/reset",
)

# 用户内容静态目录：路径可猜，不能因为不是 /api 就绕过配对鉴权。
# 配对页/壳层自己的静态资源仍公开；这里只保护用户数据目录。
_PROTECTED_STATIC_PREFIXES = (
    "/moments_audio",
    "/backgrounds",
    "/petpacks",
    "/customfonts",
)


def _is_protected_static_path(path: str) -> bool:
    for prefix in _PROTECTED_STATIC_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def _is_local_only_path(path: str) -> bool:
    for prefix in _LOCAL_ONLY_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


@app.middleware("http")
async def access_token_middleware(request: Request, call_next):
    """两道闸门：老口令（X-Access-Token）+ 手机配对令牌（cookie/Bearer）。

    - 电脑本机（loopback）永远放行，那是桌面端自己；
    - 局域网/隧道来的请求：开了"必须配对"就要令牌，否则放行（兼容旧行为）；
    - 老口令只要配置过就继续有效，不影响以前装好的环境。
    """
    from .core import pairing as _pairing

    path = request.url.path
    if _is_local_only_path(path):
        host = request.client.host if request.client else ""
        if not _pairing.is_local_request(host, request.headers):
            return JSONResponse(
                status_code=403,
                content={"detail": "这个操作只能在电脑本机执行", "local_only": True},
            )
    if _is_protected_static_path(path):
        host = request.client.host if request.client else ""
        if not _pairing.authorized(host, request.headers):
            return JSONResponse(
                status_code=401,
                content={"detail": "这台设备还没和电脑配对", "pairing": True},
            )
    if path in ("/", "/index.html"):
        # 首页：没配对的手机不该看到一个"空壳 + 一堆 401"，直接送去配对
        from .core import pairing as _p2

        host = request.client.host if request.client else ""
        if not _p2.is_local_request(host, request.headers) and _p2.require_token() and not _p2.authorized(host, request.headers):
            from fastapi.responses import RedirectResponse

            return RedirectResponse(url="/pair.html")
    if path.startswith("/api") and path not in _OPEN_API:
        if ACCESS_TOKEN and request.headers.get("X-Access-Token", "") == ACCESS_TOKEN:
            return await call_next(request)
        host = request.client.host if request.client else ""
        if not _pairing.authorized(host, request.headers):
            return JSONResponse(
                status_code=401,
                content={"detail": "这台设备还没和电脑配对", "pairing": True},
            )
    return await call_next(request)


app.include_router(support_api.router)
app.include_router(admin_api.router)


app.include_router(caps.router)
app.include_router(safety.router)
app.include_router(session.router)
app.include_router(characters_api.router)
app.include_router(groups_api.router)
app.include_router(social_api.router)
app.include_router(growth_api.router)
app.include_router(message.router)
app.include_router(activity.router)
app.include_router(health.router)
app.include_router(stats_api.router)
app.include_router(memory_source_api.router)
app.include_router(migrate_api.router)
app.include_router(settings_api.router)
app.include_router(weather.router)
app.include_router(features.router)
app.include_router(voice.router)
app.include_router(memory.router)
app.include_router(onboarding.router)
app.include_router(postcard_api.router)
app.include_router(fonts_api.router)
app.include_router(backgrounds_api.router)
app.include_router(identity_api.router)
app.include_router(channel_api.router)
app.include_router(chatlog_api.router)
app.include_router(petpack_api.router)
app.include_router(assistant_api.router)
app.include_router(autonomy_api.router)
app.include_router(_pairing_api.router)
app.include_router(ws_router)
app.include_router(moments_api.router)
app.include_router(hot_topics_api.router)
app.include_router(proactive_audit_api.router)
app.include_router(pet_care_api.router)
app.include_router(focus_timer_api.router)
app.include_router(persona_api.router)
app.include_router(share_api.router)
app.include_router(butler_api.router)


# 朋友圈语音条：本地音频目录（必须在 catch-all 的 "/" 之前挂载）
try:
    from .config import DATA_HOME
    _audio_dir = DATA_HOME / "moments_audio"
    _audio_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/moments_audio", StaticFiles(directory=str(_audio_dir)), name="moments_audio")
except Exception:
    pass

# 自定义字体：用户上传的文件只在本机 data/fonts 下，静态加载给浏览器
try:
    from .api.fonts import FONT_DIR
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/customfonts", StaticFiles(directory=str(FONT_DIR)), name="customfonts")
except Exception:
    pass

# 本地素材包：只读静态提供 webm/png（素材由用户自行导入，不随安装包分发）
try:
    from .core.petpack import PACK_ROOT
    PACK_ROOT.mkdir(parents=True, exist_ok=True)
    app.mount("/petpacks", StaticFiles(directory=str(PACK_ROOT)), name="petpacks")
except Exception:
    pass

# 聊天/朋友圈背景图：用户上传的文件只在本机 data/backgrounds 下
try:
    from .api.backgrounds import BG_DIR
    BG_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/backgrounds", StaticFiles(directory=str(BG_DIR)), name="backgrounds")
except Exception:
    pass

# 前端静态资源：由本地服务托管（第 1 周单机跑通；后续可迁到 Cloudflare Pages）
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
