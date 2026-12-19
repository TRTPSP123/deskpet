# -*- coding: utf-8 -*-
"""K270：D4 线上门禁（wants_recall）与注入块在「真实库只读副本」上的审计（0 LLM）。

问题：K265–K269 的 45 条场景全是人工写的「……最后/后来……？」探针，`wants_recall` 双门
（回忆线索 + 问句迹象）只在 25 句日常句上验过 0 误注入；真实聊天里的日常句/回忆句长什么样、
门会放过多少、放过的那些如果真去检索会注入什么、像不像在答非所问——没看过。

口径：
- 复制真实库 deskpet.db + -wal + -shm 到临时目录，所有读取只在副本上，真实库不动；
- 取全部 status='normal' 消息，按 session 分组；
- 对每条 **user** 消息（该会话它之前 ≥3 条消息）问一遍 `wants_recall(content)`；
- 对过门的消息，**按当时时点**（该会话 ≤ 当前 seq 的最近 200 条，以当前句为界）复算
  `segment_events` + `retrieve_events(top=2,max_chars=220,fallback=False)`，得到「如果线上就在这时收到这句，
  会注入的块」——与 `event_seg_inject.build_block` 同逻辑（K271 起线上注入关掉兜底，审计同步 fallback=False；build_block 直接从库里取
  “最后一条 user 消息”，回放历史时点只能按当时切片复算，故在这里复算而不是调 build_block）；
- 不调用任何模型；不做标注结论，只落盘可复核的原文 + 机器可统计量（过门数、空块、兜底、
  检索分、2-gram/单字重合）。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REAL = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
TOP = 2
MAX_CHARS = 220
MAX_MESSAGES = 200


def _copy_db(dst_dir: Path) -> Path:
    dst = dst_dir / "deskpet.db"
    shutil.copy2(REAL, dst)
    for suffix in ("-wal", "-shm"):
        side = REAL.with_name(REAL.name + suffix)
        if side.exists():
            shutil.copy2(side, dst_dir / (dst.name + suffix))
    return dst


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest().upper()


def _grams(text: str) -> set[str]:
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(max(0, len(t) - 1))}


def main() -> int:
    from app import config as config_mod
    from app import db
    from app.memory import event_seg as es
    from app.memory import event_seg_inject as esi

    tmp = Path(tempfile.mkdtemp(prefix="dp-d4-real-"))
    copyp = _copy_db(tmp)
    real_sha = _sha(REAL)
    copy_sha = _sha(copyp)
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
    try:
        try:
            db.close_conn()
        except Exception:  # noqa: BLE001
            pass
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = copyp
        db._inited = False
        conn = db.get_conn()
        all_rows = [dict(r) for r in conn.execute(
            "SELECT seq, session_id, role, content, time FROM messages "
            "WHERE status='normal' ORDER BY seq ASC").fetchall()]
    finally:
        try:
            db.close_conn()
        except Exception:  # noqa: BLE001
            pass
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False
        shutil.rmtree(tmp, ignore_errors=True)

    by_sess: dict[str, list[dict]] = defaultdict(list)
    for r in all_rows:
        by_sess[str(r.get("session_id") or "")].append(r)

    n_msgs = len(all_rows)
    n_user = sum(1 for r in all_rows if r.get("role") == "user")
    n_sessions = len(by_sess)

    gate_hits = []
    empty_blocks = 0
    fallback_n = 0
    for sid, rows in by_sess.items():
        for i, r in enumerate(rows):
            if r.get("role") != "user":
                continue
            q = str(r.get("content") or "").strip()
            if not q:
                continue
            if not esi.wants_recall(q):
                continue
            win = rows[max(0, i + 1 - MAX_MESSAGES): i + 1]
            past = [x for x in win if int(x.get("seq") or 0) < int(r.get("seq") or 0)]
            rec = {"session_id": sid, "seq": int(r.get("seq") or 0), "time": r.get("time"),
                   "query": q, "n_past": len(past), "n_events": 0, "n_got": 0,
                   "block": "", "got": [], "fallback": False, "max_score": 0.0}
            if len(win) >= 4 and len(past) >= 3:
                events = es.segment_events(past, max_messages=MAX_MESSAGES, gap_minutes=30)
                # K277：与线上一致，名字/称呼问法扩词后检索（审计记录扩词后 query）
                q_exp = esi.expand_query(q)
                rec["query_expanded"] = q_exp
                got = es.retrieve_events(events, q_exp, top=TOP, max_chars=MAX_CHARS, fallback=False)
                # K275：与线上 build_block 同口径——整条落在最近对话窗口里的事件不再注入
                rec["boundary_seq"] = esi.recent_boundary_seq(past, now_ms=r.get("time"))
                if rec["boundary_seq"]:
                    got = [g for g in got if int(g.get("seq_start") or 0) < rec["boundary_seq"]]
                rec["n_events"] = len(events)
                rec["n_got"] = len(got)
                # K278：与线上 build_block 同口径——命中句不在摘要正文里时前置到行首
                lines = []
                for g in got:
                    _sm = str(g.get("summary") or "").strip()
                    _hit = str(g.get("hit_line") or "").strip()
                    _orig = _sm.split("（原话：", 1)[0].strip()
                    if _hit and _hit not in _orig and _orig:
                        _sm = f"{_hit}（{_orig}）"
                    if _sm:
                        lines.append(_sm)
                if lines:
                    rec["block"] = esi.HEADER + "\n" + "\n".join("- " + x for x in lines) + "\n" + esi.FOOTER
                for g in got:
                    rec["got"].append({
                        "score": g.get("_score"), "fallback": bool(g.get("_fallback")),
                        "summary": str(g.get("summary") or ""),
                        "hit_line": str(g.get("hit_line") or ""),
                        "seq_start": g.get("seq_start"), "seq_end": g.get("seq_end"),
                        "message_count": g.get("message_count"),
                    })
                if got:
                    rec["max_score"] = max(float(g.get("_score") or 0) for g in got)
                    rec["fallback"] = all(bool(g.get("_fallback")) for g in got)
                if rec["block"]:
                    # 机器可算的粗对齐信号：query 与 top1 摘要的 2-gram / 单字重合（不做结论）
                    top1 = got[0] if got else {}
                    qg, tg = _grams(q), _grams(str(top1.get("summary") or ""))
                    qset = set(q)
                    tset = set(str(top1.get("summary") or ""))
                    rec["overlap2"] = len(qg & tg)
                    rec["overlap_char"] = len(qset & tset)
            if not rec["block"]:
                empty_blocks += 1
            if rec.get("fallback"):
                fallback_n += 1
            gate_hits.append(rec)

    scores = sorted([h.get("max_score") or 0 for h in gate_hits if h.get("block")])
    out = {
        "kind": "d4_real_gate_audit", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "real_db": str(REAL), "real_db_sha256": real_sha, "copy_sha256": copy_sha,
        "db_unchanged_by_copy": real_sha == copy_sha,
        "corpus": {"normal_messages": n_msgs, "user_messages": n_user, "sessions": n_sessions},
        "params": {"top": TOP, "max_chars": MAX_CHARS, "max_messages": MAX_MESSAGES,
                   "gap_minutes": 30, "fallback": False},
        "gate": {
            "passed": len(gate_hits),
            "rate_of_user_msgs": round(len(gate_hits) / max(1, n_user), 4),
            "blocks_nonempty": len(gate_hits) - empty_blocks,
            "empty_blocks": empty_blocks,
            "fallback_blocks": fallback_n,
            "max_score_p50": scores[len(scores) // 2] if scores else None,
            "max_score_max": max(scores) if scores else None,
        },
        "by_session_top": Counter([h["session_id"] for h in gate_hits]).most_common(10),
        "rows": gate_hits,
    }
    p = ROOT / "eval" / "m2_prep" / f"d4_real_gate_audit_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    # 控制台给人工抽看用
    for h in gate_hits:
        print("-" * 8, h["seq"], "|", h["query"][:60], "|| n_events", h["n_events"], "n_got", h["n_got"],
              "score", h["max_score"], "fb", h["fallback"], "| ov2", h.get("overlap2"), "ovc", h.get("overlap_char"))
        for g in h["got"]:
            print("     ->", g.get("score"), "|", g["summary"][:110])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())