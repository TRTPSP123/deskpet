/* 轻音效：只用 Web Audio 现算波形，不加载音频文件。
   音量压得很低（约为系统音量的 2% 幅度），只给"动作"配声，不给悬停配声。
   静音：Ctrl/Cmd + M，或 localStorage.setItem('deskpet.sfx','off')。 */
(function () {
  var AC = null, on = true;
  try { on = localStorage.getItem('deskpet.sfx') !== 'off'; } catch (e) {}

  function ctx() {
    if (!AC) {
      var C = window.AudioContext || window.webkitAudioContext;
      if (!C) return null;
      try { AC = new C(); } catch (e) { AC = null; }
    }
    return AC;
  }
  function unlock() {
    var a = ctx();
    if (a && a.state === 'suspended') { try { a.resume(); } catch (e) {} }
  }
  document.addEventListener('pointerdown', unlock, true);
  document.addEventListener('keydown', unlock, true);

  function tone(f1, f2, dur, vol, type) {
    if (!on) return;
    var a = ctx(); if (!a) return;
    var t = a.currentTime;
    var o = a.createOscillator(), g = a.createGain();
    o.type = type || 'triangle';
    o.frequency.setValueAtTime(f1, t);
    o.frequency.exponentialRampToValueAtTime(Math.max(60, f2), t + dur);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol, t + 0.005);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); g.connect(a.destination);
    o.start(t); o.stop(t + dur + 0.02);
  }
  function noise(dur, vol, freq) {
    if (!on) return;
    var a = ctx(); if (!a) return;
    var n = Math.max(64, Math.floor(a.sampleRate * dur));
    var buf = a.createBuffer(1, n, a.sampleRate), d = buf.getChannelData(0);
    for (var i = 0; i < n; i++) {
      var k = 1 - i / n;
      d[i] = (Math.random() * 2 - 1) * k * k;
    }
    var src = a.createBufferSource(); src.buffer = buf;
    var f = a.createBiquadFilter(); f.type = 'bandpass';
    f.frequency.value = freq || 2200; f.Q.value = 0.9;
    var g = a.createGain(); g.gain.value = vol;
    src.connect(f); f.connect(g); g.connect(a.destination);
    src.start();
  }

  var SFX = {
    /* 木头/鼠标：一声很短的下沉音 */
    tap: function () { tone(820, 560, 0.045, 0.024, 'triangle'); },
    /* 纸页：短噪声，带一点高频 */
    paper: function () { noise(0.18, 0.014, 2500); },
    /* 节点：几乎听不见的一"嗒" */
    node: function () { tone(1240, 1180, 0.028, 0.011, 'sine'); },
    set: function (v) {
      on = !!v;
      try { localStorage.setItem('deskpet.sfx', on ? 'on' : 'off'); } catch (e) {}
    },
    get on() { return on; }
  };
  window.SFX = SFX;

  /* 全局委托：只在"像按钮/卡片"的地方响，输入框和画布不响 */
  document.addEventListener('pointerdown', function (e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('input, textarea, select, #q, #cv, #axis, .no-sfx')) return;
    var hit = t.closest('button, .tab, .vw, #legend .row, .item, .card, .tlrow, .icon-btn, .pill, [data-tap]');
    if (!hit) return;
    if (hit.closest('[data-paper], .pf, #diaryClose, #prevBtn, #nextBtn')) SFX.paper();
    else SFX.tap();
  }, true);

  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && (e.key === 'm' || e.key === 'M')) {
      SFX.set(!on);
      if (window.console) console.log('[sfx]', on ? 'on' : 'off');
    }
  });
})();
