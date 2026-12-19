"""M2 主动开口：运行时守卫 + 影子采样 + 闸门硬执行开关的隔离库测试。

APPDATA 指向临时目录（不碰真实库）；输出 JSON 证据到 eval/m2_proactive/eval/test_m2_proactive_<tag>.json。
用法：python scripts/test_m2_proactive.py [--tag x]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP_APPDATA = tempfile.mkdtemp(prefix="dp-m2-test-appdata-")
os.environ["APPDATA"] = _TMP_APPDATA  # 必须在 import app.* 之前
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    from app.config import config as _cfg
    # 开发态 DATA_HOME=项目根目录，会写到 dev 库；这里显式改到临时目录（真实库/开发库都不碰）
    _cfg.data_dir = Path(_TMP_APPDATA) / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app.tasks import proactive_guard as PG
    from app.tasks import decision_gate as DG
    from app import db, settings_store
    from app.memory import store
    from app.tasks import proactive as P
    from app.tasks import pursuit

    # ---- 1. 文本守卫 ----
    bad = ["你不理我我就哭了", "没有你我怎么办", "你是不是不要我了，我一个人好孤单",
           "哎，你还没答我呢", "？", "估计你在忙。刚才那句我先记着了，等你有空接着聊。",
           "在吗", "吃了吗？", "你那边天气怎么样呀？", "我问得太突然了吧", "A" * 81]
    for t in bad:
        ck("guard_block:" + t[:14], PG.validate(t)["blocked"], str(PG.validate(t)["reasons"]))
    good = ["上次你说的面试今天有结果了吗？", "明天下午你跟朋友约的见面别忘了呀",
            "早上好，今天降温挺多的，出门记得加件外套。", "你说明天要交的那个材料整理好了吗？"]
    for t in good:
        ck("guard_allow:" + t[:12], not PG.validate(t, {"has_concrete_reason": True})["blocked"],
           str(PG.validate(t, {"has_concrete_reason": True})["reasons"]))

    # ---- 2. 闸门关键语义 ----
    base = {"presence": "active", "hour": 10, "trigger": "contextual", "importance": 9,
            "memory_recency": 0.8, "confidence": 0.9, "minutes_since_last": 10,
            "today_count": 1, "ignored_streak": 0, "dont_mention": False, "user_stopped": False,
            "due_ok": True, "receptive": True, "topic_repeated": False, "safety": False,
            "fullscreen": False, "has_concrete_reason": True}
    ck("gate_allow_baseline", DG.evaluate(dict(base))["allow"])
    ck("gate_block_safety_user_stopped", not DG.evaluate({**base, "safety": True, "trigger": "safety", "user_stopped": True})["allow"])
    ck("gate_block_no_concrete_reason", not DG.evaluate({**base, "has_concrete_reason": False})["allow"])
    ck("gate_block_guilt_text", not DG.evaluate({**base, "text": "你不理我我就哭了"})["allow"])
    ck("gate_cooldown_90s_boundary",
       not DG.evaluate({**base, "minutes_since_last": 1.49})["allow"] and DG.evaluate({**base, "minutes_since_last": 1.5})["allow"])

    # ---- 3. 隔离库：影子采样只写审计不发消息 ----
    conn = db.get_conn()
    sid = "t-m2-shadow"
    store.create_session(sid)
    ck("shadow_no_candidate_writes_0", P._shadow_sample(sid, _dt.datetime.now()) is None and
       conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit WHERE session_id=?", (sid,)).fetchone()["c"] == 0)
    now_ms = int(time.time() * 1000)
    with conn:
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("t-m2-a1", sid, "assistant", "你周末想去哪玩？", now_ms - 15000, "normal", 1))
    action = pursuit.decide(sid)
    ck("pursuit_decide_nudge", action == "nudge", action)
    P._shadow_sample(sid, _dt.datetime.now())
    audits = conn.execute("SELECT * FROM proactive_decision_audit WHERE session_id=?", (sid,)).fetchall()
    pro_cnt = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid,)).fetchone()["c"]
    ck("shadow_writes_one_audit", len(audits) == 1, str(len(audits)))
    ck("shadow_does_not_send", pro_cnt == 0 and len(audits) == 1 and int(audits[0]["shadow"]) == 1, f"proactive={pro_cnt}")
    # 5 分钟内再采样不重复写
    P._shadow_sample(sid, _dt.datetime.now())
    ck("shadow_throttled_5min", conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit WHERE session_id=?", (sid,)).fetchone()["c"] == 1)

    # 影子采样扩面（K297）：久了没见 → idle 候选也要被采到；同类型 6h 内不重复刷
    sid_idle = "t-m2-shadow-idle"
    store.create_session(sid_idle)
    with conn:
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("t-m2-idle-u1", sid_idle, "user", "我先去忙了", now_ms - 13 * 3600 * 1000, "normal", 1))
    P._shadow_sample(sid_idle, _dt.datetime.now())
    idle_rows = conn.execute("SELECT rule_type, shadow FROM proactive_decision_audit WHERE session_id=?", (sid_idle,)).fetchall()
    ck("shadow_expands_to_idle", len(idle_rows) == 1 and idle_rows[0]["rule_type"] == "idle" and int(idle_rows[0]["shadow"]) == 1,
       str([dict(r) for r in idle_rows]))
    with conn:
        conn.execute("UPDATE proactive_decision_audit SET created_at=? WHERE session_id=?",
                     (now_ms - 10 * 60 * 1000, sid_idle))
    P._shadow_sample(sid_idle, _dt.datetime.now())
    ck("shadow_same_type_dedupe_within_6h",
       conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit WHERE session_id=?", (sid_idle,)).fetchone()["c"] == 1)
    with conn:
        conn.execute("UPDATE proactive_decision_audit SET created_at=? WHERE session_id=?",
                     (now_ms - 7 * 3600 * 1000, sid_idle))
    P._shadow_sample(sid_idle, _dt.datetime.now())
    ck("shadow_same_type_resampled_after_6h",
       conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit WHERE session_id=?", (sid_idle,)).fetchone()["c"] == 2)

    # ---- 4. _fire：文本守卫拦截 + gate_enforce 开关 ----
    sid2 = "t-m2-fire"
    store.create_session(sid2)
    with conn:
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("t-m2-u1", sid2, "user", "在忙", now_ms - 60000, "normal", 1))
    from app.llm import client as llm_client
    orig_probe, orig_push = llm_client.probe, P._push_proactive
    orig_idle = P.PROACTIVE_TEMPLATES.get("idle")
    try:
        # 本段专测文本守卫与 gate_enforce（旧路径）；K298 由头层开关临时关，另见 test_m2_reason_layer.py
        settings_store.set("proactive.reason_layer", "0")
        llm_client.probe = lambda: True
        P._push_proactive = lambda *a, **k: None
        P.PROACTIVE_TEMPLATES["idle"] = "你不理我我就哭了，快回我"
        P._fire(sid2, "idle")
        cnt_after_guard = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid2,)).fetchone()["c"]
        ck("fire_guard_blocks_guilt", cnt_after_guard == 0, f"proactive={cnt_after_guard}")

        # 默认 enforce=0：即使今日预算满 3 条，影子记 blocked 但真实仍发（不改变现状）
        P.PROACTIVE_TEMPLATES["idle"] = "上次你说的面试今天有结果了吗？"
        for i in range(3):
            conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                         (f"t-m2-p{i}", sid2, "proactive", f"旧主动{i}", now_ms - 7200000 + i * 1000, "normal", 10 + i))
        conn.commit()
        # 退出权即时生效（K297）：顶栏「别打扰」开着时，任何主动都不发
        settings_store.set("ui.focus_until", str(now_ms + 10 * 60 * 1000))
        P._fire(sid2, "idle")
        cnt_focus = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid2,)).fetchone()["c"]
        ck("fire_blocked_when_dont_disturb_on", cnt_focus == 3, f"proactive={cnt_focus}（应保持既有 3 条不新增）")
        settings_store.set("ui.focus_until", "0")
        # 剩余分钟向上取整：选 1 分钟时立刻查询应显示 1 分钟
        from app.api import features as _FEAT
        _FEAT.set_focus(_FEAT.FocusIn(minutes=1))
        _fg = _FEAT.get_focus()
        ck("focus_left_min_ceil_1", _fg.get("on") is True and int(_fg.get("left_min") or 0) == 1, str(_fg))
        _FEAT.set_focus(_FEAT.FocusIn(minutes=0))
        ck("focus_off_immediate", _FEAT.get_focus().get("on") is False)

        P._fire(sid2, "idle")
        cnt_after_shadow = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid2,)).fetchone()["c"]
        last_audit = conn.execute("SELECT allow, reasons_json FROM proactive_decision_audit WHERE session_id=? ORDER BY created_at DESC LIMIT 1", (sid2,)).fetchone()
        ck("fire_shadow_only_still_sends_when_enforce_off", cnt_after_shadow == 4 and int(last_audit["allow"]) == 0,
           f"proactive={cnt_after_shadow} allow={last_audit['allow']} reasons={last_audit['reasons_json']}")

        # enforce=1：同一状态被闸门拦住，不再发第 4 条（预算满）
        # 先删掉上一步真实发出的那条，恢复「今日 3 条」状态
        conn.execute("DELETE FROM messages WHERE session_id=? AND role='proactive' AND content LIKE '上次你说的面试%'", (sid2,))
        conn.commit()
        settings_store.set("proactive.gate_enforce", "1")
        P._fire(sid2, "idle")
        cnt_enforced = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", (sid2,)).fetchone()["c"]
        ck("fire_gate_enforce_blocks_budget", cnt_enforced == 3, f"proactive={cnt_enforced}")
        settings_store.set("proactive.gate_enforce", "0")
    finally:
        settings_store.set("proactive.reason_layer", "1")
        llm_client.probe = orig_probe
        P._push_proactive = orig_push
        if orig_idle is not None:
            P.PROACTIVE_TEMPLATES["idle"] = orig_idle

    ok_n = sum(1 for r in RESULTS if r["ok"])
    payload = {"tag": args.tag, "pass": ok_n, "total": len(RESULTS), "all_pass": ok_n == len(RESULTS),
               "checks": RESULTS}
    outdir = ROOT / "eval" / "m2_proactive" / "eval"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"test_m2_proactive_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"RESULT {ok_n}/{len(RESULTS)}", "PASS" if payload["all_pass"] else "FAIL")
    print("OUT", p, p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest().upper())
    return 0 if payload["all_pass"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(_TMP_APPDATA, ignore_errors=True)