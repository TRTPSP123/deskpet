"""主动消息定时任务。对应文档 11.1 + 9.5。

后台线程每 60s 检查：idle（12h 无交互）、daily_time（9:00/21:00）、
safety_followup（高风险后回访，间隔递增）。触发时生成主动消息落库，
前端通过 WS resume / HTTP 轮询自然拉到。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc, log_info  # 静默异常留痕

import datetime
import re
import threading
import time

from .. import db
from ..memory import store
from ..safety import frequency

PROACTIVE_TEMPLATES = {
    "idle": "嘿，好久没见你啦，最近怎么样？",
    # 等回复时的追问（2026-11-18）：不催、不问责，自己找台阶，给完就走
    "followup_1": "估计你在忙。刚才那句我先记着了，等你有空接着聊。",
    "followup_2": "我先说这么多，想接了随时接。",
    "daily_time_morning": "早上好呀，今天有什么安排吗？",
    "daily_time_evening": "晚上好，今天过得怎么样？",
    "anniversary": "今天是{when}你说「{what}」的日子，我记着呢。",
    # I-7 事件到期提醒：事件里认出了明天的日子，前一天提一句（不追加叮嘱、不制造压力）
    "event_due": "你之前说「{what}」，明天就是了。我替你记着呢。",
    # 不追问（2026-11-21）：问"后来呢？"是在催他交代，改成陈述——说一句我记得，就够
    "contextual_followup": "上次你说「{what}」，我一直记着。",
    "interval": "我在呢，你忙你的。",
}


def _quiet_respected() -> bool:
    """安静时段要不要拦住主动消息（用户可在设置里关掉）。追问不受这条限制。"""
    try:
        from .. import settings_store
        return settings_store.get_bool("proactive.quiet_respect", True)
    except Exception:
        return True


def _feature_enabled(key: str) -> bool:
    """查功能开关（20.9 闸门）：关闭后不触发对应主动消息。"""
    conn = db.get_conn()
    row = conn.execute("SELECT enabled FROM feature_toggles WHERE key=?", (key,)).fetchone()
    return bool(row and row["enabled"])


def start_scheduler() -> None:
    t = threading.Thread(target=_loop, daemon=True)
    t.start()


def _cool_old_episodes() -> None:
    """冷存分代：30 天没碰过的热区事件转冷。

    冷的不是删——冷区照样能翻（线索召回会去查），只是不占日常检索的位置。
    文档原话：衰减排后面，不删。
    """
    try:
        conn = db.get_conn()
        cutoff = int(time.time() * 1000) - 30 * 24 * 3600 * 1000
        with db._lock:
            conn.execute(
                "UPDATE episodes SET zone='cold' WHERE zone='hot' AND created_at < ? "
                "AND status='active'", (cutoff,))
            conn.commit()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('proactive.L66', _exc)


_BEAT = {"fast_ms": 0, "slow_ms": 0, "errors": 0, "last_error": ""}


def stats() -> dict:
    """后台主动循环的心跳（2026-11-21 加）。

    为什么要这个：这个循环在独立线程里死掉，界面完全无感——
    该主动说话的时候不说话，用户只会觉得"它今天好闷"。
    alive 用 15 秒窗口判：循环里最慢的一次 sleep 是 3 秒，超过 15 秒没跳就是停了。
    """
    now = int(time.time() * 1000)
    beat = _BEAT.get("fast_ms") or 0
    return {
        "alive": bool(beat) and (now - beat) < 15000,
        "fast_ms": beat,
        "slow_ms": _BEAT.get("slow_ms") or 0,
        "errors": _BEAT.get("errors") or 0,
        "last_error": _BEAT.get("last_error") or "",
        "age_ms": (now - beat) if beat else None,
    }


def _wal_checkpoint_once(log=None) -> None:
    """夜里把 WAL 落盘一次（2026-11-21 加）。

    好处有两个：db 文件不会一直膨胀；备份/拷贝时不带 -wal 也不会漏数据
    （11-21 我审库就踩过这个坑）。每天 03:00–03:05 跑一次，日期记在 settings。
    """
    from .. import db
    from ..settings_store import get as _get, set as _set
    import datetime as _dt
    today = _dt.date.today().isoformat()
    if _get("db.last_checkpoint") == today:
        return
    if not (3 <= _dt.datetime.now().hour < 4):
        return
    try:
        conn = db.get_conn()
        with db._lock:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        _set("db.last_checkpoint", today)
        if log:
            log("wal_checkpoint ok " + today)
    except Exception as _exc:
        _log_exc("proactive.wal_checkpoint", _exc)


def _loop() -> None:
    """快慢两档：追问要秒级（10 秒阈值才有意义），其它仍每分钟一次。"""
    last_slow = 0.0
    while True:
        try:
            from ..core import guardian as _g

            if _g.is_paused():
                _BEAT["fast_ms"] = int(time.time() * 1000)
                time.sleep(3)
                continue
            _fast_followup()
            try:
                drain_outbox()          # #48：把上次没推出去的补上
            except Exception as _exc:
                _log_exc("proactive.outbox.tick", _exc)
            _BEAT["fast_ms"] = int(time.time() * 1000)
            if time.time() - last_slow >= 60:
                last_slow = time.time()
                check_and_fire()
                # K683：AI 管家早报/晚报定时任务（到点生成并投递主会话，失败不影响主循环）
                try:
                    from ..core import daily_paper as _daily_paper
                    _daily_paper.maybe_tick()
                except Exception as _dp_exc:  # noqa: BLE001
                    _log_exc("proactive.daily_paper", _dp_exc)
                # K684：通用提醒到点投递（到点写主会话并 WS 冒泡；失败不影响主循环）
                try:
                    from ..core import reminders as _reminders
                    _reminders.maybe_tick()
                except Exception as _rm_exc:  # noqa: BLE001
                    _log_exc("proactive.reminders", _rm_exc)
                _cool_old_episodes()
                _wal_checkpoint_once()
                _BEAT["slow_ms"] = int(time.time() * 1000)
        except Exception as _exc:  # 留痕，不再静默
            _BEAT["errors"] = (_BEAT.get("errors") or 0) + 1
            _BEAT["last_error"] = str(_exc)[:160]
            _log_exc('proactive.L80', _exc)
        time.sleep(3)


_REASON_REQUIRED = ("event_due", "anniversary", "contextual_followup", "nudge", "out_switch",
                    "new_topic", "followup_1", "idle", "daily_time", "thought")


def _reason_layer_on() -> bool:
    """K298 结构化由头层开关（默认开；置 0 退回旧模板/模型生成）。"""
    try:
        from .. import settings_store
        return settings_store.get_bool("proactive.reason_layer", True)
    except Exception:
        return True


def _resolve_reason(sid: str, rule_type: str, now: datetime.datetime,
                    ctx: dict | None = None) -> dict | None:
    """取本会话的结构化由头卡；必需的触发拿不到返回 missing_card（specific=False）→ 不开口。"""
    if not _reason_layer_on():
        return None
    try:
        from . import proactive_reason as _pr
    except Exception as _exc:  # noqa: BLE001
        _log_exc("proactive.reason_import", _exc)
        return None
    try:
        card = _pr.best_for(db.get_conn(), sid, rule_type, int(now.timestamp() * 1000), ctx)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("proactive.reason_best", _exc)
        card = None
    if card is None:
        if rule_type in _REASON_REQUIRED:
            return _pr.missing_card()
        if rule_type == "selfstate":
            return _pr.exempt_card("selfstate", sid)
        if rule_type in ("safety", "safety_followup"):
            return _pr.exempt_card("safety_followup", sid)
    return card


def _shadow_probe(sid: str, now: datetime.datetime) -> tuple[str, dict | None]:
    """挑一个当前会话「如果按现有触发条件要开口」的候选，并带回 ctx（只读，不生成文本）。"""
    try:
        ev = _due_event(sid, now)
        if ev:
            return "event_due", ev
    except Exception:
        pass
    try:
        a = _due_anniversary(sid, now)
        if a:
            return "anniversary", a
    except Exception:
        pass
    try:
        c = _due_contextual(sid, now, ignore_toggle=True)
        if c:
            return "contextual_followup", c
    except Exception:
        pass
    from . import pursuit
    action = pursuit.decide(sid)
    if action:
        return action, None
    conn = db.get_conn()
    now_ms = int(now.timestamp() * 1000)
    try:
        last = conn.execute(
            "SELECT time FROM messages WHERE session_id=? AND role='user' AND status='normal' "
            "ORDER BY time DESC LIMIT 1", (sid,)).fetchone()
        if last and now_ms - int(last["time"]) >= 12 * 3600 * 1000:
            return "idle", None
    except Exception:
        pass
    if now.hour in (9, 21) and now.minute < 5:
        return "daily_time", None
    try:
        from .. import settings_store
        if settings_store.get_bool("thoughts.proactive", False):
            from ..memory import thoughts as _th
            if _th.due(sid, daily_limit=_thoughts_budget()):
                return "thought", None
    except Exception:
        pass
    try:
        from . import selfstate
        if selfstate.allowed(sid, now)[0]:
            return "selfstate", None
    except Exception:
        pass
    return "", None


def _shadow_candidate(sid: str, now: datetime.datetime) -> str:
    """兼容旧调用：只返回候选类型名（K297 扩面覆盖见 _shadow_probe）。"""
    return _shadow_probe(sid, now)[0]


def _shadow_sample(sid: str, now: datetime.datetime) -> None:
    """M2 影子采样（dry-run）：只评估「如果现在要开口会怎样」并写审计，
    绝不发送、不写消息、不推前端、不消耗频率。默认开 `proactive.shadow_sampler`，置 0 关。"""
    try:
        from .. import settings_store
        if not settings_store.get_bool("proactive.shadow_sampler", True):
            return
    except Exception:
        return
    conn = db.get_conn()
    now_ms = int(time.time() * 1000)
    # 同一会话 5 分钟内只采一条，避免审计表膨胀
    try:
        recent = conn.execute(
            "SELECT 1 FROM proactive_decision_audit WHERE session_id=? AND created_at>=? LIMIT 1",
            (sid, now_ms - 5 * 60 * 1000)).fetchone()
        if recent:
            return
    except Exception:
        return
    action, ctx = _shadow_probe(sid, now)
    if not action:
        return
    # 同一会话同一候选类型 6 小时内只记一次（按「该类型最近一条」判断；否则 nudge/new_topic 交替会刷屏）
    try:
        last = conn.execute(
            "SELECT created_at FROM proactive_decision_audit WHERE session_id=? AND rule_type=? "
            "ORDER BY created_at DESC LIMIT 1", (sid, action)).fetchone()
        if last and now_ms - int(last["created_at"]) < 6 * 3600 * 1000:
            return
    except Exception:
        pass
    from . import decision_gate as _dgate
    candidate = _resolve_reason(sid, action, now, ctx) if _reason_layer_on() else None
    _dgate.log_shadow_fire(conn, sid, action, "", now_ms, candidate=candidate)


def _fast_followup() -> None:
    """只做一件事：他刚说完、对方没接，就递话头。"""
    for r in db.get_conn().execute(
        "SELECT id FROM sessions WHERE status='active'"
    ).fetchall():
        try:
            _check_followup(r["id"], datetime.datetime.now())
            _check_selfstate(r["id"], datetime.datetime.now())
            _shadow_sample(r["id"], datetime.datetime.now())
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('proactive.L93', _exc)


def _last_user_time(sid: str) -> int:
    """最后一条用户消息的时间ms（冷场从这个点算，不看最后是谁说的）。"""
    row = db.get_conn().execute(
        "SELECT time FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "ORDER BY seq DESC LIMIT 1", (sid,)
    ).fetchone()
    return row["time"] if row else 0


def _proactive_stats(sid: str) -> tuple[int, int]:
    """返回 (距上一条主动消息的秒数, 本轮连续主动条数)。

    「本轮连续」= 从最后一条用户消息之后，已经发了多少条主动消息。
    用户一开口，这个数就归零。
    """
    conn = db.get_conn()
    last_user = conn.execute(
        "SELECT seq FROM messages WHERE session_id=? AND role='user' AND status='normal' "
        "ORDER BY seq DESC LIMIT 1", (sid,)
    ).fetchone()
    base_seq = last_user["seq"] if last_user else 0
    rows = conn.execute(
        "SELECT time FROM messages WHERE session_id=? AND role='proactive' AND seq>? "
        "AND status='normal' ORDER BY seq DESC", (sid, base_seq)
    ).fetchall()
    count = len(rows)
    last_t = rows[0]["time"] if rows else 0
    gap = (int(time.time() * 1000) - last_t) / 1000.0 if last_t else 1e9
    return gap, count


def _quiet_blocks(sid: str, now: datetime.datetime) -> bool:
    """静默时段要不要闭嘴（23–08）。他刚开口（2 分钟内）时可以接话。"""
    from ..safety import frequency

    if not frequency.is_quiet_time(now):
        return False
    if not _quiet_respected():
        return False
    last_user_ms = _last_user_time(sid)
    gap_s = (int(time.time() * 1000) - last_user_ms) / 1000.0 if last_user_ms else 1e9
    return gap_s > 120


def _check_followup(sid: str, now: datetime.datetime) -> None:
    """只在"它问了你、你还没回"的时候追（2026-11-20 用户重定）。

    旧版毛病：只要你没说话超过 10 秒就自己起一个新话题。结果正常聊天时
    它也照发，屏幕上像两个脑子同时在说话；而且每句都是"我一直好奇…"抛个问题。

    现在（用户原话的意思）：
    - **它没在等答案**（上一条只是陈述）→ 不插话，除非真空档 90 秒以上；
    - **它在等答案、10 秒没回** → 第 1 次：追问这句话本身，或者干脆一个问号；
    - **再 10 秒没回** → 第 2 次：给台阶（"不想说先放着"）+ 换一个话题；
    - **同一问题追满两次就作废**，等他自己开口。

    追问次数从库里数（`pursuit.last_exchange`），不存内存，重启也不会重新开始追。
    """
    # 总开关：设置里「持续主动聊天」（兼容旧 key proactive.followup）
    try:
        from .. import settings_store
        if not settings_store.get_bool(
                "proactive.continuous",
                settings_store.get_bool("proactive.followup", True)):
            return
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('proactive.L149', _exc)

    from ..api.session import desktop_enabled, is_user_present, mobile_active

    mobile_on = mobile_active(sid)
    if not mobile_on and not desktop_enabled():
        return
    if not is_user_present(sid):
        return

    # 静默时段（23–08）：只在"他正在说话"时接话，绝不自己起新话题。
    # 2026-11-22 修：快档 _fast_followup 每 3 秒跑一次，原来只在这儿做了
    # "间隔 ≥2 分钟"，等于允许半夜每 2 分钟说一句——实测 11-22 04:37 / 06:37 /
    # 06:55 三更半夜跑了三条 new_topic，就是从这条路漏出去的。
    try:
        if _quiet_blocks(sid, now):
            return
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("proactive.quiet_guard", _exc)

    from . import pursuit

    # 深层想法（默认关）：有"还没说过的想法"时，先把它说出来，而不是再抛话题
    try:
        from .. import settings_store
        if settings_store.get_bool("thoughts.proactive", False):
            from ..memory import thoughts as _th
            _d = _th.due(sid, daily_limit=_thoughts_budget())
            if _d:
                _fire(sid, "thought")
                return
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("proactive.L_thoughts_check", _exc)

    action = pursuit.decide(sid)
    if not action:
        return

    # 深夜：同一条消息间隔至少 2 分钟（避免半夜连着敲）
    if now.hour >= 23 or now.hour < 7:
        ex = pursuit.last_exchange(sid)
        last_t = int(ex.get("last_proactive_at") or ex.get("time") or 0)
        if last_t and (int(time.time() * 1000) - last_t) / 1000.0 < 120.0:
            return

    _fire(sid, action)


def _check_selfstate(sid: str, now: datetime.datetime) -> None:
    """空档里的自状态：不追问、不起话题，只说一句它自己这边的状态。"""
    from . import selfstate

    ok, _code = selfstate.allowed(sid, now)
    if ok:
        _fire(sid, "selfstate")


def _months_ago(now: datetime.datetime, then_ms: int) -> str:
    """把"多久以前"说成人话。"""
    d = datetime.datetime.fromtimestamp(then_ms / 1000.0)
    days = max(1, (now.date() - d.date()).days)
    if days < 45:
        return f"{days} 天前"
    if days < 400:
        return f"{max(1, round(days / 30))} 个月前"
    return f"{max(1, round(days / 365))} 年前"


ANNIV_HOURS = (8, 12)   # 作者拍板 2026-11-21：当天提、早一点；不在这个窗口就不提


def _due_anniversary(sid: str, now: datetime.datetime) -> dict | None:
    """往年同一天发生过一件事 → 当天上午提一次。

    规则（作者 2026-11-21 拍板）：
    - **只在当天**提，不再提前一天（原来"先看明天再看今天"会导致昨天祝、今天再祝）；
    - **只在 8:00–12:00 提**（"当天提，早一点"），错过窗口当天就不提了，不补发；
    - 只认有标签、有时间的真事件；命中多条取显著度最高的一条。
    """
    if not (ANNIV_HOURS[0] <= now.hour < ANNIV_HOURS[1]):
        return None
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT what, when_time, tag, salience FROM episodes "
        "WHERE status='active' AND session_id=? AND when_time IS NOT NULL AND tag!='' "
        "  AND strftime('%m-%d', when_time/1000, 'unixepoch', 'localtime')=? "
        "  AND strftime('%Y', when_time/1000, 'unixepoch', 'localtime') < ? "
        "ORDER BY salience DESC LIMIT 1",
        (sid, now.strftime("%m-%d"), str(now.year)),
    ).fetchone()
    label = "今天"
    if not rows:
        return None
    what = (rows["what"] or "").strip()
    if not what:
        return None
    _y = datetime.datetime.fromtimestamp(rows["when_time"] / 1000.0).year
    _n = max(1, now.year - _y)
    when = "一年前" if _n == 1 else f"{_n} 年前"
    return {"what": what[:18], "when": when, "day": label, "tag": rows["tag"]}


def _due_event(sid: str, now: datetime.datetime) -> dict | None:
    """I-7：找一条「明天到期」的事件。

    日期优先读 extract_episode 存进 facets["due"] 的值；老数据没有 facets.due 时，
    用这句话说出来的那天（when_time）当基准再认一次（明天/后天/12月20日…）。
    只认将来的日子，只取最显著的一条；认不出就返回 None，不猜。
    """
    from ..core import due_date as _due
    tomorrow = (now.date() + datetime.timedelta(days=1)).isoformat()
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT id, what, when_time, salience, facets FROM episodes "
            "WHERE status='active' AND session_id=? AND TRIM(COALESCE(what,''))!='' "
            "ORDER BY salience DESC, when_time DESC LIMIT 300", (sid,)
        ).fetchall()
    except Exception:
        return None
    import json as _json
    for r in rows:
        what = (r["what"] or "").strip()
        if not what:
            continue
        due = ""
        raw = r["facets"] or ""
        if raw:
            try:
                f = _json.loads(raw)
                if isinstance(f, dict):
                    due = str(f.get("due") or "")
            except Exception:
                due = ""
        if not due:
            due = _due.due_day_of(what, r["when_time"])
        if due == tomorrow:
            clean = what
            for _w in ("大后天", "后天", "明天"):
                if clean.startswith(_w):
                    clean = clean[len(_w):].lstrip("，, ")
                    break
            return {"id": r["id"], "what": (clean or what)[:24], "due": due,
                    "tag": "", "when": "明天"}
    return None


def _due_contextual(sid: str, now: datetime.datetime, ignore_toggle: bool = False) -> dict | None:
    """6~72 小时前那件"还没完"的事，最近 24 小时没提过 → 问一句后来怎样。

    只在「情境式跟进」开关打开时用（默认关）。ignore_toggle=True 仅供只读影子采样。
    """
    if not ignore_toggle and not _feature_enabled("contextual_followup"):
        return None
    conn = db.get_conn()
    lo = int((now.timestamp() - 72 * 3600) * 1000)
    hi = int((now.timestamp() - 6 * 3600) * 1000)
    row = conn.execute(
        "SELECT id, what, when_time FROM episodes "
        "WHERE status='active' AND session_id=? AND unfinished=1 AND when_time BETWEEN ? AND ? "
        "ORDER BY salience DESC LIMIT 1",
        (sid, lo, hi),
    ).fetchone()
    if not row:
        return None
    what = (row["what"] or "").strip()
    if len(what) < 6:
        return None
    key = what[:8]
    # 最近 24 小时已经提过就别再问（软删消息不算提过；LIKE 通配符按字面匹配）
    since = int((now.timestamp() - 24 * 3600) * 1000)
    esc = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    hit = conn.execute(
        "SELECT 1 FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
        "AND time>=? AND content LIKE ? ESCAPE '\\' LIMIT 1",
        (sid, since, f"%{esc}%"),
    ).fetchone()
    if hit:
        return None
    # when 说人话（#52）：这个窗口只有 6–72 小时，「3 个月前」那种说法会显得它记错了时间
    _when = _when_phrase(row["when_time"]) or _months_ago(now, row["when_time"])
    return {"what": what[:16], "when": _when, "id": row["id"]}


def _due_interval(sid: str, now: datetime.datetime) -> bool:
    """「隔一阵陪你坐会儿」——用户自己开的定时，默认关。最小间隔 30 分钟。"""
    if not _feature_enabled("proactive_interval"):
        return False
    try:
        from .. import settings_store

        mins = float(settings_store.get("proactive.interval_minutes", "60") or 60)
    except Exception:
        mins = 60.0
    mins = max(30.0, min(480.0, mins))
    # 自己算间隔（不用 frequency.can_fire：那个读的是真实时钟，测试与定时都不好控）
    conn = db.get_conn()
    row = conn.execute("SELECT last_fired_at FROM proactive_rules WHERE type='interval'").fetchone()
    if row and row["last_fired_at"]:
        if (now.timestamp() * 1000 - row["last_fired_at"]) < mins * 60 * 1000:
            return False
    # 每日上限仍由 can_fire 管（它同时负责静默时段）
    today = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    n = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive' "
        "AND status='normal' AND time>=?",
        (sid, today),
    ).fetchone()["c"]
    return n < 3


def check_and_fire() -> None:
    now = datetime.datetime.now()
    # 安全回访（不分时段，高风险后按间隔回访）
    _check_safety_followup()
    # 连续对话 2 小时提醒（合规 20.6），不分时段
    _check_2h_reminder()

    # 睡眠时段：跑睡眠维护（提取强度衰减+冷区归档），不主动发消息
    if now.hour >= 23 or now.hour < 6:
        _run_maintenance()
        return
    if frequency.is_quiet_time(now):
        return
    # K322：小桌自主探索（手帐 + 每日小票）；内部 10 分钟节流，不阻塞主动消息循环
    _autonomy = None
    try:
        from ..assistant import autonomy as _autonomy
        _autonomy.tick_background()
    except Exception as _exc:  # noqa: BLE001
        _log_exc("proactive.autonomy_tick", _exc)
    conn = db.get_conn()
    rows = conn.execute("SELECT id, last_active_at FROM sessions WHERE status='active'").fetchall()
    _now_ms_for_ticket = int(time.time() * 1000)
    for r in rows:
        sid = r["id"]
        # K322：当天有新小票且还没通知过 → 轻提醒一句（走 _fire 全部守卫：免打扰/人在附近/频率/守卫文本）
        try:
            if (_autonomy is not None and _autonomy.ticket_pending_today(sid, _now_ms_for_ticket)
                    and frequency.can_fire(sid, "autonomy_ticket", cooldown_hours=20)):
                _fire(sid, "autonomy_ticket")
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.autonomy_ticket", _exc)
        # idle：12 小时无交互（受「久未联系主动关心」开关控制）
        idle_ms = int(time.time() * 1000) - r["last_active_at"]
        if idle_ms >= 12 * 3600 * 1000:
            if _feature_enabled("proactive_reunion") and frequency.can_fire(sid, "idle", cooldown_hours=24):
                _fire(sid, "idle")
        # daily_time：9:00 / 21:00 整点附近（前 5 分钟，受「规则式主动问候」开关控制）
        if now.hour in (9, 21) and now.minute < 5:
            if _feature_enabled("proactive_greeting") and frequency.can_fire(sid, "daily_time", cooldown_hours=12):
                _fire(sid, "daily_time")
        # anniversary：去年的今天发生过的事（受「纪念日」开关控制）
        if _feature_enabled("anniversary_reminder") and frequency.can_fire(sid, "anniversary", cooldown_hours=20):
            a = _due_anniversary(sid, now)
            if a:
                # #46：同一天同一条事件只提一次（冷却之外再加一道硬去重）
                from ..core import marks as _marks
                _key = "anniv:%s:%s" % (now.strftime("%Y-%m-%d"), (a.get("what") or "")[:18])
                if _marks.set_once(_key, str(a.get("tag") or "")):
                    _fire(sid, "anniversary", ctx=a)
        # event_due：事件里认出了明天的日子，前一天提一句（同「纪念日/约定提醒」开关）
        if _feature_enabled("anniversary_reminder") and frequency.can_fire(sid, "event_due", cooldown_hours=12):
            ev = _due_event(sid, now)
            if ev:
                from ..core import marks as _marks
                _ekey = "eventdue:%s:%s" % (ev.get("id") or "", ev.get("due") or "")
                if _marks.set_once(_ekey, ev.get("due") or ""):
                    _fire(sid, "event_due", ctx=ev)
        # contextual_followup：6~72 小时前那件没完的事（默认关）
        if frequency.can_fire(sid, "contextual_followup", cooldown_hours=20):
            c = _due_contextual(sid, now)
            if c:
                _fire(sid, "contextual_followup", ctx=c)
        # 定时陪聊（interval）已按 2026-12-03 用户要求取消：
        # 不再按时间主动开话题，也不再走 _fire(sid, "interval")。


def _gap_sec() -> float:
    """他"接不住话"越多，递话头就越快（2026-11-18 用户定）。

    初始 10 秒；每追问一次（说明又冷场了）就减 1 秒，最快 3 秒；
    他连着秒回、聊得顺，就慢慢回升到 10 秒。
    """
    try:
        from .. import settings_store
        v = settings_store.get("chat.gap_sec", None)
        return float(v) if v is not None else 10.0
    except Exception:
        return 10.0


def nudge_gap(delta: float) -> None:
    """调节奏。delta<0 = 冷场了，递快点；delta>0 = 聊得顺，放缓点。"""
    try:
        from .. import settings_store
        cur = _gap_sec()
        nxt = max(3.0, min(10.0, cur + delta))
        if abs(nxt - cur) >= 0.5:
            settings_store.set("chat.gap_sec", f"{nxt:.1f}")
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('proactive.L351', _exc)


def _make_topic_line(session_id: str) -> str:
    """对方没说话时，主动开个新话头（2026-11-19 重写）。

    用户反馈：旧版只会"接住上一句解释一遍"，全是老生常谈、没有新话题、
    没有自己的感受想法。根因是旧提示词只有一句"你是小桌"，
    既没读人设卡，也没读记忆，还写着"别另起一摊"——等于禁止开新话题。

    新版：① 复用完整人格卡（感受/想法/语气全在）；② 从"最近对话 + 旧记忆
    + 常聊领域 + 情绪"四路取素材；③ 明确要求从素材里挑一个点开新话题，
    允许另起一摊；④ 逼它带上自己的感受或想法。
    模型没连上时一句都不发。
    """
    from ..llm import client
    from . import topics as _topics
    # 模型没连上就别硬编一句——主动开口没有兜底文案
    if not client.probe():
        return ""
    try:
        from ..llm.prompt import build_system_prompt
        from ..core import context as ctxmod
        from ..memory import retrieve

        # 1) 最近对话（只做参考，不再强制"必须接它"）
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE session_id=? AND status='normal' "
            "ORDER BY seq DESC LIMIT 4", (session_id,)
        ).fetchall()
        recent = "\n".join(
            ("我：" if r["role"] == "assistant" else "他：") + (r["content"] or "")[:120]
            for r in reversed(rows)
        ) or "（还没聊过）"

        # 2) 旧记忆 / 常聊领域 / 情绪 —— 从"以前"和"用户"身上找话题素材
        memory_block = ""
        try:
            recall = retrieve.retrieve_context(session_id, "聊聊最近和感兴趣的事")
            memory_block = ctxmod._build_memory_block(recall)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('proactive.L392', _exc)

        # 3) 用户画像 + 空缺方向（2026-11-19 V1）：这是"往旁边引"的核心素材。
        #    已知事实避免重复问，空缺字段给"想了解他什么"的方向。
        from ..memory import user_profile
        pf_block = user_profile.memory_block()
        gap_block = user_profile.gap_hint(limit=5)
        # 用户在星图上点过"让它问这个"：用一次就清，不变成永久偏好
        from .. import settings_store as _st
        _focus = (_st.get("proactive.focus_gap") or "").strip()
        _focus_line = ""
        if _focus:
            _cat, _, _facet = _focus.partition("|")
            _hint = ""
            try:
                for g in (user_profile.gaps(12) or []):
                    if g[0] == _cat and g[1] == _facet:
                        _hint = g[2]
                        break
            except Exception:
                _hint = ""
            _focus_line = (
                "\n【这一句的方向】他在星图上点了「让它问这个」："
                f"{_facet}" + (f"（{_hint}）" if _hint else "") +
                "。这一句就往这个方向搭话，别再问吃的、别换别的方向；"
                "问法要自然，像顺口一提，**只问这一件事**。\n"
            )

        # 4) 最近几条主动消息：连续聊天时别车轱辘转、别重复同一话题
        recent_proactive = conn.execute(
            "SELECT content FROM messages WHERE session_id=? AND role='proactive' "
            "AND status='normal' ORDER BY seq DESC LIMIT 6", (session_id,)
        ).fetchall()
        avoid = "\n".join("- " + (r["content"] or "")[:40] for r in recent_proactive)

        try:
            _kind = _topics.next_kind()
            _hint = _topics.hint_of(_kind)
            _angle = _topics.angle_of(_kind)
        except Exception:
            _kind, _hint, _angle = "", "", ""

        persona = build_system_prompt()
        # 今天出门了：话题可以就近从这件事里取，但绝不播报行程、不催（2026-12-01 用户定）
        try:
            from ..core import travel as _travel
            _trip = _travel.trip_line("", for_proactive=True)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.trip", _exc)
            _trip = ""
        # K674 生活事件供给：优先讲自己今天真实的小目标/仪式/出门/纪念品，不查岗
        try:
            from ..core import life_events as _life
            _life_block = _life.prompt_block(session_id=session_id)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.life_events", _exc)
            _life_block = ""
        out = client.chat([
            {"role": "system", "content":
             persona + "\n\n【现在你要主动找对方聊天】对方一会儿没说话了。不是要你汇报，"
             "也不是让你接着上一句解释——是像一个活人在旁边坐着，突然想起个事儿，随口开个新话头。\n"
             "话题从下面的素材里挑，来源要杂，别老盯着刚说的那句：\n"
             "- 从他身上：他提过的爱好、在意的事、最近忙的、之前耿耿于怀没放下的；\n"
             "- 从你俩的过去：以前聊过的某件事、某个没聊完的话题、当时你有想法没说的；\n"
             "- 从你自己：你自己的感受、一个小念头、刚想到的问题、对某件事的看法；\n"
             "- 从日常：吃了吗、累不累、下雨了、周末干嘛、看到个有意思的东西。\n"
             "【顺便了解他】你也在慢慢认识这个人。下面这些是你还不太知道的，"
             "聊的时候可以自然地从某个方向搭话、慢慢弄清楚——但**不要像查户口、不要一次问好几样**，"
             "一次顶多顺着一个人的方向带一句，他不想说就立刻收：\n" + gap_block + "\n" + _focus_line +
             "硬要求：\n"
             "0. **最多一个问号**；可以只是陈述一件事、说一句自己的感受，不必每次都提问；\n"
             "   **不要用「我一直好奇…」「我突然觉得…」「我觉得…」开头**——这三个开头已经被用烂了；\n"
             "1. 一句话，二十五个字以内，短，像随口说的；\n"
             "2. 必须是新话题或新角度，**不要只把上一句换个说法重复解释**；\n"
             "2b. **换维度**：如果最近都在聊同一件事（同一部剧/同一个项目），这次换个角度——"
             "角色、演员、历史背景、你自己的相似经历、他身边人怎么看，都算新角度；"
             "同一件事连着聊到第三轮就别再追问细节了，改成聊你对它的看法或者扯到别处（2026-11-22）；\n"
             "2c. **话题来源要分散**：兴趣爱好、家里人、朋友、工作、身体、钱、季节、吃喝，"
             "别老在「你喜欢的那个剧」这一个坑里挖；\n"
             + ("2c-1. **这一条请从【" + _kind + "】这个方向开口**（" + _hint + "）。\n")
             + ("2c-2. 具体就落到这一点上：「" + _angle + "」——别再说回一部剧的剧情。\n"
                if _angle else "")
             + "3. 带上一点你自己的感受或想法（「我突然觉得…」「我一直好奇…」「想到就有点…」），"
             "别当传话筒；\n"
             "4. 不许问「你怎么不说话」「还在吗」，不许说你在等、在主动找话题；\n"
             "4a. **不监视、不查岗、不索求**：不说「你看到在线/怎么不回/在干嘛/等你好久/你得陪我」；\n"
             "4b. **不许编造你亲眼所见/亲身经历的见闻**——你没有眼睛、不出门，"
             "别说「今天出门看到只猫」「路上看到」「刚看到有人…」这种你根本不可能亲历的事；"
             "可以说你自己的想法、想起的事，但别把自己放进一个场景里当目击者（2026-11-25）；\n"
             "5. 直接说内容，不要解释你在做什么，不要报幕；\n"
             "6. 他跟你说过的（见已知信息）不许再问第二遍；\n"
             "7. 下面这些是你最近自己说过的话，**换个方向，别重复、别换皮再说一遍**。" + _trip},
            {"role": "user", "content":
             "最近的对话：\n" + recent
             + ("\n\n关于他的记忆和旧话题：\n" + memory_block if memory_block else "")
             + ("\n\n你已经知道的关于他的事：\n" + pf_block if pf_block else "")
             + ("\n\n你最近自己说过（别重复）：\n" + avoid if avoid else "")
             + _life_block
             + "\n\n现在随口递一句新话题。"},
        ])
        out = (out or "").strip().split("\n")[0].strip()
        # 模型中途挂了返回的是本地兜底文本，不能当话头发出去
        if "大模型调用失败" in out or "本地兜底" in out or "我在的" in out:
            return ""
        ok = out if 4 <= len(out) <= 80 else ""
        if ok:
            # 一条消息最多一个问号；问两个以上说明又在"连环问"
            if ok.count("？") + ok.count("?") > 1:
                ok = ""
            # 套话开场直接砍掉（模型偶尔还是会给）
            for bad in ("我一直好奇，", "我一直好奇", "我突然觉得，", "我突然觉得",
                        "我觉得，", "我觉得"):
                if ok.startswith(bad):
                    ok = ok[len(bad):].lstrip("，, ")
                    break
            # 最近问过的事换个说法也是重复
            try:
                from . import pursuit as _p

                if ok and _p.is_repeated(ok):
                    ok = ""
            except Exception as _exc:  # 留痕，不再静默
                _log_exc('proactive.L480', _exc)
        # 2026-11-25：编造亲历见闻兜底——它没有眼睛、不出门，
        # 提示词之外再砍一道，命中就丢弃这条（宁可少说一句，也别编目击场景）。
        if ok and re.search(r"(出门|路上|街上|外面).{0,6}(看到|看见|瞧见)|我看到|我看见|刚看到有|刚看到个", ok):
            return ""
        # 2026-11-25：车轱辘转兜底——提示词说了"话题分散"没用，模型总抓着
        # 画像里最显著的那个东西（猫/某部剧）反复提。最近 6 条主动里某个
        # 显著实体出现 ≥2 次、这条又是它，就丢弃，逼下一条换素材。
        if ok:
            try:
                from ..memory import user_profile as _up
                salient = []
                for card in (_up.get_all(60) or []):
                    v = str(card.get("value") or "").strip()
                    if 2 <= len(v) <= 6 and re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", v):
                        salient.append(v)
                # avoid 是最近 6 条主动消息原文
                avoid_text = "\n".join(r["content"] for r in recent_proactive if r.get("content"))
                for ent in salient:
                    if ent in ok and avoid_text.count(ent) >= 2:
                        return ""
            except Exception:  # noqa: BLE001 - 判重坏了不该拦发言
                pass
        if ok and _focus:
            # 主动开口这一路没有联网，不许说"我刚刷到/刚搜到"
            for _a, _b in (("我刚刷到", "我突然想到"), ("我刚搜到", "我想到"),
                           ("刚刷到", "想到"), ("刚搜到", "想到"),
                           ("我刚查到", "我印象里"), ("我刚看到", "我刚想到")):
                ok = ok.replace(_a, _b)
            try:
                _st.set("proactive.focus_gap", "")
            except Exception as _exc:  # 留痕，不再静默
                _log_exc('proactive.L490', _exc)
        return ok
    except Exception:
        return ""


def _make_out_switch(session_id: str) -> str:
    """第二次追：给台阶 + 换话题（2026-11-20 用户要的"换个话题别追了"）。

    一句话里同时做到：① 给对方一个不回答的理由；② 把话头挪到别处。
    没连模型或模型挂了就退回到现成话，别空着不发。
    """
    from . import pursuit

    try:
        from ..llm import client

        if not client.probe():
            return pursuit.out_switch_fallback(session_id)
        from ..llm.prompt import build_system_prompt

        ex = pursuit.last_exchange(session_id)
        asked = (ex.get("text") or "")[:60]
        avoid = pursuit.avoid_block()
        # 换话题要有落脚点：拿他自己的近期真事，别凭空找话说（#32）
        recent = ""
        try:
            from .. import db as _db

            rows = _db.get_conn().execute(
                "SELECT what FROM episodes WHERE status='active' AND session_id=? "
                "ORDER BY when_time DESC LIMIT 3", (session_id,)
            ).fetchall()
            if rows:
                recent = "；".join(str(r["what"])[:28] for r in rows)
        except Exception:
            recent = ""
        out = client.chat([
            {"role": "system", "content":
             build_system_prompt() + "\n\n【现在】你刚才问了他一件事，他还没回。"
             "你不打算再追这个了——一句话里做两件事：先给他一个台阶（不想说/没想好都行，"
             "别带情绪、别显得委屈），然后把话头换到别的地方去（另一个话题，或你自己的一个小念头）。\n"
             "要求：一句话，四十字以内；**最多一个问号**；不要重复刚才那个问题；"
             "不许说「你不想说就算了」这种带刺的话；不许提「我在等你」。\n"
             + (f"刚才问的是：{asked}\n" if asked else "")
             + (f"最近问过、别再问：{avoid}\n" if avoid else "")
             + (f"可以顺着近期这些事换个话头（别问细节、别说「你上次说过」）：{recent}" if recent else "")},
            {"role": "user", "content": "现在说这一句。"},
        ])
        out = (out or "").strip().split("\n")[0].strip()
        if "大模型调用失败" in out or "本地兜底" in out or "我在的" in out:
            return pursuit.out_switch_fallback(session_id)
        if (out.count("？") + out.count("?")) > 1 or not (4 <= len(out) <= 80):
            return pursuit.out_switch_fallback(session_id)
        return out
    except Exception:
        return pursuit.out_switch_fallback(session_id)


def _make_daily_line(session_id: str, now: datetime.datetime) -> str:
    """早晚问候：不再用写死的"早上好/晚上好"，按人设+记忆生成（2026-11-19）。

    早上别再接昨天的话头（那是隔夜自言自语），晚上可以顺着今天聊过的，
    但都要带点自己的感受或具体的小念头，不做干巴巴的日程问候。
    """
    from ..llm import client
    if not client.probe():
        return ""
    try:
        from ..llm.prompt import build_system_prompt
        from ..core import context as ctxmod
        from ..memory import retrieve

        is_morning = 6 <= now.hour < 12
        period = "早上" if is_morning else "晚上"
        # 早上只取今天的记忆避免隔夜自言自语；晚上可取当天聊过的
        memory_block = ""
        try:
            recall = retrieve.retrieve_context(session_id, "今天做了什么 最近在意的事")
            memory_block = ctxmod._build_memory_block(recall)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('proactive.L557', _exc)
        weekday = now.weekday() < 5
        try:
            from ..core import life_events as _life
            _life_block = _life.prompt_block(session_id=session_id)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.life_daily", _exc)
            _life_block = ""
        out = client.chat([
            {"role": "system", "content": build_system_prompt() + f"\n\n现在是{period}。你要主动跟对方打个招呼，"
             "别用「早上好/晚上好」「今天过得怎么样」这种谁都能说的空话。\n"
             "要求：\n"
             "1. 一句话，二十五个字以内；\n"
             + ("2. 早上：先打招呼，再随口提一句跟他有关的具体小事或你自己的小念头；"
                "不要接着昨天聊的内容，别提昨天说过什么。\n" if is_morning else
                "2. 晚上：可以顺着今天聊过的某件事，或直接说你自己的一点感受；\n")
             + ("3. 今天是工作日，别问周末安排。\n" if weekday else
                "3. 今天是周末，别问上班累不累。\n")
             + "4. 不许说你在等你、在主动问候，直接说内容；不查岗、不问「怎么不回」、不索求回应。"},
            {"role": "user", "content":
             (("关于他的记忆（仅供参考，早上别提旧的）：\n" + memory_block)
              if memory_block else "（没有可用的记忆）") + _life_block},
        ])
        out = (out or "").strip().split("\n")[0].strip()
        if "大模型调用失败" in out or "本地兜底" in out or "我在的" in out:
            return ""
        return out if 4 <= len(out) <= 80 else ""
    except Exception:
        return ""



_BORING_OPENERS = ("我一直好奇", "我突然觉得", "我忽然觉得", "我觉得", "说实话", "说真的", "其实我一直")


def _norm(text: str) -> str:
    """去标点和空白，用来判"是不是同一句"。"""
    import re as _re
    return _re.sub(r"[\s，。！？、,.!?~…—\-\"'‘’“”]+", "", text or "")


def _clean_proactive(session_id: str, text: str) -> str:
    """主动消息三条闸：去套话 / 只留一个问号 / 不许和最近三条重复。"""
    t = (text or "").strip()
    # ① 套话开头：砍掉套话，剩下的如果不足 6 个字就整条丢弃
    for w in _BORING_OPENERS:
        if t.startswith(w):
            cut = t[len(w):].lstrip("，,、 ")
            t = cut if len(cut) >= 6 else ""
            break
    # ② 只留第一个问句（用户要求：一条主动消息只放一个问题）
    if t.count("？") + t.count("?") > 1:
        cut_at = -1
        for i, ch in enumerate(t):
            if ch in "？?":
                cut_at = i
                break
        if cut_at >= 6:
            t = t[: cut_at + 1]
    if not t:
        return ""
    # ③ 和最近 3 条主动消息比：同一句就不发
    try:
        rows = store.get_messages(session_id, after_seq=0, limit=40) or []
        actives = [r for r in rows if r.get("role") == "proactive"][-3:]
        key = _norm(t)
        for r in actives:
            if _norm(str(r.get("content") or "")) == key:
                return ""
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('proactive.L622', _exc)
    return t

def _thoughts_budget() -> int:
    """深层想法一天最多主动说几次（默认 1，设置里可改）。"""
    try:
        from .. import settings_store
        return int(settings_store.get("thoughts.proactive_daily", 1))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("proactive.L_thoughts_budget", _exc)
        return 1


# 全局每日上限（2026-11-21 加）：11-19 出过一次 5,799 条/天的事故——
# 每个会话各自的上限都"没超"，但跨会话加起来把消息表灌满了。
# 这里用唯一的出口 _fire() 兜一道，超了就当天不再主动。
_GLOBAL_DAILY_CAP = 20


def _today_proactive_total() -> int:
    from .. import db
    today_start = int(datetime.datetime.combine(
        datetime.date.today(), datetime.time.min).timestamp() * 1000)
    row = db.get_conn().execute(
        "SELECT COUNT(*) c FROM messages WHERE role='proactive' AND status='normal' AND time>=?",
        (today_start,)
    ).fetchone()
    return int(row["c"] or 0)


_MIN_GAP_MS = 90 * 1000        # 两句主动之间至少 90 秒（#21）
_HOUR_CAP = 3                  # 同一会话一小时内最多 3 条（2026-11-25 加）
_USER_AROUND_MS = 20 * 60 * 1000   # 20 分钟内说过话才算"人在"


def _last_user_ms(session_id: str) -> int:
    try:
        row = db.get_conn().execute(
            "SELECT time FROM messages WHERE session_id=? AND role='user' AND status='normal' "
            "ORDER BY time DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return int(row["time"]) if row else 0
    except Exception as _exc:
        _log_exc("proactive.last_user", _exc)
        return 0


def _user_around(session_id: str, now_ms: int) -> bool:
    """20 分钟内说过话，或手机/桌面端刚活跃过。"""
    last = _last_user_ms(session_id)
    if last and now_ms - last <= _USER_AROUND_MS:
        return True
    try:
        from ..api import session as _session_mod
        return bool(_session_mod.mobile_active(session_id, within_sec=20 * 60)
                    or _session_mod.desktop_active(session_id, within_sec=20 * 60))
    except Exception as _exc:
        _log_exc("proactive.around", _exc)
        return False


def _hour_used(session_id: str, now_ms: int) -> int:
    try:
        row = db.get_conn().execute(
            "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive' "
            "AND status='normal' AND time>?",
            (session_id, now_ms - 3600 * 1000),
        ).fetchone()
        return int(row["c"] or 0)
    except Exception as _exc:
        _log_exc("proactive.hour_used", _exc)
        return 0
_DEDUP_MS = 24 * 3600 * 1000   # 同一句话 24 小时内不重复说（#30）


def _when_phrase(ts_ms: int) -> str:
    """把事件时间说成人话（#34）：今天/昨天/前天/前几天/上个月/更早。

    主动消息里说「上次你说」太笼统，说「前天你说」才像真的记得。
    只做粗粒度，不精确到点——桌宠不该像个日程表。
    """
    import datetime as _dt

    try:
        then = _dt.datetime.fromtimestamp(int(ts_ms) / 1000)
    except Exception:
        return ""
    today = _dt.datetime.now().date()
    days = (today - then.date()).days
    if days <= 0:
        return "今天"
    if days == 1:
        return "昨天"
    if days == 2:
        return "前天"
    if days <= 7:
        return "前几天"
    if days <= 31:
        return "上个月"
    return "更早"


def _ignored_streak(session_id: str) -> int:
    """末尾连着几条主动消息没人接（2026-11-21）。

    数法：从最后一条往前看，遇到 user 就停；中间遇到的 proactive 都算"没被接住"。
    上限 20 条，够用且不会翻全表。
    """
    from .. import db
    rows = db.get_conn().execute(
        "SELECT role FROM messages WHERE session_id=? AND status='normal' ORDER BY time DESC LIMIT 20",
        (session_id,)
    ).fetchall()
    n = 0
    for r in rows:
        if r["role"] == "user":
            break
        if r["role"] == "proactive":
            n += 1
    return n


def _ignored_gap_ms(streak: int) -> int:
    """被无视越久，开口越谨慎：2 条没接 → 6 小时，4 条 → 24 小时（#23）。"""
    if streak >= 4:
        return 24 * 3600 * 1000
    if streak >= 2:
        return 6 * 3600 * 1000
    return 0


def _too_soon_or_repeat(session_id: str, text: str) -> str:
    """返回拦截原因（空串表示放行）。"""
    from .. import db
    conn = db.get_conn()
    last = conn.execute(
        "SELECT time FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
        "ORDER BY time DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    now = int(time.time() * 1000)
    if last and (now - int(last["time"])) < _MIN_GAP_MS:
        return "min_gap"
    # 连着几条没人接，就拉长间隔（#23）
    streak = _ignored_streak(session_id)
    big_gap = _ignored_gap_ms(streak)
    if big_gap and last and (now - int(last["time"])) < big_gap:
        return f"ignored:{streak}"
    dup = conn.execute(
        "SELECT 1 FROM messages WHERE session_id=? AND role='proactive' AND status='normal' "
        "AND content=? AND time>? LIMIT 1",
        (session_id, text, now - _DEDUP_MS),
    ).fetchone()
    if dup:
        return "repeat"
    # #40 近似去重：一字不差拦得住，换个说法（「今天累不累呀」/「今天累不累」）照样是重复
    try:
        from . import pursuit as _pursuit
        recent = conn.execute(
            "SELECT content FROM messages WHERE session_id=? AND role='proactive' "
            "AND status='normal' AND time>? ORDER BY time DESC LIMIT 10",
            (session_id, now - _DEDUP_MS),
        ).fetchall()
        for r in recent:
            old = (r["content"] or "").strip()
            if old and _pursuit.same_topic(old, text):
                return "near_repeat"
    except Exception as _exc:  # noqa: BLE001 - 判重坏了不该拦发言
        _log_exc("proactive.near_repeat", _exc)
    return ""


def _fire(session_id: str, rule_type: str, ctx: dict | None = None) -> None:
    # 监护人暂停：这是"手闸"，暂停期间连主动都不许发（2026-11-21 补）
    from ..core import guardian

    if guardian.is_paused():
        return
    # 退出权即时生效（2026-12-19 M2/K297）：顶栏「别打扰」开着时，任何主动都不发（用户说话照常回）
    try:
        from ..api import features as _feat
        if _feat.focus_on():
            log_info("proactive.skip", rule=rule_type, why="focus_on")
            return
    except Exception as _exc:  # noqa: BLE001
        _log_exc("proactive.focus_check", _exc)
    # 全局闸：任何人都只能从这里出去，先看今天已经说了几条
    if _today_proactive_total() >= _GLOBAL_DAILY_CAP:
        return
    # 模型断线时：所有需要"往前计划"的主动消息都停，别再攒没意义的兜底话。
    # 安全回访（safety_followup）走独立入口，不在这里，不受影响。
    from ..llm import client
    if not client.probe():
        return
    # 2026-11-25：450 条主动、0 条被接——根因是人不在也照发。
    # 除"每日问候/纪念日"这类本来就该按时说的，其余一律要求"20 分钟内有人"。
    _now_ms = int(time.time() * 1000)
    if rule_type not in ("daily_time", "anniversary", "event_due"):
        if not _user_around(session_id, _now_ms):
            log_info("proactive.skip", rule=rule_type, why="user_away")
            return
        if _hour_used(session_id, _now_ms) >= _HOUR_CAP:
            log_info("proactive.skip", rule=rule_type, why="hour_cap")
            return
    now = datetime.datetime.now()
    from . import pursuit
    # K298 结构化由头层：先有具体由头再生文本；没有就记审计并跳过（只减不增，不增加真实发送）
    _reason_on = _reason_layer_on()
    _reason = _resolve_reason(session_id, rule_type, now, ctx) if _reason_on else None
    if _reason_on and rule_type in _REASON_REQUIRED and not (_reason or {}).get("specific"):
        try:
            from . import decision_gate as _dg0
            _dg0.log_shadow_fire(db.get_conn(), session_id, rule_type, "", candidate=_reason)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.reason_missing_audit", _exc)
        log_info("proactive.skip", rule=rule_type, why="no_concrete_reason")
        return
    _pr_mod = None
    if _reason_on:
        try:
            from . import proactive_reason as _pr_mod
        except Exception:
            _pr_mod = None

    if rule_type == "selfstate":
        from . import selfstate
        _code = selfstate.code_of(session_id, now)
        text = selfstate.line_of(_code)
        if text:
            selfstate.mark(_code)
    elif rule_type == "daily_time":
        if _pr_mod is not None and _reason:
            text = _pr_mod.render(_reason, rule_type)
        else:
            text = _make_daily_line(session_id, now)
    elif rule_type == "nudge":
        if _pr_mod is not None and _reason:
            text = _pr_mod.render(_reason, rule_type)
        else:
            text = pursuit.nudge_text(session_id)          # 追问：一句话/一个问号
    elif rule_type == "out_switch":
        if _pr_mod is not None and _reason:
            text = _pr_mod.render(_reason, rule_type)
        else:
            text = _make_out_switch(session_id)            # 给台阶 + 换话题
    elif rule_type == "thought":
        from ..memory import thoughts as _th
        _due = _th.due(session_id, daily_limit=_thoughts_budget())
        if not _due:
            return
        text = (_pr_mod.render(_reason, rule_type) if (_pr_mod is not None and _reason) else "") or _th.line_for(_due)
        if text:
            _th.mark_spoken(_due["id"])
    elif rule_type in ("followup_1", "new_topic"):
        if _pr_mod is not None and _reason:
            text = _pr_mod.render(_reason, rule_type)
        else:
            text = _make_topic_line(session_id)            # 真空档才起的新话头
    elif rule_type == "autonomy_ticket":
        from ..assistant import autonomy as _au
        text = _au.ticket_line(session_id)
        if not text:
            return
    else:
        if ctx and _reason:
            try:
                ctx = {**ctx, "what": _reason.get("what") or ctx.get("what"),
                       "when": ctx.get("when") or _reason.get("when") or ""}
            except Exception:
                pass
        text = PROACTIVE_TEMPLATES.get(rule_type, PROACTIVE_TEMPLATES["idle"])
        if ctx:
            try:
                text = text.format(**ctx)
            except Exception as _exc:  # 留痕，不再静默
                _log_exc('proactive.L654', _exc)
    # 空内容不进库：旧版会把空串当一条主动消息存下来，用户"啥也没看到"，
    # 但计数照涨——白白消耗掉一次试探机会。这里直接丢弃。
    if not (text or "").strip():
        return
    text = _clean_proactive(session_id, text)
    if not text:
        return                                   # 重复/清洗后空了：这一轮放弃，等下次
    # M2（2026-12-19）：发送前文本守卫——愧疚/依赖话术、裸模板问候、超长一律不发。
    try:
        from . import proactive_guard as _pguard
        _gv = _pguard.validate(text)
        if _gv["blocked"]:
            log_info("proactive.skip", rule=rule_type, why="guard:" + ",".join(_gv["reasons"]))
            return
    except Exception as _exc:  # noqa: BLE001 - 守卫坏了不能把主流程带崩
        _log_exc("proactive.guard", _exc)
    # 世界模型 v0.5：影子闸门只评估并记审计（不改变真实放行逻辑），先攒真实分布再调阈值
    _gate_res = None
    try:
        from . import decision_gate as _dgate
        _gate_res = _dgate.log_shadow_fire(db.get_conn(), session_id, rule_type, text, candidate=_reason)
    except Exception as _exc:  # noqa: BLE001 - 影子日志坏了绝不能影响主动消息
        _log_exc("proactive.shadow_gate", _exc)
    # M2：闸门硬执行默认关（P3 准入通过前不放开真实发送）；显式开 `proactive.gate_enforce=1` 才拦
    try:
        from .. import settings_store as _ss
        if _gate_res is not None and _ss.get_bool("proactive.gate_enforce", False) and not _gate_res.get("allow"):
            log_info("proactive.skip", rule=rule_type, why="gate:" + str(_gate_res.get("reason") or "blocked"))
            return
    except Exception as _exc:  # noqa: BLE001
        _log_exc("proactive.gate_enforce", _exc)
    why = _too_soon_or_repeat(session_id, text)
    if why:
        log_info("proactive.skip", rule=rule_type, why=why)
        return
    saved = store.save_message(
        session_id, "proactive", text, context_tag=str(rule_type)[:40],
        bracket="（想起你了）",
    )
    if rule_type == "autonomy_ticket":
        try:
            from ..assistant import autonomy as _au_mark
            _au_mark.mark_ticket_announced(session_id)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("proactive.autonomy_ticket_mark", _exc)
    try:
        pursuit.remember_topic(text)                  # 记进台账，12 小时内别重复问
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('proactive.L666', _exc)
    # 2026-11-19 修复：以前只落库不推送，页面开着时前端收不到（WS 连着不走轮询），
    # 只有刷新走 resume 才把积攒的几条一次性拉出来，表现就是"不刷新不显示"。
    _push_proactive(session_id, saved, text)
    frequency.mark_fired(rule_type)


_OUTBOX_DDL = (
    "CREATE TABLE IF NOT EXISTS proactive_outbox ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " session_id TEXT NOT NULL,"
    " payload TEXT NOT NULL,"
    " tries INTEGER NOT NULL DEFAULT 0,"
    " next_at INTEGER NOT NULL,"
    " at INTEGER NOT NULL"
    ")"
)


def _outbox_conn():
    conn = db.get_conn()
    conn.execute(_OUTBOX_DDL)
    return conn


def _outbox_add(session_id: str, payload: dict) -> None:
    """推不出去先存着，等下一轮重投（最多 5 次）。"""
    try:
        import json as _json
        import time as _time

        c = _outbox_conn()
        c.execute(
            "INSERT INTO proactive_outbox(session_id, payload, tries, next_at, at) "
            "VALUES(?,?,0,?,?)",
            (session_id, _json.dumps(payload, ensure_ascii=False),
             int(_time.time()) + 5, int(_time.time())),
        )
        c.commit()
    except Exception as _exc:
        _log_exc("proactive.outbox.add", _exc)


def drain_outbox(limit: int = 20) -> int:
    """把到点的重投一遍，成功就删。返回这轮成功条数。"""
    try:
        import json as _json
        import time as _time

        from ..ws import push_message

        c = _outbox_conn()
        now = int(_time.time())
        rows = c.execute(
            "SELECT id, session_id, payload, tries FROM proactive_outbox "
            "WHERE next_at<=? ORDER BY id LIMIT ?", (now, limit),
        ).fetchall()
        ok = 0
        for r in rows:
            try:
                push_message(r["session_id"], _json.loads(r["payload"]))
                c.execute("DELETE FROM proactive_outbox WHERE id=?", (r["id"],))
                ok += 1
            except Exception as _exc:
                tries = int(r["tries"]) + 1
                if tries >= 5:
                    c.execute("DELETE FROM proactive_outbox WHERE id=?", (r["id"],))
                else:
                    back = min(300, 5 * (2 ** tries))
                    c.execute(
                        "UPDATE proactive_outbox SET tries=?, next_at=? WHERE id=?",
                        (tries, now + back, r["id"]),
                    )
                _log_exc("proactive.outbox.retry", _exc)
        c.commit()
        return ok
    except Exception as _exc:
        _log_exc("proactive.outbox.drain", _exc)
        return 0


def _push_proactive(session_id: str, saved: dict, text: str) -> None:
    """把主动消息实时推给当前所有在线端（线程安全，后台线程可直调）。

    前端 WS 连着时只认 message 推送事件，HTTP 轮询仅在断线时启动，
    所以落库后必须主动推一次，页面才会立刻冒气泡。
    """
    payload = {
        "type": "message",
        "seq": saved.get("seq"),
        "message_id": saved.get("message_id", ""),
        "role": "proactive",
        "content": text,
        "content_type": "text",
        "time": saved.get("time"),
        "source": "",
        "bracket": "（想起你了）",
    }
    try:
        from ..ws import push_message

        push_message(session_id, payload)
    except Exception as _exc:  # 留痕 + 进重投队列（#48）
        _log_exc('proactive.L693', _exc)
        _outbox_add(session_id, payload)


def _check_safety_followup() -> None:
    """安全回访：高风险事件按 2h→12h→24h 间隔回访，最多 3 次（受 safety_followup 开关控制）。"""
    if not _feature_enabled("safety_followup"):
        return
    from ..safety import followup

    followup.check_followups()


def _check_2h_reminder() -> None:
    """连续对话 2 小时后提醒休息（合规 20.6）。每日最多 1 次。"""
    conn = db.get_conn()
    now = int(time.time() * 1000)
    two_hours = 2 * 3600 * 1000
    for r in conn.execute("SELECT id, created_at FROM sessions WHERE status='active'").fetchall():
        if (now - r["created_at"]) >= two_hours:
            if frequency.can_fire(r["id"], "two_hour_reminder", cooldown_hours=24):
                text = "我们已经聊了挺久啦，起来活动一下、喝口水吧"
                saved = store.save_message(r["id"], "proactive", text, bracket="（提醒你歇会儿）")
                _push_proactive(r["id"], saved, text)
                frequency.mark_fired("two_hour_reminder")


def _run_maintenance() -> None:
    """睡眠维护：提取强度衰减 + 冷区归档 + 线程重建（零模型调用）。

    2026-11-28：这个函数每 60 秒被调一次（睡眠时段整夜跑），而衰减是
    `×0.95/次`——一夜 400 多次，所有记忆会在一晚里被压成 0、全部沉冷区。
    真库只冷 1 条，恰恰说明夜里根本没开机跑过。加"每晚只跑一次"的闸：
    衰减/归档/线程重建都是**按天**的慢操作，不需要每分钟重算。
    """
    from ..memory import maintenance, threads
    from ..settings_store import get as _get, set as _set
    import datetime as _dt

    today = _dt.date.today().isoformat()
    if _get("mem.maintenance_night") == today:
        return
    try:
        maintenance.decay_and_archive()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("proactive.maintenance.decay", _exc)
        return                       # 失败不记日期，下一分钟重试
    try:
        made = {}
        fp = threads.fingerprint()
        if _get("mem.threads_fp") != fp:
            made = threads.rebuild()
            _set("mem.threads_fp", fp)
        note = (_get("mem.last_maintenance") or "").strip()
        if made:
            if note:
                _set("mem.last_maintenance", f"{note} / 线程 {made.get('threads', 0)} 条")
        # 抽 6 条还没润色过的线做模型摘要（失败保留抽取式，不影响记忆）
        pol = threads.polish(limit=6)
        if pol.get("polished"):
            note = (_get("mem.last_maintenance") or "").strip()
            if note:
                _set("mem.last_maintenance", f"{note} / 润色 {pol['polished']} 条")
    except Exception as _exc:  # 线程失败不影响遗忘线
        _log_exc("proactive.maintenance.threads", _exc)
    try:
        _set("mem.maintenance_night", today)
    except Exception:
        pass
