/* 记忆星座 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：按标签把记忆聚成一个个星座簇，簇内星点连成星座图形；
 *       中心缓慢自转的刻度环，偏星盘 / 控制台质感。
 * 增强点：簇光晕、自转刻度环、簇质心脉冲（无雷达扫描）。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'constellation',
    label: '记忆星座',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var R = Math.min(availW * 0.5, M * 0.32);
      if (R < M * 0.14) R = M * 0.14;
      return { M: M, R: R };
    },

    _clusters: function (api) {
      var map = new Map(), order = [], evs = api.events;
      for (var i = 0; i < evs.length; i++) {
        var tag = evs[i].tag || '未分类';
        if (!map.has(tag)) { map.set(tag, []); order.push(tag); }
        map.get(tag).push(i);
      }
      var clusters = [];
      for (var a = 0; a < order.length; a++) {
        var tag = order[a], idxs = map.get(tag);
        idxs.sort(function (p, q) { return (evs[p].when || 0) - (evs[q].when || 0); });
        clusters.push({
          tag: tag, idxs: idxs, color: api.tagColor[tag] || '#9ecbff',
          base: order.length <= 1 ? 0 : (a / order.length) * Math.PI * 2
        });
      }
      return clusters;
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var clusters = this._clusters(api);
      var cn = clusters.length;
      var spin = api.time * 0.02 + api.spin * 0.32;
      var reveal = api.reveal == null ? 1 : api.reveal;
      var out = [], centroids = [];
      var ringR = geo.R * 0.56;
      for (var a = 0; a < cn; a++) {
        var cl = clusters[a], L = cl.idxs.length;
        var cAng = cl.base + spin;
        var cx = Math.cos(cAng) * ringR, cz = Math.sin(cAng) * ringR;
        centroids.push({ x: cx, z: cz, color: cl.color, tag: cl.tag });
        for (var k = 0; k < L; k++) {
          var i = cl.idxs[k], e = evs[i];
          var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
          if (t <= 0) continue;
          var seed = api.hash(i * 7 + 3);
          var seed2 = api.hash(i * 13 + 9);
          var ang = seed * Math.PI * 2 + cAng;
          var spread = geo.R * (0.08 + 0.15 * seed2);
          var x = cx + Math.cos(ang) * spread;
          var z = cz + Math.sin(ang) * spread;
          var y = (seed2 - 0.5) * geo.M * 0.05;
          var P = api.proj({ x: x, y: y, z: z });
          var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
          out.push({
            i: i, x: P.x, y: P.y, depth: depth,
            r: Math.max(0.9, (0.9 + (e.sal || 0.5) * 3.2) * (0.6 + depth * 0.5)) * t,
            tag: cl.tag, color: cl.color, cluster: a, t: t,
            px: x, py: y, pz: z
          });
        }
      }
      this._frame = { geo: geo, clusters: clusters, centroids: centroids, spin: spin, ringR: ringR };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      // 0) 中心放射线：从记忆核向每个星点射出极淡细光线（参考星爆质感）
      var cx = api.width * 0.5, cy = api.height * 0.5;
      for (var r0 = 0; r0 < points.length; r0++) {
        var rp = points[r0], re = api.events[rp.i];
        var rsal = re ? (re.sal || 0) : 0.5;
        c.globalAlpha = (0.014 + rsal * 0.042) * (rp.t == null ? 1 : rp.t);
        c.strokeStyle = rp.color; c.lineWidth = 0.6;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(rp.x, rp.y); c.stroke();
      }

      // 1) 中心刻度环（缓慢自转 + 呼吸，无扫描扇）
      var rings = [geo.R * 0.30, geo.R * 0.58, geo.R * 0.86];
      for (var r = 0; r < rings.length; r++) {
        c.strokeStyle = '#7fa8ff';
        c.globalAlpha = 0.06 + 0.02 * Math.sin(api.time * 0.8 + r);
        c.lineWidth = 1;
        c.beginPath(); c.ellipse(api.cx, api.cy, rings[r], rings[r] * 0.62, 0, 0, 6.2832); c.stroke();
        // 环上均布的短刻度，随环缓慢反向自转（非扫描）
        var seg = 24 + r * 8;
        var ra = api.time * (r % 2 ? -0.06 : 0.05) + api.spin;
        for (var g = 0; g < seg; g++) {
          var ga = ra + g / seg * 6.2832;
          var rr = rings[r];
          c.globalAlpha = 0.05 + 0.05 * (g % 6 === 0 ? 1 : 0);
          c.beginPath();
          c.moveTo(api.cx + Math.cos(ga) * rr, api.cy + Math.sin(ga) * rr * 0.62);
          c.lineTo(api.cx + Math.cos(ga) * rr * 1.05, api.cy + Math.sin(ga) * rr * 0.65);
          c.stroke();
        }
      }

      // 2) 簇质心：柔光 + 脉冲环
      for (var q = 0; q < f.centroids.length; q++) {
        var cd = f.centroids[q];
        var CP = api.proj({ x: cd.x, y: 0, z: cd.z });
        api.glow(CP.x, CP.y, geo.M * 0.05, cd.color, 0.14);
        var pr = geo.M * (0.018 + 0.005 * Math.sin(api.time * 1.6 + q));
        c.strokeStyle = cd.color; c.globalAlpha = 0.14; c.lineWidth = 1;
        c.beginPath(); c.arc(CP.x, CP.y, pr, 0, 6.2832); c.stroke();
      }

      // 3) 星座连线：同一簇内按屏幕角度排序，串成星座图形
      var byCluster = new Map();
      for (var b = 0; b < points.length; b++) {
        var p0 = points[b];
        if (!byCluster.has(p0.cluster)) byCluster.set(p0.cluster, []);
        byCluster.get(p0.cluster).push(p0);
      }
      byCluster.forEach(function (arr, ci) {
        if (arr.length < 2) return;
        arr.forEach(function (p) { p._ang = Math.atan2(p.y - api.cy, p.x - api.cx); });
        arr.sort(function (m, n) { return m._ang - n._ang; });
        var col = arr[0].color;
        // 主链
        for (var k = 1; k < arr.length; k++) {
          var A = arr[k - 1], B = arr[k];
          c.strokeStyle = col;
          c.globalAlpha = 0.10 + 0.14 * (A.depth + B.depth) * 0.5;
          c.lineWidth = 1.0;
          c.beginPath(); c.moveTo(A.x, A.y); c.lineTo(B.x, B.y); c.stroke();
        }
        // 关键星之间补一条内弦，形成“星座”而非单线
        if (arr.length >= 4) {
          var X = arr[0], Y = arr[Math.floor(arr.length / 2)];
          c.strokeStyle = col; c.globalAlpha = 0.07; c.lineWidth = 0.8;
          c.beginPath(); c.moveTo(X.x, X.y); c.lineTo(Y.x, Y.y); c.stroke();
        }
      });

      // 4) 星点：柔光 + 色核 + 白芯 + 十字芒
      for (var z = 0; z < points.length; z++) {
        var p = points[z], col = p.color, rad = p.r, dp = p.depth;
        api.glow(p.x, p.y, rad * 3.2, col, (0.18 + dp * 0.28) * p.t);
        c.globalAlpha = clamp((0.66 + dp * 0.28) * p.t, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(p.x, p.y, Math.max(0.8, rad * 0.70), 0, 6.2832); c.fill();
        c.globalAlpha = clamp((0.88 + dp * 0.10) * p.t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(p.x - rad * 0.12, p.y - rad * 0.12, Math.max(0.5, rad * 0.22), 0, 6.2832); c.fill();
        var len = rad * 2.2 * p.t;
        c.globalAlpha = clamp(0.20 * p.t, 0, 1);
        c.strokeStyle = col; c.lineWidth = 0.8;
        c.beginPath();
        c.moveTo(p.x - len, p.y); c.lineTo(p.x + len, p.y);
        c.moveTo(p.x, p.y - len); c.lineTo(p.x, p.y + len);
        c.stroke();
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
