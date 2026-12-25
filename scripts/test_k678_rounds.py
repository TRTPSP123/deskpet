# -*- coding: utf-8 -*-
"""K678 连续 100 项审计（forgetting / commitments / importing / data_card+checkup+dream / backup+selfcheck）。

5 组 × 20 项 = 100 项。运行：python -X utf8 scripts/test_k678_rounds.py
输出：eval/autonomy/k678_rounds.json（可用 K678_ROUNDS_OUT 指定）
说明：隔离临时数据目录，不碰真实 %APPDATA%\\DeskPet / 仓库 data。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k678-test-"))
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
DAY = 24 * 3600 * 1000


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


def fresh_conn():
    from app import db
    p = TMP / f"fresh_{time.time_ns()}_{uuid.uuid4().hex[:6]}.db"
    db.init_db_file(p)
    c = sqlite3.connect(str(p))
    c.row_factory = sqlite3.Row
    return c


# ============================ S1 forgetting ============================

def s1():
    from app.memory import forgetting as fg
    from app.memory import ledger as lg

    def seed(c, eid="ep1", what="待忘事件", source_ids=""):
        c.execute(
            "INSERT INTO episodes(id, session_id, what, source_ids, status, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (eid, "s678", what, source_ids, "active", 1),
        )
        c.commit()

    check("S1_01 不存在 id 返回 not_found",
          lambda: (lambda c: fg.forget_episode(c, "missing_ep") == {"ok": False, "reason": "not_found"})(fresh_conn()))
    check("S1_02 None id 返回 not_found",
          lambda: (lambda c: fg.forget_episode(c, None).get("reason") == "not_found")(fresh_conn()))

    def c03():
        c = fresh_conn()
        seed(c, "ep_blank", "   ")
        n0 = c.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        r = fg.forget_episode(c, "ep_blank", now=1)
        n1 = c.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        return r.get("reason") == "empty_needle" and n0 == n1 == 1, r
    check("S1_03 空 what 且无 probe 拒绝删除", c03)

    def c04():
        c = fresh_conn()
        seed(c, "ep_probe_blank", "有内容的事件")
        r = fg.forget_episode(c, "ep_probe_blank", probe_text="   ", now=10)
        return r.get("ok") is True and r.get("verified") is True, r
    check("S1_04 空白 probe 回退用 episode.what", c04)

    def c05():
        c = fresh_conn()
        seed(c, "ep_t0")
        r = fg.forget_episode(c, "ep_t0", now=0)
        row = c.execute("SELECT created_at FROM deletion_audit WHERE id=?", (r.get("audit_id"),)).fetchone()
        return r.get("ok") is True and row is not None and row["created_at"] == 0, {"r": r, "row": dict(row) if row else None}
    check("S1_05 now=0 在 deletion_audit.created_at 保留", c05)

    def c06():
        c = fresh_conn()
        seed(c, "ep_t0v")
        r = fg.forget_episode(c, "ep_t0v", now=0)
        row = c.execute("SELECT verified_at FROM deletion_audit WHERE id=?", (r.get("audit_id"),)).fetchone()
        return r.get("ok") is True and row is not None and row["verified_at"] == 0, {"r": r, "row": dict(row) if row else None}
    check("S1_06 now=0 在 deletion_audit.verified_at 保留", c06)

    def c07():
        c = fresh_conn()
        seed(c, "ep_t0l")
        r = fg.forget_episode(c, "ep_t0l", now=0)
        row = c.execute("SELECT created_at FROM memory_ledger WHERE target_id=? ORDER BY seq DESC LIMIT 1", ("ep_t0l",)).fetchone()
        return r.get("ok") is True and row is not None and row["created_at"] == 0, {"r": r, "row": dict(row) if row else None}
    check("S1_07 now=0 在 ledger.created_at 保留", c07)

    def c08():
        c = fresh_conn()
        seed(c, "ep_fts", "带索引的事件")
        c.execute("INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)", ("带索引的事件", "ep_fts"))
        c.commit()
        r = fg.forget_episode(c, "ep_fts", now=20)
        ep = c.execute("SELECT COUNT(*) FROM episodes WHERE id='ep_fts'").fetchone()[0]
        fts = c.execute("SELECT COUNT(*) FROM episodes_fts WHERE episode_id='ep_fts'").fetchone()[0]
        return r.get("ok") is True and ep == 0 and fts == 0, {"r": r, "ep": ep, "fts": fts}
    check("S1_08 删除 episode 同时清 episodes_fts", c08)

    def c09():
        c = fresh_conn()
        seed(c, "ep_audit")
        r = fg.forget_episode(c, "ep_audit", reason="user_delete", now=123456789)
        row = c.execute("SELECT * FROM deletion_audit WHERE id=?", (r.get("audit_id"),)).fetchone()
        d = dict(row) if row else {}
        return (d.get("target_type") == "episode" and d.get("target_ids") == "ep_audit"
                and d.get("mode") == "user_delete" and d.get("confirmed_by") == "user"
                and d.get("created_at") == 123456789), d
    check("S1_09 审计记录 target/mode/confirmed_by/created_at", c09)

    def c10():
        c = fresh_conn()
        seed(c, "ep_ver")
        r = fg.forget_episode(c, "ep_ver", now=555)
        row = c.execute("SELECT residual_count, verified_at FROM deletion_audit WHERE id=?", (r.get("audit_id"),)).fetchone()
        d = dict(row) if row else {}
        return r.get("ok") is True and r.get("residual_count") == 0 and r.get("verified") is True \
            and d.get("residual_count") == 0 and d.get("verified_at") == 555, {"r": r, "d": d}
    check("S1_10 无残留 verified=True 且 verified_at=now", c10)

    def c11():
        c = fresh_conn()
        seed(c, "ep_one", "秘密词K678")
        seed(c, "ep_other", "秘密词K678")
        r = fg.forget_episode(c, "ep_one", now=77)
        row = c.execute("SELECT residual_count, verified_at FROM deletion_audit WHERE id=?", (r.get("audit_id"),)).fetchone()
        d = dict(row) if row else {}
        other = c.execute("SELECT COUNT(*) FROM episodes WHERE id='ep_other'").fetchone()[0]
        return (r.get("ok") is True and r.get("residual_count") == 1 and r.get("verified") is False
                and d.get("residual_count") == 1 and d.get("verified_at") is None and other == 1), {"r": r, "d": d, "other": other}
    check("S1_11 其它事件同词残留时 residual=1 且 verified=False", c11)

    def direct_case(table, sql, args_tail):
        c = fresh_conn()
        seed(c, "ep_direct", "独特暗号K678")
        c.execute(sql, args_tail)
        c.commit()
        r = fg.forget_episode(c, "ep_direct", now=11)
        n = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return r.get("ok") is True and r.get("verified") is True and n == 0, {"r": r, "remain": n}

    check("S1_12 直接文本命中的 summary 一并删除",
          lambda: direct_case("summaries",
                              "INSERT INTO summaries(id,session_id,from_seq,to_seq,summary,status,created_at) VALUES(?,?,?,?,?,?,?)",
                              ("sum_d", "s678", 1, 1, "包含独特暗号K678的摘要", "active", 1)))
    check("S1_13 直接文本命中的 memory_candidate 一并删除",
          lambda: direct_case("memory_candidates",
                              "INSERT INTO memory_candidates(id,session_id,kind,text,status,created_at) VALUES(?,?,?,?,?,?)",
                              ("cand_d", "s678", "fact", "包含独特暗号K678的候选", "pending", 1)))
    check("S1_14 直接文本命中的 commitment 一并删除",
          lambda: direct_case("commitments",
                              "INSERT INTO commitments(id,session_id,text,evidence_quote,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                              ("com_d", "s678", "包含独特暗号K678的承诺", "引用独特暗号K678", "open", 1, 1)))

    def c15():
        c = fresh_conn()
        seed(c, "ep_direct_a", "独特暗号K678")
        c.execute("INSERT INTO affect_events(id,session_id,trigger_text,cause_span,emotion,created_at) VALUES(?,?,?,?,?,?)",
                  ("aff_t", "s678", "触发独特暗号K678", "无关", "开心", 1))
        c.execute("INSERT INTO affect_events(id,session_id,trigger_text,cause_span,emotion,created_at) VALUES(?,?,?,?,?,?)",
                  ("aff_c", "s678", "无关", "原因独特暗号K678", "开心", 1))
        c.commit()
        r = fg.forget_episode(c, "ep_direct_a", now=12)
        n = c.execute("SELECT COUNT(*) FROM affect_events WHERE id IN ('aff_t','aff_c')").fetchone()[0]
        return r.get("ok") is True and r.get("verified") is True and n == 0, {"r": r, "remain": n}
    check("S1_15 直接文本命中的 affect_events（trigger/cause）一并删除", c15)

    def c16():
        c = fresh_conn()
        seed(c, "ep_lin")
        c.execute("INSERT INTO summaries(id,session_id,from_seq,to_seq,summary,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("sum_child", "s678", 1, 1, "派生摘要", "active", 1))
        c.execute("INSERT INTO memory_lineage(id,parent_type,parent_id,child_type,child_id,created_at) VALUES(?,?,?,?,?,?)",
                  ("lin_child", "episode", "ep_lin", "summary", "sum_child", 1))
        c.execute("INSERT INTO memory_lineage(id,parent_type,parent_id,child_type,child_id,created_at) VALUES(?,?,?,?,?,?)",
                  ("lin_unrelated", "message", "msg_other", "candidate", "cand_other", 1))
        c.commit()
        r = fg.forget_episode(c, "ep_lin", now=13)
        child = c.execute("SELECT COUNT(*) FROM summaries WHERE id='sum_child'").fetchone()[0]
        lin_child = c.execute("SELECT COUNT(*) FROM memory_lineage WHERE id='lin_child'").fetchone()[0]
        lin_other = c.execute("SELECT COUNT(*) FROM memory_lineage WHERE id='lin_unrelated'").fetchone()[0]
        return (r.get("ok") is True and r.get("verified") is True and child == 0
                and lin_child == 0 and lin_other == 1), {"r": r, "child": child, "lin_child": lin_child, "lin_other": lin_other}
    check("S1_16 血缘派生件与关联血缘删除、无关血缘保留", c16)

    def c17():
        c = fresh_conn()
        seed(c, "ep_comma", "逗号来源事件", "msg678a, msg678b")
        c.execute("INSERT INTO emotion_memory(id,emotion,source_msg_id,created_at) VALUES(?,?,?,?)", ("em_a", "开心", "msg678a", 1))
        c.execute("INSERT INTO emotion_memory(id,emotion,source_msg_id,created_at) VALUES(?,?,?,?)", ("em_b", "开心", "msg678b", 1))
        c.commit()
        r = fg.forget_episode(c, "ep_comma", now=14)
        n = c.execute("SELECT COUNT(*) FROM emotion_memory WHERE id IN ('em_a','em_b')").fetchone()[0]
        return r.get("ok") is True and n == 0, {"r": r, "remain": n}
    check("S1_17 逗号拼接 source_ids 的情绪绑定一并清理", c17)

    def c18():
        c = fresh_conn()
        needle = r"C:\temp\678"
        seed(c, "ep_bs", needle)
        c.execute("INSERT INTO summaries(id,session_id,from_seq,to_seq,summary,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("sum_bs", "s678", 1, 1, "路径 " + needle + " 的文件", "active", 1))
        c.execute("INSERT INTO summaries(id,session_id,from_seq,to_seq,summary,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("sum_fs", "s678", 1, 1, "路径 C:/temp/678 的文件", "active", 1))
        c.commit()
        r = fg.forget_episode(c, "ep_bs", probe_text=needle, now=15)
        a = c.execute("SELECT COUNT(*) FROM summaries WHERE id='sum_bs'").fetchone()[0]
        b = c.execute("SELECT COUNT(*) FROM summaries WHERE id='sum_fs'").fetchone()[0]
        return r.get("ok") is True and r.get("verified") is True and a == 0 and b == 1, {"r": r, "a": a, "b": b}
    check("S1_18 反斜杠探针按字面匹配不过度删除", c18)

    def c19():
        c = fresh_conn()
        seed(c, "ep_l1", "账本事件一")
        seed(c, "ep_l2", "账本事件二")
        r1 = fg.forget_episode(c, "ep_l1", now=16)
        r2 = fg.forget_episode(c, "ep_l2", now=17)
        v = lg.verify_ledger(c)
        return r1.get("ok") is True and r2.get("ok") is True and v.get("ok") is True and v.get("count", 0) >= 2, v
    check("S1_19 多次遗忘后哈希账本链仍完整", c19)

    def c20():
        c = fresh_conn()
        seed(c, "ep_twice", "二次事件")
        fg.forget_episode(c, "ep_twice", now=18)
        r = fg.forget_episode(c, "ep_twice", now=19)
        n = c.execute("SELECT COUNT(*) FROM deletion_audit WHERE target_ids='ep_twice'").fetchone()[0]
        return r == {"ok": False, "reason": "not_found"} and n == 1, {"r": r, "audits": n}
    check("S1_20 重复遗忘幂等返回 not_found 不新增审计", c20)


# ============================ S2 commitments ============================

def s2():
    from app.memory import commitments as cm
    from app.memory import ledger as lg

    check("S2_01 空文本/空白不算承诺",
          lambda: (cm.is_explicit_commitment("") is False and cm.is_explicit_commitment("   ") is False))
    check("S2_02 文本含提醒线索算承诺",
          lambda: (cm.is_explicit_commitment("记得明天交材料") is True))
    check("S2_03 evidence 引用含线索也算",
          lambda: (cm.is_explicit_commitment("明天交材料", evidence_quote="提醒我一下", user_text="你提醒我一下明天交材料") is True))
    check("S2_04 evidence 不是 user_text 子串则拒绝",
          lambda: (cm.is_explicit_commitment("提醒我", evidence_quote="提醒我", user_text="完全无关") is False))

    def c05():
        r = cm.is_explicit_commitment("提醒我", evidence_quote=123, user_text="abc")
        return r is False, {"r": r}
    check("S2_05 evidence_quote 非字符串不抛错", c05)

    def c06():
        a = cm.is_explicit_commitment("提醒我", evidence_quote="提醒", user_text=456)
        b = cm.is_explicit_commitment(12345)
        return a is False and b is False, {"a": a, "b": b}
    check("S2_06 user_text/text 非字符串不抛错", c06)

    check("S2_07 带时间的计划动作算承诺",
          lambda: (cm.is_explicit_commitment("我明天下午三点要去医院复查") is True))
    check("S2_08 无承诺线索/时间计划不算",
          lambda: (cm.is_explicit_commitment("今天天气不错") is False))

    def c09():
        c = fresh_conn()
        a = cm.create_commitment(c, session_id="s", source_msg_id="m", text="")
        b = cm.create_commitment(c, session_id="s", source_msg_id="m", text="   ")
        return a.get("reason") == "empty" and b.get("reason") == "empty", {"a": a, "b": b}
    check("S2_09 空/空白承诺文本被拒", c09)

    def c10():
        c = fresh_conn()
        r = cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我交材料",
                                 source_kind="model_inferred")
        return r.get("reason") == "not_user_stated", r
    check("S2_10 非 user_stated 不得建承诺", c10)

    def c11():
        c = fresh_conn()
        r = cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我交材料", created_by="assistant")
        return r.get("reason") == "not_user_stated", r
    check("S2_11 非 user 创建不得建承诺", c11)

    def c12():
        c = fresh_conn()
        r = cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我明天交材料", due_at=1000)
        c.commit()
        row = c.execute("SELECT * FROM commitments WHERE id=?", (r.get("id"),)).fetchone()
        led = c.execute("SELECT COUNT(*) FROM memory_ledger WHERE target_type='commitment' AND target_id=?",
                        (r.get("id"),)).fetchone()[0]
        return (r.get("ok") is True and r.get("created") is True and row is not None
                and row["status"] == "open" and row["due_at"] == 1000 and led == 1), {"r": r, "led": led}
    check("S2_12 合法承诺落库并写账本", c12)

    def c13():
        c = fresh_conn()
        a = cm.create_commitment(c, session_id="s1", source_msg_id="m1", text="提醒我交材料")
        b = cm.create_commitment(c, session_id="s1", source_msg_id="m2", text="提醒我交材料")
        n = c.execute("SELECT COUNT(*) FROM commitments WHERE session_id='s1' AND text='提醒我交材料'").fetchone()[0]
        return a.get("created") is True and b.get("created") is False and b.get("id") == a.get("id") and n == 1, {"a": a, "b": b, "n": n}
    check("S2_13 同会话同文本 open 承诺幂等", c13)

    def c14():
        c = fresh_conn()
        a = cm.create_commitment(c, session_id="s1", source_msg_id="m1", text="提醒我交材料")
        b = cm.create_commitment(c, session_id="s2", source_msg_id="m2", text="提醒我交材料")
        return b.get("created") is True and b.get("id") != a.get("id"), {"a": a, "b": b}
    check("S2_14 不同会话同文本各自建承诺", c14)

    def c15():
        c = fresh_conn()
        r = cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我明天交材料", due_at="明天")
        return r.get("ok") is False and r.get("reason") == "bad_due", r
    check("S2_15 due_at 非数字字符串被拒", c15)

    def c16():
        c = fresh_conn()
        bad = [float("nan"), float("inf"), True, -1]
        out = [cm.create_commitment(c, session_id=f"s{i}", source_msg_id="m", text="提醒我交材料",
                                    due_at=v) for i, v in enumerate(bad)]
        return all(x.get("ok") is False and x.get("reason") == "bad_due" for x in out), out
    check("S2_16 due_at nan/inf/bool/负数被拒", c16)

    def c17():
        c = fresh_conn()
        a = cm.create_commitment(c, session_id="s1", source_msg_id="m", text="提醒我交材料", due_at=0)
        b = cm.create_commitment(c, session_id="s2", source_msg_id="m", text="提醒我交材料", due_at=500.0)
        c.commit()
        return a.get("ok") is True and b.get("ok") is True, {"a": a, "b": b}
    check("S2_17 due_at=0 与整数值 float 合法", c17)

    def c18():
        c = fresh_conn()
        cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我交材料", due_at=0)
        c.commit()
        rows = cm.claim_due_reminders(c, now=0)
        c.commit()
        dbrow = c.execute("SELECT reminded_at FROM commitments WHERE id=?", (rows[0]["id"],)).fetchone() if rows else None
        return len(rows) == 1 and dbrow is not None and dbrow["reminded_at"] == 0, {"rows": rows, "reminded_at": dbrow["reminded_at"] if dbrow else None}
    check("S2_18 claim_due_reminders now=0 保留", c18)

    def c19():
        c = fresh_conn()
        cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我先到", due_at=100)
        cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我后到", due_at=50)
        c.commit()
        r1 = cm.claim_due_reminders(c, now=200)
        c.commit()
        r2 = cm.claim_due_reminders(c, now=300)
        c.commit()
        return ([x["text"] for x in r1] == ["提醒我后到", "提醒我先到"]
                and r2 == [] and all(x["reminded_at"] == 200 for x in r1)), {"r1": r1, "r2": r2}
    check("S2_19 到期提醒按 due 升序且只提醒一次", c19)

    def c20():
        c = fresh_conn()
        r = cm.create_commitment(c, session_id="s", source_msg_id="m", text="提醒我交材料", due_at=100)
        c.commit()
        a_false = cm.can_reply_reminder(c, "s", scheduler_ok=False)
        a_true = cm.can_reply_reminder(c, "s", scheduler_ok=True)
        bad = cm.resolve_commitment(c, r["id"], status="bogus")
        kept = cm.resolve_commitment(c, r["id"], status="kept", evidence="做完了")
        again = cm.resolve_commitment(c, r["id"], status="missed")
        missing = cm.resolve_commitment(c, "no_such_id", status="kept")
        after = cm.can_reply_reminder(c, "s", scheduler_ok=True)
        c.commit()
        return (a_false is False and a_true is True and bad.get("reason") == "bad_status"
                and kept.get("ok") is True and again.get("reason") == "not_open"
                and missing.get("reason") == "not_found" and after is False), {
            "a": [a_false, a_true], "bad": bad, "kept": kept, "again": again, "missing": missing, "after": after}
    check("S2_20 can_reply 与 resolve 状态机边界", c20)


# ============================ S3 importing ============================

def s3():
    from app.memory import importing as imp

    check("S3_01 decode_ws(None) 安全返回空串",
          lambda: (imp.decode_ws(None) == "", repr(imp.decode_ws(None))))
    check("S3_02 decode_ws 代理对还原 emoji",
          lambda: (imp.decode_ws("~D83D~DE00") == "😀", imp.decode_ws("~D83D~DE00")))
    check("S3_03 decode_ws 孤立代理字符安全替换",
          lambda: (imp.decode_ws("~D83D") == "\ufffd" and imp.decode_ws("~DE00") == "\ufffd",
                   [imp.decode_ws("~D83D"), imp.decode_ws("~DE00")]))
    check("S3_04 decode_ws 半截/非十六进制波浪串保持原样",
          lambda: (imp.decode_ws("~12") == "~12" and imp.decode_ws("~ZZZZ") == "~ZZZZ"
                   and imp.decode_ws("a~") == "a~", [imp.decode_ws("~12"), imp.decode_ws("~ZZZZ"), imp.decode_ws("a~")]))

    def c05():
        a = imp.is_dev_workspace(None)
        b = imp.is_dev_workspace("")
        return a is False and b is False, {"a": a, "b": b}
    check("S3_05 is_dev_workspace(None/空) 安全返回 False", c05)

    def c06():
        hint = imp.is_dev_workspace("/tmp/DeskPet/projects/abc")
        plain = imp.is_dev_workspace("/tmp/photos/2026/a")
        return hint is True and plain is False, {"hint": hint, "plain": plain}
    check("S3_06 is_dev_workspace 识别开发目录且不误伤普通路径", c06)

    check("S3_07 looks_like_instruction 非字符串不抛错",
          lambda: (imp.looks_like_instruction(12345) is False, repr(imp.looks_like_instruction(12345))))

    def c08():
        return (imp.looks_like_instruction("@bot hi") is True
                and imp.looks_like_instruction("```py") is True
                and imp.looks_like_instruction("今天去公园散步") is False), ""
    check("S3_08 looks_like_instruction 指令前缀/普通句判定", c08)

    check("S3_09 _text_parts 混合内容拼接",
          lambda: (imp._text_parts([{"text": "a"}, {"content": "b"}, "c", 123, None]) == "a b c",
                   repr(imp._text_parts([{"text": "a"}, {"content": "b"}, "c", 123, None]))))

    check("S3_10 _from_obj role 非字符串不抛错",
          lambda: (imp._from_obj({"role": 123, "content": "hi"}) == [], imp._from_obj({"role": 123, "content": "hi"})))

    def c11():
        a = imp._from_obj({"role": "user", "content": "秒时间", "time": 1700000000})
        b = imp._from_obj({"role": "user", "content": "坏时间", "time": "oops"})
        return a and a[0]["time"] == 1700000000000 and b and b[0]["time"] == 0, {"a": a, "b": b}
    check("S3_11 _from_obj 秒转毫秒、坏时间归 0", c11)

    def c12():
        r = imp._from_obj({"role": "user", "content": "负时间", "time": -5})
        return bool(r) and r[0]["time"] == 0, r
    check("S3_12 _from_obj 负时间戳归 0", c12)

    def c13():
        p = TMP / "imp_bad.jsonl"
        p.write_text('{坏行\n{"role":"user","content":"第一句","time":0}\n\n', encoding="utf-8")
        rows = imp._from_jsonl(str(p))
        return len(rows) == 1 and rows[0]["text"] == "第一句", rows
    check("S3_13 _from_jsonl 跳过坏行继续读", c13)

    def c14():
        p = TMP / "imp_list.JSON"
        p.write_text(json.dumps([{"role": "user", "content": "甲"}, {"role": "assistant", "text": "乙"}], ensure_ascii=False), encoding="utf-8")
        rows = imp.load_any(str(p))
        return len(rows) == 2 and [r["role"] for r in rows] == ["user", "assistant"], rows
    check("S3_14 load_any JSON 列表展平且大写扩展名可用", c14)

    def plan_case(items, **kw):
        return imp.plan(items, **kw)

    def c15():
        item = {"role": "user", "text": "昨天我去超市买了菜", "time": 1700000000000}
        z = plan_case([item], limit=0)
        n = plan_case([item], limit=-1)
        return z == [] and n == [], {"0": z, "-1": n}
    check("S3_15 plan limit<=0 返回空列表", c15)

    def c16():
        items = [None, "x", {"role": "user", "text": 12345}, {"role": "user", "text": ["昨天我去超市买了菜"]}]
        r = plan_case(items, limit=10)
        return r == [], r
    check("S3_16 plan 跳过非 dict/非字符串 text 项", c16)

    def c17():
        items = [
            {"role": "user", "text": "昨天我去超市买了菜", "time": "1700000000000"},
            {"role": "user", "text": "我最近喜欢看《三体》", "time": "oops"},
        ]
        r = plan_case(items, limit=10)
        ok = (len(r) == 2 and isinstance(r[0]["when"], int) and r[0]["when"] == 1700000000000
              and isinstance(r[1]["when"], int) and r[1]["when"] > 0)
        return ok, r
    check("S3_17 plan 数字字符串时间归一、坏时间回退整型当前时间", c17)

    def c18():
        long_pref = "我最近喜欢看《三体》" + "特别特别喜欢" * 10
        items = [
            {"role": "user", "text": "昨天我去超市买了菜", "time": 1000},
            {"role": "user", "text": "昨天我 去超市买了菜", "time": 1001},
            {"role": "user", "text": long_pref, "time": 1002},
            {"role": "assistant", "text": "昨天我去超市买了菜", "time": 1003},
        ]
        r = plan_case(items, limit=10)
        return (len(r) == 2 and r[0]["text"] == "昨天我去超市买了菜" and r[0]["kind"] == "anchor"
                and r[0]["salience"] == 0.8 and r[1]["kind"] == "preference"
                and r[1]["salience"] == 0.72 and len(r[1]["text"]) <= 60), r
    check("S3_18 plan 去重、截断、kind/salience 正常", c18)

    def c19():
        from app import db
        conn = db.get_conn()
        txt = "K678导入测试事件甲"
        with db._lock:
            conn.execute("DELETE FROM episodes WHERE what=?", (txt,))
            conn.commit()
        cands = [None, "x", {}, {"text": ""}, {"text": "   "},
                 {"text": txt, "when": 1700000000000, "tag": "测", "salience": 0.8}]
        created, skipped = imp.apply(cands)
        n1 = conn.execute("SELECT COUNT(*) FROM episodes WHERE what=?", (txt,)).fetchone()[0]
        created2, skipped2 = imp.apply([cands[-1]])
        n2 = conn.execute("SELECT COUNT(*) FROM episodes WHERE what=?", (txt,)).fetchone()[0]
        return created == 1 and n1 == 1 and created2 == 0 and skipped2 >= 1 and n2 == 1, {
            "first": [created, skipped, n1], "second": [created2, skipped2, n2]}
    check("S3_19 apply 跳过非法候选、合法落库、重复跳过", c19)

    def c20():
        from app import db
        conn = db.get_conn()
        raw = "   K678导入测试事件乙   "
        with db._lock:
            conn.execute("DELETE FROM episodes WHERE what=?", (raw.strip(),))
            conn.commit()
        created, skipped = imp.apply([{"text": raw, "when": "bad"}])
        row = conn.execute("SELECT what, when_time, salience, tag FROM episodes WHERE what=?",
                           (raw.strip(),)).fetchone()
        ok = (created == 1 and row is not None and row["what"] == raw.strip()
              and isinstance(row["when_time"], int) and row["when_time"] > 0
              and isinstance(row["salience"], float) and row["tag"] == "")
        return ok, {"created": created, "row": dict(row) if row else None}
    check("S3_20 apply 归一空白/坏时间/缺省字段", c20)


# ============================ S4 data_card + checkup + dream ============================

def _checkup_db(name, episodes=None, profiles=None, messages=0, diaries=0):
    p = TMP / name
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE messages(id TEXT)")
    con.execute("CREATE TABLE episodes(id TEXT, what TEXT, salience REAL, zone TEXT, last_accessed_at INTEGER, tag TEXT, status TEXT)")
    con.execute("CREATE TABLE user_profile(id TEXT, category TEXT, facet TEXT, value TEXT, confidence REAL, status TEXT)")
    con.execute("CREATE TABLE diaries(session_id TEXT, day TEXT)")
    for i in range(messages):
        con.execute("INSERT INTO messages(id) VALUES(?)", (f"m{i}",))
    for e in (episodes or []):
        con.execute("INSERT INTO episodes(id,what,salience,zone,last_accessed_at,tag,status) VALUES(?,?,?,?,?,?,?)",
                    (e.get("id", ""), e.get("what"), e.get("salience"), e.get("zone", "hot"),
                     e.get("last_accessed_at", 0), e.get("tag", ""), e.get("status", "active")))
    for pr in (profiles or []):
        con.execute("INSERT INTO user_profile(id,category,facet,value,confidence,status) VALUES(?,?,?,?,?,?)",
                    (pr.get("id", ""), pr.get("category"), pr.get("facet"), pr.get("value"),
                     pr.get("confidence", 0.9), pr.get("status", "active")))
    for i in range(diaries):
        con.execute("INSERT INTO diaries(session_id,day) VALUES(?,?)", ("s", f"2026-12-{i+1:02d}"))
    con.commit()
    con.close()
    return p


def s4():
    from app import db, settings_store
    from app.memory import data_card as dc
    from app.memory import checkup as cu
    from app.memory import dream as dr

    def c01():
        c = fresh_conn()
        r = dc.build(c, now_ms=123456)
        keys = {"ok", "generated_at", "counts", "changes", "proactive", "controls", "data_paths", "plain_lines"}
        return keys.issubset(r.keys()) and r["ok"] is True and r["generated_at"] == 123456 \
            and len(r["controls"]) >= 6 and len(r["data_paths"]) >= 4, list(r.keys())
    check("S4_01 data_card 结构完整且 generated_at 保留", c01)

    def c02():
        c = fresh_conn()
        r = dc.build(c, now_ms=0)
        return r.get("ok") is True and r.get("generated_at") == 0, r.get("generated_at")
    check("S4_02 data_card now_ms=0 保留", c02)

    def c03():
        c = fresh_conn()
        r = dc.build(c, now_ms="bad")
        return r.get("ok") is True and isinstance(r.get("generated_at"), int) and r["generated_at"] > 0, r.get("generated_at")
    check("S4_03 data_card now_ms 坏值安全回退当前时间", c03)

    def c04():
        r = dc.build(None)
        return r.get("ok") is True and all(v == 0 for v in r.get("counts", {}).values()), r.get("counts")
    check("S4_04 data_card conn=None 不抛错全零", c04)

    def c05():
        c = fresh_conn()
        c.execute("INSERT INTO episodes(id,session_id,what,status,created_at) VALUES('e1','s','一','active',1)")
        c.execute("INSERT INTO episodes(id,session_id,what,status,created_at) VALUES('e2','s','二','active',1)")
        c.execute("INSERT INTO episodes(id,session_id,what,status,created_at) VALUES('e3','s','三','archived',1)")
        c.execute("INSERT INTO user_profile(id,category,facet,value,status,created_at,updated_at) VALUES('p1','c','f','v','active',1,1)")
        c.execute("INSERT INTO user_profile(id,category,facet,value,status,created_at,updated_at) VALUES('p2','c','f','v2','archived',1,1)")
        c.execute("INSERT INTO memory_claims(id,kind,content,source_type,status,created_at,updated_at) VALUES('c1','偏好','喜欢猫','user_stated','active',1,1)")
        c.execute("INSERT INTO diaries(session_id,day,text,title,title_src,created_at) VALUES('s','2026-12-25','日记','标题','auto',1)")
        c.execute("INSERT INTO memory_candidates(id,session_id,kind,text,status,created_at) VALUES('mc1','s','fact','待定','pending',1)")
        c.execute("INSERT INTO permission_locks(id,scope_type,scope_key,active,created_at,updated_at) VALUES('l1','topic','x',1,1,1)")
        c.execute("INSERT INTO permission_locks(id,scope_type,scope_key,active,created_at,updated_at) VALUES('l2','topic','y',0,1,1)")
        c.execute("INSERT INTO profile_changes(id,category,new_value,said_at,created_at) VALUES('pc1','c','v',1,1)")
        c.execute("INSERT INTO deletion_audit(id,target_type,target_ids,mode,created_at) VALUES('da1','episode','e','delete',1)")
        c.execute("INSERT INTO summaries(id,session_id,from_seq,to_seq,summary,status,created_at) VALUES('su1','s',1,1,'摘要','active',1)")
        c.commit()
        r = dc.build(c, now_ms=9)
        cnt = r["counts"]
        ok = (cnt == {"episodes": 2, "profiles": 1, "claims": 1, "diaries": 1,
                      "candidates_pending": 1, "locks_active": 1}
              and r["changes"]["profile_changes"] == 1 and r["changes"]["deletions"] == 1
              and r["changes"]["compressions"] == 1)
        return ok, {"counts": cnt, "changes": r["changes"]}
    check("S4_05 data_card 只统计 active/pending/active lock 与变更数", c05)

    def c06():
        class Broken:
            def execute(self, *a, **k):
                raise RuntimeError("db gone")
        r = dc.build(Broken(), now_ms=5)
        return r.get("ok") is True and all(v == 0 for v in r.get("counts", {}).values()) \
            and r["changes"]["ledger_chain_ok"] is False, {"counts": r.get("counts"), "changes": r.get("changes")}
    check("S4_06 data_card 坏连接不抛错", c06)

    def c07():
        with mock.patch.object(dc._m1, "ensure_default_nofirst_config", return_value={"proactive_enabled": True}), \
             mock.patch.object(dc._m1, "budget_status", return_value=["not", "a", "dict"]):
            r = dc._safe_proactive(None)
        return r.get("enabled") is True and r.get("budget", {}).get("calls") == 0 \
            and r["budget"].get("limit_calls") is None, r
    check("S4_07 _safe_proactive budget 非 dict 安全回退", c07)

    def c08():
        with mock.patch.object(dc._ledger, "verify_ledger", return_value=None):
            r = dc.build(fresh_conn(), now_ms=6)
        return r.get("ok") is True and r["changes"]["ledger_chain_ok"] is False \
            and r["changes"]["ledger_events"] == 0, r.get("changes")
    check("S4_08 verify_ledger 返回非 dict 安全降级", c08)

    def c09():
        with mock.patch.object(dc._m1, "ensure_default_nofirst_config", return_value={"proactive_enabled": True}), \
             mock.patch.object(dc._m1, "budget_status", return_value={}):
            on = dc.build(fresh_conn(), now_ms=7)
        with mock.patch.object(dc._m1, "ensure_default_nofirst_config", return_value={"proactive_enabled": False}), \
             mock.patch.object(dc._m1, "budget_status", return_value={}):
            off = dc.build(fresh_conn(), now_ms=7)
        ok = any("开着的" in x for x in on["plain_lines"]) and any("关着的" in x for x in off["plain_lines"])
        return ok, {"on": on["plain_lines"][-1], "off": off["plain_lines"][-1]}
    check("S4_09 data_card 主动开关文案随状态变化", c09)

    check("S4_10 similar 空/空白基本判定",
          lambda: (cu.similar("", "abc") == 0.0 and cu.similar("今天 天气", "今天天气") == 1.0
                   and cu.similar("a", "ab") == 0.0,
                   [cu.similar("", "abc"), cu.similar("今天 天气", "今天天气"), cu.similar("a", "ab")]))

    def c11():
        r = cu.similar(123, "123")
        return isinstance(r, float) and abs(r - 1.0) < 1e-9, r
    check("S4_11 similar 非字符串输入安全转换", c11)

    def c12():
        try:
            cu.checkup(TMP / "no_such_checkup.db")
        except FileNotFoundError:
            return True, "FileNotFoundError"
        return False, "did not raise"
    check("S4_12 checkup 文件不存在抛 FileNotFoundError", c12)

    def c13():
        p = _checkup_db("chk_now0.db", episodes=[
            {"id": "e1", "what": "未来时间戳", "salience": 0.8, "zone": "hot", "last_accessed_at": 1000}])
        r = cu.checkup(p, now_ms=0)
        return r["problems"]["hot_stale"] == [], r["problems"]["hot_stale"]
    check("S4_13 checkup now_ms=0 保留且不把 1000 当过期", c13)

    def c14():
        p = _checkup_db("chk_bad_sal.db", episodes=[
            {"id": "e1", "what": "坏显著性", "salience": "oops", "zone": "warm", "last_accessed_at": 0}])
        r = cu.checkup(p, now_ms=10**12)
        bad = r["problems"]["bad_item"]
        return len(bad) == 1 and bad[0]["rid"] == 1 and bad[0]["salience"] == "oops", bad
    check("S4_14 checkup 坏 salience 文本不崩并记 bad_item", c14)

    def c15():
        p = _checkup_db("chk_bad_time.db", episodes=[
            {"id": "e1", "what": "坏时间", "salience": 0.8, "zone": "hot", "last_accessed_at": "oops"}])
        r = cu.checkup(p, now_ms=10**12)
        bad = r["problems"]["bad_item"]
        return len(bad) == 1 and r["problems"]["hot_stale"] == [], {"bad": bad, "stale": r["problems"]["hot_stale"]}
    check("S4_15 checkup 坏 last_accessed_at 不崩并记 bad_item", c15)

    def c16():
        p = _checkup_db("chk_bad_profile.db", profiles=[
            {"id": "p1", "category": "基本", "facet": "年龄", "value": 123, "confidence": 0.9},
            {"id": "p2", "category": "基本", "facet": "年龄", "value": "18", "confidence": 0.8}])
        r = cu.checkup(p, now_ms=10**12)
        conf = r["problems"]["profile_conflict"]
        return len(conf) == 1 and conf[0]["a"] == "123" and conf[0]["b"] == "18", conf
    check("S4_16 checkup 画像 value 非字符串不崩且能判冲突", c16)

    def c17():
        # Windows 文件名不允许 '?'（NTFS 直接建库都失败），改用合法但同样会触发
        # URI 编码问题的 '#'/'%'/' ' 组合验证只读打开。
        p = _checkup_db("check#%1 x.db")
        r = cu.checkup(p, now_ms=10**12)
        return r["messages"] == 0 and r["ok"] is True, {"db": r.get("db"), "ok": r.get("ok")}
    check("S4_17 checkup 路径含合法特殊字符(#/%/空格)仍可只读打开", c17)

    def c18():
        now = 10**12
        p = _checkup_db("chk_detect.db", episodes=[
            {"id": "d1", "what": "今天去公园散步了", "salience": 0.5, "zone": "hot", "last_accessed_at": now - 200 * DAY},
            {"id": "d2", "what": "今天去公园散步啦", "salience": 0.5, "zone": "hot", "last_accessed_at": now - 200 * DAY},
            {"id": "d3", "what": "", "salience": 0.5, "zone": "warm", "last_accessed_at": now},
            {"id": "d4", "what": "冷区高显著", "salience": 0.9, "zone": "cold", "last_accessed_at": now},
        ], profiles=[
            {"id": "p1", "category": "基本", "facet": "城市", "value": "合肥", "confidence": 0.9},
            {"id": "p2", "category": "基本", "facet": "城市", "value": "上海", "confidence": 0.8},
        ])
        r = cu.checkup(p, now_ms=now)
        cnt = r["counts"]
        ok = (r["ok"] is False and cnt.get("near_duplicate", 0) >= 1 and cnt.get("bad_item", 0) >= 1
              and cnt.get("hot_stale", 0) >= 2 and cnt.get("cold_high_salience", 0) == 1
              and cnt.get("profile_conflict", 0) == 1)
        return ok, {"counts": cnt, "ok": r["ok"]}
    check("S4_18 checkup 聚合重复/坏项/热区过期/冷区高显著/画像冲突", c18)

    def c19():
        from app.memory import store as _store
        conn = db.get_conn()
        sid = "s678_dream_a"
        _store.create_session(sid)
        conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM episodes WHERE session_id=?", (sid,))
        conn.execute("INSERT INTO messages(id,session_id,seq,role,content,time,status) VALUES('m678a',?,1,'user','普通消息K678',1,'normal')", (sid,))
        conn.execute("INSERT INTO episodes(id,session_id,what,salience,status,zone,created_at) VALUES('ep678a',?, '包含特殊线索的内容',0.5,'active','cold',1)", (sid,))
        conn.commit()
        r1 = dr.recall_by_clue(sid, "")
        r2 = dr.recall_by_clue(sid, "   ")
        r3 = dr.recall_by_clue(sid, "%")
        r4 = dr.recall_by_clue(sid, 12345)
        z = conn.execute("SELECT zone FROM episodes WHERE id='ep678a'").fetchone()["zone"]
        return (not any(x["hit"] for x in (r1, r2, r3, r4)) and z == "cold"), {"hits": [x["hit"] for x in (r1, r2, r3, r4)], "zone": z}
    check("S4_19 recall_by_clue 空/空白/通配/数字线索不误命中", c19)

    def c20():
        conn = db.get_conn()
        sid = "s678_dream_b"
        conn.execute("DELETE FROM episodes WHERE session_id=?", (sid,))
        conn.execute("INSERT INTO episodes(id,session_id,what,salience,status,zone,extraction_strength,last_accessed_at,created_at) VALUES('ep678b',?,'K678冷记忆线索',0.7,'active','cold',0.2,0,1)", (sid,))
        conn.commit()
        r = dr.recall_by_clue(sid, "冷记忆")
        row = conn.execute("SELECT zone, extraction_strength, last_accessed_at FROM episodes WHERE id='ep678b'").fetchone()
        ep = r["episodes"][0] if r.get("episodes") else {}
        return (r.get("hit") is True and row["zone"] == "hot" and row["extraction_strength"] == 1.0
                and row["last_accessed_at"] > 0 and ep.get("zone") == "hot"), {"resp": ep, "db": dict(row)}
    check("S4_20 recall_by_clue 冷区命中后激活且返回 zone=hot", c20)


# ============================ S5 backup + selfcheck ============================

def s5():
    from app.core import backup as bk
    from app.core import selfcheck as sc
    from app import db, settings_store

    backup_root = (TMP / "appdata" / "backup")
    files_dir = app_cfg.data_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "a.txt").write_text("hello-k678", encoding="utf-8")

    def c01():
        p = Path(bk.snapshot_data("base"))
        dbp = p / "deskpet.db"
        ok = p.is_dir() and p.resolve().parent == backup_root.resolve() and dbp.exists()
        if ok:
            c = sqlite3.connect(str(dbp))
            n = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            c.close()
            ok = n > 0
        return ok, str(p)
    check("S5_01 snapshot_data 生成可读数据库副本", c01)

    def c02():
        p = Path(bk.snapshot_data("base2"))
        f = p / "files" / "a.txt"
        return f.exists() and f.read_text(encoding="utf-8") == "hello-k678", str(f)
    check("S5_02 snapshot_data 递归复制 data/files", c02)

    def c03():
        with mock.patch.object(bk.time, "strftime", return_value="20260101_000000"):
            p1 = Path(bk.snapshot_data("collide"))
            p2 = Path(bk.snapshot_data("collide"))
            p3 = Path(bk.snapshot_data("collide"))
        names = [p.name for p in (p1, p2, p3)]
        return names == ["collide_20260101_000000", "collide_20260101_000000_2", "collide_20260101_000000_3"] \
            and all(p.is_dir() for p in (p1, p2, p3)), names
    check("S5_03 snapshot_data 同秒冲突追加 _2/_3", c03)

    def c04():
        p = Path(bk.snapshot_data("../evil"))
        return p.exists() and p.resolve().parent == backup_root.resolve() and p.name.startswith("evil_"), str(p)
    check("S5_04 snapshot_data reason 路径穿越被拦截", c04)

    def c05():
        p = Path(bk.snapshot_data("bad:name?*"))
        return p.exists() and p.resolve().parent == backup_root.resolve(), str(p)
    check("S5_05 snapshot_data reason 非法字符被清洗", c05)

    def c06():
        with mock.patch.object(app_cfg, "db_path", TMP / "missing_k678.db"):
            p = Path(bk.snapshot_data("nodb"))
        return p.is_dir() and not (p / "deskpet.db").exists(), str(p)
    check("S5_06 snapshot_data 数据库不存在仍安全返回", c06)

    def c07():
        bad = TMP / "corrupt_k678.db"
        bad.write_bytes(b"this is not a sqlite database")
        before = set(backup_root.glob("corrupt_*"))
        raised = False
        with mock.patch.object(app_cfg, "db_path", bad):
            try:
                bk.snapshot_data("corrupt")
            except Exception:
                raised = True
        after = set(backup_root.glob("corrupt_*")) - before
        tmp_clean = all(not (d / ".deskpet.db.tmp").exists() for d in after)
        return raised and tmp_clean, {"raised": raised, "dirs": [d.name for d in after], "tmp_clean": tmp_clean}
    check("S5_07 snapshot_data 坏库报错并清理临时库", c07)

    def c08():
        r = bk.prune("startup", root=TMP / "no_such_backup_root")
        return r.get("deleted") == 0 and r.get("freed") == 0 and r.get("kept") == 0, r
    check("S5_08 prune 根目录不存在安全返回零", c08)

    def c09():
        root = TMP / "pmin"
        root.mkdir(exist_ok=True)
        for i in range(5):
            (root / f"min_20260101_00000{i}").mkdir(exist_ok=True)
        with mock.patch.object(bk, "_policy", return_value={"keep_recent": 2, "keep_days": 2, "prune_min": 30}):
            r = bk.prune("min", root=root)
        return r.get("deleted") == 0 and r.get("kept") == 5 and len(list(root.iterdir())) == 5, r
    check("S5_09 prune 数量不超过 prune_min 不删除", c09)

    def c10():
        with mock.patch.object(settings_store, "load", return_value={
                "backup.keep_recent": 1, "backup.keep_days": 9999, "backup.prune_min": "abc"}):
            p1 = bk._policy()
        with mock.patch.object(settings_store, "load", return_value={"backup.keep_days": -5, "backup.keep_recent": True}):
            p2 = bk._policy()
        ok = (p1 == {"keep_recent": 3, "keep_days": 365, "prune_min": 30}
              and p2["keep_recent"] == 10 and p2["keep_days"] == 1)
        return ok, {"p1": p1, "p2": p2}
    check("S5_10 _policy 夹紧范围、坏值/布尔回默认", c10)

    def c11():
        root = TMP / "pkeep"
        root.mkdir(exist_ok=True)
        base = time.time()
        specs = [("old_6", 0), ("old_5", 3600), ("old_4", 86400), ("old_3", 2 * 86400),
                 ("old_2", 3 * 86400), ("old_1", 4 * 86400)]
        for name, ago in specs:
            d = root / name
            d.mkdir(exist_ok=True)
            (d / "blob.bin").write_bytes(b"x" * 100)
            ts = base - ago
            os.utime(d, (ts, ts))
        other = root / "other_20260101_000000"
        other.mkdir(exist_ok=True)
        with mock.patch.object(bk, "_policy", return_value={"keep_recent": 2, "keep_days": 2, "prune_min": 3}):
            r = bk.prune("old", root=root)
        remain = sorted(d.name for d in root.iterdir() if d.is_dir())
        ok = (r.get("kept") == 3 and r.get("deleted") == 3 and r.get("freed") == 300
              and remain == ["old_4", "old_5", "old_6", "other_20260101_000000"])
        return ok, {"r": r, "remain": remain}
    check("S5_11 prune 保留最近N+每日最新，只清本 reason", c11)

    def c12():
        root = TMP / "pdry"
        root.mkdir(exist_ok=True)
        base = time.time()
        for i in range(4):
            d = root / f"dry_20260101_00000{i}"
            d.mkdir(exist_ok=True)
            ts = base - i * 86400
            os.utime(d, (ts, ts))
        with mock.patch.object(bk, "_policy", return_value={"keep_recent": 1, "keep_days": 1, "prune_min": 0}):
            r = bk.prune("dry", root=root, dry_run=True)
        return r.get("deleted") == 3 and len(list(root.iterdir())) == 4, r
    check("S5_12 prune dry_run 只报不删", c12)

    def c13():
        root = TMP / "pall"
        root.mkdir(exist_ok=True)
        base = time.time()
        for name, ago in (("a_20260101_000000", 2 * 86400), ("a_20260101_000001_2", 0),
                          ("b_20260101_000000", 0)):
            d = root / name
            d.mkdir(exist_ok=True)
            ts = base - ago
            os.utime(d, (ts, ts))
        notes = root / "notes"
        notes.mkdir(exist_ok=True)
        with mock.patch.object(bk, "_policy", return_value={"keep_recent": 1, "keep_days": 1, "prune_min": 0}):
            r = bk.prune_all(root=root)
        ok = (set(r.keys()) == {"a", "b"} and r["a"]["deleted"] == 1 and r["a"]["kept"] == 1
              and r["b"]["deleted"] == 0 and r["b"]["kept"] == 1 and notes.exists()
              and not (root / "a_20260101_000000").exists() and (root / "a_20260101_000001_2").exists())
        return ok, {"res": r, "dirs": sorted(d.name for d in root.iterdir())}
    check("S5_13 prune_all 分组含 _2 后缀且不碰无关目录", c13)

    def c14():
        root = TMP / "palldry"
        root.mkdir(exist_ok=True)
        base = time.time()
        for i in range(2):
            d = root / f"c_20260101_00000{i}"
            d.mkdir(exist_ok=True)
            ts = base - i * 86400
            os.utime(d, (ts, ts))
        with mock.patch.object(bk, "_policy", return_value={"keep_recent": 1, "keep_days": 1, "prune_min": 0}):
            r = bk.prune_all(dry_run=True, root=root)
        return r.get("c", {}).get("deleted") == 1 and len(list(root.iterdir())) == 2, r
    check("S5_14 prune_all dry_run 只报不删", c14)

    def c15():
        with mock.patch.object(sc, "_check_db", return_value={"ok": True, "ms": 1, "messages": 3, "missing": []}), \
             mock.patch.object(sc, "_check_model", return_value={"ok": True, "ms": 1, "provider": "mock", "model": "m", "host": "h"}), \
             mock.patch.object(sc, "_check_tunnel", return_value={"ok": True, "available": False, "url": "", "ms": 1}):
            out = sc.run()
        ok = (out.get("db", {}).get("ok") is True and out.get("model", {}).get("ok") is True
              and out.get("tunnel", {}).get("ok") is True and isinstance(out.get("at"), str)
              and isinstance(out.get("ms"), int) and sc._LAST.get("at") == out.get("at"))
        return ok, {k: out.get(k) for k in ("at", "ms", "db", "model", "tunnel")}
    check("S5_15 selfcheck.run 返回完整结构并写入 _LAST", c15)

    def c16():
        with mock.patch.object(sc, "_check_db", return_value={"ok": True, "ms": 1, "messages": 1, "missing": []}), \
             mock.patch.object(sc, "_check_model", return_value={"ok": True, "ms": 1, "provider": "mock", "model": "m", "host": "h"}), \
             mock.patch.object(sc, "_check_tunnel", return_value={"ok": True, "available": False, "url": "", "ms": 1}):
            sc.run()
        a = sc.last()
        a["db"]["ok"] = False
        b = sc.last()
        return b.get("db", {}).get("ok") is True, b.get("db")
    check("S5_16 selfcheck.last 返回隔离副本不被外部污染", c16)

    def c17():
        import app.llm.client as llm_client
        secret = "sk-plainsecret123456K678"
        cur = {"key": secret, "base_url": "https://x", "api_key": secret, "model": "m", "host": "h", "provider": "doubao"}
        with mock.patch.object(llm_client, "current_model", return_value=cur), \
             mock.patch.object(llm_client, "has_usable_model", return_value=True, create=True):
            r = sc._check_model()
        blob = json.dumps(r, ensure_ascii=False)
        return r.get("provider") == "doubao" and secret not in blob, r
    check("S5_17 _check_model 用 provider 字段且不泄露明文 key", c17)

    def c18():
        import app.llm.client as llm_client
        with mock.patch.object(llm_client, "current_model", return_value=["bad"]), \
             mock.patch.object(llm_client, "has_usable_model", return_value=False, create=True):
            r = sc._check_model()
        return r.get("ok") is False and "reason" not in r and r.get("provider") == "" and r.get("model") == "", r
    check("S5_18 _check_model current_model 非 dict 安全归一", c18)

    def c19():
        from app.tools import tunnel
        with mock.patch.object(tunnel, "current_url", side_effect=RuntimeError("tunnel down")):
            r = sc._check_tunnel()
        return r.get("ok") is True and r.get("available") is False, r
    check("S5_19 _check_tunnel 异常仍 ok=True 且 available=False", c19)

    def c20():
        c = fresh_conn()
        c.execute("DROP TABLE episodes")
        with mock.patch.object(db, "get_conn", return_value=c):
            a = sc._check_db()
        class BadConn:
            def execute(self, *a, **k):
                raise RuntimeError("boom")
        with mock.patch.object(db, "get_conn", return_value=BadConn()):
            b = sc._check_db()
        ok = (a.get("ok") is False and "episodes" in a.get("missing", [])
              and b.get("ok") is False and "RuntimeError" in b.get("reason", ""))
        return ok, {"a": a, "b": b}
    check("S5_20 _check_db 缺表与坏连接均返回 ok=False 不抛错", c20)


def main() -> int:
    from app import db

    db.get_root_conn()
    db.get_conn()

    run_group("S1", 20, s1)
    run_group("S2", 20, s2)
    run_group("S3", 20, s3)
    run_group("S4", 20, s4)
    run_group("S5", 20, s5)

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    groups = {}
    for r in RESULTS:
        g = r["name"].split("_", 1)[0]
        groups.setdefault(g, [0, 0])
        groups[g][1] += 1
        if r["ok"]:
            groups[g][0] += 1
    out = {
        "suite": "K678",
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "groups": groups,
        "failed_names": [r["name"] for r in RESULTS if not r["ok"]],
        "results": RESULTS,
    }
    default_out = ROOT / "eval" / "autonomy" / "k678_rounds.json"
    out_path = Path(os.environ.get("K678_ROUNDS_OUT", str(default_out)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK678 {passed}/{total} PASS | groups={groups} | out={out_path}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())