/* 魔法阵 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：5 层同心符文环 + 八芒/十二芒/六芒星几何叠层 + 环间能量网格；
 *       71 个记忆光点精确落在各环节点上（重要记忆自动落内环）；
 *       符文环正反向缓转、能量光点沿环公转、中心星爆放射。
 * 要求：不使用任何雷达/扇形扫描动画。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'arcane-circle',
    label: '魔法阵',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var R = Math.min(availW * 0.48, M * 0.40);
      if (R < M * 0.16) R = M * 0.16;
      return { M: M, R: R };
    },

    // 5 层环，节点数合计 71（与演示事件数一致）；重要记忆落内环
    _rings: function () {
      return [
        { rf: 0.24, n: 8,  dir:  1, spd: 0.20, col: '#ffcf6b', tick: 16 },
        { rf: 0.42, n: 12, dir: -1, spd: 0.14, col: '#c58bff', tick: 24 },
        { rf: 0.60, n: 16, dir:  1, spd: 0.10, col: '#8fa8ff', tick: 32 },
        { rf: 0.78, n: 20, dir: -1, spd: 0.07, col: '#5fe0ff', tick: 40 },
        { rf: 0.95, n: 15, dir:  1, spd: 0.045, col: '#ff8ad0', tick: 48 }
      ];
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var rings = this._rings();
      var reveal = api.reveal == null ? 1 : api.reveal;
      // 按重要度降序：最重要的记忆进入内环
      var order = [];
      for (var z = 0; z < n; z++) order.push(z);
      order.sort(function (a, b) { return (evs[b].sal || 0) - (evs[a].sal || 0); });

      var out = [], states = [], oi = 0;
      for (var ri = 0; ri < rings.length; ri++) {
        var rg = rings[ri];
        var spin = api.time * rg.spd * rg.dir + api.spin * rg.dir * 0.28;
        states.push({ r: rg.rf * geo.R, spin: spin, col: rg.col, tick: rg.tick, n: rg.n, dir: rg.dir, spd: rg.spd });
        for (var k = 0; k < rg.n && oi < order.length; k++, oi++) {
          var idx = order[oi], e = evs[idx];
          var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
          if (t <= 0) continue;
          var ang = spin + (k / rg.n) * TAU;
          var wob = Math.sin(ang * 3 + ri) * geo.M * 0.006;
          var P = api.proj({ x: Math.cos(ang) * rg.rf * geo.R, y: Math.sin(ang) * rg.rf * geo.R, z: wob });
          var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
          var sal = e.sal || 0.5;
          out.push({
            i: idx, x: P.x, y: P.y, depth: depth,
            r: Math.max(1.1, (1.4 + sal * 3.2) * (0.72 + depth * 0.36)) * t,
            tag: e.tag, color: api.tagColor[e.tag] || '#9ecbff',
            ring: ri, ang: ang, t: t, sal: sal
          });
        }
      }
      // 事件多于 71 时，额外事件贴最外环
      var extraSpin = api.time * 0.02;
      while (oi < order.length) {
        var idx2 = order[oi], e2 = evs[idx2];
        var t2 = e2.t == null ? 1 : clamp((reveal - e2.t) / 0.12, 0, 1);
        if (t2 > 0) {
          var a2 = extraSpin + (oi % 30) / 30 * TAU;
          var P2 = api.proj({ x: Math.cos(a2) * geo.R * 1.03, y: Math.sin(a2) * geo.R * 1.03, z: 0 });
          out.push({ i: idx2, x: P2.x, y: P2.y, depth: clamp(P2.depth == null ? 0.5 : P2.depth, 0, 1),
            r: 1.6 * t2, tag: e2.tag, color: api.tagColor[e2.tag] || '#9ecbff', ring: 99, ang: a2, t: t2, sal: e2.sal || 0.5 });
        }
        oi++;
      }
      this._frame = { geo: geo, states: states };
      return out;
    },

    // 投影一圈环（x-y 平面）
    _ringPath: function (api, r, spin, samples) {
      var c = api.ctx, first = true;
      for (var s = 0; s <= samples; s++) {
        var a = (s / samples) * TAU + spin;
        var P = api.proj({ x: Math.cos(a) * r, y: Math.sin(a) * r, z: 0 });
        if (first) { c.moveTo(P.x, P.y); first = false; }
        else c.lineTo(P.x, P.y);
      }
    },
    // 星形：n 个顶点交替内外半径
    _starPath: function (api, rOut, rIn, points, spin) {
      var c = api.ctx;
      for (var s = 0; s <= points * 2; s++) {
        var a = (s / (points * 2)) * TAU + spin;
        var r = (s % 2 === 0) ? rOut : rIn;
        var P = api.proj({ x: Math.cos(a) * r, y: Math.sin(a) * r, z: 0 });
        if (s === 0) c.moveTo(P.x, P.y); else c.lineTo(P.x, P.y);
      }
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo, states = f.states;
      var R = geo.R;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round'; c.lineJoin = 'round';

      // 0) 中心放射线：核心 → 每个记忆节点（星爆感，非扫描）
      var cx = api.cx, cy = api.cy;
      for (var q0 = 0; q0 < points.length; q0++) {
        var p0 = points[q0];
        c.globalAlpha = (0.02 + p0.sal * 0.05) * p0.t;
        c.strokeStyle = p0.color; c.lineWidth = 0.6;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(p0.x, p0.y); c.stroke();
      }

      // 1) 魔法阵同心环：宽底 + 细亮线 + 符文刻度
      for (var ri = 0; ri < states.length; ri++) {
        var st = states[ri];
        c.strokeStyle = st.col;
        c.globalAlpha = 0.05; c.lineWidth = 6;
        c.beginPath(); this._ringPath(api, st.r, st.spin, 100); c.stroke();
        c.globalAlpha = 0.22; c.lineWidth = 1.1;
        c.beginPath(); this._ringPath(api, st.r, st.spin, 100); c.stroke();
        // 符文刻度：径向短线
        c.globalAlpha = 0.16; c.lineWidth = 0.9;
        for (var tk = 0; tk < st.tick; tk++) {
          var ta = st.spin + tk / st.tick * TAU;
          var r1 = st.r * 0.955, r2 = st.r * (tk % 4 === 0 ? 1.04 : 1.0);
          var P1 = api.proj({ x: Math.cos(ta) * r1, y: Math.sin(ta) * r1, z: 0 });
          var P2 = api.proj({ x: Math.cos(ta) * r2, y: Math.sin(ta) * r2, z: 0 });
          c.beginPath(); c.moveTo(P1.x, P1.y); c.lineTo(P2.x, P2.y); c.stroke();
        }
      }

      // 2) 叠层星形几何：多层逆/顺交替缓转，构成复杂法阵
      var starSpin = api.time * 0.08 + api.spin * 0.2;
      // 内八芒星
      c.strokeStyle = '#9fc0ff'; c.globalAlpha = 0.28; c.lineWidth = 1.4;
      c.beginPath(); this._starPath(api, R * 0.52, R * 0.24, 8, starSpin); c.stroke();
      // 外十二芒星
      c.strokeStyle = '#c58bff'; c.globalAlpha = 0.22; c.lineWidth = 1.2;
      c.beginPath(); this._starPath(api, R * 0.92, R * 0.68, 12, -starSpin * 0.7); c.stroke();
      // 中六芒星：两个等边三角交错
      c.strokeStyle = '#5fe0ff'; c.globalAlpha = 0.22; c.lineWidth = 1.1;
      c.beginPath(); this._starPath(api, R * 0.72, R * 0.72, 3, starSpin * 0.5); c.stroke();
      c.beginPath(); this._starPath(api, R * 0.72, R * 0.72, 3, starSpin * 0.5 + Math.PI / 3); c.stroke();
      // 内六边形 + 外正方形，错位旋转
      c.strokeStyle = '#ffcf6b'; c.globalAlpha = 0.20; c.lineWidth = 1;
      c.beginPath(); this._starPath(api, R * 0.36, R * 0.36, 6, -starSpin * 0.6); c.stroke();
      c.strokeStyle = '#ff8ad0'; c.globalAlpha = 0.16; c.lineWidth = 1;
      c.beginPath(); this._starPath(api, R * 0.84, R * 0.84, 4, starSpin * 0.35 + Math.PI / 4); c.stroke();
      // 十六芒细放射：从内环向外的密集法阵射线
      c.strokeStyle = '#7fa8ff'; c.globalAlpha = 0.10; c.lineWidth = 0.8;
      for (var rx = 0; rx < 16; rx++) {
        var ra2 = starSpin * 0.3 + rx / 16 * TAU;
        var pA = api.proj({ x: Math.cos(ra2) * R * 0.26, y: Math.sin(ra2) * R * 0.26, z: 0 });
        var pB = api.proj({ x: Math.cos(ra2) * R * 0.95, y: Math.sin(ra2) * R * 0.95, z: 0 });
        c.beginPath(); c.moveTo(pA.x, pA.y); c.lineTo(pB.x, pB.y); c.stroke();
      }
      // 符文点：外环上均布的小亮点簇（法阵符文感）
      for (var rune = 0; rune < 32; rune++) {
        var runeA = -starSpin * 0.7 + rune / 32 * TAU;
        var pR = api.proj({ x: Math.cos(runeA) * R * 0.86, y: Math.sin(runeA) * R * 0.86, z: 0 });
        var pR2 = api.proj({ x: Math.cos(runeA + 0.02) * R * 0.90, y: Math.sin(runeA + 0.02) * R * 0.90, z: 0 });
        c.strokeStyle = '#c58bff'; c.globalAlpha = 0.25; c.lineWidth = 1.2;
        c.beginPath(); c.moveTo(pR.x, pR.y); c.lineTo(pR2.x, pR2.y); c.stroke();
      }

      // 3) 环间能量连线：相邻环的记忆节点相连，形成网格
      var byRing = {};
      for (var b = 0; b < points.length; b++) {
        var p = points[b]; (byRing[p.ring] || (byRing[p.ring] = [])).push(p);
      }
      for (var rr = 0; rr < states.length - 1; rr++) {
        var A = byRing[rr] || [], B = byRing[rr + 1] || [];
        if (!A.length || !B.length) continue;
        c.strokeStyle = states[rr].col; c.globalAlpha = 0.07; c.lineWidth = 0.7;
        for (var ai = 0; ai < A.length; ai++) {
          var a1 = A[ai];
          var b1 = B[Math.floor(ai / Math.max(1, A.length) * B.length) % B.length];
          c.beginPath(); c.moveTo(a1.x, a1.y); c.lineTo(b1.x, b1.y); c.stroke();
        }
      }

      // 4) 沿环流动的能量光点（绕环公转，非扫描）
      for (var fi = 0; fi < states.length; fi++) {
        var fs = states[fi];
        for (var en = 0; en < 3; en++) {
          var fa = fs.spin * 1.6 + (en / 3) * TAU + api.time * fs.dir * 0.5;
          var FP = api.proj({ x: Math.cos(fa) * fs.r, y: Math.sin(fa) * fs.r, z: 0 });
          api.glow(FP.x, FP.y, R * 0.022, fs.col, 0.22);
          c.globalAlpha = 0.7; c.fillStyle = '#fff';
          c.beginPath(); c.arc(FP.x, FP.y, 1.1, 0, TAU); c.fill();
        }
      }

      // 5) 记忆光点：柔光 + 色核 + 白芯 + 重要星十字芒（落在魔法阵节点上）
      for (var z = 0; z < points.length; z++) {
        var pt = points[z], col = pt.color, rad = pt.r, dp = pt.depth, t = pt.t;
        api.glow(pt.x, pt.y, rad * 3.4, col, (0.22 + dp * 0.3) * t);
        c.globalAlpha = clamp((0.7 + dp * 0.26) * t, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(pt.x, pt.y, Math.max(1, rad * 0.72), 0, TAU); c.fill();
        c.globalAlpha = clamp((0.9 + dp * 0.08) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(pt.x - rad * 0.12, pt.y - rad * 0.12, Math.max(0.5, rad * 0.24), 0, TAU); c.fill();
        if (pt.sal >= 0.62) {
          var len = rad * 2.4 * t;
          c.globalAlpha = 0.28 * t; c.strokeStyle = col; c.lineWidth = 0.8;
          c.beginPath();
          c.moveTo(pt.x - len, pt.y); c.lineTo(pt.x + len, pt.y);
          c.moveTo(pt.x, pt.y - len); c.lineTo(pt.x, pt.y + len);
          c.stroke();
        }
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
