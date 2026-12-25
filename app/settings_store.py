"""设置项的唯一定义处：后端 schema、默认值、读取入口。

设计要点（2026-11-17 用户要求）：
- **加一项只改这里**：前端按 schema 渲染，不用改 HTML；
- 每项必须带 `desc`，前端点 ⓘ 弹出来，界面上不铺大段文字；
- `ready=False` 的项照样显示，但标灰「即将支持」，避免用户点了没反应还以为坏了；
- 值统一存 `settings` 表（key/value），内存缓存一份，改完立即生效。
"""
from __future__ import annotations

import json

from . import db

# K313 AI 工作台助理：各工作台当前可用模型/推理强度（实测 CLI 列表；对话里也可让总管调 list_models 实时查）
_ASST_EFFORT_LABELS = {
    "minimal": "最低（minimal）", "low": "低（low）", "medium": "中（medium）",
    "high": "高（high）", "xhigh": "很高（xhigh）", "max": "最高（max）",
}
_ASST_WB_MODELS = [
    ("hy4std", "HY4 Standard"), ("hy4flash-free", "HY4 Flash Free"), ("hy4flash", "HY4 Flash"),
    ("minimax-m4", "MiniMax M4"), ("minimax-m4-highspeed", "MiniMax M4 高速"),
    ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash"), ("glm-5.4", "GLM 5.4"), ("glm-5.3", "GLM 5.3"),
    ("glm-5.3-flash", "GLM 5.3 Flash"), ("glm-5.3-flashx", "GLM 5.3 FlashX"), ("glm-5.2", "GLM 5.2"),
    ("space-bunny", "Space Bunny"), ("minimax-m3.1-flash", "MiniMax M3.1 Flash"),
    ("minimax-m3-pay", "MiniMax M3 Pay"), ("kimi-k3.1-pro-highspeed", "Kimi K3.1 Pro 高速"),
    ("kimi-k3.1-pro", "Kimi K3.1 Pro"), ("kimi-k3-2", "Kimi K3.2"),
    ("kimi-k2.8-preview", "Kimi K2.8 Preview"), ("deepseek-v4-pro", "DeepSeek V4 Pro"),
    ("step-5", "Step 5"), ("mimo-v2.6-pro", "MiMo V2.6 Pro"),
]
_ASST_QODER_MODELS = [
    ("Auto", "Auto"), ("Fast", "Fast"), ("Qwen4-Max", "Qwen4-Max"), ("Qwen3.8-Max", "Qwen3.8-Max"),
    ("Qwen3.8-Flash", "Qwen3.8-Flash"), ("MiniMax-M4", "MiniMax-M4"), ("Step-5", "Step-5"),
    ("DeepSeek-V4-Pro", "DeepSeek-V4-Pro"), ("DeepSeek-Flash", "DeepSeek-Flash"),
    ("GLM-5.4", "GLM-5.4"), ("GLM-5.3", "GLM-5.3"), ("GLM-5.3-Flash", "GLM-5.3-Flash"),
    ("Kimi-K3.1-Pro", "Kimi-K3.1-Pro"), ("MiniMax-M3.1-Flash", "MiniMax-M3.1-Flash"),
    ("MiMo-V2.6-Pro", "MiMo-V2.6-Pro"),
]
_ASST_DOUBAO_MODELS = [
    ("9", "Auto（豆包）"), ("seed-2-2-preview", "豆包 2.2 Turbo"), ("5", "Doubao 2.1 Pro"),
    ("4", "Doubao 2.1 Turbo"), ("seed-lite-7b", "豆包 2.1 Lite"),
    ("person-deepseek-v4-pro-ga-260813", "DeepSeek V4 Pro"),
    ("person-kimi-k3-1-pro-261111", "Kimi K3.1 Pro（默认）"),
    ("person-kimi-k3-1-pro-highspeed-261111", "Kimi K3.1 Pro 高速"),
    ("person-kimi-k3-261111", "Kimi K3"), ("person-qwen4-max", "Qwen 4 Max"),
    ("person-qwen3-8-max", "Qwen 3.8 Max"), ("person-qwen3-8-flash", "Qwen 3.8 Flash"),
    ("person-glm-5-4", "GLM 5.4"), ("person-glm-5-3-261111", "GLM 5.3"),
    ("person-glm-5-3-flash-261111", "GLM 5.3 Flash"), ("person-minimax-m4", "MiniMax M4"),
    ("person-minimax-m4-highspeed", "MiniMax M4 高速"),
    ("person-mimo-v2-6-pro", "MiMo V2.6 Pro"), ("person-mimo-v2-6-flash", "MiMo V2.6 Flash"),
    ("person-step-5", "Step 5"), ("person-deepseek-v4-1-flash-261017", "DeepSeek V4.1 Flash"),
]


def _asst_model_options(models: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [("", "跟随工作台默认")] + list(models) + [("__custom__", "自定义模型 ID…")]


def _asst_effort_options(levels: tuple[str, ...]) -> list[tuple[str, str]]:
    return [("", "跟随工作台默认")] + [(x, _ASST_EFFORT_LABELS.get(x, x)) for x in levels]


_ASST_ITEM_DESC_COMMON = (
    "留空=使用该工作台自己的默认；选了就由总管在派任务时透传给对应 CLI。"
    "也可以在桌宠聊天里点名本次任务用哪个模型/推理强度（临时覆盖这里）。"
)
_ASST_LEAD_WB_DESC = (
    "WorkBuddy 作为总管时自己用的模型。留空=WorkBuddy 默认；改完下一轮对话生效，原远程会话保留。"
    "可选项来自当前 CLI 实测列表，新模型可选「自定义模型 ID…」手动填。"
)
_ASST_LEAD_DB_DESC = (
    "豆包作为总管（ACP 模式）时自己用的模型。留空=豆包 CLI 默认；启动 doubao acp serve 时加 --model。"
    "改完下一轮生效，原远程会话保留。"
)
_ASST_LEAD_EFFORT_DESC = (
    "总管自己的推理强度。留空=默认；改完下一轮生效。不同模型支持的档位可能不同，以 CLI 为准。"
)

# 分组顺序即界面顺序
SCHEMA: list[dict] = [
    {
        "group": "语音",
        "icon": "🔊",
        "items": [
            {"key": "voice.autoplay", "label": "自动播报", "type": "switch", "default": True,
             "desc": "打开后，小桌的每条回复都会自动朗读；关掉只显示文字，想听再点消息下面的「播放」。"},
            {"key": "voice.source_hint", "label": "播报时补一句来源", "type": "switch", "default": True,
             "desc": "回复里用到网上查来的信息时，语音会先说一句「我刚查了一下」。关掉就只念正文。"},
            {"key": "voice.speed", "label": "语速", "type": "select", "default": "1.0",
             "options": [("0.8", "慢"), ("1.0", "正常"), ("1.2", "快")],
             "desc": "只影响朗读快慢，不改音色。慢一点更适合听长内容。"},
            {"key": "voice.sound_effect", "label": "提示音效", "type": "switch", "default": False,
             "desc": "打开后，它每回一句话会响一声很轻的「叮」，不用等语音播报。关掉就静音，随你。"},
  {"key": "voice.provider", "label": "语音厂家", "type": "select", "default": "system",
   "options": [("system", "系统语音"), ("doubao", "豆包语音"), ("bailian", "阿里百炼")],
   "desc": "绿点=语音 Key 已接通，灰点=没填或失效。点灰的填 Key、验证通了就变绿并把填写框收起来。系统语音不用填 Key，换机器音色会变。"},
  {"key": "voice.api_key", "label": "语音 API Key", "type": "text", "default": "", "secret": True,
   "desc": "在上面语音厂家面板里填，这里不用管。百炼的语音 Key 和文字 Key 是同一个。"},
  {"key": "voice.speaker_id", "label": "音色 ID", "type": "text", "default": "",
   "desc": "在上面语音厂家面板里填，填完点「更换」即可换音色，换完输入框自动清空。"},
        ],
    },
    {
        "group": "搜索与联网",
        "icon": "🔎",
        "items": [
            {"key": "search.enabled", "label": "允许联网搜索", "type": "switch", "default": True,
             "desc": "关掉后小桌只用自己的知识回答，不会去网上查。问到新闻、股价这类实时信息时会说不知道。"},
            {"key": "search.browser_mode", "label": "浏览器模式", "type": "select", "default": "ondemand",
             "options": [("off", "不用浏览器"), ("ondemand", "用完就退")],
             "desc": "用完就退：查的时候临时开一个看不见的浏览器，抓完立刻关，多花不到 2 秒。不用浏览器最省资源，但有些网站抓不到。（常驻模式还没做，做出来才会出现在这里。）"
                       "用的是你自己电脑上已经装好的浏览器：先找 Edge，再找 Chrome，找不到就不走这条通道。"
                       "注意它只在后台无头运行，不会弹窗、不会动你正在开的窗口和登录状态。"},
            {"key": "search.browser_path", "label": "指定浏览器（可留空）", "type": "text", "default": "",
             "desc": "留空就自动找 Edge / Chrome。你要是只用 360、QQ、Brave 这类浏览器，把它 exe 的完整路径填这儿，"
                       "比如 D:\\360Chrome\\Chrome\\Application\\360chrome.exe。只认 Chromium 内核的（Chrome / Edge / 360 / QQ / Brave / Chromium），"
                       "Firefox、Safari 这类不行——它们不认这个抓取参数。填错了也不影响聊天，只是联网搜索这条走不通，会自动退回普通抓取。"},
            {"key": "search.show_source_tag", "label": "显示「刚查的」角标", "type": "switch", "default": True,
             "desc": "消息旁边标一个小角标，让你知道这条回复用过网上的资料。关掉就看不出来了。"},
            {"key": "persona.speaking_rules", "label": "查到东西时怎么说（自己调教）", "type": "textarea", "default": "",
             "desc": "你写什么它就照着说。也可以直接在聊天里跟它讲一句——比如「以后查到东西都主动报来源」「记住，回答别分点」，它自己就记到这儿，不用手动填。留空就按它自己的人格卡来。这是你驯养它的地方。"},
        ],
    },
    {
        "group": "明信片",
        "icon": "✉️",
        "items": [
            {"key": "travel.enabled", "label": "允许它出门旅行", "type": "switch", "default": True,
             "desc": "打开后它会按自己的作息偶尔出门；关掉就只在家待着，不再生成旅行、也不会寄旅行明信片。"
                       "这个开关也在信箱顶栏，随手就能开/关。"},
            {"key": "travel.frequency", "label": "出门频率", "type": "select", "default": "daily",
             "options": [("daily", "每天想出门"), ("random", "随机出门"),
                         ("every3", "约 3 天一次"), ("every5", "约 5 天一次")],
             "desc": "每天：白天只要得空就想出去，但它也会自己找理由偷懒（累了、想看电视、风大），不是打卡上班。"
                       "随机：不按天数，今天想不想出门每天自己抽一次。"
                       "约 3/5 天一次：按上次出门的日子算，没到日子就不出门。"
                       "8–15 点去远一点的地方待半天；15–20 点只在附近商圈、公园溜达一圈，90 分钟就回来。"},
            {"key": "postcard.enabled", "label": "旅行时寄明信片", "type": "switch", "default": False,
             "desc": "打开后，它每次出门旅行到一个地方，会给你寄一张明信片（每个地方每趟只寄一张，不重复、追问也不会补发）。关掉就只是单纯出去玩，不寄。"
                       "明信片要配图，得先有能生图的 Key。默认按画面自动挑：风景先试智谱（免费档），"
                       "美食、民俗物件和建筑地标先试豆包（Seedream 5.5），最后用百炼兜底。"
                       "也可以在信箱顶栏的「生图模型」里指定固定用哪家，并在下面选地址面小图要不要生成、"
                       "邮票用系统龙纹票还是按地点现画；三家都没 Key 就只写文字、不配图。"},
            {"key": "postcard.interval_days", "label": "隔多久寄一张", "type": "select", "default": "1",
              "options": [("1", "每天 1 张"), ("3", "每 3 天 1 张"), ("7", "每 7 天 1 张"), ("14", "每 14 天 1 张")],
              "desc": "按正常尺度来，别一天到晚往外寄。它旅行时才会寄，所以间隔是「至少隔这么久」，"
                        "出门少的时候会更稀；同一个地方当天不重复寄。想停就关上面的开关。"},
            {"key": "postcard.daily_limit", "label": "每天最多自动寄几张（硬上限）", "type": "select", "default": "1",
             "options": [("1", "1 张"), ("2", "2 张"), ("3", "3 张")],
             "desc": "只管它旅行时自动寄的，寄满当天就停，第二天重新算；在信箱里手动点的卡不占这个额度。"
                       "平时保持 1 张就够，间隔已经在上面那个「隔多久寄一张」里控了。"
                       "每寄一张要调一次生图模型（豆包约 0.2 元、百炼约 0.14 元、智谱免费档 0 元），"
                       "并占一点本地空间：2K 主图压成 WebP 后约 350 KB、地址面小图约 30 KB。"},
            {"key": "postcard.dir", "label": "明信片/邮票存放目录", "type": "text", "default": "",
             "placeholder": "%APPDATA%\\DeskPet\\data\\postcards",
             "desc": "留空就跟聊天记忆放在同一个总文件夹下的 postcards\\ 里（默认，推荐）；"
                       "记忆库、明信片、邮票、背景、语音都在一起，换电脑时整个 data 文件夹拷走就行。"
                       "要单独放别处再填绝对路径，旧图会自动搬过去。"},
            {"key": "postcard.address", "label": "收件地址（写在明信片背面）", "type": "textarea", "default": "",
             "placeholder": "例：安徽省合肥市包河区徽州大道 100 号",
             "desc": "填你这边的收件地址，它寄明信片时背面就照这个写，最多两行。邮编不用填，寄的时候按地址里的市上网搜一个（就填到市一级，不细抠街道），地址没变不会重复搜。留空就写「安徽省合肥市」。不写门牌也不影响，明信片本来就是个念想。"},
        ],
    },
    {
        "group": "聊天体验",
        "icon": "💬",
        "items": [
            {"key": "llm.active", "label": "用哪个模型", "type": "select",
             "default": "ark:doubao-seed-character-260628",
             "options": [
                 {"value": "ark:doubao-seed-evolving", "label": "豆包（基础·快速迭代）"},
                 {"value": "ark:doubao-seed-2-1-pro-260915", "label": "豆包（旗舰·强）"},
                 {"value": "ark:doubao-seed-2-1-lite-260915", "label": "豆包（基础·便宜）"},
                 {"value": "ark:doubao-seed-2-1-turbo-260628", "label": "豆包（基础·快）"},
                 {"value": "ark:doubao-seed-2-1-pro-260628", "label": "豆包（旗舰·稳）"},
                 {"value": "ark:doubao-seed-2-0-lite-260428LTS", "label": "豆包（基础·便宜）"},
                 {"value": "ark:doubao-seed-2-0-mini-260428LTS", "label": "豆包（基础·最省）"},
                 {"value": "ark:doubao-seed-character-260628", "label": "豆包（基础·角色型）"},
                 {"value": "deepseek:deepseek-flash", "label": "DeepSeek（基础·便宜（V4.1 Flash））"},
                 {"value": "deepseek:deepseek-v4-pro", "label": "DeepSeek（旗舰·强）"},
                 {"value": "glm:glm-5.3", "label": "智谱 GLM（旗舰·强）"},
                 {"value": "glm:glm-5.2", "label": "智谱 GLM（旗舰·强）"},
                 {"value": "glm:glm-5.1", "label": "智谱 GLM（旗舰·强）"},
                 {"value": "glm:glm-5-turbo", "label": "智谱 GLM（基础·快）"},
                 {"value": "glm:glm-5", "label": "智谱 GLM（旗舰·强）"},
                 {"value": "glm:glm-4.7", "label": "智谱 GLM（旗舰·稳）"},
                 {"value": "glm:glm-4.7-flashx", "label": "智谱 GLM（基础·便宜）"},
                 {"value": "glm:glm-4.7-flash", "label": "智谱 GLM（基础·免费）"},
                 {"value": "glm:glm-4.5-air", "label": "智谱 GLM（基础·便宜）"},
                 {"value": "glm:glm-4.5-airx", "label": "智谱 GLM（基础·极速）"},
                 {"value": "glm:glm-4.5", "label": "智谱 GLM（旗舰·稳）"},
                 {"value": "glm:glm-4-long", "label": "智谱 GLM（基础·长文）"},
                 {"value": "glm:glm-4-flashx-250414", "label": "智谱 GLM（基础·便宜）"},
                 {"value": "glm:glm-4-flash-250414", "label": "智谱 GLM（基础·免费）"},
                 {"value": "glm:glm-4-plus", "label": "智谱 GLM（旗舰·稳）"},
                 {"value": "glm:glm-4-air-250414", "label": "智谱 GLM（基础·便宜）"},
                 {"value": "glm:glm-z1-air", "label": "智谱 GLM（基础·推理）"},
                 {"value": "glm:glm-z1-airx", "label": "智谱 GLM（基础·推理）"},
                 {"value": "glm:glm-z1-flashx", "label": "智谱 GLM（基础·免费推理）"},
                 {"value": "glm:glm-z1-flash", "label": "智谱 GLM（基础·免费推理）"},
                 {"value": "kimi:kimi-k3.1-pro", "label": "Kimi（旗舰·强）"},
                 {"value": "kimi:kimi-k3.1-pro-highspeed", "label": "Kimi（旗舰·快（贵））"},
                 {"value": "kimi:kimi-k3", "label": "Kimi（旗舰·强）"},
                 {"value": "kimi:kimi-k2.8-preview", "label": "Kimi（基础·预览）"},
                 {"value": "kimi:kimi-k2.7-code", "label": "Kimi（基础·代码）"},
                 {"value": "kimi:kimi-k2.7-code-highspeed", "label": "Kimi（基础·代码快）"},
                 {"value": "kimi:kimi-k2.6", "label": "Kimi（基础·便宜）"},
                 {"value": "qwen:qwen4-max", "label": "通义千问（旗舰·强）"},
                 {"value": "qwen:qwen3.8-max", "label": "通义千问（旗舰·强）"},
                 {"value": "qwen:qwen3.8-flash", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen3.7-max", "label": "通义千问（旗舰·强）"},
                 {"value": "qwen:qwen3.7-plus", "label": "通义千问（基础·均衡）"},
                 {"value": "qwen:qwen3.7-flash", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen3.6-plus", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen3.6-flash", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen3.5-plus", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen3.5-flash", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen-plus", "label": "通义千问（基础·稳）"},
                 {"value": "qwen:qwen-max", "label": "通义千问（旗舰·稳）"},
                 {"value": "qwen:qwen-flash", "label": "通义千问（基础·便宜）"},
                 {"value": "qwen:qwen-long", "label": "通义千问（基础·超长文）"},
                 {"value": "qwen:qwen-plus-character", "label": "通义千问（基础·角色）"},
             ],
             "desc": "按厂家分组，点一下就换，立刻生效。绿点=这家填了 Key 且能用；灰点=没填或失效（欠费/key 不对/连不上）。点灰的那一行会冒出填 API 的框，验证通了就变绿、输入框自动收起；以后失效会再变灰。每家下面只列能聊天的文字模型，后面标了「基础·便宜 / 旗舰·强」；语音、图像、视频、向量模型都不在这里。模型名按各家官方文档 2026-11-30 核对过，旧名（deepseek-chat、kimi-latest、glm-4-flash）会自动换成现在能用的。想切换说话风格就用旗舰模型：基础档听得懂话但风格分不明显。"},
            {"key": "llm.thinking_budget", "label": "思考深度", "type": "slider",
             "default": "300", "min": 0, "max": 1000, "step": 100, "unit": "token",
             "desc": "它回答前先在心里过一遍的量。0 关掉：回得快、最短，但很容易变成客服腔；300 是现在默认；往上拉：话更有细节，但两个代价——越深越容易自己编细节，也越费钱。注意：角色型模型（character）不支持这一项，切过去会自动忽略。"},
            {"key": "chat.depth_mode", "label": "深度对话（长回复）", "type": "switch", "default": False,
             "desc": "关着是日常聊天：一两句、短、像发微信。打开后它回复会变长、给真判断和理由，能聊到三四段——适合你想认真聊一件事的时候。"
                     "**模型能力是硬门槛**：这个开关只负责放开长度限制，基础模型（Character、DeepSeek Chat、GLM Flash、千问 Plus/Turbo）照样写不出深度，会变成长而空；"
                     "想要真的深，把上面「用哪个模型」换成旗舰档（DeepSeek R1、豆包 Pro、GLM-4.6、千问 Max、Kimi），两个一起开才对。"
                     "另外：你直接在话里说「帮我分析分析」「你怎么看」这类，它会自动按深度模式答，不用手动开。"},
            {"key": "chat.typewriter", "label": "逐字显示（不推荐）", "type": "switch", "default": False,
             "desc": "默认关：整句直接出现，靠「一句一句出」制造节奏，更像真人。打开会一个字一个字蹦，容易显得像机器在打字。"},
            {"key": "chat.split_bubbles", "label": "一条回复分成几段显示", "type": "switch", "default": True,
             "desc": "小桌说的一段话如果分成几段，会拆成几个气泡依次出现，更像真人连发。关掉就挤在一个气泡里。"},
            {"key": "persona.style_mode", "label": "说话风格（可随时切着试）", "type": "select", "default": "balanced",
             "options": [("balanced", "平衡（原来的样子）"), ("witty", "俏皮嘴贫"),
                         ("silly", "呆萌迟钝"), ("spicy", "有态度有记忆点")],
             "desc": "换一种说话的味道，随时切，不用重启。俏皮=嘴快爱接话；呆萌=慢半拍、认真到有点可爱；有态度=有自己的小偏爱小执念，不当老好人。【重要】要用旗舰模型（DeepSeek R1 已验证最好，或 Pro/4.6/Max/Kimi）风格才明显分得出来；基础模型（Character、DeepSeek Chat）只能微调、看着都差不多。你自己在「说话规矩」里写的话优先级最高，会压住这里的风格。低落或认真时它会自动收起风格、稳稳说话。"},
            {"key": "pet.gender", "label": "性别", "type": "select", "default": "male",
             "options": [{"value": "male", "label": "男生"}, {"value": "female", "label": "女生"}],
             "desc": "第一次选完就定了：换形象会连头像带说话气质一起换，来回切会有割裂感。"},
            {"key": "pet.look", "label": "长相", "type": "select", "default": "1",
             "options": [{"value": "1", "label": "形象一"}, {"value": "2", "label": "形象二"},
                         {"value": "3", "label": "形象三"}],
             "desc": "挑你看着顺眼的那张，不是年龄。以后还会加新形象，加了这里就多一个选项。"},
            {"key": "app.gender_chosen", "label": "形象已选过", "type": "switch", "default": False,
             "desc": "内部标记，用来只问一次。不用管它。"},
            {"key": "app.style_chosen", "label": "说话风格已选过", "type": "switch", "default": False,
             "desc": "内部标记，第一次开局问一次风格就记下来。不用管它。"},
            {"key": "chat.face", "label": "偶尔加个颜文字", "type": "switch", "default": False,
             "desc": "只管颜文字（(´･ω･`) 这类），默认关，十枚封顶、不连着冒、问句和情绪重的时候不冒。"
                     "气泡上方那个「（手上翻着书）」是另一回事：它跟着你在做什么走，不受这个开关管。"},
            {"key": "chat.avatar_face", "label": "按情绪换表情", "type": "switch", "default": True,
             "desc": "回得高兴就笑一点、低落就沉一点。表情图没到时会自动用主图，不会破图。"},
            {"key": "chat.typing_indicator", "label": "等待时显示跳动的点", "type": "switch", "default": True,
             "desc": "它思考的时候显示三个点。关掉就只有空白等待。"},
            {"key": "chat.thinking_pace", "label": "回复前先「想一下」（拟人节奏）", "type": "switch", "default": True,
             "desc": "真人回话不会秒回：短的回答停半秒左右，长一点的一两秒，最长不超过 2.5 秒；模型本来就想得久的话不再额外等。"
                     "你连着发两条、或者在让它办事（查东西、开闹钟这类）时不等。处熟了（聊过 30 天以上）等待打对折。关掉就恢复秒回。"},
            {"key": "chat.repair_ladder", "label": "认错要有台阶（出错修复）", "type": "switch", "default": True,
             "desc": "你说「你刚才不是这么说的」「你答应过我的」「你根本没帮我查」这类话时，它会在回话前先认下来：第一次是承认、重说；"
                     "24 小时内同一类再来一次就道歉+当场补上；第三次会自嘲一句并说怎么改。关掉就还像以前一样当没听见。"},
            {"key": "chat.self_ref", "label": "偶尔自己想起旧事（自我参照）", "type": "switch", "default": True,
             "desc": "它偶尔会想起你一周以前说过的话（比如「你上次说要去合肥出差」），而不是只接眼前这句。"
                     "有节制：任意 5 轮里最多提 2 次，同一条旧事 24 小时内不会重复提。关掉就完全不提旧事。"},
             {"key": "ui.reduce_motion", "label": "少动一点（减少动画）", "type": "switch", "default": False,
              "desc": "开了以后气泡弹出、符号跳动、切换页面这些动画都会停掉，只保留必要的状态变化。晕动、或者觉得屏幕太晃的时候用。"},
            {"key": "ui.rituals", "label": "每日小仪式", "type": "switch", "default": True,
              "desc": "早上、下午、晚上各一个窗口里的小动作，不弹气泡、不出声、不主动发消息；关掉就完全不演。"},
            {"key": "ui.event_seg_shadow", "label": "记事件分段（影子对照）", "type": "switch", "default": True,
              "desc": "每轮在后台按「一件事」把聊天切段并做一次检索对照，只写本地记录、不影响回复也不外发；"
                      "用来攒数据看这种切法是不是比你现在的记忆找回更准。关掉就完全不跑。"},
            {"key": "ui.focus_auto", "label": "全屏时自动安静", "type": "switch", "default": True,
             "desc": "你看视频、开会、打游戏（前台窗口铺满屏幕）时，它自动不主动开口、不出声；退出全屏就恢复。只判断窗口有没有铺满屏幕，不读取窗口内容。"},
            {"key": "etiquette.enabled", "label": "场合感礼仪（知道什么时候让路）", "type": "switch", "default": True,
             "desc": "开会时自动收起，看全屏时让路，写文档/写代码时安静陪着，离开场合自己回来。只读前台窗口类别和是否全屏，不读标题和内容、不上传；每种场合的应对可在桌宠菜单「场合礼仪」里改。"},
            {"key": "ui.font_size", "label": "字大小", "type": "select", "default": "标准",
             "options": ["小", "标准", "大", "特大"],
             "desc": "聊天文字和界面文字一起缩放。小=14px、标准=15px、大=17px、特大=19px；系统放大倍率高的电脑上选「小」更合适。"},
            {"key": "billing.info", "label": "模型花费（估算）", "type": "info", "default": "",
             "desc": "按每次调用返回的真实 token 用量估算，切模型也算在一起。DeepSeek 已按高峰/空闲分时段算，但节假日没剔除；部分模型没官方单价时用参考价。所以这是估算，不是账单——准确数字请以各家控制台为准。"},
            {"key": "billing.daily_budget", "label": "每日提醒线（不是上限）", "type": "slider",
             "default": "10", "min": 1, "max": 100, "step": 1, "unit": "元",
             "desc": "只用来提醒：用到 80% 和 95% 各提醒你一次充值。超了照常能聊，不会自动断供。具体花了多少看上面「模型花费」。"},
        ],
    },
    {
        "group": "字体",
        "icon": "✍️",
        "items": [
            {"key": "font.postcard", "label": "明信片单独用", "type": "font", "default": "",
             "desc": "只换明信片卡面上的字；不选就保持系统字体。上传的字体和内置字体都能选。"},
            {"key": "font.diary", "label": "日记本单独用", "type": "font", "default": "",
             "desc": "只换日记本里的字；不选就保持系统字体。日记正文、标题和页边小字会一起换。"},
            {"key": "font.chat", "label": "对话单独用", "type": "font", "default": "",
             "desc": "只换对话里的字；不选就保持系统字体。聊天气泡和输入框会一起换，顶部状态栏和设置面板不变。"},
            {"key": "font.moments", "label": "朋友圈单独用", "type": "font", "default": "",
             "desc": "只换朋友圈页面的字；不选就保持系统字体。正文、评论和昵称会一起换。"},
        ],
    },
    {
        "group": "背景",
        "icon": "🖼️",
        "items": [
            {"key": "background.chat", "label": "聊天窗口背景", "type": "background", "slot": "chat", "default": "",
             "desc": "给聊天窗口换一张背景图。图片自动铺满窗口、不拉伸；不设置就用原来的底色。"},
            {"key": "background.moments", "label": "朋友圈背景", "type": "background", "slot": "moments", "default": "",
             "desc": "给朋友圈换一张背景图。图片自动铺满窗口、不拉伸；不设置就用原来的渐变底色。"},
        ],
    },
    {
        # 2026-12-01 按用户给的《聊天通道说明文档》重做：
        # 四态单选、互斥、一次只走一条；凭证全在用户手里，本软件不托管账号、不代运营。
        "group": "聊天通道",
        "icon": "📡",
        "items": [
            {"key": "channel.mode", "label": "用哪条通道跟它聊", "type": "radio", "default": "off",
             "options": [
                 {"value": "off", "label": "关（默认）", "desc": "不开任何外部通道。桌面里聊就够了，也不会有任何网络长连接。"},
                 {"value": "qq", "label": "QQ 官方机器人", "desc": "推荐。走 QQ 开放平台（q.qq.com）的官方接口，WebSocket 长连接，不用公网 IP、不用域名、不登真实号。"},
                 {"value": "feishu", "label": "飞书自建应用机器人", "desc": "推荐。走 open.feishu.cn 的企业自建应用，长连接收事件，1 人团队就能建，不用营业执照。"},
             ],
             "desc": "一次只能走一条，两个官方通道互斥：选了 QQ 官方，飞书那条就自动断开，不会双发。消息不出现在我们软件里——QQ 出现在机器人私聊窗口，飞书出现在那个应用的私聊窗口；主界面只显示「通道：已连接」。跟桌面共用同一份记忆。每条通道下面都跟着它的搭建步骤。"},
            {"key": "channel.status", "label": "通道状态", "type": "info", "default": "",
             "desc": "绿点=选中的那条已经连上；灰点=没开或没连上。连不上时这里会写原因（没填凭证 / 凭证被拒 / 平台没发布版本 / 端口不通）。"},
            {"key": "action.channel_probe", "label": "自动探测", "type": "action",
             "default": "",
             "desc": "拿现在填的凭证去平台问一次：能换到令牌就说明凭证是对的。这一步不连消息、不发消息，只是验钥匙。"},
            {"key": "channel.qq_appid", "label": "QQ · AppID", "type": "text", "default": "",
             "desc": "QQ 开放平台 → 机器人详情页里的 AppID。开放平台账号和 QQ 号不是一回事，第一次要注册、做个人实名。"},
            {"key": "channel.qq_secret", "label": "QQ · AppSecret", "type": "text", "default": "", "secret": True,
             "desc": "同一页下面那串。只完整显示一次，离开页面再看就得重置；现在就存进你自己的记事本。这串等于机器人的钥匙，别发群里。"},
            {"key": "channel.feishu_appid", "label": "飞书 · App ID", "type": "text", "default": "",
             "desc": "开放平台 → 你的应用 → 基础信息 → 凭证与基础信息，cli_ 开头那串。"},
            {"key": "channel.feishu_secret", "label": "飞书 · App Secret", "type": "text", "default": "", "secret": True,
             "desc": "同一页的 App Secret。填完记得去「应用能力」里加机器人、「权限管理」开三项只读/发消息权限，再「事件与回调」订阅 im.message.receive_v1 并发布版本——权限和事件都得发布后才生效。"},
        ],
    },
    {
        "group": "主动与打扰",
        "icon": "🔔",
        "items": [
            {"key": "proactive.continuous", "label": "持续主动聊天", "type": "switch", "default": True,
             "desc": "开着：页面不关，它就会主动找话题。但它会试探——先连着递三四句，你一直不回，就拉到 10 分钟、20 分钟才各说一句，再没回就彻底安静，等你开口才恢复。关掉：只在你说话时它才回。"},
            {"key": "presence.desktop_enabled", "label": "电脑端主动发言", "type": "switch", "default": True,
             "desc": "这是电脑端的发言总闸，手机和电脑上是同一个开关。你人在手机前、或者离开电脑了，把它关掉——电脑端就不再主动说话。手机上关掉，电脑端也一样停。注意：只影响它主动找你，你主动说话它照样回。手机端开着会话界面时，电脑端会自动不插话，不用手动关。"},
            {"key": "proactive.quiet_respect", "label": "深夜和清晨不主动打扰", "type": "switch", "default": True,
             "desc": "开着：23:00~6:00 它不主动找你（你正在聊、它接话不算）。关掉：几点都可能来找你。"},
        ],
    },
    {
        "group": "轻提醒",
        "icon": "💧",
        "items": [
            {"key": "reminder.water_on", "label": "喝水轻提醒", "type": "switch", "default": False,
             "desc": "打开后，隔一段时间在桌宠侧栏轻轻冒一张小纸条提醒你喝口水；点「喝过了」从现在重新计时，点「等会儿」10 分钟后再提醒。不弹系统通知、不响铃；专注/别打扰、全屏自动安静和深夜会自动压住，等安静结束再冒泡。默认关。"},
            {"key": "reminder.water_minutes", "label": "喝水间隔", "type": "slider", "default": "60",
             "min": 30, "max": 180, "step": 15, "unit": "分钟",
             "desc": "两次喝水提醒之间隔多久。只影响下一次计时，已经在等你的那张小纸条不会因此消失。"},
            {"key": "reminder.stand_on", "label": "起身活动轻提醒", "type": "switch", "default": False,
             "desc": "打开后，隔一段时间在桌宠侧栏提醒你站起来走两步；点「起来走过了」重新计时。同样不弹系统通知、不响铃，安静时自动压住；默认关。"},
            {"key": "reminder.stand_minutes", "label": "起身间隔", "type": "slider", "default": "60",
             "min": 30, "max": 180, "step": 15, "unit": "分钟",
             "desc": "两次起身提醒之间隔多久。久坐多的话可以调到 45 或 30 分钟。"},
        ],
    },
    {
        "group": "桌宠生活管家",
        "icon": "🗂️",
        "items": [
            {"key": "butler.paper.auto", "label": "每天自动出早报和晚报", "type": "switch", "default": True,
             "desc": "打开后，到点由 AI 管家自动生成当天早报（外部资讯 + 今日计划 + 账目）和晚报（当天实际完成/进行中/未完成/突发 + 计划对照 + 账目），并写进主会话。关掉后仍可在对话里说「看早报」「看晚报」手动生成。"},
            {"key": "butler.paper.morning_time", "label": "早报时间", "type": "text", "default": "08:00",
             "desc": "24 小时制 HH:MM。只在 05:00–12:00 之间触发；没开电脑错过当时时段不会补发，可手动说「生成早报」。"},
            {"key": "butler.paper.evening_time", "label": "晚报时间", "type": "text", "default": "21:00",
             "desc": "24 小时制 HH:MM。只在 18:00–24:00 之间触发；晚报内容来自你当天主动报的计划和实际进展。"},
        ],
    },
    {
        "group": "记忆与隐私",
        "icon": "🧠",
        "items": [
                        {"key": "mem.recall_fallback", "label": "想不起时按印象补一条", "type": "switch", "default": True,
             "desc": "问起一件事没对上线索时，允许它按印象里最重的那条补一句；关掉更严格，可能直接答「记不清」。"},
            {"key": "memory.redact_pii", "label": "记忆脱敏", "type": "switch", "default": True,
             "desc": "打开后，写到长期记忆、摘要、事件和搜索索引里的 API Key、密码、手机号、邮箱、身份证会变成 [REDACTED:类型]；聊天原文仍保留，不影响你回看。关掉后新写入的记忆会保留原文，已有记录不会自动还原。"},
            {"key": "memory.cross_session", "label": "跨会话记忆", "type": "switch", "default": True,
             "desc": "换了新会话，它还记得之前聊过的事。关掉就是每个会话各记各的，翻旧账翻不到。"},
            {"key": "memory.event_seg_inject", "label": "按事情记的旧事（事件分段）", "type": "switch", "default": True,
             "desc": "把最近聊过的内容按「一件事」整理成几条旧事（结论 + 一句原话），跟你原来的记忆块放在一起用，"
                     "问起以前的事时更不容易答「你没说过」。纯本机、不联网、不调模型。关掉就只按原来的记忆块来。"},
        ],
    },
    {
        "group": "AI 工作台助理",
        "icon": "🧭",
        "items": [
            {"key": "assistant.enabled", "label": "启用 AI 工作台总管", "type": "switch", "default": False,
             "desc": "打开后，主聊天会交给总管（WorkBuddy 或豆包）：普通聊天由总管直接回答，要干活时由它通过本地 Workbench Hub 派给 Qoder CN / WorkBuddy / 豆包等下级工作台，再把结果汇总回来。关掉就恢复原来的桌宠闲聊。首次使用前 CLI 要先登录好。"},
            {"key": "assistant.lead", "label": "总管工作台", "type": "select", "default": "workbuddy",
             "options": [("workbuddy", "小布 · WorkBuddy"), ("doubao", "小豆 · 豆包（ACP）")],
             "desc": "可热切换：WorkBuddy 总管叫「小布」，用下边这份 MCP 配置；豆包 ACP 总管叫「小豆」，只自动放行 workbench_hub 工具，高风险仍回桌宠审批。切换后按各自总管分别记忆远程会话。"},
            {"key": "assistant.lead_workbuddy_model", "label": "总管模型（小布 · WorkBuddy）", "type": "select",
             "default": "", "options": _asst_model_options(_ASST_WB_MODELS), "allow_custom": True,
             "desc": _ASST_LEAD_WB_DESC},
            {"key": "assistant.lead_workbuddy_effort", "label": "总管推理强度（小布 · WorkBuddy）", "type": "select",
             "default": "", "options": _asst_effort_options(("minimal", "low", "medium", "high", "xhigh", "max")),
             "desc": _ASST_LEAD_EFFORT_DESC},
            {"key": "assistant.lead_doubao_model", "label": "总管模型（小豆 · 豆包 ACP）", "type": "select",
             "default": "", "options": _asst_model_options(_ASST_DOUBAO_MODELS), "allow_custom": True,
             "desc": _ASST_LEAD_DB_DESC},
            {"key": "assistant.lead_doubao_effort", "label": "总管推理强度（小豆 · 豆包 ACP）", "type": "select",
             "default": "", "options": _asst_effort_options(("low", "medium", "high", "xhigh", "max")),
             "desc": _ASST_LEAD_EFFORT_DESC},
            {"key": "assistant.workbuddy_model", "label": "下级默认 · 小布（WorkBuddy）模型", "type": "select",
             "default": "", "options": _asst_model_options(_ASST_WB_MODELS), "allow_custom": True,
             "desc": "派给 WorkBuddy 的任务默认用哪个模型。" + _ASST_ITEM_DESC_COMMON},
            {"key": "assistant.workbuddy_effort", "label": "下级默认 · 小布（WorkBuddy）推理强度", "type": "select",
             "default": "", "options": _asst_effort_options(("minimal", "low", "medium", "high", "xhigh", "max")),
             "desc": "派给 WorkBuddy 的任务默认推理强度。" + _ASST_ITEM_DESC_COMMON},
            {"key": "assistant.qoder_cn_model", "label": "下级默认 · 小千（千问 / Qoder CN）模型", "type": "select",
             "default": "", "options": _asst_model_options(_ASST_QODER_MODELS), "allow_custom": True,
             "desc": "派给 Qoder CN 的任务默认用哪个模型；自定义/BYOK 模型可选「自定义模型 ID…」填模型ID。" + _ASST_ITEM_DESC_COMMON},
            {"key": "assistant.qoder_cn_effort", "label": "下级默认 · 小千（千问 / Qoder CN）推理强度", "type": "select",
             "default": "", "options": _asst_effort_options(("low", "medium", "high", "xhigh", "max")),
             "desc": "派给 Qoder CN 的任务默认思考强度（--reasoning-effort）。" + _ASST_ITEM_DESC_COMMON},
            {"key": "assistant.doubao_model", "label": "下级默认 · 小豆（豆包 CLI）模型", "type": "select",
             "default": "", "options": _asst_model_options(_ASST_DOUBAO_MODELS), "allow_custom": True,
             "desc": "派给豆包 CLI 的任务默认用哪个模型。" + _ASST_ITEM_DESC_COMMON},
            {"key": "assistant.doubao_effort", "label": "下级默认 · 小豆（豆包 CLI）推理强度", "type": "select",
             "default": "", "options": _asst_effort_options(("low", "medium", "high", "xhigh", "max")),
             "desc": "派给豆包 CLI 的任务默认推理强度。" + _ASST_ITEM_DESC_COMMON + "小浣熊 Web 固定使用网页默认模型/强度，暂不支持指定。"},
            {"key": "assistant.hub_config", "label": "Hub MCP 配置", "type": "text",
             "default": "",
             "desc": "WorkBuddy 启动时通过 --mcp-config 挂载、豆包 ACP 通过 mcpServers 挂载的 Workbench Hub 配置文件。留空=自动放在桌宠数据目录；点上方「接入向导」会自动生成，不用手改。"},
            {"key": "assistant.hub_db", "label": "Hub 账本数据库", "type": "text",
             "default": "",
             "desc": "桌宠读取任务进度、展示审批卡、写入审批结果的数据库；要和上面 MCP 配置里的 WORKBENCH_HUB_DB 是同一个文件。留空=自动放在桌宠数据目录。"},
            {"key": "assistant.workspace", "label": "总管工作目录", "type": "text",
             "default": "",
             "desc": "总管会话默认从这里开始干活。留空=自动放在桌宠数据目录；旧机器上已有 F 盘工作目录时优先沿用旧目录。"},
            {"key": "assistant.timeout_s", "label": "单轮最长等待", "type": "slider", "default": "240",
             "min": 30, "max": 600, "step": 30, "unit": "秒",
             "desc": "一条指令交给总管后最多等多久。超时会中断本轮并回一条提示，避免一直卡着。"},
            {"key": "assistant.hub_script", "label": "Hub 脚本路径（可留空）", "type": "text", "default": "",
             "desc": "桌宠点「允许」后要调用它执行已批准的任务。留空就自动找项目里的 scripts/workbench_hub_mcp.py；打包版找不到时在这里填完整路径。"},
            {"key": "assistant.autonomy_enabled", "label": "小桌自主探索（手帐 + 每日小票）", "type": "switch", "default": True,
             "desc": "打开后，小桌在空闲时会自己翻本机手帐（约定/回忆/待办/想法），写进手帐并生成一张「每日自由活动小票」。它只能看和记，不会自动改文件、不会自动派活；免打扰、全屏自动安静、深夜或到达上限时自动跳过；想改什么会写在小票里等你接受、搁置或拒绝。"},
            {"key": "assistant.autonomy_lead_chat", "label": "无聊时和总管聊两句", "type": "switch", "default": True,
             "desc": "打开后，小桌无聊时会拿手帐里的小事找总管聊两句（每天最多 1 次，走独立会话，不污染你的主聊天）。总管只给建议，不能派活或改文件；免打扰/全屏自动安静/深夜/主聊天没开总管时自动跳过。"},
            {"key": "assistant.autonomy_daily", "label": "自主探索每天最多几次", "type": "slider", "default": "2",
             "min": 1, "max": 6, "step": 1, "unit": "次",
             "desc": "小桌自动翻手帐的每日上限（手动点「让它转转」不算在这个名额里）；晚上 23:00–次日 7:00、免打扰和全屏自动安静时不跑。"},
        ],
    },
    {
        "group": "启动",
        "icon": "⚡",
        "items": [
            {"key": "app.autostart", "label": "开机自己起来", "type": "switch", "default": False,
             "desc": "打开后，下次登录 Windows 它会自己起来，不用你点桌面图标。关掉当场从开机项里撤掉，不留残余。"
                       "这一项写在你自己账户下（HKCU 的启动项），不需要管理员权限，也不改系统别的地方。"
                       "在手机或浏览器里改也行：先记在这儿，下次它启动时照着改。"},
        ],
    },
    {
        "group": "备份与磁盘",
        "icon": "💾",
        "items": [
            {"key": "backup.keep_recent", "label": "最近留几份快照", "type": "slider",
             "default": "10", "min": 3, "max": 50, "step": 1, "unit": "份",
             "desc": "每次启动、更新、导入前都会留一份快照。这里是最少保留的份数——不管多旧，最近这几份一定留着。留得越多越安全，也越占盘（一份约 8MB）。"},
            {"key": "backup.keep_days", "label": "按天各留一份", "type": "slider",
             "default": "7", "min": 1, "max": 90, "step": 1, "unit": "天",
             "desc": "除了上面那几份，再按天往回留：每天只留最新的一份，最多留这么多天。用「最近几份 + 每天一份」是为了既不爆盘、又能翻回上周的样子。"},
            {"key": "backup.prune_min", "label": "少于多少份先不清理", "type": "slider",
             "default": "30", "min": 3, "max": 200, "step": 1, "unit": "份",
             "desc": "防止刚装好就删：快照总数不超过这个数时，清理逻辑一律不动手。"},
            {"key": "log.max_mb", "label": "日志文件多大就换一个", "type": "slider",
             "default": "10", "min": 1, "max": 100, "step": 1, "unit": "MB",
             "desc": "超过这个大小就滚一份新的。以前只在启动时看一眼、而且写死 5MB，连着开几天就再也不滚，日志能长到几百 MB。"},
            {"key": "log.keep", "label": "旧日志留几份", "type": "slider",
             "default": "5", "min": 1, "max": 20, "step": 1, "unit": "份",
             "desc": "滚下来的旧日志按 app.log.1/.2/… 顺延，超过这个数就删最老的。查问题一般看最近两三份就够。"},
        ],
    },
    {
        "group": "忘多快",
        "icon": "🌙",
        "items": [
            {"key": "mem.decay_rate", "label": "每次夜里淡出多少", "type": "slider",
             "default": "0.95", "min": 0.80, "max": 0.99, "step": 0.01, "unit": "倍",
             "desc": "每天夜里把热区事件的显著度乘上这个数。0.95 = 一天淡 5%，两三周后普通小事自然沉下去；调到 0.80 忘得很快，调到 0.99 几乎不忘。人生节点这类会豁免。"},
            {"key": "mem.cold_line", "label": "淡到多少就沉下去", "type": "slider",
             "default": "0.3", "min": 0.10, "max": 0.60, "step": 0.01, "unit": "",
             "desc": "显著度跌破这条线，事件从热区进冷区：默认还能被关键词想不起来，但不会再主动提。调高 = 更容易沉；调低 = 更黏。"},
            {"key": "mem.reactivate_line", "label": "回到多少重新浮上来", "type": "slider",
             "default": "0.5", "min": 0.20, "max": 0.90, "step": 0.01, "unit": "",
             "desc": "冷区里被提到、被想起，强度会回升；回升到这条线就回热区。必须比上一条高，否则它会在两区之间来回跳。"},
            {"key": "mem.archive_days", "label": "多少天没碰就归档", "type": "slider",
             "default": "90", "min": 30, "max": 400, "step": 1, "unit": "天",
             "desc": "只要这段时间没被碰过，就沉进冷区。档案不会删，只是不再主动提。"},
        ],
    },
]

# K640：状态→动作反应映射（设置页可见，留空=默认动作）
_REACTION_OPTS = [
    ("", "按默认动作"), ("idle", "待机"), ("read", "翻书"), ("tv", "看电视"),
    ("desk", "趴桌"), ("write", "写日记"), ("bored", "无聊"), ("bubble", "说话中"),
    ("web", "浏览网页"), ("phone", "玩手机"), ("game", "玩游戏"), ("travel", "出门半天"),
    ("sleep", "睡觉"), ("chat", "聊天中"), ("jump", "蹦一下"), ("wave", "打招呼"),
]
SCHEMA.append({
    "group": "状态与动作",
    "icon": "🎭",
    "items": [
        {"key": "avatar.map." + st, "label": label, "type": "select", "default": "",
         "options": list(_REACTION_OPTS),
         "desc": "这个状态下想让它做什么动作。留空=按默认；后面括号里的触发次数每 10 分钟最多记 1 次。"}
        for st, label in [
            ("speaking", "正在说话"), ("after_chat", "刚聊完"), ("sleep", "睡觉时段"),
            ("write", "深夜写日记"), ("topic", "聊到读书/影视/工作"), ("bored", "下午空窗"),
            ("low_mood", "情绪低落"), ("free_day", "白天空闲"), ("idle_night", "夜间待机"),
            ("travel", "出门在外"),
        ]
    ],
})

# 危险操作单独一组，前端用红字渲染，不和普通开关混在一起
DANGER: list[dict] = [
    {"key": "action.clear_memory", "label": "清空全部记忆", "type": "action", "default": "",
     "desc": "删掉所有聊天记录和记忆，删了找不回来。导出过的备份不受影响。"},
    {"key": "action.export_memory", "label": "导出记忆备份", "type": "action", "default": "",
     "desc": "把数据库文件复制一份出来，换电脑时可以带过去。"},
]


def _all_items() -> list[dict]:
    out: list[dict] = []
    for g in SCHEMA:
        out.extend(g["items"])
    return out


def defaults() -> dict:
    values = {it["key"]: it["default"] for it in _all_items()}
    # K319：旧机器已有 F 盘 Hub 资产时沿用旧位置；新安装自动落到用户数据目录，
    # 不把开发机的 F:\AITools 路径带给其他用户。
    try:
        from pathlib import Path
        from .config import DATA_HOME
        assistant_root = DATA_HOME / "assistant"
        legacy = {
            "assistant.hub_config": r"F:\AITools\hub-data\workbench-hub.mcp.json",
            "assistant.hub_db": r"F:\AITools\hub-data\hub.sqlite3",
            "assistant.workspace": r"F:\AITools\hub-workspaces\deskpet",
        }
        portable = {
            "assistant.hub_config": assistant_root / "hub-data" / "workbench-hub.mcp.json",
            "assistant.hub_db": assistant_root / "hub-data" / "hub.sqlite3",
            "assistant.workspace": assistant_root / "hub-workspaces" / "deskpet",
        }
        for key, old in legacy.items():
            old_path = Path(old)
            values[key] = str(old_path if old_path.exists() else portable[key])
    except Exception:
        pass
    return values


# 历史遗留值的口径归一（2026-12-02）：早期 schema 里有过「常驻浏览器」这个没做出来的选项，
# 存量设置里可能还存着 "persistent"。读的时候统一折成 "ondemand"，设置页就不会显示成
# 一个选不中的值，运行时口径也只有一条（webinfo 只认 "off" 特殊，其余都是用完就退）。
_COERCE = {
    "search.browser_mode": {"persistent": "ondemand"},
}


# K517 多角色：这些设置属于「这个角色」——人格、外观、主会话、声线、与用户的关系 ID。
# 其余（模型 Key/提供商/默认模型、搜索、总管、通道、提醒、磁盘策略…）都属于整个桌宠软件，
# 统一存根库并由所有角色共用。按前缀/白名单分流，新加设置项不用改这里。
_CHAR_SETTING_PREFIXES = ("persona.", "pet.")
_CHAR_SETTING_KEYS = {
    # K670：每个角色是一套独立界面——自己的头像（用户/桌宠）、自己的聊天/朋友圈背景。
    # 切换角色后整站（聊天、朋友圈、设置、养成、迷你窗…）跟着换到该角色自己的那一套。
    "user_nickname", "user_avatar",
    "bot_nickname", "bot_avatar",
    "background.chat", "background.moments",
    "chat.avatar_face", "chat.face", "chat.main_session", "chat.gap_sec",
    "app.gender_chosen", "app.style_chosen",
    "voice.autoplay", "voice.source_hint", "voice.speed", "voice.sound_effect", "voice.speaker_id",
    "identity.pet_id", "user.alias",
    "proactive.focus_gap", "proactive.followup", "proactive.selfstate",
    "travel.enabled", "postcard.enabled", "postcard.interval_days", "postcard.daily_limit",
    "postcard.dir", "postcard.address", "postcard.provider", "postcard.stamp_mode",
    "postcard.with_mini",
}


def is_character_key(key: str) -> bool:
    k = str(key or "")
    return k.startswith(_CHAR_SETTING_PREFIXES) or k in _CHAR_SETTING_KEYS


def _conn_for_key(key: str):
    """全局设置走根库；角色设置走当前角色库（根库与角色库可能是同一个文件）。"""
    return db.get_conn() if is_character_key(key) else db.get_root_conn()


def _coerce(key: str, value):
    """读设置时的兼容折算：只动明确知道没实现的旧值。"""
    m = _COERCE.get(key)
    if not m or not isinstance(value, str):
        return value
    return m.get(value, value)


def _apply_rows(values: dict, rows, *, char_only: bool | None) -> None:
    """把 settings 表行覆盖进 values；char_only 过滤全局/角色键。"""
    for row in rows:
        k, v = row["key"], row["value"]
        if k not in values:
            continue
        if char_only is True and not is_character_key(k):
            continue
        if char_only is False and is_character_key(k):
            continue
        default = values[k]
        if isinstance(default, bool):
            values[k] = str(v).lower() in ("1", "true", "yes", "on")
        else:
            values[k] = _coerce(k, v)


def load() -> dict:
    """读出全部设置：默认值打底，再覆盖数据库里存的。

    合并顺序：全局根库（只取非角色键）→ 当前角色库（只取角色键）。
    这样新建角色天然拿到默认人格/外观，又不会继承默认角色的说话规矩；
    老角色（默认角色）的角色键仍存在根库，由第二步读回来，完全兼容老数据。
    """
    values = defaults()
    try:
        _apply_rows(values, db.get_root_conn().execute(
            "SELECT key, value FROM settings").fetchall(), char_only=False)
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass
    try:
        _apply_rows(values, db.get_conn().execute(
            "SELECT key, value FROM settings").fetchall(), char_only=True)
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass
    return values


def get(key: str, default=None):
    """直接查表：schema 之外的内部键（如自适应节奏）也要能读到。"""
    try:
        conn = _conn_for_key(key)
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        return _coerce(key, row["value"])
    except Exception:
        return default


def to_bool(value, default: bool = False) -> bool:
    """把设置里的开关值（布尔或 "1"/"0"/"true"/"false" 字符串）统一解析成布尔。

    2026-12-21 K630：settings_store.set() 落库时会把布尔转成 "1"/"0"；
    直接 bool("0") 得到 True，导致关掉的开关实际还在生效（跨会话记忆、搜索、颜文字等）。
    """
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", "none", ""):
        return False
    return bool(default)


def get_bool(key: str, default: bool = False) -> bool:
    """读开关类设置，按 to_bool 解析；读失败回退 default。"""
    try:
        return to_bool(get(key, default), default)
    except Exception:
        return bool(default)


def set(key: str, value: str) -> None:
    """内部用：直接写一个键（不受 schema 限制，给自适应节奏这类隐藏状态用）。"""
    conn = _conn_for_key(key)
    with db._lock:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        conn.commit()


# 这些键装的是"给模型的自由文本"（说话规矩、提示词片段），
# 写进去就等于改它怎么说话 —— 必须过本地闸门（D2），不能只靠前端。
GATED_KEYS = ("persona.speaking_rules",)


def _gate_ok(key: str, old: str, new: str) -> tuple[bool, list]:
    """本地闸门：撞红线 / 改太多 一律拒。异常放行（闸门自己坏了不该拦人）。"""
    try:
        from .core import gate as _gate

        v = _gate.check(key, old or "", new or "")
        return bool(v.get("ok")), list(v.get("reasons") or [])
    except Exception as _exc:  # 留痕，不再静默
        from .core.safe import log_exc as _log_exc

        _log_exc("settings_store._gate_ok", _exc)
        return True, []


def save(patch: dict, rejected: dict | None = None) -> dict:
    """只接受 schema 里存在的键，避免前端乱写；自由文本类按键要过闸门。"""
    valid = {it["key"] for it in _all_items()}
    cur = load()
    used: list = []
    with db._lock:
        for k, v in (patch or {}).items():
            if k not in valid:
                continue
            if isinstance(v, bool):
                v = "1" if v else "0"
            sv = str(v)
            if k in GATED_KEYS:
                ok, reasons = _gate_ok(k, cur.get(k, ""), sv)
                if not ok:
                    if rejected is not None:
                        rejected[k] = reasons
                    continue
            conn = _conn_for_key(k)
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, sv),
            )
            if conn not in used:
                used.append(conn)
        for conn in used:
            conn.commit()
    return load()


def secret_keys() -> set[str]:
    """所有标记了 secret 的设置键。用于 API 返回脱敏与前端“已配置”提示。"""
    return {it["key"] for it in _all_items() if it.get("secret")}


def redact_values(values: dict | None = None) -> dict:
    """把 secret 字段的值清空，只保留“是否已配置”的信息。

    公众版不能把 API Key / AppSecret 原文交给浏览器：
    - 浏览器 localStorage、日志、截图、远程请求都可能把它带走；
    - 设置页只需要知道“已经填过”，留空保存时表示不修改。
    """
    out = dict(values if values is not None else load())
    for k in secret_keys():
        if k in out:
            out[k] = ""
    return out


def schema_payload(redact_secrets: bool = True) -> dict:
    """返回设置 schema + 当前值。

    默认脱敏（公众版）：secret 字段值置空，并在对应 item 上标 configured。
    需要真实值的地方（只应在后端内部）显式传 redact_secrets=False。
    """
    import copy as _copy

    raw_values = load()
    groups = _copy.deepcopy(SCHEMA)
    # 只回设置面板 schema 里存在的键：内部键（llm.api_key.*、pair.pending 等）
    # 不该因为一次设置读取就出现在浏览器里。
    schema_keys = {it["key"] for it in _all_items()}
    values = {k: raw_values[k] for k in schema_keys if k in raw_values}
    if redact_secrets:
        values = redact_values(raw_values)
        for g in groups:
            for it in g.get("items", []):
                if it.get("secret"):
                    it["configured"] = bool(str(raw_values.get(it["key"]) or "").strip())
                    if it["configured"]:
                        it["placeholder"] = "已配置，留空保持不变"
    return {"groups": groups, "danger": _copy.deepcopy(DANGER), "values": values}


def as_json() -> str:
    return json.dumps(schema_payload(), ensure_ascii=False)
