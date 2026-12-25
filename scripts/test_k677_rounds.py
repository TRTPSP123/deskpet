# -*- coding: utf-8 -*-
"""K677 连续 100 项审计（delivery / milestones / life_events / provenance / voice+anti_repeat+dialogue_craft）。

5 组 × 20 项 = 100 项。运行：python -X utf8 scripts/test_k677_rounds.py
输出：eval/autonomy/k677_rounds.json（可用 K677_ROUNDS_OUT 指定）
说明：隔离临时数据目录，不碰真实 %APPDATA%\\DeskPet / 仓库 data。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k677-test-"))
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

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def check(name: str, fn) -> None:
    try:
        r = fn()
        if isinstance(r, tuple) and len(r) == 2:
            ok, detail = r
        else:
            ok, detail = r, ""
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"EXC {type(exc).__name__}: {exc}"
    ck(name, bool(ok), detail)


def run_group(label: str, expected: int, fn) -> None:
    start = len(RESULTS)
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        print(f"GROUP-ERROR {label}: {exc!r}", flush=True)
        import traceback
        traceback.print_exc()
    emitted = len(RESULTS) - start
    if emitted > expected:
        print(f"GROUP-OVER {label}: emitted {emitted} > {expected}", flush=True)
    while len(RESULTS) - start < expected:
        idx = len(RESULTS) - start + 1
        ck(f"{label}_PAD_{idx}", False, "group aborted before completing checks")


def _fresh_conn():
    """独立临时 SQLite 连接（完整核心表），用于不污染主测试库的校验。"""
    import sqlite3
    from app import db
    p = TMP / f"fresh_{time.time_ns()}.db"
    db.init_db_file(p)
    c = sqlite3.connect(str(p))
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON;")
    return c


# ============================ S1 delivery ============================

def s1():
    from app.core import delivery as dv

    check("S1_01 空文本返回一条空气泡",
          lambda: (dv.split_bubbles("") == [""] and dv.plan("")["count"] == 1,
                   str(dv.split_bubbles(""))))
    short = "行，我知道了。"
    check("S1_02 短回复不拆碎", lambda: (dv.split_bubbles(short) == [short], str(dv.split_bubbles(short))))

    def c03():
        t = ("你刚才说没事的时候把手机扣桌上了。行，我不追问。"
             "但你要真想骂两句就骂，我听着，不急着给你出主意。今天到底哪件事最让你窝火？")
        ps = dv.split_bubbles(t)
        return 2 <= len(ps) <= 3 and "".join(ps) == t, json.dumps(ps, ensure_ascii=False)
    check("S1_03 长回复（>52字）按句拆 2~3 条且内容不丢", c03)

    def c04():
        t = "第一段内容。\n\n第二段内容。\n\n第三段内容。\n\n第四段内容。"
        ps = dv.split_bubbles(t)
        joined = "".join(ps)
        return len(ps) == 3 and all(x in joined for x in ("第一段内容。", "第二段内容。", "第三段内容。", "第四段内容。")), json.dumps(ps, ensure_ascii=False)
    check("S1_04 四段文本合并为 3 条且四段内容都在", c04)

    def c05():
        t = "".join(f"这是第{i}句写得比较长一些的测试句子，确保总长度超过五十二个字。" for i in range(1, 9))
        ps = dv.split_bubbles(t)
        return 1 <= len(ps) <= 3 and all(ps) and "".join(ps) == t, json.dumps(ps, ensure_ascii=False)
    check("S1_05 八句长文本最多 3 条且顺序内容不丢", c05)

    def c06():
        t = "这是很长的一段语音转写文本。" * 8
        return dv.split_bubbles(t, is_voice=True) == [t], str(dv.split_bubbles(t, is_voice=True))[:120]
    check("S1_06 语音文本永不拆条", c06)

    def c07():
        t = "第一段内容。\r\n\r\n第二段内容。"
        ps = dv.split_bubbles(t)
        return len(ps) == 2 and "\r" not in "".join(ps), json.dumps(ps, ensure_ascii=False)
    check("S1_07 Windows CRLF 空行也能按段落拆，且不残留 \\r", c07)

    def c08():
        t = "第一段第一句比较长一些的内容。\r\n第一段第二句也比较长一些。\r\n\r\n第二段内容在这里。"
        ps = dv.plan(t)["bubbles"]
        return len(ps) == 2 and all("\r" not in b["text"] for b in ps), json.dumps(ps, ensure_ascii=False)
    check("S1_08 plan 输出气泡文本已归一换行符（无 \\r）", c08)

    def c09():
        p = dv.plan("行。", bracket="托着腮", emotion="sad", audio="a.mp3")
        b = p["bubbles"]
        return p["count"] == 1 and b[0]["delay_ms"] == 0 and b[0]["action"] == "托着腮" and b[0]["emotion"] == "sad" and b[0]["voice"] is True and p["has_voice"] is True, json.dumps(p, ensure_ascii=False)
    check("S1_09 单条计划：首条延迟 0、动作/表情/voice 正确", c09)

    def c10():
        p = dv.plan("第一段很长很长很长很长很长很长很长很长。\n\n第二段很长很长很长很长很长很长很长很长。\n\n第三段内容。", bracket=" 托腮 ", emotion=" sad ", audio="")
        bs = p["bubbles"]
        return (len(bs) == 3 and bs[0]["delay_ms"] == 0
                and all(320 <= x["delay_ms"] <= 1400 for x in bs[1:])
                and all(x["action"] == "" and x["emotion"] == "" for x in bs[1:])
                and bs[0]["action"] == "托腮" and bs[0]["emotion"] == "sad"
                and all(x["voice"] is False for x in bs)
                and p["has_voice"] is False), json.dumps(p, ensure_ascii=False)
    check("S1_10 多条计划：停顿夹在 320~1400ms、动作/表情只跟首条、空白已去", c10)

    def c11():
        p1 = dv.plan("A" * 10 + "\n\n" + "B" * 20 + "\n\n" + "C" * 30)
        bs = p1["bubbles"]
        return bs[1]["delay_ms"] == 680 and bs[2]["delay_ms"] == 1060, json.dumps([x["delay_ms"] for x in bs])
    check("S1_11 气泡停顿按上一条长度估算（10字=680ms / 20字=1060ms）", c11)

    def c12():
        p = dv.plan("语音内容", audio="a.mp3", is_voice=True)
        return p["count"] == 1 and p["bubbles"][0]["voice"] is True, json.dumps(p, ensure_ascii=False)
    check("S1_12 语音计划只有 1 条且带 voice 标记", c12)

    def c13():
        p = dv.plan("语音内容", audio="", is_voice=True)
        return p["count"] == 1 and p["bubbles"][0]["voice"] is False and p["has_voice"] is False, json.dumps(p, ensure_ascii=False)
    check("S1_13 无音频的语音转写不谎报 voice/has_voice", c13)

    def c14():
        p = dv.plan("行。", audio="   ", is_voice=False)
        return p["has_voice"] is False and p["bubbles"][0]["voice"] is False, json.dumps(p, ensure_ascii=False)
    check("S1_14 空白 audio 字符串不算有语音", c14)

    def c15():
        p = dv.plan(None, bracket=None, emotion=None)
        b = p["bubbles"][0]
        return p["count"] == 1 and b["text"] == "" and b["action"] == "" and b["emotion"] == "" and p["source"] == "delivery.v1", json.dumps(p, ensure_ascii=False)
    check("S1_15 None 输入安全且字段为空串/来源标记 delivery.v1", c15)

    def c16():
        return dv.split_bubbles(12345) == ["12345"] and dv.text_for_history(None) == [""], str(dv.split_bubbles(12345))
    check("S1_16 非字符串 content 安全转文本；text_for_history 与 split 同口径", c16)

    def c17():
        t = "第一段内容足够长。\n\n嗯"
        ps = dv.split_bubbles(t)
        return ps == ["第一段内容足够长。嗯"], json.dumps(ps, ensure_ascii=False)
    check("S1_17 尾段过短（<5字）并入上一条，不单独冒一条", c17)

    def c18():
        p = dv.plan("第一段一。\n\n第二段二。\n\n第三段三。", audio="v.mp3", is_voice=False)
        bs = p["bubbles"]
        return len(bs) == 3 and bs[0]["voice"] is True and all(x["voice"] is False for x in bs[1:]), json.dumps(bs, ensure_ascii=False)
    check("S1_18 非语音长回复有整段音频时，voice 只标首条", c18)

    def c19():
        t = "第一句很短。第二句稍微长一点点点点点点点点点。第三句再长一点点点点点点点点点点点点点点点。"
        a, b = dv.split_bubbles(t), dv.split_bubbles(t)
        return a == b and dv.text_for_history(t) == a, json.dumps(a, ensure_ascii=False)
    check("S1_19 拆分确定性（重复调用同结果）且历史入口一致", c19)

    def c20():
        p = dv.plan("   ")
        return p["count"] == 1 and p["bubbles"][0]["text"] == "" and p["bubbles"][0]["delay_ms"] == 0, json.dumps(p, ensure_ascii=False)
    check("S1_20 纯空白文本收敛为空气泡，不产生多条", c20)


# ============================ S2 milestones ============================

def s2():
    from app import db
    from app.core import milestones as ms
    conn = db.get_conn()
    now = 1798200000000

    def c01():
        ok = ms.record(conn, "s_m1", "k677_m1", "first", "测试里程碑", detail="细节", at=now, evidence={"x": 1})
        row = conn.execute("SELECT * FROM milestones WHERE id='k677_m1'").fetchone()
        return ok is True and row is not None and row["day"] == ms._day(now) and json.loads(row["evidence_json"]) == {"x": 1}, dict(row) if row else None
    check("S2_01 record 正常插入并写 day/detail/evidence", c01)

    def c02():
        before = conn.execute("SELECT COUNT(*) n FROM milestones").fetchone()["n"]
        ok = ms.record(conn, "s_m1", "k677_m1", "first", "重复标题", at=now)
        after = conn.execute("SELECT COUNT(*) n FROM milestones").fetchone()["n"]
        return ok is False and before == after, f"before={before} after={after}"
    check("S2_02 同 id 幂等：重复记录返回 False 且不新增行", c02)

    def c03():
        a = ms.record(conn, "s_m1", "", "first", "空id")
        b = ms.record(conn, "s_m1", "k677_bad1", "", "空kind")
        c = ms.record(conn, "s_m1", "k677_bad2", "first", "   ")
        n = conn.execute("SELECT COUNT(*) n FROM milestones WHERE id IN ('','k677_bad1','k677_bad2')").fetchone()["n"]
        return (a is False and b is False and c is False and n == 0), f"a={a} b={b} c={c} n={n}"
    check("S2_03 空 id / 空 kind / 空白 title 拒绝落库", c03)

    def c04():
        ok = ms.record(conn, "s_m1", "k677_ev_bad", "first", "证据类型测试", at=now, evidence=["not", "dict"])
        row = conn.execute("SELECT evidence_json FROM milestones WHERE id='k677_ev_bad'").fetchone()
        return ok is True and json.loads(row["evidence_json"]) == {}, str(row["evidence_json"]) if row else ""
    check("S2_04 evidence 非 dict 时归一为空对象，不把列表塞进 JSON", c04)

    def c05():
        t0 = int(time.time() * 1000)
        ok = ms.record(conn, "s_m1", "k677_at_bad", "first", "坏时间", at="not-a-time")
        row = conn.execute("SELECT at FROM milestones WHERE id='k677_at_bad'").fetchone()
        return ok is True and t0 - 5000 <= int(row["at"]) <= int(time.time() * 1000) + 5000, str(dict(row) if row else None)
    check("S2_05 非法 at 字符串回退当前时间，不写 0", c05)

    def c06():
        ok = ms.record(conn, "s_m1", "k677_at_bool", "first", "布尔时间", at=True)
        row = conn.execute("SELECT at FROM milestones WHERE id='k677_at_bool'").fetchone()
        return ok is True and int(row["at"]) > 1000000000000, str(dict(row) if row else None)
    check("S2_06 at=True 不当作 1ms，按非法值回退当前时间", c06)

    def c07():
        return ms._day(10 ** 20) == "" and ms._day("bad") == "", ms._day(10 ** 20)
    check("S2_07 极端/非法时间戳的 day 安全回空串", c07)

    def c08():
        ms.record(conn, "s_m2", "first_chat", "first", "第一次搭上话", at=now)
        added = ms.observe_round("s_m2", "你好", "你好呀", now_ms=now + 10, conn=conn)
        row = conn.execute("SELECT at FROM milestones WHERE id='first_chat'").fetchone()
        return row is not None and ms._day(row["at"]) == ms._day(now), json.dumps(added, ensure_ascii=False)
    check("S2_08 首次对话里程碑可落库且保留首聊时间", c08)

    def c09():
        added = ms.observe_round("s_m2", "我先睡了，晚安", "晚安，早点睡。", now_ms=now + 20, conn=conn)
        return any(x.get("id") == "first_goodnight" for x in added), json.dumps(added, ensure_ascii=False)
    check("S2_09 听到“晚安”记录 first_goodnight", c09)

    def c10():
        a1 = ms.observe_round("s_m2", "谢谢你呀", "嗯。", now_ms=now + 30, conn=conn)
        has1 = conn.execute("SELECT 1 FROM milestones WHERE id='first_thanks'").fetchone() is not None
        a2 = ms.observe_round("s_m2", "谢谢你呀", "不客气，小事。", now_ms=now + 40, conn=conn)
        return (not any(x.get("id") == "first_thanks" for x in a1) and not has1
                and any(x.get("id") == "first_thanks" for x in a2)), json.dumps({"a1": a1, "a2": a2, "has1": has1}, ensure_ascii=False)
    check("S2_10 道谢需双向匹配（只说谢谢、回复没接住时不记；接了才记）", c10)

    def c11():
        a1 = ms.observe_round("s_m2", "对不起", "哦。", now_ms=now + 50, conn=conn)
        has1 = conn.execute("SELECT 1 FROM milestones WHERE id='first_apology'").fetchone() is not None
        a2 = ms.observe_round("s_m2", "对不起", "没事，不怪你。", now_ms=now + 60, conn=conn)
        return (not any(x.get("id") == "first_apology" for x in a1) and not has1
                and any(x.get("id") == "first_apology" for x in a2)), json.dumps({"a1": a1, "a2": a2}, ensure_ascii=False)
    check("S2_11 道歉需双向匹配（回复没接住时不记；接了才记）", c11)

    def c12():
        added = ms.observe_round("s_m2", "其实我挺喜欢你的", "嗯，记着了。", now_ms=now + 70, conn=conn)
        return any(x.get("id") == "first_like" for x in added), json.dumps(added, ensure_ascii=False)
    check("S2_12 “喜欢你/爱你/想你了”记录 first_like", c12)

    def c13():
        from app.memory import store
        sid = "s_m3"
        store.create_session(sid)
        for i in range(10):
            conn.execute(
                "INSERT INTO messages(id, session_id, role, content, seq, time, status) VALUES(?,?,?,?,?,?,?)",
                (f"k677_turn_{i}", sid, "user", f"第{i}句", i + 1, now + 1000 + i, "normal"),
            )
        conn.commit()
        ms.observe_round(sid, "第十句", "嗯。", now_ms=now + 2000, conn=conn)
        row = conn.execute("SELECT at, evidence_json FROM milestones WHERE id='turns_10'").fetchone()
        ev = json.loads(row["evidence_json"]) if row else {}
        return row is not None and ev.get("user_messages") == 10 and int(row["at"]) == now + 1009, str(dict(row) if row else None)
    check("S2_13 用户消息到 10 条记 turns_10，时间取第 10 条用户消息", c13)

    def c14():
        a1 = ms.observe_round("s_m3", "普通一句", "嗯。", now_ms=now + 3000, conn=conn)
        a2 = ms.observe_round("s_m3", "普通一句", "嗯。", now_ms=now + 3001, conn=conn)
        return isinstance(a1, list) and isinstance(a2, list) and a2 == [], f"a1={a1} a2={a2}"
    check("S2_14 observe_round 二次重复调用返回空列表（幂等不刷屏）", c14)

    def c15():
        r0 = ms.on_memory_used("s_m4", 0, now_ms=now, conn=conn)
        rb = ms.on_memory_used("s_m4", "bad", now_ms=now, conn=conn)
        r1 = ms.on_memory_used("s_m4", 3, now_ms=now, conn=conn)
        r2 = ms.on_memory_used("s_m4", 5, now_ms=now + 1, conn=conn)
        row = conn.execute("SELECT evidence_json FROM milestones WHERE id='first_memory_used'").fetchone()
        return (r0 is False and rb is False and r1 is True and r2 is False
                and json.loads(row["evidence_json"]).get("count") == 3), f"{r0},{rb},{r1},{r2}"
    check("S2_15 首次用记忆里程碑：<=0/非法不记，首次记一次且不被后续覆盖", c15)

    def c16():
        sid = "s_m_order"
        for i, t in enumerate((now - 3000, now - 1000, now - 2000)):
            ms.record(conn, sid, f"k677_ord_{i}", "t", f"顺序{i}", at=t)
        rows = [x for x in ms.list_milestones(conn, session_id=sid, limit=50) if x["id"].startswith("k677_ord_")]
        return [x["id"] for x in rows] == ["k677_ord_0", "k677_ord_2", "k677_ord_1"], json.dumps([x["id"] for x in rows])
    check("S2_16 list_milestones 全量按时间正序返回", c16)

    def c17():
        sid = "s_m_limit"
        for i, t in enumerate((now - 5000, now - 4000, now - 3000, now - 2000, now - 1000)):
            ms.record(conn, sid, f"k677_lim_{i}", "t", f"限{i}", at=t)
        rows = ms.list_milestones(conn, session_id=sid, limit=2)
        return [x["id"] for x in rows] == ["k677_lim_3", "k677_lim_4"], json.dumps([x["id"] for x in rows])
    check("S2_17 list_milestones limit=2 取最近两条并按时间正序（不是最早两条）", c17)

    def c18():
        conn.execute("INSERT OR REPLACE INTO milestones(id, session_id, kind, title, detail, day, at, evidence_json, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     ("k677_corrupt", "s_m_corrupt", "t", "坏证据", "", "", now, "{not-json", now))
        conn.commit()
        lst = ms.list_milestones(conn, session_id="s_m_corrupt", limit=5)
        r_bad = ms.list_milestones(conn, limit="bad")
        r_one = ms.list_milestones(conn, session_id="s_m_limit", limit=0)
        return (len(lst) == 1 and lst[0]["evidence"] == {} and r_bad == [] and len(r_one) == 1), json.dumps({"lst": lst, "bad": r_bad, "one": r_one}, ensure_ascii=False, default=str)[:400]
    check("S2_18 损坏 evidence_json 安全回 {}，非法 limit 安全处理", c18)

    def c19():
        r1 = ms.backfill(conn)
        r2 = ms.backfill(conn)
        return r1.get("ok") is True and r2.get("added") == 0 and r2.get("total") == r1.get("total"), json.dumps({"r1": r1, "r2": r2}, ensure_ascii=False)
    check("S2_19 backfill 幂等，重复回填不新增", c19)

    def c20():
        ext = _fresh_conn()
        called = {"n": 0}
        from app.core import familiarity as fam
        orig = fam._current
        def spy(sid):
            called["n"] += 1
            return orig(sid)
        fam._current = spy
        try:
            ext.execute("PRAGMA foreign_keys=OFF")
            ext.execute("INSERT INTO messages(id, session_id, role, content, seq, time, status) VALUES(?,?,?,?,?,?,?)",
                        ("k677_ext_m1", "s_ext", "user", "你好", 1, now, "normal"))
            ext.commit()
            res = ms.backfill(ext, now)
        finally:
            fam._current = orig
            ext.close()
        return res.get("ok") is True and called["n"] == 0, json.dumps({"called": called["n"], "res": res}, ensure_ascii=False)
    check("S2_20 backfill 用外部独立连接时不查全局熟悉度（避免串库）", c20)


# ============================ S3 life_events ============================

def s3():
    from app.core import life_events as le
    now = 1798200000000

    def c01():
        import app.core.micro_goals as mg_mod
        import app.core.rituals as r_mod
        import app.core.travel as tr_mod
        import app.core.souvenirs as sv_mod
        import app.core.calendar as cal_mod
        with mock.patch.object(mg_mod, "day_snapshot", return_value={"day": "2026-12-25", "goals": []}), \
             mock.patch.object(r_mod, "today_status", return_value={"day": "2026-12-25", "fired": [], "next": None}), \
             mock.patch.object(tr_mod, "today_trip", return_value=None), \
             mock.patch.object(sv_mod, "list_items", return_value={"items": []}), \
             mock.patch.object(cal_mod, "of", return_value=None):
            s = le.supply(session_id="k677_empty", now_ms=now)
        its = s.get("items") or []
        return s.get("ok") is True and len(its) == 1 and its[0].get("kind") == "own_state" and its[0].get("source") == "world_state" and its[0].get("verifiable") is True and isinstance(its[0].get("evidence"), dict) and its[0].get("text"), json.dumps(s, ensure_ascii=False)[:600]
    check("S3_01 其它来源全空时仍有 1 条自己的今日状态（带来源/evidence/verifiable）", c01)

    def c02():
        a = le.supply(session_id="k677_empty", now_ms=now)
        b = le.supply(session_id="k677_empty", now_ms=now + 3600 * 1000)
        return [x["text"] for x in a["items"]] == [x["text"] for x in b["items"]], json.dumps([x["text"] for x in a["items"]], ensure_ascii=False)
    check("S3_02 同一天内重复取结果稳定（不随机）", c02)

    def c03():
        s = le.supply(session_id="k677_empty", now_ms=now)
        pb = le.prompt_block(session_id="k677_empty", now_ms=now)
        return "今天你自己的事" in pb and s["items"][0]["text"] in pb and "别编" in pb, pb[:200]
    check("S3_03 prompt_block 含今日事项与不编造约束", c03)

    def c04():
        with mock.patch.object(le, "supply", return_value={"ok": True, "items": []}):
            return le.prompt_block() == "", "not empty"
    check("S3_04 无素材时 prompt_block 返回空串（不占提示词）", c04)

    def c05():
        s = le.supply(session_id="k677_empty", now_ms=now, limit=-5)
        return s.get("count") == 1 and len(s.get("items") or []) == 1, json.dumps(s, ensure_ascii=False)[:200]
    check("S3_05 supply limit 负数夹到下限 1", c05)

    def c06():
        s = le.supply(session_id="k677_empty", now_ms=now, limit=99)
        return 1 <= s.get("count") <= 2 and len(s.get("items") or []) <= 2, str(s.get("count"))
    check("S3_06 supply limit 超大夹到上限 2", c06)

    def c07():
        s = le.supply(session_id="k677_empty", now_ms=now, limit=True)
        return s.get("count") == 2, str(s.get("count"))
    check("S3_07 supply limit=True（布尔非法值）按默认 2 处理，不当作 1", c07)

    def c08():
        s = le.supply(session_id="k677_empty", now_ms=now, limit="bad")
        return s.get("count") == 2, str(s.get("count"))
    check("S3_08 supply limit 非法字符串回退默认 2", c08)

    def c09():
        s = le.supply(session_id="k677_empty", now_ms=now, limit=None)
        return s.get("count") == 2, str(s.get("count"))
    check("S3_09 supply limit=None 回退默认 2", c09)

    def c10():
        s = le.supply(session_id="k677_empty", now_ms=10 ** 20)
        return s.get("ok") is True and bool(s.get("day")) and len(s.get("items") or []) >= 1, json.dumps(s, ensure_ascii=False)[:300]
    check("S3_10 极端 now_ms 不炸（回退当前时间/安全 day）", c10)

    def c11():
        from app.core import micro_goals as mg_mod
        snap = {"day": "2026-12-25", "goals": [
            {"id": "g_bad", "title": "坏进度目标", "status": "open", "progress_pct": "abc"},
            {"id": "g_ok", "title": "好目标", "status": "open", "progress_pct": 40},
        ]}
        with mock.patch.object(mg_mod, "day_snapshot", return_value=snap):
            its = le.candidates(session_id="k677_empty", now_ms=now)
        tit = [x["text"] for x in its if x.get("source") == "micro_goals"]
        return any("好目标" in t and "40%" in t for t in tit) and not any("坏进度目标" in t for t in tit), json.dumps(tit, ensure_ascii=False)
    check("S3_11 单个目标 progress_pct 损坏只跳过该目标，不连累同源好目标", c11)

    def c12():
        from app.core import micro_goals as mg_mod
        snap = {"day": "2026-12-25", "goals": [
            {"id": "g_over", "title": "超额目标", "status": "open", "progress_pct": 150},
        ]}
        with mock.patch.object(mg_mod, "day_snapshot", return_value=snap):
            its = [x for x in le.candidates(session_id="k677_empty", now_ms=now) if x.get("source") == "micro_goals"]
        return len(its) == 1 and "100%" in its[0]["text"] and "150%" not in its[0]["text"] and its[0]["evidence"]["pct"] == 100, json.dumps(its, ensure_ascii=False)
    check("S3_12 目标进度 >100 夹到 100%，不显示 150%", c12)

    def c13():
        from app.core import micro_goals as mg_mod
        snap = {"day": "2026-12-25", "goals": [
            {"id": "g_neg", "title": "负进度目标", "status": "open", "progress_pct": -20},
            {"id": "g_done", "title": "完成目标", "status": "done", "progress_pct": 100},
            {"id": "g_ab", "title": "算了目标", "status": "abandoned", "progress_pct": 10},
        ]}
        with mock.patch.object(mg_mod, "day_snapshot", return_value=snap):
            its = [x for x in le.candidates(session_id="k677_empty", now_ms=now) if x.get("source") == "micro_goals"]
        by_title = {x["evidence"]["id"]: x for x in its}
        return (by_title.get("g_neg", {}).get("evidence", {}).get("pct") == 0 and "0%" in by_title.get("g_neg", {}).get("text", "")
                and "做完了" in by_title.get("g_done", {}).get("text", "")
                and "算了" in by_title.get("g_ab", {}).get("text", "")), json.dumps(its, ensure_ascii=False)
    check("S3_13 目标进度 <0 夹到 0%；done/abandoned 文案正确", c13)

    def c14():
        from app.core import souvenirs as sv_mod
        items = {"items": [
            {"id": "sv_bad", "name": "坏日期贝壳", "created_at": "not-int", "place": "海边"},
            {"id": "sv_ok", "name": "好石头", "created_at": now - 3600000, "place": "山上"},
        ]}
        with mock.patch.object(sv_mod, "list_items", return_value=items):
            its = [x for x in le.candidates(session_id="k677_empty", now_ms=now) if x.get("source") == "souvenirs"]
        return len(its) == 1 and "好石头" in its[0]["text"] and "坏日期贝壳" not in json.dumps(its, ensure_ascii=False), json.dumps(its, ensure_ascii=False)
    check("S3_14 纪念品 created_at 损坏只跳过该条，不连累后续好纪念品", c14)

    def c15():
        from app.core import souvenirs as sv_mod
        items = {"items": [
            {"id": "sv_old", "name": "旧贝壳", "created_at": now - 4 * 24 * 3600 * 1000, "place": "海边"},
            {"id": "sv_new", "name": "新石头", "created_at": now - 3600000, "place": ""},
        ]}
        with mock.patch.object(sv_mod, "list_items", return_value=items):
            its = [x for x in le.candidates(session_id="k677_empty", now_ms=now) if x.get("source") == "souvenirs"]
        return len(its) == 1 and "新石头" in its[0]["text"] and "桌上还放着上次带回来的新石头" == its[0]["text"], json.dumps(its, ensure_ascii=False)
    check("S3_15 超过 3 天的纪念品被过滤，无地点文案走兜底", c15)

    def c16():
        from app.core import world_state as ws_mod
        with mock.patch.object(ws_mod, "ensure_state", return_value={"mood_label": "tired", "energy": "nan"}):
            its = le._state_candidate(None, now)
        ev = its[0]["evidence"] if its else {}
        return len(its) == 1 and ev.get("energy") == 0.78 and ev.get("mood") == "tired", json.dumps(ev, ensure_ascii=False)
    check("S3_16 自身状态 energy=nan 回退默认 0.78（不让 NaN 进 evidence）", c16)

    def c17():
        from app.core import world_state as ws_mod
        with mock.patch.object(ws_mod, "ensure_state", return_value={"mood_label": "happy", "energy": True}):
            its = le._state_candidate(None, now)
        ev = its[0]["evidence"] if its else {}
        return len(its) == 1 and ev.get("energy") == 0.78, json.dumps(ev, ensure_ascii=False)
    check("S3_17 自身状态 energy=True（布尔非法值）回退默认 0.78", c17)

    def c18():
        from app.core import world_state as ws_mod
        with mock.patch.object(ws_mod, "ensure_state", return_value={"mood_label": "mystery", "energy": "1.8"}):
            its = le._state_candidate(None, now)
        ev = its[0]["evidence"] if its else {}
        return len(its) == 1 and ev.get("energy") == 1.0 and "挺平静" in its[0]["text"], json.dumps(ev, ensure_ascii=False)
    check("S3_18 energy>1 夹到 1.0；未知 mood 文案回退“挺平静”", c18)

    def c19():
        from app.core import world_state as ws_mod, micro_life as ml_mod
        with mock.patch.object(ws_mod, "ensure_state", return_value={"mood_label": None, "energy": None}), \
             mock.patch.object(ml_mod, "_preference_for", return_value="今天想看看窗外"):
            its = le._state_candidate(None, now)
        ev = its[0]["evidence"] if its else {}
        txt = its[0]["text"] if its else ""
        return len(its) == 1 and ev.get("energy") == 0.78 and ev.get("preference") == "想看看窗外" and txt == "今天挺平静，想看看窗外", json.dumps({"ev": ev, "txt": txt}, ensure_ascii=False)
    check("S3_19 mood/energy/pref 缺省安全；pref 去掉开头“今天”避免重复", c19)

    def c20():
        def src_done(c, n):
            return [{"id": "same", "kind": "a", "text": "A", "priority": 1, "source": "x", "evidence": {}, "verifiable": True, "day": "d"},
                    {"id": "same", "kind": "b", "text": "DUP", "priority": 9, "source": "x", "evidence": {}, "verifiable": True, "day": "d"}]
        def src_state(c, n):
            return [{"id": "b_id", "kind": "c", "text": "B", "priority": 5, "source": "x", "evidence": {}, "verifiable": True, "day": "d"}]
        with mock.patch.object(le, "_goal_candidates", side_effect=src_done), \
             mock.patch.object(le, "_souvenir_candidate", return_value=[]), \
             mock.patch.object(le, "_trip_candidate", return_value=[]), \
             mock.patch.object(le, "_ritual_candidates", return_value=[]), \
             mock.patch.object(le, "_calendar_candidate", return_value=[]), \
             mock.patch.object(le, "_state_candidate", side_effect=src_state):
            its = le.candidates(conn=None, now_ms=now)
        return [x["id"] for x in its] == ["b_id", "same"] and [x["text"] for x in its] == ["B", "A"], json.dumps(its, ensure_ascii=False)
    check("S3_20 候选去重（同 id 留先出现的）并按 priority 降序、id 升序", c20)


# ============================ S4 provenance ============================

def s4():
    from app import db
    from app.memory import provenance as prov, m1_claims
    from app.memory import store
    conn = db.get_conn()
    now = 1798200000000
    sid = "k677_prov"
    store.create_session(sid)
    um = store.save_message(sid, "user", "我手机号 13812345678，平时爱喝冰美式")["message_id"]

    def c01():
        return prov.enrich(conn, sid, None) == [] and prov.enrich(conn, sid, []) == [], "non-empty"
    check("S4_01 enrich 对 None/空列表返回空列表", c01)

    def c02():
        return prov.enrich(conn, sid, {"id": "x", "type": "claim", "text": "x"}) == [], "did not return []"
    check("S4_02 enrich 对非列表（dict）安全返回空列表，不抛异常", c02)

    def c03():
        out = prov.enrich(conn, sid, [None, 123, "str", {"id": "x", "type": "claim", "text": "只有文本"}], default_ts=now)
        return len(out) == 1 and out[0]["text"] == "只有文本", json.dumps(out, ensure_ascii=False)[:300]
    check("S4_03 enrich 跳过非 dict 条目，只处理合法 dict", c03)

    def c04():
        many = [{"id": f"m{i}", "type": "claim", "text": f"条目{i}"} for i in range(20)]
        return len(prov.enrich(conn, sid, many, default_ts=now)) == 16, str(len(prov.enrich(conn, sid, many, default_ts=now)))
    check("S4_04 enrich 最多输出 16 条（与 save 容量一致）", c04)

    cid_u = m1_claims.add_claim(conn, content="平时爱喝冰美式", source_type="user_stated", permission="use_explicit", confidence=0.9, evidence_msg_id=um)
    cid_c = m1_claims.add_claim(conn, content="住在合肥", source_type="user_corrected", permission="use_implicit", confidence=0.95)
    cid_s = m1_claims.add_claim(conn, content="不聊加班", source_type="system_rule", permission="locked", confidence=0.9)
    cid_i = m1_claims.add_claim(conn, content="他可能最近压力挺大", source_type="model_inferred", permission="use_implicit", confidence=0.5)

    def c05():
        e = prov.enrich(conn, sid, [{"id": cid_u, "type": "claim", "text": ""}], default_ts=now)[0]
        return e["text"] == "平时爱喝冰美式" and e["source_label"] == "你告诉我的" and "[REDACTED:phone]" in e.get("source_text", "") and "13812345678" not in json.dumps(e, ensure_ascii=False), json.dumps(e, ensure_ascii=False)
    check("S4_05 claim 空 text 回填 content，原话脱敏", c05)

    def c06():
        e = prov.enrich(conn, sid, [{"id": cid_c, "type": "claim"}], default_ts=now)[0]
        return e["source_label"] == "你纠正过的" and e["source_kind"] in ("user_corrected", "user_stated"), json.dumps(e, ensure_ascii=False)
    check("S4_06 user_corrected 标为“你纠正过的”，不再误标“我猜的”", c06)

    def c07():
        e = prov.enrich(conn, sid, [{"id": cid_s, "type": "claim"}], default_ts=now)[0]
        return e["source_label"] == "约定规则" and e["permission"] == "已锁定不改", json.dumps(e, ensure_ascii=False)
    check("S4_07 system_rule 标为“约定规则”并显示已锁定", c07)

    def c08():
        e = prov.enrich(conn, sid, [{"id": cid_i, "type": "claim"}], default_ts=now)[0]
        return e["source_label"] == "我猜的" and e["source_kind"] == "model_inferred", json.dumps(e, ensure_ascii=False)
    check("S4_08 model_inferred 仍标“我猜的”", c08)

    def c09():
        e = prov.enrich(conn, sid, [{"id": "clm_missing_xyz", "type": "claim", "text": "一条没有库记录的旧记忆"}], default_ts=now)[0]
        return e["source_label"] != "我猜的" and e["source_kind"] != "model_inferred", json.dumps(e, ensure_ascii=False)
    check("S4_09 库中查不到的 claim 不冒充“我猜的”（回退普通记忆标签）", c09)

    ep_id = "ep_k677"
    with db._lock:
        conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (ep_id, sid, "user", now - 1000, "用户说爱喝冰美式", um, 0.8, "日常生活", 0.8, "active", now - 1000))
        conn.commit()

    def c10():
        e = prov.enrich(conn, sid, [{"id": ep_id, "type": "episode", "text": ""}], default_ts=now)[0]
        return e["source_label"] == "聊过的一件事" and e["tag"] == "日常生活" and "[REDACTED:phone]" in e.get("source_text", ""), json.dumps(e, ensure_ascii=False)
    check("S4_10 episode 用 source_ids 回查消息原话并脱敏、保留 tag", c10)

    def c11():
        ep2 = "ep_k677_json"
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ep2, sid, "user", now - 1000, "摘要文本", json.dumps([um]), 0.8, "t", 0.8, "active", now - 1000))
            conn.commit()
        e = prov.enrich(conn, sid, [{"id": ep2, "type": "episode", "text": ""}], default_ts=now)[0]
        return "爱喝冰美式" in e.get("source_text", "") and "13812345678" not in json.dumps(e, ensure_ascii=False), json.dumps(e, ensure_ascii=False)
    check("S4_11 episode.SOURCE_IDS 为 JSON 字符串时也能回查原话", c11)

    def c12():
        ep3 = "ep_k677_single"
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ep3, sid, "user", now - 1000, "摘要文本", um, 0.8, "t", 0.8, "active", now - 1000))
            conn.commit()
        e = prov.enrich(conn, sid, [{"id": ep3, "type": "episode", "text": ""}], default_ts=now)[0]
        return "爱喝冰美式" in e.get("source_text", ""), json.dumps(e, ensure_ascii=False)
    check("S4_12 episode.SOURCE_IDS 为单个 id 字符串时也能回查原话", c12)

    def c13():
        ep4 = "ep_k677_csv"
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ep4, sid, "user", now - 1000, "摘要文本", "missing_id," + um, 0.8, "t", 0.8, "active", now - 1000))
            conn.commit()
        e = prov.enrich(conn, sid, [{"id": ep4, "type": "episode", "text": ""}], default_ts=now)[0]
        return "爱喝冰美式" in e.get("source_text", ""), json.dumps(e, ensure_ascii=False)
    check("S4_13 episode.SOURCE_IDS 为逗号分隔 id 时跳过坏 id 并命中后面的原话", c13)

    def c14():
        ep5 = "ep_k677_badtime"
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ep5, sid, "user", "bad-time", "坏时间摘要", um, 0.8, "t", 0.8, "active", now - 1000))
            conn.commit()
        e = prov.enrich(conn, sid, [{"id": ep5, "type": "episode", "text": ""}], default_ts=now)[0]
        return e["time"] == now and e["text"] == "坏时间摘要" and bool(e.get("source_text")), json.dumps(e, ensure_ascii=False)
    check("S4_14 episode.when_time 损坏时回退 default_ts，不炸 enrich", c14)

    pid = "pf_k677_badconf"
    with db._lock:
        conn.execute("INSERT OR REPLACE INTO user_profile(id, category, facet, value, confidence, source_text, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                     (pid, "A1", "测试", "测试画像值", "bad-confidence", "原话 13812345678", "active", now - 1000, now))
        conn.commit()

    def c15():
        e = prov.enrich(conn, sid, [{"id": pid, "type": "profile", "text": ""}], default_ts=now)[0]
        return e["source_label"] == "我记下的你的情况" and "[REDACTED:phone]" in e.get("source_text", "") and "13812345678" not in json.dumps(e, ensure_ascii=False), json.dumps(e, ensure_ascii=False)
    check("S4_15 profile.confidence 损坏时仍能出出处（不炸）且原话脱敏", c15)

    sc_id = "sc_k677"
    with db._lock:
        conn.execute("INSERT OR REPLACE INTO memory_schemas(id, dedup_key, kind, statement, evidence_ids_json, confidence, status, source_kind, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (sc_id, sc_id, "pattern", "用户通常下午喝咖啡", json.dumps([ep_id]), 0.82, "active", "model_inferred", now, now))
        conn.commit()

    def c16():
        e = prov.enrich(conn, sid, [{"id": sc_id, "type": "schema", "text": ""}], default_ts=now)[0]
        return e["source_label"] == "我总结出的长期规律" and e["source_kind"] == "schema" and e["text"] == "用户通常下午喝咖啡" and "爱喝冰美式" in e.get("source_text", ""), json.dumps(e, ensure_ascii=False)
    check("S4_16 schema 缺 text 补 statement，证据经 episode 回查原话", c16)

    it_id = "it_k677"
    with db._lock:
        conn.execute("INSERT OR REPLACE INTO memory_intents(id, dedup_key, statement, evidence_ids_json, confidence, status, due_at, expires_at, source_kind, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (it_id, it_id, "这周想早睡", json.dumps([ep_id]), 0.8, "active", now + 86400000, now + 3 * 86400000, "model_inferred", now, now))
        conn.commit()

    def c17():
        e = prov.enrich(conn, sid, [{"id": it_id, "type": "intent", "text": ""}], default_ts=now)[0]
        return e["source_label"] == "我记下的近期打算" and e["source_kind"] == "intent" and e["text"] == "这周想早睡" and "爱喝冰美式" in e.get("source_text", "") and bool(e.get("due_text")), json.dumps(e, ensure_ascii=False)
    check("S4_17 intent 补 statement、跨来源回查原话并带 due_text", c17)

    def c18():
        ep6 = "ep_k677_badsrc"
        with db._lock:
            conn.execute("INSERT OR REPLACE INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, confidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ep6, sid, "user", now, "摘要文本", '["no_such","no_such_2"]', 0.8, "t", 0.8, "active", now))
            conn.commit()
        e = prov.enrich(conn, sid, [{"id": ep6, "type": "episode", "text": ""}], default_ts=now)[0]
        return "source_text" not in e or e.get("source_text") == "", json.dumps(e, ensure_ascii=False)
    check("S4_18 evidence 全查不到时不硬编 source_text", c18)

    def c19():
        prov._conn(conn)  # 确保出处表已按模块 DDL 建好（生产链中由 save/get 首次触发）
        items = [{"id": f"s{i}", "type": "claim", "text": f"条{i}"} for i in range(19)]
        before = conn.execute("SELECT COUNT(*) n FROM memory_provenance WHERE message_id='k677_save_limit'").fetchone()["n"]
        ok = prov.save(conn, "k677_save_limit", sid, items, audit_id="a", now_ms=now)
        row = conn.execute("SELECT items_json FROM memory_provenance WHERE message_id='k677_save_limit'").fetchone()
        n = len(json.loads(row["items_json"])) if row else 0
        return ok is True and n == 16 and before == 0 and prov.save(conn, "", sid, items) is False and prov.save(conn, "k677_none", sid, []) is False, f"ok={ok} n={n} before={before}"
    check("S4_19 save 截断到 16 条；空 message_id / 空条目返回 False", c19)

    def c20():
        r = prov.recent(conn, session_id=sid, limit=-5)
        r2 = prov.recent(conn, session_id=sid, limit=999)
        r3 = prov.recent(conn, session_id=sid, limit="bad")
        r4 = prov.recent(conn, session_id=sid, limit=True)
        get_ok = prov.get(conn, "k677_save_limit") is not None and prov.get(conn, "") is None and prov.get(conn, "nope") is None
        return len(r) == 1 and len(r2) == 1 and r3 == [] and len(r4) == 1 and get_ok, f"{len(r)},{len(r2)},{r3},{len(r4)},{get_ok}"
    check("S4_20 recent limit 夹紧/非法值安全，get 空 id 与不存在返回 None", c20)


# ============================ S5 voice_fingerprint + anti_repeat + dialogue_craft ============================

def s5():
    from app import db
    from app.persona import voice_fingerprint as vf, anti_repeat as ar, dialogue_craft as dc
    conn = db.get_conn()

    def c01():
        f = vf.fingerprint({})
        return f["name"] == "小桌" and set(f) >= {"name", "self_call", "call_user", "length", "directness", "humor", "pace", "likes", "dislikes"}, json.dumps(f, ensure_ascii=False)
    check("S5_01 空角色返回默认指纹结构", c01)

    def c02():
        f = vf.fingerprint("bad-type")
        return isinstance(f, dict) and f.get("name") == "小桌" and f.get("likes") == [], json.dumps(f, ensure_ascii=False)
    check("S5_02 fingerprint 收到非 dict 不抛异常，回退默认指纹", c02)

    def c03():
        f = vf.fingerprint({"name": 123, "self_call": 0, "call_user": None})
        return f["name"] == "123" and f["self_call"] == "" and f["call_user"] == "", json.dumps(f, ensure_ascii=False)
    check("S5_03 角色字段非字符串安全转换（None/0 不变成 'None'/'0' 称呼）", c03)

    def c04():
        f = vf.fingerprint({"personality": {"likes": "小猫", "dislikes": "被催"}})
        return f["likes"] == ["小猫"] and f["dislikes"] == ["被催"], json.dumps({"l": f["likes"], "d": f["dislikes"]}, ensure_ascii=False)
    check("S5_04 likes/dislikes 若是单个字符串按 1 项处理，不拆成单字", c04)

    def c05():
        f = vf.fingerprint({"personality": {"likes": ["  ", "一二三四五六七八九十十一十二十三", "第二项", "第三项"], "dislikes": ["", None]}})
        return len(f["likes"]) == 2 and all(len(x) <= 12 for x in f["likes"]) and f["likes"][1] == "第二项" and f["dislikes"] == [], json.dumps(f, ensure_ascii=False)
    check("S5_05 喜恶最多取 2 项、单条 ≤12 字、空白项跳过", c05)

    def c06():
        f = vf.fingerprint({"personality": {"expression": {"verbosity": "inf", "directness": "-inf", "humor": "nan"}}})
        mids = ("话量适中", "说话不绕弯也不扎人", "偶尔能开句玩笑")
        return (f["length"], f["directness"], f["humor"]) == mids, json.dumps(f, ensure_ascii=False)
    check("S5_06 表达维度非有限值（inf/-inf/nan）回退中档", c06)

    def c07():
        f = vf.fingerprint({"personality": {"expression": {"verbosity": True}, "social": {"slow_warm": True}}})
        return f["length"] == "话量适中" and f["pace"] == "熟起来不算慢", json.dumps(f, ensure_ascii=False)
    check("S5_07 表达/社交维度布尔值不当 1.0 处理，回退中档", c07)

    def c08():
        f = vf.fingerprint({"personality": {"expression": {"verbosity": "  "}, "social": {}}})
        return f["length"] == "话量适中" and f["pace"] == "熟起来不算慢", json.dumps(f, ensure_ascii=False)
    check("S5_08 维度缺失/空白字符串回退中档", c08)

    def c09():
        f = vf.fingerprint({"personality": {"expression": None, "social": None, "likes": None}})
        return f["length"] == "话量适中" and f["likes"] == [] and f["dislikes"] == [], json.dumps(f, ensure_ascii=False)
    check("S5_09 personality 子块为 None 不炸", c09)

    def c10():
        b = vf.block()
        body = b.split("】", 1)[1] if "】" in b else b
        return b.startswith("【说话指纹") and len(body) <= 180 and "0." not in b and "你是「" in b, f"len={len(body)} {b[:80]}"
    check("S5_10 block() 前缀/≤180字/不报数值", c10)

    def c11():
        return vf.block("no_such_character_xyz") == "", vf.block("no_such_character_xyz")[:100]
    check("S5_11 指定不存在的角色 cid 返回空串（不冒充默认角色“小桌”）", c11)

    def c12():
        item = {"name": "名字" * 60, "self_call": "自称" * 60, "call_user": "称呼" * 60,
                "personality": {"likes": ["喜好" * 20], "dislikes": ["讨厌" * 20]}}
        f = vf.fingerprint(item)
        body = vf.block()
        return (f["name"].startswith("名字") and len(f["name"]) <= 24 and len(f["self_call"]) <= 12 and len(f["call_user"]) <= 12
                and len(f["likes"][0]) <= 12 and len(f["dislikes"][0]) <= 12 and len(body) <= 220), f"name={len(f['name'])} self={len(f['self_call'])} call={len(f['call_user'])}"
    check("S5_12 超长角色字段在指纹阶段截断（name ≤24、自称/称呼 ≤12、喜恶 ≤12）", c12)

    # 反重复：造真实消息（10 条正常回复 + 1 条 deleted + 1 条 error）
    sid = "k677_ar"
    from app.memory import store
    store.create_session(sid)
    for i in range(10):
        store.save_message(sid, "assistant", f"历史回复{i}，带换行\n第二行内容很长很长很长很长很长很长很长很长很长很长很长很长")
        store.save_message(sid, "user", f"用户话{i}")
    del_id = store.save_message(sid, "assistant", "被删掉的回复")["message_id"]
    err_id = store.save_message(sid, "assistant", "错误的回复")["message_id"]
    with db._lock:
        conn.execute("UPDATE messages SET status='deleted' WHERE id=?", (del_id,))
        conn.execute("UPDATE messages SET status='error' WHERE id=?", (err_id,))
        conn.commit()

    def c13():
        got = ar.recent_replies(sid, 0)
        return len(got) == 1 and "历史回复9" in got[0], json.dumps(got, ensure_ascii=False)
    check("S5_13 recent_replies(n=0) 按边界夹到 1 条（不当作默认 5）", c13)

    def c14():
        got = ar.recent_replies(sid, True)
        return len(got) == 5, str(len(got))
    check("S5_14 recent_replies(n=True) 布尔非法值按默认 5 条处理", c14)

    def c15():
        got = ar.recent_replies(sid, "bad")
        got2 = ar.recent_replies(sid, -3)
        return len(got) == 5 and len(got2) == 1, f"{len(got)},{len(got2)}"
    check("S5_15 recent_replies 坏字符串回默认 5、负数夹 1", c15)

    def c16():
        got = ar.recent_replies(sid, 20)
        return (len(got) == 8 and all("\n" not in x and len(x) <= 48 for x in got)
                and "历史回复9" in got[0] and "被删掉" not in "".join(got) and "错误" not in "".join(got)), json.dumps(got, ensure_ascii=False)
    check("S5_16 recent_replies 上限 8/新→旧/去换行/≤48字/过滤删错", c16)

    def c17():
        empty = "k677_ar_empty_" + __import__("uuid").uuid4().hex[:6]
        store.create_session(empty)
        return ar.recent_replies(empty, 5) == [] and ar.block(empty) == "", str(ar.block(empty))
    check("S5_17 空会话 recent_replies=[] 且 block 为空串", c17)

    def c18():
        b = ar.block(sid, 3)
        return b.startswith("\n【别复读】") and "历史回复9" in b and "历史回复7" in b and "历史回复6" not in b, b[:160]
    check("S5_18 block 只含最近 3 条且带“别复读”说明", c18)

    def c19():
        a0 = dc.audit_reply("")
        an = dc.audit_reply(None)
        return a0["ok"] is False and a0["chars"] == 0 and an["ok"] is False and an["sentences"] == 0, json.dumps({"a0": a0, "an": an}, ensure_ascii=False)
    check("S5_19 audit_reply 空/None 安全判不通过", c19)

    def c20():
        t = "确实挺不容易的，你已经很努力了。" + "这句话只是用来把回复长度顶过一百六十字的填充内容，看看超过预算时不会再一票否决。" * 4
        a = dc.audit_reply(t)
        b = dc.audit_reply("嗯，今天先别想那些了。")
        return a["ok"] is False and "泛泛共情" in a["canned"] and a["over_chat_budget"] is True and b["ok"] is True and b["over_chat_budget"] is False, json.dumps({"a": a, "b": b}, ensure_ascii=False)
    check("S5_20 audit_reply 命中客服腔才不通过；超 160 字仅记 over_chat_budget 不否决", c20)


def main() -> int:
    run_group("S1", 20, s1)
    run_group("S2", 20, s2)
    run_group("S3", 20, s3)
    run_group("S4", 20, s4)
    run_group("S5", 20, s5)
    passed = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    groups = {}
    for x in RESULTS:
        g = x["name"][:2]
        groups.setdefault(g, [0, 0])
        groups[g][1] += 1
        if x["ok"]:
            groups[g][0] += 1
    out = {"suite": "k677_rounds", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed,
           "total": total, "groups": groups, "failed": [x["name"] for x in RESULTS if not x["ok"]],
           "items": RESULTS}
    out_path = Path(os.environ.get("K677_ROUNDS_OUT") or (ROOT / "eval" / "autonomy" / "k677_rounds.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK677 rounds: {passed}/{total} PASS | groups={groups}")
    print(f"OUT {out_path}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())