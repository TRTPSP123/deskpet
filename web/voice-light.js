/* K658 说话语气氛围灯（2026-12-23）
   把「说话的快慢 + 轻重 + 情绪」变成灯光：
   - 语速快 / 短句多 / 感叹多 / 情绪急 → 脉动频率高（约 2.6–3.3 次/秒）、亮度高、起落利落；
   - 语速慢 / 长句 / 省略号 / 慢词多 / 情绪柔 → 脉动频率低（约 0.5–0.9 次/秒）、亮度低、缓慢起伏；
   - 真实 TTS 音频优先用 Web Audio 读音量与起音密度（接 DeskPetPan 的 MediaElementSource，不重复接）；
     系统语音 / 无音频分析时退回文本节奏模拟。
   所有计算无外部依赖，可在浏览器、Electron、Node 测试里直接复用。 */
(function (root, factory) {
  var api = factory(root);
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.VoiceLight = api;
})(typeof window !== "undefined" ? window : (typeof globalThis !== "undefined" ? globalThis : null), function (root) {
  "use strict";

  var STORAGE_KEY = "deskpet.voiceLight";
  var AMBIENT_STORAGE_KEY = "deskpet.voiceLight.ambient";
  var AMBIENT_STATE_KEY_MAIN = "deskpet.voiceLight.state.main";
  var AMBIENT_STATE_KEY_MINI_CHAT = "deskpet.voiceLight.state.miniChat";
  var EMOTION_HUES = {
    calm: 194, happy: 38, excited: 24, angry: 4, low: 228, sad: 228,
    tired: 218, think: 266, curious: 164, surprised: 320
  };
  var EMOTION_URGENCY = {
    calm: 0.24, happy: 0.52, excited: 0.86, angry: 0.94, low: 0.10, sad: 0.12,
    tired: 0.08, think: 0.32, curious: 0.54, surprised: 0.72
  };

  function clamp(v, a, b) {
    return Math.max(a, Math.min(b, Number(v) || 0));
  }
  function lerp(a, b, t) {
    return a + (b - a) * clamp(t, 0, 1);
  }
  function hueLerp(a, b, t) {
    a = ((Number(a) || 0) % 360 + 360) % 360;
    b = ((Number(b) || 0) % 360 + 360) % 360;
    var d = ((b - a + 540) % 360) - 180;
    return (a + d * clamp(t, 0, 1) + 360) % 360;
  }
  function normEmotion(emotion) {
    var e = String(emotion || "calm").toLowerCase();
    return EMOTION_HUES[e] != null ? e : "calm";
  }
  function enabled() {
    try {
      if (root && root.localStorage) return root.localStorage.getItem(STORAGE_KEY) !== "off";
    } catch (e) {}
    return true;
  }
  function setEnabled(on) {
    var v = !!on;
    try { if (root && root.localStorage) root.localStorage.setItem(STORAGE_KEY, v ? "on" : "off"); } catch (e) {}
    try { if (root && root.dispatchEvent) root.dispatchEvent(new Event("voicelight-change")); } catch (e) {}
    return v;
  }
  function ambientEnabled() {
    try {
      if (root && root.localStorage) return root.localStorage.getItem(AMBIENT_STORAGE_KEY) === "on";
    } catch (e) {}
    return false;
  }
  function setAmbientEnabled(on) {
    var v = !!on;
    try { if (root && root.localStorage) root.localStorage.setItem(AMBIENT_STORAGE_KEY, v ? "on" : "off"); } catch (e) {}
    try { if (root && root.dispatchEvent) root.dispatchEvent(new Event("voicelight-ambient-change")); } catch (e) {}
    return v;
  }

  /* 文本语气分析：不依赖模型，按中文口语里的「短句 / 感叹 / 催促词 / 慢词 / 省略号」估一个 0–1 的急促度。 */
  function analyzeText(text, opts) {
    opts = opts || {};
    var raw = String(text || "");
    var rate = Number(opts.rate);
    if (!(rate > 0.3)) rate = 1;
    var emotion = normEmotion(opts.emotion);
    var clean = raw.replace(/\s+/g, " ").trim();
    var cjk = clean.match(/[\u4e00-\u9fffA-Za-z0-9]/g) || [];
    var chars = cjk.length;
    var clauses = clean.split(/[，,。.！!？?；;：:、…~～—\-\n]+/).filter(function (x) {
      return /[\u4e00-\u9fffA-Za-z0-9]/.test(x);
    });
    var clauseCount = Math.max(1, clauses.length);
    var avgClause = chars / clauseCount;
    var exclaim = (clean.match(/[！!？?]/g) || []).length;
    var doublePunct = (clean.match(/[！!？?]{2,}/g) || []).length;
    var ellipsis = (clean.match(/[…~～]/g) || []).length;
    var slowWords = (clean.match(/慢慢|轻轻|缓缓|柔和|温柔|不急|别急|一点点|悄悄|安静|慢悠悠|舒舒服服|好好说/g) || []).length;
    var quickWords = (clean.match(/快点|赶紧|赶快|立刻|马上|现在就|别磨蹭|来不及|抓紧|快快|紧急|立刻马上/g) || []).length;

    var shortScore = clamp((9.5 - avgClause) / 6.5, 0, 1);
    var punctScore = clamp((exclaim * 0.75 + doublePunct * 0.55) / Math.max(2, clauseCount * 0.85), 0, 1);
    var quickScore = clamp(quickWords / 2, 0, 1);
    var slowScore = clamp(slowWords * 0.58 + ellipsis * 0.26, 0, 1.2) / 1.2;
    var emoUrg = EMOTION_URGENCY[emotion] != null ? EMOTION_URGENCY[emotion] : 0.24;
    var rateShift = clamp((rate - 1.0) / 0.65, -0.30, 0.45);
    var urgency = clamp(
      0.16 + shortScore * 0.30 * (1 - 0.5 * slowScore) + punctScore * 0.18 + quickScore * 0.22
      + emoUrg * 0.22 + rateShift * 0.12 - slowScore * 0.42,
      0.02, 1
    );

    var pulseHz = lerp(0.55, 3.2, urgency);
    var brightness = lerp(0.36, 0.96, urgency);
    var baseHue = EMOTION_HUES[emotion];
    var hue = urgency > 0.55 ? hueLerp(baseHue, 22, (urgency - 0.55) * 0.55) : hueLerp(baseHue, 200, (0.55 - urgency) * 0.35);
    hue = (hue + 360) % 360;
    var hue2 = (hue + 36) % 360;
    var estDuration = clamp(chars / ((3.4 + urgency * 2.6) * rate), 1.2, 120);
    var signals = [];
    if (shortScore >= 0.45) signals.push("短句多");
    if (exclaim >= 2 || doublePunct) signals.push("感叹/反问多");
    if (quickWords) signals.push("催促词");
    if (slowWords) signals.push("慢词");
    if (ellipsis) signals.push("省略号");
    if (rate < 0.92) signals.push("语速调慢");
    else if (rate > 1.08) signals.push("语速调快");
    signals.push("情绪 " + emotion);

    return {
      text: clean.slice(0, 140), chars: chars, clauses: clauseCount,
      avgClause: +avgClause.toFixed(2), exclaim: exclaim, doublePunct: doublePunct,
      slowWords: slowWords, quickWords: quickWords, source: String(opts.source || "tts"),
      emotion: emotion, rate: rate,
      urgency: +urgency.toFixed(4), pulseHz: +pulseHz.toFixed(3),
      brightness: +brightness.toFixed(3), hue: +hue.toFixed(1), hue2: +hue2.toFixed(1),
      saturation: Math.round(84 + urgency * 12),
      attack: +lerp(0.55, 0.07, urgency).toFixed(3),
      release: +lerp(0.95, 0.16, urgency).toFixed(3),
      estDuration: +estDuration.toFixed(2),
      signals: signals
    };
  }

  /* 一个周期内的亮度包络：慢的时候是圆润的余弦，急的时候收成尖峰、起落更快。 */
  function waveAt(t, pulseHz, urgency) {
    var hz = clamp(pulseHz, 0.2, 5);
    var ph = (t * hz) % 1;
    if (ph < 0) ph += 1;
    var base = 0.5 + 0.5 * Math.cos(ph * Math.PI * 2);
    var power = lerp(1.0, 2.8, clamp(urgency, 0, 1));
    return clamp(Math.pow(base, power), 0, 1);
  }

  /* 纯文本节奏的一帧（系统语音 / 无音频分析 / 预览页 / 单测共用）。 */
  function frameFromPlan(plan, t, extra) {
    var elapsed = Math.max(0, Number(t) || 0);
    var urgency = clamp(plan.urgency, 0, 1);
    var wave = waveAt(elapsed, plan.pulseHz, urgency);
    var shimmer = 1 + 0.025 * urgency * Math.sin(elapsed * plan.pulseHz * Math.PI * 4);
    var brightness = clamp(plan.brightness * (0.56 + 0.44 * wave) * shimmer, 0, 1);
    var opacity = clamp(brightness * 1.06, 0, 1);
    var out = {
      active: true, mode: "cadence", source: plan.source || "tts", emotion: plan.emotion,
      t: +elapsed.toFixed(3), urgency: +urgency.toFixed(4),
      pulseHz: +plan.pulseHz.toFixed(3), brightness: +brightness.toFixed(4),
      opacity: +opacity.toFixed(4), wave: +wave.toFixed(4),
      hue: Math.round(plan.hue), hue2: Math.round(plan.hue2), sat: plan.saturation,
      scale: +(0.96 + 0.06 * urgency + 0.045 * wave).toFixed(4),
      level: +wave.toFixed(4), onsetRate: 0, audioAttached: false,
      estDuration: plan.estDuration
    };
    if (extra) for (var k in extra) if (Object.prototype.hasOwnProperty.call(extra, k)) out[k] = extra[k];
    return out;
  }

  function inactiveState(prev) {
    prev = prev || {};
    return {
      active: false, mode: "idle", source: prev.source || "", emotion: prev.emotion || "calm",
      t: 0, urgency: 0, pulseHz: prev.pulseHz || 1, brightness: 0, opacity: 0, wave: 0,
      hue: prev.hue != null ? prev.hue : 196, hue2: prev.hue2 != null ? prev.hue2 : 232,
      sat: prev.sat || 86, scale: 1, level: 0, onsetRate: 0,
      audioAttached: !!prev.audioAttached, estDuration: prev.estDuration || 0
    };
  }

  function applyCss(el, state, opts) {
    if (!el || !el.style) return;
    opts = opts || {};
    var st = state || {};
    var on = !!st.active && (opts.ignoreEnabled || enabled());
    var b = on ? clamp(st.brightness, 0, 1) : 0;
    var op = on ? clamp(st.opacity, 0, 1) : 0;
    var hue = Number(st.hue); if (!isFinite(hue)) hue = 196;
    var hue2 = Number(st.hue2); if (!isFinite(hue2)) hue2 = (hue + 36) % 360;
    el.style.setProperty("--vl-hue", String(Math.round(hue)));
    el.style.setProperty("--vl-hue2", String(Math.round(hue2)));
    el.style.setProperty("--vl-b", b.toFixed(3));
    el.style.setProperty("--vl-op", op.toFixed(3));
    el.style.setProperty("--vl-alpha", (op * 0.46).toFixed(3));
    el.style.setProperty("--vl-pulse", clamp(st.wave, 0, 1).toFixed(3));
    el.style.setProperty("--vl-scale", clamp(st.scale || 1, 0.8, 1.2).toFixed(3));
    el.style.setProperty("--vl-hz", clamp(st.pulseHz || 1, 0.2, 5).toFixed(2));
    el.classList.toggle("vl-speaking", on);
  }

  /* 完整引擎：start 后逐帧发 state，stop 后发一次 inactive。
     audioEl 提供且 mode!=='cadence' 时优先用 Web Audio 读真实音量/起音密度，失败退回文本节奏。 */
  function createEngine(options) {
    options = options || {};
    var audioEl = options.audioEl || null;
    var onState = typeof options.onState === "function" ? options.onState : function () {};
    var minInterval = Number(options.minInterval) > 0 ? Number(options.minInterval) : 40;
    var now = function () {
      return (root && root.performance && root.performance.now) ? root.performance.now() : Date.now();
    };
    // K659：原来用 requestAnimationFrame 采样，但 Electron 主窗被别的窗口盖住（遮挡）时
    // Chromium 会把 rAF 压到几帧每秒，频谱和鼓点全漏拍；改用 25ms 定时器逐拍采样，
    // 配合主窗 backgroundThrottling:false，被遮挡时也能稳定分析。视觉仍由 CSS 动画驱动。
    var setInt = (root && root.setInterval) ? root.setInterval.bind(root) : setInterval;
    var clearInt = (root && root.clearInterval) ? root.clearInterval.bind(root) : clearInterval;

    var active = false, mode = "idle", source = "", emotion = "calm", plan = null;
    var startTs = 0, lastTs = 0, lastEmitTs = -1e9, timerId = 0, stopTimer = 0;
    var analyser = null, audioCtx = null, sourceNode = null, audioAttached = false;
    var timeBuf = null, freqBuf = null;
    var envSlow = 0, normFast = 0, prevNormFast = 0, onsetTimes = [], lastOnsetTs = -999, lastSampleTs = 0;
    var levelS = 0, pulseS = 1, brightS = 0.3, urgencyS = 0.3;
    var hueS = 196, hue2S = 232, scaleS = 1, opacityS = 0, waveS = 0;
    var onsetRateS = 0, elapsedS = 0;
    var lastState = inactiveState();

    function detachAnalyserOnly() {
      // 只断开分析支路，不拆 DeskPetPan 的播放通路；MediaElementSource 生命周期跟随 audioEl。
      try { if (sourceNode && analyser) sourceNode.disconnect(analyser); } catch (e) {}
      try { if (analyser) analyser.disconnect(); } catch (e) {}
      analyser = null; timeBuf = null; freqBuf = null; audioAttached = false;
    }

    function attachAudio() {
      if (!audioEl) return false;
      if (analyser && audioAttached) {
        try { if (audioCtx && audioCtx.state === "suspended") audioCtx.resume(); } catch (e) {}
        return true;
      }
      try {
        var rec = null;
        if (root && root.DeskPetPan && typeof root.DeskPetPan.attach === "function") {
          rec = root.DeskPetPan.attach(audioEl);
        }
        if (rec && rec.ctx && rec.source) {
          audioCtx = rec.ctx; sourceNode = rec.source;
        } else {
          var AC = root && (root.AudioContext || root.webkitAudioContext);
          if (!AC) return false;
          audioCtx = new AC();
          sourceNode = audioCtx.createMediaElementSource(audioEl);
          sourceNode.connect(audioCtx.destination);
        }
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        analyser.smoothingTimeConstant = 0.5;
        sourceNode.connect(analyser);
        timeBuf = new Uint8Array(analyser.fftSize);
        freqBuf = new Uint8Array(analyser.frequencyBinCount);
        audioAttached = true;
        try { if (audioCtx.state === "suspended") audioCtx.resume(); } catch (e) {}
        return true;
      } catch (e) {
        analyser = null; timeBuf = null; freqBuf = null; audioAttached = false;
        return false;
      }
    }

    function buildCadenceState(elapsed) {
      var urgency = plan.urgency;
      var wave = waveAt(elapsed, pulseS, urgency);
      var shimmer = 1 + 0.025 * urgency * Math.sin(elapsed * pulseS * Math.PI * 4);
      var target = clamp(plan.brightness * (0.56 + 0.44 * wave) * shimmer, 0, 1);
      return { target: target, wave: wave, urgency: urgency, onsetRate: 0 };
    }

    function buildAudioState(dt, elapsed) {
      analyser.getByteTimeDomainData(timeBuf);
      var sum = 0, len = timeBuf.length, i = 0;
      for (i = 0; i < len; i++) {
        var v = (timeBuf[i] - 128) / 128;
        sum += v * v;
      }
      var rms = Math.sqrt(sum / len);
      var norm = clamp(rms * 3.1, 0, 1);
      analyser.getByteFrequencyData(freqBuf);
      var fsum = 0, fnum = 0;
      for (i = 1; i < freqBuf.length; i++) {
        fsum += freqBuf[i];
        fnum += freqBuf[i] * i;
      }
      var centroid = fsum > 8 ? clamp((fnum / fsum) / (freqBuf.length * 0.55), 0, 1) : 0;
      var nowTs = now();
      var dtS = Math.max(0.01, (nowTs - lastSampleTs) / 1000);
      lastSampleTs = nowTs;
      // 先把 16ms 帧 RMS 做一点平滑，去掉纯音/人声周期在单帧里的相位毛刺；
      // 否则一个持续长音会被误判成连续起音，起音密度就不可信了。
      normFast += (norm - normFast) * (1 - Math.exp(-dtS / 0.045));
      var decay = Math.exp(-dtS / 0.26);
      // 起音 = 平滑后的包络出现一个明显的"上升沿"；触发后把慢包络顶到当前高度，
      // 否则一个持续长音会在慢包络追赶期间每隔一个不应期重复触发，把长音误判成急促。
      if (normFast > 0.08 && normFast > prevNormFast + 0.004
          && normFast > envSlow * 1.16 + 0.025 && (nowTs - lastOnsetTs) > 130) {
        lastOnsetTs = nowTs;
        onsetTimes.push(nowTs);
        envSlow = Math.max(envSlow, normFast * 0.96);
      }
      envSlow = envSlow * decay + normFast * (1 - decay);
      prevNormFast = normFast;
      while (onsetTimes.length && nowTs - onsetTimes[0] > 2600) onsetTimes.shift();
      var win = Math.max(0.75, Math.min(2.6, elapsed));
      var onsetRate = onsetTimes.length / win;
      onsetRateS = onsetRate;
      // 正常说话约 2.5~4 个/秒起音；短促催促进到 5+，长音慢句只有 1 个/秒左右
      var urgencyAudio = clamp((onsetRate - 1.3) / 2.5, 0, 1);
      var urgencyTarget = clamp(plan.urgency * 0.30 + urgencyAudio * 0.70, 0.02, 1);
      urgencyS += (urgencyTarget - urgencyS) * (1 - Math.exp(-dt / 0.36));
      var pulseTarget = clamp(0.55 + 2.75 * urgencyAudio + (plan.pulseHz - 0.55) * 0.15, 0.55, 3.3);
      pulseS += (pulseTarget - pulseS) * (1 - Math.exp(-dt / 0.30));

      var levelTau = norm > levelS ? lerp(0.18, 0.05, urgencyS) : lerp(0.36, 0.12, urgencyS);
      levelS += (norm - levelS) * (1 - Math.exp(-dt / levelTau));
      var wave = waveAt(elapsed, pulseS, urgencyS);
      var shimmer = 1 + (centroid - 0.45) * 0.07 * urgencyS;
      var baseTarget = clamp(0.22 + 0.60 * levelS + 0.16 * urgencyS, 0.20, 1);
      var target = clamp(baseTarget * (0.70 + 0.30 * wave) * shimmer, 0.16, 1);
      var hueTarget = plan.hue + (centroid - 0.4) * 22 * urgencyS;
      hueS = hueLerp(hueS, hueTarget, 1 - Math.exp(-dt / 0.45));
      hue2S = (hueS + 36) % 360;
      return { target: target, wave: wave, urgency: urgencyS, onsetRate: onsetRate };
    }

    function publish(force) {
      var ts = now();
      if (!force && lastEmitTs >= 0 && ts - lastEmitTs < minInterval) return;
      lastEmitTs = ts;
      try { onState(lastState); } catch (e) {}
    }

    function loop() {
      if (!active) return;
      var ts = now();
      var dt = (ts - lastTs) / 1000;
      if (!(dt > 0)) dt = 0.016;
      dt = Math.max(0.008, Math.min(0.12, dt));
      lastTs = ts;
      elapsedS = Math.max(0, (ts - startTs) / 1000);
      if (elapsedS > 180) { stop(); return; }

      var part;
      if (mode === "audio" && analyser) {
        part = buildAudioState(dt, elapsedS);
      } else {
        part = buildCadenceState(elapsedS);
      }
      var tauB = part.target > brightS ? lerp(0.11, 0.035, urgencyS) : lerp(0.24, 0.065, urgencyS);
      brightS += (part.target - brightS) * (1 - Math.exp(-dt / tauB));
      opacityS = clamp(brightS * 1.06, 0, 1);
      waveS = part.wave;
      scaleS = 0.96 + 0.06 * urgencyS + 0.045 * part.wave;
      if (mode !== "audio") {
        hueS = plan.hue; hue2S = plan.hue2;
      }
      lastState = {
        active: true, mode: mode, source: source, emotion: emotion,
        t: +elapsedS.toFixed(3), urgency: +urgencyS.toFixed(4),
        pulseHz: +pulseS.toFixed(3), brightness: +brightS.toFixed(4),
        opacity: +opacityS.toFixed(4), wave: +waveS.toFixed(4),
        hue: Math.round(hueS), hue2: Math.round(hue2S),
        sat: plan.saturation, scale: +scaleS.toFixed(4), level: +levelS.toFixed(4),
        onsetRate: +part.onsetRate.toFixed(2), audioAttached: !!audioAttached,
        estDuration: plan.estDuration
      };
      publish(false);
    }

    function stop() {
      if (stopTimer) { clearTimeout(stopTimer); stopTimer = 0; }
      if (timerId) { clearInt(timerId); timerId = 0; }
      var wasActive = active;
      active = false; mode = "idle";
      lastState = inactiveState(lastState);
      lastEmitTs = now();
      if (wasActive) { try { onState(lastState); } catch (e) {} }
    }

    function start(opts) {
      opts = opts || {};
      stop();
      emotion = normEmotion(opts.emotion);
      source = String(opts.source || "tts");
      var rate = Number(opts.rate); if (!(rate > 0.3)) rate = 1;
      plan = analyzeText(opts.text || "", { emotion: emotion, rate: rate, source: source });
      if (opts.mode === "cadence") {
        mode = "cadence";
      } else if (audioEl) {
        mode = attachAudio() ? "audio" : "cadence";
      } else {
        mode = "cadence";
      }
      active = true;
      startTs = now();
      lastTs = startTs;
      lastEmitTs = -1e9;
      elapsedS = 0;
      urgencyS = plan.urgency;
      pulseS = plan.pulseHz;
      brightS = mode === "audio" ? 0.24 : plan.brightness * 0.56;
      opacityS = 0;
      waveS = 0;
      scaleS = 0.96 + 0.06 * urgencyS;
      hueS = plan.hue;
      hue2S = plan.hue2;
      levelS = 0; envSlow = 0; normFast = 0; prevNormFast = 0; onsetTimes = []; lastOnsetTs = -999;
      lastSampleTs = startTs; onsetRateS = 0;
      var autoStop = opts.autoStop === true || (opts.autoStop !== false && mode === "cadence");
      if (autoStop) {
        var ms = Math.max(1500, plan.estDuration * 1000 + 1200);
        stopTimer = setTimeout(function () { if (active) stop(); }, ms);
      }
      lastState = {
        active: true, mode: mode, source: source, emotion: emotion, t: 0,
        urgency: +urgencyS.toFixed(4), pulseHz: +pulseS.toFixed(3),
        brightness: +brightS.toFixed(4), opacity: +opacityS.toFixed(4), wave: 0,
        hue: Math.round(hueS), hue2: Math.round(hue2S), sat: plan.saturation,
        scale: +scaleS.toFixed(4), level: 0, onsetRate: 0, audioAttached: !!audioAttached,
        estDuration: plan.estDuration
      };
      publish(true);
      if (timerId) { clearInt(timerId); timerId = 0; }
      timerId = setInt(loop, 25);
      return lastState;
    }

    function debug() {
      return {
        active: active, mode: mode, source: source, emotion: emotion,
        audioAttached: !!audioAttached,
        audioContext: audioCtx ? audioCtx.state : "",
        onsetRate: +onsetRateS.toFixed(2),
        state: lastState, plan: plan
      };
    }

    function detach() {
      stop();
      detachAnalyserOnly();
    }

    return { start: start, stop: stop, debug: debug, detach: detach };
  }

  /* ================= K659 随声灯光：环境声音乐/人声律动 =================
     麦克风/本地合成流 → AnalyserNode → 频谱分频 + 节拍跟踪 → 灯光状态帧。
     隐私口径：默认关、显式开启、只在本机内存分析、不录音不保存不上传、关闭即释放音轨。 */
  function r4(v) { return Math.round((Number(v) || 0) * 10000) / 10000; }
  function r3(v) { return Math.round((Number(v) || 0) * 1000) / 1000; }

  function bandsFromSpectrum(freqBytes, sampleRate, fftSize) {
    var sr = Number(sampleRate) > 0 ? Number(sampleRate) : 48000;
    var bins = freqBytes && freqBytes.length ? freqBytes.length : 0;
    var n = Number(fftSize) > 0 ? Number(fftSize) : Math.max(2, bins * 2);
    var bassSum = 0, bassN = 0, midSum = 0, midN = 0, trebSum = 0, trebN = 0;
    var weighted = 0, total = 0, logSum = 0, linSum = 0, fn = 0;
    for (var i = 1; i < bins; i++) {
      var hz = (i / n) * sr;
      if (hz < 40 || hz > 8000) continue;
      var v = clamp(freqBytes[i] / 255, 0, 1);
      total += v; weighted += v * hz;
      if (hz < 250) { bassSum += v; bassN++; }
      else if (hz < 2000) { midSum += v; midN++; }
      else { trebSum += v; trebN++; }
      logSum += Math.log(Math.max(v, 1e-4)); linSum += v; fn++;
    }
    var bary = fn ? linSum / fn : 0;
    return {
      bass: r4(bassN ? bassSum / bassN : 0),
      mid: r4(midN ? midSum / midN : 0),
      treble: r4(trebN ? trebSum / trebN : 0),
      centroid: r4(total > 1e-6 ? clamp((weighted / total) / 4000, 0, 1) : 0),
      flatness: r4(fn && bary > 1e-6 ? clamp(Math.exp(logSum / fn) / bary, 0, 1) : 0),
      total: r4(total)
    };
  }

  function ambientKindScore(f) {
    f = f || {};
    var level = clamp(f.level, 0, 1);
    if (level < 0.035) return -1;
    var bass = clamp(f.bass, 0, 1), mid = clamp(f.mid, 0, 1), treble = clamp(f.treble, 0, 1);
    var sum = bass + mid + treble;
    var bassRatio = sum > 1e-6 ? bass / sum : 0;
    var reg = clamp(f.regularity != null ? f.regularity : f.beatRegularity, 0, 1);
    var centroid = clamp(f.centroid, 0, 1);
    return r4((bassRatio - 0.40) * 2.4 + (reg - 0.35) * 0.45 + (bass - mid) * 1.5 + (0.30 - centroid) * 0.7);
  }

  function classifyAmbient(f) {
    f = f || {};
    if (clamp(f.level, 0, 1) < 0.035) return "silence";
    return ambientKindScore(f) >= 0.15 ? "music" : "voice";
  }

  function estimateTempo(times) {
    var ts = [];
    if (Array.isArray(times)) {
      for (var i = 0; i < times.length; i++) {
        var v = Number(times[i]);
        if (isFinite(v)) ts.push(v);
      }
    }
    ts.sort(function (a, b) { return a - b; });
    if (ts.length < 3) return { bpm: 0, regularity: 0, intervals: 0, median: 0 };
    var ivs = [];
    for (var j = 1; j < ts.length; j++) {
      var dt = ts[j] - ts[j - 1];
      if (dt >= 0.25 && dt <= 1.0) ivs.push(dt);
    }
    if (!ivs.length) return { bpm: 0, regularity: 0, intervals: 0, median: 0 };
    ivs.sort(function (a, b) { return a - b; });
    var med = ivs[Math.floor(ivs.length / 2)];
    var devs = ivs.map(function (x) { return Math.abs(x - med); }).sort(function (a, b) { return a - b; });
    var mad = devs[Math.floor(devs.length / 2)];
    var reg = clamp(1 - (mad / (med || 1)) * 2.2, 0, 1);
    return { bpm: Math.round(clamp(60 / med, 40, 200)), regularity: r4(reg), intervals: ivs.length, median: r4(med) };
  }

  function frameFromAmbient(f, opts) {
    f = f || {}; opts = opts || {};
    var level = clamp(f.level, 0, 1), bass = clamp(f.bass, 0, 1), mid = clamp(f.mid, 0, 1), treble = clamp(f.treble, 0, 1);
    var centroid = clamp(f.centroid, 0, 1), t = Math.max(0, Number(opts.t) || 0);
    var source = String(opts.source || f.source || "mic");
    var kind = String(f.kind || classifyAmbient(f));
    if (kind !== "music" && kind !== "voice") kind = "silence";
    // 静音判定交给调用方的持续静音计时（engine 有 0.55s 保持），这里不再按单帧电平二次掐断
    if (kind === "silence") {
      return {
        active: false, listening: true, mode: "ambient", source: source, ambientKind: "silence",
        t: r3(t), urgency: 0, pulseHz: 0.8, brightness: 0, opacity: 0, wave: 0,
        hue: 196, hue2: 228, sat: 84, scale: 1, level: r4(level), bass: r4(bass), mid: r4(mid),
        treble: r4(treble), centroid: r4(centroid), bpm: Math.round(Number(f.bpm) || 0),
        beat: 0, regularity: r4(f.regularity || 0), onsetRate: 0, audioAttached: true
      };
    }
    var beatEnv = clamp(f.beatEnv, 0, 1);
    var reg = clamp(f.regularity, 0, 1);
    if (kind === "music") {
      // K659：只有真的测到节拍才对外报 BPM；还没测出来时内部先用 100 BPM 兜底算脉动/色相，
      // 但不许对外显示编造的 96 BPM（否则界面会闪一下假数字）。
      var bpmKnown = Number(f.bpm) > 0;
      var bpmRef = clamp(bpmKnown ? Number(f.bpm) : 100, 60, 180);
      var bpmOut = bpmKnown ? Math.round(bpmRef) : 0;
      var pulseM = clamp(bpmRef / 60, 0.9, 2.8);
      var energy = clamp(level * 0.55 + bass * 0.55 + treble * 0.12 + beatEnv * 0.18, 0, 1);
      var urgencyM = clamp(0.42 + 0.36 * energy + (bpmRef - 80) / 240, 0, 1);
      var brightM = clamp(0.30 + 0.52 * energy + 0.16 * beatEnv, 0, 1);
      var waveM = clamp(0.32 + 0.68 * beatEnv, 0, 1);
      var hueM = (276 + 46 * (centroid - 0.35) + (bpmRef - 100) * 0.35) % 360;
      if (hueM < 0) hueM += 360;
      var hue2M = (hueM + 42) % 360;
      return {
        active: true, listening: true, mode: "ambient", source: source, ambientKind: "music",
        t: r3(t), urgency: r4(urgencyM), pulseHz: r3(pulseM), brightness: r4(brightM),
        opacity: r4(clamp(brightM * 1.06, 0, 1)), wave: r4(waveM), hue: r4(hueM), hue2: r4(hue2M),
        sat: Math.round(88 + energy * 8), scale: r4(0.97 + 0.05 * urgencyM + 0.04 * beatEnv),
        level: r4(level), bass: r4(bass), mid: r4(mid), treble: r4(treble), centroid: r4(centroid),
        bpm: bpmOut, beat: r4(beatEnv), regularity: r4(reg), onsetRate: 0, audioAttached: true
      };
    }
    var urgencyV = clamp(0.18 + 0.55 * level + 0.35 * mid, 0.05, 0.92);
    var pulseV = lerp(0.8, 2.6, urgencyV);
    var waveV = clamp(0.35 + 0.65 * level, 0, 1);
    var brightV = clamp(lerp(0.34, 0.90, urgencyV) * (0.78 + 0.22 * clamp(level * 1.4, 0, 1)), 0, 1);
    var hueV = 188 + 28 * urgencyV;
    return {
      active: true, listening: true, mode: "ambient", source: source, ambientKind: "voice",
      t: r3(t), urgency: r4(urgencyV), pulseHz: r3(pulseV), brightness: r4(brightV),
      opacity: r4(clamp(brightV * 1.06, 0, 1)), wave: r4(waveV), hue: r4(hueV), hue2: r4((hueV + 32) % 360),
      sat: Math.round(84 + urgencyV * 10), scale: r4(0.97 + 0.04 * urgencyV + 0.03 * waveV),
      level: r4(level), bass: r4(bass), mid: r4(mid), treble: r4(treble), centroid: r4(centroid),
      bpm: Math.round(Number(f.bpm) || 0), beat: r4(beatEnv), regularity: r4(reg), onsetRate: 0, audioAttached: true
    };
  }

  function micErrorText(err) {
    var name = (err && err.name) || "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") return "麦克风权限没开：点一下浏览器或系统弹窗里的「允许」后再开随声灯光。";
    if (name === "NotFoundError" || name === "DevicesNotFoundError") return "没找到可用的麦克风，插好麦克风后再试。";
    if (name === "NotReadableError" || name === "TrackStartError") return "麦克风被别的程序占用了，先关掉占用它的程序再试。";
    if (name === "SecurityError") return "当前页面不允许用麦克风（需要本机地址或 https）。";
    if (name === "NotSupportedError") return "当前浏览器或页面不支持麦克风。";
    return "麦克风没开成，稍后再试一次。";
  }

  function requestMicStream(opts) {
    var md = root && root.navigator && root.navigator.mediaDevices;
    if (!md || typeof md.getUserMedia !== "function") {
      var e0 = new Error("mediaDevices.getUserMedia unavailable");
      e0.name = "NotSupportedError";
      return Promise.reject(e0);
    }
    var ideal = {
      audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: false, channelCount: 1 },
      video: false
    };
    var p;
    try { p = md.getUserMedia(ideal); } catch (e1) { return Promise.reject(e1); }
    if (p && typeof p.catch === "function") {
      return p.catch(function (err) {
        if (err && (err.name === "OverconstrainedError" || err.name === "TypeError")) {
          return md.getUserMedia({ audio: true, video: false });
        }
        throw err;
      });
    }
    return p;
  }

  function stopStream(stream) {
    try {
      if (stream && typeof stream.getTracks === "function") {
        stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      }
    } catch (e) {}
  }

  /* 环境声引擎：传入麦克风 MediaStream 或本地合成流，逐帧回调灯光状态。 */
  function createAmbientEngine(options) {
    options = options || {};
    var stream = options.stream || null;
    var source = String(options.source || "mic");
    var onState = typeof options.onState === "function" ? options.onState : function () {};
    var minInterval = Number(options.minInterval) > 0 ? Number(options.minInterval) : 45;
    var now = function () {
      return (root && root.performance && root.performance.now) ? root.performance.now() : Date.now();
    };
    var setInt = (root && root.setInterval) ? root.setInterval.bind(root) : setInterval;
    var clearInt = (root && root.clearInterval) ? root.clearInterval.bind(root) : clearInterval;

    var listening = false, timerId = 0, lastEmitTs = -1e9, startTs = 0, lastTs = 0, elapsed = 0;
    var audioCtx = options.audioContext || null, ownedCtx = false;
    var srcNode = null, analyser = null, timeBuf = null, freqBuf = null, useFloat = false;
    var levelS = 0, bassS = 0, midS = 0, trebS = 0, centS = 0, silentS = 0;
    var beatEnvS = 0, beatAvg = 0, beatTimes = [], lastBeatTs = -1e9;
    var tempo = { bpm: 0, regularity: 0, intervals: 0, median: 0 };
    var kindScoreS = -0.4, brightS = 0, opacityS = 0, waveS = 0, urgencyS = 0, pulseS = 1.4;
    var hueS = 196, hue2S = 228, scaleS = 1;
    var lastPublishedActive = null;
    var lastState = {
      active: false, listening: false, mode: "ambient", source: source, ambientKind: "silence",
      t: 0, urgency: 0, pulseHz: 0.8, brightness: 0, opacity: 0, wave: 0, hue: 196, hue2: 228,
      sat: 84, scale: 1, level: 0, bass: 0, mid: 0, treble: 0, centroid: 0, bpm: 0, beat: 0,
      regularity: 0, onsetRate: 0, audioAttached: false
    };

    function cleanupNodes() {
      try { if (analyser) analyser.disconnect(); } catch (e) {}
      try { if (srcNode) srcNode.disconnect(); } catch (e) {}
      analyser = null; srcNode = null; timeBuf = null; freqBuf = null; useFloat = false;
    }

    function attach() {
      if (analyser && srcNode) return true;
      if (!stream) return false;
      try {
        var AC = root && (root.AudioContext || root.webkitAudioContext);
        if (!audioCtx) { if (!AC) return false; audioCtx = new AC(); ownedCtx = true; }
        if (audioCtx.state === "suspended") { try { audioCtx.resume(); } catch (e) {} }
        srcNode = audioCtx.createMediaStreamSource(stream);
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 1024;
        analyser.smoothingTimeConstant = 0.55;
        srcNode.connect(analyser);
        useFloat = typeof analyser.getFloatTimeDomainData === "function";
        timeBuf = useFloat ? new Float32Array(analyser.fftSize) : new Uint8Array(analyser.fftSize);
        freqBuf = new Uint8Array(analyser.frequencyBinCount);
        return true;
      } catch (e) {
        cleanupNodes();
        return false;
      }
    }

    function buildState(dt) {
      var rms = 0, len = timeBuf.length, i;
      if (useFloat) {
        analyser.getFloatTimeDomainData(timeBuf);
        for (i = 0; i < len; i++) rms += timeBuf[i] * timeBuf[i];
      } else {
        analyser.getByteTimeDomainData(timeBuf);
        for (i = 0; i < len; i++) { var v = (timeBuf[i] - 128) / 128; rms += v * v; }
      }
      rms = Math.sqrt(rms / Math.max(1, len));
      var levelRaw = clamp(rms * 3.4, 0, 1);
      analyser.getByteFrequencyData(freqBuf);
      var bands = bandsFromSpectrum(freqBuf, audioCtx ? audioCtx.sampleRate : 48000, analyser.fftSize);
      var aFast = 1 - Math.exp(-dt / 0.11);
      levelS += (levelRaw - levelS) * aFast;
      bassS += (bands.bass - bassS) * aFast;
      midS += (bands.mid - midS) * aFast;
      trebS += (bands.treble - trebS) * aFast;
      centS += (bands.centroid - centS) * (1 - Math.exp(-dt / 0.35));
      if (levelS < 0.03) silentS += dt; else silentS = 0;

      var rawBandE = bands.bass * 0.75 + bands.mid * 0.25;
      beatAvg += (rawBandE - beatAvg) * (1 - Math.exp(-dt / 0.30));
      var nowTs = now();
      var isBeat = false;
      // 只把低音明显占优的打击点计入节拍，避免人声音节被误当鼓点
      if (levelRaw >= 0.035 && bands.bass >= 0.06 && bands.bass >= bands.mid * 1.15
          && rawBandE > 0.055 && rawBandE > beatAvg * 1.28 + 0.025 && (nowTs - lastBeatTs) > 220) {
        isBeat = true;
        lastBeatTs = nowTs;
        beatTimes.push(nowTs / 1000);
        while (beatTimes.length > 8) beatTimes.shift();
        if (beatTimes.length >= 3) {
          var tmp = estimateTempo(beatTimes);
          if (tmp.bpm > 0) tempo = tmp;
        }
      }
      beatEnvS = isBeat ? 1 : beatEnvS * Math.exp(-dt / 0.18);

      if (lastBeatTs > 0 && (nowTs - lastBeatTs) > 2500) {
        beatTimes = [];
        tempo = { bpm: 0, regularity: 0, intervals: 0, median: 0 };
      }
      var rawScore = ambientKindScore({
        level: levelS, bass: bassS, mid: midS, treble: trebS, centroid: centS, regularity: tempo.regularity
      });
      kindScoreS += (rawScore - kindScoreS) * (1 - Math.exp(-dt / 0.30));
      var kind = silentS > 0.55 ? "silence" : (kindScoreS >= 0.15 ? "music" : "voice");

      var fr = frameFromAmbient({
        level: levelS, bass: bassS, mid: midS, treble: trebS, centroid: centS,
        kind: kind, bpm: tempo.bpm || 0, regularity: tempo.regularity || 0, beatEnv: beatEnvS
      }, { t: elapsed, source: source });

      if (fr.active) {
        var tauB = fr.brightness > brightS ? 0.055 : 0.16;
        brightS += (fr.brightness - brightS) * (1 - Math.exp(-dt / tauB));
        opacityS = clamp(brightS * 1.06, 0, 1);
        hueS = hueLerp(hueS, fr.hue, 1 - Math.exp(-dt / 0.28));
        hue2S = (hueS + (fr.ambientKind === "music" ? 42 : 32)) % 360;
        urgencyS += (fr.urgency - urgencyS) * (1 - Math.exp(-dt / 0.25));
        pulseS += (fr.pulseHz - pulseS) * (1 - Math.exp(-dt / 0.28));
        scaleS += (fr.scale - scaleS) * (1 - Math.exp(-dt / 0.12));
        waveS = fr.wave;
        lastState = {
          active: true, listening: true, mode: "ambient", source: source, ambientKind: fr.ambientKind,
          t: r3(elapsed), urgency: r4(urgencyS), pulseHz: r3(pulseS), brightness: r4(brightS),
          opacity: r4(opacityS), wave: r4(waveS), hue: Math.round(hueS), hue2: Math.round(hue2S),
          sat: fr.sat, scale: r4(scaleS), level: r4(levelS), bass: r4(bassS), mid: r4(midS),
          treble: r4(trebS), centroid: r4(centS), bpm: fr.bpm, beat: r4(beatEnvS),
          regularity: r4(tempo.regularity || 0), onsetRate: 0, audioAttached: true
        };
      } else {
        brightS *= Math.exp(-dt / 0.22);
        lastState = {
          active: false, listening: true, mode: "ambient", source: source, ambientKind: "silence",
          t: r3(elapsed), urgency: 0, pulseHz: 0.8, brightness: 0, opacity: 0, wave: 0,
          hue: Math.round(hueS || 196), hue2: Math.round((hueS || 196) + 32), sat: 84, scale: 1,
          level: r4(levelS), bass: r4(bassS), mid: r4(midS), treble: r4(trebS), centroid: r4(centS),
          bpm: tempo.bpm || 0, beat: 0, regularity: r4(tempo.regularity || 0),
          onsetRate: 0, audioAttached: true
        };
      }
    }

    function loop() {
      if (!listening) return;
      var ts = now();
      var dt = (ts - lastTs) / 1000;
      if (!(dt > 0)) dt = 0.016;
      dt = clamp(dt, 0.008, 0.12);
      lastTs = ts;
      elapsed = Math.max(0, (ts - startTs) / 1000);
      try { buildState(dt); } catch (e) {}
      var activeChanged = lastPublishedActive !== lastState.active;
      if (activeChanged || ts - lastEmitTs >= minInterval) {
        lastEmitTs = ts; lastPublishedActive = lastState.active;
        try { onState(lastState); } catch (e2) {}
      }
    }

    function stop(silent) {
      if (timerId) { clearInt(timerId); timerId = 0; }
      var was = listening;
      listening = false;
      cleanupNodes();
      lastPublishedActive = null;
      lastState = {
        active: false, listening: false, mode: "ambient", source: source, ambientKind: "silence",
        t: 0, urgency: 0, pulseHz: 0.8, brightness: 0, opacity: 0, wave: 0, hue: 196, hue2: 228,
        sat: 84, scale: 1, level: 0, bass: 0, mid: 0, treble: 0, centroid: 0, bpm: 0, beat: 0,
        regularity: 0, onsetRate: 0, audioAttached: false
      };
      if (was && !silent) { try { onState(lastState); } catch (e) {} }
    }

    function start() {
      if (listening) stop(true);
      if (!attach()) return false;
      listening = true;
      startTs = now(); lastTs = startTs; elapsed = 0; lastEmitTs = -1e9; lastPublishedActive = null;
      levelS = 0; bassS = 0; midS = 0; trebS = 0; centS = 0; silentS = 1;
      beatEnvS = 0; beatAvg = 0; beatTimes = []; lastBeatTs = -1e9;
      tempo = { bpm: 0, regularity: 0, intervals: 0, median: 0 };
      kindScoreS = -0.4; brightS = 0; opacityS = 0; waveS = 0; urgencyS = 0; pulseS = 1.4;
      hueS = 196; hue2S = 228; scaleS = 1;
      lastState = {
        active: false, listening: true, mode: "ambient", source: source, ambientKind: "silence",
        t: 0, urgency: 0, pulseHz: 0.8, brightness: 0, opacity: 0, wave: 0, hue: 196, hue2: 228,
        sat: 84, scale: 1, level: 0, bass: 0, mid: 0, treble: 0, centroid: 0, bpm: 0, beat: 0,
        regularity: 0, onsetRate: 0, audioAttached: true
      };
      try { onState(lastState); } catch (e) {}
      if (timerId) { clearInt(timerId); timerId = 0; }
      timerId = setInt(loop, 25);
      return true;
    }

    function dispose() {
      stop(true);
      if (ownedCtx && audioCtx) { try { audioCtx.close(); } catch (e) {} }
      audioCtx = null; ownedCtx = false;
    }

    function debug() {
      return {
        listening: listening, source: source, audioContext: audioCtx ? audioCtx.state : "",
        kind: lastState ? lastState.ambientKind : "silence",
        bpm: lastState ? lastState.bpm : 0, state: lastState
      };
    }

    return { start: start, stop: stop, dispose: dispose, debug: debug };
  }

  /* 本地演示流：只进 MediaStreamDestination，不接扬声器、不出声，供预览页和自动化验收用。 */
  function createDemoStream(kind, opts) {
    opts = opts || {};
    kind = kind === "voice" ? "voice" : "beat";
    var AC = root && (root.AudioContext || root.webkitAudioContext);
    if (!AC) return null;
    var ctx = new AC();
    var dest = ctx.createMediaStreamDestination();
    var master = ctx.createGain();
    master.gain.value = 1.35;
    master.connect(dest);
    var stopped = false, timer = 0, step = 0;
    var nextTime = (ctx.currentTime || 0) + 0.08;
    var bpm = Number(opts.bpm) > 0 ? Number(opts.bpm) : (kind === "beat" ? 120 : 0);
    var noiseBuf = null;

    function noise() {
      if (noiseBuf) return noiseBuf;
      var len = Math.floor(ctx.sampleRate * 0.12);
      var buf = ctx.createBuffer(1, len, ctx.sampleRate);
      var data = buf.getChannelData(0);
      for (var i = 0; i < len; i++) data[i] = Math.random() * 2 - 1;
      noiseBuf = buf;
      return buf;
    }
    function kick(t, amp) {
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "sine";
      o.frequency.setValueAtTime(112, t);
      o.frequency.exponentialRampToValueAtTime(46, t + 0.11);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(amp || 0.95, t + 0.008);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.24);
      o.connect(g); g.connect(master); o.start(t); o.stop(t + 0.27);
    }
    function hat(t, amp) {
      var s = ctx.createBufferSource();
      s.buffer = noise();
      var hp = ctx.createBiquadFilter();
      hp.type = "highpass"; hp.frequency.value = 6500;
      var g = ctx.createGain();
      g.gain.setValueAtTime(amp || 0.12, t);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.045);
      s.connect(hp); hp.connect(g); g.connect(master); s.start(t); s.stop(t + 0.06);
    }
    function bassNote(t, dur, freq, amp) {
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "sine"; o.frequency.value = freq || 82;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(amp || 0.26, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(g); g.connect(master); o.start(t); o.stop(t + dur + 0.03);
    }
    function voiceSyllable(t, dur, freq, amp) {
      var o = ctx.createOscillator(), g = ctx.createGain(), bp = ctx.createBiquadFilter();
      o.type = "sawtooth";
      o.frequency.setValueAtTime(freq || 185, t);
      o.frequency.linearRampToValueAtTime((freq || 185) * 1.05, t + dur);
      bp.type = "bandpass"; bp.frequency.value = 680; bp.Q.value = 1.1;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(amp || 0.55, t + 0.025);
      g.gain.setValueAtTime(amp || 0.55, t + Math.max(0.03, dur - 0.05));
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(bp); bp.connect(g); g.connect(master); o.start(t); o.stop(t + dur + 0.02);
    }
    var voicePattern = [1, 1, 0.55, 0, 1, 1, 0, 1, 0, 0, 1, 1, 0.55, 0, 0, 1, 0.8, 1, 0, 0, 0.9, 1, 0.8, 0.55];

    function scheduleUntil(until) {
      var guard = 0;
      if (kind === "beat") {
        var stepDur = 60 / bpm / 2;
        while (nextTime < until && guard++ < 256) {
          var s = step % 8;
          if (s % 2 === 0) {
            kick(nextTime, 0.95);
            if (s % 4 === 0) bassNote(nextTime, 0.42, s === 0 ? 82 : 110, 0.26);
          }
          if (s % 2 === 1) hat(nextTime, 0.16);
          nextTime += stepDur;
          step++;
        }
      } else {
        var stepV = 0.155;
        while (nextTime < until && guard++ < 256) {
          var p = voicePattern[step % voicePattern.length];
          if (p > 0) voiceSyllable(nextTime, 0.13 + (step % 3) * 0.015, 175 + (step % 4) * 22, 0.50 * p);
          nextTime += stepV;
          step++;
        }
      }
    }
    function pump() {
      if (stopped) return;
      // 1.2s 前瞻排程：即使无头浏览器/后台页把定时器节流到 1s，合成流也不会断档
      try { scheduleUntil(ctx.currentTime + 1.2); } catch (e) {}
    }
    function stop() {
      if (stopped) return;
      stopped = true;
      if (timer) { clearInterval(timer); timer = 0; }
      stopStream(dest.stream);
      try { if (ctx.state !== "closed") ctx.close(); } catch (e) {}
    }
    try {
      if (ctx.state === "suspended") {
        var pr = ctx.resume();
        if (pr && typeof pr.catch === "function") pr.catch(function () {});
      }
      pump();
      timer = setInterval(pump, 100);
    } catch (e) {}
    return { stream: dest.stream, ctx: ctx, kind: kind, bpm: bpm, stop: stop };
  }

  return {
    STORAGE_KEY: STORAGE_KEY,
    AMBIENT_STORAGE_KEY: AMBIENT_STORAGE_KEY,
    AMBIENT_STATE_KEY_MAIN: AMBIENT_STATE_KEY_MAIN,
    AMBIENT_STATE_KEY_MINI_CHAT: AMBIENT_STATE_KEY_MINI_CHAT,
    enabled: enabled, setEnabled: setEnabled,
    ambientEnabled: ambientEnabled, setAmbientEnabled: setAmbientEnabled,
    analyzeText: analyzeText, waveAt: waveAt, frameFromPlan: frameFromPlan,
    inactiveState: inactiveState, applyCss: applyCss, createEngine: createEngine,
    bandsFromSpectrum: bandsFromSpectrum, ambientKindScore: ambientKindScore,
    classifyAmbient: classifyAmbient, estimateTempo: estimateTempo,
    frameFromAmbient: frameFromAmbient, createAmbientEngine: createAmbientEngine,
    createDemoStream: createDemoStream, requestMicStream: requestMicStream,
    stopStream: stopStream, micErrorText: micErrorText,
    emotionHues: EMOTION_HUES, emotionUrgency: EMOTION_URGENCY
  };
});