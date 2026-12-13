/* 记忆大脑球 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：致密光点构成的球体（左暖橙 / 右冷紫双色分区），点间神经连线织网；
 *       中心光柱贯穿，底部多层同心光环底座。参考"记忆大脑"控制台质感。
 * 无雷达扫描动画：球体缓慢自转、光点呼吸、能量脉冲沿经线流动。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'neural-brain',
    label: '记忆大脑',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var R = Math.min(M * 0.30, M * 0.30);
      if (R < M * 0.16) R = M * 0.16;
      return { M: M, R: R };
    },

    // 斐波那契球面上的确定性散点（含装饰点 + 事件锚点）
    _sphere: function (api, count) {
      var pts = [];
      var ga = Math.PI * (3 - Math.sqrt(5));
      for (var i = 0; i < count; i++) {
        var y = 1 - (i / (count - 1)) * 2;
        var r = Math.sqrt(Math.max(0, 1 - y * y));
        var th = ga * i;
        pts.push({ x: Math.cos(th) * r, y: y, z: Math.sin(th) * r, i: i });
      }
      return pts;
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var reveal = api.reveal == null ? 1 : api.reveal;
      var spin = api.time * 0.06 + api.spin * 0.3;
      var cosS = Math.cos(spin), sinS = Math.sin(spin);
      var pts = this._sphere(api, n);
      var out = [], shell = [];
      for (var k = 0; k < pts.length; k++) {
        var s = pts[k];
        var e = evs[s.i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        // 绕 Y 轴自转
        var rx = s.x * cosS - s.z * sinS;
        var rz = s.x * sinS + s.z * cosS;
        // 抬起球体，避开中心核：球心在画布中心上方
        var lift = geo.M * 0.10;
        var P = api.proj({ x: rx * geo.R, y: s.y * geo.R - lift, z: rz * geo.R });
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var sal = e.sal || 0.5;
        out.push({
          i: s.i, x: P.x, y: P.y, depth: depth,
          r: Math.max(0.9, (0.8 + sal * 2.6) * (0.6 + depth * 0.5)) * t,
          color: api.tagColor[e.tag] || '#9ecbff', t: t, sal: sal,
          tag: e.tag, nx: rx, ny: s.y, nz: rz
        });
        shell.push({ x: P.x, y: P.y, depth: depth, nx: rx, ny: s.y, nz: rz });
      }
      this._frame = { geo: geo, shell: shell, spin: spin };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, f = this._frame, geo = f.geo, M = geo.M, R = geo.R;
      var shell = f.shell;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      var cx = api.cx, cy = api.cy, lift = M * 0.10;
      var ballCy = cy - lift;

      // 0) 底部同心光环底座（多层椭圆）
      var baseY = ballCy + R * 1.05;
      for (var g = 0; g < 5; g++) {
        var gr = R * (0.45 + g * 0.16);
        c.strokeStyle = (g % 2) ? '#5fe0ff' : '#7c9dff';
        c.globalAlpha = 0.18 - g * 0.02;
        c.lineWidth = 1.2;
        c.beginPath();
        c.ellipse(cx, baseY, gr, gr * 0.26, 0, 0, TAU);
        c.stroke();
      }
      // 基座辉光
      api.glow(cx, baseY, R * 1.2, '#2e7dff', 0.10);

      // 1) 中心光柱：从球顶贯穿到底座（柔和，不喧宾夺主）
      var beam = c.createLinearGradient(cx, ballCy - R, cx, baseY);
      beam.addColorStop(0, 'rgba(120,220,255,0)');
      beam.addColorStop(0.4, 'rgba(150,230,255,0.10)');
      beam.addColorStop(0.75, 'rgba(120,200,255,0.14)');
      beam.addColorStop(1, 'rgba(90,160,255,0)');
      c.globalAlpha = 1; c.fillStyle = beam;
      c.fillRect(cx - R * 0.035, ballCy - R, R * 0.07, (baseY - (ballCy - R)));

      // 2) 神经连线：邻近壳点之间连淡线（织成网络）
      // 用屏幕距离阈值找近邻，控制数量
      var maxLinks = 900, links = 0;
      for (var a = 0; a < shell.length && links < maxLinks; a++) {
        var A = shell[a];
        for (var b = a + 1; b < shell.length && links < maxLinks; b++) {
          var B = shell[b];
          var dx = A.x - B.x, dy = A.y - B.y;
          var d2 = dx * dx + dy * dy;
          var th = R * 0.30;
          if (d2 < th * th) {
            var av = (A.depth + B.depth) * 0.5;
            c.strokeStyle = A.nx < 0 ? '#ffb066' : '#9d8bff';
            c.globalAlpha = 0.05 + av * 0.10;
            c.lineWidth = 0.6;
            c.beginPath(); c.moveTo(A.x, A.y); c.lineTo(B.x, B.y); c.stroke();
            links++;
          }
        }
      }

      // 3) 装饰壳点：填充球体的密集微光点（左暖橙、右冷紫），非事件
      var decoN = 1500;
      for (var d = 0; d < decoN; d++) {
        var yy = 1 - (d / (decoN - 1)) * 2;
        var rr = Math.sqrt(Math.max(0, 1 - yy * yy));
        var thd = Math.PI * (3 - Math.sqrt(5)) * d + f.spin;
        var sx = Math.cos(thd) * rr, sz = Math.sin(thd) * rr;
        var rx = sx * Math.cos(f.spin) - sz * Math.sin(f.spin);
        var rz = sx * Math.sin(f.spin) + sz * Math.cos(f.spin);
        var PP = api.proj({ x: rx * R, y: yy * R - lift, z: rz * R });
        var dp = clamp(PP.depth == null ? 0.5 : PP.depth, 0, 1);
        var warm = rx < 0;
        c.globalAlpha = (0.30 + dp * 0.45) * (0.75 + 0.25 * Math.sin(api.time * 1.4 + d));
        c.fillStyle = warm ? '#ffc074' : '#b49cff';
        c.beginPath(); c.arc(PP.x, PP.y, 0.7 + dp * 1.1, 0, TAU); c.fill();
      }

      // 4) 记忆光点：柔光 + 色核 + 白芯（可点选）
      for (var z = 0; z < points.length; z++) {
        var p = points[z], rad = p.r, dp = p.depth, t = p.t;
        api.glow(p.x, p.y, rad * 3.2, p.color, (0.22 + dp * 0.3) * t);
        c.globalAlpha = clamp((0.72 + dp * 0.26) * t, 0, 1);
        c.fillStyle = p.color;
        c.beginPath(); c.arc(p.x, p.y, Math.max(0.9, rad * 0.74), 0, TAU); c.fill();
        c.globalAlpha = clamp((0.9 + dp * 0.08) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(p.x - rad * 0.12, p.y - rad * 0.12, Math.max(0.5, rad * 0.24), 0, TAU); c.fill();
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
