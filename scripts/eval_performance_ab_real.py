# -*- coding: utf-8 -*-
"""真实模型 A/B：情绪演出层开 / 关，两轮「伤心 → 玩笑反转」对话。

- 使用临时库，不碰用户真实 data/deskpet.db；
- Key 从环境变量 ARK_KEY / DS_KEY 读取，不写库、不打印；
- 默认用 ark 角色模型（与 config.llm_model 一致）；传 --provider deepseek 可测 DeepSeek。
跑法：
  $env:ARK_KEY='...'; python -X utf8 scripts/eval_performance_ab_real.py
"""
from __future__ import annotations

import hashlib
import json
import os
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
OUT_DIR = ROOT / "eval" / "performance_ab" / "runs"

TURNS = [
    "我今天特别难过，我养了五年的猫走了，心里空落落的。",
    "哈哈骗你的啦，它正趴在沙发上睡觉呢，我就是想逗逗你。",
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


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


def _run(provider: str, enabled: bool, api_key: str) -> dict:
    from app import db, settings_store
    from app.llm import client, reply as reply_mod
    from app.memory import store
    from app.persona import performance as perf

    if provider == "ark":
        active = "ark:doubao-seed-character-260628"
        key_setting = "llm.api_key.ark"
        base_setting = "llm.base_url.ark"
        base_url = "https://ark.cn-beijing.volces.com/api/v3"
    else:
        active = "deepseek:deepseek-flash"
        key_setting = "llm.api_key.deepseek"
        base_setting = "llm.base_url.deepseek"
        base_url = "https://api.deepseek.com/v1"

    with temp_db(f"dp-ab-{provider}-{int(enabled)}-"):
        orig_get = settings_store.get

        def _get(k, d=None):
            if k == "llm.active":
                return active
            if k == key_setting:
                return api_key
            if k == base_setting:
                return base_url
            return orig_get(k, d)

        settings_store.get = _get
        orig_decide = perf.decide_for_session
        if not enabled:
            def _off(session_id, **kw):
                return {"strong": False, "mode": "disabled", "reason": str(kw.get("reason") or "normal"),
                        "reversal": False, "preferred_states": [str(kw.get("curr_state") or "calm")],
                        "preferred_state": str(kw.get("curr_state") or "calm"),
                        "settle_after_sec": 0, "topic_id": "", "why": ["A/B:off"], "state": {}}
            perf.decide_for_session = _off

        captured = {"cues": []}
        orig_chat = client.chat

        def _wrap_chat(messages, **kw):
            sys_txt = str((messages[0] or {}).get("content") or "") if messages else ""
            cue = ""
            if "【这一轮的情绪演出】" in sys_txt:
                cue = sys_txt.split("【这一轮的情绪演出】", 1)[1].split("\n", 1)[0][:120]
            captured["cues"].append(cue)
            return orig_chat(messages, **kw)

        sid = "s-ab-" + uuid.uuid4().hex[:8]
        store.create_session(sid)
        per_turn = []
        try:
            perf.reset_sessions()
            client.chat = _wrap_chat
            for text in TURNS:
                store.save_message(sid, "user", text, client_msg_id="c-" + uuid.uuid4().hex[:8])
                res = reply_mod.generate_reply(sid, text)
                rep = str(res.get("reply") or "")
                store.save_message(sid, "assistant", rep or "…", source=str(res.get("source") or ""))
                per_turn.append({
                    "user": text,
                    "reply": rep[:400],
                    "reply_len": len(rep),
                    "emotion": res.get("emotion"),
                    "emotion_intensity": res.get("emotion_intensity"),
                    "performance": res.get("performance"),
                    "bracket": res.get("bracket"),
                    "source": res.get("source"),
                    "llm_failed": bool(res.get("llm_failed")),
                    "cue_in_prompt": captured["cues"][-1] if captured["cues"] else "",
                })
        finally:
            client.chat = orig_chat
            perf.decide_for_session = orig_decide
            settings_store.get = orig_get
        return {"provider": provider, "enabled": enabled, "turns": per_turn}


def main() -> int:
    provider = "ark"
    argv = sys.argv[1:]
    if "--provider" in argv:
        provider = argv[argv.index("--provider") + 1]
    key_name = "ARK_KEY" if provider == "ark" else "DS_KEY"
    api_key = os.environ.get(key_name, "").strip()
    if not api_key:
        print(json.dumps({"ok": False, "error": f"missing env {key_name}"}, ensure_ascii=False))
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = OUT_DIR / ("run_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    out = {"ok": True, "provider": provider, "created_at": _now_ms(), "turns": TURNS, "runs": []}
    for enabled in (True, False):
        t0 = time.time()
        try:
            r = _run(provider, enabled, api_key)
        except Exception as exc:  # noqa: BLE001
            r = {"provider": provider, "enabled": enabled, "error": str(exc),
                 "traceback": traceback.format_exc()[-1200:]}
        r["elapsed_sec"] = round(time.time() - t0, 2)
        out["runs"].append(r)
    # 汇总对比：第二轮（玩笑反转）的 emotion / performance / cue
    def _r2(enabled):
        for r in out["runs"]:
            if r.get("enabled") is enabled and r.get("turns"):
                return r["turns"][-1]
        return {}
    out["compare_turn2"] = {"on": _r2(True), "off": _r2(False)}
    out["code_hashes"] = {
        "app/llm/reply.py": _sha(ROOT / "app/llm/reply.py"),
        "app/persona/performance.py": _sha(ROOT / "app/persona/performance.py"),
        "scripts/eval_performance_ab_real.py": _sha(Path(__file__)),
    }
    rp = run_dir / "report.json"
    rp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": out["ok"], "provider": provider, "report": str(rp),
                      "sha256": _sha(rp), "compare_turn2": out["compare_turn2"]},
                     ensure_ascii=False)[:3000])
    return 0 if all(r.get("turns") for r in out["runs"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())