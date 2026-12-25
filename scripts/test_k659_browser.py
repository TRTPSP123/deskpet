# -*- coding: utf-8 -*-
"""K659 真浏览器验收：随声灯光（音乐/人声律动）预览页 + 主窗壳页 + 机器人形态 + 迷你窗/迷你对话同步。

运行：python -X utf8 scripts/test_k659_browser.py
输出：eval/autonomy/k659_browser.json
      k659_preview_music.png / k659_preview_voice.png / k659_shell_ambient.png /
      k659_robot_music.png / k659_robot_voice.png / k659_mini_light.png / k659_ambient_demo.gif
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k659-pw-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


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
  openFocus: function () {}, openCare: function () {}, openRoom: function () {}, miniOpenRoom: function () {},
  miniHideChat: function () {}, hideMiniWindow: function () {}
};
"""
CLEAR_VL_SCRIPT = """
try {
  localStorage.removeItem('deskpet.voiceLight');
  localStorage.removeItem('deskpet.voiceLight.ambient');
  localStorage.removeItem('deskpet.voiceLight.state.main');
  localStorage.removeItem('deskpet.voiceLight.state.miniChat');
} catch (e) {}
"""
MIC_SPY_SCRIPT = """
(function(){
  try {
    window.__k659GetUserMediaCalls = 0;
    window.__k659MicStreams = [];
    var md = navigator.mediaDevices;
    if (md && md.getUserMedia && !md.__k659Wrapped) {
      var orig = md.getUserMedia.bind(md);
      md.__k659Wrapped = true;
      md.getUserMedia = function (c) {
        window.__k659GetUserMediaCalls++;
        return orig(c).then(function (s) { window.__k659MicStreams.push(s); return s; });
      };
    }
  } catch (e) {}
})();
"""


def _make_wav_b64() -> str:
    sr = 16000
    dur = 2.0
    n = int(sr * dur)
    frames = bytearray()
    for i in range(n):
        t = i / sr
        env = 0.0
        if 0.12 <= t < 1.85:
            u = (t - 0.12) / 1.73
            env = 0.55 * max(0.0, min(1.0, u / 0.06, (1.0 - u) / 0.06))
        s = int(max(-1.0, min(1.0, env * (0.75 * math.sin(2 * math.pi * 190 * t) + 0.25 * math.sin(2 * math.pi * 380 * t)))) * 32767)
        frames += struct.pack("<h", s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _stats(samples: list[dict], key: str = "kind") -> dict:
    if not samples:
        return {}
    kinds = [s.get("ambientKind") or "silence" for s in samples]
    active = [s for s in samples if s.get("active")]
    def col(k):
        return [float(s.get(k) or 0) for s in active]
    def med(vals):
        return round(sorted(vals)[len(vals) // 2], 4) if vals else 0
    bpms = [int(s.get("bpm") or 0) for s in active if int(s.get("bpm") or 0) > 0]
    cnt = {}
    for k in kinds:
        cnt[k] = cnt.get(k, 0) + 1
    return {
        "n": len(samples), "active_n": len(active), "kinds": cnt,
        "active_ratio": round(len(active) / len(samples), 3),
        "bpm_median": sorted(bpms)[len(bpms) // 2] if bpms else 0,
        "hz_median": med(col("pulseHz")), "b_max": round(max(col("brightness") or [0]), 4),
        "b_mean": round(sum(col("brightness")) / max(1, len(active)), 4),
        "hue_median": med(col("hue")), "hue_min": min(col("hue") or [0]), "hue_max": max(col("hue") or [0]),
        "level_max": round(max(col("level") or [0]), 4), "bass_max": round(max(col("bass") or [0]), 4),
        "treble_max": round(max(col("treble") or [0]), 4), "beat_max": round(max(col("beat") or [0]), 4),
    }


def _sample_ambient(page, ms: int, interval: int = 60) -> list[dict]:
    return page.evaluate("""async ({ms, interval}) => {
      const out = [];
      const t0 = performance.now();
      while (performance.now() - t0 < ms) {
        const d = window.__vlDemo.debugAmbient();
        out.push({ t: Math.round(performance.now() - t0), mode: d.mode, state: d.state, css: d.css, bars: d.bars });
        await new Promise(r => setTimeout(r, interval));
      }
      return out;
    }""", {"ms": ms, "interval": interval})


def preview_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 1280, "height": 1180})
    ctx.add_init_script(CLEAR_VL_SCRIPT)
    ctx.add_init_script(MIC_SPY_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/voice-light.html", wait_until="domcontentloaded")
    page.wait_for_function("window.__vlDemo && window.VoiceLight && typeof window.__vlDemo.startAmbientDemo === 'function'")
    ck("K658 预览页完整保留：标题/6 个语气预设/画布/总开关默认开",
       page.locator("h1").inner_text() == "语气氛围灯"
       and page.locator("#presetChips .chip").count() == 6
       and page.locator("#wave").count() == 1
       and page.locator("#vlEnabled").is_checked(),
       {"h1": page.locator("h1").inner_text(), "chips": page.locator("#presetChips .chip").count()})
    ck("随声面板就位：4 个按钮/6 项指标/柱状画布，默认关闭且不自动申请麦克风",
       page.locator("#ambientCard").count() == 1
       and page.locator("#ambientCard .ambBtns .chip").count() == 4
       and page.locator("#ambientCard .ambientMeters .metric").count() == 6
       and page.locator("#ambientWave").count() == 1
       and page.evaluate("window.VoiceLight.ambientEnabled()") is False
       and page.evaluate("window.__k659GetUserMediaCalls") == 0
       and page.locator("#amKind").inner_text() == "安静",
       {"ambDefault": page.evaluate("window.VoiceLight.ambientEnabled()"), "msg": page.locator("#ambMsg").inner_text()[:60]})

    # 1) 本地节拍 120 BPM：按钮点击启动
    page.locator("#ambDemoBeat").click()
    page.wait_for_function("(() => { const d = window.__vlDemo.debugAmbient(); return d.mode === 'demo-beat' && d.state && d.state.active && d.state.ambientKind === 'music'; })()", timeout=8000)
    page.wait_for_timeout(700)
    beat_d0 = page.evaluate("window.__vlDemo.debugAmbient()")
    beat_samples_raw = _sample_ambient(page, 2300)
    beat_d = page.evaluate("window.__vlDemo.debugAmbient()")
    page.screenshot(path=str(OUT / "k659_preview_music.png"))
    beat_samples = [x["state"] for x in beat_samples_raw if x.get("state")]
    beat_stats = _stats(beat_samples)
    beat_css_last = beat_d["css"]
    beat_meter = {
        "kind": page.locator("#amKind").inner_text(), "bpm": page.locator("#amBpm").inner_text(),
        "level": page.locator("#amLevel").inner_text(), "beat": page.locator("#amBeat").inner_text(),
        "bass": page.locator("#amBass").inner_text(), "treble": page.locator("#amTreble").inner_text(),
    }
    ev["beat"] = {"stats": beat_stats, "css": beat_css_last, "meter": beat_meter, "bars": beat_d.get("bars")}
    ck("本地节拍 120 BPM：稳定识别为音乐、BPM≈120、脉动≈2Hz、紫粉色相(250–340°)、亮度脉动起来",
       beat_stats["active_ratio"] >= 0.85
       and beat_stats["kinds"].get("music", 0) >= max(1, int(len(beat_samples) * 0.85))
       and 116 <= beat_stats["bpm_median"] <= 124
       and 1.85 <= beat_stats["hz_median"] <= 2.15
       and 250 <= beat_stats["hue_median"] <= 340
       and beat_stats["b_max"] >= 0.5 and beat_stats["beat_max"] >= 0.7,
       {k: beat_stats[k] for k in ("active_ratio", "kinds", "bpm_median", "hz_median", "hue_median", "b_max", "beat_max")})
    ck("节拍演示：CSS 变量/面板指标/柱状样本同步，且全程没调用 getUserMedia",
       abs(float(beat_css_last["hue"] or 0) - round(beat_d["state"]["hue"])) <= 2
       and float(beat_css_last["hz"] or 0) >= 1.5 and float(beat_css_last["op"] or 0) > 0.2
       and beat_meter["kind"] == "音乐" and beat_meter["bpm"] in ("119", "120", "121")
       and beat_d.get("bars", 0) > 10
       and page.evaluate("window.__k659GetUserMediaCalls") == 0,
       {"css": beat_css_last, "meter": beat_meter, "bars": beat_d.get("bars"), "gum": page.evaluate("window.__k659GetUserMediaCalls")})

    # 2) 本地人声
    page.locator("#ambDemoVoice").click()
    page.wait_for_function("(() => { const d = window.__vlDemo.debugAmbient(); return d.mode === 'demo-voice' && d.state && d.state.active && d.state.ambientKind === 'voice'; })()", timeout=8000)
    page.wait_for_timeout(700)
    voice_samples_raw = _sample_ambient(page, 2100)
    voice_d = page.evaluate("window.__vlDemo.debugAmbient()")
    page.screenshot(path=str(OUT / "k659_preview_voice.png"))
    voice_samples = [x["state"] for x in voice_samples_raw if x.get("state")]
    voice_stats = _stats(voice_samples)
    voice_meter_kind = page.locator("#amKind").inner_text()
    ev["voice"] = {"stats": voice_stats, "css": voice_d["css"], "meterKind": voice_meter_kind}
    ck("本地人声：稳定识别为人声、青蓝色相(188–216°)、BPM 不误报、亮度随响度起伏",
       voice_stats["active_ratio"] >= 0.85
       and voice_stats["kinds"].get("voice", 0) >= max(1, int(len(voice_samples) * 0.85))
       and 188 <= voice_stats["hue_median"] <= 216
       and voice_stats["bpm_median"] == 0
       and voice_stats["b_max"] >= 0.35 and voice_stats["level_max"] >= 0.15
       and voice_meter_kind == "人声",
       {k: voice_stats[k] for k in ("active_ratio", "kinds", "hue_median", "bpm_median", "b_max", "level_max")})
    ck("音乐与人声灯效可区分：音乐紫粉/约 2Hz/有 BPM，人声青蓝/无 BPM/色相明显不同",
       float(voice_d["css"]["hue"] or 0) >= 188 and float(voice_d["css"]["hue"] or 0) <= 216
       and abs(float(beat_css_last["hue"] or 0) - float(voice_d["css"]["hue"] or 0)) > 40
       and page.evaluate("window.__k659GetUserMediaCalls") == 0,
       {"beatHue": beat_css_last["hue"], "voiceHue": voice_d["css"]["hue"], "gum": page.evaluate("window.__k659GetUserMediaCalls")})

    # 3) 停止按钮复位
    page.locator("#ambStopBtn").click()
    page.wait_for_timeout(250)
    stopped_d = page.evaluate("window.__vlDemo.debugAmbient()")
    stopped_meter = page.locator("#amKind").inner_text()
    ck("点「停止」：随声模式清空、灯灭、指标归零、消息提示已释放",
       stopped_d["mode"] is None and stopped_d["state"] is None
       and float(stopped_d["css"]["op"] or 0) <= 0.01 and stopped_meter == "安静"
       and "已停止" in page.locator("#ambMsg").inner_text(),
       {"mode": stopped_d["mode"], "meter": stopped_meter, "msg": page.locator("#ambMsg").inner_text()[:40]})

    # 4) 真麦克风（Edge 假设备）：开 → 权限/监听；总开关关 → 释放并保留偏好；重开 → 自动恢复；停止 → 偏好关且音轨 ended
    page.locator("#ambMicBtn").click()
    try:
        page.wait_for_function("(() => { const d = window.__vlDemo.debugAmbient(); return d.mode === 'mic' && d.listening && d.engine && d.engine.source === 'mic'; })()", timeout=8000)
    except Exception:
        print("MIC-DIAG", json.dumps(page.evaluate("({d: window.__vlDemo.debugAmbient(), calls: window.__k659GetUserMediaCalls, msg: document.getElementById('ambMsg').textContent, cls: document.getElementById('ambMicBtn').className})"), ensure_ascii=False)[:1500], flush=True)
        raise
    page.wait_for_timeout(600)
    mic_d = page.evaluate("window.__vlDemo.debugAmbient()")
    mic_calls = page.evaluate("window.__k659GetUserMediaCalls")
    tracks_before = page.evaluate("window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)")
    ev["mic"] = {"mode": mic_d["mode"], "error": mic_d["error"], "engine": mic_d["engine"], "tracks": tracks_before}
    ck("点「开麦克风」：真实走 getUserMedia，来源=mic、监听中、无错误，面板显示电平/类型",
       mic_calls >= 1 and mic_d["mode"] == "mic" and mic_d["error"] == ""
       and mic_d["engine"] and mic_d["engine"]["listening"] is True
       and tracks_before and all(x == "live" for x in tracks_before),
       {"calls": mic_calls, "mode": mic_d["mode"], "tracks": tracks_before, "kind": mic_d.get("state") and mic_d["state"].get("ambientKind")})

    # 总开关关掉：停止监听、音轨释放、偏好保留
    page.locator("#vlEnabled").uncheck()
    page.wait_for_timeout(450)
    off_d = page.evaluate("window.__vlDemo.debugAmbient()")
    off_tracks = page.evaluate("window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)")
    off_pref = page.evaluate("localStorage.getItem('deskpet.voiceLight.ambient')")
    ck("关掉说话灯光总开关：随声立即停听、音轨 readyState=ended，但偏好仍保留(on)",
       off_d["mode"] is None and off_d["engine"] is None and off_d["listening"] is False
       and off_tracks and all(x == "ended" for x in off_tracks)
       and off_pref == "on" and page.evaluate("window.VoiceLight.ambientEnabled()") is True,
       {"mode": off_d["mode"], "tracks": off_tracks, "pref": off_pref})
    # 重开总开关：偏好为 on → 自动恢复请求麦克风
    calls_before_re = page.evaluate("window.__k659GetUserMediaCalls")
    page.locator("#vlEnabled").check()
    page.wait_for_function("(() => { const d = window.__vlDemo.debugAmbient(); return d.mode === 'mic' && d.listening && d.engine && d.engine.source === 'mic'; })()", timeout=8000)
    re_d = page.evaluate("window.__vlDemo.debugAmbient()")
    calls_after_re = page.evaluate("window.__k659GetUserMediaCalls")
    ck("重新打开总开关：偏好为 on 自动恢复麦克风监听",
       re_d["mode"] == "mic" and re_d["listening"] is True and re_d["error"] == ""
       and calls_after_re > calls_before_re,
       {"mode": re_d["mode"], "calls": [calls_before_re, calls_after_re]})
    page.locator("#ambStopBtn").click()
    page.wait_for_timeout(400)
    stop2_d = page.evaluate("window.__vlDemo.debugAmbient()")
    stop2_tracks = page.evaluate("window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)")
    stop2_pref = page.evaluate("window.VoiceLight.ambientEnabled()")
    stop2_ls = page.evaluate("localStorage.getItem('deskpet.voiceLight.ambient')")
    ck("手动停止麦克风：偏好写 off、全部音轨 ended，不再自动重开",
       stop2_d["mode"] is None and stop2_d["engine"] is None and stop2_pref is False
       and stop2_ls == "off" and stop2_tracks and all(x == "ended" for x in stop2_tracks),
       {"mode": stop2_d["mode"], "pref": stop2_pref, "ls": stop2_ls, "tracks": stop2_tracks})

    # 5) 语音与随声互斥
    page.locator("#ambDemoBeat").click()
    page.wait_for_function("window.__vlDemo.debugAmbient().mode === 'demo-beat'")
    page.wait_for_timeout(700)
    page.locator('#presetChips .chip[data-case="urgent"]').click()
    page.wait_for_timeout(220)
    after_speech = page.evaluate("({a: window.__vlDemo.debugAmbient(), s: window.__vlDemo.debug()})")
    page.locator("#ambDemoVoice").click()
    page.wait_for_timeout(300)
    after_amb = page.evaluate("({a: window.__vlDemo.debugAmbient(), s: window.__vlDemo.debug()})")
    page.locator("#ambStopBtn").click()
    page.wait_for_timeout(150)
    ck("语音与随声互斥：开始说话→随声停止；再开随声→说话引擎停止（不会两个灯抢）",
       after_speech["a"]["mode"] is None and after_speech["s"]["active"] is True
       and after_amb["a"]["mode"] == "demo-voice" and after_amb["s"]["active"] is False,
       {"afterSpeech": {"amb": after_speech["a"]["mode"], "speech": after_speech["s"]["active"]},
        "afterAmb": {"amb": after_amb["a"]["mode"], "speech": after_amb["s"]["active"]}})

    # 6) 动图：本地节拍 18 帧
    try:
        from PIL import Image
        page.locator("#ambDemoBeat").click()
        page.wait_for_function("(() => { const d = window.__vlDemo.debugAmbient(); return d.state && d.state.active && d.state.ambientKind === 'music'; })()", timeout=8000)
        page.wait_for_timeout(400)
        stage_loc = page.locator("#stage")
        frames_gif, durations = [], []
        for i in range(18):
            png = stage_loc.screenshot()
            im = Image.open(io.BytesIO(png)).convert("RGB")
            frames_gif.append(im)
            durations.append(95)
            page.wait_for_timeout(85)
        page.locator("#ambStopBtn").click()
        w0, h0 = frames_gif[0].size
        tw = 560
        th = int(round(h0 * tw / w0))
        small = [im.resize((tw, th), Image.Resampling.LANCZOS).convert("P", palette=Image.Palette.ADAPTIVE, colors=128) for im in frames_gif]
        gif_path = OUT / "k659_ambient_demo.gif"
        small[0].save(gif_path, save_all=True, append_images=small[1:], duration=durations, loop=0, optimize=True, disposal=2)
        ev["gif"] = {"frames": len(small), "size": gif_path.stat().st_size, "sizePx": [tw, th]}
        ck("随声节拍动图已生成：18 帧紫粉灯随鼓点脉动",
           gif_path.exists() and gif_path.stat().st_size > 12000 and len(small) == 18, ev["gif"])
    except Exception as exc:  # noqa: BLE001
        ck("随声节拍动图已生成", False, str(exc))
        ev["gif"] = {"error": str(exc)}

    ck("预览页无 pageerror", not errs, errs[:6])
    ctx.close()

    # 7) URL ?auto=ambient-beat 自动播
    ctx2 = browser.new_context(viewport={"width": 1280, "height": 1000})
    ctx2.add_init_script(CLEAR_VL_SCRIPT)
    p2 = ctx2.new_page()
    errs2: list[str] = []
    p2.on("pageerror", lambda e: errs2.append(str(e)))
    p2.goto(base + "/voice-light.html?auto=ambient-beat", wait_until="domcontentloaded")
    p2.wait_for_function("(() => { const d = window.__vlDemo && window.__vlDemo.debugAmbient(); return d && d.mode === 'demo-beat' && d.state && d.state.active && d.state.ambientKind === 'music'; })()", timeout=9000)
    auto_d = p2.evaluate("window.__vlDemo.debugAmbient()")
    p2.evaluate("window.__vlDemo.stopAmbient()")
    ck("?auto=ambient-beat 自动进入随声节拍演示且无报错",
       auto_d["mode"] == "demo-beat" and auto_d["state"]["ambientKind"] == "music" and not errs2,
       {"mode": auto_d["mode"], "kind": auto_d["state"]["ambientKind"], "errors": errs2[:3]})
    ctx2.close()
    return ev


def shell_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 1280, "height": 860})
    ctx.add_init_script(HOOK_SCRIPT)
    ctx.add_init_script(CLEAR_VL_SCRIPT)
    ctx.add_init_script(MIC_SPY_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/shell.html", wait_until="domcontentloaded")
    page.wait_for_function("document.getElementById('frame') && document.getElementById('frame').contentWindow && typeof document.getElementById('frame').contentWindow.__voiceLightAmbientDemo === 'function'", timeout=30000)
    page.wait_for_selector("#voiceListenBadge", state="attached")
    inner = None
    for _ in range(40):
        inner = next((f for f in page.frames if "/index.html" in f.url and f is not page.main_frame), None)
        if inner:
            break
        page.wait_for_timeout(100)
    ck("壳页 K659 元素就位：随声复选框/提示/顶部「正在听」角标，内层接口已加载",
       inner is not None and page.locator("#voiceMicChk").count() == 1
       and page.locator("#voiceMicHint").count() == 1
       and page.locator("#voiceListenBadge").count() == 1
       and page.locator("#voiceListenBadge").is_hidden(),
       {"frames": [f.url for f in page.frames]})
    page.locator("#faceMenuBtn").click()
    page.wait_for_selector("#faceMenu:not([hidden])")
    page.wait_for_timeout(300)
    base_info = page.evaluate("window.__shellVoiceLightInfo()")
    ck("菜单默认：随声复选框未勾选、可用、无报错提示，角标隐藏",
       page.locator("#voiceMicChk").is_checked() is False
       and page.locator("#voiceMicChk").is_disabled() is False
       and base_info["badgeHidden"] is True and base_info["hintHidden"] is True,
       base_info)
    page.keyboard.press("Escape")
    page.wait_for_timeout(120)
    if page.locator("#faceMenu").get_attribute("hidden") is None:
        page.locator("#faceMenuBtn").click()
        page.wait_for_selector("#faceMenu[hidden]", state="attached")

    # 内层本地节拍演示（不占麦克风）→ 壳页联动
    inner.evaluate("window.__voiceLightAmbientDemo('beat')")
    page.wait_for_function("(() => { const i = window.__shellVoiceLightInfo(); return i.info.listening && i.info.kind === 'music'; })()", timeout=8000)
    page.wait_for_function("(() => { const d = window.__shellVoiceLightDebug(); return d.state && d.state.mode === 'ambient' && parseFloat(d.css.hz || 0) >= 1.85; })()", timeout=6000)
    page.wait_for_timeout(500)
    amb_info = page.evaluate("window.__shellVoiceLightInfo()")
    amb_dbg = page.evaluate("window.__shellVoiceLightDebug()")
    inner_dbg = inner.evaluate("window.__voiceLightAmbientDebug()")
    page.screenshot(path=str(OUT / "k659_shell_ambient.png"))
    ev["beat"] = {"info": amb_info, "shell": {k: amb_dbg.get(k) for k in ("css", "edgeOpacity", "haloOpacity", "ringOpacity", "speakingClass")},
                  "inner": {"mode": inner_dbg.get("mode"), "info": inner_dbg.get("info"), "last": inner_dbg.get("last")}}
    ck("内层随声节拍联动到壳：根变量转紫粉(250–340°)、边光/光环/灯圈亮起、气泡模式=ambient",
       amb_dbg["state"] and amb_dbg["state"].get("active") is True and amb_dbg["state"].get("mode") == "ambient"
       and 250 <= float(amb_dbg["css"]["hue"] or 0) <= 340
       and 1.8 <= float(amb_dbg["css"]["hz"] or 0) <= 2.2
       and float(amb_dbg["edgeOpacity"] or 0) > 0.05
       and float(amb_dbg["haloOpacity"] or 0) > 0.10
       and float(amb_dbg["ringOpacity"] or 0) > 0.10
       and (OUT / "k659_shell_ambient.png").exists(),
       {"css": amb_dbg.get("css"), "edge": amb_dbg.get("edgeOpacity"), "halo": amb_dbg.get("haloOpacity"), "ring": amb_dbg.get("ringOpacity")})
    ck("壳页「正在听」角标与菜单状态：显示「正在听 · 音乐 …BPM」，复选框勾选、提示隐私说明",
       amb_info["badgeHidden"] is False and "正在听 · 音乐" in amb_info["badgeText"] and "BPM" in amb_info["badgeText"]
       and amb_info["micChecked"] is True and amb_info["hintHidden"] is False
       and "不录音" in amb_info["hint"],
       amb_info)
    inner.evaluate("window.__voiceLightAmbientStop()")
    page.wait_for_timeout(350)
    off_info = page.evaluate("window.__shellVoiceLightInfo()")
    off_dbg = page.evaluate("window.__shellVoiceLightDebug()")
    ck("内层停止随声：壳页角标隐藏、灯熄灭、复选框回到未勾选",
       off_info["badgeHidden"] is True and off_info["micChecked"] is False
       and off_info["info"]["listening"] is False
       and float(off_dbg["edgeOpacity"] or 0) <= 0.01 and float(off_dbg["haloOpacity"] or 0) <= 0.01,
       {"info": off_info, "edge": off_dbg["edgeOpacity"]})

    # 从壳页勾选 → 内层申请真麦克风（假设备）→ 取消勾选释放
    page.locator("#faceMenuBtn").click()
    page.wait_for_selector("#faceMenu:not([hidden])")
    page.locator("#voiceMicChk").check()
    page.wait_for_function("(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d && d.mode === 'mic' && d.listening; })()", timeout=9000)
    page.wait_for_timeout(500)
    mic_info = page.evaluate("window.__shellVoiceLightInfo()")
    mic_inner = inner.evaluate("({d: window.__voiceLightAmbientDebug(), calls: window.__k659GetUserMediaCalls, tracks: window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)})")
    ck("壳页勾选随声：内层真实开麦克风、壳角标显示「正在听…」、提示改为本地分析说明",
       mic_inner["d"]["mode"] == "mic" and mic_inner["d"]["listening"] is True
       and mic_inner["calls"] >= 1 and all(x == "live" for x in mic_inner["tracks"])
       and mic_info["micChecked"] is True and mic_info["badgeHidden"] is False
       and "正在听" in mic_info["badgeText"] and "不录音" in mic_info["hint"],
       {"info": mic_info, "innerMode": mic_inner["d"]["mode"], "calls": mic_inner["calls"], "tracks": mic_inner["tracks"]})
    ev["mic"] = {"info": mic_info, "innerMode": mic_inner["d"]["mode"], "tracks": mic_inner["tracks"]}
    page.locator("#voiceMicChk").uncheck()
    page.wait_for_function("(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d && d.mode === null && !d.listening; })()", timeout=6000)
    page.wait_for_timeout(400)
    un_info = page.evaluate("window.__shellVoiceLightInfo()")
    un_tracks = inner.evaluate("window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)")
    un_pref = inner.evaluate("window.VoiceLight.ambientEnabled()")
    ck("壳页取消勾选：内层停止监听、音轨 ended、偏好写 off、角标隐藏",
       un_info["micChecked"] is False and un_info["info"]["listening"] is False and un_info["badgeHidden"] is True
       and un_tracks and all(x == "ended" for x in un_tracks) and un_pref is False,
       {"info": un_info, "tracks": un_tracks, "pref": un_pref})

    # 总开关关闭 → 保留偏好、停止监听、复选框禁用；再打开自动恢复
    page.locator("#voiceMicChk").check()
    page.wait_for_function("(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d && d.mode === 'mic' && d.listening; })()", timeout=9000)
    page.locator("#voiceLightChk").uncheck()
    page.wait_for_function("(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d && d.mode === null && !d.listening; })()", timeout=6000)
    page.wait_for_timeout(400)
    master_off_info = page.evaluate("window.__shellVoiceLightInfo()")
    master_off_tracks = inner.evaluate("window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)")
    ck("主灯光总开关关掉：随声停听+音轨释放，偏好保留（壳复选框 checked+disabled），角标隐藏",
       master_off_info["info"]["enabled"] is False and master_off_info["micChecked"] is True
       and master_off_info["micDisabled"] is True and master_off_info["badgeHidden"] is True
       and master_off_tracks and all(x == "ended" for x in master_off_tracks)
       and inner.evaluate("window.VoiceLight.ambientEnabled()") is True,
       {"info": master_off_info, "tracks": master_off_tracks})
    page.locator("#voiceLightChk").check()
    page.wait_for_function("(() => { const d = document.getElementById('frame').contentWindow.__voiceLightAmbientDebug(); return d && d.mode === 'mic' && d.listening; })()", timeout=9000)
    page.wait_for_timeout(350)
    restore_info = page.evaluate("window.__shellVoiceLightInfo()")
    ck("重新打开主灯光总开关：偏好为开，随声麦克风自动恢复监听",
       restore_info["info"]["enabled"] is True and restore_info["micChecked"] is True
       and restore_info["micDisabled"] is False and restore_info["info"]["listening"] is True,
       restore_info)
    page.locator("#voiceMicChk").uncheck()
    page.wait_for_timeout(350)
    page.keyboard.press("Escape")

    # K658 语音仍正常（说话优先于随声且灯色不串）
    inner.evaluate("window.__voiceLightSim('快点！别磨蹭了！马上出发，听见没有？！','angry','cadence')")
    page.wait_for_timeout(220)
    sp_d = page.evaluate("window.__shellVoiceLightDebug()")
    inner.evaluate("window.__voiceLightStop()")
    page.wait_for_timeout(220)
    ck("K658 说话语气灯在壳页仍正常：急促说话暖红(<45°)且停止后熄灭",
       sp_d["state"] and sp_d["state"].get("active") is True
       and float(sp_d["css"]["hue"] or 999) < 45 and float(sp_d["edgeOpacity"] or 0) > 0.03,
       {"hue": sp_d["css"]["hue"], "edge": sp_d["edgeOpacity"]})
    ck("壳页无 pageerror", not errs, errs[:6])
    ctx.close()
    return ev


def robot_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 760, "height": 900})
    ctx.add_init_script(HOOK_SCRIPT)
    ctx.add_init_script(CLEAR_VL_SCRIPT)
    ctx.add_init_script(MIC_SPY_SCRIPT)
    ctx.add_init_script("try { localStorage.setItem('deskpet.robotSkin','eyes'); } catch(e) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/index.html", wait_until="domcontentloaded")
    page.wait_for_function("typeof window.__voiceLightSim === 'function' && typeof window.__voiceLightAmbientDemo === 'function'", timeout=15000)
    page.wait_for_timeout(450)
    page.evaluate("document.getElementById('robotBtn').click()")
    page.wait_for_function("!document.getElementById('robotMode').hidden", timeout=8000)
    page.wait_for_timeout(350)
    ck("机器人形态：新增「随声关」按钮与顶部「正在听」角标（默认隐藏），灯为待机 idle",
       page.locator("#robotMicBtn").count() == 1 and page.locator("#robotMicBtn").inner_text() == "随声关"
       and page.locator("#robotMicBtn").get_attribute("aria-pressed") == "false"
       and page.locator("#robotListen").count() == 1 and page.locator("#robotListen").is_hidden()
       and "idle" in page.locator("#robotLight").get_attribute("class"),
       {"btn": page.locator("#robotMicBtn").inner_text(), "cls": page.locator("#robotLight").get_attribute("class")})

    page.evaluate("window.__voiceLightAmbientDemo('beat')")
    page.wait_for_function("(() => { const d = window.__voiceLightAmbientDebug(); return d.info.listening && d.last && d.last.active && d.last.ambientKind === 'music'; })()", timeout=8000)
    page.wait_for_function("parseFloat(window.__voiceLightDebug().css.hz || 0) >= 1.9", timeout=6000)
    page.wait_for_timeout(450)
    m_d = page.evaluate("window.__voiceLightDebug()")
    m_amb = page.evaluate("window.__voiceLightAmbientDebug()")
    m_ui = page.evaluate("""() => { const h=document.querySelector('.rl-halo'), r=document.querySelector('.rl-ring:not(.rl-ring2)'); return {
      haloOp: getComputedStyle(h).opacity, ringOp: getComputedStyle(r).opacity,
      listenHidden: document.getElementById('robotListen').hidden, listenText: document.getElementById('robotListen').textContent,
      micText: document.getElementById('robotMicBtn').textContent, lightCls: document.getElementById('robotLight').className,
      saved: localStorage.getItem('deskpet.voiceLight.state.main') }; }""")
    page.screenshot(path=str(OUT / "k659_robot_music.png"))
    ev["music"] = {"debug": {k: m_d.get(k) for k in ("css", "lightClass", "ambientMode")}, "ui": m_ui, "amb": {k: m_amb.get(k) for k in ("mode", "engine")}}
    ck("机器人随声·音乐：灯层 active+ambient、紫粉(250–340°)、≈2Hz、光环/灯圈可见、按钮亮起",
       "active" in m_ui["lightCls"] and "ambient" in m_ui["lightCls"]
       and 250 <= float(m_d["css"]["hue"] or 0) <= 340
       and 1.7 <= float(m_d["css"]["hz"] or 0) <= 2.2
       and float(m_ui["haloOp"] or 0) > 0.10 and float(m_ui["ringOp"] or 0) > 0.10
       and m_ui["micText"] == "随声" and "off" not in m_d["lightClass"],
       {"css": m_d["css"], "ui": {k: m_ui[k] for k in ("haloOp", "ringOp", "micText", "lightCls")}})
    ck("机器人顶部角标显示「正在听 · 音乐 …BPM」，主窗状态键已写入迷你窗可读的 active 帧",
       m_ui["listenHidden"] is False and "正在听 · 音乐" in m_ui["listenText"] and "BPM" in m_ui["listenText"]
       and m_ui["saved"] is not None
       and (lambda p: p and p.get("active") is True and p.get("ambientKind") == "music" and p.get("bpm") and p.get("state", {}).get("active") is True)(json.loads(m_ui["saved"])),
       {"listen": m_ui["listenText"], "saved": (m_ui["saved"] or "")[:160]})

    page.evaluate("window.__voiceLightAmbientDemo('voice')")
    page.wait_for_function("(() => { const d = window.__voiceLightAmbientDebug(); return d.last && d.last.active && d.last.ambientKind === 'voice'; })()", timeout=8000)
    page.wait_for_timeout(850)
    v_d = page.evaluate("window.__voiceLightDebug()")
    v_ui = page.evaluate("""() => ({ listenText: document.getElementById('robotListen').textContent,
      lightCls: document.getElementById('robotLight').className })""")
    page.screenshot(path=str(OUT / "k659_robot_voice.png"))
    ev["voice"] = {"css": v_d.get("css"), "ui": v_ui}
    ck("机器人随声·人声：青蓝(188–216°)、无 BPM、角标「正在听 · 人声」、与音乐色相/频率明显不同",
       188 <= float(v_d["css"]["hue"] or 0) <= 216
       and "正在听 · 人声" in v_ui["listenText"]
       and "ambient" in v_ui["lightCls"]
       and float(m_d["css"]["hue"] or 0) - float(v_d["css"]["hue"] or 0) > 40
       and float(m_d["css"]["hz"] or 0) > float(v_d["css"]["hz"] or 0) + 0.2,
       {"musicHue": m_d["css"]["hue"], "voiceHue": v_d["css"]["hue"], "listen": v_ui["listenText"]})

    # 说话优先：随声还在听，说话时显示语音灯；说完自动交还随声
    page.evaluate("window.__voiceLightSim('快点！别磨蹭了！马上出发，听见没有？！','angry','cadence')")
    page.wait_for_timeout(200)
    sp_d = page.evaluate("window.__voiceLightDebug()")
    sp_listen = page.locator("#robotListen").inner_text()
    page.evaluate("window.__voiceLightStop()")
    page.wait_for_timeout(260)
    back_d = page.evaluate("window.__voiceLightDebug()")
    ev["priority"] = {"speech": sp_d.get("css"), "back": back_d.get("css")}
    ck("显示优先级：说话时压过随声（暖红<45°、去 ambient 类），说完自动交还随声青蓝灯",
       sp_d["active"] is True and sp_d["displayState"] and sp_d["displayState"].get("mode") == "cadence"
       and float(sp_d["css"]["hue"] or 999) < 45 and "ambient" not in (sp_d["lightClass"] or "")
       and back_d["active"] is False and back_d["displayState"] and back_d["displayState"].get("mode") == "ambient"
       and 188 <= float(back_d["css"]["hue"] or 0) <= 216 and "ambient" in (back_d["lightClass"] or "")
       and "正在听" in sp_listen,
       {"speechCls": sp_d.get("lightClass"), "backCls": back_d.get("lightClass"), "backHue": back_d["css"]["hue"]})

    # 机器人「随声」按钮关闭（当前是演示流）→ 再点打开真麦克风（假设备）→ 再点关闭
    page.evaluate("document.getElementById('robotMicBtn').click()")
    page.wait_for_function("(() => { const d = window.__voiceLightAmbientDebug(); return d.mode === null && !d.listening; })()", timeout=6000)
    page.wait_for_timeout(350)
    close_ui = page.evaluate("({btn: document.getElementById('robotMicBtn').textContent, hidden: document.getElementById('robotListen').hidden, pref: window.VoiceLight.ambientEnabled()})")
    ck("机器人点「随声」关闭：模式清空、角标隐藏、按钮回「随声关」、偏好写 off",
       close_ui["btn"] == "随声关" and close_ui["hidden"] is True and close_ui["pref"] is False,
       close_ui)
    # 进入机器人形态时「免提通话」本身也会申请一条麦克风；这里只看随声灯光自己申请/释放的音轨
    page.evaluate("window.__k659MicStreams = []; window.__k659GetUserMediaCalls = 0;")
    page.evaluate("document.getElementById('robotMicBtn').click()")
    page.wait_for_function("(() => { const d = window.__voiceLightAmbientDebug(); return d.mode === 'mic' && d.listening; })()", timeout=9000)
    page.wait_for_timeout(450)
    mic_ui = page.evaluate("({btn: document.getElementById('robotMicBtn').textContent, hidden: document.getElementById('robotListen').hidden, listen: document.getElementById('robotListen').textContent, calls: window.__k659GetUserMediaCalls, tracks: window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState)})")
    ck("机器人点「随声」打开真麦克风：走 getUserMedia、按钮变「随声」、角标显示正在听、音轨 live",
       mic_ui["btn"] == "随声" and mic_ui["hidden"] is False and mic_ui["calls"] >= 1
       and mic_ui["tracks"] and all(x == "live" for x in mic_ui["tracks"])
       and "正在听" in mic_ui["listen"],
       mic_ui)
    page.evaluate("document.getElementById('robotMicBtn').click()")
    page.wait_for_function("(() => { const d = window.__voiceLightAmbientDebug(); return d.mode === null && !d.listening; })()", timeout=6000)
    page.wait_for_timeout(350)
    mic_off = page.evaluate("({btn: document.getElementById('robotMicBtn').textContent, tracks: window.__k659MicStreams.flatMap(s => s.getTracks()).map(t => t.readyState), pref: window.VoiceLight.ambientEnabled(), hidden: document.getElementById('robotListen').hidden})")
    ck("机器人再点「随声」关闭真麦克风：音轨 ended、偏好 off、角标隐藏",
       mic_off["btn"] == "随声关" and mic_off["tracks"] and all(x == "ended" for x in mic_off["tracks"])
       and mic_off["pref"] is False and mic_off["hidden"] is True,
       mic_off)
    ck("机器人形态无 pageerror", not errs, errs[:6])
    ctx.close()
    return ev


def mini_checks(browser, base: str) -> dict:
    ev: dict = {}
    ctx = browser.new_context(viewport={"width": 340, "height": 380})
    ctx.add_init_script(HOOK_SCRIPT)
    ctx.add_init_script(CLEAR_VL_SCRIPT)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(base + "/mini.html", wait_until="domcontentloaded")
    page.wait_for_function("typeof window.__miniVoiceLight === 'function'", timeout=12000)
    page.wait_for_timeout(300)
    m0 = page.evaluate("window.__miniVoiceLight()")
    ck("迷你窗随声灯默认熄灭（--ml-op=0、无 vl-speaking 类，不申请麦克风）",
       m0["speaking"] is False and float(m0["css"]["op"] or 0) <= 0.001
       and page.locator(".mini-halo").count() == 1 and page.locator(".mini-ring").count() == 1,
       {"speaking": m0["speaking"], "css": m0["css"]})

    now_ms = page.evaluate("Date.now()")
    active_main = {
        "at": now_ms, "active": True, "mode": "ambient", "source": "demo", "ambientKind": "music", "bpm": 120,
        "state": {"active": True, "mode": "ambient", "source": "demo", "ambientKind": "music",
                  "hue": 272, "hue2": 314, "brightness": 0.82, "opacity": 0.86, "wave": 0.72,
                  "scale": 1.03, "pulseHz": 2.0, "bpm": 120, "level": 0.5}
    }
    page.evaluate("""(p) => { localStorage.setItem('deskpet.voiceLight.state.main', JSON.stringify(p)); }""", active_main)
    page.wait_for_timeout(320)
    m1 = page.evaluate("window.__miniVoiceLight()")
    m1_comp = page.evaluate("""() => ({ halo: getComputedStyle(document.querySelector('.mini-halo')).opacity,
      ring: getComputedStyle(document.querySelector('.mini-ring')).opacity,
      haloBg: getComputedStyle(document.querySelector('.mini-halo')).backgroundImage })""")
    page.screenshot(path=str(OUT / "k659_mini_light.png"))
    ev["mainActive"] = {"m": m1, "computed": m1_comp}
    ck("迷你窗读取主窗状态：随声亮起、紫粉 272°、--ml-op/亮度/波峰写入、光晕与灯圈实际可见",
       m1["speaking"] is True and m1["source"] == "main"
       and m1["css"]["hue"] == "272" and abs(float(m1["css"]["op"]) - 0.86) <= 0.01
       and abs(float(m1["css"]["b"]) - 0.82) <= 0.01 and abs(float(m1["css"]["pulse"]) - 0.72) <= 0.01
       and abs(float(m1_comp["halo"] or 0) - 0.86) <= 0.03
       and float(m1_comp["ring"] or 0) > 0.3 and "radial-gradient" in (m1_comp["haloBg"] or ""),
       {"m": m1, "haloOpacity": m1_comp["halo"], "ringOpacity": m1_comp["ring"]})

    # 过期：超过 900ms 没更新 → 自动熄灭
    page.wait_for_timeout(1150)
    m_exp = page.evaluate("window.__miniVoiceLight()")
    ck("主窗状态超过 900ms 没更新：迷你窗自动过期熄灯",
       m_exp["speaking"] is False and float(m_exp["css"]["op"] or 0) <= 0.001,
       {"speaking": m_exp["speaking"], "op": m_exp["css"]["op"]})

    # 优先级：miniChat active 压过 main active；miniChat 过期后回落到 main
    now_ms = page.evaluate("Date.now()")
    active_chat = {
        "at": now_ms, "active": True, "source": "miniChat",
        "state": {"active": True, "mode": "miniChat", "source": "miniChat", "hue": 196, "hue2": 228,
                  "brightness": 0.6, "opacity": 0.64, "wave": 0.5, "scale": 1.01, "pulseHz": 1.4}
    }
    page.evaluate("""([m, c]) => { localStorage.setItem('deskpet.voiceLight.state.main', JSON.stringify(m)); localStorage.setItem('deskpet.voiceLight.state.miniChat', JSON.stringify(c)); }""", [active_main, active_chat])
    page.wait_for_timeout(300)
    m_chat = page.evaluate("window.__miniVoiceLight()")
    ck("迷你窗优先级：迷你对话窗在播语音时，miniChat 状态压过主窗状态（青蓝 196°）",
       m_chat["speaking"] is True and m_chat["source"] == "miniChat" and m_chat["css"]["hue"] == "196",
       {"source": m_chat["source"], "hue": m_chat["css"]["hue"]})
    stale_chat = json.loads(json.dumps(active_chat))
    stale_chat["at"] = now_ms - 2500
    fresh_main = json.loads(json.dumps(active_main))
    fresh_main["at"] = page.evaluate("Date.now()")
    page.evaluate("""([m, c]) => { localStorage.setItem('deskpet.voiceLight.state.main', JSON.stringify(m)); localStorage.setItem('deskpet.voiceLight.state.miniChat', JSON.stringify(c)); }""", [fresh_main, stale_chat])
    page.wait_for_timeout(300)
    m_fallback = page.evaluate("window.__miniVoiceLight()")
    ck("miniChat 状态过期后回落到主窗状态（紫粉 272°）",
       m_fallback["speaking"] is True and m_fallback["source"] == "main" and m_fallback["css"]["hue"] == "272",
       {"source": m_fallback["source"], "hue": m_fallback["css"]["hue"]})

    # 主灯光总开关关掉 → 迷你窗强制熄灭
    off_main = json.loads(json.dumps(active_main)); off_main["at"] = page.evaluate("Date.now()")
    page.evaluate("""(m) => { localStorage.setItem('deskpet.voiceLight', 'off'); localStorage.setItem('deskpet.voiceLight.state.main', JSON.stringify(m)); }""", off_main)
    page.wait_for_timeout(320)
    m_off = page.evaluate("window.__miniVoiceLight()")
    ck("主灯光总开关 off 时：即使状态键是 active，迷你窗也强制熄灭",
       m_off["speaking"] is False and float(m_off["css"]["op"] or 0) <= 0.001 and m_off["enabled"] is False,
       {"speaking": m_off["speaking"], "enabled": m_off["enabled"]})
    page.evaluate("localStorage.setItem('deskpet.voiceLight', 'on')")
    ctx.close()

    # mini_chat 自己播语音 → 写状态键 → 迷你窗联动
    ctx2 = browser.new_context(viewport={"width": 360, "height": 520})
    ctx2.add_init_script(HOOK_SCRIPT)
    ctx2.add_init_script(CLEAR_VL_SCRIPT)
    mini = ctx2.new_page()
    chat = ctx2.new_page()
    errs2: list[str] = []
    chat.on("pageerror", lambda e: errs2.append(str(e)))
    mini.on("pageerror", lambda e: errs2.append(str(e)))
    mini.goto(base + "/mini.html", wait_until="domcontentloaded")
    chat.goto(base + "/mini_chat.html", wait_until="domcontentloaded")
    chat.wait_for_function("typeof window.__miniChatVoiceLightCadence === 'function' && window.VoiceLight", timeout=15000)
    mini.wait_for_function("typeof window.__miniVoiceLight === 'function'", timeout=12000)
    cad = chat.evaluate("window.__miniChatVoiceLightCadence('慢慢来，不着急。我们一点一点，把这件事做好……','calm')")
    chat.wait_for_timeout(380)
    mc_dbg = chat.evaluate("window.__miniChatVoiceLightDebug()")
    mini.bring_to_front()
    mini.wait_for_timeout(350)
    mc_mini = mini.evaluate("window.__miniVoiceLight()")
    stored = mc_dbg.get("stored") or {}
    ev["miniChat"] = {"debug": {k: mc_dbg.get(k) for k in ("hasEngine", "lastActive", "lastWriteAt")}, "stored": stored, "mini": mc_mini}
    ck("mini_chat 播报（cadence）：写 miniChat 状态键 active=true、青蓝色相；迷你窗优先读 miniChat 并亮灯",
       mc_dbg["hasEngine"] is True and stored.get("active") is True
       and stored.get("state", {}).get("active") is True
       and 180 <= float(stored.get("state", {}).get("hue") or 0) <= 220
       and mc_mini["speaking"] is True and mc_mini["source"] == "miniChat"
       and 180 <= float(mc_mini["css"]["hue"] or 0) <= 220,
       {"stored": stored, "mini": {"source": mc_mini["source"], "hue": mc_mini["css"]["hue"], "speaking": mc_mini["speaking"]}})
    chat.evaluate("window.__miniChatVoiceLightStop()")
    chat.wait_for_timeout(300)
    mini.bring_to_front()
    mini.wait_for_timeout(350)
    mc_stop = chat.evaluate("window.__miniChatVoiceLightDebug()")
    mini_stop = mini.evaluate("window.__miniVoiceLight()")
    ck("mini_chat 停止播报：状态键写 inactive，迷你窗灯灭",
       (mc_stop.get("stored") or {}).get("active") is False
       and mini_stop["speaking"] is False and float(mini_stop["css"]["op"] or 0) <= 0.001,
       {"stored": mc_stop.get("stored"), "miniSpeaking": mini_stop["speaking"]})

    # 真音频（WAV data URL）播放：音频分析模式亮灯，播完自动熄灭
    wav_b64 = _make_wav_b64()
    chat.evaluate("""(b64) => window.__miniChatVoiceLightPlay('data:audio/wav;base64,' + b64, '今天天气不错，我们出去走走吧。', 'calm')""", wav_b64)
    chat.wait_for_timeout(450)
    au_mid = chat.evaluate("window.__miniChatVoiceLightDebug()")
    chat.wait_for_timeout(2300)
    au_end = chat.evaluate("window.__miniChatVoiceLightDebug()")
    mid_state = (au_mid.get("stored") or {}).get("state") or {}
    ck("mini_chat 真音频播放：状态键 active、按真实声音给出亮度/色相；播完自动熄灭",
       (au_mid.get("stored") or {}).get("active") is True and mid_state.get("active") is True
       and float(mid_state.get("brightness") or 0) > 0.1
       and float(mid_state.get("opacity") or 0) > 0.05
       and (au_end.get("stored") or {}).get("active") is False,
       {"mid": (au_mid.get("stored") or {}).get("state"), "endActive": (au_end.get("stored") or {}).get("active")})
    ck("迷你窗与迷你对话窗无 pageerror", not errs and not errs2, (errs + errs2)[:6])
    ctx2.close()
    return ev


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / "appdata")
    env["DESKPET_DEV"] = "1"
    env["K659_DATA_DIR"] = str(TMP / "appdata" / "data")
    env["K659_PORT"] = str(port)
    (TMP / "appdata").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", TMP / "appdata" / "web")
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K659_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K659_PORT"]), log_level="warning")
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
                args=["--autoplay-policy=no-user-gesture-required", "--mute-audio",
                      "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
            try:
                ev["preview"] = preview_checks(browser, base)
                ev["shell"] = shell_checks(browser, base)
                ev["robot"] = robot_checks(browser, base)
                ev["mini"] = mini_checks(browser, base)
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
    out = {"suite": "k659_browser", "passed": passed, "failed": failed, "total": len(RESULTS),
           "results": RESULTS, "evidence": ev}
    (OUT / "k659_browser.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\nK659 browser: {passed}/{len(RESULTS)} PASS, {failed} FAIL", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())