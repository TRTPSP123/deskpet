# -*- coding: utf-8 -*-
"""D4 真实库副本对照（0 LLM，只读副本）：事件分段摘要 vs 现有两条线上召回。

评测口径（可复核，不靠人工标注）：
- 从真实库副本取最近 N 条正常消息，按「会话 + 30 分钟间隔」切事件；
- 每个含 ≥2 条用户消息的事件，用事件内高频内容 2-gram 拼一句**自然提问**
  （例如「之前聊到搬家那件事，最后是怎么定的？」），避免直接复制原句；
- 命中判据 = 召回内容里出现了该事件范围内的内容（按 seq 落在
  [seq_start, seq_end] 内判定，事件同一性召回）。

三条召回臂（同一 220 字预算）：
- episodes：现有 `retrieve.recall_episodes`（LLM 抽取的高显著事件）
- fts：现有 `retrieve.fts_search` + 消息窗口（线上另一条召回路径）
- event_seg：`app.memory.event_seg` 的边界摘要检索（影子）

严格只读真实库：先复制 db + -wal + -shm 到临时目录，所有读写只在副本上。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REAL = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
RECENT_MESSAGES = 20000
GAP_MINUTES = 30
CHAR_BUDGET = 220
TOP = 3

STOP_GRAMS = {
    "之前", "聊到", "那件", "件事", "最后", "怎么", "定的", "我们", "你们", "他们",
    "这个", "那个", "什么", "可以", "因为", "所以", "但是", "如果", "现在", "已经",
    "还有", "就是", "不是", "没有", "一个", "一下", "觉得", "感觉", "可能", "应该",
    "还是", "然后", "真的", "有点", "一直", "其实", "应该", "知道", "看到", "好的",
}


def _copy_db(dst_dir: Path) -> Path:
    dst = dst_dir / "deskpet.db"
    shutil.copy2(REAL, dst)
    for suffix in ("-wal", "-shm"):
        side = REAL.with_name(REAL.name + suffix)
        if side.exists():
            shutil.copy2(side, dst_dir / (dst.name + suffix))
    return dst


def _grams(text: str) -> set[str]:
    t = "".join(ch for ch in (text or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(max(0, len(t) - 1))}


def _coverage(needle: str, hay: str) -> float:
    gn = {g for g in _grams(needle) if g not in STOP_GRAMS}
    if not gn:
        return 0.0
    return round(len(gn & _grams(hay)) / len(gn), 3)


def _tokens(text: str) -> int:
    from app.core import tokenizer
    return len([w for w in tokenizer.tokenize(text or "").split() if w.strip()])


def _topic_words(msgs: list[dict], k: int = 2) -> list[str]:
    """用分词取实词当检索线索（不用 2-gram 碎片，避免「你最嗯还」这种噪声）。"""
    from app.core import tokenizer
    freq: dict[str, int] = {}
    for m in msgs:
        for w in tokenizer.tokenize(m.get("content") or "").split():
            w = w.strip()
            if len(w) < 2 or w in STOP_GRAMS or w.isdigit():
                continue
            if all(ch in "，。！？、；：“”‘’（）…—的了呢吧啊嘛呀嗯哦" for ch in w):
                continue
            freq[w] = freq.get(w, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    return [w for w, _ in ranked[:k]]


def build_events(rows: list[dict]) -> list[dict]:
    events, cur, prev = [], [], None
    gap_ms = GAP_MINUTES * 60 * 1000
    for m in rows:
        new = prev is None or m["session_id"] != prev["session_id"] or \
            int(m["time"] or 0) - int(prev["time"] or 0) >= gap_ms
        if new and cur:
            events.append(cur)
            cur = []
        cur.append(m)
        prev = m
    if cur:
        events.append(cur)
    out = []
    for i, msgs in enumerate(events):
        out.append({
            "id": f"rev-{i + 1:03d}", "session_id": msgs[0]["session_id"],
            "seq_start": int(msgs[0]["seq"]), "seq_end": int(msgs[-1]["seq"]),
            "users": [m for m in msgs if m["role"] == "user"], "all": msgs,
        })
    return out


def main() -> int:
    from app.memory import event_seg as es

    tmp = Path(tempfile.mkdtemp(prefix="dp-d4-real-"))
    src_sha = hashlib.sha256(REAL.read_bytes()).hexdigest().upper()
    copy_path = _copy_db(tmp)

    con = sqlite3.connect(str(copy_path))
    con.row_factory = sqlite3.Row
    stats = {
        "messages_normal": con.execute("SELECT COUNT(*) FROM messages WHERE status='normal'").fetchone()[0],
        "sessions": con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
        "active_episodes": con.execute("SELECT COUNT(*) FROM episodes WHERE status='active'").fetchone()[0],
    }
    rows = [dict(r) for r in con.execute(
        "SELECT id, session_id, seq, role, content, time FROM messages "
        "WHERE status='normal' ORDER BY time DESC LIMIT ?", (RECENT_MESSAGES,)).fetchall()]
    rows.sort(key=lambda m: (int(m["time"] or 0), int(m["seq"] or 0)))
    con.close()

    events = build_events(rows)
    # 只保留有实质内容的事件：≥3 轮用户发言且总字数 ≥80，避免碎片事件
    usable = [e for e in events
              if len(e["users"]) >= 3 and sum(len(m.get("content") or "") for m in e["all"]) >= 80]

    from app import config as config_mod
    from app import db
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
    config_mod.config.data_dir = tmp
    config_mod.config.db_path = copy_path
    db._inited = False
    try:
        from app.memory import retrieve as rt
        conn = db.get_conn()

        def seq_of(mid: str) -> int:
            if not mid:
                return -1
            r = conn.execute("SELECT seq FROM messages WHERE id=?", (mid,)).fetchone()
            return int(r["seq"]) if r else -1

        results = []
        seen: set[str] = set()
        for e in usable:
            # 探针取事件最后一条用户消息里的实词（模拟“隔了一阵又提起那件事”）
            tail = e["users"][-1]
            words = _topic_words([tail])
            if len(words) < 2:
                continue
            probe = f"之前聊到{words[0]}和{words[1]}的事，后来是怎么定的？"
            if probe in seen:
                continue
            seen.add(probe)
            probe_seq = int(tail["seq"])
            # 真值 = 该事件内探针之前的更早内容（这才是“记住过去”，排除回声）
            lo, hi = e["seq_start"], probe_seq - 1
            if hi < lo:
                continue

            # 臂 1：现有 episodes
            eps = rt.recall_episodes(e["session_id"], probe, top=5, depth="shallow")
            ep_seqs = [seq_of(i.get("source_ids") or "") for i in eps]
            ep_ctx = "；".join((i.get("what") or "") for i in eps)[:CHAR_BUDGET]
            ep_hit = any(lo <= s <= hi for s in ep_seqs)

            # 臂 2：现有消息 FTS + 窗口
            hits = rt.fts_search(e["session_id"], probe, top=TOP)
            ft_seqs = [int(h["seq"]) for h in hits]
            ft_ctx = "；".join((h.get("content") or "")[:60] for h in hits)[:CHAR_BUDGET]
            ft_hit = any(lo <= s <= hi for s in ft_seqs)

            # 臂 3：事件分段摘要（不含探针式复制，只是整事件摘要）
            ev_list = []
            for x in events:
                info = es.summarize_event(x["all"])
                ev_list.append({"id": x["id"], "seq_start": x["seq_start"],
                                "seq_end": x["seq_end"], "summary": info["summary"],
                                "keywords": info["keywords"]})
            got = es.retrieve_events(ev_list, probe, top=TOP, max_chars=CHAR_BUDGET)
            ev_ctx = "；".join((g.get("summary") or "") for g in got)[:CHAR_BUDGET]
            ev_hit = any(lo <= g["seq_start"] <= hi or lo <= g["seq_end"] <= hi for g in got)

            results.append({
                "event": e["id"], "session": e["session_id"][:12], "seq_range": [lo, hi],
                "probe": probe, "user_turns": len(e["users"]),
                "episodes": {"items": len(eps), "seqs": ep_seqs, "chars": len(ep_ctx),
                             "tokens": _tokens(ep_ctx),
                             "coverage": _coverage(probe, ep_ctx), "hit": bool(ep_hit)},
                "fts": {"items": len(hits), "seqs": ft_seqs, "chars": len(ft_ctx),
                        "tokens": _tokens(ft_ctx),
                        "coverage": _coverage(probe, ft_ctx), "hit": bool(ft_hit)},
                "event_seg": {"items": len(got), "ids": [g["id"] for g in got],
                              "chars": len(ev_ctx), "tokens": _tokens(ev_ctx),
                              "coverage": _coverage(probe, ev_ctx), "hit": bool(ev_hit)},
            })
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False

    n = len(results)
    def rate(k: str) -> float:
        return round(sum(1 for r in results if r[k]["hit"]) / n, 4) if n else 0.0
    def tok(k: str) -> int:
        return sum(r[k]["tokens"] for r in results)

    report = {
        "kind": "d4_event_seg_real",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "real db copy (read-only); live file untouched",
        "real_db_sha256": src_sha,
        "real_db": stats,
        "scope": {"recent_messages": RECENT_MESSAGES, "gap_minutes": GAP_MINUTES,
                  "char_budget": CHAR_BUDGET, "top": TOP},
        "segmentation": {"events": len(events), "usable_events": len(usable), "probes": n},
        "aggregate": {
            "total": n,
            "episodes_hit_rate": rate("episodes"), "fts_hit_rate": rate("fts"),
            "event_seg_hit_rate": rate("event_seg"),
            "episodes_tokens": tok("episodes"), "fts_tokens": tok("fts"),
            "event_seg_tokens": tok("event_seg"),
        },
        "probes": results,
    }
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_event_seg_real_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({"real_db": stats, "segmentation": report["segmentation"],
                      "aggregate": report["aggregate"], "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
