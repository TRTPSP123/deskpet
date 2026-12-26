"""K694：桌宠侧 Hub 子任务后台托管 / 对账 / 未汇报结果补报。

负责三件事：
1. 桌宠启动、AI 开关重新打开时自动对账 Hub 里 running/queued 的任务：执行器还活着就不动；
   死了先找回真实结果（结果字段/日志/工作区产物），找不到且没被明确取消就按原 task_id 续跑。
2. 任务完成但当时没来得及汇报的，在 AI 开关打开（或桌宠启动时 AI 开着）自动补报一次，
   通过主会话消息 + 现有语音播报链路说出来，并在 Hub 任务记录 reported_at 防重复。
3. 补报/追问时带准确日期口径（今天/昨天/前几天）、员工昵称、中断续跑还是早就完成补报、
   起止时间、产物路径；这些信息都来自 Hub 任务表这份持久“工作区记忆”，跨开关/重启保留。
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
import time
from pathlib import Path

from .. import settings_store
from ..core.safe import log_exc as _log_exc
from . import hub_bridge, lead, nicknames

_LOCK = threading.RLock()
_REPORT_LOCK = threading.RLock()
_THREAD = None
_STOP = threading.Event()
_STATE = {"last_reconcile": 0.0, "enabled_prev": False, "startup_done": False}
RECONCILE_INTERVAL_ENABLED = 5.0
RECONCILE_INTERVAL_DISABLED = 20.0


def _enabled() -> bool:
    try:
        v = settings_store.get("assistant.enabled", False)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)
    except Exception:
        return False


def _today() -> _dt.date:
    raw = str(__import__("os").environ.get("WORKBENCH_HUB_TODAY") or "").strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        try:
            return _dt.date.fromisoformat(raw)
        except ValueError:
            pass
    return _dt.date.today()


def _ts_to_dt(ts_ms) -> _dt.datetime | None:
    try:
        v = int(ts_ms or 0)
        if v <= 0:
            return None
        return _dt.datetime.fromtimestamp(v / 1000.0)
    except Exception:
        return None


def date_word(ts_ms, day_key: str = "", today: _dt.date | None = None) -> tuple[str, str]:
    """返回 (口语日期词, YYYY-MM-DD)。今天/昨天/前天/N天前(YYYY-MM-DD)。"""
    today = today or _today()
    d = None
    if day_key and len(str(day_key)) == 10:
        try:
            d = _dt.date.fromisoformat(str(day_key))
        except ValueError:
            d = None
    if d is None:
        dt = _ts_to_dt(ts_ms)
        d = dt.date() if dt else today
    delta = (today - d).days
    if delta == 0:
        word = "今天"
    elif delta == 1:
        word = "昨天"
    elif delta == 2:
        word = "前天"
    elif delta > 2:
        word = f"{delta}天前"
    elif delta < 0:
        word = f"{-delta}天后"
    else:
        word = str(d)
    return word, d.isoformat()


def _fmt_time(ts_ms) -> str:
    dt = _ts_to_dt(ts_ms)
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "时间未知"


def _plain(text: str, limit: int = 700) -> str:
    s = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())
    if len(s) > limit:
        return s[:limit].rstrip() + "…（完整内容在任务卡里）"
    return s


def task_report(task: dict, today: _dt.date | None = None) -> dict:
    """把一条 Hub 任务（持久工作区记忆）翻译成带日期/员工/中断或补报口径的口语汇报。"""
    tid = str(task.get("id") or "")
    platform = str(task.get("platform") or "")
    emp = nicknames.nickname(platform) if platform else "工作台"
    platform_label = nicknames.label(platform) if platform else "工作台"
    status = str(task.get("status") or "")
    day_key = str(task.get("day_key") or "")
    created = int(task.get("created_at") or 0)
    updated = int(task.get("updated_at") or 0)
    word, day_iso = date_word(created, day_key, today=today)
    start_s = _fmt_time(created)
    end_s = _fmt_time(updated)
    title = str(task.get("title") or task.get("task_title") or "").strip()
    try:
        res = task.get("result_json")
        if not isinstance(res, dict):
            res = json.loads(task.get("result") or "{}")
        if not isinstance(res, dict):
            res = {}
    except Exception:
        res = {}
    reply = str(task.get("reply") or res.get("reply") or "").strip()
    error = str(task.get("error") or "").strip()
    recovered = bool(int(task.get("recovered") or 0))
    try:
        resume_count = int(task.get("resume_count") or 0)
    except Exception:
        resume_count = 0
    artifacts = [str(a) for a in (task.get("artifacts") or []) if str(a or "").strip()]
    if not artifacts:
        try:
            for a in (res.get("artifacts") or []):
                if isinstance(a, dict) and a.get("path"):
                    artifacts.append(str(a["path"]))
                elif isinstance(a, str):
                    artifacts.append(a)
        except Exception:
            pass

    if status == "done":
        if resume_count > 0:
            head = f"补报一条{word}（{day_iso}）的任务：{emp}（{platform_label}）这条之前中断过，后来按原来的任务接着跑完了。"
            kind = "resumed_done"
        elif recovered:
            head = (f"补报一条{word}（{day_iso}）派给{emp}（{platform_label}）的任务："
                    "它中途执行器失联过，后来从结果记录或工作区找回了当时的真实结果，没有重跑。")
            kind = "recovered_done"
        else:
            head = (f"补报一条{word}（{day_iso}）派给{emp}（{platform_label}）的任务："
                    "它当时已经做完了，但结果一直没来得及汇报，现在补给你。")
            kind = "late_done"
    elif status == "failed":
        if "INTERRUPTED" in error.upper() or "中断" in error:
            head = f"{word}（{day_iso}）派给{emp}（{platform_label}）的任务中断了，自动续跑也没能成功，结果没有找回来。"
            kind = "interrupted"
        else:
            head = f"{word}（{day_iso}）派给{emp}（{platform_label}）的任务没跑成。"
            kind = "failed"
    else:
        head = f"{word}（{day_iso}）派给{emp}（{platform_label}）的任务状态是 {status}。"
        kind = "other"

    parts = [head]
    if title:
        parts.append(f"任务名：{title}。")
    parts.append(f"开始时间 {start_s}，结束时间 {end_s}。")
    if reply:
        parts.append("结果：" + _plain(reply))
    elif error:
        detail = error
        if "INTERRUPTED" in detail.upper():
            detail = detail.split(":", 1)[-1].strip() or detail
        parts.append("原因：" + _plain(detail, 300))
    if artifacts:
        parts.append("产物：" + "；".join(artifacts[:8]) + (" 等" if len(artifacts) > 8 else ""))
    text = "".join(parts)
    return {
        "task_id": tid, "text": text, "kind": kind, "status": status,
        "platform": platform, "employee": emp, "platform_label": platform_label,
        "day_key": day_iso, "day_word": word, "title": title,
        "created_at": created, "updated_at": updated,
        "start_text": start_s, "end_text": end_s,
        "recovered": recovered, "resume_count": resume_count,
        "reported_at": int(task.get("reported_at") or 0),
        "artifacts": artifacts,
    }


def _open_hub():
    mod = hub_bridge._load_hub_module()
    hub = mod.Hub(lead.hub_db_path())
    return mod, hub


def reconcile_now(auto_resume: bool = True) -> dict:
    """对账所有 running/queued 任务（幂等；执行器活着不动）。"""
    with _LOCK:
        try:
            dbp = lead.hub_db_path()
            if not dbp.exists():
                return {"ok": True, "skipped": "hub_db_missing", "reconciled": [], "count": 0}
            mod, hub = _open_hub()
            try:
                res = hub.reconcile_all(auto_resume=auto_resume)
            finally:
                try:
                    hub.conn.close()
                except Exception:
                    pass
            _STATE["last_reconcile"] = time.time()
            res["ok"] = True
            return res
        except Exception as exc:  # noqa: BLE001
            _log_exc("assistant.hub_executor.reconcile", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "reconciled": [], "count": 0}


def pending_tasks(limit: int = 10) -> list[dict]:
    try:
        dbp = lead.hub_db_path()
        if not dbp.exists():
            return []
        mod, hub = _open_hub()
        try:
            rows = hub.pending_unreported(limit).get("tasks") or []
            out = []
            for r in rows:
                tid = r.get("id") or ""
                try:
                    arows = hub.conn.execute(
                        "SELECT path FROM artifacts WHERE task_id=? ORDER BY created_at", (tid,)).fetchall()
                    r["artifacts"] = [a["path"] for a in arows]
                except Exception:
                    r["artifacts"] = []
                out.append(r)
            return out
        finally:
            try:
                hub.conn.close()
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_executor.pending", exc)
        return []


def mark_reported(task_id: str) -> bool:
    try:
        mod, hub = _open_hub()
        try:
            hub.mark_reported(task_id)
            return True
        finally:
            try:
                hub.conn.close()
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_executor.mark_reported", exc)
        return False


def deliver_text(text: str, session_id: str = "", source: str = "hub_report", dedupe_tag: str = "") -> dict:
    """写进主会话并走现有 ws 冒泡/语音播报链路（与每日早报晚报同一套）。

    K697：dedupe_tag 落到 messages.context_tag，用于崩溃/并发下的补报去重：
    已有同 tag 消息时只返回原消息（duplicate=True），调用方只补标记，不再重复播报。
    """
    try:
        from ..core import main_session
        from ..memory import store
        from .. import ws as _ws
        from .. import db as _db
        sid = session_id or main_session.current()
        if dedupe_tag:
            try:
                conn = _db.get_conn()
                row = conn.execute(
                    "SELECT seq, id AS message_id, time FROM messages WHERE session_id=? AND context_tag=? "
                    "AND role='assistant' ORDER BY seq DESC LIMIT 1", (sid, dedupe_tag)).fetchone()
                if row:
                    return {"ok": True, "duplicate": True, "session_id": sid, "seq": row["seq"],
                            "message_id": row["message_id"], "time": row["time"]}
            except Exception:
                pass
        saved = store.save_message(
            sid, "assistant", text, source=source, context_tag=dedupe_tag or "")
        try:
            if not dedupe_tag or not saved.get("duplicate"):
                _ws.push_message(sid, {
                    "type": "message", "seq": saved.get("seq"), "message_id": saved.get("message_id", ""),
                    "role": "assistant", "content": text, "content_type": "text",
                    "time": saved.get("time"), "source": source,
                })
        except Exception:
            pass
        return {"ok": True, "session_id": sid, "seq": saved.get("seq"), "time": saved.get("time"),
                "message_id": saved.get("message_id", ""), "duplicate": False}
    except Exception as exc:  # noqa: BLE001
        _log_exc("assistant.hub_executor.deliver", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def report_pending(limit: int = 5, force: bool = False, session_id: str = "") -> dict:
    """把已完成但未汇报的任务自动补报一次；明确取消的任务不会出现在这里。

    K697：加进程内锁 + 消息 context_tag 去重，崩溃在“消息已写、reported_at 未写”之间时
    下次只修标记不重复播报；并发调用同一任务只会有一条消息。
    """
    if not force and not _enabled():
        return {"ok": True, "skipped": "assistant_disabled", "reported": []}
    with _REPORT_LOCK:
        rows = pending_tasks(limit)
        done = []
        repaired = []
        for r in rows:
            try:
                rep = task_report(r)
                if not rep.get("text"):
                    continue
                tid = str(r.get("id") or "")
                delivery = deliver_text(rep["text"], session_id=session_id,
                                        dedupe_tag=f"hub_report:{tid}" if tid else "")
                if delivery.get("ok"):
                    mark_reported(r["id"])
                    if delivery.get("duplicate"):
                        repaired.append({"task_id": tid, "seq": delivery.get("seq")})
                        continue
                    done.append({"task_id": tid, "kind": rep["kind"], "day_word": rep["day_word"],
                                 "title": rep["title"], "seq": delivery.get("seq")})
            except Exception as exc:  # noqa: BLE001
                _log_exc("assistant.hub_executor.report_one", exc)
        return {"ok": True, "reported": done, "repaired": repaired}


def _loop():
    while not _STOP.is_set():
        try:
            enabled = _enabled()
            now = time.time()
            interval = RECONCILE_INTERVAL_ENABLED if enabled else RECONCILE_INTERVAL_DISABLED
            need_reconcile = (now - float(_STATE.get("last_reconcile") or 0)) >= interval
            enabled_prev = bool(_STATE.get("enabled_prev"))
            turned_on = enabled and not enabled_prev
            if (not _STATE.get("startup_done")) or turned_on or need_reconcile:
                _STATE["startup_done"] = True
                # 启动对账不论 AI 开关是否开着：已经跑起来的子任务不能被开关影响；
                # 自动续跑也按“未明确取消就继续”的口径执行。
                reconcile_now(auto_resume=True)
            if enabled:
                # 完成未汇报的补报：开关打开时及时补一次；之后持续兜底（reported_at 防重复）。
                report_pending(limit=5 if turned_on else 2)
            _STATE["enabled_prev"] = enabled
        except Exception as exc:  # noqa: BLE001
            _log_exc("assistant.hub_executor.loop", exc)
        _STOP.wait(1.5)


def start() -> dict:
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return {"ok": True, "running": True}
        _STOP.clear()
        _THREAD = threading.Thread(target=_loop, name="hub-executor-watch", daemon=True)
        _THREAD.start()
        return {"ok": True, "running": True, "started": True}


def stop() -> None:
    _STOP.set()


def state() -> dict:
    return {"alive": bool(_THREAD is not None and _THREAD.is_alive()),
            "enabled": _enabled(), "last_reconcile": _STATE.get("last_reconcile", 0),
            "startup_done": bool(_STATE.get("startup_done"))}