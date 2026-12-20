"""今日（2026-12-17）全部完善项逐项审计：行为/集成/静态契约 + 根因定位。

隔离临时库，不碰真实 data/deskpet.db。输出：
  eval/today_audit/runs/run_<timestamp>/report.json
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import shutil
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TZ8 = dt.timezone(dt.timedelta(hours=8))
AUDIT_FILES = [
    "app/persona/emotion_fsm.py", "app/persona/affect.py", "app/persona/character.py",
    "app/llm/prompt.py", "app/llm/reply.py", "app/core/context.py",
    "app/core/daily_note.py", "app/memory/mood_calendar.py", "app/memory/then_day.py",
    "app/core/music_listen.py", "app/core/report.py", "app/core/due_date.py",
    "app/core/interaction_notes.py", "app/tasks/proactive.py", "app/api/features.py",
    "app/api/memory.py", "app/memory/schema_v3.py", "app/memory/annotator.py",
    "app/memory/candidates.py", "app/core/lifecycle.py", "app/main.py", "web/memory.html",
    "web/shell.html", "web/diary.html", "web/report.html", "web/overlay.html",
    "web/sound_pan.js", "electron/app/main.js",
]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


@contextmanager
def temp_db(prefix: str):
    from app import config as config_mod
    from app import db
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = tmp / "deskpet.db"
        db._inited = False
        yield tmp
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir, config_mod.config.db_path = old_data, old_db
        db._inited = False
        shutil.rmtree(tmp, ignore_errors=True)


def _conn():
    from app import db
    return db.get_conn()


def _seed_msg(conn, mid, sid, seq, role, content, ms, origin="self"):
    conn.execute(
        "INSERT INTO messages(id, session_id, seq, role, content, time, status, origin) "
        "VALUES(?,?,?,?,?,?,'normal',?)", (mid, sid, seq, role, content, int(ms), origin))


def _seed_episode(conn, eid, sid, what, when_ms, status="active", facets=""):
    conn.execute(
        "INSERT INTO episodes(id, session_id, what, when_time, status, facets, created_at) "
        "VALUES(?,?,?,?,?,?,?)", (eid, sid, what, int(when_ms), status, facets, int(when_ms)))


def _seed_diary(conn, sid, day, title, text, created_ms):
    conn.execute(
        "INSERT OR REPLACE INTO diaries(session_id, day, title, text, created_at) VALUES(?,?,?,?,?)",
        (sid, day, title, text, int(created_ms)))


# ── 1. 情绪 2.0 线上主链路（今日核心修复）───────────────────────
def case_affect_live_llm_json():
    """主模型按指令返回 affect JSON → generate_reply 剥离正文并写状态机。"""
    from app.llm import reply as reply_mod
    from app.persona import affect
    from app.memory import store
    with temp_db("audit-aff1-"):
        store.create_session("s-aud")
        store.save_message("s-aud", "user", "今天被老板骂了，特别难受", client_msg_id="m-aud-1")
        old_chat = reply_mod.client.chat
        old_build = reply_mod.context_mod.build_messages
        seen = {}
        def fake_build(session_id, degraded=False, meta=None):
            return [{"role": "system", "content": "SYS"}, {"role": "user", "content": "u"}]
        def fake_chat(messages, max_tokens=512):
            seen["system"] = messages[0]["content"]
            return ('我在呢，先别急着否定自己。\n```json\n'
                    '{"affect":{"emotion":"low","intensity":0.82,"confidence":0.9,'
                    '"cause_span":"特别难受","valence":-0.7,"arousal":0.25,'
                    '"dominance":0.3,"shift":"normal","crisis":false}}\n```')
        reply_mod.context_mod.build_messages = fake_build
        reply_mod.client.chat = fake_chat
        try:
            res = reply_mod.generate_reply("s-aud", "今天被老板骂了，特别难受")
            st = affect.get_state(affect.DEFAULT_KEY)
            frag = affect.prompt_fragment(affect.DEFAULT_KEY)
            assert "【情绪标注" in seen.get("system", ""), "system 未追加标注指令"
            assert res.get("reply") == "我在呢，先别急着否定自己。", "可见正文未剥离 JSON: %r" % (res.get("reply"),)
            assert st.get("fsm", {}).get("target") == "low", "FSM 目标未更新: %r" % (st.get("fsm"),)
            assert "【本轮情绪提示" in frag and "低落" in frag, "提示词未生成: %r" % frag[:120]
            return {"reply": res["reply"], "fsm_state": st["fsm_state"], "target": st.get("fsm", {}).get("target"), "guide": st.get("emotion_guide", "")[:60], "intensity": st.get("fsm_intensity"),
                    "prompt_has_guide": "【本轮情绪提示" in frag,
                    "system_has_instruction": "【情绪标注" in seen.get("system", "")}
        finally:
            reply_mod.client.chat = old_chat
            reply_mod.context_mod.build_messages = old_build


def case_affect_live_local_fallback():
    """主模型不按格式输出 → 本地规则兜底仍写入状态机（链路不断）。"""
    from app.llm import reply as reply_mod
    from app.persona import affect
    from app.memory import store
    with temp_db("audit-aff2-"):
        store.create_session("s-aud2")
        store.save_message("s-aud2", "user", "我考上了，太开心了", client_msg_id="m-aud-2")
        old_chat = reply_mod.client.chat
        old_build = reply_mod.context_mod.build_messages
        reply_mod.context_mod.build_messages = lambda *a, **k: [{"role": "system", "content": "SYS"}, {"role": "user", "content": "u"}]
        reply_mod.client.chat = lambda messages, max_tokens=512: "真替你高兴，这一步你熬了很久。"
        try:
            res = reply_mod.generate_reply("s-aud2", "我考上了，太开心了")
            st = affect.get_state(affect.DEFAULT_KEY)
            assert res.get("reply") == "真替你高兴，这一步你熬了很久。"
            assert st.get("fsm", {}).get("target") in ("joy", "excited"), "本地兜底未更新: %r" % (st.get("fsm"),)
            return {"reply": res["reply"], "fsm_state": st["fsm_state"], "target": st.get("fsm", {}).get("target"), "intensity": st.get("fsm_intensity")}
        finally:
            reply_mod.client.chat = old_chat
            reply_mod.context_mod.build_messages = old_build


def case_affect_joke_reappraisal_live():
    """线上链路纯玩笑短语（无情绪关键词）也能触发反转快车道。"""
    from app.persona import affect
    with temp_db("audit-aff3-"):
        r1 = affect.apply_affect(affect.DEFAULT_KEY, {
            "emotion": "low", "intensity": 0.9, "confidence": 0.9, "valence": -0.6,
            "arousal": 0.3, "dominance": 0.3, "cause_span": "想哭",
            "relationship_delta": {}, "crisis": False, "shift": "normal",
        }, user_text="今天真的好难过，想哭")
        before = affect.get_state(affect.DEFAULT_KEY)["fsm_state"]
        r2 = affect.apply_local_text(affect.DEFAULT_KEY, "哎呀骗你的", "calm", 0.0)
        st = affect.get_state(affect.DEFAULT_KEY)
        conn = _conn()
        row = conn.execute("SELECT reason, from_state, to_state FROM emotion_transitions ORDER BY created_at DESC LIMIT 1").fetchone()
        assert r1.get("applied") and r2.get("applied"), "本地应用失败: %r / %r" % (r1, r2)
        assert before in ("low", "hurt"), "前置未进入低落: %r" % before
        assert st["fsm_state"] == "joy", "玩笑反转未到 joy: %r" % st["fsm_state"]
        assert row and row["reason"] == "reappraisal", "未走 reappraisal 快车道: %r" % (dict(row) if row else None)
        return {"before": before, "after": st["fsm_state"], "reason": row["reason"],
                "route": st.get("fsm", {}).get("route")}


# ── 2. 今日功能逐项 ───────────────────────────────────────────
def case_daily_note():
    from app.core import daily_note
    a = daily_note.daily_note("2026-12-17")
    b = daily_note.daily_note("2026-12-17")
    c = daily_note.daily_note("2026-12-18")
    assert a["ok"] and a["line"], "小签为空: %r" % a
    assert a["line"] == b["line"], "同一天不确定"
    assert a["line"] != c["line"] or a.get("ask") != c.get("ask"), "不同日期应变化"
    bad = False
    try:
        daily_note.daily_note("2026-13-40")
    except Exception:
        bad = True
    assert bad, "非法日期未报错"
    return {"day": a.get("day"), "line": a["line"], "ask": a.get("ask"), "next_line": c["line"]}


def case_mood_calendar():
    from app.memory import mood_calendar
    with temp_db("audit-mood-"):
        from app.memory import store
        store.create_session("s-mood")
        conn = _conn()
        t1 = int(dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ8).timestamp() * 1000)
        t2 = int(dt.datetime(2026, 12, 11, 12, 0, tzinfo=TZ8).timestamp() * 1000)
        _seed_msg(conn, "m-mood-1", "s-mood", 1, "user", "今天特别开心，太棒了", t1)
        _seed_msg(conn, "m-mood-2", "s-mood", 2, "user", "今天好难过，想哭", t2)
        _seed_msg(conn, "m-mood-3", "s-mood", 3, "assistant", "开心", t1 + 1000)
        _seed_diary(conn, "s-mood", "2026-12-10", "开心的一天", "正文", t1)
        conn.commit()
        cal = mood_calendar.calendar("2026-12")
        assert cal["month"] == "2026-12"
        assert cal["days"].get("2026-12-10", {}).get("mood") == "happy", "10日心情不对: %r" % cal["days"]
        assert cal["days"].get("2026-12-11", {}).get("mood") == "low", "11日心情不对: %r" % cal["days"]
        assert cal["diaries"].get("2026-12-10") == "开心的一天"
        assert "2026-12-10" not in cal["days"] or cal["days"]["2026-12-10"]["count"] == 1, "assistant 消息被算入"
        return {"days": cal["days"], "diaries": cal["diaries"]}



def case_mood_calendar_llm():
    """J6b：当天有主模型 affect_events 时优先用模型标注，能认出“我考上了”这类隐含开心。"""
    from app.memory import mood_calendar
    with temp_db("audit-mood-llm-"):
        from app.memory import store
        store.create_session("s-mood-llm")
        conn = _conn()
        t_llm = int(dt.datetime(2026, 12, 12, 18, 0, tzinfo=TZ8).timestamp() * 1000)
        t_rule = int(dt.datetime(2026, 12, 13, 12, 0, tzinfo=TZ8).timestamp() * 1000)
        # 12 日：原话没有情绪词（规则识别不到），但模型标了 joy
        _seed_msg(conn, "m-mood-llm-1", "s-mood-llm", 1, "user", "我考上了", t_llm)
        conn.execute(
            "INSERT INTO affect_events(id, session_id, message_id, trigger_text, emotion, intensity, "
            "confidence, source, crisis, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ae-mood-1", "s-mood-llm", "m-mood-llm-1", "我考上了", "joy", 0.9, 0.95, "llm", 0, t_llm),
        )
        # 同日再插一条低置信噪声（应忽略）与一条 calm（不应涂色覆盖）
        conn.execute(
            "INSERT INTO affect_events(id, session_id, message_id, trigger_text, emotion, intensity, "
            "confidence, source, crisis, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ae-mood-2", "s-mood-llm", "m-mood-llm-1", "我考上了", "low", 0.9, 0.40, "llm", 0, t_llm + 1000),
        )
        conn.execute(
            "INSERT INTO affect_events(id, session_id, message_id, trigger_text, emotion, intensity, "
            "confidence, source, crisis, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("ae-mood-3", "s-mood-llm", "m-mood-llm-1", "我考上了", "calm", 0.8, 0.95, "llm", 0, t_llm + 2000),
        )
        # 13 日：没有模型标注，仍退回规则关键词
        _seed_msg(conn, "m-mood-llm-2", "s-mood-llm", 2, "user", "今天好难过，想哭", t_rule)
        conn.commit()
        cal = mood_calendar.calendar("2026-12")
        d12 = cal["days"].get("2026-12-12", {})
        d13 = cal["days"].get("2026-12-13", {})
        assert d12.get("mood") == "happy" and d12.get("source") == "llm", "模型情绪未生效: %r" % cal["days"]
        assert d12.get("count") == 1, "低置信/calm 噪声被计入: %r" % d12
        assert d13.get("mood") == "low" and d13.get("source") == "rule", "规则兜底失效: %r" % cal["days"]
        return {"days": cal["days"]}


def case_then_day():
    from app.memory import then_day
    with temp_db("audit-then-"):
        from app.memory import store
        store.create_session("s-then")
        conn = _conn()
        t = int(dt.datetime(2025, 12, 17, 10, 0, tzinfo=TZ8).timestamp() * 1000)
        _seed_msg(conn, "m-then-1", "s-then", 1, "user", "去年今天我在准备考试", t)
        _seed_episode(conn, "e-then-1", "s-then", "去年今天搬家", t, "active")
        _seed_episode(conn, "e-then-2", "s-then", "被删掉的事", t, "archived")
        _seed_diary(conn, "s-then", "2025-12-17", "去年今日", "去年今天写了日记", t)
        conn.commit()
        out = then_day.then_today("2026-12-17", years=10)
        assert out["count"] == 1 and out["items"][0]["year"] == 2025, "往年今天条目不对: %r" % out
        it = out["items"][0]
        evs = [e["what"] for e in it["events"]]
        assert "去年今天搬家" in evs and "被删掉的事" not in evs, "事件过滤不对: %r" % evs
        assert it["diary"] and it["diary"]["title"] == "去年今日"
        assert any("准备考试" in q["text"] for q in it["quotes"])
        return {"count": out["count"], "year": it["year"], "events": evs, "diary": it["diary"]["title"]}


def case_due_date_and_proactive():
    from app.core import due_date
    from app.tasks import proactive
    base = dt.datetime(2026, 12, 17, 10, 0, tzinfo=TZ8)
    base_ms = int(base.timestamp() * 1000)
    cases = {
        "明天": "2026-12-18", "后天": "2026-12-19", "大后天": "2026-12-20",
        "12月20号": "2026-12-20", "2026年12月25日": "2026-12-25",
        "2026-12-01": "", "下周三": "",
    }
    got = {k: due_date.due_day_of(k, base_ms) for k in cases}
    assert got == cases, "日期识别不符: %r" % got
    with temp_db("audit-due-"):
        conn = _conn()
        tomorrow = dt.datetime(2026, 12, 18, 9, 0, tzinfo=TZ8)
        _seed_episode(conn, "e-due-1", "s-due", "明天上午去医院复查", base_ms, "active",
                      json.dumps({"due": "2026-12-18"}, ensure_ascii=False))
        _seed_episode(conn, "e-due-2", "s-due", "去年说的旧事", base_ms, "active",
                      json.dumps({"due": "2025-12-18"}, ensure_ascii=False))
        conn.commit()
        ev = proactive._due_event("s-due", base)
        assert ev and ev.get("due") == "2026-12-18" and "复查" in ev.get("what", ""), "_due_event 未命中: %r" % ev
        assert proactive.PROACTIVE_TEMPLATES["event_due"].format(what="复查")
        return {"date_cases": got, "due_event": ev, "template_ok": True}


def case_interaction_notes_and_context():
    from app.core import interaction_notes as notes
    from app.core import context as ctx_mod
    notes._EVENTS.clear() if hasattr(notes, "_EVENTS") else None
    with temp_db("audit-inotes-"):
        notes.record("pet", 2)
        snap = notes.snapshot()
        blk1 = notes.take_block()
        blk2 = notes.take_block()
        assert snap and snip_ok(snap), "互动快照为空: %r" % snap
        assert blk1 and "摸头×2" in blk1, "互动提示块不对: %r" % blk1
        assert blk2 == "", "take_block 未消费: %r" % blk2
        return {"snapshot": snap, "block": blk1}


def snip_ok(x):
    return bool(x)


def case_report():
    from app.core import report
    now = dt.datetime(2026, 12, 17, 15, 0, tzinfo=TZ8)
    with temp_db("audit-report-"):
        from app.memory import store
        store.create_session("s-rep")
        conn = _conn()
        base = int(dt.datetime(2026, 12, 16, 10, 0, tzinfo=TZ8).timestamp() * 1000)
        for i, (role, text) in enumerate([("user", "周二好累"), ("assistant", "辛苦了"),
                                          ("user", "周三加油"), ("assistant", "嗯嗯")], start=1):
            _seed_msg(conn, f"m-rep-{i}", "s-rep", i, role, text, base + i * 60000)
        _seed_episode(conn, "e-rep-1", "s-rep", "复盘上周项目", base, "active")
        _seed_diary(conn, "s-rep", "2026-12-16", "挺忙的一周", "日记正文", base)
        conn.commit()
        rp = report.build_report("week", 0, now=now)
        assert rp["ok"] and rp["period"] == "week"
        stats = {s["key"]: s["value"] for s in rp.get("stats") or []}
        assert stats.get("messages") == 4 and stats.get("chat_days", 0) >= 1, "统计不对: %r" % rp["stats"]
        assert stats.get("memories") == 1 and stats.get("diaries") == 1, "记忆/日记统计不对: %r" % stats
        assert any("挺忙的一周" in p or "挺忙" in p for p in rp["paragraphs"]), "日记标题未进周报"
        bad = False
        try:
            report.build_report("day", 0, now=now)
        except ValueError:
            bad = True
        assert bad, "非法周期未拒绝"
        rp_old = report.build_report("week", -1, now=now)
        assert not rp_old.get("stats"), "上一周应为空: %r" % rp_old.get("stats")
        return {"stats": stats, "n_paragraphs": len(rp["paragraphs"]), "title": rp.get("title")}


def case_music_listen():
    from app.core import music_listen as ml
    out = asyncio.run(ml.read_now(force=True))
    for k in ("ok", "supported", "has_session", "playing", "title", "artist", "app"):
        assert k in out, "字段缺失: %r" % out
    assert isinstance(out["ok"], bool) and isinstance(out["title"], str)
    bad = asyncio.run(ml.control("bogus"))
    assert bad.get("ok") is False and bad.get("error") == "bad_action", "非法控制动作未拒绝: %r" % bad
    tog = asyncio.run(ml.control("toggle"))
    for k in ("ok", "supported", "action", "performed", "has_session"):
        assert k in tog, "控制返回字段缺失: %r" % tog
    assert tog.get("action") == "toggle" and isinstance(tog.get("performed"), bool)
    return {"live": out, "bad_action": bad.get("error"), "toggle_no_session_ok": tog.get("ok"),
            "note": "真机当前无正在播放会话时验证空态与降级；控制真实生效另由 Edge 本机音频探针验证"}


def case_call_state():
    from app.api import features as f
    f._CALL.update({"active": False, "started_at": 0, "last_seen": 0, "session_id": ""})
    r0 = f._call_snapshot(1000)
    assert r0["ok"] and not r0["active"]
    now = int(time.time() * 1000)
    with f._CALL_LOCK:
        f._CALL.update({"active": True, "started_at": now - 2000, "last_seen": now, "session_id": "s-call"})
    r1 = f._call_snapshot(now)
    assert r1["active"] and r1["elapsed_ms"] >= 2000 and r1["session_id"] == "s-call"
    r2 = f._call_snapshot(now + f._CALL_TIMEOUT_MS + 1)
    assert not r2["active"] and r2["started_at"] == 0, "超时未自动结束: %r" % r2
    f._CALL.update({"active": False, "started_at": 0, "last_seen": 0, "session_id": ""})
    return {"before": r0, "active": r1, "expired": r2}


def case_sound_pan():
    """用 Node 跑 sound_pan.js 纯函数：左/中/右声像方向与限幅。"""
    import subprocess
    js = r'''
const fs=require('fs'), vm=require('vm');
const code=fs.readFileSync(process.argv[1],'utf8');
const sandbox={window:{addEventListener(){},screen:{availWidth:1920,width:1920,availLeft:0},outerWidth:400,screenX:0},Math,Number,isFinite};
vm.createContext(sandbox); vm.runInContext(code,sandbox);
const p=sandbox.window.DeskPetPan;
const out={left:p.panFor(0,400,1920,0),center:p.panFor(760,400,1920,0),right:p.panFor(1520,400,1920,0),small:p.panFor(700,400,1920,0),disabled:p.panFor(0,400,300,0)};
console.log(JSON.stringify(out));
'''
    cp = subprocess.run(["node", "-e", js, str(ROOT / "web" / "sound_pan.js")],
                        capture_output=True, text=True, encoding="utf-8")
    assert cp.returncode == 0, cp.stderr
    out = json.loads(cp.stdout.strip().splitlines()[-1])
    assert out["left"] < 0 and out["right"] > 0, "左右声像方向不对: %r" % out
    assert abs(out["center"]) <= 0.01, "居中不应偏: %r" % out
    assert abs(out["left"]) <= 0.55 and abs(out["right"]) <= 0.55, "超出限幅: %r" % out
    assert out["disabled"] == 0
    return out


def case_js_contracts():
    """前端接线契约（静态）+ JS 语法检查；无法替代真机视觉验收。"""
    import subprocess
    def has(rel, *needles):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        miss = [n for n in needles if n not in txt]
        assert not miss, f"{rel} 缺少: {miss}"
        return True
    contract = {
        "shell.html": has("web/shell.html", "PET_TEASE", "petTeaseTick", "/api/pet/daily-note",
                         "notePanel", "handleShellTalk", "/api/music/now", "/api/music/control",
                         "musicPrev", "musicToggle", "musicNext", "/api/call/state",
                         "talk_happy", "talk_sad", "talk_angry"),
        "diary.html": has("web/diary.html", "/api/memory/mood/calendar", "/api/memory/then"),
        "report.html": has("web/report.html", "/api/pet/report"),
        "overlay.html": has("web/overlay.html", "overlay"),
        "main.js": has("electron/app/main.js", "overlay"),
    }
    syntax = {}
    for rel in ("web/sound_pan.js", "electron/app/main.js"):
        cp = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True, encoding="utf-8")
        syntax[rel] = (cp.returncode == 0)
        assert cp.returncode == 0, f"{rel} 语法失败: {cp.stderr[:300]}"
    # 内联脚本语法检查（抽 <script> 块）
    html = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    import re
    blocks = re.findall(r"<script(?![^>]*\\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
    ok_blocks = 0
    for i, b in enumerate(blocks):
        if not b.strip():
            continue
        tmp = ROOT / "eval" / "_tmp_shell_audit.js"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(b, encoding="utf-8")
        cp = subprocess.run(["node", "--check", str(tmp)], capture_output=True, text=True, encoding="utf-8")
        try:
            tmp.unlink()
        except Exception:
            pass
        assert cp.returncode == 0, f"shell.html 内联脚本块 {i} 语法失败: {cp.stderr[:300]}"
        ok_blocks += 1
    return {"contract": contract, "syntax": syntax, "shell_inline_blocks_ok": ok_blocks}


def case_report_ui_filename():
    # I-6 周报：应只在设置里，不在主窗口导航（用户纠偏）
    shell = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    assert "/report.html" not in shell or "settings" in shell.lower(), "shell 仍出现周报入口?"
    # 主窗口顶栏不允许有「周报/一封信」入口
    for bad in ("navReport", "navLetter", "一封信"):
        assert bad not in shell, f"主窗口仍残留周报/信封入口: {bad}"
    return {"main_shell_report_entries": 0}


def case_memory_v3_status():
    """记忆 3.0 P0 隔离验证：跑通 schema + annotator 单测，但标注器无线上调用方 → 标记为隔离原型。"""
    from app.memory import schema_v3, annotator
    from app import db
    with temp_db("audit-mem3-"):
        conn = db.get_conn()
        c1 = schema_v3.ensure_schema(conn)
        c2 = schema_v3.ensure_schema(conn)
        assert c1 == c2, "ensure_schema 不幂等"
        payload = {"memories": [{"kind": "event", "text": "我明天要去医院复查", "evidence_quote": "明天去医院复查",
                                  "confidence": 0.9, "importance": 0.7, "sensitivity": "normal",
                                  "source_kind": "user_stated", "principal": "owner"}]}
        out = annotator.ingest_annotation(conn, session_id="s-m3", message_id="m-m3",
                                          user_text="我明天去医院复查", payload=payload)
        assert out.get("written_episodes"), "隔离标注未落库: %r" % out
        # 用 AST 静态扫描：annotator.ingest_annotation 在 app/ 下除定义外无调用方
        import ast
        callers = []
        for p in (ROOT / "app").rglob("*.py"):
            if p.name == "annotator.py":
                continue
            try:
                tree = ast.parse(p.read_text(encoding="utf-8-sig"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    if name == "ingest_annotation":
                        callers.append(str(p.relative_to(ROOT)))
        return {"ensure_schema_idempotent": True, "written_episodes": len(out["written_episodes"]),
                "online_callers": callers, "wired": bool(callers),
                "verdict": "隔离验证通过但未接线上主链路" if not callers else "已接线"}



def case_annotator_runner_online():
    """M3b：线上标注器调度/合并/落库；规则同消息事件去重；边界不被吞；模型失败 fail-open。"""
    from app.memory import annotator_runner, annotator
    from app.llm import client
    from app.memory import store
    from app import db
    calls = []

    def fake_llm(messages, **kw):
        calls.append(messages)
        return ('```json\n{"memories":['
                '{"kind":"profile","text":"我叫林小满","evidence_quote":"我叫林小满",'
                '"source_kind":"user_stated","principal":"owner","confidence":0.95,"importance":4,'
                '"payload":{"category":"identity","facet":"name"}},'
                '{"kind":"event","text":"我明天去医院复查","evidence_quote":"我明天去医院复查",'
                '"source_kind":"user_stated","principal":"owner","confidence":0.9,"importance":4},'
                '{"kind":"boundary","text":"永远别提前任","evidence_quote":"以后永远别提我前任",'
                '"source_kind":"user_stated","principal":"owner","confidence":0.95,"importance":5}]}\n```')

    with temp_db("audit-ann-run-"):
        store.create_session("s-ann")
        conn = _conn()
        old = client.audit_chat
        client.audit_chat = fake_llm
        try:
            assert annotator_runner.schedule("s-ann", "m-ann-1", "我叫林小满", delay=60) is True
            assert annotator_runner.schedule("s-ann", "m-ann-2", "我明天去医院复查。以后永远别提我前任", delay=60) is True
            assert annotator_runner.pending_count() == 2
            out = annotator_runner.flush_session("s-ann")
        finally:
            client.audit_chat = old
        assert out.get("ok") and len(calls) == 1, "20秒合并应只调一次模型: %r calls=%d" % (out, len(calls))
        name_row = conn.execute("SELECT value FROM user_profile WHERE category='identity' AND facet='name' AND status='active'").fetchone()
        assert name_row and name_row["value"] == "我叫林小满", "画像未落库: %r" % (name_row and dict(name_row))
        eps = [dict(r) for r in conn.execute("SELECT what, state, source_ids FROM episodes WHERE status='active'").fetchall()]
        assert any(e["state"] == "boundary" and "前任" in e["what"] for e in eps), "边界未落库: %r" % eps
        assert any("复查" in e["what"] for e in eps), "事件未落库: %r" % eps

        # 规则路径已为同消息立过普通事件时，标注器不再重复立事件；但边界仍可写
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, "
            "created_at, facets, confidence, state, hits, source_kind, principal) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("legacy-e1", "s-ann", "user", 1, "旧规则事件", "m-ann-3", 0.8, "", 1, "", 0.9, "normal", 0, "user_stated", "owner"),
        )
        conn.commit()
        r = annotator.ingest_annotation(
            conn, session_id="s-ann", message_id="m-ann-3",
            user_text="明天去复查。以后别问我工资了",
            payload={"memories": [
                {"kind": "event", "text": "我明天去复查", "evidence_quote": "明天去复查",
                 "source_kind": "user_stated", "principal": "owner", "confidence": 0.9, "importance": 4},
                {"kind": "boundary", "text": "永远别问我工资", "evidence_quote": "以后别问我工资了",
                 "source_kind": "user_stated", "principal": "owner", "confidence": 0.95, "importance": 5},
            ]},
        )
        assert r.get("duplicates"), "同消息普通事件应去重: %r" % r
        assert r.get("written_episodes"), "同消息边界不应被去重吞掉: %r" % r

        # 模型失败/坏 JSON → fail-open，不抛异常、不阻塞规则路径
        def bad_llm(messages, **kw):
            raise RuntimeError("no key")
        old = client.audit_chat
        client.audit_chat = bad_llm
        try:
            annotator_runner.schedule("s-ann", "m-ann-4", "我下周三去上海出差", delay=60)
            out_bad = annotator_runner.flush_session("s-ann")
        finally:
            client.audit_chat = old
        assert out_bad.get("ok") is False and "error" in str(out_bad.get("reason")), "失败未降级: %r" % out_bad
        assert annotator_runner.pending_count() == 0
        return {"model_calls_for_two_msgs": len(calls), "written": out.get("written"),
                "events": [e["what"] for e in eps], "bad_out": out_bad.get("reason")}



def case_candidate_expiry():
    """M3c：超过 30 天的待确认候选自动过期；新候选与隔离区不受影响。"""
    from app.memory import candidates
    from app import db
    with temp_db("audit-cand-exp-"):
        conn = _conn()
        now = 1_800_000_000_000
        old_ts = now - 31 * 86400 * 1000
        new_ts = now - 5 * 86400 * 1000
        conn.execute(
            "INSERT INTO memory_candidates(id, session_id, kind, text, confidence, importance, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", ("c-old", "s", "profile", "旧待定", 0.6, 3, "pending", old_ts))
        conn.execute(
            "INSERT INTO memory_candidates(id, session_id, kind, text, confidence, importance, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", ("c-new", "s", "profile", "新待定", 0.6, 3, "pending", new_ts))
        conn.execute(
            "INSERT INTO memory_candidates(id, session_id, kind, text, confidence, importance, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", ("c-quar", "s", "profile", "隔离项", 0.5, 3, "quarantined", old_ts))
        conn.commit()
        out = candidates.expire_stale_candidates(conn, now, days=30)
        st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM memory_candidates").fetchall()}
        assert out.get("expired") == 1 and st["c-old"] == "expired", "过期失败: %r %r" % (out, st)
        assert st["c-new"] == "pending" and st["c-quar"] == "quarantined", "误伤新候选/隔离区: %r" % st
        return {"expired": out["expired"], "statuses": st}



def case_memory_v3_inject():
    """M3d：build_messages 默认走 policy.build_injection；owner 事实进块，model_inferred 被挡；写 injection_audit。"""
    from app.core import context
    from app import db
    with temp_db("audit-m3d-"):
        conn = _conn()
        conn.execute(
            "INSERT INTO sessions(id, created_at, last_active_at) VALUES(?,?,?)",
            ("s-m3d", 1800000000000, 1800000000000))
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, time, status, origin) "
            "VALUES(?,?,?,?,?,?,'normal','self')",
            ("m-m3d", "s-m3d", 1, "user", "我家猫叫什么名字", 1800000000000))
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, salience, confidence, status, "
            "source_kind, principal, state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-owner", "s-m3d", "owner", 1800000000000, "我养了一只猫叫团子", 0.9, 0.95, "active",
             "user_stated", "owner", "normal", 1800000000000))
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, salience, confidence, status, "
            "source_kind, principal, state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-model", "s-m3d", "owner", 1800000000000, "他可能养了一只猫叫团子", 0.9, 0.95, "active",
             "model_inferred", "owner", "normal", 1800000000000))
        conn.commit()
        meta = {}
        from app.memory import experience as _exp
        _old_pub = _exp.public_info_for_query
        _exp.public_info_for_query = lambda *a, **k: ("", "")
        _old_web = context._webinfo_block
        context._webinfo_block = lambda *a, **k: ("", "")
        try:
            msgs = context.build_messages("s-m3d", meta=meta)
        finally:
            _exp.public_info_for_query = _old_pub
            context._webinfo_block = _old_web
        sys_text = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "system")
        assert "我养了一只猫叫团子" in sys_text, "owner 事实未注入"
        assert "他可能养了一只猫叫团子" not in sys_text, "模型推断绕过策略注入了"
        assert meta.get("memory_v3_audit_id"), "未写 memory_v3_audit_id"
        row = conn.execute("SELECT * FROM injection_audit WHERE id=?", (meta["memory_v3_audit_id"],)).fetchone()
        assert row is not None, "injection_audit 未落库"
        ids = __import__("json").loads(row["memory_ids_json"] or "[]")
        assert "ep-owner" in ids and "ep-model" not in ids, "审计 memory_ids 不对: %r" % ids
        return {"injected": ids, "audit": True}



def case_candidate_resolve():
    """M3e：用户确认候选→profile 落生效画像并记版本；拒绝→rejected；缺 facet 不允许直接确认。"""
    from app.memory import candidates
    with temp_db("audit-cand-res-"):
        conn = _conn()
        a = candidates.add_candidate(
            conn, kind="profile", text="我住在合肥", evidence_quote="我住在合肥",
            confidence=0.7, principal="owner", is_inference=False,
            payload={"category": "A2", "facet": "常驻地", "value": "合肥"})
        b = candidates.add_candidate(
            conn, kind="profile", text="我喜欢猫", evidence_quote="我喜欢猫",
            confidence=0.7, principal="owner", is_inference=False,
            payload={"category": "D1", "facet": "爱好", "value": "猫"})
        c = candidates.add_candidate(
            conn, kind="profile", text="没 facet 的画像", confidence=0.7,
            payload={"category": "A2", "value": "x"})
        conn.commit()
        ra = candidates.resolve_candidate(conn, a["id"], "approve")
        assert ra.get("ok") and ra.get("status") == "approved", ra
        prof = conn.execute("SELECT value, status FROM user_profile WHERE category='A2' AND facet='常驻地'").fetchone()
        assert prof and prof["value"] == "合肥" and prof["status"] == "active", "确认后未生效: %r" % (dict(prof) if prof else None)
        rb = candidates.resolve_candidate(conn, b["id"], "reject")
        assert rb.get("ok") and rb.get("status") == "rejected", rb
        rc = candidates.resolve_candidate(conn, c["id"], "approve")
        assert (not rc.get("ok")) and rc.get("reason") == "profile_needs_facet", rc
        st = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM memory_candidates").fetchall()}
        assert st[a["id"]] == "approved" and st[b["id"]] == "rejected" and st[c["id"]] == "pending", st
        return {"statuses": st}



def case_candidate_materialize():
    """M3g：确认候选真的落记忆（画像/情节/承诺），旧嵌套 payload 兼容，缺 facet 可补填。"""
    from app.memory import annotator, candidates
    with temp_db("audit-cand-mat-"):
        conn = _conn()
        user_text = "我平时喜欢喝拿铁"
        payload = {"memories": [{
            "kind": "profile", "text": "我平时喜欢喝拿铁", "evidence_quote": user_text,
            "source_kind": "user_stated", "principal": "owner", "confidence": 0.7,
            "importance": 3, "payload": {"category": "D1", "facet": "喜欢的饮品", "value": "拿铁"},
        }]}
        r = annotator.ingest_annotation(conn, session_id="s-cand", message_id="m-cand",
                                        user_text=user_text, payload=payload)
        assert r.get("candidates"), "低置信画像未进候选: %r" % r
        cid = r["candidates"][0]
        row = conn.execute("SELECT payload FROM memory_candidates WHERE id=?", (cid,)).fetchone()
        assert json.loads(row["payload"]).get("facet") == "喜欢的饮品", "候选顶层缺 facet: %s" % row["payload"]
        out = candidates.resolve_candidate(conn, cid, "approve")
        assert out.get("ok") and out.get("materialized_kind") == "profile", out
        prof = conn.execute("SELECT value FROM user_profile WHERE status='active' AND facet='喜欢的饮品'").fetchone()
        assert prof and prof["value"] == "拿铁", "确认后画像未生效"

        # 旧库候选：facet 只存在于 payload.raw.payload，也能点确认生效
        legacy = candidates.add_candidate(
            conn, kind="preference", text="美式咖啡", evidence_quote="喝美式",
            confidence=0.7, principal="owner", is_inference=False,
            payload={"reason": "profile_needs_facet", "raw": {"payload": {
                "category": "D1", "facet": "喜欢的饮品", "value": "美式"}}})
        lo = candidates.resolve_candidate(conn, legacy["id"], "approve")
        assert lo.get("ok"), "旧嵌套 payload 候选确认失败: %r" % lo

        # 模型没给 facet：直接确认应被挡住；用户补标签后可落生效画像
        p2 = {"memories": [{
            "kind": "profile", "text": "我喜欢安静", "evidence_quote": "我喜欢安静",
            "source_kind": "user_stated", "principal": "owner", "confidence": 0.9, "importance": 3,
        }]}
        r2 = annotator.ingest_annotation(conn, session_id="s-cand2", message_id="m-cand2",
                                         user_text="我喜欢安静", payload=p2)
        assert r2.get("candidates"), "缺 facet 画像未进候选"
        cid2 = r2["candidates"][0]
        no = candidates.resolve_candidate(conn, cid2, "approve")
        assert not no.get("ok") and no.get("reason") == "profile_needs_facet", no
        yes = candidates.resolve_candidate(conn, cid2, "approve", facet="性格倾向")
        assert yes.get("ok"), yes
        prof2 = conn.execute("SELECT value FROM user_profile WHERE status='active' AND facet='性格倾向'").fetchone()
        assert prof2 and prof2["value"] == "安静", "补 facet 后未生效: %r" % (dict(prof2) if prof2 else None)

        # 事件/未决候选：确认后真正写入 episodes，而不是只把候选状态改成 approved
        ev = candidates.add_candidate(
            conn, kind="event", text="我下周三面试", evidence_quote="下周三面试",
            confidence=0.6, importance=4, principal="owner", is_inference=False,
            payload={"reason": "low_confidence"})
        eo = candidates.resolve_candidate(conn, ev["id"], "approve")
        assert eo.get("ok") and eo.get("materialized_kind") == "episode", eo
        ep = conn.execute("SELECT what, source_kind, principal FROM episodes WHERE id=?", (eo["materialized_id"],)).fetchone()
        assert ep and ep["what"] == "我下周三面试" and ep["source_kind"] == "user_confirmed", dict(ep) if ep else None

        # 承诺候选：确认后写入承诺表 + promise 情节
        cm = candidates.add_candidate(
            conn, kind="commitment", text="周末提醒我去体检", evidence_quote="周末提醒我",
            confidence=0.6, importance=4, principal="owner", is_inference=False,
            payload={"reason": "commitment_not_explicit"})
        co = candidates.resolve_candidate(conn, cm["id"], "approve")
        assert co.get("ok") and co.get("commitment_id"), co
        crow = conn.execute("SELECT status, text FROM commitments WHERE id=?", (co["commitment_id"],)).fetchone()
        assert crow and crow["status"] == "open", "确认承诺候选未写入承诺表"

        html = (ROOT / "web" / "memory.html").read_text(encoding="utf-8")
        assert "needs_facet" in html and "facet-in" in html and "facet: facet" in html, "确认页缺补填 facet 入口"
        api_src = (ROOT / "app" / "api" / "memory.py").read_text(encoding="utf-8")
        assert "needs_facet" in api_src and "profile_needs_facet" in api_src, "候选接口未返回/解释 facet 状态"
        return {"profile": prof["value"], "legacy": lo.get("status"), "episode": eo.get("materialized_id"),
                "commitment": co.get("commitment_id")}


def case_shutdown_flush_annotations():
    """M3h：退出前把 20 秒合并窗口里的待标注消息冲掉，不随进程退出丢失。"""
    from app.memory import annotator_runner
    from app.core import lifecycle
    called = []
    old_proc = annotator_runner._process_batch
    with annotator_runner._LOCK:
        old_pending = dict(annotator_runner._PENDING)
        old_timers = dict(annotator_runner._TIMERS)
        annotator_runner._PENDING.clear()
        annotator_runner._TIMERS.clear()
        annotator_runner._PENDING["s-quit"] = [
            {"message_id": "m-quit", "text": "我下周三面试", "at": 0}]
    try:
        def fake_proc(session_id, items):
            called.append((session_id, len(items)))
            return {"ok": True, "written": 1}
        annotator_runner._process_batch = fake_proc
        out = lifecycle.flush_pending_annotations(timeout=1.5)
        assert out.get("pending") == 1 and out.get("flushed") is True, out
        assert called == [("s-quit", 1)], "待标注消息未被处理: %r" % called
        assert annotator_runner.pending_count() == 0, "退出冲刷后待标注队列未清空"
    finally:
        annotator_runner._process_batch = old_proc
        with annotator_runner._LOCK:
            annotator_runner._PENDING.clear()
            annotator_runner._PENDING.update(old_pending)
            annotator_runner._TIMERS.update(old_timers)
    lc_src = (ROOT / "app" / "core" / "lifecycle.py").read_text(encoding="utf-8")
    mn_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    assert "flush_pending_annotations()" in lc_src.split("def exit_now", 1)[-1], "exit_now 未接退出冲刷"
    assert "flush_pending_annotations()" in mn_src, "lifespan 停机未接退出冲刷"
    return {"pending": out.get("pending"), "flushed": out.get("flushed"), "called": called}


def case_memory_emotion_link():
    """M3f：情绪系统标注的情绪快照写进情节记忆；旧规则事件也能补情绪；策略检索按当前情绪加权。"""
    from app.memory import annotator_runner, annotator, policy
    from app.memory import store
    from app import db
    with temp_db("audit-emo-mem-"):
        store.create_session("s-emo")
        conn = _conn()
        conn.execute(
            "INSERT INTO affect_events(id, session_id, message_id, emotion, intensity, valence, arousal, "
            "cause_span, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("ae-1", "s-emo", "m-emo-1", "low", 0.85, -0.6, 0.5, "被主管骂", 1800000000000))
        conn.commit()
        fake = lambda msgs, **kw: ('{"memories":[{"kind":"event","text":"我被主管骂了很难受",'
                                   '"evidence_quote":"被主管骂了很难受","source_kind":"user_stated",'
                                   '"principal":"owner","confidence":0.9,"importance":4}]}')
        out = annotator_runner._process_batch(
            "s-emo", [{"message_id": "m-emo-1", "text": "我今天被主管骂了很难受"}], llm_call=fake)
        assert out.get("ok"), out
        ep = conn.execute("SELECT emotion, emotion_intensity FROM episodes WHERE source_ids='m-emo-1'").fetchone()
        assert ep and ep["emotion"] == "low" and abs(float(ep["emotion_intensity"]) - 0.85) < 0.01,             "情节未写入情绪快照: %r" % (dict(ep) if ep else None)
        # 规则路径先建的事件（emotion 空）也能被标注补齐
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, created_at, "
            "facets, confidence, state, hits, source_kind, principal, emotion) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("legacy-emo", "s-emo", "user", 1800000000000, "我最近有点焦虑", "m-emo-2", 0.8, "", 1800000000000,
             "", 0.9, "normal", 0, "user_stated", "owner", ""))
        annotator.ingest_annotation(
            conn, session_id="s-emo", message_id="m-emo-2", user_text="我最近有点焦虑",
            payload={"memories": [{"kind": "event", "text": "我最近有点焦虑", "evidence_quote": "我最近有点焦虑",
                                   "source_kind": "user_stated", "principal": "owner", "confidence": 0.9, "importance": 3}]},
            affect_hint={"emotion": "anxious", "intensity": 0.7, "valence": -0.3, "arousal": 0.6})
        ep2 = conn.execute("SELECT emotion, emotion_intensity FROM episodes WHERE id='legacy-emo'").fetchone()
        assert ep2 and ep2["emotion"] == "anxious", "旧事件未补情绪: %r" % (dict(ep2) if ep2 else None)
        # 策略层：当前主导情绪 low 时，同样相关的情节里 low 的分数应更高
        conn.execute("INSERT OR REPLACE INTO affect_state(id, emotions_json, updated_at) VALUES('default', ?, ?)",
                     ('{"low": 0.82, "joy": 0.1}', 1800000000000))
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, salience, confidence, status, state, "
            "source_kind, principal, emotion, emotion_intensity, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-low", "s-emo", "owner", 1800000000000, "主管批评我让我很难过", 0.8, 0.9, "active", "normal",
             "user_stated", "owner", "low", 0.9, 1800000000000))
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, salience, confidence, status, state, "
            "source_kind, principal, emotion, emotion_intensity, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("ep-joy", "s-emo", "owner", 1800000000000, "主管表扬我让我很开心", 0.8, 0.9, "active", "normal",
             "user_stated", "owner", "joy", 0.9, 1800000000000))
        conn.commit()
        inj = policy.build_injection(conn, session_id="s-emo", query="主管批评我", message_id="m-q")
        by_id = {x["id"]: x for x in inj["injected"]}
        assert "ep-low" in by_id and by_id["ep-low"]["scores"]["emotion_match"] == 1.0,             "情绪匹配未生效: %r" % inj["injected"]
        if "ep-joy" in by_id:
            assert by_id["ep-low"]["scores"]["score"] >= by_id["ep-joy"]["scores"]["score"], "情绪加权未体现"
        return {"episode_emotion": ep["emotion"], "matched": by_id["ep-low"]["scores"]["emotion_match"]}


def case_emotion_character_static():
    from app.llm import prompt as prompt_mod
    from app.persona import character
    out = {}
    for mode in ("witty", "silly", "spicy"):
        k = character.kernel(mode)
        out[mode] = len(k or "")
    assert out["witty"] > 20 and out["silly"] > 20 and out["spicy"] > 20, "角色内核为空: %r" % out
    # prompt 使用 character 接线
    src = (ROOT / "app" / "llm" / "prompt.py").read_text(encoding="utf-8")
    assert "character" in src and "kernel" in src and "tail" in src, "prompt.py 未接角色内核"
    return out


def case_mainline_wiring_scan():
    """静态扫描：所有今日功能是否在 app/ 有真实调用方（不是只写函数不接线）。"""
    targets = {
        "daily_note.daily_note": ("app/api/features.py", "daily_note"),
        "mood_calendar.calendar": ("app/api/memory.py", "mood_calendar"),
        "then_day.then_today": ("app/api/memory.py", "then_day"),
        "music_listen.read_now": ("app/api/features.py", "read_now"),
        "music_listen.control": ("app/api/features.py", "music_listen.control"),
        "report.build_report": ("app/api/features.py", "build_report"),
        "proactive._due_event": ("app/tasks/proactive.py", "_due_event"),
        "interaction_notes.take_block": ("app/core/context.py", "take_block"),
        "affect.apply_reply": ("app/llm/reply.py", "apply_reply"),
        "affect.apply_local_text": ("app/llm/reply.py", "apply_local_text"),
        "character.kernel": ("app/llm/prompt.py", "kernel"),
    }
    res = {}
    for name, (rel, needle) in targets.items():
        txt = (ROOT / rel).read_text(encoding="utf-8")
        res[name] = needle in txt
        assert res[name], f"{name} 未在 {rel} 接线"
    return res


CASES = [
    ("A01", "情绪2.0 线上LLM标注→剥离JSON→状态机→提示词", case_affect_live_llm_json),
    ("A02", "情绪2.0 主模型不输出格式时本地兜底", case_affect_live_local_fallback),
    ("A03", "玩笑反转快车道（线上本地兜底路径）", case_affect_joke_reappraisal_live),
    ("J8", "今日小签确定性/差异性/非法输入", case_daily_note),
    ("J6", "心情日历聚合/日记/排除助手消息", case_mood_calendar),
    ("J6b", "心情日历优先用大模型情绪标注（隐含情绪）", case_mood_calendar_llm),
    ("J7", "往年今天事件/日记/原话/归档过滤", case_then_day),
    ("I7", "日期识别与事件到期提醒命中", case_due_date_and_proactive),
    ("J3", "互动记录写入→上下文块→一次性消费", case_interaction_notes_and_context),
    ("I6", "周报统计/隐私/空周/非法周期", case_report),
    ("J4", "听歌陪伴读取与控制契约（本机空态+字段+非法动作拒绝）", case_music_listen),
    ("CALL", "手机通话态胶囊状态/超时自动结束", case_call_state),
    ("I8", "声音方位声像纯函数（Node）", case_sound_pan),
    ("UI", "前端接线契约 + JS 语法检查", case_js_contracts),
    ("I6b", "周报只进设置、主窗口无信封入口", case_report_ui_filename),
    ("M3", "记忆3.0 P0 隔离验证 + 线上调用方扫描", case_memory_v3_status),
    ("M3b", "记忆3.0 线上标注器：20秒合并→校验落库→失败降级", case_annotator_runner_online),
    ("M3c", "候选记忆30天自过期（等待室自维护）", case_candidate_expiry),
    ("M3d", "记忆3.0 策略注入接入上下文主路径（隔离模型推断+写审计）", case_memory_v3_inject),
    ("M3e", "候选记忆确认/拒绝闭环（带 facet 落生效画像）", case_candidate_resolve),
    ("M3g", "候选确认真正落记忆（画像/旧嵌套/补facet/情节/承诺）", case_candidate_materialize),
    ("M3h", "退出前冲刷待标注记忆（lifespan + exit_now 路径）", case_shutdown_flush_annotations),
    ("M3f", "情绪×记忆联动：情节写入情绪快照 + 当前情绪影响召回排序", case_memory_emotion_link),
    ("CHAR", "角色性格内核与 prompt 接线", case_emotion_character_static),
    ("WIRE", "今日功能主链路接线静态扫描", case_mainline_wiring_scan),
]


def main() -> int:
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = ROOT / "eval" / "today_audit" / "runs" / f"run_{ts}"
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    t0 = time.time()
    for cid, name, fn in CASES:
        st = time.time()
        try:
            detail = fn()
            results.append({"id": cid, "name": name, "status": "PASS", "ms": int((time.time() - st) * 1000),
                            "detail": detail})
            print(f"[PASS] {cid} {name}")
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc()
            results.append({"id": cid, "name": name, "status": "FAIL", "ms": int((time.time() - st) * 1000),
                            "error": str(e), "trace": tb[-1500:]})
            print(f"[FAIL] {cid} {name}: {e}")
    passed = sum(1 for r in results if r["status"] == "PASS")
    report = {
        "ok": passed == len(results),
        "run": outdir.name,
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "passed": passed, "total": len(results),
        "results": results,
        "code_sha256": {rel: sha(ROOT / rel) for rel in AUDIT_FILES if (ROOT / rel).exists()},
    }
    (outdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(results)} PASS -> {outdir / 'report.json'}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
