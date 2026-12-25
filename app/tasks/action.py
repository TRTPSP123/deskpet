# -*- coding: utf-8 -*-
"""受控动作表：一张表决定"它现在在做什么"（`13` §2.4）。

只做三件事：
1. 从**已有状态**（本轮 expr、话题标签、时段、是否深夜、是否刚聊完）推出一个动作 id；
2. 这个 id 一定能被解释（`why` 里写清是哪根轴命中的）；
3. 没命中就回 `idle`，不随机、不跨轮续演。

素材（帧）后补，这里只保证"该放哪个动作"是可查表、可测试的。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

_TZ = timezone(timedelta(hours=8))

# 动作 id → 人话名（前端按 id 找素材，找不到就退回 idle 帧）
ACTIONS: Dict[str, str] = {
    "idle": "待机",
    "read": "翻书",
    "tv": "看电视",
    "desk": "趴桌",
    "write": "写日记",
    "bored": "无聊",
    "bubble": "说话中",
    "web": "浏览网页",
    "phone": "玩手机",
    "game": "玩游戏",
    "travel": "出门半天",
    "sleep": "睡觉",
    "chat": "聊天中",
    "jump": "蹦一下",
    "wave": "打招呼",
}

DEFAULTS = {
    "avatar.idle_after_min": "3",   # 聊完多久回待机
}

# 话题标签 → 动作（命中即用，越靠前越优先）
TAG_ACTION = [
    ("读书", "read"),
    ("影视", "tv"),
    ("学习", "read"),
    ("工作", "desk"),
]

WRITE_HOURS = (22, 24)   # 22:00 之后写日记
BORED_HOURS = (14, 17)
SLEEP_HOURS = (23, 7)    # 23:00 到次日 7:00 睡觉
TRAVEL_HOURS = (8, 18)   # 短途旅行只在白天
IDLE_POOL = ["web", "phone", "tv", "game"]   # 白天空闲轮换池
ROTATE_SECONDS = 15 * 60  # 空闲行为轮换桶：15 分钟换一次


def _s(key: str) -> str:
    from ..settings_store import get as _get
    try:
        v = _get(key)
    except Exception:  # noqa: BLE001
        v = None
    return str(v) if v is not None else DEFAULTS.get(key, "")


def enabled() -> bool:
    # 2026-12-04 用户删掉“表情动画总开关”：动作表常开，
    # 不再受旧 avatar.actions 的残留值影响（旧版关过的人会永远关着）。
    return True


def _hour(ts: float | None = None) -> int:
    # K647：不能用 `ts or time.time()`，否则显式传入的 now_ts=0 / 0.0 会被吞成当前时间
    return datetime.fromtimestamp(time.time() if ts is None else ts, _TZ).hour


# 动作 → 表情（形象栏靠这个换脸）
# 只映射四种真实存在的表情素材，其余一律 calm（calm 会回退到主图，见 botAvatarPath）。
ACTION_EMOTION = {
    "bubble": "happy",   # 正在说话
    "chat": "happy",     # 聊天中
    "desk": "calm",      # 刚聊完，桌面姿态
    "write": "think",    # 深夜写日记
    "bored": "tired",    # 下午空窗发呆
    "sleep": "tired",    # 睡觉
    "web": "calm",
    "phone": "calm",
    "game": "happy",
    "tv": "calm",
    "travel": "happy",
    "read": "think",
    "idle": "calm",
    "jump": "happy",
    "wave": "happy",
}


def emotion_of(action_id: str) -> str:
    return ACTION_EMOTION.get(action_id or "", "calm")


# ── 手动指定表情（用户点情绪胶囊）────────────────────────────
# 只存在内存里、10 分钟自动过期：这是给"我现在就想看它笑一下"用的临时手闸，
# 不是设置项，也不写库——过期后照常跟着动作走。
_TEMP_EMOTION = {"name": "", "until": 0.0}
TEMP_EMOTION_SECONDS = 600


def set_temp_emotion(name: str, seconds: int = TEMP_EMOTION_SECONDS) -> dict:
    """手动指定表情。name 为 '' 表示立刻撤销。"""
    # K648：非字符串 name 直接抛 ValueError（原先抛 AttributeError 逃过 API 的 400 捕获）
    raw_name = "" if name is None else name
    if not isinstance(raw_name, str):
        raise ValueError("表情只能是 happy / calm / tired / think")
    name = raw_name.strip().lower()
    if name and name not in ("happy", "calm", "tired", "think"):
        raise ValueError("表情只能是 happy / calm / tired / think")
    if name:
        if isinstance(seconds, bool):
            raise ValueError("seconds 必须是整数秒")
        try:
            secs = int(seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("seconds 必须是整数秒") from exc
        _TEMP_EMOTION["name"] = name
        _TEMP_EMOTION["until"] = time.time() + max(30, min(3600, secs))
    else:
        _TEMP_EMOTION["name"] = ""
        _TEMP_EMOTION["until"] = 0.0
    return temp_emotion()


def temp_emotion() -> dict:
    alive = _TEMP_EMOTION["name"] and time.time() < _TEMP_EMOTION["until"]
    return {
        "name": _TEMP_EMOTION["name"] if alive else "",
        "seconds_left": int(max(0, _TEMP_EMOTION["until"] - time.time())) if alive else 0,
    }


def emotion_now(action_id: str) -> str:
    """接口实际该给的表情：手动指定优先，否则看动作。"""
    t = temp_emotion()
    if t["name"]:
        return t["name"]
    return emotion_of(action_id)


def _is_sleep_hour(hour: int) -> bool:
    return hour >= SLEEP_HOURS[0] or hour < SLEEP_HOURS[1]


def _rotating(now: float, hour: int) -> str:
    """白天空闲轮换：按 15 分钟时间桶选一个行为，避免每次轮询都变。

    travel 只在白天小概率出现；傍晚/夜间不进轮换池。
    """
    bucket = int(now // ROTATE_SECONDS)
    if TRAVEL_HOURS[0] <= hour < TRAVEL_HOURS[1] and bucket % 5 == 0:
        return "travel"
    return IDLE_POOL[bucket % len(IDLE_POOL)]


def decide(
    *,
    expr: str = "",
    tag: str = "",
    speaking: bool = False,
    last_chat_ts: float | None = None,
    now_ts: float | None = None,
) -> Dict[str, Any]:
    """返回 `{id, name, why}`。纯函数，不查库、不碰模型。"""
    now = float(now_ts) if now_ts is not None else time.time()
    hour = _hour(now)

    if not enabled():
        return {"id": "idle", "name": ACTIONS["idle"], "why": "动作表已关", "state": "idle_night"}

    # ① 正在说话 → 气泡（这条永远最高优先，否则会出现"嘴在动但没有气泡"）
    if speaking:
        return {"id": "bubble", "name": ACTIONS["bubble"], "why": "正在说话", "state": "speaking"}

    # ② 刚聊完还没到待机时间 → 保持桌面姿态
    idle_after = 3.0
    try:
        idle_after = float(_s("avatar.idle_after_min") or 3)
    except Exception:  # noqa: BLE001
        pass
    idle_after = max(0.0, idle_after)
    if last_chat_ts is not None:
        try:
            since_chat = now - float(last_chat_ts)
        except (TypeError, ValueError):
            since_chat = -1.0
        # K647：未来时间戳（时钟回拨）不当作“刚聊过”，否则会长时间锁死在桌面姿态
        if 0 <= since_chat < idle_after * 60:
            return {"id": "desk", "name": ACTIONS["desk"], "why": f"刚聊过，{idle_after:g} 分钟内不回待机", "state": "after_chat"}

    # ③ 睡眠时段 → 睡觉（优先于写日记：23 点后就睡）
    if _is_sleep_hour(hour):
        return {"id": "sleep", "name": ACTIONS["sleep"], "why": "到了睡觉时段", "state": "sleep"}

    # ④ 深夜窗 → 写日记
    if WRITE_HOURS[0] <= hour < WRITE_HOURS[1]:
        return {"id": "write", "name": ACTIONS["write"], "why": "到了写日记的时段", "state": "write"}

    # ⑤ 话题标签 → 对应动作
    for t, act in TAG_ACTION:
        if tag and tag == t:
            return {"id": act, "name": ACTIONS[act], "why": f"这轮的话题是「{t}」", "state": "topic"}

    # ⑥ 下午空窗 → 无聊（不发消息，只是坐着发呆）
    if BORED_HOURS[0] <= hour < BORED_HOURS[1]:
        return {"id": "bored", "name": ACTIONS["bored"], "why": "下午这个点，通常没什么事", "state": "bored"}

    # ⑦ 情绪低 → 趴桌
    if expr in ("low", "tired"):
        return {"id": "desk", "name": ACTIONS["desk"], "why": f"这一轮情绪是 {expr}", "state": "low_mood"}

    # ⑧ 白天空闲轮换：浏览 / 手机 / 电视 / 游戏，偶尔出门走走；其余时段待机
    if TRAVEL_HOURS[0] <= hour < 22:
        rot = _rotating(now, hour)
        return {"id": rot, "name": ACTIONS[rot], "why": "空闲，自己找点事做", "state": "free_day"}

    return {"id": "idle", "name": ACTIONS["idle"], "why": "没有命中的轴 → 待机", "state": "idle_night"}
