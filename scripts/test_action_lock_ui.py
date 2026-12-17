"""真实浏览器动作锁验收：用无头 Edge 打开桌宠壳，验证强制切状态不会掐断一次性动作。

用法（先启动 dev server 和带 --remote-debugging-port 的 Edge）：
  python -X utf8 scripts/test_action_lock_ui.py --cdp 9333 --url http://127.0.0.1:8787/shell.html
"""
import argparse
import json
import time
import urllib.request
from websockets.sync.client import connect


def find_page(cdp_port: int, url_part: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=5) as r:
        items = json.load(r)
    for it in items:
        if it.get("type") == "page" and url_part in (it.get("url") or ""):
            return it
    raise RuntimeError("page not found")


class CDP:
    def __init__(self, ws_url):
        self.ws = connect(ws_url, max_size=None, open_timeout=10)
        self.i = 0

    def call(self, method, params=None):
        self.i += 1
        mid = self.i
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=30))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
            "awaitPromise": await_promise,
        })
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description") or str(r))
        return res.get("value")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cdp", type=int, default=9333)
    ap.add_argument("--url", default="http://127.0.0.1:8787/shell.html")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    page = find_page(args.cdp, "shell.html")
    c = CDP(page["webSocketDebuggerUrl"])
    c.call("Runtime.enable")
    # 巡游要求桌面窗口宽高足够（innerWidth >= 760）；无头 Edge 默认窗口偏小，显式给桌面视口。
    c.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    c.call("Page.bringToFront")

    # 等形象包和测试钩子就绪
    ready = c.eval("""
    new Promise((resolve) => {
      const t0 = Date.now();
      (function chk(){
        const s = window.__petTest && window.__petTest.state();
        if (s && s.animCount > 0 && document.querySelector('#frames video')) return resolve(s);
        if (Date.now() - t0 > 15000) return resolve({timeout:true, s: s || null});
        setTimeout(chk, 200);
      })();
    })
    """, True)

    out = {"ready": ready, "checks": {}}
    checks = out["checks"]

    # 场景 1：状态动作（happy 跃动）播放中途，强制切 idle（模拟 6 秒 tick / 表情胶囊）
    c.eval("window.__petTest.stop(); window.__petTest.playState('happy', true);")
    time.sleep(0.25)
    s1 = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
      st: window.__petTest.state(),
      src: v ? v.currentSrc : '', t: v ? v.currentTime : 0,
      dur: v ? v.duration : 0, loop: v ? v.loop : null, ended: v ? v.ended : null
    }; })()""")
    r_force = c.eval("window.__petTest.playState('idle', true); true")
    time.sleep(0.18)
    s2 = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
      st: window.__petTest.state(),
      src: v ? v.currentSrc : '', t: v ? v.currentTime : 0,
      dur: v ? v.duration : 0, loop: v ? v.loop : null, ended: v ? v.ended : null
    }; })()""")
    r_action = c.eval("window.__petTest.playAction(window.__petTest.state().firstAnim, '测试插队');")
    # 等当前 happy 自然播完并把排队的 idle 接上
    s3 = c.eval("""
    new Promise((resolve) => {
      const t0 = Date.now();
      (function chk(){
        const s = window.__petTest.state();
        if (s.playing === 'idle' && !s.busy) return resolve(s);
        if (Date.now() - t0 > 12000) return resolve({timeout:true, s});
        setTimeout(chk, 120);
      })();
    })
    """, True)
    v_after = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
      src: v ? v.currentSrc : '', t: v ? v.currentTime : 0, loop: v ? v.loop : null
    }; })()""")
    checks["state_action_not_cut"] = {
      "ok": bool(s1["st"]["playing"] == "happy" and s2["st"]["playing"] == "happy"
                 and s2["st"]["busy"] and s2["st"]["pending"] == "idle"
                 and s2["src"] == s1["src"] and s2["t"] >= s1["t"]
                 and r_action is False and s3.get("playing") == "idle" and not s3.get("busy")),
      "start": s1, "after_force": s2, "playAction_while_busy_ret": r_action,
      "after_end": s3, "video_after": v_after,
    }

    # 场景 2：后台随机动作（playPackAction）播放中途被强制切 calm，必须播完整段再接 calm
    c.eval("window.__petTest.stop();")
    time.sleep(0.1)
    r_act = c.eval("window.__petTest.playAction(window.__petTest.state().firstAnim, '测试动作');")
    time.sleep(0.25)
    a1 = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
      st: window.__petTest.state(), src: v ? v.currentSrc : '',
      t: v ? v.currentTime : 0, dur: v ? v.duration : 0
    }; })()""")
    c.eval("window.__petTest.playState('calm', true); true")
    time.sleep(0.15)
    a2 = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
      st: window.__petTest.state(), src: v ? v.currentSrc : '',
      t: v ? v.currentTime : 0, dur: v ? v.duration : 0
    }; })()""")
    a3 = c.eval("""
    new Promise((resolve) => {
      const t0 = Date.now();
      (function chk(){
        const s = window.__petTest.state();
        if (s.playing === 'calm' && !s.busy) return resolve(s);
        if (Date.now() - t0 > 15000) return resolve({timeout:true, s});
        setTimeout(chk, 120);
      })();
    })
    """, True)
    checks["card_action_not_cut_then_pending"] = {
      "ok": bool(r_act is True and a1["st"]["busy"] and a2["st"]["busy"]
                 and a2["st"]["pending"] == "calm" and a2["src"] == a1["src"]
                 and a2["t"] >= a1["t"] and a3.get("playing") == "calm"),
      "start": a1, "after_force": a2, "after_end": a3,
    }

    # 场景 3：巡游中收到“收回”请求（endRoamSoft），不立刻掐断当前动作
    c.eval("window.__petTest.stop(); window.__petTest.playState('idle', true);")
    time.sleep(0.3)
    started = c.eval("window.__petTest.startRoam();")
    roam = {"started": started}
    if started:
        time.sleep(0.7)
        before = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
          st: window.__petTest.state(), src: v ? v.currentSrc : '',
          t: v ? v.currentTime : 0, loop: v ? v.loop : null
        }; })()""")
        c.eval("window.__petTest.softEnd(); true")
        time.sleep(0.12)
        after = c.eval("""(() => { const v=document.querySelector('#frames video'); return {
          st: window.__petTest.state(), src: v ? v.currentSrc : '',
          t: v ? v.currentTime : 0, loop: v ? v.loop : null
        }; })()""")
        ended = c.eval("""
        new Promise((resolve) => {
          const t0 = Date.now();
          (function chk(){
            const s = window.__petTest.state();
            if (!s.roam) return resolve(s);
            if (Date.now() - t0 > 30000) return resolve({timeout:true, s});
            setTimeout(chk, 150);
          })();
        })
        """, True)
        # 关键断言：softEnd 之后 120ms 还在巡游、视频没被立刻清掉（不是 stopFrames 硬切）
        roam.update({"before": before, "after": after, "ended": ended})
        roam["ok"] = bool(after["st"]["roam"] and after["st"]["roamEnding"]
                          and after["src"] == before["src"])
    checks["roam_soft_end_not_cut"] = roam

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