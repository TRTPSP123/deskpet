# -*- coding: utf-8 -*-
"""K679 关系数据离场包（GET /api/memory/export-bundle）机器验收。

用法：python -X utf8 scripts/test_k679_export_bundle.py
输出：eval/autonomy/k679_export_bundle.json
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k679-"))
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(ok), "detail": s[:700]})
    print(f"{'PASS' if ok else 'FAIL'} {name} | {s[:200]}", flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _get(base: str, path: str, timeout=30.0):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        raw = r.read().decode("utf-8")
        return r.status, dict(r.headers), raw


def main() -> int:
    from app.memory import portability as _pb

    check("A1 模块 app.memory.portability 存在", bool(importlib.util.find_spec("app.memory.portability")))

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "deskpet.db"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K679_DATA_DIR"] = str(data_dir)
    env["K679_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K679_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K679_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ready = False
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=3):
                    ready = True
                    break
            except Exception:
                time.sleep(0.25)
        check("A0 临时服务就绪", ready, base)
        if not ready:
            return 2

        st, headers, raw = _get(base, "/api/memory/export-bundle")
        ctype = headers.get("content-type") or headers.get("Content-Type") or ""
        cdisp = headers.get("content-disposition") or headers.get("Content-Disposition") or ""
        check("A2 HTTP 200 + JSON 附件头 + 文件名",
              st == 200 and "application/json" in ctype and "deskpet-relationship-bundle.json" in cdisp,
              {"status": st, "ctype": ctype, "cdisp": cdisp})
        b0 = json.loads(raw)
        check("A3 顶层结构完整且 schema_version=1",
              b0.get("ok") is True and b0.get("schema_version") == 1
              and isinstance(b0.get("exported_at"), int)
              and all(k in b0 for k in ("manifest", "sections")), sorted(b0.keys()))
        m0 = b0["manifest"]
        sec0 = b0["sections"]
        empty_counts = m0.get("counts") or {}
        check("A4 空库先验：五节与 total 全 0、无缺失表",
              all(empty_counts.get(k) == 0 for k in _pb.SECTION_KEYS)
              and empty_counts.get("total") == 0 and m0.get("missing_tables") == [],
              {"counts": empty_counts, "missing": m0.get("missing_tables")})

        # 埋数据：含 PII、密钥样文本、已删除/归档行，验证过滤与脱敏
        conn = sqlite3.connect(str(db_path))
        try:
            now = 1766630000000
            conn.executemany(
                "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, "
                "tag, status, zone, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    ("ep-a", "s1", "小桌", now, "我的手机 13800138000，邮箱 me@example.com", "s1", 0.9, 0.9,
                     "生活", "active", "core", now),
                    ("ep-b", "s1", "小桌", now - 1000, "昨天去公园走了两圈", "s1", 0.7, 0.8,
                     "生活", "active", "hot", now),
                    ("ep-del", "s1", "小桌", now, "这条已删除经历不该出现", "s1", 0.5, 0.5,
                     "生活", "deleted", "cold", now),
                ],
            )
            conn.executemany(
                "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, source_text, "
                "source_seq, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (1, "habits", "drink", "喜欢喝热水", "brief", 0.9, "我说过手机 13900139000", 3, "active", now, now),
                    (2, "work", "job", "做软件测试", "brief", 0.8, "聊天里提到", 5, "active", now, now),
                    (3, "old", "gone", "已归档画像不该出现", "brief", 0.5, "", 0, "archived", now, now),
                ],
            )
            conn.executemany(
                "INSERT INTO memory_claims(id, kind, content, summary, source_type, confidence, importance, "
                "status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                [
                    ("cl-1", "promise", "我答应周六给妈妈打电话", "", "user_stated", 0.9, 0.8, "active", now, now),
                    ("cl-2", "fact", "我养了一只叫团子的猫", "", "user_stated", 0.85, 0.7, "active", now - 5, now - 5),
                    ("cl-old", "fact", "这条已被替代不该出现", "", "user_stated", 0.5, 0.5, "superseded", now, now),
                ],
            )
            conn.execute(
                "INSERT INTO diaries(session_id, day, title, text, model, source_ids, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                ("s1", "2026-12-24", "平安夜日记", "今天收到 api_key=supersecret1234567890 和 sk-abcdefghijklmnop 的测试消息，没真发。",
                 "", "ep-a", now),
            )
            conn.executemany(
                "INSERT INTO commitments(id, session_id, text, kind, who_from, who_to, due_at, status, "
                "evidence_quote, source_kind, created_by, created_at, updated_at, resolved_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    ("cm-1", "s1", "周六给妈妈打电话", "promise", "user", "小桌", now + 86400000, "open",
                     "我答应周六给妈妈打电话", "user_stated", "user", now, now, 0),
                    ("cm-2", "s1", "帮朋友看简历", "promise", "user", "小桌", now - 86400000, "resolved",
                     "帮朋友看简历", "user_stated", "user", now, now, now),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        st2, h2, raw2 = _get(base, "/api/memory/export-bundle")
        b = json.loads(raw2)
        m = b["manifest"]
        sec = b["sections"]
        c = m["counts"]
        check("A5 埋数据后 HTTP 200 且五节 counts 精确（2/2/2/1/2，总 9）",
              st2 == 200 and c == {"episodes": 2, "profiles": 2, "claims": 2, "diaries": 1,
                                   "commitments": 2, "total": 9}, c)
        check("A6 仅导出 active 经历，deleted 行不出现",
              [x["id"] for x in sec["episodes"]] == ["ep-a", "ep-b"]
              and "已删除经历不该出现" not in raw2, [x["id"] for x in sec["episodes"]])
        check("A7 手机号/邮箱已脱敏（原文与占位符）",
              "13800138000" not in raw2 and "me@example.com" not in raw2
              and "[REDACTED:phone]" in raw2 and "[REDACTED:email]" in raw2, "")
        check("A8 密钥样文本已强制脱敏（原文不出现）",
              "supersecret1234567890" not in raw2 and "sk-abcdefghijklmnop" not in raw2
              and ("[REDACTED:secret]" in raw2 or "[REDACTED:api_key]" in raw2), "")
        profs = sec["profiles"]
        check("A9 仅 active 画像，source_text 已脱敏且不含归档项",
              len(profs) == 2 and all("已归档" not in x["value"] for x in profs)
              and "13900139000" not in raw2 and any("[REDACTED:phone]" in x["source_text"] for x in profs),
              [(x["id"], x["source_text"]) for x in profs])
        check("A10 仅 active 记下来的事，superseded 不出现",
              len(sec["claims"]) == 2 and {x["id"] for x in sec["claims"]} == {"cl-1", "cl-2"}
              and all("已替代" not in x["content"] for x in sec["claims"]),
              [x["id"] for x in sec["claims"]])
        check("A11 日记 title/text 带出且文本已脱敏",
              len(sec["diaries"]) == 1 and sec["diaries"][0]["title"] == "平安夜日记"
              and "[REDACTED:secret]" in sec["diaries"][0]["text"]
              and "[REDACTED:api_key]" in sec["diaries"][0]["text"], sec["diaries"])
        check("A12 承诺 open/resolved 均带出，due_at/status/resolved_at 完整",
              {x["id"] for x in sec["commitments"]} == {"cm-1", "cm-2"}
              and {x["status"] for x in sec["commitments"]} == {"open", "resolved"}
              and all(isinstance(x["due_at"], int) and x["due_at"] > 0 for x in sec["commitments"]),
              [(x["id"], x["status"], x["due_at"]) for x in sec["commitments"]])
        recomputed = _pb.checksum(sec)
        tampered = json.loads(json.dumps(sec, ensure_ascii=False))
        tampered["episodes"][0]["what"] += "（被改）"
        check("A13 checksum 与 sections 重算一致，改动任意条目后校验和变化",
              recomputed == m["checksum_sha256"] and len(recomputed) == 64
              and _pb.checksum(tampered) != recomputed,
              {"manifest": m["checksum_sha256"], "recomputed": recomputed})

        conn = sqlite3.connect(str(db_path))
        try:
            before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("episodes", "user_profile", "memory_claims", "diaries", "commitments")}
        finally:
            conn.close()
        _, _, raw3 = _get(base, "/api/memory/export-bundle")
        b3 = json.loads(raw3)
        conn = sqlite3.connect(str(db_path))
        try:
            after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                     for t in ("episodes", "user_profile", "memory_claims", "diaries", "commitments")}
        finally:
            conn.close()
        check("A14 连续两次导出 sections/counts/checksum 不变且数据库行数不变（只读）",
              b3["sections"] == sec and b3["manifest"]["counts"] == c
              and b3["manifest"]["checksum_sha256"] == m["checksum_sha256"] and before == after,
              {"before": before, "after": after})
        blob = json.dumps(b, ensure_ascii=False)
        check("A15 不含原始聊天/配置/密钥字段与明文值",
              all(k not in sec for k in ("messages", "settings", "config", "sessions"))
              and "supersecret1234567890" not in blob and "api_key=supersecret" not in blob
              and "password" not in blob.lower()
              and "sk-abcdef" not in blob, sorted(sec.keys()))

        # 空内存库：逐节安全降级
        mem = sqlite3.connect(":memory:")
        try:
            r = _pb.build_bundle(mem, now_ms=123)
        finally:
            mem.close()
        check("A16 空内存库：ok=True、counts 全 0、缺 5 表、校验和为 64 位 hex",
              r["ok"] is True and r["exported_at"] == 123 and r["manifest"]["counts"]["total"] == 0
              and set(r["manifest"]["missing_tables"]) == set(_pb.SECTION_KEYS)
              and len(r["manifest"]["checksum_sha256"]) == 64, r["manifest"]["missing_tables"])

        # 坏值容错：只有 episodes 表，salience/when_time/confidence 写坏字符串也不能崩
        mem2 = sqlite3.connect(":memory:")
        try:
            mem2.execute("CREATE TABLE episodes(id TEXT, session_id TEXT, who TEXT, when_time TEXT, what TEXT, "
                         "salience TEXT, confidence TEXT, tag TEXT, zone TEXT, created_at TEXT, status TEXT)")
            mem2.execute("INSERT INTO episodes VALUES('e1','s','x','bad','坏值测试','oops','nan','','hot','nope','active')")
            r2 = _pb.build_bundle(mem2, now_ms=456)
        finally:
            mem2.close()
        ep = r2["sections"]["episodes"][0] if r2["sections"]["episodes"] else {}
        check("A17 坏值容错：坏 salience/confidence 归 0.0、坏时间归 0，缺表不崩",
              r2["ok"] is True and r2["sections"]["episodes"] and ep["salience"] == 0.0
              and ep["confidence"] == 0.0 and ep["when_time"] == 0 and ep["created_at"] == 0
              and "episodes" not in r2["manifest"]["missing_tables"]
              and len(r2["manifest"]["missing_tables"]) == 4,
              {"counts": r2["manifest"]["counts"], "ep": ep})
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
    out_path = Path(os.environ.get("K679_OUT") or (OUT / "k679_export_bundle.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "suite": "k679_export_bundle", "passed": passed, "total": total,
        "ok": passed == total, "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK679 export bundle: {passed}/{total} PASS -> {out_path}", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())