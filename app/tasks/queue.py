"""异步任务队列（线程级）。

记忆抽取等耗时任务在消息落库后异步触发，不阻塞 ack 与回复。
SQLite 全局连接 + 锁，线程内调用安全。
"""
from __future__ import annotations

import threading


def enqueue(fn, *args, **kwargs) -> threading.Thread:
    """起一个 daemon 线程执行任务，立即返回。"""
    t = threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True)
    t.start()
    return t
