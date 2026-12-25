"""K671 实测：真实模型下「有/无台词工法」A/B 对照（只读设置里的 Key，不打印 Key）。"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from app import settings_store
    from app.llm import client as llm_client
    from app.llm import prompt as prompt_mod
    from app.persona import dialogue_craft as dc

    # 平衡模式（不叠加俏皮/呆萌/有态度），专用空 speaking_rules，干净 A/B
    orig_get = settings_store.get

    def fake_get(key, default=None):
        if key == "persona.style_mode":
            return "balanced"
        if key == "persona.speaking_rules":
            return ""
        if key == "bot_nickname":
            return "小桌"
        return orig_get(key, default)

    settings_store.get = fake_get
    try:
        full_sys = prompt_mod.build_system_prompt()
    finally:
        settings_store.get = orig_get
    block = dc.block()
    bare_sys = full_sys.replace("\n\n" + block, "")

    scenarios = [
        ("被老板骂", "今天又被老板骂了，感觉自己啥也干不好"),
        ("爬山", "周末去爬山了，累但是挺爽"),
        ("敷衍", "嗯，还行吧"),
        ("聊电影", "你觉得《流浪地球2》怎么样"),
        ("晚饭", "好饿啊，晚上吃啥"),
        ("看新闻来气", "我刚看到个新闻说AI又要取代人了，烦死"),
    ]
    models = [
        ("doubao", "ark:doubao-seed-character-260628"),
        ("deepseek", "deepseek:deepseek-flash"),
    ]
    out_rows = []
    for mlabel, act in models:
        cur = llm_client.current_model(override=act)
        if not cur.get("ready"):
            print("SKIP not ready", mlabel)
            continue
        for cond, sys_text in (("with", full_sys), ("without", bare_sys)):
            for sname, user_text in scenarios:
                messages = [
                    {"role": "system", "content": sys_text},
                    {"role": "user", "content": user_text},
                ]
                payload = {"model": cur["model"], "messages": messages,
                           "max_tokens": 700, "temperature": 0.75}
                t0 = time.monotonic()
                err = ""
                reply = ""
                try:
                    r = httpx.post(cur["base_url"].rstrip("/") + "/chat/completions",
                                   headers={"Authorization": "Bearer " + cur["api_key"],
                                            "Content-Type": "application/json"},
                                   json=payload, timeout=60)
                    if r.status_code >= 400:
                        err = f"HTTP {r.status_code}: {r.text[:160]}"
                    else:
                        j = r.json()
                        reply = (((j.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                except Exception as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {str(e)[:120]}"
                aud = dc.audit_reply(reply)
                out_rows.append({
                    "model": mlabel, "active": act, "cond": cond, "scenario": sname,
                    "user": user_text, "reply": reply, "error": err,
                    "audit": aud, "secs": round(time.monotonic() - t0, 2),
                })
                print(f"[{mlabel}/{cond}/{sname}] {len(reply)}字 canned={aud['canned']} err={err[:60]}")
                print("  ", reply.replace("\n", " / ")[:180])

    # 汇总：客服腔命中率、平均字数、平均句数
    def summary(rows):
        n = len(rows) or 1
        return {
            "n": len(rows),
            "canned_rate": round(sum(1 for r in rows if r["audit"]["canned"]) / n, 3),
            "avg_chars": round(sum(r["audit"]["chars"] for r in rows) / n, 1),
            "avg_sentences": round(sum(r["audit"]["sentences"] for r in rows) / n, 2),
            "emoji_replies": sum(1 for r in rows if r["audit"]["emoji"] > 0),
            "question_replies": sum(1 for r in rows if r["audit"]["has_question"]),
        }

    summary_out = {}
    for mlabel, _ in models:
        for cond in ("with", "without"):
            rows = [r for r in out_rows if r["model"] == mlabel and r["cond"] == cond and not r["error"]]
            summary_out[f"{mlabel}_{cond}"] = summary(rows)
    res = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "block_len": len(block),
           "summary": summary_out, "rows": out_rows}
    out = ROOT / "eval" / "autonomy" / "k671_live_ab.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nSUMMARY", json.dumps(summary_out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())