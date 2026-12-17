"""记忆 3.0 标注器线上入口（K228）。

把「用户消息 → 大模型标注 JSON → annotator.ingest_annotation 校验/路由/落库」接进线上：
- `pipeline.process_user_message()` 的规则抽取跑完后调用 `schedule()`；
- 同一会话 20 秒内连续说话会合并成一次标注调用（省 token、少重复）；
- 标注只允许落用户本人的明确事实：原话可定位、转述/外部/控制流由 annotator 降级隔离；
- 没有可用模型/调用失败/JSON 坏了都 fail-open：直接返回，不阻塞主聊天，也不清掉规则路径已写的记忆；
- 可随时用 settings `memory.annotator.enabled = "0"` 关掉。
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any

from ..core.safe import log_exc as _log_exc

MERGE_SECONDS = 20.0

_LOCK = threading.Lock()
_PENDING: dict[str, list[dict]] = {}
_TIMERS: dict[str, threading.Timer] = {}

ANNOTATOR_SYSTEM = (
    "你是长期记忆标注器。只输出一个 JSON 对象，不要解释、不要 markdown。格式："
    '{"memories":[{"kind":"event|profile|preference|commitment|pending|boundary|insight",'
    '"text":"一句简短的第一人称事实（不要加推测）",'
    '"evidence_quote":"从用户原话里逐字截取的证据短语",'
    '"source_kind":"user_stated","principal":"owner",'
    '"confidence":0.0到1.0,"importance":1到5,"payload":{}}]}。profile/preference 必须带 payload 字段 category 与 facet（如 {"category":"identity","facet":"名字"}），否则只会进待确认候选。'
    "规则：只记长期有用的用户事实（姓名/身份/偏好/重要事件/约定/明确边界）；"
    "寒暄、情绪发泄、临时闲聊不要记；转述别人的话不要标成主人事实；"
    "不要编造原话；不确定就不记；没有可记的就输出 {\"memories\":[]}。"
)


def enabled() -> bool:
    try:
        from .. import settings_store
        return str(settings_store.get("memory.annotator.enabled", "1") or "1") != "0"
    except Exception:
        return True


def _now() -> float:
    import time
    return time.time()


def schedule(session_id: str, message_id: str, content: str, *, delay: float | None = None) -> bool:
    """把一条用户消息放进本会话待标注队列；MERGE_SECONDS 后合并标注。"""
    text = str(content or "").strip()
    if not session_id or not message_id or len(text) < 2:
        return False
    if not enabled():
        return False
    wait = MERGE_SECONDS if delay is None else max(0.0, float(delay))
    with _LOCK:
        _PENDING.setdefault(session_id, []).append(
            {"message_id": message_id, "text": text, "at": _now()}
        )
        if session_id not in _TIMERS:
            t = threading.Timer(wait, _timer_fire, args=(session_id,))
            t.daemon = True
            _TIMERS[session_id] = t
            t.start()
    return True


def _timer_fire(session_id: str) -> None:
    try:
        flush_session(session_id)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("annotator_runner.timer", _exc)


def flush_session(session_id: str) -> dict:
    """立即合并标注某个会话积压的消息（测试与退出前也可手动调用）。"""
    with _LOCK:
        t = _TIMERS.pop(session_id, None)
        items = _PENDING.pop(session_id, [])
    if t is not None:
        try:
            t.cancel()
        except Exception:
            pass
    if not items:
        return {"ok": False, "reason": "empty", "written": 0}
    try:
        return _process_batch(session_id, items)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("annotator_runner.flush", _exc)
        return {"ok": False, "reason": f"error:{type(_exc).__name__}", "written": 0}


def flush_all() -> dict:
    with _LOCK:
        sids = list(_PENDING.keys())
    return {sid: flush_session(sid) for sid in sids}


def pending_count() -> int:
    with _LOCK:
        return sum(len(v) for v in _PENDING.values())


def parse_annotation(raw: str) -> dict | None:
    """从模型文本里取第一个 JSON 对象；坏输出返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    if not isinstance(obj.get("memories"), list):
        obj["memories"] = []
    return obj


def _annotation_prompt(items: list[dict]) -> list[dict]:
    lines = []
    for it in items:
        lines.append(f"[msg {it['message_id']}] {it['text']}")
    user = (
        "下面是用户最近的连续消息，逐条判断有没有值得长期记住的事实；"
        "evidence_quote 必须落在对应那条消息原文里。\n" + "\n".join(lines)
    )
    return [
        {"role": "system", "content": ANNOTATOR_SYSTEM},
        {"role": "user", "content": user},
    ]


def _match_message(items: list[dict], mem: dict) -> dict:
    quote = str(mem.get("evidence_quote") or "").strip()
    if quote:
        for it in reversed(items):
            if quote in it["text"]:
                return it
    # 没有可定位引文时也交给原消息，由 annotator 按原话校验决定是否拒绝
    return items[-1]


def _affect_hint_for_message(conn, message_id: str) -> dict | None:
    """取这条用户消息已经被情绪系统标注出的情绪快照（只读，不重复应用状态机）。"""
    try:
        row = conn.execute(
            "SELECT emotion, intensity, valence, arousal, cause_span FROM affect_events "
            "WHERE message_id=? ORDER BY created_at DESC LIMIT 1", (message_id,)
        ).fetchone()
        if row and row["emotion"]:
            return {"emotion": row["emotion"], "intensity": row["intensity"],
                    "valence": row["valence"], "arousal": row["arousal"],
                    "cause_span": row["cause_span"] or ""}
    except Exception:
        pass
    return None


def _process_batch(session_id: str, items: list[dict], *, llm_call=None) -> dict:
    from . import annotator
    from .. import db

    if llm_call is None:
        from ..llm import client as _client
        llm_call = _client.audit_chat
    prompt = _annotation_prompt(items)
    try:
        raw = llm_call(prompt, max_tokens=600)
    except TypeError:
        raw = llm_call(prompt)
    payload = parse_annotation(raw)
    if payload is None:
        return {"ok": False, "reason": "bad_json", "written": 0, "raw_head": str(raw or "")[:120]}

    grouped: dict[str, list[dict]] = {}
    for mem in payload.get("memories") or []:
        if not isinstance(mem, dict):
            continue
        target = _match_message(items, mem)
        grouped.setdefault(target["message_id"], []).append(mem)
    if not grouped:
        return {"ok": True, "reason": "no_memories", "written": 0}

    conn = db.get_conn()
    written = 0
    summaries: list[dict] = []
    by_id = {it["message_id"]: it for it in items}
    for mid, mems in grouped.items():
        it = by_id.get(mid)
        if not it:
            continue
        try:
            out = annotator.ingest_annotation(
                conn, session_id=session_id, message_id=mid,
                user_text=it["text"], payload={"memories": mems}, origin="self",
                affect_hint=_affect_hint_for_message(conn, mid),
            )
            summaries.append(out)
            written += (len(out.get("written_episodes") or []) + len(out.get("written_profiles") or [])
                        + len(out.get("candidates") or []) + len(out.get("quarantined") or [])
                        + len(out.get("commitments") or []))
        except Exception as _exc:  # noqa: BLE001
            _log_exc("annotator_runner.ingest", _exc)
    return {"ok": True, "reason": "ok", "written": written, "summaries": summaries}