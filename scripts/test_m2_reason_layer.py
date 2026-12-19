"""K298：结构化由头层（先有具体由头再开口）隔离库测试。

APPDATA 指向临时目录；不碰真实库/开发库。输出 JSON 证据到 eval/m2_proactive/eval/test_m2_reason_layer_<tag>.json。
用法：python scripts/test_m2_reason_layer.py [--tag x]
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
_TMP_APPDATA = tempfile.mkdtemp(prefix="dp-m2-reason-test-")
os.environ["APPDATA"] = _TMP_APPDATA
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
    _cfg.data_dir = Path(_TMP_APPDATA) / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import db, settings_store
    from app.memory import store
    from app.tasks import proactive as P
    from app.tasks import proactive_reason as PR
    from app.tasks import decision_gate as DG

    conn = db.get_conn()
    now_ms = int(time.time() * 1000)
    now = _dt.datetime.now()

    def add_ep(sid, what, when_ms, *, unfinished=0, salience=0.8, tag=""):
        conn.execute(
            "INSERT INTO episodes(id,session_id,who,when_time,what,unfinished,salience,confidence,tag,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"ep-{sid}-{abs(hash(what)) % 100000}", sid, "user", when_ms, what, unfinished,
             salience, 0.9, tag, when_ms))
        conn.commit()

    # 1) 初始化隔离库 + 默认开关
    store.create_session("mA")
    store.create_session("mB")
    # 近 20 分钟有人在场（_fire 前置条件）；不写真实库
    conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                 ("mA-u0", "mA", "user", "最近在忙装修", now_ms - 5000, "normal", 1))
    conn.commit()
    ck("reason_layer_default_on", P._reason_layer_on() is True)

    # 2) 裸问候不算具体由头
    ck("specific_rejects_bare", not PR.is_specific("在吗") and not PR.is_specific("？") and not PR.is_specific("吃了吗？"))
    ck("specific_accepts_fact", PR.is_specific("下周三要去看牙医"))
    ck("event_statement_rejects_question_or_fragment",
       not PR.is_event_statement("我说过我妈身体怎么样吗") and not PR.is_event_statement("我昨天买的那个东西多少钱来着")
       and not PR.is_event_statement("因为我老婆今天在家呀。") and PR.is_event_statement("下周三要去看牙医"))

    # 3) 无任何事件 → best_for 返回 None；_fire 记审计且不发送
    ck("best_for_none_when_empty", PR.best_for(conn, "mA", "new_topic", now_ms) is None)
    from app.llm import client as llm_client
    orig_probe, orig_push, orig_topic = llm_client.probe, P._push_proactive, P._make_topic_line
    orig_tpl = P.PROACTIVE_TEMPLATES.get("idle")
    try:
        llm_client.probe = lambda: True
        P._push_proactive = lambda *a, **k: None
        called = {"topic": 0}
        def _fake_topic(*a, **k):
            called["topic"] += 1
            return "自由发挥的新话题，天气不错"
        P._make_topic_line = _fake_topic
        P._fire("mA", "new_topic")
        n_msg = conn.execute("SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='proactive'", ("mA",)).fetchone()["c"]
        aud = conn.execute("SELECT allow, features_json FROM proactive_decision_audit WHERE session_id=? ORDER BY created_at DESC LIMIT 1", ("mA",)).fetchone()
        fjson = json.loads(aud["features_json"]) if aud else {}
        ck("fire_no_reason_blocks_and_no_llm", n_msg == 0 and called["topic"] == 0, f"msg={n_msg} called={called['topic']}")
        ck("audit_records_missing_reason",
           aud is not None and int(aud["allow"]) == 0 and fjson.get("has_concrete_reason") is False
           and (fjson.get("reason_candidate") or {}).get("specific") is False, str(fjson.get("reason_candidate")))

        # 4) 写入本会话事件 → 候选卡具体、锚定
        add_ep("mA", "下周三要去看牙医", now_ms - 2 * 3600 * 1000)
        card = PR.best_for(conn, "mA", "new_topic", now_ms)
        ck("episode_candidate_collected",
           bool(card) and card["kind"] == "episode_memory" and card["specific"] is True
           and card["what"] == "下周三要去看牙医" and card["source"] == "episodes" and card["source_id"],
           str(card))
        ck("cross_session_candidate_isolated", PR.best_for(conn, "mB", "new_topic", now_ms) is None)

        # 5) 渲染：idle 陈述句不抛问；new_topic 才带一个问句且含事实
        t_idle = PR.render(card, "idle")
        t_topic = PR.render(card, "new_topic")
        ck("render_anchored_idle", "下周三要去看牙医" in t_idle and "？" not in t_idle and "?" not in t_idle, t_idle)
        ck("render_future_new_topic_no_premature_question",
           "下周三要去看牙医" in t_topic and "我替你记着呢" in t_topic, t_topic)
        past_card = PR.make_card("episode_memory", "昨天看完了那部剧", session_id="mA", source="episodes", source_id="x")
        t_past = PR.render(past_card, "new_topic")
        ck("render_past_new_topic_one_question",
           "昨天看完了那部剧" in t_past and (t_past.count("？") + t_past.count("?")) == 1, t_past)

        # 6) _fire 有由头：走确定性渲染，不调用自由模型
        P._fire("mA", "new_topic")
        row = conn.execute("SELECT content FROM messages WHERE session_id=? AND role='proactive' ORDER BY seq DESC LIMIT 1", ("mA",)).fetchone()
        content = row["content"] if row else ""
        ck("fire_with_reason_uses_anchor_not_llm",
           called["topic"] == 0 and "下周三要去看牙医" in content, content)

        # 7) 近 48h 已提过的事件不重复当由头
        add_ep("mB", "周五要交设计稿", now_ms - 3 * 3600 * 1000)
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("mB-p1", "mB", "proactive", "上次你说「周五要交设计稿」，突然想起来了。", now_ms - 3600 * 1000, "normal", 50))
        conn.commit()
        ck("mentioned_recently_excluded", PR.best_for(conn, "mB", "idle", now_ms) is None)

        # 8) 6~72h 未完成事件 → contextual 由头
        add_ep("mB", "周末想换一个机械键盘", now_ms - 12 * 3600 * 1000, unfinished=1)
        cctx = PR.contextual_card(conn, "mB", now_ms)
        ck("contextual_unfinished_candidate", bool(cctx) and cctx["kind"] == "contextual_followup" and cctx["specific"])

        # 9) 刚问过未回的具体问题 → pending_question（且只认 assistant 角色）
        store.create_session("mC")
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("mC-a1", "mC", "assistant", "你之前说想学做饭，最近试过哪道菜了吗？", now_ms - 30000, "normal", 51))
        conn.commit()
        pq = PR.best_for(conn, "mC", "nudge", now_ms)
        ck("pending_question_candidate",
           bool(pq) and pq["kind"] == "pending_question" and pq["specific"] and "哪道菜" in pq["what"], str(pq))
        qtext = PR.render(pq, "nudge")
        ck("pending_question_render_one_q", qtext.endswith("？") and qtext.count("？") == 1, qtext)
        store.create_session("mD")
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("mD-u1", "mD", "user", "你周末一般干嘛？", now_ms - 30000, "normal", 52))
        conn.commit()
        ck("pending_question_ignores_user_role", PR.pending_question_card("mD", now_ms) is None)

        # 10) decision_gate：候选具体/缺失分别改写 has_concrete_reason 并落 reason_candidate
        f_ok = DG.features_from_db(conn, "mA", "new_topic", "想起你之前说「下周三要去看牙医」，后来怎么样了？", now_ms, candidate=card)
        f_bad = DG.features_from_db(conn, "mA", "new_topic", "", now_ms, candidate=PR.missing_card())
        ck("gate_feature_candidate_true", f_ok.get("has_concrete_reason") is True and (f_ok.get("reason_candidate") or {}).get("kind") == "episode_memory")
        ck("gate_feature_candidate_false", f_bad.get("has_concrete_reason") is False and DG.evaluate(f_bad)["allow"] is False)

        # 11) 跨会话不串事件：mB 的未完成事件不会成为 mA 的 contextual；mB 的到期事件不会被 mA 的 _due_event 读到
        tomorrow = now + _dt.timedelta(days=1)
        add_ep("mB", "明天下午三点去银行办卡", int(tomorrow.replace(hour=15, minute=0, second=0, microsecond=0).timestamp() * 1000),
               tag="event")
        try:
            ev_a = P._due_event("mA", now)
        except Exception as exc:  # noqa: BLE001
            ev_a = f"ERR:{exc}"
        ck("due_event_no_cross_session_leak", ev_a in (None, False), str(ev_a))
        try:
            ctx_a = P._due_contextual("mA", now, ignore_toggle=True)
        except Exception as exc:  # noqa: BLE001
            ctx_a = f"ERR:{exc}"
        ck("due_contextual_no_cross_session_leak", ctx_a in (None, False), str(ctx_a))

        # 12) 影子采样也带候选卡落审计（新会话 mE：13 小时没说话 + 有具体事件）
        store.create_session("mE")
        conn.execute("INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
                     ("mE-u0", "mE", "user", "最近有点忙", now_ms - 13 * 3600 * 1000, "normal", 53))
        conn.commit()
        add_ep("mE", "下个月要搬新家", now_ms - 2 * 3600 * 1000)
        P._shadow_sample("mE", now)
        aud2 = conn.execute("SELECT features_json FROM proactive_decision_audit WHERE session_id=? ORDER BY created_at DESC LIMIT 1", ("mE",)).fetchone()
        fj2 = json.loads(aud2["features_json"]) if aud2 else {}
        ck("shadow_audit_carries_candidate",
           bool(aud2) and (fj2.get("reason_candidate") or {}).get("kind") == "episode_memory"
           and fj2.get("has_concrete_reason") is True, str((fj2.get("reason_candidate") or {})))
    finally:
        llm_client.probe = orig_probe
        P._push_proactive = orig_push
        P._make_topic_line = orig_topic
        if orig_tpl is not None:
            P.PROACTIVE_TEMPLATES["idle"] = orig_tpl
        settings_store.set("proactive.reason_layer", "1")

    ok_n = sum(1 for r in RESULTS if r["ok"])
    payload = {"tag": args.tag, "pass": ok_n, "total": len(RESULTS), "all_pass": ok_n == len(RESULTS), "checks": RESULTS}
    outdir = ROOT / "eval" / "m2_proactive" / "eval"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"test_m2_reason_layer_{args.tag}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"RESULT {ok_n}/{len(RESULTS)}", "PASS" if payload["all_pass"] else "FAIL")
    print("OUT", p, p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest().upper())
    return 0 if payload["all_pass"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(_TMP_APPDATA, ignore_errors=True)