/* 蓝色涡旋能量球 · 外挂渲染器
 * 协议：deskpet.galaxy-renderer/1
 * 视觉：参考"蓝色涡旋能量球"记忆星图——致密蓝色光点球核 + 多条球面螺旋能量丝带缠绕，
 *       横穿的发光弧线轨道 + 中心蓝白亮核 + 中心放射光。冷蓝紫色调。
 * 无扫描动画：球体缓慢自转、丝带相位流动、轨道流点、核球呼吸。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  var TAU = Math.PI * 2;

  // 绕轴旋转辅助：把点从丝带局部坐标旋到球体空间
  function rotX(p, a) { var c = Math.cos(a), s = Math.sin(a); return { x: p.x, y: p.y * c - p.z * s, z: p.y * s + p.z * c }; }
  function rotY(p, a) { var c = Math.cos(a), s = Math.sin(a); return { x: p.x * c + p.z * s, y: p.y, z: -p.x * s + p.z * c }; }
  function rotZ(p, a) { var c = Math.cos(a), s = Math.sin(a); return { x: p.x * c - p.y * s, y: p.x * s + p.y * c, z: p.z }; }

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'energy-vortex',
    label: '蓝色涡旋',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) { this._frame = null; },

    _geometry: function (api) {
      var M = Math.min(api.width, api.height);
      var R = Math.min(M * 0.34, M * 0.34);
      if (R < M * 0.16) R = M * 0.16;
      return { M: M, R: R };
    },

    _spin: function (api) { return api.time * 0.055 + api.spin * 0.3; },

    // 球面螺旋丝带：band 编号决定起始经度，u∈[0,1] 从上极到下极，phi 相位流动
    // 返回球体局部坐标（单位球，乘 R 后投影）；5 条丝带以不同倾角缠绕
    _ribbon: function (band, u, phi, phase) {
      var bands = 5;
      var lat = Math.PI * (0.06 + 0.88 * u);            // 极角：避开正两极
      var lon = band / bands * TAU + u * TAU * 1.55 + phi * 0.9 + phase;
      var r = Math.sin(lat);
      return { x: Math.cos(lon) * r, y: Math.cos(lat), z: Math.sin(lon) * r };
    },
    // 每条丝带固定的三维倾角，让缠绕有体积感
    _tilt: function (p, band) {
      p = rotX(p, 0.55 + band * 0.13);
      p = rotZ(p, band * 0.9);
      return p;
    },
    // 全局自转（绕 Y 轴）
    _world: function (p, spin) { return rotY(p, spin); },

    layout: function (api) {
      var evs = api.events, n = evs.length;
      if (!n) { this._frame = null; return []; }
      var geo = this._geometry(api);
      var reveal = api.reveal == null ? 1 : api.reveal;
      var spin = this._spin(api);
      var out = [];
      for (var i = 0; i < n; i++) {
        var e = evs[i];
        var t = e.t == null ? 1 : clamp((reveal - e.t) / 0.12, 0, 1);
        if (t <= 0) continue;
        var band = i % 5;
        // 事件按时间沿丝带从上到下分布，附确定性抖动
        var u = 0.08 + 0.86 * (e.t == null ? api.hash(i) : e.t);
        u += (api.hash(i * 7 + 1) - 0.5) * 0.05;
        u = clamp(u, 0.02, 0.98);
        var q = this._ribbon(band, u, spin, 0);
        q = this._tilt(q, band);
        q = this._world(q, spin);
        var P = api.proj({ x: q.x * geo.R, y: q.y * geo.R, z: q.z * geo.R });
        var depth = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var sal = e.sal || 0.5;
        out.push({
          i: i, x: P.x, y: P.y, depth: depth,
          r: Math.max(0.9, (0.9 + sal * 2.7) * (0.6 + depth * 0.5)) * t,
          color: api.tagColor[e.tag] || '#9ecbff', t: t, sal: sal,
          tag: e.tag, band: band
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

      // 0a) 球体体积星云辉光：多层偏移的柔和径向光，营造致密发光球的厚重感
      var neb = api.proj({ x: 0, y: 0, z: 0 });
      for (var n0 = 0; n0 < 7; n0++) {
        var na = n0 / 7 * TAU + spin * 0.5;
        var nx = neb.x + Math.cos(na) * R * 0.18;
        var ny = neb.y + Math.sin(na) * R * 0.16;
        api.glow(nx, ny, R * (0.52 + api.hash(n0 * 3) * 0.16), n0 % 2 ? '#2f6bff' : '#1f8fd0', 0.10);
      }
      api.glow(neb.x, neb.y, R * 0.92, '#2f6bff', 0.12);

      // 0b) 致密蓝色光点球核：斐波那契球面 + 体积内层填充（冷蓝到青）
      var shellN = 2300;
      for (var d = 0; d < shellN; d++) {
        var yy = 1 - (d / (shellN - 1)) * 2;
        var rr = Math.sqrt(Math.max(0, 1 - yy * yy));
        var th = Math.PI * (3 - Math.sqrt(5)) * d + spin;
        // 一部分点在表层，一部分收缩到内层，形成体积球而非空壳
        var k = api.hash(d * 3 + 1);
        var rad = 0.42 + 0.58 * k;
        var p = { x: Math.cos(th) * rr * rad, y: yy * rad, z: Math.sin(th) * rr * rad };
        p = this._world(p, spin);
        var P = api.proj({ x: p.x * R, y: p.y * R, z: p.z * R });
        var dp = clamp(P.depth == null ? 0.5 : P.depth, 0, 1);
        var bright = api.hash(d * 5 + 2);
        c.globalAlpha = (0.20 + dp * 0.55) * (0.72 + 0.28 * Math.sin(api.time * 1.2 + d * 0.7));
        c.fillStyle = bright > 0.86 ? '#bcecff' : (bright > 0.52 ? '#69b4ff' : '#3f78e8');
        c.beginPath(); c.arc(P.x, P.y, 0.6 + dp * 1.3, 0, TAU); c.fill();
      }

      // 1) 5 条球面螺旋能量丝带：宽轨打底 + 亮线 + 沿带流动的能量脉冲
      for (var b = 0; b < 5; b++) {
        var prev = null;
        for (var s = 0; s <= 72; s++) {
          var u2 = 0.04 + 0.92 * (s / 72);
          var q = this._ribbon(b, u2, spin, 0);
          q = this._tilt(q, b);
          q = this._world(q, spin);
          var P2 = api.proj({ x: q.x * R, y: q.y * R, z: q.z * R });
          if (prev) {
            c.strokeStyle = '#3f8dff'; c.globalAlpha = 0.08; c.lineWidth = 9;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P2.x, P2.y); c.stroke();
            c.strokeStyle = '#6fc0ff'; c.globalAlpha = 0.20; c.lineWidth = 2.2;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P2.x, P2.y); c.stroke();
            c.strokeStyle = '#d8efff'; c.globalAlpha = 0.16; c.lineWidth = 0.9;
            c.beginPath(); c.moveTo(prev.x, prev.y); c.lineTo(P2.x, P2.y); c.stroke();
          }
          prev = P2;
        }
        // 能量脉冲沿丝带流动
        for (var g = 0; g < 12; g++) {
          var ug = (g / 12 + api.time * 0.07 + b * 0.13) % 1;
          var qg = this._ribbon(b, 0.04 + 0.92 * ug, spin, 0);
          qg = this._tilt(qg, b);
          qg = this._world(qg, spin);
          var Pg = api.proj({ x: qg.x * R, y: qg.y * R, z: qg.z * R });
          var dpg = clamp(Pg.depth == null ? 0.5 : Pg.depth, 0, 1);
          api.glow(Pg.x, Pg.y, 4 + dpg * 5, '#bfe4ff', 0.18 + dpg * 0.2);
          c.globalAlpha = 0.55 + dpg * 0.4; c.fillStyle = '#eaf7ff';
          c.beginPath(); c.arc(Pg.x, Pg.y, 0.8 + dpg * 1.3, 0, TAU); c.fill();
        }
      }

      // 2) 横穿球体的倾斜发光弧线轨道（近似参考图里斜向缠绕的亮环）
      var arcs = [
        { rx: 1.05, rz: 0.30, ax: 1.05, az: 0.2 },
        { rx: 0.92, rz: 0.62, ax: 0.35, az: 0.9 }
      ];
      for (var a = 0; a < arcs.length; a++) {
        var A = arcs[a];
        var pA = null;
        for (var s2 = 0; s2 <= 88; s2++) {
          var ta = (s2 / 88) * TAU;
          var pa = { x: Math.cos(ta) * A.rx, y: Math.sin(ta) * 0.12, z: Math.sin(ta) * A.rz };
          pa = rotX(pa, A.ax); pa = rotZ(pa, A.az);
          pa = this._world(pa, spin * 0.8);
          var PA = api.proj({ x: pa.x * R, y: pa.y * R, z: pa.z * R });
          if (pA) {
            c.strokeStyle = '#5aa8ff'; c.globalAlpha = 0.05; c.lineWidth = 6;
            c.beginPath(); c.moveTo(pA.x, pA.y); c.lineTo(PA.x, PA.y); c.stroke();
            c.strokeStyle = '#a7d6ff'; c.globalAlpha = 0.20; c.lineWidth = 1.3;
            c.beginPath(); c.moveTo(pA.x, pA.y); c.lineTo(PA.x, PA.y); c.stroke();
          }
          pA = PA;
        }
        // 弧线流点
        var t2 = (api.time * 0.09 + a * 0.4) % 1 * TAU;
        var pf = { x: Math.cos(t2) * A.rx, y: Math.sin(t2) * 0.12, z: Math.sin(t2) * A.rz };
        pf = rotX(pf, A.ax); pf = rotZ(pf, A.az);
        pf = this._world(pf, spin * 0.8);
        var PF = api.proj({ x: pf.x * R, y: pf.y * R, z: pf.z * R });
        api.glow(PF.x, PF.y, R * 0.09, '#bfe4ff', 0.22);
      }

      // 2b) 斜向彗星光带：一条明亮光带绕球飞行，拖着渐隐尾迹（参考图斜向亮带的动感）
      var head = (api.time * 0.055) % 1;                 // 光带头部沿轨道进度
      var trailN = 40;
      var cometPrev = null;
      for (var q = 0; q <= trailN; q++) {
        var back = q / trailN * 0.34;                     // 尾迹长度占轨道 34%
        var tc = ((head - back) % 1 + 1) % 1 * TAU;
        var pc = { x: Math.cos(tc) * 1.02, y: Math.sin(tc) * 0.14, z: Math.sin(tc) * 0.34 };
        pc = rotX(pc, 1.0); pc = rotZ(pc, 0.5);
        pc = this._world(pc, spin * 0.8);
        var PC = api.proj({ x: pc.x * R, y: pc.y * R, z: pc.z * R });
        var fade = 1 - q / trailN;                        // 头亮尾淡
        if (cometPrev) {
          c.strokeStyle = '#7cc4ff'; c.globalAlpha = 0.30 * fade; c.lineWidth = 8 * fade + 0.6;
          c.beginPath(); c.moveTo(cometPrev.x, cometPrev.y); c.lineTo(PC.x, PC.y); c.stroke();
          c.strokeStyle = '#eaf8ff'; c.globalAlpha = 0.55 * fade; c.lineWidth = 2.0 * fade + 0.4;
          c.beginPath(); c.moveTo(cometPrev.x, cometPrev.y); c.lineTo(PC.x, PC.y); c.stroke();
        }
        cometPrev = PC;
      }
      api.glow(cometPrev.x, cometPrev.y, R * 0.16, '#dff2ff', 0.30);

      // 3) 中心蓝白亮核 + 呼吸
      var pulse = 1 + 0.06 * Math.sin(api.time * 1.5);
      api.glow(cx, cy, R * 0.34 * pulse, '#4aa0ff', 0.20);
      api.glow(cx, cy, R * 0.18 * pulse, '#8fdcff', 0.32);
      api.glow(cx, cy, R * 0.075 * pulse, '#ffffff', 0.55);

      // 4) 中心放射线（星爆，从亮核射向记忆点）
      for (var r0 = 0; r0 < points.length; r0++) {
        var rp = points[r0];
        c.globalAlpha = (0.012 + rp.sal * 0.03) * rp.t;
        c.strokeStyle = rp.color; c.lineWidth = 0.5;
        c.beginPath(); c.moveTo(cx, cy); c.lineTo(rp.x, rp.y); c.stroke();
      }

      // 5) 记忆光点：柔光 + 色核 + 白芯（可点选）
      for (var z = 0; z < points.length; z++) {
        var pt = points[z], rad = pt.r, dp = pt.depth, t = pt.t;
        api.glow(pt.x, pt.y, rad * 3.4, pt.color, (0.22 + dp * 0.3) * t);
        c.globalAlpha = clamp((0.72 + dp * 0.26) * t, 0, 1);
        c.fillStyle = pt.color;
        c.beginPath(); c.arc(pt.x, pt.y, Math.max(0.9, rad * 0.72), 0, TAU); c.fill();
        c.globalAlpha = clamp((0.9 + dp * 0.08) * t, 0, 1);
        c.fillStyle = '#ffffff';
        c.beginPath(); c.arc(pt.x - rad * 0.12, pt.y - rad * 0.12, Math.max(0.5, rad * 0.24), 0, TAU); c.fill();
      }
      c.restore();
    },

    dispose: function () { this._frame = null; }
  });
})();
