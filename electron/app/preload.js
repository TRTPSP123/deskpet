// 只暴露窗口控制 + 选素材文件夹，别的一概不给页面
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("deskpetWin", {
  isElectron: true,
  minimize: () => ipcRenderer.send("win:minimize"),
  // 2026-12-07：close 现在是"收进托盘"，不是退出（真退出走 quitApp）
  close: () => ipcRenderer.send("win:close"),
  hideToTray: () => ipcRenderer.send("win:hide-all"),
  openRoom: () => ipcRenderer.send("win:open-room"),
  // 2026-12-07：房间窗顶栏那个「▭」——开迷你窗，同时把房间窗收起来
  enterMini: () => ipcRenderer.send("win:enter-mini"),
  showMini: () => ipcRenderer.send("mini:show"),
  hideMiniWindow: () => ipcRenderer.send("mini:hide"),
  // K334：迷你窗新形态——桌宠独立小窗 + 旁边对话侧栏
  miniShowChat: () => ipcRenderer.send("mini:show-chat"),
  miniHideChat: () => ipcRenderer.send("mini:hide-chat"),
  miniOpenRoom: () => ipcRenderer.send("mini:open-room"),
  openCare: () => ipcRenderer.send("win:open-care"),
  onOpenCare: (cb) => { if (typeof cb === "function") ipcRenderer.on("win:open-care", () => cb()); },
  // K657：打开专注舱面板（迷你窗菜单 / 托盘 / 到点通知点击）
  openFocus: () => ipcRenderer.send("win:open-focus"),
  onOpenFocus: (cb) => { if (typeof cb === "function") ipcRenderer.on("win:open-focus", () => cb()); },
  // K335：主进程在对话窗收起后通知桌宠窗清掉气泡/说话点/卡片，只留桌宠
  onMiniQuiet: (cb) => { if (typeof cb === "function") ipcRenderer.on("mini:quiet", () => cb()); },
  // K477：主进程把贴边躲一躲的状态（左/右、躲/出）同步给迷你窗
  onMiniEdge: (cb) => { if (typeof cb === "function") ipcRenderer.on("mini:edge", (_e, msg) => cb(msg || {})); },
  // K656：窗口最小化/隐藏/恢复的显式可见性事件（Electron 下 document.hidden 不一定跟着变）
  onWindowVisibility: (cb) => { if (typeof cb === "function") ipcRenderer.on("win:visibility", (_e, msg) => cb(msg || {})); },
  // K656：主进程只读本机光标方向，发给桌宠做轻微转头/注意（不保存、不联网）
  onPetCursor: (cb) => { if (typeof cb === "function") ipcRenderer.on("pet:cursor", (_e, msg) => cb(msg || {})); },
  miniIgnore: (ignore) => ipcRenderer.send("mini:ignore", !!ignore),
  miniDragStart: () => ipcRenderer.send("mini:drag-start"),
  miniDragMove: () => ipcRenderer.send("mini:drag-move"),
  miniDragEnd: () => ipcRenderer.send("mini:drag-end"),
  // I-1 透明桌宠窗：只留桌宠在桌面（可选模式）
  enterOverlay: () => ipcRenderer.send("overlay:enter"),
  overlayIgnore: (ignore) => ipcRenderer.send("overlay:ignore", !!ignore),
  overlayDragStart: () => ipcRenderer.send("overlay:drag-start"),
  overlayDragMove: () => ipcRenderer.send("overlay:drag-move"),
  overlayDragEnd: () => ipcRenderer.send("overlay:drag-end"),
  overlayShowRoom: () => ipcRenderer.send("overlay:show-room"),
  overlayHide: () => ipcRenderer.send("overlay:hide"),
  quitApp: () => ipcRenderer.send("app:quit"),
  // 桌面图标丢了/被删了，点一下就补回来（托盘菜单里也有同一个）
  restoreDesktopIcon: () => ipcRenderer.invoke("shortcut:ensure"),
  pickPetpackFolder: () => ipcRenderer.invoke("petpack:pick"),
  // 开机自启：真正写注册表的是外壳进程，页面只负责说"开/关"
  setAutostart: (on) => ipcRenderer.invoke("autostart:set", !!on),
  getAutostart: () => ipcRenderer.invoke("autostart:get"),
});
