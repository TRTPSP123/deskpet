// K334：迷你窗「桌宠小窗 + 侧栏对话窗」停靠算法机器验收（纯 Node，不启动 Electron）
"use strict";
const assert = require("assert");
const path = require("path");
const L = require(path.join(__dirname, "..", "electron", "app", "mini-layout.js"));
const results = [];
function ck(name, cond, detail) {
  results.push({ name, ok: !!cond, detail });
  console.log((cond ? "PASS " : "FAIL ") + name + (detail ? " | " + JSON.stringify(detail) : ""));
}

// A：桌宠在右下角，右边放不下 → 对话栏停到左边，底边对齐宠物底边
(function () {
  const work = { x: 0, y: 0, width: 1920, height: 1040 };
  const pet = { x: 1604, y: 628, width: L.MINI_PET_W, height: L.MINI_PET_H };
  const b = L.dockMiniChatBounds(pet, work);
  ck("A_right_edge_docks_left",
     b.side === "left" && b.x === 1306 && b.y === 552 && b.width === 344 && b.height === 470
     && b.x + b.width + L.MINI_GAP === pet.x + L.MINI_PET_VISIBLE_LEFT,
     b);
})();

// B：桌宠在左侧，右边有空间 → 对话栏停在右边
(function () {
  const work = { x: 0, y: 0, width: 1920, height: 1040 };
  const pet = { x: 20, y: 500, width: L.MINI_PET_W, height: L.MINI_PET_H };
  const b = L.dockMiniChatBounds(pet, work);
  ck("B_left_edge_docks_right",
     b.side === "right" && b.x === 274 && b.y === 424
     && b.x === pet.x + L.MINI_PET_VISIBLE_RIGHT + L.MINI_GAP,
     b);
})();

// C：桌宠靠近屏幕顶部 → 对话栏 y 被夹到工作区内，不跑出屏幕
(function () {
  const work = { x: 0, y: 0, width: 1920, height: 1040 };
  const pet = { x: 900, y: 0, width: L.MINI_PET_W, height: L.MINI_PET_H };
  const b = L.dockMiniChatBounds(pet, work);
  ck("C_top_clamped", b.y === 8 && b.side === "right" && b.y >= work.y, b);
})();

// D：多显示器副屏（工作区 x 不为 0）也只在当前工作区内
(function () {
  const work = { x: 1920, y: 0, width: 1280, height: 984 };
  const pet = { x: 1920 + 950, y: 560, width: L.MINI_PET_W, height: L.MINI_PET_H };
  const b = L.dockMiniChatBounds(pet, work);
  ck("D_second_monitor_right_edge_left",
     b.side === "left" && b.x >= work.x + 8 && b.x + b.width <= work.x + work.width
     && b.y + b.height <= work.y + work.height,
     b);
})();

// E：极端窄工作区也不越界
(function () {
  const work = { x: 0, y: 0, width: 360, height: 500 };
  const pet = { x: 30, y: 50, width: L.MINI_PET_W, height: L.MINI_PET_H };
  const b = L.dockMiniChatBounds(pet, work);
  ck("E_narrow_workarea_clamped",
     b.x >= 8 && b.x + b.width <= work.width - 8
     && b.y >= 8 && b.y + b.height <= work.height - 8,
     b);
})();

// F：尺寸常量与 main.js / mini.html 约定一致
(function () {
  const fs = require("fs");
  const main = fs.readFileSync(path.join(__dirname, "..", "electron", "app", "main.js"), "utf8");
  const mini = fs.readFileSync(path.join(__dirname, "..", "web", "mini.html"), "utf8");
  const ok = L.MINI_PET_W === 300 && L.MINI_PET_H === 400 && L.MINI_CHAT_W === 344 && L.MINI_CHAT_H === 470
    && main.includes("dockMiniChatBounds") && main.includes("mini:show-chat") && main.includes("mini_chat.html")
    && main.includes("setIgnoreMouseEvents(true, { forward: true })")
    && mini.includes("left:50px") && mini.includes("bottom:8px") && mini.includes("width:200px") && mini.includes("height:200px");
  ck("F_contract_constants", ok, { pet: [L.MINI_PET_W, L.MINI_PET_H], chat: [L.MINI_CHAT_W, L.MINI_CHAT_H] });
})();

const passed = results.filter(r => r.ok).length;
console.log(`RESULT ${passed}/${results.length}`);
process.exit(passed === results.length ? 0 : 1);