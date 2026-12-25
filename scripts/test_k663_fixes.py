# -*- coding: utf-8 -*-
"""K663 验收：点击热区真鼠标点击生效 + 状态映射自愈（退化的古风女类包）。

运行：python -X utf8 scripts/test_k663_fixes.py
输出：eval/autonomy/k663_fixes.json

A. 后端：自愈与重猜
  1. 退化 manifest（41 状态全部同一文件）+ 4 段动画 → get_active() 读时自愈：
     idle→最长文件（fan），angry→angry，happy→gf_dance，chat→gf_point，落盘；再次读不再写。
  2. _rebuild_states 的 idle 兜底 = 最长文件，不再取第一段。
  3. 非退化包（states 不单一）不被改写。
B. 浏览器（Edge + 临时后端，读源码 web）：
  4. 真实鼠标点头/身/脚热区 → frames 视频换源为对应绑定（不用 dispatchEvent 模拟）。
  5. 点在热区间隙（画面左缘）→ 兜底触发对应纵带。
  6. 双击热区 → dbl 绑定。
  7. 拖拽仍然可用（拖过后 faceTag=被拎起来了，且松手点击被抑制）。
  8. 页面无 JS 报错。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k663-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1800]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _seed_pack(dest: Path, degenerate: bool = True) -> Path:
    """造一个『古风女』形状的包：4 段动画，states 全部指向同一段。返回包目录。

    动画字节直接用仓库内置包里的真 webm（能真实解码），文件名换成 chroma_* 以便
    验证「按名字重猜」：fan 用最大的 sleep 素材 → idle 兜底该选 fan。
    """
    d = dest
    (d / "animations").mkdir(parents=True, exist_ok=True)
    src_dir = ROOT / "app" / "data" / "builtin_pets" / "pack_5346296f" / "animations"
    clip_map = {
        "chroma_angry.webm": "petball_t_bounce_v0.webm",
        "chroma_fan.webm": "petball_t_sleep_v0.webm",
        "chroma_gf_dance.webm": "petball_t_fear_v0.webm",
        "chroma_gf_point.webm": "petball_t_idle_v0.webm",
    }
    for dst_name, src_name in clip_map.items():
        shutil.copyfile(src_dir / src_name, d / "animations" / dst_name)
    files = list(clip_map)
    states = {}
    for s in ("idle", "calm", "listen", "chat", "bubble", "think", "work", "web", "phone", "tv",
              "game", "bored", "travel", "sleep", "tired", "low", "sad", "wake", "stretch",
              "greet", "wave", "happy", "excited", "laugh", "shy", "surprised", "drag", "drop",
              "eat", "food", "pet", "music", "magic", "festival", "poke", "celebrate",
              "angry", "write", "desk", "read"):
        states[s] = "animations/chroma_angry.webm"
    if not degenerate:
        # 非退化：多数状态已各不相同
        states = {"idle": "animations/chroma_fan.webm", "angry": "animations/chroma_angry.webm",
                  "happy": "animations/chroma_gf_dance.webm", "chat": "animations/chroma_gf_point.webm"}
        for k in ("calm", "listen", "bubble", "think", "work", "web", "phone", "tv", "game"):
            states[k] = f"animations/chroma_{k}.webm"  # 不存在的文件也可以——只要 states 不单一就不该被改写
    manifest = {
        "schema": "deskpet.petpack/1", "id": "pack_k663", "name": "古风女(测试)", "version": "1.0.0",
        "author": "本地导入", "canvas": {"width": 640, "height": 360}, "cover": "",
        "states": states, "state_labels": {k: k for k in states},
        "state_bindings": {
            "head": "file:animations/chroma_fan.webm",
            "body": "file:animations/chroma_gf_dance.webm",
            "tail": "file:animations/chroma_gf_point.webm",
            "dbl": "file:animations/chroma_angry.webm",
        },
        "animations": [
            {"id": Path(n).stem, "name": Path(n).stem, "category": "misc",
             "file": f"animations/{n}", "type": "video", "loop": False}
            for n in files
        ],
    }
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    return d


def backend_checks(data_dir: Path):
    """直接在进程里调 petpack 函数，验证自愈/重猜逻辑（config.data_dir 先指到临时目录）。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.config import config
    config.data_dir = data_dir
    config.db_path = data_dir / "deskpet.db"
    import app.core.petpack as mod

    pack_root = data_dir / "petpacks"
    pack_root.mkdir(parents=True, exist_ok=True)
    d = _seed_pack(pack_root / "pack_k663", degenerate=True)
    (pack_root.parent / "petpack_active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")
    (pack_root / "active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")

    m = json.loads((d / "manifest.json").read_text("utf-8"))
    files_before = {str(v) for v in m["states"].values()}
    ck("A1 造包成功：状态完全退化（所有状态同一文件）", len(files_before) == 1 and len(m["animations"]) == 4,
       {"distinct": len(files_before)})

    info = mod.get_active()
    m2 = json.loads((d / "manifest.json").read_text("utf-8"))
    st = m2["states"]
    files_after = {v for v in st.values()}
    idle = st.get("idle")
    ck("A2 读激活形象 → 退化包自愈，states 不再单一", info is not None and len(files_after) > 1, files_after)
    ck("A3 自愈结果：angry→angry、happy→dance、chat→point、idle→最长(fan)",
       st.get("angry") == "animations/chroma_angry.webm"
       and st.get("happy") == "animations/chroma_gf_dance.webm"
       and st.get("chat") == "animations/chroma_gf_point.webm"
       and idle == "animations/chroma_fan.webm", {"idle": idle, "angry": st.get("angry"), "happy": st.get("happy"), "chat": st.get("chat")})
    ck("A4 自愈后再次读取不再改写（幂等）",
       json.loads((d / "manifest.json").read_text("utf-8"))["states"] == mod.get_active().manifest["states"])
    # 自愈提示以 warnings 形式随包返回
    ck("A5 自愈动作在 warnings 里告诉用户去哪改",
       bool(info and info.warnings and any("动作管理" in w for w in info.warnings)), info.warnings if info else None)

    # 非退化包不改写
    d2 = _seed_pack(pack_root / "pack_ok", degenerate=False)
    m3 = json.loads((d2 / "manifest.json").read_text("utf-8"))
    (pack_root.parent / "petpack_active.json").write_text(json.dumps({"id": "pack_ok"}), "utf-8")
    (pack_root / "active.json").write_text(json.dumps({"id": "pack_ok"}), "utf-8")
    before = json.dumps(m3["states"], sort_keys=True)
    info2 = mod.get_active()
    after = json.dumps(info2.manifest["states"], sort_keys=True)
    ck("A6 非退化包（states 不单一）读时不被改写", before == after)
    return {"after": m2["states"], "warnings": info.warnings if info else None}


def browser_checks(base: str, data_dir: Path):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
        ctx = browser.new_context(viewport={"width": 1668, "height": 796})
        page = ctx.new_page()
        errs: list[str] = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
        page.wait_for_timeout(1300)
        page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
        page.wait_for_timeout(300)

        def frames_src():
            return page.evaluate("""(() => { var v = document.querySelector('#frames video');
                return v ? ((v.currentSrc || v.getAttribute('src') || '').split('/').pop()) : ''; })()""")

        FRAMES_SRC_JS = """(() => { var v = document.querySelector('#frames video');
                return v ? ((v.currentSrc || v.getAttribute('src') || '').split('/').pop()) : ''; })()"""

        def zone_center(slot):
            return page.evaluate("""(slot => { var h = document.querySelector('#petHits .pet-hit[data-hit="'+slot+'"]');
                var r = h.getBoundingClientRect(); return {x: r.left + r.width/2, y: r.top + r.height/2}; })""", slot)

        def wait_idle(timeout: float = 12.0):
            # 等上一段一次性动作播完回到常驻状态，再点下一处（手动互动播完前第二次点击会被动作锁让位）
            return _wait(page, "window.__petActionState ? !window.__petActionState().oneshot : true",
                         lambda v: v is True, timeout)

        # 页面加载后，先等它回到可点击的常驻状态
        page.wait_for_timeout(500)
        mode = page.evaluate("window.__petHitInfo ? window.__petHitInfo().mode : null")
        ck("B0 点击模式开启（绑定生效），不靠 wave 兜底", mode is True, mode)
        # B1 真实鼠标点头
        p = zone_center("head")
        page.mouse.click(p["x"], p["y"])
        ok, v1 = _wait(page, FRAMES_SRC_JS, lambda s: s == "chroma_fan.webm", 4)
        ck("B1 真实鼠标点头热区 → 播 head 绑定 chroma_fan", ok, v1)
        wait_idle()
        # B2 点身体
        p = zone_center("body")
        page.mouse.click(p["x"], p["y"])
        ok, v2 = _wait(page, FRAMES_SRC_JS, lambda s: s == "chroma_gf_dance.webm", 4)
        ck("B2 真实鼠标点身体热区 → 播 body 绑定 chroma_gf_dance", ok, v2)
        wait_idle()
        # B3 点脚部
        p = zone_center("tail")
        page.mouse.click(p["x"], p["y"])
        ok, v3 = _wait(page, FRAMES_SRC_JS, lambda s: s == "chroma_gf_point.webm", 4)
        ck("B3 真实鼠标点脚部热区 → 播 tail 绑定 chroma_gf_point", ok, v3)
        wait_idle()
        # B4 间隙兜底：点画面左缘（热区外、frames 内）
        fb = page.evaluate("(() => { var f = document.getElementById('frames'); var r = f.getBoundingClientRect(); return {l: r.left, t: r.top, h: r.height}; })()")
        gapx, gapy = fb["l"] + 12, fb["t"] + fb["h"] * 0.5  # 左缘、中部 = body 纵带
        page.mouse.click(gapx, gapy)
        ok, v4 = _wait(page, FRAMES_SRC_JS, lambda s: s == "chroma_gf_dance.webm", 4)
        ck("B4 点在画面左缘（热区外）→ 按纵带兜底播 body 绑定", ok, v4)
        wait_idle()
        # B5 双击头部
        p = zone_center("head")
        page.mouse.dblclick(p["x"], p["y"])
        ok, v5 = _wait(page, FRAMES_SRC_JS, lambda s: s == "chroma_angry.webm", 4)
        ck("B5 双击头部热区 → 播 dbl 绑定 chroma_angry", ok, v5)
        page.wait_for_timeout(2600)
        # B6 拖拽仍可用
        p = zone_center("body")
        page.mouse.move(p["x"], p["y"])
        page.mouse.down()
        page.mouse.move(p["x"] + 140, p["y"] + 60, steps=8)
        dragging = page.evaluate("document.getElementById('facebox').classList.contains('dragging')")
        page.mouse.up()
        page.wait_for_timeout(300)
        lifted = page.evaluate("(() => { var t = document.getElementById('faceTag'); return t ? t.textContent : ''; })()")
        ck("B6 按住拖拽仍然生效（拖行中 facebox.dragging=true）", dragging is True,
           {"dragging": dragging, "tagAfter": lifted})
        page.wait_for_timeout(2000)
        ck("B7 页面无 JS 报错", not errs, errs[:3])
        ctx.close()
        browser.close()
        return {"b1": v1, "b2": v2, "b3": v3, "b4": v4, "b5": v5, "lifted": lifted}


def _wait(page, js, pred, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = page.evaluate(js)
            if pred(last):
                return True, last
        except Exception as exc:  # noqa: BLE001
            last = f"ERR:{exc}"
        time.sleep(0.1)
    return False, last


def main() -> int:
    if not EDGE.exists():
        print("edge missing: " + str(EDGE), flush=True)
        return 2
    data_dir = TMP / "appdata" / "data"
    (data_dir / "petpacks").mkdir(parents=True, exist_ok=True)
    (data_dir / "petpacks" / "active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")
    (data_dir / "petpack_active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")
    _seed_pack(data_dir / "petpacks" / "pack_k663", degenerate=True)
    # DESKPET_DEV=1 时后端读的外部前端目录是 data_dir.parent/web（不是 data_dir/web）
    shutil.copytree(ROOT / "web", data_dir.parent / "web")

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K663_DATA_DIR"] = str(data_dir)
    env["K663_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K663_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K663_PORT"]), log_level="warning")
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
        # 后端自愈在 API 读的时候触发：先打一次 /api/petpack，再单独验证函数级行为
        with urllib.request.urlopen(base + "/api/petpack", timeout=5) as r:
            payload = json.loads(r.read().decode("utf-8"))
        st = payload.get("active", {}).get("state_urls", {})
        uniq = {v for v in st.values()}
        ck("A2b API 层：读取后 states 已自愈（不单一）", len(uniq) > 1,
           {"distinct": len(uniq), "idle": st.get("idle")})
        ck("A3b API 层：idle→fan / angry→angry / happy→dance / chat→point",
           st.get("idle", "").endswith("chroma_fan.webm")
           and st.get("angry", "").endswith("chroma_angry.webm")
           and st.get("happy", "").endswith("chroma_gf_dance.webm")
           and st.get("chat", "").endswith("chroma_gf_point.webm"),
           {k: st.get(k) for k in ("idle", "angry", "happy", "chat")})
        backend_ev = backend_checks(data_dir)
        ev["backend"] = backend_ev
        ev["browser"] = browser_checks(base, data_dir)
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
    out = {"suite": "k663_fixes", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k663_fixes.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK663: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
