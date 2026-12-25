"""K673 真实模型小探针：v4 工法块在 2 个场景 × 2 模型下的实际输出。
只从本机设置读取 Key，不打印 Key；结果写 eval/autonomy/k673_live_probe.json。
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

    scenarios = [
        ("装没事", "其实我没事，真的。"),
        ("被老板骂", "今天又被老板骂了，感觉自己啥也干不好"),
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
        for sname, user_text in scenarios:
            payload = {
                "model": cur["model"],
                "messages": [
                    {"role": "system", "content": craft_sys},
                    {"role": "user", "content": user_text},
                ],
                "max_tokens": 500,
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
            rows.append({
                "model": mlabel, "active": act, "scenario": sname,
                "user": user_text, "reply": reply, "error": err,
                "audit": aud, "secs": round(time.monotonic() - t0, 2),
            })
            print(f"[{mlabel}/{sname}] {len(reply)}字 q={aud['has_question']} err={err[:50]}")
            print("  ", reply.replace("\n", " / ")[:200])

    res = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "block_len": dc.block_length(),
        "rows": rows,
    }
    out = ROOT / "eval" / "autonomy" / "k673_live_probe.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())