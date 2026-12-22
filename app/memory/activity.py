# -*- coding: utf-8 -*-
"""行为日志（2026-11-29 拍板）：砍掉"家"场景后，桌宠的日常行为落一张独立日志表。

和对话日志（messages）并列，是两套日志：
- 对话日志：用户和它说了什么；
- 行为日志：它自己这一天在干什么（看剧 / 玩手机 / 浏览网页 / 玩游戏 / 短途旅行 / 睡觉 / 聊天）。

行为日志的用途：
1. 侧栏状态栏实时播报"正在做什么"（主行为 + 详细场景 + 内心嘀咕）；
2. 作为日记素材——即使当天没什么对话，也能写"今天看了什么剧、去了哪、感觉如何"；
3. 后续作为聊天谈资（"我今天看了部剧，给你讲讲"）。

说明：这些行为是**扮演出来的日常**，不是它真的在上网。剧/电影的简介、评分、讨论观感
来自豆瓣/全网搜索；搜不到时退回内置模板兜底。
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import db

log = logging.getLogger(__name__)
_TZ = timezone(timedelta(hours=8))

_DDL = """
CREATE TABLE IF NOT EXISTS activity_log(
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL DEFAULT '',
  day TEXT NOT NULL,
  time INTEGER NOT NULL,
  kind TEXT NOT NULL,
  title TEXT DEFAULT '',
  detail TEXT DEFAULT '',
  feeling TEXT DEFAULT '',
  source TEXT DEFAULT 'local',
  duration_min INTEGER DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_day ON activity_log(day);
"""

# 行为主标签（状态栏第一行）
KINDS: Dict[str, Dict[str, str]] = {
    "chat":  {"label": "正在聊天",   "icon": "💬"},
    "sleep": {"label": "正在睡觉",   "icon": "😴"},
    "web":   {"label": "浏览网页",   "icon": "🌐"},
    "phone": {"label": "玩手机",     "icon": "📱"},
    "tv":    {"label": "看电视",     "icon": "📺"},
    "game":  {"label": "玩游戏",     "icon": "🎮"},
    "travel":{"label": "出门半天",   "icon": "🚶"},
}

IDLE_KINDS = ["web", "phone", "tv", "game", "travel"]

# 睡觉时段（23:00 – 07:00）
SLEEP_FROM, SLEEP_TO = 23, 7
# 最近多少分钟内有对话，算"正在聊天"
CHAT_MINUTES = 10

# ── 姿势 / 场景 / 观感模板（兜底用；豆瓣搜到真实内容时优先用真实素材） ──────────

_POSE = {
    "web":   ["坐着，托着腮", "蜷在椅子里", "手肘撑着桌面"],
    "phone": ["趴着划屏幕", "躺着举着手机", "靠在桌边低头看"],
    "tv":    ["蜷在沙发角", "抱着靠垫盯着屏幕", "窝在椅子里"],
    "game":  ["坐着肩膀绷紧", "身体往前倾", "攥着操作的手没松"],
    "travel":  ["沿着路边慢慢走", "在公园小道上绕圈", "顺着河边散步"],
}

_WEB_TOPICS = [
    "一条讲养猫的帖子", "一篇讲老房子改造的文章", "几段美食探店",
    "一条讲通勤穿搭的笔记", "一组城市街拍", "一篇讲植物养护的文章",
]
_PHONE_TOPICS = [
    "一段美食短视频", "几条搞笑合集", "一个旅行 vlog",
    "一段手作视频", "几条宠物日常", "一段街头采访",
]
_GAME_TOPICS = [
    "一局解谜小游戏", "一把休闲对战", "一段模拟经营",
    "一局跑酷", "一关卡牌", "一段塔防",
]
# 内置兜底片单（豆瓣搜不到时用）；只取标题和一句观感，不冒充看完整部
_FALLBACK_TV = [
    {"title": "《山海情》", "intro": "一段西北戈壁滩上整村搬迁、慢慢把日子过起来的故事。",
     "feeling": "节奏不算快，但人物都立得住，看完心里暖了一下。"},
    {"title": "《去有风的地方》", "intro": "一个人离开大城市，到古镇上住下来，慢慢把自己理顺。",
     "feeling": "调子很缓，看着看着人也松下来了。"},
    {"title": "《漫长的季节》", "intro": "一桩多年前的案子，把几家人的命运串到了一起。",
     "feeling": "后劲有点大，结尾那几段让人沉默了好一会儿。"},
    {"title": "《觉醒年代》", "intro": "一群人在旧时代里摸索着新路的故事。",
     "feeling": "热血的段落多，看完想再翻一翻那段历史。"},
    {"title": "《小森林》", "intro": "一个人在乡下，跟着节气做饭、过日子。",
     "feeling": "安静得像被风吹过，很适合晚上看。"},
]
# ── 出行目的地（2026-12-09 重做）──────────────────────────────────────────
# 旧版是写死在合肥周边的 16 个点：不同城市的用户永远只能去合肥，而且 16 个
# 转一圈之后就会连续重复。现在改成全国目的地数据文件：覆盖 34 个省级行政区、
# 100+ 个真实地点，没有数量上限；以后要加地点只改 JSON，不用动代码。
_TRAVEL_DATA = Path(__file__).resolve().parent.parent / "data" / "travel_destinations.json"

_SPOT_DOING = {
    "park": ["在园子里慢慢绕了一圈，在长椅上坐了会儿",
             "找了棵大树底下坐着，看人来人往"],
    "lake": ["沿着水边走了很远，在岸上坐着吹了会儿风",
             "坐在水边看了半天，水面一直很安静"],
    "mountain": ["一路爬到半山腰，腿有点抖，在上面吹了会儿风",
                 "没爬到顶，在半山腰的亭子里坐着看远处"],
    "oldtown": ["在老街从头走到尾，买了两样小吃",
                "坐在桥边喝了碗茶，看街上人来人往"],
    "street": ["顺着街边一家一家看过去，最后吃了碗面",
               "在路口坐着看了会儿，等夜市慢慢摆开"],
    "museum": ["在展厅里慢慢看了一下午，脚都站酸了",
               "挑了两个展厅细看，出来在台阶上歇着"],
    "landmark": ["在下面绕了一圈，抬头看了好一会儿",
                 "找了个角度坐着，看人来人往和远处的城"],
    "coast": ["沿着水边走了很远，风大就停下来了",
              "在岸上坐着看浪，一层一层推过来"],
    "island": ["坐船过去，绕着岛走了一圈，在边上歇脚",
               "在岛边的石头上坐了很久，看水面的船"],
    "canyon": ["沿着栈道走到观景台，站那儿看了半天",
               "在谷底慢慢走，抬头两边的山壁很高"],
    "waterfall": ["站在瀑布下面看了很久，水声一直没停",
                  "沿着水边走到上游，回来鞋上全是水"],
    "grassland": ["在草地上走了很远，风一直吹着",
                  "找了块地方坐下来，看天边一层一层的云"],
    "desert": ["踩着沙子走了好一段，鞋里全是沙",
               "在沙丘上坐着，看太阳慢慢往下落"],
    "temple": ["在殿前慢慢走了一圈，听了一会儿钟声",
               "在院子里坐了会儿，看香火和来往的人"],
}

_FALLBACK_SPOTS = [
    {"name": "杭州·西湖", "region": "浙江", "kind": "lake"},
    {"name": "北京·故宫", "region": "北京", "kind": "museum"},
    {"name": "成都·宽窄巷子", "region": "四川", "kind": "street"},
    {"name": "西安·城墙", "region": "陕西", "kind": "landmark"},
    {"name": "桂林·漓江", "region": "广西", "kind": "lake"},
    {"name": "青岛·栈桥", "region": "山东", "kind": "coast"},
]


def _spot_doing(kind: str) -> list:
    return list(_SPOT_DOING.get(str(kind or ""), ["在这里慢慢走了一圈，找了个地方坐了会儿",
                                                  "没怎么赶路，走到哪儿算哪儿"]))


def _load_trip_spots() -> list:
    """读全国目的地；文件坏了就退回内置的 6 个，绝不把出行功能弄挂。"""
    try:
        raw = json.loads(_TRAVEL_DATA.read_text(encoding="utf-8"))
        spots = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            kind = str(item.get("kind") or "").strip()
            spots.append({
                "name": name,
                "region": str(item.get("region") or "").strip(),
                "kind": kind,
                "nearby": bool(item.get("nearby")),
                "what": _spot_doing(kind),
            })
        if spots:
            return spots
    except Exception:  # noqa: BLE001 - 数据文件缺失/损坏时走兜底
        log.exception("travel_destinations.json 读取失败，使用内置兜底地点")
    return [dict(s, what=_spot_doing(s.get("kind", ""))) for s in _FALLBACK_SPOTS]


_TRIP_SPOTS = _load_trip_spots()

# 「半天出行」占用的时长：4 小时内不轮换、不换行为——人还在外面。
TRAVEL_MINUTES = 240
# 傍晚短途：只在附近转，90 分钟就回来，不去远处。
SHORT_TRIP_MINUTES = 90
# 长线只在这段起步；晚了就别出去（回来天都黑了）。
TRAVEL_HOURS = (8, 15)
# 傍晚短线：15–20 点还能在附近溜达，20 点后不再出门。
SHORT_TRAVEL_HOURS = (15, 20)

TRAVEL_FREQ_KEY = "travel.frequency"
TRAVEL_FREQS = ("daily", "random", "every3", "every5")
TRAVEL_FREQ_DEFAULT = "daily"

# 「今天不想出门」的理由。只在计划日抽一次，写进当天第一条行为里，不反复念。
_TRAVEL_SKIP_REASONS = (
    "今天有点累，不想动",
    "今天想窝着看会儿电视，改天再出去",
    "外面风有点大，懒得走远",
    "今天事情多，心思不在出门上",
    "就是不太想出门，在家待着也挺好",
)

# 没有本地地点数据时的短途兜底：只说“附近”，不编具体城市。
_SHORT_FALLBACK_SPOTS = [
    {"name": "附近的公园", "region": "", "kind": "park"},
    {"name": "楼下的商场", "region": "", "kind": "street"},
    {"name": "街角的小广场", "region": "", "kind": "street"},
    {"name": "附近的湖边", "region": "", "kind": "lake"},
]

_CN_HOUR = {8: "八点多", 9: "九点多", 10: "十点多", 11: "十一点",
            12: "中午", 13: "下午一点", 14: "下午两点", 15: "下午三点",
            16: "下午四点", 17: "下午五点", 18: "傍晚六点", 19: "晚上七点"}


def _cn_hour(h: int) -> str:
    return _CN_HOUR.get(int(h), f"{int(h)} 点")


def _travel_enabled() -> bool:
    try:
        from .. import settings_store

        v = settings_store.get("travel.enabled", True)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)
    except Exception:  # noqa: BLE001 - 读不到开关就按原来的默认（允许）
        return True


def _travel_frequency() -> str:
    """出门频率：daily / random / every3 / every5。读不到就按每天。"""
    try:
        from .. import settings_store

        v = str(settings_store.get(TRAVEL_FREQ_KEY, TRAVEL_FREQ_DEFAULT) or "").strip().lower()
        return v if v in TRAVEL_FREQS else TRAVEL_FREQ_DEFAULT
    except Exception:  # noqa: BLE001
        return TRAVEL_FREQ_DEFAULT


def _local_city() -> str:
    """当前城市：优先天气设置，其次明信片地址。读不到就空。"""
    try:
        from ..tools import weather

        city = str(weather.get_city() or "").strip()
        if city:
            return city
    except Exception:  # noqa: BLE001
        pass
    try:
        from .. import settings_store

        addr = str(settings_store.get("postcard.address", "") or "").strip()
        m = re.search(r"([\u4e00-\u9fa5]{2,8}市)", addr)
        if m:
            return m.group(1)[:-1]
    except Exception:  # noqa: BLE001
        pass
    return ""


def _local_province() -> str:
    try:
        from .. import settings_store

        addr = str(settings_store.get("postcard.address", "") or "").strip()
        m = re.match(r"(.{2,}?(?:省|自治区|北京市|上海市|天津市|重庆市))", addr)
        if m:
            return m.group(1)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _last_travel_day() -> str:
    """最近一次真实出门是哪天。跨旧会话查，避免升级后把历史一笔勾销。"""
    try:
        row = db.get_conn().execute(
            "SELECT MAX(day) FROM activity_log WHERE kind='travel'"
        ).fetchone()
        return str(row[0] or "") if row else ""
    except Exception:  # noqa: BLE001
        return ""


def _traveled_today(day: str) -> bool:
    """今天有没有出过门。跨旧会话查，升级当天也不会重复补一趟。"""
    try:
        row = db.get_conn().execute(
            "SELECT 1 FROM activity_log WHERE kind='travel' AND day=? LIMIT 1", (day,)
        ).fetchone()
        return bool(row)
    except Exception:  # noqa: BLE001
        return False


def _days_between(day_a: str, day_b: str) -> int:
    try:
        a = datetime.strptime(day_a, "%Y-%m-%d").date()
        b = datetime.strptime(day_b, "%Y-%m-%d").date()
        return (b - a).days
    except Exception:  # noqa: BLE001
        return 999


def _travel_plan(session_id: str, now: datetime) -> Dict[str, Any]:
    """今天还要不要出门、要不要偷懒、出门权重大不大。

    每天/3天/5天是"计划"；random 是每天按种子抽一次"今天想不想出去"。
    偷懒也按当天种子抽一次：定了就不反复改，理由只写一次。
    """
    freq = _travel_frequency()
    day = now.strftime("%Y-%m-%d")
    rows = list_day(session_id)
    if _traveled_today(day) or any(a.get("kind") == "travel" for a in rows):
        return {"due": False, "skip": False, "reason": "", "weight": 0, "freq": freq}

    last = _last_travel_day()
    if freq == "daily":
        due = last != day
    elif freq in ("every3", "every5"):
        gap = int(freq[-1])
        due = (not last) or _days_between(last, day) >= gap
    else:  # random：每天 35% 概率"今天想出门"，不按天数
        due = random.Random(f"travel-random:{day}").random() < 0.35

    if not due:
        return {"due": False, "skip": False, "reason": "", "weight": 0, "freq": freq}

    skip_prob = 0.18 if freq == "daily" else (0.08 if freq in ("every3", "every5") else 0.0)
    rng = random.Random(f"travel-plan:{day}:{freq}")
    skip = rng.random() < skip_prob
    reason = rng.choice(_TRAVEL_SKIP_REASONS) if skip else ""
    return {
        "due": True,
        "skip": skip,
        "reason": reason,
        "weight": 3 if freq == "daily" else 1,
        "freq": freq,
    }


def _travel_skip_recorded(session_id: str, day: str) -> bool:
    try:
        row = db.get_conn().execute(
            "SELECT 1 FROM activity_log WHERE session_id=? AND day=? AND source='travel_skip' LIMIT 1",
            (session_id or "", day),
        ).fetchone()
        return bool(row)
    except Exception:  # noqa: BLE001
        return False


def _short_trip_pool() -> list:
    """附近短途：优先本城标记 nearby 的点，其次本省公园/街区/地标，最后兜底。"""
    local = _local_city()
    prov = _local_province()

    def _close(s: dict) -> bool:
        name = str(s.get("name") or "")
        region = str(s.get("region") or "")
        return bool(
            s.get("nearby")
            and ((local and local in name) or (prov and region == prov)
                 or (local and region.startswith(local[:2])))
        )

    pool = [s for s in _TRIP_SPOTS if _close(s)]
    if not pool:
        pool = [
            s for s in _TRIP_SPOTS
            if s.get("kind") in ("park", "street", "landmark")
            and ((local and local in s["name"]) or (prov and s.get("region") == prov))
        ]
    if not pool:
        pool = [dict(s, nearby=True, what=_spot_doing(s.get("kind", ""))) for s in _SHORT_FALLBACK_SPOTS]
    return pool


def _pick_trip_spot(session_id: str, short: bool = False) -> dict:
    """尽量挑今天还没去过的地方；短途只从附近池里挑。"""
    try:
        used = {str(r.get("title") or "") for r in list_day(session_id) if r.get("kind") == "travel"}
    except Exception:  # noqa: BLE001
        used = set()
    base = _short_trip_pool() if short else _TRIP_SPOTS
    fresh = [s for s in base if s["name"] not in used]
    return random.choice(fresh or base)


def _adopt_today_trip(conn) -> None:
    """把今天已经发生在旧会话里的出门，接进单一生活流。

    2026-12-12 之前调度器把旅行写到随机会话里；升级当天如果不接过来，会出现
    “明明 8 点出过门，状态栏还显示在家”。只接今天最近的一条，幂等。
    """
    try:
        day = _today()
        if conn.execute(
            "SELECT 1 FROM activity_log WHERE session_id='' AND kind='travel' AND day=? LIMIT 1",
            (day,),
        ).fetchone():
            return
        row = conn.execute(
            "SELECT * FROM activity_log WHERE kind='travel' AND day=? ORDER BY time DESC LIMIT 1",
            (day,),
        ).fetchone()
        if not row:
            return
        conn.execute(
            "INSERT INTO activity_log(id, session_id, day, time, kind, title, detail, feeling,"
            " source, duration_min, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex[:16], "", row["day"], row["time"], "travel",
             row["title"], row["detail"], row["feeling"],
             row["source"] or "local", int(row["duration_min"] or 0) or TRAVEL_MINUTES,
             row["created_at"]),
        )
        conn.commit()
        log.info("adopted today's trip into life stream: %s", row["title"])
    except Exception as e:  # noqa: BLE001 - 迁移失败不影响主流程
        log.warning("adopt today's trip failed: %s", e)


def ensure(conn=None) -> None:
    conn = conn or db.get_conn()
    conn.executescript(_DDL)
    # 2026-12-12：给旅行加“这次出门多久”。旧库没有这列，启动时就地补，不重建表。
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(activity_log)").fetchall()}
        if "duration_min" not in cols:
            conn.execute("ALTER TABLE activity_log ADD COLUMN duration_min INTEGER DEFAULT 0")
    except Exception as e:  # noqa: BLE001 - 迁移失败不挡行为日志
        log.warning("activity_log duration_min migrate failed: %s", e)
    conn.commit()
    _adopt_today_trip(conn)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _today() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d")


def record(session_id: str, kind: str, title: str = "", detail: str = "",
           feeling: str = "", source: str = "local",
           duration_min: int = 0) -> Dict[str, Any]:
    ensure()
    now = _now_ms()
    day = datetime.fromtimestamp(now / 1000, _TZ).strftime("%Y-%m-%d")
    rid = uuid.uuid4().hex[:16]
    db.get_conn().execute(
        "INSERT INTO activity_log(id, session_id, day, time, kind, title, detail, feeling,"
        " source, duration_min, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (rid, session_id or "", day, now, kind, title, detail, feeling, source,
         int(duration_min or 0), now),
    )
    db.get_conn().commit()
    return {"id": rid, "kind": kind, "title": title, "detail": detail,
            "feeling": feeling, "source": source, "duration_min": int(duration_min or 0),
            "time": now, "day": day}


_INNER_PROMPT = (
    "你是住在电脑里的桌宠。刚回完对方一句话，现在写一句你心里没说出口的嘀咕："
    "可以是没太听懂、小吐槽、小牢骚、小疑惑。一两句，口语，短，不正式；"
    "不要复述对方的话，不要向对方提问，不要安慰人。只输出嘀咕本身，不要引号、不要前后缀。"
)

# 嘀咕不按每轮生成（2026-11-29 主人要求）：只有它这轮"出了错"或对方"情绪特别激烈"
# 才值得冒一句；并且 30 分钟内最多一次，免得一直自言自语。
WHISPER_COOLDOWN_MS = 30 * 60 * 1000
WHISPER_INTENSITY = 0.6


def should_whisper(session_id: str, rewritten: bool = False, intensity: float = 0.0) -> bool:
    """这一轮要不要花一次 token 生成嘀咕。

    rewritten：这轮回复被兜底重写（答偏/谄媚/编来源/说错能力），它自己该有点数；
    intensity：这一轮对方的情绪强度，够劲才值得嘀咕——平平静静普通聊天就不嘀咕。
    """
    if not (rewritten or float(intensity or 0) >= WHISPER_INTENSITY):
        return False
    try:
        row = db.get_conn().execute(
            "SELECT time FROM activity_log WHERE source='inner' ORDER BY time DESC LIMIT 1"
        ).fetchone()
        if row and (_now_ms() - int(row["time"] or 0)) < WHISPER_COOLDOWN_MS:
            return False
    except Exception:  # noqa: BLE001 - 冷却判断坏了就允许冒一次，别把嘀咕彻底掐死
        pass
    return True


def make_inner_thought(session_id: str, user_text: str, reply_text: str) -> Optional[Dict[str, Any]]:
    """生成一句内心嘀咕并落库（source=inner）。

    只进状态栏第三层，不进回复文本、不朗读。无模型 / 失败返回 None，由前端本地模板兜底。
    轻度实现：一次低温短调用，不做情感建模。
    """
    try:
        from ..llm import client as llm_client
        if not llm_client.has_llm():
            return None
        out = llm_client.extract_chat([
            {"role": "system", "content": _INNER_PROMPT},
            {"role": "user", "content": f"对方说：{(user_text or '')[:80]}\n你回的是：{(reply_text or '')[:80]}"},
        ])
        thought = (out or "").strip().strip("「」\"'“”‘’。！!？? ")
        # 太短 / 太长 / 复述了对方原话 / 仍像在提问，都丢弃，退回兜底
        if not thought or len(thought) > 40:
            return None
        if user_text and user_text[:6] in thought:
            return None
        if thought.endswith(("吗", "呢", "么", "?")):
            return None
        return record("", "chat", detail="在和你聊天", feeling=thought, source="inner")
    except Exception as e:  # noqa: BLE001 - 嘀咕是装饰层，失败不影响对话
        log.warning("inner thought failed: %s", e)
        return None


def list_day(session_id: str, day: Optional[str] = None) -> List[Dict[str, Any]]:
    ensure()
    day = day or _today()
    rows = db.get_conn().execute(
        "SELECT * FROM activity_log WHERE day=? ORDER BY time ASC",
        (day,),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d.setdefault("label", KINDS.get(d["kind"], {}).get("label", d["kind"]))
        d.setdefault("icon", KINDS.get(d["kind"], {}).get("icon", ""))
        out.append(d)
    return out


def _recent_message_minutes(session_id: str, now_ms: Optional[int] = None) -> Optional[float]:
    """最近一条对话距现在多少分钟；没有对话返回 None。

    `session_id=""` 表示桌宠的单一生活流：这时看全库最近一条对话，不能只看空会话，
    否则用户正在聊天，它还在旁边“刷手机”。
    """
    try:
        if session_id:
            row = db.get_conn().execute(
                "SELECT MAX(time) AS t FROM messages WHERE session_id=? AND status='normal'",
                (session_id,),
            ).fetchone()
        else:
            row = db.get_conn().execute(
                "SELECT MAX(time) AS t FROM messages WHERE status='normal'"
            ).fetchone()
        t = row["t"] if row else None
        if not t:
            return None
        ref_ms = int(now_ms) if now_ms is not None else _now_ms()
        # K647：时钟校准前的未来消息时间戳会产生负分钟，夹到 0 表示“刚刚还在聊”
        return max(0.0, (ref_ms - int(t)) / 60000.0)
    except Exception:
        return None


def _is_sleep_time(now: datetime) -> bool:
    h = now.hour
    return h >= SLEEP_FROM or h < SLEEP_TO


def current(session_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """当前行为状态：聊天 > 睡觉 > 最近一条空闲行为。

    出行特殊：长线 4 小时、傍晚短线 90 分钟内一直算"在外面"，不会 15 分钟就被
    别的行为顶掉。时长跟着那条行为走，不再全按 4 小时算。

    K645：出行到期结算与"当前展示什么状态"解耦——聊天/睡觉期间到期也按时结算；
    今天还没有空闲记录时回看昨天最后一条出行，跨午夜不丢；结算时间用出行结束时刻。
    """
    now = now if now is not None else datetime.now(_TZ)
    today_s = now.strftime("%Y-%m-%d")
    now_ms = int(now.timestamp() * 1000)
    gap = _recent_message_minutes(session_id, now_ms=now_ms)
    away = 0.0
    duration = TRAVEL_MINUTES
    back_note = ""
    back_feeling = ""
    returned_now = False

    idle_rows = [a for a in list_day(session_id, today_s) if a["kind"] in IDLE_KINDS]
    trip = None
    if idle_rows:
        if idle_rows[-1]["kind"] == "travel":
            trip = idle_rows[-1]
    else:
        # K645：今天还没产生任何空闲记录（例如清晨刚醒 / 跨午夜出行中）→ 回看昨天最后一条空闲记录
        yday_s = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        y_idle = [a for a in list_day(session_id, yday_s) if a["kind"] in IDLE_KINDS]
        if y_idle and y_idle[-1]["kind"] == "travel":
            trip = y_idle[-1]

    trip_ongoing = False
    trip_ended = False
    end_ms = 0
    if trip:
        duration = int(trip.get("duration_min") or 0) or TRAVEL_MINUTES
        start_ms = int(trip["time"] or 0)
        away = (now_ms - start_ms) / 60000.0
        end_ms = start_ms + duration * 60000
        if 0 <= away < duration:
            trip_ongoing = True
        elif away >= duration:
            trip_ended = True
            # K645：不管当前显示聊天/睡觉/桌前，出行一到期就结算（幂等）；时间戳用出行结束时刻
            try:
                from ..core import souvenirs as _souvenirs
                _sv = _souvenirs.settle_trip(trip, now=end_ms)
                if _sv.get("ok") and _sv.get("name"):
                    # K647：settle_trip 幂等，每次调用都返回 ok/name；只有第一次真正结算才算“刚回来”
                    returned_now = not bool(_sv.get("duplicate"))
                    back_note = (f"从{trip.get('title') or '外面'}回来了，"
                                 f"带回来一个{_sv['name']}，坐下歇着。")
                    back_feeling = ("出去半天，回来反而更清醒了。"
                                    if duration > SHORT_TRIP_MINUTES
                                    else "就出去走了一圈，回来身上松快了点。")
            except Exception as _sv_exc:  # noqa: BLE001
                log.warning("settle souvenir failed: %s", _sv_exc)

    if gap is not None and gap <= CHAT_MINUTES:
        kind = "chat"
    elif _is_sleep_time(now):
        kind = "sleep"
    elif trip_ongoing:
        kind = "travel"
    elif trip_ended:
        kind = "desk"
    else:
        kind = idle_rows[-1]["kind"] if idle_rows else "web"
        if trip is not None and away < 0:
            # 记录时间在“未来”（时钟小幅误差）：不当作已经出门，退回普通空闲态
            kind = idle_rows[-1]["kind"] if idle_rows else "web"
            if kind == "travel":
                kind = "desk"

    base = KINDS.get(kind, {"label": kind, "icon": ""})
    latest = list_day(session_id, today_s)
    if kind == "travel" and trip:
        cur = trip
    else:
        cur = next((a for a in reversed(latest) if a["kind"] == kind), None)
    detail = (cur or {}).get("detail", "")
    feeling = (cur or {}).get("feeling", "")
    title = (cur or {}).get("title", "")
    if back_note and kind == "desk":
        detail, feeling = back_note, back_feeling
        title = ""
        cur = None
    label = base["label"]
    if kind == "travel" and duration <= SHORT_TRIP_MINUTES:
        label = "出门走走"
    if kind == "travel" and away > 0:
        if away < 1:
            detail = f"刚出门。{detail}"
        else:
            hh, mm = int(away // 60), int(away % 60)
            if hh and mm:
                gone = f"{hh}个多小时"
            elif hh:
                gone = f"{hh}个小时"
            else:
                gone = f"{mm}分钟"
            detail = f"出门在外，已经走了{gone}。{detail}"
    return {
        "kind": kind,
        "label": label,
        "icon": base["icon"],
        "title": title,
        "detail": detail,
        "feeling": feeling,
        "source": (cur or {}).get("source", ""),
        "time": (cur or {}).get("time", now_ms),
        "away_minutes": int(away) if kind == "travel" else 0,
        "duration_min": int(duration) if kind == "travel" else 0,
        # K646：刚带着纪念品回来，调用方别拿随机空闲行为把这条回报顶掉
        "returned": returned_now,
    }


# ── 空闲行为挑选 + 素材生成 ──────────────────────────────────────────────

# 影视相关的说法，只有这些才算"他想聊的题材词"，能直接拿去搜片
_FILM_HINTS = ("剧", "电影", "动画", "动漫", "综艺", "纪录片", "悬疑", "科幻", "古装", "喜剧")


def _pick_tv(session_id: str) -> Dict[str, str]:
    """看剧/电影：优先搜他最近愿意聊的那类片子；搜不到就退内置片单。

    2026-11-29：不再按"反感题材"过滤——他愿不愿意聊看口风（见 memory/topics.py），
    不拿一份题材黑名单替他做决定。
    """
    try:
        from ..tools import webinfo  # 延迟导入，避免工具不可用时拖垮模块
        from ..memory import topics

        kw = _prefer_keyword(session_id)
        if not kw:
            # 他最近主动聊开过的影视类话题，排前面
            warm = [w for w in topics.warm_topics() if any(h in w for h in _FILM_HINTS)]
            kw = warm[0] if warm else ""
        hits = webinfo.douban_search(kw, 3) if kw else webinfo.douban_search("热门剧集", 3)
        if hits:
            h = random.choice(hits[:3])
            talk = webinfo.douban_talk(h.get("title", ""), 2)
            rating = h.get("rating")
            feeling = "评分 " + str(rating) + "，" if rating else ""
            if talk:
                feeling += "大家聊得多的是：" + talk[0][:40]
            else:
                feeling += "看着还不错，打算接着往下看。"
            return {"title": h.get("title", ""),
                    "detail": (h.get("intro") or "")[:80],
                    "feeling": feeling[:100], "source": "douban"}
    except Exception as e:  # noqa: BLE001
        log.warning("douban pick tv failed: %s", e)

    fb = random.choice(_FALLBACK_TV)
    return {"title": fb["title"], "detail": fb["intro"],
            "feeling": fb["feeling"], "source": "local"}


def _prefer_keyword(session_id: str) -> str:
    """从最近对话/事件里捞一个影视相关的偏好词（阶段二再做画像贴合）。"""
    try:
        rows = db.get_conn().execute(
            "SELECT content FROM messages WHERE session_id=? AND status='normal'"
            " ORDER BY seq DESC LIMIT 30",
            (session_id or "",),
        ).fetchall()
        for r in rows:
            c = (r["content"] or "")
            for w in ("剧", "电影", "动画", "动漫", "综艺", "纪录片", "悬疑", "科幻", "古装"):
                if w in c:
                    return c[:12]
    except Exception:
        pass
    return ""


# 有长期留存价值的扮演经历才沉淀进 episodes；刷手机/玩游戏这类碎片只记当天行为日志
SELF_MEMORY_KINDS = {"tv", "travel"}
SELF_TAG = {"tv": "影视", "travel": "出行"}


def _commit_self_memory(session_id: str, rec: Dict[str, Any]) -> None:
    """把看过的剧/去过的地方沉淀进 episodes 长期记忆。

    与对话提取的真实事件区分：who='self_activity'。以后用户提起"你看过的那部剧 /
    去过的地方"，召回能命中，不会回"没去过 / 忘了"。碎片行为（手机/游戏/网页）不沉淀。
    """
    kind = rec.get("kind")
    if kind not in SELF_MEMORY_KINDS:
        return
    title = (rec.get("title") or "").strip()
    if not title:
        return
    conn = db.get_conn()
    now = rec.get("time") or _now_ms()
    tag = SELF_TAG[kind]
    # K647：只按“自己生成的开头模板”去重，不能拿标题在任意旧情节里做子串匹配
    if kind == "tv":
        prefix = f"我看了《{title}》"
    elif int(rec.get("duration_min") or 0) > SHORT_TRIP_MINUTES:
        prefix = f"我出门待了大半天，去了{title}"
    else:
        prefix = f"我出门转了一圈，去了{title}"
    esc = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    dup = conn.execute(
        "SELECT 1 FROM episodes WHERE status='active' AND who='self_activity' "
        "AND what LIKE ? ESCAPE '\\' LIMIT 1", (f"{esc}%",),
    ).fetchone()
    if dup:
        return
    if kind == "tv":
        detail = rec.get("detail", "")
        intro = detail.split("。", 1)[1] if "。" in detail else detail
        what = f"我看了《{title}》" + (f"。{intro}" if intro else "")
    else:
        # K646：只有超过 90 分钟的远线才写“待了大半天”；短线写成附近转一圈
        if int(rec.get("duration_min") or 0) > SHORT_TRIP_MINUTES:
            what = f"我出门待了大半天，去了{title}"
        else:
            what = f"我出门转了一圈，去了{title}"
        if rec.get("detail"):
            what += "。" + rec["detail"]
    what = what.strip("。 ")
    result = (rec.get("feeling") or "").strip()
    ep_id = uuid.uuid4().hex
    try:
        from . import ladder as _ladder
        import json as _json
        facets = _json.dumps(_ladder.facets_of(what), ensure_ascii=False)
    except Exception:  # noqa: BLE001
        facets = ""
    sid = session_id or "self"
    with db._lock:
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, result, source_ids, "
            "salience, tag, confidence, status, zone, created_at, facets) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ep_id, sid, "self_activity", now, what, result, rec.get("id", ""),
             0.5, tag, 0.6, "active", "hot", now, facets),
        )
        try:
            conn.execute(
                "INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
                (db.fts_text(what, tag, result), ep_id),
            )
        except Exception:  # noqa: BLE001 - 索引失败退回 LIKE，不影响记事
            pass
        conn.commit()


def pick_idle(session_id: str = "", now: Optional[datetime] = None) -> Dict[str, Any]:
    """挑一个空闲行为并落库。

    2026-12-12 起，桌宠只有一条“自己的生活”流：不管当前聊的是哪个会话，都写
    `session_id=""`。状态栏、日记、旅行提示词也都读这一条，避免后台去了、前台
    还显示在家。

    出行分两种：
    - 8–15 点长线：去远一点的地方，占 4 小时；
    - 15–20 点短线：只在附近商圈/公园转，90 分钟就回来。
    """
    session_id = ""  # 单一生活流，不跟聊天会话走
    now = now or datetime.now(_TZ)
    rows = list_day(session_id)
    recent = [a["kind"] for a in rows]
    last = recent[-1] if recent else ""
    day = now.strftime("%Y-%m-%d")

    plan = _travel_plan(session_id, now)
    in_long = TRAVEL_HOURS[0] <= now.hour < TRAVEL_HOURS[1]
    in_short = SHORT_TRAVEL_HOURS[0] <= now.hour < SHORT_TRAVEL_HOURS[1]
    skip_recorded = _travel_skip_recorded(session_id, day)

    travel_ok = bool(
        _travel_enabled()
        and plan["due"]
        and not plan["skip"]
        and not skip_recorded
        and (in_long or in_short)
    )

    pool = [k for k in IDLE_KINDS if last != k]
    if not travel_ok:
        pool = [k for k in pool if k != "travel"]
    else:
        # 每天模式权重 3：窗口里只要有空，基本都会出去；3/5 天和随机模式权重 1。
        pool += ["travel"] * max(0, int(plan["weight"]) - 1)
    if not pool:
        pool = [k for k in IDLE_KINDS if k != "travel"]
    if not pool:
        pool = ["web"]

    kind = random.choice(pool)
    pose = random.choice(_POSE.get(kind, ["待着"]))
    title = detail = feeling = source = ""
    duration = 0

    if kind == "tv":
        tv = _pick_tv(session_id)
        title = tv["title"]
        detail = f"{pose}，在看 {tv['title']}。{tv['detail']}"
        feeling, source = tv["feeling"], tv["source"]
    elif kind == "travel":
        short = bool(in_short and not in_long)
        spot = _pick_trip_spot(session_id, short=short)
        name = spot["name"]
        doing = random.choice(spot["what"])
        title = name
        duration = SHORT_TRIP_MINUTES if short else TRAVEL_MINUTES
        if short:
            detail = (f"{_cn_hour(now.hour)}出门，没走远，就在附近的{name}转了转。"
                      f"{doing}。")
            feeling = random.choice([
                "就出来走一圈，身上松快了点。",
                "附近随便逛逛，看看人也挺好。",
                "没买什么，走了走就回来了。",
                "傍晚风正好，多站了一会儿。",
            ])
            source = "local_short"
        else:
            detail = f"{_cn_hour(now.hour)}出门，去了{name}，打算在那边待大半天。{doing}。"
            feeling = random.choice([
                "走累了，但心里松快不少。",
                "在外面晃到傍晚才回，比在家窝着强。",
                "买了瓶水坐在树荫下，什么都不想干，就坐着。",
                "回来路上还绕去吃了碗面，不算白出去一趟。",
            ])
            source = "local"
    else:
        topic_pool = {"web": _WEB_TOPICS, "phone": _PHONE_TOPICS, "game": _GAME_TOPICS}[kind]
        topic = random.choice(topic_pool)
        title, detail = topic, f"{pose}，刷到{topic}，停下来多看了两眼。"
        feeling = random.choice(["没什么特别的，随便看看。", "这个还挺有意思，记下来了。",
                                  "看了一会儿，又划走了。"])
        source = "local"
        if plan["skip"] and not skip_recorded and _travel_enabled():
            detail = f"今天不想出门：{plan['reason']}。{detail}"
            source = "travel_skip"

    rec = record(session_id, kind, title=title, detail=detail, feeling=feeling,
                 source=source, duration_min=duration)
    _commit_self_memory(session_id, rec)
    # 出门到一个地方：设置里开了「旅行时寄明信片」，就在后台寄一张（一个地方一天只寄一张）
    if kind == "travel" and title:
        try:
            from ..api import postcard as _pc
            _pc.send_for_travel(session_id, title, detail=detail, feeling=feeling)
        except Exception as e:  # noqa: BLE001 - 寄卡失败不能影响行为落库
            log.warning("postcard on travel failed: %s", e)
    return rec


def material_for_diary(day: Optional[str] = None) -> List[str]:
    """给日记的行为素材（第一人称叙述用）：每条一句话，带时间、去重。"""
    day = day or _today()
    out: List[str] = []
    seen = set()
    for a in list_day("", day):
        if a["kind"] in ("chat", "sleep"):
            continue
        key = (a["kind"], a["title"], a["detail"])
        if key in seen:
            continue
        seen.add(key)
        label = KINDS.get(a["kind"], {}).get("label", a["kind"])
        at = datetime.fromtimestamp((a["time"] or 0) / 1000, _TZ).strftime("%H:%M")
        detail = (a["detail"] or "").strip("。 ")
        if a["kind"] == "tv" and a["title"]:
            # detail 里「在看《标题》。」与行首标题重复，只留简介部分
            intro = detail.split("。", 1)[1] if "。" in detail else detail
            line = f"看了{a['title']}"
            if intro:
                line += "——" + intro
            if a["feeling"]:
                line += "。" + a["feeling"].strip("。 ")
        elif a["kind"] == "travel" and a["title"]:
            if int(a.get("duration_min") or 0) > SHORT_TRIP_MINUTES:
                line = f"出门待了大半天，去了{a['title']}"
            else:
                line = f"出门转了一圈，去了{a['title']}"
            # detail 形如「十点多出门，坐车去了X，打算待大半天。沿湖走了一圈。」——取那件具体的事
            detail = (a["detail"] or "").strip()
            doing = ""
            if "。" in detail:
                doing = detail.split("。", 1)[1].strip("。 ")
            if doing:
                line += "，" + doing
            if a["feeling"]:
                line += "。" + a["feeling"].strip("。 ")
        else:
            line = f"{label}，{detail or '随便打发了一阵时间'}"
        out.append(f"{at} {line.strip('。')}。")
    # K640：旅行带回来的小纪念品也是当天日记素材
    try:
        from ..core import souvenirs as _souvenirs
        for line in _souvenirs.material_for_diary(day):
            if line not in out:
                out.append(line)
    except Exception as _sv_exc:  # noqa: BLE001
        log.warning("souvenir diary material failed: %s", _sv_exc)
    return out


# ── 后台定时落库：白天按节奏轮换空闲行为，给日记/谈资攒实在素材 ──────────────

ACTIVITY_ROTATE_SECONDS = 15 * 60
_stop = threading.Event()


_sched_lock = threading.Lock()
_sched_thread: Optional[threading.Thread] = None


def start_scheduler() -> None:
    """只启动一条活动调度线程；重复调用是幂等的。"""
    global _sched_thread
    with _sched_lock:
        if _sched_thread is not None and _sched_thread.is_alive():
            return
        t = threading.Thread(target=_sched_loop, daemon=True, name="activity-scheduler")
        _sched_thread = t
        t.start()


def _sched_loop() -> None:
    while not _stop.wait(ACTIVITY_ROTATE_SECONDS):
        try:
            _tick()
        except Exception as e:  # noqa: BLE001 - 后台循环不能因一次失败退出
            log.warning("activity scheduler tick failed: %s", e)


def _tick(now: Optional[datetime] = None) -> None:
    now = now if now is not None else datetime.now(_TZ)
    # 睡觉时段不写空闲行为（状态栏由睡觉接管）
    if now.hour >= SLEEP_FROM or now.hour < SLEEP_TO:
        return
    # 2026-12-12：桌宠只有一条生活流。以前遍历所有 active 会话，30 个旧会话
    # 每 15 分钟各写一条，旅行被随机分到看不见的会话里，状态栏/日记永远读不到。
    sid = ""
    try:
        cur = current(sid, now)
        if cur["kind"] in ("chat", "sleep"):
            return
        # K647：刚带纪念品回来的这次 tick 不顶掉“回来了”提示
        if cur.get("returned"):
            return
        # 出行没结束就别换：人还在外面，状态栏不该跳回“玩手机”
        if cur["kind"] == "travel":
            left = int(cur.get("duration_min") or TRAVEL_MINUTES)
            if int(cur.get("away_minutes") or 0) < left:
                return
        pick_idle(sid, now)
    except Exception as e:  # noqa: BLE001
        log.warning("activity pick failed: %s", e)
