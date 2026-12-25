"""K683 个人记账（前期只认用户主动报账）。

口径：
- 用户报了才记，不报不记；不接任何支付/银行软件，不后台偷读账单。
- 报了多详细就留多详细：保留 raw_text，另外解析金额/分类/备注/日期；解析不了就让用户补一句。
- 金额统一按「分」整数存，避免浮点误差。
"""
from __future__ import annotations

import datetime
import re
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .. import db

CATEGORY_WORDS = [
    ("餐饮", ("早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "夜宵", "外卖", "吃饭", "奶茶", "咖啡",
            "火锅", "饮料", "饭", "菜", "水果", "零食", "聚餐")),
    ("交通", ("打车", "滴滴", "出租车", "地铁", "公交", "高铁", "火车", "机票", "飞机", "加油", "停车",
             "过路费", "单车", "骑车", "路费", "车票")),
    ("住房", ("房租", "水费", "电费", "燃气", "煤气", "物业", "宽带", "房贷", "维修", "家具", "家电")),
    ("通讯", ("话费", "流量", "手机费", "电话费")),
    ("医疗", ("医院", "挂号", "药", "体检", "看病", "牙医", "口罩", "医保")),
    ("学习", ("书", "课程", "培训", "学费", "文具", "考试", "报名费", "会员课")),
    ("娱乐", ("电影", "游戏", "演出", "门票", "会员", "演唱会", "KTV", "唱歌", "旅游", "景点")),
    ("日用", ("超市", "日用", "纸巾", "洗衣液", "洗发水", "牙膏", "快递", "杂物", "家居")),
    ("购物", ("衣服", "鞋", "裤子", "包", "键盘", "鼠标", "耳机", "手机", "电脑", "数码", "淘宝", "京东",
             "拼多多", "买了", "淘宝")),
    ("人情", ("红包", "礼物", "请客", "份子", "随礼", "转给", "发了")),
]
INCOME_WORDS = ("收入", "收到", "进账", "到账", "工资", "奖金", "赚了", "利息", "退款", "报销到账")
INCOME_CATS = [("工资", ("工资", "薪水", "薪资")), ("奖金", ("奖金", "年终")),
               ("报销", ("报销", "退款")), ("红包", ("红包",)), ("理财", ("利息", "分红", "收益"))]
SPEND_TRIGGERS = ("花了", "花掉", "花", "付了", "付款", "支付了", "支付", "消费了", "消费", "用了", "买花了", "支出")
EXPENSE_NOUNS = ("午饭", "午餐", "早饭", "早餐", "晚饭", "晚餐", "外卖", "打车", "地铁", "公交", "停车",
                 "房租", "电费", "水费", "话费", "加油", "电影票", "奶茶", "咖啡", "挂号", "药费")
ACCOUNT_CMDS = ("记一笔", "记账", "记个账", "记一下账", "帮我记", "记一下", "记下")


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS money_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'expense',
            amount_cents INTEGER NOT NULL,
            category TEXT NOT NULL DEFAULT '其他',
            note TEXT DEFAULT '',
            raw_text TEXT DEFAULT '',
            source TEXT DEFAULT 'user_report',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_money_day ON money_entries(day, kind)")
    conn.commit()


def _now_ms() -> int:
    return int(time.time() * 1000)


def valid_day(day: str = "") -> str:
    s = (day or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            datetime.date.fromisoformat(s)
            return s
        except ValueError:
            pass
    return datetime.date.today().isoformat()


def _day_from_text(text: str, now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    today = now.date()
    if "前天" in text:
        return (today - datetime.timedelta(days=2)).isoformat()
    if "昨天" in text:
        return (today - datetime.timedelta(days=1)).isoformat()
    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", text or "")
    if m:
        try:
            d = datetime.date(today.year, int(m.group(1)), int(m.group(2)))
            if d > today + datetime.timedelta(days=1):
                d = d.replace(year=today.year - 1)
            return d.isoformat()
        except ValueError:
            pass
    return today.isoformat()


def _yuan_to_cents(s: str) -> int | None:
    try:
        d = Decimal(str(s)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cents = int(d * 100)
        return cents if 0 < cents <= 99_999_999_00 else None
    except (InvalidOperation, ValueError):
        return None


def _extract_amount(text: str) -> tuple[int | None, str]:
    """返回 (分, 命中的金额原文)。支持 25块 / 25元 / 25.5 / 1块5 / 5毛 / 1块5毛。"""
    # 1块5 / 2块5毛
    m = re.search(r"(?<![\d.])(\d+)\s*块\s*(\d)(?!\d)\s*毛?", text)
    if m:
        cents = int(m.group(1)) * 100 + int(m.group(2)) * 10
        if 0 < cents <= 99_999_999_00:
            return cents, m.group(0)
    m = re.search(r"(?<![\d.])(\d+)\s*块\s*(\d)\s*毛", text)
    if m:
        cents = int(m.group(1)) * 100 + int(m.group(2)) * 10
        if 0 < cents <= 99_999_999_00:
            return cents, m.group(0)
    # 5毛 / 5角
    m = re.search(r"(?<![\d.])(\d+)\s*(?:毛|角)", text)
    if m:
        cents = int(m.group(1)) * 10
        if 0 < cents <= 99_999_999_00:
            return cents, m.group(0)
    # 25块 / 25元 / 25.5块钱 / 25 rmb
    m = re.search(r"(?<![\d.])(\d+(?:\.\d{1,2})?)\s*(?:块钱|块|元|圆|rmb|RMB)", text)
    if m:
        cents = _yuan_to_cents(m.group(1))
        if cents:
            return cents, m.group(0)
    # 无单位：记一笔/花了 + 数字
    m = re.search(r"(?:记一笔|记账|记一下|帮我记|花了|花掉|花|付了|付款|支付了|支付|消费了|消费|用了|收到|收入|进账|到账|工资|奖金|赚了|退款)\s*[：:，,]?\s*(\d+(?:\.\d{1,2})?)(?!\s*[年月日号点个次分秒])", text)
    if m:
        cents = _yuan_to_cents(m.group(1))
        if cents:
            return cents, m.group(0)
    return None, ""


def _is_income(text: str) -> bool:
    if any(w in text for w in ("花了", "花掉", "付了", "支付", "消费", "买了", "买")):
        return False
    return any(w in text for w in INCOME_WORDS)


def _category_for(note: str, raw: str, kind: str) -> str:
    blob = (note or "") + " " + (raw or "")
    if kind == "income":
        for cat, words in INCOME_CATS:
            if any(w in blob for w in words):
                return cat
        return "其他收入"
    for cat, words in CATEGORY_WORDS:
        if any(w in blob for w in words):
            return cat
    return "其他"


def _clean_note(text: str, raw: str) -> str:
    s = text or ""
    s = re.sub(r"^\s*(?:请|帮我|麻烦)?\s*(?:记一笔账?|记账|记个账|记一下账?|记一下|记下|报个账|报账)\s*[：:，,]?\s*", "", s)
    s = re.sub(r"^(?:今天|今日|昨天|前天)(?:早上|上午|中午|下午|晚上)?\s*", "", s)
    s = re.sub(r"^\d{1,2}月\d{1,2}[日号]\s*", "", s)
    # 去掉收入/支出引导词
    s = re.sub(r"^(?:我|刚刚|刚才|又|还|一共|总共)?\s*(?:花了|花掉|花|付了|付款|支付了|支付|消费了|消费|用了|收到|收入|进账|到账|赚了|工资|奖金|退款|支出)\s*", "", s)
    # 去掉金额（含单位）
    s = re.sub(r"(?<![\d.])\d+\s*块\s*\d\s*毛?", "", s)
    s = re.sub(r"(?<![\d.])\d+(?:\.\d{1,2})?\s*(?:块钱|块|元|圆|rmb|RMB)", "", s)
    s = re.sub(r"(?<![\d.])\d+\s*(?:毛|角)", "", s)
    s = re.sub(r"(?<![\d.])\d+(?:\.\d{1,2})?(?![\d年月日号])", "", s)
    s = re.sub(r"^(?:在|用|买|吃了?|喝了?|坐|打了?|交了?|充了?)\s*", lambda m: m.group(0), s)
    s = re.sub(r"^(?:的|了|花|用|付|是|在)+", "", s)
    s = re.sub(r"(?:花了|花掉|付了|支付了|消费了|用了|一共|总共|左右|钱|块|元|了)+$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ，,。.;；:：!！?？")
    if not s:
        s = re.sub(r"\s+", " ", raw or "").strip()[:30]
    return s[:60]


def looks_like_money_report(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 200:
        return False
    if t.endswith(("?", "？", "吗", "么")) or any(w in t for w in ("多少钱", "贵不贵", "值不值", "怎么记", "记什么", "怎么记账")):
        return False
    has_cmd = any(w in t for w in ACCOUNT_CMDS)
    has_trigger = any(w in t for w in SPEND_TRIGGERS) or any(w in t for w in INCOME_WORDS)
    has_currency = bool(re.search(r"\d+(?:\.\d{1,2})?\s*(?:块钱|块|元|圆|毛|角|rmb|RMB)", t))
    has_expense_noun = any(w in t for w in EXPENSE_NOUNS)
    if not re.search(r"\d", t):
        return False
    if has_cmd or has_trigger:
        return bool(has_currency or has_cmd or has_trigger)
    return bool(has_expense_noun and has_currency)


def parse_report(text: str, now: datetime.datetime | None = None) -> dict | None:
    t = (text or "").strip()
    if not looks_like_money_report(t):
        return None
    cents, amount_raw = _extract_amount(t)
    if not cents:
        return None
    kind = "income" if _is_income(t) else "expense"
    note = _clean_note(t, t)
    cat = _category_for(note, t, kind)
    day = _day_from_text(t, now)
    return {"ok": True, "day": day, "kind": kind, "amount_cents": cents,
            "amount": round(cents / 100.0, 2), "category": cat, "note": note,
            "raw_text": t[:300], "amount_raw": amount_raw}


def add_entry(day: str, amount_cents: int, kind: str = "expense", category: str = "其他",
              note: str = "", raw_text: str = "", source: str = "user_report") -> dict:
    day = valid_day(day)
    kind = "income" if kind == "income" else "expense"
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        return {"ok": False, "error": "金额必须大于 0"}
    conn = db.get_conn()
    _ensure(conn)
    ts = _now_ms()
    with db._lock:
        cur = conn.execute(
            "INSERT INTO money_entries(day,kind,amount_cents,category,note,raw_text,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (day, kind, int(amount_cents), (category or "其他").strip()[:20], (note or "").strip()[:100],
             (raw_text or "").strip()[:400], source, ts, ts),
        )
        conn.commit()
    return get_entry(int(cur.lastrowid)) or {"ok": False, "error": "写入失败"}


def report_from_text(text: str, now: datetime.datetime | None = None) -> dict:
    parsed = parse_report(text, now)
    if not parsed:
        return {"ok": False, "error": "没听出明确的账目（格式如：记一笔 午饭 25元 / 今天打车花了32.5）"}
    entry = add_entry(parsed["day"], parsed["amount_cents"], parsed["kind"], parsed["category"],
                      parsed["note"], parsed["raw_text"])
    return {"ok": bool(entry.get("ok")), "entry": entry, "parsed": parsed,
            "day_summary": summary(day=parsed["day"])}


def _row_to_dict(r) -> dict:
    cents = int(r["amount_cents"])
    return {"id": int(r["id"]), "day": r["day"], "kind": r["kind"], "amount_cents": cents,
            "amount": round(cents / 100.0, 2), "category": r["category"], "note": r["note"] or "",
            "raw_text": r["raw_text"] or "", "source": r["source"],
            "created_at": int(r["created_at"]), "updated_at": int(r["updated_at"])}


def get_entry(entry_id: int) -> dict | None:
    conn = db.get_conn()
    _ensure(conn)
    row = conn.execute("SELECT * FROM money_entries WHERE id=?", (int(entry_id),)).fetchone()
    if not row:
        return None
    d = _row_to_dict(row)
    d["ok"] = True
    return d


def list_entries(day: str = "", start: str = "", end: str = "", limit: int = 100) -> list[dict]:
    conn = db.get_conn()
    _ensure(conn)
    sql, args = "SELECT * FROM money_entries WHERE 1=1", []
    if day:
        sql += " AND day=?"
        args.append(valid_day(day))
    if start:
        sql += " AND day>=?"
        args.append(valid_day(start))
    if end:
        sql += " AND day<=?"
        args.append(valid_day(end))
    sql += " ORDER BY day DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 500)))
    return [_row_to_dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def summary(day: str = "", start: str = "", end: str = "") -> dict:
    conn = db.get_conn()
    _ensure(conn)
    sql, args = "SELECT * FROM money_entries WHERE 1=1", []
    scope = {}
    if day:
        d = valid_day(day)
        sql += " AND day=?"
        args.append(d)
        scope = {"day": d}
    else:
        if start:
            sql += " AND day>=?"
            args.append(valid_day(start))
        if end:
            sql += " AND day<=?"
            args.append(valid_day(end))
        scope = {"start": valid_day(start) if start else "", "end": valid_day(end) if end else ""}
    rows = conn.execute(sql, tuple(args)).fetchall()
    income = sum(int(r["amount_cents"]) for r in rows if r["kind"] == "income")
    expense = sum(int(r["amount_cents"]) for r in rows if r["kind"] == "expense")
    cats: dict[str, int] = {}
    for r in rows:
        if r["kind"] == "expense":
            cats[r["category"]] = cats.get(r["category"], 0) + int(r["amount_cents"])
    by_cat = sorted([{"category": k, "cents": v, "amount": round(v / 100.0, 2)} for k, v in cats.items()],
                    key=lambda x: -x["cents"])
    return {"ok": True, **scope, "entry_count": len(rows),
            "income_cents": income, "expense_cents": expense, "net_cents": income - expense,
            "income": round(income / 100.0, 2), "expense": round(expense / 100.0, 2),
            "net": round((income - expense) / 100.0, 2), "by_category": by_cat}


def delete_last(day: str = "") -> dict:
    conn = db.get_conn()
    _ensure(conn)
    if day:
        row = conn.execute("SELECT * FROM money_entries WHERE day=? ORDER BY id DESC LIMIT 1", (valid_day(day),)).fetchone()
    else:
        row = conn.execute("SELECT * FROM money_entries ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return {"ok": False, "error": "没有可删的账目"}
    with db._lock:
        conn.execute("DELETE FROM money_entries WHERE id=?", (int(row["id"]),))
        conn.commit()
    return {"ok": True, "deleted": _row_to_dict(row)}


def format_entry_reply(entry: dict, day_summary: dict | None = None) -> str:
    kind_label = "收入" if entry["kind"] == "income" else "支出"
    line = "记好了：%s %.2f 元 · %s · %s" % (kind_label, entry["amount"], entry["category"], entry["note"] or entry["raw_text"])
    if day_summary:
        line += "\n%s 合计：支出 %.2f 元，收入 %.2f 元" % (entry["day"], day_summary.get("expense", 0), day_summary.get("income", 0))
    return line


def format_summary(day: str = "", start: str = "", end: str = "") -> str:
    s = summary(day=day, start=start, end=end)
    title = day or ("%s ~ %s" % (start or "最早", end or "今天"))
    lines = ["【%s 账目】" % title,
             "支出 %.2f 元 · 收入 %.2f 元 · 结余 %.2f 元（共 %d 笔）" % (
                 s["expense"], s["income"], s["net"], s["entry_count"])]
    for c in s["by_category"]:
        lines.append("  - %s：%.2f 元" % (c["category"], c["amount"]))
    if not s["entry_count"]:
        lines.append("还没记账。要记就说「记一笔 午饭 25元」。")
    return "\n".join(lines)