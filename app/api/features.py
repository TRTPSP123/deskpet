"""额外功能开关接口。对应文档 20.9：闸门总表，改完即时生效。"""
from __future__ import annotations

import time

from fastapi import APIRouter
from pydantic import BaseModel

from .. import db

router = APIRouter()

FOCUS_KEY = "ui.focus_until"


def focus_until() -> int:
    """专注/别打扰的截止时间（ms）。0 表示没开。"""
    try:
        from .. import settings_store
        return int(float(settings_store.get(FOCUS_KEY, "0") or 0))
    except Exception:
        return 0


class FocusIn(BaseModel):
    minutes: int = 0          # 0 = 关掉；>0 = 从现在起多久


@router.get("/api/focus")
def get_focus() -> dict:
    import time
    now = int(time.time() * 1000)
    until = focus_until()
    left = max(0, (until - now) // 60000) if until > now else 0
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
    try:
        from .. import settings_store as _ss
        quiet_why = ""
        if focus_on():
            quiet_why = "你开了别打扰"
        else:
            auto = str(_ss.get("ui.focus_auto", True)).strip().lower()
            if auto not in ("0", "false", "off", "none", ""):
                from ..safety.foreground import fullscreen_active
                if fullscreen_active():
                    quiet_why = "你在全屏，它先不打扰"
        if quiet_why:
            return {"id": "quiet", "name": "安静中", "why": quiet_why,
                    "asset": "", "emotion": "calm", "temp_emotion": {}}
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
            if _c.get("kind") == "travel" and int(_c.get("away_minutes") or 0) > 0:
                info = {"id": "travel", "name": _c.get("label") or _action.ACTIONS.get("travel", "出门半天"),
                        "why": "出门在外，还没回来"}
            else:
                info = _action.decide(last_chat_ts=last)
        except Exception:  # noqa: BLE001 - 行为日志读不到就退回纯函数
            info = _action.decide(last_chat_ts=last)
        aid = info.get("id", "")
        # 动作素材槽（插件文档 P1）：有图就给 URL，没图给空串——前端据此不画，不出现裂图
        try:
            from ..core import action_assets as _aa
            asset = _aa.path(aid, key=str(_now_ms() // 60000))
        except Exception:  # noqa: BLE001
            asset = ""
        return {"id": aid, "name": info.get("name", ""), "why": info.get("why", ""),
                "asset": asset, "emotion": _action.emotion_now(aid),
                "temp_emotion": _action.temp_emotion()}
    except Exception:  # noqa: BLE001 - 动作栏是装饰，不能影响主流程
        return {"id": "", "name": "", "why": ""}


@router.post("/api/pet/emotion")
def pet_emotion(req: dict | None = None) -> dict:
    """手动指定表情（用户点情绪胶囊）。

    body: {"name": "happy"|"calm"|"tired"|"curious", "seconds": 600}
    name 传空串 = 立刻撤销。只存内存、不写库，10 分钟自动过期。
    """
    from ..tasks import action as _action

    body = req or {}
    name = str(body.get("name") or "")
    secs = body.get("seconds") or _action.TEMP_EMOTION_SECONDS
    try:
        st = _action.set_temp_emotion(name, int(secs))
    except ValueError as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, **st}



@router.post("/api/debug/log")
def debug_log(req: dict | None = None) -> dict:
    """界面自证用：把前端实际执行的换脸动作写进 logs/ui-debug.log（只追加，不读）。"""
    import json as _json, time as _time
    from pathlib import Path as _P
    body = req or {}
    try:
        d = _P.home() / 'AppData' / 'Roaming' / 'DeskPet' / 'logs'
        d.mkdir(parents=True, exist_ok=True)
        with (d / 'ui-debug.log').open('a', encoding='utf-8') as f:
            f.write(_json.dumps({'t': _time.strftime('%H:%M:%S'), **body}, ensure_ascii=False) + '\n')
        return {'ok': True}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'error': str(e)}
