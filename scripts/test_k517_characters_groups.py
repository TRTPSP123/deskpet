# -*- coding: utf-8 -*-
"""K517–K536 多宠物角色与群聊验证（后端 + 轻 API）。

运行：python -X utf8 scripts/test_k517_characters_groups.py
输出：eval/autonomy/k517_characters_groups_backend.json

覆盖：
- 角色注册表 / 创建 / 独立目录与独立库 / 人格内核 / 形象包独立
- 切换角色热切数据目录；会话/消息/说话规矩/persona 完全隔离
- 模型方案：全局连接（Key/base_url）共享 + 角色级模型覆盖（继承/覆盖/清空/非法值）
- 群聊：建群校验、用户发言、@指定、角色互聊、群记录不污染个人库、删角色摘群、默认角色不可删
- 重启恢复 active、API 路由与静态群聊页、旧全局设置仍在根库
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k517-"))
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

# 测试时让 main.py 的外部 web 目录指向临时副本（含本轮新增的 group.html / shell.html），
# 避免走仓库里旧的 web.pak 还原目录导致新页面 404。
_EXT_WEB = TMP / "appdata" / "web"
_EXT_WEB.mkdir(parents=True, exist_ok=True)
(_EXT_WEB / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")
(_EXT_WEB / "app.js").write_text("", encoding="utf-8")
for _f in ("group.html", "shell.html"):
    shutil.copy2(ROOT / "web" / _f, _EXT_WEB / _f)

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def main() -> int:
    from app import db
    from app import settings_store as s
    from app.core import characters as ch
    from app.core import group_chat as gc
    from app.core import persona_core
    from app.llm import client as llm_client
    from app.llm import prompt as llm_prompt

    # ---------- 0. 全局根库设置 ----------
    ark_key = "ark:doubao-seed-2-1-lite-260915"
    s.set("llm.active", ark_key)
    s.set("llm.api_key.ark", "sk-ark-test")
    s.set("llm.api_key.qwen", "sk-qwen-test")
    s.set("search.enabled", "1")

    reg0 = ch.ensure()
    items0 = ch.list_items()
    ck("B01_initial_default_only",
       len(items0) == 1 and items0[0]["id"] == "default" and items0[0]["active"] is True
       and items0[0]["is_default"] is True and items0[0]["folder_label"] == "data（默认目录）"
       and reg0["active"] == "default",
       items0)

    root_conn = db.get_root_conn()
    root_keys = {r["key"] for r in root_conn.execute("SELECT key FROM settings").fetchall()}
    ck("B02_global_keys_in_root_db",
       {"llm.active", "llm.api_key.ark", "llm.api_key.qwen", "search.enabled"}.issubset(root_keys),
       sorted(root_keys))
    cur_conn_keys = {r["key"] for r in db.get_conn().execute("SELECT key FROM settings").fetchall()}
    # 默认角色沿用原来的 data/deskpet.db，所以它和根库是同一个文件（历史兼容，不是隔离漏洞）；
    # 新建角色的独立库不能带任何全局键（见 B20）。
    ck("B03_default_role_uses_legacy_root_db_file",
       Path(app_cfg.db_path).resolve() == db.root_db_path().resolve()
       and {"llm.active", "llm.api_key.ark"}.issubset(cur_conn_keys),
       {"db": str(Path(app_cfg.db_path).resolve())})

    # ---------- 1. 默认角色的记忆/规矩 ----------
    s.set("persona.speaking_rules", "默认角色规矩：少用感叹号")
    s.set("chat.main_session", "sess_default")

    def add_msg(session_id: str, seq: int, role: str, content: str) -> None:
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO sessions(id, created_at, last_active_at) VALUES(?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (session_id, 1700000000000 + seq, 1700000000000 + seq),
        )
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time) VALUES(?,?,?,?,?,?)",
            (f"m_{session_id}_{seq}", session_id, seq, role, content, 1700000000000 + seq),
        )
        conn.commit()

    def count_msgs(session_id: str | None = None) -> int:
        conn = db.get_conn()
        if session_id is None:
            return int(conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"])
        return int(conn.execute("SELECT COUNT(*) AS c FROM messages WHERE session_id=?",
                                (session_id,)).fetchone()["c"])

    add_msg("sess_default", 1, "user", "默认角色的私房话")
    ck("B04_default_has_own_memory", count_msgs("sess_default") == 1, count_msgs("sess_default"))
    # 默认角色的 persona 内核可能尚未生成，先确保（旧版行为：首次用到时抽取）
    persona_core.ensure()
    ck("B05_default_persona_rule_readable_and_core_created",
       s.get("persona.speaking_rules", "") == "默认角色规矩：少用感叹号"
       and (ch.base_dir() / "persona" / "core.json").is_file(),
       {"val": s.get("persona.speaking_rules", "")})

    # ---------- 2. 创建第二个角色（激活） ----------
    a = ch.create_character("阿橘", description="一只话少的橘猫", petpack_id="system", activate=True)
    a_id = a["id"]
    a_dir = ch.base_dir() / "characters" / a_id
    ck("B06_create_character_shape",
       a["name"] == "阿橘" and a["is_default"] is False and a["active"] is True
       and a["description"] == "一只话少的橘猫" and a_id.startswith("c_") and len(a_id) == 10
       and a["folder"] == str(a_dir),
       a)
    ck("B07_new_role_has_own_folder_files",
       (a_dir / "deskpet.db").is_file() and (a_dir / "persona" / "core.json").is_file()
       and (a_dir / "meta.json").is_file() and (a_dir / "petpack_active.json").is_file(),
       sorted(str(p.relative_to(a_dir)) for p in a_dir.rglob("*") if p.is_file()))
    ck("B08_hot_switched_to_new_role",
       Path(app_cfg.data_dir).resolve() == a_dir.resolve()
       and Path(app_cfg.db_path).resolve() == (a_dir / "deskpet.db").resolve(),
       {"data_dir": str(app_cfg.data_dir), "db_path": str(app_cfg.db_path)})
    ck("B09_new_role_memory_starts_empty",
       count_msgs() == 0 and s.get("bot_nickname", "") == "阿橘",
       {"msgs": count_msgs(), "nick": s.get("bot_nickname", "")})
    ck("B10_speaking_rules_isolated",
       s.get("persona.speaking_rules", "") == ""
       and db.get_conn().execute(
           "SELECT COUNT(*) AS c FROM settings WHERE key='persona.speaking_rules'").fetchone()["c"] == 0,
       {"a_val": s.get("persona.speaking_rules", "")})

    a_core_path = a_dir / "persona" / "core.json"
    d_core_path = ch.base_dir() / "persona" / "core.json"
    a_core = json.loads(a_core_path.read_text(encoding="utf-8"))
    d_core = json.loads(d_core_path.read_text(encoding="utf-8"))
    ck("B11_persona_core_independent",
       a_core_path.resolve() != d_core_path.resolve()
       and a_core_path.is_file() and d_core_path.is_file()
       and a_core.get("version") == d_core.get("version") and a_core.get("base"),
       {"a_path": str(a_core_path), "d_path": str(d_core_path),
        "a_base": a_core.get("base"), "d_base": d_core.get("base")})

    # 阿橘自己的规矩 + 自己的消息
    s.set("persona.speaking_rules", "阿橘规矩：每次只说一句")
    add_msg("sess_aju", 1, "user", "阿橘的私房话")
    ck("B12_a_has_own_memory_and_rules",
       count_msgs("sess_aju") == 1 and s.get("persona.speaking_rules", "").startswith("阿橘规矩"),
       {"msgs": count_msgs("sess_aju"), "rule": s.get("persona.speaking_rules", "")})

    # 阿橘的 system prompt 应自称阿橘，不冒充小桌
    a_prompt = llm_prompt.build_system_prompt()
    ck("B13_prompt_identity_new_role",
       "你的名字是「阿橘」" in a_prompt and "你是桌面陪伴桌宠「小桌」" not in a_prompt
       and "不要自称「小桌」" in a_prompt,
       {"len": len(a_prompt), "head": a_prompt[:90]})

    # ---------- 3. 切回默认角色，隔离仍成立 ----------
    d = ch.switch_to("default")
    ck("B14_switch_back_default_paths",
       d["active"] is True and Path(app_cfg.data_dir).resolve() == ch.base_dir().resolve()
       and Path(app_cfg.db_path).resolve() == (ch.base_dir() / "deskpet.db").resolve(),
       {"data_dir": str(app_cfg.data_dir)})
    ck("B15_default_memory_untouched",
       count_msgs("sess_default") == 1 and count_msgs("sess_aju") == 0
       and s.get("persona.speaking_rules", "") == "默认角色规矩：少用感叹号"
       and s.get("chat.main_session", "") == "sess_default",
       {"sess_default": count_msgs("sess_default"), "sess_aju": count_msgs("sess_aju"),
        "rule": s.get("persona.speaking_rules", "")})
    # 默认库中不应出现阿橘的会话/消息表记录
    ck("B16_no_cross_role_memory_leak",
       db.get_conn().execute("SELECT COUNT(*) AS c FROM sessions WHERE id='sess_aju'").fetchone()["c"] == 0
       and db.get_conn().execute("SELECT COUNT(*) AS c FROM messages WHERE content LIKE '%阿橘%'").fetchone()["c"] == 0,
       "default db clean")

    # ---------- 4. 模型：全局共享 + 角色覆盖 ----------
    cm_d = llm_client.current_model()
    ck("B17_default_model_follows_global",
       cm_d["key"] == ark_key and cm_d["api_key"] == "sk-ark-test" and cm_d["base_url"],
       {k: cm_d.get(k) for k in ("key", "api_key", "base_url", "model")})

    ch.switch_to(a_id)
    cm_a_inherit = llm_client.current_model()
    ck("B18_new_role_inherits_global_model_same_key",
       cm_a_inherit["key"] == ark_key and cm_a_inherit["api_key"] == "sk-ark-test",
       {k: cm_a_inherit.get(k) for k in ("key", "api_key", "base_url", "model")})

    a_up = ch.update_character(a_id, llm_active="qwen:qwen-plus")
    cm_a_override = llm_client.current_model()
    ck("B19_role_model_override_uses_global_qwen_key",
       a_up["llm_active"] == "qwen:qwen-plus" and cm_a_override["key"] == "qwen:qwen-plus"
       and "dashscope" in cm_a_override["base_url"] and cm_a_override["api_key"] == "sk-qwen-test"
       and cm_a_override["model"] == "qwen-plus",
       {k: cm_a_override.get(k) for k in ("key", "api_key", "base_url", "model")})

    a_llm_keys = db.get_conn().execute(
        "SELECT COUNT(*) AS c FROM settings WHERE key LIKE 'llm.%'").fetchone()["c"]
    root_conn = db.get_root_conn()
    root_qwen = root_conn.execute(
        "SELECT value FROM settings WHERE key='llm.api_key.qwen'").fetchone()
    ck("B20_override_only_in_registry_not_in_role_db",
       a_llm_keys == 0 and root_qwen is not None and root_qwen["value"] == "sk-qwen-test",
       {"a_llm_keys": a_llm_keys, "root_qwen": root_qwen["value"] if root_qwen else ""})

    ch.switch_to("default")
    cm_d2 = llm_client.current_model()
    ck("B21_default_keeps_global_model_after_override_elsewhere",
       cm_d2["key"] == ark_key and cm_d2["api_key"] == "sk-ark-test",
       {"key": cm_d2["key"]})

    # 清空覆盖 -> 回到跟随主设置
    a_up2 = ch.update_character(a_id, llm_active="")
    ch.switch_to(a_id)
    ck("B22_clear_override_falls_back_to_global",
       a_up2["llm_active"] == "" and llm_client.current_model()["key"] == ark_key,
       {"llm_active": a_up2["llm_active"], "key": llm_client.current_model()["key"]})

    # 非法模型/重名
    bad = []
    try:
        ch.update_character(a_id, llm_active="not-a-model")
        bad.append("invalid_llm_accepted")
    except ch.CharacterError:
        pass
    try:
        ch.create_character("阿橘")
        bad.append("dup_name_accepted")
    except ch.CharacterError:
        pass
    try:
        ch.create_character("   ")
        bad.append("empty_name_accepted")
    except ch.CharacterError:
        pass
    ck("B23_invalid_inputs_rejected", not bad, bad)

    # ---------- 5. API（轻 TestClient，不跑 lifespan） ----------
    try:
        # main.py 在 import 时按「当时 config.data_dir.parent/web」锁定静态目录（真实进程启动时是根目录），
        # 所以测试里先切回默认角色再 import，然后切回阿橘继续测 API。
        ch.switch_to("default")
        from fastapi.testclient import TestClient
        from app.main import app as fastapi_app
        ch.switch_to(a_id)

        tc = TestClient(fastapi_app)
        r1 = tc.get("/api/characters")
        j1 = r1.json() if r1.status_code == 200 else {}
        ck("B24_api_list_characters",
           r1.status_code == 200 and j1.get("ok") is True and len(j1.get("items", [])) == 2
           and j1.get("active", {}).get("id") == a_id,
           {"status": r1.status_code, "n": len(j1.get("items", []))})
        r2 = tc.patch(f"/api/characters/{a_id}", json={"llm_active": "qwen:qwen-plus"})
        j2 = r2.json() if r2.status_code == 200 else {}
        ck("B25_api_patch_model",
           r2.status_code == 200 and j2.get("ok") is True
           and j2.get("character", {}).get("llm_active") == "qwen:qwen-plus",
           {"status": r2.status_code, "j": j2.get("character", {}).get("llm_active")})
        r3 = tc.post(f"/api/characters/{a_id}/activate", json={})
        j3 = r3.json() if r3.status_code == 200 else {}
        ck("B26_api_activate", r3.status_code == 200 and j3.get("active", {}).get("id") == a_id,
           {"status": r3.status_code, "active": j3.get("active", {}).get("id")})
        r4 = tc.post("/api/characters", json={"name": "阿蓝", "activate": False, "petpack_id": "system"})
        j4 = r4.json() if r4.status_code == 200 else {}
        b_id_api = j4.get("character", {}).get("id", "")
        ck("B27_api_create", r4.status_code == 200 and j4.get("ok") is True and b_id_api.startswith("c_"),
           {"status": r4.status_code, "id": b_id_api, "err": j4.get("detail")})
        r5 = tc.post("/api/characters", json={"name": "阿蓝", "activate": False})
        ck("B28_api_duplicate_400", r5.status_code == 400 and "已经有一个" in r5.text, r5.text[:120])
        r6 = tc.delete(f"/api/characters/default")
        ck("B29_api_delete_default_400", r6.status_code == 400 and "默认角色不能删" in r6.text, r6.text[:120])
        if b_id_api:
            r7 = tc.delete(f"/api/characters/{b_id_api}")
            ck("B30_api_delete_custom_ok", r7.status_code == 200 and r7.json().get("ok") is True,
               r7.text[:160])
        r8 = tc.get("/group.html")
        ck("B31_group_page_served", r8.status_code == 200 and "新建群聊" in r8.text and "让它们聊两句" in r8.text,
           {"status": r8.status_code, "len": len(r8.text)})
        r8b = tc.get("/shell.html")
        ck("B31b_shell_has_char_entry_and_group_tab",
           r8b.status_code == 200 and 'id="charBtn"' in r8b.text
           and 'data-page="group"' in r8b.text and "charMask" in r8b.text
           and "/group.html?v=" in r8b.text,
           {"status": r8b.status_code, "len": len(r8b.text)})
        r9 = tc.get("/api/groups")
        ck("B32_api_groups_list", r9.status_code == 200 and r9.json().get("ok") is True, r9.text[:120])
        # 收尾：确保上下文回到 default，方便后续测试
        if ch.active_id() != "default":
            ch.switch_to("default")
    except Exception as e:  # noqa: BLE001
        ck("B24-B32_api_exceptions", False, f"{type(e).__name__}: {e}")

    # 目前有 default + 阿橘 两个角色
    ch.switch_to("default")

    # ---------- 6. 群聊 ----------
    bad_group = []
    try:
        gc.create_group("", ["default"])
        bad_group.append("single_member_accepted")
    except ValueError:
        pass
    try:
        gc.create_group("", ["default", "c_nonexistent"])
        bad_group.append("ghost_member_accepted")
    except ValueError:
        pass
    ck("B33_group_create_validation", not bad_group, bad_group)

    g = gc.create_group("测试小群", ["default", a_id])
    gid = g["id"]
    ck("B34_group_created",
       g["name"] == "测试小群" and g["member_ids"] == ["default", a_id]
       and [m["name"] for m in g["members"]] == ["小桌", "阿橘"],
       {"id": gid, "members": g["members"]})

    g_auto = gc.create_group("", ["default", a_id])
    ck("B35_group_auto_name", "小桌" in g_auto["name"] and "阿橘" in g_auto["name"], g_auto["name"])
    gc.delete_group(g_auto["id"])

    # fake LLM：依据 group 提示里的「你是「X」」识别角色，同时记录当时的 data_dir
    calls: list[dict] = []

    def fake_chat(messages, **kw):
        sys_text = messages[0]["content"] if messages else ""
        m = re.search(r"你是「([^」]+)」", sys_text)
        name = m.group(1) if m else "?"
        calls.append({"name": name, "data_dir": str(Path(app_cfg.data_dir).resolve()),
                      "db_path": str(Path(app_cfg.db_path).resolve()),
                      "len": len(sys_text)})
        time.sleep(0.005)
        return f"【{name}】好呀，收到～"

    before_default_total = None
    ch.switch_to("default")
    before_default_total = count_msgs()

    with mock.patch("app.llm.client.chat", side_effect=fake_chat):
        res1 = gc.user_send(gid, "大家好，今天想聊点啥")
        msgs1 = res1["messages"]
        ch_names = [m["sender_name"] for m in msgs1 if m["sender_type"] == "character"]
        ck("B36_group_user_send_replies_from_both",
           len(msgs1) == 3 and msgs1[0]["sender_type"] == "user"
           and ch_names == ["小桌", "阿橘"]
           and all(m["content"] == "好呀，收到～" for m in msgs1[1:]),
           {"senders": [m["sender_name"] for m in msgs1],
            "contents": [m["content"] for m in msgs1]})
        ck("B37_each_speaker_used_own_data_dir",
           len(calls) == 2 and calls[0]["data_dir"] != calls[1]["data_dir"]
           and calls[0]["data_dir"] == str(ch.base_dir().resolve())
           and calls[1]["data_dir"] == str(a_dir.resolve()),
           [{"name": c["name"], "dir": Path(c["data_dir"]).name} for c in calls])

        # @指定：只让阿橘回
        calls.clear()
        res2 = gc.user_send(gid, "@阿橘 你觉得呢")
        msgs2 = res2["messages"]
        ck("B38_group_mention_targets_one",
           len(msgs2) == 2 and msgs2[1]["sender_id"] == a_id
           and msgs2[1]["sender_name"] == "阿橘" and len(calls) == 1 and calls[0]["name"] == "阿橘",
           {"senders": [m["sender_name"] for m in msgs2], "calls": [c["name"] for c in calls]})

        # @全体：两个都回
        calls.clear()
        res2b = gc.user_send(gid, "@全体 都说说")
        ck("B39_group_mention_all",
           len(res2b["messages"]) == 3 and len(calls) == 2,
           {"senders": [m["sender_name"] for m in res2b["messages"]]})

        # 角色互聊：接在最后发言角色后面，有界轮数
        calls.clear()
        res3 = gc.auto_chat(gid, turns=2)
        auto_msgs = res3["messages"]
        ck("B40_auto_chat_role_to_role",
           len(auto_msgs) == 2 and len(calls) == 2
           and {m["sender_id"] for m in auto_msgs} == {"default", a_id}
           and all(m["meta"].get("auto") is True for m in auto_msgs)
           and auto_msgs[0]["sender_id"] != auto_msgs[1]["sender_id"],
           {"senders": [m["sender_name"] for m in auto_msgs],
            "meta": [m["meta"] for m in auto_msgs]})
        calls.clear()
        res4 = gc.auto_chat(gid, turns=99)
        ck("B41_auto_chat_turns_clamped_to_6", len(res4["messages"]) == 6, len(res4["messages"]))

    # 群聊后上下文回到原角色（default），群记录不进个人库
    ck("B42_context_restored_after_group_chat",
       ch.active_id() == "default" and ch.context_id() == "default"
       and Path(app_cfg.db_path).resolve() == (ch.base_dir() / "deskpet.db").resolve()
       and Path(app_cfg.data_dir).resolve() == ch.base_dir().resolve(),
       {"active": ch.active_id(), "ctx": ch.context_id()})
    ck("B43_group_chat_does_not_touch_personal_memory",
       count_msgs() == before_default_total and count_msgs("sess_default") == 1,
       {"before": before_default_total, "after": count_msgs()})

    full_g = gc.get_group(gid)
    ck("B44_group_history_persisted",
       len(full_g["messages"]) == 3 + 2 + 3 + 2 + 6 and full_g["last_message"] == "好呀，收到～"
       and (ch.base_dir() / "characters" / "groups.db").is_file(),
       {"n": len(full_g["messages"]), "last": full_g["last_message"]})

    # ---------- 7. 删除角色：摘群、回收站、回默认、默认不可删 ----------
    ch.switch_to(a_id)
    del_res = ch.delete_character(a_id)
    trash = ch.base_dir() / "characters" / ".trash"
    ck("B45_delete_role_moves_trash_and_switches_default",
       ch.active_id() == "default" and not a_dir.exists()
       and Path(del_res["moved_to"]).is_file() is False
       and Path(del_res["moved_to"]).is_dir() and trash.exists()
       and Path(app_cfg.db_path).resolve() == (ch.base_dir() / "deskpet.db").resolve(),
       {"moved_to": del_res["moved_to"], "active": ch.active_id()})
    g_after = gc.get_group(gid)
    ck("B46_deleted_role_removed_from_groups",
       g_after["member_ids"] == ["default"]
       and all(m["id"] != a_id for m in g_after["members"]),
       g_after["member_ids"])
    bad_auto = ""
    try:
        gc.auto_chat(gid, turns=2)
    except ValueError as e:
        bad_auto = str(e)
    ck("B47_auto_chat_requires_two_members", "至少要有 2 个角色" in bad_auto, bad_auto)
    try:
        ch.delete_character("default")
        default_del = "accepted"
    except ch.CharacterError:
        default_del = "rejected"
    ck("B48_default_cannot_be_deleted", default_del == "rejected", default_del)
    v = gc.get_group(gid)
    ch.switch_to("default")
    ck("B49_viewing_group_still_works_after_member_deleted",
       v is not None and len(v["messages"]) == 16, len(v["messages"]) if v else -1)

    # ---------- 8. 重启恢复 active ----------
    b = ch.create_character("小蓝", activate=True, petpack_id="system")
    b_id = b["id"]
    b_dir = ch.base_dir() / "characters" / b_id
    ch.switch_to("default")
    # 模拟重启后注册表 active 仍是 小蓝，但运行时从根目录启动
    reg = json.loads((ch.base_dir() / "characters" / "registry.json").read_text(encoding="utf-8"))
    reg["active"] = b_id
    (ch.base_dir() / "characters" / "registry.json").write_text(
        json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    restored = ch.restore_active()
    ck("B50_restore_active_on_restart",
       restored["id"] == b_id and restored["active"] is True
       and Path(app_cfg.data_dir).resolve() == b_dir.resolve()
       and Path(app_cfg.db_path).resolve() == (b_dir / "deskpet.db").resolve(),
       {"restored": restored["name"], "data_dir": str(app_cfg.data_dir)})
    ck("B51_global_settings_survive_role_switch",
       s.get("llm.active", "") == ark_key and s.get("llm.api_key.ark", "") == "sk-ark-test"
       and s.get("search.enabled", "") == "1",
       {"llm.active": s.get("llm.active", ""), "search": s.get("search.enabled", "")})
    # 小蓝库中无全局键
    b_root_like = db.get_conn().execute(
        "SELECT COUNT(*) AS c FROM settings WHERE key IN ('llm.active','search.enabled','llm.api_key.ark')"
    ).fetchone()["c"]
    ck("B52_new_role_db_no_global_keys", b_root_like == 0, b_root_like)

    # 清理现场
    ch.switch_to("default")
    try:
        gc.delete_group(gid)
    except Exception:
        pass

    ok = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "k517_characters_groups_backend.json"
    out_path.write_text(json.dumps({
        "suite": "K517-K536_characters_groups",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": ok, "total": total, "all_ok": ok == total,
        "tmp_dir": str(TMP), "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {ok}/{total} -> {out_path}", flush=True)
    try:
        db.close_conn()
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())