"""K685 专项验收：提醒文案生活化/拟人口吻。

覆盖创建、重复、列表、取消、到点投递、闹钟、重复提醒、延迟补发、日程与早报挂接、指令与 API。
隔离：临时数据目录 + 临时库，不碰真实数据库、不真实投递。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k685-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("DESKPET_LLM_API_KEY", None)
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

from app import db  # noqa: E402
from app.core import butler_commands as bc, daily_paper, reminders  # noqa: E402

RESULTS: list[dict] = []
TODAY = "2026-12-25"
TOMORROW = "2026-12-26"
NOW = _dt.datetime(2026, 12, 25, 10, 0, 0)
BANNED = ("⏰", "到点提醒：", "待提醒", "已取消提醒", "提醒：吃药", "这个提醒已经有了")


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""))


def _clear():
    conn = db.get_conn()
    reminders._ensure(conn)
    conn.execute("DELETE FROM butler_reminders")
    conn.execute("DELETE FROM butler_calendar_events")
    conn.commit()


def _has_any(s: str, words) -> bool:
    return any(w in (s or "") for w in words)


def _clean(s: str) -> bool:
    return not any(b in (s or "") for b in BANNED)


def _rem(rid=1, text="吃药", hour=12, minute=0, recur="", late=None, enabled=True):
    dt = _dt.datetime(2026, 12, 25, hour, minute)
    d = {"id": rid, "text": text, "remind_at": reminders._to_ms(dt), "recur": recur,
         "enabled": enabled, "when": dt.strftime("%Y-%m-%d %H:%M")}
    if late is not None:
        d["late_minutes"] = late
    return d


def main(tag: str) -> int:
    conn = db.get_conn()
    reminders._ensure(conn)
    _clear()

    # ===== A. 创建 / 重复 =====
    r1 = reminders.add_reminder("明天9点提醒我开会", NOW)
    ck("A1 短任务创建口吻像人", r1.get("ok") and "明天 09:00" in r1["reply"] and "开会" in r1["reply"]
       and _has_any(r1["reply"], ("喊你开会", "叫你开会")) and _clean(r1["reply"]), r1.get("reply"))
    r2 = reminders.add_reminder("每天8点提醒我吃药", NOW)
    ck("A2 周期创建口吻像人", r2.get("ok") and "每天 08:00" in r2["reply"] and "吃药" in r2["reply"]
       and _has_any(r2["reply"], ("喊你吃药", "叫你吃药")) and _clean(r2["reply"]), r2.get("reply"))
    r3 = reminders.add_reminder("后天提醒我交报告", NOW)
    ck("A3 默认时间会先说明", r3.get("ok") and r3.get("default_time") is True
       and "你没说几点" in r3["reply"] and "后天 09:00" in r3["reply"] and "交报告" in r3["reply"], r3.get("reply"))
    r4 = reminders.add_reminder("定个闹钟早上7点", NOW)
    ck("A4 闹钟创建口吻像人", r4.get("ok") and "07:00" in r4["reply"]
       and _has_any(r4["reply"], ("叫你起床", "叫你", "喊你起来", "放心睡"))
       and "该到点了" not in r4["reply"] and _clean(r4["reply"]), r4.get("reply"))
    long_task = "把测试文字复制到剪贴板"
    r5 = reminders.add_reminder("明天9点提醒我" + long_task, NOW)
    ck("A5 长任务创建不硬套短句", r5.get("ok") and long_task in r5["reply"]
       and _has_any(r5["reply"], ("到点跟你说一声", "来喊你一声", "记在小本本上"))
       and _clean(r5["reply"]), r5.get("reply"))
    ck("A6 存库任务原文没被改", r1["reminder"]["text"] == "开会" and r2["reminder"]["text"] == "吃药"
       and r4["reminder"]["text"] == "到点了" and r5["reminder"]["text"] == long_task)
    dup = reminders.add_reminder("明天9点提醒我开会", NOW)
    ck("A7 重复提醒不机械", dup.get("ok") and dup.get("duplicate") is True
       and _has_any(dup["reply"], ("小本本", "还记着", "已经记着")) and _clean(dup["reply"])
       and "这个提醒已经有了" not in dup["reply"], dup.get("reply"))
    reps = {reminders.format_add_reply({"id": i, "text": "吃药"}, "明天 09:00") for i in range(1, 13)}
    same1 = reminders.format_add_reply({"id": 7, "text": "吃药"}, "明天 09:00")
    same2 = reminders.format_add_reply({"id": 7, "text": "吃药"}, "明天 09:00")
    ck("A8 同一提醒措辞固定、不同提醒有变化", same1 == same2 and len(reps) >= 2 and all(_clean(x) for x in reps),
       {"n": len(reps), "same": same1})

    # ===== B. 列表 / 取消 / 查询 =====
    rw = reminders.add_reminder("每周一9点提醒我开例会", NOW)
    rm = reminders.add_reminder("每月1号上午10点提醒我交房租", NOW)
    items = reminders.list_reminders(now=NOW)
    lst = reminders.format_reminder_list(items)
    ck("B1 列表像手写小本本", "我手头记着 %d 条提醒" % len(items) in lst and "#%d" % r1["reminder"]["id"] in lst
       and "每天 08:00" in lst and "想撤掉哪条" in lst and _clean(lst), lst)
    ck("B2 列表周期标签生活化", "（每天这个点）" in lst and "（每周一）" in lst and "（每月）" in lst
       and "（重复）" not in lst, lst)
    empty = reminders.format_reminder_list([])
    ck("B3 空列表口吻轻松", "没有要提醒你的事" in empty and "清清爽爽" in empty and _clean(empty), empty)
    rr = bc.handle("取消提醒 吃药", now=NOW)
    ck("B4 取消成功像人说话", rr and rr["action"] == "reminder_cancel" and rr["data"]["deleted"]["text"] == "吃药"
       and _has_any(rr["reply"], ("撤掉", "不提醒", "划掉")) and "吃药" in rr["reply"]
       and "每天 08:00" in rr["reply"] and _clean(rr["reply"]), rr["reply"] if rr else rr)
    rr = bc.handle("取消提醒 #99999", now=NOW)
    ck("B5 取消找不到不冷冰冰", rr and rr["action"] == "reminder_cancel" and "没找着" in rr["reply"]
       and "编号/关键词" in rr["reply"] and "没取消成" not in rr["reply"], rr["reply"] if rr else rr)
    rr = bc.handle("取消提醒", now=NOW)
    ck("B6 取消无参数会问哪条", rr and rr["action"] == "reminder_cancel_prompt"
       and "要撤哪一条" in rr["reply"] and "手头记着" in rr["reply"] and "开会" in rr["reply"], rr["reply"] if rr else rr)
    rr = bc.handle("今天有什么提醒", now=NOW)
    ck("B7 某天没提醒口吻自然", rr and rr["action"] == "reminder_list"
       and "这天没有要提醒你的事" in rr["reply"] and _clean(rr["reply"]), rr["reply"] if rr else rr)
    rr = bc.handle("明天有什么提醒", now=NOW)
    ck("B8 某天列表口吻自然", rr and rr["action"] == "reminder_list"
       and "这天我记着这些" in rr["reply"] and "开会" in rr["reply"], rr["reply"] if rr else rr)

    # ===== C. 到点投递 =====
    m_am = reminders.format_due_message(_rem(1, "吃药", 8, 0))
    ck("C1 早晨提醒像人", "吃药" in m_am and _has_any(m_am, ("早呀", "早上好", "该吃药了", "记得吃药"))
       and _clean(m_am), m_am)
    m_noon = reminders.format_due_message(_rem(2, "吃午饭", 12, 0))
    ck("C2 中午提醒像人", "吃午饭" in m_noon and _has_any(m_noon, ("到点", "时间", "喊你", "记得"))
       and _clean(m_noon), m_noon)
    m_eve = reminders.format_due_message(_rem(3, "关灯", 20, 0))
    ck("C3 晚上提醒像人", "关灯" in m_eve and _has_any(m_eve, ("这个点", "忙完", "时间到", "别忘了"))
       and _clean(m_eve), m_eve)
    m_recur = reminders.format_due_message(_rem(4, "吃药", 8, 0, recur="daily"))
    ck("C4 每天提醒像老朋友", "吃药" in m_recur and _has_any(m_recur, ("又到这个点", "照旧", "老时间"))
       and _clean(m_recur), m_recur)
    long_text = "下午要去接孩子放学"
    m_recur_long = reminders.format_due_message(_rem(5, long_text, 16, 0, recur="daily"))
    ck("C5 周期长句不硬套该…了", long_text in m_recur_long and "该下午" not in m_recur_long
       and _has_any(m_recur_long, ("又到这个点", "老时间", "到点咯")) and _clean(m_recur_long), m_recur_long)
    m_alarm = reminders.format_due_message(_rem(6, "到点了", 7, 0))
    ck("C6 闹钟不念该到点了", _has_any(m_alarm, ("起床", "起来")) and "该到点了" not in m_alarm
       and "07:00" in m_alarm and _clean(m_alarm), m_alarm)
    m_long = reminders.format_due_message(_rem(7, long_text, 14, 0))
    ck("C7 长句提醒完整保留原文", long_text in m_long and "该下午" not in m_long and _clean(m_long), m_long)
    m_late = reminders.format_due_message(_rem(8, "寄快递", 11, 0, late=25))
    ck("C8 延迟一会儿诚实补喊", "寄快递" in m_late and "耽搁" in m_late and "补喊" in m_late
       and "本来该在" not in m_late and _clean(m_late), m_late)
    m_vlate = reminders.format_due_message(_rem(9, "寄快递", 11, 0, late=300))
    ck("C9 延迟很久说清原定时间", "寄快递" in m_vlate and "本来该在" in m_vlate and "补上" in m_vlate
       and "刚才" not in m_vlate and "12月25日 11:00" in m_vlate and _clean(m_vlate), m_vlate)
    one = _rem(10, "喝水", 15, 0)
    ck("C10 同一提醒投递措辞稳定", reminders.format_due_message(one) == reminders.format_due_message(one)
       and reminders.format_due_message(one))
    due_set = {reminders.format_due_message(_rem(i, "喝水", 15, 0)) for i in range(1, 25)}
    ck("C11 同类提醒措辞不千篇一律", len(due_set) >= 2 and all(_clean(x) and "喝水" in x for x in due_set),
       {"n": len(due_set)})
    samples = [m_am, m_noon, m_eve, m_recur, m_recur_long, m_alarm, m_long, m_late, m_vlate]
    ck("C12 所有样例无机械通知词", all(_clean(x) for x in samples)
       and not any("提醒你：" in x for x in samples), samples)

    # fire_due 传延迟分钟 & 状态机不变
    _clear()
    reminders.add_reminder("10分钟后提醒我关火", NOW)
    got = []
    reminders.fire_due(now=NOW + _dt.timedelta(minutes=30),
                       deliver=lambda r: got.append(r) or {"ok": True})
    ck("C13 到点触发带上延迟分钟", len(got) == 1 and got[0]["text"] == "关火"
       and got[0]["late_minutes"] == 20 and "耽搁" in reminders.format_due_message(got[0])
       and "关火" in reminders.format_due_message(got[0]), got)
    row = conn.execute("SELECT enabled, fired_at FROM butler_reminders WHERE text='关火'").fetchone()
    ck("C14 口吻改了触发状态不变", row["enabled"] == 0 and row["fired_at"] > 0, dict(row))

    # 默认投递写主会话
    from app.memory import store
    sid = "k685-reminder-session"
    try:
        store.create_session(sid, "default")
    except Exception:
        pass
    reminders.add_reminder("明天12点提醒我吃午饭", NOW, session_id=sid)
    reminders.fire_due(now=_dt.datetime(2026, 12, 26, 12, 0))
    msg = conn.execute("SELECT role, content, source FROM messages WHERE session_id=? AND source=? ORDER BY id DESC LIMIT 1",
                       (sid, reminders.SRC)).fetchone()
    ck("C15 默认投递内容生活化且来源不变", msg is not None and msg["role"] == "assistant"
       and "吃午饭" in msg["content"] and _clean(msg["content"]), dict(msg) if msg else None)

    # ===== D. 日程 / 早报 =====
    _clear()
    ics = TMP / "cal.ics"
    ics.write_bytes(("\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", "UID:e1", "SUMMARY:周会",
        "DTSTART:20261226T090000", "DTEND:20261226T100000", "END:VEVENT", "END:VCALENDAR",
    ])).encode("utf-8"))
    reminders.import_ics(str(ics))
    reminders.add_reminder("每天8点提醒我吃药", NOW)
    reminders.add_reminder("明天14点提醒我把测试文字复制到剪贴板", NOW)
    reminders.add_reminder("定个闹钟早上7点", NOW)
    ag = reminders.agenda_text(TOMORROW, NOW)
    ck("D1 日程开头像人说话", "我帮你记着这些" in ag and "的日历与提醒" not in ag and "周会" in ag, ag)
    ck("D2 日程短任务写成喊你", "08:00 我到点喊你吃药" in ag and "（每天这个点）" in ag
       and "提醒：吃药" not in ag, ag)
    ck("D3 日程长任务不硬套喊你", "14:00 我到点跟你说：把测试文字复制到剪贴板" in ag, ag)
    ck("D4 日程闹钟单独说叫你起来", "07:00 到点叫你起来" in ag and "该到点了" not in ag, ag)
    m_title, m_text, m_content = daily_paper._morning_content(TOMORROW, {"items": []})
    ck("D5 早报保留栏目名、正文生活化", "另、日历与提醒" in m_text
       and "我到点喊你吃药" in m_text and "我到点跟你说：把测试文字复制到剪贴板" in m_text
       and "提醒：吃药" not in m_text and "agenda" in m_content,
       {"has_head": "另、日历与提醒" in m_text,
        "has_rem": "我到点喊你吃药" in m_text, "no_old": "提醒：吃药" not in m_text,
        "has_agenda": "agenda" in m_content})
    _t2, clean_text, clean_content = daily_paper._morning_content("2026-12-29", {"items": []})
    ck("D6 早报无日程保持原样", "另、日历与提醒" not in clean_text and "我帮你记着这些" not in clean_text
       and "agenda" not in clean_content)

    # ===== E. 指令 / API =====
    _clear()
    rr = bc.handle("明天9点提醒我开会", now=NOW)
    ck("E1 对话创建提醒口吻生活化", rr and rr["action"] == "reminder_add"
       and "明天 09:00" in rr["reply"] and "开会" in rr["reply"] and _clean(rr["reply"]), rr["reply"] if rr else rr)
    rr = bc.handle("明天有什么安排", now=NOW)
    ck("E2 对话查安排口吻生活化", rr and rr["action"] == "calendar_agenda"
       and "我帮你记着这些" in rr["reply"] and "开会" in rr["reply"] and "提醒：开会" not in rr["reply"],
       rr["reply"] if rr else rr)
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import butler as butler_api
        mini = FastAPI()
        mini.include_router(butler_api.router)
        client = TestClient(mini)
        j = client.post("/api/butler/reminders", json={"text": "明天9点提醒我API测试"}).json()
        ck("E3 API 创建提醒同样生活化", j.get("ok") is True and "明天 09:00" in j.get("reply", "")
           and "API测试" in j.get("reply", "") and _clean(j.get("reply", "")), j.get("reply"))
        rid = (j.get("reminder") or {}).get("id")
        jc = client.post("/api/butler/reminders/cancel", json={"id": rid}).json()
        ck("E4 API 取消错误也像人说话", jc.get("ok") is True and jc.get("deleted", {}).get("id") == rid)
        j2 = client.post("/api/butler/reminders/cancel", json={"id": 999999}).json()
        ck("E5 API 找不到提醒不冷冰冰", j2.get("ok") is False and "没找着" in j2.get("error", "")
           and "没取消成" not in j2.get("error", ""), j2)
    except Exception as exc:
        ck("E3-E5 API 接口验证", False, "API 测试异常：%s" % exc)

    # ===== F. 错误文案与边界 =====
    p_empty = reminders.parse_reminder("   ", NOW)
    p_long = reminders.parse_reminder("提醒" + "啊" * 320, NOW)
    p_notime = reminders.parse_reminder("提醒我开会", NOW)
    ck("F1 空/超长报错像人说话", p_empty.get("ok") is False and "内容还没说呢" in p_empty.get("error", "")
       and p_long.get("ok") is False and "300 字以内" in p_long.get("error", ""), [p_empty, p_long])
    ck("F2 没听懂保留原提示词", p_notime.get("ok") is False and "没听懂" in p_notime.get("error", "")
       and "明天9点提醒我开会" in p_notime.get("error", ""), p_notime)
    punct = reminders.format_due_message(_rem(11, "开会！", 15, 0))
    ck("F3 带标点任务不硬塞短句", "开会！" in punct and "该开会！了" not in punct and _clean(punct), punct)
    m_disabled = reminders.format_reminder_list([{**_rem(12, "关火", 10, 0, enabled=False),
                                                   "when": "今天 10:00"}])
    ck("F4 已提醒过的历史条目说人话", "已经提醒过啦" in m_disabled and "已停" not in m_disabled, m_disabled)
    ck("F5 BANNED 词表覆盖有效", all(_clean(reminders.format_due_message(_rem(i, "吃药", 9, 0))) for i in range(1, 30)))

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / ("k685_reminder_tone_%s.json" % tag)
    out_path.write_text(json.dumps({
        "tag": tag, "total": len(RESULTS), "passed": passed, "failed": failed,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n==== K685 %s: %d/%d PASS, %d FAIL ====" % (tag, passed, len(RESULTS), failed))
    print("evidence: %s" % out_path)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="dev")
    args = ap.parse_args()
    sys.exit(main(args.tag))