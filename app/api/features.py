"""额外功能开关接口。对应文档 20.9：闸门总表，改完即时生效。"""
from __future__ import annotations

import json
import math
import threading
import time

from fastapi import APIRouter
from pydantic import BaseModel

from .. import db
from ..config import DATA_HOME
from ..core.safe import log_exc as _log_exc

router = APIRouter()

FOCUS_KEY = "ui.focus_until"
SESSION_KEY = "ui.focus_session"     # 专注陪伴（番茄钟）那一段，JSON；与手动别打扰分开存

# 手机「通话态」：只在本进程记一个轻量会话状态（不落库、不保存录音）
# 手机网页开始通话 → start + 每 5 秒 heartbeat；电脑端 shell 轮询这个状态，
# 不弹窗、不切页，只挂一个「手机通话中」小胶囊，让桌宠照常按情绪动作回应。
_CALL_LOCK = threading.Lock()
_CALL = {"active": False, "started_at": 0, "last_seen": 0, "session_id": ""}
_CALL_TIMEOUT_MS = 15000
_FOCUS_LOCK = threading.RLock()


def _expire_call_locked(now_ms: int) -> None:
    """调用方已持有 _CALL_LOCK：超时的通话整段作废（含旧 started_at/session_id）。"""
    if _CALL["active"] and now_ms - int(_CALL["last_seen"] or 0) > _CALL_TIMEOUT_MS:
        _CALL["active"] = False
        _CALL["started_at"] = 0
        _CALL["session_id"] = ""


def _call_snapshot(now_ms: int | None = None) -> dict:
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    with _CALL_LOCK:
        _expire_call_locked(now)
        active = bool(_CALL["active"])
        started = int(_CALL["started_at"] or 0) if active else 0
        return {
            "ok": True,
            "active": active,
            "started_at": started,
            "elapsed_ms": max(0, now - started) if active else 0,
            "session_id": str(_CALL["session_id"] or "") if active else "",
        }


def _load_session() -> dict:
    try:
        from .. import settings_store
        raw = settings_store.get(SESSION_KEY, "") or ""
        if not raw:
            return {}
        d = json.loads(raw) if isinstance(raw, str) else dict(raw)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_session(d: dict) -> bool:
    """K630：返回是否真的写盘成功，调用方不再在失败时谎报 ok=True。"""
    try:
        from .. import settings_store
        settings_store.set(SESSION_KEY, json.dumps(d, ensure_ascii=False))
        return True
    except Exception as _exc:
        _log_exc("features.save_session", _exc)
        return False


def focus_session_status() -> dict:
    """专注陪伴状态。到点时只置一次 done_pending，等界面 ack 后才关（防重复提醒/防丢提醒）。"""
    # 读-判断-写-写日志必须串行：并发轮询同一段到点专注时只能落一条 focus_log。
    with _FOCUS_LOCK:
        now = int(time.time() * 1000)
        s = _load_session()
        if not s or s.get("closed"):
            return {"on": False, "minutes": int(s.get("minutes") or 0) if s else 0,
                    "until": 0, "left_sec": 0, "left_min": 0, "done_pending": False}
        until = int(s.get("until") or 0)
        if now < until:
            left = max(0, int(math.ceil((until - now) / 1000.0)))
            return {"on": True, "minutes": int(s.get("minutes") or 0), "until": until,
                    "left_sec": left, "left_min": int(math.ceil(left / 60.0)), "done_pending": False}
        # 到点：标一次 done_pending + 落一条本地记录
        if not s.get("done_pending"):
            s["done_pending"] = True
            if _save_session(s):
                _log_focus_done(s, now)
        return {"on": False, "minutes": int(s.get("minutes") or 0), "until": until,
                "left_sec": 0, "left_min": 0, "done_pending": True}


def _log_focus_done(s: dict, now_ms: int) -> None:
    """一次完整走完的专注，追加一行到 data/focus_log.jsonl（只记时间与时长，别的什么都不记）。"""
    try:
        import datetime
        from ..config import config
        p = config.data_dir / "focus_log.jsonl"
        rec = {
            "minutes": int(s.get("minutes") or 0),
            "started_at": int(s.get("started_at") or 0),
            "finished_at": int(now_ms),
            "at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        # K656：完整专注计入小桌养成（按 started_at 幂等，失败不影响专注记录）
        try:
            from ..tasks import pet_care as _pet_care
            _pet_care.award_focus(int(s.get("minutes") or 0), int(now_ms),
                                  started_at=int(s.get("started_at") or 0))
        except Exception as _exc:
            _log_exc("features.award_focus", _exc)
    except Exception:
        pass


def focus_until() -> int:
    """专注/别打扰的截止时间（ms）。0 表示没开。手动「别打扰」与专注陪伴取较晚的那个。"""
    now = int(time.time() * 1000)
    manual = 0
    try:
        from .. import settings_store
        manual = int(float(settings_store.get(FOCUS_KEY, "0") or 0))
    except Exception:
        manual = 0
    sess = 0
    try:
        st = focus_session_status()
        if st.get("on"):
            sess = int(st.get("until") or 0)
    except Exception:
        sess = 0
    # K657：专注舱（番茄钟状态机）进行中的专注阶段也走同一道「别打扰」闸门
    timer_until = 0
    try:
        from ..tasks import focus_timer as _focus_timer
        timer_until = int(_focus_timer.active_focus_until(now) or 0)
    except Exception:
        timer_until = 0
    best = max(manual, sess, timer_until)
    # K630：文档约定 0 表示没开；之前 `best if best > now else best` 恒返回 best，
    # 过期后仍给非零时间戳，调用方若只判非零会误以为还在专注/别打扰中。
    return best if best > now else 0


def manual_focus_on() -> bool:
    """只管手动「别打扰」那一项（在场状态机要区分"你自己按的"与"全屏自动"）。"""
    try:
        from .. import settings_store
        return int(float(settings_store.get(FOCUS_KEY, "0") or 0)) > int(time.time() * 1000)
    except Exception:
        return False


class FocusIn(BaseModel):
    minutes: int = 0          # 0 = 关掉；>0 = 从现在起多久


@router.get("/api/focus")
def get_focus() -> dict:
    import time
    now = int(time.time() * 1000)
    until = focus_until()
    # 向上取整：刚选了 1 分钟时剩余 59.9 秒也应显示 1 分钟，而不是 0（2026-12-19 K297）
    left = max(0, (until - now + 59999) // 60000) if until > now else 0
    auto = False
    try:
        from .. import settings_store
        from ..safety.foreground import fullscreen_active
        enabled = str(settings_store.get("ui.focus_auto", True)).strip().lower()
        auto = enabled not in ("0", "false", "off", "none", "") and fullscreen_active()
    except Exception:
        auto = False
    return {"on": until > now, "until": until, "left_min": left, "auto": auto}


@router.post("/api/focus")
def set_focus(req: FocusIn) -> dict:
    """设"别打扰"：播报和主动消息先停，用户说话它仍然回。

    为什么是分钟而不是布尔：桌宠最常见的用法是"接下来一小时别吭声"，
    布尔开关一定会忘关，第二天早上才发现它一晚上没说话。
    """
    import time
    from .. import settings_store
    minutes = max(0, min(720, int(req.minutes or 0)))
    now = int(time.time() * 1000)
    until = 0 if minutes <= 0 else now + minutes * 60000
    settings_store.set(FOCUS_KEY, str(until))
    return {"ok": True, "on": until > now, "until": until, "left_min": minutes}


def focus_on() -> bool:
    import time
    return focus_until() > int(time.time() * 1000)


def _now_ms() -> int:
    return int(time.time() * 1000)


class FeatureIn(BaseModel):
    key: str
    enabled: bool


@router.get("/api/features")
def list_features() -> dict:
    conn = db.get_conn()
    cur = conn.execute(
        "SELECT key, enabled, label, description_on, description_off FROM feature_toggles ORDER BY rowid"
    )
    return {"features": [dict(r) for r in cur.fetchall()]}


@router.post("/api/features")
def set_feature(req: FeatureIn) -> dict:
    conn = db.get_conn()
    with db._lock:
        cur = conn.execute(
            "UPDATE feature_toggles SET enabled=?, updated_at=? WHERE key=?",
            (1 if req.enabled else 0, _now_ms(), req.key),
        )
        conn.commit()
    if cur.rowcount == 0:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="feature not found")
    return {"ok": True, "key": req.key, "enabled": req.enabled}

@router.get("/api/pet/action")
def pet_action() -> dict:
    """它现在在做什么（动作栏用，2026-11-22）。

    只读当前状态、不写库：界面每 30 秒取一次，放在名字旁边一行小字。
    拿不到就给空串，前端不显示——别让界面为这个报错。
    """
    # 安静优先：手动「别打扰」/ 全屏自动，都直接盖掉随机小动作，
    # 让用户一眼看出"它不是没反应，是刻意不出声"
    # 专注陪伴优先于"别打扰"：这是用户主动点「陪我专注 N 分钟」开的，状态栏要说清楚是在陪你专注
    try:
        _sess = focus_session_status()
        if _sess.get("on"):
            return {"id": "focus", "name": "陪你专注中",
                    "why": "还剩 %d 分钟" % int(_sess.get("left_min") or 0),
                    "asset": "", "emotion": "calm", "temp_emotion": {}, "state": "idle"}
    except Exception:
        pass
    # K457–K476：不记仇的小假期——优先于普通安静/场合，说明它自己在待着、不攒提醒也不记欠账
    try:
        from ..core import forgiving_absence as _grace
        _gs = _grace.snapshot()
        if _gs.get("phase") == "away":
            _ut = str(_gs.get("until_text") or "")
            return {"id": "away", "name": "它自己在待着",
                    "why": "小假期中" + (("，到 %s 回来" % _ut) if _ut else "") + "；不攒提醒，也不记欠账",
                    "asset": "", "emotion": "calm", "temp_emotion": {}, "state": "idle"}
    except Exception:
        pass
    # K497–K516：安静一会儿——用户主动点的定时勿扰，优先于普通安静说明剩余时间
    try:
        from ..core import quiet_spell as _quiet
        _qs = _quiet.snapshot()
        if _qs.get("active"):
            _qt = str(_qs.get("until_text") or "")
            return {"id": "quiet_spell", "name": "先安静一会儿",
                    "why": ("到 %s 再出声" % _qt if _qt else "安静一会儿") + "；不冒泡、不提醒，急事点它还在",
                    "asset": "", "emotion": "calm", "temp_emotion": {}, "state": "idle"}
    except Exception:
        pass
    try:
        from .. import settings_store as _ss
        quiet_why = ""
        quiet_name = "安静中"
        if focus_on():
            quiet_why = "你开了别打扰"
        else:
            auto = str(_ss.get("ui.focus_auto", True)).strip().lower()
            if auto not in ("0", "false", "off", "none", ""):
                from ..safety.foreground import fullscreen_active
                if fullscreen_active():
                    quiet_why = "你在全屏，它先不打扰"
        # K437–K456：场合礼仪（开会/写东西/全屏让路）——只在旧逻辑没拦住时补充
        if not quiet_why:
            try:
                from ..core import context_etiquette as _eti
                _es = _eti.snapshot()
                if _es.get("enabled") and _es.get("quiet"):
                    quiet_why = str(_es.get("reason") or "这个场合它先安静")
                    quiet_name = "它先让路了" if _es.get("hide") else "安静陪着"
            except Exception:
                pass
        if quiet_why:
            return {"id": "quiet", "name": quiet_name, "why": quiet_why,
                    "asset": "", "emotion": "calm", "temp_emotion": {}}
    except Exception:
        pass
    # K648：出行状态优先于每日小仪式——人已经在外面时，界面应显示「出门半天」，
    # 不能被 08:00 的桌面小仪式盖掉（K644 出行首分钟回归在早晨窗口暴露）。
    _travel_pre = False
    try:
        from ..memory import activity as _act_pre
        _travel_pre = _act_pre.current("").get("kind") == "travel"
    except Exception:
        _travel_pre = False
    # D3 / E3：每日小仪式（窗口内单次，无气泡无主动消息；安静/别打扰/全屏已在上面先拦截）
    if not _travel_pre:
        try:
            from ..core import rituals as _rituals
            _r = _rituals.current(db.get_conn(), _now_ms())
            if _r:
                from ..tasks import action as _action
                aid = str(_r.get("action_id") or "idle")
                try:
                    from ..core import action_assets as _aa
                    _asset = _aa.path(aid, key=str(_now_ms() // 60000))
                except Exception:
                    _asset = ""
                return {"id": _r["id"], "ritual_id": _r.get("ritual_id"), "action_id": aid,
                        "name": _r["name"], "label": _r["label"],
                        "why": _r.get("why", ""), "asset": _asset,
                        "state": _r.get("state", aid), "default_id": aid,
                        "overridden": False, "anim": _r.get("anim", aid),
                        "emotion": _action.emotion_now(aid),
                        "temp_emotion": _action.temp_emotion(), "ritual": True}
        except Exception:
            pass
    try:
        from ..tasks import action as _action

        # 和 /api/presence/action 对齐：带上最近对话时间，刚聊完的余温才判得准
        last = None
        try:
            row = db.get_conn().execute(
                "SELECT MAX(time) FROM messages WHERE status='normal'"
            ).fetchone()
            if row and row[0]:
                last = float(row[0]) / 1000.0
        except Exception:  # noqa: BLE001
            last = None
        # 半天出行优先（2026-11-29）：人还在外面时，主行为就该一直是"出门半天"，
        # 不能被 15 分钟的空闲轮换跳回"玩游戏"，否则状态栏和实际经历对不上。
        try:
            from ..memory import activity as _act
            _c = _act.current("")
            # K644：刚出门那不到 1 分钟 away_minutes 取整后是 0，原来加 >0 会把「出门在外」
            # 误判成普通空闲动作；只要 current() 判定 kind=travel 就按出行映射。
            if _c.get("kind") == "travel":
                info = {"id": "travel", "name": _c.get("label") or _action.ACTIONS.get("travel", "出门半天"),
                        "why": "出门在外，还没回来"}
            else:
                info = _action.decide(last_chat_ts=last)
        except Exception:  # noqa: BLE001 - 行为日志读不到就退回纯函数
            info = _action.decide(last_chat_ts=last)
        try:
            from ..core import reaction_map as _rm
            info = _rm.apply_to_decision(info)
            _rm.record_trigger(str(info.get("state") or ""), str(info.get("id") or ""))
        except Exception:
            pass
        aid = info.get("id", "")
        # 动作素材槽（插件文档 P1）：有图就给 URL，没图给空串——前端据此不画，不出现裂图
        try:
            from ..core import action_assets as _aa
            asset = _aa.path(aid, key=str(_now_ms() // 60000))
        except Exception:  # noqa: BLE001
            asset = ""
        return {"id": aid, "name": info.get("name", ""), "why": info.get("why", ""),
                "asset": asset, "emotion": _action.emotion_now(aid),
                "state": info.get("state", ""), "default_id": info.get("default_id", aid),
                "overridden": bool(info.get("overridden")),
                "temp_emotion": _action.temp_emotion()}
    except Exception:  # noqa: BLE001 - 动作栏是装饰，不能影响主流程
        return {"id": "", "name": "", "why": ""}


@router.get("/api/pet/reaction-map")
def get_reaction_map() -> dict:
    """K640：状态→动作映射表 + 每状态触发次数（给设置页/诊断用）。"""
    from ..core import reaction_map
    try:
        return reaction_map.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "items": [], "actions": []}


@router.post("/api/pet/reaction-map")
def set_reaction_map(req: dict | None = None) -> dict:
    """K640：改一个状态的映射。body: {state, action}；action 留空=恢复默认。"""
    from fastapi import HTTPException
    from ..core import reaction_map
    body = req or {}
    try:
        return reaction_map.set_mapping(str(body.get("state") or ""), str(body.get("action") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/emotion/loop")
def pet_emotion_loop(limit: int = 20) -> dict:
    """K640：情绪闭环最近记录（反馈/经历）与当前情绪状态。"""
    from ..persona import emotion_loop
    try:
        return emotion_loop.history(limit)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "items": [], "counts": {}, "emotion": {}}


@router.post("/api/pet/emotion/feedback")
def pet_emotion_feedback(req: dict | None = None) -> dict:
    """K640：用户反馈（up/down/correct）→ 修正情绪与关联记忆权重。"""
    from fastapi import HTTPException
    from ..persona import emotion_loop
    body = req or {}
    try:
        return emotion_loop.submit_feedback(
            str(body.get("kind") or ""),
            session_id=str(body.get("session_id") or ""),
            message_id=str(body.get("message_id") or ""),
            note=str(body.get("note") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.post("/api/pet/emotion")
def pet_emotion(req: dict | None = None) -> dict:
    """手动指定表情（用户点情绪胶囊）。

    body: {"name": "happy"|"calm"|"tired"|"curious", "seconds": 600}
    name 传空串 = 立刻撤销。只存内存、不写库，10 分钟自动过期。
    """
    from ..tasks import action as _action

    body = req or {}
    name = str(body.get("name") or "")
    raw_secs = body.get("seconds")
    secs = _action.TEMP_EMOTION_SECONDS if raw_secs is None else raw_secs
    try:
        st = _action.set_temp_emotion(name, secs)
    except (TypeError, ValueError) as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, **st}



class FocusSessionIn(BaseModel):
    minutes: int = 25        # 0 = 取消这次专注


@router.get("/api/focus/session")
def get_focus_session() -> dict:
    """专注陪伴（番茄钟）：25/45/60 分钟。期间沿用「别打扰」闸门（不主动开口），到点提醒一次。"""
    return focus_session_status()


@router.post("/api/focus/session")
def set_focus_session(req: FocusSessionIn) -> dict:
    minutes = max(0, min(180, int(req.minutes or 0)))
    now = int(time.time() * 1000)
    with _FOCUS_LOCK:
        if minutes <= 0:
            s = _load_session()
            if s:
                s["closed"] = True
                s["done_pending"] = False
                if not _save_session(s):
                    return {"ok": False, "error": "保存专注设置失败", **focus_session_status()}
            return {"ok": True, **focus_session_status()}
        s = {"minutes": minutes, "started_at": now, "until": now + minutes * 60000,
             "done_pending": False, "closed": False}
        if not _save_session(s):
            return {"ok": False, "error": "保存专注设置失败", **focus_session_status()}
        return {"ok": True, **focus_session_status()}


@router.post("/api/focus/session/ack")
def ack_focus_session() -> dict:
    """界面已经提醒过"到点了起来走走"：关掉 done_pending，别再响第二遍。"""
    with _FOCUS_LOCK:
        s = _load_session()
        if s:
            s["done_pending"] = False
            s["closed"] = True
            if not _save_session(s):
                return {"ok": False, "error": "保存专注设置失败"}
        return {"ok": True}


@router.get("/api/presence/state")
def get_presence_state() -> dict:
    """在场状态机（2.1.23）：active/idle/away/back/focus/quiet/sleep。

    只读系统空闲时间 + 已有闸门，不读屏幕、不读内容、不落库。界面 15 秒轮询一次。
    """
    from ..tasks import presence_state as _ps
    try:
        return _ps.snapshot()
    except Exception as exc:  # 状态机坏了就当"人在"——绝不能因此把桌宠变哑/变睡
        return {"state": "active", "label": "你在，它醒着", "greet": False,
                "since_sec": 0, "idle_sec": None, "fullscreen": False,
                "manual_quiet": False, "error": type(exc).__name__}


@router.get("/api/pet/occasion")
def pet_occasion() -> dict:
    """今天是什么日子（离线日历：阳历固定节日 / 用户生日；查不到返回空）。只读，不写库。"""
    from ..core import calendar as _cal
    try:
        o = _cal.of()
        return {"ok": True, "occasion": o or {}}
    except Exception as exc:
        return {"ok": False, "occasion": {}, "error": type(exc).__name__}


@router.get("/api/pet/daily-note")
def pet_daily_note(day: str = "") -> dict:
    """J8 今日小签：每天一张本地小纸条（一句它写的话 + 一个只读小问题）。

    纯本地确定性选句，不调模型、不联网、不写库；只在用户点开时由界面读取。
    day 可选 YYYY-MM-DD（缺省为东八区今天），方便自检与回看。
    """
    from ..core import daily_note as _dn
    try:
        return _dn.daily_note(day)
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/report")
def pet_report(period: str = "week", offset: int = 0) -> dict:
    """I-6 周报：用本地记录拼出周/月/年的小结（只读、不调模型、不联网）。"""
    from ..core import report as _report
    try:
        return _report.build_report(period, offset)
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


class CallStateIn(BaseModel):
    action: str = ""
    session_id: str = ""


@router.get("/api/call/state")
def get_call_state() -> dict:
    """电脑端/手机端查询当前是否在「手机通话态」（只在内存里，不落库）。"""
    return _call_snapshot()


@router.post("/api/call/state")
def set_call_state(req: CallStateIn) -> dict:
    """手机网页通话开始/心跳/挂断时上报；start 幂等，heartbeat 续命，end 结束。"""
    action = (req.action or "").strip().lower()
    now = int(time.time() * 1000)
    with _CALL_LOCK:
        # K635：先按超时清掉过期会话，再处理 start/heartbeat。
        # 旧代码只在查询快照时清 active，start 会沿用旧 started_at（elapsed 跨小时），
        # heartbeat 还会把早已过期的会话续活。
        _expire_call_locked(now)
        if action == "start":
            if not _CALL["active"]:
                _CALL["started_at"] = now
            _CALL["active"] = True
            _CALL["last_seen"] = now
            if req.session_id:
                _CALL["session_id"] = str(req.session_id)[:80]
        elif action == "heartbeat":
            if _CALL["active"]:
                _CALL["last_seen"] = now
                if req.session_id:
                    _CALL["session_id"] = str(req.session_id)[:80]
        elif action == "end":
            _CALL["active"] = False
            _CALL["last_seen"] = now
            _CALL["started_at"] = 0
            _CALL["session_id"] = ""
        else:
            return {"ok": False, "error": "action must be start|heartbeat|end"}
    return _call_snapshot(now)


@router.get("/api/music/now")
async def music_now() -> dict:
    """J4 听歌陪伴：只读本机 Windows 媒体会话（歌名/歌手/是否播放），不保存、不联网。

    没有媒体会话 / winrt 不可用时返回空状态，界面安静隐藏胶囊。
    """
    from ..core import music_listen
    try:
        return await music_listen.read_now()
    except Exception as exc:
        return {"ok": False, "supported": False, "has_session": False, "playing": False,
                "status": "none", "title": "", "artist": "", "app": "", "error": type(exc).__name__}


class MusicControlIn(BaseModel):
    action: str = ""


@router.post("/api/music/control")
async def music_control(req: MusicControlIn) -> dict:
    """J4b 听歌陪伴：按用户点击控制当前系统媒体会话（播放/暂停、上一首、下一首）。

    只调用 Windows SMTC 传输控制，不搜索、不选歌、不启动软件；无会话/不支持时安静返回 ok=False。
    """
    from ..core import music_listen
    try:
        return await music_listen.control(req.action)
    except Exception as exc:
        return {"ok": False, "supported": False, "action": str(req.action or ""),
                "performed": False, "has_session": False, "error": type(exc).__name__}


class InteractionIn(BaseModel):
    kind: str = ""
    n: int = 1


@router.post("/api/pet/interaction")
def pet_interaction(req: InteractionIn) -> dict:
    """J3 互动记账：摸头/戳/点脚/拎起/甩出先记着，下次聊天顺口带一句。

    只记动作类型和次数，30 分钟过期；不读屏、不记按键内容、不上传。
    """
    from ..core import interaction_notes as _inotes
    try:
        return _inotes.record(req.kind, req.n)
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/work-status")
def pet_work_status() -> dict:
    """K331：桌宠侧栏的工作台状态胶囊（只读 Hub，最多返回 36 字任务标题）。"""
    try:
        from ..assistant import hub_bridge
        return hub_bridge.work_status()
    except Exception:
        return {"enabled": False, "state": "off", "label": "", "title": "",
                "task_id": "", "nickname": "", "platform": "", "platform_label": "",
                "status_label": "", "updated_at": 0, "elapsed_ms": 0}


class ReminderIn(BaseModel):
    kind: str = ""
    minutes: int = 10


@router.get("/api/pet/micro-life")
def pet_micro_life() -> dict:
    """K357/K358：小窗「今天的小事」：D2 小目标 + 状态 + D3 小仪式 + 专注陪伴（只读、0 LLM）。"""
    from ..core import micro_life
    try:
        return micro_life.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "goals": [], "stats": {},
                "mood": {}, "ritual": {}, "focus": {}, "nudge": {}}


@router.post("/api/pet/micro-life/nudge")
def pet_micro_life_nudge() -> dict:
    """K357：用户主动点「陪它做一小步」：今天开放的小目标各推进 1 tick（3 分钟冷却）。"""
    from ..core import micro_life
    try:
        return micro_life.nudge()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/curiosity")
def pet_curiosity() -> dict:
    """K378/K381：小窗「小发现」：今天的小发现、小本回看与冷却（只读、0 LLM）。"""
    from ..core import curiosity_walk
    try:
        return curiosity_walk.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "today": {"count": 0, "cap": 3, "left": 3,
                "latest": None, "items": []}, "recent": [], "stats": {}, "cooldown": {}, "mood": {}}


@router.post("/api/pet/curiosity/walk")
def pet_curiosity_walk() -> dict:
    """K379：用户点「让它自己转转」：冷却/精力/每日上限内带回一条小发现（不发消息）。"""
    from ..core import curiosity_walk
    try:
        return curiosity_walk.walk()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


class DaybookMarkIn(BaseModel):
    day: str = ""
    bookmarked: bool = True


@router.get("/api/pet/daybook")
def pet_daybook(day: str = "") -> dict:
    """K397/K400：小窗「它的小本」：某天的小事/小仪式/小发现 + 翻页（只读、0 LLM）。"""
    from ..core import daybook
    try:
        return daybook.snapshot(day=day)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "day": "", "entry": {},
                "days": [], "days_count": 0, "prev_day": "", "next_day": "",
                "limits_note": ""}


@router.post("/api/pet/daybook/bookmark")
def pet_daybook_bookmark(req: DaybookMarkIn) -> dict:
    """K401：给某页小本折角 / 展平折角（幂等，只写本地 daybook_marks）。"""
    from fastapi import HTTPException
    from ..core import daybook
    try:
        return daybook.set_bookmark(day=req.day, on=req.bookmarked)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="bad_day") from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/weekbook")
def pet_weekbook(end: str = "") -> dict:
    """K417/K422：小窗「它的一周」：最近七天的小本小历（只读、0 LLM）。"""
    from ..core import weekbook
    try:
        return weekbook.snapshot(end=end)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "days": [], "totals": {},
                "summary": "", "highlight": None, "prev_end": "", "next_end": "",
                "limits_note": ""}


@router.get("/api/pet/etiquette")
def pet_etiquette() -> dict:
    """K437–K456：场合感礼仪策略快照（只返回场合类别，不返回原始进程名/窗口标题）。"""
    from ..core import context_etiquette
    try:
        return context_etiquette.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "enabled": False, "scene": "free", "scene_label": "日常",
                "mode": "free", "mode_label": "照常陪着", "hide": False, "quiet": False,
                "reason": "", "source": "local", "privacy": "", "limits_note": "",
                "suppress": {}, "rules": [], "updated_at": 0, "error": type(exc).__name__}


class EtiquetteRuleIn(BaseModel):
    scene: str = ""
    mode: str = ""


@router.post("/api/pet/etiquette/rule")
def pet_etiquette_rule(req: EtiquetteRuleIn) -> dict:
    """K437–K456：用户按场合切换应对档位（yield/quiet/free），只存本地设置。"""
    from fastapi import HTTPException
    from ..core import context_etiquette
    try:
        return context_etiquette.set_rule(req.scene, req.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/grace")
def pet_grace() -> dict:
    """K457–K476：不记仇的小假期快照（纯本地到期状态；到期自动结算）。"""
    from ..core import forgiving_absence
    try:
        return forgiving_absence.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "phase": "normal", "active": False, "away": False,
                "welcome": False, "days": 0, "until": 0, "until_text": "",
                "remaining_text": "", "returned_days": 0, "welcome_line": "",
                "normal_line": "", "limits_note": "", "options": [1, 3, 7],
                "updated_at": 0, "error": type(exc).__name__}


class GraceAwayIn(BaseModel):
    days: int = 0


@router.post("/api/pet/grace/away")
def pet_grace_away(req: GraceAwayIn) -> dict:
    """K457–K476：开始 1 / 3 / 7 天小假期；非法天数 400。"""
    from fastapi import HTTPException
    from ..core import forgiving_absence
    try:
        return forgiving_absence.start(req.days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.post("/api/pet/grace/back")
def pet_grace_back() -> dict:
    """K457–K476：提前回来；与到期结算同一路径，不补旧提醒。"""
    from ..core import forgiving_absence
    try:
        return forgiving_absence.end_early()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/quiet")
def pet_quiet() -> dict:
    """K497–K516：安静一会儿快照（纯本地到期状态；到期自动结算）。"""
    from ..core import quiet_spell
    try:
        return quiet_spell.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "phase": "normal", "active": False, "ended": False,
                "minutes": 0, "started_at": 0, "until": 0, "until_text": "",
                "remaining_ms": 0, "remaining_text": "", "ended_at": 0,
                "ended_minutes": 0, "quiet_label": "", "normal_line": "",
                "active_line": "", "active_sub": "", "ended_line": "",
                "limits_note": "", "options": [30, 60, 120], "option_items": [],
                "updated_at": 0, "error": type(exc).__name__}


class QuietStartIn(BaseModel):
    minutes: int = 0


@router.post("/api/pet/quiet/start")
def pet_quiet_start(req: QuietStartIn) -> dict:
    """K497–K516：开始安静 30 / 60 / 120 分钟；非法时长 400，小假期中 409。"""
    from fastapi import HTTPException
    from ..core import forgiving_absence
    from ..core import quiet_spell
    try:
        if forgiving_absence.brief().get("active"):
            raise HTTPException(status_code=409, detail="小假期中，先不用再安静一会儿")
        return quiet_spell.start(req.minutes)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.post("/api/pet/quiet/stop")
def pet_quiet_stop() -> dict:
    """K497–K516：提前结束安静一会儿；幂等，不重置提醒。"""
    from ..core import quiet_spell
    try:
        return quiet_spell.stop()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.get("/api/pet/reminders/status")
def pet_reminders_status() -> dict:
    """K331：轻提醒状态（喝水/起身）；轮询时懒触发，到点只返回一张小纸条。"""
    from ..core import gentle_reminders
    try:
        return gentle_reminders.status()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "enabled": {}, "intervals": {}, "quiet": "",
                "reminders": [], "items": [], "error": type(exc).__name__}


@router.post("/api/pet/reminders/ack")
def pet_reminders_ack(req: ReminderIn) -> dict:
    """K331：点「喝过了 / 起来走过了」——清挂起，从现在重新计时。"""
    from ..core import gentle_reminders
    try:
        return gentle_reminders.ack(req.kind)
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.post("/api/pet/reminders/snooze")
def pet_reminders_snooze(req: ReminderIn) -> dict:
    """K331：点「等会儿」——默认 10 分钟后再冒泡。"""
    from ..core import gentle_reminders
    try:
        return gentle_reminders.snooze(req.kind, req.minutes)
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


@router.post("/api/debug/log")
def debug_log(req: dict | None = None) -> dict:
    """界面自证用：把前端实际执行的换脸动作写进 logs/ui-debug.log（只追加，不读）。"""
    import json as _json, os as _os, time as _time
    max_entry = 4096
    max_log = 1024 * 1024
    body = req or {}
    try:
        # 时间戳由服务端最后覆盖，不能由请求体伪造；也限制单条体积，避免一次灌爆日志。
        entry = {**body, "t": _time.strftime("%H:%M:%S")}
        line = _json.dumps(entry, ensure_ascii=False)
        raw_len = len(line.encode("utf-8")) + 1
        if raw_len > max_entry:
            return {"ok": False, "error": "日志内容太大"}
        # 用配置的数据目录，不能写死 C 盘用户目录（APPDATA 被改到 D/F 盘时会写错地方）。
        d = DATA_HOME / "logs"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "ui-debug.log"
        try:
            if p.exists() and p.stat().st_size + raw_len > max_log:
                old = d / "ui-debug.log.1"
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
                _os.replace(p, old)
        except OSError:
            pass
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
