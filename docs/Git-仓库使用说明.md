# Git 仓库与发布说明（内部）

## 仓库

- 远端：`https://github.com/TRTPSP123/deskpet`（私有）
- 分支：`main`
- 首次提交：`096adec`，731 个文件，约 34.8MB（只含源码/文档/打包脚本，不含构建产物与真实配置）

## 本机工具链（不装 C 盘、不改系统 PATH）

- Git：`F:\DeskPetPacks\tools\git\cmd\git.exe`（MinGit 2.56.1，从 npmmirror 镜像下载，GitHub 官方 Release 在国内过慢）
- SSH 私钥：`F:\DeskPetPacks\tools\ssh\deskpet_ed25519`（无口令，目录 ACL 仅当前用户）
- SSH 配置：`F:\DeskPetPacks\tools\home\.ssh\config`
- 仓库 `.git` 内已配 `core.sshCommand` 指向上面的 config，所以直接调用即可：

```powershell
$git = "F:\DeskPetPacks\tools\git\cmd\git.exe"
& $git -C "E:\2026-11-16-19-34-31\deskpet-server" status
& $git -C "E:\2026-11-16-19-34-31\deskpet-server" add -A
& $git -C "E:\2026-11-16-19-34-31\deskpet-server" commit -m "说明"
& $git -C "E:\2026-11-16-19-34-31\deskpet-server" push
```

GitHub 账号侧已添加公钥 `deskpet-F盘构建机-2`（SHA256:`zgQRLnBqBoyu13IMLyZznYvZk3EWK6cY+v8hXHX1RRc`）；早期一把带口令的废钥已删除。

## 入库口径（.gitignore 已固化）

| 排除 | 原因 |
| --- | --- |
| `config.yaml` / `*.bak*` | 含真实 API Key、飞书/QQ 凭证 |
| `dist*/` `build*/` `*.pak` | 构建产物，每次可重打 |
| `electron/runtime/` | 264MB 二进制运行时 |
| `data/` `logs/` `backup/` `_pcshot/` `_style_test/` | 真实数据与截图 |
| `game-room/` `node_modules/` | 开发沙盒 |
| `.playwright-cli/` `备份/` `_*.py` | 临时产物 |

## 安装包发行

- 安装包 `DeskPet-Setup-2.1.21.exe`（159,965,688 字节）超过 GitHub 单文件 100MB 限制，只能作为 Release 附件，不能进仓库。
- 发布路径：Releases → 新建 `v2.1.21` → 附上 exe → 附上 `docs/小桌使用说明书.html`。
- 私有仓库的 Release 下载同样需要登录账号；如果要给外部用户下载，需要把仓库转公开（或只公开 Release 所在仓库）。

## 待办

- [ ] Release `v2.1.21` 附件上传（安装包 + 说明书）
- [ ] 决定仓库可见性：私有 / 公开
