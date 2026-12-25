# -*- coding: utf-8 -*-
"""K668 后端验收（把 2026-12-24 策划里 3 个 planned 全部落地）：

A. 「小桌对你的认识」可读视图（app/memory/knowledge_view.py + /api/memory/about-me(.md) + export.md 第六节）
   —— 画像 / 记下来的事两节，条数与 /api/memory/data-card 的 counts 对齐，每条带来源与更新时间。
B. 工作台活动分类（hub_bridge.classify_work_activity / work_status.activity）—— 思考 / 查资料 / 写东西 / 用电脑。
C. 主动开口额度（/api/proactive/audit 的 budget）—— 当天已用/上限/还剩几次/token，超了归 0 不为负。

用法：python -X utf8 scripts/test_k668_backend.py
输出：eval/autonomy/k668_backend.json
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k668-"))
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(ok), "detail": s[:800]})
    print(f"{'PASS' if ok else 'FAIL'} {name} | {s[:220]}", flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _get_json(base: str, path: str, timeout=30.0):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def _get_text(base: str, path: str, timeout=30.0):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return r.status, r.headers.get("content-type", ""), r.read().decode("utf-8")


def _bullets_between(md: str, heading_prefix: str) -> list[str]:
    """取某个 `### xxx` 小节下的 `- ` 列表行（到下一个小节为止），用于数条数。"""
    lines = md.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith(heading_prefix):
            start = i + 1
            break
    if start is None:
        return []
    out = []
    for ln in lines[start:]:
        if ln.startswith("#") or ln.strip() == "---":
            break
        if ln.startswith("- "):
            out.append(ln)
    return out


def _seed_profiles_claims(conn, now: int) -> None:
    p = [
        ("kp-1", "B5", "宠物", "猫", 2, 0.85, "我养了只猫", 1, "active", now - 3 * 86400000, now - 3 * 86400000),
        ("kp-2", "A1", "称呼", "阿哲", 2, 0.9, "以后叫我阿哲就行", 2, "active", now - 2 * 86400000, now - 86400000),
        ("kp-old", "B5", "宠物", "狗", 2, 0.5, "旧值不该出现", 3, "superseded", now - 9 * 86400000, now - 9 * 86400000),
    ]
    for r in p:
        conn.execute(
            "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,source_text,source_seq,"
            "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", r)
    c = [
        ("kc-1", "semantic_fact", "阿哲下周三要去合肥出差", "合肥出差", "user_stated", "", 0.9, 0.8,
         now - 5 * 86400000, now - 5 * 86400000, "active"),
        ("kc-2", "preference", "阿哲早上喜欢喝美式", "喜欢美式", "model_inferred", "", 0.6, 0.5,
         now - 4 * 86400000, now - 2 * 86400000, "active"),
        ("kc-old", "semantic_fact", "被覆盖的旧事不该出现", "", "user_stated", "", 0.6, 0.5,
         now - 8 * 86400000, now - 8 * 86400000, "superseded"),
    ]
    for r in c:
        conn.execute(
            "INSERT INTO memory_claims(id,kind,content,summary,source_type,evidence_msg_id,confidence,importance,"
            "created_at,updated_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)", r)


def main() -> int:
    check("A1 app.memory.knowledge_view 模块存在", bool(importlib.util.find_spec("app.memory.knowledge_view")))
    check("B0 app.assistant.hub_bridge 可导入", bool(importlib.util.find_spec("app.assistant.hub_bridge")))

    # ---------- B. 活动分类纯函数 ----------
    from app.assistant import hub_bridge as hb
    cases = [
        ("帮我查一下桌宠热点站的资料", "searching", "查资料"),
        ("搜一下 arXiv 上最新的陪伴机器人论文", "searching", "查资料"),
        ("帮我写一份周报", "writing", "写东西"),
        ("把这段文案润色一下", "writing", "写东西"),
        ("帮我写个 python 脚本", "computer", "用电脑"),
        ("用终端跑一下部署命令", "computer", "用电脑"),
        ("整理一下今天的事情", "thinking", "思考"),
        ("", "thinking", "思考"),
    ]
    bad = []
    for text, act, lab in cases:
        got = hb.classify_work_activity(text)
        if got != (act, lab):
            bad.append({"text": text, "want": [act, lab], "got": list(got)})
    check("B1 classify_work_activity 8 个样例归到 4 类且标签正确", not bad, bad or f"{len(cases)}/{len(cases)}")

    # work_status 接线（猴补 settings / 最近任务，不读真实 Hub）
    from app import settings_store as ss
    orig_get, orig_rows = ss.get, hb.recent_task_bubbles
    nowb = int(time.time() * 1000)
    try:
        ss.get = lambda *a, **k: False
        ws0 = hb.work_status(now_ms=nowb)
        check("B2 总管没启用：state=off 且 activity 字段为空串",
              ws0.get("state") == "off" and ws0.get("activity") == "" and ws0.get("activity_label") == "", ws0)

        ss.get = lambda *a, **k: True
        hb.recent_task_bubbles = lambda limit=6: [{
            "task_id": "t-search", "status": "running", "title": "帮我查一下桌宠热点资料",
            "platform": "doubao", "nickname": "总管", "status_label": "进行中",
            "created_at": nowb - 5000, "updated_at": nowb - 1000, "elapsed_ms": 4000, "error": ""}]
        ws1 = hb.work_status(now_ms=nowb)
        check("B3 working+查资料 → state=working, activity=searching / 查资料",
              ws1.get("state") == "working" and ws1.get("activity") == "searching"
              and ws1.get("activity_label") == "查资料", {k: ws1.get(k) for k in ("state", "activity", "activity_label")})

        hb.recent_task_bubbles = lambda limit=6: [{
            "task_id": "t-write", "status": "waiting_approval", "title": "帮我写一份周报",
            "platform": "doubao", "nickname": "总管", "status_label": "待审批",
            "created_at": nowb - 5000, "updated_at": nowb - 1000, "elapsed_ms": 4000, "error": ""}]
        ws2 = hb.work_status(now_ms=nowb)
        check("B4 waiting+写东西 → state=waiting, activity=writing / 写东西",
              ws2.get("state") == "waiting" and ws2.get("activity") == "writing"
              and ws2.get("activity_label") == "写东西", {k: ws2.get(k) for k in ("state", "activity", "activity_label")})

        hb.recent_task_bubbles = lambda limit=6: [{
            "task_id": "t-pc", "status": "done", "title": "帮我写个 python 脚本并运行",
            "platform": "doubao", "nickname": "总管", "status_label": "完成",
            "created_at": nowb - 5000, "updated_at": nowb - 1000, "elapsed_ms": 4000, "error": ""}]
        ws3 = hb.work_status(now_ms=nowb)
        check("B5 done+用电脑 → activity=computer / 用电脑（状态仍为 done）",
              ws3.get("state") == "done" and ws3.get("activity") == "computer"
              and ws3.get("activity_label") == "用电脑", {k: ws3.get(k) for k in ("state", "activity", "activity_label")})

        hb.recent_task_bubbles = lambda limit=6: [{
            "task_id": "t-think", "status": "running", "title": "整理一下今天的安排",
            "platform": "doubao", "nickname": "总管", "status_label": "进行中",
            "created_at": nowb - 5000, "updated_at": nowb - 1000, "elapsed_ms": 4000, "error": ""}]
        ws4 = hb.work_status(now_ms=nowb)
        check("B6 没命中关键词 → activity=thinking / 思考",
              ws4.get("state") == "working" and ws4.get("activity") == "thinking"
              and ws4.get("activity_label") == "思考", {k: ws4.get(k) for k in ("state", "activity", "activity_label")})

        hb.recent_task_bubbles = lambda limit=6: []
        ws5 = hb.work_status(now_ms=nowb)
        check("B7 没有任务 → state=idle 且 activity 为空串",
              ws5.get("state") == "idle" and ws5.get("activity") == "" and ws5.get("activity_label") == "", ws5)
    finally:
        ss.get, hb.recent_task_bubbles = orig_get, orig_rows

    # ---------- 起临时服务 ----------
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "deskpet.db"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K668_DATA_DIR"] = str(data_dir)
    env["K668_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K668_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K668_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ready = False
        for _ in range(240):
            if proc.poll() is not None:
                break
            try:
                _get_json(base, "/api/health", timeout=3)
                ready = True
                break
            except Exception:
                time.sleep(0.25)
        check("A0 临时服务就绪", ready, base)
        if not ready:
            return 2

        # ---------- 路由存在 ----------
        with urllib.request.urlopen(base + "/openapi.json", timeout=10) as r:
            ops = set((json.loads(r.read().decode("utf-8")).get("paths") or {}).keys())
        check("A2 /api/memory/about-me 与 about-me.md 已注册且 /api/pet/work-status 仍在",
              "/api/memory/about-me" in ops and "/api/memory/about-me.md" in ops
              and "/api/pet/work-status" in ops and "/api/proactive/audit" in ops,
              {"n_paths": len(ops)})

        # ---------- 初始对齐（空库/新库） ----------
        _, card0 = _get_json(base, "/api/memory/data-card")
        _, about0 = _get_json(base, "/api/memory/about-me")
        check("A3 埋数据前：about-me 的 counts 与透明卡 counts 一致",
              about0.get("counts", {}).get("profiles") == card0["counts"]["profiles"]
              and about0.get("counts", {}).get("claims") == card0["counts"]["claims"],
              {"card": card0["counts"], "about": about0.get("counts")})

        # ---------- 埋数据 ----------
        now = int(time.time() * 1000)
        conn = sqlite3.connect(str(db_path))
        try:
            _seed_profiles_claims(conn, now)
            conn.commit()
        finally:
            conn.close()

        _, card1 = _get_json(base, "/api/memory/data-card")
        c1 = card1["counts"]
        check("A4 埋 2 画像+2 记下来的事（各 1 条 superseded）后透明卡只数 active",
              c1["profiles"] - card0["counts"]["profiles"] == 2
              and c1["claims"] - card0["counts"]["claims"] == 2,
              {"before": card0["counts"], "after": c1})

        _, about1 = _get_json(base, "/api/memory/about-me")
        secs = {s.get("id"): s for s in about1.get("sections") or []}
        check("A5 about-me 两节条数 = 透明卡 counts.profiles / counts.claims",
              about1.get("ok") is True and about1["counts"]["profiles"] == c1["profiles"]
              and about1["counts"]["claims"] == c1["claims"]
              and secs["profiles"]["count"] == c1["profiles"] and secs["claims"]["count"] == c1["claims"]
              and secs["profiles"]["heading"] == "画像" and secs["claims"]["heading"] == "记下来的事",
              {"about": about1.get("counts"), "card": {"profiles": c1["profiles"], "claims": c1["claims"]}})

        profs = secs["profiles"]["items"]
        claims = secs["claims"]["items"]
        all_items = profs + claims
        check("A6 每条都带来源与更新时间，且 superseded 旧值不出现",
              bool(all_items) and all(it.get("source") and it.get("updated_text") and
                                      re.match(r"^\d{4}-\d{2}-\d{2}$", it["updated_text"]) for it in all_items)
              and any("我养了只猫" in it["source"] for it in profs)
              and any(it["source"] == "你亲口说的" for it in claims)
              and any("推出来" in it["source"] for it in claims)
              and "旧值不该出现" not in json.dumps(about1, ensure_ascii=False)
              and "被覆盖的旧事不该出现" not in json.dumps(about1, ensure_ascii=False),
              {"profile_sources": [it["source"] for it in profs],
               "claim_sources": [it["source"] for it in claims]})

        st_md, ct_md, about_md = _get_text(base, "/api/memory/about-me.md")
        h_prof = f"### 画像（{c1['profiles']} 条）"
        h_claim = f"### 记下来的事（{c1['claims']} 条）"
        pb = _bullets_between(about_md, h_prof)
        cb = _bullets_between(about_md, h_claim)
        check("A7 /api/memory/about-me.md：两节标题带条数，列表行数 = counts，行内含来源+更新",
              st_md == 200 and "text/markdown" in ct_md and "## 六、小桌对你的认识" in about_md
              and h_prof in about_md and h_claim in about_md
              and len(pb) == c1["profiles"] and len(cb) == c1["claims"]
              and all("来源：" in x and "更新：" in x for x in pb + cb),
              {"profiles": len(pb), "claims": len(cb), "head": about_md.splitlines()[0] if about_md else ""})

        st_ex, ct_ex, exp_md = _get_text(base, "/api/memory/export.md")
        epb = _bullets_between(exp_md, h_prof)
        ecb = _bullets_between(exp_md, h_claim)
        check("A8 /api/memory/export.md：含「六、小桌对你的认识」两节，条数对齐透明卡，旧五节仍在",
              st_ex == 200 and "# 小桌记忆导出" in exp_md and "## 一、关于你" in exp_md
              and "## 三、压缩摘要" in exp_md and "## 五、带回来的小纪念品" in exp_md
              and "## 六、小桌对你的认识" in exp_md
              and h_prof in exp_md and h_claim in exp_md
              and len(epb) == c1["profiles"] and len(ecb) == c1["claims"]
              and all("来源：" in x and "更新：" in x for x in epb + ecb),
              {"profiles": len(epb), "claims": len(ecb), "ct": ct_ex})

        # 再各加 1 条 active：三处条数一起 +1
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,source_text,source_seq,"
                "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("kp-3", "C1", "作息", "早起", 2, 0.8, "我一般六点起", 9, "active", now, now))
            conn.execute(
                "INSERT INTO memory_claims(id,kind,content,summary,source_type,evidence_msg_id,confidence,importance,"
                "created_at,updated_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("kc-3", "semantic_fact", "阿哲周末要去爬山", "", "user_corrected", "", 0.8, 0.6, now, now, "active"))
            conn.commit()
        finally:
            conn.close()

        _, card2 = _get_json(base, "/api/memory/data-card")
        _, about2 = _get_json(base, "/api/memory/about-me")
        _, _, exp2 = _get_text(base, "/api/memory/export.md")
        h2p = f"### 画像（{card2['counts']['profiles']} 条）"
        h2c = f"### 记下来的事（{card2['counts']['claims']} 条）"
        check("A9 再各加 1 条：透明卡 / about-me / export.md 三处条数同步 +1",
              about2["counts"]["profiles"] == card2["counts"]["profiles"] == c1["profiles"] + 1
              and about2["counts"]["claims"] == card2["counts"]["claims"] == c1["claims"] + 1
              and h2p in exp2 and h2c in exp2
              and len(_bullets_between(exp2, h2p)) == card2["counts"]["profiles"]
              and len(_bullets_between(exp2, h2c)) == card2["counts"]["claims"],
              {"card": {"profiles": card2["counts"]["profiles"], "claims": card2["counts"]["claims"]},
               "about": about2["counts"]})

        # 只读：连调两次不变
        _, about3 = _get_json(base, "/api/memory/about-me")
        check("A10 只读：连续两次 about-me counts/条目完全一致",
              about3["counts"] == about2["counts"] and about3["sections"] == about2["sections"], "")

        # 脱敏：source_text 里带手机号 → 视图与导出都不出现原号码
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,source_text,source_seq,"
                "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("kp-tel", "A1", "联系", "备用机", 2, 0.7, "我手机号是13812345678", 12, "active", now, now))
            conn.commit()
        finally:
            conn.close()
        _, _, md_tel = _get_text(base, "/api/memory/about-me.md")
        check("A11 来源原话里的手机号先脱敏再展示（不出现 13812345678）",
              "13812345678" not in md_tel and "REDACTED" in md_tel,
              {"has_redacted": "REDACTED" in md_tel})

        # 空库/缺表宽厚
        from app.memory import knowledge_view as kv
        empty = sqlite3.connect(":memory:")
        try:
            r = kv.build(empty, now_ms=1)
            md0 = r.get("markdown") or ""
            check("A12 空库/缺表不抛错：counts 全 0，md 里两节都在且写明「还没有」",
                  r.get("ok") is True and r["counts"] == {"profiles": 0, "claims": 0}
                  and "### 画像（0 条）" in md0 and "### 记下来的事（0 条）" in md0
                  and "还没有画像条目" in md0 and "还没有记下来的事" in md0, r.get("counts"))
        finally:
            empty.close()

        # ---------- C. /api/proactive/audit 当天额度 ----------
        st_aud, aud0 = _get_json(base, "/api/proactive/audit")
        b0 = aud0.get("budget") or {}
        need = ("ok", "day", "calls", "limit_calls", "remaining_calls", "tokens", "limit_tokens",
                "remaining_tokens", "enabled")
        check("C1 audit 带 budget 9 个字段，默认 calls=0、remaining=limit、主动开口关着",
              st_aud == 200 and aud0.get("ok") is True and all(k in b0 for k in need)
              and b0.get("ok") is True and b0.get("calls") == 0 and b0.get("tokens") == 0
              and b0.get("remaining_calls") == b0.get("limit_calls")
              and b0.get("remaining_tokens") == b0.get("limit_tokens")
              and b0.get("enabled") is False and bool(b0.get("day")),
              b0)

        today = datetime.now().strftime("%Y-%m-%d")
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT OR REPLACE INTO m1_meta(key,value_json,updated_at) VALUES(?,?,?)",
                (f"budget:{today}", json.dumps({"calls": 2, "tokens": 120, "limit_calls": 5, "limit_tokens": 2000}), now))
            conn.commit()
        finally:
            conn.close()
        _, aud1 = _get_json(base, "/api/proactive/audit")
        b1 = aud1.get("budget") or {}
        check("C2 当天已用 2/5 次、120/2000 token → 还剩 3 次 / 1880 token",
              b1.get("ok") is True and b1.get("day") == today and b1.get("calls") == 2
              and b1.get("limit_calls") == 5 and b1.get("remaining_calls") == 3
              and b1.get("tokens") == 120 and b1.get("limit_tokens") == 2000
              and b1.get("remaining_tokens") == 1880, b1)

        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT OR REPLACE INTO m1_meta(key,value_json,updated_at) VALUES(?,?,?)",
                ("proactive_consent", json.dumps({"proactive_enabled": True}), now))
            conn.commit()
        finally:
            conn.close()
        _, aud2 = _get_json(base, "/api/proactive/audit")
        check("C3 主动开口打开后 budget.enabled=True（回看页据此隐藏「关着」标签）",
              (aud2.get("budget") or {}).get("enabled") is True, aud2.get("budget"))

        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT OR REPLACE INTO m1_meta(key,value_json,updated_at) VALUES(?,?,?)",
                (f"budget:{today}", json.dumps({"calls": 9, "tokens": 2500, "limit_calls": 5, "limit_tokens": 2000}), now))
            conn.commit()
        finally:
            conn.close()
        _, aud3 = _get_json(base, "/api/proactive/audit")
        b3 = aud3.get("budget") or {}
        check("C4 超上限（9/5 次、2500/2000 token）remaining 归 0 不为负",
              b3.get("remaining_calls") == 0 and b3.get("remaining_tokens") == 0, b3)

        check("C5 audit 原有字段仍在（items/count/limit/offset/has_more/summary）",
              all(k in aud3 for k in ("items", "count", "limit", "offset", "has_more", "summary")),
              sorted(aud3.keys()))

        # 工作台状态接口带 activity 字段（总管没启用时为 off 空串）
        _, ws_api = _get_json(base, "/api/pet/work-status")
        check("B8 GET /api/pet/work-status 返回 activity/activity_label 字段",
              "activity" in ws_api and "activity_label" in ws_api
              and ws_api.get("activity") == "" and ws_api.get("activity_label") == "", ws_api)
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    out = {"suite": "k668_backend", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed, "total": total,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    OUT.joinpath("k668_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n== {passed}/{total} passed -> {OUT / 'k668_backend.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())