# -*- coding: utf-8 -*-
"""K675 打磨验收：生活事件自己的状态兜底 + 记忆出处原话可核（离线、确定性）。

跑法：项目 venv python scripts/test_k675_polish.py
不碰真实 %APPDATA%\\DeskPet：启动时把 APPDATA 指到临时目录。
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
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="k675_test_")
os.environ["DESKPET_DEV"] = "1"

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    from app import db
    from app.core import life_events as le
    from app.memory import store, provenance as prov, m1_claims

    conn = db.get_conn()
    sid = "k675_s1_" + uuid.uuid4().hex[:8]
    store.create_session(sid)
    now = 1798150000000

    # ---------- 1) 生活事件：自己的今日状态兜底 ----------
    a = le._state_candidate(conn, now)
    b = le._state_candidate(conn, now)
    check("S1 既有状态能生成 1 条自己的今日状态（稳定不随机）",
          len(a) == 1 and a[0]["text"] == b[0]["text"] and a[0]["kind"] == "own_state",
          json.dumps(a, ensure_ascii=False))
    check("S2 状态条带来源/证据/可验证，且不编具体经历",
          a and a[0]["source"] == "world_state" and isinstance(a[0]["evidence"], dict)
          and a[0]["verifiable"] is True and "energy" in a[0]["evidence"]
          and "今天" in a[0]["text"] and "去了" not in a[0]["text"] and "做了" not in a[0]["text"],
          json.dumps(a, ensure_ascii=False))

    # 把前几张表全部打空，仍然能从自己的状态里拿出 1 条
    names = ("_goal_candidates", "_souvenir_candidate", "_trip_candidate",
             "_ritual_candidates", "_calendar_candidate")
    saved = {n: getattr(le, n) for n in names}
    try:
        for n in names:
            setattr(le, n, (lambda *a, **k: []) if n in ("_souvenir_candidate", "_calendar_candidate")
                    else (lambda *a, **k: []))
        only = le.supply(conn, now_ms=now, session_id=sid, limit=2)
    finally:
        for n, fn in saved.items():
            setattr(le, n, fn)
    items = only.get("items") or []
    check("S3 其它来源全空时仍给 1 条自己的状态（不空手）",
          only.get("count") == 1 and len(items) == 1 and items[0].get("kind") == "own_state",
          json.dumps(only, ensure_ascii=False)[:500])

    # 正常路径仍遵守每天 1~2 条
    sup = le.supply(conn, now_ms=now, session_id=sid)
    check("S4 正常路径仍只给 1~2 条且每条有来源/证据",
          1 <= len(sup.get("items") or []) <= 2 and all(
              x.get("source") and isinstance(x.get("evidence"), dict)
              and x.get("verifiable") is True for x in sup.get("items") or []),
          json.dumps(sup, ensure_ascii=False)[:500])

    # ---------- 2) 记忆出处：原话可核 + 缺 text 从 claim 补 ----------
    um = store.save_message(sid, "user", "我手机号 13812345678，平时爱喝冰美式")["message_id"]
    cid = m1_claims.add_claim(conn, content="平时爱喝冰美式", source_type="user_stated",
                              permission="use_explicit", confidence=0.9,
                              evidence_msg_id=um)
    enr = prov.enrich(conn, sid, [{"id": cid, "type": "claim"}], audit_id="aud_k675",
                      default_ts=now)
    it = enr[0] if enr else {}
    check("M1 claim 条目缺 text 时能从内容补全并保留来源标签",
          it.get("text") == "平时爱喝冰美式" and it.get("source_label") == "你告诉我的"
          and it.get("source_kind") == "user_stated", json.dumps(it, ensure_ascii=False))
    st = str(it.get("source_text") or "")
    check("M2 出处带用户当时原话，手机号先脱敏再展示",
          "爱喝冰美式" in st and "[REDACTED:phone]" in st and "13812345678" not in st,
          st)
    check("M3 出处仍保留改删入口提示", "改或删" in str(it.get("editable_hint") or ""))

    # 画像原话同样脱敏带出
    pid = "k675_prof_" + uuid.uuid4().hex[:6]
    with db._lock:
        conn.execute(
            "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, "
            "source_text, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pid, "D1", "兴趣", "冰美式", 2, 0.9, "每天两杯冰美式，电话 13912345678", "active", now, now),
        )
        conn.commit()
    enr2 = prov.enrich(conn, sid, [{"id": pid, "type": "profile", "text": "冰美式"}], default_ts=now)
    p2 = enr2[0] if enr2 else {}
    check("M4 profile 出处带脱敏原话",
          "冰美式" in str(p2.get("source_text") or "")
          and "[REDACTED:phone]" in str(p2.get("source_text") or "")
          and "13912345678" not in str(p2.get("source_text") or ""),
          json.dumps(p2, ensure_ascii=False))

    # 没有内容的条目不要凭空造一条
    enr3 = prov.enrich(conn, sid, [{"id": "no_such_claim_xyz", "type": "claim", "text": ""}],
                       default_ts=now)
    check("M5 查不到且原 text 为空时跳过，不糊弄", enr3 == [], json.dumps(enr3, ensure_ascii=False))

    # ---------- 3) 前端展示接线 ----------
    appjs = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    memhtml = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
    appcss = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
    check("U1 聊天“为什么提这个”显示原话",
          "why-origin" in appjs and "it.source_text" in appjs and "你当时说" in appjs)
    check("U2 记忆页最近出处显示原话",
          "prov-origin" in memhtml and "it.source_text" in memhtml)
    check("U3 样式已加原话行",
          ".why-origin" in appcss and ".prov-origin" in memhtml)
    check("U4 静态文案不出现电话明文样例",
          "13812345678" not in appjs and "13812345678" not in memhtml)

    ctx = (ROOT / "app" / "core" / "context.py").read_text(encoding="utf-8")
    check("C1 日常对话上下文也接自己的今日状态，并禁止“没有平时/就等着你”说法",
          "ctx.life_events" in ctx and "prompt_block" in ctx and "没有平时" in ctx and "就等着跟你聊天" in ctx)

    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    out = {"passed": passed, "total": total, "items": RESULTS,
           "state_candidate": a[0] if a else None, "life_supply": sup,
           "provenance_sample": it}
    out_path = ROOT / "eval" / "autonomy" / "k675_polish.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK675 polish: {passed}/{total} PASS")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())