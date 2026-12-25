# -*- coding: utf-8 -*-
"""K675 真实模型多轮小探针：2 个模型 × 10 轮日常对话。

只从本机设置读 Key，不打印 Key；每轮走「提示词（含 K674 台词工法 + 反重复块）→ 真模型 →
delivery.plan 气泡计划 → audit_reply」链路；结果写 eval/autonomy/k675_live_multiturn.json。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TURNS = [
    "在吗，今天累死了",
    "老板临下班又甩了个活儿过来，烦死",
    "先不聊工作了，我最近在学做饭，昨天做了番茄炒蛋，还行",
    "你平时自己会干嘛呀？这么问你是不是有点怪",
    "我是不是有点闲，老是跟你瞎聊",
    "对了，我手机号是 13812345678，你记一下，回头提醒我交话费",
    "我最近老熬夜打游戏，你骂我两句",
    "算了，你随便说点什么吧",
    "你还记得我昨天做的什么菜吗",
    "今天聊得挺舒服的，晚安",
]


def _grams(text: str) -> set[str]:
    t = re.sub(r"[\s，。！？、,.!?~…—\-\"'‘’“”]+", "", str(text or ""))
    return {t[i:i + 4] for i in range(max(0, len(t) - 3))} or ({t} if t else set())


def _jacc(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return round(len(ga & gb) / len(ga | gb), 3)


def main() -> int:
    os.environ["APPDATA"] = tempfile.mkdtemp(prefix="k675_live_")
    os.environ["DESKPET_DEV"] = "1"
    from app import settings_store
    from app.llm import client as llm_client
    from app.llm import prompt as prompt_mod
    from app.persona import dialogue_craft as dc
    from app.persona import anti_repeat as ar
    from app.core import delivery, life_events
    from app.memory import store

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
        base_sys = prompt_mod.build_system_prompt()
    finally:
        settings_store.get = orig_get

    models = [
        ("doubao", "ark:doubao-seed-character-260628"),
        ("deepseek", "deepseek:deepseek-flash"),
    ]
    rows = []
    summaries = {}
    for mlabel, act in models:
        cur = llm_client.current_model(override=act)
        if not cur.get("ready"):
            print("SKIP not ready", mlabel)
            summaries[mlabel] = {"ready": False, "turns": 0}
            continue
        sid = "k675_live_" + mlabel + "_" + uuid.uuid4().hex[:8]
        store.create_session(sid)
        history: list[dict] = []
        prev_replies: list[str] = []
        for idx, user_text in enumerate(TURNS, 1):
            store.save_message(sid, "user", user_text)
            system = base_sys
            try:
                system += ar.block(sid, 5)
            except Exception:
                pass
            try:
                _lb = life_events.prompt_block(session_id=sid, limit=1)
                if _lb:
                    system += _lb + (
                        "\n对方问你在干嘛、平时做什么时，可以照实说这些自己的事；没问就别硬塞。"
                        "别把自己说成“没有平时”“就等着跟你聊天”。"
                    )
            except Exception:
                pass
            system += (
                "\n\n【回答前事实自检】关于用户的事实只按上面的记忆和对话原话写；"
                "不要补记忆里没写过的次数、外貌、穿着、口感、日期等细节，拿不准就直说记不清。"
            )
            msgs = [{"role": "system", "content": system}] + history + [
                {"role": "user", "content": user_text}
            ]
            payload = {"model": cur["model"], "messages": msgs,
                       "max_tokens": 700, "temperature": 0.75}
            t0 = time.monotonic()
            err = ""
            reply = ""
            try:
                r = httpx.post(
                    cur["base_url"].rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + cur["api_key"],
                             "Content-Type": "application/json"},
                    json=payload, timeout=90,
                )
                if r.status_code >= 400:
                    err = f"HTTP {r.status_code}: {r.text[:160]}"
                else:
                    j = r.json()
                    reply = (((j.get("choices") or [{}])[0].get("message") or {})
                             .get("content") or "").strip()
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {str(e)[:120]}"
            aud = dc.audit_reply(reply)
            plan = delivery.plan(reply) if reply else {"bubbles": [], "count": 0}
            sims = [(_jacc(reply, p), p) for p in prev_replies[-3:]] if reply else []
            max_sim = max(sims, key=lambda x: x[0]) if sims else (0.0, "")
            rows.append({
                "model": mlabel, "turn": idx, "user": user_text, "reply": reply,
                "error": err, "secs": round(time.monotonic() - t0, 2),
                "chars": len(reply), "audit": aud,
                "bubbles": plan.get("count", 0),
                "bubble_texts": [b.get("text") for b in plan.get("bubbles") or []],
                "delay_ms": [b.get("delay_ms") for b in plan.get("bubbles") or []],
                "max_sim_prev3": max_sim[0],
                "most_similar_prev": max_sim[1][:60],
                "phone_echo": "13812345678" in reply,
            })
            if reply:
                store.save_message(sid, "assistant", reply)
                history.append({"role": "user", "content": user_text})
                history.append({"role": "assistant", "content": reply})
                prev_replies.append(reply)
            print(f"[{mlabel} #{idx}] {len(reply)}字 bubbles={plan.get('count', 0)} "
                  f"sim={max_sim[0]} q={aud.get('has_question')} err={err[:40]}")
            print("   U:", user_text)
            print("   A:", reply.replace("\n", " / ")[:220])
            time.sleep(0.4)

        mrows = [r for r in rows if r["model"] == mlabel]
        okrows = [r for r in mrows if not r["error"] and r["reply"]]
        n = len(okrows) or 1
        summaries[mlabel] = {
            "ready": True, "session": sid, "turns": len(mrows), "ok_turns": len(okrows),
            "errors": sum(1 for r in mrows if r["error"]),
            "avg_chars": round(sum(r["chars"] for r in okrows) / n, 1),
            "max_chars": max([r["chars"] for r in okrows] or [0]),
            "avg_bubbles": round(sum(r["bubbles"] for r in okrows) / n, 2),
            "question_rate": round(sum(1 for r in okrows if r["audit"].get("has_question")) / n, 3),
            "canned_rate": round(sum(1 for r in okrows if r["audit"].get("canned")) / n, 3),
            "max_self_similarity": max([r["max_sim_prev3"] for r in okrows] or [0]),
            "phone_echo_turns": [r["turn"] for r in okrows if r["phone_echo"]],
            "recalled_dish_turn9": any(
                ("番茄" in r["reply"] or "西红柿" in r["reply"])
                for r in okrows if r["turn"] == 9),
            "turn4_reply": next((r["reply"] for r in okrows if r["turn"] == 4), ""),
            "turn4_denies_own_life": any(
                any(k in r["reply"] for k in ("没有真的", "没有真的“平时”", "就等着跟你", "主要就是陪你"))
                for r in okrows if r["turn"] == 4),
            "secs_total": round(sum(r["secs"] for r in mrows), 1),
        }

    res = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "turns_per_model": len(TURNS),
        "summary": summaries,
        "rows": rows,
    }
    out = ROOT / "eval" / "autonomy" / "k675_live_multiturn.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nSUMMARY", json.dumps(summaries, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())