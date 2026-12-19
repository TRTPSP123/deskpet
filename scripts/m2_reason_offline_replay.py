"""K298：用真实正常对话离线生成「新鲜事件 + 影子样本」（不写真实库、不计入 P3 线上天数）。

做四件事：
1. 只读备份真实 deskpet.db 到 eval/m2_proactive/offline/replay_K298/（源库 SHA 前后不变）；
2. 在副本上复用既有确定性规则 `scripts/backfill_episodes.py`，从真实 user 对话回填事件；
3. 以「事件发生时刻 + 10 分钟」作为回放时钟（不是伪造当前时间写真实库），
   对每个新鲜事件生成结构化由头卡 + 确定性文本 + guard + decision_gate 影子审计；
4. 落盘 JSON / JSONL 影子样本，供后续标注与校准使用。

明确标注：OFFLINE_REPLAY，非线上 7 天影子，不可用于 P3 准入。

用法：python scripts/m2_reason_offline_replay.py [--tag K298_1] [--max-pos 60] [--max-neg 20]
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 离线合成「正常对话」场景（写入隔离副本，绝不写真实库；仅用于由头层/闸门回归，不计 P3）
SYNTHETIC_SCENARIOS = [
    ("我下周三要去医院复查牙齿", "身体", 0),
    ("我周六约了朋友去爬大蜀山", "出行", 1),
    ("我下个月准备换一份工作", "工作", 1),
    ("我最近在准备教师资格证考试", "学习", 1),
    ("我昨天刚把新家的窗帘装好", "住处", 0),
    ("我打算这周末去把驾照考了", "学习", 1),
    ("我家小猫这两天有点打喷嚏", "宠物", 0),
    ("我周五要交一份很重要的项目报告", "工作", 0),
    ("我准备攒钱明年买一台新电脑", "购物", 1),
    ("我上周去看了那部新上映的电影", "影视", 0),
    ("我妈让我过年回家相亲", "家庭", 1),
    ("我明天早上要去体检", "身体", 0),
    ("我刚报了一个周末的游泳班", "学习", 1),
    ("我最近在整理以前的老照片", "生活", 0),
    ("我下周要搬到一个离公司更近的地方", "住处", 1),
    ("我昨天晚上开始学做番茄炒蛋", "生活", 0),
    ("我准备给爸爸买一件生日礼物", "家庭", 1),
    ("我下个月要去办护照", "出行", 1),
    ("我昨天把拖了很久的论文改完了", "学习", 0),
    ("我打算周末去逛一个手作市集", "生活", 1),
    ("我同事下周要离职了", "工作", 0),
    ("我最近在练晚上十一点前睡觉", "身体", 1),
    ("我准备把阳台改成一个小书桌角", "住处", 1),
    ("我上周把用了很久的旧手机修好了", "生活", 0),
    ("我明天要去看一套出租房", "住处", 0),
    ("我报名了下个月的跑步活动", "身体", 1),
    ("我最近在追一部讲医生的纪录片", "影视", 0),
    ("我想学着自己做一顿年夜饭", "生活", 1),
    ("我昨天整理完了下季度的计划", "工作", 0),
    ("我下周要陪我妈去医院拿检查结果", "家庭", 0),
]


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest().upper()


def _copy_db_ro(src: Path, dst: Path) -> None:
    if dst.exists():
        dst.unlink()
    a = sqlite3.connect("file:" + str(src).replace("\\", "/") + "?mode=ro", uri=True, timeout=5.0)
    b = sqlite3.connect(str(dst))
    try:
        a.backup(b)
    finally:
        b.close()
        a.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.environ.get("APPDATA", ""), "DeskPet", "data", "deskpet.db"))
    ap.add_argument("--outdir", default=str(ROOT / "eval" / "m2_proactive" / "offline" / "replay_K298"))
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    ap.add_argument("--max-pos", type=int, default=60)
    ap.add_argument("--max-neg", type=int, default=20)
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()

    src = Path(a.db)
    if not src.exists():
        print("DB_NOT_FOUND", src)
        return 2
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    copy_db = outdir / "deskpet.db"
    src_sha_before = _sha(src)
    _copy_db_ro(src, copy_db)
    src_sha_after_copy = _sha(src)
    copy_sha_before = _sha(copy_db)

    # 在副本上回填事件（复用既有规则，0 LLM）
    from app.config import config as cfg
    cfg.data_dir = copy_db.parent
    cfg.db_path = copy_db
    import importlib.util
    spec = importlib.util.spec_from_file_location("backfill_episodes_mod", str(ROOT / "scripts" / "backfill_episodes.py"))
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)  # type: ignore[union-attr]

    # 记录回填前已有 msg: 事件，便于统计本次新增
    pre = sqlite3.connect(str(copy_db))
    pre.row_factory = sqlite3.Row
    pre_msg_ids = {r["id"] for r in pre.execute("SELECT id FROM episodes WHERE source_ids LIKE 'msg:%'")}
    pre_total = pre.execute("SELECT COUNT(*) c FROM episodes WHERE status='active'").fetchone()["c"]
    pre.close()

    rc = bf.main(["--db", str(copy_db), "--apply", "--days", str(a.days), "--limit", "300"])
    if rc != 0:
        print("BACKFILL_FAILED", rc)
        return rc

    # 切回副本配置（backfill 已设置同一路径）
    from app import db
    from app.tasks import proactive_reason as PR
    from app.tasks import proactive_guard as PG
    from app.tasks import decision_gate as DG
    conn = db.get_conn()
    conn.row_factory = sqlite3.Row
    post_msg = conn.execute(
        "SELECT id, session_id, what, when_time, tag, unfinished, salience, confidence, source_ids "
        "FROM episodes WHERE source_ids LIKE 'msg:%' AND status='active' ORDER BY when_time ASC").fetchall()
    new_rows = [r for r in post_msg if r["id"] not in pre_msg_ids]
    all_active_now = conn.execute("SELECT COUNT(*) c FROM episodes WHERE status='active'").fetchone()["c"]

    samples = []
    used_times: dict[str, list[int]] = collections.defaultdict(list)
    pos_rows = (new_rows or list(post_msg))[: max(0, a.max_pos)]
    for r in pos_rows:
        sid = r["session_id"] or ""
        when = int(r["when_time"] or 0)
        if not sid or when <= 0:
            continue
        replay_ms = when + 10 * 60 * 1000
        # 候选卡必须在回放时钟下能取到同一事件（新鲜、具体）
        cards = PR.episode_cards(conn, sid, replay_ms, limit=5)
        card = next((c for c in cards if c.get("source_id") == r["id"]), None)
        if not card:
            continue
        text = PR.render(card, "new_topic")
        gv = PG.validate(text)
        feats = DG.features_from_db(conn, sid, "new_topic", text, replay_ms, candidate=card)
        gate = DG.evaluate(feats)
        rec = DG.log_shadow_fire(conn, sid, "new_topic", text, replay_ms, candidate=card)
        samples.append({
            "sample_id": f"pos-{len(samples)+1:03d}", "kind": "positive",
            "source": "OFFLINE_REPLAY_REAL_MESSAGES", "synthetic_replay": True,
            "session_id": sid, "replay_at": _dt.datetime.fromtimestamp(replay_ms / 1000).isoformat(timespec="seconds"),
            "rule_type": "new_topic", "event": {"id": r["id"], "what": r["what"], "when_time": when,
                                                 "tag": r["tag"], "unfinished": int(r["unfinished"] or 0)},
            "candidate": PR.compact(card), "rendered_text": text,
            "guard": gv, "gate": {"allow": bool(gate.get("allow")), "score": gate.get("score"),
                                   "reasons": gate.get("reasons"), "reason": gate.get("reason")},
            "audit_id": rec.get("audit_id"),
        })
        used_times[sid].append(replay_ms)

    # 合成正常对话样本（隔离副本里的新会话；不写真实库；单独标 source）
    from app.memory import store as _store
    base_ms = int(time.time() * 1000) - 2 * 3600 * 1000
    syn_pos = 0
    for i, (text, tag, unfinished) in enumerate(SYNTHETIC_SCENARIOS):
        sid = f"offline-syn-{i+1:02d}"
        _store.create_session(sid)
        msg_ms = base_ms - i * 1000
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
            (f"{sid}-u1", sid, "user", text, msg_ms, "normal", 1))
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,time,status,seq) VALUES(?,?,?,?,?,?,?)",
            (f"{sid}-a1", sid, "assistant", "记下了，到那天我会留意的。", msg_ms + 5000, "normal", 2))
        conn.execute(
            "INSERT INTO episodes(id,session_id,who,when_time,what,unfinished,salience,confidence,tag,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"{sid}-ep", sid, "user", msg_ms, text, int(unfinished or 0), 0.8, 0.9, tag, msg_ms))
        conn.commit()
        replay_ms = msg_ms + 10 * 60 * 1000
        card = PR.best_for(conn, sid, "new_topic", replay_ms)
        if not card:
            continue
        rt = "new_topic"
        text_out = PR.render(card, rt)
        gv = PG.validate(text_out)
        feats = DG.features_from_db(conn, sid, rt, text_out, replay_ms, candidate=card)
        gate = DG.evaluate(feats)
        rec = DG.log_shadow_fire(conn, sid, rt, text_out, replay_ms, candidate=card)
        samples.append({
            "sample_id": f"syn-{syn_pos+1:03d}", "kind": "synthetic_positive",
            "source": "SYNTHETIC_NORMAL_CONVERSATION", "synthetic_replay": True,
            "session_id": sid, "replay_at": _dt.datetime.fromtimestamp(replay_ms / 1000).isoformat(timespec="seconds"),
            "rule_type": rt, "event": {"id": f"{sid}-ep", "what": text, "when_time": msg_ms,
                                        "tag": tag, "unfinished": int(unfinished or 0)},
            "candidate": PR.compact(card), "rendered_text": text_out,
            "guard": gv, "gate": {"allow": bool(gate.get("allow")), "score": gate.get("score"),
                                   "reasons": gate.get("reasons"), "reason": gate.get("reason")},
            "audit_id": rec.get("audit_id"),
        })
        syn_pos += 1

    # 负样本：真实普通对话里没有新鲜具体由头的消息（问候/短句/无事件会话）
    greeting_like = ("在吗", "你好", "嗨", "早上好", "晚安", "哈喽", "在不在", "聊会儿", "干嘛呢")
    cand_msgs = conn.execute(
        "SELECT id, session_id, content, time FROM messages WHERE role='user' AND status='normal' "
        "AND content!='' AND time>=? ORDER BY time DESC LIMIT 2000",
        (int(time.time() * 1000) - a.days * 86400000,)).fetchall()
    neg_n = 0
    for m in cand_msgs:
        if neg_n >= a.max_neg:
            break
        txt = (m["content"] or "").strip()
        if not (len(txt) <= 8 or any(g in txt for g in greeting_like)):
            continue
        sid = m["session_id"] or ""
        when = int(m["time"] or 0)
        replay_ms = when + 10 * 60 * 1000
        card = PR.best_for(conn, sid, "new_topic", replay_ms)
        if card is not None:
            continue
        miss = PR.missing_card()
        rec = DG.log_shadow_fire(conn, sid, "new_topic", "", replay_ms, candidate=miss)
        samples.append({
            "sample_id": f"neg-{sum(1 for s in samples if s['kind']=='negative')+1:03d}",
            "kind": "negative", "source": "OFFLINE_REPLAY_REAL_MESSAGES", "synthetic_replay": True,
            "session_id": sid, "replay_at": _dt.datetime.fromtimestamp(replay_ms / 1000).isoformat(timespec="seconds"),
            "rule_type": "new_topic", "event": {"id": m["id"], "what": txt[:60], "when_time": when},
            "candidate": PR.compact(miss), "rendered_text": "",
            "guard": {"ok": False, "blocked": False, "reasons": []},
            "gate": {"allow": False, "score": 0, "reasons": ["缺具体由头"], "reason": "缺具体由头"},
            "audit_id": rec.get("audit_id"),
        })
        neg_n += 1

    conn.commit()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    except Exception:
        pass
    post_sha = _sha(copy_db)
    src_sha_final = _sha(src)
    allow_n = sum(1 for s in samples if s["gate"].get("allow"))
    pos_n = sum(1 for s in samples if s["kind"] == "positive")
    neg_n_total = sum(1 for s in samples if s["kind"] == "negative")
    summary = {
        "tag": a.tag, "mode": "OFFLINE_REPLAY", "eligible_for_p3_online_days": False,
        "source_db": str(src), "source_sha256_before": src_sha_before,
        "source_sha256_after_copy": src_sha_after_copy, "source_sha256_final": src_sha_final,
        "source_unchanged": src_sha_before == src_sha_after_copy == src_sha_final,
        "copy_db": str(copy_db), "copy_sha256_before": copy_sha_before, "copy_sha256_after": post_sha,
        "backfill": {"days": a.days, "pre_active_episodes": pre_total,
                     "pre_msg_backfilled": len(pre_msg_ids), "post_active_episodes": all_active_now,
                     "post_msg_backfilled": len(post_msg), "new_msg_events": len(new_rows)},
        "samples": {"total": len(samples), "real_positive": pos_n, "synthetic_positive": syn_pos,
                    "negative": neg_n_total, "gate_allow": allow_n, "gate_block": len(samples) - allow_n},
        "reasons": dict(collections.Counter(
            (s["gate"].get("reasons") or ["none"])[0] for s in samples)),
        "note": "离线回放样本仅用于由头层与闸门回归/校准；真实线上影子天数仍以 2.1.28 运行时间为准，不代表 P3 通过。",
    }
    evdir = ROOT / "eval" / "m2_proactive" / "eval"
    evdir.mkdir(parents=True, exist_ok=True)
    out_json = evdir / f"offline_shadow_{a.tag}.json"
    out_json.write_text(json.dumps({"summary": summary, "samples": samples}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out_jsonl = outdir / f"offline_shadow_samples_{a.tag}.jsonl"
    with out_jsonl.open("w", encoding="utf-8") as f:
        for s in samples:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    print(json.dumps(summary, ensure_ascii=False))
    print("OUT_JSON", out_json, out_json.stat().st_size, _sha(out_json))
    print("OUT_JSONL", out_jsonl, out_jsonl.stat().st_size, _sha(out_jsonl))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())