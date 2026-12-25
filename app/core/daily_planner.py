"""K683 每日日程：用户主动报的计划（可填可不填）+ 主动陈述的实际进展归纳。

表 daily_items 一行一件事：
- kind=plan：status planned / done / cancelled
- kind=actual：status done / ongoing / pending / unexpected
不主动从聊天里偷偷抓取；只有明确的报日程/报进展句式才入账。
"""
from __future__ import annotations

import datetime
import re
import time

from .. import db

STATUS_LABELS = {
    "planned": "计划中", "done": "已完成", "ongoing": "进行中", "pending": "未完成",
    "unexpected": "突发", "cancelled": "已取消",
}
ACTUAL_STATUSES = ("done", "ongoing", "pending", "unexpected")
PLAN_STATUSES = ("planned", "done", "cancelled")


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daily_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            detail TEXT DEFAULT '',
            source TEXT DEFAULT '',
            raw_text TEXT DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_items_day ON daily_items(day, kind, status)")
    conn.commit()


def valid_day(day: str = "") -> str:
    s = (day or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            datetime.date.fromisoformat(s)
            return s
        except ValueError:
            pass
    return datetime.date.today().isoformat()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _day_from_text(text: str, now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    today = now.date()
    if "前天" in (text or ""):
        return (today - datetime.timedelta(days=2)).isoformat()
    if "昨天" in (text or ""):
        return (today - datetime.timedelta(days=1)).isoformat()
    return today.isoformat()


def _clean(s: str, limit: int = 120) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip(" ，,。；;：:、.!！"))
    return s[:limit]


# ---------- 计划 ----------
def add_plan(day: str, title: str, detail: str = "", source: str = "chat") -> dict:
    day = valid_day(day)
    t = _clean(title)
    if not t:
        return {"ok": False, "error": "计划内容为空"}
    conn = db.get_conn()
    _ensure(conn)
    # 同日同标题去重
    row = conn.execute(
        "SELECT id, status FROM daily_items WHERE day=? AND kind='plan' AND lower(title)=lower(?)",
        (day, t),
    ).fetchone()
    if row:
        return {"ok": True, "duplicate": True, "id": int(row["id"]), "day": day, "title": t, "status": row["status"]}
    ts = _now_ms()
    with db._lock:
        cur = conn.execute(
            "INSERT INTO daily_items(day,kind,title,status,detail,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (day, "plan", t, "planned", _clean(detail, 300), source, ts, ts),
        )
        conn.commit()
    return {"ok": True, "duplicate": False, "id": int(cur.lastrowid), "day": day, "title": t, "status": "planned"}


def _split_items(raw: str) -> list[str]:
    s = (raw or "").strip()
    s = re.sub(r"^\s*(今天|今日|明天|昨天)?\s*(的计划|计划|待办|安排|任务)\s*[：:是为]?\s*", "", s)
    s = re.sub(r"^(请|帮我|给我|麻烦)?\s*(记一下|记下|记个|安排|添加|加个|加上|列一下|列个|定个|定时)?\s*", "", s)
    s = s.strip(" ：:，,。")
    if not s:
        return []
    # 编号/换行/分号/顿号切分
    s = re.sub(r"(?m)^\s*(?:\d+[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]|[-*•])\s*", "\n", s)
    parts = re.split(r"[\n；;]+|(?<!\d)、", s)
    out = []
    for p in parts:
        p = _clean(re.sub(r"^\s*(?:\d+[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]|[-*•])\s*", "", p))
        p = re.sub(r"^(?:还有|然后|另外|再)\s*", "", p)
        if p and p not in out:
            out.append(p)
    return out[:20]


def add_plans_from_text(text: str, day: str = "", now: datetime.datetime | None = None) -> dict:
    day = valid_day(day or _day_from_text(text, now))
    titles = _split_items(text)
    if not titles:
        return {"ok": False, "error": "没听出要计划什么", "added": []}
    added, dups = [], []
    for t in titles:
        r = add_plan(day, t)
        if r.get("ok"):
            (dups if r.get("duplicate") else added).append(r)
    return {"ok": bool(added or dups), "day": day, "added": added, "duplicates": dups,
            "count": len(added)}


def set_item_status(item_id: int, status: str) -> dict:
    status = (status or "").strip().lower()
    label_to_key = {v: k for k, v in STATUS_LABELS.items()}
    status = label_to_key.get(status, status)
    if status not in STATUS_LABELS:
        return {"ok": False, "error": "状态不支持"}
    conn = db.get_conn()
    _ensure(conn)
    row = conn.execute("SELECT * FROM daily_items WHERE id=?", (int(item_id),)).fetchone()
    if not row:
        return {"ok": False, "error": "条目不存在"}
    if row["kind"] == "plan" and status not in PLAN_STATUSES:
        return {"ok": False, "error": "计划条目只能是 planned/done/cancelled"}
    if row["kind"] == "actual" and status not in ACTUAL_STATUSES:
        return {"ok": False, "error": "实际条目只能是 done/ongoing/pending/unexpected"}
    with db._lock:
        conn.execute("UPDATE daily_items SET status=?, updated_at=? WHERE id=?", (status, _now_ms(), int(item_id)))
        conn.commit()
    return {"ok": True, "id": int(item_id), "status": status, "label": STATUS_LABELS[status]}


def complete_plan_by_title(title: str, day: str = "") -> dict:
    day = valid_day(day)
    q = _clean(title)
    if not q:
        return {"ok": False, "error": "没说完成哪一项"}
    conn = db.get_conn()
    _ensure(conn)
    rows = conn.execute("SELECT * FROM daily_items WHERE day=? AND kind='plan' AND status='planned'", (day,)).fetchall()
    hit = None
    for r in rows:
        t = r["title"]
        if q in t or t in q or _overlap(q, t) >= 0.6:
            hit = r
            break
    if not hit:
        return {"ok": False, "error": f"{day} 没找到匹配的计划：{q}"}
    set_item_status(int(hit["id"]), "done")
    return {"ok": True, "id": int(hit["id"]), "title": hit["title"], "day": day, "status": "done"}


# ---------- 实际进展 ----------
_DONE_WORDS = ("完成了", "完成", "做完了", "做完", "搞定了", "搞定", "写完了", "写完", "弄完了", "弄完",
               "提交了", "交了", "解决了", "办完了", "收尾了", "结束了", "修好了", "改完了", "开完了")
_PENDING_WORDS = ("没做完", "没完成", "未完成", "没弄完", "没写完", "没来得及", "还没做", "还没弄", "还没写",
                  "没做", "做不了", "搁置了", "拖到明天", "没搞定", "没修完")
_ONGOING_WORDS = ("正在", "在写", "在做", "在弄", "在改", "在开", "在整理", "在测", "进行中",
                  "做到一半", "搞到一半", "写了一半", "还在", "做着", "弄着", "写着")
_UNEXPECTED_WORDS = ("临时", "突发", "突然", "意外", "插进来", "被叫去", "临时被", "冒出个", "冒出来")
_PAST_VERBS = ("去了", "写了", "做了", "看了", "见了", "开了", "买了", "跑了", "聊了", "处理了", "整理了",
               "修了", "学了", "读了", "弄了", "改了", "打了", "交了", "谈了", "试了", "测了")


def _classify_actual(clause: str) -> tuple[str, str]:
    c = _clean(clause)
    status = ""
    if any(w in c for w in _UNEXPECTED_WORDS):
        status = "unexpected"
    elif any(w in c for w in _PENDING_WORDS) or re.search(r"(?:还|都|也|并)?没[吃喝做写完看去买开交弄打读学修说聊试测]", c):
        status = "pending"
    elif any(w in c for w in _ONGOING_WORDS):
        status = "ongoing"
    elif any(w in c for w in _DONE_WORDS):
        status = "done"
    elif any(w in c for w in _PAST_VERBS):
        status = "done"
    else:
        status = "ongoing"
    return status, c


def _strip_lead_words(clause: str) -> str:
    s = _clean(clause)
    s = re.sub(r"^(?:我|今天|今日|上午|下午|中午|晚上|早上|刚才|刚刚|白天|顺便|还|然后|另外|后来|不过|但是|本来打算|打算|被)+", "", s)
    s = re.sub(r"^(?:完成了?|做完了?|搞定了?|写完了?|弄完了?|提交了?|交了?|解决了?|办完了?|正在|在|还没|没|未|临时|突发|突然|临时被|被叫去)?", "", s)
    return _clean(s)


def split_actual_clauses(text: str) -> list[str]:
    s = (text or "").strip()
    s = re.sub(r"^\s*(?:汇报一下|跟你说一下|记录一下|记一下|报备一下|今天|今日|我跟你说|和你说)[，,：:\s]*", "", s)
    s = re.sub(r"^(?:我今天|我今日|我今天上午|今天上午|今天下午|今天晚上|今天中午|今天早上)\s*", "", s)
    parts = re.split(r"[\n。；;，,]+", s)
    out = []
    for p in parts:
        p = _clean(p)
        if not p or len(p) < 2:
            continue
        if re.fullmatch(r"(?:今天|今日|上午|下午|中午|晚上|早上|还行|挺好的|不错|没什么|没啥|没干什么|没干啥|累死了|好累)", p):
            continue
        p = re.sub(r"^(?:我|还|又|然后|另外|后来|不过|但是|对了)\s*", "", p)
        if p and p not in out:
            out.append(p)
    return out[:20]


def report_actual(text: str, day: str = "", now: datetime.datetime | None = None) -> dict:
    day = valid_day(day or _day_from_text(text, now))
    clauses = split_actual_clauses(text)
    if not clauses:
        return {"ok": False, "error": "没听出今天做了什么", "added": []}
    conn = db.get_conn()
    _ensure(conn)
    added, errors = [], []
    ts = _now_ms()
    for c in clauses:
        status, clean_c = _classify_actual(c)
        title = _strip_lead_words(clean_c) or clean_c
        if not title:
            continue
        # 同日同内容同状态去重
        row = conn.execute(
            "SELECT id FROM daily_items WHERE day=? AND kind='actual' AND lower(title)=lower(?) AND status=?",
            (day, title, status),
        ).fetchone()
        if row:
            added.append({"id": int(row["id"]), "title": title, "status": status,
                          "label": STATUS_LABELS[status], "duplicate": True})
            continue
        try:
            with db._lock:
                cur = conn.execute(
                    "INSERT INTO daily_items(day,kind,title,status,detail,source,raw_text,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (day, "actual", title, status, "", "chat_report", clean_c[:400], ts, ts),
                )
                conn.commit()
            added.append({"id": int(cur.lastrowid), "title": title, "status": status,
                          "label": STATUS_LABELS[status], "duplicate": False})
        except Exception as exc:  # noqa: BLE001
            errors.append({"clause": c, "why": str(exc)})
    return {"ok": bool(added), "day": day, "added": added, "count": len(added), "errors": errors}


# ---------- 查询与总结 ----------
def _overlap(a: str, b: str) -> float:
    """中文双字覆盖率，用于判断计划与实际是否同一件事。"""
    a2 = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", (a or "").lower())
    b2 = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", (b or "").lower())
    if not a2 or not b2:
        return 0.0
    if a2 in b2 or b2 in a2:
        return 1.0
    ga = {a2[i:i + 2] for i in range(len(a2) - 1)} if len(a2) > 1 else {a2}
    gb = {b2[i:i + 2] for i in range(len(b2) - 1)} if len(b2) > 1 else {b2}
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def list_items(day: str, kind: str = "", status: str = "") -> list[dict]:
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    sql = "SELECT * FROM daily_items WHERE day=?"
    args: list = [day]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if status:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY id ASC"
    rows = conn.execute(sql, tuple(args)).fetchall()
    return [{"id": int(r["id"]), "day": r["day"], "kind": r["kind"], "title": r["title"],
             "status": r["status"], "label": STATUS_LABELS.get(r["status"], r["status"]),
             "detail": r["detail"] or "", "created_at": int(r["created_at"]),
             "updated_at": int(r["updated_at"])} for r in rows]


def summarize(day: str = "", sync_plans: bool = False) -> dict:
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    plans = list_items(day, "plan")
    actuals = list_items(day, "actual")
    done_titles = [a["title"] for a in actuals if a["status"] == "done"]
    plan_view = []
    for p in plans:
        eff = p["status"]
        matched = False
        if eff == "planned":
            hit = any(_overlap(p["title"], t) >= 0.55 or p["title"] in t or t in p["title"] for t in done_titles)
            if hit:
                eff = "done"
                matched = True
            elif any(_overlap(p["title"], a["title"]) >= 0.55 for a in actuals):
                matched = True
        elif eff == "done":
            matched = True
        plan_view.append({**p, "effective_status": eff,
                          "effective_label": STATUS_LABELS.get(eff, eff), "matched_actual": matched})
        if sync_plans and matched and p["status"] == "planned":
            set_item_status(p["id"], "done")
    counts = {
        "planned_total": len(plan_view),
        "planned_done": sum(1 for p in plan_view if p["effective_status"] == "done"),
        "planned_open": sum(1 for p in plan_view if p["effective_status"] == "planned"),
        "actual_total": len(actuals),
        "actual_done": sum(1 for a in actuals if a["status"] == "done"),
        "actual_ongoing": sum(1 for a in actuals if a["status"] == "ongoing"),
        "actual_pending": sum(1 for a in actuals if a["status"] == "pending"),
        "actual_unexpected": sum(1 for a in actuals if a["status"] == "unexpected"),
    }
    return {"ok": True, "day": day, "plan_items": plan_view, "actual_items": actuals, "counts": counts}


def carry_over_unfinished(from_day: str, to_day: str) -> dict:
    """把前一天计划里没完成的（包括实际里 ongoing/pending 但没匹配到计划的）带到新一天。"""
    from_day, to_day = valid_day(from_day), valid_day(to_day)
    s = summarize(from_day)
    added = []
    for p in s["plan_items"]:
        if p["effective_status"] == "planned":
            r = add_plan(to_day, p["title"], detail="从 %s 结转" % from_day, source="carry_over")
            if r.get("ok") and not r.get("duplicate"):
                added.append(r)
    for a in s["actual_items"]:
        if a["status"] in ("ongoing", "pending"):
            if any(_overlap(a["title"], p["title"]) >= 0.55 for p in s["plan_items"]):
                continue
            r = add_plan(to_day, a["title"], detail="%s 未收尾（%s）" % (from_day, a["label"]), source="carry_over")
            if r.get("ok") and not r.get("duplicate"):
                added.append(r)
    return {"ok": True, "from_day": from_day, "to_day": to_day, "added": added, "count": len(added)}


def format_summary(day: str = "") -> str:
    s = summarize(day)
    c = s["counts"]
    lines = ["【%s 日程复盘】" % s["day"]]
    lines.append("计划：%d 项，已完成 %d，未完成 %d" % (c["planned_total"], c["planned_done"], c["planned_open"]))
    if s["plan_items"]:
        for p in s["plan_items"]:
            lines.append("  - [%s] %s" % (p["effective_label"], p["title"]))
    if c["actual_total"]:
        lines.append("实际：完成 %d，进行中 %d，未完成 %d，突发 %d" % (
            c["actual_done"], c["actual_ongoing"], c["actual_pending"], c["actual_unexpected"]))
        for a in s["actual_items"]:
            lines.append("  - [%s] %s" % (a["label"], a["title"]))
    else:
        lines.append("实际：今天还没报做了什么事。")
    return "\n".join(lines)