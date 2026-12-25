# -*- coding: utf-8 -*-
"""K680 热点计划三项落地验收（后端 + 纯函数 + 接口）。

1. 工作台信号四阈值：bubble_tier / recent_task_bubbles / GET /api/assistant/status?quiet=1；
2. 角色作者须知：GET /api/characters 与 GET /api/characters/{cid} 只读附带 5 条；
3. 关系离场包与透明卡条数对齐（后续由 K680 浏览器脚本验前端按钮与下载）。

用法：python -X utf8 scripts/test_k680_polish.py
输出：eval/autonomy/k680_polish.json
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k680-"))
HUB_DB = TMP / "hub.sqlite3"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
HUB_CFG = TMP / "hub.mcp.json"
RESULTS: list[dict] = []


def check(name: str, ok: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(ok), "detail": s[:900]})
    print(f"{'PASS' if ok else 'FAIL'} {name} | {s[:220]}", flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _get(base: str, path: str, timeout=20.0):
    req = urllib.request.Request(base + path)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw[:200]}
        return e.code, body


def main() -> int:
    for _k, _v in {
        "WORKBENCH_HUB_MODE": "mock",
        "WORKBENCH_HUB_DB": str(HUB_DB),
        "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-ws"),
        "WORKBENCH_HUB_BOARD_DIR": str(TMP / "boards"),
        "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
        "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
        "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
        "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-ws"),
        "APPDATA": str(TMP / "appdata"),
        "DESKPET_DEV": "1",
    }.items():
        os.environ[_k] = _v
    HUB_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": sys.executable, "args": [str(HUB_SCRIPT)]}}}, ensure_ascii=False), encoding="utf-8")
    sys.path.insert(0, str(ROOT))

    # ---------- A 纯函数：四档与三阈值 ----------
    from app.assistant import hub_bridge as hb
    check("A1 四种 tier 常量齐", tuple(hb.BUBBLE_TIERS) == ("quiet", "sparkle", "cheer", "needs_you"), hb.BUBBLE_TIERS)
    check("A2 8s 阈值：7999→sparkle，8000→cheer",
          hb.bubble_tier("done", 7999) == ("sparkle", "sparkle")
          and hb.bubble_tier("done", 8000) == ("cheer", "cheer"), "")
    check("A3 3min 阈值：180000→cheer，180001→confetti",
          hb.bubble_tier("done", 180000) == ("cheer", "cheer")
          and hb.bubble_tier("done", 180001) == ("cheer", "confetti")
          and hb.bubble_tier("done", 600000) == ("cheer", "confetti"), "")
    check("A4 20s 阈值：20000→needs_you，20001→quiet",
          hb.bubble_tier("waiting_approval", 0, 0) == ("needs_you", "wave")
          and hb.bubble_tier("waiting_approval", 0, 20000) == ("needs_you", "wave")
          and hb.bubble_tier("waiting_approval", 0, 20001) == ("quiet", ""), "")
    check("A5 运行/失败/取消默认 quiet；silent 覆盖一切",
          all(hb.bubble_tier(s, 99999, 0) == ("quiet", "") for s in ("running", "queued", "failed", "cancelled", "unknown"))
          and hb.bubble_tier("done", 999999, 0, silent=True) == ("quiet", "")
          and hb.bubble_tier("waiting_approval", 0, 1, silent=True) == ("quiet", ""), "")
    check("A6 坏值/负值不抛错",
          hb.bubble_tier("done", "oops") == ("sparkle", "sparkle")
          and hb.bubble_tier("done", -500) == ("sparkle", "sparkle")
          and hb.bubble_tier("done", None, "bad") == ("sparkle", "sparkle")
          and hb.bubble_tier("waiting_approval", 0, -10) == ("needs_you", "wave"), "")
    check("A7 项目名只留最后一段",
          hb._project_name("C:\\work\\myproj\\") == "myproj"
          and hb._project_name("/home/me/app") == "app" and hb._project_name("") == "", "")

    # ---------- B recent_task_bubbles：埋任务验证 ----------
    now = 1_800_000_000_000
    conn = sqlite3.connect(str(HUB_DB))
    conn.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT, cwd TEXT);
    """)
    rows = [
        ("short", "workbuddy", "修一下 README 错别字", "done", now - 7000, now - 1000, "", "C:\\work\\myproj"),
        ("exact8", "doubao", "整理会议纪要", "done", now - 10000, now - 2000, "", ""),
        ("exact3m", "qoder_cn", "跑完回归", "done", now - 200000, now - 20000, "", "/home/me/app"),
        ("long", "xiaohuanxiong", "全量训练并评估一下效果", "done", now - 200002, now - 20001, "", ""),
        ("wait20", "workbuddy", "改一下配置", "waiting_approval", now - 60000, now - 20000, "", ""),
        ("wait21", "workbuddy", "改一下配置2", "waiting_approval", now - 60000, now - 20001, "", ""),
        ("run", "doubao", "正在跑", "running", now - 9000, now - 1000, "", ""),
        ("fail", "doubao", "失败的任务", "failed", now - 9000, now - 1000, "boom", ""),
        ("sec", "workbuddy", "帮我修 bug api_key=sk-live-1234567890ABCDEF 末尾标记TAILONLY", "waiting_approval", now - 1000, now, "", "C:\\Users\\secretname\\projX"),
        ("probe", "doubao", "Reply only OK.", "done", now - 1000, now - 1000, "", ""),
    ]
    conn.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()

    bs = hb.recent_task_bubbles(20, now_ms=now)
    by = {b["task_id"]: b for b in bs}
    check("B1 返回条数与探活过滤", len(bs) == 9 and "probe" not in by, sorted(by))
    check("B2 完成耗时分级：short/exact8/exact3m/long",
          by["short"]["tier"] == "sparkle" and by["exact8"]["tier"] == "cheer"
          and by["exact8"]["celebrate"] == "cheer" and by["exact3m"]["celebrate"] == "cheer"
          and by["exact3m"]["tier"] == "cheer" and by["long"]["celebrate"] == "confetti", 
          {k: (by[k]["tier"], by[k]["celebrate"], by[k]["elapsed_ms"]) for k in ("short", "exact8", "exact3m", "long")})
    check("B3 待审批 20s 阈值：wait20=needs_you，wait21=quiet",
          by["wait20"]["tier"] == "needs_you" and by["wait20"]["celebrate"] == "wave"
          and by["wait21"]["tier"] == "quiet", {k: (by[k]["tier"], by[k]["celebrate"]) for k in ("wait20", "wait21")})
    check("B4 运行/失败都是 quiet", by["run"]["tier"] == "quiet" and by["fail"]["tier"] == "quiet", "")
    check("B5 旧 K323 字段全部保留兼容",
          all(all(k in b for k in ("task_id", "platform", "nickname", "platform_label", "title", "status",
                                   "status_label", "created_at", "updated_at", "elapsed_ms", "error")) for b in bs),
          sorted(bs[0].keys()))
    blob = json.dumps(bs, ensure_ascii=False)
    check("B6 不含 prompt 全文原话/密钥明文/完整路径",
          "TAILONLY" not in blob and "sk-live-1234567890ABCDEF" not in blob
          and "secretname" not in blob and "prompt" not in by["sec"]
          and all(b.get("privacy") == "project_name_only" for b in bs), blob[:260])
    check("B7 project_name 只留文件夹名",
          by["short"]["project_name"] == "myproj" and by["exact3m"]["project_name"] == "app"
          and by["sec"]["project_name"] == "projX" and by["exact8"]["project_name"] == "", "")
    quiet_bs = hb.recent_task_bubbles(20, silent=True, now_ms=now)
    check("B8 silent=True 全部 quiet 且旧字段仍在",
          len(quiet_bs) == len(bs) and all(b["tier"] == "quiet" and b["celebrate"] == "" for b in quiet_bs), "")

    # ---------- C 临时服务：/api/assistant/status + /api/characters ----------
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["K680_DATA_DIR"] = str(data_dir)
    env["K680_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K680_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K680_PORT"]), log_level="warning")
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
        check("C0 临时服务就绪", ready, base)
        if not ready:
            return 2
        # 临时服务的 hub DB 是当前 HUB_DB；等待 app 启动后仍保留种子数据
        st, d1 = _get(base, "/api/assistant/status?session_id=k680")
        bb = d1.get("bubbles") or []
        tiers1 = {b["task_id"]: b["tier"] for b in bb}
        check("C1 status 返回 bubbles 带 tier/celebrate/privacy",
              st == 200 and len(bb) >= 6 and all("tier" in b and "celebrate" in b and b.get("privacy") == "project_name_only" for b in bb)
              and "needs_you" in tiers1.values() and "sparkle" in tiers1.values(), tiers1)
        st2, d2 = _get(base, "/api/assistant/status?session_id=k680&quiet=1")
        bb2 = d2.get("bubbles") or []
        check("C2 status?quiet=1 全部 quiet 且任务仍列出",
              st2 == 200 and len(bb2) == len(bb) and all(b["tier"] == "quiet" and b["celebrate"] == "" for b in bb2),
              {b["task_id"]: b["tier"] for b in bb2})
        st3, d3 = _get(base, "/api/assistant/status?session_id=k680")
        ser = json.dumps(d3, ensure_ascii=False)
        bub_ser = json.dumps(d3.get("bubbles") or [], ensure_ascii=False)
        check("C3 status 气泡不含 prompt 长尾/密钥明文/完整 cwd；整包不含密钥明文",
              "TAILONLY" not in bub_ser and "secretname" not in bub_ser
              and "sk-live-1234567890ABCDEF" not in ser
              and any("api_key=[REDACTED:secret]" in str(a.get("prompt")) for a in d3.get("pending_approvals") or []),
              [a.get("prompt", "")[:70] for a in d3.get("pending_approvals") or []])

        # ---------- D 角色作者须知 ----------
        from app.core import characters as ch
        check("D0 常量 5 条且含三个关键词",
              len(ch.AUTHOR_NOTES) == 5
              and all(k in "".join(ch.AUTHOR_NOTES) for k in ("看不到私聊", "模型临场发挥", "随时改设定")),
              list(ch.AUTHOR_NOTES))
        stl, dl = _get(base, "/api/characters")
        notes = dl.get("author_notes") or []
        check("D1 GET /api/characters 顶层带 5 条 author_notes",
              stl == 200 and dl.get("ok") is True and len(notes) == 5
              and all(isinstance(x, str) and len(x) > 10 for x in notes), notes)
        check("D2 列表接口角色项不带 author_notes（只读顶层，不污染角色数据）",
              all("author_notes" not in it for it in dl.get("items") or []) and len(dl.get("items") or []) >= 1, len(dl.get("items") or []))
        std, dd = _get(base, "/api/characters/default")
        check("D3 GET /api/characters/default 返回 character + 5 条 author_notes",
              std == 200 and dd.get("ok") is True and (dd.get("character") or {}).get("id") == "default"
              and dd.get("author_notes") == notes, sorted(dd.keys()))
        stm, _ = _get(base, "/api/characters/not-exist-xyz")
        check("D4 不存在的角色详情返回 404", stm == 404, stm)
        # 创建/改名仍可用，且 author_notes 不会写进返回的 character
        req = urllib.request.Request(base + "/api/characters", method="POST",
                                     data=json.dumps({"name": "阿测", "activate": False, "description": "测试角色"}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                dc = json.loads(r.read().decode("utf-8"))
            cid = (dc.get("character") or {}).get("id") or ""
            stn, dn = _get(base, "/api/characters/" + cid)
            check("D5 新建角色详情仍带 5 条 author_notes 且角色体不混入",
                  cid != "" and stn == 200 and len(dn.get("author_notes") or []) == 5
                  and "author_notes" not in (dn.get("character") or {}), cid)
        except Exception as exc:
            check("D5 新建角色详情仍带 5 条 author_notes 且角色体不混入", False, str(exc))

        # ---------- E 离场包与透明卡计数对齐 ----------
        stb1, b_before = _get(base, "/api/memory/export-bundle")
        stc1, card1 = _get(base, "/api/memory/data-card")
        c1 = (b_before.get("manifest") or {}).get("counts") or {}
        cc1 = card1.get("counts") or {}
        keys = ("episodes", "profiles", "claims", "diaries")
        check("E1 空库两接口 4 个重叠计数一致（均 0）",
              stb1 == 200 and stc1 == 200 and all(c1.get(k) == cc1.get(k) == 0 for k in keys),
              {"bundle": c1, "card": cc1})
        # 埋一条经历、画像、记下来的事、日记、承诺
        dbp = data_dir / "deskpet.db"
        conn = sqlite3.connect(str(dbp))
        try:
            ts = 1766630000000
            conn.execute("INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, confidence, tag, status, zone, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         ("k680-ep", "s", "小桌", ts, "一起把离场包封面画好了", "s", 0.9, 0.8, "生活", "active", "core", ts))
            conn.execute("INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, source_text, source_seq, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (1, "habits", "fruit", "爱吃橘子", "brief", 0.9, "我爱吃橘子", 1, "active", ts, ts))
            conn.execute("INSERT INTO memory_claims(id, kind, content, summary, source_type, confidence, importance, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         ("k680-cl", "fact", "周五要交周报", "", "user_stated", 0.9, 0.8, "active", ts, ts))
            conn.execute("INSERT INTO diaries(session_id, day, title, text, model, source_ids, created_at) VALUES(?,?,?,?,?,?,?)",
                         ("s", "2026-12-25", "今天", "把关系数据离场包做完了。", "", "k680-ep", ts))
            conn.execute("INSERT INTO commitments(id, session_id, text, kind, who_from, who_to, due_at, status, evidence_quote, source_kind, created_by, created_at, updated_at, resolved_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         ("k680-cm", "s", "周六把书还回图书馆", "promise", "user", "小桌", ts + 86400000, "open", "周六把书还回图书馆", "user_stated", "user", ts, ts, 0))
            conn.commit()
        finally:
            conn.close()
        stb2, b2 = _get(base, "/api/memory/export-bundle")
        stc2, card2 = _get(base, "/api/memory/data-card")
        c2 = (b2.get("manifest") or {}).get("counts") or {}
        cc2 = card2.get("counts") or {}
        check("E2 埋 1 条后 4 个重叠计数仍对齐，且 total=5 含承诺",
              stb2 == 200 and stc2 == 200 and all(c2.get(k) == cc2.get(k) == 1 for k in keys)
              and c2.get("commitments") == 1 and c2.get("total") == 5, {"bundle": c2, "card": cc2})
        return 0 if all(r["ok"] for r in RESULTS) else 1
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            (OUT / "k680_polish.json").write_text(json.dumps({
                "ok": all(r["ok"] for r in RESULTS),
                "pass": sum(1 for r in RESULTS if r["ok"]),
                "total": len(RESULTS),
                "results": RESULTS,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            print("write result failed:", exc, flush=True)


if __name__ == "__main__":
    rc = main()
    print(f"SUMMARY {sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)}", flush=True)
    sys.exit(rc)