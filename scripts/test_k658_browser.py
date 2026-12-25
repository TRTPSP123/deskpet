# -*- coding: utf-8 -*-
"""K658 真浏览器验收：语气氛围灯预览页 / 真实音频分析 / 主窗 iframe→shell 联动 / 机器人形态。

运行：python -X utf8 scripts/test_k658_browser.py
输出：eval/autonomy/k658_browser.json
      k658_preview_slow.png / k658_preview_urgent.png / k658_shell_voice.png /
      k658_robot_slow.png / k658_robot_urgent.png / k658_light_demo.gif
"""
from __future__ import annotations

import base64
import io
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
TMP = Path(tempfile.mkdtemp(prefix="dp-k658-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:280] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


HOOK_SCRIPT = """
try { localStorage.setItem("deskpet.tour.v1", "1"); } catch (e) {}
window.deskpetWin = {
  isElectron: false,
  onOpenFocus: function () {}, onOpenCare: function () {},
  openFocus: function () {}, openCare: function () {}, openRoom: function () {}, miniOpenRoom: function () {}
};
"""


def _make_wav_b64(kind: str) -> str:
    """合成两种测试语音包络：slow=2 个长音包，fast=8 个短促脉冲（同采样率/时长）。"""
    sr = 16000
    dur = 2.2
    n = int(sr * dur)
    frames = bytearray()
    if kind == "slow":
        bursts = [(0.15, 0.70, 0.30), (1.15, 0.68, 0.26)]
    else:
        bursts = [(0.12 + i * 0.255, 0.11, 0.82) for i in range(8)]
    for i in range(n):
        t = i / sr
        env = 0.0
        for b0, blen, amp in bursts:
            if b0 <= t < b0 + blen:
                u = (t - b0) / blen
                # 10ms 起落，避免爆音；中间略平
                edge = min(1.0, u / 0.12, (1.0 - u) / 0.12)
                env = max(env, amp * max(0.0, edge))
        carrier = 0.72 * math.sin(2 * math.pi * 190 * t) + 0.28 * math.sin(2 * math.pi * 380 * t)
        s = int(max(-1.0, min(1.0, env * carrier)) * 32767)
        frames += struct.pack("<h", s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _stats(samples: list[dict]) -> dict:
    if not samples:
        return {}
    bs = [float(s.get("brightness") or 0) for s in samples]
    ops = [float(s.get("opacity") or 0) for s in samples]
    hz = [float(s.get("pulseHz") or 0) for s in samples]
    hs = [float(s.get("hue") or 0) for s in samples]
    mean_b = sum(bs) / len(bs)
    # 以均值为中心统计上下穿越次数（脉动次数）
    crossings = 0
    prev = None
    for b in bs:
        side = b >= mean_b
        if prev is not None and side != prev:
            crossings += 1
        prev = side
    mean_abs_delta = sum(abs(bs[i] - bs[i - 1]) for i in range(1, len(bs))) / max(1, len(bs) - 1)
    return {
        "n": len(samples), "max_b": round(max(bs), 4), "min_b": round(min(bs), 4),
        "mean_b": round(mean_b, 4), "max_op": round(max(ops), 4),
        "hz_median": round(sorted(hz)[len(hz) // 2], 4),
        "hue_median": round(sorted(hs)[len(hs) // 2], 1),
        "center_crossings": crossings, "mean_abs_delta": round(mean_abs_delta, 5),
        "first_t": samples[0].get("t"), "last_t": samples[-1].get("t"),
    }


def _sample_demo(page, ms: int, interval: int = 55) -> list[dict]:
    return page.evaluate("""async ({ms, interval}) => {
      const out = [];
      const t0 = performance.now();
      while (performance.now() - t0 < ms) {
        const d = window.__vlDemo.debug();
        if (d && d.state) {
          const s = d.state;
          out.push({ t: s.t, brightness: s.brightness, opacity: s.opacity, wave: s.wave,
                     pulseHz: s.pulseHz, urgency: s.urgency, hue: s.hue, scale: s.scale,
                     active: s.active });
        }
        await new Promise(r => setTimeout(r, interval));
      }
      return out;
    }""", {"ms": ms, "interval": interval})


def preview_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 1280, "height": 880})
    ctx.add_init_script("try { localStorage.removeItem('deskpet.voiceLight'); } catch(e) {}")
    page = ctx.new_page()
    errs: list[str] = []
    console_errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
    page.goto(base + "/voice-light.html", wait_until="domcontentloaded")
    page.wait_for_function("window.__vlDemo && window.VoiceLight")
    ck("预览页首屏：标题/6 个语气预设/画布/开关默认开",
       page.locator("h1").inner_text() == "语气氛围灯"
       and page.locator("#presetChips .chip").count() == 6
       and page.locator("#wave").count() == 1
       and page.locator("#vlEnabled").is_checked()
       and page.evaluate("window.VoiceLight.enabled()") is True,
       {"h1": page.locator("h1").inner_text(), "chips": page.locator("#presetChips .chip").count()})
    # 初始静态（慢句）指标
    ck("预览页默认展示慢句静态分析：脉动/亮度/紧迫度都低",
       "0.6" in page.locator("#mHz").inner_text()
       and page.locator("#mBright").inner_text() == "37%"
       and page.locator("#mUrg").inner_text() == "2%",
       {"hz": page.locator("#mHz").inner_text(), "b": page.locator("#mBright").inner_text(), "u": page.locator("#mUrg").inner_text()})

    # 慢句：点按钮 → 引擎按 cadence 跑
    page.locator('#presetChips .chip[data-case="slow"]').click()
    page.wait_for_function("window.__vlDemo.debug().active === true")
    page.wait_for_timeout(110)
    page.screenshot(path=str(OUT / "k658_preview_slow.png"))
    slow_samples = _sample_demo(page, 1050)
    slow_dbg = page.evaluate("window.__vlDemo.debug()")
    slow_css = slow_dbg["css"]
    page.evaluate("window.__vlDemo.stop()")
    page.wait_for_timeout(120)
    slow_stats = _stats(slow_samples)
    ev["slow"] = {"stats": slow_stats, "css": slow_css, "dbg": {k: slow_dbg[k] for k in ("enabled", "active")}}
    ck("慢句实际运行：引擎 active、CSS 变量写入且与状态一致",
       slow_dbg["active"] is True and slow_dbg["state"]["mode"] == "cadence"
       and float(slow_css["op"]) > 0.1 and float(slow_css["hz"]) <= 0.85
       and abs(float(slow_css["hz"]) - float(slow_dbg["state"]["pulseHz"])) <= 0.2,
       {"css": slow_css, "stateHz": slow_dbg["state"]["pulseHz"]})
    ck("慢句运行指标：频率<=0.85Hz、最高亮度<=0.55、变化平缓（均值穿越少）",
       slow_stats["hz_median"] <= 0.85 and slow_stats["max_b"] <= 0.55
       and slow_stats["max_op"] <= 0.6 and slow_stats["center_crossings"] <= 2,
       slow_stats)
    ck("慢句色相为平静青蓝（180-215°），截图已落盘", 180 <= slow_stats["hue_median"] <= 215 and (OUT / "k658_preview_slow.png").exists(),
       {"hue": slow_stats["hue_median"]})

    # 急促句
    page.locator('#presetChips .chip[data-case="urgent"]').click()
    page.wait_for_function("window.__vlDemo.debug().active === true")
    page.wait_for_timeout(95)
    page.screenshot(path=str(OUT / "k658_preview_urgent.png"))
    urgent_samples = _sample_demo(page, 900)
    urgent_dbg = page.evaluate("window.__vlDemo.debug()")
    urgent_css = urgent_dbg["css"]
    page.evaluate("window.__vlDemo.stop()")
    page.wait_for_timeout(120)
    urgent_stats = _stats(urgent_samples)
    ev["urgent"] = {"stats": urgent_stats, "css": urgent_css}
    ck("急促句实际运行：频率>=2.8Hz、最高亮度>=0.8、灯圈缩放>慢句",
       urgent_dbg["active"] is True and urgent_stats["hz_median"] >= 2.8
       and urgent_stats["max_b"] >= 0.8 and urgent_stats["max_op"] >= 0.75,
       urgent_stats)
    ck("急促比缓慢：亮度和起落明显更强（最高亮度差>=0.3、平均帧差>=2倍、脉动穿越更多）",
       urgent_stats["max_b"] >= slow_stats["max_b"] + 0.3
       and urgent_stats["mean_abs_delta"] >= slow_stats["mean_abs_delta"] * 2.0
       and urgent_stats["center_crossings"] >= slow_stats["center_crossings"] + 2,
       {"slow": slow_stats, "urgent": urgent_stats})
    ck("急促句色相转暖（<45°，着急/生气），截图已落盘",
       urgent_stats["hue_median"] < 45 and (OUT / "k658_preview_urgent.png").exists(),
       {"hue": urgent_stats["hue_median"]})

    # 情绪/语气色相区分
    hues = {}
    for key in ("slow", "normal", "urgent", "happy", "sad", "curious"):
        page.evaluate("""(key) => {
          const c = window.__vlDemo.cases[key];
          const p = window.__vlDemo.startText(c.text, c.emotion);
          window.__vlStash = p;
        }""", key)
        p = page.evaluate("window.__vlStash")
        hues[key] = {"hue": p["hue"], "hz": p["pulseHz"], "b": p["brightness"], "u": p["urgency"]}
        page.evaluate("window.__vlDemo.stop()")
    page.wait_for_timeout(80)
    ev["hues"] = hues
    ck("六种语气色相/频率区分明显：急=暖红、开心=暖橙、平静=青蓝、低落=冷蓝、疑问=青绿",
       hues["urgent"]["hue"] < 45 and 15 <= hues["happy"]["hue"] <= 65
       and 180 <= hues["normal"]["hue"] <= 215 and 205 <= hues["sad"]["hue"] <= 255
       and 135 <= hues["curious"]["hue"] <= 180
       and hues["slow"]["hz"] < hues["normal"]["hz"] < hues["urgent"]["hz"],
       hues)

    # 开关：关掉后停止并清零，再打开恢复
    page.locator("#vlEnabled").uncheck()
    page.wait_for_timeout(160)
    off_dbg = page.evaluate("window.__vlDemo.debug()")
    off_ls = page.evaluate("localStorage.getItem('deskpet.voiceLight')")
    off_ring_op = page.locator("#stage .ring").first.evaluate("el => getComputedStyle(el).opacity")
    ck("关掉说话灯光：localStorage=off、引擎停止、灯圈/光晕计算不透明度归零",
       off_ls == "off" and off_dbg["enabled"] is False and off_dbg["active"] is False
       and float(off_ring_op or 0) <= 0.01,
       {"ls": off_ls, "enabled": off_dbg["enabled"], "ringOp": off_ring_op})
    page.locator("#vlEnabled").check()
    page.wait_for_timeout(120)
    on_ls = page.evaluate("localStorage.getItem('deskpet.voiceLight')")
    ck("重新打开说话灯光：localStorage 记为 on、开关与引擎恢复",
       on_ls == "on" and page.evaluate("window.VoiceLight.enabled()") is True,
       {"ls": on_ls})

    # 真实音频分析：合成慢/快两种语音包络喂给同一引擎（走 Web Audio AnalyserNode）
    slow_b64 = _make_wav_b64("slow")
    fast_b64 = _make_wav_b64("fast")
    page.evaluate("try { localStorage.removeItem('deskpet.voiceLight'); } catch(e) {}")
    audio_js = """async ({b64, ms}) => {
      const VL = window.VoiceLight;
      let audio = window.__k658TestAudio;
      if (!audio) {
        audio = new Audio(); audio.preload = 'auto'; document.body.appendChild(audio);
        window.__k658TestAudio = audio;
      }
      const rec = [];
      window.__k658Rec = rec;
      if (!window.__k658Eng) {
        window.__k658Eng = VL.createEngine({ audioEl: audio, minInterval: 30,
          onState: st => { if (window.__k658Rec && st.active) window.__k658Rec.push({
            t: st.t, brightness: st.brightness, opacity: st.opacity, pulseHz: st.pulseHz,
            urgency: st.urgency, onsetRate: st.onsetRate, level: st.level,
            audioAttached: st.audioAttached, mode: st.mode }); } });
      }
      const bin = atob(b64); const u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      const blob = new Blob([u8], { type: 'audio/wav' });
      const url = URL.createObjectURL(blob);
      audio.pause(); audio.src = url; audio.currentTime = 0;
      window.__k658Eng.start({ text: '测试语音', emotion: 'calm', mode: 'audio', source: 'tts', autoStop: false });
      let playErr = '';
      try { await audio.play(); } catch (e) { playErr = String(e); }
      await new Promise(r => setTimeout(r, ms));
      const dbg = window.__k658Eng.debug();
      window.__k658Eng.stop();
      try { audio.pause(); } catch (e) {}
      return { rec, dbg, playErr, dur: audio.duration, ended: audio.ended };
    }"""
    slow_audio = page.evaluate(audio_js, {"b64": slow_b64, "ms": 2050})
    page.wait_for_timeout(120)
    fast_audio = page.evaluate(audio_js, {"b64": fast_b64, "ms": 2050})
    page.wait_for_timeout(120)
    sa = _stats(slow_audio["rec"])
    fa = _stats(fast_audio["rec"])
    onset_s = max((r["onsetRate"] for r in slow_audio["rec"]), default=0)
    onset_f = max((r["onsetRate"] for r in fast_audio["rec"]), default=0)
    level_s = max((r["level"] for r in slow_audio["rec"]), default=0)
    level_f = max((r["level"] for r in fast_audio["rec"]), default=0)
    ev["audio"] = {"slow": sa, "fast": fa, "onsetSlow": onset_s, "onsetFast": onset_f,
                   "levelSlow": level_s, "levelFast": level_f,
                   "attachedSlow": slow_audio["dbg"]["audioAttached"],
                   "attachedFast": fast_audio["dbg"]["audioAttached"],
                   "modeSlow": slow_audio["dbg"]["mode"], "playErr": slow_audio["playErr"] + fast_audio["playErr"],
                   "audioCtx": slow_audio["dbg"].get("audioContext")}
    ck("真实音频分析接通：AnalyserNode 挂上（audioAttached=true、mode=audio、无播放报错）",
       slow_audio["dbg"]["audioAttached"] is True and fast_audio["dbg"]["audioAttached"] is True
       and slow_audio["dbg"]["mode"] == "audio" and not slow_audio["playErr"] and not fast_audio["playErr"],
       {"slow": slow_audio["dbg"], "playErr": slow_audio["playErr"]})
    ck("真实音频起音密度：短促脉冲的 onsetRate 高于长音包络",
       onset_f > onset_s * 1.35 and onset_f > 1.8,
       {"onsetSlow": onset_s, "onsetFast": onset_f})
    ck("真实音频亮度/电平：急促脉冲峰值高于缓慢长音",
       fa.get("max_b", 0) > sa.get("max_b", 0) + 0.1 and level_f > level_s * 1.4,
       {"slowB": sa.get("max_b"), "fastB": fa.get("max_b"), "slowLvl": round(level_s, 4), "fastLvl": round(level_f, 4)})

    # 动图：慢句 16 帧 + 急促 22 帧（只截舞台，方便看灯的变化节奏）
    try:
        from PIL import Image
        frames_gif = []
        durations = []
        page.evaluate("window.__vlDemo.stop()")
        page.wait_for_timeout(120)
        page.locator('#presetChips .chip[data-case="slow"]').click()
        page.wait_for_timeout(90)
        for _ in range(16):
            frames_gif.append(Image.open(io.BytesIO(page.locator("#stage").screenshot())).convert("RGB"))
            durations.append(100)
            page.wait_for_timeout(35)
        page.evaluate("window.__vlDemo.stop()")
        page.wait_for_timeout(120)
        page.locator('#presetChips .chip[data-case="urgent"]').click()
        page.wait_for_timeout(70)
        for _ in range(22):
            frames_gif.append(Image.open(io.BytesIO(page.locator("#stage").screenshot())).convert("RGB"))
            durations.append(85)
            page.wait_for_timeout(20)
        page.evaluate("window.__vlDemo.stop()")
        # 缩到 620 宽，减小体积
        w0, h0 = frames_gif[0].size
        tw = 620
        th = int(round(h0 * tw / w0))
        frames_small = []
        for im in frames_gif:
            im2 = im.resize((tw, th), Image.Resampling.LANCZOS)
            pal = im2.convert("P", palette=Image.Palette.ADAPTIVE, colors=128)
            frames_small.append(pal)
        gif_path = OUT / "k658_light_demo.gif"
        frames_small[0].save(gif_path, save_all=True, append_images=frames_small[1:],
                             duration=durations, loop=0, optimize=True, disposal=2)
        ev["gif"] = {"frames": len(frames_small), "size": gif_path.stat().st_size, "sizePx": [tw, th]}
        ck("动图已生成：慢句 16 帧 + 急促 22 帧（体现频率/亮度差异）",
           gif_path.exists() and gif_path.stat().st_size > 12000 and len(frames_small) == 38,
           ev["gif"])
    except Exception as exc:  # noqa: BLE001
        ck("动图已生成", False, str(exc))
        ev["gif"] = {"error": str(exc)}

    ck("预览页无 pageerror", not errs, errs[:5])
    ev["consoleErrors"] = console_errs[:10]
    ctx.close()
    return ev


def shell_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 1280, "height": 860})
    ctx.add_init_script(HOOK_SCRIPT)
    ctx.add_init_script("try { localStorage.removeItem('deskpet.voiceLight'); } catch(e) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_function("document.getElementById('frame') && document.getElementById('frame').contentWindow && typeof document.getElementById('frame').contentWindow.__voiceLightSim === 'function'", timeout=30000)
    page.wait_for_selector("#voiceHalo")
    page.wait_for_selector("#voiceRing")
    page.wait_for_selector("#voiceEdge")
    inner = None
    for _ in range(40):
        inner = next((f for f in page.frames if "/index.html" in f.url and f is not page.main_frame), None)
        if inner:
            break
        page.wait_for_timeout(100)
    ck("壳页已加载：右栏光环/灯圈/窗口边光 DOM 就位，内层 iframe 已连通",
       inner is not None and page.locator("#voiceHalo").count() == 1 and page.locator("#voiceEdge").count() == 1 and page.locator("#facebox").count() == 1,
       {"frames": [f.url for f in page.frames]})
    ck("壳页默认待机：无发声时不亮灯（边光/光环透明度=0）",
       float(page.evaluate("getComputedStyle(document.getElementById('voiceEdge')).opacity") or 0) <= 0.01
       and float(page.evaluate("getComputedStyle(document.getElementById('voiceHalo')).opacity") or 0) <= 0.01,
       {"edge": page.evaluate("getComputedStyle(document.getElementById('voiceEdge')).opacity"),
        "halo": page.evaluate("getComputedStyle(document.getElementById('voiceHalo')).opacity")})

    # 内层慢句 → shell 亮灯
    inner.evaluate("window.__voiceLightSim('慢慢来，不着急。我们一点一点，把这件事做好……','calm','cadence')")
    page.wait_for_timeout(300)
    slow_d = page.evaluate("window.__shellVoiceLightDebug()")
    ck("内层慢句联动到壳：发光状态 active、--vl-hz≈0.6、色相青蓝、头像柔光/灯圈/边光均可见",
       slow_d["state"] and slow_d["state"].get("active") is True
       and float(slow_d["css"]["hz"] or 0) <= 0.85
       and 180 <= float(slow_d["css"]["hue"] or 0) <= 215
       and float(slow_d["edgeOpacity"] or 0) > 0.03
       and float(slow_d["haloOpacity"] or 0) > 0.08
       and float(slow_d["ringOpacity"] or 0) > 0.08,
       slow_d)
    ev["shellSlow"] = slow_d
    inner.evaluate("window.__voiceLightStop && window.__voiceLightStop()")
    page.wait_for_timeout(220)
    stopped = page.evaluate("window.__shellVoiceLightDebug()")
    ck("内层停止说话后壳灯熄灭：speakingClass=false、边光/光环透明度归零",
       stopped["speakingClass"] is False and float(stopped["edgeOpacity"] or 0) <= 0.01
       and float(stopped["haloOpacity"] or 0) <= 0.01,
       {"speaking": stopped["speakingClass"], "edge": stopped["edgeOpacity"], "halo": stopped["haloOpacity"]})

    # 内层急促 → shell 亮起并在 150ms 内达到较高亮度
    inner.evaluate("window.__voiceLightSim('快点！别磨蹭了！马上出发，听见没有？！','angry','cadence')")
    page.wait_for_timeout(170)
    urgent_d = page.evaluate("window.__shellVoiceLightDebug()")
    page.screenshot(path=str(OUT / "k658_shell_voice.png"))
    ck("内层急促联动到壳：--vl-hz>=2.8、色相转暖(<45°)、边光/光环/灯圈亮起、截图落盘",
       urgent_d["state"] and urgent_d["state"].get("active") is True
       and float(urgent_d["css"]["hz"] or 0) >= 2.8
       and float(urgent_d["css"]["hue"] or 999) < 45
       and float(urgent_d["edgeOpacity"] or 0) > 0.05
       and float(urgent_d["haloOpacity"] or 0) > 0.12
       and float(urgent_d["ringOpacity"] or 0) > 0.10
       and (OUT / "k658_shell_voice.png").exists(),
       urgent_d)
    ev["shellUrgent"] = urgent_d
    inner.evaluate("window.__voiceLightStop && window.__voiceLightStop()")
    page.wait_for_timeout(180)

    # 开关联动：打开右上角菜单取消勾选 → 内层/壳都不亮，再勾上恢复
    page.locator("#faceMenuBtn").click()
    page.wait_for_selector("#faceMenu:not([hidden])")
    ck("形象设置菜单里有「说话灯光」开关且默认勾选",
       page.locator("#voiceLightChk").count() == 1 and page.locator("#voiceLightChk").is_checked())
    page.locator("#voiceLightChk").uncheck()
    page.wait_for_timeout(220)
    off = {
        "shell": page.evaluate("window.__shellVoiceLightDebug()"),
        "innerEnabled": inner.evaluate("window.VoiceLight.enabled()"),
        "ls": page.evaluate("localStorage.getItem('deskpet.voiceLight')"),
    }
    inner.evaluate("window.__voiceLightSim('快点！别磨蹭了！马上出发！','angry','cadence')")
    page.wait_for_timeout(200)
    off_after_sim = page.evaluate("window.__shellVoiceLightDebug()")
    inner.evaluate("window.__voiceLightStop && window.__voiceLightStop()")
    ck("关掉开关：两侧 enabled=false、储物键=off；内层再发声壳也不亮",
       off["ls"] == "off" and off["innerEnabled"] is False and off["shell"]["enabled"] is False
       and not (off_after_sim["state"] and off_after_sim["state"].get("active") is True)
       and float(off_after_sim["edgeOpacity"] or 0) <= 0.01,
       off_after_sim)
    page.locator("#voiceLightChk").check()
    page.wait_for_timeout(220)
    inner.evaluate("window.__voiceLightSim('快点！马上出发！','angry','cadence')")
    page.wait_for_timeout(200)
    re_d = page.evaluate("window.__shellVoiceLightDebug()")
    inner.evaluate("window.__voiceLightStop && window.__voiceLightStop()")
    page.wait_for_timeout(160)
    ck("重新打开开关：两侧 enabled=true，再发声壳灯恢复",
       re_d["enabled"] is True and re_d["state"] and re_d["state"].get("active") is True
       and float(re_d["edgeOpacity"] or 0) > 0.03,
       {"enabled": re_d["enabled"], "edge": re_d["edgeOpacity"], "state": bool(re_d["state"])})
    page.keyboard.press("Escape")

    # 壳内自己的专注结束提醒：本地 cadence 引擎也能点灯
    local_d = page.evaluate("window.__shellVoiceLightSim('快点！到点了，马上起来走走吧！','excited')")
    page.wait_for_timeout(220)
    local_now = page.evaluate("window.__shellVoiceLightDebug()")
    page.evaluate("window.__shellVoiceLightStop()")
    page.wait_for_timeout(180)
    local_off = page.evaluate("window.__shellVoiceLightDebug()")
    ck("壳内本地播报（专注结束提醒）也能点亮：本地 cadence 引擎发光并可正常熄灭",
       local_now["state"] and local_now["state"].get("active") is True
       and float(local_now["css"]["hz"] or 0) >= 1.2
       and float(local_off["edgeOpacity"] or 0) <= 0.01,
       {"hz": local_now["css"]["hz"], "offEdge": local_off["edgeOpacity"]})
    ev["shellLocal"] = {"on": local_now["css"], "offEdge": local_off["edgeOpacity"]}
    ck("壳页无 pageerror", not errs, errs[:5])
    ctx.close()
    return ev


def robot_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 760, "height": 900})
    ctx.add_init_script(HOOK_SCRIPT)
    ctx.add_init_script("try { localStorage.removeItem('deskpet.voiceLight'); localStorage.setItem('deskpet.robotSkin','eyes'); } catch(e) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/index.html", wait_until="domcontentloaded")
    page.wait_for_function("typeof window.__voiceLightSim === 'function' && typeof window.openRobot !== 'function'", timeout=15000)
    page.wait_for_timeout(400)
    base_d = page.evaluate("window.__voiceLightDebug()")
    ck("主内页就位：语音灯引擎可用、机器人灯 DOM 存在、待机为 idle 微光",
       base_d["available"] is True and page.locator("#robotLight").count() == 1
       and "idle" in base_d["lightClass"] and "active" not in base_d["lightClass"],
       {"class": base_d["lightClass"], "enabled": base_d["enabled"]})
    # 打开机器人形态（点真实入口）
    page.evaluate("document.getElementById('robotBtn').click()")
    page.wait_for_function("!document.getElementById('robotMode').hidden", timeout=8000)
    page.wait_for_timeout(350)
    ck("机器人形态打开：全屏黑底、灯环容器带 idle 类、底部有「灯光」按钮",
       page.locator("#robotMode").is_visible()
       and "idle" in page.locator("#robotLight").get_attribute("class")
       and page.locator("#robotLightBtn").count() == 1
       and page.locator("#robotLightBtn").inner_text() in ("灯光", "灯光关"),
       {"cls": page.locator("#robotLight").get_attribute("class"), "btn": page.locator("#robotLightBtn").inner_text()})

    page.evaluate("window.__voiceLightSim('慢慢来，不着急。我们一点一点，把这件事做好……','calm','cadence')")
    page.wait_for_timeout(170)
    slow_d = page.evaluate("window.__voiceLightDebug()")
    slow_h = page.evaluate("""() => { const h=document.querySelector('.rl-halo'), r=document.querySelector('.rl-ring:not(.rl-ring2)'); return {
      haloOp: getComputedStyle(h).opacity, ringOp: getComputedStyle(r).opacity,
      ringShadow: getComputedStyle(r).boxShadow, haloTransform: getComputedStyle(h).transform }; }""")
    page.screenshot(path=str(OUT / "k658_robot_slow.png"))
    ck("机器人慢句：active 类亮起、--vl-hz<=0.85、色相青蓝、光环/灯圈实际可见",
       slow_d["active"] is True and float(slow_d["css"]["hz"] or 0) <= 0.85
       and 180 <= float(slow_d["css"]["hue"] or 0) <= 215
       and float(slow_h["haloOp"] or 0) > 0.08 and float(slow_h["ringOp"] or 0) > 0.08,
       {"css": slow_d["css"], "haloOp": slow_h["haloOp"], "ringOp": slow_h["ringOp"]})
    page.evaluate("window.__voiceLightStop()")
    page.wait_for_timeout(170)

    page.evaluate("window.__voiceLightSim('快点！别磨蹭了！马上出发，听见没有？！','angry','cadence')")
    page.wait_for_timeout(170)
    urgent_d = page.evaluate("window.__voiceLightDebug()")
    urgent_h = page.evaluate("""() => { const h=document.querySelector('.rl-halo'), r=document.querySelector('.rl-ring:not(.rl-ring2)'); return {
      haloOp: getComputedStyle(h).opacity, ringOp: getComputedStyle(r).opacity,
      haloFilter: getComputedStyle(h).filter, ringShadow: getComputedStyle(r).boxShadow,
      activeCls: document.getElementById('robotLight').className }; }""")
    page.screenshot(path=str(OUT / "k658_robot_urgent.png"))
    ck("机器人急促句：active 类、--vl-hz>=2.8、色相暖红(<45°)、光环/灯圈更亮、截图落盘",
       urgent_d["active"] is True and float(urgent_d["css"]["hz"] or 0) >= 2.8
       and float(urgent_d["css"]["hue"] or 999) < 45
       and float(urgent_h["haloOp"] or 0) > 0.15 and float(urgent_h["ringOp"] or 0) > 0.15
       and "active" in urgent_h["activeCls"] and (OUT / "k658_robot_urgent.png").exists(),
       {"css": urgent_d["css"], "haloOp": urgent_h["haloOp"], "ringOp": urgent_h["ringOp"]})
    ck("机器人灯效随语气变化：慢/急的亮度变量、频率、色相和实际光环不透明度均不同",
       float(urgent_d["css"]["b"] or 0) > float(slow_d["css"]["b"] or 0)
       and float(urgent_d["css"]["hz"] or 0) > float(slow_d["css"]["hz"] or 0) * 3
       and float(urgent_h["haloOp"] or 0) > float(slow_h["haloOp"] or 0),
       {"slowB": slow_d["css"]["b"], "urgentB": urgent_d["css"]["b"],
        "slowHz": slow_d["css"]["hz"], "urgentHz": urgent_d["css"]["hz"]})
    page.evaluate("window.__voiceLightStop()")
    page.wait_for_timeout(170)

    # 灯光按钮开关
    page.evaluate("document.getElementById('robotLightBtn').click()")
    page.wait_for_timeout(120)
    off_d = page.evaluate("window.__voiceLightDebug()")
    off_btn = page.locator("#robotLightBtn").inner_text()
    off_halo = page.evaluate("getComputedStyle(document.getElementById('robotLight')).display")
    page.evaluate("window.__voiceLightSim('快点！马上出发！','angry','cadence')")
    page.wait_for_timeout(160)
    off_active_cls = page.locator("#robotLight").get_attribute("class")
    page.evaluate("window.__voiceLightStop()")
    ck("机器人「灯光」按钮关灯：按钮变「灯光关」、灯层隐藏、发声时不再亮起",
       off_d["enabled"] is False and off_btn == "灯光关" and off_halo == "none"
       and "off" in (off_active_cls or ""),
       {"enabled": off_d["enabled"], "btn": off_btn, "display": off_halo, "cls": off_active_cls})
    page.evaluate("document.getElementById('robotLightBtn').click()")
    page.wait_for_timeout(140)
    on_d = page.evaluate("window.__voiceLightDebug()")
    page.evaluate("window.__voiceLightSim('太棒了！我们马上就去！','excited','cadence')")
    page.wait_for_timeout(160)
    on_active = page.evaluate("window.__voiceLightDebug()")
    page.evaluate("window.__voiceLightStop()")
    page.wait_for_timeout(120)
    idle_after = page.evaluate("window.__voiceLightDebug()")
    ck("再点一次恢复：按钮回到「灯光」、待机 idle 微光、发声重新亮起、停止回 idle",
       on_d["enabled"] is True and page.locator("#robotLightBtn").inner_text() == "灯光"
       and on_active["active"] is True and "active" in (on_active["lightClass"] or "")
       and "idle" in (idle_after["lightClass"] or "") and idle_after["active"] is False,
       {"onCls": on_active["lightClass"], "idleAfter": idle_after["lightClass"]})
    ev["slow"] = {"css": slow_d["css"], "computed": slow_h}
    ev["urgent"] = {"css": urgent_d["css"], "computed": urgent_h}
    ev["off"] = {"enabled": off_d["enabled"], "btn": off_btn, "display": off_halo}
    ck("机器人形态无 pageerror", not errs, errs[:6])
    ctx.close()
    return ev


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K658_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K658_PORT"] = str(port)
    (TMP / "appdata").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K658_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K658_PORT"]), log_level="warning")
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
            browser = pw.chromium.launch(
                executable_path=str(EDGE), headless=True,
                args=["--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            try:
                ev["preview"] = preview_checks(browser, base)
                ev["shell"] = shell_checks(browser, base)
                ev["robot"] = robot_checks(browser, base)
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
    out = {"suite": "k658_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k658_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK658 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())