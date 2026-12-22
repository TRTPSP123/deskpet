"""健康检查。对应文档 3.4：/api/health 返回 db / tunnel 状态。

增补：safety 字段暴露「安全通道是否降级」——模型通道挂了不能静默，
否则用户以为安全还在，实际只剩离线兜底。

再增补（11-19）：version / build / llm.model / llm.provider 一起返回。
理由：用户报障时第一句话常是"它不对劲"，没有版本号就只能靠猜；
这两个字段是排查的第一手坐标。**绝不返回 api_key**。
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from .. import db, version
from ..safety import rules

router = APIRouter()


def _last_maintenance() -> str:
    """上一次夜间维护的结果（由 maintenance.decay_and_archive 写进 settings）。"""
    try:
        from .. import settings_store as _st
        return str(_st.get("mem.last_maintenance") or "")
    except Exception:
        return ""

def _proactive_stats() -> dict:
    try:
        from ..tasks import proactive

        return proactive.stats()
    except Exception as exc:  # 读不到不算故障，但要说清为什么读不到
        return {"alive": False, "error": str(exc)[:120]}


def _qq_stats() -> dict:
    try:
        from ..tasks import qq_bot
        return qq_bot.status()
    except Exception as exc:
        return {"enabled": False, "error": str(exc)[:120]}


def _log_stats() -> dict:
    """日志文件现状：上限 / 保留份数 / 当前大小 / 已滚出的旧文件（#77）。"""
    out = {"max_mb": 10, "keep": 5, "size_mb": 0.0, "rotated": [], "live": False}
    try:
        # 打包态优先报"写入器实际在用"的值：设置改了但还没轮到重读时，两者可能不一致，
        # 这时候报期望值会骗人（#77 第一次真机验证就栽在这里）
        try:
            from ..core import logstate as _ls

            if _ls.is_live():
                st = _ls.get()
                out["max_mb"] = st["max_mb"]
                out["keep"] = st["keep"]
                out["live"] = True
        except Exception:  # noqa: BLE001
            pass
        from .. import settings_store as _st

        s = _st.load() or {}
        if not out["live"]:
            try:
                out["max_mb"] = max(1, min(200, int(s.get("log.max_mb") or 10)))
            except (TypeError, ValueError):
                pass
            try:
                out["keep"] = max(1, min(20, int(s.get("log.keep") or 5)))
            except (TypeError, ValueError):
                pass
        from ..config import DATA_HOME

        d = DATA_HOME / "logs"
        cur = d / "app.log"
        if cur.exists():
            out["size_mb"] = round(cur.stat().st_size / 1048576, 2)
        if d.exists():
            out["rotated"] = sorted(
                [f.name for f in d.iterdir() if f.name.startswith("app.log.")],
                key=lambda n: int(n.rsplit(".", 1)[-1]) if n.rsplit(".", 1)[-1].isdigit() else 0,
            )
    except Exception:  # noqa: BLE001 - 健康检查不能因为读日志状态而 500
        pass
    return out


_TAIL_BYTES = 64 * 1024


def _tail_text(path) -> str:
    """只读日志末尾 64KB：历史趋势只需要最后几十行，不能为它整份读进内存。"""
    size = path.stat().st_size
    keep = min(size, _TAIL_BYTES)
    with path.open("rb") as f:
        if size > _TAIL_BYTES:
            f.seek(size - _TAIL_BYTES)
        raw = f.read(keep)
    text = raw.decode("utf-8", errors="replace")
    if size > _TAIL_BYTES:
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1:]
    return text


def _startup_stats() -> dict:
    """冷启动耗时（#83）：进程内记的最近一次 + startup.log 里的历史。"""
    try:
        from ..core import startup as _st

        cur = _st.get()
        hist = []
        try:
            from ..config import DATA_HOME

            log = DATA_HOME / "logs" / "startup.log"
            if log.exists():
                hist = _st.parse_log(_tail_text(log), limit=10)
        except Exception:  # noqa: BLE001
            hist = []
        return {"ms": cur["ms"], "at": cur["at"], "port": cur["port"], "history": hist}
    except Exception as exc:  # noqa: BLE001
        return {"ms": 0, "at": "", "port": 0, "history": [], "reason": str(exc)[:80]}


def _mem_stats() -> dict:
    """内存占用（#84）：进程内当前/峰值 + mem.log 最近 20 个点。"""
    try:
        from ..core import memwatch as _mw

        cur = _mw.get()
        hist = []
        try:
            from ..config import DATA_HOME

            log = DATA_HOME / "logs" / "mem.log"
            if log.exists():
                hist = _mw.parse_log(_tail_text(log), limit=20)
        except Exception:  # noqa: BLE001
            hist = []
        return {**cur, "history": hist}
    except Exception as exc:  # noqa: BLE001
        return {"mb": 0, "peak": 0, "samples": 0, "history": [], "reason": str(exc)[:80]}


def _selfcheck_stats() -> dict:
    """启动自检结果（#71）。没跑过就返回 {at:0}，前端显示"未跑"。"""
    try:
        from ..core import selfcheck

        return selfcheck.last()
    except Exception as exc:
        return {"at": 0.0, "ms": 0, "reason": str(exc)[:80]}


def _crash_stats() -> dict:
    """最近一次本地崩溃文件（#72），只给文件名和大小，不读内容。"""
    try:
        from pathlib import Path as _P

        from ..config import DATA_HOME

        d = _P(DATA_HOME) / "logs"
        if not d.exists():
            return {"count": 0, "latest": ""}
        items = sorted(d.glob("crash-*.txt"))
        if not items:
            return {"count": 0, "latest": ""}
        last = items[-1]
        return {"count": len(items), "latest": last.name,
                "bytes": last.stat().st_size}
    except Exception as exc:
        return {"count": 0, "latest": "", "reason": str(exc)[:80]}


@router.get("/api/health")
def health(request: Request) -> dict:
    # 健康检查必须保持开放（壳层启动要探活），但不能把隧道地址、费用这些
    # 只该本机/已配对端看到的信息交给陌生人。
    try:
        from ..core import pairing as _pairing
        host = request.client.host if request and request.client else ""
        trusted = _pairing.authorized(host, request.headers)
    except Exception:
        trusted = False

    db_status = "ok"
    db_reason = ""
    try:
        conn = db.get_conn()
        conn.execute("SELECT 1")
    except Exception as _exc:  # 说清是"没权限/被占用/文件坏了"里的哪一种
        db_status = "error"
        db_reason = f"{type(_exc).__name__}: {_exc}"[:160]
    status = "ok" if db_status == "ok" else "error"

    # 隧道地址：手机端要用的那个（免费版 cpolar 会变，所以现取不缓存）
    tunnel_url = ""
    try:
        from ..tools import tunnel as tunnel_mod

        tunnel_url = str(tunnel_mod.current_url() or "")
    except Exception:
        tunnel_url = ""

    safety = rules.safety_status()
    try:
        from ..core import billing

        bill = billing.today() if trusted else {}
    except Exception:
        bill = {}
    if not trusted:
        tunnel_url = ""
    llm_info: dict = {}
    try:
        from ..llm import client as llm_client

        st = llm_client.llm_status()
        llm_info = {
            # available 三态：None=还没探过、True=通、False=不通。
            # probed 用来区分"没探过"和"探过但不通"，否则前端没法说人话。
            "available": st.get("ok"),
            "probed": st.get("ok") is not None,
            "reason": st.get("reason", ""),
        }
        cur = llm_client.current_model()
        # 只放"能对得上账"的坐标：哪家、哪个模型、要不要 thinking。
        # base_url 只留主机名，api_key 一个字都不带。
        host = ""
        try:
            from urllib.parse import urlparse

            host = urlparse(str(cur.get("base_url") or "")).netloc
        except Exception:
            host = ""
        # 偶发空回复/失败没法复现时，这两个计数是唯一线索（2026-11-21 加）
        try:
            llm_info["counters"] = llm_client.counters()
        except Exception:
            llm_info["counters"] = {}
        llm_info.update(
            {
                "provider": str(cur.get("key") or "").split(":")[0],
                "model": str(cur.get("model") or ""),
                "thinking": bool(cur.get("thinking")),
                "host": host,
            }
        )
    except Exception as exc:  # 读不到就给空，健康检查本身不能 500
        llm_info = {"available": False, "reason": f"读取模型状态失败：{exc}"[:120]}
    return {
        "status": status,
        "version": version.VERSION,
        "build": version.BUILD,
        # 升级后第一次启动会有值（#91）：界面拿它说一句「已从 2.0.0 升到 2.1.0」
        "upgraded_from": getattr(version, "UPGRADED_FROM", "") or "",
        "db": db_status,
        "db_reason": db_reason,
        "tunnel": tunnel_url or "n/a",
        "llm": llm_info,
        "billing": bill,
        # 后台主动循环还活着吗（2026-11-21 加）：线程死了界面无感，所以放健康检查里
        "proactive": _proactive_stats(),
        # QQ 机器人（2026-11-26）：开关/线程/连接地址，排障用
        "qq": _qq_stats(),
        # 夜里那句「合并了几条、打折了几条」（#13）——没有就让界面显示"还没跑过"，
        # 不要假装跑过，也不要显示 0 条让人误以为"跑了但什么都没做"
        "maintenance": _last_maintenance(),
        # 日志轮转的现状（#77）：上限、留几份、当前大小、滚出来的旧文件
        "logs": _log_stats(),
        # 冷启动耗时（#83）：最近一次 + 最近十条历史，装完新版看一眼就知道有没有变慢
        "startup": _startup_stats(),
        # 内存（#84）：当前 / 峰值 / 采样条数 + 最近 20 个点
        "mem": _mem_stats(),
        # ok = 双通道正常；degraded = 模型通道不可用，只剩离线兜底
        "safety": "degraded" if safety["degraded"] else "ok",
        # 启动自检（#71）：库/模型/隧道三项，只读结果
        "selfcheck": _selfcheck_stats(),
        # 本地崩溃文件（#72）：有几份、最近那份叫什么（不读内容）
        "crashes": _crash_stats(),
        "safety_detail": {
            "consecutive": safety["consecutive"],
            "total_degraded": safety["total_degraded"],
            "last_reason": safety["last_reason"],
            "last_at": safety["last_at"],
        },
    }
