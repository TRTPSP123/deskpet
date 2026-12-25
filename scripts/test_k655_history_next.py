# -*- coding: utf-8 -*-
"""K655 主动开口回看：审计分页加载更多 + 数值/异常行容错。

运行：python -X utf8 scripts/test_k655_history_next.py
输出：eval/autonomy/k655_history_next.json
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k655-test-"))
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

from app.tasks import decision_gate as dg  # noqa: E402
from app.api import proactive_audit as proactive_audit_api  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def _new_audit_conn(create: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    if create:
        conn.execute(
            """
            CREATE TABLE proactive_decision_audit (
                id TEXT PRIMARY KEY, session_id TEXT, rule_type TEXT, allow INTEGER,
                reason TEXT, score REAL, posture_card TEXT, shadow INTEGER,
                features_json TEXT, reasons_json TEXT, created_at INTEGER
            )
            """
        )
    return conn


def _insert_row(conn, rid: str, *, session="s-a", allow=1, shadow=0, score=79.0,
                features_json='{"importance":7,"memory_recency":0.8,"confidence":0.9,"scene_prototype":"active_chat","scene_prototype_label":"正在聊","scene_prototype_why":"对方正在聊"}',
                reasons_json='[]', created_at=1000, rule_type="contextual", posture="继续聊") -> None:
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, "
        "posture_card, shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (rid, session, rule_type, allow, "reason-" + rid, score, posture, shadow,
         features_json, reasons_json, created_at),
    )


def _seed_25() -> sqlite3.Connection:
    conn = _new_audit_conn()
    base = 1798000000000
    for i in range(25):
        _insert_row(
            conn, "r%02d" % i,
            session="s-a" if i % 2 == 0 else "s-b",
            allow=1 if i % 3 == 0 else 0,
            shadow=1 if i % 4 == 0 else 0,
            score=70.0 + (i % 10),
            reasons_json='["冷却中"]' if i % 2 else '[]',
            created_at=base + i * 1000,
        )
    conn.commit()
    return conn


def _base(**kw) -> dict:
    base = {
        "presence": "active", "hour": 15, "trigger": "contextual", "importance": 7,
        "memory_recency": 0.8, "confidence": 0.9, "minutes_since_last": 999,
        "today_count": 0, "ignored_streak": 0, "dont_mention": False,
        "user_stopped": False, "due_ok": True, "receptive": True,
        "topic_repeated": False, "safety": False, "fullscreen": False,
        "has_concrete_reason": True, "text": "你昨天说的那个方案我记着呢，今天要接着弄吗？",
    }
    base.update(kw)
    return base


def main() -> None:
    # 1. 数值容错（K655 修复：之前 float('nan')/True 会漏过）
    ck("_num 拒绝 NaN", dg._num(float("nan"), 5) == 5.0)
    ck("_num 拒绝 ±Inf", dg._num(float("inf"), 5) == 5.0 and dg._num(float("-inf"), 5) == 5.0)
    ck("_num 拒绝 bool", dg._num(True, 5) == 5.0 and dg._num(False, 5) == 5.0)
    ck("_num 正常数字/数字串", dg._num("7.5", 5) == 7.5 and dg._num(0, 5) == 0.0)
    ck("_int 拒绝 bool/NaN", dg._int(True, 15) == 15 and dg._int(float("nan"), 15) == 15 and dg._int("12.9", 15) == 12)
    ck("_flag 兼容 SQLite/字符串/坏值", dg._flag("0") is False and dg._flag("1") is True
       and dg._flag("true") is True and dg._flag(2) is True and dg._flag(float("nan")) is False
       and dg._flag({}) is False)

    # 2. 分值拆解：NaN/Inf/bool 走缺省，且与 score_of 一致
    weird = {"importance": float("nan"), "memory_recency": float("inf"), "confidence": True}
    parts_weird = dg.score_parts(weird)
    ck("NaN/Inf/bool 分值走缺省", parts_weird == dg.score_parts({}) == {
        "importance": 20.0, "memory_recency": 15.0, "confidence": 24.0, "total": 59.0}, parts_weird)
    ck("NaN 时 score_of 也走缺省", dg.score_of(weird) == 59.0, dg.score_of(weird))
    ck("非 dict 输入安全", dg.score_parts(None) == dg.score_parts([]) == dg.score_parts("x") == dg.score_parts({})
       and dg.score_of(None) == dg.score_of([]) == 59.0)
    ck("超大数字不产生 Inf", math.isfinite(dg.score_parts({"importance": "1e309", "memory_recency": 1, "confidence": 1})["total"]))
    ev_nan = dg.evaluate(_base(importance=float("nan"), memory_recency=float("inf"), confidence=True))
    ck("evaluate 坏分值仍有限且拆解等于总分",
       math.isfinite(ev_nan["score"]) and ev_nan["score_parts"]["total"] == ev_nan["score"]
       and ev_nan["score"] == 59.0, {"score": ev_nan["score"], "parts": ev_nan["score_parts"]})

    # 3. explain_audit_row 异常行/类型错位
    r_list = {"features_json": "[1,2,3]", "reasons_json": '["ok"]', "allow": 1, "score": 70, "created_at": 100}
    e_list = dg.explain_audit_row(r_list)
    ck("features_json 为 JSON 列表时不炸", e_list["features"] == {} and e_list["scene_prototype"] == "gentle_default"
       and e_list["score_parts"] is None, e_list)
    e_rdict = dg.explain_audit_row({"features_json": "{}", "reasons_json": '{"a":1}', "score": 70, "created_at": 100})
    ck("reasons_json 为 JSON 对象时不炸", e_rdict["reasons"] == [] and e_rdict["human_reasons"] == [])
    e_raw = dg.explain_audit_row({"features_json": [1, 2], "reasons_json": {"a": 1}, "score": 70, "created_at": 100})
    ck("已是 list/dict 的错位类型也不炸", e_raw["features"] == {} and e_raw["reasons"] == [])
    e_mixed = dg.explain_audit_row({"features_json": "{}", "reasons_json": '["a", null, {"x":1}, [2], 3]',
                                   "score": 70, "created_at": 100})
    ck("reasons 基础类型混合时过滤脏项", e_mixed["reasons"] == ["a", "3"]
       and len(e_mixed["human_reasons"]) == 2, e_mixed["reasons"])
    e_badnum = dg.explain_audit_row({"features_json": "{}", "reasons_json": "[]", "allow": "0", "shadow": "true",
                                    "score": "nan", "created_at": "bad"})
    ck("坏 score/created_at/字符串 flag 容错", e_badnum["score"] == 0.0 and e_badnum["created_at"] == 0
       and e_badnum["allow"] is False and e_badnum["shadow"] is True, e_badnum)
    e_numstr = dg.explain_audit_row({"features_json": "{}", "reasons_json": "[]", "allow": 1,
                                    "score": "75.5", "created_at": "12345.9"})
    ck("数字字符串 score/created_at 可用", e_numstr["score"] == 75.5 and e_numstr["created_at"] == 12345
       and e_numstr["allow"] is True)
    feats_none = '{"importance":null,"memory_recency":0.8,"confidence":0.9}'
    e_none = dg.explain_audit_row({"features_json": feats_none, "reasons_json": "[]", "score": 70, "created_at": 1})
    feats_bool = '{"importance":true,"memory_recency":0.8,"confidence":0.9}'
    e_bool = dg.explain_audit_row({"features_json": feats_bool, "reasons_json": "[]", "score": 70, "created_at": 1})
    e_nanfeat = dg.explain_audit_row({"features_json": '{"importance":NaN,"memory_recency":0.8,"confidence":0.9}',
                                     "reasons_json": "[]", "score": 70, "created_at": 1})
    ck("特征缺值/bool/NaN 不伪造拆解", e_none["score_parts"] is None and e_bool["score_parts"] is None
       and e_nanfeat["score_parts"] is None)
    e_strfeat = dg.explain_audit_row({"features_json": '{"importance":"7","memory_recency":"0.8","confidence":"0.9"}',
                                     "reasons_json": "[]", "score": 79, "created_at": 1})
    ck("数字字符串特征可拆解且合计一致", e_strfeat["score_parts"] is not None
       and e_strfeat["score_parts"]["total"] == 79.0 and e_strfeat["score_parts"] == dg.score_parts(_base()),
       e_strfeat["score_parts"])

    # 4. audit_summary 脏条目容错
    dirty = [
        {"allow": 1, "shadow": "1", "scene_prototype": "a", "scene_label": "甲", "created_at": "bad"},
        {"allow": "0", "shadow": 0, "scene_prototype": "b", "scene_label": "乙", "created_at": -5},
        {"allow": True, "shadow": False, "scene_prototype": "a", "scene_label": "甲", "created_at": 200},
        "junk", None, 3,
    ]
    ds = dg.audit_summary(dirty)
    ck("summary 跳过非 dict/坏时间并统计正确", ds == {
        "total": 3, "allow": 2, "deny": 1, "shadow": 1,
        "scenes": [{"id": "a", "label": "甲", "count": 2}, {"id": "b", "label": "乙", "count": 1}],
        "last_at": 200}, ds)
    ds0 = dg.audit_summary([{"allow": True, "created_at": "bad"}, {"allow": False, "created_at": 0}])
    ck("summary 无有效时间时 last_at=0", ds0["last_at"] == 0 and ds0["allow"] == 1 and ds0["deny"] == 1, ds0)

    # 5. 分页：25 条走三页、顺序、去重、结束标记
    conn = _seed_25()
    p1 = dg.list_recent_page(conn, limit=10, offset=0)
    p2 = dg.list_recent_page(conn, limit=10, offset=10)
    p3 = dg.list_recent_page(conn, limit=10, offset=20)
    p4 = dg.list_recent_page(conn, limit=10, offset=30)
    ids1 = [x["id"] for x in p1["items"]]
    ids2 = [x["id"] for x in p2["items"]]
    ids3 = [x["id"] for x in p3["items"]]
    ck("分页第一页 10 条且还有更多", p1["limit"] == 10 and p1["offset"] == 0 and p1["has_more"] is True
       and ids1 == ["r24", "r23", "r22", "r21", "r20", "r19", "r18", "r17", "r16", "r15"], ids1)
    ck("分页第二页接续且还有更多", p2["has_more"] is True
       and ids2 == ["r14", "r13", "r12", "r11", "r10", "r09", "r08", "r07", "r06", "r05"], ids2)
    ck("分页第三页尾页 5 条且结束", p3["has_more"] is False and p3["offset"] == 20
       and ids3 == ["r04", "r03", "r02", "r01", "r00"], ids3)
    ck("越界 offset 返回空且无更多", p4["items"] == [] and p4["has_more"] is False and p4["offset"] == 30)
    all_ids = [x["id"] for x in (p1["items"] + p2["items"] + p3["items"])]
    ck("三页拼起来 25 条不重不漏", len(all_ids) == 25 and len(set(all_ids)) == 25)

    # 6. 分页参数夹紧
    q1 = dg.list_recent_page(conn, limit=0, offset=0)
    q2 = dg.list_recent_page(conn, limit=999, offset=0)
    q3 = dg.list_recent_page(conn, limit="bad", offset="bad")
    q4 = dg.list_recent_page(conn, limit=True, offset=True)
    q5 = dg.list_recent_page(conn, limit=5, offset=-9)
    q6 = dg.list_recent_page(conn, limit=5, offset=10 ** 9)
    ck("limit 夹紧 1..200，坏值/布尔回 50", q1["limit"] == 1 and q1["has_more"] is True
       and q2["limit"] == 200 and q2["has_more"] is False
       and q3["limit"] == 50 and q4["limit"] == 50, [q1["limit"], q2["limit"], q3["limit"], q4["limit"]])
    ck("offset 负数/坏值/布尔回 0，过大夹 1000000", q5["offset"] == 0 and q5["items"][0]["id"] == "r24"
       and q6["offset"] == 1000000 and q6["items"] == [], [q5["offset"], q6["offset"]])

    # 7. 会话过滤 + 排序并列
    sa1 = dg.list_recent_page(conn, limit=5, offset=0, session_id=" s-a ")
    ck("会话过滤去空白且分页", sa1["has_more"] is True and len(sa1["items"]) == 5
       and all(x["session_id"] == "s-a" for x in sa1["items"]), [x["id"] for x in sa1["items"]])
    sa_all = []
    off = 0
    while True:
        pg = dg.list_recent_page(conn, limit=5, offset=off, session_id="s-a")
        sa_all.extend(x["id"] for x in pg["items"])
        if not pg["has_more"]:
            break
        off += pg["count"] if "count" in pg else len(pg["items"])
    ck("会话过滤翻完 13 条", len(sa_all) == 13 and len(set(sa_all)) == 13
       and sa_all[0] == "r24" and sa_all[-1] == "r00", sa_all)
    conn_tie = _new_audit_conn()
    _insert_row(conn_tie, "ta", created_at=5000)
    _insert_row(conn_tie, "tb", created_at=5000)
    conn_tie.commit()
    tie_ids = [x["id"] for x in dg.list_recent_page(conn_tie, limit=10)["items"]]
    ck("同时间戳按 id 倒序稳定", tie_ids == ["tb", "ta"], tie_ids)

    # 8. list_recent 兼容包装 + 严格错误
    lr = dg.list_recent(conn, limit=3, offset=2)
    ck("list_recent 包装兼容 offset", [x["id"] for x in lr] == ["r22", "r21", "r20"], [x["id"] for x in lr])
    conn.close()
    ck("list_recent 包装对坏连接仍返回空列表", dg.list_recent(conn, limit=3) == [])
    try:
        dg.list_recent_page(conn, limit=3)
        strict_raised = False
    except Exception:
        strict_raised = True
    ck("list_recent_page 对坏连接上抛异常", strict_raised)

    # 9. API：正常分页/夹紧/过滤/空/错误
    conn2 = _seed_25()
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn2):
        out = proactive_audit_api.list_proactive_audit(limit=10, offset=10)
    ck("API 分页字段完整", out["ok"] is True and out["count"] == 10 and out["limit"] == 10
       and out["offset"] == 10 and out["has_more"] is True
       and [x["id"] for x in out["items"]][0] == "r14"
       and out["summary"] == dg.audit_summary(out["items"]) and out["summary_scope"] == "items", out.get("summary"))
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn2):
        out_clamp = proactive_audit_api.list_proactive_audit(limit=999, offset=-3)
    ck("API limit/offset 夹紧", out_clamp["ok"] is True and out_clamp["limit"] == 200
       and out_clamp["offset"] == 0 and out_clamp["count"] == 25 and out_clamp["has_more"] is False)
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn2):
        out_sid = proactive_audit_api.list_proactive_audit(limit=5, offset=0, session_id="s-a")
        out_none = proactive_audit_api.list_proactive_audit(limit=5, session_id="nobody")
    ck("API 会话过滤/无记录", out_sid["count"] == 5 and out_sid["has_more"] is True
       and all(x["session_id"] == "s-a" for x in out_sid["items"])
       and out_none["ok"] is True and out_none["count"] == 0 and out_none["has_more"] is False
       and out_none["summary"]["total"] == 0)
    out_json = json.dumps(out, ensure_ascii=False, allow_nan=False)
    ck("API 正常结果可严格 JSON 序列化", len(out_json) > 100)

    conn_empty = _new_audit_conn(create=False)
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn_empty):
        out_sql_err = proactive_audit_api.list_proactive_audit(limit=5)
    ck("SQL 错误不再伪装成空结果", out_sql_err["ok"] is False and "no such table" in out_sql_err.get("error", "")
       and out_sql_err["items"] == [] and out_sql_err["summary"]["total"] == 0
       and out_sql_err["summary_scope"] == "items" and out_sql_err["has_more"] is False, out_sql_err)
    with mock.patch.object(proactive_audit_api.db, "get_conn", side_effect=RuntimeError("db down")):
        out_err = proactive_audit_api.list_proactive_audit(limit=5, offset=7)
    ck("连接异常带 offset/summary_scope", out_err["ok"] is False and out_err["offset"] == 7
       and out_err["limit"] == 5 and out_err["summary"]["total"] == 0 and out_err["summary_scope"] == "items"
       and "db down" in out_err["error"], out_err)
    ck("API 错误结果可严格 JSON 序列化", len(json.dumps(out_sql_err, ensure_ascii=False, allow_nan=False)) > 50)

    # 10. record_decision 遇到 NaN 特征不写坏 score
    conn3 = _new_audit_conn()
    r_nan = dg.record_decision(conn3, session_id="s-nan", rule_type="contextual",
                               features=_base(importance=float("nan"), memory_recency=float("inf")),
                               now_ms=1798000000000, shadow=True)
    conn3.commit()
    rows_nan = dg.list_recent_page(conn3, limit=5)["items"]
    ck("record_decision 对 NaN 特征写出有限 score", math.isfinite(r_nan["score"]) and r_nan["score"] == 62.0
       and rows_nan[0]["score"] == 62.0 and rows_nan[0]["score_parts"] is None,
       {"score": r_nan["score"], "stored": rows_nan[0]["score"], "parts": rows_nan[0]["score_parts"]})

    # 11. 页面静态 + 语法
    page = (ROOT / "web" / "proactive.html").read_text(encoding="utf-8")
    ck("回看页有加载更多按钮与状态", 'id="loadMore"' in page and "加载更早的记录" in page
       and "加载中…" in page and "还有更早记录" in page and "已到最早一条" in page)
    ck("回看页分页/去重/合并汇总实现", "loadedOffset" in page and "has_more" in page and "offset" in page
       and "appendUnique" in page and "function summarize" in page and "retryMore && hasMore" in page)
    ck("加载更多失败保留已有列表", "keepList && allItems.length" in page
       and "if (retryMore && hasMore) loadMore();" in page)
    ck("回看页仍只用 textContent 且无写请求/外链", "innerHTML" not in page
       and "method:" not in page and "POST" not in page and "PUT" not in page and "DELETE" not in page
       and "<script src" not in page.lower() and "<link" not in page.lower())
    html = page
    blocks = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S | re.I)
    node_detail = []
    node_ok = True
    for i, (attrs, body) in enumerate(blocks):
        if "src=" in attrs.lower() or "application/json" in attrs.lower():
            continue
        tmp_js = TMP / ("proactive_%d.js" % i)
        tmp_js.write_text(body, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        node_detail.append("proactive#%d rc=%s" % (i, r.returncode))
        if r.returncode != 0:
            node_ok = False
            node_detail.append((r.stderr or "")[:300])
    ck("回看页内联 JS 通过 node --check", node_ok, "; ".join(node_detail))

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = ROOT / "eval" / "autonomy" / "k655_history_next.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "feature": "K655 proactive audit history: pagination/load-more + malformed row/number hardening",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK655 history next: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()