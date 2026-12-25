# -*- coding: utf-8 -*-
"""拟人化·回复节奏引擎（K664，第六/七轮策划第一批落地）。

解决的现象：它秒回。真人从看到你的话到开口有一个「想一下」的空档，机器
0 延迟的回法反而最不像人。这里把「想一下」做成目标延迟，并扣掉模型本来
就花掉的时间——目标是「从你发出到它开口」的总时长，不是额外再罚站。

证据锚点（详见 F 盘第六/七轮报告）：
- Stivers et al. 2009 (PNAS)：10 种语言话轮转换众数 0–200ms、均值约 +208ms。
- Heldner & Edlund 2010：51–55% 的接话间隙 <200ms。→ 接话下限 250ms。
- Nielsen 1993：0.1s 瞬时 / 1s 思维不断 / 10s 注意力上限。→ 封顶 2.5s。
- Gnewuch et al. 2018/2022：约 2.3s 的「思考延迟」对新用户提升社会临场感，
  对熟客反而为负；任务型回复不加延迟。→ 相处 >30 天 ×0.5；任务 ×0。

档位（第六轮参数表）：
  回复 <20 字        总目标 0.5s
  20–59 字           0.5s → 1.67s 线性
  ≥60 字             1.67s → 2.5s 线性，封顶 2.5s
  相处 >30 天        再 ×0.5
  任务型 / 连发未完  0（不额外等）
  模型本身已超时     0（不补睡）

开关：设置 chat.thinking_pace（默认开）。环境变量 DESKPET_PACE=0 整体关（测试用）。
"""
from __future__ import annotations

import os
import re
import time

MAX_DELAY_MS = 2500          # 上限：Nielsen 10s 上限之内取保守值，且照顾体感
BASE_GAP_MS = 250            # 接话间隙下限（第七轮：目标 250ms，区间 200–350ms）
OLD_FRIEND_DAYS = 30.0       # 超过 30 天视为熟客，延迟打五折
DOUBLE_TEXT_GAP_MS = 8000    # 上一条用户消息 8s 内又来一条 → 连发，不抢话
TASK_MULTIPLIER = 0.0
OLD_FRIEND_MULTIPLIER = 0.5

_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:…~～\-—\"'“”‘’（）()《》【】\[\]<>·]+")

# 任务型请求：直接办、不装深沉（只做保守命中，宁可不命中）
_TASK_RE = re.compile(
    r"(几点|几号|星期几|天气|温度|查一下|查查|帮我查|搜一下|搜搜|帮我搜|"
    r"提醒我|闹钟|定个?时|设个?提醒|打开|关掉|关闭|音量|静音|亮度|截图|翻译|"
    r"算一下|计算|播放|暂停|下一首|上一首|换首歌|打电话|发消息|发邮件)"
)


def count_chars(text: str) -> int:
    """数「有效字数」：去掉空白和标点，只算实打实说出来的字。"""
    return len(_PUNCT_RE.sub("", text or ""))


def thought_ms(n_chars: int) -> int:
    """按回复字数给「想一下」的时长（不含接话间隙）。"""
    n = max(0, int(n_chars))
    if n < 20:
        return 250
    if n < 60:
        return 250 + (n - 20) * 30          # 59 字 → 1420
    return min(2250, 1420 + (n - 60) * 20)  # 60 字 → 1420；102 字起封顶 2250


def compute_target_ms(user_text: str, reply_text: str, *, days_together: float = 0.0,
                      task_mode: bool = False, double_text: bool = False,
                      enabled: bool = True) -> int:
    """纯计算：从用户发出→它开口的总目标时长（毫秒）。"""
    if not enabled:
        return 0
    if task_mode or double_text:
        return 0
    if not (reply_text or "").strip():
        return 0
    if _TASK_RE.search(user_text or ""):
        return 0
    total = BASE_GAP_MS + thought_ms(count_chars(reply_text))
    if (days_together or 0.0) > OLD_FRIEND_DAYS:
        total = int(round(total * OLD_FRIEND_MULTIPLIER))
    return int(min(MAX_DELAY_MS, max(0, total)))


def plan_wait_ms(user_text: str, reply_text: str, *, elapsed_ms: float = 0.0,
                 days_together: float = 0.0, task_mode: bool = False,
                 double_text: bool = False, enabled: bool = True) -> int:
    """算出还要等多少毫秒：目标 − 模型已经花掉的时间，不足为 0。"""
    target = compute_target_ms(user_text, reply_text, days_together=days_together,
                                task_mode=task_mode, double_text=double_text, enabled=enabled)
    return int(round(max(0.0, target - float(elapsed_ms or 0.0))))


def days_together(session_id: str, now_ms: int | None = None) -> float:
    """这个会话里最早一条用户消息距现在多少天（读不到按 0 = 新朋友，全延迟）。"""
    if not session_id:
        return 0.0
    try:
        from .. import db
        row = db.get_conn().execute(
            "SELECT MIN(time) AS t FROM messages WHERE session_id=? AND role='user'",
            (session_id,),
        ).fetchone()
        if row is not None and row["t"]:
            now = float(now_ms) if now_ms is not None else time.time() * 1000.0
            return max(0.0, (now - float(row["t"])) / 86400000.0)
    except Exception:
        pass
    return 0.0


def double_text(session_id: str, now_ms: int | None = None) -> bool:
    """用户是不是在连发：当前这条之前最近一条用户消息（OFFSET 1）在 8s 内。"""
    if not session_id:
        return False
    try:
        from .. import db
        row = db.get_conn().execute(
            "SELECT time FROM messages WHERE session_id=? AND role='user' "
            "ORDER BY seq DESC LIMIT 1 OFFSET 1", (session_id,),
        ).fetchone()
        if row is not None and row["time"]:
            now = float(now_ms) if now_ms is not None else time.time() * 1000.0
            gap = now - float(row["time"])
            return 0 <= gap < DOUBLE_TEXT_GAP_MS
    except Exception:
        pass
    return False


def _env_off() -> bool:
    return os.environ.get("DESKPET_PACE", "1").strip().lower() in ("0", "off", "false", "no")


def _setting_on() -> bool:
    try:
        from .. import settings_store
        return settings_store.get_bool("chat.thinking_pace", True)
    except Exception:
        return True


def apply_pace(user_text: str, reply_text: str, elapsed_ms: float = 0.0,
               session_id: str = "", task_mode: bool = False, *,
               sleep: bool = True, enabled: bool | None = None) -> int:
    """落地入口：算等待并睡掉。返回实际等待毫秒（测试可传 sleep=False 只算不睡）。"""
    if enabled is None:
        if _env_off() or not _setting_on():
            return 0
        enabled = True
    try:
        days = days_together(session_id) if session_id else 0.0
        dbl = double_text(session_id) if session_id else False
        wait = plan_wait_ms(user_text, reply_text, elapsed_ms=elapsed_ms,
                            days_together=days, task_mode=task_mode, double_text=dbl,
                            enabled=enabled)
        if wait > 0 and sleep:
            time.sleep(wait / 1000.0)
        return int(wait)
    except Exception:
        return 0