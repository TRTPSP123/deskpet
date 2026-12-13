/* 遗忘星海 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：3D 球壳上的记忆星，球越大越重要、越亮记得越牢；
 *       引入半衰期遗忘亮度（热 30 天 / 一般 12 天 / 冷 6 天），
 *       冷记忆下沉起雾、热记忆脉冲光环 + 十字芒；同会话连成记忆链、同标签连成星座。
 * 增强点：遗忘沉降、冷记忆雾、热记忆呼吸环、记忆链 + 星座双连线。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;

  var GOLDEN = Math.PI * (3 - Math.sqrt(5)); // 斐波那契球黄金角
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'forgetting-sea',
    label: '遗忘星海',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._now = Date.now(); this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var availW = api.width < 760 ? api.width * 0.92 : (api.width - 720);
      if (availW < M * 0.4) availW = M * 0.4;
      var R = Math.min(availW * 0.5, M * 0.30);
      if (R < M * 0.13) R = M * 0.13;
      return { M: M, R: R };
    },

    // 半衰期遗忘亮度：先快后慢；越重要忘得越慢；被反复提起(conf/pending)回弹一点。
    _brightness: function (e, now) {
      var sal = e.sal == null ? 0.5 : e.sal;
      var zone = e.zone || (sal > 0.66 ? 'hot' : (sal > 0.34 ? 'warm' : 'cold'));
      var half = zone === 'hot' ? 30 : (zone === 'warm' ? 12 : 6);
      var days = e.when ? Math.max(0, (now - e.when) / 86400000) : 0;
      var base = Math.exp(-days / half);
      var rebound = e.pending ? 0.35 : (e.conf > 0.82 ? 0.18 : 0);
      return clamp((base + rebound) * (0.42 + sal * 0.85), 0.04, 1);
    },

    // 斐波那契球面均匀分布；核心若已给骨架坐标 n3/c3 则优先复用。
    _spherePoint: function (api, i, n) {
      var e = api.events[i];
      var seed = e.n3 || e.c3;
      if (seed && typeof seed.x === 'number') {
        var len = Math.sqrt(seed.x * seed.x + seed.y * seed.y + seed.z * seed.z) || 1;
        return { x: seed.x / len, y: seed.y / len, z: seed.z / len };
      }
      var y = n <= 1 ? 0 : 1 - (i / (n - 1)) * 2;
      var rr = Math.sqrt(Math.max(0, 1 - y * y));
      var th = i * GOLDEN;
      return { x: Math.cos(th) * rr, y: y, z: Math.sin(th) * rr };
    },

    _rotate: function (p, spin, tilt) {
      var cy = Math.cos(spin), sy = Math.sin(spin);
      var x1 = p.x * cy - p.z * sy;
      var z1 = p.x * sy + p.z * cy;
      var ct = Math.cos(tilt), st = Math.sin(tilt);
      var y2 = p.y * ct - z1 * st;
      var z2 = p.y * st + z1 * ct;
      return { x: x1, y: y2, z: z2 };
    },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var spin = api.time * 0.03 + api.spin * 0.30 + 0.25;
      var tilt = 0.22;
      var reveal = api.reveal == null ? 1 : api.reveal;
      var now = this._now || Date.now();
      var out = [];
      for (var i = 0; i < n; i++) {
        var e = evs[i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        var unit = this._spherePoint(api, i, n);
        var rot = this._rotate(unit, spin, tilt);
        var w = this._brightness(e, now);
        // 冷记忆/旧记忆轻微下沉，形成“记忆沉降”层次
        var sink = (1 - w) * geo.R * 0.12;
        var R = geo.R * (0.90 + (e.sal || 0.5) * 0.10);
        var P = api.proj({ x: rot.x * R, y: rot.y * R - sink * t, z: rot.z * R });
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var rad = Math.max(1.0, (0.9 + (e.sal || 0.5) * 3.6) * (0.58 + depth * 0.6)) * t;
        out.push({
          i: i, x: P.x, y: P.y, depth: depth, r: rad,
          tag: e.tag || '未分类', color: api.tagColor[e.tag || '未分类'] || '#9ecbff',
          w: w, sal: e.sal || 0.5, t: t, phase: e.phase == null ? i * 0.7 : e.phase
        });
      }
      this._frame = { geo: geo, spin: spin, tilt: tilt };
      return out;
    },

    draw: function (api, points) {
      if (!points.length || !this._frame) return;
      var c = api.ctx, geo = this._frame.geo;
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

      // 1) 记忆链：同一 session 的事件按时间连成细链
      var bySession = new Map();
      for (var a = 0; a < points.length; a++) {
        var p0 = points[a], s = api.events[p0.i].session;
        if (!s) continue;
        if (!bySession.has(s)) bySession.set(s, []);
        bySession.get(s).push(p0);
      }
      bySession.forEach(function (arr) {
        if (arr.length < 2) return;
        arr.sort(function (m, n) { return (api.events[m.i].when || 0) - (api.events[n.i].when || 0); });
        for (var k = 1; k < arr.length; k++) {
          var A = arr[k - 1], B = arr[k];
          c.strokeStyle = B.color;
          c.globalAlpha = 0.07 + 0.09 * (A.depth + B.depth) * 0.5;
          c.lineWidth = 0.9;
          c.beginPath(); c.moveTo(A.x, A.y); c.lineTo(B.x, B.y); c.stroke();
        }
      });

      // 2) 星座线：同一标签按屏幕角度排序，相邻连成星座轮廓
      var byTag = new Map();
      for (var b = 0; b < points.length; b++) {
        var p1 = points[b];
        if (!byTag.has(p1.tag)) byTag.set(p1.tag, []);
        byTag.get(p1.tag).push(p1);
      }
      var self = this;
      byTag.forEach(function (arr, tag) {
        if (arr.length < 3) return;
        var cx = api.cx, cy = api.cy;
        arr.forEach(function (p) { p._ang = Math.atan2(p.y - cy, p.x - cx); });
        arr.sort(function (m, n) { return m._ang - n._ang; });
        var col = api.tagColor[tag] || '#9ecbff';
        for (var k = 0; k < arr.length; k++) {
          var A = arr[k], B = arr[(k + 1) % arr.length];
          c.strokeStyle = col;
          c.globalAlpha = 0.05 + 0.06 * (A.depth + B.depth) * 0.5;
          c.lineWidth = 0.7;
          c.beginPath(); c.moveTo(A.x, A.y); c.lineTo(B.x, B.y); c.stroke();
        }
      });

      // 3) 星点：冷记忆起雾、热记忆呼吸环 + 十字芒
      for (var q = 0; q < points.length; q++) {
        var p = points[q], col = p.color, rad = p.r, w = p.w, dp = p.depth;
        var alpha = (0.30 + 0.70 * w) * Math.min(1, 0.5 + dp * 0.7) * p.t;
        if (w < 0.5) {
          api.glow(p.x, p.y, rad * 5.5, col, 0.05 * (0.5 - w) * 2 * p.t); // 冷记忆雾
        }
        api.glow(p.x, p.y, rad * 3.0, col, (0.16 + 0.28 * w) * p.t);
        c.globalAlpha = clamp(alpha, 0, 1);
        c.fillStyle = col;
        c.beginPath(); c.arc(p.x, p.y, Math.max(0.8, rad * 0.70), 0, 6.2832); c.fill();
        c.globalAlpha = clamp(alpha * 0.95, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(p.x - rad * 0.12, p.y - rad * 0.12, Math.max(0.5, rad * 0.22), 0, 6.2832); c.fill();

        if (w > 0.62 || p.sal >= 0.68) {
          var breathe = 1.8 + 0.5 * Math.sin(api.time * 2.0 + p.phase);
          c.globalAlpha = clamp(0.16 * w * p.t, 0, 1);
          c.strokeStyle = col; c.lineWidth = 0.9;
          c.beginPath(); c.arc(p.x, p.y, rad * breathe, 0, 6.2832); c.stroke();
        }
        if (p.sal >= 0.62) {
          var len = rad * 2.2 * p.t;
          c.globalAlpha = clamp(0.22 * w * p.t, 0, 1);
          c.strokeStyle = col; c.lineWidth = 0.8;
          c.beginPath();
          c.moveTo(p.x - len, p.y); c.lineTo(p.x + len, p.y);
          c.moveTo(p.x, p.y - len); c.lineTo(p.x, p.y + len);
          c.stroke();
        }
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
