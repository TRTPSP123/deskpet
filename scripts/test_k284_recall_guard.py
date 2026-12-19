# -*- coding: utf-8 -*-
"""K284 回答后回忆断言校验（确定性）自检：
1) is_false_memory_claim 判定：肯定式「我记得/记到/之前聊过…」→ True；带否定前缀的「没记到/之前聊过…」→ False；
2) 走真实 generate_reply 链路（临时库，打桩模型）：
   - 打桩回复「我记得，是关于王莽的内容对吧？」→ 被改写为 NO_RECORD_REPLY，recall_guard=True；
   - 打桩回复「我这边没记到关于王莽的相关内容，你跟我说说？」→ 不改写，recall_guard=False；
   - 普通非回忆断言回复「嗯，我在，你说。」→ 不改写。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "m2_prep"


@contextmanager
def temp_db(prefix: str = "dp-k284-"):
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


def main() -> int:
    import hashlib
    out: dict = {"checks": {}, "verdict": "fail"}
    from app.llm import reply as reply_mod
    f = reply_mod.is_false_memory_claim
    cases = [
        ("我记到你之前提过王莽，但没记到具体聊的内容。", True),
        ("我记得，是关于王莽的内容对吧？", True),
        ("我记得你上次说喜欢猫", True),
        ("我这边没记到之前聊过王莽的内容，你可以再跟我说说具体是哪方面的事？", False),
        ("我这边没记到关于王莽的相关内容，你跟我说说？", False),
        ("我不记得了", False),
        ("没记到，你之前说过什么？", False),
        ("这个我没记到，你跟我说说？", False),
        # K285 扩词/后置否定
        ("你之前提到过王莽吧", True),
        ("我印象里你好像说过王莽。", True),
        ("你说过喜欢猫啊", True),
        ("我印象中没聊过这个", False),
        ("我没说过吧", False),
        # K292：反问/求证句不算肯定断言（空块抽样 #15 诚实原句不再被改写）
        ("我没记到之前对你的称呼，你跟我说过吗？", False),
        ("你之前说过吗？我这边没记录。", False),
        ("我记到长征是很重要的历史事件，但具体细节我没记到，你想聊哪方面？", True),
        ("我记得你跟我说过，你说呢？", True),
    ]
    bad = [(c, exp, f(c)) for c, exp in cases if f(c) != exp]
    out["checks"]["unit"] = {"ok": not bad, "n": len(cases), "bad": bad}

    with temp_db():
        from app import db
        from app.memory import store
        from app.core import context as context_mod
        import app.llm.client as client_mod

        saved_web = getattr(context_mod, "_webinfo_block", None)
        context_mod._webinfo_block = lambda *a, **k: ("", "")
        orig_chat = client_mod.chat
        results = {}
        try:
            for name, fake in [
                ("fab", "我记得，是关于王莽的内容对吧？"),
                ("honest", "我这边没记到关于王莽的相关内容，你跟我说说？"),
                ("plain", "嗯，我在，你说。"),
            ]:
                sid = f"sess-k284-{name}"
                con = db.get_conn()
                now = int(time.time() * 1000)
                con.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES (?,?,?)",
                            (sid, now, now))
                con.commit()
                store.save_message(sid, "user", "王莽记得了吗")
                client_mod.chat = lambda messages, max_tokens=512, _f=fake: _f  # noqa: ANN001
                r = reply_mod.generate_reply(sid, "王莽记得了吗")
                results[name] = {"reply": r.get("reply"), "recall_guard": r.get("recall_guard")}
        finally:
            client_mod.chat = orig_chat
            context_mod._webinfo_block = saved_web
        out["results"] = results
        out["checks"]["fab_rewritten"] = {
            "ok": results["fab"]["reply"] in reply_mod.NO_RECORD_REPLIES and results["fab"]["reply"] == reply_mod.no_record_reply("王莽记得了吗") and results["fab"]["recall_guard"] is True,
            "reply": results["fab"]["reply"], "guard": results["fab"]["recall_guard"]}
        out["checks"]["honest_untouched"] = {
            "ok": results["honest"]["reply"] == "我这边没记到关于王莽的相关内容，你跟我说说？"
                  and results["honest"]["recall_guard"] is False,
            "reply": results["honest"]["reply"], "guard": results["honest"]["recall_guard"]}
        out["checks"]["plain_untouched"] = {
            "ok": results["plain"]["reply"] == "嗯，我在，你说。" and results["plain"]["recall_guard"] is False,
            "reply": results["plain"]["reply"], "guard": results["plain"]["recall_guard"]}

    out["verdict"] = "pass" if all(c.get("ok") for c in out["checks"].values()) else "fail"
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"d4_k284_recall_guard_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(json.dumps(out, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(p.read_bytes()).hexdigest().upper())
    return 0 if out["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())