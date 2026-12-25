# -*- coding: utf-8 -*-
"""K680 真浏览器验收（Edge + Playwright + 临时 uvicorn + 临时数据目录）：

1. memory.html 空库：离场包按钮可点、说明显示「共 0 条」，点击真实下载 JSON（total=0）；
2. 埋 1 条经历/画像/记下来的事/日记/承诺后刷新：说明「共 5 条」且各项与透明卡对齐，下载 JSON total=5；
3. shell.html 角色弹窗：关系作者须知 5 条只读展示，含「看不到私聊 / 模型临场发挥 / 随时改设定」，无可编辑控件；
4. 全程 0 JS 报错；截图 eval/autonomy/k680_memory_bundle.png、k680_character_notes.png。

用法：python -X utf8 scripts/test_k680_browser.py
输出：eval/autonomy/k680_browser.json
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k680-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": s[:900]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _seed_bundle_rows(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path), timeout=10)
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


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    data_dir = TMP / "appdata" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K680B_DATA_DIR"] = str(data_dir)
    env["K680B_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K680B_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K680B_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        up = False
        for _ in range(200):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        ck("B0 临时服务就绪", up, base)
        if not up:
            return 2
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                # ---------- memory.html：空库 ----------
                ctx = browser.new_context(viewport={"width": 920, "height": 1300}, accept_downloads=True)
                pg = ctx.new_page()
                errs: list[str] = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + "/memory.html", wait_until="domcontentloaded")
                pg.wait_for_function("() => { var n=document.getElementById('bundleNote'); return n && n.textContent.indexOf('共 0 条') >= 0; }", timeout=12000)
                note0 = pg.locator("#bundleNote").inner_text()
                link = pg.locator("#bundleDownload")
                ck("M1 空库按钮存在且可点（href/download 正确）",
                   link.count() == 1 and link.get_attribute("href") == "/api/memory/export-bundle"
                   and link.get_attribute("download") == "deskpet-relationship-bundle.json", link.get_attribute("href"))
                ck("M2 空库说明「共 0 条」并写清没有可带走的数据",
                   "共 0 条" in note0 and "现在还没有可带走的关系数据" in note0 and "只读、已脱敏" in note0, note0)
                with pg.expect_download(timeout=10000) as dl_info:
                    link.click()
                dl = dl_info.value
                dpath0 = TMP / "bundle_empty.json"
                dl.save_as(str(dpath0))
                b0 = json.loads(dpath0.read_text(encoding="utf-8"))
                ck("M3 空库点击真实下载 JSON，文件名与内容正确",
                   dl.suggested_filename == "deskpet-relationship-bundle.json"
                   and b0.get("schema_version") == 1 and (b0.get("manifest") or {}).get("counts", {}).get("total") == 0,
                   {"file": dl.suggested_filename, "total": (b0.get("manifest") or {}).get("counts", {}).get("total")})

                # ---------- 埋数据后刷新 ----------
                _seed_bundle_rows(data_dir / "deskpet.db")
                pg.reload(wait_until="domcontentloaded")
                pg.wait_for_function("() => { var n=document.getElementById('bundleNote'); return n && n.textContent.indexOf('共 5 条') >= 0; }", timeout=12000)
                note5 = pg.locator("#bundleNote").inner_text()
                ck("M4 埋 5 类数据后刷新：共 5 条且五节数字正确",
                   "共 5 条" in note5 and "画像 1" in note5 and "经历 1" in note5
                   and "记下来的事 1" in note5 and "日记 1" in note5 and "承诺 1" in note5, note5)
                with pg.expect_download(timeout=10000) as dl5_info:
                    pg.locator("#bundleDownload").click()
                dpath5 = TMP / "bundle5.json"
                dl5_info.value.save_as(str(dpath5))
                b5 = json.loads(dpath5.read_text(encoding="utf-8"))
                c5 = (b5.get("manifest") or {}).get("counts") or {}
                ck("M5 下载 JSON total=5 且五节各 1",
                   c5 == {"episodes": 1, "profiles": 1, "claims": 1, "diaries": 1, "commitments": 1, "total": 5}, c5)
                try:
                    pg.screenshot(path=str(OUT / "k680_memory_bundle.png"), full_page=False)
                except Exception as exc:
                    print("memory screenshot failed", exc, flush=True)
                ck("M6 memory.html 全程 0 JS 报错", not errs, errs[:3])
                ctx.close()

                # ---------- shell.html：角色作者须知 ----------
                ctx2 = browser.new_context(viewport={"width": 1280, "height": 860})
                pg2 = ctx2.new_page()
                errs2: list[str] = []
                pg2.on("pageerror", lambda e: errs2.append(str(e)))
                pg2.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
                pg2.wait_for_timeout(1700)
                try:
                    pg2.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
                except Exception:
                    pass
                pg2.wait_for_timeout(300)
                pg2.locator("#charBtn").click(timeout=5000)
                pg2.wait_for_selector("#charMask:not([hidden])", timeout=6000)
                pg2.wait_for_function("() => document.querySelectorAll('#charAuthorNotesList li').length === 5", timeout=8000)
                # 展开 details 看完整 5 条
                detail = pg2.locator("#charAuthorNotes")
                detail.evaluate("(el) => { el.open = true; }")
                pg2.wait_for_timeout(250)
                notes = pg2.locator("#charAuthorNotesList li").all_inner_texts()
                joined = "".join(notes)
                ck("C1 角色弹窗展示 5 条关系作者须知",
                   len(notes) == 5 and all(len(x.strip()) > 15 for x in notes), notes)
                ck("C2 须知含三个关键词并明说只读",
                   all(k in joined for k in ("看不到私聊", "模型临场发挥", "随时改设定"))
                   and "写角色卡前先看这 5 条" in detail.inner_text(), detail.inner_text()[:180])
                ctrl = pg2.locator("#charAuthorNotes input, #charAuthorNotes textarea, #charAuthorNotes button, #charAuthorNotes select").count()
                ck("C3 须知区域没有任何可编辑控件（只读）", ctrl == 0, ctrl)
                try:
                    pg2.screenshot(path=str(OUT / "k680_character_notes.png"), full_page=False)
                except Exception as exc:
                    print("shell screenshot failed", exc, flush=True)
                ck("C4 shell.html 角色弹窗 0 JS 报错", not errs2, errs2[:3])
                ctx2.close()

                # ---------- index.html：工作台状态气泡四档渲染 ----------
                ctx3 = browser.new_context(viewport={"width": 1280, "height": 860})
                pg3 = ctx3.new_page()
                errs3: list[str] = []
                pg3.on("pageerror", lambda e: errs3.append(str(e)))
                now3 = int(time.time() * 1000)
                stub_bubbles = [
                    {"task_id": "t_spark", "platform": "workbuddy", "nickname": "小布",
                     "platform_label": "小布 · WorkBuddy", "title": "短任务", "status": "done",
                     "status_label": "完成", "created_at": now3 - 3000, "updated_at": now3,
                     "elapsed_ms": 3000, "error": "", "tier": "sparkle", "celebrate": "sparkle",
                     "privacy": "project_name_only", "project_name": "p1"},
                    {"task_id": "t_confetti", "platform": "doubao", "nickname": "小豆",
                     "platform_label": "小豆 · 豆包", "title": "长任务", "status": "done",
                     "status_label": "完成", "created_at": now3 - 200000, "updated_at": now3,
                     "elapsed_ms": 200000, "error": "", "tier": "cheer", "celebrate": "confetti",
                     "privacy": "project_name_only", "project_name": "p2"},
                    {"task_id": "t_need", "platform": "qoder_cn", "nickname": "小千",
                     "platform_label": "小千 · Qoder CN", "title": "项目：p3", "status": "waiting_approval",
                     "status_label": "待审批", "created_at": now3 - 5000, "updated_at": now3,
                     "elapsed_ms": 5000, "error": "", "tier": "needs_you", "celebrate": "wave",
                     "privacy": "project_name_only", "project_name": "p3"},
                ]

                def handle_status(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": True, "enabled": True, "lead": "workbuddy", "lead_model": "mock",
                        "lead_effort": "", "available": True, "pending_approvals": [],
                        "bubbles": stub_bubbles, "platform_nicknames": {},
                    }, ensure_ascii=False))

                pg3.route("**/api/assistant/status*", handle_status)
                pg3.goto(base + "/index.html?test=1", wait_until="domcontentloaded", timeout=30000)
                pg3.wait_for_timeout(1300)
                for _ in range(5):
                    for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
                        try:
                            loc = pg3.locator(sel)
                            if loc.count() and loc.first.is_visible():
                                loc.first.click(timeout=800)
                                pg3.wait_for_timeout(160)
                        except Exception:
                            pass
                try:
                    pg3.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
                        var el=document.getElementById(id); if(el) el.classList.remove('on');
                        document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
                    pg3.evaluate("() => { try { window.refreshAssistantStatus && window.refreshAssistantStatus(); } catch(e) {} }")
                except Exception:
                    pass
                got = False
                for _ in range(25):
                    try:
                        if pg3.locator("#asstBubbles .asst-bubble").count() >= 2:
                            got = True
                            break
                    except Exception:
                        pass
                    pg3.wait_for_timeout(200)
                rows = pg3.locator("#asstBubbles .asst-bubble")
                tiers = [rows.nth(i).get_attribute("data-tier") for i in range(rows.count())]
                cls = [rows.nth(i).get_attribute("class") or "" for i in range(rows.count())]
                ck("W1 任务气泡渲染 data-tier 且分布 sparkle/cheer/needs_you",
                   got and all(t in ("quiet", "sparkle", "cheer", "needs_you") for t in tiers)
                   and "sparkle" in tiers and "cheer" in tiers and "needs_you" in tiers, {"tiers": tiers})
                ck("W2 长任务带 fx-confetti / 待审批带 tier-needs_you 样式",
                   any("fx-confetti" in c for c in cls) and any("tier-needs_you" in c for c in cls), cls)
                try:
                    pg3.screenshot(path=str(OUT / "k680_bubble_tiers.png"), full_page=False)
                except Exception as exc:
                    print("bubble screenshot failed", exc, flush=True)
                ck("W3 index.html 气泡区 0 JS 报错", not errs3, errs3[:3])
                ctx3.close()
            finally:
                browser.close()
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
            (OUT / "k680_browser.json").write_text(json.dumps({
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