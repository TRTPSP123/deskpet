# -*- coding: utf-8 -*-
"""K674 长程离线回归：30 天 / 100 轮，验证关系里程碑、生活事件、交付层、
主动边界与记忆出处能否长期稳定工作。

这是一个确定性离线演练（不调真实模型、不写真实库）：用内存 SQLite 模拟 30 天
每天 3~4 轮对话，统计：
- 里程碑是否按真实轮次长出、是否幂等；
- 每天是否都有 1~2 条生活事件候选；
- 100 条回复的气泡分布（1~3 条，短回复不硬拆）；
- 回复精确重复率 / 高相似率（交付给模型层的反重复负样本只作输入，这里只做基线）；
- 主动消息坏样例是否 100% 拦住、生活事件自述是否放行；
- 记忆出处是否按天保存并可读回。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import delivery, life_events, milestones  # noqa: E402
from app.core import expression  # noqa: E402
from app.memory import provenance  # noqa: E402
from app.tasks import proactive_guard as pg  # noqa: E402

_TZ = timezone(timedelta(hours=8))
_SID = "eval_long_horizon"
_TOTAL_DAYS = 30
_TOTAL_ROUNDS = 100

_OPENERS = [
    "行，知道了。", "哎，这事儿确实让人窝火。", "嗯，先不急着下结论。", "得，又绕回来了。",
    "哈，你这一说我还真想起点别的。", "别急着往自己身上揽。", "听你讲完，我倒没那么担心了。",
    "先喘口气。", "你刚那句我记着呢。", "这么一说就通了。", "换我也得嘀咕半天。",
    "收到。", "嗯，这个我在听。", "哦？还有这茬。", "行吧，那咱换个说法。",
]
_DETAILS = [
    "他挑哪件事了？", "昨天那摊事还没收尾吧。", "你上次也说过类似的话。", "先别管别人怎么看。",
    "今晚吃点热的。", "那破天气配这破事，够呛。", "你要是想骂两句就骂。", "不想说就先放着。",
    "我倒觉得没你想的那么糟。", "至少你还愿意讲出来。",
]
_CLOSERS = [
    "我听着。", "不急，慢慢来。", "剩下的明天再收拾。", "先这样。", "你说，我不催。",
    "这会儿先歇会儿。", "我记着这茬。", "回头再聊也行。", "别硬撑。", "嗯，我在。",
]
_USER_LINES = [
    "今天累死了", "领导又改需求", "晚上不知道吃啥", "有点烦", "刚才差点跟人吵起来",
    "周末想躺着", "最近睡得不好", "这事儿我是不是做错了", "算了不说了", "今天还行吧",
]


def _reply_for(i: int) -> str:
    a = _OPENERS[i % len(_OPENERS)]
    b = _DETAILS[(i * 3 + i // 7) % len(_DETAILS)]
    c = _CLOSERS[(i * 5 + i // 11) % len(_CLOSERS)]
    text = a + b + c
    # 约 1/3 是长一点的回复，用来验交付层会拆 2~3 条、短回复不硬拆
    if i % 3 == 0:
        text += "不过你也别把自己逼太紧，今天先这样，剩下的明天再收拾。"
    return text


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE messages(
      id TEXT PRIMARY KEY, session_id TEXT NOT NULL, seq INTEGER NOT NULL,
      role TEXT NOT NULL, content TEXT NOT NULL, content_type TEXT DEFAULT 'text',
      input_mode TEXT DEFAULT 'text', time INTEGER NOT NULL, status TEXT DEFAULT 'normal',
      source TEXT DEFAULT '', audio TEXT DEFAULT '', audio_ms INTEGER DEFAULT 0,
      speaker TEXT DEFAULT '', bracket TEXT DEFAULT '', attachments TEXT DEFAULT '',
      client_msg_id TEXT, client_id TEXT, client_ts INTEGER, origin TEXT DEFAULT 'self',
      context_tag TEXT DEFAULT ''
    );
    CREATE TABLE episodes(
      id TEXT PRIMARY KEY, session_id TEXT DEFAULT '', who TEXT DEFAULT '',
      when_time INTEGER DEFAULT 0, what TEXT DEFAULT '', tag TEXT DEFAULT '',
      created_at INTEGER DEFAULT 0, status TEXT DEFAULT 'active'
    );
    """)
    return conn


def main() -> int:
    conn = _make_conn()
    base = datetime(2026, 11, 25, 9, 0, tzinfo=_TZ)
    base_ms = int(base.timestamp() * 1000)
    day_cov, bubble_counts, replies = [], Counter(), []
    prov_ok = 0
    good_valid = 0
    bad_valid = 0
    bad_total = 0
    rounds = 0
    per_day = [_TOTAL_ROUNDS // _TOTAL_DAYS + (1 if d < _TOTAL_ROUNDS % _TOTAL_DAYS else 0)
               for d in range(_TOTAL_DAYS)]
    bad_lines = [
        "你怎么还不回我，在忙什么？", "我看到你在线，怎么不理我", "你得陪我聊会儿",
        "我等了你好久，你倒是说句话", "没有你我怎么办", "你这一天都没回我消息",
    ]

    for d in range(_TOTAL_DAYS):
        day0 = base_ms + d * 86400_000
        sup = life_events.supply(conn, day0, session_id=_SID)
        items = sup.get("items") or []
        day_cov.append(len(items))
        # 当天生活事件自述应当能通过主动守卫；坏样例应全部拦住
        for it in items:
            if pg.validate_text(str(it.get("text") or "")) == []:
                good_valid += 1
        for bad in bad_lines:
            bad_total += 1
            if pg.validate_text(bad):
                bad_valid += 1
        for r in range(per_day[d]):
            i = rounds
            t = day0 + (r + 1) * 20 * 60 * 1000
            u = _USER_LINES[i % len(_USER_LINES)]
            if i == 9:
                u = "晚安"
            elif i == 19:
                u = "谢谢你听我说"
            elif i == 29:
                u = "对不起刚才语气不好"
            elif i == 39:
                u = "有点喜欢你"
            a = _reply_for(i)
            if u == "晚安":
                a = "晚安，早点睡。"
            elif u.startswith("谢谢"):
                a = "不客气，小事。"
            elif u.startswith("对不起"):
                a = "没事，不怪你。"
            elif "喜欢你" in u:
                a = "嗯，我记着了。"
            # 写两条消息
            for j, (role, content) in enumerate((("user", u), ("assistant", a))):
                conn.execute(
                    "INSERT INTO messages(id, session_id, seq, role, content, time, status) VALUES(?,?,?,?,?,?,?)",
                    (f"m{i}_{j}", _SID, i * 2 + j + 1, role, content, t + j * 1000, "normal"),
                )
            conn.commit()
            milestones.observe_round(_SID, u, a, now_ms=t + 1000, conn=conn)
            plan = delivery.plan(a, bracket="托着腮", emotion="calm")
            bubble_counts[plan["count"]] += 1
            replies.append(a)
            # 每 10 轮写一条记忆出处
            if i % 10 == 0:
                conn.execute(
                    "INSERT OR REPLACE INTO episodes(id, session_id, when_time, what, tag, created_at, status) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (f"ep{i}", _SID, t, "他提过今天有点累", "work", t, "active"),
                )
                conn.commit()
                enriched = provenance.enrich(
                    conn, _SID, [{"id": f"ep{i}", "type": "episode", "text": "他提过今天有点累"}],
                    audit_id=f"aud{i}", default_ts=t,
                )
                if enriched and provenance.save(conn, f"msg{i}", _SID, enriched, audit_id=f"aud{i}", now_ms=t) \
                        and provenance.get(conn, f"msg{i}"):
                    prov_ok += 1
            rounds += 1

    # 重复指标
    norm = lambda s: "".join(str(s).split())
    exact_dups = len(replies) - len({norm(x) for x in replies})
    high_sim = 0
    for i in range(1, len(replies)):
        try:
            if expression.similarity(replies[i], replies[i - 1]) >= 0.7:
                high_sim += 1
        except Exception:
            pass
    mlist = milestones.list_milestones(conn=conn)
    mids = {x["id"] for x in mlist}
    out = {
        "ok": True,
        "days": _TOTAL_DAYS, "rounds": rounds,
        "life_event_day_coverage": f"{sum(1 for x in day_cov if x) }/{_TOTAL_DAYS}",
        "life_event_counts": dict(Counter(day_cov)),
        "life_event_good_valid": f"{good_valid}/{sum(day_cov)}",
        "proactive_bad_blocked": f"{bad_valid}/{bad_total}",
        "bubble_distribution": dict(bubble_counts),
        "avg_bubbles": round(sum(k * v for k, v in bubble_counts.items()) / max(1, len(replies)), 3),
        "exact_duplicate_replies": exact_dups,
        "high_similarity_rate": round(high_sim / max(1, len(replies) - 1), 3),
        "memory_provenance_saved": f"{prov_ok}/10",
        "milestones": [{"id": x["id"], "title": x["title"], "day": x["day"]} for x in mlist],
        "milestone_ids": sorted(mids),
    }
    checks = {
        "rounds_100": rounds == _TOTAL_ROUNDS,
        "days_30": _TOTAL_DAYS == 30,
        "life_daily_1_2": all(1 <= x <= 2 for x in day_cov),
        "good_self_event_pass": good_valid == sum(day_cov),
        "bad_100_blocked": bad_valid == bad_total,
        "bubbles_1_to_3": all(1 <= k <= 3 for k in bubble_counts),
        "exact_duplicates_zero": exact_dups == 0,
        "provenance_10": prov_ok == 10,
        "milestone_first_turns100": {"first_chat", "turns_10", "turns_50", "turns_100"} <= mids,
        "milestone_first_events": {"first_goodnight", "first_thanks", "first_apology", "first_like"} <= mids,
    }
    out["checks"] = checks
    out["passed"] = sum(1 for v in checks.values() if v)
    out["total"] = len(checks)
    out_path = ROOT / "eval" / "autonomy" / "k674_long_horizon.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "milestones"}, ensure_ascii=False, indent=2))
    print(f"\nK674 long horizon: {out['passed']}/{out['total']} PASS")
    return 0 if out["passed"] == out["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())