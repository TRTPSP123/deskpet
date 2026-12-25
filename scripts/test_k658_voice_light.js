// K658 语气氛围灯纯函数单测：node scripts/test_k658_voice_light.js
// 输出：eval/autonomy/k658_unit.json
const fs = require('fs');
const path = require('path');
const VL = require('../web/voice-light.js');

const OUT = path.join(__dirname, '..', 'eval', 'autonomy', 'k658_unit.json');
const results = [];
function ck(name, cond, detail) {
  results.push({ name, ok: !!cond, detail: detail === undefined ? '' : (typeof detail === 'string' ? detail : JSON.stringify(detail)) });
  console.log((cond ? 'PASS ' : 'FAIL ') + name + (detail !== undefined ? ' | ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)).slice(0, 220) : ''));
}
function near(a, b, tol) { return Math.abs(a - b) <= tol; }

const SLOW = '慢慢来，不着急。我们一点一点，把这件事做好……';
const NORMAL = '今天天气不错，我们出去走走吧。';
const URGENT = '快点！别磨蹭了！马上出发，听见没有？！';
const HAPPY = '太棒了！我们马上就去！';
const SAD = '唉……今天有点累，想安静一会儿。';
const CURIOUS = '你说什么？这个要怎么弄呀？';

const pSlow = VL.analyzeText(SLOW, { emotion: 'calm' });
const pNormal = VL.analyzeText(NORMAL, { emotion: 'calm' });
const pUrgent = VL.analyzeText(URGENT, { emotion: 'angry' });
const pHappy = VL.analyzeText(HAPPY, { emotion: 'excited' });
const pSad = VL.analyzeText(SAD, { emotion: 'sad' });
const pCurious = VL.analyzeText(CURIOUS, { emotion: 'curious' });

ck('慢/正常/急 三档紧迫度单调递增', pSlow.urgency < pNormal.urgency && pNormal.urgency < pUrgent.urgency,
  { slow: pSlow.urgency, normal: pNormal.urgency, urgent: pUrgent.urgency });
ck('慢句脉动频率 <= 0.7Hz，急句 >= 3.0Hz', pSlow.pulseHz <= 0.7 && pUrgent.pulseHz >= 3.0,
  { slowHz: pSlow.pulseHz, urgentHz: pUrgent.pulseHz });
ck('慢句亮度 <= 0.45，急句亮度 >= 0.9', pSlow.brightness <= 0.45 && pUrgent.brightness >= 0.9,
  { slowB: pSlow.brightness, urgentB: pUrgent.brightness });
ck('正常句落在慢/急中间（频率与亮度）', pNormal.pulseHz > pSlow.pulseHz + 0.4 && pNormal.pulseHz < pUrgent.pulseHz - 0.8
  && pNormal.brightness > pSlow.brightness + 0.1 && pNormal.brightness < pUrgent.brightness - 0.15,
  { normalHz: pNormal.pulseHz, normalB: pNormal.brightness });
ck('慢句起落时间常数比急句长（更平缓）', pSlow.attack > pUrgent.attack * 1.8 && pSlow.release > pUrgent.release * 1.8,
  { slowAtk: pSlow.attack, slowRel: pSlow.release, urgentAtk: pUrgent.attack, urgentRel: pUrgent.release });
ck('慢词/省略号/催促词/感叹号都进入识别信号',
  pSlow.signals.includes('慢词') && pSlow.signals.includes('省略号')
  && pUrgent.signals.includes('催促词') && pUrgent.signals.includes('感叹/反问多'),
  { slow: pSlow.signals, urgent: pUrgent.signals });
ck('语速参数 rate 影响紧迫度：0.65 < 1.0 < 1.35',
  VL.analyzeText(NORMAL, { emotion: 'calm', rate: 0.65 }).urgency < pNormal.urgency
  && pNormal.urgency < VL.analyzeText(NORMAL, { emotion: 'calm', rate: 1.35 }).urgency,
  { r065: VL.analyzeText(NORMAL, { emotion: 'calm', rate: 0.65 }).urgency,
    r100: pNormal.urgency, r135: VL.analyzeText(NORMAL, { emotion: 'calm', rate: 1.35 }).urgency });
ck('情绪色相按情绪区分：急=暖红(<40)，开心=暖橙(20-60)，平静=青蓝(180-210)，低落=冷蓝(205-250)，疑问=青绿(140-180)',
  pUrgent.hue < 40 && pHappy.hue >= 20 && pHappy.hue <= 60
  && pNormal.hue >= 180 && pNormal.hue <= 210
  && pSad.hue >= 205 && pSad.hue <= 250
  && pCurious.hue >= 140 && pCurious.hue <= 180,
  { urgent: pUrgent.hue, happy: pHappy.hue, calm: pNormal.hue, sad: pSad.hue, curious: pCurious.hue });
ck('10 种情绪都有色相/紧迫度定义，且 hue2 与 hue 错开',
  Object.keys(VL.emotionHues).length === 10 && Object.keys(VL.emotionUrgency).length === 10
  && near(pNormal.hue2, (pNormal.hue + 36) % 360, 1),
  { hues: VL.emotionHues, hue2: pNormal.hue2, hue: pNormal.hue });
ck('未知情绪回退为 calm，空文本/纯标点不出 NaN',
  VL.analyzeText(NORMAL, { emotion: 'not_an_emotion' }).emotion === 'calm'
  && isFinite(VL.analyzeText('', {}).pulseHz) && isFinite(VL.analyzeText('？！……', {}).brightness)
  && isFinite(VL.analyzeText('', {}).estDuration),
  { fallback: VL.analyzeText(NORMAL, { emotion: 'not_an_emotion' }).emotion,
    empty: VL.analyzeText('', {}).pulseHz });

// 波形：同样 1 秒内，急促的峰更多、更尖；缓慢的峰少而圆
function crossingsAtHalf(hz, urgency, seconds) {
  let cnt = 0, prev = null, samples = 400;
  for (let i = 0; i < samples; i++) {
    const t = (i / samples) * seconds;
    const w = VL.waveAt(t, hz, urgency);
    const above = w >= 0.5;
    if (prev !== null && above !== prev) cnt++;
    prev = above;
  }
  return cnt;
}
const crossSlow = crossingsAtHalf(pSlow.pulseHz, pSlow.urgency, 2.0);
const crossUrgent = crossingsAtHalf(pUrgent.pulseHz, pUrgent.urgency, 2.0);
ck('2 秒内 0.5 亮度阈穿越次数：急句明显多于慢句', crossUrgent >= crossSlow + 4,
  { slowCross: crossSlow, urgentCross: crossUrgent, slowHz: pSlow.pulseHz, urgentHz: pUrgent.pulseHz });
function sharpness(hz, urgency) {
  // 取 1/4 周期处（上升沿中段）：幂次越高越陡，越接近脉冲
  const quarter = 0.25 / hz;
  return VL.waveAt(quarter, hz, urgency);
}
ck('急句上升沿比慢句更陡（同相位处斜率/占比更高）',
  sharpness(3.2, 1.0) < sharpness(0.6, 0.02),
  { urgentAtQuarter: sharpness(3.2, 1.0), slowAtQuarter: sharpness(0.6, 0.02) });

// 帧序列：同一时间窗慢/急两种节奏
function frames(plan, n, dur) {
  const arr = [];
  for (let i = 0; i < n; i++) arr.push(VL.frameFromPlan(plan, (i / (n - 1)) * dur));
  return arr;
}
const fSlow = frames(pSlow, 120, 1.6);
const fUrgent = frames(pUrgent, 120, 1.6);
const maxSlowB = Math.max(...fSlow.map(x => x.brightness));
const maxUrgB = Math.max(...fUrgent.map(x => x.brightness));
const maxSlowOp = Math.max(...fSlow.map(x => x.opacity));
const maxUrgOp = Math.max(...fUrgent.map(x => x.opacity));
ck('1.6 秒内最高亮度：急句 >= 0.9，慢句 <= 0.5', maxUrgB >= 0.9 && maxSlowB <= 0.5,
  { slowMax: +maxSlowB.toFixed(3), urgentMax: +maxUrgB.toFixed(3) });
ck('1.6 秒内最高不透明度：急句 >= 0.85，慢句 <= 0.5', maxUrgOp >= 0.85 && maxSlowOp <= 0.5,
  { slowMaxOp: +maxSlowOp.toFixed(3), urgentMaxOp: +maxUrgOp.toFixed(3) });
ck('急句波峰数量多于慢句（帧序列局部峰计数）',
  (() => {
    function peaks(fs) { let c = 0; for (let i = 1; i < fs.length - 1; i++) if (fs[i].brightness > fs[i - 1].brightness && fs[i].brightness >= fs[i + 1].brightness && fs[i].brightness > 0.08) c++; return c; }
    return peaks(fUrgent) >= peaks(fSlow) + 2;
  })(),
  { slowPeaks: (() => { let c = 0; for (let i = 1; i < fSlow.length - 1; i++) if (fSlow[i].brightness > fSlow[i - 1].brightness && fSlow[i].brightness >= fSlow[i + 1].brightness && fSlow[i].brightness > 0.08) c++; return c; })(),
    urgentPeaks: (() => { let c = 0; for (let i = 1; i < fUrgent.length - 1; i++) if (fUrgent[i].brightness > fUrgent[i - 1].brightness && fUrgent[i].brightness >= fUrgent[i + 1].brightness && fUrgent[i].brightness > 0.08) c++; return c; })() });
ck('急句单帧平均亮度变化幅度大于慢句（起落更利落）',
  (() => {
    function mae(fs) { let s = 0; for (let i = 1; i < fs.length; i++) s += Math.abs(fs[i].brightness - fs[i - 1].brightness); return s / (fs.length - 1); }
    return mae(fUrgent) > mae(fSlow) * 1.6;
  })(),
  { slowMae: (() => { let s = 0; for (let i = 1; i < fSlow.length; i++) s += Math.abs(fSlow[i].brightness - fSlow[i - 1].brightness); return +(s / (fSlow.length - 1)).toFixed(4); })(),
    urgentMae: (() => { let s = 0; for (let i = 1; i < fUrgent.length; i++) s += Math.abs(fUrgent[i].brightness - fUrgent[i - 1].brightness); return +(s / (fUrgent.length - 1)).toFixed(4); })() });
ck('急句灯圈/光晕缩放大于慢句，且帧状态带 active/hue/wave',
  fUrgent[10].scale > fSlow[10].scale && fUrgent[10].active === true && typeof fUrgent[10].hue === 'number' && typeof fUrgent[10].wave === 'number',
  { slowScale: fSlow[10].scale, urgentScale: fUrgent[10].scale });
const inact = VL.inactiveState(fUrgent[10]);
ck('inactiveState 归零：active=false、opacity=0、brightness=0，保留上一帧色相',
  inact.active === false && inact.opacity === 0 && inact.brightness === 0 && inact.hue === fUrgent[10].hue,
  { active: inact.active, op: inact.opacity, b: inact.brightness, hue: inact.hue });
ck('analyzeText 估算时长随字数增长并落在合理区间', pNormal.estDuration > 1 && pUrgent.estDuration > 1 && VL.analyzeText(SLOW + SLOW, { emotion: 'calm' }).estDuration > pSlow.estDuration,
  { normal: pNormal.estDuration, urgent: pUrgent.estDuration, doubleSlow: VL.analyzeText(SLOW + SLOW, { emotion: 'calm' }).estDuration });

const passed = results.filter(r => r.ok).length;
const out = { suite: 'k658_unit', passed, failed: results.length - passed, total: results.length, results };
fs.mkdirSync(path.dirname(OUT), { recursive: true });
fs.writeFileSync(OUT, JSON.stringify(out, null, 2), 'utf8');
console.log(`\nK658 unit: ${passed}/${results.length} PASS`);
process.exit(passed === results.length ? 0 : 1);