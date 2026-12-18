# -*- coding: utf-8 -*-
"""D4 事件分段记忆影子对照（0 LLM，离线，不改线上）。

构造 200 条消息 / 20 个事件 / 20 条跨轮因果探针：
- baseline：现有 episodes 单条高显著消息抽取 + `retrieve.recall_episodes`
- event_seg：`app.memory.event_seg` 按边界切事件 + 关键句摘要检索
对比跨轮因果探针命中率与上下文 token；胜出才考虑上线。
"""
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


@contextmanager
def temp_db(prefix: str = "dp-d4-"):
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


SCENARIOS = [
    ("周末短途旅行", "青柠方案", "山茶方案", "转两次车", "周末只有一天假"),
    ("换电脑", "星尘本", "岩松本", "太重了", "每天要背着通勤"),
    ("租房", "河畔公寓", "梧桐小院", "离地铁太远", "早上八点要到公司"),
    ("买相机", "晨雾相机", "松影相机", "镜头太贵", "这个月预算卡得紧"),
    ("学乐器", "口风琴", "尤克里里", "要练很久", "每天只有半小时"),
    ("装修", "冷白方案", "暖木方案", "工期太长", "月底要搬进去"),
    ("办健身卡", "铁塔健身房", "街角工作室", "年卡太贵", "不想一次压太多钱"),
    ("选花", "白桔梗", "洋甘菊", "花期太短", "想放客厅久一点"),
    ("跑马拉松", "全马", "半马", "训练量太大", "膝盖还在恢复"),
    ("做生日蛋糕", "抹茶千层", "草莓戚风", "步骤太多", "周末只剩一下午"),
    ("换手机套餐", "畅游套餐", "轻省套餐", "流量用不完", "平时都在连无线网"),
    ("养绿植", "琴叶榕", "龟背竹", "太怕晒", "阳台下午西晒厉害"),
    ("报课程", "夜校插画", "周末陶艺", "通勤太远", "下班已经没力气"),
    ("选咖啡馆", "转角咖啡", "巷口小馆", "排队太久", "午休只有四十分钟"),
    ("换背包", "登山包", "通勤包", "容量不顺手", "每天带饭盒和电脑"),
    ("做年度相册", "精装册", "线装册", "改版太麻烦", "想边做边调整"),
    ("种菜", "番茄", "小葱", "招虫太多", "不想打农药"),
    ("选桌灯", "悬浮灯", "夹子灯", "占地方", "桌面已经很小"),
    ("计划合唱", "快歌", "慢歌", "调太高", "大家都没练过声"),
    ("学游泳", "自由泳", "蛙泳", "换气太难", "想先把水性练稳"),
]

MARKERS = ["对了，", "还有件事，", "换个话题，", "不说这个了，", "还有个事，", "说回我自己的事，"]


def build_corpus() -> tuple[list[dict], list[dict], list[dict]]:
    """生成 200 条消息、每事件 10 条、20 条因果探针。"""
    msgs: list[dict] = []
    probes: list[dict] = []
    events_gt: list[dict] = []
    base_ms = int(datetime(2026, 12, 18, 9, 0).timestamp() * 1000)
    seq = 0
    for i, (plan, b, c, why, detail) in enumerate(SCENARIOS):
        direct = i < 6  # 前 6 个事件在单条显著消息里保留了被否选项名 → baseline 可答
        t0 = base_ms + i * 3 * 3600 * 1000
        marker = MARKERS[i % len(MARKERS)]
        turns = [
            ("user", f"{marker}我在琢磨{plan}，在对比{b}和{c}，还没定。"),
            ("assistant", "听起来两个各有取舍，你更在意哪一点？"),
            ("user", (f"先排除{b}吧，因为{why}，我更倾向{c}。" if direct
                      else f"{b}要{why}，我有点犹豫，时间不一定够。")),
            ("assistant", "那确实要多留点时间，别太赶。"),
            ("user", (f"嗯，那就定{c}，{why}这个坎过不去。" if direct
                      else f"决定了，不选要{why}那个，还是选另一个吧。")),
            ("assistant", "好，那就按你更顺手的来。"),
            ("user", f"主要也是{detail}，不想把时间都耗进去。"),
            ("assistant", "明白，省下来的时间还能好好休息。"),
            ("user", f"那就这么定{c}，预算也别超。"),
            ("assistant", "记下了，按你说的准备。"),
        ]
        ev_msgs = []
        for j, (role, content) in enumerate(turns):
            seq += 1
            m = {"seq": seq, "role": role, "content": content,
                 "time": t0 + j * 60 * 1000}
            ev_msgs.append(m)
            msgs.append(m)
        # 探针：问被否方案与原因 + 最终选择
        probes.append({
            "id": f"P{i + 1:02d}", "plan": plan,
            "query": f"之前那个{plan}的事，为什么否掉{b}，最后选了哪个？",
            "expected": {"rejected": b, "reason": why, "final": c},
            "event_seq_range": [ev_msgs[0]["seq"], ev_msgs[-1]["seq"]],
            "direct_anchor": direct,
        })
        events_gt.append({"plan": plan, "rejected": b, "final": c, "why": why,
                          "seq_start": ev_msgs[0]["seq"], "seq_end": ev_msgs[-1]["seq"]})
    return msgs, probes, events_gt


def _salient(content: str) -> bool:
    """模拟现有“单条高显著消息立事件”的抽取口径：决策句进 episodes，铺垫/犹豫句不进。"""
    return any(c in content for c in ("决定", "定了", "就定", "排除", "不选", "那就这么定"))


def _seed_db(msgs: list[dict], sid: str) -> dict:
    from app import db
    from app.memory import store, tags
    conn = db.get_conn()
    store.create_session(sid)
    conn.execute("UPDATE sessions SET relationship_stage='close' WHERE id=?", (sid,))
    conn.commit()
    id_map = {}
    for m in msgs:
        r = store.save_message(sid, m["role"], m["content"],
                               client_msg_id=f"c-{m['seq']}-{uuid.uuid4().hex[:6]}")
        id_map[m["seq"]] = r["message_id"]
        conn.execute("UPDATE messages SET time=? WHERE id=?", (m["time"], r["message_id"]))
    # 仅单条高显著消息立 episode（不经 LLM，直接按现有 episodes 表结构写入）
    ep_ids = []
    for m in msgs:
        if m["role"] != "user" or not _salient(m["content"]):
            continue
        tag = tags.tag_of(m["content"])
        eid = "ep-" + uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, "
            "tag, created_at, confidence, zone, status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (eid, sid, "user", m["time"], m["content"], id_map[m["seq"]], 0.85, tag,
             m["time"], 0.9, "hot", "active"))
        try:
            conn.execute("INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
                         (db.fts_text(m["content"], tag), eid))
        except Exception:
            pass
        ep_ids.append(eid)
    conn.commit()
    return {"message_ids": id_map, "episode_ids": ep_ids}


def _tok_tokens(text: str) -> int:
    from app.core import tokenizer
    return len([w for w in tokenizer.tokenize(text or "").split() if w.strip()])


def _hits(ctx: str, expected: dict) -> dict:
    return {k: (v in (ctx or "")) for k, v in expected.items()}


def run() -> dict:
    from app import db
    from app.memory import event_seg as es
    from app.memory import retrieve as rt

    msgs, probes, gt = build_corpus()
    with temp_db("dp-d4-"):
        sid = "s-d4"
        seeded = _seed_db(msgs, sid)
        conn = db.get_conn()
        rows = [dict(r) for r in conn.execute(
            "SELECT seq, role, content, time FROM messages WHERE session_id=? AND status='normal' "
            "ORDER BY seq ASC", (sid,)).fetchall()]
        events = es.segment_events(rows, max_messages=200, gap_minutes=30)
        ev_by_range = {e["seq_start"]: e for e in events}
        probe_rows = []
        for p in probes:
            # baseline：现有 episodes 检索
            base_items = rt.recall_episodes(sid, p["query"], top=5, depth="shallow")
            base_ctx = "；".join((x.get("what") or "") for x in base_items)[:220]
            base_hits = _hits(base_ctx, p["expected"])
            # event_seg：事件边界摘要检索（只取最相关的 1 个事件，保持上下文精简）
            ev_ctx, ev_items = es.build_context(events, p["query"], top=1, max_chars=180)
            ev_hits = _hits(ev_ctx, p["expected"])
            probe_rows.append({
                "id": p["id"], "plan": p["plan"], "query": p["query"],
                "expected": p["expected"], "direct_anchor": p["direct_anchor"],
                "baseline": {
                    "context": base_ctx, "chars": len(base_ctx),
                    "tokens": _tok_tokens(base_ctx),
                    "episode_count": len(base_items),
                    "hits": base_hits, "passed": all(base_hits.values()),
                },
                "event_seg": {
                    "context": ev_ctx, "chars": len(ev_ctx),
                    "tokens": _tok_tokens(ev_ctx),
                    "event_count": len(ev_items),
                    "event_ids": [e["id"] for e in ev_items],
                    "hits": ev_hits, "passed": all(ev_hits.values()),
                },
            })
        base_acc = sum(1 for r in probe_rows if r["baseline"]["passed"])
        ev_acc = sum(1 for r in probe_rows if r["event_seg"]["passed"])
        base_tokens = sum(r["baseline"]["tokens"] for r in probe_rows)
        ev_tokens = sum(r["event_seg"]["tokens"] for r in probe_rows)
        base_chars = sum(r["baseline"]["chars"] for r in probe_rows)
        ev_chars = sum(r["event_seg"]["chars"] for r in probe_rows)
        # 事件边界与真值对齐：20 个事件各含 10 条消息、2 个 seq 范围一致
        seg_ok = len(events) == 20 and all(
            e["seq_start"] == g["seq_start"] and e["seq_end"] == g["seq_end"]
            for e, g in zip(events, gt))
        # 去掉时间间隔（把 gap 调到 30 天），仅靠显式话题切换标记也应切出 20 个事件
        marker_events = es.segment_events(rows, max_messages=200, gap_minutes=60 * 24 * 30)
        marker_ok = len(marker_events) == 20 and all(
            e["seq_start"] == g["seq_start"] and e["seq_end"] == g["seq_end"]
            for e, g in zip(marker_events, gt))
        # 只读影子：确认线上 episode 表未被事件分段改动
        ep_count = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        result = {
            "ts": int(time.time()),
            "corpus": {"messages": len(msgs), "events_gt": len(gt),
                       "baseline_episodes": len(seeded["episode_ids"]),
                       "online_episode_rows_unchanged": ep_count == len(seeded["episode_ids"])},
            "segmentation": {
                "event_count": len(events),
                "aligned_with_gt": seg_ok,
                "marker_only_event_count": len(marker_events),
                "marker_only_aligned": marker_ok,
                "boundary_reasons": {r: sum(1 for e in events if e["boundary_reason"] == r)
                                     for r in sorted({e["boundary_reason"] for e in events})},
                "avg_messages_per_event": round(len(rows) / max(1, len(events)), 2),
            },
            "aggregate": {
                "baseline_passed": base_acc, "event_seg_passed": ev_acc,
                "total": len(probes),
                "baseline_accuracy": round(base_acc / len(probes), 4),
                "event_seg_accuracy": round(ev_acc / len(probes), 4),
                "baseline_tokens_total": base_tokens, "event_seg_tokens_total": ev_tokens,
                "token_delta": ev_tokens - base_tokens,
                "baseline_avg_tokens": round(base_tokens / len(probes), 2),
                "event_seg_avg_tokens": round(ev_tokens / len(probes), 2),
                "baseline_chars_total": base_chars, "event_seg_chars_total": ev_chars,
                "char_delta": ev_chars - base_chars,
                "direct_anchor_baseline_passed": sum(
                    1 for r in probe_rows if r["direct_anchor"] and r["baseline"]["passed"]),
                "direct_anchor_event_passed": sum(
                    1 for r in probe_rows if r["direct_anchor"] and r["event_seg"]["passed"]),
            },
            "probes": probe_rows,
        }
        result["verdict"] = bool(
            seg_ok and marker_ok and ev_acc > base_acc and ev_tokens <= base_tokens
            and result["corpus"]["online_episode_rows_unchanged"])
        result["verdict_reasons"] = {
            "segmentation_aligned": seg_ok,
            "marker_only_aligned": marker_ok,
            "accuracy_improved": ev_acc > base_acc,
            "tokens_not_increased": ev_tokens <= base_tokens,
            "online_episodes_untouched": result["corpus"]["online_episode_rows_unchanged"],
        }
        return result


def main() -> int:
    out = run()
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = outdir / f"d4_event_seg_{ts}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2)
    path.write_text(raw, encoding="utf-8")
    print(json.dumps({
        "verdict": "pass" if out["verdict"] else "fail",
        "aggregate": out["aggregate"],
        "segmentation": out["segmentation"],
        "corpus": out["corpus"],
        "verdict_reasons": out["verdict_reasons"],
        "report": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest().upper(),
    }, ensure_ascii=False))
    return 0 if out["verdict"] else 1


if __name__ == "__main__":
    raise SystemExit(main())