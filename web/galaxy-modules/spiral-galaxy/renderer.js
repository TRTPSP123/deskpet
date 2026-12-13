/* 旋臂银河 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：中心记忆核之外按标签展开多条旋臂，记忆按时间由内向外盘旋；
 *       发光旋臂带 + 沿臂流动的信号脉冲 + 悬臂星点（含十字星芒）。
 * 增强点：信号流、盘面起伏、重要星内聚、入场螺旋飞入。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;

  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'spiral-galaxy',
    label: '旋臂银河',
    version: '1.1.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var maxR = Math.min(availW * 0.5, M * 0.42);
      if (maxR < M * 0.14) maxR = M * 0.14;
      return { M: M, R0: M * 0.078, R1: Math.max(M * 0.18, maxR) };
    },

    _arms: function (api) {
      var map = new Map(), order = [], evs = api.events;
      for (var i = 0; i < evs.length; i++) {
        var tag = evs[i].tag || '未分类';
        if (!map.has(tag)) { map.set(tag, []); order.push(tag); }
        map.get(tag).push(i);
      }
      var arms = [];
      for (var a = 0; a < order.length; a++) {
        var idxs = map.get(order[a]);
        idxs.sort(function (p, q) { return (evs[p].when || 0) - (evs[q].when || 0); });
        arms.push({ tag: order[a], idxs: idxs, color: api.tagColor[order[a]] || '#9ecbff' });
      }
      return arms;
    },

    // 旋臂上 u∈[0,1] 处的 3D 骨架坐标（与相机无关的局部坐标）
    _spiralPoint: function (geo, armIndex, armCount, u, spin) {
      var base = armCount <= 1 ? 0 : (armIndex / armCount) * Math.PI * 2;
      var ang = base + u * 1.5 * Math.PI * 2 + spin;
      var r = geo.R0 + (geo.R1 - geo.R0) * u;
      var wob = Math.sin(u * 6.0 + armIndex * 1.7 + spin * 0.5) * geo.M * 0.012;
      return { x: Math.cos(ang) * r, y: wob, z: Math.sin(ang) * r, ang: ang, r: r };
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var arms = this._arms(api);
      var ac = arms.length;
      var spin = api.time * 0.045 + api.spin * 0.35;
      var reveal = api.reveal == null ? 1 : api.reveal;
      var out = [];
      for (var a = 0; a < ac; a++) {
        var arm = arms[a], L = arm.idxs.length;
        for (var k = 0; k < L; k++) {
          var i = arm.idxs[k], e = evs[i];
          var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
          if (t <= 0) continue; // 未入场：不画、不可点
          var u = L <= 1 ? 0.5 : k / (L - 1);
          var p = this._spiralPoint(geo, a, ac, u, spin);
          var rNow = geo.R0 + (p.r - geo.R0) * t;
          var P = api.proj({ x: Math.cos(p.ang) * rNow, y: p.y * t, z: Math.sin(p.ang) * rNow });
          var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
          var sal = e.sal || 0.5;
          // 重要星略微向臂内侧靠拢
          var rr = Math.max(0.9, (0.85 + sal * 3.3) * (0.62 + depth * 0.55)) * (1 - sal * 0.10);
          out.push({
            i: i, x: P.x, y: P.y, depth: depth,
            r: Math.max(0.9, rr) * t,
            tag: arm.tag, color: arm.color, arm: a, u: u, t: t
          });
        }
      }
      this._frame = { geo: geo, arms: arms, spin: spin, ac: ac };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx;
      var geo = this._frame.geo, arms = this._frame.arms;
      var spin = this._frame.spin, ac = this._frame.ac;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';
      c.lineJoin = 'round';

      // 0) 中心放射线：从记忆核向每个星点射出极淡细光线（参考星爆质感），亮星更强
      var cx = api.width * 0.5, cy = api.height * 0.5;
      for (var q0 = 0; q0 < points.length; q0++) {
        var pt0 = points[q0];
        var eg = api.events[pt0.i];
        var salg = eg ? (eg.sal || 0) : 0.5;
        c.globalAlpha = (0.018 + salg * 0.05) * (pt0.t == null ? 1 : pt0.t);
        c.strokeStyle = pt0.color; c.lineWidth = 0.6;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(pt0.x, pt0.y); c.stroke();
      }

      // 1) 发光旋臂带：宽轨打底 + 细轨提亮
      for (var a = 0; a < ac; a++) {
        var arm = arms[a], prev = null;
        for (var s = 0; s <= 44; s++) {
          var u = s / 44;
          var p = this._spiralPoint(geo, a, ac, u, spin);
          var P = api.proj(p);
          if (prev) {
            c.strokeStyle = arm.color;
            c.globalAlpha = 0.045 + 0.045 * Math.sin(u * Math.PI);
            c.lineWidth = 6;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P.x, P.y); c.stroke();
            c.globalAlpha = 0.10 + 0.08 * Math.sin(u * Math.PI);
            c.lineWidth = 1.2;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P.x, P.y); c.stroke();
          }
          prev = P;
        }
      }

      // 2) 信号脉冲：沿每条臂流动的光点
      for (var a2 = 0; a2 < ac; a2++) {
        var arm2 = arms[a2];
        var pulse = (api.time * 0.12 + a2 / Math.max(1, ac)) % 1;
        var pp = this._spiralPoint(geo, a2, ac, pulse, spin);
        var PP = api.proj(pp);
        api.glow(PP.x, PP.y, geo.M * 0.022, arm2.color, 0.32);
        c.globalAlpha = 0.65; c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(PP.x, PP.y, 1.5, 0, 6.2832); c.fill();
      }

      // 3) 星点：柔光 + 色核 + 白芯 + 重要星十字芒
      for (var q = 0; q < points.length; q++) {
        var pnt = points[q], e = api.events[pnt.i];
        var col = pnt.color, rad = pnt.r, dp = pnt.depth, t = pnt.t;
        api.glow(pnt.x, pnt.y, rad * 3.4, col, (0.20 + dp * 0.30) * t);
        c.globalAlpha = clamp((0.66 + dp * 0.28) * t, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(pnt.x, pnt.y, Math.max(0.8, rad * 0.72), 0, 6.2832); c.fill();
        c.globalAlpha = clamp((0.85 + dp * 0.12) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(pnt.x - rad * 0.12, pnt.y - rad * 0.12, Math.max(0.5, rad * 0.24), 0, 6.2832); c.fill();
        if ((e.sal || 0) >= 0.62) {
          var len = rad * 2.4 * t;
          c.globalAlpha = 0.26 * t; c.strokeStyle = col; c.lineWidth = 0.8;
          c.beginPath();
          c.moveTo(pnt.x - len, pnt.y); c.lineTo(pnt.x + len, pnt.y);
          c.moveTo(pnt.x, pnt.y - len); c.lineTo(pnt.x, pnt.y + len);
          c.stroke();
        }
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
