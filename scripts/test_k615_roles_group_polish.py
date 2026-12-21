# -*- coding: utf-8 -*-
"""K615 多角色/群聊边界打磨 + 主窗口 AI 开关/透明桌宠入口回归。

运行：python -X utf8 scripts/test_k615_roles_group_polish.py
输出：eval/autonomy/k615_roles_group_polish.json
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k615-"))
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

_EXT_WEB = TMP / "appdata" / "web"
_EXT_WEB.mkdir(parents=True, exist_ok=True)
for _f in ("index.html", "app.js"):
    (_EXT_WEB / _f).write_text("<!doctype html><title>test</title>" if _f.endswith(".html") else "", encoding="utf-8")
for _f in ("group.html", "shell.html", "social.html", "mini.html", "overlay.html"):
    shutil.copy2(ROOT / "web" / _f, _EXT_WEB / _f)

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def expect_raises(fn, exc_types=(Exception,)) -> tuple[bool, str]:
    try:
        fn()
        return False, "no exception"
    except exc_types as e:
        return True, f"{type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001
        return False, f"unexpected {type(e).__name__}: {e}"


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.core import characters as ch
    from app.core import group_chat as gc
    from app.llm import client as llm_client
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-ark-test")
    db.get_root_conn()
    ch.ensure()
    client = TestClient(fastapi_app)

    # ============================================================
    # A. 保留名 / 旧设置页改名 / 创建失败回滚
    # ============================================================
    base_count = len(ch.list_items())
    reserved_results = {}
    for _nm in ("全体", "全体成员", "all", "ALL", "用户", "user", "User"):
        ok, msg = expect_raises(lambda v=_nm: ch.create_character(v), ch.CharacterError)
        reserved_results[_nm] = [ok, msg]
    ck("A01_reserved_role_names_rejected",
       all(v[0] and "名字不能叫" in v[1] for v in reserved_results.values())
       and len(ch.list_items()) == base_count,
       reserved_results)

    ok_alias, msg_alias = expect_raises(lambda: ch.create_character("别名保留测试", aliases=["全体成员"]), ch.CharacterError)
    ck("A02_reserved_alias_all_members_rejected",
       ok_alias and "别名不能叫" in msg_alias and all(x["name"] != "别名保留测试" for x in ch.list_items()),
       msg_alias)

    active_before = ch.active_item()["name"]
    r_bad1 = client.post("/api/settings/profile", json={"bot_nickname": "全体"})
    d_bad1 = r_bad1.json()
    ck("A03_profile_rename_reserved_rejected",
       r_bad1.status_code == 200 and d_bad1.get("ok") is False and "名字不能叫" in str(d_bad1.get("error") or "")
       and ch.active_item()["name"] == active_before,
       {"status": r_bad1.status_code, "body": d_bad1, "active": ch.active_item()["name"]})

    r_long = client.post("/api/settings/profile", json={"bot_nickname": "一二三四五六七八九十十一十二十三"})
    d_long = r_long.json()
    ck("A04_profile_rename_too_long_rejected",
       d_long.get("ok") is False and "最多 12 个字" in str(d_long.get("error") or "")
       and ch.active_item()["name"] == active_before,
       {"body": d_long, "active": ch.active_item()["name"]})

    aju = ch.create_character("阿橘", aliases=["小橘"])
    r_dup = client.post("/api/settings/profile", json={"bot_nickname": "阿橘"})
    d_dup = r_dup.json()
    ck("A05_profile_rename_conflict_rejected",
       d_dup.get("ok") is False and "已经有一个叫" in str(d_dup.get("error") or "")
       and ch.active_item()["name"] == active_before,
       {"body": d_dup, "active": ch.active_item()["name"]})

    r_ok = client.post("/api/settings/profile", json={"bot_nickname": "新小桌"})
    d_ok = r_ok.json()
    conn0 = db.get_conn()
    db_name = conn0.execute("SELECT value FROM settings WHERE key='bot_nickname'").fetchone()
    db_name = db_name["value"] if db_name else ""
    ck("A06_profile_rename_valid_synced",
       r_ok.status_code == 200 and d_ok.get("ok") is True and ch.active_item()["name"] == "新小桌"
       and db_name == "新小桌",
       {"body": d_ok, "active": ch.active_item()["name"], "db_name": db_name})
    r_back = client.post("/api/settings/profile", json={"bot_nickname": "小桌"})
    ck("A07_profile_rename_restore",
       r_back.json().get("ok") is True and ch.active_item()["name"] == "小桌",
       {"body": r_back.json(), "active": ch.active_item()["name"]})

    dirs_before = sorted(p.name for p in ch._characters_root().iterdir())
    with mock.patch.object(ch, "_write_char_pack_id", side_effect=OSError("disk full")):
        ok_rb2, msg_rb2 = expect_raises(lambda: ch.create_character("回滚测试二"), Exception)
    dirs_after = sorted(p.name for p in ch._characters_root().iterdir())
    ck("A08_create_failure_rolls_back_orphan_dir",
       ok_rb2 and isinstance(msg_rb2, str) and "disk full" in msg_rb2
       and dirs_before == dirs_after and all(x["name"] != "回滚测试二" for x in ch.list_items()),
       {"msg": msg_rb2, "before": dirs_before, "after": dirs_after})

    # ============================================================
    # B. 群聊 @全体 / 多 @ / 引用自己的消息
    # ============================================================
    names8 = ["甲一", "乙二", "丙三", "丁四", "戊五", "己六", "庚七", "辛八"]
    m8 = [ch.create_character(n, description="K615群成员") for n in names8]
    ids8 = [x["id"] for x in m8]
    by_name = {x["name"]: x["id"] for x in m8}
    grp = gc.create_group("K615八人群", ids8)
    gid = grp["id"]

    with mock.patch.object(llm_client, "chat", return_value="来了"):
        res_all = gc.user_send(gid, "@全体 报个到")
    char_msgs = [m for m in res_all["messages"] if m["sender_type"] == "character"]
    ck("B01_at_all_replies_everyone_8",
       len(char_msgs) == 8 and {m["sender_id"] for m in char_msgs} == set(ids8),
       {"n": len(char_msgs), "senders": [m["sender_name"] for m in char_msgs]})

    with mock.patch.object(llm_client, "chat", return_value="来了"):
        res_bc = gc.user_send(gid, "大家好啊")
    bc_msgs = [m for m in res_bc["messages"] if m["sender_type"] == "character"]
    ck("B02_unmentioned_broadcast_still_caps_4",
       len(bc_msgs) == 4,
       {"n": len(bc_msgs), "senders": [m["sender_name"] for m in bc_msgs]})

    mention_order = ["丙三", "甲一", "辛八", "丁四", "戊五"]
    txt5 = " ".join("@" + n for n in mention_order) + " 你们几个说说"
    with mock.patch.object(llm_client, "chat", return_value="说说就说说"):
        res5 = gc.user_send(gid, txt5)
    msgs5 = [m for m in res5["messages"] if m["sender_type"] == "character"]
    ck("B03_explicit_multi_mentions_all_reply_in_order",
       [m["sender_id"] for m in msgs5] == [by_name[n] for n in mention_order],
       {"order": [m["sender_name"] for m in msgs5]})

    with mock.patch.object(llm_client, "chat", return_value="嗯"):
        first = gc.user_send(gid, "有人知道怎么修吗？")
    own_msg = first["messages"][0]
    with mock.patch.object(llm_client, "chat", return_value="嗯嗯"):
        quoted = gc.user_send(gid, "有人知道怎么修吗？", reply_to=own_msg["id"])
    q_user = quoted["messages"][0]
    ck("B04_quote_own_message_targets_public_not_user",
       q_user["reply_to"] == own_msg["id"] and q_user["targets"] == [] and q_user["target_names"] == []
       and q_user["route"] == "user_quote",
       {k: q_user.get(k) for k in ("id", "reply_to", "targets", "target_names", "route")})
    gro_now = gc.get_group(gid)
    ck("B05_quote_own_question_addressed_to_all",
       gc._question_addressed_to(q_user, by_name["庚七"], gro_now) is True
       and gc._question_addressed_to(q_user, by_name["甲一"], gro_now) is True,
       {"targets": q_user.get("targets"), "route": q_user.get("route")})

    # ============================================================
    # C. 不抢别人的点名问题 / 占位回复不算已回答
    # ============================================================
    g2 = gc.create_group("抢答测试", [by_name["甲一"], by_name["乙二"]])["id"]
    with mock.patch.object(llm_client, "chat", return_value="吃了"):
        q1res = gc.user_send(g2, "@甲一 你吃了吗？")
    q1 = q1res["messages"][0]
    a1 = q1res["messages"][1]
    with mock.patch.object(llm_client, "chat", return_value="我也吃了"):
        auto_b = gc.auto_chat(g2, turns=1, starter_id=by_name["乙二"])
    b_msg = auto_b["messages"][0]
    ck("C01_no_stealing_question_addressed_to_other",
       b_msg["sender_id"] == by_name["乙二"] and b_msg["reply_to"] == a1["id"]
       and b_msg["reply_to"] != q1["id"] and b_msg["route"] != "answer_pending_question",
       {k: b_msg.get(k) for k in ("sender_name", "reply_to", "route", "thread_root")})

    g3 = gc.create_group("占位测试", [by_name["丙三"], by_name["丁四"]])["id"]
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("llm down")):
        p1res = gc.user_send(g3, "@丙三 明天去哪？")
    p_user = p1res["messages"][0]
    p_char = p1res["messages"][1]
    gro3 = gc.get_group(g3)
    mem_c = next(m for m in gro3["members"] if m["id"] == by_name["丙三"])
    rows3 = gc._recent_messages(g3, 40)
    pend_c = gc._pending_questions(rows3, mem_c, gro3)
    ck("C02_placeholder_not_counted_as_answer",
       p_char["content"] == "……" and any(q["id"] == p_user["id"] for q in pend_c)
       and gc._answered_by(rows3, p_user, by_name["丙三"]) is None,
       {"char": p_char["content"], "pending_ids": [q["id"] for q in pend_c]})

    with mock.patch.object(llm_client, "chat", return_value="明天去公园吧"):
        auto_c = gc.auto_chat(g3, turns=1, starter_id=by_name["丙三"])
    c_msg = auto_c["messages"][0]
    ck("C03_retry_after_placeholder_answers_pending",
       c_msg["reply_to"] == p_user["id"] and c_msg["route"] == "answer_pending_question"
       and c_msg["sender_id"] == by_name["丙三"],
       {k: c_msg.get(k) for k in ("sender_name", "reply_to", "route")})

    # ============================================================
    # D. 群聊记忆：并发只记一次 + 中途失败重试不重复追加
    # ============================================================
    m1 = ch.create_character("记一")
    m2 = ch.create_character("记二")
    g4 = gc.create_group("记忆测试", [m1["id"], m2["id"]])["id"]
    with mock.patch.object(llm_client, "chat", return_value="公园"):
        gc.user_send(g4, "今天去哪玩了？")
    gro4 = gc.get_group(g4)
    max_id1 = max(m["id"] for m in gro4["messages"])

    entered = threading.Event()
    orig_mem = gc._memory_reply

    def slow_mem(*args, **kwargs):
        entered.set()
        time.sleep(0.35)
        return "今天群里聊得挺开心。"

    mem_out: list[tuple[str, dict]] = []
    mem_errs: list[str] = []

    def mem_worker(tag: str):
        try:
            mem_out.append((tag, gc.memorize(g4)))
        except Exception as e:  # noqa: BLE001
            mem_errs.append(f"{type(e).__name__}: {e}")

    with mock.patch.object(gc, "_memory_reply", side_effect=slow_mem):
        th1 = threading.Thread(target=mem_worker, args=("a",))
        th2 = threading.Thread(target=mem_worker, args=("b",))
        th1.start()
        entered.wait(5)
        th2.start()
        th1.join(20)
        th2.join(20)
    non_skipped = [r for _, r in mem_out if r.get("memories")]
    skipped = [r for _, r in mem_out if r.get("skipped")]
    cnt1 = {}
    for r in (m1, m2):
        items = ch.group_memories(r["id"], limit=0)
        cnt1[r["name"]] = sum(1 for x in items if x.get("group_id") == g4 and int(x.get("last_msg_id") or 0) == max_id1)
    ck("D01_memorize_concurrent_runs_once_no_duplicates",
       not mem_errs and len(mem_out) == 2 and len(non_skipped) == 1 and len(skipped) == 1
       and len(non_skipped[0].get("memories") or []) == 2 and cnt1 == {"记一": 1, "记二": 1},
       {"errs": mem_errs, "out": [(t, len(r.get("memories") or []), r.get("skipped")) for t, r in mem_out], "cnt": cnt1})

    with mock.patch.object(llm_client, "chat", return_value="嗯"):
        gc.user_send(g4, "再来一轮")
    gro4b = gc.get_group(g4)
    max_id2 = max(m["id"] for m in gro4b["messages"])
    flaky_calls = {"n": 0}

    def flaky_append(cid, entry):
        flaky_calls["n"] += 1
        if flaky_calls["n"] == 2:
            raise RuntimeError("disk full on second member")
        return orig_append(cid, entry)

    orig_append = ch.append_group_memory
    ok_pf, msg_pf = False, ""
    with mock.patch.object(llm_client, "chat", return_value="第二轮印象"), \
            mock.patch.object(ch, "append_group_memory", side_effect=flaky_append):
        ok_pf, msg_pf = expect_raises(lambda: gc.memorize(g4), Exception)
    upto_after_fail = int(gc.get_group(g4).get("memory_upto") or 0)
    with mock.patch.object(llm_client, "chat", return_value="第二轮印象"):
        retry_res = gc.memorize(g4)
    cnt2 = {}
    for r in (m1, m2):
        items = ch.group_memories(r["id"], limit=0)
        cnt2[r["name"]] = sum(1 for x in items if x.get("group_id") == g4 and int(x.get("last_msg_id") or 0) == max_id2)
    ck("D02_memorize_partial_failure_retry_no_duplicate",
       ok_pf and "disk full" in msg_pf and upto_after_fail == max_id1
       and len(retry_res.get("memories") or []) == 2 and cnt2 == {"记一": 1, "记二": 1}
       and int(gc.get_group(g4).get("memory_upto") or 0) == max_id2,
       {"msg": msg_pf, "upto_after_fail": upto_after_fail, "upto_after_retry": gc.get_group(g4).get("memory_upto"),
        "retry_n": len(retry_res.get("memories") or []), "cnt": cnt2})

    # ============================================================
    # E. 主窗口 AI 开关 / 透明桌宠入口静态接线
    # ============================================================
    shell_src = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    main_js = (ROOT / "electron" / "app" / "main.js").read_text(encoding="utf-8")
    mini_src = (ROOT / "web" / "mini.html").read_text(encoding="utf-8")
    group_src = (ROOT / "web" / "group.html").read_text(encoding="utf-8")

    need_shell = ['id="navAI"', "toggleAiFromShell", "postAiEnabled", "/api/assistant/setup",
                  "AI 开", "AI 关", "deskpet:asst-state", "paintAiNav"]
    miss_shell = [x for x in need_shell if x not in shell_src]
    ck("E01_shell_has_nav_ai_toggle_wiring", not miss_shell,
       {"missing": miss_shell, "has_button": 'id="navAI"' in shell_src})

    ck("E02_app_js_notifies_parent_asst_state",
       "deskpet:asst-state" in app_js and "asst.enabled" in app_js,
       {"notify": "deskpet:asst-state" in app_js})

    m_enter = re.search(r"function enterOverlay\(\)\s*\{(.*?)\n\}", main_js, re.S)
    body_enter = m_enter.group(1) if m_enter else ""
    mini_menus = ["打开对话框", "听歌控制", "提醒喝水", "今日天气", "场合礼仪", "今天的小事",
                  "小发现", "歇一歇", "回到房间", "收进托盘"]
    miss_mini = [x for x in mini_menus if x not in mini_src]
    ck("E03_transparent_entry_routes_to_full_mini_pet",
       bool(m_enter) and "bypassEtiquetteIfHidden()" in body_enter[:120]
       and "enterMini()" in body_enter and "createOverlay()" not in body_enter
       and "只留桌宠（透明置顶）" in main_js and not miss_mini,
       {"enter_body": body_enter.strip()[:260], "mini_menu_missing": miss_mini})

    ok_group_round, msg_group_round = False, ""
    ck("E04_group_page_stability_guards_present",
       all(x in group_src for x in ("selectSeq", "loadGroupsQuiet", "deleting", "state.selectSeq++")),
       {"selectSeq": "selectSeq" in group_src, "deleting": "deleting" in group_src})

    ck("E05_shell_persona_partial_dims_in_create",
       "data-dim=" in shell_src and "data-dirty" in shell_src
       and "more.getAttribute('data-touched')" not in shell_src
       and "body.personality = {" not in shell_src,
       {"has_dim": "data-dim=" in shell_src, "has_dirty": "data-dirty" in shell_src})

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_obj = {
        "suite": "k615_roles_group_polish",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": passed, "total": total, "all_ok": passed == total,
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k615_roles_group_polish.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT {passed}/{total} -> {out_path}", flush=True)
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())