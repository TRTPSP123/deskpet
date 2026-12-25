# -*- coding: utf-8 -*-
"""K653 热点策划落地：窗沿巡游加固 + 静息降帧 + 主动开口可解释审计。

运行：python -X utf8 scripts/test_k653_plan_next.py
输出：eval/autonomy/k653_plan_next.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k653-test-"))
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
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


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
    # 1. 场景原型分类矩阵
    cases = [
        ("安全回访", _base(safety=True, trigger="safety"), "safety_return"),
        ("用户叫停边界", _base(user_stopped=True), "boundary_quiet"),
        ("别提边界", _base(dont_mention=True), "boundary_quiet"),
        ("全屏专注", _base(fullscreen=True), "fullscreen_focus"),
        ("工作专注", _base(presence="focus"), "work_focus"),
        ("安静休息", _base(presence="quiet"), "quiet_rest"),
        ("人不在", _base(presence="away"), "away_paused"),
        ("深夜静默", _base(hour=23), "late_night_calm"),
        ("睡眠场域", _base(presence="sleep"), "late_night_calm"),
        ("到期跟进", _base(trigger="due_event", receptive=False), "due_followup"),
        ("纪念日跟进", _base(trigger="anniversary", receptive=False), "due_followup"),
        ("正在聊", _base(receptive=True, trigger="contextual_followup"), "active_chat"),
        ("有话题由头", _base(receptive=False, trigger="due_event", presence="idle"), "due_followup"),
        ("空闲搭话", _base(presence="idle", receptive=False, trigger="reunion"), "idle_reunion"),
        ("日常陪伴默认", _base(presence="active", receptive=False, trigger=""), "gentle_default"),
    ]
    for name, feats, want in cases:
        got = dg.scene_prototype(feats)
        ck("场景原型:" + name, got["id"] == want and bool(got["label"]) and bool(got["why"]), got)

    # 明确 receptive=False 的话题触发不被误判成「正在聊」
    sc_neg = dg.scene_prototype(_base(receptive=False, trigger="nudge", presence="active"))
    ck("receptive=False 不判正在聊", sc_neg["id"] == "gentle_default", sc_neg["id"])
    # 安全回访优先于叫停（记录现状），但 evaluate 仍按边界拦截
    ev_stop = dg.evaluate(_base(safety=True, user_stopped=True))
    ck("安全回访+叫停仍拦截", ev_stop["allow"] is False and "用户叫停/收尾" in ev_stop["reasons"], ev_stop["reasons"])
    ck("安全回访+叫停场景记安全原型", ev_stop["scene_prototype"]["id"] == "safety_return", ev_stop["scene_prototype"])

    # 2. evaluate 放行/拦截结果不被场景归类改变，且都带 scene_prototype
    ev_allow = dg.evaluate(_base())
    ck("正常可接话放行且带场景", ev_allow["allow"] is True and ev_allow["scene_prototype"]["id"] == "active_chat", ev_allow.get("scene_prototype"))
    ev_focus = dg.evaluate(_base(presence="focus"))
    ck("专注场域拦截且带场景", ev_focus["allow"] is False and ev_focus["scene_prototype"]["id"] == "work_focus"
       and "场域拦截:focus" in ev_focus["reasons"], ev_focus.get("reasons"))
    ev_bare = dg.evaluate(_base(text="在吗", has_concrete_reason=False))
    ck("空洞模板拦截且带场景", ev_bare["allow"] is False and "空洞模板问候" in ev_bare["reasons"], ev_bare.get("reasons"))
    ev_guilt = dg.evaluate(_base(text="你不理我我就哭了"))
    ck("愧疚话术拦截且带场景", ev_guilt["allow"] is False and any("愧疚依赖话术" in r for r in ev_guilt["reasons"]), ev_guilt.get("reasons"))
    ev_safety = dg.evaluate(_base(safety=True, today_count=3, minutes_since_last=1, presence="active"))
    ck("安全回访不被预算冷却拦", ev_safety["allow"] is True and ev_safety["action"] == "safety_override", ev_safety.get("action"))
    ev_score = dg.evaluate(_base(importance=3, memory_recency=0.2, confidence=0.4))
    ck("低分拦截且带场景", ev_score["allow"] is False and any(r.startswith("分数不足:") for r in ev_score["reasons"]), ev_score.get("reasons"))

    # 3. record_decision 落库审计含场景字段
    conn = _new_audit_conn()
    t0 = 1798000000000
    r1 = dg.record_decision(conn, session_id="s-a", rule_type="contextual", features=_base(presence="focus"),
                            now_ms=t0, shadow=True)
    ck("record 返回场景", r1["scene_prototype"]["id"] == "work_focus" and r1["allow"] is False, r1["scene_prototype"])
    ck("record features 写入场景字段", r1["features"].get("scene_prototype") == "work_focus"
       and r1["features"].get("scene_prototype_label") == "专注工作" and bool(r1["features"].get("scene_prototype_why")))
    row = conn.execute("SELECT features_json, allow, reason FROM proactive_decision_audit WHERE session_id='s-a'").fetchone()
    fj = json.loads(row["features_json"])
    ck("数据库 features_json 含场景", fj.get("scene_prototype") == "work_focus" and fj.get("scene_prototype_label") == "专注工作")

    r2 = dg.record_decision(conn, session_id="s-b", rule_type="event_due",
                            features=_base(trigger="due_event", importance=9, receptive=False),
                            now_ms=t0 + 5000, shadow=False)
    ck("到期事件真实放行", r2["allow"] is True and r2["scene_prototype"]["id"] == "due_followup"
       and r2["posture_card"] == "继续聊", {"allow": r2["allow"], "card": r2["posture_card"]})

    r3 = dg.record_decision(conn, session_id="s-a", rule_type="contextual", features=_base(user_stopped=True),
                            now_ms=t0 + 9000, shadow=False)
    ck("叫停记录边界", r3["allow"] is False and r3["scene_prototype"]["id"] == "boundary_quiet")

    # 4. list_recent 排序/过滤/解释
    conn.commit()
    items = dg.list_recent(conn)
    ck("list_recent 新→旧", [x["session_id"] for x in items] == ["s-a", "s-b", "s-a"], [x["created_at"] for x in items])
    ck("list_recent 条数", len(items) == 3)
    first = items[0]
    ck("最新一条场景/人话原因", first["scene_prototype"] == "boundary_quiet" and first["scene_label"] == "用户边界静默"
       and "用户叫停过" in first["explanation"] and first["allow"] is False, first["explanation"])
    ck("explanation 含结论/分数/姿态", "结论：沉默" in first["explanation"] and "分数 " in first["explanation"]
       and "姿态：" in first["explanation"] and "影子评估" not in first["explanation"])
    mid = items[2]
    ck("影子标记进解释", mid["shadow"] is True and "影子评估" in mid["explanation"], mid["explanation"])
    ck("放行条解释为通过", "结论：放行" in items[1]["explanation"] and "原因：所有闸门通过" in items[1]["explanation"]
       and "影子评估" not in items[1]["explanation"], items[1]["explanation"])
    # 按 session 过滤
    only_a = dg.list_recent(conn, session_id="s-a")
    ck("session_id 过滤", len(only_a) == 2 and all(x["session_id"] == "s-a" for x in only_a), len(only_a))
    ck("limit 夹紧为 1", len(dg.list_recent(conn, limit=0)) == 1)
    ck("非法 limit 回退默认", len(dg.list_recent(conn, limit="abc")) == 3)
    ck("limit 999 最多 200", dg.list_recent(conn, limit=999) == dg.list_recent(conn, limit=200))

    # 5. 旧行缺场景键/坏 JSON/缺列容错
    legacy_feats = _base(trigger="due_event", importance=9, receptive=False)
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, posture_card, "
        "shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-1", "s-old", "event_due", 1, "pass", 88.5, "继续聊", 0,
         json.dumps(legacy_feats, ensure_ascii=False), json.dumps([], ensure_ascii=False), t0 - 1000),
    )
    conn.execute(
        "INSERT INTO proactive_decision_audit(id, session_id, rule_type, allow, reason, score, posture_card, "
        "shadow, features_json, reasons_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("bad-1", "s-bad", "thought", 0, "空洞模板问候", 70, "安静陪着", 0,
         "{not json", "not json", t0 - 2000),
    )
    conn.commit()
    old_items = dg.list_recent(conn, session_id="s-old")
    ck("旧行现算场景补齐", len(old_items) == 1 and old_items[0]["scene_prototype"] == "due_followup"
       and old_items[0]["scene_label"] == "到期/纪念跟进", old_items)
    bad_items = dg.list_recent(conn, session_id="s-bad")
    ck("坏 JSON 不炸并补默认场景", len(bad_items) == 1 and bad_items[0]["scene_prototype"] == "gentle_default"
       and bad_items[0]["reasons"] == [] and "所有闸门通过" in bad_items[0]["explanation"], bad_items)

    # 6. API 函数（正常/过滤/异常降级）
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn):
        out = proactive_audit_api.list_proactive_audit(limit=2)
    ck("API 正常返回", out["ok"] is True and out["count"] == 2 and len(out["items"]) == 2 and out["limit"] == 2, out["count"])
    with mock.patch.object(proactive_audit_api.db, "get_conn", return_value=conn):
        out_sid = proactive_audit_api.list_proactive_audit(limit=10, session_id="s-b")
    ck("API session 过滤", out_sid["ok"] and out_sid["count"] == 1 and out_sid["items"][0]["session_id"] == "s-b")
    with mock.patch.object(proactive_audit_api.db, "get_conn", side_effect=RuntimeError("db down")):
        out_err = proactive_audit_api.list_proactive_audit(limit=5)
    ck("API DB 异常安全降级", out_err["ok"] is False and out_err["items"] == [] and out_err["count"] == 0
       and "db down" in out_err["error"], out_err)

    # 7. 路由注册 + 人话原因映射
    main_src = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    ck("main 注册 proactive_audit 路由", "from .api import proactive_audit as proactive_audit_api" in main_src
       and "app.include_router(proactive_audit_api.router)" in main_src)
    ck("人话原因映射", dg._reason_human("场域拦截:focus") == "正在专注，不打扰"
       and dg._reason_human("分数不足:69.5<70").startswith("综合分数不足")
       and dg._reason_human("未知原因") == "未知原因")

    # 8. shell.html 巡游静态验收：先播动作再位移 + 窗口内 clamp + 后台暂停视频
    shell = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    ck("循环视频不再挂载即放行", "if (opts.loop) fin(true)" not in shell)
    ck("循环视频等 playing 事件", "v.addEventListener('playing'" in shell and "1800" in shell)
    ck("图片循环等 onload", "im.onload = function () { fin(true); };" in shell)
    ck("roamStep 等待起播后才位移",
       shell.index("playRoamAnim(step.anim") < shell.index(".then(function (started)") < shell.index("R.box.style.left = step.x"))
    ck("未起播不位移并跳过", "if (!started)" in shell and "R.moving = false;" in shell)
    ck("位移落点统一 clamp", "clampRoamX" in shell and "clampRoamY" in shell
       and "x: clampRoamX(x), y: clampRoamY(y)" in shell)
    ck("巡游状态可排障", "roamMoving" in shell and "roamSteps" in shell and "roamIndex" in shell)
    ck("后台暂停视频并恢复", "petPowerPauseVideos" in shell and "dataset.petPowerPaused" in shell
       and "visibilitychange" in shell and "window.__petPower" in shell)

    # 9. home.html 静息 2.5 秒停止 rAF、交互恢复
    home = (ROOT / "web" / "home.html").read_text(encoding="utf-8")
    ck("home 静息阈值 2.5s", "var IDLE_SLEEP_MS = 2500;" in home)
    ck("home 静息停帧", "sleeping = true;" in home and "performance.now() - lastInputAt >= IDLE_SLEEP_MS" in home
       and "!pet.path.length && pet.act === 'idle'" in home)
    ck("home 交互唤醒", "function wakeHome()" in home and "pointerdown" in home and "pointermove" in home
       and "keydown" in home and "visibilitychange" in home)
    ck("home 唤醒入口全接上", home.count("wakeHome();") >= 3 and "wake: wakeHome" in home)
    ck("home 只有受控的 rAF 调度", home.count("rafId = requestAnimationFrame(loop)") >= 3
       and home.count("requestAnimationFrame(loop)") == home.count("rafId = requestAnimationFrame(loop)"))
    ck("home 暴露省电状态", "get power()" in home and "sleepAfterMs: IDLE_SLEEP_MS" in home
       and "rafActive: !!rafId" in home)

    # 10. Node 语法检查（两页内联脚本）
    node_ok = True
    node_detail = []
    for rel in ("web/shell.html", "web/home.html"):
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
    ck("两页内联 JS 语法通过 node --check", node_ok, "; ".join(node_detail))

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = ROOT / "eval" / "autonomy" / "k653_plan_next.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "feature": "K653 window roam action-first + idle frame sleep + proactive scene audit",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK653 plan_next: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()