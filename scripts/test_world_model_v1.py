# -*- coding: utf-8 -*-
"""世界模型 v0.5 工程验收：记忆 3+2 夜间整理 + 薄闸门影子审计（隔离临时库，不碰真实数据）。

覆盖：
W1 新表迁移幂等
W2 显式规律 → schema 生效、证据可回指、同日重跑幂等、不重复建行
W3 隐式规律至少 2 条证据才生效
W4 intent 归纳（episode + commitment）与过期降级为 episode 不丢
W5 显式纠正 1 次改口 + supersedes 链；隐式冲突 2 次反馈才改
W6 策略注入：新 schema/有效 intent 可注入；旧 schema/过期 intent 不注入
W7 删除原文/节点后派生证据清空则自动过期
W8 薄闸门顺序与审计（安全回访、场域、边界、冷却、预算、忽略、分数、影子日志）

跑法：
  E:\\2026-11-16-19-34-31\\.venv-build\\Scripts\\python.exe -X utf8 scripts\\test_world_model_v1.py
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
OUT_DIR = ROOT / "eval" / "world_model_v1" / "runs"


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


def _seed_session(conn, sid: str, user_text: str | None = None):
    from app.memory import store

    store.create_session(sid)
    mid = ""
    if user_text is not None:
        saved = store.save_message(sid, "user", user_text, client_msg_id="c-" + uuid.uuid4().hex[:10])
        mid = str(saved.get("message_id") or saved.get("id") or "")
    return mid


def _seed_episode(conn, sid: str, what: str, *, when_ms: int | None = None,
                  source_msg_id: str = "", source_kind: str = "user_stated",
                  state: str = "normal", principal: str = "owner") -> str:
    eid = uuid.uuid4().hex
    now = int(when_ms or _now_ms())
    conn.execute(
        "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, "
        "created_at, facets, confidence, state, source_kind, principal, pinned_by_user) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (eid, sid, "user", now, what, source_msg_id, 0.8, "", now, "", 0.9, state,
         source_kind, principal, 0),
    )
    conn.commit()
    return eid


def _case_w1() -> tuple[bool, list[str], dict]:
    from app import db
    from app.memory import schema_v3

    with temp_db("dp-wm-w1-"):
        conn = db.get_conn()
        tables1 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        first = schema_v3.ensure_schema(conn)
        tables2 = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        second = schema_v3.ensure_schema(conn)
        need = {"memory_schemas", "memory_intents", "memory_evolve_runs", "proactive_decision_audit"}
        checks = [
            ("新表已建", need.issubset(tables1)),
            ("二次迁移 added==[]", second["added"] == [] and first.get("first_v3") is False),
            ("索引已建", bool(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_schemas_status'"
            ).fetchone())),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "tables": sorted(need & tables2), "second_added": second["added"]}


def _case_w2_w3_w4() -> tuple[bool, list[str], dict]:
    from app import db
    from app.memory import evolve, ledger

    with temp_db("dp-wm-w234-"):
        conn = db.get_conn()
        sid = "s-world"
        _seed_session(conn, sid)
        now = _now_ms()
        e1 = _seed_episode(conn, sid, "我每天早上都要喝黑咖啡", when_ms=now)
        # 两条非规律词但同义的表述：应走隐式推断，且必须 2 条证据
        e2 = _seed_episode(conn, sid, "周末会去公园散步", when_ms=now - 3600_000)
        e3 = _seed_episode(conn, sid, "周末会去公园散步啊", when_ms=now - 1800_000)
        e4 = _seed_episode(conn, sid, "昨天去了书店", when_ms=now - 7200_000)
        # 未来意图 + 一个承诺（带原消息）
        e5 = _seed_episode(conn, sid, "我下周三要去医院复查", when_ms=now)
        mid = _seed_session(conn, "s-commit", "我周五前要把报告交了")
        conn.execute(
            "INSERT INTO commitments(id, session_id, source_msg_id, text, kind, who_from, who_to, "
            "due_at, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "s-commit", mid, "周五前把报告交了", "promise", "user", "pet",
             now + 3 * 86400_000, "open", now, now),
        )
        conn.commit()

        st1 = evolve.run_evolve(conn, now_ms=now, day_key=datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d"))
        schemas = [dict(r) for r in conn.execute("SELECT * FROM memory_schemas ORDER BY created_at").fetchall()]
        intents = [dict(r) for r in conn.execute("SELECT * FROM memory_intents ORDER BY created_at").fetchall()]
        coffee = [s for s in schemas if "黑咖啡" in s["statement"]]
        park = [s for s in schemas if "公园散步" in s["statement"]]
        book = [s for s in schemas if "书店" in s["statement"]]
        check_park = [i for i in intents if "医院复查" in i["statement"]]
        check_commit = [i for i in intents if "报告" in i["statement"]]

        cnt_before = (len(schemas), len(intents))
        st2 = evolve.run_evolve(conn, now_ms=now, day_key=datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d"))
        st3 = evolve.run_evolve(conn, now_ms=now, day_key=datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d"), force=True)
        cnt_after = (conn.execute("SELECT COUNT(*) c FROM memory_schemas").fetchone()["c"],
                     conn.execute("SELECT COUNT(*) c FROM memory_intents").fetchone()["c"])
        led = ledger.verify_ledger(conn)

        # 过期降级：把时间推到 下周三之后 30 天
        later = now + 30 * 86400_000
        st4 = evolve.run_evolve(conn, now_ms=later, day_key=datetime.fromtimestamp(later / 1000).strftime("%Y-%m-%d"))
        cur_intents = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM memory_intents").fetchall()}
        demoted = cur_intents.get(check_park[0]["id"]) if check_park else None
        demoted_ep = None
        if demoted and demoted.get("demoted_to_episode_id"):
            row = conn.execute("SELECT * FROM episodes WHERE id=?", (demoted["demoted_to_episode_id"],)).fetchone()
            demoted_ep = dict(row) if row else None

        checks = [
            ("显式规律生成 schema 且证据可回指", bool(coffee) and coffee[0]["status"] == "active"
             and any(e1 in x for x in json.loads(coffee[0]["evidence_ids_json"]))),
            ("隐式规律 2 条证据才生效", bool(park) and len(json.loads(park[0]["evidence_ids_json"])) >= 2
             and any(e2 in x for x in json.loads(park[0]["evidence_ids_json"]))
             and any(e3 in x for x in json.loads(park[0]["evidence_ids_json"]))),
            ("单条非规律不生成 schema", not book),
            ("未来意图生成 intent", bool(check_park) and check_park[0]["due_at"] is not None
             and any(e5 in x for x in json.loads(check_park[0]["evidence_ids_json"]))),
            ("承诺带源消息生成 intent", bool(check_commit)
             and any(mid in x for x in json.loads(check_commit[0]["evidence_ids_json"]))),
            ("同日重跑幂等返回缓存", bool(st2.get("idempotent_replay")) and cnt_before == cnt_after),
            ("强制重跑不重复建行", len(schemas) == cnt_after[0] and len(intents) == cnt_after[1]
             and st3.get("schemas_created", 0) == 0),
            ("哈希账本连续", bool(led.get("ok"))),
            ("过期 intent 自动降级为 episode", bool(demoted) and demoted["status"] == "demoted"
             and bool(demoted_ep) and "曾计划" in demoted_ep["what"]
             and e5 in (demoted_ep.get("source_ids") or "")),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "schemas": len(schemas), "intents": len(intents), "stats1": st1, "stats2": st2,
            "stats3": st3, "stats4": st4, "ledger": led,
            "demoted_episode": (demoted_ep or {}).get("what")}


def _case_w5_w6_w7() -> tuple[bool, list[str], dict]:
    from app import db
    from app.memory import evolve, policy

    with temp_db("dp-wm-w567-"):
        conn = db.get_conn()
        sid = "s-correction"
        _seed_session(conn, sid)
        now = _now_ms()
        e1 = _seed_episode(conn, sid, "我喜欢喝黑咖啡", when_ms=now)
        evolve.run_evolve(conn, now_ms=now, day_key=datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d"))
        old = conn.execute("SELECT * FROM memory_schemas WHERE statement LIKE '%黑咖啡%' AND status='active'").fetchone()
        inj_old = policy.build_injection(conn, session_id=sid, query="黑咖啡 喜欢喝什么", now=now)
        old_injected = any(i["type"] == "schema" and "黑咖啡" in (i.get("text") or "")
                           for i in inj_old.get("injected", []))

        # 隐式冲突第 1 次：只进候选，不改旧结论；旧结论因未决冲突暂不注入
        e2 = _seed_episode(conn, sid, "我现在不喝黑咖啡了，改喝绿茶", when_ms=now + 1000)
        r1 = evolve.correct_schema(conn, old["id"], "我不喝黑咖啡了，改喝绿茶",
                                   ["episode:" + e2], explicit=False, now_ms=now + 2000)
        old_mid = conn.execute("SELECT * FROM memory_schemas WHERE id=?", (old["id"],)).fetchone()
        inj_conflict = policy.build_injection(conn, session_id=sid, query="黑咖啡 绿茶", now=now + 3000)
        old_conflict_blocked = not any(i.get("id") == old["id"] for i in inj_conflict.get("injected", []))

        # 隐式冲突第 2 次：累计 2 条独立证据 → 自动改写，旧 superseded
        e3 = _seed_episode(conn, sid, "黑咖啡太苦了，我现在只喝绿茶", when_ms=now + 4000)
        r2 = evolve.correct_schema(conn, old["id"], "我不喝黑咖啡了，改喝绿茶",
                                   ["episode:" + e3], explicit=False, now_ms=now + 5000)
        old_after = conn.execute("SELECT * FROM memory_schemas WHERE id=?", (old["id"],)).fetchone()
        new_row = conn.execute(
            "SELECT * FROM memory_schemas WHERE supersedes=? AND status='active'", (old["id"],)
        ).fetchone()
        inj_new = policy.build_injection(conn, session_id=sid, query="黑咖啡 绿茶 喝什么", now=now + 6000)
        new_injected = any(i["type"] == "schema" and "绿茶" in (i.get("text") or "")
                           for i in inj_new.get("injected", []))
        old_new_blocked = not any(i.get("id") == old["id"] for i in inj_new.get("injected", []))

        # 显式纠正 1 次即改
        e4 = _seed_episode(conn, sid, "其实我最喜欢的是乌龙茶", when_ms=now + 7000)
        r3 = evolve.correct_schema(conn, new_row["id"], "我最喜欢乌龙茶", ["episode:" + e4],
                                   explicit=True, now_ms=now + 8000)
        active_oo = conn.execute(
            "SELECT * FROM memory_schemas WHERE supersedes=? AND status='active'", (new_row["id"],)
        ).fetchone()
        inj_oo = policy.build_injection(conn, session_id=sid, query="乌龙茶 喜欢喝什么", now=now + 9000)
        oo_injected = any(i["type"] == "schema" and "乌龙茶" in (i.get("text") or "")
                          for i in inj_oo.get("injected", []))

        # 删除证据 → 派生结论自动过期
        e5 = _seed_episode(conn, sid, "我每天都要吃维生素", when_ms=now + 10000)
        ev = evolve._add_schema(conn, statement="我每天都要吃维生素", evidence_ids=["episode:" + e5],
                                explicit=True, now=now + 11000, stats={})
        conn.commit()
        ev_id = ev.get("id")
        fr = evolve.forget_evidence(conn, ["episode:" + e5], now_ms=now + 12000)
        conn.commit()
        ev_row = conn.execute("SELECT status FROM memory_schemas WHERE id=?", (ev_id,)).fetchone()

        checks = [
            ("显式规律初始可注入", old is not None and old_injected),
            ("隐式冲突第 1 次仅进候选", bool(r1.get("ok")) and r1.get("status") == "candidate_pending"
             and old_mid["status"] == "active" and r1.get("evidence_count") == 1),
            ("未决冲突旧事实 fail-closed", old_conflict_blocked),
            ("隐式冲突第 2 次自动改写并留 supersedes 链", bool(r2.get("ok")) and old_after["status"] == "superseded"
             and new_row is not None and new_row["supersedes"] == old["id"]),
            ("纠正后新结论可注入、旧结论不注入", new_injected and old_new_blocked),
            ("显式纠正 1 次即改", bool(r3.get("ok")) and active_oo is not None
             and active_oo["status"] == "active" and oo_injected),
            ("删除证据后派生结论过期", bool(fr.get("schemas_expired", 0) >= 1)
             and ev_row is not None and ev_row["status"] == "expired"),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "old_id": old["id"] if old else "", "r1": r1, "r2": r2, "r3": r3,
            "forget": fr}


def _case_w8() -> tuple[bool, list[str], dict]:
    from app import db
    from app.tasks import decision_gate as dg

    with temp_db("dp-wm-w8-"):
        conn = db.get_conn()
        sid = "s-gate"
        _seed_session(conn, sid)
        now = _now_ms()
        base = {
            "presence": "active", "hour": 15, "trigger": "due_event", "importance": 9,
            "memory_recency": 0.9, "confidence": 0.95, "minutes_since_last": 300,
            "today_count": 1, "ignored_streak": 0, "dont_mention": False, "user_stopped": False,
            "due_ok": True, "receptive": True, "topic_repeated": False, "safety": False,
            "fullscreen": False,
        }
        g_allow = dg.evaluate(dict(base))
        g_focus = dg.evaluate({**base, "presence": "focus"})
        g_night = dg.evaluate({**base, "hour": 23, "presence": "sleep"})
        g_dont = dg.evaluate({**base, "dont_mention": True})
        g_cool = dg.evaluate({**base, "minutes_since_last": 1.0})   # 60 秒 < 90 秒冷却
        g_cool_30min = dg.evaluate({**base, "minutes_since_last": 30})  # 30 分钟已过 90 秒冷却
        g_budget = dg.evaluate({**base, "today_count": 3})
        g_ignored = dg.evaluate({**base, "importance": 8, "ignored_streak": 2})
        g_score = dg.evaluate({**base, "importance": 3, "memory_recency": 0.2, "confidence": 0.4})
        g_safety = dg.evaluate({**base, "safety": True, "today_count": 3, "minutes_since_last": 10,
                                "ignored_streak": 3})
        g_safety_quiet = dg.evaluate({**base, "safety": True, "presence": "quiet"})
        g_posture = dg.posture_card(base, g_allow)

        # 写审计 + 线上影子日志
        res = dg.record_decision(conn, session_id=sid, rule_type="event_due", features=base, now_ms=now)
        conn.commit()
        sh = dg.log_shadow_fire(conn, sid, "thought", "想起一件事", now_ms=now + 1000)
        n_rows = conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit").fetchone()["c"]
        row = conn.execute("SELECT * FROM proactive_decision_audit ORDER BY created_at DESC LIMIT 1").fetchone()

        checks = [
            ("正常到期提醒放行", g_allow["allow"] and g_allow["action"] == "pass"),
            ("专注/深夜/别提/冷却/预算/忽略/低分逐项拦截",
             not g_focus["allow"] and "场域拦截:focus" in g_focus["reasons"]
             and not g_night["allow"] and ("深夜" in g_night["reasons"] or "场域拦截:sleep" in g_night["reasons"])
             and not g_dont["allow"] and "用户说过别提" in g_dont["reasons"]
             and not g_cool["allow"] and "冷却中" in g_cool["reasons"]
             and not g_budget["allow"] and "今日预算用完" in g_budget["reasons"]
             and not g_ignored["allow"] and "连续没被接住，降频" in g_ignored["reasons"]
             and not g_score["allow"] and any("分数不足" in x for x in g_score["reasons"])),
            ("安全回访绕预算/冷却/忽略，但安静场域仍拦截",
             g_safety["allow"] and g_safety["action"] == "safety_override"
             and not g_safety_quiet["allow"] and g_safety_quiet["action"] == "safety_blocked"),
            ("90 秒冷却按秒比较（30 分钟不再误判冷却中）", g_cool_30min["allow"]),
            ("姿态卡可落点", g_posture == "继续聊"),
            ("审计表逐条留痕且 feature/score 可回放", n_rows == 2 and res["allow"] and
             bool(json.loads(row["features_json"]).get("trigger")) and float(row["score"]) > 0),
        ]
        return all(c[1] for c in checks), [c[0] + ("" if c[1] else " [FAIL]") for c in checks], {
            "gate_allow": g_allow, "gate_score": g_score, "safety": g_safety,
            "audit_rows": n_rows, "shadow_allow": sh["allow"]}


CASES = [("W1", _case_w1), ("W2-4", _case_w2_w3_w4), ("W5-7", _case_w5_w6_w7), ("W8", _case_w8)]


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
        "suite": "world_model_v1", "run_id": run_id, "created_at": _now_ms(),
        "total": len(CASES), "passed": passed, "verdict": "pass" if passed == len(CASES) else "fail",
        "results": results,
        "files": {
            "app/memory/evolve.py": _sha_file(ROOT / "app/memory/evolve.py"),
            "app/memory/schema_v3.py": _sha_file(ROOT / "app/memory/schema_v3.py"),
            "app/memory/policy.py": _sha_file(ROOT / "app/memory/policy.py"),
            "app/memory/deletion.py": _sha_file(ROOT / "app/memory/deletion.py"),
            "app/tasks/decision_gate.py": _sha_file(ROOT / "app/tasks/decision_gate.py"),
            "app/tasks/proactive.py": _sha_file(ROOT / "app/tasks/proactive.py"),
            "app/main.py": _sha_file(ROOT / "app/main.py"),
            "scripts/test_world_model_v1.py": _sha_file(Path(__file__)),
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
            print("   detail:", json.dumps(r["detail"], ensure_ascii=False)[:800])
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())