# 集成验证

`check.py` 是缺陷台账里那些"判据脚本"的正式归处。以前每条 A/D/P/G/M 缺陷都写着
`2280-…`、`2501-…` 之类的编号，但仓库里一条都不剩，复核时只能重造。以后新增检查项，
往 `check.py` 里加函数 + 在 `CMDS` 注册一行，别再只留在某次会话的命令行里。

## 跑之前

1. 服务要起着（`DeskPet.exe` 或者 `python -m app.main`），默认打 `http://127.0.0.1:8600`。
2. 数据目录默认 `%APPDATA%\DeskPet`；想在别的机器上验，改环境变量。

```powershell
$env:DESKPET_BASE = "http://127.0.0.1:8600"
$env:CHROME = "C:\Program Files\Google\Chrome\Application\chrome.exe"
```

## 用法

```powershell
python 集成验证\check.py           # 跑全部（跳过 chat，因为它会真的写聊天记录）
python 集成验证\check.py api      # 只读接口冒烟：openapi 里所有无参 GET，不应有 5xx
python 集成验证\check.py chat     # 发一条真消息，30 秒内要有像人的回复
python 集成验证\check.py db       # 库结构 + 历史缺陷形态（source_ids / superseded_by / 语音）
python 集成验证\check.py voices   # 语音孤儿核算，只算不删
python 集成验证\check.py pages    # 13 个页面 headless 抓 ERROR:CONSOLE
```

退出码 0 = 全过，1 = 有失败项，2 = 子命令写错。

## 各子命令在验什么

| 子命令 | 对应缺陷 | 判据 |
|---|---|---|
| `api` | 接口层回归 | 无参 GET 不得出现 5xx（422 = 缺参数校验，算正常） |
| `chat` | 2.1.x 语气 / 提示词泄漏 | 回复非空，且不含「我刚查了一下」等模板话 |
| `db` | 2.3.5 / 2.3.7 / E10 | `source_ids` 无 JSON 数组；`merged` 必有 `superseded_by`；语音孤儿数可算 |
| `voices` | 2.3.7 | 文件数 - 被引用数 = 孤儿数；>24h 的可清 |
| `pages` | 前端 2.4.x 系列 | 每页 `ERROR:CONSOLE` 必须为 0 |

## 已知边界

- `pages` 需要本机 Chrome。`--headless=new --enable-logging --log-file=…` 是这个能抓到
  控制台错误的组合，`2>&1` 抓不到；每页要独立 `--user-data-dir`，否则连续跑会静默失败。
- `chat` 有副作用（真写两条消息进当前会话），所以 `all` 里默认跳过。
- 需要真人点的交互（巡游、气泡、明信片、真机通道）脚本给不出结论，别拿这个当"全绿=没 bug"。
