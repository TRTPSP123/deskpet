# -*- coding: utf-8 -*-
"""M1 运行护栏：版本锁 + 每日 LLM 预算硬上限（v0.2 合并定稿 D0）。

- 版本锁：人格基线 G / prompt sha256 / 模型 / 参数版本写入 persona_baseline 与 m1_meta；
  锁后只读，发现漂移只记告警不静默覆盖（换模型必须过黄金集 + 留回退模型）。
- 预算：每日硬上限（默认 300 次 / 150000 tokens），超限抛 BudgetExceeded，调用方降级为本地兜底。
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime

from .. import db

DEFAULT_CALLS = 300
DEFAULT_TOKENS = 150000
BASELINE_G = {
    "energy": 0.78,
    "valence": 0.05,
    "arousal": 0.35,
    "social": 0.45,
    "rest": 0.35,
    "curiosity": 0.55,
    "mood_label": "calm",
    "mood_intensity": 0.3,
}
PROMPT_VERSION = "m1-prompt-20261218"
PARAM_VERSION = "temp=0.8,max_tokens_default=512,max_tokens_deep=2048"
PREREG = {
    "anti_kpi": ["对话轮次", "日活时长", "主动消息打开率", "亲密度数值增长"],
    "success_metrics": ["30天后仍留着比例", "用户主动查看/纠正记忆次数", "盲评同一角色辨识度",
                        "拒绝后收敛率100%", "无LLM动作可读性"],
    "guardrails": ["主动关闭率", "负反馈率", "打扰率", "愧疚话术命中率"],
    "crossing_zero_is_boolean_gate": True,
    "sets": {"boundary_adversarial_30": "m1_boundary_adversarial_30",
             "model_golden_30": "m1_model_golden_30"},
    "budget": {"daily_llm_calls": DEFAULT_CALLS, "daily_llm_tokens": DEFAULT_TOKENS},
    "fallback_model": "deepseek:deepseek-chat",
}


class BudgetExceeded(RuntimeError):
    """每日 LLM 预算耗尽：调用方必须降级，不得继续消耗。"""


def _meta_get(conn, key: str, default=None):
    try:
        row = conn.execute("SELECT value_json FROM m1_meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        return json.loads(row["value_json"] or "{}")
    except Exception:
        return default


def _meta_set(conn, key: str, value) -> None:
    now = int(time.time() * 1000)
    with db._lock:
        conn.execute(
            "INSERT INTO m1_meta(key, value_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), now),
        )
        conn.commit()


def _limit_of(rec: dict, key: str, default: int) -> int:
    """读取上限：0 是合法上限（全部阻断），不能被 or 吞回默认值。"""
    v = rec.get(key, default)
    if v is None or v == "":
        return int(default)
    return int(v)


def _day_key(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y-%m-%d")


def consume_llm_call(calls: int = 1, tokens: int = 0, *, now: float | None = None) -> dict:
    """预算预检/记账。超过硬上限抛 BudgetExceeded；独立连接以免被调用方事务拖住。"""
    try:
        from .. import config as _cfg
        conn = db.get_conn()
    except Exception:
        return {"allowed": True, "skipped": True}
    day = _day_key(now)
    key = f"budget:{day}"
    rec = _meta_get(conn, key, None) or {"calls": 0, "tokens": 0,
                                         "limit_calls": DEFAULT_CALLS,
                                         "limit_tokens": DEFAULT_TOKENS}
    limit_calls = _limit_of(rec, "limit_calls", DEFAULT_CALLS)
    limit_tokens = _limit_of(rec, "limit_tokens", DEFAULT_TOKENS)
    if int(rec.get("calls", 0)) + int(calls) > limit_calls:
        raise BudgetExceeded(f"daily_llm_calls_exceeded:{rec.get('calls')}/{limit_calls}")
    if int(rec.get("tokens", 0)) + int(tokens) > limit_tokens:
        raise BudgetExceeded(f"daily_llm_tokens_exceeded:{rec.get('tokens')}/{limit_tokens}")
    rec["calls"] = int(rec.get("calls", 0)) + int(calls)
    rec["tokens"] = int(rec.get("tokens", 0)) + int(tokens)
    _meta_set(conn, key, rec)
    return rec


def budget_status(day: str | None = None) -> dict:
    conn = db.get_conn()
    d = day or _day_key()
    rec = _meta_get(conn, f"budget:{d}", None) or {
        "calls": 0, "tokens": 0, "limit_calls": DEFAULT_CALLS, "limit_tokens": DEFAULT_TOKENS}
    rec["day"] = d
    return rec


def set_budget_limit(calls: int | None = None, tokens: int | None = None,
                     *, allow_raise: bool = False) -> dict:
    """M1 只允许调低；调高必须显式 allow_raise（默认 False，防静默放宽）。"""
    conn = db.get_conn()
    d = _day_key()
    key = f"budget:{d}"
    rec = _meta_get(conn, key, None) or {"calls": 0, "tokens": 0,
                                         "limit_calls": DEFAULT_CALLS, "limit_tokens": DEFAULT_TOKENS}
    if calls is not None:
        if not allow_raise and int(calls) > _limit_of(rec, "limit_calls", DEFAULT_CALLS):
            raise ValueError("budget_raise_blocked")
        rec["limit_calls"] = int(calls)
    if tokens is not None:
        if not allow_raise and int(tokens) > _limit_of(rec, "limit_tokens", DEFAULT_TOKENS):
            raise ValueError("budget_raise_blocked")
        rec["limit_tokens"] = int(tokens)
    _meta_set(conn, key, rec)
    return rec


def _current_model_key() -> str:
    try:
        from ..llm import client as _client
        cur = _client.current_model() or {}
        prov = str(cur.get("key") or "").split(":", 1)[0]
        model = str(cur.get("model") or "")
        return f"{prov}:{model}" if prov or model else ""
    except Exception:
        return ""


def _prompt_hash() -> str:
    try:
        from ..llm.prompt import build_system_prompt
        return hashlib.sha256(build_system_prompt().encode("utf-8")).hexdigest()
    except Exception:
        return ""


def lock_versions(conn=None) -> dict:
    """D0 版本锁：首次写锁；已锁则只校验并返回漂移信息，不覆盖基线。"""
    if conn is None:
        conn = db.get_conn()
    now = int(time.time() * 1000)
    current = {
        "model_key": _current_model_key(),
        "prompt_sha256": _prompt_hash(),
        "param_version": PARAM_VERSION,
        "prompt_version": PROMPT_VERSION,
        "baseline": BASELINE_G,
    }
    row = None
    try:
        row = conn.execute("SELECT * FROM persona_baseline WHERE id='default'").fetchone()
    except Exception:
        pass
    drift: list[str] = []
    if not row:
        with db._lock:
            conn.execute(
                "INSERT OR REPLACE INTO persona_baseline(id, persona_name, baseline_json, prompt_sha256, "
                "model_key, param_version, locked, locked_at, updated_at) VALUES('default',?,?,?,?,?,?,?,?)",
                ("小桌", json.dumps(BASELINE_G, ensure_ascii=False), current["prompt_sha256"],
                 current["model_key"], PARAM_VERSION, 1, now, now),
            )
            conn.commit()
        if not _meta_get(conn, "prereg", None):
            _meta_set(conn, "prereg", PREREG)
        if not _meta_get(conn, "model_lock", None):
            _meta_set(conn, "model_lock", current)
    else:
        locked = dict(row)
        if locked.get("prompt_sha256") and locked["prompt_sha256"] != current["prompt_sha256"]:
            drift.append("prompt_sha256_changed")
        if locked.get("model_key") and current["model_key"] and locked["model_key"] != current["model_key"]:
            drift.append("model_changed")
        if locked.get("param_version") and locked["param_version"] != PARAM_VERSION:
            drift.append("param_version_changed")
        if drift:
            _meta_set(conn, "version_drift", {"at": now, "drift": drift, "current": current})
    return {"locked": True, "drift": drift, "current": current}


def version_lock_status(conn=None) -> dict:
    if conn is None:
        conn = db.get_conn()
    try:
        row = conn.execute("SELECT * FROM persona_baseline WHERE id='default'").fetchone()
    except Exception:
        row = None
    return {
        "baseline": dict(row) if row else None,
        "model_lock": _meta_get(conn, "model_lock", None),
        "prereg": _meta_get(conn, "prereg", None),
        "drift": _meta_get(conn, "version_drift", None),
        "current": {"model_key": _current_model_key(), "prompt_sha256": _prompt_hash(),
                    "param_version": PARAM_VERSION},
    }


def ensure_default_nofirst_config(conn=None) -> dict:
    """M1 只验默认否配置路径存在：不弹窗逼选、选与不选不影响基础功能。"""
    if conn is None:
        conn = db.get_conn()
    cur = _meta_get(conn, "proactive_consent", None)
    if cur is None:
        cur = {"proactive_enabled": False, "first_choice_offered": False, "selectable": True,
               "skippable": True, "default": False, "requires_modal": False}
        _meta_set(conn, "proactive_consent", cur)
    return cur