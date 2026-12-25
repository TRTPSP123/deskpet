# 小桌 DeskPet

Windows 桌面宠物 + 本地记忆体。角色住在桌面上，能聊天、会记事、会出门旅行、会寄明信片，集邮册里会攒下它走过的地方。

当前版本：**2.1.38**（2026-12-25 打包；`app/version.py` 与 `packaging/installer.iss` 已同步到 2.1.38）

## 下载安装

- 安装包：[打开最新 Release](https://github.com/TRTPSP123/deskpet/releases/latest)（Windows 10/11 x64，约 150MB；说明书 html 在同一页附件里）
- 全部版本：[Releases](https://github.com/TRTPSP123/deskpet/releases)
- 更新记录：[CHANGELOG.md](CHANGELOG.md)
- 安装包 SHA256：以 Release 附件页显示的 digest 为准（不在这里写死，避免过期）

## 它是什么

- **桌宠窗口**：透明无边框常驻桌面，会走会跳会打盹，点脚部/头部/身体触发不同动作与对话。
- **本地记忆**：所有对话、事件、明信片都存在本机 SQLite（`%APPDATA%\DeskPet\data`），不经过任何云端记忆服务。
- **私聊通道**：可接飞书 / QQ，把"人不在电脑前"的对话接进来（凭证由用户在设置页自己填）。
- **明信片与集邮**：出门旅行会寄明信片回来，信封有邮戳，集邮区按"每枚票"收集——每枚票独立起名、独立画风，不重复收同一枚。
- **大模型/语音**：走 OpenAI 兼容协议（豆包 Ark / DeepSeek 等）+ 火山引擎 TTS/ASR，Key 全部本地保存。
- **AI 工作台总管**：桌宠只面对一个总管（WorkBuddy 或豆包 ACP 扫码登录），总管通过本机 Workbench Hub（`DeskPetHub.exe`）把任务派给 WorkBuddy / 豆包 / Qoder CN / 商汤小浣熊；入口在主窗口顶栏公文包按钮，复制一段接入指令给总管、扫码后自动接上。
- **媒体感知、随声灯光与窗口修复（2.1.38）**：听歌/追剧/看综艺时桌宠知道当前标题并能查资料接话；说话/随声灯光改为围绕形象的波形律动光晕；首页「专注舱 / 陪你专注」合并为一个入口；电话全程语音来语音回，聊天记录只留一条「电话录音」，普通文字回复不再误显示成语音；修复切换角色/点文件夹管理动作失效、待机老重复同一段动画、点身体无反应。
- **AI 管家 / 生活管家 / 智能管家（2.1.37）**：会话按任务钉住、项目短名与按名检索；开关 AI 管家并转交任务；音乐/视频搜索与播放控制；文件搜索/整理/清理/复制/移动/撤销；日程计划与复盘、主动记账、早报/晚报；只读电脑体检、通用提醒与 `.ics` 日历、屏幕/截图/剪贴板助手；提醒文案生活化。
- **更像人的陪伴与可核记忆（2.1.37）**：思考节奏、出错修复梯与自我参照；生活化台词工法 v4、多气泡、声音指纹、反重复、小钩子；关系里程碑、生活事件、记忆出处原话可核、关系数据透明卡与只读离场包；全站统一头像/背景与多角色隔离。
- **说明书**：`docs/小桌使用说明书.html`；AI 工作台接入详解见 `docs/AI工作台接入指南.html`（均随安装包一起发）。

## AI 工作台：最简接入（2.1.32+）

家里有好几个智能工作台？**只需要选一个当总管**，其余交给总管通过 Hub 调度。

1. 打开小桌，点主窗口顶栏右侧的**公文包图标**（设置齿轮左边），打开「AI 工作台设置」。
2. 在「总管接入向导」选 **WorkBuddy** 或 **豆包（ACP）**。
3. 点**「复制接入指令」**（小桌自动生成 Hub 配置与任务账本，无需手改 JSON）。
4. 把整段指令粘贴给所选工作台（需能在本机执行命令，如 WorkBuddy 桌面客户端、有本地执行能力的豆包工作台/CLI），它会检查/安装 CLI 并弹出扫码登录。
5. 用手机**扫码登录**；登录有效后小桌自动启用总管，向导变绿显示「已接入」。

- 详细步骤、两个总管的区别、多个工作台（Qoder CN / 商汤小浣熊）配合、排障与安全说明：见 [`docs/AI工作台接入指南.md`](docs/AI工作台接入指南.md) 或离线版 `docs/AI工作台接入指南.html`（随安装包附带）。
- 桌宠的长期记忆只登记「日期 + 任务名 + 状态（已完成/未完成/已搁置）」；问细节时它会指向总管，由总管查 Hub 任务卡与产物。

## 目录结构

```
app/            后端（FastAPI）：api / core / memory / llm / voice / tools / tasks / safety
web/            前端（原生 HTML/JS，无框架）：shell.html 桌宠壳、app.js 主界面、postcard.js 明信片
electron/       Electron 外壳（app/ 为源码；runtime/ 为二进制运行时，不入库，走 Release）
packaging/      PyInstaller spec、web.pak 打包脚本、Inno Setup 安装脚本
docs/           设计说明与使用说明书
run.py          本地启动入口
config.example.yaml   配置模板（复制成 config.yaml 再改）
```

## 本地跑起来（开发态）

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy config.example.yaml config.yaml   # 然后填自己的模型/语音 Key
python run.py
```

默认只监听 `127.0.0.1:8600`，端口被占用会自动顺延。设 `DESKPET_OPEN_BROWSER=1` 启动时会打开浏览器。

## 打包

```bash
python packaging\pack_web.py                     # 生成加密 web.pak
pyinstaller packaging\deskpet.spec --noconfirm --distpath dist_r12191528 --workpath build_r12191528
# 再把 electron\runtime\* 与 electron\app 合进 dist_r12191528\DeskPet\electron
ISCC packaging\installer.iss                     # 出安装包
```

安装包体积约 160MB，超过 GitHub 单文件 100MB 限制，发布时作为 Release 附件，不进仓库。

## 数据与隐私

- 真实数据目录：`%APPDATA%\DeskPet\data`（记忆库 `deskpet.db`、明信片图片 `postcards/`、备份 `backup/`）。
- `config.yaml` 含 API Key，**永不入库**；仓库只保留 `config.example.yaml` 占位。
- 卸载程序不删数据；换壳、升级都不碰数据目录。

## 说明

本仓库已公开（MIT），源码供查阅与自建；安装包、说明书等交付物走 Release 分发。
