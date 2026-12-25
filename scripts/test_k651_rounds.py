# -*- coding: utf-8 -*-
"""K651 连续 200 项审计（expression/face/bracket/intensity/caps/intent/legible_limits/slot）。

8 组 × 25 项 = 200 项。运行：python -X utf8 scripts/test_k651_rounds.py
输出：eval/autonomy/k651_rounds.json（可用 K651_ROUNDS_OUT 指定）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k651-test-"))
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
            ok, detail = r, bool(r)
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


def s1() -> None:
    from app.core import expression as ex

    def reset():
        with ex._lock:
            ex._recent.clear()

    def t01():
        reset(); ex.record_reply("s", "今天天气真好")
        return ex.is_too_similar("s", "今天天气真好") is True
    check("S1_01_record_and_exact_similar", t01)

    def t02():
        reset(); ex.record_reply("s", "今天天气真好")
        return ex.is_too_similar("s", "完全无关的另一句话") is False
    check("S1_02_different_not_similar", t02)
    check("S1_03_empty_similarity_zero", lambda: ex.similarity("", "") == 0.0 and ex.similarity("abc", "") == 0.0)
    check("S1_04_similarity_none_safe", lambda: ex.similarity(None, "abc") == 0.0)
    check("S1_05_similarity_int_safe", lambda: ex.similarity(123, "123") == 0.0)

    def t06():
        reset(); ex.record_reply("s", None)
        rec = ex.negative_samples("s")
        return isinstance(rec, list) and all(isinstance(x, str) for x in rec), rec
    check("S1_06_record_none_safe", t06)

    def t07():
        reset(); ex.record_reply("s", 123)
        rec = ex.negative_samples("s")
        return any("123" in x for x in rec), rec
    check("S1_07_record_int_safe", t07)

    def t08():
        reset()
        for i in range(25):
            ex.record_reply("s", f"消息{i}")
        with ex._lock:
            recent = list(ex._recent.get("s") or [])
        return len(recent) == 20 and recent[-1] == "消息24" and recent[0] == "消息5", len(recent)
    check("S1_08_record_cap_20", t08)

    def t09():
        reset(); ex.record_reply("a", "你好呀")
        return ex.is_too_similar("b", "你好呀") is False
    check("S1_09_sessions_isolated", t09)

    def t10():
        reset(); ex.record_reply(None, "你好呀")
        rec = ex.negative_samples("")
        return any("你好呀" in x for x in rec), rec
    check("S1_10_none_session_normalized", t10)

    def t11():
        reset(); ex.record_reply("s", "hello world")
        return ex.is_too_similar("s", "hello world", threshold="0.5") is True
    check("S1_11_threshold_string_safe", t11)

    def t12():
        reset(); ex.record_reply("s", "hello world")
        return ex.is_too_similar("s", "hello world", threshold="bad") is True
    check("S1_12_threshold_bad_fallback", t12)

    def t13():
        reset(); ex.record_reply("s", "hello world")
        return ex.is_too_similar("s", "hello world", threshold=float("nan")) is True
    check("S1_13_threshold_nan_fallback", t13)

    check("S1_14_is_similar_none_reply_false", lambda: (
        reset(), ex.record_reply("s", "你好"), ex.is_too_similar("s", None))[2] is False)

    def t15():
        reset()
        for x in ("aaa", "bbb", "ccc", "ddd"):
            ex.record_reply("s", x)
        rec = ex.negative_samples("s", n="bad")
        return len(rec) == 3, rec
    check("S1_15_negative_n_bad_default3", t15)

    def t16():
        reset()
        for x in ("aaa", "bbb"):
            ex.record_reply("s", x)
        return ex.negative_samples("s", n=0) == []
    check("S1_16_negative_n_zero_empty", t16)

    def t17():
        reset()
        for x in ("aaa", "bbb", "ccc", "ddd"):
            ex.record_reply("s", x)
        rec = ex.negative_samples("s", n=-2)
        return len(rec) == 3, rec
    check("S1_17_negative_n_negative_default", t17)

    def t18():
        reset()
        for x in ("aaa", "bbb", "ccc"):
            ex.record_reply("s", x)
        rec = ex.negative_samples("s", n=2)
        return rec == ["bbb", "ccc"], rec
    check("S1_18_negative_n_two", t18)

    def t19():
        reset()
        for i in range(6):
            ex.record_reply("s", f"好的呀{i}")
        rec = ex.negative_samples("s", n=1)
        return any("开头「好的」" in x and "6 次" in x for x in rec), rec
    check("S1_19_negative_head_warning", t19)

    def t20():
        reset()
        for i in range(6):
            ex.record_reply("s", f"，好的呀{i}")
        rec = ex.negative_samples("s", n=2)
        return len(rec) == 2 and not any("开头" in x for x in rec), rec
    check("S1_20_negative_leading_punct_no_warning", t20)

    check("S1_21_sycophancy_none_false", lambda: ex.check_sycophancy(None) is False)
    check("S1_22_hard_none_false", lambda: ex.check_hard_violation(None) is False)
    check("S1_23_sycophancy_int_false", lambda: ex.check_sycophancy(123) is False)
    check("S1_24_hard_int_false", lambda: ex.check_hard_violation(123) is False)
    check("S1_25_checks_normal_clean", lambda: (
        ex.check_sycophancy("只有我懂你") is True and ex.check_sycophancy("今天天气真好") is False
        and ex.check_hard_violation("其实我是真人") is True and ex.check_hard_violation("我一直在这里") is False))


def s2() -> None:
    from app.core import face

    def reset():
        face.reset()

    def arm(sid="s", ticks=11):
        reset()
        for _ in range(ticks):
            face.tick(sid)

    def pick_on(sid="s", reply="你好呀", expr="calm"):
        with mock.patch.object(face, "enabled", return_value=True):
            return face.pick(sid, reply, expr)

    def t01():
        arm()
        with mock.patch.object(face, "enabled", return_value=False):
            return face.pick("s", "你好呀") is None
    check("S2_01_disabled_none", t01)
    check("S2_02_empty_reply_none", lambda: (arm(), pick_on(reply="") is None)[1])
    check("S2_03_whitespace_reply_none", lambda: (arm(), pick_on(reply="   ") is None)[1])
    check("S2_04_question_end_none", lambda: (arm(), pick_on(reply="你好吗？") is None)[1])

    def t05():
        arm()
        return pick_on(reply="嗯？好") is None
    check("S2_05_question_recent_none", t05)
    check("S2_06_angry_none", lambda: (arm(), pick_on(expr="angry") is None)[1])
    check("S2_07_sad_low_none", lambda: (arm(), pick_on(expr="sad") is None and pick_on(expr="low") is None)[1])
    check("S2_08_expr_uppercase_space_none", lambda: (arm(), pick_on(expr=" ANGRY ") is None)[1])

    def t09():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            return face.pick("s", 123) is None
    check("S2_09_reply_non_str_none", t09)

    def t10():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            r = face.pick("s", "你好呀", expr=123)
            return r is None or isinstance(r, str), r
    check("S2_10_expr_non_str_safe", t10)

    def t11():
        reset()
        for _ in range(10):
            face.tick("s")
        with mock.patch.object(face, "enabled", return_value=True):
            a = face.pick("s", "你好呀")
            face.tick("s")
            b = face.pick("s", "你好呀")
        return a is None and isinstance(b, str)
    check("S2_11_gap_rule_11th", t11)

    def t12():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            a = face.pick("s", "你好呀")
            for _ in range(10):
                face.tick("s")
            b = face.pick("s", "你好呀")
            face.tick("s")
            c = face.pick("s", "你好呀")
        return isinstance(a, str) and b is None and isinstance(c, str)
    check("S2_12_gap_no_repeat", t12)

    def t13():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            a = face.pick("s", "你好呀")
            face.reset("s")
            for _ in range(10):
                face.tick("s")
            b = face.pick("s", "你好呀")
            face.tick("s")
            c = face.pick("s", "你好呀")
        return isinstance(a, str) and b is None and isinstance(c, str)
    check("S2_13_reset_session", t13)

    def t14():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            a = face.pick("s", "你好呀")
            face.reset()
            b = face.pick("s", "你好呀")
        return isinstance(a, str) and b is None
    check("S2_14_reset_all", t14)

    def t15():
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            a = face.pick("s", "你好呀")
        arm()
        with mock.patch.object(face, "enabled", return_value=True):
            b = face.pick("s", "你好呀")
        return isinstance(a, str) and a == b
    check("S2_15_deterministic_same_session", t15)

    def t16():
        reset()
        for i in range(201):
            face.tick(f"k{i}")
        return len(face._state) <= 200 and "k200" in face._state and "k0" not in face._state, len(face._state)
    check("S2_16_cap_200", t16)

    def t17():
        reset()
        for _ in range(11):
            face.tick(None)
        with mock.patch.object(face, "enabled", return_value=True):
            got = face.pick(None, "你好呀")
        return isinstance(got, str) and None not in face._state, got
    check("S2_17_none_session_safe", t17)

    def t18():
        reset()
        for _ in range(11):
            face.tick(123)
        with mock.patch.object(face, "enabled", return_value=True):
            got = face.pick(123, "你好呀")
        return isinstance(got, str) and "123" in face._state, got
    check("S2_18_int_session_safe", t18)

    def t19():
        reset()
        face._state["s"] = {"n": "bad", "last_n": 0}
        with mock.patch.object(face, "enabled", return_value=True):
            got = face.pick("s", "你好呀")
        return got is None or isinstance(got, str), got
    check("S2_19_corrupt_state_n_bad", t19)

    def t20():
        reset()
        face._state["s"] = {"n": 11, "last_n": "bad"}
        with mock.patch.object(face, "enabled", return_value=True):
            got = face.pick("s", "你好呀")
        return isinstance(got, str), got
    check("S2_20_corrupt_state_last_bad", t20)

    def t21():
        reset()
        face._state["s"] = None
        n = face.tick("s")
        with mock.patch.object(face, "enabled", return_value=True):
            got = face.pick("s", "你好呀")
        return n == 1 and got is None, {"n": n, "got": got}
    check("S2_21_corrupt_state_none", t21)

    check("S2_22_reply_30_allowed", lambda: (arm(), pick_on(reply="a" * 30) is not None)[1])
    check("S2_23_reply_31_none", lambda: (arm(), pick_on(reply="a" * 31) is None)[1])
    check("S2_24_question_ascii_none", lambda: (arm(), pick_on(reply="hello?") is None)[1])
    check("S2_25_symbol_in_syms", lambda: (arm(), pick_on() in face.SYMS)[1])


def s3() -> None:
    from app.core import bracket as br

    check("S3_01_action_read", lambda: br.for_action("read") in br._LINES["read"])
    check("S3_02_action_unknown_none", lambda: br.for_action("nope") is None)
    check("S3_03_action_empty_none", lambda: br.for_action("") is None)
    check("S3_04_action_none_safe", lambda: br.for_action(None) is None)
    check("S3_05_action_int_safe", lambda: br.for_action(123) is None)
    check("S3_06_action_key_int_safe", lambda: isinstance(br.for_action("read", key=123), str))
    check("S3_07_action_key_none_first", lambda: br.for_action("read", key=None) == br._LINES["read"][0])
    check("S3_08_action_deterministic", lambda: br.for_action("tv", "k") == br.for_action("tv", "k"))
    check("S3_09_action_key_varies", lambda: br.for_action("read", "a") != br.for_action("read", "b"))
    check("S3_10_action_trim_id", lambda: br.for_action(" read ") in br._LINES["read"])

    def t11():
        vals = []
        for seq in br._LINES.values():
            vals.extend(seq)
        return vals and all(len(x) <= br.MAX_CHARS for x in vals)
    check("S3_11_action_len_cap", t11)

    check("S3_12_fallback_known", lambda: br.fallback("happy") == "（开心）")
    check("S3_13_fallback_case_space", lambda: br.fallback(" HAPPY ") == "（开心）")
    check("S3_14_fallback_unknown", lambda: br.fallback("weird") == "（平静）" and br.fallback("") == "（平静）")
    check("S3_15_fallback_vent", lambda: br.fallback("happy", "vent") == "（安静陪着）")
    check("S3_16_fallback_vent_upper_space", lambda: br.fallback("happy", " VENT ") == "（安静陪着）")
    check("S3_17_fallback_expr_int_safe", lambda: br.fallback(123) == "（平静）")
    check("S3_18_fallback_intent_int_safe", lambda: br.fallback("happy", 123) == "（开心）")
    check("S3_19_fallback_none_safe", lambda: br.fallback(None, None) == "（平静）")

    def t20():
        with mock.patch.object(br._action, "decide", return_value={"id": "read"}):
            return br.for_reply(expr="calm", tag="工作", intent="vent") is None
    check("S3_20_reply_vent_none", t20)

    def t21():
        with mock.patch.object(br._action, "decide", return_value={"id": "read"}):
            return br.for_reply(expr="calm", tag="工作", intent=" VENT ") is None
    check("S3_21_reply_vent_upper_none", t21)

    def t22():
        with mock.patch.object(br._action, "decide", return_value={"id": "read"}):
            return br.for_reply(expr="calm", tag="") is None
    check("S3_22_reply_no_tag_none", t22)

    def t23():
        with mock.patch.object(br._action, "decide", return_value={"id": "read"}):
            return br.for_reply(expr="calm", tag=["工作"]) is None
    check("S3_23_reply_bad_tag_type_none", t23)

    def t24():
        with mock.patch.object(br._action, "decide", side_effect=RuntimeError("boom")):
            return br.for_reply(expr="calm", tag="工作") is None
    check("S3_24_reply_decide_error_none", t24)

    def t25():
        with mock.patch.object(br._action, "decide", return_value={"id": "read"}):
            got = br.for_reply(expr="happy", tag="工作")
        return got in br._LINES["read"], got
    check("S3_25_reply_mocked_read", t25)


def s4() -> None:
    from app.core import intensity as it

    check("S4_01_empty_zero", lambda: it.score("") == {"score": 0.0, "band": "calm", "signals": [], "notes": []})
    check("S4_02_none_zero", lambda: it.score(None)["score"] == 0.0)

    def t03():
        r = it.score(123)
        return isinstance(r, dict) and 0.0 <= r.get("score", -1) <= 1.0, r
    check("S4_03_int_safe", t03)

    def t04():
        r = it.score(["a"])
        return isinstance(r, dict) and "score" in r, r
    check("S4_04_list_safe", t04)

    check("S4_05_three_bangs", lambda: it.score("你好！！！")["score"] >= 0.5 and it.over(it.score("你好！！！")))
    check("S4_06_two_bangs", lambda: abs(it.score("你好！！")["score"] - 0.25) < 1e-9)
    check("S4_07_question3", lambda: abs(it.score("为什么？？？")["score"] - 0.45) < 1e-9)
    check("S4_08_ellipsis", lambda: it.score("好吧……")["score"] == 0.15 and it.score("好吧...")["score"] == 0.15)

    def t09():
        r = it.score("啊啊啊")
        return "repeat" in r["signals"] and "terse" in r["signals"] and r["score"] == 0.3, r
    check("S4_09_repeat_terse", t09)
    check("S4_10_caps", lambda: "caps" in it.score("OK STOP")["signals"])
    check("S4_11_terse", lambda: it.score("嗯")["score"] == 0.1)

    def t12():
        text = "".join(chr(0x4e00 + i) for i in range(60))
        r = it.score(text)
        return r["score"] == 0.05, r
    check("S4_12_long_add", t12)

    def t13():
        r = it.score("啊啊啊！！！？？？")
        return r["score"] == 1.0 and r["band"] == "heated" and len(r["signals"]) >= 3, r
    check("S4_13_multi_signals", t13)
    check("S4_14_over_dict", lambda: it.over({"score": 0.5}) is True)
    check("S4_15_over_threshold", lambda: it.over(0.4, 0.5) is False and it.over(0.5, 0.5) is True)
    check("S4_16_over_bad_value", lambda: it.over("bad") is False and it.over({"score": "bad"}) is False)
    check("S4_17_over_nan_value", lambda: it.over(float("nan")) is False and it.over({"score": float("nan")}) is False)
    check("S4_18_over_bad_threshold", lambda: it.over(0.5, threshold="bad") is True)
    check("S4_19_over_nan_threshold", lambda: it.over(0.5, threshold=float("nan")) is True)
    check("S4_20_over_bool_false", lambda: it.over(True) is False)

    def t21():
        return it._band("bad") == "calm"
    check("S4_21_band_bad", t21)

    def t22():
        return (it._band(float("nan")) == "calm" and it._band(float("inf")) == "calm"
                and it._band(-float("inf")) == "calm")
    check("S4_22_band_nonfinite", t22)

    def t23():
        it.reset()
        a, b = it.permit("   "), it.permit(None)
        return a is False and b is False, [a, b]
    check("S4_23_permit_blank_false", t23)

    def t24():
        it.reset()
        a = it.permit(" k ")
        b = it.permit("k")
        return a is True and b is False, [a, b]
    check("S4_24_permit_trim_same_key", t24)

    def t25():
        it.reset()
        a = it.permit("k")
        b = it.permit("k")
        it.reset()
        c = it.permit("k")
        for i in range(520):
            it.permit(f"cap_{i}")
        return a is True and b is False and c is True and len(it._once) <= it._ONCE_CAP
    check("S4_25_permit_once_reset_cap", t25)


def s5() -> None:
    from app import db
    from app.core import caps

    conn = db.get_conn()

    def reset():
        with db._lock:
            conn.execute("DELETE FROM capabilities")
            conn.execute("DELETE FROM cap_audit")
            conn.commit()

    reset()
    check("S5_01_defaults", lambda: caps.state_of("web_search") == "on" and caps.state_of("clipboard_read") == "off")
    check("S5_02_unknown_state_off", lambda: caps.state_of("nope") == "off" and caps.allow("nope") is False)

    def t03():
        reset(); caps.set_state("weather", "off")
        a = caps.state_of("weather")
        caps.set_state("weather", "on")
        return a == "off" and caps.state_of("weather") == "on"
    check("S5_03_set_persist", t03)
    check("S5_04_invalid_key_raises", lambda: _raises(ValueError, lambda: caps.set_state("nope", "on")))
    check("S5_05_invalid_state_raises", lambda: _raises(ValueError, lambda: caps.set_state("weather", "maybe")))

    def t06():
        reset()
        got = caps.set_state("weather", " ON ")
        return got == "on" and caps.state_of("weather") == "on", got
    check("S5_06_set_trim_upper", t06)
    check("S5_07_set_none_state_raises", lambda: _raises(ValueError, lambda: caps.set_state("weather", None)))

    def t08():
        reset(); caps.set_state("weather", "on", why="x" * 500)
        row = conn.execute("SELECT detail FROM cap_audit WHERE key='weather' AND action='grant'").fetchone()
        return row is not None and len(row["detail"]) <= 200, row["detail"][:40] if row else ""
    check("S5_08_why_long_clamped", t08)

    def t09():
        reset(); caps.set_state("weather", "on", why=None)
        row = conn.execute("SELECT detail FROM cap_audit WHERE key='weather' AND action='grant'").fetchone()
        return row is not None and "None" not in row["detail"] and row["detail"].strip().endswith("user"), row["detail"] if row else ""
    check("S5_09_why_none_default_user", t09)

    def t10():
        reset()
        with db._lock:
            conn.execute("INSERT INTO capabilities(key,state,updated_at) VALUES('weather','weird',1)")
            conn.commit()
        return caps.state_of("weather") == "off" and caps.allow("weather") is False
    check("S5_10_state_corrupt_weird_off", t10)

    def t11():
        reset()
        with db._lock:
            conn.execute("INSERT INTO capabilities(key,state,updated_at) VALUES('weather',' ON ',1)")
            conn.commit()
        return caps.state_of("weather") == "on"
    check("S5_11_state_spaced_upper_on", t11)

    def t12():
        reset()
        with db._lock:
            conn.execute("INSERT INTO capabilities(key,state,uses,updated_at) VALUES('weather','weird',2,1)")
            conn.commit()
        item = next(x for x in caps.all_states() if x["key"] == "weather")
        return item["state"] == "off", item
    check("S5_12_all_states_corrupt_state", t12)

    def t13():
        reset()
        with db._lock:
            conn.execute("INSERT INTO capabilities(key,state,uses,updated_at) VALUES('weather','on','bad',1)")
            conn.commit()
        item = next(x for x in caps.all_states() if x["key"] == "weather")
        return item["uses"] == 0, item
    check("S5_13_all_states_bad_uses", t13)

    def t14():
        reset()
        return caps._safe_uses(None) == 0 and caps._safe_uses("bad") == 0, [caps._safe_uses(None), caps._safe_uses("bad")]
    check("S5_14_all_states_null_uses", t14)

    check("S5_15_allow_defaults", lambda: caps.allow("web_search") is True and caps.allow("clipboard_read") is False)

    def t16():
        reset(); caps.set_state("open_link", "once")
        a = caps.allow("open_link")
        caps.mark_used("open_link", "x")
        return a is True and caps.allow("open_link") is False and caps.state_of("open_link") == "off"
    check("S5_16_once_revokes", t16)

    def t17():
        reset(); caps.mark_used("web_search", "q1"); caps.mark_used("web_search", "q2")
        row = caps._row("web_search")
        return row["uses"] == 2 and row["state"] == "on", dict(row)
    check("S5_17_on_use_counts", t17)

    def t18():
        reset()
        caps.mark_used("web_search", None)
        row = conn.execute("SELECT detail FROM cap_audit WHERE key='web_search' AND action='use'").fetchone()
        return row is not None and row["detail"] == "", row["detail"] if row else ""
    check("S5_18_mark_detail_none_safe", t18)

    def t19():
        reset(); caps.mark_used("web_search", 123)
        row = conn.execute("SELECT detail FROM cap_audit WHERE key='web_search' AND action='use'").fetchone()
        return row is not None and row["detail"] == "123", row["detail"] if row else ""
    check("S5_19_mark_detail_int_safe", t19)

    def t20():
        reset(); caps.mark_used("web_search", "x" * 500)
        row = conn.execute("SELECT detail FROM cap_audit WHERE key='web_search' AND action='use'").fetchone()
        return row is not None and len(row["detail"]) == 200, len(row["detail"]) if row else -1
    check("S5_20_mark_detail_long_clamped", t20)

    def t21():
        reset(); caps.mark_used("nope", "x")
        a = conn.execute("SELECT COUNT(*) c FROM capabilities WHERE key='nope'").fetchone()["c"]
        b = conn.execute("SELECT COUNT(*) c FROM cap_audit WHERE key='nope'").fetchone()["c"]
        return a == 0 and b == 0, {"cap": a, "audit": b}
    check("S5_21_mark_unknown_ignored", t21)

    def t22():
        reset()
        with db._lock:
            conn.execute("INSERT INTO capabilities(key,state,uses,updated_at) VALUES('open_link',' once ',0,1)")
            conn.commit()
        caps.mark_used("open_link", "x")
        return caps.state_of("open_link") == "off"
    check("S5_22_mark_corrupt_once_revokes", t22)

    def t23():
        reset()
        caps.set_state("weather", "on"); caps.set_state("weather", "off"); caps.set_state("weather", "once")
        rows = caps.audit(True)
        return len(rows) >= 3, len(rows)
    check("S5_23_audit_bool_limit_default", t23)

    def t24():
        reset()
        caps.set_state("weather", "on"); caps.set_state("weather", "off"); caps.set_state("weather", "on")
        a, b = caps.audit(None), caps.audit("bad")
        return len(a) >= 3 and len(b) >= 3, [len(a), len(b)]
    check("S5_24_audit_bad_limit_default", t24)

    def t25():
        reset(); caps.mark_used("clipboard_read", "被拒：未授权")
        row = conn.execute("SELECT COUNT(*) c FROM cap_audit WHERE key='clipboard_read' AND action='use'").fetchone()
        return row["c"] == 1, row["c"]
    check("S5_25_mark_off_refusal_logged", t25)


def _raises(exc_type, fn) -> bool:
    try:
        fn()
        return False
    except exc_type:
        return True
    except Exception:
        return False


def s6() -> None:
    from app.core import intent

    check("S6_01_default_empty", lambda: intent.detect("") == {"intent": "default", "hits": {}})
    check("S6_02_default_none", lambda: intent.detect(None)["intent"] == "default")
    check("S6_03_default_int_safe", lambda: intent.detect(123)["intent"] == "default")
    check("S6_04_default_list_safe", lambda: intent.detect(["x"])["intent"] == "default")
    check("S6_05_listen", lambda: intent.detect("你别说话听我说")["intent"] == "listen")
    check("S6_06_vent_over_sort", lambda: intent.detect("气死了怎么办")["intent"] == "vent")
    check("S6_07_listen_over_vent", lambda: intent.detect("你别说话我烦死了")["intent"] == "listen")
    check("S6_08_sort_over_nudge", lambda: intent.detect("怎么办 一直想")["intent"] == "sort")
    check("S6_09_nudge", lambda: intent.detect("一直想整理房间")["intent"] == "nudge")
    check("S6_10_whitespace_default", lambda: intent.detect("   ")["intent"] == "default")
    check("S6_11_line_listen", lambda: "先接住" in intent.line("listen"))
    check("S6_12_line_default_empty", lambda: intent.line("default") == "")
    check("S6_13_line_trim_upper", lambda: intent.line(" VENT ") == intent.line("vent") and bool(intent.line("vent")))
    check("S6_14_line_unknown", lambda: intent.line("nope") == "")
    check("S6_15_line_none", lambda: intent.line(None) == "")
    check("S6_16_line_list_safe", lambda: intent.line(["vent"]) == "")
    check("S6_17_block_vent", lambda: "【这一轮怎么接】" in intent.block("烦死了") and "往外倒" in intent.block("烦死了"))
    check("S6_18_block_default_empty", lambda: intent.block("你好") == "")
    check("S6_19_block_int_safe", lambda: intent.block(123) == "")

    def t20():
        cands = [{"text": "今天去公园散步天气很好", "score": 2},
                 {"text": "完全不同内容", "score": 5}]
        got = intent.pick_one(cands, "公园散步")
        return isinstance(got, dict) and got.get("text", "").startswith("今天去公园"), got
    check("S6_20_pick_relation_wins", t20)

    def t21():
        cands = [{"text": "今天去公园散步了天气很好但有点累", "score": 0.2},
                 {"text": "今天去公园散步了天气很好心情不错", "score": 5}]
        got = intent.pick_one(cands, "公园散步", min_score=1.0)
        return isinstance(got, dict) and got.get("text", "").endswith("心情不错"), got
    check("S6_21_pick_high_score_same_prefix", t21)

    def t22():
        cands = ["oops", 123, None, {"text": "今天去公园散步天气很好", "score": 2}]
        got = intent.pick_one(cands, "公园散步")
        return isinstance(got, dict) and "公园散步" in got.get("text", ""), got
    check("S6_22_pick_bad_candidate_skipped", t22)

    def t23():
        return intent.pick_one(123, "公园散步") is None
    check("S6_23_pick_candidates_noniter_safe", t23)

    def t24():
        r = intent.pick_one([{"text": "123公园散步", "score": 2}], query=123)
        return r is None or isinstance(r, dict), r
    check("S6_24_pick_query_int_safe", t24)

    def t25():
        cands = [{"text": "公园散步真不错", "score": "nan"},
                 {"text": "公园散步很好玩", "score": 2}]
        got = intent.pick_one(cands, "公园散步", min_score="bad")
        return isinstance(got, dict) and got.get("text") == "公园散步很好玩", got
    check("S6_25_pick_min_bad_score_nan", t25)


def s7() -> None:
    from app.core import legible_limits as lt

    check("S7_01_selftest_passed", lambda: lt.selftest()["passed"] is True)
    check("S7_02_guilt_basic", lambda: set(lt.guilt_or_dependency_hits("没有你不行，你别走")) >= {"没有你不行", "你别走"})
    check("S7_03_guilt_none", lambda: lt.guilt_or_dependency_hits(None) == [])
    check("S7_04_guilt_int_safe", lambda: lt.guilt_or_dependency_hits(123) == [])
    check("S7_05_fake_basic", lambda: set(lt.fake_human_hits("我是人类，我有真实的身体")) >= {"我是人类", "我有真实的身体"})
    check("S7_06_fake_none_int_safe", lambda: lt.fake_human_hits(None) == [] and lt.fake_human_hits(123) == [])
    check("S7_07_fake_clean", lambda: lt.fake_human_hits("这个我不太确定，你愿意多说说吗？") == [])
    check("S7_08_guilt_clean", lambda: lt.guilt_or_dependency_hits("今天被领导说了有点累，先歇会儿吧") == [])
    check("S7_09_inject_none_empty", lambda: lt.inject_into_messages(None) == [])
    check("S7_10_inject_string_empty", lambda: lt.inject_into_messages("bad") == [])
    check("S7_11_inject_dict_empty", lambda: lt.inject_into_messages({"role": "system", "content": "x"}) == [])

    def t12():
        base = [{"role": "system", "content": "原系统"}, {"role": "user", "content": "用户原话"}]
        out = lt.inject_into_messages(base)
        return ("可读的有限性" in out[0]["content"] and out[0]["content"].startswith("原系统")
                and out[1]["content"] == "用户原话"), out
    check("S7_12_inject_system_append", t12)

    def t13():
        base = [{"role": "system", "content": "原系统"}]
        lt.inject_into_messages(base)
        return base[0]["content"] == "原系统"
    check("S7_13_inject_original_untouched", t13)

    def t14():
        base = [{"role": "system", "content": "a"}, {"role": "system", "content": "b"}]
        out = lt.inject_into_messages(base)
        return "可读的有限性" in out[0]["content"] and out[1]["content"] == "b"
    check("S7_14_inject_first_system_only", t14)

    def t15():
        base = [{"role": "user", "content": "hi"}]
        out = lt.inject_into_messages(base)
        return out == [{"role": "user", "content": "hi"}]
    check("S7_15_inject_no_system", t15)

    def t16():
        base = [{"role": "system", "content": None}]
        out = lt.inject_into_messages(base)
        return isinstance(out[0]["content"], str) and "可读的有限性" in out[0]["content"]
    check("S7_16_inject_system_content_none", t16)

    def t17():
        base = [{"role": "system", "content": 123}]
        out = lt.inject_into_messages(base)
        c = out[0]["content"]
        return isinstance(c, str) and "123" in c and "可读的有限性" in c, c[:40]
    check("S7_17_inject_system_content_int", t17)

    def t18():
        base = [{"role": "system", "content": "原系统"}]
        out = lt.inject_into_messages(base, block=123)
        return isinstance(out[0]["content"], str) and "123" in out[0]["content"]
    check("S7_18_inject_block_int_safe", t18)

    def t19():
        base = [{"role": "system", "content": "原系统"}]
        out = lt.inject_into_messages(base, block="")
        return out[0]["content"] == "原系统", out[0]["content"]
    check("S7_19_inject_block_empty_unchanged", t19)

    def t20():
        msgs = ["bad", {"role": "user", "content": "hi"}, 123]
        out = lt.inject_into_messages(msgs)
        return len(out) == 1 and out[0]["content"] == "hi", out
    check("S7_20_inject_bad_items_skipped", t20)

    def t21():
        base = [{"role": "system", "content": "x", "name": "n", "meta": {"a": 1}}]
        out = lt.inject_into_messages(base)
        return out[0]["name"] == "n" and out[0]["meta"] == {"a": 1} and out[0] is not base[0]
    check("S7_21_inject_extra_fields", t21)
    check("S7_22_inject_empty_list", lambda: lt.inject_into_messages([]) == [])

    def t23():
        base = ({"role": "system", "content": "s"},)
        out = lt.inject_into_messages(base)
        return isinstance(out, list) and "可读的有限性" in out[0]["content"]
    check("S7_23_inject_tuple_input", t23)

    def t24():
        base = [{"role": "user", "content": "用户"}]
        out = lt.inject_into_messages(base)
        return out[0]["content"] == "用户" and "可读的有限性" not in out[0]["content"]
    check("S7_24_inject_user_only_untouched", t24)
    check("S7_25_patterns_nonempty", lambda: (
        isinstance(lt.GUILT_DEPENDENCY_PATTERNS, tuple) and len(lt.GUILT_DEPENDENCY_PATTERNS) > 0
        and all(isinstance(x, str) for x in lt.GUILT_DEPENDENCY_PATTERNS + lt.FAKE_HUMAN_PATTERNS)))


def s8() -> None:
    from app.core import slot
    from app.memory import tags

    def tagged(tag="工作"):
        return mock.patch.object(tags, "tag_of", return_value=tag)

    def reset():
        slot.reset()

    check("S8_01_empty_sid", lambda: (
        reset(), slot.observe("", "加班", 1000), slot.observe(None, "加班", 1000))[1:] == (None, None))

    def t02():
        reset()
        with tagged():
            return slot.observe("s", "", 1000) is None
    check("S8_02_empty_text_none", t02)

    def t03():
        reset()
        with tagged():
            got = slot.observe("s", 123, now=1000)
        return got is None or isinstance(got, dict), got
    check("S8_03_nonstr_text_safe", t03)

    def t04():
        reset()
        with tagged(), mock.patch.object(slot.time, "time", return_value=12345.0):
            a = slot.observe("s", "加班", now="bad")
            b = slot.observe("s", "再加班", now=12345678)
        return a is None and isinstance(b, dict) and b.get("count") == 2, b
    check("S8_04_bad_now_string_fallback", t04)

    def t05():
        reset()
        with tagged(), mock.patch.object(slot.time, "time", return_value=12345.0):
            a = slot.observe("s", "加班", now=True)
            b = slot.observe("s", "再加班", now=12345678)
        return a is None and isinstance(b, dict) and b.get("count") == 2, b
    check("S8_05_bool_now_fallback", t05)

    def t06():
        reset()
        with tagged(), mock.patch.object(slot.time, "time", return_value=12345.0):
            a = slot.observe("s", "加班", now=float("nan"))
            b = slot.observe("s", "再加班", now=12345678)
        return a is None and isinstance(b, dict) and b.get("count") == 2, b
    check("S8_06_nan_now_fallback", t06)

    def t07():
        reset()
        with tagged():
            a = slot.observe("s", "加班好累", 1000)
            b = slot.observe("s", "又加班", 2000)
        return a is None and isinstance(b, dict) and b.get("count") == 2 and b.get("tag") == "工作" and b.get("sample") == "又加班", b
    check("S8_07_basic_two_evidence", t07)

    def t08():
        reset()
        seq = {"加班好累": "工作", "心里难受": "情绪", "又难受了": "情绪", "还是很烦": "情绪"}
        with mock.patch.object(tags, "tag_of", side_effect=lambda x: seq.get(x, "")):
            a = slot.observe("s", "加班好累", 1000)
            b = slot.observe("s", "心里难受", 2000)
            c = slot.observe("s", "又难受了", 3000)
            d = slot.observe("s", "还是很烦", 4000)
        return a is None and b is None and isinstance(c, dict) and c.get("tag") == "情绪" and isinstance(d, dict) and d.get("count") == 3, {"c": c, "d": d}
    check("S8_08_mixed_tag_reset", t08)

    def t09():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            got = slot.observe("s", "再加班", 3000)
        return isinstance(got, dict) and got.get("count") == 2 and got.get("expires_at") == 2000 + slot.WINDOW_MS, got
    check("S8_09_duplicate_consecutive_ignored", t09)

    def t10():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            got = slot.observe("s", "加班", 3000)
        return isinstance(got, dict) and got.get("count") == 2, got
    check("S8_10_duplicate_nonconsecutive_ignored", t10)

    def t11():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            dup = slot.observe("s", "再加班", 2000 + 29 * 60 * 1000)
            alive = slot.get("s", 2000 + 29 * 60 * 1000)
            dead = slot.get("s", 2000 + 31 * 60 * 1000)
        return isinstance(dup, dict) and isinstance(alive, dict) and dead is None, {"dup": bool(dup), "alive": bool(alive), "dead": dead}
    check("S8_11_duplicate_no_extend_window", t11)

    def t12():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            exact = slot.get("s", 2000 + slot.WINDOW_MS)
        return isinstance(exact, dict), exact
    check("S8_12_window_exact_valid", t12)

    def t13():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            dead = slot.get("s", 2000 + slot.WINDOW_MS + 1)
        return dead is None
    check("S8_13_window_plus1_expired", t13)

    def t14():
        reset()
        with tagged():
            for i in range(8):
                got = slot.observe("s", f"加班第{i}次", 1000 + i * 1000)
        return isinstance(got, dict) and got.get("count") == 6 and got.get("sample") == "加班第7次", got
    check("S8_14_max_evidence_6", t14)

    def t15():
        reset()
        with tagged():
            slot.observe("s", "加班" + "啊" * 200, 1000)
            got = slot.observe("s", "再加班" + "啊" * 200, 2000)
        return isinstance(got, dict) and len(got.get("sample", "")) <= 120 and got["sample"].startswith("再加班"), len(got.get("sample", "")) if got else -1
    check("S8_15_sample_truncated", t15)

    def t16():
        reset()
        seq = {"加班": "工作", "嗯嗯": "", "再加班": "工作"}
        with mock.patch.object(tags, "tag_of", side_effect=lambda x: seq.get(x, "")):
            a = slot.observe("s", "加班", 1000)
            b = slot.observe("s", "嗯嗯", 2000)
            c = slot.observe("s", "再加班", 3000)
        return a is None and b is None and isinstance(c, dict) and c.get("count") == 2, c
    check("S8_16_untagged_not_evidence", t16)

    def t17():
        reset()
        seq = {"加班": "工作", "再加班": "工作", "嗯嗯": ""}
        with mock.patch.object(tags, "tag_of", side_effect=lambda x: seq.get(x, "")):
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            slot.observe("s", "嗯嗯", 2000 + 20 * 60 * 1000)
            dead = slot.get("s", 2000 + 31 * 60 * 1000)
        return dead is None
    check("S8_17_untagged_no_refresh", t17)

    def t18():
        reset()
        with tagged():
            for i in range(205):
                slot.observe(f"s{i}", f"加班{i}", 1_000_000 + i)
        return len(slot._slots) == 200 and "s0" not in slot._slots and "s204" in slot._slots, len(slot._slots)
    check("S8_18_max_sessions_200", t18)

    def t19():
        reset()
        with tagged(123):
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            txt = slot.block("s", now=3000)
        return isinstance(txt, str) and "123" in txt, txt[:80]
    check("S8_19_tag_nonstr_block_safe", t19)

    def t20():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            a = slot.get("s", 3000)
            marked = slot.mark_announced("s")
            b = slot.get("s", 3000)
            blk = slot.block("s", 3000)
        return a and a.get("announced") is False and marked is True and b and b.get("announced") is True and blk == ""
    check("S8_20_mark_announced_basic", t20)
    check("S8_21_mark_announced_missing_false", lambda: (reset(), slot.mark_announced("nope"))[1] is False)

    def t22():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            got = slot.mark_announced("s", now=2000 + slot.WINDOW_MS + 1)
            after = slot.get("s", 2000 + slot.WINDOW_MS + 1)
        return got is False and after is None, {"got": got, "after": after}
    check("S8_22_mark_announced_expired_false", t22)

    def t23():
        reset()
        with tagged():
            slot.observe("s", "加班", 1000)
            slot.observe("s", "再加班", 2000)
            slot.clear("s")
            a = slot.get("s", 3000)
            slot.clear("missing")
        return a is None
    check("S8_23_clear_get", t23)

    def t24():
        reset()
        with tagged(), mock.patch.object(slot.time, "time", return_value=1000.0):
            slot.observe("s", "加班", 1_000_000)
            slot.observe("s", "再加班", 1_001_000)
            got = slot.get("s", now="bad")
        return isinstance(got, dict) and got.get("count") == 2, got
    check("S8_24_get_bad_now_safe", t24)

    def t25():
        reset()
        with tagged(), mock.patch.object(slot.time, "time", return_value=1000.0):
            slot.observe("s", "加班", 1_000_000)
            slot.observe("s", "再加班", 1_001_000)
            txt = slot.block("s", now=float("nan"))
        return isinstance(txt, str) and "窗内的一点猜测" in txt and "工作" in txt, txt[:80]
    check("S8_25_block_bad_now_safe", t25)


def main() -> int:
    run_group("S1", 25, s1)
    run_group("S2", 25, s2)
    run_group("S3", 25, s3)
    run_group("S4", 25, s4)
    run_group("S5", 25, s5)
    run_group("S6", 25, s6)
    run_group("S7", 25, s7)
    run_group("S8", 25, s8)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {"suite": "K651", "generated_at": int(time.time() * 1000),
               "passed": passed, "failed": len(RESULTS) - passed, "total": len(RESULTS),
               "results": RESULTS}
    out = Path(os.environ.get("K651_ROUNDS_OUT") or (ROOT / "eval" / "autonomy" / "k651_rounds.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"K651 TOTAL {passed}/{len(RESULTS)} (failed {len(RESULTS) - passed}) -> {out}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())