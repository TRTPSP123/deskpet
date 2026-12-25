// K659 随声灯光纯函数单测：node scripts/test_k659_ambient.js
// 输出：eval/autonomy/k659_unit.json
const fs = require('fs');
const path = require('path');
const VL = require('../web/voice-light.js');

const OUT = path.join(__dirname, '..', 'eval', 'autonomy', 'k659_unit.json');
const results = [];
function ck(name, cond, detail) {
  results.push({ name, ok: !!cond, detail: detail === undefined ? '' : (typeof detail === 'string' ? detail : JSON.stringify(detail)) });
  console.log((cond ? 'PASS ' : 'FAIL ') + name + (detail !== undefined ? ' | ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)).slice(0, 260) : ''));
}
function near(a, b, tol) { return Math.abs(a - b) <= tol; }

// 0. 开关默认关 + localStorage 持久化
const store = {};
const hadLS = Object.prototype.hasOwnProperty.call(global, 'localStorage');
const oldLS = global.localStorage;
global.localStorage = {
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
  setItem: function (k, v) { store[k] = String(v); },
  removeItem: function (k) { delete store[k]; }
};
ck('随声开关默认关闭（不自动开麦克风）',
  VL.ambientEnabled() === false && VL.ambientEnabled !== VL.enabled,
  { ambientDefault: VL.ambientEnabled(), masterDefault: VL.enabled() });
VL.setAmbientEnabled(true);
const onAfter = VL.ambientEnabled();
const storedOn = store[VL.AMBIENT_STORAGE_KEY];
VL.setAmbientEnabled(false);
const offAfter = VL.ambientEnabled();
const storedOff = store[VL.AMBIENT_STORAGE_KEY];
ck('setAmbientEnabled 写 localStorage：开=on / 关=off，默认键独立于主灯光开关',
  onAfter === true && storedOn === 'on' && offAfter === false && storedOff === 'off'
  && store[VL.STORAGE_KEY] === undefined,
  { onAfter, storedOn, offAfter, storedOff, keys: Object.keys(store) });

// 1. 频谱分频
const SR = 48000, FFT = 1024, BINS = FFT / 2;
function specBytes(lo, hi, val) {
  const b = new Uint8Array(BINS);
  for (let i = 1; i < BINS; i++) {
    const hz = (i / FFT) * SR;
    if (hz >= lo && hz <= hi) b[i] = val;
  }
  return b;
}
const bBass = VL.bandsFromSpectrum(specBytes(50, 150, 220), SR, FFT);
const bMid = VL.bandsFromSpectrum(specBytes(300, 1200, 200), SR, FFT);
const bTreble = VL.bandsFromSpectrum(specBytes(3000, 7000, 200), SR, FFT);
const bZero = VL.bandsFromSpectrum(new Uint8Array(BINS), SR, FFT);
ck('分频：低频合成谱 → bass 明显高于 mid/treble(≈0)、质心低',
  bBass.bass > 0.3 && bBass.mid === 0 && bBass.treble === 0 && bBass.centroid < 0.1,
  bBass);
ck('分频：中频合成谱 → mid 明显高于 bass、质心中等；高频合成谱 → treble 高、质心高',
  bMid.mid > 0.35 && bMid.mid > bMid.bass && bMid.centroid > 0.05 && bMid.centroid < 0.5
  && bTreble.treble > 0.45 && bTreble.centroid > 0.6,
  { mid: bMid, treble: bTreble });
ck('分频：空谱全 0 且无 NaN；非法采样率回退 48000',
  bZero.bass === 0 && bZero.mid === 0 && bZero.treble === 0 && isFinite(bZero.centroid)
  && isFinite(VL.bandsFromSpectrum(specBytes(50, 150, 200), 0, FFT).bass),
  bZero);

// 2. 分类
ck('分类：静音电平(<0.035) → silence（即使有低音）',
  VL.classifyAmbient({ level: 0.02, bass: 0.8, mid: 0.1, treble: 0.1, regularity: 1 }) === 'silence',
  { kind: VL.classifyAmbient({ level: 0.02, bass: 0.8, mid: 0.1, treble: 0.1, regularity: 1 }) });
ck('分类：强低音 + 高节拍规律 + 低质心 → music',
  VL.classifyAmbient({ level: 0.5, bass: 0.6, mid: 0.18, treble: 0.08, centroid: 0.15, regularity: 0.95 }) === 'music',
  { score: VL.ambientKindScore({ level: 0.5, bass: 0.6, mid: 0.18, treble: 0.08, centroid: 0.15, regularity: 0.95 }) });
ck('分类：中频人声 + 低音弱 + 节拍不规律 + 中高质心 → voice',
  VL.classifyAmbient({ level: 0.4, bass: 0.03, mid: 0.45, treble: 0.08, centroid: 0.35, regularity: 0.25 }) === 'voice',
  { score: VL.ambientKindScore({ level: 0.4, bass: 0.03, mid: 0.45, treble: 0.08, centroid: 0.35, regularity: 0.25 }) });
ck('分类边界：基频落入低音区的说话声（低音/中音同强、质心偏高）仍判 voice，不误判成音乐',
  VL.classifyAmbient({ level: 0.4, bass: 0.42, mid: 0.50, treble: 0.17, centroid: 0.45, regularity: 0.9 }) === 'voice',
  { score: VL.ambientKindScore({ level: 0.4, bass: 0.42, mid: 0.50, treble: 0.17, centroid: 0.45, regularity: 0.9 }) });

// 3. 节拍/BPM
function beatTimes(bpm, count, jitter, seed) {
  const arr = [];
  let s = seed || 1;
  function rnd() { s = (s * 1664525 + 1013904223) >>> 0; return (s / 4294967296) * 2 - 1; }
  const iv = 60 / bpm;
  for (let i = 0; i < count; i++) arr.push(i * iv + (jitter ? rnd() * jitter : 0));
  return arr;
}
const t120 = VL.estimateTempo(beatTimes(120, 6, 0));
const t90 = VL.estimateTempo(beatTimes(90, 7, 0.015, 7));
const tIrreg = VL.estimateTempo([0, 0.31, 0.93, 1.24, 2.00, 2.26]);
const tFew = VL.estimateTempo([0, 0.5]);
ck('BPM：120 BPM 规则节拍 → bpm=120±2、规律度>=0.95',
  Math.abs(t120.bpm - 120) <= 2 && t120.regularity >= 0.95,
  t120);
ck('BPM：90 BPM ±15ms 抖动 → bpm 85–95、规律度>=0.6',
  t90.bpm >= 85 && t90.bpm <= 95 && t90.regularity >= 0.6,
  t90);
ck('BPM：不规则人声间隔 → 规律度明显低于规则节拍；不足 3 个点回 0 不炸',
  tIrreg.regularity < 0.65 && t120.regularity > tIrreg.regularity + 0.25
  && tFew.bpm === 0 && tFew.regularity === 0,
  { irreg: tIrreg, few: tFew });

// 4. 环境声帧映射
const musicQuiet = VL.frameFromAmbient({ level: 0.35, bass: 0.35, mid: 0.14, treble: 0.05, centroid: 0.08, kind: 'music', bpm: 120, regularity: 0.95, beatEnv: 0.1 });
const musicBeat = VL.frameFromAmbient({ level: 0.55, bass: 0.62, mid: 0.16, treble: 0.08, centroid: 0.10, kind: 'music', bpm: 120, regularity: 0.95, beatEnv: 0.95 });
const musicUnknown = VL.frameFromAmbient({ level: 0.45, bass: 0.45, mid: 0.15, treble: 0.06, centroid: 0.10, kind: 'music', bpm: 0, regularity: 0, beatEnv: 0.2 });
ck('音乐帧：BPM 还没测出来时不编造 96（bpm=0），内部仍按 100 兜底给出 ≈1.67Hz 脉动与紫粉色相',
  musicUnknown.active === true && musicUnknown.ambientKind === 'music' && musicUnknown.bpm === 0
  && near(musicUnknown.pulseHz, 100 / 60, 0.02) && musicUnknown.hue >= 250 && musicUnknown.hue <= 340
  && musicBeat.bpm === 120,
  { unknownBpm: musicUnknown.bpm, hz: musicUnknown.pulseHz, hue: musicUnknown.hue, knownBpm: musicBeat.bpm });
ck('音乐帧：mode=ambient/kind=music/active、脉动≈120/60=2.0Hz、紫粉色相(250–340°)',
  musicBeat.active === true && musicBeat.mode === 'ambient' && musicBeat.ambientKind === 'music'
  && near(musicBeat.pulseHz, 2.0, 0.02) && musicBeat.hue >= 250 && musicBeat.hue <= 340,
  { hz: musicBeat.pulseHz, hue: musicBeat.hue, b: musicBeat.brightness });
ck('音乐帧：节拍包络/响度更大 → 亮度、波峰、缩放更高；opacity 跟亮度一致',
  musicBeat.brightness > musicQuiet.brightness + 0.12
  && musicBeat.wave > musicQuiet.wave + 0.3
  && musicBeat.scale > musicQuiet.scale
  && near(musicBeat.opacity, Math.min(1, musicBeat.brightness * 1.06), 0.002),
  { quiet: musicQuiet.brightness, beat: musicBeat.brightness, wq: musicQuiet.wave, wb: musicBeat.wave });
const voiceSoft = VL.frameFromAmbient({ level: 0.18, bass: 0.02, mid: 0.20, treble: 0.04, centroid: 0.10, kind: 'voice', regularity: 0.2, beatEnv: 0.1 });
const voiceLoud = VL.frameFromAmbient({ level: 0.62, bass: 0.04, mid: 0.62, treble: 0.08, centroid: 0.12, kind: 'voice', regularity: 0.25, beatEnv: 0.3 });
ck('人声帧：kind=voice、青蓝色相(188–216°)、频率 0.8–2.6Hz、亮度随音量升高',
  voiceLoud.active === true && voiceLoud.ambientKind === 'voice'
  && voiceLoud.hue >= 188 && voiceLoud.hue <= 216
  && voiceLoud.pulseHz > 0.8 && voiceLoud.pulseHz <= 2.6
  && voiceLoud.brightness > voiceSoft.brightness + 0.1
  && voiceLoud.pulseHz > voiceSoft.pulseHz,
  { soft: { b: voiceSoft.brightness, hz: voiceSoft.pulseHz, hue: voiceSoft.hue }, loud: { b: voiceLoud.brightness, hz: voiceLoud.pulseHz, hue: voiceLoud.hue } });
const silence = VL.frameFromAmbient({ level: 0.01, bass: 0.01, mid: 0.01, treble: 0.01, centroid: 0, kind: 'silence' }, { source: 'mic' });
ck('静音帧：active=false 但 listening=true、ambientKind=silence、亮度/不透明度=0',
  silence.active === false && silence.listening === true && silence.ambientKind === 'silence'
  && silence.brightness === 0 && silence.opacity === 0 && silence.source === 'mic',
  { active: silence.active, listening: silence.listening, kind: silence.ambientKind });
const allFrames = [musicQuiet, musicBeat, musicUnknown, voiceSoft, voiceLoud, silence];
ck('所有环境声帧字段完整、无 NaN，可被 applyCss 正常消费',
  allFrames.every(f => ['pulseHz', 'brightness', 'opacity', 'hue', 'hue2', 'wave', 'scale', 'level', 'bpm'].every(k => typeof f[k] === 'number' && isFinite(f[k])))
  && (() => {
    const el = { style: { props: {}, setProperty(k, v) { this.props[k] = v; } }, classList: { set: new Set(), toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); } } };
    VL.applyCss(el, musicBeat, { ignoreEnabled: true });
    return el.classList.set.has('vl-speaking') && el.style.props['--vl-hz'] === '2.00' && el.style.props['--vl-hue'] === String(Math.round(musicBeat.hue));
  })(),
  { keys: Object.keys(musicBeat) });

// 5. 麦克风错误文案 & 演示流 Node 安全回退
const eNames = ['NotAllowedError', 'NotFoundError', 'NotReadableError', 'SecurityError', 'NotSupportedError', 'WeirdError'];
const eTexts = eNames.map(n => VL.micErrorText({ name: n }));
ck('麦克风错误文案：5 类常见错误都有大白话说明，未知错误有兜底',
  eTexts.every(t => typeof t === 'string' && t.length >= 8)
  && eTexts[0].includes('允许') && eTexts[1].includes('没找到') && eTexts[2].includes('占用')
  && eTexts[3].includes('https') && eTexts[4].includes('不支持') && eTexts[5].includes('稍后'),
  eTexts);
ck('Node 无 AudioContext 时 createDemoStream 安全返回 null；stopStream 对 null/空流不抛',
  VL.createDemoStream('beat') === null && (() => { try { VL.stopStream(null); VL.stopStream({}); return true; } catch (e) { return false; } })(),
  { demo: VL.createDemoStream('beat') });

// 6. K658 兼容
const pSlow = VL.analyzeText('慢慢来，不着急。我们一点一点，把这件事做好……', { emotion: 'calm' });
const pUrgent = VL.analyzeText('快点！别磨蹭了！马上出发，听见没有？！', { emotion: 'angry' });
ck('K658 语气分析定稿值保持不变（慢 0.02/0.603/0.372，急 1.0/3.2/0.96）',
  pSlow.urgency === 0.02 && pSlow.pulseHz === 0.603 && pSlow.brightness === 0.372
  && pUrgent.urgency === 1 && pUrgent.pulseHz === 3.2 && pUrgent.brightness === 0.96,
  { slow: pSlow.urgency, urgent: pUrgent.urgency });
ck('导出面完整：K658 原有 API 仍在 + K659 新增 API 齐全',
  ['enabled', 'setEnabled', 'analyzeText', 'waveAt', 'frameFromPlan', 'inactiveState', 'applyCss', 'createEngine',
   'ambientEnabled', 'setAmbientEnabled', 'bandsFromSpectrum', 'classifyAmbient', 'estimateTempo', 'frameFromAmbient',
   'createAmbientEngine', 'createDemoStream', 'requestMicStream', 'stopStream', 'micErrorText'].every(k => typeof VL[k] === 'function'),
  ['enabled', 'createEngine', 'createAmbientEngine', 'createDemoStream'].map(k => typeof VL[k]));

// restore localStorage
if (hadLS) global.localStorage = oldLS; else delete global.localStorage;

const passed = results.filter(r => r.ok).length;
const out = { suite: 'k659_unit', passed, failed: results.length - passed, total: results.length, results };
fs.mkdirSync(path.dirname(OUT), { recursive: true });
fs.writeFileSync(OUT, JSON.stringify(out, null, 2), 'utf8');
console.log(`\nK659 unit: ${passed}/${results.length} PASS`);
process.exit(passed === results.length ? 0 : 1);