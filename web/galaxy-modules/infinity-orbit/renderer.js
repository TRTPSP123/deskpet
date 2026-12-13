/* 无限星轨 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：∞ 无限符号（8 字）的粒子轨道，两层交错轨道绕中心亮核；
 *       记忆点分布在轨道上，沿轨道缓慢流动，中心星爆放射。
 * 参考双环粒子 infinitely 流动质感，无扫描动画。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'infinity-orbit',
    label: '无限星轨',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var A = Math.min(availW * 0.46, M * 0.40); // 8字半宽
      if (A < M * 0.16) A = M * 0.16;
      return { M: M, A: A };
    },

    // 8 字（利萨如 x=sin(t), y=sin(t)cos(t) 的一族）参数点，t∈[0,2π]
    _figure8: function (geo, u, layer) {
      var t = u * TAU;
      var A = geo.A * (layer ? 0.72 : 1.0);
      var x = Math.sin(t) * A;
      var y = Math.sin(t) * Math.cos(t) * A * 1.15;
      var tilt = layer ? 0.5 : -0.35;
      var z = Math.cos(t) * A * 0.22 + Math.sin(t * 2) * A * tilt * 0.12;
      return { x: x, y: y, z: z };
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var reveal = api.reveal == null ? 1 : api.reveal;
      var flow = api.time * 0.035;
      var out = [];
      for (var i = 0; i < n; i++) {
        var e = evs[i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        var layer = i % 2;
        // 事件在轨道上分布 + 随时间流动
        var u = (i / n + flow * (layer ? -1 : 1)) % 1;
        var q = this._figure8(geo, u, layer);
        var P = api.proj(q);
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var sal = e.sal || 0.5;
        out.push({
          i: i, x: P.x, y: P.y, depth: depth,
          r: Math.max(0.9, (0.9 + sal * 2.8) * (0.6 + depth * 0.5)) * t,
          color: api.tagColor[e.tag] || '#9ecbff', t: t, sal: sal,
          tag: e.tag, layer: layer, u: u
        });
      }
      this._frame = { geo: geo, flow: flow };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo, A = geo.A;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      var cx = api.cx, cy = api.cy;

      // 0) 中心放射线（星爆感）
      for (var r0 = 0; r0 < points.length; r0++) {
        var rp = points[r0];
        c.globalAlpha = (0.015 + rp.sal * 0.04) * rp.t;
        c.strokeStyle = rp.color; c.lineWidth = 0.5;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(rp.x, rp.y); c.stroke();
      }

      // 1) 两层 8 字轨道：宽轨 + 细轨，粒子点沿轨道密布
      for (var layer = 0; layer < 2; layer++) {
        var prev = null;
        for (var s = 0; s <= 240; s++) {
          var u = s / 240;
          var q = this._figure8(geo, u, layer);
          var P = api.proj(q);
          if (prev) {
            c.strokeStyle = layer ? '#c58bff' : '#6aa8ff';
            c.globalAlpha = 0.06; c.lineWidth = 5;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P.x, P.y); c.stroke();
            c.globalAlpha = 0.14; c.lineWidth = 1;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P.x, P.y); c.stroke();
          }
          prev = P;
        }
        // 轨道上的流动粒子（细密光点）
        var pcount = 180;
        for (var pj = 0; pj < pcount; pj++) {
          var pu = (pj / pcount + f.flow * (layer ? -1 : 1)) % 1;
          var pq = this._figure8(geo, pu, layer);
          var PP = api.proj(pq);
          var dp = clamp(PP.depth == null ? 0.5 : PP.depth, 0, 1);
          c.globalAlpha = 0.18 + dp * 0.35;
          c.fillStyle = layer ? '#d6b8ff' : '#a9d4ff';
          c.beginPath(); c.arc(PP.x, PP.y, 0.4 + dp * 0.7, 0, TAU); c.fill();
        }
      }

      // 2) 中心亮核辉光
      api.glow(cx, cy, A * 0.16, '#bcd8ff', 0.30);
      api.glow(cx, cy, A * 0.07, '#ffffff', 0.40);

      // 3) 记忆光点：柔光 + 色核 + 白芯 + 十字芒
      for (var z = 0; z < points.length; z++) {
        var pt = points[z], col = pt.color, rad = pt.r, dp = pt.depth, t = pt.t;
        api.glow(pt.x, pt.y, rad * 3.2, col, (0.20 + dp * 0.30) * t);
        c.globalAlpha = clamp((0.7 + dp * 0.26) * t, 0, 1);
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
