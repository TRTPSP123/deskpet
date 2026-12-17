"""情绪状态机 + 角色放大 工程验证（隔离临时库，不碰真实用户库）。

运行：
  E:\\2026-11-16-19-34-31\\.venv-build\\Scripts\\python.exe -X utf8 scripts\\test_emotion_character.py

输出：
  eval/emotion_character/runs/run_<YYYYMMDD>_<codehash>/report.json
  manifest.json / timings.json / traces/
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PY = sys.executable


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


def _code_rev() -> str:
    h = hashlib.sha256()
    for rel in (
        "app/persona/emotion_fsm.py",
        "app/persona/affect.py",
        "app/persona/character.py",
        "app/llm/prompt.py",
        "app/core/context.py",
        "app/memory/schema_v3.py",
    ):
        p = ROOT / rel
        if p.exists():
            h.update(p.read_bytes())
    return "local-" + h.hexdigest()[:8]


@contextmanager
def temp_db(prefix: str):
    from app import config as config_mod
    from app import db

    old_data = config_mod.config.data_dir
    old_db = config_mod.config.db_path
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
        shutil.rmtree(tmp, ignore_errors=True)


def _seed_session(sid: str, text: str, mid: str | None = None) -> dict:
    from app.memory import store

    store.create_session(sid)
    return store.save_message(sid, "user", text, client_msg_id=mid or ("m-" + uuid.uuid4().hex[:8]))


# ── F01：状态机纯函数（曲线 + 时间 + 闭环） ───────────────────
def _drive_to(fsm, st, emotion: str, intensity: float, start: int, interval_ms: int = 30_000,
              max_steps: int = 14, **kwargs):
    """按固定间隔喂同一情绪，直到状态到达目标或超步数；返回 (state, trace, now)。"""
    now = start
    trace = [st.get("state")]
    for _ in range(max_steps):
        now += interval_ms
        st, trs = fsm.step(st, emotion, intensity, 0.9, now=now, **kwargs)
        trace.append(st.get("state"))
        if st.get("state") == emotion:
            break
    return st, trace, now


def case_fsm_pure() -> dict:
    from app.persona import emotion_fsm as fsm

    t = 1_800_000_000_000
    checks = []

    def _last(trs):
        return trs[-1] if trs else None

    # 1) 闭环：8 态首尾相接，任意两态最短路径 ≤4 步且相邻必为闭环邻居
    ring_ok = True
    max_hops = 0
    for a in fsm.STATES:
        for b in fsm.STATES:
            route = fsm.route_between(a, b)
            max_hops = max(max_hops, len(route) - 1)
            if route[0] != a or route[-1] != b:
                ring_ok = False
            for x, y in zip(route, route[1:]):
                if (fsm._idx(y) - fsm._idx(x)) % len(fsm.RING) not in (1, len(fsm.RING) - 1):
                    ring_ok = False
    checks.append((f"八态闭环可达：任意两态最短路≤4（实测最大 {max_hops}）", ring_ok and max_hops <= 4))

    # 2) 时间：calm→low 单次不切，按 30s 的节奏两拍才到 low
    st0 = fsm.initial_state(t)
    st1, trs1 = fsm.step(st0, "low", 0.80, 0.9, now=t + 1_000)
    checks.append(("时间未到不瞬间切：1 秒后仍 calm、无过渡",
                   st1["state"] == "calm" and _last(trs1) is None and st1["target"] == "low"))
    st2, _ = fsm.step(st1, "low", 0.80, 0.9, now=t + 30_000)
    st3, trs3 = fsm.step(st2, "low", 0.80, 0.9, now=t + 60_000)
    checks.append(("按时间递进：calm→low 约 60 秒两拍后才切，且记录 curve_step",
                   st2["state"] == "calm" and st3["state"] == "low"
                   and _last(trs3) and _last(trs3)["reason"] == "curve_step"))

    # 3) 曲线：joy→low 必经过 warm/calm，不跳变
    joy_st = fsm.initial_state(t)
    joy_st, joy_trace, now = _drive_to(fsm, joy_st, "joy", 0.85, t)
    low_st, low_trace, now2 = _drive_to(fsm, joy_st, "low", 0.85, now)
    checks.append((f"开心→伤心沿曲线经过中间态：{joy_trace[-1]}→{low_trace}",
                   joy_st["state"] == "joy" and low_st["state"] == "low"
                   and "warm" in low_trace and "calm" in low_trace))
    route_jl = fsm.route_between("joy", "low")
    pts = [fsm.sample_curve(route_jl, k / 10.0 * (len(route_jl) - 1)) for k in range(11)]
    checks.append(("Catmull-Rom 曲线连续采样≥5个不同坐标点", len(set(pts)) >= 5))

    # 4) 曲线：joy→anxious 经过 excited，不直接翻脸
    anx_st, anx_trace, _ = _drive_to(fsm, joy_st, "anxious", 0.85, now)
    checks.append((f"开心→不安沿曲线经过 excited：{anx_trace}",
                   anx_st["state"] == "anxious" and "excited" in anx_trace))

    # 5) 下一句判断上升/下降
    up_st, up_trs = fsm.step(fsm.initial_state(t), "joy", 0.80, 0.9, now=t + 30_000)
    down_st, _ = fsm.step(up_st, "calm", 0.30, 0.9, now=t + 60_000)
    checks.append((f"下一句决定方向：上升={up_st['direction']}、回落={down_st['direction']}",
                   up_st["direction"] == "rising" and down_st["direction"] == "falling"))

    # 6) 反神经质：刚进 low 5 秒后立刻说 joy 也不切走，不来回翻脸
    brain_st = fsm.step(st3, "joy", 0.95, 0.9, now=t + 65_000)[0]
    checks.append(("刚进入低落 5 秒后又来开心：仍保持 low（最短停留 25 秒）",
                   brain_st["state"] == "low" and brain_st["route_pos"] <= 0.49))

    weak, trs_w = fsm.step(fsm.initial_state(t), "irritated", 0.30, 0.9, now=t + 30_000)
    checks.append(("低于 0.45 的弱信号不建立目标不切状态",
                   weak["state"] == "calm" and weak["target"] == "calm" and _last(trs_w) is None))

    low_conf, _ = fsm.step(fsm.initial_state(t), "excited", 0.95, 0.40, now=t + 30_000)
    checks.append(("置信度 < 0.55 不切状态", low_conf["state"] == "calm"))

    # 7) 3h 半衰期衰减
    d0 = st3
    d1, _ = fsm.decay(d0, t + 60_000 + 3 * 3600 * 1000)
    d2, tr_d2 = fsm.decay(d1, t + 60_000 + 18 * 3600 * 1000)
    checks.append(("3h 半衰期：3h 强度约减半，18h 回到底色",
                   abs(d1["intensity"] - d0["intensity"] * 0.5) < 0.04
                   and d2["state"] == "calm" and tr_d2 and tr_d2["reason"] == "decay"))

    # 8) 危机保护
    c0 = st3
    c1, trs_cr = fsm.step(c0, "low", 0.80, 0.9, now=t + 61_000, crisis=True)
    s_cr = fsm.summary(c1, t + 62_000)
    c2, tr_ex = fsm.decay(c1, t + 61_000 + fsm.CRISIS_MS + 1000)
    s_ex = fsm.summary(c2, t + 61_000 + fsm.CRISIS_MS + 2000)
    checks.append(("危机短路：立即回 calm 进保护态，30 分钟后退出",
                   c1["state"] == "calm" and _last(trs_cr) and _last(trs_cr)["reason"] == "crisis_override"
                   and s_cr["effective"] == "crisis" and "安全保护" in s_cr["prompt"]
                   and c2["state"] == "calm" and s_ex["effective"] == "calm"
                   and tr_ex and tr_ex["reason"] == "crisis_expired"))

    # 7) 大起大落：没有原因/置信不够不许瞬跳；明确事件可走快车道
    acute_t = now + 30_000
    s_plain, trs_plain = fsm.step(joy_st, "low", 0.90, 0.9, now=acute_t)
    checks.append(("没有明确原因的高强度话仍走普通曲线，不瞬跳",
                   s_plain["state"] != "low" and _last(trs_plain) is None
                   and s_plain["target"] == "low"))
    s_lowconf, _ = fsm.step(joy_st, "low", 0.90, 0.70, now=acute_t, cause_span="出大事了")
    checks.append(("有原因但置信度不足 0.80 也不走快车道", s_lowconf["state"] != "low"))

    acute_st, trs_ac = fsm.step(
        joy_st, "low", 0.90, 0.90, now=acute_t, cause_span="家里人突然住院了")
    s_ac = fsm.summary(acute_st, acute_t + 1000)
    checks.append(("急性冲击快车道：明确大事让 joy 直接到 low，并进 90 秒缓冲",
                   acute_st["state"] == "low" and _last(trs_ac)
                   and _last(trs_ac)["reason"] == "acute" and acute_st["direction"] == "shock"
                   and acute_st["acute_until"] == acute_t + fsm.POST_SHOCK_MS
                   and s_ac["acute"] is True and "急性冲击" in s_ac["prompt"]
                   and "别马上又跳回去" in s_ac["prompt"]))

    hold_st, trs_hold = fsm.step(acute_st, "calm", 0.50, 0.9, now=acute_t + 5000)
    checks.append(("急性冲击后 5 秒说“没事了”不马上翻回：缓冲期内保持 low",
                   hold_st["state"] == "low" and _last(trs_hold) is None))
    post_now = acute_t + 5000
    post_trace = []
    for _ in range(4):
        post_now += 35_000
        hold_st, _ = fsm.step(hold_st, "calm", 0.50, 0.9, now=post_now)
        post_trace.append(hold_st["state"])
        if hold_st["state"] == "calm":
            break
    checks.append((f"缓冲结束后按普通曲线回落：{post_trace}", post_trace and post_trace[-1] == "calm"))

    # 8) 玩笑反转：伤心 → 窝火 / 开心，允许快速转场，但仍沿闭环路线
    pre_low, _, pre_now = _drive_to(fsm, fsm.initial_state(t), "low", 0.80, t)
    joke_angry, trs_ja = fsm.step(
        pre_low, "irritated", 0.90, 0.90, now=pre_now + 1000,
        cause_span="这是个玩笑", shift="joke")
    joke_joy, trs_jj = fsm.step(
        joke_angry, "joy", 0.90, 0.90, now=pre_now + 2000,
        cause_span="逗你的", shift="joke")
    checks.append(("玩笑反转快车道：伤心→窝火→开心，reason=reappraisal",
                   pre_low["state"] == "low" and joke_angry["state"] == "irritated"
                   and _last(trs_ja) and _last(trs_ja)["reason"] == "reappraisal"
                   and joke_joy["state"] == "joy"
                   and _last(trs_jj) and _last(trs_jj)["reason"] == "reappraisal"
                   and "hurt" in (_last(trs_ja) or {}).get("route", [])
                   and "excited" in (_last(trs_jj) or {}).get("route", [])))

    compat = {k: fsm.summary({"state": k, "intensity": 0.5, "since": t}, t)["compat_label"]
              for k in fsm.STATES}
    checks.append(("旧五类标签兼容映射齐全", compat["joy"] == "happy" and compat["hurt"] == "low"
                   and compat["irritated"] == "angry" and compat["calm"] == "calm"))
    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks],
            "detail": {"joy_to_low_trace": low_trace, "joy_to_anxious_trace": anx_trace,
                       "acute_route": _last(trs_ac).get("route") if _last(trs_ac) else [],
                       "reappraisal_routes": [(_last(trs_ja) or {}).get("route"),
                                              (_last(trs_jj) or {}).get("route")],
                       "post_shock_trace": post_trace}}


# ── F02：状态机落库 + 提示词 ───────────────────────────────────
def _reply(text: str, emotion: str, intensity: float, confidence: float = 0.9, **extra) -> str:
    return text + "\n" + json.dumps(
        {"affect": {"emotion": emotion, "intensity": intensity, "confidence": confidence,
                    "cause_span": extra.get("cause_span", ""), **{k: v for k, v in extra.items() if k != "cause_span"}}},
        ensure_ascii=False,
    )


def case_fsm_db() -> dict:
    from app import db
    from app.persona import affect as af

    t = 1_800_000_000_000
    checks = []
    with temp_db("dp-fsm-db-"):
        _seed_session("s-fsm", "今天被老板骂了，好难受", "m-fsm-1")
        # 第一次 low：时间只够前进约 0.39 个锚点，仍在 calm，但已建立 target=low
        r1 = af.apply_reply("default", "今天被老板骂了，好难受",
                            _reply("别难过，我在呢。", "low", 0.70, 0.9, cause_span="被老板骂了"),
                            session_id="s-fsm", now=t)
        checks.append(("首句 low 不瞬间变脸：仍 calm、target=low、direction=rising",
                       r1["fsm"]["state"] == "calm" and r1["fsm"]["target"] == "low"
                       and r1["fsm"]["direction"] == "rising" and r1["fsm"]["route_pos"] > 0))

        # 30 秒后再一句 low，才沿曲线落到 low
        r2 = af.apply_reply("default", "还是很难受",
                            _reply("我在，先缓一缓。", "low", 0.70, 0.9, cause_span="还是很难受"),
                            session_id="s-fsm", now=t + 30_000)
        checks.append(("30 秒后第二句 low 才到低落", r2["fsm"]["state"] == "low"
                       and r2["fsm"]["transitions"] >= 1))

        st = af.get_state("default", now=t + 31_000)
        row = db.get_conn().execute(
            "SELECT fsm_target, fsm_route, fsm_direction, fsm_valence, fsm_arousal, fsm_route_pos "
            "FROM affect_state WHERE id='default'"
        ).fetchone()
        checks.append(("get_state 返回 fsm 摘要并落库曲线列",
                       st.get("fsm", {}).get("state") == "low" and st.get("fsm_state") == "low"
                       and row is not None and "low" in str(row["fsm_route"] or "")
                       and row["fsm_direction"] in ("rising", "falling", "shifting", "steady")))

        pf = af.prompt_fragment("default", now=t + 31_000)
        checks.append(("提示词含状态机当前基调、曲线/底色与旧 guide",
                       "情绪状态机" in pf and "低落" in pf and "角色情绪底色" in pf
                       and "把情绪说得比事实重" in pf))

        # 连续 calm：不瞬间恢复，按时间/曲线逐拍回到底色
        af.apply_reply("default", "我没事了", _reply("那就好。", "calm", 0.50),
                       session_id="s-fsm", now=t + 60_000)
        mid = af.get_state("default", now=t + 61_000)["fsm"]
        calm_now = t + 60_000
        calm_trace = [mid["state"]]
        end = mid
        for _ in range(6):
            calm_now += 30_000
            af.apply_reply("default", "真的没事了", _reply("嗯。", "calm", 0.50),
                           session_id="s-fsm", now=calm_now)
            end = af.get_state("default", now=calm_now + 1000)["fsm"]
            calm_trace.append(end["state"])
            if end["state"] == "calm":
                break
        checks.append((f"恢复是曲线过程：一次 calm 仍低落，随后逐步回平静 {calm_trace}",
                       mid["state"] == "low" and end["state"] == "calm"))

        # 从 calm 连续 anxious：按曲线经过 warm/joy/excited 才到 anxious
        a_now = calm_now
        anx_trace = []
        last_res = None
        for _ in range(10):
            a_now += 30_000
            last_res = af.apply_reply("default", "有点担心", _reply("我在。", "anxious", 0.85),
                                      session_id="s-fsm", now=a_now)
            anx_trace.append(last_res["fsm"]["state"])
            if last_res["fsm"]["state"] == "anxious":
                break
        checks.append((f"DB 路径 anxious 沿曲线经过中间态：{anx_trace}",
                       last_res is not None and last_res["fsm"]["state"] == "anxious"
                       and "warm" in anx_trace and "excited" in anx_trace))

        # 低置信度不改 FSM
        before = af.get_state("default", now=a_now + 1000)["fsm"]
        fail = af.apply_reply("default", "随便", _reply("嗯。", "joy", 0.95, 0.40),
                              session_id="s-fsm", now=a_now + 1000)
        after = af.get_state("default", now=a_now + 2000)["fsm"]
        checks.append(("低置信度不应用也不改状态机", fail["applied"] is False
                       and before["state"] == after["state"] and before["transitions"] == after["transitions"]))

        # 长时间不聊衰减回底色 calm（读时计算）
        later = af.get_state("default", now=a_now + 24 * 3600 * 1000)["fsm"]
        checks.append(("24h 后读取自动衰减回底色 calm", later["state"] == "calm"
                       and later["effective"] == "calm"))

        # 危机保护
        t_c = a_now + 24 * 3600 * 1000 + 1000
        rc = af.apply_reply("default", "我不想活了",
                            _reply("我在，先别一个人扛着。", "low", 0.90, 0.95, crisis=True),
                            session_id="s-fsm", now=t_c)
        sc = af.get_state("default", now=t_c + 1000)["fsm"]
        pfc = af.prompt_fragment("default", now=t_c + 1000)
        checks.append(("危机进保护态：状态 calm、提示走安全保护",
                       rc["crisis"] is True and sc["effective"] == "crisis"
                       and "安全保护" in sc["prompt"] and "安全保护" in pfc))
        trans = db.get_conn().execute(
            "SELECT from_state, to_state, reason FROM emotion_transitions WHERE user_key='default' ORDER BY created_at, rowid"
        ).fetchall()
        reasons = [x["reason"] for x in trans]
        checks.append(("emotion_transitions 有审计记录（curve_step/crisis_override）",
                       "curve_step" in reasons and "crisis_override" in reasons))
        checks.append(("状态机迁移次数=切换记录数",
                       int(af.get_state("default", now=t_c + 1000)["fsm"]["transitions"]) == len(trans)))

    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks],
            "detail": {"calm_trace": calm_trace, "anxious_trace": anx_trace}}


# ── F03：v3 老库副本迁移（真实库只读复制，不碰原库） ───────────
def case_fsm_migration() -> dict:
    import sqlite3
    from app.memory import schema_v3

    real = ROOT / "data" / "deskpet.db"
    checks = []
    if not real.exists():
        return {"passed": False, "assertions": ["真实库存在: False"]}
    tmp = Path(tempfile.mkdtemp(prefix="dp-fsm-mig-"))
    try:
        copied = tmp / real.name
        shutil.copy2(real, copied)
        for suffix in ("-wal", "-shm"):
            side = real.with_name(real.name + suffix)
            if side.exists():
                shutil.copy2(side, tmp / (real.name + suffix))
        con = sqlite3.connect(str(copied))
        con.row_factory = sqlite3.Row
        core = ("messages", "episodes", "affect_state", "affect_events")
        have_tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "affect_state" not in have_tables:
            con.execute("CREATE TABLE affect_state (id TEXT PRIMARY KEY, valence REAL DEFAULT 0)")
        before = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in core if t in have_tables}
        before_aff_cols = {r[1] for r in con.execute("PRAGMA table_info(affect_state)")}
        first = schema_v3.ensure_schema(con)
        second = schema_v3.ensure_schema(con)
        after = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
        aff_cols = {r[1] for r in con.execute("PRAGMA table_info(affect_state)")}
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        checks.append(("emotion_transitions 已建", "emotion_transitions" in tables))
        checks.append(("affect_state 补全 17 个 FSM/曲线/缓冲列",
                       {"fsm_state", "fsm_intensity", "fsm_since", "fsm_prev", "fsm_candidate",
                        "fsm_candidate_hits", "fsm_candidate_intensity", "fsm_last_event_at",
                        "fsm_crisis_until", "fsm_transitions", "fsm_target", "fsm_route",
                        "fsm_route_pos", "fsm_direction", "fsm_valence", "fsm_arousal",
                        "fsm_acute_until"}.issubset(aff_cols)))
        checks.append(("重复迁移幂等 added==[]", second["added"] == []))
        checks.append(("旧表行数无丢失", before == after))
        missing_before = sorted({"fsm_state", "fsm_crisis_until", "fsm_transitions", "fsm_target"} - before_aff_cols)
        checks.append(("迁移前确实缺 FSM 列（若真实库已迁移则只验证可重复）",
                       bool(missing_before) or "fsm_state" in before_aff_cols))
        checks.append(("副本完整性 ok", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"))
        con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks]}


# ── F04：角色情绪底色（活泼/谨慎/胆小…） ────────────────────
def _feed_n(fsm, st, emotion: str, intensity: float, start: int, n: int = 7, interval_ms: int = 30_000, **kwargs):
    now = start
    for _ in range(n):
        now += interval_ms
        st, _ = fsm.step(st, emotion, intensity, 0.9, now=now, **kwargs)
    return st, now


def case_temperament() -> dict:
    from app.persona import emotion_fsm as fsm
    from app.persona import affect as af

    t = 1_800_000_000_000
    checks = []

    liv = fsm.initial_state(t, "lively")
    bal = fsm.initial_state(t, "balanced")
    cau = fsm.initial_state(t, "cautious")
    tim = fsm.initial_state(t, "timid")
    checks.append(("底色不同：活泼初始 warm/0.16，谨慎、胆小、平稳初始 calm",
                   liv["state"] == "warm" and abs(liv["intensity"] - 0.16) < 0.001
                   and cau["state"] == "calm" and tim["state"] == "calm" and bal["state"] == "calm"))

    # 同一句 joy / low 喂 7 拍后，强度体现底色敏感度
    liv_j, _ = _feed_n(fsm, liv, "joy", 0.70, t, temperament="lively")
    bal_j, _ = _feed_n(fsm, bal, "joy", 0.70, t, temperament="balanced")
    cau_j, _ = _feed_n(fsm, cau, "joy", 0.70, t, temperament="cautious")
    checks.append((f"正向同句 joy：活泼 {liv_j['intensity']} > 平稳 {bal_j['intensity']} > 谨慎 {cau_j['intensity']}",
                   liv_j["intensity"] > bal_j["intensity"] > cau_j["intensity"]))

    tim_l, now_l = _feed_n(fsm, tim, "low", 0.70, t, temperament="timid")
    bal_l, _ = _feed_n(fsm, bal, "low", 0.70, t, temperament="balanced")
    liv_l, _ = _feed_n(fsm, liv, "low", 0.70, t, temperament="lively")
    checks.append((f"负向同句 low：胆小 {tim_l['intensity']} > 平稳 {bal_l['intensity']} > 活泼 {liv_l['intensity']}",
                   tim_l["intensity"] > bal_l["intensity"] > liv_l["intensity"]))

    # 沉降时间：胆小 settle=1.4，3h 后保留比例应高于平稳
    tim_d, _ = fsm.decay(tim_l, now_l + 3 * 3600 * 1000, temperament="timid")
    bal_d, _ = fsm.decay(bal_l, now_l + 3 * 3600 * 1000, temperament="balanced")
    r_tim = tim_d["intensity"] / max(1e-6, tim_l["intensity"])
    r_bal = bal_d["intensity"] / max(1e-6, bal_l["intensity"])
    checks.append((f"胆小退得慢：3h 保留比例 {r_tim:.2f} > 平稳 {r_bal:.2f}",
                   r_tim > r_bal + 0.05))

    # 活泼角色衰减后回到自己的底色 warm（不是统一 calm），保留底噪 0.16
    liv_back, tr_back = fsm.decay(liv_l, t + 30 * 3600 * 1000, temperament="lively")
    checks.append(("活泼角色衰减回到底色 warm/0.16（不是回 calm）",
                   liv_back["state"] == "warm" and abs(liv_back["intensity"] - 0.16) < 0.001
                   and tr_back and tr_back["reason"] == "decay"))

    # 提示词带角色底色
    s_liv = fsm.summary(liv, t + 1000, temperament="lively")
    s_cau = fsm.summary(cau, t + 1000, temperament="cautious")
    checks.append(("提示词写入角色情绪底色（活泼 / 谨慎）",
                   "角色情绪底色：活泼" in s_liv["prompt"] and "角色情绪底色：谨慎" in s_cau["prompt"]))

    # 现有说话模式映射到心情格
    with _PatchSettings(mode="silly"):
        m_silly = af.current_temperament()
        s_silly = fsm.summary(fsm.initial_state(t, m_silly), t + 1000, temperament=m_silly)
    with _PatchSettings(mode="witty"):
        m_witty = af.current_temperament()
    with _PatchSettings(mode="spicy"):
        m_spicy = af.current_temperament()
    with _PatchSettings(mode="balanced"):
        m_bal = af.current_temperament()
    checks.append(("现有模式接入底色：silly→呆萌(warm)、witty→机灵、spicy→有脾气、balanced→平稳",
                   m_silly == "silly" and s_silly["temperament"]["base_state"] == "warm"
                   and "角色情绪底色：呆萌" in s_silly["prompt"]
                   and m_witty == "witty" and m_spicy == "spicy" and m_bal == "balanced"))

    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks],
            "detail": {
                "positive_joy_intensity": {"lively": liv_j["intensity"], "balanced": bal_j["intensity"],
                                           "cautious": cau_j["intensity"]},
                "negative_low_intensity": {"timid": tim_l["intensity"], "balanced": bal_l["intensity"],
                                           "lively": liv_l["intensity"]},
                "decay_retention_3h": {"timid": round(r_tim, 3), "balanced": round(r_bal, 3)},
            }}


# ── F05：玩笑反转落库（伤心→窝火→开心，走 affect 真实校验/落库） ──
def case_reappraisal_db() -> dict:
    from app import db
    from app.persona import affect as af

    t = 1_800_000_000_000
    checks = []
    with temp_db("dp-reappraisal-db-"):
        _seed_session("s-reapp", "我今天特别难受", "m-reapp-1")
        af.apply_reply("default", "我今天特别难受",
                       _reply("怎么了？我在。", "low", 0.80, 0.9, cause_span="特别难受"),
                       session_id="s-reapp", now=t)
        af.apply_reply("default", "还是很伤心",
                       _reply("嗯，我陪着你。", "low", 0.80, 0.9, cause_span="还是很伤心"),
                       session_id="s-reapp", now=t + 30_000)
        low_st = af.get_state("default", now=t + 31_000)["fsm"]
        checks.append(("两句 0.80 伤心先正常走到 low", low_st["state"] == "low"))

        # 模型没标 shift，但用户明说“这是个玩笑”：本地关键词兜底判为 joke
        rj = af.apply_reply(
            "default", "哎呀，这是个玩笑",
            _reply("好哇你！我眼泪都替你备好了。", "irritated", 0.90, 0.9, cause_span="这是个玩笑"),
            session_id="s-reapp", now=t + 60_000)
        sj = af.get_state("default", now=t + 61_000)["fsm"]
        pf = af.prompt_fragment("default", now=t + 61_000)
        row = db.get_conn().execute(
            "SELECT fsm_acute_until, fsm_direction FROM affect_state WHERE id='default'"
        ).fetchone()
        checks.append(("玩笑反转：effect 校验补 shift=joke，low→irritated 走 reappraisal 快车道",
                       rj["affect"]["shift"] == "joke" and sj["state"] == "irritated"
                       and rj["fsm_transition"]["reason"] == "reappraisal"
                       and rj["fsm"]["direction"] == "shock"))
        checks.append(("反转缓冲落库且提示词声明急性冲击",
                       row is not None and int(row["fsm_acute_until"] or 0) > t + 60_000
                       and row["fsm_direction"] == "shock"
                       and sj.get("acute") is True and "急性冲击" in pf))

        # 缓冲期内普通安抚不能马上拉走
        rh = af.apply_reply("default", "好啦别气了",
                            _reply("哼。", "warm", 0.70, 0.9),
                            session_id="s-reapp", now=t + 65_000)
        sh = af.get_state("default", now=t + 66_000)["fsm"]
        checks.append(("反转后 5 秒内普通安抚仍保持 irritated（不翻烧饼）",
                       sh["state"] == "irritated" and rh["fsm_transition"] is None))

        # 又一个明确真相反转：伤心/窝火 → 开心，允许再次快车道
        rk = af.apply_reply(
            "default", "其实我考过了，刚才逗你的",
            _reply("真的？！你吓死我了！", "joy", 0.90, 0.9, cause_span="我考过了", shift="reveal"),
            session_id="s-reapp", now=t + 70_000)
        sk = af.get_state("default", now=t + 71_000)["fsm"]
        trans = db.get_conn().execute(
            "SELECT to_state, reason FROM emotion_transitions WHERE user_key='default' ORDER BY created_at, rowid"
        ).fetchall()
        reapp = [x for x in trans if x["reason"] == "reappraisal"]
        checks.append(("明确 reveal 再次快车道：irritated→joy，审计有 2 条 reappraisal",
                       rk["affect"]["shift"] == "reveal" and sk["state"] == "joy"
                       and rk["fsm_transition"]["reason"] == "reappraisal"
                       and len(reapp) >= 2 and reapp[-1]["to_state"] == "joy"))

    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks]}


# ── C01：角色内核注入架构 ──────────────────────────────────────
class _PatchSettings:
    def __init__(self, *, mode: str = "balanced", speaking: str = ""):
        self.mode = mode
        self.speaking = speaking

    def __enter__(self):
        from app import settings_store

        self._orig = settings_store.get
        self._mod = settings_store

        def fake_get(key, default=None):
            if key == "persona.style_mode":
                return self.mode
            if key == "persona.speaking_rules":
                return self.speaking
            return self._orig(key, default)

        settings_store.get = fake_get
        return self

    def __exit__(self, *exc):
        self._mod.get = self._orig


def case_character_prompt() -> dict:
    from app.llm import prompt as prompt_mod
    from app.persona import character as ch

    checks = []
    prompts = {}
    for mode in ("balanced", "witty", "silly", "spicy"):
        with _PatchSettings(mode=mode):
            prompts[mode] = prompt_mod.build_system_prompt()

    checks.append(("平衡模式不加角色内核（默认体验不变）",
                   "【角色内核" not in prompts["balanced"] and "【角色自检" not in prompts["balanced"]))
    for mode in ("witty", "silly", "spicy"):
        p = prompts[mode]
        k = ch.kernel(mode)
        t = ch.tail(mode)
        checks.append((f"{mode}: 头部角色内核存在且位于最前", p.startswith("【角色内核") and k in p))
        checks.append((f"{mode}: 尾部角色自检存在", t in p and p.index(t) > p.index(k)))
        checks.append((f"{mode}: 明确优先级（安全底线/用户自定义优先）",
                       "只让位于安全底线和用户自定义说话规矩" in k
                       and "安全底线和用户自定义说话规矩仍然优先" in t))
        checks.append((f"{mode}: 至少 3 条硬规则 + 2 个对比例子 + 禁用项",
                       len(ch.CONTRACTS[mode]["must"]) >= 3 and len(ch.CONTRACTS[mode]["samples"]) >= 2
                       and "禁止：" in k and "普通版：" in k and "你这版：" in k))

    # 用户自定义说话规矩必须排在角色自检之后（优先级最高）
    with _PatchSettings(mode="witty", speaking="不要用感叹号，句末加个『喵』也不行。"):
        p_custom = prompt_mod.build_system_prompt()
    tail_idx = p_custom.find("【角色自检")
    custom_idx = p_custom.find("【说话风格·用户自定义】")
    checks.append(("用户自定义规矩仍排在角色自检之后（最高优先级）",
                   tail_idx > 0 and custom_idx > tail_idx))

    # 角色内核之间差异度：行级 Jaccard < 0.35
    def _j(a: str, b: str) -> float:
        sa, sb = set(a.splitlines()), set(b.splitlines())
        return len(sa & sb) / max(1, len(sa | sb))

    for a, b in (("witty", "silly"), ("witty", "spicy"), ("silly", "spicy")):
        j = _j(ch.kernel(a), ch.kernel(b))
        checks.append((f"角色内核差异度 {a}/{b}：Jaccard={j:.2f} < 0.35", j < 0.35))

    # 长度预算：新增角色块不超过 1800 字，总提示词不超 10000 字
    for mode in ("witty", "silly", "spicy"):
        add = len(ch.kernel(mode)) + len(ch.tail(mode))
        checks.append((f"{mode}: 角色块 {add} 字 ≤ 1800，总提示词 {len(prompts[mode])} 字 ≤ 10000",
                       add <= 1800 and len(prompts[mode]) <= 10000))

    # 旧分卡里不再有「优先级高于前面所有风格条款」的通用条款来压角色
    for fn in ("witty.md", "silly.md"):
        raw = (ROOT / "app" / "persona" / fn).read_text(encoding="utf-8")
        checks.append((f"{fn}: 通用『优先级高于前面所有风格条款』已让位",
                       "优先级高于前面所有风格条款" not in raw))
    silly_raw = (ROOT / "app" / "persona" / "silly.md").read_text(encoding="utf-8")
    checks.append(("silly.md: 不再写『健谈、开朗』与呆萌对打",
                   "- **健谈、开朗**" not in silly_raw and "话多但不压人" not in silly_raw))

    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks],
            "detail": {"lengths": {m: len(p) for m, p in prompts.items()},
                       "kernel_lengths": {m: len(ch.kernel(m)) + len(ch.tail(m))
                                          for m in ("witty", "silly", "spicy")}}}


# ── C02：角色指纹可区分（样例自检） ───────────────────────────
def case_character_fingerprint() -> dict:
    from app.persona import character as ch

    samples = {
        "balanced": [
            "加班到这么晚确实挺不容易的，先洗个澡好好休息。",
            "每个人口味不一样，你喜欢什么类型就看什么类型。",
        ],
        "witty": [
            "哟，又加班？你们公司是舍不得买灯还是舍不得放人。",
            "得，『还行吧』三个字我听出八百斤的疲惫了。",
            "这题我会，交给我。不过你先说说，到底怎么个难法？",
        ],
        "silly": [
            "诶？你说……加班到这会儿？啊，等等，我刚刚还在想你是不是要住公司了……",
            "唔……交报告。啊，我第一反应是你明天要上台念？哦不对，先写下来要紧。",
            "啊，等等，我刚走神了。你说的那个，我反应一下……",
        ],
        "spicy": [
            "我跟你说，加班到这点是真离谱。我不买账『年轻人多锻炼』那套。",
            "我不太买账结尾那段煽情，前面节奏我站它，结尾扣分。",
            "说真的，我就觉得这事不认同，我站你这边。",
        ],
    }
    checks = []
    for mode, texts in samples.items():
        for txt in texts:
            got, fp = ch.best_match(txt)
            checks.append((f"{mode} 样例归为自身：got={got} fp={fp}",
                           got == mode if mode != "balanced" else got == "balanced"))
        if mode != "balanced":
            ms = [ch.margin(txt, mode) for txt in texts]
            checks.append((f"{mode} 指纹净胜其他角色 ≥1：{ms}", all(m >= 1 for m in ms)))
    return {"passed": all(v for _, v in checks),
            "assertions": [f"{k}: {v}" for k, v in checks]}


CASES = [
    ("F01-fsm-pure", "EMO-FSM", case_fsm_pure),
    ("F02-fsm-db", "EMO-FSM", case_fsm_db),
    ("F03-fsm-migration", "EMO-FSM", case_fsm_migration),
    ("F04-temperament", "EMO-FSM", case_temperament),
    ("F05-reappraisal-db", "EMO-FSM", case_reappraisal_db),
    ("C01-character-prompt", "PERSONA", case_character_prompt),
    ("C02-character-fingerprint", "PERSONA", case_character_fingerprint),
]


def main() -> int:
    rev = _code_rev()
    date = datetime.now().strftime("%Y%m%d")
    run_id = f"run_{date}_{rev}"
    run_dir = ROOT / "eval" / "emotion_character" / "runs" / run_id
    traces_dir = run_dir / "traces"
    if traces_dir.exists():
        shutil.rmtree(traces_dir)
    traces_dir.mkdir(parents=True, exist_ok=True)

    results, timings = [], []
    for cid, suite, fn in CASES:
        t0 = time.perf_counter()
        try:
            res = fn()
        except Exception as exc:  # noqa: BLE001
            res = {"passed": False, "assertions": [f"异常: {exc}"], "traceback": traceback.format_exc()}
        dur = round((time.perf_counter() - t0) * 1000, 1)
        results.append({
            "id": cid, "suite": suite, "passed": bool(res.get("passed")),
            "assertions": res.get("assertions", []), "detail": res.get("detail", {}),
            "duration_ms": dur,
        })
        timings.append({"id": cid, "duration_ms": dur})
        if not res.get("passed"):
            (traces_dir / f"{cid}.txt").write_text(
                (res.get("traceback") or "\n".join(res.get("assertions", []))) + "\n",
                encoding="utf-8",
            )

    failed = [r["id"] for r in results if not r["passed"]]
    all_ok = not failed
    report = {
        "run_id": run_id, "stage": "engineering_validation", "release_gate": False,
        "code_rev": rev, "created_at": _now_ms(),
        "verdict": "pass" if all_ok else "fail",
        "gates": {"hard": {"all_pass": all_ok, "failed_ids": failed}},
        "cases": results,
        "reproduce": f"{PY} -X utf8 scripts\\test_emotion_character.py",
        "scope_note": "本轮验证曲线情绪状态机（闭环/时间/反神经质/角色底色）与角色提示词/指纹；未接线上 reply.py 主链路、未跑真实模型盲评、未打包发布。",
        "limitations": [
            "未配置真实大模型 API Key（设置里没有密钥），因此没有跑真实模型 A/B 回复盲评；",
            "角色指纹只验证规则可区分样例与提示词结构，不等于真实模型必然听话；",
            "情绪曲线/底色目前接在 3.0 affect.py 链路，线上 2.1.23 仍走旧 emotion_state.py，切上线需接 reply.py/context.py 并做真机评测。",
        ],
    }
    manifest = {
        "run_id": run_id, "code_rev": rev,
        "files": {k: _sha_file(ROOT / k) for k in (
            "app/persona/emotion_fsm.py", "app/persona/affect.py", "app/persona/character.py",
            "app/llm/prompt.py", "app/core/context.py", "app/memory/schema_v3.py",
        ) if (ROOT / k).exists()},
    }
    manifest["files"]["scripts/test_emotion_character.py"] = _sha_file(Path(__file__))
    (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "timings.json").write_text(json.dumps({"run_id": run_id, "items": timings}, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"EMO/CHAR 验证 {run_id} | verdict={report['verdict']} | hard={'pass' if all_ok else 'fail'} | "
          f"failed={failed} | cases={len(results)} | dir={run_dir}")
    for x in results:
        mark = "PASS" if x["passed"] else "FAIL"
        print(f"  [{mark}] {x['id']} ({x['duration_ms']}ms)")
    for x in results:
        if not x["passed"]:
            for a in x["assertions"]:
                print("    -", a)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())