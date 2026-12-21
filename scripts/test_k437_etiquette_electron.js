"use strict";

/**
 * K437–K456 Electron 侧验证：场合感礼仪纯策略状态机 + main.js 接线静态核对。
 * 运行：node scripts/test_k437_etiquette_electron.js
 * 输出：eval/autonomy/k437_etiquette_electron.json
 */
const fs = require("fs");
const path = require("path");
const mod = require("../electron/app/etiquette-watch.js");

const ROOT = path.resolve(__dirname, "..");
const results = [];
function ck(name, cond, detail) {
  results.push({ name, ok: !!cond, detail: detail === undefined ? "" : detail });
  console.log((cond ? "PASS " : "FAIL ") + name + (detail === undefined ? "" : " | " + JSON.stringify(detail).slice(0, 320)));
}

let st = mod.createState();

// E1 初始态与 normalize
ck("E1_create_state", st.hidden === false && st.bypassScene === "" &&
  st.restore.mini === false && st.restore.chat === false && st.restore.overlay === false, st);

// E2 坏 payload / ok:false / null 一律 fail-safe idle，绝不隐藏
const bad = [null, undefined, {}, { ok: false, enabled: true, scene: "meeting", hide: true }, "oops"];
const badDec = bad.map((p) => mod.decide(st, p));
ck("E2_bad_payload_fail_safe_idle",
  badDec.every((r) => r.action.type === "idle" && r.state.hidden === false) &&
  mod.normalize(null) === null && mod.normalize({ ok: false }) === null, badDec.map((r) => r.action.type));

// E3 会议 yield -> hide 一次
let r = mod.decide(st, { ok: true, enabled: true, scene: "meeting", mode: "yield", hide: true });
st = r.state;
ck("E3_meeting_yield_hides_once",
  r.action.type === "hide" && st.hidden === true && r.action.scene === "meeting" && st.scene === "meeting", r.action);

// E4 同一场合继续轮询 -> idle（不重复 hide）
r = mod.decide(st, { ok: true, enabled: true, scene: "meeting", mode: "yield", hide: true });
st = r.state;
ck("E4_same_scene_no_repeat_hide", r.action.type === "idle" && st.hidden === true, r.action);

// E5 隐藏期间记录 restore，轮询仍隐藏时不丢
st = Object.assign({}, st, { restore: { mini: true, chat: false, overlay: true } });
r = mod.decide(st, { ok: true, enabled: true, scene: "meeting", mode: "yield", hide: true });
st = r.state;
ck("E5_restore_kept_while_hidden",
  r.action.type === "idle" && st.restore.mini === true && st.restore.overlay === true && st.restore.chat === false, st.restore);

// E6 离开场合（free）-> show 一次，带出原先可见窗口的 restore
r = mod.decide(st, { ok: true, enabled: true, scene: "free", mode: "free", hide: false });
st = r.state;
ck("E6_leave_scene_shows_with_restore",
  r.action.type === "show" && r.action.restore.mini === true && r.action.restore.overlay === true &&
  r.action.restore.chat === false && st.hidden === false &&
  st.restore.mini === false && st.restore.overlay === false, r.action);

// E7 再次进入会议 -> 再 hide，然后用户手动绕过 -> bypass 清 restore 并退出 hidden
r = mod.decide(st, { ok: true, enabled: true, scene: "meeting", mode: "yield", hide: true });
st = r.state;
ck("E7_reenter_hides_again", r.action.type === "hide" && st.hidden === true, r.action.type);
st = mod.bypass(st, "meeting");
ck("E7b_bypass_makes_visible_and_marks_scene",
  st.hidden === false && st.bypassScene === "meeting" &&
  st.restore.mini === false && st.restore.chat === false && st.restore.overlay === false, st);

// E8 手动绕过期间同场合不再藏
r = mod.decide(st, { ok: true, enabled: true, scene: "meeting", mode: "yield", hide: true });
st = r.state;
ck("E8_bypass_respected_same_scene", r.action.type === "idle" && st.hidden === false, r.action.type);

// E9 场景变化（会议→全屏）自动清 bypass 并重新隐藏
r = mod.decide(st, { ok: true, enabled: true, scene: "fullscreen", mode: "yield", hide: true });
st = r.state;
ck("E9_scene_change_clears_bypass_and_hides",
  r.action.type === "hide" && r.action.scene === "fullscreen" && st.bypassScene === "" && st.hidden === true, r.action);

// E10 离开全屏 -> show
r = mod.decide(st, { ok: true, enabled: true, scene: "free", mode: "free", hide: false });
st = r.state;
ck("E10_leave_fullscreen_shows", r.action.type === "show" && st.hidden === false, r.action);

// E11 工作 quiet 不隐藏；关闭 enabled 也当 free
r = mod.decide(st, { ok: true, enabled: true, scene: "work", mode: "quiet", hide: false });
const n1 = mod.normalize({ ok: true, enabled: false, scene: "meeting", mode: "free", hide: true });
r = mod.decide(r.state, { ok: true, enabled: false, scene: "meeting", mode: "free", hide: false });
ck("E11_quiet_and_disabled_never_hide",
  n1 && n1.hide === false && n1.enabled === false &&
  mod.decide(mod.createState(), { ok: true, enabled: true, scene: "work", mode: "quiet", hide: false }).action.type === "idle" &&
  r.action.type === "idle", { n1 });

// E12 enabled=false 但 payload 残留 hide=true 仍不准隐藏（normalize 再保险）
const n2 = mod.normalize({ ok: true, enabled: false, hide: true });
const r2 = mod.decide(mod.createState(), { ok: true, enabled: false, scene: "meeting", mode: "yield", hide: true });
ck("E12_disabled_double_guard", n2.hide === false && r2.state.hidden === false && r2.action.type === "idle", n2);

// E13 main.js 接线静态核对
const mainSrc = fs.readFileSync(path.join(ROOT, "electron", "app", "main.js"), "utf8");
const required = [
  'require("./etiquette-watch")',
  "function applyEtiquettePayload",
  "function pollEtiquette",
  "function startEtiquetteWatch",
  "/api/pet/etiquette",
  "etiquetteWatch.decide",
  "etiquetteWatch.bypass",
  "mini:quiet",
  "function bypassEtiquetteIfHidden",
  "startEtiquetteWatch();",
];
const missing = required.filter((s) => !mainSrc.includes(s));
ck("E13_main_js_wired", missing.length === 0, { missing });

// E14 main.js 恢复逻辑：只恢复当时可见窗口，且手动入口先绕过
const idx = mainSrc.indexOf("function applyEtiquettePayload");
const block = mainSrc.slice(idx, idx + 2600);
ck("E14_main_js_restore_only_previously_visible",
  /restore\.mini/.test(block) && /restore\.chat/.test(block) && /restore\.overlay/.test(block) &&
  /showInactive/.test(block) && /\.show\(\)/.test(block) &&
  /showMini\(\)[\s\S]{0,80}bypassEtiquetteIfHidden\(\)/.test(mainSrc) &&
  /enterOverlay\(\)[\s\S]{0,80}bypassEtiquetteIfHidden\(\)/.test(mainSrc),
  { blockLen: block.length });

const passed = results.filter((x) => x.ok).length;
const out = {
  suite: "K437-K456 场合感礼仪 Electron",
  generated_at: Date.now(),
  total: results.length,
  passed,
  all_ok: passed === results.length,
  results,
};
const outPath = path.join(ROOT, "eval", "autonomy", "k437_etiquette_electron.json");
fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, JSON.stringify(out, null, 2), "utf8");
console.log(`\n${passed}/${results.length} PASS -> ${outPath}`);
process.exit(passed === results.length ? 0 : 1);