"""K683 桌宠早报 / 晚报：AI 管家每日固定任务。

- 早报：今日外部资讯（优先用桌宠热点站已入库的当天热点；不足时尝试公开热榜）+ 今日计划 + 昨日结转 + 账目摘要。
- 晚报：当天实际大事件（完成/进行中/未完成/突发，来自用户主动报的日程）+ 计划对照 + 今日账目 + 明天留意。
- 文案：有桌宠大模型时交给模型润色成报纸口吻（不许编造事实）；没模型或失败时用本地确定性排版，保证永远有可读成稿。
- 定时：后台线程每分钟调用 maybe_tick()，到点生成一次并写进主会话；也可用对话「看早报/看晚报/生成早报」手动触发。
"""
from __future__ import annotations

import datetime
import json
import re
import time

from .. import db, settings_store
from . import daily_planner, hot_topics, money_book

PAPER_KINDS = ("morning", "evening")
KIND_LABELS = {"morning": "早报", "evening": "晚报"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daily_papers (
            day TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            content_json TEXT DEFAULT '{}',
            source TEXT DEFAULT 'local',
            generated_at INTEGER NOT NULL,
            delivered INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, kind)
        )"""
    )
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


def _weekday(day: str) -> str:
    try:
        return WEEKDAYS[datetime.date.fromisoformat(day).weekday()]
    except Exception:
        return ""


def _sched_cfg() -> dict:
    auto = True
    try:
        auto = settings_store.get_bool("butler.paper.auto", True)
    except Exception:
        pass
    m = str(settings_store.get("butler.paper.morning_time", "08:00") or "08:00")
    e = str(settings_store.get("butler.paper.evening_time", "21:00") or "21:00")
    if not re.fullmatch(r"\d{2}:\d{2}", m):
        m = "08:00"
    if not re.fullmatch(r"\d{2}:\d{2}", e):
        e = "21:00"
    return {"auto": auto, "morning_time": m, "evening_time": e}


def user_title() -> str:
    """K694：秘书汇报开头称呼——优先用户自定义称呼（如“以后叫我老板/李总”），否则“老板”。"""
    alias = ""
    try:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT value FROM constraints WHERE kind='alias' AND status='active' ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if row:
            alias = str(row["value"] if hasattr(row, "keys") else row[0] or "").strip()
    except Exception:
        alias = ""
    if not alias:
        for key in ("user.alias", "user_nickname", "call_user", "user.name"):
            try:
                v = str(settings_store.get(key, "") or "").strip()
                if v:
                    alias = v
                    break
            except Exception:
                continue
    alias = alias[:12].strip()
    return alias or "老板"


def _report_addr() -> str:
    a = user_title()
    return a if a.startswith("报告") else ("报告" + a)


def collect_news(limit: int = 6) -> dict:
    """收当天资讯。优先本地热点包（离线可用），没有时尝试公开热榜；失败就如实说没有。"""
    items = []
    source = ""
    try:
        pack = hot_topics.load_pack()
        if isinstance(pack, dict) and pack.get("items"):
            source = "桌宠热点站 · %s" % (pack.get("pack_date") or pack.get("run_date") or "")
            for it in pack["items"][:limit]:
                facts = it.get("facts") or []
                detail = ""
                if isinstance(facts, list) and facts:
                    detail = str(facts[0])
                elif it.get("summary"):
                    detail = str(it.get("summary"))
                items.append({"title": str(it.get("title") or "").strip(),
                              "detail": detail[:180],
                              "url": str(it.get("url") or it.get("link") or it.get("source_url") or ""),
                              "category": str(it.get("category_label") or "")})
    except Exception:
        items = []
    if not items:
        try:
            from ..tools import webinfo
            hot = webinfo.weibo_hot(min(limit, 10))
            if hot:
                source = "微博公开热榜"
                for h in hot[:limit]:
                    s = str(h).strip()
                    if s:
                        items.append({"title": s[:80], "detail": "", "url": "", "category": "热榜"})
        except Exception:
            items = []
    items = [x for x in items if x.get("title")]
    return {"ok": bool(items), "source": source, "items": items}


def _fmt_money(cents: int) -> str:
    return "%.2f" % (int(cents) / 100.0)


def _yesterday(day: str) -> str:
    try:
        return (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    except Exception:
        return day


def _morning_content(day: str, news: dict) -> tuple[str, dict]:
    sched = daily_planner.summarize(day)
    c = sched["counts"]
    money = money_book.summary(day=day)
    yday = _yesterday(day)
    y_open = []
    if yday != day:
        ys = daily_planner.summarize(yday)
        y_open = [p["title"] for p in ys["plan_items"] if p["effective_status"] == "planned"]
        y_open += [a["title"] for a in ys["actual_items"] if a["status"] in ("ongoing", "pending")]
    title = "桌宠早报 · %s %s" % (day, _weekday(day))
    addr = _report_addr()
    # 本地回退稿也按秘书口语汇报来写：先说汇报什么，重要多说，不逐条罗列
    paras = ["%s，今天是%s，我给你口头汇报一下今天的桌宠早报：先把值得你知道的国内外要闻挑重点说几句，再顺带说下你的计划和账上情况。" % (
        addr, day)]
    if news.get("items"):
        items = news["items"][:6]
        lead_items = items[:2]
        parts = []
        for i, it in enumerate(lead_items):
            t = str(it.get("title") or "").strip()
            d = str(it.get("detail") or "").strip()
            if not t:
                continue
            if d and i == 0:
                parts.append("最值得留意的是「%s」，%s" % (t, d[:90]))
            elif d:
                parts.append("另外「%s」，%s" % (t, d[:70]))
            else:
                parts.append("「%s」" % t)
        if parts:
            paras.append("一、今日要闻：" + "；".join(parts) + "。")
        rest = [str(it.get("title") or "").strip() for it in items[2:5] if it.get("title")]
        if rest:
            paras.append("剩下几条热度没那么高，我一句带过：" + "、".join(rest) + "。")
        if news.get("source"):
            paras.append("这些来自%s，都是公开渠道抓到的，我没瞎编。" % news["source"])
    else:
        paras.append("今天暂时没抓到达标的外部资讯，我就不硬凑了，免得给你瞎报；等抓到靠谱来源再补。")
    if sched["plan_items"]:
        done_names = [p["title"] for p in sched["plan_items"] if p["effective_status"] == "done"]
        todo_names = [p["title"] for p in sched["plan_items"] if p["effective_status"] != "done"]
        seg = "二、今日计划：今天一共 %d 项，已经完成 %d 项" % (c["planned_total"], c["planned_done"])
        if todo_names:
            seg += "，还没动的有：" + "、".join(todo_names[:5])
        if done_names:
            seg += "；已经收尾的是：" + "、".join(done_names[:5])
        paras.append(seg + "。")
    else:
        paras.append("二、今日计划：今天你还没写计划，不写也没关系，想安排就跟我说「今天计划：…」。")
    if y_open:
        paras.append("昨日未收尾：还有 %d 件没收尾，我给你记着：%s。" % (len(y_open), "、".join(y_open[:6])))
    if money["entry_count"]:
        paras.append("三、小账本：账上今天支出 %.2f 元，收入 %.2f 元。" % (money["expense"], money["income"]))
    else:
        paras.append("三、小账本：今天还没记账。")
    agenda_lines = []
    agenda_info = {}
    try:
        from . import reminders as _reminders
        agenda_info = _reminders.agenda_for_day(day)
        if agenda_info.get("events") or agenda_info.get("reminders"):
            ag_text = _reminders.agenda_text(day)
            agenda_lines = [x.strip() for x in (ag_text.splitlines()[1:] if ag_text else []) if x.strip()]
            if agenda_lines:
                paras.append("另、日历与提醒：今天有：" + "；".join(agenda_lines[:5]) + "。")
    except Exception:
        agenda_lines = []
        agenda_info = {}
    paras.append("就这些，有需要我细讲的我再展开。")
    content = {"day": day, "kind": "morning", "news": news, "schedule": sched,
               "yesterday_open": y_open, "money": money, "address": addr}
    if agenda_lines:
        content["agenda"] = agenda_info
    return title, "\n\n".join(paras), content


def _evening_content(day: str, news: dict) -> tuple[str, dict, str]:
    sched = daily_planner.summarize(day)
    c = sched["counts"]
    money = money_book.summary(day=day)
    acts = sched["actual_items"]
    groups = {
        "done": [a["title"] for a in acts if a["status"] == "done"],
        "ongoing": [a["title"] for a in acts if a["status"] == "ongoing"],
        "pending": [a["title"] for a in acts if a["status"] == "pending"],
        "unexpected": [a["title"] for a in acts if a["status"] == "unexpected"],
    }
    title = "桌宠晚报 · %s %s" % (day, _weekday(day))
    addr = _report_addr()
    paras = ["%s，今天%s，我给你口头汇报一下今天的桌宠晚报：主要说今天实际干了什么、计划完成得怎么样，再说账和明天要留意的事。" % (
        addr, day)]
    if acts:
        seg_parts = []
        if groups["done"]:
            seg_parts.append("已完成（%d）的重点是：%s" % (len(groups["done"]), "、".join(groups["done"][:6])))
        if groups["ongoing"]:
            seg_parts.append("进行中（%d）的是：%s" % (len(groups["ongoing"]), "、".join(groups["ongoing"][:5])))
        if groups["pending"]:
            seg_parts.append("未完成（%d）的有：%s" % (len(groups["pending"]), "、".join(groups["pending"][:5])))
        if groups["unexpected"]:
            seg_parts.append("突发（%d）插进来的是：%s" % (len(groups["unexpected"]), "、".join(groups["unexpected"][:5])))
        paras.append("一、今天的大事件：今天一共记了 %d 件事。" % len(acts) + "；".join(seg_parts) + "。")
    else:
        paras.append("今天还没记到实际发生的事，你要是现在补一句「今天完成了…」，我就能补进晚报里。")
    if sched["plan_items"]:
        seg = "二、计划对照：今天计划 %d 项，完成 %d 项，还开着 %d 项。" % (
            c["planned_total"], c["planned_done"], c["planned_open"])
        open_names = [p["title"] for p in sched["plan_items"]
                      if p["effective_status"] not in ("done", "cancelled")]
        if open_names:
            seg += "没结束的是：" + "、".join(open_names[:6]) + "。"
        paras.append(seg)
    else:
        paras.append("二、计划对照：今天没有预先写计划，就按实际发生的事来。")
    if money["entry_count"]:
        seg = "三、今日账目：账上今天支出 %.2f 元，收入 %.2f 元，结余 %.2f 元。" % (
            money["expense"], money["income"], money["net"])
        cats = ["%s %.2f 元" % (cat["category"], cat["amount"]) for cat in money["by_category"][:4]]
        if cats:
            seg += "花得比较多的是：" + "、".join(cats) + "。"
        paras.append(seg)
    else:
        paras.append("三、今日账目：账本今天还没记账。")
    carry = groups["ongoing"] + groups["pending"] + [
        p["title"] for p in sched["plan_items"] if p["effective_status"] == "planned"]
    seen = []
    for t in carry:
        if t not in seen:
            seen.append(t)
    if seen:
        paras.append("四、明天留意：明天要留意的是：" + "、".join(seen[:8]) + "。")
    else:
        paras.append("四、明天留意：明天没什么挂着的未收尾事项。")
    if news.get("items"):
        tops = [str(it.get("title") or "").strip() for it in news["items"][:2] if it.get("title")]
        if tops:
            paras.append("外部大事挑两条值得记住的：" + "；".join(tops) + "。")
    paras.append("今天的晚报就汇报到这儿。")
    content = {"day": day, "kind": "evening", "news": news, "schedule": sched, "money": money,
               "groups": groups, "carry_over": seen[:8], "address": addr}
    summary = "完成 %d · 进行中 %d · 未完成 %d · 突发 %d" % (
        c["actual_done"], c["actual_ongoing"], c["actual_pending"], c["actual_unexpected"])
    return title, "\n\n".join(paras), content | {"headline": summary}


def _llm_polish(kind: str, title: str, draft: str, llm_writer=None, address: str = "") -> str:
    addr = address or _report_addr()
    if llm_writer:
        try:
            out = llm_writer(kind, title, draft)
            if out and len(out.strip()) >= 20:
                out = out.strip()
                if addr and not out.startswith(addr):
                    out = addr + "，" + out
                return out
        except Exception:
            return draft
        return draft
    try:
        from ..llm import client
        if not client.has_llm():
            return draft
        prompt = (
            "你是桌面宠物小桌，现在用秘书向领导当面汇报的口吻，把下面这份%s素材串成一段自然口语的中文%s。\n"
            "硬规则：\n"
            "1) 开口第一句必须用「%s」开头，并说清今天汇报什么；\n"
            "2) 像秘书向领导汇报：重要的事多说两句、不重要的少说或删掉，删繁就简；\n"
            "3) 直接说成连贯的一段话（最多分 2~3 个自然段），不要用「一、二、三」「1. 2. 3.」逐条罗列，不要用 Markdown 标题和项目符号；\n"
            "4) 只使用素材里已有的事实、数字和来源，不许编造或脑补；没抓到新闻就如实说没抓到，不能硬凑；\n"
            "5) 这是要念出来给用户听的，总长控制在 450 字以内，口语、短句、像平时说话。\n\n%s"
        ) % (KIND_LABELS.get(kind, "简报"), KIND_LABELS.get(kind, "简报"), addr, draft)
        out = client.chat([
            {"role": "system", "content": "你是说话自然、务实克制的秘书，只依据给定素材汇报，不编造、不列清单、不煽情。"},
            {"role": "user", "content": prompt},
        ], max_tokens=900)
        out = (out or "").strip()
        if len(out) >= 30:
            if not out.startswith(addr):
                out = addr + "，" + out
            return out
    except Exception:
        return draft
    return draft


def generate_paper(kind: str, day: str = "", force: bool = False, use_llm: bool = True,
                   llm_writer=None, news_provider=None) -> dict:
    kind = (kind or "").strip().lower()
    alias = {"早报": "morning", "晨报": "morning", "新闻简报": "morning", "morning": "morning",
             "晚报": "evening", "晚版": "evening", "evening": "evening"}
    kind = alias.get(kind, kind)
    if kind not in PAPER_KINDS:
        return {"ok": False, "error": "只支持早报(morning)或晚报(evening)"}
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    if not force:
        old = _row_to_paper(conn.execute("SELECT * FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone())
        if old:
            return {**old, "ok": True, "reused": True}
    news = news_provider(limit=6) if news_provider else collect_news(limit=6)
    if kind == "morning":
        title, draft, content = _morning_content(day, news)
    else:
        title, draft, content = _evening_content(day, news)
    address = str(content.get("address") or _report_addr())
    # 兼容旧测试/旧接入的 4 参 llm_writer 签名；称呼由 _llm_polish 内部按当前设置计算
    text = _llm_polish(kind, title, draft, llm_writer) if use_llm or llm_writer else draft
    content["address"] = address
    content["document_requested"] = False
    source = "llm+local" if text != draft else "local"
    ts = int(time.time() * 1000)
    with db._lock:
        conn.execute(
            "INSERT INTO daily_papers(day,kind,title,text,content_json,source,generated_at,delivered) VALUES(?,?,?,?,?,?,?,0) "
            "ON CONFLICT(day,kind) DO UPDATE SET title=excluded.title,text=excluded.text,content_json=excluded.content_json,"
            "source=excluded.source,generated_at=excluded.generated_at",
            (day, kind, title, text, json.dumps(content, ensure_ascii=False), source, ts),
        )
        conn.commit()
    return {"ok": True, "reused": False, "day": day, "kind": kind, "title": title, "text": text,
            "content": content, "source": source, "generated_at": ts, "delivered": False}


def _row_to_paper(row) -> dict | None:
    if not row:
        return None
    try:
        content = json.loads(row["content_json"] or "{}")
    except Exception:
        content = {}
    return {"day": row["day"], "kind": row["kind"], "title": row["title"], "text": row["text"],
            "content": content, "source": row["source"], "generated_at": int(row["generated_at"]),
            "delivered": bool(row["delivered"])}


def get_paper(kind: str, day: str = "") -> dict | None:
    kind = {"早报": "morning", "晨报": "morning", "晚报": "evening"}.get((kind or "").strip(), kind)
    day = valid_day(day)
    conn = db.get_conn()
    _ensure(conn)
    return _row_to_paper(conn.execute("SELECT * FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone())


def list_papers(day: str = "", limit: int = 14) -> list[dict]:
    conn = db.get_conn()
    _ensure(conn)
    if day:
        rows = conn.execute("SELECT * FROM daily_papers WHERE day=? ORDER BY kind", (valid_day(day),)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM daily_papers ORDER BY day DESC, kind LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [p for p in (_row_to_paper(r) for r in rows) if p]


def deliver_paper(paper: dict, session_id: str = "") -> dict:
    """写进主会话（或指定会话）；同一天同一份只自动投递一次。"""
    if not paper or not paper.get("ok", True):
        return {"ok": False, "error": "没有可投递的报纸"}
    day, kind = paper["day"], paper["kind"]
    conn = db.get_conn()
    _ensure(conn)
    row = conn.execute("SELECT delivered FROM daily_papers WHERE day=? AND kind=?", (day, kind)).fetchone()
    if row and int(row["delivered"]) and not session_id:
        return {"ok": True, "skipped": True, "reason": "already_delivered", "day": day, "kind": kind}
    try:
        from ..core import main_session
        from ..memory import store
        sid = session_id or main_session.current()
        saved = store.save_message(sid, "assistant", paper["text"], source="daily_paper")
        with db._lock:
            conn.execute("UPDATE daily_papers SET delivered=1 WHERE day=? AND kind=?", (day, kind))
            conn.commit()
        # 在线端实时冒泡；主循环未绑定时 push_message 自己静默跳过，由前端轮询兜底
        try:
            from .. import ws as _ws
            _ws.push_message(sid, {
                "type": "message", "seq": saved.get("seq"), "message_id": saved.get("message_id", ""),
                "role": "assistant", "content": paper["text"], "content_type": "text",
                "time": saved.get("time"), "source": "daily_paper",
            })
        except Exception:
            pass
        return {"ok": True, "skipped": False, "session_id": sid, "seq": saved.get("seq"), "day": day, "kind": kind}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "day": day, "kind": kind}


def request_document(paper: dict, platform: str = "", timeout_s: int = 150) -> dict:
    """K694：只有用户明确要文件/文档时才走豆包或 WorkBuddy 工作台生成并取回文档。
    优先交给可用工作台；没有可用工作台时落到本地 Markdown 并如实说明，不假装工作台生成。"""
    if not paper or not paper.get("ok", True):
        return {"ok": False, "error": "没有可整理的简报内容"}
    day = paper.get("day") or datetime.date.today().isoformat()
    kind = paper.get("kind") or "morning"
    label = KIND_LABELS.get(kind, "简报")
    title = "%s_%s" % (label, day)
    body = paper.get("text") or paper.get("content") or ""
    if isinstance(body, dict):
        body = str(body.get("headline") or "") or json.dumps(body, ensure_ascii=False)
    prompt = (
        "请把下面这份 %s %s 的桌宠秘书式汇报稿整理成一份正式文档（Word 或 Markdown 均可），保存到当前工作目录，文件名用「%s」。\n"
        "要求：保留全部事实和来源，不要编造新内容；文档结构清晰、方便存档；完成后把文档保存的绝对路径告诉我。\n\n"
        "===== 汇报稿原文 =====\n%s"
    ) % (day, label, title, body)
    task_id = ""
    used = ""
    reply_text = ""
    artifacts: list[dict] = []
    try:
        from ..assistant import hub_bridge
        res = hub_bridge.dispatch_document_task(prompt, title="整理%s文档 %s" % (label, day), preferred=platform)
        if res and res.get("ok") and res.get("task_id"):
            task_id = str(res.get("task_id") or "")
            used = str(res.get("platform") or "")
            deadline = time.time() + max(10, int(timeout_s or 150))
            while time.time() < deadline and task_id:
                row = hub_bridge.task_by_id(task_id)
                st = str((row or {}).get("status") or "")
                if st in ("done", "failed", "cancelled"):
                    reply_text = str((row or {}).get("reply_text") or (row or {}).get("result") or "")
                    artifacts = hub_bridge.list_task_artifacts(task_id) or []
                    if st == "done":
                        return {"ok": True, "platform": used, "task_id": task_id, "status": st,
                                "artifacts": artifacts, "reply": reply_text, "title": title}
                    break
                time.sleep(2.0)
    except Exception as exc:  # noqa: BLE001
        reply_text = "工作台派活失败：%s" % exc
    # 工作台不可用/失败/超时：本地落一份 Markdown，明确标注不是工作台生成
    try:
        from ..assistant import lead as _lead
        out_dir = _lead.hub_db_path().parent / "documents"
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / ("%s.md" % title)
        fp.write_text("# %s\n\n%s\n" % (title, body), encoding="utf-8")
        return {"ok": True, "platform": "local", "task_id": task_id,
                "status": "local_fallback" if not task_id else "failed_or_timeout",
                "artifacts": artifacts or [{"title": fp.name, "path": str(fp)}],
                "reply": reply_text, "local_path": str(fp), "title": title,
                "note": ("工作台没能按时生成文档，我先把这份内容存成了本地 Markdown（不是工作台生成的）：%s" % fp)
                        if task_id else ("当前没有可用的 AI 工作台，我把内容先存成了本地 Markdown（不是工作台生成的）：%s" % fp)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "生成文档失败：%s" % exc, "task_id": task_id, "reply": reply_text}


def maybe_tick(now: datetime.datetime | None = None) -> dict:
    """后台线程每分钟调用。到点且当天没生成过 → 生成并投递一次。"""
    now = now or datetime.datetime.now()
    cfg = _sched_cfg()
    out = {"ok": True, "generated": [], "auto": cfg["auto"]}
    if not cfg["auto"]:
        return out
    day = now.date().isoformat()
    hm = now.strftime("%H:%M")
    for kind, key, window in (("morning", "morning_time", (5, 12)), ("evening", "evening_time", (18, 24))):
        if not (window[0] <= now.hour < window[1]):
            continue
        if hm < cfg[key]:
            continue
        old = get_paper(kind, day)
        if old and old.get("delivered"):
            continue
        paper = old if old else generate_paper(kind, day, use_llm=True)
        if not paper.get("ok", True):
            continue
        res = deliver_paper(paper)
        out["generated"].append({"day": day, "kind": kind, "title": paper.get("title", ""),
                                 "delivery": res, "reused": bool(old)})
    return out