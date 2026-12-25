# -*- coding: utf-8 -*-
"""K654 继续完善：主动开口回看页 + 分值拆解 + 纯图片巡游/隐藏暂停加固。

运行：python -X utf8 scripts/test_k654_next.py
输出：eval/autonomy/k654_next.json
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k654-test-"))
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
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:200] if detail != "" else ""), flush=True)


def _new_audit_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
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
    # 1. 分值拆解纯函数
    b = _base()
    parts = dg.score_parts(b)
    ck("分值拆解基础值", parts == {"importance": 28.0, "memory_recency": 24.0, "confidence": 27.0, "total": 79.0}, parts)
    ck("分值拆解合计等于 score_of", parts["total"] == dg.score_of(b), {"parts": parts, "score": dg.score_of(b)})
    parts_lo = dg.score_parts({"importance": 0, "memory_recency": -2, "confidence": -1})
    ck("分值拆解负值夹紧", parts_lo == {"importance": 0.0, "memory_recency": 0.0, "confidence": 0.0, "total": 0.0}, parts_lo)
    parts_hi = dg.score_parts({"importance": 10, "memory_recency": 2, "confidence": 2})
    ck("分值拆解上限 100", parts_hi == {"importance": 40.0, "memory_recency": 30.0, "confidence": 30.0, "total": 100.0}, parts_hi)
    parts_bad = dg.score_parts({"importance": "x", "memory_recency": None, "confidence": "oops"})
    ck("分值拆解坏值走默认", parts_bad["total"] == 59.0 and parts_bad == dg.score_parts({}), parts_bad)
    parts_over = dg.score_parts({"importance": 12, "memory_recency": 1, "confidence": 1})
    ck("重要度不夹紧与旧评分一致", parts_over["total"] == dg.score_of({"importance": 12, "memory_recency": 1, "confidence": 1}), parts_over)

    # 2. evaluate 结果附加 score_parts 且不改变放行结论
    ev = dg.evaluate(_base())
    ck("evaluate 放行带分值拆解", ev["allow"] is True and ev["score_parts"]["total"] == ev["score"], ev.get("score_parts"))
    ev_focus = dg.evaluate(_base(presence="focus"))
    ck("evaluate 拦截也带分值拆解", ev_focus["allow"] is False and ev_focus["score_parts"]["total"] == ev_focus["score"], ev_focus.get("score_parts"))
    ev_safety = dg.evaluate(_base(safety=True, user_stopped=True))
    ck("安全拦截路径也带分值拆解", ev_safety["allow"] is False and ev_safety["score_parts"]["total"] == ev_safety["score"])
    ev_empty = dg.evaluate({})
    ck("空特征评估仍有默认拆解", ev_empty["score_parts"]["total"] == ev_empty["score"] == 59.0, ev_empty.get("score_parts"))

    # 3. record_decision / explain_audit_row
    conn = _new_audit_conn()
    t0 = 1798001000000
    r1 = dg.record_decision(conn, session_id="s-a", rule_type="contextual", features=_base(),
                            now_ms=t0, shadow=True)
    ck("record 返回分值拆解", r1["allow"] is True and r1["score_parts"]["total"] == 79.0, r1.get("score_parts"))
    r2 = dg.record_decision(conn, session_id="s-b", rule_type="event_due",
                            features=_base(trigger="due_event", importance=9, receptive=False),
                            now_ms=t0 + 1000, shadow=False)
    r3 = dg.record_decision(conn, session_id="s-a", rule_type="contextual", features=_base(user_stopped=True),
                            now_ms=t0 + 2000, shadow=True)
    ck("record 拦截/放行结果未被拆解改变", r1["allow"] is True and r2["allow"] is True and r3["allow"] is False)
    conn.commit()
    rows = dg.list_recent(conn)
    ck("explain 返回分值拆解", rows[0]["score_parts"] == r3["score_parts"]
       and rows[0]["score_parts"]["total"] == rows[0]["score"], rows[0].get("score_parts"))
    ck("explain 旧行/新行都带拆解", all(x.get("score_parts") and x["score_parts"]["total"] == x["score"] for x in rows),
       [x.get("score_parts") for x in rows])
    ck("拆解不写进人话解释句", "重要度" not in rows[0]["explanation"] and "场景：" in rows[0]["explanation"], rows[0]["explanation"])

    # 坏 JSON / 缺字段
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, posture_card, "
        "shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("bad-1", "s-bad", "thought", 0, "空洞模板问候", 70, "安静陪着", 0,
         "{not json", "not json", t0 - 1000),
    )
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, posture_card, "
        "shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("partial-1", "s-part", "thought", 0, "冷却中", 60, "安静陪着", 1,
         json.dumps({"presence": "active", "importance": 5}, ensure_ascii=False), "[]", t0 - 2000),
    )
    conn.commit()
    bad = dg.list_recent(conn, session_id="s-bad")[0]
    ck("坏 JSON 不炸且不伪造拆解", bad["score_parts"] is None and bad["score"] == 70.0, bad["score_parts"])
    part = dg.list_recent(conn, session_id="s-part")[0]
    ck("缺特征字段不伪造拆解", part["score_parts"] is None and part["shadow"] is True, part["score_parts"])

    # 4. audit_summary
    summ = dg.audit_summary(rows)
    ck("summary 计数", summ["total"] == 3 and summ["allow"] == 2 and summ["deny"] == 1 and summ["shadow"] == 2, summ)
    ck("summary 场景分布", [(x["id"], x["count"]) for x in summ["scenes"]] == [("boundary_quiet", 1), ("due_followup", 1), ("active_chat", 1)]
       or sum(x["count"] for x in summ["scenes"]) == 3, summ["scenes"])
    ck("summary 场景按数量降序/名字兜底",
       dg.audit_summary([{"scene_prototype": "b", "scene_label": "乙"}, {"scene_prototype": "a", "scene_label": "甲"},
                         {"scene_prototype": "a", "scene_label": "甲"}])["scenes"][0]["id"] == "a")
    ck("summary 空列表", dg.audit_summary([]) == {"total": 0, "allow": 0, "deny": 0, "shadow": 0,
                                                "scenes": [], "last_at": 0}, dg.audit_summary([]))
    ck("summary 最近时间", summ["last_at"] == t0 + 2000, summ["last_at"])

    # 5. API 返回 summary / 过滤 / 异常
    conn.commit()
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn):
        out = proactive_audit_api.list_proactive_audit(limit=2)
    ck("API 带 summary 与范围说明", out["ok"] is True and out["count"] == 2
       and out["summary"] == dg.audit_summary(out["items"]) and out["summary_scope"] == "items", out.get("summary"))
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn):
        out_empty = proactive_audit_api.list_proactive_audit(limit=5, session_id="nobody")
    ck("API 无记录时 summary 归零", out_empty["ok"] is True and out_empty["count"] == 0
       and out_empty["summary"]["total"] == 0 and out_empty["summary"]["scenes"] == [])
    with mock.patch.object(proactive_audit_api.db, "get_conn", side_effect=RuntimeError("db down")):
        out_err = proactive_audit_api.list_proactive_audit(limit=5)
    ck("API 异常带空 summary", out_err["ok"] is False and out_err["summary"]["total"] == 0
       and "db down" in out_err["error"], out_err)

    # 6. 前端回看页静态验收
    page_path = ROOT / "web" / "proactive.html"
    page = page_path.read_text(encoding="utf-8") if page_path.exists() else ""
    ck("回看页存在且标题正确", bool(page) and "小桌 · 主动开口回看" in page)
    ck("回看页只读请求审计 API", '"/api/proactive/audit"' in page and "limit" in page and "session_id" in page)
    ck("回看页不发送写请求", "method:" not in page and "POST" not in page and "PUT" not in page and "DELETE" not in page)
    ck("回看页不拼 innerHTML（防注入）", "innerHTML" not in page and page.count("textContent") >= 8)
    ck("回看页分值拆解三因子", "重要度（40%）" in page and "记忆新鲜度（30%）" in page and "把握（30%）" in page
       and "score_parts" in page)
    ck("回看页解释与细节", "影子评估" in page and "看细节（原因与特征）" in page and "为什么算这个场景" in page
       and "原始特征（给工程师看）" in page)
    ck("回看页空状态/错误重试", "还没有主动开口审计记录" in page and "重试" in page and "读取失败" in page)
    ck("回看页限制 1..200 与刷新型保护", "Math.max(1, Math.min(200, limitNum))" in page and 'role="alert"' in page)
    ck("回看页不引用外部脚本/样式", "<script src" not in page.lower() and "<link" not in page.lower())
    health = (ROOT / "web" / "health.html").read_text(encoding="utf-8")
    ck("体检页加入口", 'href="/proactive.html"' in health and "主动开口回看" in health and "proactiveBtn" in health)
    index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    ck("设置页数据区加入口", 'href="/proactive.html"' in index_html and "主动开口回看" in index_html)

    # 7. shell.html 纯图片巡游 + 隐藏暂停运行态加固静态验收
    shell = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    ck("纯图片动作跳过视频时长探测", "K654：纯图片/GIF 动作没有视频时长" in shell
       and "if (!/\\.(webm|mp4|mov|m4v)(\\?|$)/i.test(url)) return Promise.resolve(0);" in shell)
    ck("隐藏期新视频统一延迟播放", "PET_POWER_HIDDEN" in shell and "function petPowerDefer" in shell
       and "deferredPlays" in shell and "window.__petPower.hidden" in shell)
    ck("隐藏期 MutationObserver 补暂停", "new MutationObserver" in shell and "petPowerPauseVideos(true)" in shell
       and "childList: true, subtree: true" in shell)
    ck("建视频时隐藏不自动播", shell.count("v.autoplay = !petPowerHiddenNow()") >= 2
       and "if (!v || !petPowerHiddenNow()) return false;" in shell)
    ck("播放入口统一守卫", shell.count("petPowerDefer(v)") >= 6 and "if (petPowerDefer(v)) return;" in shell
       and "if (petPowerDefer(v)) return true;" in shell)
    ck("只恢复自己标记暂停的视频", "v.dataset.petPowerPaused = '1'" in shell
       and "delete v.dataset.petPowerPaused" in shell)

    # 8. Node 语法检查
    node_ok = True
    node_detail = []
    for rel in ("web/proactive.html", "web/shell.html", "web/home.html", "web/health.html"):
        html = (ROOT / rel).read_text(encoding="utf-8")
        blocks = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S | re.I)
        for i, (attrs, body) in enumerate(blocks):
            if "src=" in attrs.lower() or "application/json" in attrs.lower():
                continue
            tmp_js = TMP / ("%s_%d.js" % (Path(rel).stem, i))
            tmp_js.write_text(body, encoding="utf-8")
            r = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True, encoding="utf-8", errors="replace")
            node_detail.append("%s#%d rc=%s" % (rel, i, r.returncode))
            if r.returncode != 0:
                node_ok = False
                node_detail.append((r.stderr or "")[:300])
    ck("四页内联 JS 语法通过 node --check", node_ok, "; ".join(node_detail))

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = ROOT / "eval" / "autonomy" / "k654_next.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "feature": "K654 proactive audit panel + score parts + image roam/power hardening",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK654 next: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()