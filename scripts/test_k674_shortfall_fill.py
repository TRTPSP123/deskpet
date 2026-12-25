# -*- coding: utf-8 -*-
"""K674 补短板 + 抄作业验收：7 项明显短板 / 3 条最值得抄对应的落地单测（离线、确定性）。

跑法：项目 venv python scripts/test_k674_shortfall_fill.py
不碰真实 %APPDATA%\\DeskPet：启动时把 APPDATA 指到临时目录。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="k674_test_")
os.environ["DESKPET_DEV"] = "1"

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    from app import db, settings_store
    from app.persona import dialogue_craft as dc
    from app.persona import voice_fingerprint as vf
    from app.persona import anti_repeat as ar
    from app.llm import prompt as prompt_mod
    from app.core import delivery as dv
    from app.core import life_events as le
    from app.core import milestones as ms
    from app.memory import store, provenance as prov, m1_claims
    from app.tasks import proactive_guard as pg
    from app.api import growth as growth_api
    from app.api import memory as memory_api

    # K683 补测隔离：开发态 config.DATA_HOME=项目根目录（不看 APPDATA），
    # 旧脚本只改 APPDATA 实际仍读写 data/deskpet.db，重复运行会累积旧会话使 M5 回填不幂等。
    from app import config as app_cfg
    _tmp_data = Path(tempfile.mkdtemp(prefix="k674_data_"))
    app_cfg.config.data_dir = _tmp_data / "data"
    app_cfg.config.db_path = _tmp_data / "data" / "deskpet.db"
    app_cfg.config.data_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 1) 交付层：1~3 条气泡 + 停顿/动作归属 ----------
    short = "行，我知道了。"
    check("D1 短回复不拆碎（1 条气泡）", dv.split_bubbles(short) == [short])
    long_txt = (
        "你刚才说没事的时候把手机扣桌上了。行，我不追问。"
        "但你要真想骂两句就骂，我听着，不急着给你出主意。"
        "今天到底哪件事最让你窝火？"
    )
    parts = dv.split_bubbles(long_txt)
    check("D2 长回复按句拆 2~3 条且内容不丢",
          2 <= len(parts) <= 3 and "".join(parts) == long_txt and all(len(x) >= 4 for x in parts),
          str(parts))
    check("D3 多段文本按空行拆，超过 3 段并入最后一条不丢内容",
          len(dv.split_bubbles("第一段内容。\n\n第二段内容。\n\n第三段内容。\n\n第四段内容。")) == 3)
    check("D4 语音消息不拆", dv.split_bubbles(long_txt, is_voice=True) == [long_txt])
    plan = dv.plan(long_txt, bracket="托着腮", emotion="sad", audio="a.mp3", is_voice=False)
    bs = plan["bubbles"]
    check("D5 计划含 1~3 气泡、首条延迟 0、后续有停顿",
          plan["count"] == len(bs) and 1 <= plan["count"] <= 3 and bs[0]["delay_ms"] == 0
          and (len(bs) == 1 or bs[1]["delay_ms"] > 0), json.dumps(plan, ensure_ascii=False))
    check("D6 动作/表情只跟第一口气泡，后续不重复",
          bs[0]["action"] == "托着腮" and bs[0]["emotion"] == "sad"
          and all(x["action"] == "" and x["emotion"] == "" for x in bs[1:]))
    vplan = dv.plan("语音内容", bracket="", emotion="calm", audio="a.mp3", is_voice=True)
    check("D7 语音计划只有 1 条且带 voice 标记",
          vplan["count"] == 1 and vplan["bubbles"][0]["voice"] is True)

    # ---------- 2) 说话指纹：多角色声音不同 ----------
    item_a = {"id": "a", "name": "阿冷", "self_call": "我", "call_user": "你",
              "personality": {"extraversion": 0.15, "agreeableness": 0.3, "sensitivity": 0.3,
                              "curiosity": 0.2, "orderliness": 0.8, "expression": {"directness": 0.9},
                              "likes": ["安静", "下雨天"], "dislikes": ["被催"]}}
    item_b = {"id": "b", "name": "小暖", "self_call": "我", "call_user": "宝",
              "personality": {"extraversion": 0.9, "agreeableness": 0.9, "sensitivity": 0.6,
                              "curiosity": 0.9, "orderliness": 0.2, "expression": {"humor": 0.9},
                              "likes": ["草莓蛋糕"], "dislikes": []}}
    fa, fb = vf.fingerprint(item_a), vf.fingerprint(item_b)
    check("V1 两个角色指纹不同（长度/幽默/称呼/喜恶）",
          fa["name"] != fb["name"] and fa["length"] != fb["length"] and fa["humor"] != fb["humor"]
          and fa["likes"] != fb["likes"], f"{fa} / {fb}")
    # 默认角色块（真实角色库，临时 APPDATA）
    vblk = vf.block()
    check("V2 声音指纹块存在、≤200 字、不报数值",
          vblk.startswith("【说话指纹") and len(vblk) <= 200 and "0." not in vblk, vblk)
    p = prompt_mod.build_system_prompt()
    check("V3 系统提示词含指纹一次（总长在 P6 四模式里统一验）", p.count("【说话指纹") == 1, str(len(p)))
    blk = dc.block()
    check("H1 台词工法块长 1200~1300（兼容 K671/K673 两头断言）", 1200 <= len(blk) <= 1300, str(len(blk)))
    check("H2 工法块加入小钩子且保留核心句",
          "偶尔给小钩子" in blk and "不按字数打分" in blk and "每句先有动作" in blk)

    # ---------- 3) 反重复（落库版） ----------
    sid = "k674_s1_" + __import__("uuid").uuid4().hex[:8]
    store.create_session(sid)
    check("R0 空会话反重复块为空（不占提示词）", ar.block(sid, 5) == "")
    m1 = store.save_message(sid, "assistant", "哎，今天这破天气真是够了。")
    block_r = ar.block(sid, 5)
    check("R1 最近回复进反重复块且带别复读提示",
          "别复读" in block_r and "今天这破天气" in block_r, block_r)

    # ---------- 4) 生活事件供给 ----------
    sup = le.supply(session_id=sid)
    items = sup.get("items") or []
    check("L1 每天给 1~2 条候选，每条有来源/证据/可验证",
          1 <= len(items) <= 2 and all(
              x.get("source") and isinstance(x.get("evidence"), dict) and x.get("verifiable") is True
              for x in items), json.dumps(sup, ensure_ascii=False)[:500])
    sup2 = le.supply(session_id=sid)
    check("L2 同一天重复取稳定（不随机编）",
          [x["text"] for x in items] == [x["text"] for x in (sup2.get("items") or [])])
    pb = le.prompt_block(session_id=sid)
    check("L3 生活事件提示块含来源说明和候选",
          "今天你自己的事" in pb and items[0]["text"] in pb, pb[:200])

    # ---------- 5) 关系里程碑 ----------
    ms.observe_round(sid, "晚安", "晚安，早点睡。", now_ms=1000)
    mlist = ms.list_milestones()
    ids = {x["id"] for x in mlist}
    check("M1 首聊+第一次晚安记入时间线", "first_chat" in ids and "first_goodnight" in ids, str(ids))
    ms.observe_round(sid, "谢谢", "不客气，小事。", now_ms=2000)
    ms.observe_round(sid, "对不起", "没事，不怪你。", now_ms=3000)
    ms.observe_round(sid, "喜欢你", "嗯，记着了。", now_ms=4000)
    ids = {x["id"] for x in ms.list_milestones()}
    check("M2 道谢/道歉/喜欢各记一次",
          {"first_thanks", "first_apology", "first_like"} <= ids, str(ids))
    before_n = len(ms.list_milestones())
    ms.observe_round(sid, "谢谢", "不客气。", now_ms=5000)
    check("M3 里程碑幂等（重复调用不重复记）", len(ms.list_milestones()) == before_n)
    for k in range(10):
        t = "普通一句" + str(k)
        store.save_message(sid, "user", t)
        store.save_message(sid, "assistant", "嗯。")
        ms.observe_round(sid, t, "嗯。", now_ms=6000 + k)
    ids = {x["id"] for x in ms.list_milestones()}
    check("M4 用户消息到 10 条记 turns_10", "turns_10" in ids, str(ids))
    n_before_bf = len(ms.list_milestones())
    bf = ms.backfill()
    bf2 = ms.backfill()
    check("M5 回填幂等且不重复",
          bf.get("ok") is True and bf2.get("added") == 0 and len(ms.list_milestones()) == n_before_bf)

    # ---------- 6) 记忆出处 ----------
    conn = db.get_conn()
    cid = m1_claims.add_claim(conn, content="我喜欢喝冰美式", source_type="user_stated",
                              permission="use_explicit", confidence=0.9)
    cid2 = m1_claims.add_claim(conn, content="他可能最近压力挺大", source_type="model_inferred",
                               confidence=0.5)
    enriched = prov.enrich(conn, sid, [
        {"id": cid, "type": "claim", "text": "我喜欢喝冰美式"},
        {"id": cid2, "type": "claim", "text": "他可能最近压力挺大"},
    ], audit_id="aud_1", default_ts=1700000000000)
    labels = {x["text"]: x["source_label"] for x in enriched}
    check("P1 记忆出处区分“你告诉我的”和“我猜的”",
          labels.get("我喜欢喝冰美式") == "你告诉我的" and labels.get("他可能最近压力挺大") == "我猜的",
          str(labels))
    check("P2 出处带时间/许可/可编辑提示",
          all(x.get("time_text") and x.get("permission") and x.get("editable_hint") for x in enriched))
    amid = store.save_message(sid, "assistant", "你昨天还说冰美式续命。")["message_id"]
    ok_save = prov.save(conn, amid, sid, enriched, audit_id="aud_1")
    got = prov.get(conn, amid)
    check("P3 按助手消息 ID 保存并读回", ok_save and got and got["count"] == 2 and got["audit_id"] == "aud_1")
    check("P4 查不到返回 None（不糊弄）", prov.get(conn, "no_such_msg") is None)
    rec = prov.recent(conn, sid, 5)
    check("P5 最近记忆出处列表包含刚保存的一条", any(x["message_id"] == amid for x in rec))

    # ---------- 7) 主动消息伦理（抄 DECO：不监视/不索求/不内疚） ----------
    bads = {
        "你怎么还不回我，在忙什么？": "催回复/查岗",
        "我看到你在线，怎么不理我": "监视在线",
        "你得陪我聊会儿": "索求回报",
        "我等了你好久，你倒是说句话": "索求回报/回应",
        "没有你我怎么办": "愧疚依赖",
    }
    all_blocked = all(pg.validate_text(t) for t in bads)
    check("G1 查岗/监视/索求/愧疚话术全部拦住", all_blocked,
          json.dumps({t: pg.validate_text(t) for t in bads}, ensure_ascii=False))
    goods = [
        "我今天那件整理书架做完了，累得不想动。",
        "桌上还放着上次从苏州带回来的小糖，没舍得吃。",
        "这会儿正好是我泡茶的点，水刚开。",
    ]
    check("G2 说自己这边的事/具体生活细节正常放行",
          all(pg.validate_text(t) == [] for t in goods),
          json.dumps({t: pg.validate_text(t) for t in goods}, ensure_ascii=False))
    # 主动提示词里两处注入
    from app.tasks import proactive
    src = Path(proactive.__file__).read_text(encoding="utf-8")
    check("G3 主动开话题/早晚问候提示词都含不查岗规则与生活事件供给",
          src.count("不监视、不查岗、不索求") >= 1 and "life_events" in src
          and src.count("prompt_block(session_id=session_id)") >= 2)

    # ---------- 8) 前端与路由静态接线 ----------
    web = ROOT / "web"
    appjs = (web / "app.js").read_text(encoding="utf-8")
    memhtml = (web / "memory.html").read_text(encoding="utf-8")
    appcss = (web / "app.css").read_text(encoding="utf-8")
    check("U1 app.js 优先用后端 bubbles，且有“为什么提这个”面板",
          "m.bubbles" in appjs and "为什么提这个" in appjs and "memory_why" in appjs)
    check("U2 历史消息接口补 bubbles/has_memory_why", "has_memory_why" in appjs and "_attach_bubbles" in Path(
        ROOT / "app" / "api" / "message.py").read_text(encoding="utf-8"))
    check("U3 memory.html 含里程碑时间线和记忆出处区",
          "我们一起经过的" in memhtml and "为什么想起这个" in memhtml
          and "/api/growth/milestones" in memhtml and "/api/memory/provenance/recent" in memhtml)
    check("U4 样式含 why 按钮/面板与里程碑行", ".why-btn" in appcss and ".why-panel" in appcss and ".ms-item" in memhtml)
    gpaths = {getattr(r, "path", "") for r in growth_api.router.routes}
    mpaths = {getattr(r, "path", "") for r in memory_api.router.routes}
    check("U5 路由已注册（growth 里程碑/生活事件 + provenance）",
          {"/api/growth/milestones", "/api/growth/life-events"} <= gpaths
          and {"/api/memory/provenance", "/api/memory/provenance/recent"} <= mpaths, str(gpaths))

    # ---------- 9) 四模式提示词仍不超 10000 ----------
    orig_get = settings_store.get
    lens = {}
    try:
        for mode in ("balanced", "witty", "silly", "spicy"):
            def fake_get(key, default=None, _m=mode):
                if key == "persona.style_mode":
                    return _m
                if key == "persona.speaking_rules":
                    return ""
                if key == "bot_nickname":
                    return "小桌"
                return orig_get(key, default)
            settings_store.get = fake_get
            lens[mode] = len(prompt_mod.build_system_prompt())
    finally:
        settings_store.get = orig_get
    check("P6 四种风格提示词总长均 ≤10000（含指纹/小钩子后）",
          all(v <= 10000 for v in lens.values()), str(lens))

    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    out = {"passed": passed, "total": total, "items": RESULTS,
           "prompt_lens": lens, "delivery": plan, "life_events": sup}
    out_path = ROOT / "eval" / "autonomy" / "k674_shortfall_fill.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK674 shortfall fill: {passed}/{total} PASS")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())