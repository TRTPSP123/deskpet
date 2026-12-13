"""纯眼睛动画引擎 v2 的运动验证。读 window.robotDebug() 的内部状态，不看像素。
覆盖：弹簧无跳变、闭眼换脸、眨眼周期、跳视（盯住→快跳）、分层（情绪 / 活动 / 反应）、
      待机小动作、戳一戳、摸头、睡着叫醒、瞳孔裁剪、句末眨眼、减少动态、JS 零报错。
用法：先起开发服务（8600），再 python -X utf8 scripts/test_eye_motion.py
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS ✅ " if ok else "FAIL ❌ ") + name + ("  | " + detail if detail else ""))


def dbg(pg):
    return pg.evaluate("window.robotDebug()")


def wait_open(pg, limit=40):
    """等到眨眼结束、且离下次眨眼还有富余"""
    for _ in range(limit):
        d = dbg(pg)
        if d["phase"] == "wait" and d["blink"] == 0 and d["next"] > 0.9:
            return d
        pg.wait_for_timeout(80)
    return dbg(pg)


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 420, "height": 600})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        pg.goto(BASE, wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(1200)
        # 用户可能开着「减少动态」——本测试就是要验证动画，先在本测试页临时摘掉，
        # 不改持久化设置（页面刷新会恢复）。末尾第 12 项再单独验证减少动态行为。
        pg.evaluate("document.body.classList.remove('reduce-motion')")
        pg.evaluate("""() => {
          var b=document.getElementById('robotBtn'); if(b) b.hidden=false;
          var r=document.getElementById('robotMode'); if(r) r.hidden=false;
          window.robotMood('calm', true, 0);
        }""")
        pg.wait_for_timeout(600)

        # ---- 1. 弹簧无跳变：calm → wink，单眼闭合量 wk 必须连续上升 ----
        pg.evaluate("window.robotMood('calm', true, 0)")
        pg.wait_for_timeout(700)
        pg.evaluate("window.robotSetMood('wink')")
        wk, th = [], []
        for _ in range(24):
            pg.wait_for_timeout(50)
            d = dbg(pg)
            wk.append(d["wk"]); th.append(d["th"])
        max_step = max(abs(wk[i + 1] - wk[i]) for i in range(len(wk) - 1))
        check("弹簧无跳变（单眼闭合量逐帧连续）", max_step < 0.5 and wk[-1] > 0.6,
              "最大单步 %.3f, 终值 %.2f" % (max_step, wk[-1]))

        # ---- 2. 闭眼换脸：大变化要先眨眼 ----
        pg.evaluate("window.robotMood('calm', true, 0)")
        wait_open(pg)
        pg.evaluate("window.robotSetMood('happy')")
        peak = 0.0
        for _ in range(12):
            pg.wait_for_timeout(40)
            peak = max(peak, dbg(pg)["blink"])
        check("闭眼换脸（换脸先眨眼）", peak > 0.85, "眨眼峰值 %.2f" % peak)
        wait_open(pg)
        pg.wait_for_timeout(900)   # 睁眼后弹簧收敛（闭眼换脸链路较长）
        d = dbg(pg)
        check("开心脸到位", d["mood"] == "happy" and d["bh"] < 20, "bh=%.1f" % d["bh"])

        # ---- 3. 眨眼周期：10 秒内至少一次完整眨眼，且能睁开 ----
        pg.evaluate("window.robotMood('calm', true, 0)")
        wait_open(pg)
        seen, opened, peak = 0, False, 0.0
        prev = 0.0
        for _ in range(200):   # 眨眼间隔最长 7 秒，观察 10 秒以上才稳
            pg.wait_for_timeout(50)
            v = dbg(pg)["blink"]
            if v > 0.9 and prev <= 0.9:
                seen += 1
            peak = max(peak, v)
            opened = opened or (peak > 0.9 and v == 0)
            prev = v
        check("眨眼周期", seen >= 1 and opened, "10 秒内眨眼 %d 次, 峰值 %.2f" % (seen, peak))

        # ---- 4. 跳视：有盯住（相邻采样几乎不动）也有快跳（相邻采样大变） ----
        tx = []
        for _ in range(60):
            pg.wait_for_timeout(25)
            tx.append(dbg(pg)["tx"])
        diffs = [abs(tx[i + 1] - tx[i]) for i in range(len(tx) - 1)]
        holds = sum(1 for x in diffs if x < 0.6)
        jumps = sum(1 for x in diffs if x > 1.3)
        check("跳视（盯住 → 快跳，不是匀速漂）", holds >= 20 and jumps >= 1,
              "盯住 %d 次 / 快跳 %d 次" % (holds, jumps))

        # ---- 5. 分层：情绪脸 + 活动状态 ----
        pg.evaluate("window.robotMood('happy', true, 0.8)")
        wait_open(pg)
        pg.evaluate("window.robotSetActivity('listening')")
        pg.wait_for_timeout(150)
        d = dbg(pg)
        check("在听时保留情绪脸", d["mood"] == "happy" and d["activity"] == "listening")
        pg.evaluate("window.robotSetActivity('thinking')")
        pg.wait_for_timeout(150)
        check("等识别走思考脸", dbg(pg)["mood"] == "think")
        pg.evaluate("window.robotSetActivity('talking')")
        pg.wait_for_timeout(150)
        d = dbg(pg)
        hy = [d["hy"]]
        for _ in range(30):
            pg.wait_for_timeout(30)
            hy.append(dbg(pg)["hy"])
        check("说话时有点头且保留情绪脸", d["mood"] == "happy" and max(hy) - min(hy) > 0.4,
              "点头幅度 %.2f" % (max(hy) - min(hy)))
        pg.evaluate("window.robotSetActivity('idle')")
        pg.wait_for_timeout(500)
        check("空闲回到情绪脸", dbg(pg)["mood"] == "happy" and dbg(pg)["activity"] == "idle")

        # ---- 6. 待机小动作 ----
        pg.evaluate("window.robotMood('calm', true, 0)")
        pg.wait_for_timeout(500)
        pg.evaluate("window.robotPlayClip('lookup')")
        pg.wait_for_timeout(180)
        ty = dbg(pg)["ty"]
        pg.wait_for_timeout(1400)
        ty2 = dbg(pg)["ty"]
        check("待机小动作（往上看再回来）", ty < -6 and abs(ty2) < 6, "t=0.18s ty=%.1f, t=1.6s ty=%.1f" % (ty, ty2))
        pg.evaluate("window.robotPlayClip('brow')")
        pg.wait_for_timeout(450)
        browR = pg.evaluate("document.getElementById('browR').getAttribute('d')")
        browL = pg.evaluate("document.getElementById('browL').getAttribute('d')")
        check("单边挑眉（两眉不对称）", browL != browR)

        # ---- 7. 戳一戳 ----
        pg.evaluate("window.robotMood('calm', true, 0)")
        pg.wait_for_timeout(500)
        pg.evaluate("""() => {
          var f=document.getElementById('robotFace');
          f.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:100,clientY:100}));
          f.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,clientX:100,clientY:100}));
        }""")
        pg.wait_for_timeout(80)
        d = dbg(pg)
        check("戳一下 → 被吓一跳 + 挤压回弹", d["react"] == "surprised" and abs(d["sx"] - 1) > 0.005,
              "sx=%.3f sy=%.3f" % (d["sx"], d["sy"]))
        pg.wait_for_timeout(1100)
        d = wait_open(pg)
        check("吓一跳后自己回情绪脸", d["react"] is None and d["mood"] == "calm")

        # ---- 8. 摸头（按住不松） ----
        pg.evaluate("""() => {
          var f=document.getElementById('robotFace');
          f.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:120,clientY:110}));
        }""")
        pg.wait_for_timeout(750)
        check("按住不松 → 开心（摸头）", dbg(pg)["react"] == "happy")
        pg.evaluate("""() => {
          var f=document.getElementById('robotFace');
          f.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,clientX:120,clientY:110}));
        }""")
        pg.wait_for_timeout(120)
        check("松手 → 回情绪脸", dbg(pg)["react"] is None)

        # ---- 9. 睡着 → 叫醒 ----
        pg.evaluate("window.robotDebugIdle(200)")
        pg.wait_for_timeout(1600)
        d = dbg(pg)
        check("待机太久 → 睡着", d["drift"] == "sleep" and d["th"] < 4, "th=%.1f" % d["th"])
        pg.evaluate("window.robotSetActivity('listening')")
        pg.wait_for_timeout(100)
        d = dbg(pg)
        woke = d["drift"] is None and d["react"] == "surprised"
        pg.wait_for_timeout(1100)
        d = wait_open(pg)
        check("一叫就醒（先惊一下再回神）", woke and d["react"] is None and d["drift"] is None)

        # ---- 10. 瞳孔裁剪：裁剪路径 = 眼白路径，瞳孔组真的挂了 clip-path ----
        pg.evaluate("window.robotMood('laugh', true, 1)")
        pg.wait_for_timeout(900)
        pg.evaluate("window.robotMood('calm', true, 0)")
        wait_open(pg)
        dom = pg.evaluate("""() => ({
          sameL: document.getElementById('eyeClipPathL').getAttribute('d') === document.getElementById('ballL').getAttribute('d'),
          clipL: document.getElementById('pupilL').parentNode.getAttribute('clip-path'),
          clipR: document.getElementById('pupilR').parentNode.getAttribute('clip-path'),
          mouth: document.querySelectorAll('#robotMouth, .mouth-shape').length,
          parts: document.querySelectorAll('#robotEyes path, #robotEyes circle').length
        })""")
        check("瞳孔裁在眼白里", dom["sameL"] and dom["clipL"] == "url(#eyeClipL)" and dom["clipR"] == "url(#eyeClipR)")
        check("造型仍只有眉 + 眼白 + 瞳孔 + 高光（没有嘴和装饰）", dom["mouth"] == 0 and dom["parts"] == 12, "元素数 %d" % dom["parts"])

        # ---- 11. 句末：眨眼 + 点头 ----
        pg.evaluate("window.robotSetActivity('talking')")
        pg.wait_for_timeout(400)
        pg.evaluate("window.robotSentenceEnd()")
        pg.wait_for_timeout(40)
        d = dbg(pg)
        check("一句话说完 → 眨眼", d["phase"] in ("closing", "closed") or d["blink"] > 0.2, "phase=%s" % d["phase"])
        pg.evaluate("window.robotSetActivity('idle')")

        # ---- 12. 减少动态：跳视 / 小动作关掉 ----
        pg.evaluate("document.body.classList.add('reduce-motion')")
        pg.wait_for_timeout(300)
        a = dbg(pg)["tx"]
        pg.wait_for_timeout(900)
        c = dbg(pg)["tx"]
        pg.evaluate("document.body.classList.remove('reduce-motion')")
        check("系统「减少动态」时视线不乱跳", abs(a - c) < 1.0, "Δtx=%.2f" % abs(a - c))

        b.close()

    check("JS 零报错", not errs, "; ".join(errs[:2]))
    print("\n合计: %d/%d 通过" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
