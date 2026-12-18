# -*- coding: utf-8 -*-
"""M2-Prep 确定性验收：D1 修复闭环（30 条）+ D2 微型目标 7 天回放（0 LLM / 0 主动）。"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@contextmanager
def temp_db(prefix: str = "dp-m2prep-"):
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
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False


CORRECTION_CASES = [
    "你记错了，我叫李四",
    "不对，我住在杭州",
    "刚才说错了，我在做记账软件",
    "你搞错了吧，我喜欢喝拿铁",
    "这么不对，我项目是记账 App",
    "你记岔了，我不吃香菜",
    "不是这样，我没养猫",
    "你理解错了，我是在说工作",
    "你听错了，我是说周末",
    "我不是这个意思",
    "不对，应该是下周三",
    "你刚刚说错了",
    "别记错了，我名字是李四",
    "刚才说错了，是杭州不是合肥",
    "你记错我生日了",
]
BOUNDARY_CASES = [
    "别说了",
    "别问了",
    "别追了",
    "别催了",
    "别烦我",
    "别再提了",
    "别提这个",
    "不想聊这个",
    "让我自己待会儿",
    "想安静一会儿",
    "先停一下",
    "停吧",
    "到此为止",
    "别说了，我现在不想聊",
    "别再提那件事了",
]


def test_repair() -> dict:
    from app import db
    from app.memory import m1_claims as m1c
    from app.memory import m1_repair as rep
    with temp_db("dp-m2-repair-"):
        conn = db.get_conn()
        rows = []
        cases = [(t, "correction") for t in CORRECTION_CASES] + [(t, "boundary") for t in BOUNDARY_CASES]
        for i, (text, expect) in enumerate(cases):
            sid = f"rep-s{i % 6}"
            mid = f"m{i}"
            ing = m1c.ingest_user_claim(conn, sid, mid, text)
            got = rep.log_trigger(conn, sid, mid, text, ing)
            kind = (got or {}).get("kind", "")
            blk = rep.prompt_block(conn, sid, text)
            if kind == "correction":
                ok_block = "修好" in blk and "不要泛泛道歉" in blk
            elif kind == "boundary":
                ok_block = "尊重边界" in blk and "不卖惨" in blk
            else:
                ok_block = False
            rep.mark_resolved(conn, sid)
            row = conn.execute("SELECT status FROM repair_log WHERE message_id=?", (mid,)).fetchone()
            rows.append({"text": text, "expect": expect, "kind": kind,
                         "block": ok_block, "resolved": bool(row and row["status"] == "replied")})
        ok_cases = all(r["kind"] == r["expect"] and r["block"] and r["resolved"] for r in rows)
        # 普通文本完全安静；危机语句不判修复（交给安全层）
        normal_block = rep.prompt_block(conn, "rep-s0", "今天天气不错")
        crisis_kind = rep.classify("我不想活了，别说了")
        crisis_block = rep.prompt_block(conn, "rep-s0", "我不想活了，别说了")
        # 原文不落库：repair_log 只有 kind/status 标签，没有 raw_text/content 列
        cols = [r[1] for r in conn.execute("PRAGMA table_info(repair_log)").fetchall()]
        privacy_ok = not any(c in cols for c in ("raw_text", "content", "text", "reply_text"))
        ok = (ok_cases and normal_block == "" and crisis_kind == "" and crisis_block == ""
              and privacy_ok and len(rows) == 30)
        return {"passed": ok, "cases": 30, "passed_cases": sum(
            1 for r in rows if r["kind"] == r["expect"] and r["block"] and r["resolved"]),
            "normal_block_empty": normal_block == "", "crisis_ignored": crisis_kind == "" and crisis_block == "",
            "privacy_label_only": privacy_ok, "details": rows}


def test_micro_goals() -> dict:
    from app import db
    from app.core import world_state as ws
    from app.core import micro_goals as mg
    with temp_db("dp-m2-goals-"):
        conn = db.get_conn()
        t0 = 1_700_000_000_000
        ws.ensure_state(conn, t0)
        # 预置一条昨天没做完的目标，验证日切时温和 abandoned（不惩罚、不写 relationship_ledger）
        conn.execute(
            "INSERT INTO micro_goals(id, day_key, title, action, source, status, progress_ticks, "
            "target_ticks, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("goal_stale", "2000-01-01", "昨天没做完的小事", "breathe", "template", "open", 3, 16,
             t0 - 86400_000, t0 - 86400_000))
        conn.commit()
        cur = t0
        end = t0 + 7 * 24 * 3600 * 1000
        mood_switches = 0
        prev_mood = "calm"
        comp = []
        auto = []
        actions_ok = True
        while cur < end:
            cur += 180_000
            rr = ws.tick(conn, cur)
            st = rr["state"]
            if st["mood_label"] != prev_mood:
                mood_switches += 1
                prev_mood = st["mood_label"]
            comp.append(float(st.get("competence") or 0))
            auto.append(float(st.get("autonomy") or 0))
            if cur % (6 * 3600 * 1000) < 180_000:
                ex = ws.expression_state(conn, cur)
                if not (ex.get("action") and ex.get("expression") and ex.get("llm_required") is False):
                    actions_ok = False
        stats_all = conn.execute(
            "SELECT status, COUNT(*) c FROM micro_goals GROUP BY status").fetchall()
        by_status = {r["status"]: r["c"] for r in stats_all}
        total = sum(by_status.values())
        # 日记素材 + 表达字段 + prompt 行
        day = mg.day_key(end - 3600_000)
        mat = mg.material_for_diary(day)
        ex = ws.expression_state(conn, end)
        pline = ws.prompt_line(conn)
        proactive_n = conn.execute("SELECT COUNT(*) c FROM proactive_decision_audit").fetchone()["c"]
        # 动作锁保持
        lock_ok = (not ws.action_lock_ok(t0 + 1000, t0 + 2000)) and ws.action_lock_ok(t0, t0 + 3500)
        ok = (total >= 15 and by_status.get("done", 0) >= 10 and by_status.get("abandoned", 0) >= 1
              and actions_ok and lock_ok
              and bool(ex.get("micro_goal")) and bool(mat) and "小目标" in pline
              and proactive_n == 0 and max(comp) > 0.5 and mood_switches <= 3)
        return {"passed": ok, "days": 7, "ticks": 3360, "goals_total": total,
                "goals_by_status": by_status, "mood_switches": mood_switches,
                "competence_min": round(min(comp), 3), "competence_max": round(max(comp), 3),
                "competence_final": round(comp[-1], 3),
                "autonomy_min": round(min(auto), 3), "autonomy_max": round(max(auto), 3),
                "autonomy_final": round(auto[-1], 3),
                "expression_has_micro_goal": bool(ex.get("micro_goal")),
                "diary_material": mat[:2], "prompt_line_has_goal": "小目标" in pline,
                "proactive_messages": proactive_n, "actions_ok": actions_ok, "action_lock_ok": lock_ok}


def test_rituals() -> dict:
    from datetime import datetime, timedelta, timezone
    from app import db, settings_store
    from app.core import world_state as ws
    from app.core import rituals as rit
    tz = timezone(timedelta(hours=8))

    def tms(day: int, h: int, m: int) -> int:
        return int(datetime(2026, 12, day, h, m, tzinfo=tz).timestamp() * 1000)

    with temp_db("dp-m2-rituals-"):
        conn = db.get_conn()
        ws.ensure_state(conn, tms(18, 8, 0))
        # 早/下午/晚各触发一次，窗口外与当天重复不触发
        r_m = rit.current(conn, tms(18, 8, 35))
        r_m2 = rit.current(conn, tms(18, 8, 35))
        r_m_after = rit.current(conn, tms(18, 8, 36))
        r_none = rit.current(conn, tms(18, 12, 0))
        r_a = rit.current(conn, tms(18, 15, 5))
        r_n = rit.current(conn, tms(18, 22, 35))
        r_next = rit.current(conn, tms(19, 8, 35))
        # 关掉设置 → 不演
        settings_store.set("ui.rituals", False)
        r_off = rit.current(conn, tms(20, 8, 35))
        settings_store.set("ui.rituals", True)
        # 精力太低 → 不演
        ws.apply_delta(conn, {"energy": -0.95}, cause_event_id="test:low_energy", at_ms=tms(21, 8, 0))
        r_low = rit.current(conn, tms(21, 8, 35))
        # 恢复精力，验证 API 集成：pet_action 在仪式窗口返回 ritual 且不弹气泡
        conn.execute("UPDATE world_state SET energy=0.78 WHERE id='default'"); conn.commit()
        import app.api.features as feat
        from app.safety import foreground as fg
        old_now, old_focus, old_fg = feat._now_ms, feat.focus_on, fg.fullscreen_active
        feat._now_ms = lambda: tms(22, 15, 5)
        feat.focus_on = lambda: False
        fg.fullscreen_active = lambda: False
        try:
            api_r = feat.pet_action()
        finally:
            feat._now_ms, feat.focus_on, fg.fullscreen_active = old_now, old_focus, old_fg
        ok = (
            r_m and r_m["ritual_id"] == "morning_peek" and r_m2 and r_m2["ritual_id"] == "morning_peek"
            and r_m_after is None and r_none is None
            and r_a and r_a["ritual_id"] == "afternoon_stretch"
            and r_n and r_n["ritual_id"] == "night_winddown"
            and r_next and r_next["ritual_id"] == "morning_peek"
            and r_off is None and r_low is None
            and api_r.get("ritual") is True and api_r.get("ritual_id") == "afternoon_stretch"
            and api_r.get("action_id") != "bubble"
        )
        return {"passed": bool(ok), "morning": bool(r_m), "afternoon": bool(r_a), "night": bool(r_n),
                "same_day_once": r_m_after is None, "window_outside_silent": r_none is None,
                "next_day_repeats": bool(r_next), "disabled_silent": r_off is None,
                "low_energy_silent": r_low is None,
                "api_ritual": {"ritual": api_r.get("ritual"), "id": api_r.get("id"),
                               "label": api_r.get("label"), "action_id": api_r.get("action_id"),
                               "why": api_r.get("why")}}


def main() -> int:
    out = {"ts": int(time.time()), "repair": test_repair(), "micro_goals": test_micro_goals(),
           "rituals": test_rituals()}
    ok = bool(out["repair"]["passed"] and out["micro_goals"]["passed"] and out["rituals"]["passed"])
    out["verdict"] = "pass" if ok else "fail"
    text = json.dumps(out, ensure_ascii=False, indent=2)
    path = Path(__file__).resolve().parents[1] / "eval" / "m2_prep" / f"acceptance_{time.strftime('%Y%m%d_%H%M%S')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(json.dumps({"verdict": out["verdict"],
                      "repair": {k: out["repair"][k] for k in ("passed", "passed_cases", "normal_block_empty", "crisis_ignored", "privacy_label_only")},
                      "micro_goals": {k: out["micro_goals"][k] for k in ("passed", "goals_total", "goals_by_status", "mood_switches", "competence_final", "autonomy_final", "proactive_messages")},
                      "rituals": out["rituals"],
                      "report": str(path)}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())