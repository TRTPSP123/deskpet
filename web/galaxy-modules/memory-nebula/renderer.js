/* 记忆星云图 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：平面铺开的密集蓝色星云（数千微光点）+ 近邻神经连线织网；
 *       重要记忆是橙色发光大节点，周围有若干卫星小记忆，带标签感。
 * 参考"知识图谱/记忆星海"平面分布质感，无扫描动画。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'memory-nebula',
    label: '记忆星云',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var W = Math.min(availW * 0.48, M * 0.42);
      var H = Math.min(M * 0.34, W * 0.72);
      return { M: M, W: W, H: H };
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var reveal = api.reveal == null ? 1 : api.reveal;
      var breathe = 1 + 0.015 * Math.sin(api.time * 0.5);
      var out = [], anchors = [];
      // 重要记忆(sal>=0.62)成为橙色大节点，其余为蓝色小节点；用泊松式散布
      for (var i = 0; i < n; i++) {
        var e = evs[i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        // 极坐标铺满椭圆盘面（x-z 平面，配合俯视相机）
        var rr = Math.pow(api.hash(i * 17 + 3), 0.62);
        var ang = api.hash(i * 19 + 4) * TAU;
        var x = Math.cos(ang) * rr * geo.W;
        var z = Math.sin(ang) * rr * geo.W * 0.72;
        // 轻微漂移
        x += Math.sin(api.time * 0.3 + i) * geo.M * 0.006;
        z += Math.cos(api.time * 0.26 + i * 1.3) * geo.M * 0.006;
        var q = { x: x, y: (api.hash(i * 23 + 5) - 0.5) * geo.M * 0.02, z: z };
        var P = api.proj(q);
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var sal = e.sal || 0.5;
        var big = sal >= 0.62;
        out.push({
          i: i, x: P.x, y: P.y, depth: depth,
          r: (big ? 2.4 + sal * 3.2 : 0.8 + sal * 1.6) * (0.6 + depth * 0.5) * t,
          color: big ? '#ffb14e' : (api.tagColor[e.tag] || '#9ecbff'),
          t: t, sal: sal, big: big, tag: e.tag, lx: x, ly: z
        });
        if (big) anchors.push(out[out.length - 1]);
      }
      this._frame = { geo: geo, anchors: anchors, breathe: breathe };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo, M = geo.M;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      var cx = api.cx, cy = api.cy;

      // 0) 背景星云微尘：数千个淡蓝微光点铺满盘面
      var dust = 3600;
      for (var d = 0; d < dust; d++) {
        var dx = (api.hash(d * 3 + 1) * 2 - 1) * geo.W * 1.08;
        var dz = (api.hash(d * 5 + 2) * 2 - 1) * geo.W * 0.80;
        // 中心密、边缘疏
        var dens = 1 - Math.sqrt((dx / geo.W) * (dx / geo.W) + (dz / (geo.W * 0.8)) * (dz / (geo.W * 0.8)));
        if (dens < 0 && api.hash(d * 7) > 0.15) continue;
        var q = { x: dx, y: (api.hash(d * 9) - 0.5) * geo.M * 0.015, z: dz };
        var P = api.proj(q);
        c.globalAlpha = (0.10 + dens * 0.28) * (0.6 + 0.4 * api.hash(d * 11));
        c.fillStyle = api.hash(d * 13) < 0.2 ? '#9fc0ff' : '#6a92e8';
        c.beginPath(); c.arc(P.x, P.y, 0.4 + api.hash(d * 17) * 0.8, 0, TAU); c.fill();
      }

      // 1) 神经连线：邻近记忆点之间织网（控制数量）
      var limit = 700, cnt = 0;
      var th = geo.M * 0.085;
      for (var a = 0; a < points.length && cnt < limit; a++) {
        var A = points[a];
        for (var b = a + 1; b < points.length && cnt < limit; b++) {
          var B = points[b];
          var ex = A.x - B.x, ey = A.y - B.y;
          if (ex * ex + ey * ey < th * th) {
            c.strokeStyle = A.big ? '#ffb14e' : '#6a9cff';
            c.globalAlpha = 0.05 + (A.depth + B.depth) * 0.04;
            c.lineWidth = 0.5;
            c.beginPath(); c.moveTo(A.x, A.y); c.lineTo(B.x, B.y); c.stroke();
            cnt++;
          }
        }
      }

      // 2) 橙色大节点到周围卫星的记忆链
      var anch = f.anchors;
      for (var ai = 0; ai < anch.length; ai++) {
        var AN = anch[ai], linked = 0;
        for (var sj = 0; sj < points.length && linked < 5; sj++) {
          var S = points[sj];
          if (S === AN || S.big) continue;
          var sx = AN.x - S.x, sy = AN.y - S.y;
          var tr = geo.M * 0.16;
          if (sx * sx + sy * sy < tr * tr) {
            c.strokeStyle = '#ffb14e'; c.globalAlpha = 0.12; c.lineWidth = 0.7;
            c.beginPath(); c.moveTo(AN.x, AN.y); c.lineTo(S.x, S.y); c.stroke();
            linked++;
          }
        }
      }

      // 3) 记忆光点
      for (var z = 0; z < points.length; z++) {
        var p = points[z], rad = p.r, dp = p.depth, t = p.t, col = p.color;
        if (p.big) {
          var pulse = 1 + 0.08 * Math.sin(api.time * 1.5 + p.i);
          api.glow(p.x, p.y, rad * 5 * pulse, '#ff9d2e', (0.28 + dp * 0.22) * t);
          api.glow(p.x, p.y, rad * 2.2 * pulse, '#ffd36b', 0.45 * t);
        } else {
          api.glow(p.x, p.y, rad * 3, col, (0.16 + dp * 0.24) * t);
        }
        c.globalAlpha = clamp((0.72 + dp * 0.26) * t, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(p.x, p.y, Math.max(0.8, rad * 0.7), 0, TAU); c.fill();
        c.globalAlpha = clamp((0.9 + dp * 0.08) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(p.x - rad * 0.1, p.y - rad * 0.1, Math.max(0.4, rad * 0.22), 0, TAU); c.fill();
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
