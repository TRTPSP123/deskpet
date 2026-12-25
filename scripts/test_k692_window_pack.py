# -*- coding: utf-8 -*-
"""K692 桌宠角色窗口专项验收（本机 Edge + 临时后端，读源码 web 目录）。

运行：python -X utf8 scripts/test_k692_window_pack.py
输出：eval/autonomy/k692_window_pack.json

覆盖：
  ① 状态退化时不把 manifest 指定的 idle（老婆包 empress）冲掉；关键词能把
     bride_turn/sparkler/magic/firework/cake/petals 分给对应状态；
  ② 没手写绑定的多动作包自动启用头/身/脚/双击热区，点身体真的播不同动作；
  ③ 点 📁 能打开动作管理；切换形象成功后形象行恢复可点、能再次切换/再点 📁；
  ④ 待机只有一段时，待机轮播能换播包里其它动作。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
REAL_PACKS = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\petpacks")
TMP = Path(tempfile.mkdtemp(prefix="dp-k692-br-"))
RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:260] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait(page, js: str, pred, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = page.evaluate(js)
            if pred(last):
                return True, last
        except Exception as exc:  # noqa: BLE001
            last = f"ERR:{exc}"
        time.sleep(0.12)
    return False, last


def _dismiss_tour(page) -> None:
    for _ in range(12):
        hidden = page.evaluate("(function(){var t=document.getElementById('tourModal'); return !t || t.hidden;})()")
        if hidden:
            return
        page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t){var c=document.getElementById('tourClose'); if(c) c.click(); t.hidden=true;}})()")
        page.wait_for_timeout(180)


def _prepare_packs() -> None:
    dst = TMP / "appdata" / "data" / "petpacks"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_PACKS / "active.json", dst / "active.json")
    for name in ("pack_0f891642", "pack_07871749"):
        shutil.copytree(REAL_PACKS / name, dst / name)


def _snap(page) -> dict:
    return page.evaluate("window.__packK692 && window.__packK692.snapshot ? window.__packK692.snapshot() : null")


def _shot_src(page) -> str:
    return page.evaluate("(function(){var v=document.querySelector('#frames video'); return v ? (v.currentSrc || v.src || '') : '';})()")


def _close_anim(page) -> None:
    page.evaluate("(function(){var b=document.getElementById('animClose'); if(b) b.click();})()")
    page.wait_for_timeout(150)


def _pack_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 1200, "height": 860})
    ctx.add_init_script("try{localStorage.setItem('deskpet.tour.v1','1');}catch(e){}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    ok, _ = _wait(page, "!!(window.__packK692 && window.__packK692.snapshot && window.__packK692.snapshot().states && Object.keys(window.__packK692.snapshot().states).length)", bool, 12)
    ck("页面加载并拿到形象状态", ok)
    _dismiss_tour(page)
    page.wait_for_timeout(500)

    s = _snap(page) or {}
    states = s.get("states") or {}
    idle = s.get("idle") or ""
    ev["snapshot_initial"] = s
    ck("退化重建保留 manifest 的 idle（empress）", idle.endswith("chroma_yb_empress.webm"), idle)
    ck("greet 映射到 bride_turn", str(states.get("greet", "")).endswith("chroma_bride_turn.webm"), states.get("greet"))
    ck("wave 映射到 bride_turn", str(states.get("wave", "")).endswith("chroma_bride_turn.webm"), states.get("wave"))
    ck("happy 映射到 bride", str(states.get("happy", "")).endswith("chroma_bride.webm"), states.get("happy"))
    ck("excited/festival 映射到 sparkler",
       str(states.get("excited", "")).endswith("chroma_yb_sparkler.webm") and str(states.get("festival", "")).endswith("chroma_yb_sparkler.webm"),
       {"excited": states.get("excited"), "festival": states.get("festival")})
    ck("magic 映射到 magic", str(states.get("magic", "")).endswith("chroma_yb_magic.webm"), states.get("magic"))
    ck("eat 映射到 cake", str(states.get("eat", "")).endswith("chroma_yb_cake.webm"), states.get("eat"))
    ck("calm 映射到 petals", str(states.get("calm", "")).endswith("chroma_petals.webm"), states.get("calm"))
    ck("celebrate 映射到 firework", str(states.get("celebrate", "")).endswith("chroma_yb_firework.webm"), states.get("celebrate"))
    distinct = {str(v) for v in states.values() if v}
    ck("状态不再全部指向同一文件（>=7 个不同动作）", len(distinct) >= 7, {"distinct": len(distinct)})

    ck("无手写绑定的多动作包进入点击模式", s.get("clickMode") is True, s.get("clickMode"))
    auto = s.get("auto") or []
    ck("自动热区候选排除 idle 且有 >=8 段", len(auto) >= 8 and all(x.get("url") != idle for x in auto), {"n": len(auto)})
    binds = s.get("bindings") or {}
    b_head, b_body, b_tail, b_dbl = [(binds.get(k) or {}).get("url") for k in ("head", "body", "tail", "dbl")]
    ck("头/身/脚/双击自动绑定齐全且互不相同",
       bool(b_head and b_body and b_tail and b_dbl) and len({b_head, b_body, b_tail, b_dbl}) == 4,
       {"head": b_head, "body": b_body, "tail": b_tail, "dbl": b_dbl})
    ck("点身体的动作不是 idle 同一段", bool(b_body) and b_body != idle, {"body": b_body, "idle": idle})
    hits_on = page.evaluate("document.getElementById('petHits').classList.contains('on')")
    shown = page.evaluate("Array.prototype.filter.call(document.querySelectorAll('#petHits .pet-hit'), function(e){return e.style.display !== 'none';}).map(function(e){return e.getAttribute('data-hit');})")
    ck("热区层已开启且头/身/脚热区可见", hits_on and set(["head", "body", "tail"]).issubset(set(shown)), {"on": hits_on, "shown": shown})
    ev["hit_titles"] = page.evaluate("Array.prototype.map.call(document.querySelectorAll('#petHits .pet-hit'), function(e){return e.title;})")

    # 点身体：真实点热区 → 230ms 后 triggerPackHit → playPackClip
    pre_click = _snap(page) or {}
    ev["pre_body_click"] = {"playing": pre_click.get("playing"), "oneshot": pre_click.get("oneshot"), "src": _shot_src(page), "t": page.evaluate("performance.now()")}
    page.evaluate("""(function(){
      window.__k692Trace = [];
      window.__k692TraceTimer = setInterval(function(){
        var s = window.__packK692.snapshot();
        var v = document.querySelector('#frames video');
        window.__k692Trace.push({t: Math.round(performance.now()), playing: s.playing, oneshot: s.oneshot,
          src: v ? (v.currentSrc || v.src || '').split('/').pop() : '', tag: (document.getElementById('faceTag') || {}).textContent});
      }, 40);
    })()""")
    page.evaluate("(function(){var el=document.querySelector('#petHits .pet-hit[data-hit=\"body\"]'); if(el) el.click();})()")
    page.wait_for_timeout(900)
    trace = page.evaluate("(function(){clearInterval(window.__k692TraceTimer); return window.__k692Trace || [];})()")
    ev["body_click_trace"] = trace[:80]
    hit_samples = [r for r in trace if r.get("playing") == "__hit" and r.get("oneshot") is True and str(b_body).split("/")[-1] in (r.get("src") or "")]
    src2 = _shot_src(page)
    tag2 = page.evaluate("(function(){var t=document.getElementById('faceTag'); return t ? t.textContent : '';})()")
    ev["after_body_click"] = {"hit_samples": len(hit_samples), "src": src2, "tag": tag2, "trace": trace[-8:]}
    ck("点身体后进入一次性互动并播放 body 对应动作", bool(hit_samples),
       {"hit_samples": len(hit_samples), "pre": ev.get("pre_body_click"), "last": trace[-4:]})
    ck("点身体后头顶提示有变化", tag2 not in ("", "待机"), tag2)

    # 等一次性动作结束/被看门狗收尾，避免影响后续切包
    _wait(page, "window.__packK692.snapshot().oneshot === false", lambda v: v is True, 8)

    # 打开形象设置菜单
    page.click("#faceMenuBtn")
    ok, _ = _wait(page, "!document.getElementById('faceMenu').hidden && document.querySelectorAll('#packList .pack-row').length >= 2", lambda v: v is True, 4)
    ck("形象设置菜单打开并渲染形象列表", ok)
    page.wait_for_timeout(250)

    # 点当前（老婆）这一行的 📁，应打开动作管理
    page.evaluate("(function(){var el=document.querySelector('.pack-row.on .pack-mgr'); if(el) el.click();})()")
    ok, _ = _wait(page, "!document.getElementById('animModal').hidden", lambda v: v is True, 4)
    title1 = page.evaluate("(function(){var t=document.getElementById('animTitle'); return t ? t.textContent : '';})()")
    ck("点当前形象 📁 能打开动作管理", ok and "老婆" in title1, {"ok": ok, "title": title1})
    ok2, _ = _wait(page, "document.querySelectorAll('#animList .anim-card').length >= 5", lambda v: v is True, 6)
    ck("动作管理能读出当前形象的动作列表", ok2, page.evaluate("document.querySelectorAll('#animList .anim-card').length"))
    _close_anim(page)

    # 切到古风女
    before_disabled = page.evaluate("Array.prototype.map.call(document.querySelectorAll('#packList .pack-row'), function(r){return r.disabled;})")
    ck("未切换前形象行可点", before_disabled and not any(before_disabled), before_disabled)
    page.evaluate("(function(){var r=document.querySelector('.pack-row[data-pack-id=\"pack_07871749\"]'); if(r) r.click();})()")
    ok, cur = _wait(page, "(function(){var on=document.querySelector('#packList .pack-row.on'); return on ? on.getAttribute('data-pack-id') : '';})()", lambda v: v == "pack_07871749", 12)
    page.wait_for_timeout(400)
    rows_after = page.evaluate("Array.prototype.map.call(document.querySelectorAll('#packList .pack-row'), function(r){return {id:r.getAttribute('data-pack-id'), disabled:!!r.disabled, on:r.classList.contains('on')};})")
    ck("切换到自己（古风女）成功且「正在用」更新", ok, {"current": cur, "rows": rows_after})
    ck("切换成功后所有形象行恢复可点（不再 disabled）", bool(rows_after) and all(not r["disabled"] for r in rows_after), rows_after)

    # 切换后立刻再点 📁（用户报的「切换后文件夹没反应」）
    page.evaluate("(function(){var el=document.querySelector('.pack-row.on .pack-mgr'); if(el) el.click();})()")
    ok, _ = _wait(page, "!document.getElementById('animModal').hidden", lambda v: v is True, 4)
    title2 = page.evaluate("(function(){var t=document.getElementById('animTitle'); return t ? t.textContent : '';})()")
    ck("切换后点新形象的 📁 仍能打开动作管理", ok and "古风" in title2, {"ok": ok, "title": title2})
    _close_anim(page)

    # 再切回老婆（用户报的「第二次点角色切换切不过来」）
    page.evaluate("(function(){var r=document.querySelector('.pack-row[data-pack-id=\"pack_0f891642\"]'); if(r) r.click();})()")
    ok, cur = _wait(page, "(function(){var on=document.querySelector('#packList .pack-row.on'); return on ? on.getAttribute('data-pack-id') : '';})()", lambda v: v == "pack_0f891642", 12)
    page.wait_for_timeout(500)
    rows_back = page.evaluate("Array.prototype.map.call(document.querySelectorAll('#packList .pack-row'), function(r){return {id:r.getAttribute('data-pack-id'), disabled:!!r.disabled, on:r.classList.contains('on')};})")
    ck("第二次切回老婆成功且行仍可点", ok and all(not r["disabled"] for r in rows_back), {"current": cur, "rows": rows_back})
    s3 = _snap(page) or {}
    ck("切回后 idle 仍是 empress 且自动热区仍生效",
       str(s3.get("idle", "")).endswith("chroma_yb_empress.webm") and s3.get("clickMode") is True and bool((s3.get("bindings") or {}).get("body")),
       {"idle": s3.get("idle"), "clickMode": s3.get("clickMode")})
    # 关闭菜单，避免遮挡
    page.evaluate("(function(){var m=document.getElementById('faceMenu'); if(m) m.hidden=true;})()")
    page.wait_for_timeout(400)

    # 待机轮播：调用一次应换播包里其它动作（不是 idle 那段）
    ok_r, ret = _wait(page, "window.__packK692.rotateOnce()", lambda v: v is True, 4)
    page.wait_for_timeout(450)
    src_rot = _shot_src(page)
    s4 = _snap(page) or {}
    ev["after_rotate"] = {"ret": ret, "src": src_rot, "playing": s4.get("playing"), "tag": page.evaluate("(function(){var t=document.getElementById('faceTag'); return t ? t.textContent : '';})()")}
    ck("待机轮播能换播 non-idle 动作", ok_r and ret is True and bool(src_rot) and "chroma_yb_empress.webm" not in src_rot, ev["after_rotate"])

    page.wait_for_timeout(700)
    ck("全流程无页面 JS 报错", not errs, errs[:6])
    ev["pageerrors"] = errs
    try:
        page.screenshot(path=str(OUT / "k692_window_pack.png"), full_page=False)
    except Exception:
        pass
    ctx.close()
    return ev


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    if not (REAL_PACKS / "pack_0f891642").exists():
        print("pack_0f891642 missing", flush=True)
        return 2
    _prepare_packs()
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K692_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K692_PORT"] = str(port)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K692_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K692_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ev: dict = {}
    try:
        up = False
        for _ in range(90):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        if not up:
            raise RuntimeError("uvicorn test server did not start")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            try:
                ev["pack"] = _pack_checks(browser, base)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        RESULTS.append({"name": "unexpected-exception", "ok": False, "detail": str(exc)[:1000]})
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {"suite": "k692_window_pack", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k692_window_pack.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK692 window pack: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())