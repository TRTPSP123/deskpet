/* 写实星系 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：倾斜的写实螺旋星系（参考仙女座）——中心明亮核球 + 两条主旋臂 +
 *       数千个密集光点组成的盘面与尘埃带，记忆点嵌在旋臂上。
 * 无扫描动画：整体缓慢自转、旋臂密度波流动、核球呼吸。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'real-galaxy',
    label: '写实星系',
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

    // 对数螺旋上的点：arm 旋臂编号，u∈[0,1] 半径位置，jitter 随机散布
    // 画在 x-y 平面（正视 pitch=0 得到正圆星系盘），z 仅作轻微厚度扰动
    _armPoint: function (geo, arm, u, jitter, spin) {
      var arms = 2;
      var base = arm / arms * TAU;
      var r = geo.R * (0.10 + 0.90 * u);
      var ang = base + Math.log(1 + u * 5) * 1.7 + spin + jitter.ang;
      var rr = r * (1 + jitter.rad * 0.30);
      return { x: Math.cos(ang) * rr, y: Math.sin(ang) * rr, z: jitter.y * geo.R * 0.05 * (1 - u * 0.5) };
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var reveal = api.reveal == null ? 1 : api.reveal;
      var spin = api.time * 0.035 + api.spin * 0.3;
      var out = [];
      for (var i = 0; i < n; i++) {
        var e = evs[i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        var arm = i % 2;
        // 事件按时间由内向外，加确定性散布
        var u = 0.12 + 0.82 * (e.t == null ? api.hash(i) : e.t);
        var jit = { ang: (api.hash(i * 7 + 1) - 0.5) * 0.5, rad: (api.hash(i * 11 + 2) - 0.5), y: (api.hash(i * 13 + 3) - 0.5) };
        var q = this._armPoint(geo, arm, u, jit, spin);
        var P = api.proj(q);
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var sal = e.sal || 0.5;
        out.push({
          i: i, x: P.x, y: P.y, depth: depth,
          r: Math.max(0.9, (0.9 + sal * 2.8) * (0.6 + depth * 0.5)) * t,
          color: api.tagColor[e.tag] || '#9ecbff', t: t, sal: sal, tag: e.tag, arm: arm
        });
      }
      this._frame = { geo: geo, spin: spin };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo, M = geo.M, R = geo.R;
      var spin = f.spin;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      var cx = api.cx, cy = api.cy;

      // 0) 盘面密集星尘：数千个微光点沿两条旋臂 + 盘面散布（写实星系质感）
      var dust = 4200;
      for (var d = 0; d < dust; d++) {
        var arm = d % 2;
        var u = Math.pow(api.hash(d * 3 + 1), 0.85);
        var inArm = api.hash(d * 5 + 2) < 0.78;
        var jit;
        if (inArm) {
          jit = { ang: (api.hash(d * 7 + 3) - 0.5) * 0.55, rad: (api.hash(d * 11 + 4) - 0.5), y: (api.hash(d * 13 + 5) - 0.5) };
        } else {
          jit = { ang: api.hash(d * 17 + 6) * TAU, rad: (api.hash(d * 19 + 7) - 0.5) * 2.2, y: (api.hash(d * 23 + 8) - 0.5) };
        }
        var q = inArm ? this._armPoint(geo, arm, u, jit, spin) : {
          x: Math.cos(jit.ang) * R * (0.1 + u * 0.9),
          y: Math.sin(jit.ang) * R * (0.1 + u * 0.9),
          z: jit.y * R * 0.04
        };
        var P = api.proj(q);
        var dp = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var warm = api.hash(d * 29 + 9) < 0.35;
        c.globalAlpha = (0.14 + dp * 0.34) * (inArm ? 1 : 0.7);
        c.fillStyle = warm ? '#ffd9b0' : '#cfe0ff';
        c.beginPath(); c.arc(P.x, P.y, 0.5 + dp * 0.9, 0, TAU); c.fill();
      }

      // 1) 两条旋臂的柔和光带（宽轨打底）
      for (var a = 0; a < 2; a++) {
        var prev = null;
        for (var s = 0; s <= 60; s++) {
          var u2 = s / 60;
          var q2 = this._armPoint(geo, a, u2, { ang: 0, rad: 0, y: 0 }, spin);
          var P2 = api.proj(q2);
          if (prev) {
            c.strokeStyle = '#8fb4ff'; c.globalAlpha = 0.035; c.lineWidth = 10;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P2.x, P2.y); c.stroke();
            c.strokeStyle = '#cddcff'; c.globalAlpha = 0.05; c.lineWidth = 2;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P2.x, P2.y); c.stroke();
          }
          prev = P2;
        }
      }

      // 2) 中心核球：多层辉光 + 呼吸
      var pulse = 1 + 0.06 * Math.sin(api.time * 1.2);
      api.glow(cx, cy, R * 0.30 * pulse, '#fff2d8', 0.22);
      api.glow(cx, cy, R * 0.16 * pulse, '#ffe9c0', 0.35);
      api.glow(cx, cy, R * 0.07 * pulse, '#ffffff', 0.55);

      // 3) 中心放射线（星爆）
      for (var r0 = 0; r0 < points.length; r0++) {
        var rp = points[r0];
        c.globalAlpha = (0.012 + rp.sal * 0.03) * rp.t;
        c.strokeStyle = rp.color; c.lineWidth = 0.5;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(rp.x, rp.y); c.stroke();
      }

      // 4) 记忆光点：柔光 + 色核 + 白芯 + 十字芒
      for (var z = 0; z < points.length; z++) {
        var pt = points[z], col = pt.color, rad = pt.r, dp = pt.depth, t = pt.t;
        api.glow(pt.x, pt.y, rad * 3.4, col, (0.22 + dp * 0.3) * t);
        c.globalAlpha = clamp((0.72 + dp * 0.26) * t, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(pt.x, pt.y, Math.max(0.9, rad * 0.72), 0, TAU); c.fill();
        c.globalAlpha = clamp((0.9 + dp * 0.08) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(pt.x - rad * 0.12, pt.y - rad * 0.12, Math.max(0.5, rad * 0.24), 0, TAU); c.fill();
        if (pt.sal >= 0.62) {
          var len = rad * 2.2 * t;
          c.globalAlpha = 0.26 * t; c.strokeStyle = col; c.lineWidth = 0.8;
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
