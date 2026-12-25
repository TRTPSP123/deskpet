# -*- coding: utf-8 -*-
"""K656 小桌养成：后端单测 + 边界/并发/异常语义/专注联动。

运行：python -X utf8 scripts/test_k656_care_next.py
输出：eval/autonomy/k656_care_next.json
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k656-care-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402

app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
app_cfg.llm_provider = "mock"
app_cfg.llm_active = ""

from app import db  # noqa: E402
from app.tasks import pet_care as pc  # noqa: E402
from app.api import pet_care as care_api  # noqa: E402
from app.api import features  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:220] if detail != "" else ""), flush=True)


def ts(y: int, mo: int, d: int, h: int = 12, mi: int = 0) -> int:
    return int(datetime.datetime(y, mo, d, h, mi, 0).timestamp() * 1000)


def fresh_db(tag: str) -> None:
    d = TMP / "appdata" / f"data-{tag}"
    d.mkdir(parents=True, exist_ok=True)
    app_cfg.data_dir = d
    app_cfg.db_path = d / "deskpet.db"
    db.close_conn()
    pc._reset_tables_cache_for_test()


def set_state(**kw) -> None:
    with pc._LOCK:
        conn = db.get_conn()
        cols = ", ".join(f"{k}=?" for k in kw)
        conn.execute(f"UPDATE pet_care_state SET {cols} WHERE id=1", tuple(kw.values()))
        conn.commit()


T0 = ts(2026, 12, 23, 12, 0)


def section_init() -> None:
    fresh_db("init")
    st = pc.state_snapshot(T0)
    ck("初始状态可用", st.get("ok") is True and st.get("level") == 1 and st.get("coins") == 20
       and st.get("exp") == 0 and st.get("affection") == 1 and st.get("title") == "刚见面", st.get("title"))
    ck("初始四项状态已展开", len(st.get("stats") or []) == 4 and all(0 <= s["value"] <= 100 for s in st["stats"])
       and st.get("not_guilt") is True, st.get("stats"))
    ck("初始五个动作都可用", len(st.get("actions") or []) == 5 and all(a["enabled"] for a in st["actions"]),
       [(a["id"], a["enabled"]) for a in st["actions"]])
    ck("初始未签到", st.get("checkin", {}).get("today_done") is False and st["checkin"].get("streak") == 0)
    ov = pc.overview(T0)
    ck("总览 12 成就 8 小物 全部未解锁", ov.get("ok") is True and len(ov.get("achievements") or []) == 12
       and all(not a["unlocked"] for a in ov["achievements"])
       and len(ov.get("items") or []) == 8 and all(not i["owned"] for i in ov["items"]), len(ov.get("items") or []))
    ck("空周记不记仇文案", "还没怎么碰它" in (ov.get("week", {}).get("sentence") or ""), ov.get("week", {}).get("sentence"))
    ck("初始今天统计为空", ov.get("today", {}).get("focus_minutes") == 0
       and all(v == 0 for v in (ov.get("today", {}).get("actions") or {}).values()))
    for exp, lv, title in [(0, 1, "刚见面"), (59, 1, "刚见面"), (60, 2, "有点熟了"), (159, 2, "有点熟了"),
                           (160, 3, "搭子"), (560, 5, "贴心搭子"), (3640, 10, "传说中的小桌"), (999999, 10, "传说中的小桌")]:
        li = pc.level_info(exp)
        ck(f"等级曲线 exp={exp} -> Lv.{lv}", li["level"] == lv and li["title"] == title, li)


def section_decay() -> None:
    fresh_db("decay")
    pc.overview(T0)
    ov = pc.overview(T0 + 24 * 3600 * 1000)
    ck("离线 24h 衰减到保底、不回零", ov.get("cost_na") is None and ov.get("fullness") == 32.0
       and ov.get("mood") == 28.0 and ov.get("cleanliness") == 35.0, {k: ov.get(k) for k in ("fullness", "mood", "cleanliness", "energy")})
    ck("精力随时间自己回到 100", ov.get("energy") == 100.0, ov.get("energy"))
    ov10 = pc.overview(T0 + 10 * 24 * 3600 * 1000)
    ck("离线 10 天仍保底、不记仇", ov10.get("fullness") == 32.0 and ov10.get("mood") == 28.0
       and ov10.get("cleanliness") == 35.0 and ov10.get("energy") == 100.0, ov10.get("tip"))
    # 时间倒流不崩不涨
    before = pc.state_snapshot(T0 + 10 * 24 * 3600 * 1000)
    set_state(last_decay_ms=T0 + 10 * 24 * 3600 * 1000 + 5000)
    sr = pc.state_snapshot(T0)
    ck("时间倒流安全且不回升", sr.get("ok") is True and sr.get("fullness") == before.get("fullness")
       and sr.get("mood") == before.get("mood")
       and sr.get("cleanliness") == before.get("cleanliness"), {k: sr.get(k) for k in ("fullness", "mood", "cleanliness", "updated_at")})


def section_actions() -> None:
    fresh_db("actions")
    r = pc.perform_action("pat", T0)
    ck("第一次摸头成功并发成就", r.get("ok") is True and r.get("effects", {}).get("mood") == 6.0
       and r["state"]["mood"] == 82.0 and r["state"]["affection"] == 2
       and [u["id"] for u in r.get("unlocked") or []] == ["first_pat"], r.get("unlocked"))
    ck("摸头后金币/经验含成就奖励", r["state"]["coins"] == 31 and r["state"]["exp"] == 11, r["state"])
    r2 = pc.perform_action("pat", T0 + 3000)
    ck("摸头冷却内拒绝并给剩余秒数", r2.get("ok") is False and r2.get("code") == "cooldown"
       and r2.get("retry_after_sec") == 5, r2.get("error"))
    r3 = pc.perform_action("pat", T0 + 9000)
    ck("冷却结束后可再次摸头", r3.get("ok") is True and r3["state"]["mood"] == 88.0, r3.get("message"))

    f1 = pc.perform_action("feed", T0 + 1000)
    ck("第一次喂食成功", f1.get("ok") is True and f1["state"]["fullness"] == 98.0
       and [u["id"] for u in f1.get("unlocked") or []] == ["first_feed"], f1.get("unlocked"))
    f2 = pc.perform_action("feed", T0 + 1200 * 1000 + 2000)
    ck("吃饱后拒绝继续喂", f2.get("ok") is False and f2.get("code") == "full", f2.get("error"))
    set_state(fullness=50.0, last_decay_ms=T0 + 1300 * 1000)
    f3 = pc.perform_action("feed", T0 + 1300 * 1000)
    ck("没满时可再喂且数值夹在 100 内", f3.get("ok") is True and f3["state"]["fullness"] == 70.0, f3["state"]["fullness"])

    b1 = pc.perform_action("bath", T0 + 2000)
    ck("擦脸成功", b1.get("ok") is True and b1["state"]["cleanliness"] == 100.0
       and [u["id"] for u in b1.get("unlocked") or []] == ["first_bath"])
    b2 = pc.perform_action("bath", T0 + 1800 * 1000 + 3000)
    ck("干净时拒绝再擦脸", b2.get("ok") is False and b2.get("code") == "full", b2.get("error"))

    s1 = pc.perform_action("sleep", T0 + 3000)
    ck("哄睡成功并回满精力", s1.get("ok") is True and s1["state"]["energy"] == 100.0)
    s2 = pc.perform_action("sleep", T0 + 900 * 1000 + 4000)
    ck("精神好时拒绝哄睡", s2.get("ok") is False and s2.get("code") == "full", s2.get("error"))
    bad = pc.perform_action("  fly  ", T0 + 5000)
    ck("未知动作拒绝", bad.get("ok") is False and bad.get("code") == "bad_action", bad)

    fresh_db("actions2")
    pc.state_snapshot(T0)
    set_state(fullness=10.0, energy=80.0, last_decay_ms=T0)
    p1 = pc.perform_action("play", T0)
    ck("太饿不能玩且原因准确", p1.get("ok") is False and p1.get("code") == "weak"
       and "肚子空空的" in (p1.get("error") or ""), p1.get("error"))
    set_state(fullness=60.0, energy=5.0, last_decay_ms=T0)
    p2 = pc.perform_action("play", T0 + 1000)
    ck("太累不能玩且原因准确", p2.get("ok") is False and p2.get("code") == "weak"
       and "歇一会儿" in (p2.get("error") or ""), p2.get("error"))
    set_state(fullness=60.0, energy=50.0, mood=70.0, last_decay_ms=T0)
    p3 = pc.perform_action("play", T0 + 2000)
    ck("陪玩成功并扣饱食/精力", p3.get("ok") is True and p3["state"]["fullness"] == 53.0
       and p3["state"]["energy"] == 42.0 and p3["state"]["mood"] == 82.0
       and [u["id"] for u in p3.get("unlocked") or []] == ["first_play"], p3["state"])

    fresh_db("cap")
    day0 = ts(2026, 12, 23, 0, 30)
    last = None
    for i in range(60):
        last = pc.perform_action("pat", day0 + i * 9000)
        if not last.get("ok"):
            break
    ck("摸头每日 60 次上限内都能做", last and last.get("ok") is True, last.get("error") if last else "")
    over = pc.perform_action("pat", day0 + 60 * 9000)
    ck("摸头第 61 次触发每日上限", over.get("ok") is False and over.get("code") == "daily_cap", over.get("error"))
    pat_meta = [a for a in pc.state_snapshot(day0 + 60 * 9000 + 1)["actions"] if a["id"] == "pat"][0]
    ck("动作按钮显示已做满", pat_meta["used_today"] == 60 and pat_meta["left_today"] == 0
       and pat_meta["enabled"] is False and pat_meta["code"] == "daily_cap", pat_meta)
    ov = pc.overview(day0 + 60 * 9000 + 2)
    pat_ach = [a for a in ov["achievements"] if a["id"] == "pat_20"][0]
    ck("摸头 20 次成就解锁", pat_ach["unlocked"] is True and pat_ach["progress"]["current"] == 20, pat_ach)


def section_checkin() -> None:
    fresh_db("checkin")
    r1 = pc.checkin(ts(2026, 12, 23, 9))
    ck("首日签到成功", r1.get("ok") is True and r1.get("already") is False and r1.get("day") == "2026-12-23"
       and r1.get("streak") == 1 and r1.get("reward") == {"coins": 8, "exp": 11}, r1.get("reward"))
    ck("首日签到后金币 28", r1["state"]["coins"] == 28, r1["state"]["coins"])
    r1b = pc.checkin(ts(2026, 12, 23, 22))
    ck("同日重复签到幂等不重复发奖", r1b.get("ok") is True and r1b.get("already") is True
       and r1b.get("reward") == {"coins": 0, "exp": 0} and r1b["state"]["coins"] == 28, r1b.get("message"))
    r2 = pc.checkin(ts(2026, 12, 24, 9))
    ck("连续第 2 天奖励递增", r2.get("streak") == 2 and r2.get("reward") == {"coins": 10, "exp": 14}, r2.get("reward"))
    r3 = pc.checkin(ts(2026, 12, 25, 9))
    ck("连续第 3 天解锁成就", r3.get("streak") == 3 and r3.get("reward") == {"coins": 12, "exp": 17}
       and "checkin_3" in [u["id"] for u in r3.get("unlocked") or []], r3.get("unlocked"))
    for d in range(26, 30):
        r = pc.checkin(ts(2026, 12, d, 9))
    ck("连续第 7 天解锁周成就", r.get("streak") == 7 and r.get("reward") == {"coins": 20, "exp": 29}
       and "checkin_7" in [u["id"] for u in r.get("unlocked") or []] and "level_3" in [u["id"] for u in r.get("unlocked") or []],
       r.get("unlocked"))
    ck("连签奖励与成就金币累计正确", r["state"]["coins"] == 248 and r["state"]["level"] == 3,
       {"coins": r["state"]["coins"], "level": r["state"]["level"], "exp": r["state"]["exp"]})
    # 跳过 12-30，12-31 重签归 1
    r9 = pc.checkin(ts(2026, 12, 31, 9))
    ck("断签后连续天数重置为 1", r9.get("ok") is True and r9.get("streak") == 1
       and r9.get("reward") == {"coins": 8, "exp": 11}, r9.get("streak"))
    ck("断签不重复发已解锁成就", r9.get("unlocked") == [], r9.get("unlocked"))


def section_focus_and_shop() -> None:
    fresh_db("focus_shop")
    f1 = pc.award_focus(25, T0, started_at=111)
    ck("专注 25 分钟发奖", f1.get("ok") is True and f1.get("already") is False
       and f1.get("reward") == {"coins": 18, "exp": 30}, f1.get("reward"))
    ck("专注解锁安静陪你", [u["id"] for u in f1.get("unlocked") or []] == ["focus_1"], f1.get("unlocked"))
    ck("专注后心情+8 饱食-4", f1["state"]["mood"] == 84.0 and f1["state"]["fullness"] == 74.0, f1["state"])
    f2 = pc.award_focus(25, T0 + 1000, started_at=111)
    ck("同一次专注重复上报幂等", f2.get("already") is True and f2.get("reward") == {"coins": 0, "exp": 0}
       and f2["state"]["coins"] == 58, f2["state"]["coins"])
    f3 = pc.award_focus(40, T0 + 2000, started_at=222)
    ck("累计专注 60 分钟成就解锁", f3.get("ok") is True and "focus_60" in [u["id"] for u in f3.get("unlocked") or []],
       f3.get("unlocked"))
    ov = pc.overview(T0 + 3000)
    ck("周记统计专注 2 次共 65 分钟", ov["week"]["focus_sessions"] == 2 and ov["week"]["focus_minutes"] == 65
       and "专注了 65 分钟" in ov["week"]["sentence"], ov["week"])
    f4 = pc.award_focus(999, T0 + 4000, started_at=333)
    ck("专注时长上限夹到 180 分钟", f4.get("minutes") == 180 and f4.get("reward", {}).get("coins") == 80,
       {"minutes": f4.get("minutes"), "reward": f4.get("reward")})
    f5 = pc.award_focus(-5, T0 + 5000, started_at=444)
    ck("专注时长下限夹到 1 分钟", f5.get("minutes") == 1 and f5.get("reward", {}).get("coins") == 8, f5.get("minutes"))

    fresh_db("shop")
    pc.award_focus(25, T0, started_at=111)
    b0 = pc.buy_item("nope", T0)
    ck("买不存在的小物拒绝", b0.get("ok") is False and b0.get("code") == "bad_item", b0)
    b1 = pc.buy_item("crown", T0 + 1000)
    ck("金币不足拒绝并提示差多少", b1.get("ok") is False and b1.get("code") == "not_enough_coins"
       and "还差 102" in (b1.get("error") or ""), b1.get("error"))
    b2 = pc.buy_item("leaf", T0 + 2000)
    ck("50 金币买下小叶芽", b2.get("ok") is True and b2["state"]["coins"] == 8
       and b2["state"]["equipped"] == "", b2.get("message"))
    b2b = pc.buy_item("leaf", T0 + 3000)
    ck("已拥有的小物不重复扣费", b2b.get("ok") is False and b2b.get("code") == "owned", b2b.get("error"))
    e0 = pc.equip_item("bow", T0 + 4000)
    ck("未购买的小物不能装备", e0.get("ok") is False and e0.get("code") == "not_owned", e0.get("error"))
    e1 = pc.equip_item("leaf", T0 + 5000)
    ck("装备小叶芽", e1.get("ok") is True and e1["state"]["equipped"] == "leaf", e1.get("message"))
    e_bad = pc.equip_item("alien", T0 + 6000)
    ck("装备不存在小物拒绝", e_bad.get("ok") is False and e_bad.get("code") == "bad_item", e_bad.get("error"))

    pc.award_focus(90, T0 + 7000, started_at=555)
    b3 = pc.buy_item("bow", T0 + 8000)
    ck("买下第二件解锁小衣橱", b3.get("ok") is True and "collector_2" in [u["id"] for u in b3.get("unlocked") or []],
       b3.get("unlocked"))
    e2 = pc.equip_item("bow", T0 + 9000)
    ck("换装为粉色蝴蝶结", e2.get("ok") is True and e2["state"]["equipped"] == "bow", e2.get("message"))
    e3 = pc.equip_item("leaf", T0 + 10000)
    e4 = pc.equip_item("", T0 + 11000)
    ck("摘下小物", e4.get("ok") is True and e4["state"]["equipped"] == "", e4.get("message"))
    e5 = pc.equip_item("leaf", T0 + 12000)
    # 重新打开库验证持久化
    db.close_conn()
    pc._reset_tables_cache_for_test()
    st2 = pc.state_snapshot(T0 + 13000)
    ck("重启后养成与装扮仍保留", st2.get("coins") == (e5["state"]["coins"]) and st2.get("equipped") == "leaf"
       and st2.get("level") == e5["state"]["level"], {"coins": st2.get("coins"), "equipped": st2.get("equipped")})
    ov = pc.overview(T0 + 14000)
    owned = {i["id"] for i in ov["items"] if i["owned"]}
    eq = {i["id"] for i in ov["items"] if i["equipped"]}
    ck("衣橱清单与装备态一致", owned == {"leaf", "bow"} and eq == {"leaf"}, {"owned": sorted(owned), "eq": sorted(eq)})


def section_api_and_errors() -> None:
    fresh_db("api")
    s = care_api.care_state()
    ck("GET /api/care/state 成功", s.get("ok") is True and s.get("level") == 1 and len(s.get("actions") or []) == 5)
    ov = care_api.care_overview()
    ck("GET /api/care/overview 成功", ov.get("ok") is True and len(ov.get("achievements") or []) == 12)
    a = care_api.care_action(care_api.CareActionIn(action="pat"))
    ck("POST /api/care/action 成功", a.get("ok") is True and a["state"]["affection"] == 2)
    b = care_api.care_action(care_api.CareActionIn(action=""))
    ck("POST 空动作返回错误语义", b.get("ok") is False and b.get("code") == "bad_action")
    c = care_api.care_checkin()
    d = care_api.care_checkin()
    ck("POST /api/care/checkin 幂等", c.get("ok") is True and c.get("already") is False
       and d.get("ok") is True and d.get("already") is True)
    e = care_api.care_buy(care_api.CareItemIn(item_id="bad"))
    ck("POST /api/care/shop/buy 非法物品", e.get("ok") is False and e.get("code") == "bad_item")
    f = care_api.care_equip(care_api.CareItemIn(item_id="x" * 500))
    ck("超长 item_id 安全拒绝", f.get("ok") is False and f.get("code") == "bad_item")

    # 数据库异常不伪装成功
    with mock.patch.object(pc.db, "get_conn", side_effect=RuntimeError("db down")):
        r_state = care_api.care_state()
        r_ov = care_api.care_overview()
        r_act = care_api.care_action(care_api.CareActionIn(action="pat"))
        r_ck = care_api.care_checkin()
        r_buy = care_api.care_buy(care_api.CareItemIn(item_id="leaf"))
        r_eq = care_api.care_equip(care_api.CareItemIn(item_id="leaf"))
    all_fail = all(x.get("ok") is False and "读取养成数据失败" in (x.get("error") or "") for x in
                   (r_state, r_ov, r_act, r_ck, r_buy, r_eq))
    ck("DB 异常六个接口均 ok:false 且带错误", all_fail, [x.get("error") for x in (r_state, r_ov, r_act, r_ck, r_buy, r_eq)])

    # 脏行/类型容错
    db.close_conn()
    pc._reset_tables_cache_for_test()
    fresh_db("dirty")
    conn = db.get_conn()
    pc.state_snapshot(T0)
    conn.execute("UPDATE pet_care_state SET fullness='NaN', mood=999, cleanliness='bad', energy='Infinity', "
                 "coins=-50, exp='oops', affection='x', equipped='alien', last_decay_ms='NaN' WHERE id=1")
    conn.commit()
    dirty = pc.state_snapshot(T0)
    ck("脏行容错：数值有限且在 0-100、币不为负、未知装扮清空",
       dirty.get("ok") is True and 0 <= dirty["fullness"] <= 100 and 0 <= dirty["mood"] <= 100
       and 0 <= dirty["cleanliness"] <= 100 and 0 <= dirty["energy"] <= 100
       and dirty["coins"] >= 0 and dirty["exp"] >= 0 and dirty["equipped"] == "",
       {k: dirty.get(k) for k in ("fullness", "mood", "cleanliness", "energy", "coins", "exp", "equipped")})
    ov2 = pc.overview(T0 + 1000)
    ck("脏行总览仍可读", ov2.get("ok") is True and len(ov2.get("achievements") or []) == 12)

    # 输入类型错误也不崩
    weird = pc.perform_action(None, now_ms="bad")  # type: ignore[arg-type]
    ck("坏参数安全返回 bad_action", weird.get("ok") is False and weird.get("code") == "bad_action", weird)


def section_week_and_concurrency() -> None:
    fresh_db("week")
    ov0 = pc.overview(T0)
    ck("周记区间为最近 7 天", ov0["week"]["start_day"] == "2026-12-17" and ov0["week"]["end_day"] == "2026-12-23"
       and ov0["week"]["days"] == 7, ov0["week"])
    pc.perform_action("pat", T0)
    pc.perform_action("feed", T0 + 1000)
    pc.checkin(T0 + 2000)
    pc.award_focus(25, T0 + 3000, started_at=900)
    ov = pc.overview(T0 + 4000)
    w = ov["week"]
    ck("周记动作计数、金币与文案", w["actions"]["pat"] == 1 and w["actions"]["feed"] == 1
       and w["actions"]["checkin"] == 1 and w["focus_sessions"] == 1 and w["focus_minutes"] == 25
       and w["coins_earned"] > 0 and "喂了 1 次" in w["sentence"] and "专注了 25 分钟" in w["sentence"], w)
    ck("今日统计含喂食/摸头/专注", ov["today"]["actions"]["pat"] == 1 and ov["today"]["actions"]["feed"] == 1
       and ov["today"]["focus_minutes"] == 25 and ov["today"]["focus_sessions"] == 1, ov["today"])
    ck("最近记录按时间倒序有条目", len(ov["recent"]) >= 4
       and any(r["kind"] == "focus" for r in ov["recent"])
       and ov["recent"][0]["kind"] == "achievement"
       and all(r.get("time") for r in ov["recent"]), [(r["kind"], r["time"]) for r in ov["recent"][:5]])

    fresh_db("conc")
    res: list[dict] = []

    def do_ck() -> None:
        try:
            res.append(pc.checkin(T0))
        except Exception as exc:  # noqa: BLE001
            res.append({"ok": False, "exc": str(exc)})

    th = [threading.Thread(target=do_ck), threading.Thread(target=do_ck)]
    [t.start() for t in th]
    [t.join() for t in th]
    oks = [r for r in res if r.get("ok")]
    already = [r for r in oks if r.get("already")]
    fresh = [r for r in oks if r.get("already") is False]
    st = pc.state_snapshot(T0 + 1000)
    ck("并发签到只发一次奖励", len(oks) == 2 and len(fresh) == 1 and len(already) == 1
       and st["coins"] == 28, {"res": len(oks), "fresh": len(fresh), "coins": st["coins"]})

    fresh_db("conc_pat")
    res2: list[dict] = []

    def do_pat() -> None:
        try:
            res2.append(pc.perform_action("pat", T0))
        except Exception as exc:  # noqa: BLE001
            res2.append({"ok": False, "exc": str(exc)})

    th2 = [threading.Thread(target=do_pat), threading.Thread(target=do_pat)]
    [t.start() for t in th2]
    [t.join() for t in th2]
    st2 = pc.state_snapshot(T0 + 1000)
    ck("并发摸头只成功一次、冷却拦住另一次", sum(1 for r in res2 if r.get("ok")) == 1
       and sum(1 for r in res2 if r.get("code") == "cooldown") == 1 and st2["coins"] == 31,
       [(r.get("ok"), r.get("code")) for r in res2])


def section_focus_hook() -> None:
    fresh_db("hook")
    st0 = pc.state_snapshot(T0)
    ck("hook 初始金币 20", st0["coins"] == 20)
    rec = {"minutes": 25, "started_at": 777}
    features._log_focus_done(rec, T0)
    features._log_focus_done(rec, T0 + 1000)
    st = pc.state_snapshot(T0 + 2000)
    ov = pc.overview(T0 + 2000)
    logp = app_cfg.data_dir / "focus_log.jsonl"
    lines = [x for x in logp.read_text("utf-8").splitlines() if x.strip()] if logp.exists() else []
    ck("focus_log 仍逐次写入 2 行（兼容旧口径）", len(lines) == 2, len(lines))
    ck("养成奖励按 started_at 幂等只发一次", st["coins"] == 58 and ov["week"]["focus_sessions"] == 1
       and ov["week"]["focus_minutes"] == 25, {"coins": st["coins"], "week": ov["week"]["focus_sessions"]})
    ck("专注成就只解锁一次", len([a for a in ov["achievements"] if a["unlocked"]]) == 1, [a["id"] for a in ov["achievements"] if a["unlocked"]])


def main() -> int:
    try:
        section_init()
        section_decay()
        section_actions()
        section_checkin()
        section_focus_and_shop()
        section_api_and_errors()
        section_week_and_concurrency()
        section_focus_hook()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k656_care_next", "passed": passed, "failed": failed, "total": len(RESULTS), "results": RESULTS}
    (OUT / "k656_care_next.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK656 care next: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())