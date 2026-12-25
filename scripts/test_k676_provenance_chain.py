# -*- coding: utf-8 -*-
"""K676 记忆出处全链路：M1 claims 进 injected + episode/schema/intent 出处 + 真实 /api/message 保存。

跑法：项目 venv python scripts/test_k676_provenance_chain.py
模型用确定性假回复，不联网、不打印/不写 Key；只写 dev 数据目录的唯一 session。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="k676_test_")
os.environ["DESKPET_DEV"] = "1"

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    from app import db
    from app.memory import store, m1_claims, policy, provenance as prov
    from app.memory import schema_v3

    conn = db.get_conn()
    schema_v3.ensure_schema(conn)
    now = 1798155000000

    # ---------- A. 单元级：claim 进 injected、出处补原话 ----------
    sid = "k676_a_" + uuid.uuid4().hex[:8]
    store.create_session(sid)
    um = store.save_message(sid, "user", "我手机号 13812345678，平时爱喝冰美式")["message_id"]
    cid = m1_claims.add_claim(
        conn, content="平时爱喝冰美式", source_type="user_stated",
        permission="use_explicit", confidence=0.9, evidence_msg_id=um,
    )
    qm = store.save_message(sid, "user", "我平时爱喝什么来着？")["message_id"]
    inj = policy.build_injection(conn, session_id=sid, query="我平时爱喝什么来着？",
                                 message_id=qm, now=now)
    claims_in = [x for x in inj.get("injected") or [] if x.get("id") == cid]
    check("A1 M1 claim 真的进了 injected 明细（不只是塞进 prompt 块）",
          len(claims_in) == 1 and claims_in[0].get("type") == "claim"
          and claims_in[0].get("text") == "平时爱喝冰美式",
          json.dumps(inj.get("injected"), ensure_ascii=False)[:600])
    check("A2 prompt 块里同时有这条 claim（没改注入文本）",
          "平时爱喝冰美式" in str(inj.get("block") or ""))
    aud = policy.get_audit(conn, inj.get("turn_id")) or {}
    mids = list(aud.get("memory_ids") or [])
    check("A3 审计 memory_ids 不重复记同一条 claim，channels 记 claims",
          mids.count(cid) == 1 and int((aud.get("channels") or {}).get("claims") or 0) >= 1,
          json.dumps({"ids": mids, "channels": aud.get("channels")}, ensure_ascii=False))
    enr = prov.enrich(conn, sid, inj.get("injected"), audit_id=str(inj.get("audit_id") or ""))
    hit = next((x for x in enr if x.get("id") == cid), {})
    check("A4 claim 出处带脱敏原话（手机号不露明文）",
          "爱喝冰美式" in str(hit.get("source_text") or "")
          and "[REDACTED:phone]" in str(hit.get("source_text") or "")
          and "13812345678" not in json.dumps(enr, ensure_ascii=False),
          json.dumps(hit, ensure_ascii=False))

    # episode：source_ids 指向用户原话消息
    ep_id = "ep_k676_" + uuid.uuid4().hex[:8]
    with db._lock:
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, "
            "tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ep_id, sid, "user", now - 3600000, "用户说平时爱喝冰美式", um, 0.8,
             "日常生活", 0.8, "active", now - 3600000),
        )
        conn.commit()
    e_ep = prov.enrich(conn, sid, [{"id": ep_id, "type": "episode", "text": ""}])[0]
    check("A5 episode 出处也能带出原话并保留标签/脱敏",
          e_ep.get("source_label") == "聊过的一件事"
          and "爱喝冰美式" in str(e_ep.get("source_text") or "")
          and "13812345678" not in str(e_ep.get("source_text") or "")
          and e_ep.get("tag") == "日常生活",
          json.dumps(e_ep, ensure_ascii=False))

    # schema：证据指向消息；缺 text 时用 statement 补
    sc_id = "sc_k676_" + uuid.uuid4().hex[:8]
    with db._lock:
        conn.execute(
            "INSERT INTO memory_schemas(id, dedup_key, kind, statement, evidence_ids_json, "
            "confidence, status, source_kind, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sc_id, sc_id, "pattern", "用户通常下午喝咖啡", json.dumps([um]),
             0.82, "active", "model_inferred", now, now),
        )
        conn.commit()
    e_sc = prov.enrich(conn, sid, [{"id": sc_id, "type": "schema", "text": ""}])[0]
    check("A6 schema 标成“长期规律”，补 statement 并带脱敏原话",
          e_sc.get("source_label") == "我总结出的长期规律"
          and e_sc.get("source_kind") == "schema"
          and e_sc.get("text") == "用户通常下午喝咖啡"
          and "[REDACTED:phone]" in str(e_sc.get("source_text") or ""),
          json.dumps(e_sc, ensure_ascii=False))

    # intent：证据指向 episode（跨来源回查）
    it_id = "it_k676_" + uuid.uuid4().hex[:8]
    with db._lock:
        conn.execute(
            "INSERT INTO memory_intents(id, dedup_key, statement, evidence_ids_json, confidence, "
            "status, due_at, expires_at, source_kind, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (it_id, it_id, "用户说这周想早睡", json.dumps([ep_id]), 0.78,
             "active", now + 86400000, now + 3 * 86400000, "model_inferred", now, now),
        )
        conn.commit()
    e_it = prov.enrich(conn, sid, [{"id": it_id, "type": "intent", "text": ""}])[0]
    check("A7 intent 标成“近期打算”，证据可回查 episode 原话并带日期",
          e_it.get("source_label") == "我记下的近期打算"
          and e_it.get("source_kind") == "intent"
          and "爱喝冰美式" in str(e_it.get("source_text") or "")
          and bool(e_it.get("due_text")),
          json.dumps(e_it, ensure_ascii=False))

    # 同内容重复 claim：只注入最近一条，不占满预算、不在出处里刷屏
    sid_dup = "k676_dup_" + uuid.uuid4().hex[:8]
    store.create_session(sid_dup)
    dup1 = m1_claims.add_claim(conn, content="用户平时爱喝冰美式", source_type="user_stated",
                               permission="use_explicit", confidence=0.8, now_ms=now - 2000)
    dup2 = m1_claims.add_claim(conn, content="用户平时爱喝冰美式", source_type="user_stated",
                               permission="use_explicit", confidence=0.9, now_ms=now - 1000)
    _cb_dup = m1_claims.filter_claims_for_prompt(conn, sid_dup, "用户平时爱喝什么？", now_ms=now)
    _ids_dup = list(_cb_dup.get("injected_ids") or [])
    check("A8 同内容重复 claim 只注入最近一条，不重复占预算",
          _ids_dup.count(dup2) == 1 and dup1 not in _ids_dup
          and str(_cb_dup.get("block") or "").count("用户平时爱喝冰美式") == 1,
          json.dumps({"agents": _ids_dup, "block": _cb_dup.get("block")}, ensure_ascii=False)[:500])

    # ---------- B. 真实 /api/message 链路：保存并回传 memory_why ----------
    try:
        from fastapi.testclient import TestClient
        from app.main import app
        from app.llm import client as llm_client
        from app.safety import rules as llm_rules
        from app.assistant import lead as assistant_lead
    except Exception as e:  # noqa: BLE001
        check("B0 TestClient 可导入", False, f"{type(e).__name__}: {e}")
        return finish()

    orig_chat, orig_crisis, orig_lead = llm_client.chat, llm_rules.check_crisis, assistant_lead.generate_reply
    fake_reply = "嗯，记得你平时爱喝冰美式，下午别空腹喝。"
    try:
        llm_client.chat = lambda messages, **kw: fake_reply
        llm_rules.check_crisis = lambda content, session_id="": "none"
        assistant_lead.generate_reply = lambda *a, **k: None
        client = TestClient(app)
        sid2 = "k676_b_" + uuid.uuid4().hex[:8]
        store.create_session(sid2)
        um2 = store.save_message(sid2, "user", "我手机号 13812345678，平时爱喝冰美式")["message_id"]
        cid2 = m1_claims.add_claim(
            conn, content="平时爱喝冰美式", source_type="user_stated",
            permission="use_explicit", confidence=0.9, evidence_msg_id=um2,
        )
        r = client.post("/api/message", json={
            "session_id": sid2, "content": "我平时爱喝什么来着？",
            "client_msg_id": "k676_" + uuid.uuid4().hex[:8],
        })
        data = r.json() if r.status_code == 200 else {}
        rep = data.get("reply") or {}
        why = rep.get("memory_why") or {}
        items = why.get("items") or []
        hit2 = next((x for x in items if x.get("id") == cid2), {})
        check("B1 POST /api/message 200，假模型回复正常并带气泡计划",
              r.status_code == 200 and rep.get("content") == fake_reply
              and len(rep.get("bubbles") or []) >= 1,
              f"status={r.status_code} body={r.text[:200]}")
        check("B2 回包 memory_why 含 claim 且带脱敏原话",
              bool(hit2) and hit2.get("source_label") == "你告诉我的"
              and "爱喝冰美式" in str(hit2.get("source_text") or "")
              and "[REDACTED:phone]" in str(hit2.get("source_text") or "")
              and "13812345678" not in json.dumps(data, ensure_ascii=False),
              json.dumps({"why_items": items, "status": r.status_code}, ensure_ascii=False)[:900])
        asst_id = rep.get("message_id") or ""
        hm = client.get(f"/api/session/{sid2}/messages").json()
        rows = hm.get("messages") or hm.get("items") or []
        arow = next((x for x in rows if x.get("role") == "assistant"), {})
        check("B3 历史接口该条助手消息 has_memory_why=True 且气泡为后端给的",
              bool(asst_id) and arow.get("has_memory_why") is True
              and "".join(arow.get("bubbles") or []) == fake_reply,
              json.dumps(arow, ensure_ascii=False)[:400])
        pv = client.get("/api/memory/provenance", params={"message_id": asst_id}).json()
        pitems = pv.get("items") or (pv.get("provenance") or {}).get("items") or []
        phit = next((x for x in pitems if x.get("id") == cid2), {})
        check("B4 GET /api/memory/provenance 按 message_id 取回带原话的 claim 出处",
              pv.get("ok") is True and bool(phit)
              and "爱喝冰美式" in str(phit.get("source_text") or ""),
              json.dumps(pv, ensure_ascii=False)[:700])
    except Exception as e:  # noqa: BLE001
        import traceback
        check("B1–B4 真实 /api/message 链路", False, traceback.format_exc()[-800:])
    finally:
        llm_client.chat, llm_rules.check_crisis, assistant_lead.generate_reply = orig_chat, orig_crisis, orig_lead

    return finish()


def finish() -> int:
    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    out = {"passed": passed, "total": total, "items": RESULTS}
    out_path = ROOT / "eval" / "autonomy" / "k676_provenance_chain.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK676 provenance chain: {passed}/{total} PASS")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())