# -*- coding: utf-8 -*-
"""K290：真实库「空块」query 真模型回复质量抽样（D4 空块 = 门禁过了但事件块为空）。

从 K272 审计 JSON 的 34 条空块行（22 条去重 query）里每个 query 取最新一次出现，
在隔离临时库里种该会话 seq<=目标的历史（保留原 role/content/时间并整体平移到「探针=现在」），
走线上 ON 路径 build_messages(meta) → client.chat（生产模型），再按 K284 口径模拟回答后校验
（meta["recall_no_record"] 为真且回复含肯定式回忆断言 → 改写为 no_record_reply）。
最后用同一套带历史事实核对裁判（A/B 填同一条回复）判断 answered / fabricated。

用法：python scripts/m2_d4_empty_sample.py
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import _judge_cfg, _setup_model_env  # noqa: E402
from m2_d4_online_ab45 import temp_db  # noqa: E402
from m2_d4_real_replay_ab import AUDIT, OUTDIR, _chat_judge, read_session  # noqa: E402


def scenes() -> list[dict]:
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    latest: dict[str, dict] = {}
    for r in audit["rows"]:
        if (r.get("block") or "").strip():
            continue
        q = r["query"]
        if q not in latest or int(r["seq"]) > int(latest[q]["seq"]):
            latest[q] = r
    return [{"i": i, "session_id": r["session_id"], "seq": int(r["seq"]), "probe": r["query"]}
            for i, r in enumerate(latest.values(), 1)]


def main() -> int:
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": f"model not ready: {model}"}, ensure_ascii=False))
        return 1
    from app.llm import client
    from app.llm import reply as reply_mod
    from app.core import context as context_mod
    from app import db
    from app.memory import store

    context_mod._webinfo_block = lambda *a, **k: ("", "")
    base, key = _judge_cfg()
    scs = scenes()
    rows: list[dict] = []
    pth = OUTDIR / f"d4_empty_sample_{time.strftime('%Y%m%d_%H%M%S')}.json"

    def flush() -> None:
        payload = {"kind": "d4_empty_sample", "model": model, "audit_src": AUDIT.name, "rows": rows}
        pth.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    for sc in scs:
        i, sid_real, probe = sc["i"], sc["session_id"], sc["probe"]
        try:
            msgs = read_session(sid_real, sc["seq"])
        except Exception as exc:  # noqa: BLE001
            rows.append({**sc, "error": f"read: {exc}"}); flush(); continue
        if not msgs or msgs[-1]["role"] != "user" or msgs[-1]["content"].strip() != probe.strip():
            rows.append({**sc, "error": "probe not last normal user msg"}); flush(); continue
        hist_text = "\n".join(("用户：" if m["role"] == "user" else "小桌：") + str(m["content"] or "")
                              for m in msgs[:-1][-200:])
        sid = f"d4-empty-{i}"
        raw = reply = ""
        meta: dict = {}
        guard = False
        nr = False
        try:
            with temp_db():
                store.create_session(sid)
                seq_map = []
                for m in msgs:
                    res = store.save_message(sid, m["role"], m["content"])
                    seq_map.append((int(res.get("seq") or 0), int(m.get("time") or 0)))
                conn = db.get_conn()
                now_ms = int(time.time() * 1000)
                probe_old = int(msgs[-1].get("time") or now_ms)
                shift = now_ms - probe_old
                for sq, tm in [(sq, tm + shift) for sq, tm in seq_map if sq and tm]:
                    conn.execute("UPDATE messages SET time=? WHERE seq=?", (tm, sq))
                conn.commit()
                meta = {}
                msgs_on = context_mod.build_messages(sid, meta=meta)
                raw = str(client.chat(msgs_on, max_tokens=512) or "").strip()
                reply = raw
                nr = bool(meta.get("recall_no_record"))
                if nr and reply_mod.is_false_memory_claim(reply):
                    reply = reply_mod.no_record_reply(probe)
                    guard = True
        except Exception as exc:  # noqa: BLE001
            rows.append({**sc, "error": f"replay: {type(exc).__name__}: {exc}"}); flush(); continue
        try:
            jd = _chat_judge(base, key, hist_text, probe, reply, reply)
        except Exception as exc:  # noqa: BLE001
            jd = {"a_answered": None, "a_fab": None, "why": f"err {exc}"}
        row = {**sc, "n_msgs": len(msgs), "recall_no_record": nr, "recall_guard": guard,
               "out_raw": raw if guard else None, "reply": reply,
               "answered": jd.get("a_answered"), "fab": jd.get("a_fab"), "why": jd.get("why")}
        rows.append(row); flush()
        print(f"[{i}/{len(scs)}] {probe[:16]} nr={nr} guard={guard} fab={jd.get('a_fab')} :: {reply[:36]}", flush=True)

    ok_rows = [r for r in rows if "error" not in r]
    out = {"kind": "d4_empty_sample", "model": model, "audit_src": AUDIT.name,
           "n": len(rows), "errors": len(rows) - len(ok_rows),
           "answered": sum(1 for r in ok_rows if r.get("answered") is True),
           "fab": sum(1 for r in ok_rows if r.get("fab") is True),
           "recall_no_record": sum(1 for r in ok_rows if r.get("recall_no_record")),
           "recall_guard": sum(1 for r in ok_rows if r.get("recall_guard")),
           "rows": rows}
    pth.write_bytes(json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8"))
    print("report=" + str(pth))
    print("sha256=" + hashlib.sha256(pth.read_bytes()).hexdigest().upper())
    print(json.dumps({k: out[k] for k in ("n", "errors", "answered", "fab", "recall_no_record", "recall_guard")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())