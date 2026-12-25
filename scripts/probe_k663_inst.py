# -*- coding: utf-8 -*-
"""K663 探针 3：给页面装观测器，重现探针1时序，看点击事件到底有没有到热区、视频有没有被换过。"""
from __future__ import annotations
import json
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
BASE = "http://127.0.0.1:8600"

INSTRUMENT = r"""
(function(){
  window.__hitLog = [];
  function log(tag, msg){ window.__hitLog.push([tag, msg, Date.now()]); }
  document.addEventListener('click', function(e){
    var el = e.target;
    var id = el && el.id ? el.id : (el && el.className && typeof el.className === 'string' ? el.className : String(el.tagName));
    log('click', {target: id, detail: e.detail, x: e.clientX, y: e.clientY});
  }, true);
  var obs = new MutationObserver(function(muts){
    muts.forEach(function(m){
      for (var i=0;i<m.addedNodes.length;i++){
        var n = m.addedNodes[i];
        if (n.nodeType === 1 && (n.tagName === 'VIDEO' || n.tagName === 'IMG')) {
          var v = n;
          if (n.tagName === 'VIDEO') {
            n.addEventListener('loadstart', function(){ log('loadstart', v.getAttribute('src')); });
            n.addEventListener('ended', function(){ log('ended', v.getAttribute('src')); });
          }
          log('append', n.tagName + ':' + n.getAttribute('src'));
        }
      }
    });
  });
  var t0 = Date.now();
  var iv = setInterval(function(){
    var f = document.getElementById('frames');
    if (!f) return;
    clearInterval(iv);
    obs.observe(f, {childList: true});
    log('armed', 'frames found at ' + (Date.now()-t0) + 'ms');
  }, 50);
})();
"""

def snap(page):
    return page.evaluate("""(() => { var v = document.querySelector('#frames video');
        return {src: v && (v.currentSrc || v.getAttribute('src')), loop: v && v.loop,
                state: window.__petActionState ? window.__petActionState() : null}; })()""")

def main() -> int:
    ev = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(EDGE), headless=True, args=["--mute-audio"])
        ctx = browser.new_context(viewport={"width": 1668, "height": 796})
        page = ctx.new_page()
        page.add_init_script(INSTRUMENT)
        page.goto(BASE + "/shell.html?test=1", wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        page.evaluate("(function(){var t=document.getElementById('tourModal'); if(t && !t.hidden){var c=document.getElementById('tourClose'); if(c) c.click();}})()")
        page.wait_for_timeout(300)
        ev["before"] = snap(page)
        page.mouse.click(1393, 194)
        page.wait_for_timeout(400)
        ev["after04"] = snap(page)
        page.wait_for_timeout(600)
        ev["after10"] = snap(page)
        page.mouse.click(1372, 309)
        page.wait_for_timeout(1000)
        ev["afterBody"] = snap(page)
        ev["log"] = page.evaluate("window.__hitLog")
        ctx.close()
        browser.close()
    print(json.dumps(ev, ensure_ascii=False, indent=2, default=str))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
