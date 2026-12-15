# 小桌 DeskPet

Windows 桌面宠物 + 本地记忆体。角色住在桌面上，能聊天、会记事、会出门旅行、会寄明信片，集邮册里会攒下它走过的地方。

当前版本：**2.1.21**（源码 `app/version.py` 为版本号单一真相源，与 `packaging/installer.iss` 同步改）

## 下载安装

- 最新安装包：[DeskPet-Setup-2.1.22.exe](https://github.com/TRTPSP123/deskpet/releases/download/v2.1.22/DeskPet-Setup-2.1.22.exe)（Windows 10/11 x64，150 MB）
- 使用说明书：[小桌使用说明书](https://github.com/TRTPSP123/deskpet/releases/download/v2.1.21/DeskPet-Manual-2.1.21.html)（2.1.20 版内容，界面与功能未变）
- 全部版本与更新记录：[Releases](https://github.com/TRTPSP123/deskpet/releases)
- 更新记录：[CHANGELOG.md](CHANGELOG.md)
- 安装包 SHA256：`C604BD8005D55A3F1C4402B8A261C59031226583E3D1BE7A7976068140E45DF9`

## 它是什么

- **桌宠窗口**：透明无边框常驻桌面，会走会跳会打盹，点脚部/头部/身体触发不同动作与对话。
- **本地记忆**：所有对话、事件、明信片都存在本机 SQLite（`%APPDATA%\DeskPet\data`），不经过任何云端记忆服务。
- **私聊通道**：可接飞书 / QQ，把"人不在电脑前"的对话接进来（凭证由用户在设置页自己填）。
- **明信片与集邮**：出门旅行会寄明信片回来，信封有邮戳，集邮区按"每枚票"收集——每枚票独立起名、独立画风，不重复收同一枚。
- **大模型/语音**：走 OpenAI 兼容协议（豆包 Ark / DeepSeek 等）+ 火山引擎 TTS/ASR，Key 全部本地保存。
- **说明书**：`docs/小桌使用说明书.html`，随安装包一起发。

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
pyinstaller packaging\deskpet.spec --noconfirm --distpath dist_2.1.21 --workpath build_2.1.21
# 再把 electron\runtime\* 与 electron\app 合进 dist_2.1.21\DeskPet\electron
ISCC packaging\installer.iss                     # 出安装包
```

安装包体积约 160MB，超过 GitHub 单文件 100MB 限制，发布时作为 Release 附件，不进仓库。

## 数据与隐私

- 真实数据目录：`%APPDATA%\DeskPet\data`（记忆库 `deskpet.db`、明信片图片 `postcards/`、备份 `backup/`）。
- `config.yaml` 含 API Key，**永不入库**；仓库只保留 `config.example.yaml` 占位。
- 卸载程序不删数据；换壳、升级都不碰数据目录。

## 说明

本仓库为私有仓库，源码仅供作者本人维护。安装包、说明书等交付物走 Release / 本地 F 盘分发。
