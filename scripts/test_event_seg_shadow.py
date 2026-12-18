# -*- coding: utf-8 -*-
"""D4 事件分段影子并行 自检（0 LLM / 0 网络）。

验的是"接上了、不影响回复、可关"：
1. 开关开 → 一轮后 `event_seg_shadow` 落 1 行，turn_seq/events/picked/tokens 有值；
2. 同一轮重复调 → 唯一索引挡住，不会写两行；
3. 5 秒节流 → 紧接着的新一轮被跳过；
4. 开关关 → 一行都不写；
5. 延迟 < 500ms（后台线程，不阻塞回复）；
6. `event_seg_shadow` 表不进 prompt：`build_messages` 前后 system 文本一致。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@contextmanager
def temp_db(prefix: str = "dp-d4shadow-"):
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


SEED = [
    ("我想换个工作，纠结要不要去杭州", "杭州那边机会多一点，但你现在的房租便宜。"),
    ("主要是工资差挺多，能多三成", "多三成是不少，不过杭州生活成本也高一些。"),
    ("你帮我算一下，到手能剩多少", "粗略算下来，扣掉房租通勤，可能只多一成。"),
    ("那我还是先不动了，等明年再看", "先不动也行，攒点作品再跳更稳。"),
    ("对了，我妈最近身体不太好", "那确实要多留意，是哪里不舒服？"),
    ("就是老毛病，血压高", "高血压要按时吃药，别让她自己停。"),
    ("我打算下个月回去一趟", "回去一趟能盯着她检查，比电话里问有用。"),
    ("工作那边请假好请吗", "年假还有五天，请三天应该没问题。"),
]


def seed(session_id: str, gap_seconds: int = 60) -> None:
    from app import db
    from app.memory import store
    con = db.get_conn()
    now_ms = int(time.time() * 1000)
    con.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES (?,?,?)",
                (session_id, now_ms, now_ms))
    con.commit()
    base = now_ms
    for i, (u, a) in enumerate(SEED):
        store.save_message(session_id, "user", u)
        store.save_message(session_id, "assistant", a)
        # 往后推 60 秒，便于切出多个事件
        con = db.get_conn()
        con.execute("UPDATE messages SET time=? WHERE seq=(SELECT MAX(seq) FROM messages)",
                    (base + i * gap_seconds * 1000,))
        con.commit()


def main() -> int:
    out: dict = {"checks": {}, "verdict": "fail"}
    with temp_db() as tmp:
        from app import db
        from app.memory import event_seg_shadow as ess
        from app.settings_store import set as set_setting

        db.get_conn()
        set_setting("ui.event_seg_shadow", True)

        sid = "sess-d4-shadow"
        seed(sid)

        t0 = time.perf_counter()
        r1 = ess.record_once(sid, "之前聊到杭州工作那件事，后来是怎么定的？")
        wall = int((time.perf_counter() - t0) * 1000)

        con = db.get_conn()
        rows1 = con.execute("SELECT COUNT(*) FROM event_seg_shadow").fetchone()[0]
        row = con.execute("SELECT * FROM event_seg_shadow ORDER BY id DESC LIMIT 1").fetchone()
        out["checks"]["first_run_rows"] = {"ok": rows1 == 1, "rows": rows1}
        out["checks"]["fields"] = {
            "ok": bool(row) and int(row["events_seen"]) > 0 and bool(row["picked_ids"])
                  and int(row["tokens"]) > 0 and int(row["turn_seq"]) > 0,
            "turn_seq": int(row["turn_seq"]) if row else 0,
            "events_seen": int(row["events_seen"]) if row else 0,
            "picked": row["picked_ids"] if row else "",
            "tokens": int(row["tokens"]) if row else 0,
            "overlap": int(row["overlap"]) if row else 0,
        }
        out["checks"]["latency"] = {"ok": wall < 500, "wall_ms": wall,
                                    "inner_ms": r1["latency_ms"] if r1 else None}

        # 同轮重复：清节流后重跑，唯一索引应挡住
        ess._LAST_RUN.pop(sid, None)
        ess.record_once(sid, "之前聊到杭州工作那件事，后来是怎么定的？")
        rows2 = con.execute("SELECT COUNT(*) FROM event_seg_shadow").fetchone()[0]
        out["checks"]["dedup"] = {"ok": rows2 == 1, "rows": rows2}

        # 节流：紧接着新一轮应被跳过
        r3 = ess.record_once(sid, "我妈身体那件事怎么说的？")
        out["checks"]["throttle"] = {"ok": r3 is None, "returned": r3}

        # 开关关（settings_store.set 存的是字符串 "False"）→ 不再写
        # 先补一条新消息让 turn_seq 变化，确保不是被唯一索引 (session_id, turn_seq) 挡住
        from app.memory import store as _store
        _store.save_message(sid, "user", "还有个事，下个月房租要涨了")
        set_setting("ui.event_seg_shadow", False)
        out["checks"]["switch_parse"] = {"ok": ess.enabled() is False}
        ess._LAST_RUN.clear()
        ess.record_async(sid, "还有个事，下个月房租要涨了")
        time.sleep(1.2)
        rows3 = con.execute("SELECT COUNT(*) FROM event_seg_shadow").fetchone()[0]
        out["checks"]["disabled_silent"] = {"ok": rows3 == 1, "rows": rows3}

        # 不进 prompt：同一轮 build_messages 不含影子文本
        from app.core import context as context_mod
        msgs = context_mod.build_messages(sid)
        blob = json.dumps(msgs, ensure_ascii=False)
        out["checks"]["not_in_prompt"] = {
            "ok": "event_seg_shadow" not in blob and "rev-" not in blob,
            "system_chars": len((msgs[0].get("content") or "") if msgs else ""),
        }

        out["stats"] = ess.stats()
        out["db"] = str(tmp)

    checks = out["checks"]
    out["verdict"] = "pass" if all(v.get("ok") for v in checks.values()) else "fail"
    outdir = Path(__file__).resolve().parents[1] / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_shadow_selftest_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({"verdict": out["verdict"], "checks": checks,
                      "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0 if out["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
