# -*- coding: utf-8 -*-
"""K594 边界加固回归：@提及、角色更新原子性/重名冲突、社交重置/旅行并发/偶发低落保护。

运行：python -X utf8 scripts/test_k594_social_hardening.py
输出：eval/autonomy/k594_social_hardening.json
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k594-"))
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


def _insert_trip(so, trip_id: str, created_at: int, members: list[str], declined: list[str],
                 now: int, days: int = 1, status: str = "ongoing") -> None:
    conn = so._conn()
    with so._lock:
        conn.execute(
            "INSERT INTO social_trips(id, destination, theme, member_ids, declined_ids, status, story, "
            "created_at, started_at, ends_at, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (trip_id, "附近公园", "散步", json.dumps(members, ensure_ascii=False),
             json.dumps(declined, ensure_ascii=False), status, "",
             created_at, created_at, now + days * 86400_000,
             json.dumps({"days": days, "initiator_id": members[0] if members else ""}, ensure_ascii=False)),
        )
        conn.commit()


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.core import characters as ch
    from app.core import group_chat as gc
    from app.core import social as so
    from app.llm import client as llm_client
    from app.llm import prompt as llm_prompt
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    NOW = int(time.time() * 1000)
    s.set("llm.active", "ark:doubao-seed-2-1-lite-260915")
    s.set("llm.api_key.ark", "sk-ark-test")
    db.get_root_conn()
    ch.ensure()
    so.reset_social()
    so.set_auto_enabled(True)

    # ============================================================
    # A. 角色创建/更新边界 & 原子性
    # ============================================================
    ca = ch.create_character("阿", description="一个字的短名", address_style="")
    aju = ch.create_character("阿橘", description="原描述K594", aliases=["小橘"],
                              personality={"extraversion": 0.5, "agreeableness": 0.5})
    tao = ch.create_character("阿桃", aliases=["桃子"])
    tom = ch.create_character("汤姆", aliases=["Tom", "tom", "小汤"])
    ca_id, aju_id, tao_id, tom_id = ca["id"], aju["id"], tao["id"], tom["id"]

    ck("A01_alias_casefold_dedupe",
       tom["aliases"] == ["Tom", "小汤"], {"aliases": tom["aliases"]})
    ck("A02_create_with_reserved_alias_rejected",
       all(expect_raises(lambda v=v: ch.create_character("保留测试", aliases=[v]), ch.CharacterError)[0]
           for v in ("全体", "ALL", "用户", "User", "@全体"))
       and all(x["name"] != "保留测试" for x in ch.list_items()), "")

    ok_dup_alias, msg_dup_alias = expect_raises(lambda: ch.create_character("别名撞车", aliases=["桃子"]), ch.CharacterError)
    ck("A03_create_alias_conflicts_with_other_alias", ok_dup_alias and "重名" in msg_dup_alias, msg_dup_alias)
    ok_dup_name, msg_dup_name = expect_raises(lambda: ch.create_character("阿橘"), ch.CharacterError)
    ck("A04_create_name_conflicts_with_other_name", ok_dup_name and "已经有一个叫" in msg_dup_name, msg_dup_name)
    ok_name_alias, msg_name_alias = expect_raises(lambda: ch.create_character("小橘"), ch.CharacterError)
    ck("A05_create_name_conflicts_with_other_alias", ok_name_alias and "别名" in msg_name_alias, msg_name_alias)

    root_dirs_before = sorted(p.name for p in ch._characters_root().iterdir()) if ch._characters_root().exists() else []
    ok_bad_pack, msg_bad_pack = expect_raises(
        lambda: ch.create_character("坏包测试", petpack_id="no_such_pack_k594"), ch.CharacterError)
    root_dirs_after = sorted(p.name for p in ch._characters_root().iterdir()) if ch._characters_root().exists() else []
    ck("A06_bad_petpack_create_leaves_no_orphan_dir",
       ok_bad_pack and "还没导入" in msg_bad_pack and root_dirs_before == root_dirs_after
       and all(x["name"] != "坏包测试" for x in ch.list_items()),
       {"msg": msg_bad_pack, "before": root_dirs_before, "after": root_dirs_after})

    # 原子更新：改名字/描述/昵称/别名，其中别名保留词非法 → 全部不落盘
    meta_path = ch._char_folder(aju_id) / "meta.json"
    meta_before = ch._read_json(meta_path)
    ok_atomic1, msg_atomic1 = expect_raises(
        lambda: ch.update_character(aju_id, name="坏名字", description="半截描述", nickname="半截昵称",
                                    aliases=["好别名", "全体"]), ch.CharacterError)
    aju_after1 = ch.get_item(aju_id)
    meta_after1 = ch._read_json(meta_path)
    ck("A07_update_atomic_on_alias_validation_failure",
       ok_atomic1 and "别名不能叫" in msg_atomic1
       and aju_after1["name"] == "阿橘" and aju_after1["description"] == "原描述K594"
       and aju_after1["nickname"] == "" and aju_after1["aliases"] == ["小橘"]
       and meta_after1.get("name") == "阿橘" and meta_after1.get("description") == "原描述K594",
       {"msg": msg_atomic1, "item": {k: aju_after1.get(k) for k in ("name", "description", "nickname", "aliases")}})

    # 原子更新：改名 + 合法字段都传了，但性格值非法 → 也全部不落盘（同名冲突和性格校验在落盘前）
    ok_atomic2, msg_atomic2 = expect_raises(
        lambda: ch.update_character(aju_id, name="另一个名字", description="又半截", personality={"extraversion": "abc"}),
        ch.CharacterError)
    aju_after2 = ch.get_item(aju_id)
    ck("A08_update_atomic_on_personality_validation_failure",
       ok_atomic2 and aju_after2["name"] == "阿橘" and aju_after2["description"] == "原描述K594",
       {"msg": msg_atomic2, "name": aju_after2["name"], "desc": aju_after2["description"]})

    # 改名撞别人别名 → 拒绝，且不修改描述
    ok_rename_alias, msg_rename_alias = expect_raises(
        lambda: ch.update_character(aju_id, name="桃子", description="不该写进去"), ch.CharacterError)
    aju_after3 = ch.get_item(aju_id)
    ck("A09_update_rename_to_other_alias_rejected",
       ok_rename_alias and "已经是别的角色的别名" in msg_rename_alias
       and aju_after3["name"] == "阿橘" and aju_after3["description"] == "原描述K594",
       {"msg": msg_rename_alias, "name": aju_after3["name"]})

    # 改名撞别人名字 → 拒绝
    ok_rename_name, msg_rename_name = expect_raises(
        lambda: ch.update_character(aju_id, name="阿"), ch.CharacterError)
    ck("A10_update_rename_to_other_name_rejected",
       ok_rename_name and "已经有一个叫" in msg_rename_name and ch.get_item(aju_id)["name"] == "阿橘",
       msg_rename_name)

    # API 层同样返回 400 且不落半截
    client = TestClient(fastapi_app)
    r_api = client.patch(f"/api/characters/{aju_id}", json={"name": "API坏名字", "description": "API半截", "aliases": ["全体"]})
    aju_after_api = ch.get_item(aju_id)
    detail = ""
    try:
        detail = str(r_api.json().get("detail") or "")
    except Exception:
        detail = r_api.text[:200]
    ck("A11_api_update_invalid_returns_400_atomic",
       r_api.status_code == 400 and "别名不能叫" in detail
       and aju_after_api["name"] == "阿橘" and aju_after_api["description"] == "原描述K594" and aju_after_api["aliases"] == ["小橘"],
       {"status": r_api.status_code, "detail": detail, "name": aju_after_api["name"]})

    # 更新别名大小写去重 + 合法整体更新成功
    upd = ch.update_character(aju_id, description="更新后的描述", address_style="auto",
                              aliases=["小橘", "橘座", "XIAOJU", "xiaoju"],
                              personality={"extraversion": 0.6, "agreeableness": 0.4})
    ck("A12_update_valid_success_and_alias_dedupe",
       upd["description"] == "更新后的描述" and upd["address_style"] == "auto"
       and upd["aliases"] == ["小橘", "橘座", "XIAOJU"] and upd["name"] == "阿橘"
       and upd["personality"]["extraversion"] == 0.6 and upd["personality"]["agreeableness"] == 0.4,
       {k: upd.get(k) for k in ("name", "description", "address_style", "aliases", "personality")})

    # 改成自己旧别名：自动把重名旧别名摘掉，避免自己 @ 自己出现两条
    renamed = ch.update_character(tom_id, name="Tom")
    tom_meta = ch._read_json(ch._char_folder(tom_id) / "meta.json")
    ck("A13_rename_to_own_alias_drops_duplicate_alias",
       renamed["name"] == "Tom" and renamed["aliases"] == ["小汤"] and tom_meta.get("name") == "Tom",
       {"name": renamed["name"], "aliases": renamed["aliases"], "db_name": tom_meta.get("name")})
    tom2 = ch.update_character(tom_id, aliases=["小汤", "TANG", "tang"])
    ck("A14_update_alias_casefold_dedupe", tom2["aliases"] == ["小汤", "TANG"], tom2["aliases"])

    # address_style 真正进提示词（按项切换 + 清空不输出）
    ib_name = ""
    ch.update_character(ca_id, address_style="name")
    ib_name = ch.identity_block(ca_id)
    ch.update_character(ca_id, address_style="nickname")
    ib_nick = ch.identity_block(ca_id)
    ch.update_character(ca_id, address_style="auto")
    ib_auto = ch.identity_block(ca_id)
    with ch.use_context(ca_id):
        sysp_ca = llm_prompt.build_system_prompt()
    ch.update_character(ca_id, address_style="")
    ib_empty = ch.identity_block(ca_id)
    ck("A15_address_style_enters_identity_block",
       "称呼别人：直接叫名字" in ib_name
       and "熟一点可以叫对方的小名/昵称" in ib_nick
       and "称呼别人：看关系亲疏来" in ib_auto
       and "称呼别人：" in sysp_ca and "称呼别人：" not in ib_empty,
       {"name": ib_name[-120:], "nick": ib_nick[-120:], "auto": ib_auto[-120:], "empty_off": "称呼别人：" not in ib_empty})
    ck("A16_context_restored_after_use", ch.context_id() == "default", ch.context_id())

    # ============================================================
    # B. 群聊 @ 提及解析边界
    # ============================================================
    grp = gc.create_group("K594边界群", [ca_id, aju_id, tom_id])
    mem_names = [m["name"] for m in grp["members"]]
    ck("B00_group_members_ready", set(mem_names) == {"阿", "阿橘", "Tom"} and tom2["name"] == "Tom",
       [{"name": m["name"], "aliases": m.get("aliases")} for m in grp["members"]])

    def mentions(txt: str):
        return gc._explicit_mentions(txt, grp)

    ids, names = mentions("@阿橘 你怎么看")
    ck("B01_longest_name_wins_over_prefix", ids == [aju_id] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("@阿橘你好")
    ck("B02_longest_name_without_space", ids == [aju_id] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("@阿 你好")
    ck("B03_short_name_still_works", ids == [ca_id] and names == ["阿"], {"ids": ids, "names": names})
    ids, names = mentions("@阿 和 @阿橘 都来")
    ck("B04_multiple_mentions_order", ids == [ca_id, aju_id] and names == ["阿", "阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("@小橘 来看看")
    ck("B05_alias_mention", ids == [aju_id] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("＠阿橘 全角at")
    ck("B06_fullwidth_at_supported", ids == [aju_id] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("@ 阿 橘 带空格")
    ck("B07_spaces_inside_mention", ids == [aju_id] and names == ["阿橘"], {"ids": ids, "names": names})
    ids, names = mentions("@Tommy 你好")
    ck("B08_ascii_name_does_not_match_longer_word", ids == [] and names == [], {"ids": ids, "names": names})
    ids, names = mentions("@tom 你好")
    ck("B09_ascii_name_case_insensitive", ids == [tom_id] and names == ["Tom"], {"ids": ids, "names": names})
    ids, names = mentions("@all 开会")
    ck("B10_at_all", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})
    ids, names = mentions("@ALL 开会")
    ck("B11_at_all_uppercase", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})
    ids, names = mentions("@allison 你好")
    ck("B12_at_allison_not_all", ids == [] and names == [], {"ids": ids, "names": names})
    ids, names = mentions("@全体成员 开会")
    ck("B13_at_all_members", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})
    ids, names = mentions("@全体")
    ck("B14_at_all_exact", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})
    ids, names = mentions("@阿橘 和 @全体 都来")
    ck("B15_member_plus_all_short_circuits", ids == ["all"] and names == ["全体"], {"ids": ids, "names": names})
    ids, names = mentions("邮箱 a@b.com 不是 @")
    ck("B16_lone_at_or_email_no_mention", ids == [] and names == [], {"ids": ids, "names": names})

    # ============================================================
    # C. 社交：重置保留自动开关 / active_trip 排序 / 删除清 declined / 并发旅行 / 偶发低落保护
    # ============================================================
    so.reset_social()
    so.set_auto_enabled(False)
    so.set_relation(ca_id, aju_id, familiarity=0.5, affection=0.5, trust=0.5, rapport=0.4)
    so.apply_mood(ca_id, "happy", 0.5, "测试用", now=NOW)
    so.reset_social()
    keep_false = so.is_auto_enabled() is False
    rel_after_reset = so.get_relation(ca_id, aju_id)
    mood_after_reset = so.get_mood(ca_id, now=NOW)
    so.set_auto_enabled(True)
    so.set_auto_enabled(False)
    so.set_auto_enabled(True)
    so.reset_social()
    keep_true = so.is_auto_enabled() is True
    ck("C01_reset_preserves_auto_switch",
       keep_false and keep_true and rel_after_reset["familiarity"] == 0.18
       and not mood_after_reset.get("active") and so.list_events(limit=20) == [],
       {"keep_false": keep_false, "keep_true": keep_true, "fam": rel_after_reset["familiarity"],
        "mood": mood_after_reset.get("mood"), "events": len(so.list_events(limit=20))})

    # active_trip 按 created_at 取最新，不按 id 字典序
    _insert_trip(so, "trip_zzzz", NOW - 5000, [ca_id, aju_id], [], NOW)
    _insert_trip(so, "trip_aaaa", NOW, [aju_id, tao_id], [], NOW)
    act = so.active_trip(NOW + 10)
    ck("C02_active_trip_ordered_by_created_at",
       act is not None and act["id"] == "trip_aaaa" and set(act["member_ids"]) == {aju_id, tao_id},
       {"active_id": act.get("id") if act else None, "created_at": act.get("created_at") if act else None})

    # remove_member_globally 同时从 declined_ids 清掉
    so.reset_social()
    _insert_trip(so, "trip_rm", NOW, [ca_id, aju_id], [tom_id], NOW)
    so.remove_member_globally(tom_id)
    row1 = so._conn().execute("SELECT * FROM social_trips WHERE id='trip_rm'").fetchone()
    dec1 = json.loads(row1["declined_ids"] or "[]")
    mem1 = json.loads(row1["member_ids"] or "[]")
    so.remove_member_globally(ca_id)
    row2 = so._conn().execute("SELECT * FROM social_trips WHERE id='trip_rm'").fetchone()
    mem2 = json.loads(row2["member_ids"] or "[]")
    ck("C03_remove_member_cleans_declined_ids_and_ends_short_trip",
       dec1 == [] and mem1 == [ca_id, aju_id] and row1["status"] == "ongoing"
       and mem2 == [aju_id] and row2["status"] == "ended",
       {"dec1": dec1, "mem1": mem1, "status1": row1["status"], "mem2": mem2, "status2": row2["status"]})

    # plan_trip 并发：两个线程同时通过开头检查并卡在写故事，落库前复查保证只成一条旅行
    so.reset_social()
    all_ids = [it["id"] for it in ch.list_items()]
    for cid_ in all_ids:
        ch.update_character(cid_, personality={"extraversion": 0.8, "agreeableness": 0.75, "sensitivity": 0.4,
                                               "curiosity": 0.7, "orderliness": 0.5})
    for a_ in all_ids:
        for b_ in all_ids:
            if a_ != b_:
                so.set_relation(a_, b_, familiarity=0.85, affection=0.95, trust=0.85, rapport=0.8)

    barrier = threading.Barrier(2, timeout=15)

    def slow_story(*args, **kwargs):
        barrier.wait()
        return "一起去了趟公园，走了不少路，回来挺高兴。", False

    out: list[tuple[str, dict]] = []
    errs: list[str] = []

    def worker():
        try:
            res = so.plan_trip(now=NOW, rng=random.Random(5))
            out.append(("res", res))
        except Exception as e:  # noqa: BLE001
            errs.append(f"{type(e).__name__}: {e}")

    with mock.patch.object(so, "_trip_story", side_effect=slow_story), \
            mock.patch.object(llm_client, "chat", side_effect=AssertionError("不应调用模型")):
        th_a = threading.Thread(target=worker)
        th_b = threading.Thread(target=worker)
        th_a.start()
        th_b.start()
        th_a.join(30)
        th_b.join(30)
    results = [r for kind, r in out if kind == "res"]
    done_list = [r for r in results if r.get("done") is True]
    skipped_list = [r for r in results if r.get("done") is False]
    conn = so._conn()
    n_trips = conn.execute("SELECT COUNT(*) AS n FROM social_trips WHERE status='ongoing' AND ends_at>?", (NOW,)).fetchone()["n"]
    n_events = conn.execute("SELECT COUNT(*) AS n FROM social_events WHERE kind='travel_together'").fetchone()["n"]
    ck("C04_plan_trip_concurrent_only_one_trip",
       not errs and len(results) == 2 and len(done_list) == 1 and len(skipped_list) == 1
       and "旅行中" in str(skipped_list[0].get("skipped") or "")
       and done_list[0].get("accepted") is True and n_trips == 1 and n_events == 1,
       {"errs": errs, "results": [{"done": r.get("done"), "skipped": r.get("skipped"), "accepted": r.get("accepted")} for r in results],
        "n_trips": n_trips, "n_events": n_events})

    # _maybe_ambient_mood：已有情绪不覆盖；旅途中成员不被抽中也不覆盖
    so.reset_social()
    so.set_setting("ambient_low_prob", 1.0)
    so.apply_mood(ca_id, "happy", 0.5, "刚中了小奖", now=NOW)
    so._state_set("last_ambient_mood_at", "0")
    so._maybe_ambient_mood([ch.get_item(ca_id)], NOW, FixedRng(0.0))
    m_ca = so.get_mood(ca_id, now=NOW)
    ck("C05_ambient_mood_does_not_overwrite_active_mood",
       m_ca.get("active") and m_ca.get("mood") == "happy" and "刚中了小奖" in (m_ca.get("cause") or ""),
       m_ca)

    so.reset_social()
    so.set_setting("ambient_low_prob", 1.0)
    _insert_trip(so, "trip_amb", NOW, [aju_id, tao_id], [], NOW)
    so._state_set("last_ambient_mood_at", "0")
    so._maybe_ambient_mood([ch.get_item(x) for x in (aju_id, tao_id, tom_id)], NOW + 10, FixedRng(0.0))
    m_aju = so.get_mood(aju_id, now=NOW + 10)
    m_tao = so.get_mood(tao_id, now=NOW + 10)
    m_tom = so.get_mood(tom_id, now=NOW + 10)
    mood_events = so.list_events(limit=50, kind="mood")
    ck("C06_ambient_mood_skips_ongoing_trip_members",
       not m_aju.get("active") and not m_tao.get("active")
       and m_tom.get("active") and m_tom.get("mood") == "low" and "没劲" in (m_tom.get("cause") or "")
       and len(mood_events) == 1 and mood_events[0].get("actor_id") == tom_id,
       {"aju": m_aju.get("mood"), "tao": m_tao.get("mood"), "tom": m_tom,
        "events": [(e.get("actor_id"), e.get("title")) for e in mood_events]})

    # 被硬塞进 _maybe_ambient_mood 的列表只有旅途中成员时，不写事件、不碰情绪
    so._state_set("last_ambient_mood_at", "0")
    before_events = len(so.list_events(limit=50, kind="mood"))
    so._maybe_ambient_mood([ch.get_item(x) for x in (aju_id, tao_id)], NOW + 20, FixedRng(0.0))
    after_events = len(so.list_events(limit=50, kind="mood"))
    ck("C07_ambient_mood_none_eligible_no_event",
       before_events == after_events and not so.get_mood(aju_id, now=NOW + 20).get("active")
       and not so.get_mood(tao_id, now=NOW + 20).get("active"),
       {"before": before_events, "after": after_events})

    # 输出
    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_obj = {
        "suite": "k594_social_hardening",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": passed, "total": total, "all_ok": passed == total,
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k594_social_hardening.json"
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