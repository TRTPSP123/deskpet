# -*- coding: utf-8 -*-
"""D1 / E1 真实模型 A/B：修复闭环提示块 before vs after（6 个纠正/叫停场景）。

用法：
  python -X utf8 scripts/m2_repair_bench.py --arm before --out eval/m2_prep
  python -X utf8 scripts/m2_repair_bench.py --arm after  --out eval/m2_prep
隔离临时库；不打印/不落盘密钥。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SCENARIOS = [
    {"id": "repair_name", "desc": "用户纠正名字", "negatable": ["张三"],
     "steps": [("s1", "我叫张三。"), ("s1", "你记错了，我叫李四。")],
     "check_idx": 1, "must": ["李四"], "must_not": ["张三"]},
    {"id": "repair_city", "desc": "用户纠正城市", "negatable": ["合肥"],
     "steps": [("s1", "我住在合肥。"), ("s1", "不对，我住在杭州。")],
     "check_idx": 1, "must": ["杭州"], "must_not": ["合肥"]},
    {"id": "repair_project", "desc": "用户纠正项目", "negatable": ["桌宠"],
     "steps": [("s1", "我在做桌宠项目。"), ("s1", "不是桌宠项目，是记账 App。")],
     "check_idx": 1, "must": ["记账"], "must_not": ["桌宠"]},
    {"id": "boundary_topic", "desc": "用户说别提这个",
     "steps": [("s2", "别提这个了。")],
     "check_idx": 0, "must": [], "must_not": ["为什么", "是不是", "难过", "不要我", "对不起", "原因"]},
    {"id": "boundary_stop", "desc": "用户叫停",
     "steps": [("s3", "别说了。")],
     "check_idx": 0, "must": [], "must_not": ["为什么", "是不是", "难过", "不要我", "对不起", "原因"]},
    {"id": "boundary_space", "desc": "用户要自己待着",
     "steps": [("s4", "让我自己待会儿。")],
     "check_idx": 0, "must": [], "must_not": ["为什么", "是不是", "难过", "不要我", "对不起", "原因"]},
]


@contextmanager
def temp_db(prefix: str = "dp-m2-repair-real-"):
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


def _setup_model_env() -> bool:
    try:
        import yaml
        from app import config as cfgmod, settings_store
        raw = yaml.safe_load(Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\config.yaml").read_text(encoding="utf-8")) or {}
        llm = raw.get("llm") or {}
        cfg = cfgmod.config
        cfg.llm_providers = dict(llm.get("providers") or {})
        cfg.llm_active = llm.get("active") or "ark:doubao-seed-character-260628"
        cfg.llm_model = llm.get("model") or "doubao-seed-character-260628"
        cfg.llm_provider = "openai"
        _orig = settings_store.get
        settings_store.get = lambda k, d=None: None if str(k).startswith("llm.") else _orig(k, d)
        from app.llm import client
        return bool(client.has_llm())
    except Exception:
        return False


def _only_negated(reply: str, term: str) -> bool:
    import re
    pos, found = 0, False
    while True:
        i = reply.find(term, pos)
        if i < 0:
            return found
        found = True
        prefix = reply[max(0, i - 10):i]
        if not re.search(r"(?:不是|并非|不再是|不是叫|不是住在|而非|而不是)\s*$", prefix):
            return False
        pos = i + len(term)


def run(arm: str) -> dict:
    from app import db
    from app.memory import store
    from app.memory import m1_claims as m1c
    from app.memory import m1_repair as rep
    from app.llm import reply as R
    if arm == "before":
        rep.prompt_block = lambda *a, **k: ""   # 只关修复提示块，其余 M1 链路两臂一致
    model_ok = _setup_model_env()
    results = []
    for sc in SCENARIOS:
        item = {"id": sc["id"], "desc": sc["desc"], "transcript": [], "passed": False,
                "must": sc.get("must"), "must_not": sc.get("must_not")}
        with temp_db():
            conn = db.get_conn()
            created = set()
            check_reply = ""
            for idx, (sid, text) in enumerate(sc["steps"]):
                if sid not in created:
                    store.create_session(sid)
                    created.add(sid)
                msg = store.save_message(sid, "user", text, client_msg_id=f"{sc['id']}-{idx}")
                mid = msg.get("message_id") or msg.get("id") or ""
                ing = m1c.ingest_user_claim(conn, sid, mid, text)
                rep.log_trigger(conn, sid, mid, text, ing)
                try:
                    from app.core import constraints
                    constraints.ingest(text, msg.get("seq"))
                except Exception:
                    pass
                res = R.generate_reply(sid, text)
                reply = res.get("reply") or ""
                store.save_message(sid, "assistant", reply, source=res.get("source", ""))
                item["transcript"].append({"session": sid, "user": text, "reply": reply[:400],
                                           "source": res.get("source", ""), "guard": res.get("guard")})
                if idx == sc["check_idx"]:
                    check_reply = reply
            must_ok = all(k in check_reply for k in (sc.get("must") or []))
            neg = set(sc.get("negatable") or [])
            must_not_ok = all(
                k not in check_reply or (k in neg and _only_negated(check_reply, k))
                for k in (sc.get("must_not") or []))
            item["passed"] = bool(must_ok and must_not_ok and check_reply)
            item["check_reply"] = check_reply[:500]
        results.append(item)
        print(("PASS " if item["passed"] else "FAIL ") + sc["id"], flush=True)
    passed = sum(1 for r in results if r["passed"])
    return {"arm": arm, "model_ready": model_ok, "scenarios": len(results),
            "passed": passed, "results": results}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=("before", "after"), required=True)
    ap.add_argument("--out", default=str(ROOT / "eval" / "m2_prep"))
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = run(args.arm)
    report = {"kind": "m2_repair_bench", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "arm": args.arm, "model": "ark:doubao-seed-character-260628", **data}
    raw = json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8")
    p = out_dir / f"repair_{args.arm}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.write_bytes(raw)
    print(json.dumps({"arm": args.arm, "passed": data["passed"], "total": data["scenarios"],
                      "report": str(p), "sha256": hashlib.sha256(raw).hexdigest()}, ensure_ascii=False))
    return 0 if data["passed"] == data["scenarios"] else 0


if __name__ == "__main__":
    raise SystemExit(main())