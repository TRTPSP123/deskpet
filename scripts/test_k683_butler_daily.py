"""K683 专项验收：桌宠生活管家（AI 管家开关/媒体/文件/日程/记账/早报晚报）。

隔离：临时数据目录 + mock 启动器/播放控制/大模型，不碰生产库，不真的开浏览器/软件。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k683-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("DESKPET_LLM_API_KEY", None)
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

from app.core import butler_commands as bc  # noqa: E402
from app.core import butler_files, daily_paper, daily_planner, money_book, pc_control  # noqa: E402
from app import settings_store, db  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""))


# ---------- mock 外部副作用 ----------
OPENED: list[tuple] = []
pc_control._open_url = lambda u: (OPENED.append(("url", u)) or True)
pc_control._open_path = lambda p: (OPENED.append(("path", p)) or True)
pc_control._launch_exe = lambda e: (OPENED.append(("exe", e)) or True)

from app.core import music_listen  # noqa: E402
PLAY_CALLS: list[str] = []


async def _fake_control(act):
    PLAY_CALLS.append(act)
    return {"ok": True, "performed": True, "action": act, "has_session": True}


music_listen.control = _fake_control
daily_paper._llm_polish = lambda kind, title, draft, llm_writer=None: (
    llm_writer(kind, title, draft) if llm_writer else draft)

FAKE_NEWS = {"ok": True, "source": "测试热点", "items": [
    {"title": "桌宠行业今日测试新闻 A", "detail": "细节 A", "url": "", "category": "平台生态"},
    {"title": "测试新闻 B", "detail": "细节 B", "url": "", "category": "电子宠物"},
]}
daily_paper.hot_topics.load_pack = lambda *a, **k: {"pack_date": "2026-12-25", "items": [
    {"title": "桌宠行业今日测试新闻 A", "facts": ["细节 A"], "category_label": "平台生态"},
    {"title": "测试新闻 B", "facts": ["细节 B"], "category_label": "电子宠物"},
    {"title": "测试新闻 C", "facts": ["细节 C"]},
]}

TODAY = "2026-12-25"
TOMORROW = "2026-12-26"
NOW = _dt.datetime(2026, 12, 25, 10, 0, 0)


def main() -> int:
    # ===== A. 数据库/隔离 =====
    conn = db.get_conn()
    ck("A1 隔离库生效", str(app_cfg.db_path).startswith(str(TMP)))
    pc_control.set_assistant_enabled(False)
    ck("A2 初始 AI 管家关", pc_control.assistant_enabled() is False)

    # ===== B. AI 管家开关与对话路由 =====
    r = bc.handle("打开 AI 管家")
    ck("B1 打开 AI 管家", r and r["action"] == "assistant_on" and pc_control.assistant_enabled() is True, r)
    ck("B2 状态查询", "开着" in bc.handle("AI 管家开着吗")["reply"])
    r = bc.handle("关闭 AI 管家")
    ck("B3 关闭 AI 管家", r and r["action"] == "assistant_off" and pc_control.assistant_enabled() is False)
    r = bc.handle("打开AI管家，帮我整理本周周报")
    ck("B4 打开并带任务转发", r and r["action"] == "assistant_on" and r.get("forward_text") == "整理本周周报"
       and pc_control.assistant_enabled() is True, r)
    r = bc.handle("小桌，开启 AI 管家")
    ck("B5 唤醒词+开启", r and r["action"] == "assistant_on" and not r.get("forward_text"))
    pc_control.set_assistant_enabled(False)
    r = bc.handle("AI 管家状态")
    ck("B6 状态关", "关着" in r["reply"])
    ck("B7 普通闲聊不接管", bc.handle("今天好累") is None and bc.handle("今天天气不错") is None)

    # 对话入口：纯指令直接返回 deskpet_butler，不调用模型
    from app.llm import reply as reply_mod
    from app.assistant import lead as lead_mod, task_memory as task_memory_mod
    from app.memory import store
    sid = "k683-session"
    store.create_session(sid, "default")
    orig_sync = task_memory_mod.sync_task_ledger
    task_memory_mod.sync_task_ledger = lambda *a, **k: None
    orig_lead = lead_mod.generate_reply
    lead_calls = []
    lead_mod.generate_reply = lambda s, c, **k: (lead_calls.append(c) or {"reply": "总管收到：" + c, "crisis": None, "source": "assistant_lead"})
    try:
        out = reply_mod.generate_reply(sid, "关闭 AI 管家")
        ck("B8 generate_reply 指令直达", out.get("source") == "deskpet_butler" and "已关闭" in out.get("reply", ""), out)
        ck("B8b 未开启时不调用总管", lead_calls == [])
        out = reply_mod.generate_reply(sid, "打开AI管家，帮我整理本周周报")
        ck("B9 开关+任务交给总管", out.get("source") == "assistant_lead" and out.get("reply") == "总管收到：整理本周周报"
           and pc_control.assistant_enabled() is True, {"out": out, "calls": lead_calls})
        ck("B9b 总管收到的是剥离后的任务", lead_calls[-1] == "整理本周周报")
    finally:
        task_memory_mod.sync_task_ledger = orig_sync
        lead_mod.generate_reply = orig_lead
    pc_control.set_assistant_enabled(False)

    # ===== C. 媒体 =====
    OPENED.clear()
    r = pc_control.search_media("music", "周杰伦 晴天", "qqmusic")
    ck("C1 音乐搜索 URL 编码", r["ok"] and "y.qq.com" in r["url"] and "%E5%91%A8" in r["url"], r)
    ck("C1b 默认服务", pc_control.search_media("video", "三体")["service"] == "bilibili")
    ck("C1c 未知服务回落默认", pc_control.search_media("music", "晴天", "不存在的平台")["service"] == "qqmusic")
    ck("C1d 空搜索词报错", pc_control.search_media("music", "  ")["ok"] is False)
    OPENED.clear()
    r = bc.handle("打开QQ音乐搜索播放周杰伦")
    ck("C2 指定平台命令", r and r["action"] == "media_search" and "QQ音乐" in r["reply"] and "周杰伦" in r["reply"]
       and any("y.qq.com" in x[1] for x in OPENED), {"r": r, "opened": OPENED})
    OPENED.clear()
    r = bc.handle("搜索视频 三体")
    ck("C3 搜索视频", r and r["action"] == "media_search" and "哔哩哔哩" in r["reply"] and "三体" in r["reply"])
    OPENED.clear()
    r = bc.handle("打开音乐软件搜索周杰伦")
    ck("C4 打开音乐软件搜索", r and r["action"] == "media_search" and "周杰伦" in r["reply"] and OPENED)
    OPENED.clear()
    r = bc.handle("打开音乐软件播放音乐")
    ck("C5 只打开音乐软件", r and r["action"] == "media_open" and any(x[1] == "https://y.qq.com/" for x in OPENED))
    OPENED.clear()
    r = bc.handle("打开B站")
    ck("C6 打开指定平台主页", r and r["action"] == "media_open" and any("bilibili.com" in x[1] for x in OPENED))
    OPENED.clear()
    r = bc.handle("播放七里香")
    ck("C7 播放歌名→音乐搜索", r and r["action"] == "media_search" and "七里香" in r["reply"])
    PLAY_CALLS.clear()
    r = bc.handle("暂停")
    ck("C8 暂停走 async 控制", r and r["action"] == "media_control" and r.get("data", {}).get("ok") and PLAY_CALLS == ["pause"], r)
    r = bc.handle("下一首")
    ck("C8b 下一首", r and PLAY_CALLS[-1] == "next")
    async def _no_session(act):
        return {"ok": False, "performed": False, "action": act, "error": "没有会话"}
    music_listen.control = _no_session
    r = bc.handle("播放")
    ck("C9 无播放器如实失败", r and r["data"]["ok"] is False and "没控制成功" in r["reply"], r)
    music_listen.control = _fake_control
    ck("C10 open_target 白名单常用程序", pc_control.open_target("记事本").get("ok") is True)

    # ===== D. 文件管家 =====
    # D0 保护目录（临时目录在 AppData 下，文件用例内放宽 appdata 保护）
    ck("D0a 盘符根受保护", butler_files.is_forbidden(Path("C:/")) is True)
    ck("D0b Windows 目录受保护", butler_files.is_forbidden(Path("C:/Windows/System32")) is True)
    ck("D0c AppData 受保护", butler_files.is_forbidden(Path.home() / "AppData" / "Local") is True)
    butler_files.PROTECTED_PARTS.discard("appdata")
    work = TMP / "work"
    (work / "sub").mkdir(parents=True)
    (work / "empty_dir").mkdir()
    (work / "a.jpg").write_text("x", encoding="utf-8")
    (work / "b.pdf").write_text("x", encoding="utf-8")
    (work / "c.mp4").write_text("x", encoding="utf-8")
    (work / "d.mp3").write_text("x", encoding="utf-8")
    (work / "e.zip").write_text("x", encoding="utf-8")
    (work / "f.exe").write_text("x", encoding="utf-8")
    (work / "g.xyz").write_text("x", encoding="utf-8")
    (work / "report_2026.pdf").write_text("x", encoding="utf-8")
    (work / "junk.tmp").write_text("x", encoding="utf-8")
    (work / "old.log").write_text("x", encoding="utf-8")
    (work / ".hidden").write_text("x", encoding="utf-8")
    (work / "~$lock.docx").write_text("x", encoding="utf-8")
    (work / "sub" / "nested_report.pdf").write_text("x", encoding="utf-8")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "skip_report.pdf").write_text("x", encoding="utf-8")

    r = butler_files.search_files("report", root=str(work))
    names = [x["name"] for x in r["items"]]
    ck("D1 搜索文件命中与排序", r["ok"] and "report_2026.pdf" in names and "nested_report.pdf" in names, names)
    ck("D1b 不搜进 node_modules", "skip_report.pdf" not in names)
    r = butler_files.search_files("report", root=str(work), exts=["pdf"])
    ck("D1c 扩展名过滤", r["ok"] and all(x["name"].endswith(".pdf") for x in r["items"]))
    r = butler_files.search_files("", root=str(work))
    ck("D1d 空搜索词拒绝", r["ok"] is False)

    plan = butler_files.plan_organize(str(work), mode="type")
    ck("D2 整理计划分类", plan["ok"] and plan["count"] == 8 and (work / "a.jpg").exists())
    cats = {Path(o["src"]).name: o["category"] for o in plan["ops"]}
    ck("D2b 分类正确", cats.get("a.jpg") == "图片" and cats.get("b.pdf") == "文档" and cats.get("c.mp4") == "视频"
       and cats.get("d.mp3") == "音乐" and cats.get("e.zip") == "压缩包" and cats.get("f.exe") == "安装包"
       and cats.get("g.xyz") == "其他", cats)
    r = butler_files.organize(str(work), mode="type", dry_run=False)
    ck("D3 整理落盘", r["ok"] and r["moved_count"] == 8 and (work / "图片" / "a.jpg").exists()
       and not (work / "a.jpg").exists() and r.get("op_id"), r)
    ck("D3b 隐藏/临时文件不参与整理", (work / ".hidden").exists() and (work / "junk.tmp").exists())
    r2 = butler_files.organize(str(work), mode="type", dry_run=False)
    ck("D3c 重复整理不重复移动", r2["ok"] and r2["moved_count"] == 0)
    u = butler_files.undo_operation(r["op_id"])
    ck("D4 撤销整理", u["ok"] and (work / "a.jpg").exists() and not (work / "图片" / "a.jpg").exists(), u)
    u2 = butler_files.undo_operation(r["op_id"])
    ck("D4b 不能重复撤销", u2["ok"] is False)

    # 扩展名模式 + 重名不覆盖
    (work / "DUP.txt").write_text("1", encoding="utf-8")
    (work / "TXT").mkdir()
    (work / "TXT" / "DUP.txt").write_text("2", encoding="utf-8")
    r = butler_files.organize(str(work), mode="ext", dry_run=True)
    dup_op = [o for o in r["ops"] if o["src"].endswith("DUP.txt")]
    ck("D5 扩展名模式+重名自动编号", dup_op and dup_op[0]["dst"].endswith("DUP (1).txt"), dup_op)
    # 按日期模式计划
    date_plan = butler_files.plan_organize(str(work), mode="date")
    ck("D5b 日期模式目录 YYYY-MM", all(len(Path(o["category"]).name) == 7 and "-" in o["category"] for o in date_plan["ops"]))

    # 清理：只移不删
    plan = butler_files.plan_cleanup(str(work))
    ck("D6 清理预览计数", plan["ok"] and plan["junk_count"] >= 2 and plan["empty_dir_count"] >= 1, plan)
    r = butler_files.cleanup(str(work), dry_run=False)
    ck("D7 清理移到回收站", r["ok"] and r["moved_count"] >= 3 and not (work / "junk.tmp").exists()
       and not (work / "old.log").exists() and Path(r["trash_dir"]).exists(), r)
    u = butler_files.undo_operation(r["op_id"])
    ck("D7b 撤销清理", u["ok"] and (work / "junk.tmp").exists() and (work / "old.log").exists()
       and (work / "empty_dir").exists(), u)

    # 复制/移动/粘贴
    dest = TMP / "dest"
    dest.mkdir()
    r = butler_files.transfer("copy", [str(work / "a.jpg")], str(dest))
    ck("D8 复制文件", r["ok"] and r["done_count"] == 1 and (dest / "a.jpg").exists() and (work / "a.jpg").exists())
    r = butler_files.transfer("copy", [str(work / "a.jpg")], str(dest))
    ck("D8b 复制重名不覆盖", r["ok"] and (dest / "a (1).jpg").exists())
    r = butler_files.transfer("move", [str(work / "g.xyz")], str(dest))
    ck("D9 移动文件+日志", r["ok"] and (dest / "g.xyz").exists() and not (work / "g.xyz").exists() and r.get("op_id"))
    u = butler_files.undo_operation(r["op_id"])
    ck("D9b 撤销移动", u["ok"] and (work / "g.xyz").exists())
    r = butler_files.transfer("copy", [str(dest)], str(work / "a.jpg"))
    ck("D10 目标为文件拒绝", r["ok"] is False)
    r = butler_files.transfer("move", [str(work)], str(work / "sub"))
    ck("D10b 不能移进自身子目录", r["ok"] is False and any("自身" in x.get("why", "") for x in r["errors"]))

    # 文件指令
    OPENED.clear()
    r = bc.handle("搜索文件 report_2026 在 %s" % work)
    ck("D11 对话搜文件并打开", r and r["action"] == "files_search" and "report_2026.pdf" in r["reply"]
       and any(x[0] == "path" and "report_2026.pdf" in x[1] for x in OPENED), r)
    r = bc.handle("搜索文件 不存在的文件xyz")
    ck("D11b 搜不到如实说", r and r["action"] == "files_search" and "没找到" in r["reply"])
    r = bc.handle("打开文件夹 %s" % work)
    ck("D12 打开文件夹", r and r["action"] == "files_open" and any(x[1] == str(work.resolve()) for x in OPENED))
    # 清理临时状态以便整理命令测试
    for name in ("junk.tmp", "old.log", "empty_dir", "DUP.txt"):
        p = work / name
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            try:
                p.rmdir()
            except Exception:
                pass
    r = bc.handle("预览整理 %s" % work)
    ck("D13 整理预览不落盘", r and r["action"] == "files_organize" and "预览" in r["reply"] and (work / "b.pdf").exists(), r)
    r = bc.handle("整理文件夹 %s" % work)
    ck("D14 对话整理落盘", r and r["action"] == "files_organize" and "整理完成" in r["reply"]
       and (work / "文档" / "b.pdf").exists(), r)
    r = bc.handle("撤销")
    ck("D15 对话撤销上次文件操作", r and r["action"] == "files_undo" and "已撤销" in r["reply"] and (work / "b.pdf").exists(), r)
    r = bc.handle("把 %s 复制到 %s" % (work / "a.jpg", dest))
    ck("D16 对话复制", r and r["action"] == "files_transfer" and "复制完成" in r["reply"], r)
    r = bc.handle("整理文件夹 C:\\Windows")
    ck("D17 受保护目录拒绝", r and "受保护" in r["reply"])

    # ===== E. 日程 =====
    r = bc.handle("今天计划：写周报、买菜、健身", now=NOW)
    ck("E1 记计划", r and r["action"] == "schedule_plan_add" and r["data"]["count"] == 3, r)
    r = bc.handle("今天计划：写周报", now=NOW)
    ck("E1b 计划去重", r and r["data"]["count"] == 0 and len(r["data"]["duplicates"]) == 1)
    r = bc.handle("加待办：\n1. 准备周会\n2. 修桌宠 bug", now=NOW)
    ck("E1c 编号待办解析", r and r["data"]["count"] == 2 and any(x["title"] == "准备周会" for x in r["data"]["added"]), r)
    r = bc.handle("我今天上午完成了周报，下午在写方案，晚饭没吃，临时去开了个会", now=NOW)
    ck("E2 实际进展分类", r and r["action"] == "schedule_actual", r)
    st = {x["title"]: x["status"] for x in r["data"]["added"]}
    ck("E2b 已完成/进行中/未完成/突发均识别",
       st.get("周报") == "done" and st.get("写方案") == "ongoing" and st.get("晚饭没吃") == "pending"
       and st.get("去开了个会") == "unexpected", st)
    s = daily_planner.summarize(TODAY)
    ck("E3 计划与实际自动对照", s["counts"]["planned_total"] == 5 and s["counts"]["planned_done"] >= 1
       and any(p["title"] == "写周报" and p["effective_status"] == "done" for p in s["plan_items"]), s["counts"])
    ck("E3b 四类计数正确", s["counts"]["actual_done"] == 1 and s["counts"]["actual_ongoing"] == 1
       and s["counts"]["actual_pending"] == 1 and s["counts"]["actual_unexpected"] == 1, s["counts"])
    r = bc.handle("把买菜标记完成", now=NOW)
    ck("E4 按名标记完成", r and r["action"] == "schedule_plan_done" and r["data"]["title"] == "买菜", r)
    r = bc.handle("今天日程", now=NOW)
    ck("E5 今日日程复盘", r and r["action"] == "schedule_summary" and "日程复盘" in r["reply"]
       and "进行中" in r["reply"] and "突发" in r["reply"])
    r = bc.handle("报备一下，今天完成了方案评审，正在整理会议纪要", now=NOW)
    ck("E5b 报备句式", r and r["action"] == "schedule_actual"
       and any(x["title"] == "方案评审" and x["status"] == "done" for x in r["data"]["added"]), r)
    c = daily_planner.carry_over_unfinished(TODAY, TOMORROW)
    ck("E6 未收尾结转到明天", c["count"] >= 3 and any(x["title"] == "健身" for x in daily_planner.list_items(TOMORROW, "plan"))
       and not any(x["title"] in ("写周报", "买菜") for x in daily_planner.list_items(TOMORROW, "plan")), c)
    r = bc.handle("明天计划：写方案第二部分", now=NOW)
    ck("E6b 明天计划落到明天", r and r["data"]["day"] == TOMORROW)
    ck("E7 普通闲聊/问句不误记", bc.handle("今天吃什么", now=NOW) is None and bc.handle("今天心情不错", now=NOW) is None)

    # ===== F. 记账 =====
    r = bc.handle("记一笔 午饭 25元", now=NOW)
    ck("F1 记一笔支出", r and r["action"] == "money_add" and r["data"]["entry"]["amount_cents"] == 2500
       and r["data"]["entry"]["category"] == "餐饮" and r["data"]["entry"]["note"] == "午饭", r)
    r = bc.handle("今天打车花了32.5", now=NOW)
    ck("F2 自然报账无单位", r and r["data"]["entry"]["amount_cents"] == 3250 and r["data"]["entry"]["category"] == "交通", r)
    r = bc.handle("今天支出18元买了个水杯", now=NOW)
    ck("F2b 支出触发", r and r["data"]["entry"]["amount_cents"] == 1800 and r["data"]["entry"]["category"] in ("购物", "日用"), r)
    r = bc.handle("收到工资5000元", now=NOW)
    ck("F3 收入记账", r and r["data"]["entry"]["kind"] == "income" and r["data"]["entry"]["amount_cents"] == 500000
       and r["data"]["entry"]["category"] == "工资", r)
    p = money_book.parse_report("记一笔 可乐 1块5")
    ck("F4 块角换算", p and p["amount_cents"] == 150, p)
    p = money_book.parse_report("记一笔 停车 5毛")
    ck("F4b 毛换算", p and p["amount_cents"] == 50, p)
    ck("F5 问价不记账", money_book.parse_report("这个多少钱？") is None and money_book.parse_report("午饭25元贵不贵？") is None)
    before = len(money_book.list_entries())
    r = bc.handle("今天好累", now=NOW)
    after = len(money_book.list_entries())
    ck("F6 不报不记", r is None and before == after)
    r = bc.handle("今天账目", now=NOW)
    ck("F7 今日账目汇总", r and r["action"] == "money_summary" and r["data"]["expense_cents"] == 7550
       and r["data"]["income_cents"] == 500000 and r["data"]["by_category"][0]["cents"] == 3250, r)
    r = bc.handle("本月账目", now=NOW)
    ck("F7b 本月汇总", r and r["action"] == "money_summary" and r["data"]["entry_count"] >= 4)
    r = bc.handle("删掉最后一笔账", now=NOW)
    ck("F8 删除最后一笔", r and r["action"] == "money_delete" and r["data"]["deleted"]["amount_cents"] == 500000)
    ck("F8b 删除后收入归零", money_book.summary(day=TODAY)["income_cents"] == 0)

    # ===== G. 早报/晚报 =====
    p = daily_paper.generate_paper("morning", TODAY, force=True, use_llm=False, news_provider=lambda limit=6: FAKE_NEWS)
    ck("G1 早报生成", p["ok"] and p["title"].startswith("桌宠早报") and "今日要闻" in p["text"]
       and "测试新闻" in p["text"] and "今日计划" in p["text"] and "小账本" in p["text"], p)
    p2 = daily_paper.generate_paper("morning", TODAY, force=False, use_llm=False)
    ck("G1b 同日复用不重生成", p2.get("reused") is True and p2["generated_at"] == p["generated_at"])
    p3 = daily_paper.generate_paper("morning", TODAY, force=True, use_llm=True,
                                    llm_writer=lambda kind, title, draft: "【大模型润色】\n" + draft,
                                    news_provider=lambda limit=6: FAKE_NEWS)
    ck("G1c 大模型润色可注入", p3["source"] == "llm+local" and p3["text"].startswith("【大模型润色】"))
    e = daily_paper.generate_paper("evening", TODAY, force=True, use_llm=False, news_provider=lambda limit=6: FAKE_NEWS)
    ck("G2 晚报生成", e["ok"] and "今天的大事件" in e["text"] and "已完成" in e["text"] and "进行中" in e["text"]
       and "未完成" in e["text"] and "突发" in e["text"] and "计划对照" in e["text"] and "明天留意" in e["text"], e)
    e2 = daily_paper.generate_paper("evening", TODAY, force=True, use_llm=False, news_provider=lambda limit=6: {"ok": False, "items": []})
    ck("G2b 无资讯不硬凑", "暂时没抓到达标的外部资讯" in daily_paper.generate_paper("morning", "2026-12-24", force=True, use_llm=False, news_provider=lambda limit=6: {"ok": False, "items": []})["text"])
    ck("G3 无数据日不编造", "还没记到实际发生的事" in daily_paper.generate_paper("evening", "2026-12-01", force=True, use_llm=False, news_provider=lambda limit=6: {"ok": False, "items": []})["text"])

    # 定时与投递
    settings_store.set("butler.paper.auto", "1")
    settings_store.set("butler.paper.morning_time", "08:00")
    settings_store.set("butler.paper.evening_time", "21:00")
    t = daily_paper.maybe_tick(_dt.datetime(2026, 12, 26, 7, 30))
    ck("G4 未到点不生成", t["generated"] == [] and daily_paper.get_paper("morning", "2026-12-26") is None)
    t = daily_paper.maybe_tick(_dt.datetime(2026, 12, 26, 8, 1))
    ck("G5 到点生成并投递早报", len(t["generated"]) == 1 and t["generated"][0]["kind"] == "morning"
       and t["generated"][0]["delivery"]["ok"] and daily_paper.get_paper("morning", "2026-12-26")["delivered"] is True, t)
    t2 = daily_paper.maybe_tick(_dt.datetime(2026, 12, 26, 8, 20))
    ck("G5b 同一天不重复投递", t2["generated"] == [])
    t = daily_paper.maybe_tick(_dt.datetime(2026, 12, 26, 21, 5))
    ck("G6 到点生成晚报", len(t["generated"]) == 1 and t["generated"][0]["kind"] == "evening")
    msgs = store.get_messages(store and __import__("app.core.main_session", fromlist=["current"]).current(), limit=20)
    ck("G6b 早报/晚报写进主会话", sum(1 for m in msgs if m.get("source") == "daily_paper") == 2,
       [(m.get("role"), m.get("source")) for m in msgs])
    settings_store.set("butler.paper.auto", "0")
    t = daily_paper.maybe_tick(_dt.datetime(2026, 12, 27, 8, 5))
    ck("G7 关闭自动任务后不触发", t["generated"] == [] and daily_paper.get_paper("morning", "2026-12-27") is None)
    settings_store.set("butler.paper.auto", "1")
    r = bc.handle("看早报", now=NOW)
    ck("G8 对话看早报", r and r["action"] == "paper_morning" and "桌宠早报" in r["reply"])
    r = bc.handle("看晚报", now=NOW)
    ck("G8b 对话看晚报", r and r["action"] == "paper_evening" and "计划对照" in r["reply"])
    r = bc.handle("生成明天的早报", now=NOW)
    ck("G8c 对话生成指定日早报", r and r["action"] == "paper_morning" and r["reply"].startswith("【桌宠早报"))

    # ===== H. API 路由 =====
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import butler as butler_api
        mini = FastAPI()
        mini.include_router(butler_api.router)
        client = TestClient(mini)
        OPENED.clear()
        ck("H1 GET status", client.get("/api/butler/status").json().get("ok") is True)
        j = client.post("/api/butler/assistant", json={"enabled": True}).json()
        ck("H2 POST assistant", j.get("assistant_enabled") is True)
        j = client.post("/api/butler/assistant", json={"enabled": False}).json()
        ck("H2b 关闭 assistant", j.get("assistant_enabled") is False)
        j = client.post("/api/butler/media/search", json={"kind": "music", "query": "晴天", "service": "netease"}).json()
        ck("H3 媒体搜索 API", j.get("ok") and "music.163.com" in j.get("url", ""), j)
        j = client.post("/api/butler/files/search", json={"query": "report", "root": str(work)}).json()
        ck("H4 文件搜索 API", j.get("ok") and j.get("total", 0) >= 1)
        j = client.post("/api/butler/files/organize", json={"folder": str(work), "dry_run": True}).json()
        ck("H5 整理预览 API", j.get("ok") and j.get("dry_run") is True)
        j = client.post("/api/butler/daily/plan", json={"text": "今天计划：API 测试任务", "day": TODAY}).json()
        ck("H6 日程计划 API", j.get("ok") and j.get("count") == 1, j)
        j = client.get("/api/butler/daily/summary", params={"day": TODAY}).json()
        ck("H7 日程总结 API", j.get("ok") and j["counts"]["planned_total"] >= 5)
        j = client.post("/api/butler/expenses/report", json={"text": "记一笔 地铁 4元", "day": TODAY}).json()
        ck("H8 记账 API", j.get("ok") and j["entry"]["amount_cents"] == 400, j)
        j = client.get("/api/butler/expenses/summary", params={"day": TODAY}).json()
        ck("H9 账目汇总 API", j.get("ok") and j["expense_cents"] >= 400)
        j = client.post("/api/butler/papers/generate", json={"kind": "morning", "day": TODAY, "force": True, "use_llm": False}).json()
        ck("H10 生成早报 API", j.get("ok") and "桌宠早报" in j.get("text", ""))
        j = client.get("/api/butler/papers", params={"day": TODAY}).json()
        ck("H11 列出报纸 API", j.get("ok") and len(j.get("papers", [])) == 2)
        j = client.post("/api/butler/command", json={"text": "AI 管家开着吗"}).json()
        ck("H12 指令路由 API", j.get("ok") and j.get("matched") is True and j.get("action") == "assistant_status")
        j = client.post("/api/butler/command", json={"text": "今天好累"}).json()
        ck("H12b 非指令 API 不匹配", j.get("matched") is False)
    except Exception as exc:  # noqa: BLE001
        ck("H* API 测试执行", False, f"{type(exc).__name__}: {exc}")

    # ===== I. 接线与设置 =====
    ck("I1 设置页有早报晚报配置", all(any(it["key"] == k for g in settings_store.SCHEMA for it in g["items"])
       for k in ("butler.paper.auto", "butler.paper.morning_time", "butler.paper.evening_time")))
    src_pro = (ROOT / "app" / "tasks" / "proactive.py").read_text(encoding="utf-8")
    ck("I2 主动线程已挂 daily_paper.maybe_tick", "daily_paper.maybe_tick" in src_pro)
    src_reply = (ROOT / "app" / "llm" / "reply.py").read_text(encoding="utf-8")
    ck("I3 回复入口已挂 butler 指令路由", "butler_commands" in src_reply and "forward_text" in src_reply)
    src_msg = (ROOT / "app" / "api" / "message.py").read_text(encoding="utf-8")
    ck("I4 echo/节奏排除 deskpet_butler", src_msg.count("deskpet_butler") >= 2)
    src_main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    ck("I5 main 已注册 butler API", "butler_api.router" in src_main)
    ck("I6 新表齐全", all(bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone())
       for t in ("daily_items", "money_entries", "daily_papers")))

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    print("\n== K683 %d/%d PASS ==" % (passed, len(RESULTS)))
    out_tag = "final"
    for i, a in enumerate(sys.argv):
        if a == "--tag" and i + 1 < len(sys.argv):
            out_tag = sys.argv[i + 1]
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"k683_butler_daily_{out_tag}.json"
    out.write_text(json.dumps({"suite": "K683", "day": TODAY, "passed": passed, "failed": failed,
                               "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("evidence:", out)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())