"use strict";

/**
 * K437–K456：Electron「场合感礼仪」纯策略函数（不依赖 electron，便于 Node 单测）。
 *
 * 输入后端 /api/pet/etiquette 的 payload：
 *   {ok, enabled, scene, mode, hide}
 * 规则：
 *  - payload 缺失 / ok===false / 无法解析：一律 idle（fail-safe，绝不因为识别失败藏桌宠）。
 *  - enabled && hide 且当前没有手动绕过：hide 一次；进入 bypass 的同一场合不再反复隐藏。
 *  - 不再 hide（离开场合 / 用户把规则改回安静或照常 / 关闭场合礼仪）：show 一次，只恢复 hide
 *    当时记录为可见的窗口（restore.mini/chat/overlay）。
 *  - 用户让路期间手动打开桌宠：调用 bypass()，当前场合内保持可见；场景变化后自动失效。
 */

function createState() {
  return {
    hidden: false,
    scene: "",
    mode: "",
    bypassScene: "",
    restore: { mini: false, chat: false, overlay: false },
  };
}

function normalize(payload) {
  if (!payload || typeof payload !== "object" || payload.ok === false) return null;
  const enabled = !!payload.enabled;
  const hide = !!(enabled && payload.hide);
  return {
    enabled: enabled,
    scene: String(payload.scene || "free"),
    mode: String(payload.mode || "free"),
    hide: hide,
  };
}

function decide(state, payload) {
  const prev = Object.assign(createState(), state || {});
  prev.restore = Object.assign({ mini: false, chat: false, overlay: false }, prev.restore || {});
  const p = normalize(payload);
  if (!p) {
    return { state: prev, action: { type: "idle", scene: prev.scene, mode: prev.mode, restore: prev.restore } };
  }
  if (prev.bypassScene && p.scene !== prev.bypassScene) prev.bypassScene = "";
  const shouldHide = p.hide && !prev.bypassScene;
  if (shouldHide && !prev.hidden) {
    const next = Object.assign({}, prev, { hidden: true, scene: p.scene, mode: p.mode });
    return { state: next, action: { type: "hide", scene: p.scene, mode: p.mode } };
  }
  if (!shouldHide && prev.hidden) {
    const restore = Object.assign({ mini: false, chat: false, overlay: false }, prev.restore || {});
    const next = Object.assign({}, prev, {
      hidden: false, scene: p.scene, mode: p.mode,
      restore: { mini: false, chat: false, overlay: false },
    });
    return { state: next, action: { type: "show", scene: p.scene, mode: p.mode, restore: restore } };
  }
  const next = Object.assign({}, prev, { scene: p.scene, mode: p.mode });
  return { state: next, action: { type: "idle", scene: p.scene, mode: p.mode, restore: next.restore } };
}

function bypass(state, scene) {
  const prev = Object.assign(createState(), state || {});
  return Object.assign({}, prev, {
    hidden: false,
    bypassScene: String(scene || prev.scene || "free"),
    restore: { mini: false, chat: false, overlay: false },
  });
}

module.exports = { createState, normalize, decide, bypass };