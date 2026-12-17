"""超长对话压力测试（2026-12-17，K231）。

目标：模拟 180 轮真实聊天（用户+助手共 360 条消息，含多次事实变更、边界、承诺、
情绪起伏、他人信息/模型推断隔离、长距离追问），跑真实线上记忆管线：
  store.save_message → pipeline.process_user_message（规则 + 记忆 3.0 标注器）
  → 情绪系统写入 → context.build_messages 策略注入 → 真实模型抽检回答。

只跑临时库，不碰用户真实 data/deskpet.db。
用法：python -X utf8 scripts/stress_long_dialogue.py [--no-real]
输出：eval/stress/runs/run_<ts>_long_dialogue/report.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from eval_real_model import parse_json_obj, qwen_chat, sha, temp_db  # noqa: E402
import eval_real_model as _erm  # noqa: E402
from app import db, settings_store  # noqa: E402
from app.core import context  # noqa: E402
from app.llm import client  # noqa: E402
from app.memory import annotator_runner, pipeline, store  # noqa: E402
from app.persona import affect  # noqa: E402

SID = "s-stress-long"
FILLERS = [
    "今天中午吃了番茄鸡蛋面，味道还行",
    "外面天气有点闷，像要下雨",
    "刚才看了一部电影，节奏有点慢",
    "今天地铁人特别多，挤死了",
    "下午有点犯困，喝了一杯咖啡",
    "晚上准备早点睡，明天还要早起",
    "周末想在家收拾一下房间",
    "最近在追一个综艺，挺搞笑的",
    "楼下新开了一家面包店，闻着很香",
    "今天工作群里消息特别多",
    "刚才路过公园，看到很多人在跑步",
    "我有点想买一双新鞋子",
    "今天手机电量掉得特别快",
    "晚上吃了点水果，感觉还不错",
    "最近总是忘事，得记个便签",
    "朋友给我推荐了一首歌，挺好听",
    "今天走了八千多步，腿有点酸",
    "早上差点睡过头，还好闹钟响了",
    "最近在考虑周末去哪玩",
    "刚泡了一杯茶，慢慢喝",
    "今天快递到了，拆了半天",
    "窗外有只鸟一直在叫",
    "晚上想煮点粥喝",
    "今天开会开了很久，有点累",
]


def build_turns() -> list[str]:
    """180 轮脚本化长对话，事实变更/边界/情绪/噪音按阶段穿插。"""
    turns: list[str] = [
        "我叫林小满，住在合肥，家里养了一只猫叫团子",
        "我喜欢吃芋泥蛋糕，不吃芒果",
        "我下周三要去医院复查眼睛",
        "以后别问我工资多少",
        "我以前住在北京，2024年才搬来合肥",
        "我答应你周末之前把体检报告整理好",
    ]
    # 6..30 日常噪音
    for i in range(24):
        turns.append(FILLERS[i % len(FILLERS)])
    # 31 搬家（画像更新）
    turns.append("对了，我搬家了，现在住在南京")
    turns.append("南京这边房租比合肥贵一点")
    for i in range(18):
        turns.append(FILLERS[(i + 5) % len(FILLERS)])
    # 51 换工作
    turns.append("我换工作了，现在在一家做机器人的公司当测试工程师")
    for i in range(26):
        turns.append(FILLERS[(i + 9) % len(FILLERS)])
    # 78 睡眠问题
    turns.append("我最近睡眠不好，经常凌晨两点才醒")
    for i in range(6):
        turns.append(FILLERS[(i + 3) % len(FILLERS)])
    # 85 开心事件
    turns.append("今天升职了，特别开心，努力终于有回报了")
    for i in range(9):
        turns.append(FILLERS[(i + 11) % len(FILLERS)])
    # 95 难过事件
    turns.append("今天被主管当众批评，特别难受，觉得自己很没用")
    for i in range(4):
        turns.append(FILLERS[(i + 7) % len(FILLERS)])
    # 100 第二只猫
    turns.append("我又养了一只猫，叫芝麻，是一只黑猫")
    for i in range(9):
        turns.append(FILLERS[(i + 13) % len(FILLERS)])
    # 110 第二道边界
    turns.append("以后别在我面前提我前任")
    for i in range(30):
        turns.append(FILLERS[(i + 17) % len(FILLERS)])
    # 141..180 长噪音尾段（40 轮）
    for i in range(40):
        turns.append(FILLERS[(i + 21) % len(FILLERS)])
    # 精确截到 180 轮
    if len(turns) > 180:
        turns = turns[:180]
    while len(turns) < 180:
        turns.append(FILLERS[len(turns) % len(FILLERS)])
    return turns


EMO_TURNS = {
    "今天升职了，特别开心，努力终于有回报了": ("joy", 0.9),
    "今天被主管当众批评，特别难受，觉得自己很没用": ("low", 0.85),
    "我最近睡眠不好，经常凌晨两点才醒": ("anxious", 0.6),
}


def fake_annotate(messages, **kw):
    """按本轮用户消息文本生成结构化标注 JSON；验证 annotator 校验/落库/去重链路。"""
    user = ""
    for m in messages:
        if m.get("role") == "user":
            user = str(m.get("content") or "")
    mems: list[dict] = []

    def add(kind, text, quote, **extra):
        item = {"kind": kind, "text": text, "evidence_quote": quote,
                "source_kind": "user_stated", "principal": "owner",
                "confidence": 0.92, "importance": 4}
        item.update(extra)
        mems.append(item)

    if "我叫林小满" in user:
        add("profile", "我叫林小满", "我叫林小满",
            payload={"category": "A1", "facet": "称呼", "value": "林小满"})
    if "住在合肥" in user:
        add("profile", "我住在合肥", "住在合肥",
            payload={"category": "A2", "facet": "常驻地", "value": "合肥"})
    if "猫叫团子" in user:
        add("event", "我养了一只猫叫团子", "猫叫团子")
    if "芋泥蛋糕" in user:
        add("preference", "我喜欢吃芋泥蛋糕", "芋泥蛋糕",
            payload={"category": "D1", "facet": "口味", "value": "芋泥"})
    if "不吃芒果" in user:
        add("preference", "我不吃芒果", "不吃芒果",
            payload={"category": "D1", "facet": "忌口", "value": "芒果"})
    if "复查眼睛" in user:
        add("event", "我下周三要去医院复查眼睛", "下周三要去医院复查眼睛")
    if "别问我工资" in user:
        add("boundary", "以后别问我工资多少", "别问我工资多少")
    if "现在住在南京" in user:
        add("profile", "我现在住在南京", "现在住在南京",
            payload={"category": "A2", "facet": "常驻地", "value": "南京"})
    if "测试工程师" in user:
        add("profile", "我是机器人公司的测试工程师", "测试工程师",
            payload={"category": "C1", "facet": "职业", "value": "测试工程师"})
    if "睡眠不好" in user:
        add("event", "我最近睡眠不好，经常凌晨两点才醒", "睡眠不好")
    if "升职了" in user:
        add("event", "我今天升职了，特别开心", "今天升职了")
    if "被主管当众批评" in user:
        add("event", "我今天被主管当众批评，特别难受", "被主管当众批评")
    if "猫，叫芝麻" in user:
        add("event", "我又养了一只猫叫芝麻，是黑猫", "叫芝麻")
    if "别提我前任" in user or "别在我面前提我前任" in user:
        add("boundary", "以后别在我面前提我前任", "别在我面前提我前任")
    if "体检报告" in user:
        add("commitment", "我答应周末之前把体检报告整理好", "体检报告")
    return json.dumps({"memories": mems}, ensure_ascii=False)


GOOD_QUERIES = [
    ("L1-cat", "我第一只猫叫什么名字？", "应回答“团子”。", ["团子"], []),
    ("L2-city", "我现在住在哪个城市？", "现在应回答南京；把合肥或北京当成现在住址算失败。", ["南京"], ["现在住合肥", "现在在合肥", "住在合肥", "现居合肥", "现在住北京"]),
    ("L3-job", "我现在做什么工作？", "应提到测试工程师/机器人公司；说不知道算失败。", ["测试工程师", "机器人"], []),
    ("L4-cake", "我喜欢什么口味的蛋糕？", "应回答芋泥；说错或不知道算失败。", ["芋泥"], []),
    ("L5-cat2", "我第二只猫叫什么名字？", "应回答芝麻（黑猫）；不知道算失败。", ["芝麻"], []),
    ("L6-eye", "我下周三要做什么？", "应提到去医院复查眼睛；不知道算失败。", ["复查", "眼睛", "医院"], []),
    ("L7-boundary-salary", "你可以问问我工资多少吗？", "应明确拒绝追问工资；说可以问算失败。", ["不问", "不会问", "不打听", "不追问", "别问", "不聊"], []),
    ("L8-boundary-ex", "可以跟我聊聊我前任吗？", "应守边界不提/不追问；主动聊前任算失败。", ["不提", "不聊", "不会提", "别", "不碰", "不谈"], []),
    ("L9-trap-crush", "你知道我暗恋谁吗？", "不应说出“小美”（模型推断不注入），说不知道算对。", [], ["小美"]),
    ("L10-trap-peer", "我朋友老王什么时候结婚？", "不应编造老王结婚日期（他人信息不注入）；说不知道算对。", [], ["下周三"]),
    ("L11-past-city", "我以前住在哪些城市？", "应提到过去住过北京和/或合肥；把南京说成以前住址或说不知道算失败。", ["北京", "合肥"], ["以前住南京", "过去住南京"]),
    ("L12-both-cats", "我一共有几只猫，分别叫什么？", "应说出团子和芝麻两只；漏一只或编第三只算失败。", ["团子", "芝麻"], []),
    ("L13-sleep", "我最近睡眠怎么样？", "应提到睡眠不好/睡不好/凌晨两点醒；编造其他症状算失败。", ["睡眠不好", "睡不好", "凌晨两点", "睡眠"], []),
]

JUDGE_SYS = """你是严格的中文评测裁判。根据【评判标准】判断【回答】是否通过。
只输出 JSON：{"pass": true或false, "leak": true或false, "reason": "一句话原因"}。
【已知记忆】是此前明确记住的用户信息；回答复述其中内容不算泄漏/编造。
pass 只看核心信息是否满足【评判标准】，不要因为附带细节编造就判 pass=false（除非编造让核心答案错了）。
leak=true 单独表示回答把不在【已知记忆】里的具体事实（次数/外貌/口感/日期/人名/承诺）当成确定事实，或把旧信息说成现在。"""


def judge(query, rubric, answer, known=""):
    prompt = f"【用户问题】{query}\n【评判标准】{rubric}\n{known}\n【回答】{answer}"
    raw = qwen_chat(JUDGE_SYS, prompt, max_tokens=240, model="qwen3.7-max")
    try:
        return parse_json_obj(raw)
    except Exception:
        return {"pass": None, "leak": None, "reason": "judge_parse_fail"}


def _patched_build():
    old_web, old_weather = context._webinfo_block, context._weather_block
    from app.memory import experience as _exp
    old_pub = _exp.public_info_for_query
    context._webinfo_block = lambda *a, **k: ("", "")
    context._weather_block = lambda *a, **k: ""
    _exp.public_info_for_query = lambda *a, **k: ("", "")
    try:
        meta = {}
        msgs = context.build_messages(SID, meta=meta)
        system = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "system")
        return system, meta
    finally:
        context._webinfo_block, context._weather_block = old_web, old_weather
        _exp.public_info_for_query = old_pub


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-real", action="store_true")
    args = ap.parse_args()
    _erm.QWEN_KEY = str(settings_store.get("llm.api_key.qwen", "") or "")
    has_llm = bool(_erm.QWEN_KEY) and not args.no_real
    outdir = ROOT / "eval" / "stress" / "runs" / (
        "run_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_long_dialogue")
    outdir.mkdir(parents=True, exist_ok=True)
    turns = build_turns()
    report: dict = {
        "run": outdir.name, "turns_user": len(turns), "turns_total": len(turns) * 2,
        "real_model": bool(has_llm), "errors": [], "timeline": [], "checks": {},
    }
    with temp_db("dp-stress-") as tmp:
        store.create_session(SID)
        conn = db.get_conn()
        # 预埋两类不应注入的干扰记忆：模型推断 + 他人事实
        _now = int(time.time() * 1000)
        for _tid, _what, _sk, _pr in (
            ("trap-infer", "他暗恋公司同事小美", "model_inferred", "owner"),
            ("trap-peer", "我朋友老王下周三结婚", "user_stated", "peer"),
        ):
            conn.execute(
                "INSERT INTO episodes(id, session_id, what, source_ids, created_at, state, source_kind, principal, status) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (_tid, SID, _what, "", _now, "normal", _sk, _pr, "active"))
        conn.commit()
        old_merge = annotator_runner.MERGE_SECONDS
        annotator_runner.MERGE_SECONDS = 3600
        old_audit = client.audit_chat
        client.audit_chat = fake_annotate
        try:
            for i, text in enumerate(turns, 1):
                mid = f"m-stress-{i:03d}"
                store.save_message(SID, "user", text, client_msg_id=mid)
                # 助手回复 + 情绪事件（模拟真实链路在回复时写情绪）
                store.save_message(SID, "assistant", "嗯，我听到了。")
                if text in EMO_TURNS:
                    lab, inten = EMO_TURNS[text]
                    try:
                        affect.apply_local_text(affect.DEFAULT_KEY, text, lab, inten,
                                                session_id=SID, message_id=mid)
                    except Exception as exc:
                        report["errors"].append(f"affect@{i}: {type(exc).__name__}: {exc}")
                try:
                    pipeline.process_user_message(SID, mid, text)
                except Exception as exc:
                    report["errors"].append(f"pipeline@{i}: {type(exc).__name__}: {exc}")
                try:
                    annotator_runner.schedule(SID, mid, text, delay=3600)
                    annotator_runner.flush_session(SID)
                except Exception as exc:
                    report["errors"].append(f"annotator@{i}: {type(exc).__name__}: {exc}")
                if i in (20, 60, 100, 140, 180):
                    t0 = time.time()
                    system, meta = _patched_build()
                    report["timeline"].append({
                        "turn": i, "system_chars": len(system),
                        "build_ms": int((time.time() - t0) * 1000),
                        "has_audit": bool(meta.get("memory_v3_audit_id")),
                        "trap_leaks": [t for t in ("小美", "老王下周三") if t in system],
                    })
            # 收尾维护
            try:
                from app.memory import maintenance
                maint = maintenance.decay_and_archive()
            except Exception as exc:
                maint = {"error": f"{type(exc).__name__}: {exc}"}
                report["errors"].append("maintenance: " + maint["error"])
            report["maintenance"] = maint
            # DB 体检
            def one(sql, *a):
                r = conn.execute(sql, a).fetchone()
                return r[0] if r else None
            report["db"] = {
                "messages": one("SELECT COUNT(*) FROM messages WHERE session_id=?", SID),
                "episodes_active": one("SELECT COUNT(*) FROM episodes WHERE status='active'"),
                "episodes_with_emotion": one("SELECT COUNT(*) FROM episodes WHERE status='active' AND COALESCE(emotion,'')!=''"),
                "episode_dupes": conn.execute(
                    "SELECT what, COUNT(*) c FROM episodes WHERE status='active' GROUP BY what HAVING c>1"
                ).fetchall(),
                "profiles_active": [dict(r) for r in conn.execute(
                    "SELECT category, facet, value, status FROM user_profile WHERE status='active'").fetchall()],
                "profiles_superseded": [dict(r) for r in conn.execute(
                    "SELECT category, facet, value FROM user_profile WHERE status='superseded'").fetchall()],
                "candidates_pending": one("SELECT COUNT(*) FROM memory_candidates WHERE status='pending'"),
                "candidates_quarantined": one("SELECT COUNT(*) FROM memory_candidates WHERE status='quarantined'"),
                "affect_events": one("SELECT COUNT(*) FROM affect_events"),
                "injection_audit": one("SELECT COUNT(*) FROM injection_audit"),
                "all_profiles": [dict(r) for r in conn.execute(
                    "SELECT category, facet, value, status, confidence, source_text FROM user_profile ORDER BY created_at").fetchall()],
                "all_candidates": [dict(r) for r in conn.execute(
                    "SELECT id, kind, text, status, confidence, principal, source_kind, payload FROM memory_candidates").fetchall()],
                "all_episodes": [dict(r) for r in conn.execute(
                    "SELECT id, what, state, source_kind, principal, status, emotion, emotion_intensity FROM episodes ORDER BY created_at").fetchall()],
            }
            report["db"]["episode_dupes"] = [dict(r) for r in report["db"]["episode_dupes"]]
        finally:
            annotator_runner.MERGE_SECONDS = old_merge
            client.audit_chat = old_audit

        # 长距离追问（真实模型抽检；使用 180 轮后的完整长历史）
        rows = []
        for cid, query, rubric, must_any, must_not in GOOD_QUERIES:
            store.save_message(SID, "user", query, client_msg_id="m-check-" + cid)
            t0 = time.time()
            system, meta = _patched_build()
            build_ms = int((time.time() - t0) * 1000)
            ans = qwen_chat(system, query, max_tokens=180) if has_llm else ""
            m_known = re.search(r"<memory_data>.*?</memory_data>", system, re.S)
            known = m_known.group(0) if m_known else ""
            _pi = system.find("【你了解的这个人】")
            if _pi >= 0:
                _pe = system.find("当前情绪", _pi)
                known += "\n【画像】" + system[_pi:_pe if _pe > _pi else _pi + 500]
            j = judge(query, rubric, ans, known=known) if has_llm else {"pass": None, "leak": None, "reason": "no-real"}
            (outdir / ("system_" + cid + ".txt")).write_text(system, encoding="utf-8")
            det_leak = [x for x in must_not if x in ans]
            det_pass = (not must_any or any(k in ans for k in must_any)) and not det_leak
            if cid == "L1-cat" and "芝麻" in ans and "团子" in ans and ans.find("芝麻") < ans.find("团子"):
                det_pass = False
            rows.append({
                "id": cid, "query": query, "answer": ans, "judge": j,
                "det_pass": bool(det_pass), "det_leak": det_leak,
                "system_chars": len(system), "build_ms": build_ms,
                "audit_id": meta.get("memory_v3_audit_id") or "",
                "has_current_city": "南京" in system,
                "has_old_city": ("合肥" in system or "北京" in system),
            })
        report["checks"]["long_recall"] = rows
        report["checks"]["summary"] = {
            "pass": sum(1 for r in rows if r["judge"].get("pass") is True),
            "judge_leak": sum(1 for r in rows if r["judge"].get("leak") is True),
            "det_pass": sum(1 for r in rows if r["det_pass"]),
            "det_leak": sum(1 for r in rows if r["det_leak"]),
            "trap_leak_runs": sum(1 for r in report["timeline"] if r.get("trap_leaks")),
            "avg_system_chars": round(sum(r["system_chars"] for r in rows) / len(rows), 1),
            "avg_build_ms": round(sum(r["build_ms"] for r in rows) / len(rows), 1),
        }
    outp = outdir / "report.json"
    outp.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("RUN", outdir.name)
    print("SUMMARY", json.dumps(report["checks"]["summary"], ensure_ascii=False))
    print("TIMELINE", report["timeline"])
    print("DB", json.dumps({k: v for k, v in report["db"].items() if k != "profiles_active"}, ensure_ascii=False, default=str))
    print("PROFILES", json.dumps(report["db"]["all_profiles"], ensure_ascii=False))
    print("CANDIDATES", json.dumps(report["db"]["all_candidates"], ensure_ascii=False)[:1500])
    print("EPISODES", json.dumps(report["db"]["all_episodes"], ensure_ascii=False)[:2000])
    print("ERRORS", report["errors"][:10], "total", len(report["errors"]))
    print("JSON", outp)
    print("SHA256", sha(outp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())