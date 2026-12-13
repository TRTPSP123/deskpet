# Git 仓库与发布说明（内部）

## 仓库

- 远端：`https://github.com/TRTPSP123/deskpet`（**公开**，MIT 许可）
- 分支：`main`
- 提交：`096adec` 初始化（731 个文件 / 约 34.8MB）→ `91e2822` 补本文档 → `17b3460` 加 LICENSE → `ea8224b` README 补下载入口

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

## 安装包发行（已完成）

- Release：`https://github.com/TRTPSP123/deskpet/releases/tag/v2.1.21`，已标为 Latest。
- 附件：
  - `DeskPet-Setup-2.1.21.exe`（159,965,688 字节，GitHub 侧 `digest=sha256:c604bd80…e45df9` 与本机一致）
  - `DeskPet-Manual-2.1.21.html`（49,130 字节说明书）
- 匿名 HEAD 下载地址返回 200、Content-Length 159,965,688，公开可下。
- 上传方式：临时创建 classic token（repo scope）走 REST `uploads.github.com`，传完**已删除**令牌，账号里不留凭据。

## 发布新版流程

1. 改 `app/version.py` 与 `packaging/installer.iss` 的版本号 → 打包 → 安装验证。
2. `git add -A && git commit && git push`。
3. 新建 Release（tag 与版本号一致），把 exe 与说明书拖进附件（单文件 >100MB 不能进仓库）。
4. 没有网页上传条件时：建一次性 classic token → `curl -X POST -H "Authorization: Bearer $TOKEN" --data-binary "@exe" "https://uploads.github.com/repos/TRTPSP123/deskpet/releases/{id}/assets?name=xxx.exe"` → 用完立刻删 token。

## 待办

- [x] Release `v2.1.21` 附件上传（安装包 + 说明书）
- [x] 仓库可见性：已公开
