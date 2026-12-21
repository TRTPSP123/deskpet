// K477 贴边躲一躲：纯算法 + 三处接线静态契约（Node，不启动 Electron）
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const L = require(path.join(__dirname, "..", "electron", "app", "mini-layout.js"));
const E = require(path.join(__dirname, "..", "electron", "app", "edge-dock.js"));
const ROOT = path.resolve(__dirname, "..");
const results = [];
function ck(name, cond, detail) {
  results.push({ name, ok: !!cond, detail: detail === undefined ? "" : detail });
  console.log((cond ? "PASS " : "FAIL ") + name + (detail !== undefined ? " | " + JSON.stringify(detail) : ""));
}

const W = { x: 0, y: 0, width: 1920, height: 1040 };

// E1 常量与「只露 64px」的几何自洽（贴边时窗口有 50px 在屏幕外，按屏幕坐标算）
(function () {
  const l = E.peekShift("left"), r = E.peekShift("right");
  const petW = L.MINI_PET_VISIBLE_RIGHT - L.MINI_PET_VISIBLE_LEFT; // 200
  // 左贴：窗口屏幕 x=-50；窗口在屏幕内的页内区间 [50,300]；桌宠页内 [-86,114] → 屏幕可见 [0,64]=64px
  const lw = E.tuckedBounds({ x: 0, y: 500, width: L.MINI_PET_W, height: L.MINI_PET_H }, W, "left");
  const lPage = [L.MINI_PET_VISIBLE_LEFT + l, L.MINI_PET_VISIBLE_RIGHT + l];
  const lScreenVis = [Math.max(0, lw.x + lPage[0]), Math.min(W.x + W.width, lw.x + lPage[1])];
  // 右贴：窗口屏幕 x=1670；屏幕内页内区间 [0,250]；桌宠页内 [186,386] → 屏幕可见 [1856,1920]=64px
  const rw = E.tuckedBounds({ x: 1900, y: 500, width: L.MINI_PET_W, height: L.MINI_PET_H }, W, "right");
  const rPage = [L.MINI_PET_VISIBLE_LEFT + r, L.MINI_PET_VISIBLE_RIGHT + r];
  const rScreenVis = [Math.max(W.x, rw.x + rPage[0]), Math.min(W.x + W.width, rw.x + rPage[1])];
  ck("E1_constants_and_peek_geometry",
    E.EDGE_SNAP_PX === 44 && E.EDGE_PEEK_PX === 64 && l === -136 && r === 136
    && lw.x === -50 && rw.x === 1670
    && lScreenVis[1] - lScreenVis[0] === 64 && rScreenVis[1] - rScreenVis[0] === 64
    && lScreenVis[0] === 0 && rScreenVis[1] === 1920,
    { snap: E.EDGE_SNAP_PX, peek: E.EDGE_PEEK_PX, left: l, right: r, lw: lw.x, rw: rw.x,
      lScreenVis, rScreenVis, petW });
})();

// E2 松手吸附判定：只看可见桌宠到左右缘的距离
(function () {
  const mk = (x) => ({ x, y: 500, width: L.MINI_PET_W, height: L.MINI_PET_H });
  ck("E2a_free_center_no_snap", E.decideEdge(mk(900), W) === "", E.edgeGaps(mk(900), W));
  ck("E2b_inside_left_no_snap", E.decideEdge(mk(200), W) === "", { gap: E.edgeGaps(mk(200), W) });
  ck("E2c_near_left_snaps", E.decideEdge(mk(-20), W) === "left", E.edgeGaps(mk(-20), W));
  ck("E2d_exact_left_boundary", E.decideEdge(mk(-6), W) === "left" && E.decideEdge(mk(-5), W) === "", { at: E.edgeGaps(mk(-6), W), out: E.edgeGaps(mk(-5), W) });
  ck("E2e_near_right_snaps", E.decideEdge(mk(1670), W) === "right", E.edgeGaps(mk(1670), W));
  ck("E2f_far_from_right_no_snap", E.decideEdge(mk(1604), W) === "", E.edgeGaps(mk(1604), W));
  ck("E2g_invalid_work_empty", E.decideEdge(mk(-50), { x: 0, y: 0, width: 0, height: 0 }) === "", "");
})();

// E3 贴边后窗口坐标：可见桌宠外沿与工作区齐平，纵向不越界
(function () {
  const a = E.dropOnEdge({ x: -40, y: 500, width: 300, height: 400 }, W);
  ck("E3a_left_flush", a.snapped && a.edge === "left" && a.tucked === true && a.bounds.x === -50 && a.bounds.y === 500, a);
  const b = E.dropOnEdge({ x: 1700, y: -80, width: 300, height: 400 }, W);
  ck("E3b_right_flush_top_clamped", b.snapped && b.edge === "right" && b.bounds.x === 1670 && b.bounds.y === 0, b);
  const c = E.dropOnEdge({ x: 1900, y: 1000, width: 300, height: 400 }, W);
  ck("E3c_bottom_clamped", c.edge === "right" && c.bounds.y === 640, c);
  const d = E.dropOnEdge({ x: 800, y: 300, width: 300, height: 400 }, W);
  ck("E3d_center_stays_untucked", d.snapped === false && d.edge === "" && d.tucked === false && d.bounds.x === 800, d);
})();

// E4 多显示器副屏：坐标按副屏工作区算，不拉回主屏
(function () {
  const w2 = { x: 1920, y: 0, width: 1280, height: 984 };
  const a = E.dropOnEdge({ x: 1920 + 1280 - 250 - 20, y: 600, width: 300, height: 400 }, w2);
  ck("E4a_second_monitor_right", a.edge === "right" && a.bounds.x === 1920 + 1280 - 250 && a.bounds.y === 584, a);
  const b = E.dropOnEdge({ x: 1920 - 20, y: 10, width: 300, height: 400 }, w2);
  ck("E4b_second_monitor_left", b.edge === "left" && b.bounds.x === 1920 - 50 && b.bounds.y === 10, b);
})();

// E5 托盘切换：没贴边→就近贴；已贴边→躲/出互换
(function () {
  const a = E.toggleTuck({ x: 1400, y: 500, width: 300, height: 400 }, W, { edge: "", tucked: false });
  ck("E5a_no_edge_tucks_nearest_right", a.edge === "right" && a.tucked === true && a.bounds.x === 1670, a);
  const b = E.toggleTuck(a.bounds, W, { edge: "right", tucked: true });
  ck("E5b_tuck_toggles_out", b.edge === "right" && b.tucked === false && b.bounds.x === 1670, b);
  const c = E.toggleTuck(b.bounds, W, { edge: "right", tucked: false });
  ck("E5c_out_toggles_back_tucked", c.edge === "right" && c.tucked === true, c);
  const d = E.toggleTuck({ x: 100, y: 500, width: 300, height: 400 }, W, { edge: "", tucked: false });
  ck("E5d_no_edge_left_side", d.edge === "left" && d.tucked === true && d.bounds.x === -50, d);
})();

// E6 启动恢复：保存了合法 edge 就复位到对应边；坏数据静默兜底
(function () {
  const a = E.restoreDock({ x: 500, y: -10, edge: "left", tucked: true }, W);
  ck("E6a_restore_left_tucked", a.x === -50 && a.y === 0 && a.edge === "left" && a.tucked === true, a);
  const b = E.restoreDock({ x: 500, y: 500, edge: "right", tucked: false }, W);
  ck("E6b_restore_right_peeked", b.x === 1670 && b.y === 500 && b.edge === "right" && b.tucked === false, b);
  const c = E.restoreDock({ x: 500, y: 500, edge: "bogus", tucked: true }, W);
  ck("E6c_bad_edge_falls_back_visible", c.x === 500 && c.edge === "" && c.tucked === false, c);
  ck("E6d_invalid_saved_null", E.restoreDock(null, W) === null && E.restoreDock({ x: "a", y: 1 }, W) === null, "");
})();

// E7 三处接线静态契约（main / preload / mini.html 的样式与桥）
(function () {
  const main = fs.readFileSync(path.join(ROOT, "electron", "app", "main.js"), "utf8");
  const pre = fs.readFileSync(path.join(ROOT, "electron", "app", "preload.js"), "utf8");
  const mini = fs.readFileSync(path.join(ROOT, "web", "mini.html"), "utf8");
  const needMain = ['require("./edge-dock")', 'mini:edge', 'dropOnEdge', 'toggleTuck', 'restoreDock',
    '贴边躲一躲', '让它出来', 'sendMiniEdge', 'toggleMiniEdge', 'miniDock'];
  const missMain = needMain.filter((s) => !main.includes(s));
  const missPre = ['onMiniEdge', '"mini:edge"'].filter((s) => !pre.includes(s));
  const needMini = ['onMiniEdge', 'window.__miniEdgeState', 'translateX(-136px)', 'translateX(136px)',
    'edge-left', 'edge-right', 'edge-tucked', 'deskpet.edge.hint', '碰一下我就出来', '50 + EDGE_PEEK_PX + 10', '250 - EDGE_PEEK_PX - 10', 'scale: -1 1'];
  const missMini = needMini.filter((s) => !mini.includes(s));
  ck("E7_static_contract", missMain.length === 0 && missPre.length === 0 && missMini.length === 0,
    { missMain, missPre, missMini });
})();

const passed = results.filter(r => r.ok).length;
const out = { suite: "k477_edge_dock", ranAt: new Date().toISOString(), passed, total: results.length, results };
const outFile = path.join(ROOT, "eval", "autonomy", "k477_edge_dock.json");
fs.mkdirSync(path.dirname(outFile), { recursive: true });
fs.writeFileSync(outFile, JSON.stringify(out, null, 2), "utf8");
console.log(`RESULT ${passed}/${results.length} -> ${outFile}`);
process.exit(passed === results.length ? 0 : 1);