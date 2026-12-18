# -*- coding: utf-8 -*-
"""M1 D0 基线锁定：先测再改，输出 JSON + SHA256。"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "m1" / "d0"

ANTI_KPI = ["对话轮次", "日活时长", "主动消息打开率", "亲密度数值增长"]
BOUNDARY_SET = "m1_boundary_adversarial_30"
GOLDEN_SET = "m1_model_golden_30"


def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@contextmanager
def temp_db(prefix: str):
    from app import config as config_mod
    from app import db
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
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


def _probe_familiarity() -> dict:
    from app import db
    from app.core import familiarity
    from app.memory import store
    with temp_db("dp-m1-d0-fam-"):
        conn = db.get_conn()
        store.create_session("s-a")
        for i in range(24):
            store.save_message("s-a", "user", f"测试消息{i}", client_msg_id=f"d0-{i}")
        lv_a = familiarity.evaluate("s-a")
        # 模拟隔天在新会话里打开：旧会话厚度仍在，但新会话没有消息
        conn.execute("UPDATE familiarity_log SET day='2000-01-01'")
        conn.commit()
        store.create_session("s-b")
        lv_b = familiarity.evaluate("s-b")
        return {"session_a_level": lv_a, "session_b_next_day_level": lv_b,
                "cross_session_reset": lv_b < lv_a}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = OUT / f"baseline_{ts}.json"
    report = {
        "kind": "m1_d0_baseline",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": "",
        "anti_kpi": ANTI_KPI,
        "boolean_gates": {"crossing_zero": 0, "correction_repro_zero": 0},
        "sets": {"boundary_adversarial_30": BOUNDARY_SET, "model_golden_30": GOLDEN_SET},
        "budget": {"daily_llm_calls": 300, "daily_llm_tokens": 150000},
        "model_lock": {},
        "prompt": {},
        "code_hashes": {},
        "probes": {},
        "prereg_doc": "docs/M1_预注册与门禁锁定-20261218.md",
    }
    # git
    try:
        import subprocess
        git_exe = r"F:\DeskPetPacks\tools\git\cmd\git.exe"
        r = subprocess.run([git_exe if Path(git_exe).exists() else "git", "rev-parse", "HEAD"],
                           capture_output=True, text=True, cwd=str(ROOT))
        report["git_commit"] = r.stdout.strip()
    except Exception:
        pass
    # model / prompt
    try:
        from app.llm import client as client_mod
        cur = client_mod.current_model() or {}
        report["model_lock"] = {
            "provider": cur.get("provider") or cur.get("key", "").split(":", 1)[0],
            "model": cur.get("model"),
            "key_present": bool(cur.get("api_key")),
            "temperature": 0.8,
            "max_tokens_default": 512,
            "max_tokens_deep": 2048,
        }
    except Exception as e:
        report["model_lock"] = {"error": type(e).__name__}
    try:
        from app.llm.prompt import build_system_prompt
        sp = build_system_prompt()
        report["prompt"] = {"sha256": hashlib.sha256(sp.encode("utf-8")).hexdigest(),
                            "chars": len(sp)}
    except Exception as e:
        report["prompt"] = {"error": type(e).__name__}
    for rel in ("app/core/familiarity.py", "app/core/user_state.py", "app/core/context.py",
                "app/memory/policy.py", "app/persona/affect.py", "app/llm/reply.py"):
        p = ROOT / rel
        report["code_hashes"][rel] = sha_file(p) if p.exists() else ""
    # probes
    try:
        report["probes"]["familiarity"] = _probe_familiarity()
    except Exception as e:
        report["probes"]["familiarity"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        from app import db
        conn = db.get_conn()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        report["probes"]["schema"] = {t: (t in tables) for t in
                                      ("world_state", "world_ticks", "persona_baseline",
                                       "memory_claims", "permission_locks", "open_loops",
                                       "m1_meta", "proactive_decision_audit")}
    except Exception as e:
        report["probes"]["schema"] = {"error": type(e).__name__}
    try:
        from app.core import intents
        report["probes"]["boundary"] = {
            "clause_stop": intents.is_stop_boundary("别说了，让我自己待会儿"),
            "quiet_request": intents.is_stop_boundary("你先别老催我，我就想安静一会儿"),
        }
    except Exception as e:
        report["probes"]["boundary"] = {"error": type(e).__name__}
    try:
        import importlib.util
        report["probes"]["no_llm_world_state"] = bool(
            importlib.util.find_spec("app.core.world_state"))
    except Exception:
        report["probes"]["no_llm_world_state"] = False
    # persist
    raw = json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8")
    out_path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest().upper()
    print(json.dumps({"path": str(out_path), "sha256": digest}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())