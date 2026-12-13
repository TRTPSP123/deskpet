#!/usr/bin/env node
/**
 * DeskPet 素材包构建器（本机运行，不代下第三方素材）
 *
 * 用途：把一个已经下载并解压的 DSH whale-pet 目录，整理成 DeskPet 可导入的
 * petpack 文件夹。脚本不联网、不内置素材；素材授权仍按来源包自己的 LICENSE。
 *
 * 用法：
 *   node tools/petpack_build.js --src "F:\DeskPetPacks\_dsh_src\package\package" ^
 *     --out "F:\DeskPetPacks\dafeiyu" --id dafeiyu --name "大肥鱼"
 */
const fs = require("fs");
const path = require("path");

function arg(name, fallback) {
  const i = process.argv.indexOf("--" + name);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}
const src = path.resolve(arg("src", process.cwd()));
const out = path.resolve(arg("out", path.join(process.cwd(), "petpack")));
const id = arg("id", "dafeiyu").replace(/[^\w-]+/g, "_");
const name = arg("name", "大肥鱼");
const sourceUrl = arg("source-url", "https://www.npmjs.com/package/@luweiyabo/dsh-whale-pet");

function mkdir(p) { fs.mkdirSync(p, { recursive: true }); }
function copy(srcFile, dstDir, dstName) {
  mkdir(dstDir);
  fs.copyFileSync(srcFile, path.join(dstDir, dstName || path.basename(srcFile)));
}
function compact(s) { return String(s || "").replace(/\s+/g, " ").trim(); }

// 状态映射：DeskPet 的动作 id -> DSH 动画 id
const STATE_ANIM = {
  idle: "breathing",
  calm: "breathing",
  listen: "attentive_listening",
  chat: "attentive_listening",
  bubble: "attentive_listening",
  think: "deep_thought",
  work: "coding",
  write: "taking_notes",
  desk: "taking_notes",
  read: "taking_notes",
  web: "deep_thought",
  phone: "looking_around",
  tv: "looking_around",
  game: "gaming_rage",
  bored: "looking_around",
  travel: "floating_steps",
  sleep: "quick_nap",
  tired: "quick_nap",
  low: "quick_nap",
  sad: "quick_nap",
  wake: "startled_awake",
  stretch: "big_stretch",
  greet: "arrival_wave",
  wave: "cheerful_wave",
  happy: "happy_hop",
  excited: "happy_hop",
  laugh: "ticklish_giggle",
  shy: "shy_surprise",
  surprised: "shy_surprise",
  angry: "tsundere_pout",
  drag: "dragged_in_midair",
  drop: "turn_into_ball",
  eat: "eating_snacks",
  food: "eating_snacks",
  pet: "petting_a_cat",
  music: "carefree_humming",
  magic: "card_magic",
  festival: "setting_off_fireworks",
  poke: "jump_scare",
  celebrate: "happy_hop",
};
const STATE_LABELS = {
  idle: "待机", calm: "平静", listen: "侧耳听", chat: "聊天", bubble: "说话",
  think: "思考", work: "工作", write: "记录", desk: "在桌前", read: "阅读",
  web: "刷网页", phone: "看手机", tv: "看电视", game: "打游戏", bored: "发呆",
  travel: "出门走走", sleep: "睡觉", tired: "累了", low: "低落", sad: "难过",
  wake: "惊醒", stretch: "伸懒腰", greet: "打招呼", wave: "挥手", happy: "开心",
  excited: "兴奋", laugh: "笑", shy: "害羞", surprised: "惊讶", angry: "生气",
  drag: "被拖拽", drop: "变成球", eat: "吃东西", food: "吃东西", pet: "撸猫",
  music: "哼歌", magic: "变魔术", festival: "过节", poke: "被戳", celebrate: "庆祝",
};

mkdir(out);
const animRoot = path.join(out, "animations");
const previewRoot = path.join(out, "previews");
mkdir(animRoot); mkdir(previewRoot);

const clientPath = path.join(src, "lib", "client.js");
let text = "";
if (fs.existsSync(clientPath)) text = fs.readFileSync(clientPath, "utf8");

const entries = [];
if (text) {
  const re = /id:\s*'([^']+)'[\s\S]{0,420}?nameZh:\s*'([^']+)'[\s\S]{0,420}?category:\s*'([^']+)'/g;
  let m;
  while ((m = re.exec(text))) entries.push({ id: m[1], nameZh: compact(m[2]), category: m[3] });
}
// 没有 client.js 时递归扫描；这是普通用户文件夹的兜底路径
if (!entries.length) {
  (function walk(dir) {
    for (const f of fs.readdirSync(dir)) {
      const p = path.join(dir, f);
      const st = fs.statSync(p);
      if (st.isDirectory()) walk(p);
      else if (/\.(webm|mp4|gif|webp)$/i.test(f)) {
        entries.push({ id: path.basename(f, path.extname(f)), nameZh: path.basename(f, path.extname(f)), category: path.basename(path.dirname(p) || "misc") });
      }
    }
  })(src);
}

const animations = [];
for (const e of entries) {
  const srcFile = path.join(src, "assets", "thumb", e.category, e.id + ".webm");
  if (!fs.existsSync(srcFile)) continue;
  const rel = path.posix.join("animations", e.category, e.id + ".webm");
  copy(srcFile, path.join(animRoot, e.category), e.id + ".webm");
  const preview = path.join(src, "assets", "thumb", "static", e.category, e.id + ".webp");
  let previewRel = "";
  if (fs.existsSync(preview)) {
    previewRel = path.posix.join("previews", e.category, e.id + ".webp");
    copy(preview, path.join(previewRoot, e.category), e.id + ".webp");
  }
  animations.push({ id: e.id, name: e.nameZh, category: e.category, file: rel, preview: previewRel, loop: e.id === "breathing" });
}

// 封面优先用方形 icon，没有就用 poster/idle，再没有就用第一帧预览
let cover = "";
for (const p of ["assets/thumb/poster/icon.png", "assets/thumb/poster/idle.png", "cover.png", "cover.jpg", "avatar.png"]) {
  const abs = path.join(src, p);
  if (fs.existsSync(abs)) {
    const ext = path.extname(abs).toLowerCase();
    cover = "cover" + ext;
    fs.copyFileSync(abs, path.join(out, cover));
    break;
  }
}
if (!cover) {
  const first = animations.find(a => a.preview);
  if (first) {
    cover = "cover.webp";
    fs.copyFileSync(path.join(out, first.preview), path.join(out, cover));
  }
}

const states = {};
const used = {};
for (const [state, animId] of Object.entries(STATE_ANIM)) {
  const a = animations.find(x => x.id === animId);
  if (a) { states[state] = a.file; used[state] = a.name; }
}
const fallback = (animations.find(a => a.id === "breathing") || animations[0] || {}).file || "";
for (const [state, label] of Object.entries(STATE_LABELS)) {
  if (!states[state] && fallback) { states[state] = fallback; used[state] = label; }
}

const manifest = {
  schema: "deskpet.petpack/1",
  id,
  name,
  version: "0.2.1",
  author: "DSH whale pet / 本地导入",
  source: "本地素材包（用户自行提供）",
  source_url: sourceUrl,
  license: "素材授权以来源包 LICENSE / ASSET-LICENSE.md 为准；本包仅供本机导入测试，不随软件分发。",
  cover,
  canvas: { width: 640, height: 360 },
  cover_mode: "single",
  states,
  state_labels: used,
  animations,
};

fs.writeFileSync(path.join(out, "manifest.json"), JSON.stringify(manifest, null, 2), "utf8");

for (const f of ["ASSET-LICENSE.md", "THIRD_PARTY_ASSETS.md", "LICENSE", "README.md"]) {
  const abs = path.join(src, f);
  if (fs.existsSync(abs) && f !== "README.md") fs.copyFileSync(abs, path.join(out, f));
}
fs.writeFileSync(path.join(out, "ATTRIBUTION.md"), [
  "# 素材来源与授权", "",
  `- 素材包：${name}（${id}）`,
  `- 来源：${sourceUrl}`,
  "- 本包由本地脚本从用户自行下载的素材目录整理，DeskPet 不代下、不转存公开资源，也不随安装包分发。",
  "- 动画/角色版权归原作者及上游素材权利人所有；使用前请阅读来源包内的 LICENSE / ASSET-LICENSE.md。",
  "- 若来源包标注非商用，请勿把本包用于商业发行；商业版请更换已授权素材或取得作者书面许可。",
  "",
].join("\n"), "utf8");
fs.writeFileSync(path.join(out, "README.md"), [
  `# ${name} · DeskPet 素材包`, "",
  "## 怎么导入", "",
  "1. 打开 DeskPet 主窗口，右侧形象栏点「导入形象」。",
  "2. 选择本文件夹（不是压缩包）。",
  "3. 确认「我拥有这些素材的使用权」后导入。",
  "4. 导入后主窗口封面和对话动作会跟随素材包；点「恢复系统形象」可回退。", "",
  "## 说明", "",
  "- 这个包不包含任何联网下载逻辑，也不包含安装器。",
  "- 素材授权见 `ATTRIBUTION.md`、`ASSET-LICENSE.md`。",
  "- 当前映射是「动作状态 → 动画」，不是逐帧动作识别；用户自己的包也可以只放几张图/几段视频。", "",
].join("\n"), "utf8");

console.log(JSON.stringify({ out, id, name, cover, animations: animations.length, states: Object.keys(states).length }, null, 2));
