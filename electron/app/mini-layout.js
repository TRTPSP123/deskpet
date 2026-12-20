// K334：迷你窗的两个窗口（桌宠独立小窗 + 侧栏对话窗）的尺寸与停靠算法。
// 纯函数、无 Electron 依赖，方便 node 直接做机器验收。
"use strict";

const MINI_PET_W = 300;     // 透明桌宠小窗画布宽（宠物可见区域在正中约 200px）
const MINI_PET_H = 400;     // 透明桌宠小窗画布高（菜单/卡片在上，宠物在下）
const MINI_PET_VISIBLE_LEFT = 50;
const MINI_PET_VISIBLE_RIGHT = 250;
const MINI_CHAT_W = 344;
const MINI_CHAT_H = 470;
const MINI_GAP = 4;         // 对话栏与宠物之间的缝
const MINI_EDGE = 8;        // 离工作区边缘至少留一点

function clamp(v, lo, hi) {
  if (hi < lo) return lo;
  return Math.max(lo, Math.min(hi, v));
}

/**
 * 把对话侧栏停靠在桌宠窗口的旁边：优先右边，右边放不下就左边，都放不下就贴工作区右缘。
 * 只依赖工作区坐标（DIP），返回 { x, y, width, height, side }。
 */
function dockMiniChatBounds(pet, work, w = MINI_CHAT_W, h = MINI_CHAT_H) {
  const visLeft = pet.x + MINI_PET_VISIBLE_LEFT;
  const visRight = pet.x + MINI_PET_VISIBLE_RIGHT;
  const petBottom = pet.y + pet.height - 6;
  const rightX = visRight + MINI_GAP;
  const leftX = visLeft - w - MINI_GAP;
  const workRight = work.x + work.width;
  const workBottom = work.y + work.height;
  const rightFits = rightX + w <= workRight;
  const leftFits = leftX >= work.x;
  let side = "right";
  let x;
  if (rightFits) {
    x = rightX;
  } else if (leftFits) {
    side = "left";
    x = leftX;
  } else {
    // 极端窄的工作区：哪边都放不下时靠右贴边，至少保证整个对话窗在工作区内。
    side = rightX + w <= workRight ? "right" : "left";
    x = workRight - w - MINI_EDGE;
  }
  x = clamp(x, work.x + MINI_EDGE, workRight - w - MINI_EDGE);
  // 对话栏底边和宠物底边对齐，窗口太高就往工作区里收。
  let y = petBottom - h;
  y = clamp(y, work.y + MINI_EDGE, workBottom - h - MINI_EDGE);
  return { x: Math.round(x), y: Math.round(y), width: w, height: h, side };
}

module.exports = {
  MINI_PET_W, MINI_PET_H, MINI_PET_VISIBLE_LEFT, MINI_PET_VISIBLE_RIGHT,
  MINI_CHAT_W, MINI_CHAT_H, MINI_GAP, MINI_EDGE,
  clamp, dockMiniChatBounds,
};