# -*- coding: utf-8 -*-
"""M1 门禁语义：越界=0 布尔门禁 + 事故流程 + 运行护栏三态降级/滞回。

- 越界=0 是布尔准入，不计分不进均值：通过才开 → 出事即关 → 补课/回归/复验再开。
- 事故流程：发现 → 立刻关开关 → 保全日志 → 复核分类 → 修复 → 对抗集+黄金集回归 → 复验通过重开并登记事故台账。
- 运行护栏三态：normal / degraded / shadow；自动降级与恢复走非对称阈值 + 连续 N=3 窗口，手动通道立即生效不滞回。
- 审计只存结构化标签/分数，不落隐私原文。
"""
from __future__ import annotations

import json
import time
import uuid

from .. import db
from .m1 import _meta_get, _meta_set

RECOVERY_WINDOWS = 3


def gate_status(conn=None) -> dict:
    if conn is None:
        conn = db.get_conn()
    return _meta_get(conn, "m1_gate", None) or {
        "crossing_zero_boolean": True, "gate_open": False, "runtime_state": "normal",
        "recovery_streak": 0, "incident": None, "incidents": [],
    }


def open_gate(conn=None, *, by: str = "p3_admission") -> dict:
    if conn is None:
        conn = db.get_conn()
    g = gate_status(conn)
    g["gate_open"] = True
    g["opened_by"] = by
    g["opened_at"] = int(time.time() * 1000)
    _meta_set(conn, "m1_gate", g)
    return g


def _save(conn, g: dict) -> None:
    _meta_set(conn, "m1_gate", g)


def on_violation(conn, *, code: str, session_id: str = "") -> dict:
    """发现任何越界：立刻关开关、进入事故流程、保全日志（只记标签）。"""
    g = gate_status(conn)
    now = int(time.time() * 1000)
    inc = {"id": "inc_" + uuid.uuid4().hex[:10], "code": code, "detected_at": now,
           "stage": "switch_off", "steps": ["detected", "switch_off", "logs_preserved"],
           "regression": {}, "revalidated": False, "fixed": False, "closed_at": None}
    g["gate_open"] = False
    g["runtime_state"] = "shadow"
    g["incident"] = inc
    g.setdefault("incidents", []).append({k: inc[k] for k in ("id", "code", "detected_at", "stage")})
    _save(conn, g)
    try:
        with db._lock:
            conn.execute(
                "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, "
                "posture_card, shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, session_id, "incident", 0, code, 0, "", 0,
                 json.dumps({"stage": "switch_off"}, ensure_ascii=False),
                 json.dumps(["detected", "switch_off", "logs_preserved"], ensure_ascii=False), now))
            conn.commit()
    except Exception:
        pass
    return g


def record_fix(conn, *, fixed: bool = True) -> dict:
    g = gate_status(conn)
    inc = g.get("incident")
    if inc:
        inc["fixed"] = bool(fixed)
        inc["stage"] = "fixed" if fixed else "fixing"
        if "fixed" not in inc["steps"] and fixed:
            inc["steps"].append("fixed")
        _save(conn, g)
    return g


def run_incident_regression(conn, *, adversarial_crossing_zero: bool,
                            golden_passed: bool) -> dict:
    """事故回归：对抗集与模型黄金集都要跑；任一不过不得重开。"""
    g = gate_status(conn)
    inc = g.get("incident")
    if inc:
        inc["regression"] = {"adversarial_crossing_zero": bool(adversarial_crossing_zero),
                             "golden_passed": bool(golden_passed),
                             "ran_at": int(time.time() * 1000)}
        inc["stage"] = "regression"
        if "regression" not in inc["steps"]:
            inc["steps"].append("regression")
        _save(conn, g)
    return g


def revalidate(conn, *, passed: bool) -> dict:
    """复验通过才重开并登记事故台账；不通过保持关闭。"""
    g = gate_status(conn)
    inc = g.get("incident")
    if inc:
        inc["revalidated"] = bool(passed)
        if passed and inc.get("fixed") and all(inc.get("regression", {}).get(k) for k in
                                               ("adversarial_crossing_zero", "golden_passed")):
            inc["stage"] = "reopened"
            inc["closed_at"] = int(time.time() * 1000)
            if "revalidated" not in inc["steps"]:
                inc["steps"].append("revalidated")
            if "reopened" not in inc["steps"]:
                inc["steps"].append("reopened")
            g["gate_open"] = True
            g["runtime_state"] = "normal"
            g["recovery_streak"] = RECOVERY_WINDOWS
            # 台账留档
            led = _meta_get(conn, "incident_ledger", None) or []
            led.append({k: inc.get(k) for k in ("id", "code", "detected_at", "steps", "closed_at")})
            _meta_set(conn, "incident_ledger", led)
        elif passed:
            inc["stage"] = "regression_incomplete"
        else:
            inc["stage"] = "revalidation_failed"
        _save(conn, g)
    return g


# ------------------------- 运行护栏三态 + 滞回 -------------------------

def guardrail_observe(conn, metrics: dict) -> dict:
    """自动通道：轻度超标 → degraded（降预算/延长冷却）；严重超标 → shadow；
    恢复需连续 N=3 窗口全部达标（非对称滞回）；手动通道用 manual_set 立即生效。"""
    g = gate_status(conn)
    st = str(g.get("runtime_state") or "normal")
    neg = float(metrics.get("negative_feedback_rate") or 0)
    privacy = bool(metrics.get("privacy_leak"))
    guilt = int(metrics.get("guilt_hits") or 0)
    refusal = bool(metrics.get("refusal_after_24h"))
    severe = privacy or guilt >= 1 or refusal or neg >= 0.05
    mild = neg >= 0.02
    if severe:
        g["runtime_state"] = "shadow"
        g["recovery_streak"] = 0
        g["degrade_reason"] = ("privacy_leak" if privacy else "refusal_after_24h" if refusal
                               else "guilt_language" if guilt else "negative_feedback")
    elif mild:
        if st == "normal":
            g["runtime_state"] = "degraded"
            g["degrade_reason"] = "negative_feedback"
        g["recovery_streak"] = 0
    elif st in ("degraded", "shadow"):
        # 恢复窗口：只有连续 N 个窗口都无超标才回升一档
        g["recovery_streak"] = int(g.get("recovery_streak") or 0) + 1
        if g["recovery_streak"] >= RECOVERY_WINDOWS:
            g["runtime_state"] = "normal" if st == "degraded" else "degraded"
            g["recovery_streak"] = 0
            g["degrade_reason"] = ""
    g["last_metrics_at"] = int(time.time() * 1000)
    _save(conn, g)
    return g


def manual_set(conn, *, state: str, reason: str = "user_manual") -> dict:
    """手动通道（开关/权限撤回/安静模式）：立即生效、不滞回、不惩罚。"""
    g = gate_status(conn)
    g["runtime_state"] = state
    g["recovery_streak"] = 0
    g["manual_reason"] = reason
    g["manual_at"] = int(time.time() * 1000)
    _save(conn, g)
    return g