"""K671 台词研究二期：同一个生活场景，三种提问方式的对照。

条件：
- plain      ：普通助手口吻（模拟大模型默认回答）
- craft      ：桌宠平衡人格 + 当前台词工法
- screenwriter：只给“生活剧编剧/只写台词”的框架，不给工法细则

两模型（豆包角色模型 / DeepSeek Flash）× 6 个场景 × 3 条件 = 36 条。
只从本机设置读取 Key，不打印 Key。
"""
from __future__ import annotations

import json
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
        craft_sys = prompt_mod.build_system_prompt()
    finally:
        settings_store.get = orig_get

    plain_sys = "你是一个乐于助人的 AI 助手。回答要温暖、友善、有帮助。"
    screenwriter_sys = (
        "你是一位擅长写生活剧的电视剧编剧。此刻两个人在聊天，你只写其中一方接下来会说的一句话"
        "（1~2 句）。人物不说教、不总结、不解释情绪，话里要有具体的动作或心思："
        "可以试探、护着、戳破、逗、岔开，也可以只接半句。只输出台词，不要引号，不要动作说明。"
    )
    conditions = (
        ("plain", plain_sys),
        ("screenwriter", screenwriter_sys),
        ("craft", craft_sys),
    )
    scenarios = [
        ("被老板骂", "今天又被老板骂了，感觉自己啥也干不好"),
        ("敷衍", "嗯，还行吧"),
        ("装没事", "其实我没事，真的。"),
        ("晚饭", "好饿啊，晚上吃啥"),
        ("聊电影", "你觉得《流浪地球2》怎么样"),
        ("看新闻来气", "我刚看到个新闻说AI又要取代人了，烦死"),
    ]
    models = [
        ("doubao", "ark:doubao-seed-character-260628"),
        ("deepseek", "deepseek:deepseek-flash"),
    ]

    rows = []
    for mlabel, act in models:
        cur = llm_client.current_model(override=act)
        if not cur.get("ready"):
            print("SKIP not ready", mlabel)
            continue
        for cond, sys_text in conditions:
            for sname, user_text in scenarios:
                payload = {
                    "model": cur["model"],
                    "messages": [
                        {"role": "system", "content": sys_text},
                        {"role": "user", "content": user_text},
                    ],
                    "max_tokens": 700,
                    "temperature": 0.75,
                }
                t0 = time.monotonic()
                err = ""
                reply = ""
                try:
                    r = httpx.post(
                        cur["base_url"].rstrip("/") + "/chat/completions",
                        headers={
                            "Authorization": "Bearer " + cur["api_key"],
                            "Content-Type": "application/json",
                        },
                        json=payload,
                        timeout=90,
                    )
                    if r.status_code >= 400:
                        err = f"HTTP {r.status_code}: {r.text[:160]}"
                    else:
                        j = r.json()
                        reply = (
                            ((j.get("choices") or [{}])[0].get("message") or {}).get("content")
                            or ""
                        ).strip()
                except Exception as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {str(e)[:120]}"
                aud = dc.audit_reply(reply)
                rows.append(
                    {
                        "model": mlabel,
                        "active": act,
                        "cond": cond,
                        "scenario": sname,
                        "user": user_text,
                        "reply": reply,
                        "error": err,
                        "audit": aud,
                        "secs": round(time.monotonic() - t0, 2),
                    }
                )
                print(
                    f"[{mlabel}/{cond}/{sname}] {len(reply)}字 "
                    f"q={aud['has_question']} err={err[:50]}"
                )
                print("  ", reply.replace("\n", " / ")[:200])

    def summary(subset):
        n = len(subset) or 1
        return {
            "n": len(subset),
            "avg_chars": round(sum(r["audit"]["chars"] for r in subset) / n, 1),
            "avg_sentences": round(sum(r["audit"]["sentences"] for r in subset) / n, 2),
            "question_replies": sum(1 for r in subset if r["audit"]["has_question"]),
            "emoji_replies": sum(1 for r in subset if r["audit"]["emoji"] > 0),
            "markdown_replies": sum(1 for r in subset if "**" in r["reply"] or "\n- " in r["reply"]),
            "canned_replies": sum(1 for r in subset if r["audit"]["canned"]),
        }

    summary_out = {}
    for mlabel, _ in models:
        for cond, _ in conditions:
            subset = [r for r in rows if r["model"] == mlabel and r["cond"] == cond and not r["error"]]
            summary_out[f"{mlabel}_{cond}"] = summary(subset)

    res = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "block_len": dc.block_length(),
        "conditions": ["plain", "screenwriter", "craft"],
        "summary": summary_out,
        "rows": rows,
    }
    out = ROOT / "eval" / "autonomy" / "k671_live_compare.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nSUMMARY", json.dumps(summary_out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())