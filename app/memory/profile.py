"""画像更新：领域频次 + 语言习惯（V2 最简版）。

对应文档 11.2/11.4。领域频次影响检索优先级；语言习惯/互动风格逐步试探。
"""
from __future__ import annotations

import time
import uuid

from .. import db

DOMAINS: dict[str, list[str]] = {
    "游戏": ["游戏", "玩", "打游戏", "steam", "原神", "王者", "吃鸡", "开黑", "通关", "氪金"],
    "工作": ["工作", "上班", "加班", "老板", "同事", "项目", "开会", "汇报", "辞职", "面试"],
    "学习": ["学习", "考试", "复习", "看书", "课程", "论文", "作业", "背单词", "考研"],
    "情感": ["恋爱", "对象", "分手", "喜欢", "表白", "男朋友", "女朋友", "暧昧", "相亲"],
    "健康": ["生病", "感冒", "头疼", "失眠", "身体", "锻炼", "运动", "减肥", "体检"],
    "饮食": ["吃", "喝", "奶茶", "咖啡", "外卖", "火锅", "零食", "早餐", "午饭", "晚饭", "夜宵"],
    "娱乐": ["电影", "剧", "综艺", "音乐", "歌", "演唱会", "追剧", "动漫", "番", "追番"],
    "技术": ["代码", "程序", "bug", "python", "电脑", "软件", "装机", "编程"],
    "生活": ["天气", "出行", "旅游", "搬家", "宠物", "猫", "狗", "周末", "逛街"],
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def classify_domain(text: str) -> str:
    for domain, words in DOMAINS.items():
        if any(w in text for w in words):
            return domain
    return "其他"


def update_profile(session_id: str, content: str) -> None:
    """更新领域频次画像（V2 最简版，只保留有真实价值的领域统计）。"""
    domain = classify_domain(content)
    conn = db.get_conn()
    now = _now_ms()
    with db._lock:
        # 领域频次：value 自增
        row = conn.execute(
            "SELECT id, value FROM profile_cards WHERE type='domain' AND key=? AND status='active'",
            (domain,),
        ).fetchone()
        if row:
            new_val = int(row["value"]) + 1
            conn.execute(
                "UPDATE profile_cards SET value=?, updated_at=? WHERE id=?",
                (str(new_val), now, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO profile_cards(id, type, key, value, confidence, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, "domain", domain, "1", 0.5, now, now),
            )
        conn.commit()
