/* I-8 声音方位（2026-12-17）
   窗口在屏幕左边，声音略偏左声道；在右边，略偏右；居中就不偏。
   只用 Web Audio 的 StereoPannerNode 做很轻的 ±0.55 声像，不改音量、不读任何内容。
   一旦某个 <audio>/<video> 被接进这里，它的声音就只从这里出；失败时安静退回原样。 */
(function () {
  var MAX_PAN = 0.55;
  var nodes = [];
  var edges = [];

  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

  function panFor(x, width, screenWidth, screenLeft) {
    screenWidth = Number(screenWidth) || 0;
    if (!(screenWidth > 400)) return 0;
    x = Number(x) || 0;
    width = Number(width) || 0;
    screenLeft = Number(screenLeft) || 0;
    var center = x + width / 2;
    var half = screenWidth / 2;
    var rel = clamp((center - (screenLeft + half)) / half, -1, 1);
    // 只有离中线比较远时才明显；窗口居中或小幅拖动的变化几乎听不出来
    rel = Math.sign(rel) * Math.pow(Math.abs(rel), 1.35);
    return Math.round(rel * MAX_PAN * 100) / 100;
  }

  function currentPan() {
    try {
      var sc = window.screen || {};
      var sw = Number(sc.availWidth || sc.width) || 0;
      var sl = Number(sc.availLeft);
      if (!isFinite(sl)) sl = 0;
      var ww = Number(window.outerWidth) || Number(window.innerWidth) || 0;
      var sx = Number(window.screenX);
      if (!isFinite(sx)) sx = Number(window.screenLeft) || 0;
      return panFor(sx, ww, sw, sl);
    } catch (e) { return 0; }
  }

  function newCtx() {
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      return AC ? new AC() : null;
    } catch (e) { return null; }
  }

  function attach(el) {
    if (!el) return null;
    for (var i = 0; i < edges.length; i++) {
      if (edges[i].el === el) return edges[i];
    }
    var ctx = newCtx();
    if (!ctx) return null;
    try {
      var src = ctx.createMediaElementSource(el);
      var panner = ctx.createStereoPanner ? ctx.createStereoPanner() : null;
      if (panner) {
        panner.pan.value = currentPan();
        src.connect(panner);
        panner.connect(ctx.destination);
      } else {
        src.connect(ctx.destination);
      }
      var rec = {
        el: el, ctx: ctx, source: src, panner: panner,
        connect: function (node) { try { (panner || src).connect(node); } catch (e) {} },
        disconnect: function (node) { try { (panner || src).disconnect(node); } catch (e) {} },
      };
      edges.push(rec);
      nodes.push(rec);
      try {
        if (ctx.state === "suspended") ctx.resume();
      } catch (e) {}
      return rec;
    } catch (e) {
      try { ctx.close(); } catch (e2) {}
      return null;
    }
  }

  function apply(el) {
    var rec = attach(el);
    if (!rec) return null;
    try {
      var pan = currentPan();
      if (rec.panner) {
        if (rec.panner.pan.setTargetAtTime) {
          rec.panner.pan.setTargetAtTime(pan, rec.ctx.currentTime, 0.04);
        } else {
          rec.panner.pan.value = pan;
        }
      }
      if (rec.ctx.state === "suspended") { try { rec.ctx.resume(); } catch (e) {} }
    } catch (e) {}
    return rec;
  }

  function play(el) {
    apply(el);
    if (!el || typeof el.play !== "function") return null;
    try { return el.play(); } catch (e) { return null; }
  }

  function updateAll() {
    for (var i = 0; i < nodes.length; i++) {
      var rec = nodes[i];
      if (!rec || !rec.panner) continue;
      try {
        var pan = currentPan();
        if (rec.panner.pan.setTargetAtTime) rec.panner.pan.setTargetAtTime(pan, rec.ctx.currentTime, 0.08);
        else rec.panner.pan.value = pan;
      } catch (e) {}
    }
  }

  window.addEventListener("resize", updateAll);
  window.addEventListener("focus", updateAll);

  window.DeskPetPan = {
    panFor: panFor,
    currentPan: currentPan,
    attach: attach,
    apply: apply,
    play: play,
    updateAll: updateAll,
    debug: function () {
      return { pan: currentPan(), attached: nodes.length };
    },
  };
})();