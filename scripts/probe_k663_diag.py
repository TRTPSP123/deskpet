# -*- coding: utf-8 -*-
"""K663 诊断：第二击为什么失效。临时后端 + 真实 webm 包，全程插桩。"""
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
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k663d-"))

INSTRUMENT = r"""
(function(){
  window.__hitLog = [];
  function log(tag, msg){ window.__hitLog.push([tag, msg, Date.now()]); }
  function under(e){
    var el = document.elementFromPoint(e.clientX, e.clientY);
    return el ? (el.id || el.tagName) + '.' + String(el.className || '').split(' ').slice(0,2).join('.') : null;
  }
  function rectOf(){
    var h = document.querySelector('#petHits .pet-hit-head');
    if (!h) return null;
    var r = h.getBoundingClientRect();
    var f = document.getElementById('frames');
    var fr = f ? f.getBoundingClientRect() : null;
    return {hit: {l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom)},
            frames: fr ? {l: Math.round(fr.left), t: Math.round(fr.top)} : null};
  }
  document.addEventListener('click', function(e){
    var el = e.target;
    var id = el && el.id ? el.id : (el && el.className && typeof el.className === 'string' ? String(el.className).split(' ')[0] : String(el.tagName));
    log('click', {target: id, detail: e.detail, x: e.clientX, y: e.clientY, under: under(e), rect: rectOf()});
  }, true);
  document.addEventListener('pointerdown', function(e){
    var el = e.target;
    var id = el && el.id ? el.id : (el && el.className && typeof el.className === 'string' ? String(el.className).split(' ')[0] : String(el.tagName));
    log('pdown', {target: id, x: e.clientX, y: e.clientY, under: under(e), rect: rectOf()});
  }, true);
  document.addEventListener('pointerup', function(e){
    var el = e.target;
    var id = el && el.id ? el.id : (el && el.className && typeof el.className === 'string' ? String(el.className).split(' ')[0] : String(el.tagName));
    log('pup', {target: id, x: e.clientX, y: e.clientY, under: under(e), rect: rectOf()});
  }, true);
  var obs = new MutationObserver(function(muts){
    muts.forEach(function(m){
      for (var i=0;i<m.addedNodes.length;i++){
        var n = m.addedNodes[i];
        if (n.nodeType === 1 && (n.tagName === 'VIDEO' || n.tagName === 'IMG')) {
          log('append', n.tagName + ':' + n.getAttribute('src'));
        }
      }
    });
  });
  var iv = setInterval(function(){
    var f = document.getElementById('frames');
    if (!f) return;
    clearInterval(iv);
    obs.observe(f, {childList: true});
  }, 50);
})();
"""


def main() -> int:
    data_dir = TMP / "appdata"
    pack_root = data_dir / "petpacks"
    d = pack_root / "pack_k663"
    (d / "animations").mkdir(parents=True, exist_ok=True)
    src_dir = ROOT / "app" / "data" / "builtin_pets" / "pack_5346296f" / "animations"
    clip_map = {"chroma_angry.webm": "petball_t_bounce_v0.webm", "chroma_fan.webm": "petball_t_sleep_v0.webm",
                "chroma_gf_dance.webm": "petball_t_fear_v0.webm", "chroma_gf_point.webm": "petball_t_idle_v0.webm"}
    for a, b in clip_map.items():
        shutil.copyfile(src_dir / b, d / "animations" / a)
    states = {s: "animations/chroma_angry.webm" for s in
              ["idle", "calm", "listen", "chat", "bubble", "think", "work", "web", "phone", "tv", "game", "bored",
               "travel", "sleep", "tired", "low", "sad", "wake", "stretch", "greet", "wave", "happy", "excited",
               "laugh", "shy", "surprised", "drag", "drop", "eat", "food", "pet", "music", "magic", "festival",
               "poke", "celebrate", "angry", "write", "desk", "read"]}
    manifest = {"schema": "deskpet.petpack/1", "id": "pack_k663", "name": "古风女(诊断)", "version": "1.0.0",
                "author": "本地导入", "canvas": {"width": 640, "height": 360}, "cover": "",
                "states": states, "state_labels": {k: k for k in states},
                "state_bindings": {"head": "file:animations/chroma_fan.webm", "body": "file:animations/chroma_gf_dance.webm",
                                   "tail": "file:animations/chroma_gf_point.webm", "dbl": "file:animations/chroma_angry.webm"},
                "animations": [{"id": Path(n).stem, "name": Path(n).stem, "category": "misc", "file": f"animations/{n}",
                                "type": "video", "loop": False} for n in clip_map]}
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    (data_dir / "petpack_active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")
    (pack_root / "active.json").write_text(json.dumps({"id": "pack_k663"}), "utf-8")
    shutil.copytree(ROOT / "web", data_dir / "web")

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
    try:
        for _ in range(90):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
            ctx = browser.new_context(viewport={"width": 1668, "height": 796})
            page = ctx.new_page()
            page.add_init_script(INSTRUMENT)
            page.goto(base + "/shell.html?test=1", wait_until="domcontentloaded")
            page.wait_for_timeout(1300)
            page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
            page.wait_for_timeout(300)

            def st():
                return page.evaluate("window.__petActionState()")

            def ep(x, y):
                return page.evaluate("""(xy => { var el = document.elementFromPoint(xy[0], xy[1]);
                    return el ? (el.id || el.tagName) + '.' + String(el.className || '').split(' ').slice(0,2).join('.') : null; })""", [x, y])

            def zc(slot):
                return page.evaluate("""(slot => { var h = document.querySelector('#petHits .pet-hit[data-hit="'+slot+'"]');
                    var r = h.getBoundingClientRect(); return {x: r.left + r.width/2, y: r.top + r.height/2}; })""", slot)

            out = {"start": st()}
            p = zc("head")
            out["headCenter"] = p
            out["epBeforeHead"] = ep(p["x"], p["y"])
            page.mouse.click(p["x"], p["y"])
            time.sleep(0.5)
            out["afterHead05"] = st()
            out["afterHead05src"] = page.evaluate("(() => { var v = document.querySelector('#frames video'); return v ? (v.currentSrc||v.getAttribute('src')).split('/').pop() : ''; })()")
            time.sleep(2.0)
            out["afterHead25"] = st()
            p2 = zc("body")
            out["bodyCenter"] = p2
            out["epBeforeBody"] = ep(p2["x"], p2["y"])
            page.mouse.click(p2["x"], p2["y"])
            time.sleep(0.5)
            out["afterBody05"] = st()
            out["afterBody05src"] = page.evaluate("(() => { var v = document.querySelector('#frames video'); return v ? (v.currentSrc||v.getAttribute('src')).split('/').pop() : ''; })()")
            time.sleep(1.5)
            out["afterBody20"] = st()
            out["afterBody20src"] = page.evaluate("(() => { var v = document.querySelector('#frames video'); return v ? (v.currentSrc||v.getAttribute('src')).split('/').pop() : ''; })()")
            out["log"] = page.evaluate("window.__hitLog")
            out["hitInfo"] = page.evaluate("window.__petHitInfo()")
            ctx.close()
            browser.close()
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    finally:
        try:
            proc.terminate(); proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(TMP, ignore_errors=True)
    return 0


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


if __name__ == "__main__":
    raise SystemExit(main())
