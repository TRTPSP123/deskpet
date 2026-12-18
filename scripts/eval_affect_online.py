# -*- coding: utf-8 -*-
"""真实模型情绪/关系闭环验收（隔离副本库）：验证 affect_events、affect_state、relationship_ledger 与六维快照。

用法（本机已安装版有真实配置/key 时）：
  python -X utf8 scripts/eval_affect_online.py
只读复制真实库到临时目录，不写用户真实库，不把 key 写进报告。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT_DIR = ROOT / "eval" / "emotion_closure" / "runs"


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    import yaml
    from app import db, config as config_mod
    from app.llm import client, reply as reply_mod
    from app.memory import store
    from app.persona import affect
    from app.core import user_state

    cfg = config_mod.config
    raw_cfg = yaml.safe_load(Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\config.yaml").read_text(encoding="utf-8")) or {}
    llm_cfg = raw_cfg.get("llm") or {}
    cfg.llm_active = str(llm_cfg.get("active") or "")
    cfg.llm_model = str(llm_cfg.get("model") or "")
    cfg.llm_base_url = str(llm_cfg.get("base_url") or "")
    cfg.llm_api_key = str(llm_cfg.get("api_key") or "")
    cfg.llm_providers = {k: dict(v or {}) for k, v in (llm_cfg.get("providers") or {}).items()}

    src = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
    tmp = Path(tempfile.mkdtemp(prefix="aff-real-"))
    old_data, old_db = cfg.data_dir, cfg.db_path
    shutil.copy2(src, tmp / "deskpet.db")
    for s in ("-wal", "-shm"):
        if src.with_name(src.name + s).exists():
            shutil.copy2(src.with_name(src.name + s), tmp / ("deskpet.db" + s))
    cfg.data_dir = tmp
    cfg.db_path = tmp / "deskpet.db"
    db._inited = False

    run_dir = OUT_DIR / ("run_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / "report.json"
    report: dict = {"suite": "emotion_closure_real", "created_at": int(time.time() * 1000),
                    "model": cfg.llm_active, "pass": False, "checks": [], "turns": []}
    try:
        from app import settings_store as ss
        ss.set("llm.active", cfg.llm_active)
        for prov, v in cfg.llm_providers.items():
            ss.set(f"llm.api_key.{prov}", str((v or {}).get("api_key") or ""))
            ss.set(f"llm.base_url.{prov}", str((v or {}).get("base_url") or ""))
        report["probe"] = bool(client.probe(force=True))
        sid = "s-eval-affect-online"
        store.create_session(sid)
        texts = [
            "今天被老板狠狠骂了一顿，我特别难受，觉得自己很没用",
            "我考上研究生了！真的太开心了，努力没白费",
            "谢谢你一直陪着我，真的很信任你",
        ]
        raws: list[str] = []
        orig_chat = client.chat

        def _cap(messages, max_tokens=512):
            txt = orig_chat(messages, max_tokens=max_tokens)
            raws.append(txt)
            return txt

        client.chat = _cap
        for i, text in enumerate(texts, 1):
            store.save_message(sid, "user", text, client_msg_id=f"eval-u{i}")
            res = reply_mod.generate_reply(sid, text)
            raw_tail = raws[-1][-220:] if raws else ""
            report["turns"].append({
                "i": i, "user": text, "llm_failed": bool(res.get("llm_failed")),
                "reply": (res.get("reply") or "")[:160],
                "affect_tail": raw_tail[raw_tail.rfind("{"):] if "{" in raw_tail else raw_tail,
            })
        conn = db.get_conn()
        ev = [dict(r) for r in conn.execute(
            "SELECT emotion, intensity, confidence, source, source_kind, substr(cause_span,1,24) cause "
            "FROM affect_events ORDER BY created_at, rowid").fetchall()]
        led = [dict(r) for r in conn.execute("SELECT * FROM relationship_ledger ORDER BY updated_at DESC").fetchall()]
        st = affect.get_state(affect.DEFAULT_KEY)
        snap = user_state.build_snapshot(conn, sid, now_ms=int(time.time() * 1000))
        tone = snap.get("recent_3_tone") or {}
        warmth = snap.get("relationship_warmth") or {}
        report.update({
            "affect_events": ev, "affect_event_count": len(ev),
            "relationship_ledger": led, "affect_state_count": conn.execute(
                "SELECT COUNT(*) FROM affect_state").fetchone()[0],
            "fsm_state": st.get("fsm_state"), "fsm_intensity": st.get("fsm_intensity"),
            "world_model_tone": {"value": tone.get("value"), "confidence": tone.get("confidence")},
            "world_model_warmth": {"value": warmth.get("value"), "confidence": warmth.get("confidence")},
        })
        checks = [
            ("真实模型探活成功", report["probe"] is True),
            ("3 轮均走真模型（非本地兜底）", len(raws) == 3 and all("affect" in r for r in raws)),
            ("affect_events 落 3 条且 source=llm", len(ev) == 3 and all(e.get("source") == "llm" for e in ev)),
            ("普通好消息关系增量=0，信任表达才动关系（ledger 有 1 行）",
             len(led) == 1 and float(led[0].get("warmth") or 0) > 0.5 and float(led[0].get("trust") or 0) > 0.5),
            ("affect_state 落 1 行", report["affect_state_count"] == 1),
            ("六维 recent_3_tone 读到 happy（confidence>0）",
             (tone.get("value") or {}).get("label") == "happy" and float(tone.get("confidence") or 0) > 0),
            ("六维 relationship_warmth 读到台账值且 confidence=0.8",
             warmth.get("value") is not None and abs(float(warmth.get("confidence") or 0) - 0.8) < 1e-6),
        ]
        report["checks"] = [name + ("" if ok else " [FAIL]") for name, ok in checks]
        report["pass"] = all(ok for _, ok in checks)
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
    finally:
        try: db.close_conn()
        except Exception: pass
        cfg.data_dir = old_data
        cfg.db_path = old_db
        db._inited = False
        shutil.rmtree(tmp, ignore_errors=True)
    report["code_hashes"] = {
        "app/persona/affect.py": _sha_file(ROOT / "app/persona/affect.py"),
        "app/core/user_state.py": _sha_file(ROOT / "app/core/user_state.py"),
        "scripts/eval_affect_online.py": _sha_file(Path(__file__)),
    }
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"pass": report["pass"], "report": str(out), "sha256": _sha_file(out),
                      "checks": report["checks"]}, ensure_ascii=False))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())