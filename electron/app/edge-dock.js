// K477：贴边躲一躲（不挡工作区）纯算法，无 Electron 依赖，方便 node 直接机器验收。
// 约定（与 mini-layout.js / web/mini.html 保持一致）：
//   桌宠小窗 300×400；真正可见的桌宠在窗口内 x=[50,250]、底边距 8px（200×200 的区域）。
//   贴到左/右工作区边缘后，窗口不动；渲染层把桌宠滑出屏幕，只留 EDGE_PEEK_PX 像素「探个头」。
"use strict";

const {
  MINI_PET_W, MINI_PET_H, MINI_PET_VISIBLE_LEFT, MINI_PET_VISIBLE_RIGHT, clamp,
} = require("./mini-layout");

const EDGE_SNAP_PX = 44;   // 拖到离工作区左/右缘 44px 以内就吸附
const EDGE_PEEK_PX = 64;   // 躲起来后只露 64px 小半边

function normEdge(edge) {
  return edge === "left" || edge === "right" ? edge : "";
}

function sizeOf(bounds) {
  return {
    x: Math.round(Number(bounds && bounds.x) || 0),
    y: Math.round(Number(bounds && bounds.y) || 0),
    width: Math.max(1, Math.round(Number(bounds && bounds.width) || MINI_PET_W)),
    height: Math.max(1, Math.round(Number(bounds && bounds.height) || MINI_PET_H)),
  };
}

/** 可见桌宠相对工作区左右缘的距离（负数表示已经探出工作区）。 */
function edgeGaps(bounds, work) {
  const b = sizeOf(bounds);
  const leftGap = (b.x + MINI_PET_VISIBLE_LEFT) - work.x;
  const rightGap = (work.x + work.width) - (b.x + MINI_PET_VISIBLE_RIGHT);
  return { leftGap, rightGap };
}

/**
 * 松手时判断是否贴边：只看可见桌宠离左右工作区边缘的距离，不看透明窗口。
 * 返回 "left" / "right" / ""；两边都在阈值内时选更近的一边（平手靠左）。
 */
function decideEdge(bounds, work, snapPx = EDGE_SNAP_PX) {
  if (!work || !(work.width > 0) || !(work.height > 0)) return "";
  const g = edgeGaps(bounds, work);
  const nearLeft = g.leftGap <= snapPx;
  const nearRight = g.rightGap <= snapPx;
  if (nearLeft && (!nearRight || g.leftGap <= g.rightGap)) return "left";
  if (nearRight) return "right";
  return "";
}

/** 贴边后窗口的位置：把可见桌宠的外沿正好对齐工作区左/右缘，纵向夹在工作区内。 */
function tuckedBounds(bounds, work, edge) {
  const b = sizeOf(bounds);
  const side = normEdge(edge);
  if (!side) return { x: b.x, y: b.y, width: b.width, height: b.height };
  const x = side === "left"
    ? work.x - MINI_PET_VISIBLE_LEFT
    : work.x + work.width - MINI_PET_VISIBLE_RIGHT;
  const maxY = work.y + work.height - b.height;
  const y = clamp(b.y, work.y, maxY);
  return { x: Math.round(x), y: Math.round(y), width: b.width, height: b.height };
}

/** 拖动松手：靠近边缘就吸过去并进入「躲起来」，否则保持原地、取消贴边。 */
function dropOnEdge(bounds, work) {
  const b = sizeOf(bounds);
  const edge = decideEdge(b, work);
  if (!edge) return { edge: "", tucked: false, snapped: false, bounds: b };
  return { edge, tucked: true, snapped: true, bounds: tuckedBounds(b, work, edge) };
}

/** 托盘菜单切换：已贴边就「躲起来 / 让它出来」互换；没贴边就按桌宠靠哪边近，先贴过去再躲。 */
function toggleTuck(bounds, work, dock) {
  const b = sizeOf(bounds);
  const cur = dock || {};
  let edge = normEdge(cur.edge);
  if (!edge) {
    const center = b.x + (MINI_PET_VISIBLE_LEFT + MINI_PET_VISIBLE_RIGHT) / 2;
    edge = center <= work.x + work.width / 2 ? "left" : "right";
  }
  const tucked = edge === cur.edge ? !cur.tucked : true;
  return { edge, tucked, bounds: tuckedBounds(b, work, edge) };
}

/** 启动恢复：只有保存了合法 edge 才复位到该边；tucked 缺省按 true（躲起来）。 */
function restoreDock(saved, work, width = MINI_PET_W, height = MINI_PET_H) {
  if (!saved || !Number.isFinite(Number(saved.x)) || !Number.isFinite(Number(saved.y))) return null;
  const edge = normEdge(saved.edge);
  const base = { x: Math.round(Number(saved.x)), y: Math.round(Number(saved.y)), width, height };
  if (!edge || !work) return { x: base.x, y: base.y, width, height, edge: "", tucked: false };
  const tucked = saved.tucked !== false;
  const pos = tuckedBounds(base, work, edge);
  return { x: pos.x, y: pos.y, width, height, edge, tucked };
}

/**
 * 躲起来时桌宠在页面里的水平位移（px）。负=往左滑，正=往右滑。
 * 注意：贴边时窗口本身有 MINI_PET_VISIBLE_LEFT=50px 在屏幕外（左贴）或右侧 50px 在屏幕外（右贴），
 * 所以页内可见桌宠宽 200px 里只留 EDGE_PEEK_PX 像素，需要滑出的距离是 200 - 64 = 136px，不是 186。
 */
function peekShift(edge, peekPx = EDGE_PEEK_PX) {
  const side = normEdge(edge);
  if (!side) return 0;
  const shift = (MINI_PET_VISIBLE_RIGHT - MINI_PET_VISIBLE_LEFT) - peekPx;
  return side === "left" ? -shift : shift;
}

module.exports = {
  EDGE_SNAP_PX, EDGE_PEEK_PX, normEdge, edgeGaps, decideEdge, tuckedBounds,
  dropOnEdge, toggleTuck, restoreDock, peekShift,
};