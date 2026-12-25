# -*- coding: utf-8 -*-
"""K652「今日桌边新鲜事」只读接口。

- GET /api/hot-topics              今日内容包（不联网、不调模型）
- GET /api/hot-topics?date=YYYY-MM-DD  某日归档
- 缺失/损坏/过期都不报错：返回 available/fresh 标记与说明，前端可安全隐藏。
"""
from __future__ import annotations

from fastapi import APIRouter

from ..core import hot_topics

router = APIRouter()


@router.get("/api/hot-topics")
def get_hot_topics(date: str = "") -> dict:
    return hot_topics.load_pack(date)