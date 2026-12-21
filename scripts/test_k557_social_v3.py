# -*- coding: utf-8 -*-
"""K557–K583 多角色 v3 后端验收：身份卡/性格核、群聊多线、写作口径、社交引擎、情绪、API。

运行：python -X utf8 scripts/test_k557_social_v3.py
输出：eval/autonomy/k557_social_v3_backend.json
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k557-"))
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
(_EXT_WEB / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")
(_EXT_WEB / "app.js").write_text("", encoding="utf-8")
for _f in ("group.html", "shell.html", "social.html"):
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


class FixedRng:
    def __init__(self, value: float):
        self.value = float(value)
        self.calls = 0

    def random(self) -> float:
        self.calls += 1
        return self.value

    def randrange(self, n: int) -> int:
        return 0


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.core import characters as ch
    from app.core import group_chat as gc
    from app.core import social as so
    from app.core import writing_style as ws
    from app.core import moment_gen as mg
    from app.llm import client as llm_client

    NOW = int(time.time() * 1000)
    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-ark-test")
    db.get_root_conn()
    ch.ensure()
    so.reset_social()

    # ============================================================
    # A. 写作口径
    # ============================================================
    blk = ws.block()
    ck("A01_style_block_plain_words",
       all(k in blk for k in ("大白话", "口语", "白描", "文青腔", "似是而非", "不骂人", "不羞辱人")),
       blk[:160])
    ck("A02_vague_detector",
       ws.looks_vague("心里某个地方碎了一地") and not ws.looks_vague("今天吃了碗面，挺高兴。"))
    ck("A03_clean_text_strips_decor",
       ws.clean_text('  - “**今天挺高兴**”  ') == "今天挺高兴", ws.clean_text('  - “**今天挺高兴**”  '))
    ck("A04_clean_text_truncates", len(ws.clean_text("一二三四五六七八九十", max_chars=6)) <= 6)

    # ============================================================
    # B. 身份卡 / 性格核
    # ============================================================
    default_item = ch.get_item("default")
    ck("B01_default_identity_optional",
       default_item["nickname"] == "" and default_item["age_stage"] == "" and default_item["gender"] == ""
       and default_item["aliases"] == [] and default_item["personality"] == {},
       {k: default_item[k] for k in ("nickname", "age_stage", "gender", "aliases")})
    ck("B02_default_personality_effective",
       set(default_item["personality_effective"]["dims"].keys()) == set(ch.PERSONALITY_DIMS)
       and default_item["personality_effective"]["source"] in ("derived", "custom"),
       default_item["personality_effective"])

    aju = ch.create_character(
        "阿橘", description="一只话少的橘猫",
        nickname="橘座", age_stage="成年", age="3", gender="男", pronoun="他",
        self_call="本喵", call_user="你", address_style="auto", aliases=["小橘", "橘座", "小橘"],
        personality={
            "extraversion": 0.18, "agreeableness": 0.42, "sensitivity": 0.62,
            "curiosity": 0.35, "orderliness": 0.6,
            "expression": {"verbosity": 0.25, "directness": 0.75, "humor": 0.2},
            "social": {"initiative": 0.15, "slow_warm": 0.8, "forgiving": 0.45},
            "likes": ["晒太阳", "小鱼干", "晒太阳"], "dislikes": ["吵闹", "突然被抱"],
        },
    )
    ck("B03_create_identity_fields",
       aju["nickname"] == "橘座" and aju["age_stage"] == "成年" and aju["age"] == "3"
       and aju["gender"] == "男" and aju["pronoun"] == "他" and aju["self_call"] == "本喵"
       and aju["address_style"] == "auto" and aju["aliases"] == ["小橘", "橘座"],
       {k: aju[k] for k in ("nickname", "age_stage", "age", "gender", "pronoun", "self_call", "address_style", "aliases")})
    ck("B04_personality_stored_and_effective",
       aju["personality"]["extraversion"] == 0.18
       and aju["personality"]["likes"] == ["晒太阳", "小鱼干"]
       and aju["personality"]["dislikes"] == ["吵闹", "突然被抱"]
       and aju["personality_effective"]["source"] == "custom"
       and aju["personality_effective"]["dims"]["extraversion"] == 0.18
       and aju["personality_effective"]["expression"]["directness"] == 0.75
       and aju["personality_effective"]["social"]["slow_warm"] == 0.8,
       aju["personality_effective"])

    # 描述推导：不填性格，靠描述「活泼话痨」推导出高外向；用 API 创建校验字段透传
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    client = TestClient(fastapi_app)
    r = client.post("/api/characters", json={
        "name": "阿桃", "description": "活泼开朗话痨，喜欢热闹",
        "aliases": ["桃子"], "gender": "female", "age": "20岁", "pronoun": "她",
        "personality": {"extraversion": 0.9, "agreeableness": 0.8, "sensitivity": 0.35,
                        "curiosity": 0.85, "orderliness": 0.3,
                        "likes": ["唱歌", "晒太阳"], "dislikes": ["冷清"]},
    })
    ck("B05_api_create_with_identity", r.status_code == 200 and bool((r.json() or {}).get("character")), r.text[:300])
    tao_id = ((r.json() if r.status_code == 200 else {}).get("character") or {}).get("id", "")
    tao = ch.get_item(tao_id) if tao_id else {}
    ck("B06_api_identity_normalized",
       r.status_code == 200 and tao.get("gender") == "女" and tao.get("age") == "20"
       and tao.get("aliases") == ["桃子"] and tao.get("personality", {}).get("extraversion") == 0.9,
       {k: tao.get(k) for k in ("id", "name", "gender", "age", "aliases")})

    # 描述推导（不显式给 extraversion）
    # K594：persona_core._fresh() 会随机抽底色，原先这里依赖随机到 quiet/soft 才过；固定成 quiet 底色，结果才稳定可复现
    from app.core import persona_core
    quiet_core = {"version": 1, "base": "quiet", "base_text": "偏安静，话不多，喜欢听着", "likes": []}
    with mock.patch.object(persona_core, "_fresh", return_value=dict(quiet_core)):
        r2 = client.post("/api/characters", json={
            "name": "阿慢", "description": "慢热安静，平时话少",
            "personality": {"likes": ["看书"]},
        })
    man_id = ((r2.json() if r2.status_code == 200 else {}).get("character") or {}).get("id", "")
    man = ch.get_item(man_id) if man_id else {}
    ck("B07_derived_from_description",
       r2.status_code == 200
       and man.get("personality_effective", {}).get("source") == "derived"
       and man["personality_effective"]["dims"]["extraversion"] < 0.1
       and man["personality_effective"]["likes"] == ["看书"],
       man.get("personality_effective"))
    # API 创建会顺带把新角色设为当前出场；后续用例仍按默认角色为当前来测，切回去
    switched = client.post("/api/characters/default/activate")
    if switched.status_code >= 400:
        try:
            ch.switch_to("default")
        except Exception as e:  # noqa: BLE001
            print("switch back default failed:", e, flush=True)
    ck("B07b_switch_back_default_for_following_tests", ch.active_id() == "default", {"active": ch.active_id(), "status": switched.status_code})

    # 校验
    ok, msg = expect_raises(lambda: ch.create_character("坏性别", gender="unknown"), ch.CharacterError)
    ck("B08_reject_invalid_gender", ok and "性别" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("坏年龄", age="abc"), ch.CharacterError)
    ck("B09_reject_invalid_age", ok and "年龄" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("坏年龄感", age_stage="中年"), ch.CharacterError)
    ck("B10_reject_invalid_age_stage", ok and "年龄感" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("别名冲突", aliases=["阿橘"]), ch.CharacterError)
    ck("B11_reject_alias_conflict", ok and "重名" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("别名太多", aliases=["a", "b", "c", "d", "e", "f"]), ch.CharacterError)
    ck("B12_reject_too_many_aliases", ok and "最多" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("坏性格", personality={"extraversion": "abc"}), ch.CharacterError)
    ck("B13_reject_non_numeric_personality", ok and "性格" in msg, msg)
    clamp = ch._norm_personality({"extraversion": 9, "agreeableness": -2})
    ck("B14_personality_values_clamped", clamp["extraversion"] == 1.0 and clamp["agreeableness"] == 0.0, clamp)
    ok, msg = expect_raises(lambda: ch.update_character(tao_id, aliases=["小橘"]), ch.CharacterError)
    ck("B15_update_alias_conflict_rejected", ok and "重名" in msg, msg)
    ok, msg = expect_raises(lambda: ch.create_character("坏称呼", nickname="一二三四五六七八九十十一十二十三"), ch.CharacterError)
    ck("B16_reject_too_long_nickname", ok and "称呼" in msg, msg)

    # 更新 / 清空
    up = ch.update_character(man_id, nickname="慢哥", age_stage="青年", age="", gender="男",
                             pronoun="TA", self_call="", call_user="老板", address_style="nickname")
    ck("B17_update_identity",
       up["nickname"] == "慢哥" and up["age_stage"] == "青年" and up["age"] == ""
       and up["gender"] == "男" and up["pronoun"] == "TA" and up["call_user"] == "老板"
       and up["address_style"] == "nickname", {k: up[k] for k in ("nickname", "age_stage", "gender", "pronoun", "call_user")})
    cleared = ch.update_character(man_id, nickname="", aliases=[], personality={})
    ck("B18_clear_identity_and_personality",
       cleared["nickname"] == "" and cleared["aliases"] == [] and cleared["personality"] == {}
       and cleared["personality_effective"]["source"] == "derived", cleared["personality_effective"])
    # 恢复一些字段给后面的推导/旅行测试用
    ch.update_character(man_id, nickname="慢哥", personality={"extraversion": 0.12, "agreeableness": 0.4,
                                                             "sensitivity": 0.4, "curiosity": 0.3, "orderliness": 0.6})

    ib = ch.identity_block(aju["id"])
    ck("B19_identity_block_natural_language",
       all(k in ib for k in ("阿橘", "橘座", "本喵", "喜欢：晒太阳", "不喜欢：吵闹", "外向度偏低", "说话直接"))
       and "0.18" not in ib and "0.42" not in ib and "你是「" not in ib,
       ib[:300])
    ib_man = ch.identity_block(man_id)
    ck("B20_identity_block_gender_pronoun",
       "性别：男" in ib_man and "TA" in ib_man and "老板" in ib_man and "慢哥" in ib_man, ib_man[:240])

    # 提示词注入（切到阿橘上下文，build_system_prompt 带身份块且不破坏旧正则）
    with ch.use_context(aju["id"]):
        from app.llm import prompt as llm_prompt
        sysp = llm_prompt.build_system_prompt()
    ck("B21_prompt_injects_identity",
       "橘座" in sysp and "本喵" in sysp and "喜欢：晒太阳" in sysp and "0.18" not in sysp,
       {"len": len(sysp)})
    ck("B22_context_restored_after_use", ch.context_id() == "default", ch.context_id())

    # ============================================================
    # C. 群聊多线（阿橘 + 阿桃）
    # ============================================================
    grp = gc.create_group("测试三人群", [aju["id"], tao_id])
    gid = grp["id"]
    ck("C01_group_created_members_aliases",
       len(grp["members"]) == 2 and any(m["id"] == aju["id"] and m.get("aliases") == ["小橘", "橘座"] for m in grp["members"]),
       [{"id": m["id"], "name": m["name"], "aliases": m.get("aliases")} for m in grp["members"]])

    ck("C02_question_detection",
       gc._looks_like_question("你吃饭了吗？") and gc._looks_like_question("今天吃啥")
       and gc._looks_like_question("你们去哪儿玩") and gc._looks_like_question("这是什么")
       and not gc._looks_like_question("我听着呢") and not gc._looks_like_question("今天天气不错"),
       "")
    ids, names = gc._explicit_mentions("@小橘 你怎么看", grp)
    ck("C03_mention_by_alias", ids == [aju["id"]] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = gc._explicit_mentions("@全体 出来聊天", grp)
    ck("C04_mention_all", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})

    calls: list[dict] = []

    def fake_chat(messages, **kwargs):
        sys_text = messages[0]["content"] if messages else ""
        user_text = messages[-1]["content"] if messages else ""
        calls.append({"sys": sys_text, "user": user_text})
        if "私下印象" in sys_text:
            return "阿橘：话少，人不坏。阿桃：话多，挺热闹。"
        if "你刷到" in user_text:
            return "看着挺舒服的。"
        if "刚结伴去了一趟" in user_text:
            return "一起去了趟，走了不少路，吃了点东西，回来挺高兴。"
        if "你现在不是在跟用户聊天" in sys_text:
            if "刚私下找你发来一句" in user_text:
                return "没出门，在家待着。你那边呢？"
            return "今天风挺大，你出门没？"
        names_ = re.findall(r"你是「([^」]+)」", sys_text)
        name = names_[-1] if names_ else "角色"
        if "你是不是" in user_text or "接着问一句" in user_text or "换个说法" in user_text:
            return "我觉得挺好的，就这样吧。"
        return f"【{name}】好呀，收到～"

    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        # 公开提问 → 两人回答，各自 reply_to 用户消息，thread_root 指向用户提问
        calls.clear()
        res = gc.user_send(gid, "你们俩今天吃啥了？")
        msgs = res["messages"]
        umsg = msgs[0]
        r1, r2 = msgs[1], msgs[2]
        ck("C05_user_question_meta",
           umsg["sender_type"] == "user" and umsg["intent"] == "question"
           and umsg["reply_to"] == 0 and umsg["route"] == "user_question" and umsg["targets"] == [],
           {k: umsg[k] for k in ("id", "intent", "route", "reply_to", "targets", "thread_root")})
        ck("C06_two_roles_answer_user",
           len(msgs) == 3 and r1["sender_id"] == aju["id"] and r2["sender_id"] == tao_id
           and r1["reply_to"] == umsg["id"] and r2["reply_to"] == umsg["id"]
           and r1["route"] == "reply_user_question" and r2["route"] == "reply_user_question"
           and r1["intent"] == "answer" and r2["intent"] == "answer"
           and r1["thread_root"] == umsg["id"] and r2["thread_root"] == umsg["id"]
           and r1["targets"] == ["user"] and r2["targets"] == ["user"],
           [{k: m[k] for k in ("id", "sender_id", "reply_to", "route", "intent", "thread_root", "targets")} for m in (r1, r2)])
        ck("C07_addressing_prompt_and_style_injected",
           len(calls) >= 2 and all("你这轮正在回应" in c["sys"] and "大白话" in c["sys"] for c in calls)
           and all(("用户刚在 #" in c["user"] and "直接回用户" in c["user"]) for c in calls[:2]),
           {"n": len(calls), "u0": calls[0]["user"][-200:] if calls else ""})

        # 用户引用回复阿桃某条消息（不 @ 别人）→ 只有阿桃接话
        target_tao = r2["id"]
        res2 = gc.user_send(gid, "那你呢？", reply_to=target_tao)
        um2 = res2["messages"][0]
        only = res2["messages"][1:]
        ck("C08_user_quote_routes_single_role",
           len(only) == 1 and only[0]["sender_id"] == tao_id
           and um2["route"] == "user_quote" and um2["reply_to"] == target_tao
           and um2["targets"] == [tao_id] and um2["thread_root"] == umsg["id"]
           and only[0]["route"] == "reply_user_quote" and only[0]["reply_to"] == um2["id"]
           and only[0]["thread_root"] == umsg["id"],
           {"um2": {k: um2[k] for k in ("id", "route", "reply_to", "targets", "thread_root")},
            "only": [{k: m[k] for k in ("sender_id", "route", "reply_to", "thread_root")} for m in only]})
        # 引用 + 显式 @ 阿橘 → 只让阿橘接
        res3 = gc.user_send(gid, "@小橘 你来接一句", reply_to=target_tao)
        only3 = res3["messages"][1:]
        ck("C09_quote_plus_mention_overrides",
           len(only3) == 1 and only3[0]["sender_id"] == aju["id"]
           and res3["messages"][0]["targets"] == [aju["id"]],
           {"targets": res3["messages"][0]["targets"], "replied": [m["sender_id"] for m in only3]})
        ok, msg = expect_raises(lambda: gc.user_send(gid, "回个不存在的", reply_to=999999), ValueError)
        ck("C10_invalid_reply_to_rejected", ok and "不存在" in msg, msg)

        # 构造一条「阿橘问阿桃、还没回」的问题，让自动聊天优先作答
        # 注意上面的引用回复里，阿橘已经回过 target_tao 那一条；但阿桃的那条用户引用问题由阿桃答了。
        q_meta = {
            "reply_to": 0, "reply_to_name": "", "targets": [tao_id], "target_names": ["阿桃"],
            "thread_root": 0, "intent": "question", "route": "auto_question",
        }
        qrow = gc._add_message(gid, "character", aju["id"], "阿橘", "阿桃，你周末有空去爬山吗？", q_meta)
        rows_mid = gc._recent_messages(gid, 40)
        pend_tao = gc._pending_questions(rows_mid, dict(grp["members"][1]), grp)
        pend_aju = gc._pending_questions(rows_mid, dict(grp["members"][0]), grp)
        ck("C11_pending_question_tracking",
           any(q["id"] == qrow["id"] for q in pend_tao) and not any(q["id"] == qrow["id"] for q in pend_aju),
           {"qrow": qrow["id"], "pending_tao": [q["id"] for q in pend_tao], "pending_aju": [q["id"] for q in pend_aju]})

        calls.clear()
        res_auto = gc.auto_chat(gid, turns=1, starter_id=tao_id)
        ans = res_auto["messages"][0]
        ck("C12_auto_answers_pending_question",
           ans["sender_id"] == tao_id and ans["reply_to"] == qrow["id"]
           and ans["route"] == "answer_pending_question" and ans["intent"] == "answer"
           and ans["targets"] == [aju["id"]] and ans["thread_root"] == qrow["id"]
           and ans.get("meta", {}).get("auto") is True,
           {k: ans[k] for k in ("id", "sender_id", "reply_to", "route", "intent", "targets", "thread_root")})
        ck("C13_answer_prompt_has_pending_and_myq_context",
           calls and "你这轮正在回应" in calls[-1]["sys"] and "阿橘在 #" in calls[-1]["sys"]
           and "最近别人的对话线" in calls[-1]["sys"] and "别替别人回答" in calls[-1]["sys"]
           and f"#{qrow['id']}" in calls[-1]["user"],
           {"sys_tail": calls[-1]["sys"][-900:] if calls else "", "u_tail": calls[-1]["user"][-320:] if calls else ""})
        rows_after = gc._recent_messages(gid, 40)
        pend_after = gc._pending_questions(rows_after, dict(grp["members"][1]), grp)
        ck("C14_question_marked_answered", not any(q["id"] == qrow["id"] for q in pend_after),
           {"pending_after": [q["id"] for q in pend_after]})
        my_aju = gc._my_questions(rows_after, dict(grp["members"][0]))
        hit_q = next((x for x in my_aju if x["question"]["id"] == qrow["id"]), None)
        ck("C15_my_question_tracks_who_replied",
           hit_q is not None and hit_q["reply"] is not None and hit_q["reply"]["id"] == ans["id"],
           {"found": bool(hit_q), "reply": hit_q["reply"]["id"] if hit_q and hit_q.get("reply") else None})

        # 阿橘接着这条线回复阿桃（无 pending 时顺着最后一条线）
        calls.clear()
        res_cont = gc.auto_chat(gid, turns=1, starter_id=aju["id"])
        cont = res_cont["messages"][0]
        ck("C16_auto_continues_thread",
           cont["sender_id"] == aju["id"] and cont["reply_to"] == ans["id"]
           and cont["route"] in ("continue_thread", "continue_thread_answer") and cont["targets"] == [tao_id]
           and cont["thread_root"] == qrow["id"],
           {k: cont[k] for k in ("id", "sender_id", "reply_to", "route", "targets", "thread_root")})
        ck("C17_transcript_has_thread_markers",
           "↩#" in calls[-1]["user"] and "→" in calls[-1]["user"] and f"#{ans['id']}" in calls[-1]["user"]
           and "你之前问过的问题" in calls[-1]["sys"] and "阿桃在 #" in calls[-1]["sys"]
           and "接了" in calls[-1]["sys"] and f"#{qrow['id']}" in calls[-1]["sys"],
           calls[-1]["user"][:500])

        # 旧消息 meta={"reply_to":"user"} 兼容
        conn_g = gc._conn()
        cur = conn_g.execute(
            "INSERT INTO group_messages(group_id, sender_type, sender_id, sender_name, content, meta, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (gid, "character", aju["id"], "阿橘", "嗯。", json.dumps({"reply_to": "user", "auto": True}, ensure_ascii=False), NOW),
        )
        conn_g.commit()
        legacy_row = conn_g.execute("SELECT * FROM group_messages WHERE id=?", (cur.lastrowid,)).fetchone()
        lpub = gc._msg_public(legacy_row)
        ck("C18_legacy_meta_compat",
           lpub["reply_to"] == 0 and lpub["targets"] == ["user"] and lpub["target_names"] == ["用户"]
           and lpub["route"] == "legacy_user_reply" and lpub.get("legacy_reply_to") == "user"
           and lpub["intent"] == "" and lpub["thread_root"] == 0,
           {k: lpub[k] for k in ("reply_to", "targets", "target_names", "route", "intent", "thread_root", "legacy_reply_to")})

        # 群聊记进记忆：提示词也带大白话口径
        calls.clear()
        mem_res = gc.memorize(gid)
        ck("C19_memorize_uses_plain_style",
           len(mem_res.get("memories") or []) == 2 and calls
           and all("大白话" in c["sys"] and "似是而非" in c["sys"] for c in calls),
           {"memories": len(mem_res.get("memories") or []), "n": len(calls), "skipped": mem_res.get("skipped")})

    # ============================================================
    # D. 社交引擎：性格/关系权重与分布
    # ============================================================
    so.reset_social()
    aju_item = ch.get_item(aju["id"])
    tao_item = ch.get_item(tao_id)
    man_item = ch.get_item(man_id)
    traits_aju = so.traits_of(aju_item)
    traits_tao = so.traits_of(tao_item)
    traits_man = so.traits_of(man_item)
    ck("D01_traits_talky_gt_quiet",
       traits_tao["extraversion"] > traits_aju["extraversion"] > traits_man["extraversion"]
       and traits_tao["sociability"] > traits_aju["sociability"] > traits_man["sociability"],
       {"tao": traits_tao, "aju": traits_aju, "man": traits_man})
    ck("D02_actor_weight_ordered",
       so.actor_weight(tao_item) > so.actor_weight(aju_item) * 1.6 > so.actor_weight(man_item) * 1.4,
       {"tao": round(so.actor_weight(tao_item), 3), "aju": round(so.actor_weight(aju_item), 3),
        "man": round(so.actor_weight(man_item), 3)})

    # 权重分布：活泼 vs 安静（600 次）
    rng = random.Random(20261221)
    cnt = {"tao": 0, "aju": 0, "man": 0}
    for _ in range(600):
        who = so.pick_dm_actor([aju_item, tao_item, man_item], rng)
        cnt[{"阿桃": "tao", "阿橘": "aju", "阿慢": "man"}.get(who["name"], "man")] += 1
    ck("D03_actor_sampling_biased_by_personality",
       cnt["tao"] > cnt["aju"] * 1.6 and cnt["aju"] > cnt["man"],
       {"counts": cnt})

    # 有向关系 + 不对称
    so.set_relation(aju["id"], tao_id, familiarity=0.8, affection=0.9, trust=0.8, rapport=0.7)
    rel_at = so.get_relation(aju["id"], tao_id)
    rel_ta = so.get_relation(tao_id, aju["id"])
    ck("D04_relation_directed_asymmetric",
       rel_at["affection"] == 0.9 and rel_ta["affection"] < 0.2
       and so.relation_label(rel_at) != so.relation_label(rel_ta)
       and so.relation_label(rel_at) == "关系很铁"
       and so.relation_label(rel_ta) == "还不太熟",
       {"aju_to_tao": rel_at, "tao_to_aju": rel_ta})
    clamped = so.set_relation(aju["id"], tao_id, affection=5.5, familiarity=-1)
    ck("D05_relation_values_clamped", clamped["affection"] == 1.0 and clamped["familiarity"] == 0.0, clamped)

    # 找谁聊：关系好 & 共同爱好 & 未完成话题 → 权重更高
    so.reset_social()
    so.set_relation(aju["id"], tao_id, familiarity=0.8, affection=0.9, trust=0.8, rapport=0.7)
    so.set_relation(aju["id"], man_id, familiarity=0.1, affection=0.1)
    w_tao = so.partner_weight(aju["id"], tao_item, NOW)
    w_man = so.partner_weight(aju["id"], man_item, NOW)
    ck("D06_partner_weight_prefers_close_relation", w_tao > w_man * 5,
       {"w_tao": round(w_tao, 3), "w_man": round(w_man, 3)})
    cnt2 = {"tao": 0, "man": 0}
    for _ in range(600):
        p = so.pick_dm_partner([aju_item, tao_item, man_item], aju["id"], NOW, rng)
        cnt2["tao" if p["id"] == tao_id else "man"] += 1
    ck("D07_partner_sampling_biased_by_relation", cnt2["tao"] > cnt2["man"] * 6, cnt2)
    # 未完成话题加成
    so.set_relation(aju["id"], man_id, affection=0.3, familiarity=0.3)
    so.set_relation(aju["id"], tao_id, affection=0.3, familiarity=0.3)
    w_tao2 = so.partner_weight(aju["id"], tao_item, NOW)
    w_man2 = so.partner_weight(aju["id"], man_item, NOW)
    so.set_relation(aju["id"], man_id, unfinished=True, unfinished_topic="周末去不去爬山")
    w_man2_unf = so.partner_weight(aju["id"], man_item, NOW)
    ck("D08_unfinished_topic_boosts_weight", w_man2_unf > w_man2 * 1.7 and w_man2_unf > w_tao2 * 1.4,
       {"base_man": round(w_man2, 3), "unfinished_man": round(w_man2_unf, 3), "tao": round(w_tao2, 3)})
    # 刚聊过冷却惩罚
    so.set_relation(aju["id"], tao_id, affection=0.3, familiarity=0.3, last_talk_at=NOW - 30 * 60_000)
    w_recent = so.partner_weight(aju["id"], tao_item, NOW)
    so.set_relation(aju["id"], tao_id, last_talk_at=NOW - 48 * 3600_000)
    w_old = so.partner_weight(aju["id"], tao_item, NOW)
    ck("D09_recent_talk_penalized", w_recent < w_old * 0.2, {"recent": round(w_recent, 3), "old": round(w_old, 3)})
    # 共同爱好加成
    so.set_relation(aju["id"], tao_id, affection=0.3, familiarity=0.3, last_talk_at=0)
    so.set_relation(aju["id"], man_id, unfinished=False, unfinished_topic="", affection=0.3, familiarity=0.3)
    w_share = so.partner_weight(aju["id"], tao_item, NOW)
    w_noshare = so.partner_weight(aju["id"], man_item, NOW)
    ck("D10_shared_likes_boost_weight", so.shared_likes(aju_item, tao_item) >= 1 and w_share > w_noshare * 1.2,
       {"shared": so.shared_likes(aju_item, tao_item), "w_share": round(w_share, 3), "w_other": round(w_noshare, 3)})

    # ============================================================
    # E. 情绪：原因 / 强度 / 边界 / 衰减 / 影响主动度
    # ============================================================
    so.reset_social()
    m0 = so.get_mood(aju["id"], now=NOW)
    ck("E01_default_calm", m0["active"] is False and m0["mood"] == "calm", m0)
    m1 = so.apply_mood(aju["id"], "annoyed", 0.6, "群里话说一半被打断了", now=NOW)
    ck("E02_mood_applied_with_cause",
       m1["active"] and m1["mood"] == "annoyed" and abs(m1["intensity"] - 0.6) < 1e-6
       and "打断" in m1["cause"] and m1["decay_at"] > NOW, m1)
    mb = so.mood_block(aju["id"], now=NOW)
    ck("E03_mood_block_has_reason_boundary_plain",
       "有点烦" in mb and "打断" in mb and "别骂人" in mb and "别阴阳怪气" in mb
       and "不羞辱人" in mb and "自伤" in mb and "抑郁" not in mb,
       mb)
    w_calm = so.actor_weight(aju_item, now=NOW)
    # 活跃度是在有情绪时下降的，先测一次“无情绪基线”
    so.clear_mood(aju["id"], now=NOW)
    base_w = so.actor_weight(aju_item, now=NOW)
    so.apply_mood(aju["id"], "annoyed", 0.6, "群里话说一半被打断了", now=NOW)
    annoyed_w = so.actor_weight(aju_item, now=NOW)
    so.apply_mood(aju["id"], "happy", 0.5, "晒太阳晒舒服了", now=NOW)
    happy_w = so.actor_weight(aju_item, now=NOW)
    ck("E04_mood_changes_initiative_weight",
       annoyed_w < base_w * 0.7 and happy_w > base_w * 1.1,
       {"base": round(base_w, 3), "annoyed": round(annoyed_w, 3), "happy": round(happy_w, 3), "m1": round(w_calm, 3)})
    so.apply_mood(aju["id"], "angry", 0.55, "约好一起出门却被放鸽子", now=NOW)
    ang = so.mood_block(aju["id"], now=NOW)
    ck("E05_angry_boundary_no_abuse_threat_selfharm",
       "正在生气" in ang and "别搞人身攻击" in ang and "别威胁" in ang and "自伤" in ang and "别翻旧账" in ang, ang)
    so.clear_mood(aju["id"], now=NOW)
    so.apply_mood(aju["id"], "low", 0.4, "今天就是提不起劲", now=NOW)
    lowb = so.mood_block(aju["id"], now=NOW)
    ck("E06_low_mood_called_low_not_clinical",
       "有点低落、没劲" in lowb and "会缓下来" in lowb and "临床" not in lowb and "抑郁" not in lowb and "自伤" in lowb, lowb)
    ok, msg = expect_raises(lambda: so.apply_mood(aju["id"], "depressed", 0.5, "x"), ValueError)
    ck("E07_invalid_mood_rejected", ok and "情绪" in msg, msg)
    # 衰减：过期后自动失效
    soon = NOW + 10 * 60_000
    so.apply_mood(tao_id, "sulky", 0.5, "被冷落了有点憋屈", now=soon)
    before = so.get_mood(tao_id, now=soon + 1)
    after = so.get_mood(tao_id, now=soon + 7 * 3600_000)
    decayed = so.decay_moods(now=soon + 7 * 3600_000)
    ck("E08_mood_decays_to_calm",
       before["active"] and before["mood"] == "sulky" and after["active"] is False and after["mood"] == "calm"
       and decayed >= 1, {"before": before, "after": after, "decayed": decayed})
    # 情绪强度上限 & 持久时长参考：低强度短，高强度长
    mm = so.apply_mood(man_id, "angry", 0.05, "小事", now=NOW)
    ms = so.apply_mood(man_id, "angry", 0.9, "大事", now=NOW)
    ck("E09_mood_intensity_floor_and_decay_scales",
       mm["intensity"] >= 0.1 and ms["intensity"] <= 1.0 and ms["decay_at"] > NOW, {"low": mm, "high": ms})
    so.reset_social()

    # ============================================================
    # F. 私聊（兜底 / LLM / 未完成话题 / 写作口径 / 情绪注入）
    # ============================================================
    so.reset_social()
    so.set_relation(aju["id"], tao_id, familiarity=0.5, affection=0.55, trust=0.5, rapport=0.5,
                    unfinished=True, unfinished_topic="周末去不去爬山")
    # 兜底：LLM 不可用
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("no network")):
        d1 = so.dm_chat(now=NOW, rng=random.Random(1), actor_id=aju["id"], partner_id=tao_id)
        ck("F01_fallback_dm_uses_unfinished_topic",
           d1["done"] and d1["action"] == "dm_chat" and d1["motive"] == "continue"
           and d1["used_fallback"] is True
           and "周末去不去爬山" in d1["lines"][0] and d1["lines"][1] and d1["unfinished"] is False,
           d1)
        d1_rel = so.get_relation(aju["id"], tao_id)
        ck("F02_dm_updates_relation_and_clears_unfinished",
           d1_rel["unfinished"] is False and d1_rel["unfinished_topic"] == ""
           and d1_rel["affection"] > 0.55 and d1_rel["last_talk_at"] == NOW
           and d1_rel["familiarity"] > 0.5 and d1_rel["trust"] > 0.5 and d1_rel["rapport"] > 0.5,
           {k: d1_rel[k] for k in ("familiarity", "affection", "trust", "rapport", "unfinished", "unfinished_topic", "last_talk_at")})
        # 兜底文案应是大白话（不含文青词）
        ck("F03_fallback_lines_not_vague",
           not ws.looks_vague(d1["lines"][0]) and not ws.looks_vague(d1["lines"][1]), d1["lines"])
        # fallback 问句会留下新的扣子（ZeroRng → greeting → "你呢？"）
        d2 = so.dm_chat(now=NOW + 1000, rng=FixedRng(0.0), actor_id=aju["id"], partner_id=tao_id)
        ck("F04_fallback_question_leaves_unfinished",
           d2["motive"] == "greeting" and d2["unfinished"] is True
           and "在干嘛呢" in d2["lines"][0] and d2["unfinished_topic"] == d2["lines"][1]
           and so.get_relation(aju["id"], tao_id)["unfinished"] is True,
           {k: d2[k] for k in ("motive", "lines", "unfinished", "unfinished_topic", "used_fallback")})
        ck("F05_dm_event_and_messages_persisted",
           len(so.list_events(20, "dm_chat")) >= 2 and len(so.list_messages(50)) >= 4
           and any(m["event_id"] == d2["event"]["event_id"] for m in so.list_messages(50)),
           {"events": len(so.list_events(20, "dm_chat")), "messages": len(so.list_messages(50))})
    # LLM 可用：提示词含身份卡 + 写作口径 + 情绪 + 关系
    so.reset_social()
    so.set_relation(aju["id"], tao_id, familiarity=0.6, affection=0.65, trust=0.6, rapport=0.6)
    so.apply_mood(aju["id"], "annoyed", 0.55, "刚才群里被打断话头", now=NOW)
    calls.clear()
    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        d3 = so.dm_chat(now=NOW, rng=random.Random(7), actor_id=aju["id"], partner_id=tao_id)
    ck("F06_llm_dm_used_and_plain",
       d3["done"] and d3["used_fallback"] is False and d3["lines"][0] == "今天风挺大，你出门没？"
       and d3["lines"][1] == "没出门，在家待着。你那边呢？"
       and d3["unfinished"] is True and d3["unfinished_topic"] == "没出门，在家待着。你那边呢？",
       {k: d3[k] for k in ("lines", "used_fallback", "motive", "unfinished", "unfinished_topic")})
    call_a, call_b = calls[0], calls[1]
    ck("F07_dm_prompt_has_identity_style_mood_relation",
       "橘座" in call_a["sys"] and "本喵" in call_a["sys"] and "大白话" in call_a["sys"]
       and "你现在不是在跟用户聊天" in call_a["sys"] and "有点烦" in call_a["sys"]
       and "刚才群里被打断话头" in call_a["sys"] and "不骂人" in call_a["sys"]
       and "你跟「阿桃」的关系" in call_a["sys"] and "不要报数字" in call_a["sys"]
       and "阿桃" in call_b["sys"] and "桃" in call_b["sys"],
       {"a": call_a["sys"][-700:], "b": call_b["sys"][-300:]})
    ck("F08_dm_second_prompt_contains_first_line",
       "今天风挺大，你出门没？" in call_b["user"], call_b["user"])
    ck("F09_dm_runs_in_actor_context_then_restores", ch.context_id() == "default", ch.context_id())

    # 未完成话题 + LLM：motive continue 提示里带上次话题，问号会更新未完成
    so.update_relationship(aju["id"], tao_id, NOW, talk=False)
    so.set_relation(aju["id"], tao_id, unfinished=True, unfinished_topic="上次说好周末去爬山")
    calls.clear()
    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        d4 = so.dm_chat(now=NOW + 2000, rng=random.Random(1), actor_id=aju["id"], partner_id=tao_id)
    ck("F10_dm_continue_prompt_carries_topic",
       d4["motive"] == "continue" and "上次说好周末去爬山" in calls[0]["user"]
       and "上次说好周末去爬山" in calls[0]["sys"], {"motive": d4["motive"], "u": calls[0]["user"][:200]})

    # ============================================================
    # G. 朋友圈互动
    # ============================================================
    def add_moment(path: str, content: str, ts: int) -> None:
        p = Path(path)
        conn = sqlite3.connect(str(p), timeout=5.0)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "moments" not in tables:
                db.init_db_file(p)
            conn.execute(
                "INSERT INTO moments(content, mood, source_type, source_ref, time_slot, created_at) VALUES(?,?,?,?,?,?)",
                (content, "happy", "manual", "k557", "day", ts),
            )
            conn.commit()
        finally:
            conn.close()

    so.reset_social()
    mts = NOW - 30 * 60_000
    add_moment(aju_item["db_path"], "阿橘今天在窗台晒了一下午太阳。", mts)
    add_moment(tao["db_path"], "阿桃今天唱歌唱得挺过瘾。", mts + 1000)
    add_moment(man_item["db_path"], "阿慢看完了一本书。", mts + 2000)
    # 因为 db 路径可能被之前写入过 moments，这里只验证新写入的内容被收进来
    collected = so.collect_moments(100)
    owners = {m["owner_id"] for m in collected}
    ck("G01_collect_moments_all_roles",
       owners == {aju["id"], tao_id, man_id}
       and any("阿橘今天在窗台" in m["content"] and m["owner_name"] == "阿橘" for m in collected),
       {"owners": sorted(owners), "n": len(collected)})
    # 权重：关系好的动态更愿意去互动
    so.set_relation(aju["id"], tao_id, familiarity=0.7, affection=0.9, trust=0.7)
    so.set_relation(aju["id"], man_id, familiarity=0.1, affection=0.05)
    so.set_relation(aju["id"], "default", affection=0.05)
    so.set_relation(tao_id, aju["id"], affection=0.8)
    so.set_relation(tao_id, man_id, affection=0.1)
    cands = so._moment_candidates([aju_item, tao_item, man_item, default_item], NOW)
    c_aju_tao = [w for w, a, m in cands if a["id"] == aju["id"] and m["owner_id"] == tao_id]
    c_aju_man = [w for w, a, m in cands if a["id"] == aju["id"] and m["owner_id"] == man_id]
    ck("G02_moment_weight_favors_close_relation",
       bool(c_aju_tao) and bool(c_aju_man) and max(c_aju_tao) > max(c_aju_man) * 5,
       {"tao": max(c_aju_tao) if c_aju_tao else 0, "man": max(c_aju_man) if c_aju_man else 0})
    # 互动（fake LLM）→ 写入动作表 + 事件 + 关系
    calls.clear()
    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        mi = so.moments_interact(now=NOW, rng=random.Random(11))
    ck("G03_moments_interact_done_and_persisted",
       mi["done"] and mi["action"] == "moments_interact" and mi["kind"] in ("moments_comment", "moments_like")
       and (mi["liked"] or mi["comment"]) and len(mi["comment"]) <= 40
       and not ws.looks_vague(mi["comment"])
       and len(so.list_events(20, mi["kind"])) >= 1,
       {k: mi.get(k) for k in ("action", "kind", "actor_name", "owner_name", "liked", "comment", "used_fallback")})
    feed = so.moments_feed(50)
    hit = next((x for x in feed if x["owner_id"] == mi["owner_id"] and int(x["id"]) == int(mi["moment_id"])), None)
    ck("G04_moments_feed_shows_likes_comments",
       hit is not None
       and (any(a["actor_id"] == mi["actor_id"] for a in hit.get("likes", []))
            or any(a["actor_id"] == mi["actor_id"] for a in hit.get("comments", []))),
       hit)
    acted = {(m["owner_id"], int(m["id"]), mi["actor_id"]) for m in collected}
    cands2 = so._moment_candidates([aju_item, tao_item, man_item, default_item], NOW)
    still = [w for w, a, m in cands2 if a["id"] == mi["actor_id"] and m["owner_id"] == mi["owner_id"] and int(m["id"]) == mi["moment_id"]]
    ck("G05_same_actor_not_repeat_same_moment", not still, {"still": still})
    # 兜底评论
    owner_obj = next((it for it in ch.list_items() if it["id"] == tao_id), tao_item)
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        ctext, cok = so._moment_comment(aju_item, owner_obj, {"content": "今天唱歌唱得挺过瘾。"}, NOW)
    ck("G06_moment_comment_fallback_plain_short",
       ctext and len(ctext) <= 40 and cok is False and not ws.looks_vague(ctext), ctext)
    co = so._moment_comment(aju_item, owner_obj, {"content": "x"}, NOW) if False else None
    # prompt 检查

    calls.clear()
    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        so._moment_comment(aju_item, owner_obj, {"content": "今天唱歌唱得挺过瘾。"}, NOW)
    ck("G07_moment_comment_prompt_has_plain_style",
       calls and "大白话" in calls[-1]["sys"] and "不超过 40 字" in calls[-1]["user"]
       and "橘座" in calls[-1]["sys"], calls[-1]["user"][:200] if calls else "")
    # 无候选（时间太久）→ 跳过
    rng = random.Random(1)

    # ============================================================
    # H. 结伴旅行
    # ============================================================
    so.reset_social()
    # 关系铁 + 外向：阿桃 与 小桌（临时提高小桌性格外向）
    ch.update_character("default", personality={"extraversion": 0.8, "agreeableness": 0.75, "sensitivity": 0.4,
                                               "curiosity": 0.7, "orderliness": 0.5})
    def_item2 = ch.get_item("default")
    for a_, b_ in ((tao_id, "default"), ("default", tao_id)):
        so.set_relation(a_, b_, familiarity=0.85, affection=0.95, trust=0.85, rapport=0.8)
    # 阿橘跟二者关系一般，不会被拉去
    so.set_relation(aju["id"], tao_id, affection=0.2, familiarity=0.2)
    so.set_relation(aju["id"], "default", affection=0.2, familiarity=0.2)
    so.set_relation(tao_id, aju["id"], affection=0.2, familiarity=0.2)
    so.set_relation("default", aju["id"], affection=0.2, familiarity=0.2)
    calls.clear()
    with mock.patch.object(llm_client, "chat", side_effect=fake_chat):
        tr1 = so.plan_trip(now=NOW, rng=random.Random(5))
    ck("H01_trip_plan_accepted_by_close_outgoing_pair",
       tr1["done"] and tr1["action"] == "travel_together" and tr1["accepted"] is True
       and set(tr1["member_ids"]) == {tao_id, "default"}
       and tr1["destination"] and tr1["theme"] and tr1["story"]
       and not ws.looks_vague(tr1["story"]) and len(tr1["story"]) <= 110
       and tr1["event"]["kind"] == "travel_together",
       {k: tr1.get(k) for k in ("accepted", "destination", "theme", "member_names", "declined_names", "story")})
    act = so.active_trip(now=NOW + 1000)
    ck("H02_active_trip_after_plan",
       act is not None and act["id"] == tr1["trip_id"] and act["status"] == "ongoing" and act["ends_at"] > NOW,
       act)
    ck("H03_trip_sets_happy_and_bumps_relations",
       all(tr1["moods"][mid]["active"] and tr1["moods"][mid]["mood"] == "happy" for mid in tr1["member_ids"])
       and so.get_relation(tao_id, "default")["affection"] > 0.95
       and so.get_relation("default", tao_id)["affection"] > 0.95,
       {"moods": tr1["moods"], "aff": so.get_relation(tao_id, "default")["affection"]})
    tr_again = so.plan_trip(now=NOW + 1000, rng=random.Random(5))
    ck("H04_second_trip_blocked_while_ongoing",
       tr_again["done"] is False and "旅行中" in tr_again.get("skipped", ""), tr_again.get("skipped"))
    # 旅行结束后 status=ended，可重新计划
    end_t = act["ends_at"] + 1000
    act_end = so.active_trip(now=end_t)
    trips_all = so.list_trips(20, now=end_t)
    ck("H05_trip_ends_after_ends_at",
       act_end is None and any(t["id"] == tr1["trip_id"] and t["status"] == "ended" for t in trips_all),
       {"active": act_end, "status": trips_all[0]["status"] if trips_all else ""})
    # 旅行文案提示词带大白话，不写攻略/煽情
    ck("H06_trip_story_prompt_plain_style",
       calls and "大白话" in calls[-1]["sys"] and "别煽情" in calls[-1]["user"]
       and "别写攻略" in calls[-1]["user"], calls[-1]["user"][:240] if calls else "")
    # 被婉拒：关系一般 + 很宅 → 一定会拒，发起人有点烦/别扭，写事件，无 active trip
    so.reset_social()
    for cid_ in (aju["id"], "default"):
        ch.update_character(cid_, personality={"extraversion": 0.08, "agreeableness": 0.45, "sensitivity": 0.4,
                                               "curiosity": 0.3, "orderliness": 0.5})
    for a_, b_ in ((aju["id"], "default"), ("default", aju["id"])):
        so.set_relation(a_, b_, familiarity=0.55, affection=0.60, trust=0.55, rapport=0.55)
    tr2 = so.plan_trip(now=NOW, rng=random.Random(3))
    ck("H07_shy_general_relation_trip_declined",
       tr2["done"] and tr2["accepted"] is False and len(tr2["declined_ids"]) == 1
       and tr2["member_ids"] == [tr2["initiator_id"]] and tr2["event"]["kind"] == "travel_declined"
       and tr2["mood"]["active"] and tr2["mood"]["mood"] in ("annoyed", "sulky")
       and "婉拒" in tr2["mood"]["cause"], tr2)
    ck("H08_declined_trip_no_active_trip_and_blocks_due_mood",
       so.active_trip(now=NOW + 1000) is None
       and so.mood_factor(tr2["initiator_id"], now=NOW) <= 0.65,
       {"mood_factor": so.mood_factor(tr2["initiator_id"], now=NOW)})
    # 旅行候选为空时跳过
    so.reset_social()
    tr3 = so.plan_trip(now=NOW, rng=random.Random(3))
    ck("H09_no_trip_candidates_skips_gracefully",
       tr3["done"] is False and "熟到" in tr3.get("skipped", ""), tr3.get("skipped"))

    # ============================================================
    # I. tick 门控：自动开关 / 用户空闲 / 冷却 / 随机跳过 / force
    # ============================================================
    so.reset_social()
    # 让 default 库有一个“很久以前的用户消息”，避免空闲门控干扰
    add_moment_only = None
    conn_d = db.get_conn()
    conn_d.execute("INSERT INTO sessions(id, created_at, last_active_at) VALUES('s_k557',?,?) "
                   "ON CONFLICT(id) DO UPDATE SET last_active_at=excluded.last_active_at", (NOW - 10 * 86400_000, NOW - 10 * 86400_000))
    conn_d.execute("INSERT INTO messages(id, session_id, seq, role, content, time) VALUES('m_k557_old','s_k557',1,'user','老消息',?) "
                   "ON CONFLICT(id) DO UPDATE SET time=excluded.time", (NOW - 10 * 86400_000,))
    conn_d.commit()
    # 群聊里刚才用户发过消息 → 空闲门控用群聊时间判断；这里把测试群时间改老，避免干扰
    gconn = gc._conn()
    gconn.execute("UPDATE group_messages SET created_at=? WHERE group_id=?", (NOW - 10 * 86400_000, gid))
    gconn.commit()
    # 无 LLM 时用 force 直接跑一次私聊，比较稳
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        so.set_auto_enabled(False)
        t_off = so.tick(now=NOW, rng=random.Random(1))
        ck("I01_auto_disabled_skips", t_off["done"] is False and "暂停" in t_off["skipped"], t_off)
        so.set_auto_enabled(True)
        # 用户刚活动（默认库插入一条最新用户消息）
        conn_d.execute("INSERT INTO messages(id, session_id, seq, role, content, time) VALUES('m_k557_new','s_k557',2,'user','刚说一句',?) "
                       "ON CONFLICT(id) DO UPDATE SET time=excluded.time", (NOW - 60_000,))
        conn_d.commit()
        t_idle = so.tick(now=NOW, rng=random.Random(1))
        ck("I02_recent_user_activity_skips", t_idle["done"] is False and "刚说过话" in t_idle["skipped"], t_idle)
        conn_d.execute("UPDATE messages SET time=? WHERE id='m_k557_new'", (NOW - 10 * 86400_000,))
        conn_d.commit()
        # 随机跳过：rng.random()=0.99 > 0.45
        t_skip = so.tick(now=NOW, rng=FixedRng(0.99))
        ck("I03_random_skip_not_always_talk",
           t_skip["done"] is False and "各干各的" in t_skip["skipped"] and t_skip["action"] == "", t_skip)
        # 跳过也会推后 last_tick_at，30 分钟内不再反复抽
        t_cd = so.tick(now=NOW + 60_000, rng=random.Random(1))
        ck("I04_cooldown_after_skip", t_cd["done"] is False and "刚活动过" in t_cd["skipped"], t_cd)
        # force 绕过一切门控（包括随机跳过/冷却），指定 dm_chat 必成功
        so.reset_social()
        # reset 后 last user 仍是老消息，fine
        t_force = so.tick(force=True, now=NOW + 120_000, rng=FixedRng(0.0), action="dm_chat")
        ck("I05_force_bypasses_gates",
           t_force["done"] is True and t_force["action"] == "dm_chat" and t_force.get("forced") is True
           and t_force.get("used_fallback") is True,
           {k: t_force.get(k) for k in ("done", "action", "actor_name", "partner_name", "used_fallback", "forced")})
        # 自动模式随机概率高时也能成功，且 last_tick_at 推进
        so.reset_social()
        # 用 rng=0.0 只影响随机门控；后续动作选择/搭话可能调用同一 FixedRng(0)，选 dm 然后 greeting
        t_auto = so.tick(now=NOW + 200_000, rng=FixedRng(0.0))
        ck("I06_auto_tick_runs_when_gates_pass",
           t_auto["done"] is True and t_auto["action"] in ("dm_chat", "moments_interact", "travel_together")
           and so.summary()["last_tick_at"] == NOW + 200_000,
           {k: t_auto.get(k) for k in ("done", "action", "actor_name", "partner_name", "kind", "forced")})
        # 指定非法动作
        t_bad = so.tick(force=True, action="hack")
        ck("I07_unknown_action_skips", t_bad["done"] is False and "不认识" in t_bad["skipped"], t_bad)
    # 手动 API tick 非法动作 400
    rbad = client.post("/api/social/tick", json={"force": True, "action": "hack"})
    ck("I08_api_tick_invalid_action_400", rbad.status_code == 400 and "不认识" in rbad.text, rbad.text[:200])

    # ============================================================
    # J. 汇总 / API / 页面 / 清理 / 重置
    # ============================================================
    so.reset_social()
    so.set_relation(aju["id"], tao_id, familiarity=0.8, affection=0.85, trust=0.8, rapport=0.7)
    so.apply_mood(tao_id, "happy", 0.5, "晒太阳晒舒服了", now=NOW)
    with mock.patch.object(llm_client, "chat", side_effect=RuntimeError("offline")):
        so.dm_chat(now=NOW, rng=FixedRng(0.0), actor_id=aju["id"], partner_id=tao_id)
    rg = client.get("/api/social")
    ck("J01_api_social_summary", rg.status_code == 200, rg.text[:200])
    summ = rg.json() if rg.status_code == 200 else {}
    ck("J02_summary_shape_and_relations_defaults",
       summ.get("ok") is True and set(summ.keys()) >= {"characters", "relations", "events", "messages", "trips", "moments",
                                                       "auto_enabled", "idle_minutes", "min_interval_min", "tick_probability"}
       and len(summ.get("characters", [])) == 4 and len(summ.get("relations", [])) == 12
       and any(r["owner_id"] == aju["id"] and r["peer_id"] == tao_id and r["affection"] >= 0.85 for r in summ.get("relations", []))
       and any(c["id"] == aju["id"] and "extraversion" in c["traits"] for c in summ.get("characters", []))
       and len(summ.get("events", [])) >= 1 and len(summ.get("messages", [])) >= 2,
       {"chars": len(summ.get("characters", [])), "rels": len(summ.get("relations", [])),
        "events": len(summ.get("events", [])), "msgs": len(summ.get("messages", []))})
    r_auto_off = client.post("/api/social/auto", json={"enabled": False})
    ck("J03_api_auto_toggle",
       r_auto_off.status_code == 200 and r_auto_off.json().get("auto_enabled") is False
       and client.get("/api/social").json().get("auto_enabled") is False, r_auto_off.text[:200])
    client.post("/api/social/auto", json={"enabled": True})
    r_clear = client.post("/api/social/clear-events")
    s_after_clear = client.get("/api/social").json()
    ck("J04_api_clear_events_keeps_relations",
       r_clear.status_code == 200 and s_after_clear["events"] == [] and s_after_clear["messages"] == []
       and any(r["owner_id"] == aju["id"] and r["peer_id"] == tao_id and r["affection"] >= 0.85 for r in s_after_clear["relations"]),
       {"events": len(s_after_clear["events"]), "msgs": len(s_after_clear["messages"])})
    r_reset = client.post("/api/social/reset")
    s_after_reset = client.get("/api/social").json()
    ck("J05_api_reset_clears_relations_moods_trips",
       r_reset.status_code == 200
       and all(abs(r["affection"] - 0.15) < 1e-6 and abs(r["familiarity"] - 0.18) < 1e-6
               and abs(r["trust"] - 0.15) < 1e-6 and abs(r["rapport"] - 0.10) < 1e-6
               for r in s_after_reset["relations"])
       and all(not c["mood"]["active"] for c in s_after_reset["characters"])
       and s_after_reset["trips"] == [] and s_after_reset["events"] == [],
       {"sample_rel": s_after_reset["relations"][0] if s_after_reset.get("relations") else None})
    # 页面与静态
    rr_social = client.get("/social.html")
    rr_shell = client.get("/shell.html")
    rr_group = client.get("/group.html")
    ck("J06_social_page_served", rr_social.status_code == 200 and "social.js" not in rr_social.text
       and "btnTick" in rr_social.text and "autoToggle" in rr_social.text and "/api/social" in rr_social.text,
       {"status": rr_social.status_code, "len": len(rr_social.text)})
    ck("J07_shell_has_social_tab_and_identity_ui",
       rr_shell.status_code == 200 and "social.html?v=" in rr_shell.text and "data-page=\"social\"" in rr_shell.text
       and "charMore" in rr_shell.text and "char-persona" in rr_shell.text and "data-pf-dim" in rr_shell.text
       and "setCharPersona" in rr_shell.text,
       {"status": rr_shell.status_code, "len": len(rr_shell.text)})
    ck("J08_group_page_has_reply_ui",
       rr_group.status_code == 200 and "replyBar" in rr_group.text and "data-reply" in rr_group.text
       and "reply_to" in rr_group.text and "replybtn" in rr_group.text and "quote" in rr_group.text,
       {"status": rr_group.status_code, "len": len(rr_group.text)})

    # 删除角色清理 social 数据
    so.set_relation(man_id, aju["id"], familiarity=0.5, affection=0.5)
    so.apply_mood(man_id, "low", 0.4, "今天提不起劲", now=NOW)
    gone = ch.delete_character(man_id)
    rels_after_del = so.summary()["relations"]
    ck("J09_delete_character_cleans_social",
       gone.get("id") == man_id and bool(gone.get("moved_to")) and Path(gone.get("moved_to", "")).exists()
       and all(r["owner_id"] != man_id and r["peer_id"] != man_id for r in rels_after_del)
       and not any(c["id"] == man_id for c in so.summary()["characters"])
       and all(ch.get_item(x["id"])["id"] != man_id for x in ch.list_items()),
       {"deleted": gone, "relations": len(rels_after_del), "chars": [c["name"] for c in ch.list_items()]})
    # 重置开关后再启用，方便后续 UI 测试
    so.set_auto_enabled(True)

    # 输出
    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {
        "suite": "k557_social_v3_backend",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": passed, "total": total, "all_ok": passed == total,
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k557_social_v3_backend.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT {passed}/{total} -> {out_path}", flush=True)
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())