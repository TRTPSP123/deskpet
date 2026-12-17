"""真实浏览器验收：主窗口播放动作时，迷你窗必须实时镜像同一段素材（不是头像）。

用法：
  python -X utf8 scripts/test_mini_mirror_ui.py --cdp 9333 --base http://127.0.0.1:8611 --out eval/mini_mirror_ui_report.json
前置：用同一 user-data-dir 启动无头 Edge，并打开 /shell.html?test=1 与 /mini.html。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from websockets.sync.client import connect


def pages(cdp_port: int):
    with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=5) as r:
        return json.load(r)


def find(cdp_port: int, part: str):
    for it in pages(cdp_port):
        if it.get("type") == "page" and part in (it.get("url") or ""):
            return it
    raise RuntimeError(f"page not found: {part}")


class CDP:
    def __init__(self, ws_url):
        self.ws = connect(ws_url, max_size=None, open_timeout=10)
        self.i = 0

    def call(self, method, params=None):
        self.i += 1
        mid = self.i
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=90))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": await_promise})
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description") or str(r))
        return r.get("result", {}).get("value")


def wait_js(c: CDP, expr: str, timeout: float = 20.0):
    return c.eval(
        """new Promise((resolve) => {
          const t0 = Date.now();
          (function chk(){
            let v = null;
            try { v = (%s); } catch (e) {}
            if (v) return resolve(v);
            if (Date.now() - t0 > %d) return resolve(null);
            setTimeout(chk, 150);
          })();
        })""" % (expr, int(timeout * 1000)),
        True,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cdp", type=int, default=9333)
    ap.add_argument("--base", default="http://127.0.0.1:8611")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    sh = CDP(find(args.cdp, "shell.html")["webSocketDebuggerUrl"])
    mn = CDP(find(args.cdp, "mini.html")["webSocketDebuggerUrl"])
    sh.call("Runtime.enable")
    mn.call("Runtime.enable")
    # 无头浏览器会把后台标签页的媒体加载节流到 readyState=0；先让主窗口页在前台加载素材。
    sh.call("Page.bringToFront")
    time.sleep(1.5)

    sh_ready = wait_js(
        sh,
        "(() => { const s = window.__petTest && window.__petTest.state(); return s && s.animCount > 0 && document.querySelector('#frames video') ? s : null; })()",
        25,
    )
    mn_ready = wait_js(mn, "(() => { const s = window.__miniState && window.__miniState(); return s && s.packVideo ? s : null; })()", 25)
    out = {"shell_ready": sh_ready, "mini_ready": mn_ready, "checks": {}}
    checks = out["checks"]

    # 场景 1：主窗口播一次性动作，迷你窗实时跟同一视频
    first_anim = (sh_ready or {}).get("firstAnim")
    sh.call("Page.bringToFront")
    sh.eval("window.__petTest.stop(); window.__petTest.playState('idle', true); true")
    time.sleep(0.8)
    played = sh.eval(f"window.__petTest.playAction({json.dumps(first_anim)}, '镜像验收')")
    time.sleep(0.45)
    live1 = sh.eval("window.__petLiveState()")
    shv1 = sh.eval("""(() => { const v=document.querySelector('#frames video'); return {
      src: v ? (v.currentSrc || v.src || '') : '', t: v ? v.currentTime : 0, loop: v ? v.loop : null,
      playing: window.__petTest.state().playing, busy: window.__petTest.state().busy
    }; })()""")
    mv1 = mn.eval("window.__miniState()")
    # 比较路径（currentSrc 可能是绝对地址）
    want1 = (live1 or {}).get("url") or ""
    # 无头环境标签页切到后台会暂停媒体解码；先让迷你窗前台播放一小段，验证它真的在放同一段素材。
    mn.call("Page.bringToFront")
    time.sleep(0.25)
    mt1 = mn.eval("(() => { const v=document.getElementById('petVid'); return v ? {t:v.currentTime, paused:v.paused, dur:v.duration} : null; })()")
    time.sleep(0.45)
    mt2 = mn.eval("(() => { const v=document.getElementById('petVid'); return v ? {t:v.currentTime, paused:v.paused, dur:v.duration} : null; })()")
    mv1b = mn.eval("window.__miniState()")
    checks["action_mirrors_to_mini"] = {
        "ok": bool(
            played is True and want1 and live1.get("loop") is False
            and mv1.get("live", {}).get("url") == want1
            and mv1.get("vidOn") is True and mv1.get("imgOff") is True
            and mv1.get("vidLoop") is False
            and (mv1.get("vidSrc") or "").endswith(want1.split("?")[0])
            and mt1 and mt2 and mt2["t"] > mt1["t"] and not mt2["paused"]
        ),
        "played": played, "live": live1, "shell_video": shv1, "mini": mv1,
        "mini_after_front": mv1b, "mini_video_t1": mt1, "mini_video_t2": mt2,
    }

    # 场景 2：等动作播完、回待机后，主窗口切 calm，迷你窗跟随同一 URL 与 loop 属性
    sh.call("Page.bringToFront")
    done = wait_js(sh, "(() => { const s=window.__petTest.state(); return (!s.busy) ? s : null; })()", 30)
    if done:
        sh.eval("window.__petTest.playState('calm', true); true")
        time.sleep(0.8)
        live2 = sh.eval("window.__petLiveState()")
        mv2 = mn.eval("window.__miniState()")
        want2 = (live2 or {}).get("url") or ""
        is_loop = bool((live2 or {}).get("loop"))
        checks["state_mirrors_to_mini"] = {
            "ok": bool(
                done and want2
                and mv2.get("live", {}).get("url") == want2
                and mv2.get("vidOn") is True and mv2.get("vidLoop") is is_loop
                and (mv2.get("vidSrc") or "").endswith(want2.split("?")[0])
            ),
            "done": done, "live": live2, "mini": mv2,
        }
    else:
        checks["state_mirrors_to_mini"] = {"ok": False, "reason": "shell action did not finish in time"}

    out["passed"] = sum(1 for v in checks.values() if v.get("ok"))
    out["total"] = len(checks)
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    raise SystemExit(0 if out["passed"] == out["total"] else 1)


if __name__ == "__main__":
    main()