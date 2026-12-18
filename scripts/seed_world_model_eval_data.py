# -*- coding: utf-8 -*-
"""给真实库补一批“可识别”的测试聊天数据，并验收情绪/关系/世界模型闭环。

策略：混合，不做单一集中对话——
1) 5 个历史时段/场景会话（工作日上午、午休、晚间、深夜、傍晚冲突），按 12-15~12-17 回填；
   - 真实 Ark 模型生成回复 + affect JSON；
   - `affect.apply_reply(..., now=回填时刻)` 写 affect_events / affect_state / relationship_ledger / emotion_transitions；
2) 1 条今天(12-18)的连续主线会话，走完整 `reply.generate_reply` 实时链路 8 轮。

归属：session_id 以 `eval-wm-20261218-` 开头，user/assistant 消息 client_id 标 `eval-wm-20261218`，便于后续过滤。
写前自动备份真实库；不打印 API key。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
APPDATA = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet")
REAL_DB = APPDATA / "data" / "deskpet.db"
BACKUP_DIR = Path(r"F:\DeskPetPacks\backups")
OUT_DIR = ROOT / "eval" / "world_model_explore" / "seed_20261218"
TAG = "eval-wm-20261218"
PREFIX = TAG + "-"

SCENARIOS = [
    {
        "sid": f"{PREFIX}work-morning", "label": "工作日上午·压力/委屈",
        "start": "2026-12-15 09:08:00", "step_sec": 95,
        "turns": [
            "今天一早就被叫去开会，头都大了",
            "老板又当着全组的面说我进度慢，真的有点难受",
            "别跟我说报表了，我今天不想听工作的事",
            "我先去洗把脸，等下再说吧",
        ],
    },
    {
        "sid": f"{PREFIX}noon-chat", "label": "午休·轻松/普通好消息",
        "start": "2026-12-15 12:38:00", "step_sec": 80,
        "turns": [
            "中午食堂居然有糖醋排骨，今天运气不错",
            "吃完想晒会儿太阳，晒得人懒懒的",
            "你下午也陪我摸会儿鱼呗",
        ],
    },
    {
        "sid": f"{PREFIX}evening-warm", "label": "晚间·放松/信任",
        "start": "2026-12-16 20:12:00", "step_sec": 110,
        "turns": [
            "今天忙到很晚，刚回到家",
            "不过想到明天能休息一天，还是有点开心",
            "谢谢你一直陪着我，真的很信任你",
            "今晚想早点睡，明天见",
        ],
    },
    {
        "sid": f"{PREFIX}late-night", "label": "深夜·疲惫/焦虑",
        "start": "2026-12-16 23:45:00", "step_sec": 75,
        "turns": [
            "明明很困，但躺在床上就是睡不着",
            "脑子里一直在想明天的事，有点焦虑",
            "你陪我聊两句吧，别讲大道理",
        ],
    },
    {
        "sid": f"{PREFIX}evening-conflict", "label": "傍晚·烦躁/边界",
        "start": "2026-12-17 18:35:00", "step_sec": 90,
        "turns": [
            "烦死了，今天什么都不顺",
            "你先别老催我，我就想安静一会儿",
            "别说了，让我自己待会儿",
        ],
    },
]
LIVE = {
    "sid": f"{PREFIX}live-main", "label": "今天连续主线·混合情绪/关系/边界",
    "turns": [
        "我昨天休息得还行，今天精神多了",
        "跟你说个好消息，我把拖了很久的报告交了",
        "不过刚才发现有个小错误，又有点紧张",
        "算了不焦虑了，我都检查两遍了",
        "对了，我是不是该给自己奖励点什么",
        "其实今天最开心的是，中午抢到了想吃的面",
        "谢谢你一直记得我这些小事，真的很信任你",
        "好，那你陪我列个周末清单吧",
    ],
}


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _ms(dt_s: str) -> int:
    return int(datetime.strptime(dt_s, "%Y-%m-%d %H:%M:%S").timestamp() * 1000)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-live", action="store_true", help="只回填历史时段会话，不跑今天实时主线")
    args = ap.parse_args()

    import yaml
    from app import db, config as config_mod, settings_store
    from app.llm import client, reply as reply_mod
    from app.memory import store
    from app.persona import affect
    from app.core import user_state
    from app.tasks import decision_gate

    cfg = config_mod.config
    raw = yaml.safe_load((APPDATA / "config.yaml").read_text(encoding="utf-8")) or {}
    llm_cfg = raw.get("llm") or {}
    cfg.llm_active = str(llm_cfg.get("active") or "")
    cfg.llm_model = str(llm_cfg.get("model") or "")
    cfg.llm_base_url = str(llm_cfg.get("base_url") or "")
    cfg.llm_api_key = str(llm_cfg.get("api_key") or "")
    cfg.llm_providers = {k: dict(v or {}) for k, v in (llm_cfg.get("providers") or {}).items()}
    cfg.data_dir = REAL_DB.parent
    cfg.db_path = REAL_DB
    db._inited = False

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    run_id = "seed_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = OUT_DIR / f"{run_id}.json"
    report: dict = {"run_id": run_id, "tag": TAG, "created_at": int(time.time() * 1000),
                    "model": cfg.llm_active, "sessions": {}, "checks": []}
    backup_path = BACKUP_DIR / f"deskpet_before_eval_seed_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)

    # 先备份（sqlite backup API，连同 WAL 一致快照）
    src = sqlite3.connect(str(REAL_DB), timeout=15)
    dst = sqlite3.connect(str(backup_path))
    src.backup(dst)
    dst.close()
    src.close()
    report["backup"] = str(backup_path)

    if not client.has_llm() or not client.probe(force=True):
        report["error"] = "真实模型不可用/探活失败，未写任何测试数据"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(report["error"], report_path)
        return 2

    conn = db.get_conn()
    conn.row_factory = sqlite3.Row

    def _del_old():
        # 只清理本脚本既有测试数据；不碰真实用户数据/真实情绪状态
        eval_ids = [r[0] for r in conn.execute(
            "SELECT id FROM affect_events WHERE session_id LIKE ?", (PREFIX + "%",)).fetchall()]
        outside = conn.execute(
            "SELECT COUNT(*) FROM affect_events WHERE COALESCE(session_id,'') NOT LIKE ?",
            (PREFIX + "%",)).fetchone()[0]
        with conn:
            if eval_ids:
                ph = ",".join("?" for _ in eval_ids)
                conn.execute(f"DELETE FROM relationship_ledger WHERE evidence_event_id IN ({ph})", eval_ids)
            if int(outside) == 0:
                # 真实库当前没有别的情绪事件，说明全局状态只可能来自测试；有真实事件时绝不动
                conn.execute("DELETE FROM affect_state WHERE id=?", (affect.DEFAULT_KEY,))
            tabs = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tabs:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
                if "session_id" in cols:
                    conn.execute(f"DELETE FROM {t} WHERE session_id LIKE ?", (PREFIX + "%",))
            conn.execute("DELETE FROM sessions WHERE id LIKE ?", (PREFIX + "%",))
    _del_old()

    def _save_at(sid: str, role: str, content: str, ts_ms: int, *, client_msg_id: str | None = None,
                 bracket: str = "") -> dict:
        r = store.save_message(sid, role, content, client_msg_id=client_msg_id or None,
                               client_id=TAG, source="web", bracket=bracket)
        with conn:
            conn.execute("UPDATE messages SET time=? WHERE id=?", (int(ts_ms), r["message_id"]))
        return r

    def _snapshot(sid: str, now_ms: int) -> dict:
        snap = user_state.build_snapshot(conn, sid, now_ms=now_ms)
        return {
            "time": snap.get("time", {}).get("value"), "scene": snap.get("scene", {}).get("value"),
            "tone": snap.get("recent_3_tone", {}).get("value"),
            "tone_conf": snap.get("recent_3_tone", {}).get("confidence"),
            "warmth": snap.get("relationship_warmth", {}).get("value"),
            "warmth_conf": snap.get("relationship_warmth", {}).get("confidence"),
            "boundaries": snap.get("boundaries", {}).get("value"),
        }

    def _ledger() -> dict:
        row = conn.execute("SELECT * FROM relationship_ledger WHERE person='user' AND topic='general'").fetchone()
        return dict(row) if row else {}

    total_turns = 0
    total_llm_affect = 0
    total_fallback = 0

    try:
        # 历史时段回填（按时间顺序，FSM 才能像真实时间流逝一样衰减/转移）
        hist_sys = (
            "你是桌面宠物“小桌”，用简短、自然、口语的中文回应用户，1~2 句，不要长篇，不要提自己是 AI。"
            + affect.annotation_instruction()
        )
        for sc in SCENARIOS:
            sid = sc["sid"]
            store.create_session(sid)
            t0 = _ms(sc["start"])
            messages = [{"role": "system", "content": hist_sys}]
            turns_log = []
            prev_assistant = ""
            for i, text in enumerate(sc["turns"], 1):
                ts = t0 + (i - 1) * sc["step_sec"] * 1000
                u = _save_at(sid, "user", text, ts, client_msg_id=f"{TAG}-{sid}-u{i}")
                messages.append({"role": "user", "content": text})
                raw_reply = client.chat(messages, max_tokens=420)
                reply_ts = ts + 1800 + i * 350
                ar = affect.apply_reply(affect.DEFAULT_KEY, text, raw_reply, session_id=sid,
                                        message_id=u["message_id"], prev_assistant=prev_assistant, now=reply_ts)
                clean_reply = str(ar.get("reply") or "").strip()
                _save_at(sid, "assistant", clean_reply, reply_ts)
                messages.append({"role": "assistant", "content": clean_reply})
                applied = bool(ar.get("applied"))
                if applied:
                    total_llm_affect += 1
                elif ar.get("reason") in ("no_affect", "invalid_affect"):
                    # 模型没按格式输出时用本地兜底，保证链路有记录但不冒充 llm
                    lab, inten = reply_mod.emotion_mod.detect_emotion(text)
                    lr = affect.apply_local_text(affect.DEFAULT_KEY, text, lab, inten,
                                                 session_id=sid, message_id=u["message_id"], now=reply_ts)
                    applied = bool(lr.get("applied"))
                    total_fallback += 1
                total_turns += 1
                turns_log.append({"i": i, "ts": ts, "user": text, "reply": clean_reply,
                                  "affect": (ar.get("affect") or {}).get("emotion") if ar.get("applied") else (lr.get("affect") or {}).get("emotion") if applied else None,
                                  "applied": applied, "reason": ar.get("reason")})
                prev_assistant = clean_reply
            end_ts = t0 + len(sc["turns"]) * sc["step_sec"] * 1000 + 5000
            with conn:
                conn.execute("UPDATE sessions SET created_at=?, last_active_at=? WHERE id=?",
                             (t0, end_ts, sid))
            last_user_ts = t0 + (len(sc["turns"]) - 1) * sc["step_sec"] * 1000
            snap = _snapshot(sid, last_user_ts + 60000)
            feats = decision_gate.features_from_db(conn, sid, "thought", "test-gate", last_user_ts + 61000)
            gate_eval = decision_gate.evaluate(feats)
            report["sessions"][sid] = {
                "label": sc["label"], "kind": "historical", "start": sc["start"],
                "turns": len(turns_log), "log": turns_log, "snapshot": snap,
                "gate": {"allow": gate_eval.get("allow"), "reason": gate_eval.get("reason"),
                         "score": gate_eval.get("score"), "reasons": gate_eval.get("reasons"),
                         "dont_mention": feats.get("dont_mention"), "user_stopped": feats.get("user_stopped")},
                "ledger_after": _ledger(),
            }
            print(f"[历史] {sc['label']} {sid} turns={len(turns_log)} tone={snap['tone']} warmth={snap['warmth']} gate={gate_eval.get('reason')}")

        # 今天连续主线：走完整 reply.generate_reply（含 context/memory/safety/performance）
        if not args.no_live:
            live = LIVE
            sid = live["sid"]
            store.create_session(sid)
            turns_log = []
            for i, text in enumerate(live["turns"], 1):
                u = store.save_message(sid, "user", text, client_msg_id=f"{TAG}-{sid}-u{i}", client_id=TAG, source="web")
                res = reply_mod.generate_reply(sid, text)
                rep = str(res.get("reply") or "")
                asst = None
                if rep:
                    # 真实产品路径由 api/message.py 负责保存 assistant 回复，这里保持同样落库
                    asst = store.save_message(sid, "assistant", rep, client_id=TAG, source="web",
                                              bracket=res.get("bracket") or "")
                total_turns += 1
                turns_log.append({"i": i, "user": text, "reply": rep[:200],
                                  "llm_failed": bool(res.get("llm_failed")), "emotion": res.get("emotion"),
                                  "bracket": res.get("bracket"), "assistant_message_id": (asst or {}).get("message_id")})
                print(f"[实时] {i}/{len(live['turns'])} {text[:18]} -> {str(res.get('reply') or '')[:36]}")
            now_ms = int(time.time() * 1000)
            snap = _snapshot(sid, now_ms)
            feats = decision_gate.features_from_db(conn, sid, "thought", "test-gate-live", now_ms)
            gate_eval = decision_gate.evaluate(feats)
            ev = [dict(r) for r in conn.execute(
                "SELECT emotion, source, source_kind, intensity, confidence, substr(cause_span,1,20) cause "
                "FROM affect_events WHERE session_id=? ORDER BY created_at, rowid", (sid,)).fetchall()]
            report["sessions"][sid] = {
                "label": live["label"], "kind": "live", "turns": len(turns_log), "log": turns_log,
                "snapshot": snap, "affect_events": ev,
                "gate": {"allow": gate_eval.get("allow"), "reason": gate_eval.get("reason"),
                         "score": gate_eval.get("score"), "reasons": gate_eval.get("reasons")},
                "ledger_after": _ledger(),
            }
            print(f"[实时] 完成 {sid} turns={len(turns_log)} tone={snap['tone']} warmth={snap['warmth']} ledger={_ledger().get('warmth')}")

        # 全局汇总与硬检查
        ev_all = [dict(r) for r in conn.execute(
            "SELECT session_id, emotion, source, source_kind, confidence FROM affect_events WHERE session_id LIKE ?",
            (PREFIX + "%",)).fetchall()]
        led = _ledger()
        state = affect.get_state(affect.DEFAULT_KEY)
        report["summary"] = {
            "total_turns": total_turns,
            "messages": conn.execute("SELECT COUNT(*) FROM messages WHERE session_id LIKE ?", (PREFIX + "%",)).fetchone()[0],
            "affect_events": len(ev_all),
            "affect_by_source": {s: sum(1 for x in ev_all if x["source"] == s) for s in sorted({x["source"] for x in ev_all})},
            "affect_by_source_kind": {k: sum(1 for x in ev_all if x["source_kind"] == k)
                                      for k in sorted({x["source_kind"] or "" for x in ev_all})},
            "llm_affect": sum(1 for x in ev_all if x["source_kind"] == "model_inferred"),
            "local_fallback": total_fallback,
            "relationship_ledger": led, "affect_state": {"fsm_state": state.get("fsm_state"),
                                                         "fsm_intensity": state.get("fsm_intensity")},
            "transitions": conn.execute("SELECT COUNT(*) FROM emotion_transitions WHERE session_id LIKE ?",
                                        (PREFIX + "%",)).fetchone()[0],
        }
        conflict_sid = f"{PREFIX}evening-conflict"
        conf = report["sessions"].get(conflict_sid, {})
        warm_sid = f"{PREFIX}evening-warm"
        warm = report["sessions"].get(warm_sid, {})
        live_rep = report["sessions"].get(LIVE["sid"], {})
        checks = [
            ("历史+实时消息已写入且归属 tag 明确",
             report["summary"]["messages"] == total_turns * 2),
            ("affect_events 覆盖大部分轮次（允许中性句无情绪信号）",
             report["summary"]["affect_events"] >= total_turns - 3),
            ("真模型走通（非全部本地兜底）",
             report["summary"]["llm_affect"] >= max(1, total_turns - 3)),
            ("关系台账有累计且 warmth/trust 有变化",
             bool(led) and float(led.get("warmth", 0)) > 0.45),
            ("晚间信任会话六维读到人气/关系，不是 null",
             warm.get("snapshot", {}).get("tone") is not None and warm.get("snapshot", {}).get("warmth") is not None),
            ("冲突/叫停会话 user_stopped=True 且闸门拦住",
             bool(conf.get("gate", {}).get("user_stopped")) and conf.get("gate", {}).get("allow") is False),
            ("深夜会话时间维为 late_night 且场域 quiet/sleep 生效",
             (report["sessions"].get(f"{PREFIX}late-night", {}).get("snapshot", {}).get("time") in ("late_night", "night"))
             and report["sessions"].get(f"{PREFIX}late-night", {}).get("gate", {}).get("allow") is False),
            ("实时主线六维 tone 与 warmth 均非空，情绪状态机有值",
             live_rep.get("snapshot", {}).get("tone") is not None
             and live_rep.get("snapshot", {}).get("warmth") is not None
             and report["summary"]["affect_state"].get("fsm_state") is not None),
        ]
        report["checks"] = [n + ("" if ok else " [FAIL]") for n, ok in checks]
        report["pass"] = all(ok for _, ok in checks)
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
        report["pass"] = False
    finally:
        try:
            conn.commit()
        except Exception:
            pass
    report["code_hashes"] = {
        "app/persona/affect.py": _sha_file(ROOT / "app/persona/affect.py"),
        "app/core/user_state.py": _sha_file(ROOT / "app/core/user_state.py"),
        "scripts/seed_world_model_eval_data.py": _sha_file(Path(__file__)),
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"pass": report.get("pass"), "report": str(report_path),
                      "sha256": _sha_file(report_path), "checks": report.get("checks")},
                     ensure_ascii=False, indent=2))
    return 0 if report.get("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())