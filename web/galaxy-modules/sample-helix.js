/* 示例外挂渲染器：记忆双螺旋
 * 协议：deskpet.galaxy-renderer/1
 * 用途是验证接口，不默认上架；?style=sample-helix 可直接预览。
 */
(function () {
  'use strict';
  var GM = window.GalaxyModules;
  if (!GM) return;

  function ceilDiv(a, b) { return Math.ceil(a / b); }
  function alphaFor(api, e) {
    if (e.t == null) return 1;
    return e.t <= api.reveal + .012 ? 1 : 0;
  }

  GM.register({
    schema: 'deskpet.galaxy-renderer/1',
    id: 'sample-helix',
    label: '示例·记忆螺旋',
    version: '1.0.0',
    author: 'DeskPet',
    theme: 'dark',

    init: function (api) {
      this._t0 = api.time;
    },

    layout: function (api) {
      var n = api.events.length;
      if (!n) return [];
      var M = Math.min(api.width, api.height);
      var R = M * .245;
      var H = M * .31;
      var t = api.time * .16 + api.spin * .32;
      var pts = [];
      var strands = [0, 0];
      for (var i = 0; i < n; i++) strands[i % 2]++;
      var seen = [0, 0];

      for (var k = 0; k < n; k++) {
        var e = api.events[k];
        if (!alphaFor(api, e)) continue;
        var s = k % 2;
        var u = strands[s] <= 1 ? .5 : seen[s] / (strands[s] - 1);
        seen[s]++;
        var a = u * Math.PI * 2.25 + t + (s ? Math.PI : 0) + api.hash(k) * .08;
        var localR = R * (.78 + .22 * Math.sin(u * Math.PI));
        var x = Math.cos(a) * localR;
        var z = Math.sin(a) * localR;
        var y = (u - .5) * H;
        var P = api.proj({ x: x, y: y, z: z });
        var depth = Math.max(0, Math.min(1, P.depth));
        pts.push({
          i: k, x: P.x, y: P.y, depth: depth,
          r: Math.max(1.1, (1.0 + (e.sal || .5) * 3.4) * (.62 + depth * .55)),
          tag: e.tag, strand: s, u: u, tp: P
        });
      }
      return pts;
    },

    draw: function (api, pts) {
      if (!pts.length) return;
      var c = api.ctx;
      c.save();
      c.globalCompositeOperation = 'lighter';
      c.lineCap = 'round';

      // 用同一条链上的相邻事件连成螺旋；“碱基对”横线把两股链扣在一起。
      var byStrand = [[], []];
      pts.forEach(function (p) { byStrand[p.strand].push(p); });
      for (var s = 0; s < 2; s++) {
        var arr = byStrand[s];
        for (var i = 1; i < arr.length; i++) {
          var a = arr[i - 1], b = arr[i];
          var col = api.tagColor[a.tag] || '#9ecbff';
          c.strokeStyle = col;
          c.globalAlpha = .16 + .20 * ((a.depth + b.depth) * .5);
          c.lineWidth = 1.0 + (a.depth + b.depth) * .5;
          c.beginPath();
          c.moveTo(a.x, a.y);
          c.lineTo(b.x, b.y);
          c.stroke();
        }
      }

      var pairs = Math.min(byStrand[0].length, byStrand[1].length);
      for (var j = 0; j < pairs; j += 3) {
        var a = byStrand[0][j], b = byStrand[1][j];
        var col = api.tagColor[a.tag] || '#9ecbff';
        c.strokeStyle = col;
        c.globalAlpha = .12 + .16 * ((a.depth + b.depth) * .5);
        c.lineWidth = .9;
        c.beginPath();
        c.moveTo(a.x, a.y);
        c.lineTo(b.x, b.y);
        c.stroke();
      }

      // 星点：外发光 + 实心核；点的大小由记忆权重决定。
      pts.forEach(function (p) {
        var col = api.tagColor[p.tag] || '#9ecbff';
        var rad = p.r * 2.8;
        api.glow(p.x, p.y, rad, col, .26 + p.depth * .32);
        c.globalAlpha = .72 + p.depth * .25;
        c.fillStyle = col;
        c.beginPath();
        c.arc(p.x, p.y, Math.max(1.1, p.r * .74), 0, Math.PI * 2);
        c.fill();
        c.globalAlpha = .92;
        c.fillStyle = '#fff';
        c.beginPath();
        c.arc(p.x - p.r * .12, p.y - p.r * .12, Math.max(.5, p.r * .22), 0, Math.PI * 2);
        c.fill();
      });

      c.restore();
    },

    dispose: function () {}
  });
})();
