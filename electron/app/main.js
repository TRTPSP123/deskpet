// 小桌 · 主窗口外壳（Electron）
// 决策（2026-11-22 用户拍板）：
//   1) 用 Electron，不用 pywebview —— 自带固定 Chromium，"只在他机器上复现不了"的坑我们不接；
//   2) × 直接退出：关窗 = 把后端一起收掉，不留后台；
//   3) 「家」放在右侧形象栏下面，当一个小场景，不做成独立页面。
//
// 它不自己实现服务：先找已经在跑的 8600；没有就拉起同目录的 DeskPet.exe（DESKPET_NO_BROWSER=1）。
// 调试时设 DESKPET_URL 直接指向已有实例。

const { app, BrowserWindow, ipcMain, shell, screen, dialog, Tray, Menu, Notification } = require("electron");
const { spawn } = require("child_process");
const http = require("http");
const path = require("path");
const fs = require("fs");
const {
  MINI_PET_W, MINI_PET_H, MINI_CHAT_W, MINI_CHAT_H, dockMiniChatBounds,
} = require("./mini-layout");
const edgeDock = require("./edge-dock");
const etiquetteWatch = require("./etiquette-watch");

const DEFAULT_URL = "http://127.0.0.1:8600";
let win = null;
let miniWin = null;
let miniChatWin = null;      // K334：迷你桌宠旁边的对话侧栏（独立小窗，默认藏）
let miniDrag = null;
let miniDock = { edge: "", tucked: false };   // K477：贴边躲一躲（left/right + 是否躲起来）
let pendingMiniDock = null;                    // 迷你窗还没建时，托盘先点「贴边躲一躲」的初始位置
let overlayWin = null;       // 2026-12-17 I-1：透明置顶桌宠窗（可选模式，默认关）
let overlayDrag = null;
let tray = null;
let child = null;
let spawnedByUs = false;
let closing = false;          // 正在走"退出"这条路（不是收进托盘）
let saveBoundsTimer = null;
let miniSaveTimer = null;
let etiquetteState = etiquetteWatch.createState();
let etiquetteTimer = null;
let etiquettePolling = false;

function baseUrl() {
  return (process.env.DESKPET_URL || DEFAULT_URL).replace(/\/+$/, "");
}

// 迷你窗的位置：记住上次停在哪，和主窗口的 window-state.json 分开存
function miniStateFile() {
  return path.join(app.getPath("userData"), "mini-state.json");
}

function readMiniState() {
  try {
    const s = JSON.parse(fs.readFileSync(miniStateFile(), "utf8"));
    if (!s || typeof s !== "object") return null;
    const x = Number(s.x), y = Number(s.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    const edge = edgeDock.normEdge(s.edge);
    return { x: Math.round(x), y: Math.round(y), edge, tucked: !!edge && s.tucked !== false };
  } catch (e) { return null; }
}

function saveMiniState() {
  if (!miniWin || miniWin.isDestroyed()) return;
  try {
    const b = miniWin.getBounds();
    const file = miniStateFile();
    const tmp = file + ".tmp";
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(tmp, JSON.stringify({
      x: b.x, y: b.y, edge: miniDock.edge, tucked: !!miniDock.tucked,
    }), "utf8");
    fs.renameSync(tmp, file);
  } catch (e) { /* 记不住位置不影响用 */ }
}

// K477：把「贴边躲一躲」的状态发给迷你窗渲染层（CSS 负责滑出/探头）。
function sendMiniEdge() {
  if (!miniWin || miniWin.isDestroyed() || !miniWin.webContents || miniWin.webContents.isDestroyed()) return;
  try { miniWin.webContents.send("mini:edge", { edge: miniDock.edge, tucked: !!miniDock.tucked }); } catch (e) {}
}

// 工作区坐标统一折算成 DIP（和 primaryWorkDip 同一套 150% 缩放兜底），支持副屏/多屏。
function workDipForDisplay(d) {
  const work = d.workArea;
  const sc = d.scaleFactor || 1;
  const dipW = d.size.width / sc;
  if (Math.abs(work.width - d.size.width) < 2 && Math.abs(dipW - d.size.width) > 2) {
    return { x: Math.round(work.x / sc), y: Math.round(work.y / sc),
      width: Math.round(work.width / sc), height: Math.round(work.height / sc) };
  }
  return work;
}

function workDipForBounds(bounds) {
  try {
    const d = screen.getDisplayMatching({
      x: Math.round(bounds.x), y: Math.round(bounds.y),
      width: Math.round(bounds.width), height: Math.round(bounds.height),
    });
    return workDipForDisplay(d);
  } catch (e) { return primaryWorkDip(); }
}

function dockMiniChatIfVisible() {
  if (miniChatWin && !miniChatWin.isDestroyed() && miniChatWin.isVisible()) dockMiniChat();
}

// 松手：靠近左/右缘就吸过去并躲起来；拖回中间就恢复正常、取消贴边。
function snapMiniEdgeOnDrop() {
  if (!miniWin || miniWin.isDestroyed()) return;
  const b = miniWin.getBounds();
  const work = workDipForBounds(b);
  const r = edgeDock.dropOnEdge(b, work);
  miniDock = { edge: r.edge, tucked: !!r.edge && r.tucked };
  if (r.snapped) {
    try { miniWin.setBounds(r.bounds); } catch (e) {}
    dockMiniChatIfVisible();
  }
  sendMiniEdge();
  saveMiniState();
  refreshTrayMenu();
}

// 托盘菜单「贴边躲一躲 / 让它出来」：没贴边时按桌宠靠哪边近先贴过去，再躲起来。
function toggleMiniEdge() {
  if (!miniWin || miniWin.isDestroyed()) {
    const work = primaryWorkDip();
    const b = { x: work.x + work.width - MINI_PET_W - 16, y: work.y + work.height - MINI_PET_H - 12,
      width: MINI_PET_W, height: MINI_PET_H };
    const r = edgeDock.toggleTuck(b, work, { edge: "", tucked: false });
    pendingMiniDock = { edge: r.edge, tucked: r.tucked, bounds: r.bounds };
    enterMini();
    refreshTrayMenu();
    return;
  }
  if (!miniWin.isVisible()) enterMini();
  const b = miniWin.getBounds();
  const work = workDipForBounds(b);
  const r = edgeDock.toggleTuck(b, work, miniDock);
  miniDock = { edge: r.edge, tucked: r.tucked };
  try { miniWin.setBounds(r.bounds); } catch (e) {}
  dockMiniChatIfVisible();
  sendMiniEdge();
  saveMiniState();
  refreshTrayMenu();
}

function overlayStateFile() {
  return path.join(app.getPath("userData"), "overlay-state.json");
}

function readOverlayState() {
  try {
    const s = JSON.parse(fs.readFileSync(overlayStateFile(), "utf8"));
    if (!s || typeof s !== "object") return null;
    const x = Number(s.x), y = Number(s.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x: Math.round(x), y: Math.round(y) };
  } catch (e) { return null; }
}

function saveOverlayState() {
  if (!overlayWin || overlayWin.isDestroyed()) return;
  try {
    const b = overlayWin.getBounds();
    const file = overlayStateFile();
    const tmp = file + ".tmp";
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(tmp, JSON.stringify({ x: b.x, y: b.y }), "utf8");
    fs.renameSync(tmp, file);
  } catch (e) { /* 记不住位置不影响用 */ }
}

// 记住用户手动调过的窗口位置和大小：默认的 84% 大窗只用于第一次启动。
// 读写都放在 userData 里，升级不会丢；写失败只记日志，不影响启动。
function windowStateFile() {
  return path.join(app.getPath("userData"), "window-state.json");
}

function readWindowState() {
  try {
    const s = JSON.parse(fs.readFileSync(windowStateFile(), "utf8"));
    if (!s || typeof s !== "object") return null;
    const n = Number(s.width), h = Number(s.height);
    if (!Number.isFinite(n) || !Number.isFinite(h) || n < 600 || h < 400) return null;
    return {
      width: Math.round(n),
      height: Math.round(h),
      x: Number.isFinite(Number(s.x)) ? Math.round(Number(s.x)) : null,
      y: Number.isFinite(Number(s.y)) ? Math.round(Number(s.y)) : null,
      maximized: !!s.maximized,
    };
  } catch (e) { return null; }
}

function fitWindowState(s, work, minW, minH) {
  const width = Math.max(minW, Math.min(Math.round(s.width), Math.max(minW, work.width - 40)));
  const height = Math.max(minH, Math.min(Math.round(s.height), Math.max(minH, work.height - 40)));
  let x = s.x;
  let y = s.y;
  if (x === null || y === null) {
    x = work.x + Math.round((work.width - width) / 2);
    y = work.y + Math.round((work.height - height) / 2);
  }
  // 换过显示器/改过缩放时，别把窗口留在屏幕外。
  if (x < work.x) x = work.x;
  if (y < work.y) y = work.y;
  if (x + width > work.x + work.width) x = Math.max(work.x, work.x + work.width - width);
  if (y + height > work.y + work.height) y = Math.max(work.y, work.y + work.height - height);
  return { width, height, x, y };
}

function saveWindowState() {
  if (!win || win.isDestroyed()) return;
  try {
    const maximized = win.isMaximized();
    const b = maximized ? win.getNormalBounds() : win.getBounds();
    if (!b || !b.width || !b.height) return;
    const data = {
      width: Math.round(b.width),
      height: Math.round(b.height),
      x: Math.round(b.x),
      y: Math.round(b.y),
      maximized,
    };
    const file = windowStateFile();
    const tmp = file + ".tmp";
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(tmp, JSON.stringify(data), "utf8");
    fs.renameSync(tmp, file);
  } catch (e) {
    try {
      const p = path.join(app.getPath("userData"), "renderer.log");
      fs.appendFileSync(p, `${new Date().toISOString()} save-window-state-failed ${e}\n`, "utf8");
    } catch (e2) { /* ignore */ }
  }
}

function scheduleSaveWindowState() {
  if (saveBoundsTimer) clearTimeout(saveBoundsTimer);
  saveBoundsTimer = setTimeout(() => { saveBoundsTimer = null; saveWindowState(); }, 500);
}

function httpGet(url, timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      res.resume();
      resolve({ ok: res.statusCode === 200 });
    });
    req.on("timeout", () => { req.destroy(); resolve({ ok: false }); });
    req.on("error", () => resolve({ ok: false }));
  });
}

// 取一小段 JSON（开机自启这类一两个字段的状态用）
function httpGetJson(url, timeoutMs = 2000) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      if (res.statusCode !== 200) { res.resume(); resolve(null); return; }
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (c) => { body += c; });
      res.on("end", () => {
        try { resolve(JSON.parse(body)); } catch (e) { resolve(null); }
      });
    });
    req.on("timeout", () => { req.destroy(); resolve(null); });
    req.on("error", () => resolve(null));
  });
}

function isEtiquetteHidden() {
  return !!(etiquetteState && etiquetteState.hidden);
}

// 用户让路期间主动叫出桌宠：本场合内不再反复隐藏，场景变了再恢复自动
function bypassEtiquetteIfHidden() {
  if (!isEtiquetteHidden()) return;
  etiquetteState = etiquetteWatch.bypass(etiquetteState, etiquetteState.scene);
  trayLog("etiquette manual-bypass scene=" + (etiquetteState.bypassScene || ""));
}

function applyEtiquettePayload(payload) {
  const res = etiquetteWatch.decide(etiquetteState, payload);
  etiquetteState = res.state;
  const a = res.action || {};
  if (a.type === "hide") {
    const restore = {
      mini: !!(miniWin && !miniWin.isDestroyed() && miniWin.isVisible()),
      chat: !!(miniChatWin && !miniChatWin.isDestroyed() && miniChatWin.isVisible()),
      overlay: !!(overlayWin && !overlayWin.isDestroyed() && overlayWin.isVisible()),
    };
    etiquetteState.restore = restore;
    if (restore.overlay) overlayWin.hide();
    if (restore.chat) miniChatWin.hide();
    if (restore.mini) {
      if (miniWin.webContents && !miniWin.webContents.isDestroyed()) {
        try { miniWin.webContents.send("mini:quiet"); } catch (e) {}
      }
      miniWin.hide();
    }
    trayLog(`etiquette hide scene=${a.scene} mode=${a.mode} mini=${restore.mini ? 1 : 0} chat=${restore.chat ? 1 : 0} overlay=${restore.overlay ? 1 : 0}`);
  } else if (a.type === "show") {
    const r = a.restore || {};
    try {
      if (r.overlay && overlayWin && !overlayWin.isDestroyed()) {
        try { overlayWin.showInactive(); } catch (e) { overlayWin.show(); }
      }
      if (r.chat && miniChatWin && !miniChatWin.isDestroyed()) miniChatWin.show();
      if (r.mini && miniWin && !miniWin.isDestroyed()) {
        try { miniWin.showInactive(); } catch (e) { miniWin.show(); }
      }
    } catch (e) {}
    trayLog(`etiquette show scene=${a.scene} mode=${a.mode}`);
  }
}

async function pollEtiquette() {
  if (etiquettePolling || closing) return;
  etiquettePolling = true;
  try {
    const d = await httpGetJson(baseUrl() + "/api/pet/etiquette", 1500);
    if (d) applyEtiquettePayload(d);
  } catch (e) {
    // 后端没起来 / 返回异常：保持现状，绝不因为识别失败去藏桌宠
  } finally {
    etiquettePolling = false;
  }
}

function startEtiquetteWatch() {
  if (etiquetteTimer) return;
  etiquetteTimer = setInterval(pollEtiquette, 4000);
  pollEtiquette();
}

// 2026-12-07：开机自启。壳负责写注册表，数据库里的 app.autostart 是唯一真源。
// 为什么不让后端写：后端是 Python，写 HKCU 要额外依赖；而 Electron 原生就有这个 API，
// 写的是当前用户（HKCU\...\Run），不要管理员权限，卸载时也干净。
// 自启时带 --autostart 参数，方便以后想让"开机时先安静一会儿"有地方落脚。
function applyAutostart(on) {
  if (process.platform !== "win32") {
    return { ok: false, reason: "not-windows", actual: false };
  }
  const opts = { path: app.getPath("exe"), args: ["--autostart"] };
  try {
    app.setLoginItemSettings({ openAtLogin: !!on, ...opts });
    // 2026-12-07 实测：读的时候必须把 path/args 一起传回去。
    // 不带参数读，openAtLogin 永远是 false —— 明明写进去了，也会被判成"没写成"，
    // 然后前端把开关拨回去，用户就会看到"开了又自己弹回来"。
    const actual = !!app.getLoginItemSettings(opts).openAtLogin;
    return { ok: actual === !!on, on: !!on, actual };
  } catch (e) {
    let actual = false;
    try { actual = !!app.getLoginItemSettings(opts).openAtLogin; } catch (e2) { /* ignore */ }
    return { ok: false, error: String(e), actual };
  }
}

// 启动时把库里的值同步到注册表：手机上关掉了、或者以前装过留下的旧项，都在这一步纠回来。
function syncAutostart(base) {
  httpGetJson(base + "/api/settings/autostart").then((d) => {
    if (!d || typeof d.on !== "boolean") return;
    const r = applyAutostart(d.on);
    if (!r.ok) {
      try {
        const p = path.join(app.getPath("userData"), "renderer.log");
        fs.appendFileSync(p, `${new Date().toISOString()} autostart-sync-failed want=${d.on} ${r.error || ""}\n`, "utf8");
      } catch (e) { /* 记不上不影响主流程 */ }
    }
  }).catch(() => {});
}

// 结束进程：先请后端自己退（会把 WAL 收干净），不行再 taskkill
function quitBackend(base) {
  return new Promise((resolve) => {
    const u = new URL("/api/admin/quit", base);
    const req = http.request(
      { hostname: u.hostname, port: u.port, path: u.pathname, method: "POST", timeout: 2000 },
      (res) => { res.resume(); res.on("end", () => resolve(true)); }
    );
    req.on("timeout", () => { req.destroy(); resolve(false); });
    req.on("error", () => resolve(false));
    req.end();
  });
}

async function waitHealthy(base, ms = 40000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if ((await httpGet(base + "/api/health")).ok) return true;
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
}

// 后端在哪：DESKPET_BACKEND → 同目录上一层的 DeskPet.exe（安装形态） → 开发机默认路径
function findBackend() {
  const env = process.env.DESKPET_BACKEND;
  if (env && fs.existsSync(env)) return env;
  const sibling = path.resolve(__dirname, "..", "..", "DeskPet.exe");
  if (fs.existsSync(sibling)) return sibling;
  const installed = "D:\\DeskPetNew\\DeskPet.exe";
  if (fs.existsSync(installed)) return installed;
  return null;
}

// 2026-12-07：退出留痕，和后端写同一个 logs/exit.log、同一个时间格式。
// 后端启动时会拿这个文件判断"上次是不是打完招呼走的"，
// 所以时间格式必须是 `YYYY-MM-DD HH:MM:SS`（本地时区），不能用 ISO。
function stamp() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function noteExit(msg) {
  try {
    const logDir = path.join(app.getPath("appData"), "DeskPet", "logs");
    fs.mkdirSync(logDir, { recursive: true });
    fs.appendFileSync(path.join(logDir, "exit.log"), `${stamp()} ${msg}\n`, "utf8");
  } catch (e) { /* 记不上不影响主流程 */ }
}

function startBackend() {
  const exe = findBackend();
  if (!exe) return false;
  // cwd 必须钉在后端所在目录：从桌面/任意位置拉起时，进程的 cwd 可能不是安装目录
  child = spawn(exe, [], {
    cwd: path.dirname(exe),
    env: { ...process.env, DESKPET_NO_BROWSER: "1" },
    stdio: "ignore",
    windowsHide: true,
  });
  spawnedByUs = true;
  // 2026-12-07：后端退出必须留一手证据（Bug 2.1.6「服务无声消失」）。
  // code=1 / signal=null 通常是被 TerminateProcess 硬杀；
  // code=0 是它自己走完的；code 非 0 带 signal 才是崩。以前这里直接 child=null，
  // 于是"后端什么时候没的、怎么没的"全靠用户回忆。
  child.on("exit", (code, sig) => {
    noteExit(`[electron] 后端进程退出 code=${code} signal=${sig}`);
    child = null;
  });
  return true;
}

let hbTimer = null;
function keepBackendAwake(base) {
  try {
    if (hbTimer) clearInterval(hbTimer);
    const u = new URL("/api/admin/ping", base);
    const beat = () => {
      const req = require("http").request(
        { hostname: u.hostname, port: u.port, path: u.pathname, method: "POST", timeout: 4000 },
        (res) => res.resume()
      );
      req.on("error", () => {});
      req.on("timeout", () => req.destroy());
      req.end();
    };
    beat();
    hbTimer = setInterval(beat, 25000);
  } catch (e) { /* 心跳失败不影响主流程 */ }
}

async function createWindow() {
  const base = (process.env.DESKPET_URL || DEFAULT_URL).replace(/\/+$/, "");

  let healthy = (await httpGet(base + "/api/health")).ok;
  if (!healthy) {
    const started = startBackend();
    if (started) healthy = await waitHealthy(base);
  }

  // 按屏幕工作区自适应：小笔记本别顶满屏，大显示器/4K 别显成一个小方块。
  // 用 CSS 像素（Electron 已处理系统缩放），所以 125%/150% 缩放屏也会得到合理大小。
  // 2026-12-05 补一个坑：这台机器（2560×1440 + 150% 缩放）上，Electron 的 workArea 给的是
  // **物理像素**（2560×1400），而 BrowserWindow 的 width/height 是 DIP、系统还要再乘一次 1.5，
  // 于是 1560×980 实际画成了 2340×1470——比屏幕还高，底部直接被切掉。
  // 判据：workArea 宽度等于屏幕物理宽度、而 size/scaleFactor 明显更小 → 说明给的是物理值，自己除回来。
  const _disp = screen.getPrimaryDisplay();
  const _sc = _disp.scaleFactor || 1;
  const _wa = _disp.workArea;
  const _dipW = _disp.size.width / _sc;
  const work = (Math.abs(_wa.width - _disp.size.width) < 2 && Math.abs(_dipW - _disp.size.width) > 2)
    ? {
        x: Math.round(_wa.x / _sc), y: Math.round(_wa.y / _sc),
        width: Math.round(_wa.width / _sc), height: Math.round(_wa.height / _sc),
      }
    : _wa;
  const minW = Math.min(1000, Math.max(760, work.width - 40));
  const minH = Math.min(660, Math.max(560, work.height - 40));
  const defaultW = Math.max(minW, Math.min(1560, Math.round(work.width * 0.84)));
  const defaultH = Math.max(minH, Math.min(980, Math.round(work.height * 0.84)));
  const saved = readWindowState();
  let savedBounds = saved ? fitWindowState(saved, work, minW, minH) : null;

  // 2026-12-05：尺寸可以记住，但只在比例正常时才认。
  // 病根：这台机器 2560×1440 + 150% 缩放，窗口曾被拖成 1233×938（≈4:3 的竖长条），
  // 这个比例被写进 window-state.json，之后每次打开都是个歪窗口——用户点开就觉得不对劲，
  // 而且它会一直记住，永远回不到默认。判据：和默认比例差 15% 以上，当作"上次是意外"，
  // 尺寸回默认、位置回居中（用户真想要的偏好，15% 以内的差异仍然会保留）。
  if (savedBounds) {
    const defRatio = defaultW / defaultH;
    const gotRatio = savedBounds.width / savedBounds.height;
    if (Math.abs(gotRatio - defRatio) / defRatio > 0.15) savedBounds = null;
  }

  // 位置也自己算。`center: true` 在这个 DPI 环境下按**物理屏**居中（算出 562），
  // 但窗口宽高是 DIP，两者一乘就跑到屏幕右边界外面去了——所以不交给 center。
  const winW = savedBounds ? savedBounds.width : defaultW;
  const winH = savedBounds ? savedBounds.height : defaultH;
  const winX = savedBounds ? savedBounds.x : work.x + Math.round((work.width - winW) / 2);
  const winY = savedBounds ? savedBounds.y : work.y + Math.round((work.height - winH) / 2);

  win = new BrowserWindow({
    width: winW,
    height: winH,
    x: winX,
    y: winY,
    minWidth: minW,
    minHeight: minH,
    center: false,
    // 2026-12-02：P0 换成 electron.exe 起壳后没带图标，窗口与任务栏退回 Electron 默认脸。
    // 图标要跟着 app 目录走（tools_release.py 会把 electron/app 整棵 copytree 进安装包）。
    icon: path.join(__dirname, "app.ico"),
    frame: false,               // 自绘标题栏
    backgroundColor: "#f6f4fb",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      // 2026-12-07：设置面板在 index.html 里，而 index.html 是 shell 的 iframe。
      // 默认 preload 只跑主框架，于是 iframe 里 window.deskpetWin 是 undefined，
      // 开机自启这种"必须壳来做"的开关就点不动。开这个让 preload 也进子框架，
      // 暴露的仍然只有窗口控制那几个方法，nodeIntegration 依旧是 false。
      nodeIntegrationInSubFrames: true,
      // K659：主窗被别的窗口盖住/不在前台时，Chromium 会把 rAF 降到极低帧率，随声灯光的
      // 频谱采样与鼓点检测就会漏拍（实测 Electron 演示节拍被误判成 96 BPM 兜底值）。
      // 迷你窗/对话窗/透明窗早就关了后台节流，主窗补上，保证被遮挡时灯光引擎照常按帧分析。
      backgroundThrottling: false,
    },
  });

  win.once("ready-to-show", () => {
    if (saved && saved.maximized) {
      try { win.maximize(); } catch (e) {}
    }
    win.show();
  });
  win.on("resize", scheduleSaveWindowState);
  win.on("move", scheduleSaveWindowState);
  // K656：最小化/恢复/隐藏/显示显式通知页面，避免 Electron 下 document.hidden 不翻转
  win.on("minimize", () => sendWindowVisibility(win, false, "minimize"));
  win.on("restore", () => sendWindowVisibility(win, true, "restore"));
  win.on("hide", () => sendWindowVisibility(win, false, "hide"));
  win.on("show", () => sendWindowVisibility(win, true, "show"));
  win.webContents.on("did-finish-load", () => {
    cursorLastSig.delete("room");
    sendWindowVisibility(win, win.isVisible() && !win.isMinimized(), "load");
  });
  win.on("close", (e) => {
    if (saveBoundsTimer) { clearTimeout(saveBoundsTimer); saveBoundsTimer = null; }
    saveWindowState();
    // 2026-12-07：× / Alt+F4 都只是收起来，不退出。真退出走 quitAll（closing=true）。
    if (!closing) {
      e.preventDefault();
      win.hide();
    }
  });
  win.on("closed", () => { win = null; });

  // 2026-12-03：白屏兜底。渲染进程被 GPU/内存打崩时，Electron 默认只留一块白窗，
  // 用户什么提示都没有。这里把原因落盘，并自动重载一次（最多 3 次，防止死循环）。
  let rendererRecoveries = 0;
  const shellLog = (msg) => {
    try {
      const p = path.join(app.getPath("userData"), "renderer.log");
      fs.appendFileSync(p, `${new Date().toISOString()} ${msg}\n`, "utf8");
    } catch (e) { /* 日志失败不影响主流程 */ }
  };
  win.webContents.on("render-process-gone", (_e, details) => {
    shellLog(`render-process-gone reason=${details && details.reason} exitCode=${details && details.exitCode}`);
    if (details && details.reason === "clean-exit") return;
    if (rendererRecoveries >= 3) return;
    rendererRecoveries += 1;
    setTimeout(() => {
      if (win && !win.isDestroyed()) {
        try { win.reload(); } catch (e) { shellLog("reload-failed " + e); }
      }
    }, 800);
  });
  win.webContents.on("did-fail-load", (_e, code, desc, url) => {
    shellLog(`did-fail-load code=${code} desc=${desc} url=${url}`);
  });

  // 站内的链接永远在当前窗口里走（P1：六个入口都不许开新标签）；
  // 站外的交给系统浏览器。target=_blank 也一样处理。
  const isLocal = (u) => u.startsWith(base) || u.startsWith("file://");
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isLocal(url)) {
      keepBackendAwake(base);
  win.loadURL(url);
    } else {
      shell.openExternal(url);
    }
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (e, url) => {
    if (!isLocal(url)) {
      e.preventDefault();
      shell.openExternal(url);
    }
  });

  if (!healthy) {
    const failsafe = `<!doctype html><meta charset="utf-8">
      <body style="font:15px/1.7 system-ui;padding:48px;color:#333;background:#f6f4fb">
      <h2>小桌没能起来</h2>
      <p>${base} 打不开，后端也没拉起来。</p>
      <p style="color:#666">查一下 <code>${escapeHtml(findBackend() || "DeskPet.exe（没找到）")}</code> 在不在，
      或者看看 <code>%APPDATA%\\DeskPet\\logs\\app.log</code>。</p></body>`;
    win.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(failsafe));
  } else {
    // 带时间戳：升级后不吃旧缓存（不然用户看到的还是上一版界面）
    win.loadURL(base + "/shell.html?t=" + Date.now());
    // 后端起来了才问"开机自启要不要开"——问早了接口还没就绪
    syncAutostart(base);
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

/* ==================== 2026-12-07：迷你窗 + 托盘 ====================
   以前只有一个大窗口，"关窗"就等于退出，结果是：想跟它说句话得先开一个 1560×980 的窗。
   现在分三层：
     - 房间窗（win，还是原来那个，装星图/日记/设置这些重页面）
     - 迷你窗（miniWin，只有它 + 气泡 + 输入框，置顶、不占任务栏）
     - 托盘（关掉所有窗也还在，点一下回来）
   × 不再等于退出：× 是"收起来"，退出走托盘菜单或设置里的「退出」。
   ==================================================================== */

// K656：窗口显示/最小化/隐藏事件显式通知渲染层。Windows Electron 下最小化或
// win.hide() 时 document.hidden 可能仍为 false，只靠 visibilitychange 会漏掉视频暂停与巡游收尾。
function sendWindowVisibility(w, visible, reason) {
  if (!w || w.isDestroyed() || !w.webContents || w.webContents.isDestroyed()) return;
  if (!w.webContents.getURL()) return;
  try { w.webContents.send("win:visibility", { visible: !!visible, reason: String(reason || "") }); } catch (e) {}
}

// K656：桌面光标感应。只读本机鼠标坐标，换算成相对桌宠的方向（不落盘、不联网）。
const cursorLastSig = new Map();
let cursorSenseTimer = null;
function pollCursorSense() {
  try {
    if (closing) return;
    const targets = [];
    if (miniWin && !miniWin.isDestroyed() && miniWin.isVisible() && miniWin.webContents && !miniWin.webContents.isDestroyed()) {
      const b = miniWin.getBounds();
      targets.push({ key: "mini", w: miniWin, cx: b.x + b.width / 2, cy: b.y + b.height / 2,
        rx: Math.max(90, b.width / 2), ry: Math.max(90, b.height / 2) });
    } else if (win && !win.isDestroyed() && win.isVisible() && !win.isMinimized() &&
               win.webContents && !win.webContents.isDestroyed()) {
      const b = win.getBounds();
      // 房间窗里桌宠在最右侧栏上方
      const px = b.x + b.width - Math.min(170, Math.max(120, b.width * 0.14));
      const py = b.y + Math.min(220, Math.max(160, b.height * 0.26));
      targets.push({ key: "room", w: win, cx: px, cy: py,
        rx: Math.max(180, Math.min(340, b.width * 0.3)), ry: 260 });
    }
    if (!targets.length) return;
    const c = screen.getCursorScreenPoint();
    for (const t of targets) {
      const dx = c.x - t.cx, dy = c.y - t.cy;
      const dist = Math.sqrt(dx * dx + dy * dy);
      const near = dist <= Math.max(t.rx, t.ry) * 1.2;
      const nx = Math.max(-1, Math.min(1, dx / Math.max(80, t.rx)));
      const ny = Math.max(-1, Math.min(1, dy / Math.max(80, t.ry)));
      const sig = `${nx.toFixed(2)}|${ny.toFixed(2)}|${near ? 1 : 0}`;
      if (cursorLastSig.get(t.key) === sig) continue;
      cursorLastSig.set(t.key, sig);
      try {
        t.w.webContents.send("pet:cursor", {
          x: Number(nx.toFixed(2)), y: Number(ny.toFixed(2)),
          near: !!near, intensity: near ? 1 : 0.35, at: Date.now(),
        });
      } catch (e) {}
    }
  } catch (e) { /* 读坐标失败不影响主流程 */ }
}
function stopCursorSense() {
  if (cursorSenseTimer) { clearInterval(cursorSenseTimer); cursorSenseTimer = null; }
}
function startCursorSense() {
  stopCursorSense();
  cursorSenseTimer = setInterval(pollCursorSense, 260);
  pollCursorSense();
}

// K657：专注舱后台到点通知。只轮询本地接口；窗口收进托盘/迷你窗时也继续计时提醒。
let focusNotifyTimer = null;
let focusNotifyBusy = false;
let focusSeenSeq = null;
let focusSeenEventId = null;
function noteFocusNotify(ev) {
  try {
    const dir = app.getPath("userData");
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, "focus-notify.log"),
      `${stamp()} [focus-notify] id=${Number(ev.id || 0)} type=${String(ev.type || "")} phase=${String(ev.phase || "")} auto=${ev.auto_started ? 1 : 0}\n`, "utf8");
  } catch (e) { /* 只做留痕，写不上不影响通知 */ }
}
function openFocusPanel() {
  openMiniRoom();
  setTimeout(() => {
    if (win && !win.isDestroyed() && win.webContents && !win.webContents.isDestroyed()) {
      try { win.webContents.send("win:open-focus"); } catch (e) {}
    }
  }, 120);
}
function showFocusNotification(d, ev) {
  const title = ev.phase === "focus" ? "专注结束" : ((ev.phase_label || "休息") + "结束");
  const body = String(ev.message || "到点了，起来走两步、喝口水。");
  const wantSound = d.sound_on === undefined ? true : !!Number(d.sound_on);
  noteFocusNotify(ev);
  try {
    if (Notification.isSupported()) {
      const n = new Notification({ title: title, body: body, silent: !wantSound });
      n.on("click", () => { try { openFocusPanel(); } catch (e) {} });
      n.show();
    }
  } catch (e) { /* 系统通知不可用不影响计时与界面庆祝 */ }
}
async function pollFocusNotify() {
  if (closing || focusNotifyBusy) return;
  focusNotifyBusy = true;
  try {
    const d = await httpGetJson(baseUrl() + "/api/focus/timer/snapshot", 1500);
    if (!d || !d.ok) return;
    const seq = Number(d.event_seq || 0);
    const ev = d.last_event || null;
    const eid = ev ? Number(ev.id || 0) : 0;
    if (focusSeenSeq === null) {
      focusSeenSeq = seq;
      focusSeenEventId = eid;
      return;
    }
    if (seq < focusSeenSeq || eid < focusSeenEventId) {
      // 切换角色或库被重置：只更新基线，不把旧事件当新提醒
      focusSeenSeq = seq;
      focusSeenEventId = eid;
      return;
    }
    const isNew = seq > focusSeenSeq || eid > focusSeenEventId;
    if (!isNew) return;
    focusSeenSeq = seq;
    focusSeenEventId = eid;
    // 用户自己点的提前收尾/跳过休息不弹系统通知；只提醒自然到点的专注/休息结束
    if (ev && ev.type === "phase_done" && eid > 0) showFocusNotification(d, ev);
  } catch (e) {
    /* 后端还没起来/暂时断开：下一轮再问 */
  } finally {
    focusNotifyBusy = false;
  }
}
function stopFocusNotify() {
  if (focusNotifyTimer) { clearInterval(focusNotifyTimer); focusNotifyTimer = null; }
}
function startFocusNotify() {
  stopFocusNotify();
  focusNotifyTimer = setInterval(pollFocusNotify, 2000);
  pollFocusNotify();
}

function hideMiniForRoom() {
  if (etiquetteState && etiquetteState.restore) etiquetteState.restore.mini = false;
  hideMiniChat();
  if (miniWin && !miniWin.isDestroyed()) miniWin.hide();
  cursorLastSig.delete("mini");
}

function showRoom() {
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  hideMiniForRoom();
  if (!win || win.isDestroyed()) { createWindow(); return; }
  if (win.isMinimized()) win.restore();
  win.show();
  // K662：从贴边/迷你窗回房间时，主窗可能被别的窗口压住；临时置顶 0.4 秒再放开，
  // 保证「回到房间」真的是眼前这个窗口（主窗平时不置顶，不改这个口径）
  try {
    win.setAlwaysOnTop(true);
    win.moveTop();
    win.focus();
    setTimeout(() => {
      if (!win || win.isDestroyed()) return;
      try { win.setAlwaysOnTop(false); win.focus(); } catch (e) {}
    }, 400);
  } catch (e) {
    try { win.focus(); } catch (e2) {}
  }
  cursorLastSig.delete("room");
}

function showMini() {
  bypassEtiquetteIfHidden();
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  if (!miniWin || miniWin.isDestroyed()) { createMini(); return; }
  miniWin.show();
  miniWin.focus();
  sendMiniEdge();
}

// K334：迷你窗拆成两个独立小窗——桌宠小窗只显示桌宠；点桌宠「打开对话框」时，
// 把对话侧栏停在桌宠左边或右边（优先右边，放不下换左边），不再把聊天叠在宠物下面。
function primaryWorkDip() {
  return workDipForDisplay(screen.getPrimaryDisplay());
}

function dockMiniChat() {
  if (!miniWin || miniWin.isDestroyed() || !miniChatWin || miniChatWin.isDestroyed()) return null;
  const cur = miniChatWin.getBounds();
  const w = Math.max(300, cur.width || MINI_CHAT_W);
  const h = Math.max(380, cur.height || MINI_CHAT_H);
  const b = dockMiniChatBounds(miniWin.getBounds(), primaryWorkDip(), w, h);
  miniChatWin.setBounds({ x: b.x, y: b.y, width: w, height: h });
  return b;
}

function showMiniChat() {
  if (!miniWin || miniWin.isDestroyed()) createMini();
  if (!miniChatWin || miniChatWin.isDestroyed()) createMiniChat();
  if (isEtiquetteHidden()) { etiquetteState.restore.chat = true; return; }
  bypassEtiquetteIfHidden();
  dockMiniChat();
  miniChatWin.show();
  miniChatWin.focus();
}

function hideMiniChat() {
  if (etiquetteState && etiquetteState.restore) etiquetteState.restore.chat = false;
  if (miniChatWin && !miniChatWin.isDestroyed()) miniChatWin.hide();
  // K335：对话框收起后，桌宠窗立刻清掉气泡/说话点/菜单/卡片，只留桌宠形象
  if (miniWin && !miniWin.isDestroyed() && miniWin.webContents && !miniWin.webContents.isDestroyed()) {
    try { miniWin.webContents.send("mini:quiet"); } catch (e) {}
  }
}

function openMiniRoom() {
  if (etiquetteState && etiquetteState.restore) etiquetteState.restore.mini = false;
  hideMiniChat();
  if (miniWin && !miniWin.isDestroyed()) miniWin.hide();
  showRoom();
}

function hideAll() {
  if (etiquetteState && etiquetteState.restore) {
    etiquetteState.restore = { mini: false, chat: false, overlay: false };
  }
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  hideMiniChat();
  if (miniWin && !miniWin.isDestroyed()) miniWin.hide();
  if (win && !win.isDestroyed()) win.hide();
}

// 2026-12-07：房间窗顶栏「▭」→ 开迷你窗，同时把大窗收起来。
// 以前只能从托盘菜单进迷你窗，等于让人先跑到右下角绕一圈。
// K334：进入迷你窗时默认只显示桌宠，对话侧栏先收起（点桌宠再打开）。
function enterMini() {
  showMini();
  hideMiniChat();
  if (win && !win.isDestroyed()) win.hide();
}

// 2026-12-07：桌面图标兜底。安装脚本里本来有 {userdesktop} 一项，但两种情况会丢：
// ① 静默安装/管理员安装时 per-user 桌面不一定被写；② 用户手滑删了。
// 丢了不该让人重装一遍——托盘菜单点一下就能补回来。
function desktopShortcutPath() {
  return path.join(app.getPath("desktop"), "小桌.lnk");
}

function ensureDesktopShortcut() {
  try {
    if (process.platform !== "win32") return { ok: false, reason: "not-windows" };
    const link = desktopShortcutPath();
    const target = app.getPath("exe");
    const appPath = app.getAppPath();
    const r = shell.writeShortcutLink(link, fs.existsSync(link) ? "update" : "create", {
      target,
      cwd: path.dirname(target),
      args: `"${appPath}"`,
      description: "小桌 DeskPet",
      icon: path.join(__dirname, "app.ico"),
      iconIndex: 0,
      appUserModelId: "DeskPet",
    });
    trayLog(`desktop-shortcut ${r ? "ok" : "fail"} path=${link}`);
    return { ok: !!r, path: link };
  } catch (e) {
    trayLog("desktop-shortcut-error " + e);
    return { ok: false, error: String(e) };
  }
}

function createMini() {
  if (miniWin && !miniWin.isDestroyed()) {
    if (isEtiquetteHidden()) { etiquetteState.restore.mini = true; return; }
    miniWin.show(); return;
  }
  const base = baseUrl();
  const st = readMiniState();
  const useWork = primaryWorkDip();
  const w = MINI_PET_W, h = MINI_PET_H;
  let x, y, initEdge = "", initTucked = false;
  if (pendingMiniDock) {
    // 托盘在迷你窗还没建时点了「贴边躲一躲」：直接按托盘算好的贴边坐标出生。
    x = pendingMiniDock.bounds.x; y = pendingMiniDock.bounds.y;
    initEdge = pendingMiniDock.edge; initTucked = !!pendingMiniDock.tucked;
    pendingMiniDock = null;
  } else {
    const savedWork = st ? workDipForBounds({ x: st.x, y: st.y, width: w, height: h }) : useWork;
    const restored = st ? edgeDock.restoreDock(st, savedWork, w, h) : null;
    if (restored) {
      x = restored.x; y = restored.y; initEdge = restored.edge; initTucked = restored.tucked;
    } else {
      // 默认贴右下角：eworkArea 在这台 150% 缩放的机器上可能是物理像素，按主窗口同样的办法折算
      x = useWork.x + useWork.width - w - 16;
      y = useWork.y + useWork.height - h - 12;
    }
  }
  miniDock = { edge: initEdge, tucked: !!initEdge && initTucked };

  // K334：迷你窗只剩桌宠本身——透明、无边框、置顶、空白处点击穿透；点桌宠弹菜单。
  miniWin = new BrowserWindow({
    width: w, height: h, x, y,
    frame: false,
    transparent: true,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,          // 它是屏幕上的一个小东西，不占你任务栏
    alwaysOnTop: true,
    hasShadow: false,
    focusable: false,
    backgroundColor: "#00000000",
    icon: path.join(__dirname, "app.ico"),
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });

  miniWin.setAlwaysOnTop(true, "floating");
  miniWin.setIgnoreMouseEvents(true, { forward: true });
  miniWin.once("ready-to-show", () => {
    if (!miniWin || miniWin.isDestroyed()) return;
    if (isEtiquetteHidden()) {
      // 场合礼仪让路期间：不抢前台，只记下"本来要显示"，离开场合后自动回来
      etiquetteState.restore.mini = true;
      return;
    }
    try { miniWin.showInactive(); } catch (e) { miniWin.show(); }
  });
  miniWin.on("move", () => {
    if (miniSaveTimer) clearTimeout(miniSaveTimer);
    miniSaveTimer = setTimeout(() => { miniSaveTimer = null; saveMiniState(); }, 500);
  });
  miniWin.on("close", (e) => {
    // 迷你窗的"关"也只是收起来：后端还在、托盘还在；对话侧栏一起收。
    if (!closing) { e.preventDefault(); hideMiniChat(); miniWin.hide(); }
  });
  miniWin.on("closed", () => { miniWin = null; });
  // K656：迷你窗显示/隐藏也通知页面（隐藏时暂停视频和轮询）
  miniWin.on("show", () => sendWindowVisibility(miniWin, true, "show"));
  miniWin.on("hide", () => sendWindowVisibility(miniWin, false, "hide"));
  // K477：页面加载完就把贴边状态同步过去（启动恢复 / 托盘先点的贴边都在这里生效）
  miniWin.webContents.on("did-finish-load", () => {
    sendMiniEdge();
    cursorLastSig.delete("mini");
    let vis = false;
    try { vis = miniWin.isVisible(); } catch (e) {}
    sendWindowVisibility(miniWin, vis, "load");
  });
  miniWin.loadURL(base + "/mini.html?t=" + Date.now());
  // 对话侧栏提前建好但先藏着：它继续轮询新回复/自动播报，桌宠也能收到气泡。
  createMiniChat();
}

function createMiniChat() {
  if (miniChatWin && !miniChatWin.isDestroyed()) return miniChatWin;
  const base = baseUrl();
  const w = MINI_CHAT_W, h = MINI_CHAT_H;
  let pos = { x: 0, y: 0, width: w, height: h };
  try {
    if (miniWin && !miniWin.isDestroyed()) pos = dockMiniChatBounds(miniWin.getBounds(), primaryWorkDip(), w, h);
  } catch (e) { /* 屏幕信息读不到时用默认大小，显示前还会再 dock 一次 */ }
  miniChatWin = new BrowserWindow({
    width: w, height: h, x: pos.x, y: pos.y,
    minWidth: 300, minHeight: 380,
    frame: false,
    resizable: true,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    backgroundColor: "#f6f4fb",
    icon: path.join(__dirname, "app.ico"),
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });
  miniChatWin.setAlwaysOnTop(true, "floating");
  miniChatWin.on("close", (e) => {
    if (!closing) { e.preventDefault(); miniChatWin.hide(); }
  });
  miniChatWin.on("closed", () => { miniChatWin = null; });
  // K661：独立对话窗显示/隐藏也通知页面——隐藏时绝不自动播报，显示时按租约决定谁出声。
  miniChatWin.on("show", () => sendWindowVisibility(miniChatWin, true, "show"));
  miniChatWin.on("hide", () => sendWindowVisibility(miniChatWin, false, "hide"));
  miniChatWin.webContents.on("did-finish-load", () => {
    let vis = false;
    try { vis = miniChatWin.isVisible(); } catch (e) {}
    sendWindowVisibility(miniChatWin, vis, "load");
  });
  miniChatWin.loadURL(base + "/mini_chat.html?t=" + Date.now());
  return miniChatWin;
}

/* ==================== 2026-12-17 I-1：透明置顶桌宠窗 ====================
   只留形象在桌面上：透明、无边框、置顶、不占任务栏；空白处点击穿透，
   鼠标移到形象热区时才接收点击。它是「可选模式」，主窗收起，不做常驻；
   不改变「窗口内巡游不跨桌面」的旧口径（这是独立的一扇透明窗）。 */
function createOverlay() {
  if (overlayWin && !overlayWin.isDestroyed()) return overlayWin;
  const base = baseUrl();
  const st = readOverlayState();
  const work = screen.getPrimaryDisplay().workArea;
  const sc = screen.getPrimaryDisplay().scaleFactor || 1;
  const dipW = screen.getPrimaryDisplay().size.width / sc;
  const useWork = (Math.abs(work.width - screen.getPrimaryDisplay().size.width) < 2 &&
                   Math.abs(dipW - screen.getPrimaryDisplay().size.width) > 2)
    ? { x: Math.round(work.x / sc), y: Math.round(work.y / sc),
        width: Math.round(work.width / sc), height: Math.round(work.height / sc) }
    : work;
  const w = 280, h = 340;
  const x = st ? st.x : useWork.x + useWork.width - w - 18;
  const y = st ? st.y : useWork.y + useWork.height - h - 18;
  overlayWin = new BrowserWindow({
    width: w, height: h, x, y,
    frame: false,
    transparent: true,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    hasShadow: false,
    focusable: false,
    backgroundColor: "#00000000",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });
  overlayWin.setAlwaysOnTop(true, "floating");
  overlayWin.setIgnoreMouseEvents(true, { forward: true });
  overlayWin.once("ready-to-show", () => { if (overlayWin && !overlayWin.isDestroyed()) overlayWin.showInactive(); });
  overlayWin.on("close", (e) => {
    if (!closing) { e.preventDefault(); overlayWin.hide(); }
  });
  overlayWin.on("closed", () => { overlayWin = null; });
  overlayWin.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  overlayWin.loadURL(base + "/overlay.html?t=" + Date.now());
  return overlayWin;
}

function enterOverlay() {
  bypassEtiquetteIfHidden();
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  // K604：旧的 overlay.html 只有「回到主窗口 / 摸摸头 / 收进托盘」三项，用户点开发现
  // 没有之前说的那些功能。透明桌宠入口统一改走 K334 的迷你桌宠窗：同样是透明、无边框、
  // 置顶、不占任务栏、空白处点击穿透，但点桌宠弹出完整菜单（对话/听歌/喝水/天气/今天的小事/
  // 小发现/歇一歇/回房间/收进托盘），对话侧栏也能正常打开。
  return enterMini();
}

function leaveOverlayToRoom() {
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  showRoom();
}

function refreshTrayMenu() {
  if (!tray) return;
  let autostartOn = false;
  try {
    if (process.platform === "win32") {
      autostartOn = !!app.getLoginItemSettings({ path: app.getPath("exe"), args: ["--autostart"] }).openAtLogin;
    }
  } catch (e) { /* 读不到就当没开 */ }

  tray.setContextMenu(Menu.buildFromTemplate([
    { label: "打开房间", click: () => showRoom() },
    { label: "迷你窗", click: () => enterMini() },
    { label: !!(miniDock.edge && miniDock.tucked) ? "让它出来（取消贴边躲一躲）" : "贴边躲一躲（不挡工作区）",
      click: () => toggleMiniEdge() },
    { label: "只留桌宠（透明置顶）", click: () => enterOverlay() },
    {
      label: "在桌面放个图标",
      click: () => {
        const r = ensureDesktopShortcut();
        try {
          if (tray) {
            tray.displayBalloon({
              title: "小桌",
              content: r.ok ? "桌面图标已经放回去了" : ("没放成：" + (r.error || r.reason || "未知原因")),
            });
          }
        } catch (e) { /* 气泡弹不出来不影响已经建好的图标 */ }
      },
    },
    { type: "separator" },
    {
      label: "开机自己起来",
      type: "checkbox",
      checked: autostartOn,
      click: async (item) => {
        const r = applyAutostart(!!item.checked);
        if (!r.ok) {
          // 写不进去就把勾退回去，别让人以为开了
          refreshTrayMenu();
        }
        // 顺手把设置面板里的开关也改成一致（两处必须是同一个值）
        try {
          await new Promise((resolve) => {
            const u = new URL("/api/settings", baseUrl());
            const body = JSON.stringify({ patch: { "app.autostart": !!r.ok && !!item.checked } });
            const req = http.request({
              hostname: u.hostname, port: u.port, path: u.pathname, method: "POST",
              headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
              timeout: 3000,
            }, (res) => { res.resume(); res.on("end", resolve); });
            req.on("error", resolve);
            req.on("timeout", () => { req.destroy(); resolve(); });
            req.end(body);
          });
        } catch (e) { /* 同步失败不影响注册表已经生效 */ }
      },
    },
    { type: "separator" },
    { label: "打开专注舱（番茄钟）", click: () => { try { openFocusPanel(); } catch (e) {} } },
    { label: "退出小桌（连后台一起关）", click: () => quitAll() },
  ]));
}

function createTray() {
  if (tray) return;
  const iconPath = path.join(__dirname, "app.ico");
  try {
    tray = new Tray(iconPath);
  } catch (e) {
    // 2026-12-07：托盘没起来要留证据。用户"点了 × 再也找不回来"时，
    // 第一件事就是看这条日志——是图标没建成，还是只是被 Windows 折进 ^ 里了。
    trayLog("tray-failed " + e);
    return;
  }
  trayLog("tray-ok icon=" + iconPath);
  tray.setToolTip("小桌在呢");
  refreshTrayMenu();
  tray.on("click", () => showRoom());          // 单击托盘 = 回到房间
  tray.on("double-click", () => showRoom());
}

function trayLog(msg) {
  try {
    const dir = path.join(app.getPath("appData"), "DeskPet", "logs");
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, "shell.log"),
      `${stamp()} [tray] ${msg}\n`, "utf8");
  } catch (e) { /* 记不上不影响用 */ }
}

// 真的退出：先把后端请下去（这是以前 P0 的那套流程，只是入口从 × 挪到了托盘菜单/设置三按钮）
async function quitAll() {
  if (closing) return;
  closing = true;
  stopCursorSense();
  stopFocusNotify();
  if (etiquetteTimer) { clearInterval(etiquetteTimer); etiquetteTimer = null; }
  try {
    const base = baseUrl();
    await quitBackend(base);
    if (spawnedByUs && child && child.pid) {
      noteExit("[electron] 主动关闭后端（quit 接口没响应，改用 taskkill）");
      try { spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true }); } catch (e) {}
    }
  } catch (e) { /* 退出流程不因为一步失败卡住 */ }
  try { if (tray) { tray.destroy(); tray = null; } } catch (e) {}
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.destroy();
  if (miniChatWin && !miniChatWin.isDestroyed()) miniChatWin.destroy();
  if (miniWin && !miniWin.isDestroyed()) miniWin.destroy();
  if (win && !win.isDestroyed()) win.destroy();
  app.quit();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    // 第二次双击图标：把房间叫回来（以前只 focus，藏在托盘里时等于没反应）
    showRoom();
  });

  // 界面走本地 http，禁掉 HTTP 缓存：升级后必须立刻看到新界面
app.commandLine.appendSwitch("disable-http-cache");

// 任务栏归组与图标都认这个 AppUserModelID（2026-12-02 补）
app.setAppUserModelId("DeskPet");
app.whenReady().then(() => {
  createWindow();
  createTray();
  // K656：桌面光标感应轮询（只读光标坐标，不落盘、不联网）
  startCursorSense();
  // K657：专注舱后台到点通知（关窗/收托盘也继续计时提醒）
  startFocusNotify();
  // 常开心跳（2026-12-07）：以前只在切页面时打一下，收进托盘后没人打，
  // 后端的 watchdog 会在 120 秒后把它自己收掉——托盘再点开就得冷启动。
  // 每 25 秒一次，顺便也当了"壳还活着"的凭据：壳一死，120 秒后后端自己退。
  keepBackendAwake(baseUrl());
  // K437–K456：场合感礼仪——每 4 秒问一次本地后端当前是否该让路；失败保持现状
  startEtiquetteWatch();
});

  // 素材包：只让用户选本机文件夹；导入逻辑仍在本地后端，渲染层拿不到文件句柄
  ipcMain.handle("petpack:pick", async () => {
    if (!win) return "";
    const r = await dialog.showOpenDialog(win, {
      title: "选择桌宠素材文件夹",
      properties: ["openDirectory"],
      buttonLabel: "选这个文件夹",
    });
    return r.canceled ? "" : (r.filePaths && r.filePaths[0]) || "";
  });

  ipcMain.on("win:minimize", () => { if (win) win.minimize(); });

  // 开机自启：设置页把开关拨一下就调这里，立刻写/撤注册表，不用等下次启动。
  ipcMain.handle("autostart:set", (_e, on) => applyAutostart(on));
  ipcMain.handle("autostart:get", () => {
    if (process.platform !== "win32") return { ok: false, on: false, reason: "not-windows" };
    try {
      const opts = { path: app.getPath("exe"), args: ["--autostart"] };
      return { ok: true, on: !!app.getLoginItemSettings(opts).openAtLogin };
    }
    catch (e) { return { ok: false, on: false, error: String(e) }; }
  });

  // × = 收进托盘（2026-12-07 改）。以前 × 直接退进程，在只有大窗的时候是对的；
  // 有了迷你窗和托盘以后，× 还等于退出就成了"我收一下，结果它没了"。
  // 真退出：托盘菜单「退出小桌」，或设置面板里那个「退出」。
  ipcMain.on("win:close", () => { hideAll(); });
  ipcMain.on("win:open-room", () => { showRoom(); });
  ipcMain.on("win:enter-mini", () => { enterMini(); });
  ipcMain.on("win:hide-all", () => { hideAll(); });
  ipcMain.on("mini:show", () => { showMini(); });
  ipcMain.on("mini:hide", () => {
    if (etiquetteState && etiquetteState.restore) etiquetteState.restore.mini = false;
    if (miniWin && !miniWin.isDestroyed()) miniWin.hide();
  });
  // K334：迷你桌宠独立小窗 + 旁边对话侧栏
  ipcMain.on("mini:show-chat", () => { showMiniChat(); });
  ipcMain.on("mini:hide-chat", () => { hideMiniChat(); });
  ipcMain.on("mini:open-room", () => { openMiniRoom(); });
  ipcMain.on("win:open-care", () => {
    openMiniRoom();
    setTimeout(() => {
      if (win && !win.isDestroyed() && win.webContents && !win.webContents.isDestroyed()) {
        try { win.webContents.send("win:open-care"); } catch (e) {}
      }
    }, 120);
  });
  // K657：迷你窗菜单/托盘打开专注舱
  ipcMain.on("win:open-focus", () => { openFocusPanel(); });
  ipcMain.on("mini:ignore", (_e, ignore) => {
    if (miniWin && !miniWin.isDestroyed()) {
      try { miniWin.setIgnoreMouseEvents(!!ignore, { forward: true }); } catch (e) {}
    }
  });
  ipcMain.on("mini:drag-start", () => {
    if (!miniWin || miniWin.isDestroyed()) return;
    if (miniSaveTimer) { clearTimeout(miniSaveTimer); miniSaveTimer = null; }
    miniDock = { edge: "", tucked: false };
    const c = screen.getCursorScreenPoint();
    const b = miniWin.getBounds();
    miniDrag = { dx: c.x - b.x, dy: c.y - b.y };
  });
  ipcMain.on("mini:drag-move", () => {
    if (!miniWin || miniWin.isDestroyed() || !miniDrag) return;
    const c = screen.getCursorScreenPoint();
    miniWin.setPosition(Math.round(c.x - miniDrag.dx), Math.round(c.y - miniDrag.dy));
    if (miniChatWin && !miniChatWin.isDestroyed() && miniChatWin.isVisible()) dockMiniChat();
  });
  ipcMain.on("mini:drag-end", () => {
    miniDrag = null;
    if (miniSaveTimer) { clearTimeout(miniSaveTimer); miniSaveTimer = null; }
    // K477：松手先判断贴边（吸附/躲起来或取消），再存位置，避免 500ms 防抖写回拖动中途的旧状态
    snapMiniEdgeOnDrop();
    if (miniChatWin && !miniChatWin.isDestroyed() && miniChatWin.isVisible()) dockMiniChat();
  });
  // I-1 透明桌宠窗：开关/穿透/拖动/返回房间（只操作本桌面窗口，不读屏、不上传）
  ipcMain.on("overlay:enter", () => { enterOverlay(); });
  ipcMain.on("overlay:ignore", (_e, ignore) => {
    if (overlayWin && !overlayWin.isDestroyed()) {
      try { overlayWin.setIgnoreMouseEvents(!!ignore, { forward: true }); } catch (e) {}
    }
  });
  ipcMain.on("overlay:drag-start", () => {
    if (!overlayWin || overlayWin.isDestroyed()) return;
    const c = screen.getCursorScreenPoint();
    const b = overlayWin.getBounds();
    overlayDrag = { dx: c.x - b.x, dy: c.y - b.y };
  });
  ipcMain.on("overlay:drag-move", () => {
    if (!overlayWin || overlayWin.isDestroyed() || !overlayDrag) return;
    const c = screen.getCursorScreenPoint();
    overlayWin.setPosition(Math.round(c.x - overlayDrag.dx), Math.round(c.y - overlayDrag.dy));
  });
  ipcMain.on("overlay:drag-end", () => {
    overlayDrag = null;
    saveOverlayState();
  });
  ipcMain.on("overlay:show-room", () => { leaveOverlayToRoom(); });
  ipcMain.on("overlay:hide", () => {
    if (etiquetteState && etiquetteState.restore) etiquetteState.restore.overlay = false;
    if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  });
  ipcMain.on("app:quit", () => { quitAll(); });
  // 桌面图标丢了可以补：托盘菜单同一个函数，这里再给页面留一个入口（测试也靠它）
  ipcMain.handle("shortcut:ensure", () => ensureDesktopShortcut());

  app.on("window-all-closed", () => {
    // 两个窗都被真的销毁了（不是隐藏）才走到这儿。走退出流程就直接退，
    // 否则（比如用户手滑关掉最后一个窗）留在托盘里，点一下还能回来。
    if (closing) app.quit();
  });
}
