# -*- coding: utf-8 -*-
"""K667 关系数据透明卡（GET /api/memory/data-card）机器验收。

用法：python -X utf8 scripts/test_k667_data_card.py
输出：eval/autonomy/k667_data_card.json
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k667-"))
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(ok), "detail": s[:600]})
    print(f"{'PASS' if ok else 'FAIL'} {name} | {s[:200]}", flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _get(base: str, path: str, timeout=30.0):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main() -> int:
    check("A1 模块 app.memory.data_card 存在", bool(importlib.util.find_spec("app.memory.data_card")))

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "deskpet.db"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K667_DATA_DIR"] = str(data_dir)
    env["K667_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K667_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K667_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ready = False
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                _get(base, "/api/health", timeout=3)
                ready = True
                break
            except Exception:
                time.sleep(0.25)
        check("A0 临时服务就绪", ready, base)
        if not ready:
            return 2

        st, card = _get(base, "/api/memory/data-card")
        check("A2 HTTP 200 且 ok=True", st == 200 and card.get("ok") is True, {"status": st})
        need = ("counts", "changes", "proactive", "controls", "data_paths", "plain_lines", "generated_at")
        check("A3 结构含 7 个顶层字段", all(k in card for k in need), sorted(card.keys()))
        counts = card.get("counts") or {}
        changes = card.get("changes") or {}
        check("A4 counts 6 项均为非负整数",
              len(counts) == 6 and all(isinstance(v, int) and v >= 0 for v in counts.values()), counts)
        check("A5 changes 字段齐且账本链完好",
              {"ledger_events", "ledger_chain_ok", "profile_changes", "deletions", "compressions"} <= set(changes)
              and changes.get("ledger_chain_ok") is True, changes)
        check("A6 plain_lines ≥3 句且第一句带数字",
              len(card.get("plain_lines") or []) >= 3 and str(counts.get("episodes")) in card["plain_lines"][0],
              card.get("plain_lines"))
        check("A7 主动开口默认关着且大白话说明",
              card["proactive"].get("enabled") is False and any("关着" in x for x in card["plain_lines"]),
              card["proactive"])
        blob = json.dumps(card, ensure_ascii=False)
        check("A8 卡片不含外链/凭证样字符串",
              "http://" not in blob and "https://" not in blob and "key" not in blob.lower(), "")

        # 控制入口必须都指向真实存在的路由（以运行中服务的 /openapi.json 为准）
        with urllib.request.urlopen(base + "/openapi.json", timeout=10) as r:
            openapi_paths = set((json.loads(r.read().decode("utf-8")).get("paths") or {}).keys())
        missing = [c["path"] for c in card["controls"] if c["path"] not in openapi_paths]
        check("A9 controls 6 个入口全部对应现有路由", len(card["controls"]) == 6 and not missing,
              {"n": len(card["controls"]), "missing": missing, "openapi_paths": len(openapi_paths)})

        # 埋数据：直接写临时库，验证只读汇总能看见
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            now = int(time.time() * 1000)
            for i in range(2):
                conn.execute(
                    "INSERT INTO episodes(session_id, who, when_time, what, result, source_ids, salience, confidence, "
                    "version, status, zone, extraction_strength, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("s-k667", "小桌", now, f"K667 测试经历 {i}", "", "k667", 5, 0.9, 1, "active", "core", 1, now),
                )
            conn.execute(
                "INSERT INTO user_profile(category, facet, value, detail_level, confidence, source_text, status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("habits", "drink", "喜欢喝热水", "brief", 0.8, "k667", "active", now, now),
            )
            conn.execute(
                "INSERT INTO diaries(session_id, day, text, model, source_ids, created_at, title) VALUES(?,?,?,?,?,?,?)",
                ("s-k667", "2026-12-24", "K667 测试日记", "", "k667", now, "测试"),
            )
            conn.execute(
                "INSERT INTO permission_locks(id, scope_type, scope_key, raw_text, session_id, active, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("lk-k667", "topic", "测试话题", "别再提测试话题", "s-k667", 1, now, now),
            )
            conn.commit()
            from app.memory import ledger as _ledger
            _ledger.append_ledger(conn, "k667_test", "episode", "e1", {"n": 1}, now=now)
            _ledger.append_ledger(conn, "k667_test", "episode", "e2", {"n": 2}, now=now + 1)
            conn.commit()
        finally:
            conn.close()

        _, card2 = _get(base, "/api/memory/data-card")
        c2 = card2["counts"]
        ch2 = card2["changes"]
        check("A10 新写 2 经历/1 画像/1 日记/1 拉黑 后计数准确",
              c2["episodes"] - counts["episodes"] == 2 and c2["profiles"] - counts["profiles"] == 1
              and c2["diaries"] - counts["diaries"] == 1 and c2["locks_active"] - counts["locks_active"] == 1,
              {"before": counts, "after": c2})
        check("A11 账本事件 +2 且哈希链仍完好",
              ch2["ledger_events"] - changes["ledger_events"] == 2 and ch2["ledger_chain_ok"] is True, ch2)

        # 只读：连调两次计数不变
        _, card3 = _get(base, "/api/memory/data-card")
        check("A12 只读：连续两次调用 counts/changes 完全一致",
              card3["counts"] == c2 and card3["changes"] == ch2, "")

        # 账本被篡改 → 透明卡如实报 chain_ok=False，但不 500
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("UPDATE memory_ledger SET payload_hash='deadbeef' WHERE seq=(SELECT MIN(seq) FROM memory_ledger)")
            conn.commit()
        finally:
            conn.close()
        st4, card4 = _get(base, "/api/memory/data-card")
        check("A13 账本被改后仍 200 且 ledger_chain_ok=False",
              st4 == 200 and card4["changes"]["ledger_chain_ok"] is False,
              {"broken_seq": card4["changes"].get("ledger_broken_seq")})

        # 空库宽容：build() 在没有任何表的 sqlite 上也返回 ok
        from app.memory import data_card as _dc
        empty = sqlite3.connect(":memory:")
        try:
            r = _dc.build(empty, now_ms=1)
            check("A14 空库/缺表不抛错且 counts 全 0",
                  r.get("ok") is True and all(v == 0 for v in r["counts"].values())
                  and len(r["plain_lines"]) >= 3, r["counts"])
        finally:
            empty.close()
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
    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed, "total": total,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    OUT.joinpath("k667_data_card.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n== {passed}/{total} passed -> {OUT / 'k667_data_card.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())