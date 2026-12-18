# -*- coding: utf-8 -*-
"""世界模型 v0.5 第二步验收：统一 6 维用户状态快照 + 情绪演出层 v0（隔离临时库）。

覆盖：
S1 六维快照：时间/近三句基调/角色底色/场景/关系温度/边界，每维带 confidence/evidence
S2 演出层：高反差触发、反转优先更有戏方向、同话题只翻一次、单轮戏剧上限
S3 动作袋：12 动作 300 次抽取，最近 10 次重复率 0、最大连坐 1、前 10 次全不同
S4 接线：decision_gate.features_from_db 带快照，用户边界能真正拦住主动开口并写审计

跑法：
  E:\\2026-11-16-19-34-31\\.venv-build\\Scripts\\python.exe -X utf8 scripts\\test_world_model_v2.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT_DIR = ROOT / "eval" / "world_model_v2" / "runs"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@contextmanager
def temp_db(prefix: str):
    from app import config as config_mod
    from app import db

    old_data = config_mod.config.data_dir
    old_db = config_mod.config.db_path
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = tmp / "deskpet.db"
        db._inited = False
        yield tmp
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False


def _seed_user_message(conn, sid: str, text: str, *, when_ms: int | None = None) -> str:
    from app.memory import store

    store.create_session(sid)
    saved = store.save_message(sid, "user", text, client_msg_id="c-" + uuid.uuid4().hex[:10])
    mid = str(saved.get("message_id") or saved.get("id") or "")
    if when_ms is not None and mid:
        conn.execute("UPDATE messages SET time=? WHERE id=?", (int(when_ms), mid))
        conn.commit()
    return mid


def _case_s1() -> tuple[bool, list[str], dict]:
    from app import db
    from app import settings_store
    from app.core import user_state

    with temp_db("dp-wm2-s1-"):
        conn = db.get_conn()
        sid = "s-state"
        # 固定到当天晚间再断言“晚间/深夜”，否则上午跑测试会因真实时钟是 afternoon 误报
        now = int(datetime.now().replace(hour=20, minute=0, second=0, microsecond=0).timestamp() * 1000)
        m1 = _seed_user_message(conn, sid, "今天有点累", when_ms=now - 20_000)
        m2 = _seed_user_message(conn, sid, "不过我考上啦", when_ms=now - 10_000)
        m3 = _seed_user_message(conn, sid, "别说了", when_ms=now - 1_000)
        conn.execute(
            "INSERT INTO affect_events(id, session_id, message_id, emotion, intensity, valence, arousal, "
            "confidence, source, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, sid, m2, "joy", 0.85, 0.8, 0.6, 0.9, "llm", now - 9_000),
        )
        cid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO constraints(id, raw, kind, value, status, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (cid, "别提猫", "no_mention", "猫", "active", now, now),
        )
        rid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO relationship_ledger(id, person, warmth, trust, tension, updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (rid, "user", 0.8, 0.7, 0.1, now),
        )
        conn.commit()
        try:
            settings_store.set("persona.style_mode", "cautious")
        except Exception:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES('persona.style_mode','cautious')"
            )
            conn.commit()
        snap = user_state.build_snapshot(conn, sid, now_ms=now)
        dims = ("time", "recent_3_tone", "character_base", "scene", "relationship_warmth", "boundaries")
        all_dims = all(isinstance(snap.get(k), dict) and "confidence" in snap[k] and "evidence_ids" in snap[k]
                       for k in dims)
        tone = snap["recent_3_tone"]
        b = snap["boundaries"]["value"]
        checks = [
            ("六维齐全且都带 confidence/evidence_ids", all_dims),
            ("时间维：晚间 + 最近用户消息为证", snap["time"]["value"] in ("evening", "late_night")
             and m3 in snap["time"]["evidence_ids"] and snap["since_last_user_msg_sec"] is not None),
            ("近三句基调从 affect_events 取到 happy", tone["value"]["label"] == "happy" and tone["confidence"] > 0
             and any(x == m2 or x.startswith("affect") for x in tone["evidence_ids"])),
            ("角色底色：cautious → careful", snap["character_base"]["value"]["id"] == "careful"
             and snap["character_base"]["value"]["temperament"] == "cautious"),
            ("场景：最近说话 → chat", snap["scene"]["value"] == "chat"),
            ("关系温度 0.8 且带证据", abs(float(snap["relationship_warmth"]["value"]) - 0.8) < 1e-6
             and snap["relationship_warmth"]["evidence_ids"]),
            ("边界：别提猫 + 别说了叫停", b["dont_mention"] and b["user_stopped"]
             and cid in snap["boundaries"]["evidence_ids"]),
        ]
        # 安静场域
        q = user_state.build_snapshot(conn, sid, now_ms=now, presence={"state": "quiet", "hour": 15})
        checks.append(("安静场域 → scene=quiet 且 quiet_mode=true",
                       q["scene"]["value"] == "quiet" and q["boundaries"]["value"]["quiet_mode"]))
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "snapshot": snap, "quiet_scene": q["scene"]["value"]}


def _case_s2_s3() -> tuple[bool, list[str], dict]:
    from app.persona import performance as perf

    # S2 演出层
    st = {}
    d1 = perf.decide(st, prev_state="calm", prev_intensity=0.0, curr_state="hurt",
                     curr_intensity=0.9, reason="acute", topic_id="t1",
                     candidates=["joy", "hurt", "calm"])
    d2 = perf.decide(st, prev_state="hurt", prev_intensity=0.9, curr_state="joy",
                     curr_intensity=0.85, reason="reveal", topic_id="t2",
                     candidates=["joy", "irritated", "calm"])
    d_cap = perf.decide(st, prev_state="joy", prev_intensity=0.9, curr_state="excited",
                        curr_intensity=0.95, reason="acute", topic_id="t3",
                        candidates=["excited", "calm"])
    # 中间插一轮普通，避免单轮上限掩盖同话题规则
    d_mid = perf.decide(st, prev_state="calm", prev_intensity=0.2, curr_state="calm",
                        curr_intensity=0.1, reason="normal", topic_id="")
    d3 = perf.decide(st, prev_state="calm", prev_intensity=0.1, curr_state="low",
                     curr_intensity=0.7, reason="reveal", topic_id="t1",
                     candidates=["joy", "low", "irritated"])
    d4 = perf.decide({}, prev_state="low", prev_intensity=0.8, curr_state="happy",
                     curr_intensity=0.7, reason="joke", topic_id="t9",
                     candidates=["joy", "irritated", "low"])

    # S3 动作袋
    bag = perf.ActionBag([f"a{i}" for i in range(12)], recent_k=10, rng=perf.new_rng(20261217))
    seq = [bag.pick() for _ in range(300)]
    repeat10 = sum(1 for i, x in enumerate(seq) if x in seq[max(0, i - 10):i])
    max_same = cur = 0
    prev = None
    for x in seq:
        cur = cur + 1 if x == prev else 1
        max_same = max(max_same, cur)
        prev = x
    first10_distinct = len(set(seq[:10]))

    checks = [
        ("高反差强触发放行", d1["strong"] and d1["mode"] == "high_contrast"
         and d1["preferred_state"] == "hurt" and d1["settle_after_sec"] == 90),
        ("上一轮强情绪后立刻玩笑/真相反转仍放行（不被上限吞掉）",
         d2["strong"] and d2["reversal"] and d2["mode"] == "high_contrast"),
        ("连续非反转强触发被单轮上限压下", not d_cap["strong"] and d_cap["mode"] == "consecutive_cap"),
        ("中间普通轮重置戏剧上限", not d_mid["strong"] and d_mid["mode"] == "normal"),
        ("同话题第二次强翻被拦", not d3["strong"] and d3["mode"] == "same_topic_once"),
        ("反转优先更有戏方向（irritated 优先于 joy）", d4["strong"] and d4["reversal"]
         and d4["preferred_state"] == "irritated"
         and d4["preferred_states"].index("irritated") < d4["preferred_states"].index("joy")),
        ("动作袋最近10次重复率 0", repeat10 == 0),
        ("动作袋最大连坐 1、前10次全不同", max_same <= 1 and first10_distinct == 10),
    ]
    return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
        "d1": d1, "d2": d2, "d3": d3, "d4": d4,
        "action_metrics": {"repeat10": repeat10, "max_same": max_same,
                           "first10_distinct": first10_distinct}}


def _case_s4() -> tuple[bool, list[str], dict]:
    from app import db
    from app.tasks import decision_gate as dg

    with temp_db("dp-wm2-s4-"):
        conn = db.get_conn()
        sid = "s-wire"
        now = _now_ms()
        m = _seed_user_message(conn, sid, "别提工作了，别说了", when_ms=now - 30_000)
        conn.execute(
            "INSERT INTO constraints(id, raw, kind, value, status, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "别提工作", "no_mention", "工作", "active", now, now),
        )
        conn.commit()
        feats = dg.features_from_db(conn, sid, "thought", "想起一件事", now_ms=now)
        res = dg.evaluate(feats)
        out = dg.log_shadow_fire(conn, sid, "thought", "想起一件事", now_ms=now)
        row = conn.execute("SELECT * FROM proactive_decision_audit ORDER BY created_at DESC LIMIT 1").fetchone()
        fjson = json.loads(row["features_json"]) if row else {}
        checks = [
            ("快照进入 features", isinstance(feats.get("user_state"), dict)
             and "recent_3_tone" in feats["user_state"]),
            ("用户边界被快照识别", feats.get("dont_mention") is True and feats.get("user_stopped") is True),
            ("闸门因边界拦住主动开口", not res["allow"] and res["reason"] in ("用户说过别提", "用户叫停/收尾")),
            ("影子审计落盘且含 user_state", bool(row) and "user_state" in fjson and not out["allow"]),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "features": feats, "res": res, "audit_reason": row["reason"] if row else ""}


def _case_s5() -> tuple[bool, list[str], dict]:
    """回归真实库影子回放抓到的 bug：banned_word（如「不要说了」）不能当成 dont_mention 一刀切。"""
    from app import db
    from app.tasks import decision_gate as dg

    with temp_db("dp-wm2-s5-"):
        conn = db.get_conn()
        sid = "s-banned-word"
        now = _now_ms()
        _seed_user_message(conn, sid, "今天天气不错", when_ms=now - 20_000)
        conn.execute(
            "INSERT INTO constraints(id, raw, kind, value, status, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "不要说了", "banned_word", "了", "active", now, now),
        )
        conn.commit()
        feats = dg.features_from_db(conn, sid, "thought", "想起一件事", now_ms=now)
        res = dg.evaluate(feats)
        checks = [
            ("banned_word 不污染 dont_mention/user_stopped",
             feats.get("dont_mention") is False and feats.get("user_stopped") is False),
            ("只有 banned_word 时分数够就放行（不被一刀切拦死）",
             res["allow"] is True and res["reason"] in ("pass", "允许")),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "features": feats, "res": res}


def _case_s6() -> tuple[bool, list[str], dict]:
    """主线接线：6 维状态参考进 system prompt；回复生成走演出层并带 performance 结果。"""
    from app import db
    from app.core import context
    from app.llm import client as llm_client
    from app.llm import reply as reply_mod
    from app.persona import performance as perf

    with temp_db("dp-wm2-s6-"):
        conn = db.get_conn()
        sid = "s-wire-main"
        now = _now_ms()
        _seed_user_message(conn, sid, "我好难过，其实开玩笑的", when_ms=now - 1000)
        msgs = context.build_messages(sid)
        sys_text = str((msgs[0] or {}).get("content") or "") if msgs else ""
        has_state_block = "【状态参考】" in sys_text and "你的角色底色" in sys_text
        # 主模型打桩，避免真实联网
        orig_chat = llm_client.chat
        captured = {}

        def _fake_chat(messages, **kw):
            captured["system"] = str((messages[0] or {}).get("content") or "")
            return "嗯，我在听。"

        perf.reset_sessions()
        try:
            llm_client.chat = _fake_chat
            res = reply_mod.generate_reply(sid, "我好难过，其实开玩笑的")
        finally:
            llm_client.chat = orig_chat
        pout = res.get("performance") or {}
        checks = [
            ("状态参考注入主模型 system prompt", has_state_block),
            ("演出层方向提示注入 system prompt", "【这一轮的情绪演出】" in captured.get("system", "")),
            ("回复结果带 performance 元数据且识别为玩笑反转",
             pout.get("strong") is True and pout.get("reason") == "joke" and pout.get("reversal") is True),
            ("强表演时输出情绪切到演出方向（irritated → angry）供桌面动作",
             res.get("emotion") == "angry" and float(res.get("emotion_intensity") or 0) >= 0.75),
            ("状态栏与演出后情绪一致（生气，不再显示开心）",
             "生气" in str(res.get("bracket") or "") and "开心" not in str(res.get("bracket") or "")),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "sys_tail": sys_text[-300:], "captured_tail": captured.get("system", "")[-260:],
            "performance": pout,
        }


def _case_s7() -> tuple[bool, list[str], dict]:
    """真实 A/B 抓到的漏剥：模型给了不在受控枚举的 affect（如 relieved），校验不通过时标注块也不能漏进正文。"""
    from app import db
    from app.llm import client as llm_client
    from app.llm import reply as reply_mod
    from app.persona import performance as perf

    with temp_db("dp-wm2-s7-"):
        conn = db.get_conn()
        sid = "s-strip-invalid-affect"
        _seed_user_message(conn, sid, "哈哈骗你的啦，它没事。", when_ms=_now_ms() - 1000)
        orig_chat = llm_client.chat
        leaked = ("哎哟，吓我一跳。还好它好好的。\n\n```json\n"
                  "{\"affect\":{\"emotion\":\"relieved\",\"intensity\":0.6,\"confidence\":0.9}}\n```")

        def _fake_chat(messages, **kw):
            return leaked

        perf.reset_sessions()
        try:
            llm_client.chat = _fake_chat
            res = reply_mod.generate_reply(sid, "哈哈骗你的啦，它没事。")
        finally:
            llm_client.chat = orig_chat
        reply = str(res.get("reply") or "")
        checks = [
            ("非法 affect 块被剥离，不泄进正文", "affect" not in reply and "```" not in reply
             and "relieved" not in reply and "吓我一跳" in reply),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "reply": reply, "performance": res.get("performance")}


def _case_s8() -> tuple[bool, list[str], dict]:
    """S8 关系台账与来源：模型 relationship_delta 落 relationship_ledger；本地兜底标 source=rule；六维关系优先读台账。"""
    from app import db
    from app.core import user_state
    from app.persona import affect

    with temp_db("dp-wm2-s8-"):
        conn = db.get_conn()
        sid = "s-rel-ledger"
        user_text = "谢谢你一直陪着我，真的很信任你"
        raw = ('''能陪着你我也踏实。\n\n```json\n{"affect":{"emotion":"warm","intensity":0.7,"confidence":0.9,'''
               '''"cause_span":"真的很信任你","valence":0.7,"arousal":0.5,"dominance":0.5,'''
               '''"shift":"normal","crisis":false,'''
               '''"relationship_delta":{"warmth":0.08,"trust":0.06,"tension":0.0}}}\n```''')
        r1 = affect.apply_reply(affect.DEFAULT_KEY, user_text, raw, session_id=sid)
        led1 = conn.execute("SELECT * FROM relationship_ledger WHERE person='user' AND topic='general'").fetchone()
        r2 = affect.apply_local_text(affect.DEFAULT_KEY, "烦死了，别惹我", "irritated", 0.8, session_id=sid)
        led2 = conn.execute("SELECT * FROM relationship_ledger WHERE person='user' AND topic='general'").fetchone()
        srcs = [dict(x) for x in conn.execute(
            "SELECT source, source_kind, emotion FROM affect_events ORDER BY created_at, rowid").fetchall()]
        snap = user_state.build_snapshot(conn, sid, now_ms=_now_ms())
        rw = snap["relationship_warmth"]
        checks = [
            ("模型 relationship_delta 新建台账 0.58/0.56/0.0",
             bool(led1) and abs(float(led1["warmth"]) - 0.58) < 1e-6
             and abs(float(led1["trust"]) - 0.56) < 1e-6 and abs(float(led1["tension"])) < 1e-6
             and bool(r1.get("applied"))),
            ("本地兜底也小幅更新关系台账 0.56/0.55/0.04",
             bool(led2) and abs(float(led2["warmth"]) - 0.56) < 1e-6
             and abs(float(led2["trust"]) - 0.55) < 1e-6 and abs(float(led2["tension"]) - 0.04) < 1e-6
             and bool(r2.get("applied"))),
            ("来源不混：模型=llm/model_inferred，本地兜底=rule/rule_inferred",
             len(srcs) == 2 and srcs[0]["source"] == "llm" and srcs[0]["source_kind"] == "model_inferred"
             and srcs[1]["source"] == "rule" and srcs[1]["source_kind"] == "rule_inferred"),
            ("六维关系温度优先读台账 0.56 且 confidence=0.8",
             abs(float(rw.get("value") or -1) - 0.56) < 1e-6 and abs(float(rw.get("confidence") or 0) - 0.8) < 1e-6
             and any(str(x).startswith("relationship:") for x in (rw.get("evidence_ids") or []))),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "ledger_after_model": dict(led1) if led1 else None,
            "ledger_after_local": dict(led2) if led2 else None,
            "sources": srcs, "relationship_warmth": rw,
        }


def _case_s9() -> tuple[bool, list[str], dict]:
    """S9 自然语言边界：带从句的叫停/求安静能进六维并拦主动；长句不误伤危机短句判定。"""
    from app import db
    from app.core import intents, user_state
    from app.tasks import decision_gate as dg

    with temp_db("dp-wm2-s9-"):
        conn = db.get_conn()
        now = int(datetime.now().replace(hour=20, minute=0, second=0, microsecond=0).timestamp() * 1000)
        sid_stop = "s-boundary-stop"
        _seed_user_message(conn, sid_stop, "别说了，让我自己待会儿", when_ms=now - 1000)
        sid_quiet = "s-boundary-quiet"
        _seed_user_message(conn, sid_quiet, "你先别老催我，我就想安静一会儿", when_ms=now - 1000)
        sid_topic = "s-boundary-topic"
        _seed_user_message(conn, sid_topic, "别跟我说报表了，我今天不想听工作的事", when_ms=now - 1000)
        b_stop = user_state.build_snapshot(conn, sid_stop, now_ms=now)["boundaries"]["value"]
        b_quiet = user_state.build_snapshot(conn, sid_quiet, now_ms=now)["boundaries"]["value"]
        b_topic = user_state.build_snapshot(conn, sid_topic, now_ms=now)["boundaries"]["value"]
        feats = dg.features_from_db(conn, sid_stop, "thought", "想起一件事", now_ms=now)
        gate = dg.evaluate(feats)
        checks = [
            ("带从句叫停 → user_stopped=True 且闸门拦住",
             b_stop.get("user_stopped") is True and feats.get("user_stopped") is True
             and gate.get("allow") is False and gate.get("reason") == "用户叫停/收尾"),
            ("别催我+想安静 → user_stopped=True",
             b_quiet.get("user_stopped") is True),
            ("别跟我说某话题 → dont_mention=True 且不误标全量叫停",
             b_topic.get("dont_mention") is True and b_topic.get("user_stopped") is False),
            ("保护危机检测的短句锚定语义未被放宽",
             intents.is_stop_command("不要说了") is True
             and intents.is_stop_command("我不想活了别说了") is False),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "stop": b_stop, "quiet": b_quiet, "topic": b_topic, "gate": gate}


CASES = [("S1", _case_s1), ("S2-3", _case_s2_s3), ("S4", _case_s4), ("S5", _case_s5),
         ("S6", _case_s6), ("S7", _case_s7), ("S8", _case_s8), ("S9", _case_s9)]


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    run_id = "run_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = OUT_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    results = []
    passed = 0
    for name, fn in CASES:
        t0 = time.time()
        try:
            ok, checks, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, checks, detail = False, [f"异常: {exc}"], {"traceback": traceback.format_exc()}
        passed += 1 if ok else 0
        results.append({"case": name, "passed": ok, "checks": checks, "detail": detail,
                        "ms": round((time.time() - t0) * 1000, 1)})
    report = {
        "suite": "world_model_v2", "run_id": run_id, "created_at": _now_ms(),
        "total": len(CASES), "passed": passed, "verdict": "pass" if passed == len(CASES) else "fail",
        "results": results,
        "files": {
            "app/core/user_state.py": _sha_file(ROOT / "app/core/user_state.py"),
            "app/core/intents.py": _sha_file(ROOT / "app/core/intents.py"),
            "app/persona/performance.py": _sha_file(ROOT / "app/persona/performance.py"),
            "app/persona/affect.py": _sha_file(ROOT / "app/persona/affect.py"),
            "app/tasks/decision_gate.py": _sha_file(ROOT / "app/tasks/decision_gate.py"),
            "scripts/test_world_model_v2.py": _sha_file(Path(__file__)),
        },
    }
    out = run_dir / "report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"verdict": report["verdict"], "passed": passed, "total": len(CASES),
                      "report": str(out), "sha256": _sha_file(out)}, ensure_ascii=False))
    for r in results:
        print(("PASS " if r["passed"] else "FAIL ") + r["case"])
        for c in r["checks"]:
            if "[FAIL]" in c:
                print("   - " + c)
        if not r["passed"]:
            print("   detail:", json.dumps(r["detail"], ensure_ascii=False)[:1000])
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())