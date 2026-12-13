"""LLM 失败挂起队列（2026-11-19 重写）。

旧版三个毛病：
1. 重试 3 次就丢——欠费一小时，队列早空了，恢复后不会自己回来；
2. 排队时用的是「重发旧用户的 content」，前文已经变了，补出来的话接不上；
3. 补发只落库、不通知前端，用户看不到。

新版：
- 失败就挂起，**没有次数上限**，一直等到模型恢复（最多挂 24 小时，超了才放弃并留日志）；
- 指数退避：10s → 30s → 2min → 5min → 15min，封顶 15min；
- 每轮都先 `client.probe()` 真探活，恢复的第一时间就 flush；
- 补发时**重新 build_messages 读当前前文再生成**，断线时攒的东西一律不用；
- 成功后落库 + 通过 WebSocket 推给前端。

断线期间本地兜底生成的东西（_mock_reply）永远不落库、不推送——用户明确说的：
「没发出去就不要发了」，等恢复后重新生成。
"""
from __future__ import annotations

import queue
import threading
import time

from ..core.safe import log_exc as _log_exc  # 静默异常留痕

_q: queue.Queue = queue.Queue()
MAX_AGE_SEC = 24 * 3600          # 挂起超过一天就放弃，别补隔夜的旧话
BACKOFFS = (10, 30, 120, 300, 900)
STARTED = False
_lock = threading.Lock()


def enqueue(session_id: str, content: str) -> None:
    """失败的用户消息入队，等待后台重试。content 只用于日志，补发不看它。"""
    _q.put({
        "session_id": session_id,
        "content": content[:80],
        "retries": 0,
        "created_at": time.time(),
        "next_at": time.time() + BACKOFFS[0],
    })


def size() -> int:
    return _q.qsize()


def start_worker() -> None:
    global STARTED
    with _lock:
        if STARTED:
            return
        STARTED = True
    threading.Thread(target=_worker, daemon=True, name="retry-worker").start()


def _worker() -> None:
    pending: list[dict] = []
    while True:
        try:
            while True:
                pending.append(_q.get_nowait())
        except Exception:  # 队列空了是正常控制流，不记日志
            pass

        now = time.time()
        survivors: list[dict] = []
        due: list[dict] = []
        for item in pending:
            if now - item["created_at"] > MAX_AGE_SEC:
                print(
                    f"[retry] 挂起超 24h，放弃：session={item['session_id']} 原文={item['content']!r}",
                    flush=True,
                )
                continue
            (due if item["next_at"] <= now else survivors).append(item)
        pending = survivors

        if due:
            from ..llm import client

            # 真探活（20 秒缓存），不通就把到期的全推后，不消耗重试次数
            if client.probe():
                for item in due:
                    if _process(item):
                        continue
                    n = min(item["retries"], len(BACKOFFS) - 1)
                    item["retries"] += 1
                    item["next_at"] = time.time() + BACKOFFS[n]
                    pending.append(item)
            else:
                for item in due:
                    item["next_at"] = time.time() + 30
                    pending.append(item)

        time.sleep(3)


def _process(item: dict) -> bool:
    """按**当前前文**重新生成一条并推送。成功 True，仍失败 False。"""
    from ..core import context as context_mod
    from ..llm import client
    from ..memory import store

    try:
        messages = context_mod.build_messages(item["session_id"])
        # 补发也跟随深度开关，否则开了深度、模型又刚恢复时，这条会被 512 截断
        try:
            from ..llm import reply as _reply
            _deep = _reply._depth_on(item.get("content") or "")
        except Exception:
            _deep = False
        if _deep and messages and messages[0].get("role") == "system":
            from ..llm.reply import _DEPTH_BLOCK
            messages[0]["content"] = (messages[0]["content"] or "") + _DEPTH_BLOCK
        reply = client.chat(messages, max_tokens=2048 if _deep else 512)
        if "大模型调用失败" in reply or reply.startswith("（大模型调用失败"):
            return False
        if not reply.strip():
            return False

        msg = store.save_message(item["session_id"], "assistant", reply)
        _push(item["session_id"], msg)
        print(
            f"[retry] 模型恢复，已按当前前文补发：session={item['session_id']} seq={msg.get('seq')}",
            flush=True,
        )
        return True
    except Exception as e:
        print(f"[retry] 补发失败（{type(e).__name__}），继续挂起", flush=True)
        return False


def _push(session_id: str, msg: dict) -> None:
    """把补发的消息推给前端。WS 连着就走 WS，否则前端 15 秒轮询也能拿到。"""
    try:
        from ..ws import push_message

        push_message(session_id, {
            "type": "message",
            "seq": msg.get("seq"),
            "message_id": msg.get("message_id", ""),
            "role": "assistant",
            "content": msg.get("content", ""),
            "content_type": "text",
            "time": msg.get("time"),
            "source": "",
            "retried": True,
        })
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('retry_queue.py.L139', _exc)
