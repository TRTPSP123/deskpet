"""K684 专项验收：电脑体检（只读）+ 通用提醒/日历（.ics）+ 屏幕/剪贴板/截图助手。

隔离：临时数据目录 + 注入假系统/假截图/假 OCR/假剪贴板，不真动用户剪贴板、不截真实屏幕、不写生产库。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k684-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("DESKPET_LLM_API_KEY", None)
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

from app.core import (butler_commands as bc, butler_system as bs, daily_paper,  # noqa: E402
                      daily_planner, reminders, screen_assist)
from app import db  # noqa: E402

RESULTS: list[dict] = []
MB = 1024 * 1024


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""))


@contextlib.contextmanager
def patch(obj, **kw):
    old = {k: getattr(obj, k) for k in kw}
    for k, v in kw.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


class U:
    def __init__(self, total, used, free):
        self.total, self.used, self.free = total, used, free


TODAY = "2026-12-25"
TOMORROW = "2026-12-26"
NOW = _dt.datetime(2026, 12, 25, 10, 0, 0)


def _clear_tables():
    conn = db.get_conn()
    reminders._ensure(conn)
    conn.execute("DELETE FROM butler_reminders")
    conn.execute("DELETE FROM butler_calendar_events")
    conn.commit()


def main(tag: str) -> int:
    conn = db.get_conn()
    reminders._ensure(conn)

    # ===== A. 隔离与模块 =====
    ck("A1 隔离库生效", str(app_cfg.db_path).startswith(str(TMP)), str(app_cfg.db_path))
    ck("A2 新表已建", all(bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone())
                         for t in ("butler_reminders", "butler_calendar_events")))
    ck("A3 三个新模块可导入", all(x is not None for x in (bs, reminders, screen_assist)))

    # ===== B. 电脑体检（只读，注入假数据） =====
    seq = iter([(100, 100, 100), (110, 130, 140)])
    cpu = bs.cpu_info(times_fn=lambda: next(seq))
    if os.name == "nt":
        ck("B1 CPU 使用率计算", cpu["available"] and abs(cpu["percent"] - 85.7) < 0.2 and cpu["cores"] >= 1, cpu)
    else:
        ck("B1 CPU 使用率计算(非Win降级)", cpu["cores"] >= 1)
    cpu2 = bs.cpu_info(times_fn=lambda: None)
    ck("B2 CPU 取不到时降级", cpu2["available"] is False and cpu2["percent"] is None, cpu2)
    ck("B3 CPU 零增量不除零", bs.cpu_info(times_fn=lambda: (0, 0, 0))["percent"] is None)

    mem = bs.memory_info(raw_fn=lambda: (16 * 1024 ** 3, 4 * 1024 ** 3))
    ck("B4 内存计算", mem["available_flag"] and mem["total"] == 16 * 1024 ** 3
       and mem["used"] == 12 * 1024 ** 3 and abs(mem["percent"] - 75.0) < 0.1, mem)
    mem2 = bs.memory_info(raw_fn=lambda: None)
    ck("B5 内存取不到时降级", mem2["available_flag"] is False and mem2["percent"] is None, mem2)

    usage_map = {"C:": U(100 * MB, 90 * MB, 10 * MB), "D:": U(200 * MB, 50 * MB, 150 * MB)}
    disks = bs.disk_infos(roots=["C:", "D:", "Z:"], usage_fn=lambda r: usage_map[r])
    ck("B6 磁盘统计与缺失盘跳过", len(disks) == 2 and abs(disks[0]["percent"] - 90.0) < 0.1
       and abs(disks[1]["percent"] - 25.0) < 0.1 and disks[0]["root"].startswith("C"), disks)
    disks2 = bs.disk_infos(roots=["X:"], usage_fn=lambda r: U(0, 0, 0))
    ck("B7 容量为0的盘跳过", disks2 == [], disks2)

    b1 = bs.battery_info(raw_fn=lambda: {"ac": 0, "flag": 0, "percent": 45})
    ck("B8 电池使用中", b1["present"] and b1["percent"] == 45 and b1["charging"] is False and "电池" in b1["note"], b1)
    b2 = bs.battery_info(raw_fn=lambda: {"ac": 1, "flag": 8, "percent": 60})
    ck("B9 电池充电中", b2["present"] and b2["charging"] is True and "充电" in b2["note"], b2)
    b3 = bs.battery_info(raw_fn=lambda: {"ac": 1, "flag": 128, "percent": 255})
    ck("B10 台式机无电池", b3["present"] is False and "没有检测到电池" in b3["note"], b3)
    b4 = bs.battery_info(raw_fn=lambda: None)
    ck("B11 电池读取失败降级", b4["available"] is False, b4)

    procs = bs.top_processes(limit=5, runner=lambda s: json.dumps(
        [{"Name": "AppA", "Id": 11, "mem_mb": 300.4}, {"Name": "AppB", "Id": 12, "mem_mb": 120}]))
    ck("B12 占内存进程解析", len(procs) == 2 and procs[0]["name"] == "AppA" and procs[0]["pid"] == 11
       and abs(procs[0]["mem_mb"] - 300.4) < 0.01, procs)
    ck("B13 单进程 JSON 也能解析", len(bs.top_processes(runner=lambda s: '{"Name":"Solo","Id":1,"mem_mb":5}')) == 1)
    ck("B14 进程命令失败/脏数据降级", bs.top_processes(runner=lambda s: "") == []
       and bs.top_processes(runner=lambda s: "not json") == [])
    ck("B15 启动项过滤与只读读取", bs.startup_items(collector=lambda: [{"name": "A", "command": "a.exe", "source": "t"},
                                                                        {"command": "noname"}, "bad"]) ==
       [{"name": "A", "command": "a.exe", "source": "t"}] and isinstance(bs.startup_items(), list))

    # 大文件 / 重复文件
    scan = TMP / "syscan"
    (scan / ".git").mkdir(parents=True)
    (scan / "sub").mkdir(parents=True)
    (scan / "big.bin").write_bytes(b"x" * 2048)
    (scan / "small.txt").write_bytes(b"small")
    (scan / "sub" / "mid.dat").write_bytes(b"m" * 1500)
    (scan / ".git" / "skip.bin").write_bytes(b"g" * 4096)
    lf = bs.large_files(str(scan), limit=5, min_size_mb=0.001)
    names = [Path(x["path"]).name for x in lf["items"]]
    ck("B16 大文件扫描按大小倒序且跳过 .git", lf["ok"] and names == ["big.bin", "mid.dat"] and
       lf["total_found"] == 2 and lf["scanned"] >= 3, {"names": names, "scanned": lf["scanned"]})
    ck("B17 大文件阈值生效", bs.large_files(str(scan), min_size_mb=0.003)["items"] == [])
    ck("B18 大文件目录不存在报错", bs.large_files(str(TMP / "nope"), min_size_mb=0.001)["ok"] is False)
    lf_forbid = bs.large_files("C:\\", min_size_mb=1)
    ck("B19 大文件拒绝系统目录/盘符根", lf_forbid["ok"] is False and "安全" in lf_forbid.get("error", ""), lf_forbid)
    ck("B19b 大文件文本含不删除说明", "big.bin" in bs.large_files_text(str(scan), min_size_mb=0.001)
       and "没有删除" in bs.large_files_text(str(scan), min_size_mb=0.001)
       and "扫描没成" in bs.large_files_text(str(TMP / "nope")))

    dup = TMP / "dupscan"
    (dup / "sub").mkdir(parents=True)
    blob = b"A" * 2048
    (dup / "a.txt").write_bytes(blob)
    (dup / "sub" / "a_copy.txt").write_bytes(blob)
    (dup / "b.txt").write_bytes(b"B" * 2048)
    (dup / "u1.txt").write_bytes(b"u" * 10)
    (dup / "u2.txt").write_bytes(b"u" * 10)
    df = bs.duplicate_files(str(dup), min_size_mb=0.001)
    ck("B20 重复文件识别（同大小不同内容不误判）", df["ok"] and df["total_groups"] == 1
       and df["groups"][0]["size"] == 2048 and len(df["groups"][0]["files"]) == 2
       and df["wasted_bytes"] == 2048, df.get("groups"))
    df2 = bs.duplicate_files(str(dup), min_size_mb=0.000001)
    ck("B21 重复文件阈值生效（含 10B 小文件组）", df2["total_groups"] == 2, {"groups": df2["total_groups"]})
    pre = TMP / "dupprefix"
    pre.mkdir()
    (pre / "p1.bin").write_bytes(b"P" * 66000 + b"1" * 4000)
    (pre / "p2.bin").write_bytes(b"P" * 66000 + b"2" * 4000)
    ck("B21b 64KB 前缀相同但尾部不同不误判", bs.duplicate_files(str(pre), min_size_mb=0.001)["groups"] == [])
    clean = TMP / "clean"
    clean.mkdir()
    (clean / "only.txt").write_bytes(b"only" * 1000)
    ck("B22 无重复返回空组", bs.duplicate_files(str(clean), min_size_mb=0.001)["groups"] == [])
    ck("B23 重复文件安全检查", bs.duplicate_files("C:\\Windows", min_size_mb=0.001)["ok"] is False
       and bs.duplicate_files(str(TMP / "nope"), min_size_mb=0.001)["ok"] is False)
    ck("B24 重复文件文本提示不删除", "没有删除" in bs.duplicates_text(str(dup), min_size_mb=0.001)
       and "没发现重复文件" in bs.duplicates_text(str(clean), min_size_mb=0.001))

    # health_report 注入
    tseq = iter([(0, 100, 100), (10, 120, 140)])
    hr = bs.health_report(
        sample_sec=0.01, times_fn=lambda: next(tseq),
        memory_raw_fn=lambda: (1000 * MB, 100 * MB),
        disk_roots=["C:"], disk_usage_fn=lambda r: U(1000 * MB, 950 * MB, 50 * MB),
        battery_raw_fn=lambda: {"ac": 0, "flag": 0, "percent": 10},
        process_runner=lambda s: json.dumps([{"Name": "Heavy", "Id": 7, "mem_mb": 500}]),
        startup_collector=lambda: [{"name": "App", "command": "app.exe", "source": "测试"}],
    )
    concl = " ".join(hr["conclusions"])
    ck("B25 体检结论识别内存/磁盘/电量告警", "内存" in concl and "磁盘" in concl and "电池" in concl, concl)
    ck("B26 体检报告结构完整", hr["ok"] and "【电脑体检】" in hr["text"] and "CPU" in hr["text"]
       and "Heavy" in hr["text"] and "启动项：1 项" in hr["text"] and "只读" in hr["text"], hr["text"][:100])
    hr_ok = bs.health_report(
        sample_sec=0.01, times_fn=lambda: next(iter([(0, 100, 100), (50, 100, 150)])),
        memory_raw_fn=lambda: (16 * 1024 ** 3, 12 * 1024 ** 3),
        disk_roots=["C:"], disk_usage_fn=lambda r: U(100 * MB, 50 * MB, 50 * MB),
        battery_raw_fn=lambda: {"ac": 1, "flag": 8, "percent": 80},
        process_runner=lambda s: "", startup_collector=lambda: [],
    )
    ck("B27 正常机器无告警结论", "没发现明显的空间/内存/电量告警" in " ".join(hr_ok["conclusions"]), hr_ok["conclusions"])
    real_hr = bs.health_report(sample_sec=0.05)
    ck("B28 真实本机只读体检可运行", real_hr["ok"] and "【电脑体检】" in real_hr["text"]
       and "磁盘：" in real_hr["text"] and "电池：" in real_hr["text"], real_hr["text"][:160])
    ck("B29 真实磁盘文本可读", "磁盘空间" in bs.disks_text())
    ck("B30 真实电池文本可读", "电池" in bs.battery_text())

    # ===== C. 提醒解析 =====
    def pr(text):
        return reminders.parse_reminder(text, NOW)

    p = pr("明天9点提醒我开会")
    ck("C1 明天9点", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 9, 0) and p["text"] == "开会" and p["recur"] == "", p)
    p = pr("每天8点提醒我吃药")
    ck("C2 每天8点", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 8, 0) and p["recur"] == "daily" and p["text"] == "吃药", p)
    p = pr("10分钟后提醒我关火")
    ck("C3 相对分钟", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 25, 10, 10) and p["text"] == "关火", p)
    p = pr("半小时后提醒我收衣服")
    ck("C4 半小时后", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 25, 10, 30) and p["text"] == "收衣服", p)
    p = pr("明天下午3点半提醒我开会")
    ck("C5 明天下午3点半", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 15, 30), p)
    p = pr("今晚8点提醒我关窗")
    ck("C6 今晚8点=20:00", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 25, 20, 0), p)
    p = pr("明天9:30提醒我交材料")
    ck("C7 冒号时间", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 9, 30) and p["text"] == "交材料", p)
    p = pr("明天提醒我开会")
    ck("C8 只说日期默认09:00", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 9, 0)
       and p["default_time"] is True and p["text"] == "开会", p)
    p = pr("今天9点提醒我开会")
    ck("C9 今天已过时间报错", p.get("ok") is False and "已经过了" in p.get("error", ""), p)
    p = pr("每周一9点提醒我开例会")
    ck("C10 每周一（周五算起下周一）", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 28, 9, 0)
       and p["recur"] == "weekly:0" and p["text"] == "开例会", p)
    p = pr("每月1号上午10点提醒我交房租")
    ck("C11 每月1号", p.get("ok") and p["dt"] == _dt.datetime(2027, 1, 1, 10, 0)
       and p["recur"] == "monthly:1" and p["text"] == "交房租", p)
    p = pr("每周三8点提醒我开会")
    ck("C12 每周三", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 30, 8, 0) and p["recur"] == "weekly:2", p)
    p = pr("每月31号9点提醒我盘点")
    ck("C13 每月31号", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 31, 9, 0) and p["recur"] == "monthly:31", p)
    ck("C13b 每月31号跨小月后仍回31号", reminders._next_recur("monthly:31", _dt.datetime(2027, 2, 28, 9, 0),
                                                        _dt.datetime(2027, 2, 28, 9, 0)) == _dt.datetime(2027, 3, 31, 9, 0))
    p = pr("每天早上7点提醒我跑步")
    ck("C14 每天早上7点", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 7, 0)
       and p["recur"] == "daily" and p["text"] == "跑步", p)
    p = pr("定个闹钟早上7点")
    ck("C15 闹钟无内容默认到点了", p.get("ok") and p["text"] == "到点了"
       and p["dt"] == _dt.datetime(2026, 12, 26, 7, 0), p)
    p = pr("提醒我 9点 开会")
    ck("C16 裸时间已过顺延到明天", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 9, 0) and p["text"] == "开会", p)
    p = pr("明天9点提醒我开会，谢谢")
    ck("C17 尾部礼貌词剥离", p.get("ok") and p["text"] == "开会", p)
    p = pr("明天9点开会")
    ck("C18 没提醒触发词不被当成提醒指令", p.get("ok") is False or bc.handle("明天9点开会", now=NOW) is None,
       {"parse": p, "handle": bc.handle("明天9点开会", now=NOW)})
    ck("C19 空/超长提醒拒绝", pr("   ")["ok"] is False and pr("提醒" + "啊" * 320)["ok"] is False)
    ck("C20 时间文案", reminders.format_when(_dt.datetime(2026, 12, 25, 20, 0), "", NOW) == "今天 20:00"
       and reminders.format_when(_dt.datetime(2026, 12, 26, 9, 0), "", NOW) == "明天 09:00"
       and reminders.format_when(_dt.datetime(2026, 12, 27, 8, 0), "daily", NOW) == "每天 08:00")
    p = pr("每周一提醒我开例会")
    ck("C21 周期只写星期默认09:00", p.get("ok") and p["default_time"] is True
       and p["dt"] == _dt.datetime(2026, 12, 28, 9, 0) and p["recur"] == "weekly:0", p)
    p = pr("明天九点半提醒我开会")
    ck("C22 中文数字时间", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 9, 30), p)
    p = pr("明天下午1点提醒我开会")
    ck("C23 下午1点=13:00", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 13, 0), p)
    p = pr("明天中午12点提醒我吃饭")
    ck("C24 中午12点", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 12, 0), p)
    p = pr("2小时后提醒我开会")
    ck("C25 相对小时", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 25, 12, 0), p)
    p = pr("明天晚上提醒我关灯")
    ck("C26 明晚默认20:00", p.get("ok") and p["dt"] == _dt.datetime(2026, 12, 26, 20, 0)
       and p["default_time"] is True, p)

    # ===== C-CRUD =====
    _clear_tables()
    r1 = reminders.add_reminder("明天9点提醒我开会", NOW)
    r2 = reminders.add_reminder("每天8点提醒我吃药", NOW)
    r3 = reminders.add_reminder("今天11点提醒我喝水", NOW)
    ck("C30 新增三条提醒", r1["ok"] and r2["ok"] and r3["ok"] and not r1["duplicate"]
       and r1["when"] == "明天 09:00" and "明天 09:00" in r1["reply"], [r1.get("reply"), r2.get("reply"), r3.get("reply")])
    r1b = reminders.add_reminder("明天9点提醒我开会", NOW)
    ck("C31 重复提醒去重", r1b["ok"] and r1b["duplicate"] and r1b["reminder"]["id"] == r1["reminder"]["id"]
       and any(x in r1b["reply"] for x in ("小本本", "记着", "已经记着")) and "这个提醒已经有了" not in r1b["reply"], r1b)
    items = reminders.list_reminders(now=NOW)
    ck("C32 列表按时间排序", [x["text"] for x in items] == ["喝水", "吃药", "开会"], [x["text"] for x in items])
    d25 = reminders.list_reminders(day=TODAY, now=NOW)
    d26 = reminders.list_reminders(day=TOMORROW, now=NOW)
    ck("C33 按天筛选", [x["text"] for x in d25] == ["喝水"] and [x["text"] for x in d26] == ["吃药", "开会"],
       {"25": [x["text"] for x in d25], "26": [x["text"] for x in d26]})
    ck("C34 列表文案含编号/时间", "#%d" % r1["reminder"]["id"] in reminders.format_reminder_list(items)
       and "每天 08:00" in reminders.format_reminder_list(items))
    ck("C35 错误时间不写入", reminders.add_reminder("今天9点提醒我开会", NOW)["ok"] is False
       and len(reminders.list_reminders(now=NOW)) == 3)
    ck("C36 关键词取消", reminders.cancel_reminder(keyword="开会")["ok"] is True
       and all(x["text"] != "开会" for x in reminders.list_reminders(now=NOW)))
    ck("C37 编号取消", reminders.cancel_reminder(reminder_id=r3["reminder"]["id"])["ok"] is True
       and [x["text"] for x in reminders.list_reminders(now=NOW)] == ["吃药"])
    ck("C38 取消不存在提醒报错", reminders.cancel_reminder(keyword="不存在xyz")["ok"] is False
       and reminders.cancel_reminder(reminder_id=999999)["ok"] is False)
    reminders.cancel_reminder(reminder_id=r2["reminder"]["id"])
    ck("C39 清空后列表文案", reminders.list_reminders(now=NOW) == []
       and "没有要提醒你的事" in reminders.format_reminder_list([])
       and "待提醒" not in reminders.format_reminder_list([]))

    # ===== C-FIRE =====
    _clear_tables()
    reminders.add_reminder("10分钟后提醒我关火", NOW)
    reminders.add_reminder("每天8点提醒我吃药", NOW)
    calls = []
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 25, 10, 5), deliver=lambda r: calls.append(r) or {"ok": True})
    ck("C40 未到点不触发", rr["count"] == 0 and calls == [], rr)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 25, 10, 10), deliver=lambda r: calls.append(r) or {"ok": True})
    ck("C41 一次性提醒到点触发", rr["count"] == 1 and rr["fired"][0]["text"] == "关火" and len(calls) == 1, rr)
    one = conn.execute("SELECT enabled, fired_at FROM butler_reminders WHERE text='关火'").fetchone()
    ck("C42 一次性提醒触发后停用", one["enabled"] == 0 and one["fired_at"] > 0, dict(one))
    rr2 = reminders.fire_due(now=_dt.datetime(2026, 12, 25, 10, 11), deliver=lambda r: {"ok": True})
    ck("C43 已触发的不重复投递", rr2["count"] == 0, rr2)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 8, 0), deliver=lambda r: {"ok": True})
    row = conn.execute("SELECT remind_at, recur, enabled, fired_at FROM butler_reminders WHERE text='吃药'").fetchone()
    nxt = _dt.datetime.fromtimestamp(row["remind_at"] / 1000.0)
    ck("C44 每天提醒触发后滚到次日", rr["count"] == 1 and nxt == _dt.datetime(2026, 12, 27, 8, 0)
       and row["enabled"] == 1 and row["fired_at"] > 0, {"rr": rr, "next": str(nxt)})
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 8, 0, 1), deliver=lambda r: {"ok": True})
    ck("C45 滚动后同一天不重复触发", rr["count"] == 0, rr)

    # 投递失败保留待投 + 成功补发
    reminders.add_reminder("明天11点提醒我寄快递", NOW)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 11, 0), deliver=lambda r: {"ok": False})
    row = conn.execute("SELECT enabled, fired_at FROM butler_reminders WHERE text='寄快递'").fetchone()
    ck("C46 投递失败不丢提醒", rr["count"] == 0 and len(rr["errors"]) == 1 and row["enabled"] == 1 and row["fired_at"] == 0, rr)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 11, 0), deliver=lambda r: {"ok": True})
    row = conn.execute("SELECT enabled FROM butler_reminders WHERE text='寄快递'").fetchone()
    ck("C47 失败后下次可补发", rr["count"] == 1 and row["enabled"] == 0, rr)
    reminders.add_reminder("明天11点半提醒我回电话", NOW)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 11, 30), deliver=lambda r: False)
    ck("C48 deliver 返回 False 视为失败", rr["count"] == 0 and len(rr["errors"]) == 1, rr)
    conn.execute("DELETE FROM butler_reminders WHERE text='回电话'")
    conn.commit()

    # 默认投递：写主会话消息
    from app.memory import store
    sid = "k684-reminder-session"
    try:
        store.create_session(sid, "default")
    except Exception:
        pass
    reminders.add_reminder("明天12点提醒我吃午饭", NOW, session_id=sid)
    rr = reminders.fire_due(now=_dt.datetime(2026, 12, 26, 12, 0))
    msg = conn.execute("SELECT role, content, source FROM messages WHERE session_id=? AND source=? ORDER BY id DESC LIMIT 1",
                       (sid, reminders.SRC)).fetchone()
    ck("C49 默认投递写主会话", rr["count"] == 1 and msg is not None and msg["role"] == "assistant"
       and "吃午饭" in msg["content"] and "⏰" not in msg["content"] and "到点提醒：" not in msg["content"], {"rr": rr, "msg": dict(msg) if msg else None})
    ck("C50 maybe_tick 包装正常", reminders.maybe_tick(now=NOW, deliver=lambda r: {"ok": True})["ok"] is True)

    # ===== D. .ics 日历 =====
    ck("D1 ICS 折行展开", reminders._unfold_ics("A:1\r\n 2\r\n\t3\r\nB:4") == ["A:123", "B:4"]
       and reminders._unfold_ics("D:折\r\r\n 叠内容") == ["D:折叠内容"])
    ics_text = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Test//K684//CN",
        "BEGIN:VEVENT", "UID:evt-1", "SUMMARY:周会\\, 讨论 K684", "DTSTART:20261226T090000",
        "DTEND:20261226T100000", "LOCATION:会议室 A", "DESCRIPTION:第一行\\n第二行", "END:VEVENT",
        "BEGIN:VEVENT", "UID:evt-2", "SUMMARY:全天团建", "DTSTART;VALUE=DATE:20261227",
        "DTEND;VALUE=DATE:20261228", "END:VEVENT",
        "BEGIN:VEVENT", "UID:evt-1", "SUMMARY:重复的周会", "DTSTART:20261226T090000", "END:VEVENT",
        "BEGIN:VEVENT", "SUMMARY:无 UID 的事件", "DTSTART:20261226T140000", "DURATION:PT1H", "END:VEVENT",
        "BEGIN:VEVENT", "SUMMARY:坏事件", "DTSTART:not-a-date", "END:VEVENT",
        "BEGIN:VEVENT", "SUMMARY:折叠标题", "DTSTART:20261228T113000Z", "DESCRIPTION:折",
        " 叠内容", "END:VEVENT", "END:VCALENDAR",
    ])
    ics_path = TMP / "calendar.ics"
    ics_path.write_bytes(ics_text.encode("utf-8"))
    _clear_tables()
    reminders.add_reminder("明天8点提醒我吃药", NOW)
    imp = reminders.import_ics(str(ics_path))
    ck("D2 导入 ICS 计数", imp["ok"] and imp["parsed"] == 5 and imp["imported"] == 4 and imp["skipped"] == 1
       and imp["error_count"] == 1, imp)
    ev26 = reminders.list_events(day=TODAY.replace("25", "26"))
    ck("D3 导入后按天查事件", len(ev26) == 2 and {e["summary"] for e in ev26} == {"周会, 讨论 K684", "无 UID 的事件"},
       [(e["summary"], e["start_local"]) for e in ev26])
    w = [e for e in ev26 if e["uid"] == "evt-1"][0]
    ck("D4 事件字段/转义/默认1小时结束", w["start_local"] == "2026-12-26 09:00" and w["end_local"] == "2026-12-26 10:00"
       and w["location"] == "会议室 A" and w["description"] == "第一行\n第二行", w)
    nu = [e for e in ev26 if e["summary"] == "无 UID 的事件"][0]
    ck("D5 无 UID 自动生成且默认+1h", nu["uid"].startswith("ics_") and nu["end_local"] == "2026-12-26 15:00", nu)
    ev27 = reminders.list_events(day="2026-12-27")
    ck("D6 全天事件跨天", len(ev27) == 1 and ev27[0]["summary"] == "全天团建"
       and ev27[0]["start_local"] == "2026-12-27 00:00" and ev27[0]["end_local"] == "2026-12-28 00:00", ev27)
    all_ev = reminders.list_events(limit=50)
    folded = [e for e in all_ev if e["summary"] == "折叠标题"]
    ck("D7 折叠属性与 UTC 事件导入", len(all_ev) == 4 and len(folded) == 1 and folded[0]["description"] == "折叠内容",
       [e["summary"] for e in all_ev])
    imp2 = reminders.import_ics(str(ics_path))
    ck("D8 重复导入去重", imp2["ok"] and imp2["imported"] == 0 and imp2["skipped"] == 5 and len(reminders.list_events(limit=50)) == 4, imp2)
    exp_path = TMP / "导出日历"
    exp = reminders.export_ics(str(exp_path))
    exp_file = Path(exp.get("path", ""))
    etxt = exp_file.read_text(encoding="utf-8") if exp_file.exists() else ""
    re_events, re_errors = reminders._parse_ics_events(etxt) if etxt else ([], ["missing"])
    ck("D9 导出 ICS 可回读", exp["ok"] and exp["count"] == 4 and exp_file.exists() and exp_file.suffix == ".ics"
       and "BEGIN:VCALENDAR" in etxt and "UID:evt-2" in etxt and "SUMMARY:全天团建" in etxt
       and len(re_events) == 4 and re_errors == [], {"exp": exp, "re": len(re_events), "errs": re_errors})
    ck("D10 导入/导出空路径报错", reminders.export_ics("")["ok"] is False and reminders.import_ics("")["ok"] is False)
    ck("D11 导入不存在/非ICS/坏事件报错", reminders.import_ics(str(TMP / "missing.ics"))["ok"] is False
       and reminders.import_ics(str(scan / "small.txt"))["ok"] is False)
    bad_ics = TMP / "bad.ics"
    bad_ics.write_text("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:坏\r\nDTSTART:oops\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
                       encoding="utf-8")
    bad = reminders.import_ics(str(bad_ics))
    ck("D12 全是坏事件时明确报错", bad["ok"] is False and "没有可导入" in bad.get("error", ""), bad)
    big_ics = TMP / "big.ics"
    big_ics.write_bytes(b"X" * (2 * 1024 * 1024 + 32))
    ck("D13 超大 ICS 拒绝", reminders.import_ics(str(big_ics))["ok"] is False
       and "2 MB" in reminders.import_ics(str(big_ics)).get("error", ""))

    # 日程合并 + 早报挂接
    ag = reminders.agenda_for_day(TOMORROW, NOW)
    ag_text = reminders.agenda_text(TOMORROW, NOW)
    ck("D14 单日日程合并事件与提醒", len(ag["events"]) == 2 and len(ag["reminders"]) == 1
       and ag["reminders"][0]["text"] == "吃药", {"e": len(ag["events"]), "r": len(ag["reminders"])})
    ck("D15 日程文案可读", "我帮你记着这些" in ag_text and "周会, 讨论 K684" in ag_text and "我到点喊你吃药" in ag_text
       and "09:00" in ag_text and "14:00" in ag_text and "提醒：吃药" not in ag_text, ag_text)
    ck("D16 无日程日返回空文案", reminders.agenda_text("2026-12-29", NOW) == "")
    m_title, m_text, m_content = daily_paper._morning_content(TOMORROW, {"items": []})
    ck("D17 早报有日程时追加日历节", "桌宠早报" in m_title and "另、日历与提醒" in m_text
       and "周会, 讨论 K684" in m_text and "吃药" in m_text and "agenda" in m_content, m_text[-260:])
    _t2, clean_text, clean_content = daily_paper._morning_content("2026-12-29", {"items": []})
    ck("D18 早报无日程时保持原样", "另、日历与提醒" not in clean_text and "三、小账本" in clean_text
       and "agenda" not in clean_content, clean_text[-160:])
    dur_ev, dur_err = reminders._parse_ics_events(
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:时长\r\nDTSTART:20261226T160000\r\nDURATION:PT45M\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    ck("D18b ICS DURATION 解析", not dur_err and len(dur_ev) == 1
       and (dur_ev[0]["end"] - dur_ev[0]["start"]).total_seconds() == 2700
       and reminders._parse_ics_duration("PT1H30M") == _dt.timedelta(minutes=90)
       and reminders._parse_ics_duration("bad") is None, dur_ev)
    gp = daily_paper.generate_paper("morning", TOMORROW, force=True, use_llm=False,
                                    news_provider=lambda limit=6: {"items": [], "source": ""})
    ck("D19 生成早报落库并含日程", gp.get("ok") and not gp.get("reused") and "另、日历与提醒" in gp.get("text", "")
       and "吃药" in gp.get("text", "") and daily_paper.get_paper("morning", TOMORROW) is not None, gp.get("title"))

    # ===== E. 截图 / OCR / 剪贴板模块 =====
    from PIL import Image, ImageDraw, ImageFont
    shot_dir = TMP / "shots"
    fake_img = Image.new("RGB", (120, 80), (20, 30, 40))
    sh1 = screen_assist.screenshot(save_dir=shot_dir, grab_fn=lambda: fake_img, now=NOW)
    sh2 = screen_assist.screenshot(save_dir=shot_dir, grab_fn=lambda: fake_img, now=NOW)
    ck("E1 截图保存与扩展名", sh1["ok"] and sh1["width"] == 120 and sh1["height"] == 80
       and Path(sh1["path"]).exists() and Path(sh1["path"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", sh1)
    ck("E2 同秒截图不覆盖", sh2["ok"] and sh2["path"] != sh1["path"] and Path(sh2["path"]).exists(), [sh1["path"], sh2["path"]])
    sh3 = screen_assist.screenshot(save_dir=shot_dir, grab_fn=lambda: (_ for _ in ()).throw(RuntimeError("grab boom")))
    ck("E3 截图失败返回原因", sh3["ok"] is False and "grab boom" in sh3.get("error", ""), sh3)

    o1 = screen_assist.ocr_image(str(TMP / "not_exist.png"), runner=lambda p: "x")
    ck("E4 OCR 图片不存在报错", o1["ok"] is False and "不存在" in o1.get("error", ""), o1)
    o2 = screen_assist.ocr_image(sh1["path"], runner=lambda p: "第一行\n第二行")
    ck("E5 OCR 正常返回文本", o2["ok"] and o2["text"] == "第一行\n第二行" and o2["engine"] == "injected", o2)
    o3 = screen_assist.ocr_image(sh1["path"], runner=lambda p: (0, "tuple 文本"))
    ck("E6 OCR runner 兼容 (code, text)", o3["ok"] and o3["text"] == "tuple 文本", o3)
    o4 = screen_assist.ocr_image(sh1["path"], runner=lambda p: (3, "引擎坏了"))
    ck("E7 OCR 失败返回错误", o4["ok"] is False and "引擎坏了" in o4.get("error", ""), o4)
    o5 = screen_assist.ocr_image(sh1["path"], runner=lambda p: (_ for _ in ()).throw(RuntimeError("ocr boom")))
    ck("E8 OCR 异常安全捕获", o5["ok"] is False and "ocr boom" in o5.get("error", ""), o5)
    if os.name == "nt":
        ocr_img = Image.new("RGB", (900, 260), "white")
        dr = ImageDraw.Draw(ocr_img)
        try:
            font = ImageFont.truetype("C:\\Windows\\Fonts\\msyh.ttc", 56)
        except Exception:
            font = ImageFont.load_default()
        dr.text((30, 90), "DeskPet 2026 测试", fill="black", font=font)
        ocr_path = TMP / "ocr_real.png"
        ocr_img.save(ocr_path)
        o_real = screen_assist.ocr_image(str(ocr_path))
        ck("E9 真实 Windows OCR 通道可调用", o_real["ok"] and o_real["engine"] == "windows_ocr"
           and "DeskPet" in o_real.get("text", "") and "2026" in o_real.get("text", ""), o_real)

    # 剪贴板底层（注入，不碰真实剪贴板）
    ck("E10 剪贴板读取封装", screen_assist.read_clipboard(lambda: "abc")["text"] == "abc"
       and screen_assist.read_clipboard(lambda: "")["empty"] is True)
    ck("E11 剪贴板异常/写入失败", screen_assist.read_clipboard(lambda: (_ for _ in ()).throw(RuntimeError("clip")))["ok"] is False
       and screen_assist.write_clipboard("x", lambda t: False)["ok"] is False
       and screen_assist.write_clipboard("abc", lambda t: True)["ok"] is True)

    # interpret_text 回退与模型注入
    from app.llm import client as llm_client
    with patch(llm_client, has_llm=lambda: False):
        it = screen_assist.interpret_text("今天要交周报，明天开会。", mode="summary")
    ck("E12 未接模型如实回退原文", it["ok"] and it["llm"] is False and "没接大模型" in it.get("note", "")
       and "周报" in it["text"], it)
    ck("E13 空文本与超长截断", screen_assist.interpret_text("   ")["ok"] is False
       and len(screen_assist.interpret_text("x" * 20000, llm_writer=lambda m, q, t: "")["text"]) <= 301)
    cap = {}
    def _stub_llm(mode, question, raw):
        cap.update(mode=mode, question=question, raw=raw)
        return "模型总结结果"
    it = screen_assist.interpret_text("原文", mode="translate", question="口语点", llm_writer=_stub_llm)
    ck("E14 注入模型透传 mode/question", it["ok"] and it["llm"] is True and it["text"] == "模型总结结果"
       and cap == {"mode": "translate", "question": "口语点", "raw": "原文"}, {"it": it, "cap": cap})
    it = screen_assist.interpret_text("原文", llm_writer=lambda m, q, t: (_ for _ in ()).throw(RuntimeError("llm boom")))
    ck("E15 模型异常回退原文不丢", it["ok"] and it["llm"] is False and "原文" in it["text"] and "llm boom" in it.get("note", ""), it)

    # ===== E-命令. 屏幕/剪贴板指令 =====
    CLIP = {"text": "剪贴板原始内容"}
    def fake_read(raw_fn=None):
        return {"ok": True, "text": CLIP["text"], "length": len(CLIP["text"]), "empty": not bool(CLIP["text"].strip())}
    def fake_write(text, raw_fn=None):
        CLIP["text"] = "" if text is None else str(text)
        return {"ok": True, "length": len(CLIP["text"]), "text": CLIP["text"]}
    fake_shot = {"ok": True, "path": str(shot_dir / "fake.png"), "width": 1920, "height": 1080}
    fake_ocr = {"ok": True, "text": "会议纪要：周五前提交周报", "path": fake_shot["path"], "engine": "fake"}
    interp_calls = []
    def fake_interp(text, mode="summary", question="", llm_writer=None):
        interp_calls.append((mode, text))
        return {"ok": True, "text": "【%s】%s" % (mode, text[:12]), "llm": True, "mode": mode}
    with patch(screen_assist, screenshot=lambda *a, **k: dict(fake_shot),
               ocr_image=lambda *a, **k: dict(fake_ocr), interpret_text=fake_interp,
               read_clipboard=fake_read, write_clipboard=fake_write):
        ok_shot = True
        for phrase in ("截屏", "截图", "截个图", "帮我截屏", "截一张图"):
            rr = bc.handle(phrase)
            ok_shot = ok_shot and bool(rr and rr["action"] == "screen_screenshot" and fake_shot["path"] in rr["reply"])
        ck("E20 多种截屏说法", ok_shot)
        rr = bc.handle("识屏")
        ck("E21 识屏返回文字", rr and rr["action"] == "screen_ocr" and "会议纪要" in rr["reply"]
           and fake_shot["path"] in rr["reply"], rr)
        rr = bc.handle("看看屏幕上写了什么")
        ck("E22 看屏幕指令", rr and rr["action"] == "screen_ocr" and "周五前提交周报" in rr["reply"])
        rr = bc.handle("总结屏幕")
        ck("E23 总结屏幕走 summary", rr and rr["action"] == "screen_interpret"
           and rr["data"]["interpret"]["text"].startswith("【summary】") and interp_calls[-1][0] == "summary", rr)
        rr = bc.handle("翻译屏幕上写了什么")
        ck("E24 翻译屏幕走 translate", rr and rr["action"] == "screen_interpret"
           and rr["data"]["interpret"]["text"].startswith("【translate】") and interp_calls[-1][0] == "translate", rr)
        rr = bc.handle("解释当前窗口")
        ck("E25 解释当前窗口走 explain", rr and rr["action"] == "screen_interpret"
           and rr["data"]["interpret"]["text"].startswith("【explain】"), rr)

        with patch(screen_assist, ocr_image=lambda *a, **k: {"ok": False, "error": "no_engine", "text": ""}):
            rr = bc.handle("识屏")
            ck("E26 OCR 失败保留截图路径", rr and rr["action"] == "screen_ocr" and "认字没成" in rr["reply"]
               and "no_engine" in rr["reply"] and fake_shot["path"] in rr["reply"], rr)
        with patch(screen_assist, screenshot=lambda *a, **k: {"ok": False, "error": "grab fail"}):
            rr = bc.handle("截屏")
            ck("E27 截屏失败友好提示", rr and rr["action"] == "screen_screenshot" and "截屏没成" in rr["reply"]
               and "grab fail" in rr["reply"], rr)
        with patch(screen_assist, ocr_image=lambda *a, **k: {"ok": True, "text": "  ", "path": fake_shot["path"]}):
            rr = bc.handle("识屏")
            ck("E28 屏幕上没文字时如实说", rr and "没认出文字" in rr["reply"], rr)

        CLIP["text"] = "剪贴板原始内容"
        rr = bc.handle("剪贴板里是什么")
        ck("E29 读剪贴板", rr and rr["action"] == "screen_clipboard_read" and "剪贴板原始内容" in rr["reply"]
           and "7 个字" in rr["reply"], rr)
        rr = bc.handle("看看剪贴板")
        ck("E30 看剪贴板别名", rr and rr["action"] == "screen_clipboard_read")
        CLIP["text"] = ""
        rr = bc.handle("剪贴板里是什么")
        ck("E31 剪贴板为空提示", rr and rr["action"] == "screen_clipboard_read" and "空的" in rr["reply"])
        with patch(screen_assist, read_clipboard=lambda *a, **k: {"ok": False, "error": "被占用", "text": ""}):
            rr = bc.handle("剪贴板里是什么")
            ck("E32 剪贴板读取失败提示", rr and "没读成" in rr["reply"] and "被占用" in rr["reply"])

        CLIP["text"] = ""
        rr = bc.handle("把测试文字复制到剪贴板")
        ck("E33 写剪贴板（把X复制到剪贴板）", rr and rr["action"] == "screen_clipboard_write"
           and CLIP["text"] == "测试文字" and "已经复制到剪贴板" in rr["reply"], {"rr": rr, "clip": CLIP["text"]})
        rr = bc.handle("把「带引号的文字」复制到剪贴板")
        ck("E34 写剪贴板去除书名/角引号", rr and rr["action"] == "screen_clipboard_write" and CLIP["text"] == "带引号的文字", CLIP)
        rr = bc.handle("复制到剪贴板：你好")
        ck("E35 写剪贴板（复制到剪贴板：X）", rr and rr["action"] == "screen_clipboard_write" and CLIP["text"] == "你好", CLIP)
        rr = bc.handle("复制到剪贴板")
        ck("E36 空内容写剪贴板提醒", rr and rr["action"] == "screen_clipboard_write" and "放什么" in rr["reply"])
        rr = bc.handle("清空剪贴板")
        ck("E37 清空剪贴板", rr and rr["action"] == "screen_clipboard_clear" and CLIP["text"] == "", CLIP)
        with patch(screen_assist, write_clipboard=lambda *a, **k: {"ok": False, "error": "写不进"}):
            rr = bc.handle("把 X 复制到剪贴板")
            ck("E38 写剪贴板失败提示", rr and "没成" in rr["reply"] and "写不进" in rr["reply"])

        CLIP["text"] = "需要总结的剪贴板内容"
        interp_calls.clear()
        rr = bc.handle("总结剪贴板")
        ck("E39 总结剪贴板", rr and rr["action"] == "screen_interpret"
           and rr["data"]["interpret"]["text"].startswith("【summary】") and "把剪贴板内容总结了一下" in rr["reply"], rr)
        rr = bc.handle("翻译剪贴板里的内容")
        ck("E40 翻译剪贴板", rr and rr["data"]["interpret"]["text"].startswith("【translate】"))
        rr = bc.handle("把剪贴板解释一下")
        ck("E41 解释剪贴板（倒装）", rr and rr["data"]["interpret"]["text"].startswith("【explain】"), rr)
        CLIP["text"] = ""
        rr = bc.handle("总结剪贴板")
        ck("E42 空剪贴板不总结", rr and "空的" in rr["reply"])

        CLIP["text"] = "1. 整理剪贴板文档\n2. 核对数据"
        rr = bc.handle("把剪贴板整理成待办")
        today_iso = _dt.date.today().isoformat()
        plans = daily_planner.summarize(today_iso)
        titles = [x["title"] for x in plans["plan_items"]]
        ck("E43 剪贴板整理成待办", rr and rr["action"] == "screen_clipboard_todo"
           and rr["data"]["plans"]["count"] == 2 and "整理剪贴板文档" in titles and "核对数据" in titles,
           {"rr": rr.get("reply"), "titles": titles})
        rr = bc.handle("把剪贴板整理成待办")
        ck("E44 剪贴板重复待办不重复加", rr and "没有新增" in rr["reply"], rr)
        CLIP["text"] = ""
        rr = bc.handle("把剪贴板整理成待办")
        ck("E45 空剪贴板不能整理待办", rr and "空的" in rr["reply"])

    # ===== F. 电脑体检/提醒/日历 指令路由 =====
    with patch(bs, health_report=lambda **k: {"ok": True, "text": "【电脑体检】stub", "conclusions": ["正常"]}):
        ok_health = all((bc.handle(x) or {}).get("action") == "system_health" and "stub" in (bc.handle(x) or {}).get("reply", "")
                        for x in ("电脑体检", "检查一下电脑", "看看电脑", "系统状态"))
        ck("F1 电脑体检多种说法", ok_health)
    with patch(bs, disks_text=lambda **k: "磁盘空间：stub"):
        ck("F2 磁盘空间命令", bc.handle("哪个盘满了")["action"] == "system_disks"
           and bc.handle("C盘还有多少空间")["action"] == "system_disks")
    with patch(bs, battery_text=lambda **k: "电池：66%"):
        ck("F3 电池命令", bc.handle("电池还有多少电")["action"] == "system_battery"
           and "不瞎编" in bc.handle("电池健康")["reply"])
    with patch(bs, startup_text=lambda **k: "启动项：stub"):
        ck("F4 启动项命令", bc.handle("启动项有哪些")["action"] == "system_startup")
    with patch(bs, top_processes=lambda limit=8: [{"name": "Heavy", "pid": 7, "mem_mb": 512.0}]):
        rr = bc.handle("哪个程序最占内存")
        ck("F5 占内存进程命令", rr and rr["action"] == "system_processes" and "Heavy" in rr["reply"]
           and "512 MB" in rr["reply"], rr)
    # 真实大文件/重复文件命令（临时目录）
    sys2 = TMP / "syscmd"
    sys2.mkdir()
    (sys2 / "huge_1mb.bin").write_bytes(b"z" * int(1.2 * MB))
    (sys2 / "note.txt").write_bytes(b"note")
    rr = bc.handle("找一下大于1MB的大文件 %s" % sys2)
    ck("F6 大文件命令", rr and rr["action"] == "system_large_files" and "huge_1mb.bin" in rr["reply"]
       and "没有删除" in rr["reply"], rr)
    dup2 = TMP / "dupcmd"
    (dup2 / "sub").mkdir(parents=True)
    bigblob = b"Q" * int(1.1 * MB)
    (dup2 / "dup_a.bin").write_bytes(bigblob)
    (dup2 / "sub" / "dup_b.bin").write_bytes(bigblob)
    rr = bc.handle("查重文件 %s" % dup2)
    ck("F7 重复文件命令", rr and rr["action"] == "system_duplicates" and "重复文件" in rr["reply"]
       and "dup_a.bin" in rr["reply"] and "没有删除" in rr["reply"], rr)
    with patch(bs, large_files_text=lambda **k: "大文件stub"):
        rr = bc.handle("找一下大于50MB的大文件 %s" % sys2)
        ck("F8 大文件阈值参数传递", rr and rr["action"] == "system_large_files"
           and rr["data"]["min_size_mb"] == 50.0, rr)
    ck("F9 非指令不被系统命令抢", bc.handle("今天心情不错") is None and bc.handle("今天吃什么") is None)

    # 提醒命令（只清提醒，保留 D 导入的日历事件用于去重验证）
    conn.execute("DELETE FROM butler_reminders")
    conn.commit()
    rr = bc.handle("明天9点提醒我开会", now=NOW)
    ck("F10 创建提醒", rr and rr["action"] == "reminder_add" and "明天 09:00" in rr["reply"]
       and rr["data"]["reminder"]["text"] == "开会", rr)
    rr = bc.handle("每天8点提醒我吃药", now=NOW)
    ck("F11 创建每天提醒", rr and rr["action"] == "reminder_add" and "每天 08:00" in rr["reply"], rr)
    rr = bc.handle("明天9点提醒我开会", now=NOW)
    ck("F12 重复提醒提示已有", rr and rr["action"] == "reminder_add" and rr["data"].get("duplicate") is True
       and any(x in rr["reply"] for x in ("小本本", "记着", "已经记着")) and "这个提醒已经有了" not in rr["reply"], rr)
    rr = bc.handle("今天11点提醒我喝水", now=NOW)
    ck("F13 今天稍后提醒", rr and rr["action"] == "reminder_add" and "今天 11:00" in rr["reply"], rr)
    rr = bc.handle("今天有什么提醒", now=NOW)
    ck("F14 今天提醒列表", rr and rr["action"] == "reminder_list" and "喝水" in rr["reply"]
       and "开会" not in rr["reply"], rr)
    rr = bc.handle("明天有什么提醒", now=NOW)
    ck("F15 明天提醒列表", rr and rr["action"] == "reminder_list" and "吃药" in rr["reply"] and "开会" in rr["reply"], rr)
    rr = bc.handle("我的提醒", now=NOW)
    ck("F16 全部提醒列表", rr and rr["action"] == "reminder_list" and all(x in rr["reply"] for x in ("喝水", "吃药", "开会")), rr)
    rr = bc.handle("取消提醒 喝水", now=NOW)
    ck("F17 取消提醒命令", rr and rr["action"] == "reminder_cancel" and rr["data"]["deleted"]["text"] == "喝水", rr)
    rr = bc.handle("取消提醒", now=NOW)
    ck("F18 不带参数取消会列出待提醒", rr and rr["action"] == "reminder_cancel_prompt"
       and "吃药" in rr["reply"] and len(rr["data"]["reminders"]) == 2, rr)
    rr = bc.handle("取消提醒 #99999", now=NOW)
    ck("F19 取消不存在提醒", rr and rr["action"] == "reminder_cancel" and "没找着" in rr["reply"]
       and "没取消成" not in rr["reply"], rr)
    rr = bc.handle("今天9点提醒我开会", now=NOW)
    ck("F20 已过时间提醒报错", rr and rr["action"] == "reminder_add_failed" and "已经过了" in rr["reply"], rr)
    rr = bc.handle("提醒我", now=NOW)
    ck("F21 没写时间提醒报错", rr and rr["action"] == "reminder_add_failed" and "没听懂" in rr["reply"], rr)
    rr = bc.handle("后天提醒我开会", now=NOW)
    ck("F22 只写日期提醒默认09:00", rr and rr["action"] == "reminder_add"
       and rr["data"].get("default_time") is True and "后天 09:00" in rr["reply"], rr)
    rr = bc.handle("每周一9点提醒我开例会", now=NOW)
    ck("F23 每周提醒命令", rr and rr["action"] == "reminder_add" and rr["data"]["reminder"]["recur"] == "weekly:0"
       and "每周一 09:00" in rr["reply"], rr)
    rr = bc.handle("定个闹钟早上7点", now=NOW)
    ck("F24 闹钟命令", rr and rr["action"] == "reminder_add" and rr["data"]["reminder"]["text"] == "到点了"
       and "07:00" in rr["reply"], rr)

    # 日历命令（复用 D 的 ics_path；当前表里有 D 的 4 条事件）
    rr = bc.handle("导入日历 %s" % ics_path, now=NOW)
    ck("F25 导入日历命令（已存在去重）", rr and rr["action"] == "calendar_import"
       and rr["data"]["imported"] == 0 and rr["data"]["skipped"] == 5, rr)
    # 清空后重新导入，验证命令能新增
    conn.execute("DELETE FROM butler_calendar_events")
    conn.commit()
    rr = bc.handle("导入日历 %s" % ics_path, now=NOW)
    ck("F26 导入日历命令新增", rr and rr["action"] == "calendar_import"
       and rr["data"]["imported"] == 4 and "新增 4 条" in rr["reply"], rr)
    rr = bc.handle("导入日历 不存在.ics", now=NOW)
    ck("F27 导入不存在日历报错", rr and rr["action"] == "calendar_import" and "没成" in rr["reply"], rr)
    rr = bc.handle("明天有什么安排", now=NOW)
    ck("F28 明天有什么安排=日历+提醒", rr and rr["action"] == "calendar_agenda"
       and all(x in rr["reply"] for x in ("周会, 讨论 K684", "吃药", "开会", "14:00")), rr)
    rr = bc.handle("明天日历", now=NOW)
    ck("F29 明天日历", rr and rr["action"] == "calendar_agenda" and "周会" in rr["reply"])
    rr = bc.handle("今天日程", now=NOW)
    ck("F30 旧「今天日程」仍归日程复盘", rr and rr["action"] == "schedule_summary", rr)
    rr = bc.handle("明天计划：写方案第二部分", now=NOW)
    ck("F31 旧「明天计划：」仍归计划录入", rr and rr["action"] == "schedule_plan_add", rr)
    exp_cmd = TMP / "exp_cmd"
    rr = bc.handle("导出日历 %s" % exp_cmd, now=NOW)
    ck("F32 导出日历命令", rr and rr["action"] == "calendar_export" and rr["data"]["ok"]
       and Path(rr["data"]["path"]).exists() and rr["data"]["count"] == 4, rr)
    rr = bc.handle("明天9点提醒我清理空间", now=NOW)
    ck("F33 提醒优先于体检/清理类关键词", rr and rr["action"] == "reminder_add"
       and rr["data"]["reminder"]["text"] == "清理空间", rr)
    rr = bc.handle("明天9点提醒我把测试文字复制到剪贴板", now=NOW)
    ck("F34 提醒优先于剪贴板写入", rr and rr["action"] == "reminder_add"
       and rr["data"]["reminder"]["text"] == "把测试文字复制到剪贴板", rr)
    rr = bc.handle("导出日历", now=NOW)
    ck("F35 导入/导出日历缺路径给提示", rr and rr["action"] == "calendar_export" and "没成" in rr["reply"]
       and bc.handle("导入日历", now=NOW)["action"] == "calendar_import", rr)

    # ===== G. API =====
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import butler as butler_api
        mini = FastAPI()
        mini.include_router(butler_api.router)
        client = TestClient(mini)
        with patch(bs, health_report=lambda **k: {"ok": True, "text": "API体检stub"}):
            j = client.get("/api/butler/system/health").json()
            ck("G1 体检 API", j.get("ok") is True and j.get("text") == "API体检stub", j)
        j = client.get("/api/butler/system/disks").json()
        ck("G2 磁盘 API", j.get("ok") is True and "磁盘空间" in j.get("text", ""), j)
        j = client.get("/api/butler/system/startup").json()
        ck("G3 启动项 API", j.get("ok") is True and isinstance(j.get("items"), list))
        with patch(bs, top_processes=lambda limit=8: [{"name": "P1", "pid": 1, "mem_mb": 10.0}]):
            j = client.get("/api/butler/system/processes", params={"limit": 3}).json()
            ck("G4 进程 API", j.get("ok") is True and j["items"][0]["name"] == "P1", j)
        j = client.get("/api/butler/system/large-files", params={"root": str(sys2), "min_size_mb": 1, "limit": 5}).json()
        ck("G5 大文件 API", j.get("ok") is True and any("huge_1mb.bin" in x["path"] for x in j.get("items", [])), j)
        j = client.get("/api/butler/system/duplicates", params={"root": str(dup2), "min_size_mb": 1}).json()
        ck("G6 重复文件 API", j.get("ok") is True and j.get("total_groups") == 1, j)
        j = client.post("/api/butler/reminders", json={"text": "明天9点提醒我API测试", "session_id": "api-s"}).json()
        rid = (j.get("reminder") or {}).get("id")
        ck("G7 新增提醒 API", j.get("ok") is True and rid and "明天 09:00" in j.get("reply", ""), j)
        j = client.get("/api/butler/reminders").json()
        ck("G8 提醒列表 API", j.get("ok") is True and any(x["id"] == rid for x in j.get("items", [])), j)
        j = client.post("/api/butler/reminders/cancel", json={"id": rid}).json()
        ck("G9 取消提醒 API", j.get("ok") is True and j["deleted"]["id"] == rid, j)
        j2 = client.post("/api/butler/reminders", json={"text": "明天9点提醒我DELETE测试"}).json()
        rid2 = (j2.get("reminder") or {}).get("id")
        j = client.delete("/api/butler/reminders/%s" % rid2).json()
        ck("G10 DELETE 提醒 API", j.get("ok") is True and j["deleted"]["id"] == rid2, j)
        j = client.get("/api/butler/calendar/events", params={"day": TOMORROW}).json()
        ck("G11 日历事件 API", j.get("ok") is True and len(j.get("events", [])) == 2, j)
        j = client.get("/api/butler/calendar/agenda", params={"day": TOMORROW}).json()
        ck("G12 单日议程 API", j.get("ok") is True and len(j.get("events", [])) == 2
           and len(j.get("reminders", [])) >= 1, {"e": len(j.get("events", [])), "r": len(j.get("reminders", []))})
        j = client.post("/api/butler/calendar/import", json={"path": str(ics_path)}).json()
        ck("G13 日历导入 API", j.get("ok") is True and j.get("imported") == 0 and j.get("skipped") == 5, j)
        exp_api = TMP / "exp_api.ics"
        j = client.post("/api/butler/calendar/export", json={"path": str(exp_api)}).json()
        ck("G14 日历导出 API", j.get("ok") is True and j.get("count") == 4 and exp_api.exists(), j)
        with patch(screen_assist, read_clipboard=fake_read, write_clipboard=fake_write):
            CLIP["text"] = ""
            j = client.post("/api/butler/screen/clipboard", json={"text": "API剪贴板"}).json()
            j2 = client.get("/api/butler/screen/clipboard").json()
            ck("G15 剪贴板 API 读写", j.get("ok") is True and j2.get("ok") is True
               and j2.get("text") == "API剪贴板", {"post": j, "get": j2})
        with patch(screen_assist, screenshot=lambda *a, **k: dict(fake_shot),
                   ocr_image=lambda *a, **k: dict(fake_ocr), interpret_text=lambda *a, **k: {"ok": True, "text": "API总结", "llm": True}):
            j = client.post("/api/butler/screen/screenshot").json()
            ck("G16 截图 API", j.get("ok") is True and j.get("path") == fake_shot["path"], j)
            j = client.post("/api/butler/screen/ocr", json={"path": "fake.png"}).json()
            ck("G17 OCR 指定图片 API", j.get("ok") is True and "会议纪要" in j.get("text", ""), j)
            j = client.post("/api/butler/screen/ocr", json={}).json()
            ck("G18 OCR 截当前屏 API", j.get("ok") is True and j.get("screenshot", {}).get("ok") is True
               and j.get("ocr", {}).get("ok") is True, j)
            j = client.post("/api/butler/screen/interpret", json={"text": "测试内容", "mode": "summary"}).json()
            ck("G19 文字解读 API", j.get("ok") is True and j.get("text") == "API总结", j)
            with patch(screen_assist, read_clipboard=fake_read):
                CLIP["text"] = "API剪贴板内容"
                j = client.post("/api/butler/screen/interpret", json={"use_clipboard": True, "mode": "summary"}).json()
                ck("G20 解读剪贴板 API", j.get("ok") is True and j.get("text") == "API总结"
                   and j.get("clipboard", {}).get("text") == "API剪贴板内容", j)
        with patch(bs, health_report=lambda **k: {"ok": True, "text": "【电脑体检】API指令stub"}):
            j = client.post("/api/butler/command", json={"text": "电脑体检"}).json()
            ck("G21 指令路由 API 新命令", j.get("ok") is True and j.get("matched") is True
               and j.get("action") == "system_health", j)
        j = client.post("/api/butler/command", json={"text": "今天好累"}).json()
        ck("G22 指令路由 API 普通闲聊不匹配", j.get("matched") is False, j)
    except Exception as exc:  # noqa: BLE001
        ck("G* API 测试执行", False, f"{type(exc).__name__}: {exc}")

    # ===== H. 接线检查 =====
    src_pro = (ROOT / "app" / "tasks" / "proactive.py").read_text(encoding="utf-8")
    src_paper = (ROOT / "app" / "core" / "daily_paper.py").read_text(encoding="utf-8")
    src_cmd = (ROOT / "app" / "core" / "butler_commands.py").read_text(encoding="utf-8")
    src_api = (ROOT / "app" / "api" / "butler.py").read_text(encoding="utf-8")
    ck("H1 主动线程已挂 reminders.maybe_tick", "reminders as _reminders" in src_pro and "_reminders.maybe_tick()" in src_pro)
    ck("H2 早报已挂日程与提醒", "agenda_for_day" in src_paper and "另、日历与提醒" in src_paper)
    ck("H3 screen 处理器排在 files 之前且提醒先行",
       0 < src_cmd.find("def _handle_screen") < src_cmd.find("def _handle_files")
       and "_handle_assistant, _handle_reminders, _handle_screen, _handle_system" in src_cmd
       and src_cmd.find("_handle_assistant, _handle_reminders, _handle_screen, _handle_system")
       < src_cmd.find("_handle_files, _handle_media"))
    ck("H4 新 API 路由齐全", all(x in src_api for x in ("/system/health", "/reminders", "/calendar/import",
                                                         "/screen/clipboard", "/screen/ocr")))
    ck("H5 新模块表齐全", all(bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone())
                            for t in ("butler_reminders", "butler_calendar_events")))

    # ===== 汇总 =====
    total = len(RESULTS)
    passed = sum(1 for x in RESULTS if x["ok"])
    failed = total - passed
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = {"suite": "k684_butler_next", "tag": tag, "generated_at": int(time.time() * 1000),
           "total": total, "passed": passed, "failed": failed,
           "items": RESULTS}
    out_path = out_dir / ("k684_butler_next_%s.json" % tag)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n==== K684 %s: %d/%d PASS, %d FAIL ====" % (tag, passed, total, failed))
    print("evidence:", out_path)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="final")
    args = ap.parse_args()
    raise SystemExit(main(args.tag))