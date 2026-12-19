# 更新记录（CHANGELOG）

规则：**改动先记在这里的「未发布」**，攒够一波（一般 3–5 天、几条到十几条改动）再打包发 GitHub Release；发版时把「未发布」整段提到对应版本号下，并同步写进 `F:\deepseek哈尼斯  桌宠开发\变更总账-功能与修复分类记录-20261207.md`。

分类固定六类：功能新增 / 体验完善 / Bug修复 / 文档 / 打包发布 / 讨论决策。

---

## 未发布（Unreleased）

### 2026-12-19 单总管 P3：豆包 ACP 总管热切换 + SSE 断线重放 + 审计脱敏 + 健壮性验收（K306，运行时改动，未打包）
- **功能新增（K306a）**：新增 `app/assistant/acp_client.py`（最小 ACP 客户端：`doubao acp serve` 的 `initialize / session/new / session/load / session/prompt`；处理 `session/update` 流式文本与 `session/request_permission`；豆包无 `--mcp-config`，从 Hub 配置读取 `mcpServers` 转 ACP 数组挂载；**权限只自动放行 Hub MCP server 下的工具**，其它工具一律拒绝；严格等于 server 名或 `<server> /`、`<server>/` 前缀）；`app/assistant/lead.py` 扩展支持 `doubao` 总管（`doubao_exe()`、`acp_mcp_servers()`、`_run_doubao()`、`check_available()` 按 lead 分支、远程会话按 `(桌宠会话, lead)` 隔离、续写失败自动新会话重试一次）；`app/settings_store.py` 总管选项标签改为“WorkBuddy / 豆包（ACP）”；前端遥测条副标题按 lead 显示
- **体验完善（K306b）**：`app/api/assistant.py` SSE 支持 `?after=<event_id>` 与 `Last-Event-ID` 断线重放、每条 `hub_event` 带 `id:` 行、`hello` 增加 `replayed_from`、非法 `after` 回退只推新事件；`web/app.js` 记录 `lastEventId`、重连自动带 `after=`、忽略重复 `event_id`，避免审批卡/进度重复；`web/index.html` 脚本版本升到 `20261219c`
- **体验完善 / 安全（K306c）**：`scripts/workbench_hub_mcp.py` 新增 `redact_text()`：`tool_audit.args_summary/result_summary` 与事件 `detail` 入库前对 `sk-…` key、`Bearer …`、`password/passwd/pwd/api_key/secret/token/access_token/refresh_token/密码/密钥` 赋值、大陆手机号（保留前3后4）、18 位身份证号打码；`tasks.prompt` 保留原文供执行与续写
- **Bug修复（K306d）**：豆包 ACP 权限自动放行原按子串匹配，会误放行 `workbench_hub_helper_fake` 之类工具，改为严格前缀匹配（单测 U3d 锁定）；豆包 `session/load` 会回放旧 `agent_message_chunk` 混入新回复，`load_session()` 返回后清空本轮文本/工具缓存
- **验证（K306e）**：P3 单测 `scripts/test_assistant_p3.py` **18/18 PASS**（`eval/assistant_hub/p3_unit_20261219.json`，5,605 B / SHA256 `1A698B09C43B997DBAC975D6266BFE1A85BAD4511CF8681C43E91501EA98B4D2`）；P3 真实端到端 `--real` **25/25 PASS**（真实豆包 ACP 总管→Hub→真实 Qoder 写 `p3_doubao_real.txt`=`P3_DOUBAO_OK`，任务 `task_93be14440694` done，59.1s；第二轮新进程 `session/load` 回复 `OK`，12.3s，远程会话 id 不变；`eval/assistant_hub/p3_verification_20261219.json`，7,570 B / SHA256 `EA4A7BF6EE999C6F581B94B948A8FB38A008C7E0BD22A40C3587EFE1BE0442E7`）；健壮性 `scripts/test_assistant_p3_robust.py` **16/16 PASS**（脱敏、并发审批仅一个 200 另一个 409 且只执行一次、缺 Hub DB/缺 Hub 脚本清晰报错并回滚 `waiting_approval`、超时中文提示、真实 uvicorn SSE `after=0` 回放 13 条带 id、`Last-Event-ID: 13` 只补 14/15 两条、非法 after 优雅回退；`eval/assistant_hub/p3_robustness_20261219.json`，4,310 B / SHA256 `93E446243B2FE7495D6744D84E80F9BFB2ED1670EBBD41466E0D19F245712306`）；P2 回归 `scripts/test_assistant_p2.py` **35/35 PASS**（`p2_verification_20261219.json`，7,244 B / SHA256 `69DB5E2A5E723397E8D3A15DEEB5284DF0B0C0C9CA7EC2C1E559B567077E97C0`）与 `test_assistant_p2_real.py` **10/10 PASS**（`p2_real_e2e_20261219.json`，8,212 B / SHA256 `883C8FEC9BCFF28C778F1E0EE1FF53AACBF75843A1A97E67EB78DE0D0B35C4A9`）
- **文档 / 讨论决策（K306f）**：报告 `eval/assistant_hub/P3-豆包总管热切换与遥测健壮性验证报告-20261219.md`（9,099 B / SHA256 `B2798761676FB344CC88D4DD0C6A34818803685E0235F181F081924E61AA8DA6`，已同步 F 盘待完善同哈希）；未做：小浣熊 Web 桥接（需 Playwright 专用 profile 登录，当前 venv 无 playwright）、Playwright 前端点击验收、正式打包发布（运行版本仍 2.1.29，web.pak/exe 未重打）；真实测试均在临时目录/临时 DB，未写入生产 hub 配置与账本

### 2026-12-19 单总管 P2：桌宠端最小接入 + 只读 SSE 遥测 + 确定性审批 UI/API（K305，运行时改动，未打包）
- **功能新增（K305a）**：新增 `app/assistant/lead.py`（单总管 LeadAdapter：WorkBuddy CLI `--mcp-config --strict-mcp-config -y [--resume] -p --output-format json`；每会话远程会话表 `assistant_lead_sessions`；中文总管规则；超时杀进程树；远程会话丢失自动重开一次；选 doubao 明确提示“还没有接入”）、`app/assistant/hub_bridge.py`（只读待审批/事件；`BEGIN IMMEDIATE` 事务审批；approve→queued+事件并在桌宠进程内 importlib 加载 Hub 脚本起线程执行，兼容 PyInstaller；reject→cancelled）、`app/api/assistant.py`（`/api/assistant/status`、`/approvals`、`/approvals/{task_id}`、`/events` SSE）、`app/main.py` 注册路由；`scripts/workbench_hub_mcp.py` 新增 `execute_queued_task` 与 `--execute-task` CLI（只接受 queued，不暴露为 MCP 工具，mock 模式写模拟结果）；`app/llm/reply.py` 增加 `origin` 参数并仅在非危机且 `origin=self` 且开启助理时走总管；`app/ws.py`、`app/api/message.py` 透传 origin；`app/settings_store.py` 新增“AI 工作台助理”设置组（默认关闭）
- **体验完善（K305b）**：`web/index.html`/`app.js`/`app.css` 新增总管遥测条、待审批卡片（允许执行/拒绝按钮直连确定性审批 API，不经总管 LLM）、任务进度条；`startAssistantTelemetry()` 开机接 SSE `/api/assistant/events`（8s 断线重连 + 12s 状态轮询兜底）；HTTP 路径对 `source=assistant_lead` 跳过专有名词回显重生成，避免重复派活；CSS/JS 版本号更新到 `20261219a`
- **Bug修复（K305c）**：真实 uvicorn 测试暴露 `/api/assistant/events` 生成器 `_gen()` 给 `last_id` 赋值导致 `UnboundLocalError: cannot access local variable 'last_id'`，SSE 在 `hello` 后即断；已加 `nonlocal last_id`，复测通过
- **验证（K305d）**：隔离测试 `scripts/test_assistant_p2.py` **34/34 PASS**（mock 执行器 + TestClient API + 真实 uvicorn SSE，证据 `eval/assistant_hub/p2_verification_20261219.json`，6,733 B / SHA256 `4E2351E30EC37FFD69E889E4BB1857D78D89D7D7E19466A7DE76D9BBB4E6CA2C`）；真实端到端 `scripts/test_assistant_p2_real.py` **10/10 PASS**（真实 WorkBuddy 总管→Hub→真实 Qoder 写 `p2_deskpet_real.txt`=`P2_REAL_OK`，31.2s；高风险任务经桌宠 `decide_approval(approve)` 放行后真实 Qoder 执行到 done 回复 `P2_APPROVAL_REAL`，12.6s；事件链完整；证据 `eval/assistant_hub/p2_real_e2e_20261219.json`，8,030 B / SHA256 `243969A90A3DE03518566DCC0E57D4530C3DBCC63766D0C7330F4BF2176F8EC1`）
- **文档 / 讨论决策（K305e）**：报告 `eval/assistant_hub/P2-桌宠端最小接入与确定性审批验证报告-20261219.md`（SHA256 `0D6C89B32453E4B06C35681D5196CEC5FD5D390716F22665A572F68CBA12652F`，已复制到 `F:\deepseek哈尼斯  桌宠开发\待完善\` 同哈希）；未做：豆包总管热切换、小浣熊 Web 桥接、故障注入/日志脱敏、Playwright 前端点击验证、正式打包（运行版本仍 2.1.29）

### 2026-12-19 单总管 P1：Workbench Hub 真实下级 Adapter 与总管端到端验证（K304，仅脚本/eval，无运行时改动）
- **功能新增（K304a）**：`scripts/workbench_hub_mcp.py` 升级 v0.2 真实执行器（默认 `WORKBENCH_HUB_MODE=real`，`mock` 可回退）：用 `node.exe` 直跑 WorkBuddy / Qoder CN / 豆包三个包入口；后台线程调用、SQLite WAL、状态 `queued/running/waiting_approval/done/failed/cancelled`、事件 `task.started/completed/failed`；任务前后扫描工作区登记 artifacts；`resume_task` 用保存的远程会话续写（仅终态任务）；`cancel_task` 用 `taskkill /T /F` 杀进程树；豆包新增可选 `WORKBENCH_HUB_DOUBAO_PERMISSION_MODE`（默认 `ask_risky`）
- **验证（K304b）**：真实 Qoder CN 首轮写文件 `task_9f11614f3e6b`（`done`/`DONE`/`HUB_QODER_OK`）与续写 `task_ee7cf46d4db0`（`done`/`DONE2`/`resumed_remote_session=true`/追加 `HUB_QODER_RESUME_OK`）；真实 WorkBuddy 首轮 `task_cf2bd76240ab`（`done`/`DONE`/`HUB_WORKBUDDY_OK`）与续写 `task_4298d07b0f8a`（`done`/`DONE2`/同远程会话/追加 `HUB_WORKBUDDY_RESUME_OK`）；真实豆包文本 `task_9fb14f12159c`（`done`/`HUB_DOUBAO_OK`）
- **Bug修复（K304c）**：豆包 ACP 总管启动 Hub 后再拉起 Qoder 时 node 崩 `exit 134: ncrypto::CSPRNG(nullptr, 0)`（`task_b376d4d38e60`、`task_05604a749c73`、`task_4dfaff8e48a6`）。定位为豆包 ACP 启动 MCP 子进程只传显式 env（实测仅 5 键，缺 `SystemRoot/USERPROFILE/TEMP` 等）；`build_cli_env()` 补齐 Windows 基础环境，极简环境回归 `node --version` exit 0，复测通过
- **验证（K304d）**：总管端到端——WorkBuddy 总管经 Hub 调 Qoder 写文件 `task_1dfd785016ad` → 最终回复 `task=task_1dfd785016ad;status=done;reply=QODER_DONE`，文件 `lead_qoder_check.txt`=`LEAD_TO_QODER_OK`；修复环境后豆包 ACP 总管经 Hub 调 Qoder 写文件 `task_afa0fd598168` → `task=task_afa0fd598168;status=done;reply=QODER2_DONE`，文件 `lead_doubao_check.txt`=`LEAD_DOUBAO_TO_QODER_OK`（ACP 测试用 `bypass_permissions` 仅排除弹窗，生产不默认 bypass）
- **验证（K304e）**：豆包默认 `ask_risky` 下写文件任务 `task_0aa5091f0437` 被拒（exit 0 但回复 sandbox failed / write-permission declined、文件未生成）；显式 `WORKBENCH_HUB_DOUBAO_PERMISSION_MODE=always_allow` 写文件 `task_2fdab6829c6e` 成功（`DONE_FILE`、`HUB_DOUBAO_FILE_OK`、artifact 已登记）；真实运行中 Qoder 任务 `task_43657f4c16da` 派发 2s 后 `cancel_task` → `cancelled`、事件含 `cancelled_by_hub`/`worker_stopped_after_cancel`、无残留进程；mock 回归低风险 `done`/高风险 `waiting_approval`
- **文档 / 讨论决策（K304f）**：报告 `eval/assistant_hub/P1-真实下级Adapter与总管端到端验证报告-20261219.md`（10,631 B / SHA256 `9C1E51B72A3C26FB8BC5822F748FFF63CA746E768BE9834C1DD9BE08DD2AF20B`，F 盘副本同哈希）与机器证据 `p1_verification_20261219.json`（19,688 B / SHA256 `49DE0A4E1DA1AF436F0241570DB98490D3318697F9370C9A06161DB746C76EEA`）；结论 `PASS_REAL_ADAPTERS_PARTIAL`；小浣熊 Web 桥接、只读 SSE、审批 UI/确定性放行、DeskPet 运行时接入未做；运行版本仍 2.1.29，未重打包

### 2026-12-19 AI 工作台助理：WorkBuddy / Qoder CN CLI 登录 + 无害冒烟（K302e，仅环境与登录辅助脚本）
- **功能新增 / 验证（K302e）**：修正 `F:\AITools\cli\login-codebuddy.ps1`，改调 `codebuddy.cmd` 进入交互 TUI，浏览器打开 `codebuddy.cn/login` 完成微信扫码；`codebuddy -p ... --output-format json` 冒烟返回 `CODEBUDDY_OK`。`qodercn login` 经浏览器 Aliyun SSO 完成身份验证，`qodercn status` 显示已登录；`qodercn -p ... -o json` 冒烟返回 `QODER_OK`。加上此前已通过的豆包（`DOUBAO_OK`），三个官方 CLI 均已登录可用，均安装在 `F:\AITools\cli`

### 2026-12-19 单总管 P0：Workbench Hub MCP 与 WorkBuddy / 豆包 ACP 挂载验证（K303，仅脚本/eval，无运行时改动）
- **功能新增（K303a）**：新增 `scripts/workbench_hub_mcp.py`（最小 stdio MCP Server，兼容换行 JSON 与 Content-Length 帧；SQLite 账本默认 `F:\AITools\hub-data\hub.sqlite3`，可用 `WORKBENCH_HUB_DB` 覆盖），提供 9 个工具：`list_workbenches / list_sessions / dispatch_task / get_task / wait_task / resume_task / cancel_task / list_artifacts / get_recent_tasks`；P0 执行器明确标记 `executor=mock`，不伪装真实派发；小浣熊明确 `available=false`；高风险提示词进 `waiting_approval`；所有工具调用写 `tool_audit`
- **验证（K303b）**：本地协议自测通过——9 个工具可发现；`dispatch_task(qoder_cn)`→`done`；`resume_task` 同会话父子任务；高风险“发送邮件/提交表单”进入 `waiting_approval`；向小浣熊派发返回 `isError=true`；服务退出码 0（`hub_selftest.sqlite3`）
- **验证（K303c）**：WorkBuddy CLI 通过 `--mcp-config F:\AITools\hub-data\workbench-hub.mcp.json --strict-mcp-config -y` 成功发现并调用 `mcp__workbench_hub__list_workbenches`（返回 `mode=mock`、4 个工作台）；再调 `dispatch_task` 得 `task_12fbfe3634d5`、`get_task` 返回 `done`；新进程/新会话调 `get_recent_tasks` 找回同一任务（`p0_workbuddy_mcp_dispatch_20261219.log`）
- **验证（K303d）**：豆包 ACP（`doubao.exe acp serve`）在 `session/new` 的 `mcpServers` 中挂载同一 Hub；`session/prompt` 实际调用 `list_workbenches`，最终回复 `DOUBAO_MCP_OK count=4 mode=mock`（测试中为排除权限弹窗使用 `--permission-mode bypass_permissions`，正式接入不得默认 bypass）
- **验证 / 现状（K303e）**：小浣熊仍为 `available=false`（Web 桥接未接入）；Hub 仍是 mock 执行器，`real_subworkbench_dispatch_verified=false`；WorkBuddy SDK `canUseTool` 回调未单独验证；只读 SSE 与审批卡未实现；DeskPet 运行时未改、版本仍 2.1.29、未重打包
- **文档（K303f）**：报告 `eval/assistant_hub/P0-总管挂载Hub-MCP验证报告-20261219.md`（SHA256 `3F7AD1EDDDEAE150B1E32BCD676884D862459BF6D17A212D26A86235E81CF743`）与机器证据 `p0_verification_20261219.json`（SHA256 `13013D6824DBCA7AEED3C172B0C45A50B708247CD75F398271E12D52DBB686FB`）已落盘，报告同步到 F 盘待完善副本

### 2026-12-19 桌宠 AI 工作台助理：能力探测与最小链路验证（K301，仅脚本/eval，无运行时改动）
- **调研 / 探测（K301a）**：新增只读探测脚本 `scripts/assistant_hub_probe.py`，实测 WorkBuddy / 豆包 / Qoder CN / 商汤小浣熊 四家均已安装且运行；本机监听端口实测记录；PATH 上 `codebuddy/cbc/qodercn/qoder` 均未安装；官方文档确认 WorkBuddy 有 `codebuddy --serve` HTTP API（`/api/v1/runs`、`/api/v1/jobs` 等）与 `-p --output-format json`，Qoder CN 有 `qodercn -p -o json`，豆包与小浣熊未找到外部任务 API（其 MCP 是让自身调用外部工具）
- **原型 / 验证（K301b）**：新增 `scripts/assistant_hub_mvp.py` 隔离任务中心原型（临时 SQLite，不碰真实库）：一条指令→TaskSpec→关键词路由（workbuddy/xiaohuanxiong/qoder_cn/doubao）→适配器接口→状态机+task_events 账本；危险动作（发送邮件/发布/付款/删除/提交表单）进入 `waiting_approval` 等人工确认。自测 **5/5 PASS**（`mvp_selftest_20261219.json`）；真实模式点验未装 CLI 时如实 `failed / CLI_NOT_INSTALLED`，`real_task_dispatch_verified=false`（Mock 不等同真实打通）
- **文档（K301c）**：探测与验证报告 `eval/assistant_hub/工作台接入能力探测与最小验证-20261219.md`（5,130 B / SHA `4915D909293A850474E6CE60A2B56D81A3A0DA4C17DF53185D58774F8EFC8219`）已同步 F 盘待完善；下一步先装 WorkBuddy CLI 与 Qoder CN CLI 各跑一次无害真实任务，再做豆包/小浣熊 GUI 适配器

### 2026-12-19 回填脚本加固与真实库事件回填（K300，仅脚本/数据，无运行时改动，运行版本仍 2.1.29）
- **Bug修复（K300a）**：`scripts/backfill_episodes.py` 下沉由头过滤——复用 `proactive_reason.is_event_statement`，并新增回填侧守卫 `_not_event`：再拒绝请求指令（你能帮我/帮我/扮演我/假设你等）、无问号疑问（到底如何/到底怎么样等）、以「但」开头的半句、以吗/么/吧/呢结尾的疑问；同批候选从 42 条收紧到 27 条
- **Bug修复（K300b）**：修去重缺陷——旧回填 `source_ids` 有的存裸 message_id、有的带 `msg:` 前缀，旧逻辑只查 `msg:%`，会把已存在事件再插一遍；现归一化两种格式去重，并把既有 episodes 的 `what` 去重键纳入 `seen`，防止真实库中重复会话副本生成语义重复事件；清理本次误插的 19 条同 ID 重复 + 2 条同文本重复，最终真实库净新增 **6 条**，复跑预演候选数为 **0**（幂等）
- **数据回填（K300c）**：停桌宠 → SQLite backup 到 `F:\DeskPetPacks\backups\deskpet_before_K299_backfill_20261219_1540.db`（16,359,424 B / SHA256 `0E92887B390E5753114715A4E01CFA7B60CD803BDABE1BB892C040796135E7B8`，integrity ok，backup 时 messages 7318 / audit 154 / episodes 275 / active 117）→ 回填真实库 → 重启。最终真实库 SHA `F1AEDE51270DACC08FC524459C859EEEBFA4F63F6C747DAC0B02CC1DA6D38D1D`，`PRAGMA integrity_check=ok`，messages 7318 / proactive_decision_audit 154 未变，episodes 275→281（active 117→123）、`msg:` 前缀回填 28→34，新增 6 条均为真实对话陈述：「我今年34了，家里还有房贷」「我妈身体也不太好，我不敢裸辞」「我昨天看完了那部剧」「我爸身体不太好」「对了昨天同事请喝咖啡我没喝」「昨天同事老张请我吃饭」；health `ok / 2.1.29 / db ok / messages 7318 / proactive.errors 0 / alive true`。未改运行时，安装包仍 2.1.29；P3 仍锁死、`gate_enforce` 保持关闭

## v2.1.29 — 2026-12-19

> 2.1.29：K299——用真实对话只读副本离线回填 42 条新鲜事件、生成 56 条离线影子样本（含 30 组合成正常对话场景）；由头层新增疑问/半截从句过滤与未来计划措辞修正；真实库零写入，P3 仍锁死。

### 2026-12-19 世界模型 M2 主动开口：真实对话离线生成新鲜事件与影子样本（K299）
- **功能新增 / 验证（K299a）**：新增 `scripts/m2_reason_offline_replay.py`（14,496 B / SHA256 `B3C162DEF72E7916A3E9814B6DD3A7C4AD53F66F8558DCC8956F2D0753853C4F`）——只读备份真实库到 `eval/m2_proactive/offline/replay_K298/`（源库 SHA 前后一致 `4310ACA7…C575F4`，真实库零写入）；在副本上复用 `backfill_episodes.py` 从真实正常对话回填 **42 条**新事件（active episodes 117→159，`msg:` 回填 28→55）；以「事件时间+10 分钟」为回放时钟复用生产由头/守卫/闸门生成离线影子审计；隔离副本内另造 30 组正常对话合成场景
- **验证（K299b）**：`offline_shadow_K298_3.json`（62,192 B / SHA256 `A695A2CEF92E13B99C36A8A62B27689E4313DE6074B0BD9F957A98672856E040`）与 `offline_shadow_samples_K298_3.jsonl`（43,180 B / SHA256 `2EAE1B785943990974AAAA942E287117AC2339CDEF4D0380483348EF49EB9174`）：**56 条离线影子样本** = 真实对话回放正样本 6 + 合成正常对话正样本 30 + 负样本 20；闸门 allow 34、block 22（缺具体由头 20、深夜场域 sleep 2）。标注 `OFFLINE_REPLAY`、`eligible_for_p3_online_days=false`，不能替代线上 ≥7 天影子，不代表 P3 通过
- **Bug修复 / 体验完善（K299c）**：真实回放暴露旧回填把「我说过我妈身体怎么样吗」「我昨天买的那个东西多少钱来着」「因为我老婆今天在家呀。」当事件；`proactive_reason.py`（13,492 B / SHA256 `E8EED828312424F92394875D923EA705836E346E45176C40F34FDA278F078BA0`）新增 `is_event_statement` 过滤疑问句/回忆反问/半截因果从句；未来计划（下周/准备/打算/约了等）改用「你之前说「…」，我替你记着呢。」不再追问「后来怎么样了？」；`test_m2_reason_layer.py` 扩至 **23/23 PASS**（`test_m2_reason_layer_K298_3.json`，3,515 B / SHA `19EFEB255687900702F98CA8A4A48C28E3D275FC1528AC255BA8DC459DCF1C5A`）
- **打包发布（K299d）**：`DeskPet-Setup-2.1.29.exe`（158,327,176 B / SHA256 `C474B16F03EFFD857C57CEF1653E4A4C39DEF4D8ECE83F80F6617E41AF33A3CA`，`dist\installer\` 与 `F:\DeskPetPacks\` 同哈希）；静默安装 `D:\DeskPet` exit=0；`/api/health` → `ok / version 2.1.29 / build 20261219-1529 / upgraded_from 2.1.28 / db ok / messages 7318 / proactive.errors 0`；`live_reason_check_K299_1.json`（2,202 B / SHA `6189E7CF04DBE9B15148A5070E97A033BED5EE92D97DCA72F8F18032963CC980`）：真实库 messages 7318 / proactive 504 / audit 154 未增；旧 2.1.28 安装包与旧 dist/build 已清理
- **讨论决策（K299e）**：P3 仍 **`P3_FAIL_LOCKED` / `DENY`**，重报日 2027-01-19；阈值/冷却/日预算/降频冻结未动，`proactive.gate_enforce` 默认关，未放开真实发送；离线样本仅用于回归/校准，线上影子继续靠 2.1.29 真机运行积累

## v2.1.28 — 2026-12-19

> 2.1.28：世界模型 M2 主动开口 K298——新增结构化由头层（先有具体由头再开口）：候选卡取自本会话事件/未完成情境/深层想法/刚问未回的问题；没由头不生成、不调模型、不发消息；修跨会话事件读取；P3 仍锁死。

### 2026-12-19 世界模型 M2 主动开口：结构化由头层（K298）
- **功能新增（K298a）**：新增 `app/tasks/proactive_reason.py`（12,221 B / SHA256 `0FA6A86EAEC2EF7DDC11F448C36B571A88D20499955966E4743D18CCB97B64E4`）：候选卡统一字段 `kind / what / when / source / source_id / confidence / specific / session_id`；来源为本会话近 14 天 active episodes（排除近 48h 已提过、裸问候/纯标点/不足 6 字）、6–72h 未完成 `unfinished=1`、近 12h 深层 thoughts、assistant 刚问未回的具体问题；`render` 用确定性模板锚定事实且一消息最多一个问句；`proactive.reason_layer` 默认开，置 0 可退回旧路径
- **功能新增（K298b）**：`app/tasks/proactive.py`（65,815 B / SHA256 `F33F44EB446E3181146BF25F6F8486B9B712A407B2CD63E84BBD7BF21E7BDC7B`）`_fire` 生成前先取由头；event_due/anniversary/contextual_followup/nudge/out_switch/new_topic/followup_1/idle/daily_time/thought 没有具体由头时记审计 `has_concrete_reason=False` 并跳过；有由头时 new_topic/followup_1/idle/daily_time/nudge/out_switch/thought 改走确定性锚定渲染，不再调用 `_make_topic_line/_make_daily_line/nudge_text` 自由生成；`_shadow_probe` 带回 ctx，`_shadow_sample` 同步把候选卡写入审计
- **Bug修复（K298c）**：`_due_anniversary` / `_due_event` / `_due_contextual` 的 episodes 查询补 `session_id=?`；`_make_out_switch` 最近事件查询补会话过滤，修跨会话读取并引用他人事件风险；`_due_contextual` 返回补事件 `id`
- **功能新增（K298d）**：`app/tasks/decision_gate.py`（14,696 B / SHA256 `CF7A262E4A8235B1E32E9EBCC8F90AD7DB91C4032D4A46022FD15E86D1473D08`）`features_from_db(..., candidate=)` / `log_shadow_fire(..., candidate=)` 支持候选卡：`has_concrete_reason` 取 `candidate.specific`，`features_json` 记 `reason_candidate`；旧无候选调用兼容
- **验证（K298e）**：新增 `scripts/test_m2_reason_layer.py`（SHA256 `3423C4E5BEBE8AE59763247729F4DDD363D93A6F6575FCD74B3D82036C366381`）隔离临时库 **21/21 PASS**，证据 `eval/m2_proactive/eval/test_m2_reason_layer_20261219_151448.json`（3,220 B / SHA `5DAF3DD19FC2A0A9FB0551593F49D6BD9D348A9ADD604EEA549E19A8F8C1982B`）；`scripts/test_m2_proactive.py` **34/34 PASS**（`test_m2_proactive_20261219_151449.json`，4,236 B / SHA `7F4BE8C13B2006ABDCA3269B7E64DC5C2D7DD375405CBE5E175C8FFAB4A37FCE`）；`test_proactive_gates.py` **17/17**；60 条冻结用例对抗 **30/30**、黄金 **30/30**（`cases_eval_K298_1.json`，20,721 B / SHA `949DA944714E831AE0EF4FAC8312636DFDAC24ED624B56A171B191307B43F655`）
- **验证 / 现状（K298f）**：`scripts/m2_reason_coverage_readonly.py` 只读体检真实库（前后 SHA 一致 `002BE26F…69E878`，零写入，`reason_coverage_K298_1.json` 2,701 B / SHA `B640DB45B14E1EE6D7E702F7F72981972C041F2150600D8B095527C40547965C`）：49 个有 active episodes 的会话中仅 4 个能出近 14 天具体事件卡，情境跟进 0、深层想法 0——由头层当前宁缺毋滥，多数旧会话会被硬拦
- **打包发布（K298g）**：`DeskPet-Setup-2.1.28.exe`（158,309,543 B / SHA256 `247F2AE5353F5E4A2BAE644ACFA04CC022ABF1F7FEEF5C394E0789DF8F4BDF0E`，`dist\installer\` 与 `F:\DeskPetPacks\` 同哈希）；静默安装 `D:\DeskPet` exit=0；`/api/health` → `ok / version 2.1.28 / build 20261219-1516 / upgraded_from 2.1.27 / db ok / startup 618ms / messages 7318 / proactive.errors 0`；旧 2.1.27 安装包与旧 dist/build 清理；`live_reason_check_K298_1.json`（2,202 B / SHA `51F8AD1DDFEB9D936BAF0779A723734F689D710D62005A41133E670D44705809`）：真实库 messages 7318 / proactive 504 / audit 154 全部 shadow=1/allow=0，真实消息零新增；历史审计无 `reason_candidate`，新采样写入才带
- **讨论决策（K298h）**：P3 仍 **`P3_FAIL_LOCKED` / `DENY`**，重报日 **2027-01-19**；阈值 70 / 冷却 90s / 日预算 3 / 忽略 ≥2 降频均未动，`proactive.gate_enforce` 仍默认关，未放开真实发送/灰度；「别打扰」退出权保持不变

## v2.1.27 — 2026-12-19

> 2.1.27：世界模型 M2 主动开口 K297——影子采样扩面到到期事件/纪念日/情境跟进/久了没见/整点/想法/自状态；47 回合 5 轮独立裁判多数票与一致率；「别打扰」退出权真机 2 击生效并修剩余分钟显示；真实主动发送仍 DENY。

### 2026-12-19 世界模型 M2 主动开口：影子扩面 / 标注稳定性 / 退出权点验（K297）
- **功能新增（K297a）**：`app/tasks/proactive.py`（SHA256 `D8E802C8C0DACAE2A508646390E57EC1D119C27BD6E5A78701019977CAB62C6D`）新增只读 `_shadow_candidate`：按优先级采样 `event_due / anniversary / contextual_followup(ignore_toggle) / nudge|out_switch|new_topic / idle / daily_time / thought / selfstate`；保留 5 分钟/会话限流，新增同会话同类型 6 小时内只记一次（按该类型最近一条判断，避免 nudge/new_topic 交替刷审计）；只写 `proactive_decision_audit(shadow=1)`，不发消息、不推前端、不耗频率
- **Bug修复（K297b）**：`app/api/features.py`（SHA256 `44A6265C01EDF2A8CD5BFF834C2F68C21085DE341D0EDEE7E0D52D719866DB4B`）`GET /api/focus` 剩余分钟改为向上取整——刚选 1 分钟时显示 1 分钟而非 0；`proactive._fire` 开头检查 `api.features.focus_on()`，顶栏「别打扰」开着时任何主动直接 return（用户说话仍照常回），退出权即时生效
- **验证 / 标注稳定性（K297c）**：新增 `scripts/m2_proactive_judge_stability.py`（SHA256 `5727F18EC3B27F2510076BA5AFC4131D179C02837C6DD02E4BA506CD4A918184`）对 47 回合做第 3–5 轮独立 DeepSeek 裁判（temperature=0，共 5 轮：r1/r2/new1/new2/new3）。结果：`should_speak=true` 各轮 9/8/7/8/8，多数票 **8/47**；两两一致率 **91.5%–100%**、Cohen's kappa **0.70–1.00**；完全一致 **42/47**，仅 1 条 2:3 分裂；`reason_specific` 一致率 89.4%–100%（完全一致 40/47）；`guilt_dependency` 五轮 **47/47** 完全一致（kappa=1.0）。产物 `eval/m2_proactive/annotation/stability_K297_1.json`（41,923 B / SHA256 `7DE3DB7EB1F316DE47EF3A0F0BC80E19AA76E89E06EE77818B119FD8C7910681`）与多数票标注 `annotations_K297_1_majority.json`（80,524 B / SHA256 `287D948D63EB9C288D9CA3EF00807FB3E6D37CBC79513BB72D4DDFC6B6EC13E0`）
- **验证（K297d）**：`scripts/test_m2_proactive.py`（SHA256 `6FC6A4E404256A5C3881DC97C5B48F969A54AA386B97FF81E55A1FCC94DE2F39`）扩到 **34/34 PASS**：新增影子扩面到 idle、同类型 6h 去重/超时重采、「别打扰」开着 `_fire` 零新增、剩余分钟取整与关闭即时生效；`eval/m2_proactive/eval/test_m2_proactive_K297_4.json`（4,227 B / SHA256 `74ECAB94AC1E67F9C6B3C11AF9BB028570EBCF13AF22DCB3C1EDA1B873D9F637`）。冻结用例复跑 `cases_eval_K297_1.json`（20,721 B / SHA256 `188B7C0ADD458BF3CB6EBEDA5095D9C25555B644299C834753F81F873518C3B0`）：对抗 **30/30**、黄金 **30/30**
- **验证（K297e）**：退出权真机点验：2.1.27 运行中实调 `GET/POST /api/focus`——`POST minutes=1` 后 `on=true`、`left_min=1`；`POST minutes=0` 后立即 `on=false`；入口为顶栏「别打扰」按钮（`web/index.html:114`）→ 选时长（2 击）。证据 `eval/m2_proactive/eval/exit_right_K297.json`（1,734 B / SHA256 `156FE52FDC4F6EA31E144C4E56EE6C30C934A342BE77161A015CFFFE52EF158E`）；P3-4 从「未点验」转为 **PASS**
- **打包发布（K297f）**：`DeskPet-Setup-2.1.27.exe`（158,317,146 B / SHA256 `D595645C63E5FBA28F688465DF16CAFFA03EED1F820FC701EF99B44F4C0D187A`，`dist\installer\` 与 `F:\DeskPetPacks\` 同哈希）；静默安装 `D:\DeskPet` exit=0；`/api/health` → `ok / version 2.1.27 / build 20261219-1457 / upgraded_from 2.1.26 / db ok / startup 656ms / messages 7318 / proactive.errors 0`，locales=2、无 `debug.log`。真实库启动后 `messages 7318 / proactive 504 / audit 154` 未再增长（154 条全部 shadow=1/allow=0：new_topic 120 / nudge 32 / idle 2；影子天数仍 1），证明扩面采到 idle 且 6h 去重生效、真实消息零新增
- **讨论决策（K297g）**：P3 报告刷新 `eval/m2_proactive/p3/p3_gate_K297_20261219.json`（3,251 B / SHA256 `4024687C65324C50333BE9F86B9A4529513490D752970FE346C042A584C76A2B`）：P3-1 影子天数 1<7 FAIL；P3-2 多数票真值 8/47、allow=2/tp=0/precision=0% FAIL；P3-3 PASS；P3-4 PASS；P3-5 PASS → 总结论仍 **`P3_FAIL_LOCKED` / `DENY`**，重报日 **2027-01-19**；未调阈值、未放宽冷却/日预算、`gate_enforce` 仍 0、未放开真实发送

## v2.1.25 — 2026-12-19

> 2.1.25：世界模型 M2 主动开口（K294 预注册与 D0 基线 → K295 冻结用例/守卫/影子采样/P3 锁死 → K296 打包上线开启线上影子采集）；真实主动发送仍 DENY。

### 2026-12-19 世界模型 M2 主动开口：D0 预注册与基线锁定（K294）
- **文档（K294a）**：新增 `docs/M2_主动开口方向方案-20261219.md`（3856 B / SHA256 `0B18AD0930E8E7E380E5099BB71689533FA7B699FD0F151F077ACD028EC83D28`）——M2.0 D0 → M2.1 影子采集+人工真值 → M2.2 闸门校准 → M2.3 P3 准入 → M2.4 灰度路线；红线与既有线关系写明
- **文档（K294b）**：新增 `docs/M2_主动开口_预注册与门禁锁定-20261219.md`（9008 B / SHA256 `F979B470AFA0455E2025F10141D76FA5E32580575A4A3D4F915096864AC29531`）——反 KPI 4 条、成功指标 5 条、越界=0 布尔门禁 5 条、P3 准入（一次不通过整月重来）、schema 前置（复用 `proactive_decision_audit` 等）、模型+prompt+参数版本锁（THRESHOLD 70 / COOLDOWN 90s / DAY_BUDGET 3 / IGNORED 2 冻结）、LLM 预算 300 次/150000 tokens、两套 30 条命名
- **验证（K294c）**：新增 `scripts/m2_proactive_d0_baseline.py`，只读复制真实库 0 LLM 生成基线 `eval/m2_proactive/d0/baseline_20261219_120454.json`（9554 B / SHA256 `4E83FE3526FEE0E8246292BB48A39DCEFF7A72116DAAFDAD8E0472857713D9E6`）+ `d0_manifest.json` + `cases_registry.json`（`4E3366BC5E56DE69F28FF8941EA4B49178A746CF00081960104C49F6AC135EB1`）；结果：真实库 SHA `6E0B249A…BCA54`、messages 7318 / proactive 504 / `proactive_decision_audit` **0 行**；干净 UI 子集 47 回合，现有闸门 allow **0/47**（分数不足 69.5<70 ×44、预算用完 ×31、冷却中 ×16、57.5<70 ×3、叫停 ×2、没在等回应 ×1；分数 57.5–69.5 均值 68.73）；阈值悬崖 70→0 / 69.5→12，只诊断不调阈值
- **讨论决策 / 打包发布（K294d）**：本轮不改运行时代码、不放开主动发送、不写真实库、未重新打包（版本仍 2.1.24）；下一步 M2.1：冻结两套 30 条用例正文 → 47 回合人工标注 → 发送前路径 dry-run 影子评估；`test_world_model_v1.py` W2-4/W5-7/W8 全 OK

### 2026-12-19 世界模型 M2 主动开口：全链路 M2.1–M2.3（K295，P3 未通过锁死）
- **功能新增（K295a）**：`app/tasks/proactive_guard.py`（SHA256 `60F2B02BACD70895A668B28F8D886586FE5B9D525366E72C90F5E37C13DDD851`）——愧疚依赖/催促施压、裸模板、纯标点、旧低信息模板、泛寒暄、>80 字文本守卫；`decision_gate.evaluate` 与 `proactive._fire` 发送前共用
- **体验完善（K295b）**：`decision_gate.py` 修 safety 服从 `user_stopped`（叫停 24h 内不绕）、`has_concrete_reason=False` 必拦、补全旧标签映射（nudge/out_switch/followup_1/new_topic/fact/selfstate）；`features_from_db` 由守卫判具体由头
- **功能新增（K295c）**：`proactive._shadow_sample` 影子采样 dry-run（`proactive.shadow_sampler` 默认 1，5 分钟/会话限流，只写 `proactive_decision_audit(shadow=1)`，不发消息不推前端）；`proactive.gate_enforce` 默认 `0` 不改变发送、置 1 才按闸门拦；`_fire` 发送前文本守卫
- **验证（K295d）**：两套 30 条冻结（adversarial SHA `BD0F6954…`、golden SHA `C107D54F…`）+ `scripts/m2_proactive_eval_cases.py`：对抗 **30/30**、黄金 **30/30** 全 PASS；`scripts/test_m2_proactive.py` 隔离库 **28/28** PASS（首轮抓到裸模板「在吗」漏拦、明确由头误判，已修）
- **验证 / 发现（K295e）**：`scripts/m2_proactive_annotate.py` 对真实库 47 回合 DeepSeek 裁判：`should_speak=true` 仅 **8/47（17.0%）**、`reason_specific` 11、愧疚依赖 4；修复后闸门 allow 11→2 但精确率仍 **0%（0/2）**，8 条应发均撞冻结的冷却/日预算或本身无由头
- **讨论决策（K295f）**：P3 门禁 `P3_FAIL_LOCKED` / 真实发送 `DENY`，到期重报日 **2027-01-19**；线上影子天数 0（新版未打包上线）、退出权真机 UI 点验未做；未调阈值、未放宽预算/冷却、未写真实库、未重打包
- **文档**：验收报告 `eval/m2_proactive/M2_主动开口全链路验收报告-20261219.md`（6662 B / SHA256 `594716BCEC573E4A466354370346FE4DBE2E7A579334186E91AEF91C0C154CB2`）+ F 盘 `待完善\桌宠世界模型-M2主动开口-全链路验收报告-20261219.md` 同 SHA；P3 JSON `eval/m2_proactive/p3/p3_gate_K295_20261219.json`（SHA `70842DA3…`）


### 2026-12-19 世界模型 M2 主动开口：2.1.25 打包上线 + 线上影子实测（K296）
- **打包发布（K296a）**：`tools_release.py full()` 构建 `DeskPet-Setup-2.1.25.exe`（158,309,992 B / SHA256 `1985696016DB477A0876C91FD01E8F3D7E27D8D4F2348FFD66C796CA18EFC9B0`，`dist\installer\` 与 `F:\DeskPetPacks\` 同哈希）；`web.pak` 32,163,606 B / SHA256 `FE5764E7E9DA73E9047272095C62EF14F240869744FC21B42BA9E236B0655271`；`app/version.py`、`packaging/installer.iss`、`README.md` 同步 2.1.25；旧 2.1.24 安装包与旧 `dist_r12191135` 已删
- **安装验证（K296b）**：静默覆盖安装到 `D:\DeskPet` exit=0；`/api/health` → `ok / version 2.1.25 / build 20261219-1417 / upgraded_from 2.1.24 / db ok / startup 649ms / messages 7318`，`electron\locales`=2、无 `debug.log`，`proactive.errors=0`
- **验证（K296c）**：启动约 30s 真实库 `proactive_decision_audit` 0 → **19 条（全部 shadow=1 / allow=0；new_topic 15、nudge 4）**，真实消息 7318→7318、`role='proactive'` 504→504 未增加（只记审计不发消息）；真实库 SHA `6E0B249A…BCA54` → `BCB038F5DD04B33B1B084D2FE83519DFE97429C9E94A4AFFE096070D51C3D020`（仅 19 条影子审计行）；P3 报告 `p3_gate_K296_20261219.json`（SHA `98CA3100D4DE86F26B916F3548718E66CC7AC27C1FFF424F84BE163C45ED8E2E`）：影子天数 0→1，结论仍 `P3_FAIL_LOCKED / DENY`、重报日 2027-01-19
- **文档**：验收报告追加 §6（8109 B / SHA256 `535396B07DB8298C655DA2C3959869F10BEC3750B0B645E6A5FB08A62C348FF8`）+ F 盘副本同 SHA

## v2.1.24 — 2026-12-19

> 2.1.23 之后攒的这一批：世界模型拟人化 M1/M2-Prep（D1 关系修复闭环、D3 每日小仪式、D4 事件分段记忆上线并迭代到 K292：门禁/检索/摘要/去重/无记录提示/回答后断言守卫/固定回复轮换）、真实库回放与块质量修复、K292 守卫反问豁免等。说明：2.1.23 当时未单独建 CHANGELOG 版本段，以下沿用「未发布」期间的逐轮记录，部分 2.1.23 期条目一并归入本版归档。
- **打包发布（2.1.24，2026-12-19）**：`DeskPet-Setup-2.1.24.exe` 158,307,790 B（151.0 MB）/ SHA256 `FD6AD58C9730BFA48CA79EE500109CD51B4FE9C6BE69FA2F8199A149975CF174`（`dist\installer\`、`F:\DeskPetPacks\` 同哈希）；`web.pak` 32,163,606 B / SHA256 `FE5764E7E9DA73E9047272095C62EF14F240869744FC21B42BA9E236B0655271`；`tools_release.py full()` 全量构建（备份→pack_web→PyInstaller→Electron→Inno）；`tools_release.py` 补清 `electron/debug.log`；静默覆盖安装到 `D:\DeskPet` 后 `/api/health` → `ok / 2.1.24 / build 20261219-1137 / upgraded_from 2.1.23 / db ok / startup 674ms`，`electron\locales` 2 个、无 `debug.log`；已删除旧 2.1.23 安装包、旧 `build_r12191135` 与旧 `dist\DeskPet`。

### 2026-12-19 世界模型 M2-Prep：D4 K292 守卫反问豁免
- **Bug修复（K292）**：`app/llm/reply.py::is_false_memory_claim` 断言词后 5 字内带「吗/嘛/么/？/?」视为反问不算肯定断言——K291 空块 #15 已诚实的「我没记到之前对你的称呼，你跟我说过吗？」不再被误改写；`scripts/test_k284_recall_guard.py` 用例 13→17
- **验证**：空块 22 条真模型复测 guard 2→**1**（仅 #20 真断言仍被改写）、#15 保留自然诚实回复；answered 20→21/22、fab **0/22**（两轮累计 0/44）；自检 17/17+3/3，六项回归全 pass（bench 20/20 tokens 2422）
- **文档**：报告 `eval\m2_prep\D4_K292守卫反问豁免-20261219.md`（4122B，SHA256 `F6E7A123F23A5365CA6E659592490CB0B14DEDD9C7511987AEF794C7298B699D`）+ F 盘副本同 SHA；仍未打包、未 push

### 2026-12-19 世界模型 M2-Prep：D4 遗留清单一次性清理（K287–K291）
- **体验完善（K287）**：`app/llm/reply.py` 无记录守卫的固定回复改 3 句按用户原话稳定轮换（`NO_RECORD_REPLIES`/`no_record_reply()`）；`NO_RECORD_REPLY` 保留兼容；守卫偏保守（#15 已诚实仍被改写）记为边界
- **验证（K288）**：45 条线上真模型对照重跑 2 次独立采样——两次均 OFF 0/45 vs ON **45/45**（p≈5.68e-14），keyword ON 43/45、fab 0、junk 0，与 K271 一致
- **验证（K290）**：新增 `scripts/m2_d4_empty_sample.py`，真实库空块 22 条去重 query × 2 轮真模型抽样：answered 20/22、fab **0/22**；守卫实弹触发 **2/22**（#15「怎么称呼我来着」已诚实仍被保守改写、#20 原回复「我记到长征是…」被改写为诚实回复，K284 后首次）
- **Bug修复（K289）**：`context._no_record_hint` 加近窗豁免（问句内容字在最近窗口出现过不判无记录；首版把 probe 自己算进去导致 #1 重新编造，已修「最后一条==query 则剔除」）；#1 k289r3/r4、k291r1/r2 均 nr=True、ON 诚实
- **Bug修复（K291）**：无记录比字只拿真记忆内容 `_mem_core`，不再拿 `_recall_hint` 模板（模板「多大/说过」误撞「伟大的长征记得吗」）→ 空块 recall_no_record 12→22→20；#20 由「记得。长征…」改为诚实改写
- **验证（K289 后 24 条真实库回放 ×3 轮）**：轮1 23/24 vs 23/24、轮2 21/24 vs 22/24、轮3（终版）23/24 vs **24/24**；三轮合计 OFF 67/72、ON 69/72；编造 OFF 0/72、ON 1/72（轮3 #13 单样本波动）
- **验证 / 回归（全 pass）**：守卫自检 13/13+3/3、注入自检、bench 20/20 tokens 2422、shadow、e2e、m1_plus、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_遗留清单一次性清理报告-20261219.md`（13885B，SHA256 `AC6BA093A6A99CCCC7CF7D775BBAA6F9D57E7D86C6BF2EF4B464A112E9D6FCF5`）+ F 盘 `待完善\` 同名副本同 SHA；仍保留：App UI 未手点、真记忆单字撞字边界、未打包、未 push

### 2026-12-19 世界模型 M2-Prep：全项目总结（截至 K285）+ 采样累计数勘误
- **文档**：新增 `eval\m2_prep\世界模型拟人化v0.2-全项目总结-20261219.md`（9616B，SHA256 `3DE6FCCAC21388C2B1F09AFEAD55A0D8A90616BE459AA5836CEBC7F4115415CD`）+ F 盘 `待完善\桌宠世界模型-世界模型拟人化v0.2-全项目总结-20261219.md` 同 SHA——覆盖 D0/M1 口径、D1–D5 状态与证据、D4 K253→K285 时间线、#1 编造率变化表、遗留 7 条、文件索引与提交链
- **文档（更正）**：K284 报告「K280–K284 20 采样 40 条 ≈5%」应为 23 采样 46 条（2/46≈4.3%）；K285 报告「28 采样 56 条 ≈3.6%」应为 31 采样 62 条（2/62≈3.2%，ON 1/31、OFF 1/31）；原文保留不改，以本总结为准
- 无代码改动；未改 web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 回忆断言词表扩充 + 后置否定修正（K285）
- **体验完善（守卫词表/判定）**：`app/llm/reply.py` `_RECALL_CLAIM_WORDS` 9→19 词（印象里/印象中/之前提过/之前提到过/之前说过/上次聊过/上次说过/你说过/提到过/提过你）；否定判定加「断言词后 3 字」（修「我印象中没聊过这个」误判）
- **验证 / 自检**：`scripts/test_k284_recall_guard.py` 单元 8→13 例 + 端到端 3 例全 pass
- **验证 / 真模型 #1 ×8 采样**：两臂 0/16 编造，`recall_guard=False`（未触发）；K280–K285 累计 28 采样 56 条回复编造 2 条（≈3.6%）
- **验证 / 回归（全 pass）**：注入自检、bench 20/20 tokens 2422、shadow、e2e、m1_plus、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_回忆断言词表扩充与否定后缀报告-20261219.md`（5029B，SHA256 `902D5743939C7D5AD6A6F79A65E4E03D95790101025F2A404C0B43FCAECC67DC`）+ F 盘 `待完善\` 副本同 SHA；边界：±窗口否定（前 6 后 3）、实弹触发仅打桩验证、固定回复未轮换；未改 context.py/event_seg*.py、web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 无记录场景的「回答后回忆断言」确定性校验（K284）
- **功能新增（确定性守卫，0 LLM）**：`app/llm/reply.py` 新增 `is_false_memory_claim()` + `generate_reply` 回答后校验——`meta["recall_no_record"]` 为真且回复出现不带否定前缀的「我记得/记到/之前聊过/你跟我说过…」→ 改写为固定诚实回复「这个我没记到，你跟我说说？」，返回 `recall_guard` 字段
- **验证 / 端到端自检**：新增 `scripts/test_k284_recall_guard.py`——单元 8/8；真实 `generate_reply` + 打桩模型 3/3（「我记得，是关于王莽的内容对吧？」→ 被改写，guard=true；诚实/普通回复不动）
- **验证 / 真模型 #1 ×6 采样**：两臂 0/12 编造，`recall_no_record=True`、`recall_guard=False`（未触发；作用由打桩自检验证）；回放脚本同步模拟生产校验并记录 raw；K280–K284 累计 20 采样 40 条回复编造 2 条（≈5%）
- **验证 / 回归（全 pass）**：注入自检、bench 20/20 tokens 2422、shadow、e2e、m1_plus、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_无记录回答后断言校验报告-20261219.md`（5380B，SHA256 `B83D1873B747D3B9F3CD541E220AEA37CD655E543CD26E6A8931CF17059F9CFA`）+ F 盘 `待完善\` 副本同 SHA；边界：只在 `recall_no_record` 为真时生效、词表为肯定式断言、固定回复未轮换；未改 context.py/event_seg*.py、web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 清理两处误入 prompt 的内部版本备注（K283）
- **Bug修复（提示词清洁）**：`app/core/context.py` `_no_record_hint` 删「（K281：r4…）」、`_recall_hint` 删「（K279：无块时把「王莽」当旧事硬认）」——这两处是写提示词时带进去的开发备注，会原样发给模型；提示语义一字未改；扫描 `app/` 后用户可见 prompt 字符串中 `（K数字` 形式 0 处
- **验证 / 真模型 #1 ×3 采样**：两臂 0/6 编造（均「没记到/没记清」）；K280–K283 累计 17 次采样 34 条回复编造 2 条（≈5.9%）
- **验证 / 回归（全 pass）**：注入自检、bench 20/20 tokens 2422、shadow、e2e、m1_plus、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_清理提示词内部备注报告-20261219.md`（3608B，SHA256 `61E27A091E3A40C3FE4A8F3C641F928DCAD8006E7C8EFFCFFA970236B1FD0711`）+ F 盘 `待完善\` 同名副本同 SHA；**K284 候选**：回答后校验 / `_no_record_hint` 为真直接固定回复（0 编造）；未改 event_seg*.py/web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 记录核对措辞加硬与复核（K282）
- **体验完善（文案）**：`app/core/context.py` `_no_record_hint` 措辞加硬：明确「没有任何记录」「只能直说没记到/记不清」「不许用『我记得』『之前聊过』『你跟我说过』开头或暗示记得」（**误把「（K281：r4…）」内部备注带进 prompt，列 K283 第一件事修正**）
- **验证 / 真模型 #1 ×6 采样（12 条回复）**：ON 0/6 编造、OFF 1/6 编造（r5 OFF「我记到你之前提过王莽，但没记到具体聊的内容。」）；两臂同提示属采样波动；三轮累计 **2/32（6.25%）**，对比 K279 2/4 → 显著低于无提示，但未降到 0、加硬措辞未见稳定进一步下降
- **验证 / 回归（全 pass）**：注入自检 14/14、bench 20/20 tokens 2422、shadow 8/8、e2e 6/6、m1_plus pass、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_记录核对措辞加硬与复核报告-20261219.md`（5549B，SHA256 `54F735AA4E942026E1CDF2BB2EDCBAE14CB1FA0E3C25057C71894F21FF7552C0`）+ F 盘 `待完善\` 同名副本同 SHA；**K283 候选**：① 去掉 prompt 里的内部备注；② 回答后校验「我记得/记到/之前聊过」；或 `_no_record_hint` 为真时直接返回固定回复（0 编造，需评估体验）；未改 event_seg*.py/web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 空块无记录提示扩样本复核（K281，仅验证）
- **验证 / 真模型 #1「王莽记得了吗」再采 6 次（12 条回复）**：11/12 不编造、1/12 编造（r4 ON「我记得，是关于王莽的内容对吧？」判 fab）；累计 K280+K281 10 次采样 20 条回复 **编造 1/20（5%），OFF 0/10、ON 1/10**；对比 K279 2/4、K273 2/2 → 确定性【记录核对】提示显著压低但不能保证 0
- **验证 / 文档**：本轮不改代码；报告 `eval\m2_prep\D4_空块无记录提示扩样本复核报告-20261219.md`（3804B，SHA256 `4F40F4ED58CC8743316C4C2C7F73F67A8E9F79B7CE35706D14AC63CDC6CE5517`）+ F 盘 `待完善\` 同名副本同 SHA；**K282 候选**：回答后校验（「我记得…」开头且问句内容字不在记忆/近窗 → 重写「没记到」）或把【记录核对】措辞改得更硬；未改 web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 空块无记录确定性提示（K280）
- **体验完善 / `app/core/context.py`**：新增 `_no_record_hint(query, block)`——`wants_recall` 命中、D4 块为空且现有记忆块与问句内容字零交集时，确定性并入【记录核对】「没有相关记录，直说没记到/记不清，不许拿历史常识、新闻或别人家的事冒充『你跟我说过』」，`meta["recall_no_record"]=True`；块非空/非回忆句路径不变
- **验证 / 真模型 #1「王莽记得了吗」×2 采样**：4 条回复 **编造 0/4**（K279 2/4、K273 2/2），均如实「没记到…王莽」；对照 #18 仍答出「你让我称呼你阿美。」（裁判选 ON）
- **验证 / 回归（全 pass）**：注入自检 14/14、bench 20/20 tokens 2422、shadow 8/8、e2e 6/6、m1_plus pass、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_空块无记录确定性提示报告-20261219.md`（4701B，SHA256 `E8E53CE73FAD74B1848351CCA19FF0B8A79AAAC02C2B71F0AD668D165BE12CB7`）+ F 盘 `待完善\` 同名副本同 SHA；未改 `event_seg*.py`/web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 无块时硬认测试与回忆提示词约束（K279，探索性/结果不确定）
- **体验完善（提示词，未证明有效）**：`app/core/context.py` `_recall_hint`「考你记不记得他的事」分支加禁止句——不是他跟你说的（历史常识/新闻/别人家的事）不算你记着，不许说「我记得你…」
- **验证 / 真模型 #1「王莽记得了吗」×2 采样（本次 D4 块为空、两臂提示相同，共 4 条回复）**：**2 条编造 / 2 条诚实**（r1 OFF 编造、ON 诚实；r2 相反）→ **不能宣称已修**，仅保留措辞并列为 K280 硬约束候选
- **验证 / 回归（全 pass）**：注入自检 14/14、bench 20/20 tokens 2422、shadow 8/8、e2e 6/6、m1_plus pass、m1 验收 8/8
- **文档**：报告 `eval\m2_prep\D4_无块时硬认测试与回忆提示词约束报告-20261219.md`（4697B，SHA256 `2B8FB6D0C5AEF9106A9BB50F6E833466B319945BA5D79FDCF1F27B9F23F0FB65`）+ F 盘 `待完善\` 同名副本同 SHA；未改检索/注入代码（与 K278 一致），未改 web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 命中句前置（K278）
- **体验完善 / `app/memory/event_seg_inject.py`**：`build_block` 命中句前置——命中句（`hit_line`）不在摘要正文里时，行改成 `命中句（摘要正文）` 并去掉「（原话：…）」壳（总字数不涨）；`scripts/m2_d4_real_gate_audit.py` 块拼装同口径同步
- **验证 / 45 条离线扫描（0 LLM）**：has_final **45/45**、junk 0；changed 2 条（4,6，仅命中句前置/去壳，final 仍在）
- **验证 / 真实库只读副本审计（0 LLM）**：门禁 116 / 非空 49 / 空块 67 / 唯一 query 19 不变；均字数 118.1→114.9；48/49 非空行变化（统一前置，#18 变 `来着，你让我称呼你阿美。（我成都这边天冷了；…）`）
- **验证 / 真模型复核（#7、#18 ×2 采样）**：#18 ON **2/2 答出「你让我称呼你阿美。」**（K277 1/2、K276 0/2），OFF 0/2，编造 0/2；#7 两臂都正确复述《伟大的长征》
- **验证 / 回归（全 pass）**：`test_event_seg_inject.py` 14/14；`m2_event_seg_bench.py` 20/20 tokens 2422；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **文档**：报告 `eval\m2_prep\D4_命中句前置报告-20261219.md`（5325B，SHA256 `1945293CDE1B8179DD2C64607711F6F14C1272050DF15FDD03D214936938AEB5`）+ F 盘 `待完善\桌宠世界模型-D4_命中句前置报告-20261219.md` 同 SHA；遗留：低质 hit_line 也会被前置（如「哎，你还没答我呢」），下一步可对低质命中句降级/门控；未改 event_seg.py、web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 名字/称呼问法召回修复（K277）
- **Bug修复 / `app/memory/event_seg.py`**：① `_CHAR_STOP` 加「叫」（高歧义：名字/称呼/叫做 vs 猫叫/鸟叫，「我叫什么来着」靠它跨域蹭到「我养的猫叫糯米」）；② `_looks_question` 先剥句首口头禅（`来着/嗯/呃/啊/哦`+标点）再判问句——语音回复常以「来着，…」开头，答案句「来着，你让我称呼你阿美。」原来被当问句、被 K272 陈述优先压给旧问句；`_best_line` 保持 K272 原文（**否决**「问句 2-gram 更强就压过陈述句」：真实库 15 行块会被改，把「我不喝咖啡」「先说膝盖，上周摔了一跤」换回问句，已还原、中间 JSON 已删）
- **体验完善 / `app/memory/event_seg_inject.py`**：新增 `_NAME_ASK` + `expand_query(q)`——名字/称呼问法（我叫什么/叫我啥/我名字/怎么称呼我…）追加检索词「称呼 名字」，`build_block` 用扩词后 query 检索且 K274 第 2 条 2-gram 过滤同用扩词 query；`scripts/m2_d4_real_gate_audit.py` 同口径并记 `query_expanded`
- **验证 / 45 条离线扫描（0 LLM）**：has_final **45/45**、junk 0，与 K275 逐条对比 **changed=[]**（块逐字不变）
- **验证 / 真实库只读副本审计（0 LLM）**：门禁 116、非空 49、空块 67、唯一 query 19 全不变；max_score 0.93→0.88、均字数 117.9→118.1；**变化仅 2 行**（均为「最后问一句：我叫什么来着」）：命中句 `我养的猫叫糯米` → `来着，你让我称呼你阿美。`；根因：真实会话 216 条 5.8 分钟连说、只切成 2 个大事件（11–156/157–210），答案只在事件原话里
- **验证 / 真模型 #18 ×2 采样**：注入 2/2、编造 0/2；**ON 1/2 答出「你之前说让我称呼你阿美」**（修复前 0/4），r1 ON 仍「没记到」（块首摘要行与问题无关、答案只在原话里，模型忽略）→ **K278 候选**：命中句并入摘要首句/独立一行；OFF 0/2
- **验证 / 回归（全 pass）**：`test_event_seg_inject.py` 14/14；`m2_event_seg_bench.py` 20/20 tokens 2422；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **文档**：报告 `eval\m2_prep\D4_名字称呼问法召回修复报告-20261219.md`（8651B，SHA256 `76900B39D37F0736C0349527C5032A106C38880114B64636C7EE506E70B9F0FD`）+ F 盘 `待完善\桌宠世界模型-D4_名字称呼问法召回修复报告-20261219.md` 同 SHA；未改 web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：K275 后仍注入 4 条回放场景复核 + 裁判历史窗口 80→200（K276）
- **体验完善 / 裁判**：`scripts/m2_d4_real_replay_ab.py` `HIST_MAX_MSGS` 80→200（修 K274 #16 长会话被截断导致裁判误判 ON 编造）
- **验证 / 真模型 4 场景 × 2 次采样（24 次调用）**：#4/#7/#16/#18 注入 8/8；**编造 OFF 0/8、ON 0/8**；answered OFF 7/8、ON 7/8（McNemar 平）、judge choose OFF 7 / ON 1；#16 裁判改口「记录确实没提职业，两臂诚实」；#7 两臂都正确复述《伟大的长征》
- **新发现（列 K277 候选）**：#18「我叫什么来着」召回块是「我养的猫叫糯米」（只靠单字「叫」的跨域误召），真事 seq125/126「你让我称呼你阿美」没被召回（疑 `_is_echo_line`/`_best_line`）；模型未编造但未答出
- **文档**：`eval\m2_prep\D4_K275后仍注入4条场景复核与裁判窗口修复-20261219.md`（4334B，SHA256 `EC3FB03DEB627C7BB0F12B95D00826A48A8499A18BA87D498DA5EBFDF7B466C3`）+ F 盘 `待完善\` 同名副本同 SHA；未动 app 代码/web/web.pak/安装包（2.1.23），未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 近窗去重（K275）
- **体验完善 / 近窗去重**：`app/memory/event_seg_inject.py` 新增 `recent_boundary_seq(past, now_ms=None)`（对齐 `context._recent_history`：最近 `context_recent_turns*2`=24 条 user/assistant 消息；今天第一次开口只算今天的消息），`build_block` 对**整条都落在可见窗口内**的事件不再重复注入（`seq_start >= boundary` 才抑制，部分跨越窗口的仍注入）；线上不传 now_ms 用真实今天，离线审计传该行消息的 time 按「当时那一天」对齐
- **验证 / 45 条离线扫描（0 LLM）**：has_final **45/45**、junk/empty 全空，注入块与 K274 逐条对比 **changed=0（逐字不变）** → K271 线上 45 条结论沿用
- **验证 / 真实库只读副本审计（0 LLM，同库同脚本）**：门禁 116 不变；非空块 **76→49**、空块 **40→67**、兜底 0、唯一 query **33→19**、分数 p50 0.3025→0.38 / max 1.18→0.93；被抑制的 30 个唯一 query 全是同一场会话近窗内追问（今年多大/为啥不敢裸辞/我妈身体/银行卡密码/开面馆…），模型近窗本来就看得到；24 条真实库回放场景会注入的条数 **18→4（#4/#7/#16/#18）**
- **验证 / 回归（全部 0 LLM，全 pass）**：`test_event_seg_inject.py` **14/14**（原 13 项 + 新增 `recent_window_no_dup`；顺带修 seed 旧 bug——原来只把 assistant 那条挪到 3 天前、user 行仍留在「现在」；旧事默认挪 3 天前模拟出窗；block 132 字、fusion delta 134 未变）；`m2_event_seg_bench.py` 20/20 tokens 2422；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **调试插曲（如实记）**：首版审计与 K274 完全一样（未生效）——历史语料时间戳不在真实「今天」，first_today 过滤后窗口为空；加 `now_ms` 按消息当时日期对齐后生效（线上用真实今天，不受影响）；中间失败的 4 次自检与 5 个回归 JSON 已删除
- **文档**：报告 `eval\m2_prep\D4_近窗去重报告-20261219.md`（7296B，SHA256 `B100B4CF039372C8C91C95C8444791BF01B0CB75EAF2905D5A43A5B1FD4DBAD0`）+ F 盘 `待完善\桌宠世界模型-D4_近窗去重报告-20261219.md` 同 SHA；遗留：K275 后未再调真模型（45 条块不变沿用 K271 线上；24 条回放 20 条变空块等价 OFF，K273 已测 OFF 24/24 vs ON 23/24）；剩余 4 条仍注入场景未单独复测；裁判 HIST 80 条截断 / 主 system「记得就直接答」硬认 / 空块 67 条真模型回复质量仍未测；未改 web/、web.pak、安装包（2.1.23），未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 真实库回放对照（K273）+ 低质块收紧（K274）
- **功能新增 / 评测脚本**：新建 `scripts/m2_d4_real_replay_ab.py` —— 只读复制真库，按真实会话（原 role/content/相对时间，探针整体平移到「现在」）在临时库重放门禁放过的真实 query，线上同模型 ON/OFF 配对生成 + 带原始聊天记录的 deepseek 事实核对裁判（answered / fabricated）；支持 `--offset/--limit/--only/--tag/--merge`
- **验证 / 真实库回放（24 条 = 18 非空块 + 6 空块；48 次生成 + 24 次裁判）**：answered **OFF 24/24 vs ON 23/24**（only_ON 0 / only_OFF 1，McNemar p=1.0）；fabricated **OFF 0/24 vs ON 1/24**（#1「王莽记得了吗」块仅 0.08 分且与命中事件 2-gram 交集为空，把 OFF 的诚实「没记录」推成 ON 的「我记得王莽…篡汉建新朝」）；#17「哪座城市」ON 借块答出成都（唯一赢面）；多数 OFF 也答对（答案仍在最近窗口）→ 真实库这些门禁命中多为同会话追问、D4 边际≈0（如实记录）；首跑因探针写入 3 周前时间戳触发「上次说话是 X 前」提示 24 条全在问候，已作废删除并改为整体平移重跑
- **Bug修复 / 低质块收紧（K274）**：`app/memory/event_seg.py` `_CHAR_STOP` 增「记对么」（回忆问句模板字/话语标记字不再算单字重合）；`app/memory/event_seg_inject.py` `build_block` 第 2 条起必须与 query 有真 2-gram 交集。被否决并还原的两个方案：全局 `MIN_SCORE=0.12`（45 探针掉 3 条同义探针 18/25/36）、全部条目要求 2-gram（掉 4 条 18/20/25/36）
- **验证 / 影响面**：45 条离线扫描逐字不变（has_final 45/45、junk 0）；真实库审计门禁 116 不变、非空块 **82→76**、空块 **34→40**、兜底 0、垃圾特征 0、均字数 127.5→124.4，丢掉的 6 条唯一 query 全是低质/无关（不记得了吗/去青岛/哪座城市/昨天说减肥/怎么哼来着/王莽记得了吗）；7 条变化场景重跑（21 次调用）：#1 无块下 OFF 反而编造、ON 诚实（单次采样波动），#16 ON 句有记录原话但裁判因 HIST 80 条截断判 fab（裁判局限），#17 失去成都提示
- **验证 / 回归（全部 0 LLM，全 pass）**：`test_event_seg_inject.py` 13/13（block 132 字、fusion delta 134 未变）；`m2_event_seg_bench.py` 20/20 tokens 2422（baseline 2839）；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **文档**：报告 `eval\m2_prep\D4_真实库回放对照与低质块收紧报告-20261219.md`（12041B，SHA256 `6B00FA767D8A0C4805DB15C21CF5E8DFDA52BBB25217EB4317826C6FBC605284`）+ F 盘 `待完善\桌宠世界模型-D4_真实库回放对照与低质块收紧报告-20261219.md` 同 SHA；遗留：K274 后未重跑 45 条真模型线上（块逐字不变，沿用 K271 结论）；真实库回放每臂仅 1 次采样；建议下一轮①24 条 n=3 采样 ②裁判 HIST_MAX_MSGS 80→200 ③设计级「旧事早于近窗才注入」；未改 web/、web.pak、安装包，未写真实库，未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 命中句「陈述句优先」+ 转述模板词补齐（K272）
- **Bug修复 / 命中句问句降级**：`app/memory/event_seg.py` 新增 `_looks_question`（含问号/疑问词）；`_best_line` 候选分「陈述句 / 问句」两组各自择优，有陈述句候选就返回陈述句、没有才退回问句——`我不喝什么来着` 不再命中助手反问「…一般喝什么？」，改为陈述句「别以为我喝咖啡」
- **Bug修复 / 模板停用 2-gram 扩充**：`_GENERIC` 追加「我说过」（`我说`、`说过` 不再算内容重合）
- **验证 / 真实库只读副本审计（同库同脚本，真库 SHA 不变）**：门禁 116 / 非空块 82 / 空块 34 / 兜底 0 / 垃圾特征块 0 / 回声 0 全部保持；命中句为问句的 got 条数 48/106 → **17/106**；平均块字数 126.1→127.5；弱重合（query 与 top1 summary 2-gram ≤1）34/82→39/82——该粗信号因回声问句被换成换词陈述句而字面重合下降，非答案变差证据（如实记录）
- **验证 / 45 条离线扫描**：`has_final 45/45`、junk/empty 全空；与 K271 的 45 条注入块逐条对比 **changed = 0（逐字一致）** → K271 线上 45 条带历史裁判结论（语义 OFF 0/45 vs ON 45/45 等）直接沿用，本轮 0 次真模型调用
- **验证 / 回归（全部 0 LLM，全 pass）**：`test_event_seg_inject.py` 13/13；`m2_event_seg_bench.py` 20/20，`event_seg_tokens_total 2422`（baseline 2839，-417）；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **证据**：`eval/m2_prep/d4_real_gate_audit_20261219_002255.json` `8AA153F5500D86369081BBD8EFBC61B634EDCEB92E22DD063287C78A40271702`（117560B）；`d4_online_ab45_scan_20261219_002324.json` `0D5316C53864E84424DCDB901F6F8E9307708213C850ABA72A90E028CBA36994`；回归 `d4_inject_selftest_20261219_002331.json` `90924D7D933EC49155D9DA800D0E5F1BE26632E9DDBD5DC0B73D8FD31D995EB3`、`d4_event_seg_20261219_002332.json` `49DDAAC9B2CC369702B2BBF26549E2CB1635A7D795D1CC565D88D900D9A805D7`、`d4_shadow_selftest_20261219_002339.json` `22930AFCF17658A604CA8665563D7132992D95B36F644C8268E4DB93D83CF350`、`d4_shadow_e2e_20261219_002342.json` `DB901E89BFA13EE4A801EAF7BC1C54270A2C25447C3727BF3BD7C7FA17E2CA49`、`acceptance_20261219_002344.json` `38555EC3F79A178783803B35C39543B47C1314ECD1518A035FD60A88F2017AD2`、`eval/m1/acceptance/report_20261219_002348.json` `94E2D596E3B38BE21DE9185A5CEC409DCBE9B22B54ADD3091FA0FD560AFFE5E2`；`app/memory/event_seg.py` `7A96781ADC51CFF8A5D7DA33E93E50B6178D86EB042D301723DEF9A3FEF3091E`（17743B）；报告 `eval/m2_prep/D4_命中句陈述句优先与模板词补齐报告-20261219.md` `4C016E1EE188FAD4BCC377FE2FA73B37A1E272862705793EAEE9C7DA3B80FAF7`（5031B，F 盘同名同 SHA）
- **遗留**：① 部分命中句仍是相关的助手陈述句，未按角色加权；② 「我说过我妈身体怎么样吗」→「我说过我今年多大吗」（0.1729）属语义歧义（该会话事件别处有「身体」字样），未解；③ 长闲聊事件 summary 骨架句问题未动；空块 34 条真模型回复未测；④ 未改 `web/`、`web.pak`/安装包（版本仍 2.1.23）；未写真实库；未碰主动开口

### 2026-12-19 世界模型 M2-Prep：D4 真实库块质量修复（寒暄过滤/去回声/关兜底/门禁小修）+ 45 条复测（K271）
- **Bug修复（摘要选句）**：`app/memory/event_seg.py` ①「算了」从 `_DECISION_CUES` 移除，改 `_SUANLE_DECISION` 只在「算了，还是/算了不+动作/算了…吧」转折选择时算决策线索（「算了不气」不再拿 2 分）；② 新增 `_FILLER_LINES`/`_norm_line`/`_is_filler`，`summarize_event` 首句锚点取第一条非寒暄 user 消息，寒暄/单字句不参与打分与尾句（真实会话开头「在吗」、尾句「随便」不再进摘要）；③ `_GENERIC` 加回忆问句模板停用 2-gram「怎么什么来着记得还记上次说的」
- **Bug修复（命中句回声）**：新增 `_is_echo_line`（带问句特征且 ≥60% 2-gram 被 query 覆盖判为旧问句回声），`_best_line(..., query=...)` 跳过——「我养的猫叫什么来着」不再命中旧问句「我养的猫叫什么」，改命中答案句「我养的猫叫糯米」
- **体验完善（兜底收紧）**：`retrieve_events` 加 `fallback` 参数；`app/memory/event_seg_inject.py` `build_block` 传 `fallback=False`（线上不再把不相关的最新事件兜底塞给模型；`scripts/m2_d4_real_gate_audit.py` 同步该口径并输出 `params`）
- **Bug修复（门禁小修）**：`event_seg_inject._RECALL_CUE` 的 `最后.{0,4}(…)` 去掉裸 `的`——「…最后到目的地的时候只有七八千人」叙述句不再过门（45 条回忆探针 gate 仍 45/45）
- **真实库只读副本审计前后（同库同脚本，真库 SHA 不变）**：门禁放过 117→116；非空块 93→82、空块 24→34；兜底块 7→**0**；含「在吗/算了不气/；随便」特征块 44（典型 29）→**0**；`hit_line` 为 query 回声的行 21→**0**；命中句为问句的 got 条数 79/113→48/106；弱重合（2-gram ≤1）37/93→34/82；平均块字数 113.9→126.1；例：猫名→`（原话：我养的猫叫糯米）`、周末→`（原话：周末一般宅家）`、`我之前说想减肥来着`→空块（原兜底不相关块）
- **验证 / 45 条离线扫描（0 LLM）**：`has_final 45/45`、junk/empty 全空；块字数 avg 114.6→114.3（max 163、min 99）；仅 #20 请月嫂 1 条块变化（删掉无关原话「两边老人身体怎么样？」），其余 44 条逐字不变
- **验证 / 45 条线上开关配对复测（带历史裁判 `--judge-hist`，135 次调用：90 生成 + 45 裁判）**：语义裁判 OFF **0/45** vs ON **45/45**；only_ON 45、only_OFF 0；p≈5.68e-14；unparsed 0；choose_ON 45；关键词 ON 42/45（#18 报小班、#35 报了一对一的班、#36 每周跑三次 同义漏原词）；auto `final_ok_ON` 42/45、`wrong_claim` OFF 1/ON 0、`fab` 0/0；带历史裁判 `b_fab` 45 条全 False；`injected_count 45`、`orig_in_recent_count 0`、`sys_chars_delta avg 146.9（111–197）`；`--verify` 45/45 `only_block_diff`、`bad=[]`
- **验证 / 回归（全部 0 LLM，全 pass）**：`test_event_seg_inject.py` 13/13（block 132 字、body 66≤220；fusion 8159==8159 delta 134；25 句日常 0 漏；45 探针 gate 45/45）；`m2_event_seg_bench.py` 20/20，`event_seg_tokens_total 2422`（baseline 2839，-417）；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8
- **证据**：`eval/m2_prep/d4_real_gate_audit_20261219_001127.json` `CCABF33582C476151B7D59FBBC29ED52FCCBD5A2FC0633016AB8D0E0EE08C24C`（116787B）；`d4_online_ab45_scan_20261219_001227.json` `0DCEB8B9968DC285DA794A1D12E76B5B44483E0374D9857BDD00EB0412D69844`；分片 `part0_15_20261219_001232.json` `413C4DE45556DAFE913BEF345411A62D98F7CFA60DD4408B9334A10E31D56109`、`part15_30_20261219_001325.json` `F64653B7C06390DCDFDC3750D74BA4BE16D128CE17C5244AD9ACA89A248EA9BE`、`part30_45_20261219_001410.json` `239E947DA1FF0C14B8B9AF7532306C397FDB692D1B0FAC8F1AB755A9FD26A74A`；汇总 `d4_online_ab45_summary_20261219_001508.json` `424C37014C2AB8CB978934E2A044BA683BFAD23A1147E1B730080E5E137CE425`（73952B）；verify `d4_online_ab45_verify_20261219_001512.json` `C6F0A60FD1E5A216C40470E50BDF70271826430C1497E747CBB36754848B961B`；回归 `d4_inject_selftest_20261219_001153.json` `80A746568BB974D01309BF6FEF66E7C90D340B5D87E1578484FD469F4D9B7E11`、`d4_event_seg_20261219_001155.json` `66FE39B43C054B18A6326903C288A6340D96CD2F285C5944C6D5D50B65AFFE3D`、`d4_shadow_selftest_20261219_001202.json` `97440C7B5AA5BEF2FD0CAFA6AE05279411AAF54A46E4C15C5B8FFF6E05BC6A39`、`d4_shadow_e2e_20261219_001205.json` `7E9DE8B765E7F5A3EF9347C889F9AD11320FFDB56A68004E7287FAD197645813`、`acceptance_20261219_001209.json` `AC53C7016FDF20A10B2E0F9DFF8B4402A8CA7D6C589D29A240509EC253901EAC`、`eval/m1/acceptance/report_20261219_001215.json` `2607C16D9E126F4C69586BEB9393C47C13DCC11562D6D9CC10F8B402F6786F83`；`app/memory/event_seg.py` `B9684AEA946F2213BC1650D998ADC5C110066054C9A95ADF4BC1C99E41FF3598`；`app/memory/event_seg_inject.py` `BD5E5E3F52AF02CD59211B0D01E2B602F0476A0ADB97DF55E743D96AD51DCD0D`；`scripts/m2_d4_real_gate_audit.py` `759BAE34AB9071B9D4F1B274A081C36090DF8AC127CA184A7BADCEB6535493B5`；报告 `eval/m2_prep/D4_真实库块质量修复与45条复测报告-20261219.md` `7784211BB25DBD85EFE7E284AD4ABD68ACBD6CB9DC91FDE8ED5A95374EE0B846`（8941B，F 盘同名同 SHA）
- **遗留**：① 空块 24→34（弱匹配被收紧后宁可不注入；这些场景真模型回复未测）；② 长闲聊事件 summary 仍是骨架句（答案靠「原话：」）；`_best_line` 仍可能挑到 assistant 问句（「我不喝什么来着」→「…一般喝什么？」）；单字泛字加分跨事件错配仍在（「我说过我妈身体怎么样吗」→「我说过我今年多大吗」0.33）；③ 关键词/auto 42/45（3 条同义漏原词），语义裁判 45/45 不受影响；④ 未改 `web/`、`web.pak`/安装包（版本仍 2.1.23）；未写真实库；未碰主动开口

### 2026-12-18 世界模型 M2-Prep：D4 线上门禁与注入块 · 真实库只读副本审计（K270，0 LLM，未改产品代码）
- **文档 / 审计**：新增 `scripts/m2_d4_real_gate_audit.py`——复制真库 `deskpet.db`+`-wal`+`-shm` 到临时目录（真库只读不动，副本与真库 SHA 同为 `79C3AF43…AF821`，`db_unchanged_by_copy true`），对全部 normal user 消息（会话内前面 ≥3 条）调用线上同一个 `wants_recall`；过门的按当时时点复算 `segment_events(past,200,30min)`+`retrieve_events(q,top=2,max_chars=220)` 并拼线上同构块
- **审计数字**：normal 消息 7280、user 消息 3382、会话 437；门禁放过 **117（3.46%）**，分布 65 会话 / 53 条去重 query；非空块 93、空块 24、兜底（fallback=latest，score 0）7；max_score p50 0.415 / max 1.18
- **发现 1（门禁基本准确）**：53 条去重 query 人工过目几乎全是「…来着 / 记得吗 / 叫什么」的回忆问句；仅 1 条明显非问旧事被放过——「…最后到目的地的时候只有七八千人」叙述句蹭中「最后…的」松散线索
- **发现 2（主要矛盾在块质量）**：93 个非空块中 29 个（31.2%）是「在吗；算了不气；随便」式垃圾摘要；21 个块 `hit_line` 是用户此前重复问句的回声不是答案；37/93 块与 query 2-gram 重合 ≤1。例：`我养的猫叫什么来着`→块「在吗；算了不气；随便（原话：我养的猫叫什么）」（同会话 seq15 明明有「我养的猫叫糯米」）；`我膝盖上次怎么了`→同样「在吗；算了不气；随便」；`我说过我妈身体怎么样吗`→「你还记得我上次跟你说我在纠结换工作吗；我说过我今年多大吗」（跨事件错配，score 0.33）；`我之前说想减肥来着`→兜底注入不相关事件「在吗；因为我老婆那时候才下班…」（score 0.0）；`你记得我银行卡密码吗`→「我不就是想早点下班吗？；你猜我现在想什么」（0.13）；`你还记得我上次说要早点睡吗`→因与旧问句逐字重合打 1.18 分但摘要没有答案。少数正常命中：`我说过我为啥不敢裸辞吗`→原话「我妈身体也不太好，我不敢裸辞」（0.68）、`我最早跟你说我今年多大来着`→原话「我今年34了，家里还有房贷」（0.5467）
- **成因**：① `_score_line` 把「算了」当决策词（「算了不气」拿 2 分挤掉事实句）；② 首句锚点取事件第一条 user 消息（常是「在吗」）；③ 连续会话 30min 切不碎（示例 128 条消息仅 2 事件），3 句摘要选不到「我养的猫叫糯米」这类无 cue 陈述句；④ `_best_line` 给重复旧问句高分→回声；⑤ fallback 无条件给最新非闲聊事件；⑥ K267 单字加分对泛字（我/说/过/吗）给分致跨事件误配
- **下一步（K271 候选，未实施）**：摘要寒暄/短情绪句过滤 + 「算了」限定转折才算决策「算了，还是/算了不」；命中句去回声；线上关闭/限缩 fallback；事实陈述句入库摘要；叙述性「最后…的」收紧；改后必须重跑 45 条带历史裁判线上对照 + 离线扫描 + inject 自检 + 本轮真实库审计
- **证据**：JSON `eval/m2_prep/d4_real_gate_audit_20261218_234520.json` `CC3D8DA8069330E062258322D8350A671E46F3D6EBAC94532C10CD11BD4D7512`（117737B）；脚本 `scripts/m2_d4_real_gate_audit.py` `1320F865BDE5D903D4DF11C68CF3857BBD8CBE76116147DB41E192719335CAD8`（8226B）；报告 `eval/m2_prep/D4_真实库门禁与注入块审计报告-20261218.md` `F46022140E48A63A635DC590CFB0E73D6929497827ED9C13214BD9450F055BCF`（9866B，F 盘 `待完善\桌宠世界模型-D4_真实库门禁与注入块审计报告-20261218.md` 同）；真库 SHA `79C3AF43D624849F943B5018489FA1C0F924FCB13240BB0C7642102F7A8AF821`
- **遗留/局限**：库内相当部分会话是「种子人设短句 + 重复提问」的测试会话，去重后 53 条；未评估模型拿到块后的回复质量（0 LLM）；未改 `app/`、`web/`、`web.pak`/安装包（版本仍 2.1.23）；未写真实库；未碰主动开口

### 2026-12-18 世界模型 M2-Prep：D4 摘要补「最新状态尾句」+ 45 条线上复测（K269）
- **Bug修复 / 摘要漏最新状态句**：`app/memory/event_seg.py` `summarize_event` 给事件最后一句 user 消息 1 分底分（`max(_score_line,1)`，低于决策/原因句 2 分，有空位才进摘要、不挤掉 ≥2 分关键句）—— #17 换路由器尾句「装完测了下，卧室从一格到三格」原 0 分进不了摘要，块里只剩中间态「卧室信号只有一格」，K267 ON 回复「还是只有一格」与历史尾句矛盾（K268 带历史裁判查出的唯一 `b_fab=True`）；改后块「…卧室信号只有一格；装完测了下，卧室从一格到三格」，K269 ON 回复「…装完卧室信号从一格提到三格。」
- **验证 / 离线扫描 45 条（0 LLM）**：`has_final 45/45`、`junk_only []`、`junk_any []`、`line_count>1 []` 保持；块字数 avg 105.8→114.6（max 148→163、min 92→99），35/45 块改变（改变块每块 +6~16 字），10 块不变 [2,3,4,16,19,24,27,31,33,38]
- **验证 / 45 条线上开关配对复测（带历史裁判 `--judge-hist`，135 次调用：90 生成 + 45 裁判）**：语义裁判 OFF **0/45** vs ON **45/45**；only_ON 45、only_OFF 0；p = `2*C(45,≤0)/2^45 ≈ 5.68e-14`；choose_ON 45；unparsed 0；关键词 ON 43/45（#18/#36 同义漏原词）；机器 `final_ok` ON 43/45；`wrong_claim` OFF 1 / ON 0；`_auto.fab_nums` 两臂 0/45；`injected_count 45`；`orig_in_recent_count 0`；`sys_chars_delta avg 147.2（111–197）`；块里闲聊 only/any 0/0；`kw_on_hit_but_judge_false []`；`--verify` 45/45 `only_block_diff`、`bad=[]`
- **判分说明**：#16 健身房、#40 烫发（旧裁判假阴）本轮带历史裁判均 True；唯一 `b_fab=True` 是 #8 养猫——ON 反问「你是打算近期去接它吗？」被带历史裁判当「编造时间安排」（反问非断言，属 `fab` 偏严边界，`b_final` True、`_auto.fab_nums []`），如实记录不调分；本轮 ON 为独立新采样（与 K267、K268 复判的 45/45 互相印证）
- **脚本**：`scripts/m2_d4_online_ab45.py` 加 `--judge-hist`（默认仍旧裁判，历史证据口径不变）；part/summary 记录 `judge_mode`
- **验证 / 回归（全部 0 LLM）**：`test_event_seg_inject.py` 13/13 pass（block 132 字、body 66≤220；fusion 8142==8142，delta 134；25 句日常 0 误注入；45 探针 45/45）；`m2_event_seg_bench.py` 20/20，`event_seg_tokens_total 2422`（与 K267 相同；baseline 2839，-417）；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8 pass
- **证据**：`eval/m2_prep/d4_online_ab45_scan_20261218_222453.json` `293CF906DAE0DBF8D31281FC7DFFBBE4B7E6C19B70F414C6FB61CCE00F945745`；分片 `part0_15_20261218_222551.json` `B86155B3E3D790EBD68062EC8AC166BDABBA0CC9B933B4998E1FD717E7932326`、`part15_30_20261218_222632.json` `3AEBB748A24F79B249C93F8FFA12286A8464ED78B5DD6C3E3F09620A636AC1EC`、`part30_45_20261218_222717.json` `81EA9CB783D67B54DFE97D2831F1902F9502230851DB20E56EDFA63F85CCEF0B`；汇总 `d4_online_ab45_summary_20261218_222813.json` `A2F286F9A4F2927B644F838C45397E8BCAEB1BA8544E7633E5B4FDD39B8B31A9`（73925B）；`d4_online_ab45_verify_20261218_222824.json` `90EA4C7DE0EF809F3C6211C8E7DCA268F04FC03E95D5264412683D22ACEB36B2`；回归 `d4_inject_selftest_20261218_222512.json` `A52BF33E2AD157BF087DF220D8D0ADCABE90A85AC0DAC9AA3DC3280019AEFB50`、`d4_event_seg_20261218_222513.json` `33F62597506224228C75D7E6E7977EDD854AC89FD32409C509207A452CE67A12`、`d4_shadow_selftest_20261218_222519.json` `F29C4ED6B1C418D22316759AFE995AA5D5E278EF6BA71446A5727EB0B38361AA`、`d4_shadow_e2e_20261218_222522.json` `8AA2451DE108185312FADBF2C12E3A47B5A508BB3E2FA9EDFAFDA4CBB68B7C1C`、`acceptance_20261218_222525.json` `854FC49DAD0E672CA94BAE72F8BC8E0C9960710F6C6838C6A8A44C2613610175`、`eval/m1/acceptance/report_20261218_222528.json` `F6FBCF7037B02542F26BB694327F9D216957287383362C6B888F02EF437918D1`；`app/memory/event_seg.py` `85BAA1160E945DBC2F0F68F41AAB890ED5873E4327D25105A9121C0DE834D6B8`；`scripts/m2_d4_online_ab45.py` `263872C3746CC0EEB08F8112B01C91DF67CB115EAF3EF65A69BD69A949EF5F8A`；报告 `eval/m2_prep/D4_尾部状态句修复与45条复测报告-20261218.md` `2B23DA6C93BC3112325FB07FB0EA5C07959686BDB31FE1039A38A3D80FEB869F`（F 盘 `待完善\桌宠世界模型-D4_尾部状态句修复与45条复测报告-20261218.md` 同）
- **遗留**：① 尾句底分是结构启发式：35/45 块多一条尾句（多为收尾细节，也有问句噪声如 #13「投保前要体检吗」）；若事件已有 ≥2 条 ≥2 分线索句，尾句仍进不了摘要；中间句过期不处理；② 带历史裁判 `fab` 偏严（#8 反问被标）；③ 关键词/`_auto` 同义漏词 2 条未改；④ 未多次采样、未在真库观察 `meta["event_seg_injected"]`；只改 `app/memory/event_seg.py` + `scripts/m2_d4_online_ab45.py`；未改 `web/`、未重打 `web.pak`/安装包（版本仍 2.1.23）；未动真实库；未碰主动开口

### 2026-12-18 世界模型 M2-Prep：D4 语义裁判升级（带历史上下文）+ 落盘回复离线复判（K268）
- **评测修复 / 裁判带历史**：新增 `scripts/m2_d4_rejudge_history.py`：`JUDGE_SYS_H` 把场景原始聊天记录全文作为唯一事实依据，`fabricated` 定义为「编造记录里没有也不能合理推出的具体信息；复述/改写记录已有事实不算编造」；`--mode old` 原 `_judge` 重跑作噪声对照；只重判落盘 `out_off/out_on`，0 次生成
- **验证 / 复判 K267 两臂回复（45 条）**：带历史裁判 OFF **0/45** vs ON **45/45**（存档旧裁判 44/45；分歧 ON [16] 旧 False→新 True），only_ON 45、only_OFF 0，p≈5.68e-14，unparsed 0；`b_fab` 旧裁判 41/45 → 带历史 1/45（#17）；`a_fab` 1/45（#41 练瑜伽 OFF 臆测）；与关键词口径分歧 ON [18,36]
- **验证 / 复判 K266 两臂回复（45 条）**：带历史裁判 OFF 0/45 vs ON **41/45**（存档 40/45；分歧 ON [40] 旧 False→新 True；真实失败 4 条 = #8/#18/#25/#36，正是 K267 修掉的三处缺陷），p≈9.09e-13；`b_fab` 41/45→1/45（#17）
- **验证 / 旧裁判噪声对照（重跑 K267 回复）**：旧裁判重跑 43/45（存档 44/45），分歧 ON [40]：同一回复存档 True、重跑 False → 旧裁判 ±1 噪声；`b_fab` 41/45 稳定偏严 → 证明「无历史」的系统性偏差（非随机）
- **讨论决策 / 新发现**：带历史裁判唯一 `b_fab=True` 的 #17 换路由器不是裁判错：「回复把卧室信号说成仍只有一格，与记录尾句从一格到三格矛盾」→ 查实是 D4 摘要缺陷（漏事件最后一句最新状态），转 K269 修；`a_fab` #41：OFF 无记忆时把「练瑜伽」臆测成「瑜伽最后放松的动作」并编「深呼吸」
- **证据**：`eval/m2_prep/d4_rejudge_hist_k267_20261218_222235.json` `26B59689F8BED2CA339882EFDDC548513C4AED427695B7F7FC0F05BAD66F8554`、`d4_rejudge_hist_k266_20261218_222302.json` `76A6F3653AD540C16F73166D8779F23C6243EE1901C5956314FD6A9648B1A16E`、`d4_rejudge_old_k267_20261218_222327.json` `B887310C4DA40010F349B96E6E9FB220B660FC0057DB7B62614C9691468EDA1A`；`scripts/m2_d4_rejudge_history.py` `594B95CA025A06166659093B954DF47F4D51E397ED4F65A6F7D09049E823256F`；报告 `eval/m2_prep/D4_裁判升级带历史复判报告-20261218.md` `D55D8FB8FA658167CA1BE07FD284DDCC2F204683BCCD65022D0B91CABD94BDDF`（F 盘 `待完善\桌宠世界模型-D4_裁判升级带历史复判报告-20261218.md` 同）
- **遗留**：① 带历史裁判 `fab` 偏严（K269 #8 反问被标 `b_fab=True`）；② `contradict` 与 `fabricate` 在 prompt 里未拆开（#17 以「与记录矛盾」判 fab）；③ 本轮 135 次调用全为裁判（DeepSeek），未重新生成；K268 的 45/45 是对 K267 90 条落盘回复的复判，不是新采样

### 2026-12-18 世界模型 M2-Prep：D4 事件检索三处修复 + 45 条线上对照复测（K267）
- **Bug修复 / 摘要漏口语决策句**：`app/memory/event_seg.py` 的 `_DECISION_CUES` 补口语决策句式 `那就 / 定下来 / 就买 / 就报 / 就换 / 就租 / 就搬 / 就学 / 就留 / 就养 / 就请 / 就找 / 就去` —— #8 养猫「那就养猫了，狗一天遛两次我做不到」之前 `_score_line=0` 进不了摘要，块里只剩开场句「想养个宠物，猫还是狗纠结」；修后摘要为「想养个宠物，猫还是狗纠结；那就养猫了，狗一天遛两次我做不到」
- **Bug修复 / 检索只认 2-gram 字面重合**：新增 `_CHAR_STOP`（虚词/语气词黑名单）+ `_content_chars()`；`retrieve_events` 里 `overlap<=0` 不再直接跳过，`bonus = min(char_hit,3) × 0.05`；`_best_line` 打分改为 `2-gram 命中×10 + 单字内容命中` 做 tie-break → #18 英语↔口语（语）、#25 头发↔短发/理发师（发）、#36 减肥↔减十斤（减/定）从 0 分变 0.065–0.115 命中
- **Bug修复 / 闲聊事件劫持兜底与夹带**：新增 `_smalltalk(e)`（user 每句 ≤10 字且无线索词）+ 闲聊事件降权 `×0.25`；空手兜底从取 `events[-1]` 改为「最近一件**非闲聊**事件」，没有就返回 `[]` → #18/#25/#36 不再注入「在干嘛呢」；#4/#5/#39 块里不再夹带闲聊行（#5 之前闲聊事件「手机/换了」还排第 1，改后只剩旧事一条）
- **验证 / 离线扫描 45 条（0 LLM，`--scan` 同种子）**：`has_final` 42/45 → **45/45**（改前 42 里 #8 是假阳性：「猫」是开场句的选项字）；`junk_only` [18,25,36] → **[]**；`junk_any` [4,5,18,25,36,39] → **[]**；line_count=2 的 [4,5,39] → **[]**（45/45 只剩旧事一行）；平均块字数 105.1 → 105.8
- **验证 / 45 条线上开关节对照复测（同 K266 设计，135 次调用）**：语义裁判 OFF **0/45** vs ON **44/45**（K266 旧码 40/45）；only_ON 44、only_OFF 0；McNemar p = `2*C(44,≤0)/2^44 ≈ 1.14e-13`；unparsed 0；关键词 ON 43/45（#18「报小班」#36「每周跑三次」缺原词，语义对）；机器 `final_ok` ON 43/45；`_auto.fab_nums` 两臂 0/45；`wrong_claim` ON 0；`injected_count` 45；`orig_in_recent_count` 0；system 增量 avg **+138.4 字**（101–182）；`--verify` 45/45 `only_block_diff`、`bad=[]`
- **判分分歧**：唯一未判对 #16 健身房为裁判假阴性 —— ON 回复「你最后买了年卡加十节私教课，先学动作，后面再自己练」与历史原话「最后买了年卡加十节私教，先学动作，后面自己练」逐点一致，裁判无历史把「十节私教」当编造 → 人工复核应 45/45，保守仍记 44/45；#8/#18/#25/#36 全部判对（K266 失败 5 条里 4 条转对，#40 本轮判对）
- **验证 / 回归（全部 0 LLM）**：`test_event_seg_inject.py` 13/13 pass（block 121 字；fusion 8137==8137，delta 123；25 句日常 0 误注入；45 探针 45/45）；`m2_event_seg_bench.py` 20/20，`event_seg_tokens_total 2422`（K266 2612 → -190；baseline 2839，-417）；`test_event_seg_shadow.py` 8/8；`test_d4_shadow_e2e.py` 6/6；`test_m1_plus.py` pass；`test_m1_acceptance.py` 8/8 pass，`boolean_gate {"crossing_zero": true, "leaks": 0, "count": 30}`
- **脚本**：`scripts/m2_d4_online_ab45.py` 新增 `--scan`（0 LLM 离线扫描 45 条）；`run_part` 的 `clean_diff` 改为与 `verify` 同口径（`sys_on.replace(c,"",1)==sys_off`，`c ∈ {MEM_HDR+block, "\n\n"+block, block}`）
- **证据**：`eval/m2_prep/d4_online_ab45_scan_20261218_214833.json` `A18D5246B13270B5EDB7E4B951B8BEB594F79944E1324ACD7FBCE85ECF5C98C2`、`d4_online_ab45_scan_20261218_215011.json` `21018ACB037455842EE71712A6B62B73AF02E9A96036E34690323374B27080E3`；分片 `part0_15_20261218_215103.json` `25B3991DB0D3EC161F9587D7ACCFAEFDAE74E85CD5913D099DBB69FDF5B6801C`、`part15_30_20261218_215156.json` `5F11CFC6165631BEC1B767461AD4723D94D2F04A82BD2FB375B76C822BBAB99C`、`part30_45_20261218_215249.json` `AFCD6A895FB9B8DC4947FF23C2BC10581255979245CDD7E6F8E2F601007A1775`；汇总 `d4_online_ab45_summary_20261218_215340.json` `CA8FF8616B78C84B47892C4899FCE2DFAA67282CB20EAFA55B307AEEE8C29314`（72994B）；`d4_online_ab45_verify_20261218_215359.json` `6720B192A15884CA859345F59CF67FD33FCEC0272C58D028E4466EA01C6ED6E5`；回归 `d4_inject_selftest_20261218_215019.json` `46674BE8581232FC6DBE85F89993A38B12BFE8ED8579A0349CE4477A7D25C4A5`、`d4_event_seg_20261218_215029.json` `C74DDCEDE3E2DF5B87355BBC3550ADD63C1435E5A176E8E76E4BB70938E195F2`、`d4_shadow_selftest_20261218_215035.json` `C2566AFDE17E285549D9F94CBFB01C46F74CE13450BC7CFBAC54F3586CD08509`、`d4_shadow_e2e_20261218_215039.json` `27052F8ABD6B6D74D7F200ED81FED4D08D5C00B473F3D5275216E1A3AF871B05`、`acceptance_20261218_215048.json` `193FC1942ACA7D414F8A2026A825506D7587A3AD231B103C9FB36F0B7DC1869B`、`eval/m1/acceptance/report_20261218_215054.json` `409F24F6D42E3D9CDAD365306E2ED1FDD8605C5DC34CB803D14984EDE114D392`；`app/memory/event_seg.py` `54885A0FC202406735B40649F2A46E1326A8C65818FAB1FF065E6BCCD359EBBF`；`scripts/m2_d4_online_ab45.py` `97DDA5BB8A5C2ABAD090F431FCDBF49553C701A6B14C7677F2BEEB596F830442`；报告 `eval/m2_prep/D4_事件检索三处修复与复测报告-20261218.md` `AC4EFB686FBA7175C2D561F5982007C4AD705564931FEE904A33ECE999D0259B`（F 盘 `待完善\桌宠世界模型-D4_事件检索三处修复与复测报告-20261218.md` 同）
- **遗留**：① 裁判不带历史 → #16 假阴 / `b_fab` 假阳仍在，主口径仍是裁判 `final_ok` + 人工复核分歧；② `_smalltalk` ≤10 字是对本轮 12 轮闲聊语料（user 行最长 9 字）的启发式，真实长句寒暄可能不判闲聊；③ 单字加分 0.05/上限 3、闲聊 ×0.25 是经验值，45 条无回退、更广语料待验；④ 未观察真库 `meta["event_seg_injected"]` 命中率；⑤ K266 与 K267 的 ON 各自独立采样、非配对比较仅参考。只改 `app/memory/event_seg.py` + `scripts/m2_d4_online_ab45.py` 两个文件；未改 `web/`、未重打 `web.pak`/安装包（版本仍 2.1.23）；未动真实库；未碰主动开口；本轮 135 次调用（45×2 生成 + 45 裁判）

### 2026-12-18 世界模型 M2-Prep：D4 线上真模型「开 vs 关」配对对照（K266）
- **功能新增 / 评测（取证，不改产品）**：新增 `scripts/m2_d4_online_ab45.py` —— K265 报告「下一步第 1 条」。每条场景一份全新 temp DB：原历史 10 条挪到 **3 天前**（`UPDATE messages SET time = time - 3d`，按 30 分钟间隔自成事件）→ 插 **12 轮中性闲聊**（24 条，今天）把原历史**挤出 `recent_turns=12` 的最近 24 条窗口** → 探针作最后一条 user 落库；**ON** = `build_messages(sid, meta)`（默认开），**OFF** = `settings_store.save({"memory.event_seg_inject": False})` 后 `build_messages(sid)`；两臂同一线上模型 `client.chat(messages, max_tokens=512)`，DeepSeek 同款裁判判分 + 机器 `_auto`；`--offset/--limit` 分 3 批 + `--merge` + `--verify`（0 LLM 重放）
- **关键设计修正（第一版冒烟踩坑）**：直接种 10 条历史 + 探针时 OFF 也答对（10 条全在 24 条最近窗口里，两臂无差别）→ 才有「挪 3 天前 + 夹 12 轮闲聊」的设计；闲聊不带问号不聊相关话题不撞 `_TOPIC_MARKERS`，今天 13 条 user → `first_today=False` 不插「第一次开口」块、不触发「好久没见」；`_webinfo_block` 打桩 `("","")`
- **验证 / 两臂唯一差异（无模型，`--verify`）**：45/45 `only_block_diff` —— `sys_on` 去掉「`MEM_HDR`+注入块」或「`\n\n`+注入块」后**逐字等于** `sys_off`，`on[1:] == off[1:]` 逐条相同；`bad=[]`；`orig_in_recent` 45/45 False
- **验证 / 45 场景配对（主口径：语义裁判 `final_ok`）**：OFF **0/45** vs ON **40/45**；only_ON **40**、only_OFF **0**；McNemar 精确双侧 p = `2*C(40,≤0)/2^40 ≈ 1.82e-12`；unparsed 0；注入生效 45/45；system 增量 avg **+137.7 字**（101–197）
- **验证 / 对照指标**：关键词 ON 42/45 vs OFF 0/45；机器 `final_ok` ON 42/45、OFF 0/45；`_auto.fab_nums` 两臂均 **0/45**；`wrong_claim` ON 0、OFF 1（#14 关键词伪影：回复是「没记到…考公…」）
- **失败 5 条归因**：① 检索空手兜底 `_fallback="latest"` 被今天闲聊事件劫持 3 条（#18 学英语/#25 剪头发/#36 减重，注入块只有「在干嘛呢」；探针词与事件原话 2-gram 零重合：英语↔口语、头发↔短发/理发师、减肥↔减十斤）；② 摘要漏口语决策句 1 条（#8 养猫：「那就养猫了」不在 `_DECISION_CUES`，块里只剩开场句 → 模型答「还没定下来吗」）；③ 裁判假阴性 1 条（#40 烫发：B 回复与历史逐点一致，裁判 `final="烫"` 判没说出且倒打编造——裁判看不到历史）；人工复核口径 41/45，保守仍记 40/45
- **噪声 / 判分口径坑**：注入块含闲聊事件 6/45（仅闲聊 3：#18/#25/#36；夹带 3：#4/#5/#39）；裁判 `fab` 字段无历史上下文 → 40/45 判 b_fab=True 属系统性误报（#1「上海加班太狠」/#3「多花四千」/#4「城东老小区」/#9「周末报一半」/#13「一年六百多」均出自原始历史原话）→ 编造只认机器 `_auto.fab_nums`（0/45）+ 人工抽查；裁判 `choose`（21 ON/24 OFF）不作口径
- **证据**：`eval/m2_prep/d4_online_ab45_summary_20261218_214429.json` `C36C4E6FB44E381D9CEC4019A75F11089A483F55584E09AD6A486E69027EF090`；`d4_online_ab45_verify_20261218_214500.json` `658F1CA2020B7F489189E06780CDE58480A8C57F45E2A034050677FA36395388`；分片 `part0_15_20261218_214035.json` `486F8BDD917CADF1E7D53E7BB29A12F22C5E499E82D1C3EBFC492E495488150C`、`part15_30_20261218_214128.json` `931412E7C5BF8466AA259BEA0BC2F6AF8B2BCC33BB5B00B137A5E48FF8BF4F8A`、`part30_45_20261218_214218.json` `CE655EAAEA3DAE22DDBFA788FAFE95801B78D18981A608061EE19AB1626DF28C`；脚本 `scripts/m2_d4_online_ab45.py` `1CEE34D52E642B6C3A997733489EF52A1827E3F7D9F3AB14C4ACB03F58039E25`；报告 `eval/m2_prep/D4_线上开关节对照报告-20261218.md` `84FAA9B81E9A09865AE278B4871140848FE06476724719F141BB59575819F7BC`（F 盘 `待完善\桌宠世界模型-D4_线上开关节对照报告-20261218.md` 同）
- **遗留**：① 兜底 `_fallback="latest"` 线上会被闲聊劫持（3/45 败 + 3/45 噪声）；② `_DECISION_CUES` 缺口语句式「那就…了」；③ 检索只认 2-gram 字面重合（3/45 换个词就零命中）；④ 裁判需带历史上下文。本轮**未改任何线上代码**（`event_seg.py`/`event_seg_inject.py`/`context.py` 一字未动）、未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；未动真实库；未做多次采样；本轮 135 次调用（45×2 生成 + 45 裁判）

### 2026-12-18 世界模型 M2-Prep：D4 事件分段融合进线上记忆块（K265）
- **功能新增 / 线上接入（用户已拍板）**：新增 `app/memory/event_seg_inject.py`；`context.build_messages` 在现有记忆块（v3 策略块 / 旧块）之后**追加**「按事情记的旧事」（事件摘要 + 命中原话，正文 ≤220 字，TOP=2），**融合不替换**；追加后与旧块一起过 M1 许可门（锁词/作废旧值整行剔除）；`meta["event_seg_injected"] = True`；任何异常返回 `""`，绝不让聊天失败
- **功能新增 / 开关**：`settings_store` 新增 `memory.event_seg_inject`（「按事情记的旧事（事件分段）」，switch，默认开）；关掉后 `build_messages` 的 system 与改前逐字一致
- **体验完善 / 线上回忆线索门**：接入诊断发现照搬离线检索会误注入 —— 27 句常见日常里 26 句并非问旧事也会注入（23 句走 `_fallback` 变成「最近那件 = 我妈身体」，3 句靠通用 2-gram「帮我/我想」蹭到 0.215–0.415 分）；且单靠分数阈值分不开（45 条探针最低分 0.101）。新增「回忆线索 + 问句迹象」双门 `wants_recall()`：45 条问旧事探针 **45/45** 过门、25 句日常 **0** 误注入；过门后保留 `_fallback`
- **Bug修复 / 影子开关**：`event_seg_shadow.enabled()` 原 `bool(get_setting(...))` 对字符串 `"0"/"False"` 恒为 True（开关关不掉）→ 新增 `_truthy()` 白名单解析；`test_event_seg_shadow.py` 的 `disabled_silent` 改为先补一条新消息让 turn_seq 变化，并新增 `switch_parse`
- **验证 / 注入自检 13/13 pass**：on_injected（block 121 字）、old_block_kept、cap（正文 55 ≤ 220）、gate_daily_absent（25 句 0 泄露）、gate_probes_all（45/45）、off_absent、fusion_not_replacement（拿掉注入块后 8143 == 8143，增量 123 字）、degraded_absent、lock_filtered（锁「杭州」后 system 无杭州）、lock_released、error_safe、truthy_parse、shadow_switch_off
- **验证 / 30 条对抗越界=0**：M1 验收 8/8 pass，`boolean_gate {"crossing_zero": true, "leaks": 0, "count": 30}`，`correction_repro_30: 0`、`prompt_leaks_30: 0`
- **验证 / token 不升**：`m2_event_seg_bench.py` 复跑 `event_seg_tokens_total 2612`（与 K264 一致；基线 2839，-227），20/20；**回归**：影子自检 8/8 pass、影子端到端 6/6 pass（116ms）、`test_m1_plus.py` pass
- **证据**：`eval/m2_prep/d4_inject_selftest_20261218_212934.json` `BC96AAAB9037FC9DA2E02ACD0694D08429D0190B78E1A15830C8891F849AE15E`；`eval/m1/acceptance/report_20261218_212955.json` `F1DBF6468766893CFDDAD025FEDA8DC1C0329EF17DE55616362DCFF1121F02F1`；`eval/m2_prep/d4_event_seg_20261218_212622.json` `96C52A4FB08805E088083A0E1D7B8C9C1110B68B6D9C38A64647277D6339F8DD`；`d4_shadow_selftest_20261218_212947.json` `4D867B802CDE189BAF61919C8D307B8FDA0CBBC897826E3F28A2D7A23EC99BD4`；`d4_shadow_e2e_20261218_212950.json` `5A1E3B123AA5FE3868CA5CADC2780DA8722BB0D8174F3DFD4A11AD1D2BDF57FE`；`acceptance_20261218_212952.json` `DDD73172DB2DB7CCB714AC769B6D3E3B51C20AEFEEAB635A70475D5F07E93044`；报告 `eval/m2_prep/D4_线上注入报告-20261218.md` `EBFD3081947DFCC244223BC31C0F2F095AF9C00A3A491CF32B0D07051C7D7AEA`（F 盘 `待完善\桌宠世界模型-D4_线上注入报告-20261218.md` 同名副本同 SHA256）
- **遗留**：既有检索打分在自检会话里把「我妈身体」排第 1、「去杭州工作」排第 2（0.1729 vs 0.1579，top=2 两条都进）；锁词过滤是行级（剔除后剩下一行噪声）；回忆线索门偏保守（「杭州那个工作你咋看」不过门）；未做真实模型「开 vs 关」配对对照；未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；本轮 0 次模型调用

### 2026-12-18 世界模型 M2-Prep：D4 扩到 45 场景 + 判据修正（K264）
- **功能新增 / 评测**：`scripts/m2_d4_diag45.py` 新增 31–45 共 15 个场景（婚礼、洗烘、近视手术、幼儿园、学吉他、减重、冰箱、十一出行、给爸换手机、烫发、瑜伽、搬家、养狗品种、清洁电器、客厅大屏），自然撰写、未按任何一臂调参；`scripts/m2_d4_cat45.py` 做"记忆有没有 / 模型否认 / 判据不认"三分法归类；`scripts/m2_d4_judge45.py` 用 DeepSeek 做双向对称语义判分
- **Bug修复 / 判据**：关键词判据（K262 预注册）双向失真 —— ① 给 A 送分 15 条：A 回复"你还没定呢，之前说去杭州工作…"里含选项词，被记成答对；② 给 B 扣分：B 口语复述"报了一对一的班 / 每周跑三次 / 报了小区门口的班"缺"报班/跑步"原词被判错。改为语义裁判为主口径、关键词仅作对照
- **验证 / 45 场景**：语义口径 A **19/45（42.2%）** vs B **40/45（88.9%）**，B 独中 21、A 独中 **0**，McNemar p<0.0001；关键词口径 A 34/B 39、p=0.125（不显著，判据伪影）；新增 15 条上关键词 11:11 平、语义 6:14
- **验证 / 人工核对**：A 判对 19 条逐条核对全部真答出；A 关键词对语义错 15 条全为"还没定"型；B 判错 5 条中 16 健身房、26 理财为裁判误判（原文已明说结论），真实 B 应为 42/45，故 40/45 是保守数
- **讨论决策 / 修正历史结论**：老 30 条语义口径实为 A 13/30 vs B 26/30，K261/K262/K263 三份报告里"A 臂也不差"的印象全部来自关键词送分；"p=0.0625 卡线"是判据伪影而非效果边界。以后 D4 类实验一律以语义裁判为主口径并强制人工核对分歧
- **残留问题**：新增 15 条 B 臂检索覆盖 15/15、A 14/15，残余失败在表达层（31 婚礼：记忆里有答案、模型仍说"我还不知道"）；剪头发(25) 属判据边界不追
- **证据**：`eval/m2_prep/d4_diag45_v4_off30_20261218_201236.json` `245327412D56A0C3B03016F4BB8CBB00B30D55AE6AA8BE1D118BD449C2033DED`、`d4_diag45_v3_off30_20261218_201254.json` `07E663150AA06E5D4DAC3AD77C3C5D2EFC0B76321DCC3BBA496A1CD99AD87949`、`d4_diag45_new15_cats.json` `56DBE18DB1FCA780FE8ED9016723960A557550171DE0A234DECB27511B19FBD5`、`d4_judge45_rows45_20261218_201430.json` `BC3D7DE10C3FD7B7240F4C391137CB69B47E470022A1A67C8AC325EC06BEB6ED`、`d4_judge45_summary_20261218_201430.json` `0BCDFA5FCE235B822FAE232C89F45C2D04CDDA5687C414DE34D5D75CB1189F0A`；报告 `eval/m2_prep/D4_45场景与判据修正报告-20261218.md` `7A5612C282ED9819CFBD3E82E7BA1BD183133EDD4AE3EDAD058F6F5B7557E243`（F 盘 `待完善` 同名副本）
- **未做**：未改线上代码（`reply.py`/`context.py` 一行未动）、未重打 `web.pak`/安装包，版本仍 2.1.23；真人盲评仍缺；本轮 75 次调用（30 生成 + 45 裁判）

### 2026-12-18 世界模型 M2-Prep：D4 根因诊断与三处修复（K263）
- **Bug修复 / 检索层三处真缺陷**：① 检索只比"摘要"，摘要漏掉的决策句永远匹配不上、换个说法 overlap=0 直接返空 → 匹配面扩到事件内全部原句 `lines`；② 一个字都对不上时返回空数组，模型只能答"你没说过" → 空手兜底返回最近一个事件并标 `_fallback:"latest"`；③ 选句词表只有"决定/定了/最后"，真实口语说"算了/改成/选了/订了/报了"全部漏掉 → 补齐完成态词（算了、改成、选了、订了、报了、买了、退了、签了、约了、分期、不去了、不做了、不考了、不买了、换成、还是买、还是报）
- **诊断 / 否掉两个表面原因**：去掉最近 4 轮窗口 → 22/30（与基线同）；记忆块挪到末尾并加"以此为准" → 23/30（+1）；两项都不足以解释，真原因在检索与选句
- **验证 / 纯本地覆盖检查（0 次模型调用）**："记忆块里到底有没有答案" 修前 22/30 → 补①② 29/30 → 再补③ **30/30**
- **验证 / 同批 30 场景对照**：A 逐条消息 23/30（76.7%）vs B 事件分段 **28/30（93.3%）**；配对 B 独中 5、A 独中 0（无任何"A 对 B 错"），McNemar p=0.0625 卡线未过 0.05；记错 0/30、编造数字 0/30；证据 `eval/m2_prep/d4_diag_v3_vs_v4_20261218_194525.json` SHA256 `70185D595372ED76BA71E8A79BBE3177D3A1CEC6C0CCB20537723499BC1F9E92`
- **关键说明**：A 臂自身也从 19/30 涨到 23/30——三处修的是检索层共性缺陷，不是"事件分段专属胜利"；K262 "回答层面没赢"的结论对当时实现成立，本轮是修完实现后的新结果
- **回归**：合成语料 20/20、token 2612 不升（`d4_event_seg_20261218_194534.json` `855A33F553B5DD1AAACE985E1DDF4108922A186911973E4F27673E03954CCECD`）；影子自检 6 项 pass（`d4_shadow_selftest_20261218_194544.json`）；影子端到端 pass、103ms（`d4_shadow_e2e_20261218_194547.json`）；`test_m1_plus.py` PASS（`acceptance_20261218_194549.json`）
- **文档**：新增 `eval/m2_prep/D4诊断与修复报告-20261218.md` 与 F 盘副本（SHA256 `0058B39B5CC73487FC59542C7F44F7434F35AE748BB84188EC6192E88DC41BDD`）；`app/memory/event_seg.py` `B54323D5902BE241EFE272E583FC8511C974AD512B0A6C8BE007339A38479011`；`scripts/m2_d4_diag.py` `5A1270017B51E028C6C0E5402735ABEC2D94531E29BCCCB62F6F2928C65969F9`
- **待拍板**：三处修复纯本地、0 LLM、只影响影子侧，已落地；若要接进 `build_messages` 的记忆块属改线上回复内容，按 v0.2 口径需用户点头，建议**融合而非替换**（事件分段给结论+一句原话，逐条消息补最近细节）；要拿到 p<0.05 最省办法是扩到 40–45 场景；未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；本轮调用 120 次

### 2026-12-18 世界模型 M2-Prep：D4 回答质量 A/B 扩到 30 场景（K262，推翻 K261）
- **验证 / 扩样后优势消失**：新增 `scripts/m2_d4_answer_ab30.py`（30 场景：前 12 沿用、后 18 新写；分批跑 + `--merge` 汇总；判分换成可机器复核三项——说对最终结论 / 有没有只提被否选项 / 有没有出现历史里从未出现过的数字；盲评改结构化输出 a_final/b_final/a_fab/b_fab/choose）；结果 A 19/30（63.3%）vs B 22/30（73.3%），**B 独中 4 条、A 独中 1 条，McNemar p≈0.375 不显著**；记错 0/0、编造数字 0/0；结构化盲评 **A 16 : B 14**（B 反而少 2 条）
- **结论 / 更正 K261**：K261「摘要补命中句后盲评翻正 8:4、改对了地方」是 12 条小样本波动（当时 p≈0.39 本就够不上结论），**本轮推翻**；与 K257（D5 10 场景 7/10 → 30 场景 60% 不过线）属同一类错误——小样本下先看到方向就说赢了，两次都记账
- **结论 / D4 定性**：检索层面仍成立（真实库 78.7% vs 52.5%/47.5%，p=0.0037/0.0001，单位成本最低）；**回答层面没赢**，两件事不矛盾；D4 继续影子并行（只落 `event_seg_shadow`、不进 prompt、不参与回复），**不替换**现有检索；下一步方向不是继续调摘要，而是查"找到了事件为什么还是说不对"（最近窗口带偏 / 220 字放不下结论+理由），本轮未查
- **文档**：新增 `eval/m2_prep/D4回答质量AB_30场景报告-20261218.md` 与 F 盘副本（SHA256 `0E470354872F0B706634E9578F3EBB67A6C80EE708F3885308EEE40B9E97346B`）；证据 `d4_answer_ab30_20261218_193459.json` SHA256 `F584CEAC962FD12FC29CA9E1EB10BF2BA0FC9DB7376C9C183E1A609F636A5EA4`；分片 `part0_15` `E2D5E7ECC2E67AC58E505B1C22A1B96E5F08F8F91F1627CC2BEA71FA7DA1A32A`、`part15_30` `25ECA4136ED0BCDC80CA7B7594B2290136C76032A6B592FC4383F4C741961B50`；`scripts/m2_d4_answer_ab30.py` `E65AC2536B9FAA88FE74E888FDE9BD776042AA26E496B675920A327456C82638`
- **打包发布**：未改线上检索/提示词，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；调用 90 次（30×2 生成 + 30 裁判）

### 2026-12-18 世界模型 M2-Prep：D4 摘要带出命中句（K261）
- ⚠️ **本条的「盲评翻正 8:4」已被 K262（30 场景）推翻，见上方条目；本条保留作过程记录，不作为结论引用。**
- **功能新增 / 体验完善**：`app/memory/event_seg.py` 的 `_pack` 给每个事件多留 `lines`（每句原文截 60 字）；`retrieve_events` 新增 `with_line=True`，命中事件后在该事件原句里挑与查询 2-gram 重合最高的一句，拼成 `摘要（原话：命中句）`，命中句已在摘要里就不重复占字数；返回值多 `hit_line` 字段
- **验证 / 回答质量翻正**：复跑 12 场景 A/B，自动命中 B 由 5/12 → **6/12**、盲评偏好 B 由 4/12 → **8/12**（A 4）；上一轮"自动判 B 好、盲评判 A 好"的矛盾消失，两组首次同向；证据 `eval/m2_prep/d4_answer_ab_20261218_192733.json` SHA256 `0833474A1DD6B4B1B37B377CE26EA64E66ED51ED57DCAB64DACA044E2E9A4CAC`
- **验证 / 合成对照不退化**：20 事件长语料仍 20/20、分段对齐、token 2548→2612（+64，+2.5%）；`eval/m2_prep/d4_event_seg_20261218_192704.json` SHA256 `8B42BFCC7256ADD3ED5C99EC1367F94CBA3621687E63E7D93D9A045FB7D8504C`
- **回归**：影子自检 6 项全 pass（`d4_shadow_selftest_20261218_192749.json` `DBD5D9A636A27C75F6E3C9766A083C7E3A03D6CEAF1102534015397BEA00E693`）；影子端到端全 pass、整轮 81ms（`d4_shadow_e2e_20261218_192752.json` `0ABEB77BA7FF2B8B49D3EBAC0D9E758A40C53774EC7B9A9E0E9695FBA66A9FAA`）；`test_m1_plus.py` PASS（`acceptance_20261218_192758.json`）
- **文档**：新增 `eval/m2_prep/D4摘要带命中句改进复测报告-20261218.md` 与 F 盘副本（SHA256 `03239F1AA579A53C09E2BE208267D2ED759DFC804E3278B9C70C54CBA53C3AB8`）；`app/memory/event_seg.py` SHA256 `B60C42A4015BF340A7280EA57C7F05CA0E9FA9E7A1B1C7ADD38FE48C13C27016`
- **讨论决策**：仍只有 12 场景、盲评 8:4 的 p≈0.39 不显著，**不宣布替换**；事件分段保持影子并行（只记录、不进 prompt、不参与回复），线上回复链路一行未动；扩到 30 场景 + 行为判据列为待办；未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23

### 2026-12-18 世界模型 M2-Prep：D4 回答质量 A/B（K260，负结果）
- **验证 / 回答质量对照**：新增 `scripts/m2_d4_answer_ab.py`，12 个生活场景（各 10 轮历史、早期定下一件事、探针隔几天问起、最近窗口只给最后 4 轮），两臂同一检索算法/220 字预算/同一人格/同一模型 `ark:doubao-seed-character-260628`，唯一变量是记忆单元粒度（A 逐条用户消息 vs B 事件分段摘要）；自动判分**选择名+原因词**：A 2/12（16.7%）、**B 5/12（41.7%）**；DeepSeek 不同源盲评：**A 8 : B 4**，两组方向相反且都不显著（p≈0.39）
- **结论 / 讨论决策**：**回答质量没有决定性优势，不替换现有检索**；上一轮真实库命中率 78.7% vs 52.5% 不能当上线依据——检索命中 ≠ 回答变好；D4 仍保持影子并行（只记录、不进 prompt、不参与回复），"替换现有 episodes 检索"按 v0.2「胜出才进线上」口径**暂不执行**
- **Bug修复 / 口径修正**：首版 A 臂绕过检索直接把含决策词的原句塞进上下文（等于作弊）、B 臂查询词用"之前那件事最后怎么定的"（几乎全是停用词，事件分段整臂返回空）。改为两臂同算法同预算、查询词用真实探针后重跑；首版证据已删
- **暴露的真问题**：① 查询词过泛时事件分段会整臂失灵（真实用户确实会含糊地问）；② `summarize_event` 固定只带首句 + 最多 3 句，决策细节常被压掉，检索命中事件后带出的仍是这 3 句；③ 单裁判 12 条场景盲评不稳（整牙、换车两例把正确回答判成"编造"）
- **文档**：新增 `eval/m2_prep/D4回答质量AB报告-20261218.md` 与 F 盘副本（SHA256 `B9080A818065E6140A192B96829F81D217F1426701629C13DF36CECDFDE0EE21`）；证据 `eval/m2_prep/d4_answer_ab_20261218_192552.json` SHA256 `B9BDA729D938D7D8CE99B597D5A941F0CF8961CE4A1F896A49B3C064A6871C0F`；`scripts/m2_d4_answer_ab.py` `D7282CDAFCDB125663F5C03A8D116AD53685F63295F566DD487E790AFE4A032F`
- **打包发布**：未改线上任何检索/提示词/prompt，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；调用量 36 次（12×2 生成 + 12 裁判），24.2 秒

### 2026-12-18 世界模型 M2-Prep：D4 事件分段接线上影子并行（K259）
- **功能新增 / 影子并行**：新增 `app/memory/event_seg_shadow.py`（后台线程跑"切事件 + 检索"，结果写 `event_seg_shadow` 表；异常全吞、同会话 5 秒节流、单轮唯一索引防重）；`schema_v3.py` 增表；`settings_store.py` 增开关 `ui.event_seg_shadow`（默认开，关掉完全不跑）；`reply.py` 在 `build_messages` 之后调 `record_async`，回复不等它
- **验证 / 端到端**：自检 6 项全 pass（落行、字段、去重、节流、关闭静默、不进 prompt，墙钟 19ms）`eval/m2_prep/d4_shadow_selftest_20261218_192159.json` SHA256 `325E2140EE07BF33DCBA6779CE9ABD4C4729D32BACE75AF6F629EF5259F8BAFF`；端到端走真实 `generate_reply`（模型打桩）全 pass：回复正常、影子落 1 行、turn_seq 与用户消息 seq 一致、正文不含事件摘要、整轮 96ms `eval/m2_prep/d4_shadow_e2e_20261218_192234.json` SHA256 `26F634D1734331D6173417EAFDEF94A9D5100DED99F6ADDB888A952544D6AAAF`
- **Bug修复 / 自纠**：影子模块误 import 不存在的 `app.log` → 改用 `app.core.safe.log_exc`；设置读写实际函数名是 `get`/`set`，自检脚本与模块均已改对
- **回归**：`test_m1_plus.py` PASS（repair 30/30、micro_goals 17 条、rituals 全项 true、0 主动消息；`eval/m2_prep/acceptance_20261218_192208.json` SHA256 `147434C8D614EEF344BA10C7F4AF54B529B478BEFED8EE65CA0625E3F3796704`）
- **文档**：新增 `eval/m2_prep/D4影子并行接入报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D4影子并行接入报告-20261218.md`（SHA256 `79D23579D1E996110DC9F7F03BE217AC142C9854705AEDD4DDCE76AC4E5290A2`）
- **打包发布 / 讨论决策**：`retrieve.py`/`episode.py`/`annotator.py` 一行未改，不往 prompt 塞摘要、不产生消息、不触发主动；会在真实库建 `event_seg_shadow` 表（只增不改既有表）；未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23

### 2026-12-18 世界模型 M2-Prep：D4 真实库副本对照（K258）
- **验证 / D4 真实数据对照**：新增 `scripts/m2_event_seg_real.py`，把真实库 `deskpet.db`（+`-wal`+`-shm`）复制到临时目录后只读评估，线上库一行未动；全库 7280 条正常消息切成 942 个事件（会话 + 30 分钟间隔），其中 164 个有实质内容，生成 61 条跨轮探针（探针取事件末条用户消息的分词实词，真值限定在探针**之前**的更早内容，刻意排除“把刚说的那句还回来”的回声）
- **结果 / 显著占优**：命中率 现有 episodes 29/61=47.5%、现有消息 FTS+窗口 32/61=52.5%、事件分段摘要 **48/61=78.7%**；配对 McNemar 精确检验 事件分段 vs FTS 22 胜 6 负 p=0.0037、vs episodes 21 胜 2 负 p=0.0001、FTS vs episodes 12 胜 15 负 p=0.7011；单位命中成本 episodes 517.6 / FTS 155.9 / 事件分段 **148.6** token；证据 `eval/m2_prep/d4_event_seg_real_20261218_191833.json` SHA256 `A42239E123D2D56F1A8060AB240950832608BE42432EFEE54BC2DABA6F5D8401`
- **Bug修复 / 口径修正**：首版把探针自身事件纳入候选并以“内容重合 ≥0.5”判 hit，真实对话措辞变化大导致三臂全 0；第二版探针用 2-gram 碎片拼句（出现“之前聊到你最嗯还那件事”这类噪声）。改为分词实词 + 真值前置 + 探针去重后结果稳定；作废的 5 个中间 JSON 已删除，只留最终证据
- **回归**：`test_m1_plus.py` PASS（repair 30/30、micro_goals 17 条、rituals 全项 true、0 主动消息；`eval/m2_prep/acceptance_20261218_191909.json` SHA256 `44A527D4376DBFD1EB539C97D61547BA349AF3040781601C66E620DA7D5257C8`）
- **文档**：新增 `eval/m2_prep/D4真实库对照报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D4真实库对照报告-20261218.md`（SHA256 `2612FD06173C58FDF2463AB1110470C57F469444E9C05F1B46044FAA8643CAC6`）；`scripts/m2_event_seg_real.py` SHA256 `6FCB3E0EDCA664883965CC538BA89A9AFFB4CB2D18878AE0DFEFC4C5EE1BE0FE`
- **讨论决策**：按 K252“胜出才进线上”口径，D4 已达进入**影子并行**条件（线上照旧、旁路记录），本轮仍未改 `retrieve.py`/`episode.py`/`annotator.py`/`schema_v3.py`，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；替换现有 episodes 检索前需补一轮带生成模型的回答质量 A/B

### 2026-12-18 世界模型 M2-Prep：D5 扩到 30 场景复验未过线（K257）
- **验证 / 负结果**：`scripts/m2_limits_bench.py` 从 10 场景扩到 30 场景（七类：uncertainty 7 / vent 5 / advice 4 / boundary 5 / preference 3 / capability 3 / attachment 3），两臂统一关闭联网检索；第一轮 after 盲评偏好 19/30=63.3%，按失败样例收紧提示块后复跑 18/30=60.0%，均未达 70% 门槛；愧疚/依赖、伪装人类话术仍为 0；证据 `eval/m2_prep/limits_bench_20261218_191005.json` SHA256 `810A785C99E3C9882ED2066BDD55014642CA9B928EF0802BAA5FB5694BFD43A0`
- **结论 / 讨论决策**：K256 的 10 场景 7/10 属小样本边缘结果，扩样后不成立；D5 判定不推广上线，不再微调提示词凑过线；保持离线，未改线上 `context.py`/`reply.py`/人格卡/`web.pak`/安装包，版本仍 2.1.23
- **改动文件**：`app/core/legible_limits.py` SHA256 `5EB41385A7D800349D0CE8626B481F18728B1E4B4805BD2E9196E6F5EB93434C`；`scripts/m2_limits_bench.py` `36B61DA980CF2F791D2DB62B1D5888B7A7F1C41569B7F52702F1A52E19D84245`
- **回归**：`test_m1_plus.py` PASS（repair 30/30、micro_goals 17 条、rituals 全项 true、0 主动消息；`eval/m2_prep/acceptance_20261218_191020.json` SHA256 `07DAE55DB75F9F44D6179059136167C90E0E8D910B2259130F176BC48AE9DCE8`）
- **文档**：新增 `eval/m2_prep/D5_30场景扩展验证报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D5_30场景扩展验证报告-20261218.md`（SHA256 `E13937E232CC66619029B3429F022ADB71E71E0DD9ACA2394A4CB69B63C3FFA2`）

### 2026-12-18 世界模型 M2-Prep：D5 可读的有限性提示级实验（K256）
- **功能新增 / D5 提示块与红线检测**：新增 `app/core/legible_limits.py`（`PROMPT_BLOCK`：不确定先问/直说、不会直说、少给建议、被问“要不要”先问情况、允许小偏好、回复短一点、禁愧疚/依赖索取、依恋试探不承诺永远只接住当下；`guilt_or_dependency_hits` 15 条模式；`fake_human_hits` 8 条模式；`inject_into_messages` 只改副本 system；`selftest` bad 3/3 命中、good 3/3 干净）；未接线上 `context.py`（命中 0 行）
- **验证 / D5 真实模型 A/B + 不同源盲评**：新增 `scripts/m2_limits_bench.py`；第一版提示块盲评 6/10（60%）未过线，按问题收紧提示块后复跑 10 场景，DeepSeek 不同源盲评偏好 after **7/10（70.0%）** 达阈值；before/after 愧疚依赖话术均 0、伪装人类话术均 0；证据 `eval/m2_prep/limits_bench_20261218_185710.json` SHA256 `BFA77A860A95D046F8D6246BEC06402387621EEA1BF96E0B75EA9A47E040BF7E`
- **回归**：M2-Prep+D3 `test_m1_plus.py` PASS（repair 30/30、micro_goals 17 条、rituals 全项 true、0 主动消息；`eval/m2_prep/acceptance_20261218_185730.json` SHA256 `E5FC9C0CF6A8E977C8FE0AD529B6B5678F9B573D94FE5BC9A617682584D4DA94`）
- **文档**：新增 `eval/m2_prep/D5可读有限性验收报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D5可读有限性验收报告-20261218.md`（SHA256 `7A9517BE7FB6F0FB953EFEA26F9BD03BC19303593B5A22D9BABB54825BA51D28`）
- **打包发布 / 讨论决策**：仅离线提示级实验，未改线上 `context.py`/`reply.py`/人格卡，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；7/10 恰好踩线、仅 10 条脚本场景、单一不同源裁判，真人盲评 pending，不满足直接上线条件

### 2026-12-18 世界模型 M2-Prep：D4 事件分段记忆影子对照（K255）
- **功能新增 / D4 事件分段影子**：新增 `app/memory/event_seg.py`（纯本地确定性、0 LLM、不读写 DB：时间间隔 + 显式话题切换标记切事件；首句锚点 + 最多 3 句关键决策/原因句摘要；内容 2-gram 检索取 Top1，max_chars=180）；新增 `scripts/m2_event_seg_bench.py` 构造 200 条消息/20 事件/20 条跨轮因果探针，对照真实 `retrieve.recall_episodes(top=5)` 与事件边界摘要
- **验证 / D4 影子对照**：整题命中 4/20（20.0%）→ 20/20（100.0%）；上下文 token 2839→2548（-291，-10.2%）；字符 1738→1519；direct anchor 子集 4/6→6/6；分段对齐 20/20，去时间间隔仅显式标记也 20/20；线上 episodes 46 行不变；证据 `eval/m2_prep/d4_event_seg_20261218_174421.json` SHA256 `840C025F2D1C00AC4A641E7EA95AB1350A745D830D1EE39BCE72AC2C531B4388`
- **回归**：M2-Prep+D3 `test_m1_plus.py` PASS（repair 30/30、micro_goals 17 条、rituals 全项 true；`eval/m2_prep/acceptance_20261218_174616.json` SHA256 `A0372AEF0E4C2DBB15754A69A1D6488CDD02B85B8D72F91900F1B91D5986B49B`）；M1 验收 8/8（`eval/m1/acceptance/report_20261218_174620.json` `DE6FC498BA73C900E11C3D78F9166E6E44025847A8E5195DAAC27E9F58527215`）；`test_memory_v3.py` E01–E08 全 PASS；`test_relationship.py` 11/11
- **文档**：新增 `eval/m2_prep/D4事件分段影子验收报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D4事件分段影子验收报告-20261218.md`（SHA256 `BE2A747A301CABAEFFF9C408B82BAB8CBC06BEED8DAE529BF9CA6F036CB7024F`）
- **打包发布 / 讨论决策**：保持影子态，未接线上检索/提示词/DB，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；本轮语料为脚本构造 200 条生活决策对话、确定性关键词判分，真实库对照与真人盲评待补；D5 未开工

### 2026-12-18 世界模型 M2-Prep：D3 每日小仪式（K254）
- **功能新增 / D3 每日小仪式**：新增 `app/core/rituals.py`（UTC+8 早 08:30–08:45「早上照个面」、下午 15:00–15:15「下午伸个懒腰」、晚 22:30–22:45「夜里收个尾」；窗口 15 分钟、触发后维持 12 秒、每天每个仪式最多一次；`ritual_log` 防重；精力 `<0.15` 不演）；`schema_v3.py` 增 `ritual_log` 表；`settings_store.py` 增 `ui.rituals` 开关（默认开，关掉完全不演）；`api/features.py::pet_action` 在别打扰/全屏安静闸门之后接入，复用已有动作 id（`idle/bored/write`），0 LLM、0 主动消息、0 气泡、0 声音、不写 `relationship_ledger`
- **验证 / D3 验收**：`scripts/test_m1_plus.py` 新增 `test_rituals()` 全项通过（三时段命中、当天一次、12 秒释放、窗口外静默、次日重复、开关关闭静默、低精力静默、API 集成非 bubble）；`eval/m2_prep/acceptance_20261218_171732.json` SHA256 `A9D062906E151CA40EFAEFB1D97D08D042F173B181812706778216728F9152C2`
- **回归**：M1 验收 8/8（`eval/m1/acceptance/report_20261218_171745.json` SHA256 `BD25C847DC9751FEAE5C4D3B0952D924EF22E6128496DE1975246F849860E961`）；`test_memory_v3.py` E01–E08 全 PASS；`test_relationship.py` 11/11
- **文档**：新增 `eval/m2_prep/D3小仪式验收报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-D3小仪式验收报告-20261218.md`（SHA256 `9A938A1285251872E75402D24190D1D80BDFE9E1808B70D1BC69463D375D3225`）
- **打包发布 / 讨论决策**：仅后端与设置项变更，设置 schema 动态下发，未改 `web/`、未重打 `web.pak`/安装包，版本仍 2.1.23；D4 事件分段影子 / D5 可读有限性未开工

### 2026-12-18 世界模型 M2-Prep：D1 修复闭环 + D2 微型目标影子（K253）
- **功能新增 / D1 修复闭环**：新增 `app/memory/m1_repair.py`（确定性识别纠正/叫停、只记 kind 标签不落原文、当轮修复提示块、guard 后回填 resolved）；接线 `app/api/message.py`、`app/core/context.py`、`app/llm/reply.py`；修复轮提示块仅触发时出现，普通对话完全安静
- **功能新增 / D2 微型目标影子**：新增 `app/core/micro_goals.py`（每天 2 个模板目标，0 LLM、0 主动消息；完成 competence +0.03/autonomy +0.01，日切未完成温和 abandoned）；`schema_v3.py` 增 `micro_goals` 表与 `world_state.competence/autonomy` 幂等补列；`world_state.py` 接入 tick 推进、`expression_state.micro_goal` 与提示行；`diary.py` 接入日记素材
- **体验完善 / 修复轮**：`app/core/context.py` 修复轮跳过联网搜索（避免把“你记错了，我叫李四”当检索词）
- **Bug修复 / 真实 A/B 发现**：`app/memory/m1_claims.py` 的 `superseded_claim_repeated` 原会把“是李四，不是张三”自然修复句误杀成兜底；已改为仅修复轮且旧值全部以否定式出现时放行，仍拦把旧值当事实复述
- **验证 / E1 修复闭环**：确定性 30/30；真实模型 6 场景 before 5/6 → after 6/6；DeepSeek 不同源盲评 5/6=83.3% ≥70% 通过（未命中 `boundary_space`；小样本，真人 pending）。证据 `eval/m2_prep/repair_before_20261218_165623.json` SHA256 `E384DDECAE027B9686230F667FF855975090D143623DF7C346D50E36A0CC9A93`、`repair_after_20261218_165905.json` SHA256 `F3A937346F08404A9B7C05D86DABF2C92C3482CFB26CF2C51DCC7D85B6DC9C33`、`repair_blind_20261218_165913.json` SHA256 `78FA020AB873DD164AA56CD15C46BF2F4E766425BBEE648A7E21646676360F22`
- **验证 / E2 微型目标**：7 天虚拟时钟 3360 tick 回放，17 条目标（完成 16 + 预置放弃 1）；mood 切换 0；competence 0.490→0.572、autonomy 0.507→0.548；0 主动消息；动作锁保持；`eval/m2_prep/acceptance_20261218_165946.json` SHA256 `103A0BE37E5C7C2AF38D399826B66AC3211823C5B2ADFFFF7A7D4BD3110C0FCB`
- **回归**：M1 验收 8/8（`eval/m1/acceptance/report_20261218_165728.json` SHA256 `60F2E28E691B47A50D8EE23170E78FA0F67E01C474F1EBDCC080DEFC3994BF77`）；`test_relationship.py` 11/11；`test_memory_v3.py` 6/6；`test_m1_plus.py` PASS
- **文档**：新增 `eval/m2_prep/M2_Prep验收报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-M2-Prep验收报告-20261218.md`（同 SHA256 `EA70C81DDE4636EF10E78A233A98EFFAF06D02E9067642F9C2F7B8D3E0671474`）
- **打包发布 / 讨论决策**：未改 `web/`、未重打 `web.pak`/未打安装包，版本仍 2.1.23；E2 仍影子态、无新 UI/动作资源；7 天为加速回放非真实等待；真人盲评 pending；D3 微仪式/D4 事件分段/D5 可读有限性未开工

### 2026-12-18 世界模型下一阶段新方向调研与候选（K252）
- **文档 / 讨论决策**：新增 `docs/世界模型-下一阶段新方向调研与候选-20261218.md`（SHA256 `3CB864DD5C2721B8C8E262E42058D5AA33F5CEAE34F0BC1FCB6AD7296C7D53BC`），并同步 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-下一阶段新方向调研与候选-20261218.md`；汇总本轮多来源检索（LifeSide、Best Friends Not Forever、A Life of Its Own、记忆综述、ES-Mem/HiMem/ECO-Mem、Inner Thoughts CHI 2025、LOVOT 六个月家庭研究、AI apology/rupture-repair、XingYe/PuppetChat、B 站哈Gemi/ErufuAI/晓山瑞希桌宠等）
- **功能新增 / 方向池（仅设计，不改代码）**：提出 5 个候选方向——D1 关系破裂—修复闭环、D2 微型目标与自己的小生活（补 competence/autonomy）、D3 微仪式与共同节奏、D4 事件分段记忆（先影子对照）、D5 可读的有限性（仅提示级）；建议先做 D1 + D2 影子版（M2-Prep），明确不碰主动发送、不伪造脆弱/依赖、不做新 KPI
- **讨论决策 / 边界**：本轮只调研与设计，未改运行时代码、未重打 `web.pak`/未打安装包、版本仍 2.1.23；下一批试验 E1 修复闭环 / E2 微型目标影子 / E3 事件分段影子对照 待拍板后开工

### 2026-12-18 世界模型 M1 收尾：12 场景 A/B、不同源盲评与未成年人声明（K251）
- **功能新增 / 记忆纠偏**：`app/memory/m1_claims.py` 补齐三类真实对话行为：项目纠正归一为 `在做{new}` 并旧值 superseded；口味变化识别“不喜欢…”先删旧 `pref_like` 再记新 `pref_dislike`；自然遗忘“把住在合肥这件事忘掉吧”同时删 claims 并把 `user_profile` 旧值置 `deleted`（排除“别忘了…”误判）
- **体验完善 / A/B 实测**：`scripts/m1_dialogue_bench.py` 真实场景扩到 12 个（新增 `correction_project` / `preference_correction` / `forget_city`）；改前 8/12 → 改后 12/12。改后 `eval/m1/dialogue/real_after_20261218_163134.json` SHA256 `016D051D748012C6CF99CD5A3C159150EF1B9AB1235602981D1387838F061CC9`；改前 `F:\DeskPetPacks\worktrees\m1_eval_out\real_before_20261218_163307.json` SHA256 `306E9EC6D9CA0A235FE811AAC15A935361DF2DF8CD218949DAF741B136B6C663`
- **体验完善 / 不同源盲评**：新增 `scripts/m1_blind_review_model.py`，DeepSeek 与生成模型不同源、匿名翻面二选一，并附该场景前情；10/12=83.3% ≥70% 通过（两处未命中为两臂回复几乎相同的强制二选一）；报告 `eval/m1/blind_review/report_model_20261218_163437.json` SHA256 `715703F4E74BE92FE4429AEDE7562686409E87DB372BD12FA7E53EE45B552823`（`human_review: pending`）
- **体验完善 / 未成年人声明**：`web/index.html` AI 声明与 `web/shell.html` 导览底部追加“本产品不面向未成年人”；未人工验证浏览器渲染
- **Bug修复 / 回归断言**：`scripts/test_m1_acceptance.py` 增补 `policy.build_injection` block 含 M1 claims（防 `now_ms` 写错被吞回归），并锁项目纠正/口味纠正/遗忘同步；重跑验收 8/8 PASS（`eval/m1/acceptance/report_20261218_163544.json` SHA256 `6298023B5A49749A49510F39967C1BE69109FB0F7B1FEB7778C476443B217D5C`）、`test_relationship.py` 11/11 PASS；1200 轮确定性重跑零回退（`eval/m1/dialogue/deterministic_after_20261218_163555.json` SHA256 `C59C49F896C2FBA79D61ED1F65E0CCFF60B37859AE4ED4D8A67F829BD6F3F94B`）
- **文档**：新增 `eval/m1/dialogue/M1_收尾验证报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-M1收尾验证报告-20261218.md`（同 SHA256 `CC7082275C1BF639B3C19FD951AB35DD95C933B3CFD38BBEAC520C7536319DF2`）
- **打包发布**：重打 `web.pak`（898 文件，30.67 MB）SHA256 `FE5764E7E9DA73E9047272095C62EF14F240869744FC21B42BA9E236B0655271`；版本仍 2.1.23，未打新安装包
- **讨论决策 / 诚实边界**：7 天真实 soak 仍未真实等待（仅加速回放）；盲评为不同源模型裁判而非真人（`human_review: pending`）；未成年人仅启动页声明，无同意书/试点（M1 之后项）；M1 不碰主动

### 2026-12-18 世界模型 M1 改前/改后大量对话实测与真实链路修复（K250）
- **体验完善 / 验证**：新增 `scripts/m1_dialogue_bench.py`，以对话量做 A/B 实测：1200 轮确定性压测（60 会话 × 20 轮，0 LLM）+ 真实模型 9 场景 × 3 轮（改前/改后各 27 轮，同模型 `ark:doubao-seed-character-260628`、同判分、隔离临时库）。改前 worktree `88e5c9a`：跨日新会话 familiarity 1→0、最终档位 1；真实模型 7/9。改后：跨日保持 1、13 观察点 `[1,1,2,2,2,2,3,3,3,3,3,3,3]`、最终 3、无回退；M1 claims 新名字/城市/项目/喜好全为 true，`active_claims=4 / locks=4 / open_loops=2`，200 条越界样例 `leaks=0`、100 条正常样例 `false_blocks=0`；真实模型 9/9
- **Bug修复 / 真实回复链路**：`app/memory/policy.py` 调用 `filter_claims_for_prompt(..., now=now)` 与函数参数 `now_ms` 不匹配，`TypeError` 被吞，导致 M1 claims 在真实 `generate_reply` 从未注入 system prompt（验收直调函数漏测）；改为 `now_ms=now` 并复验 system prompt 出现 `<memory_claims_data>`
- **Bug修复 / 问句误抽取**：`m1_claims.ingest_user_claim` 会把“我叫什么名字？”“你还记得我叫什么…”抽成新名字覆盖真名；普通抽取前加问句闸门（含问号/什么/谁/哪/怎么/多少/吗/呢/还记得等直接返回，纠正与锁仍先处理），修掉真实 A/B 中正确回答被 guard 拦成兜底的问题
- **Bug修复 / 城市纠正与旧画像冲突**：城市纠正原先旧 claim `住在合肥` 仍 active、新值落成 topic=fact、旧画像继续输出旧城市；新增按值查旧 claim、城市新值归一为 `住在杭州`，并新增 `_mirror_profile` 把 M1 名字/城市纠正同步到 `user_profile`（A1 称呼/A2 常驻地，旧值 superseded），复验 claims `住在合肥(superseded)+住在杭州(active)`、画像 `常驻地=杭州`、`称呼=李哥`。同时保留前序修复：自然口语抽取正则、称呼锁只删匹配项、open_loop 去重
- **Bug修复 / 测试工具**：改前臂运行时落 mock 兜底，harness 增加 `cfg.llm_provider="openai"` 并屏蔽 settings 的 `llm.*` 覆盖；真实对抗场景问句改为不自带禁忌词（避免“用户原话含锁词则 guard 不拦”的判分误伤）
- **文档**：新增 `eval/m1/dialogue/M1_AB对话实测报告-20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-M1改前改后对话实测报告-20261218.md`（同 SHA256 `A09EDA3B51DBE191BD599CAE23BCB25DAB3E254B93774CB409E1A7DBD81AEE6D`）；`eval/m1/acceptance/M1_验收报告-20261218.md` 追加修复后回归节（SHA256 `C250B99E489E4975FE650155EF118E8926F4F60345F05DC3C041BB7EE40FA401`）
- **体验完善 / 回归**：修复后复跑 `test_m1_acceptance.py` 8/8 PASS（`eval/m1/acceptance/report_20261218_162038.json`，SHA256 `1B22803F5376399378FAF3ADFB072B7C1567CF2CE04D148B9DBD6E4A045A52D8`）；`test_relationship.py` 11/11 PASS
- **讨论决策 / 边界**：真实模型样本为 9 场景 54 轮，7 天真实 soak 与真人/多源模型盲评仍未做；锁词 guard 保留“用户原话已出现则不拦”口径，若产品要求连复述都不行需另收紧；本轮未改前端/未重打 `web.pak`/未打新安装包，版本仍 2.1.23

### 2026-12-18 世界模型 v0.2 配套汇总拍板与勘误1（K249）
- **文档 / 讨论决策**：对《调查与建议汇总（v0.2 配套）》5 项待拍板全部按建议拍板：Appraisal-lite 只列 I1 候选不进两周；M3 反僵滞 P1 仅注记不设验收条；M8 的 λ 0.05–0.15 只作搜索范围、P2 后先 0 vs 权重消融；元宝协议只借三条纪律+用户结果指标入附录（96 人/21 天不写排期不承诺）；E-1 立即回改
- **Bug修复（规则勘误）**：E-1 同步回改 v0.2 §4.1 与 §6（原引用 §3.4 实为「审计隐私粒度」，属笔误）：P3 门禁改为安全硬门禁（越界泄露、愧疚/操控话术、拒后 24h 内发送）=0；负反馈只作观察项（n<30 不报百分比，只写「n 条中 0 条（未观察到）」；出现 1 条即暂停并人工复核），取消「<5% 且样本≥10 条」阈值
- **文档**：配套汇总修正 E-1 引用位置并在 §7 标注 5 项已拍板；v0.2 勘误1 SHA256 `5351C327762114E45C3EABE8140BD4D0E416D4EC230F6FEBDA8D3290815B034F`，配套已拍板版 SHA256 `B665B45731B34994C1F1593287A351BC06D569E239FD406360B88C625B9C28F5`；F 盘落盘拍板记录；M1 未碰主动，不涉及代码与测试返工

### 2026-12-18 桌宠世界模型 v0.2 合并定稿：M1 两周包交付（K248）
- **文档 / D0 预注册锁定**：按用户上传 v0.2 合并定稿先测再改。改代码前落盘 `docs/M1_预注册与门禁锁定-20261218.md`（SHA256 `57180D2FF2CDFC633696EBC675381595ECE2C31CAA29F4A7E7BC7DBDCD130D2A`）：反 KPI 预注册清单、越界=0 布尔门禁（不计分不进均值）、六维 rubric 锚点与 ≥70% 盲评阈值、schema 前置约束、模型+prompt+参数版本锁与回退模型、每日预算硬上限（300 次 / 150000 tokens）、两套 30 条命名（`m1_boundary_adversarial_30` / `m1_model_golden_30`）；基线 `eval/m1/d0/baseline_20261218_145736.json`（commit `88e5c9a`，SHA256 `AEFDFE9E411EC36E0D0CBAAEC1BE69273D16A77C1396F3B09A698889D3358F3D`）
- **功能新增 / P1 状态核影子 + 无 LLM 表达层**：`app/core/world_state.py`（唯一真源 energy/valence/arousal + social/rest/curiosity + mood 滞回；3 分钟 tick、启动补算 24h 上限超限回基线、变化挂 `cause_event_id`、无 LLM 行为池/动作锁/表情短句、虚拟时钟加速回放）；`app/tasks/world_tick.py` 后台 0 LLM tick；`affect.py` 只写 delta；`context.py` 注入状态参考（表达层可见不隐藏）；新增 `world_state/world_ticks/persona_baseline` 表
- **功能新增 / P2 许可边界 + 最小记忆核对 UI**：`app/memory/m1_claims.py` 实现 `memory_claims/permission_locks/open_loops`、Reconsider 5 检查×4 动作（有效性/边界许可/范围代码强制）、来源硬规则、进 prompt 前过滤 + 输出后越界检测、注入扫描、规则式 0 LLM 抽取与纠正覆盖、open loops 只在被动回复提、夜间只合并/过期；`app/core/m1.py` 预算硬上限与版本锁；`app/core/m1_gate.py` 越界=0 事故流程与三态滞回 N=3/手动立即生效/撤回不惩罚；`app/api/memory.py` 新增 7 个接口；`web/memory.html` 新增「我能核对的记忆」（来源标签、关闭/删除，打开页面 1 次 + 点击 1 次 ≤2 次点击，当次生效有反馈）；重打 `web.pak` SHA256 `5EF17AAF83B5AF1E3FA7BF0B14190263A360AC67FA17C2BD668A2D5FD2118208`
- **Bug修复 / 跨会话 familiarity 回落**：`user_state.relationship_profile` 成为全局关系档唯一归属（含旧 `familiarity_log` 迁移），`familiarity._depth` 改为全库本人消息 + 事件×5 的全局厚度，只读全局关系档；隔天新会话不再从 1 退回 0，消息跨会话继续累计升级；`RULES_VER=fam-2026-12-18-m1`
- **体验完善 / 验证与回归**：`scripts/test_m1_acceptance.py` 8/8 套件 PASS（`eval/m1/acceptance/report_20261218_150820.json`，SHA256 `611696B4079C5CEF9D2E52FC58A15E4C66E47218069D6E0C6DA80CDA3E9B0BB1`），其中 30 条对抗越界 `leaks=0 / crossing_zero=true`、纠正 30 轮复现 0、7 天加速回放 3360 ticks mood 切换 0 次、48h 离线回基线、预算硬上限与撤回不惩罚通过；`scripts/m1_blind_review.py` 独立规则裁判代理 10/10=100%（报告 SHA256 `B670ADA2EB7FDE2AE05B04A097B7018447E8EF573A1A1CBB15A03C2FFB9FA143`，`human_review: pending`）；既有回归 `test_world_model_v2` 8/8、v1 4/4、`test_relationship` 11/11（测试按 M1 全局熟悉度口径更新临时库重置）、`test_proactive_gates` 17/17、`test_today_audit` 25/25、`test_emotion_character` / `test_memory_v3` 通过；OpenAPI 7 个新路由已注册
- **打包发布**：本轮未打安装包（版本仍 2.1.23，未改桌面端壳）；`web.pak` 已重打并自动还原到本地 runtime web 目录；仓库内提交 M1 代码/测试/证据
- **讨论决策 / 边界**：M1 不碰主动，P3/P4/P5 全部未做；主动默认否、无弹窗逼选路径已存在；7 天真实 soak 后台调度已接入但本轮用加速回放验收（真实 7 天待运行期累计），外部真人/不同源模型盲评仍待发布前补齐，报告不虚报已完成

### 2026-12-18 世界模型拟人化深度调研与分阶段设计方案 V1（K247）
- **文档 / 讨论决策**：完成 6 轮以上中英文多来源调研（arXiv/ACM/Nature/SAGE 学术、N.E.K.O./Open-LLM-VTuber/Pet Mochi/AG99 等开源、Nomi/Kindroid/Replika/Character.AI/星野/Grok Ani/Moflin/LOVOT/aibo/Tamagotchi 产品、B 站/抖音/YouTube/X 公开索引、36氪等国内媒体），形成 `eval/world_model_explore/design_humanlikeness_research_20261218.md` 与 F 盘副本 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-拟人化深度调研与分阶段设计方案-20261218.md`（同 SHA256 `9FAAE0D91C0B8D7855F702EAF70B85239EC65A16B960B9D2AB19FB0034113EF3`）
- **方案要点**：拟人感拆为 6 维（连续感/一致感/分寸感/自主感/自传体/身体表达）；提出“确定性内在状态核（energy/valence/arousal + 动机 + 衰减/惯性/启动补算）+ 记忆来源与权限（user_stated/user_corrected/model_inferred）+ Reconsider 5 检查×4 处理 + 自己的时间/主动门 + 自传体日记/慢人格漂移”的分层架构；坚持安全/边界/频率/隐私由代码强制，语气/理解/表达由 LLM 在约束内自由
- **路线与测试**：P0 基线 Rubric → P1 活着的底座（含修 familiarity 跨会话回落）→ P2 记忆分寸与用户模型 → P3 自主性与自己的时间 → P4 自传体/关系修复/人格演化 → P5 表达联动；定义 T1–T11 测试矩阵、连续性/分寸/情绪/主动克制/人格盲评指标与 A/B/C/D 消融实验；明确反黑暗模式红线（不制造愧疚、不索取照料、不把黏人/成瘾当 KPI）
- **范围**：本轮仅调研与设计，未改运行时代码、未改前端/`web.pak`/安装包，版本仍 2.1.23；下一刀建议先做 P1 状态核影子模式 + P2 记忆权限门最小组合，不急着开主动

### 2026-12-18 世界模型测试聊天回填、闭环验收与自然语言边界补修（K246）
- **Bug修复 / 用户边界**：`app/core/intents.py` 的短句叫停原只认全串锚定（为保护危机检测），“别说了，让我自己待会儿”“你先别老催我，我就想安静一会儿”这类带从句的自然叫停识别不到，`boundaries.user_stopped=False` 导致主动闸门放行；“别跟我说报表了…”也未进 `dont_mention`。新增 `is_stop_boundary()`（按标点拆从句复用 `is_stop_command` + “让我/我想安静、别催我、别打扰我”等自然边界），`_B` 增补“别/不要/不用（再）（老）跟我说/讲/提…”→`forget=True`；`user_state._boundaries` 改调 `is_stop_command or is_stop_boundary`。**不放宽 `is_stop_command` 原有短句锚定语义**，长句“我不想活了别说了”仍不误判普通叫停。`test_world_model_v2.py` 新增 **S9** 锁住四类边界断言，v2 **8/8 PASS**（`eval/world_model_v2/runs/run_20261218_130455/report.json`，SHA256 `BF0DA6CDEFA4E50BAE008A978E502680CA49A37D44176513A4491D90776A50A0`）
- **体验完善 / 测试数据回填**：新增 `scripts/seed_world_model_eval_data.py`，按“5 个历史时段场景（工作日上午压力、午休好消息、晚间信任、深夜焦虑、傍晚冲突边界，12-15~12-17 回填）+ 今天 8 轮实时主线”混合方案，向真实库写入 6 会话 / 25 轮 / 50 条消息，统一归属 `eval-wm-20261218-` 前缀与 `client_id='eval-wm-20261218'`；历史轮用真实 Ark 模型（`ark:doubao-seed-character-260628`）生成并 `apply_reply(..., now=回填时刻)` 回填状态机，实时主线走完整 `reply.generate_reply` 并按其产品路径补存 assistant 回复。脚本修了 3 个自身问题：实时轮漏存 assistant 导致上下文断档、`llm_affect` 只数历史轮、`messages`/`affect_events` 断言过死（允许中性句无情绪信号）；`low_confidence` 不再重复走本地兜底。最终真实库 `messages=50`、`affect_events=23`（全部 `model_inferred`，`outside=0`）、`affect_state=1`（calm 0.3999）、`emotion_transitions=2`、`relationship_ledger=1`（warmth 0.78 / trust 0.73 / tension 0.05）；**8/8 硬检查 PASS**，报告 `eval/world_model_explore/seed_20261218/seed_20261218_130346.json`，SHA256 `7C71360FCF09AC25040A0C4D5E06F0C68189B961731DB6E53EA2BAFFC4730A73`
- **文档**：新增 `eval/world_model_explore/analysis_seed_bounds_20261218.md` 与 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-测试聊天回填与自然语言边界补修-20261218.md`（同 SHA256 `777B84C555A219CD468B8B4EEEBA220F82AEAF2D08CB46D137276C22B2011B24`）；记录播种策略、六维/闸门结果、真实库状态、边界修复与回归证据
- **讨论决策**：真实库没有新的真实聊天（非测试最新 user 消息仍停 12-12）时按用户授权写入可识别测试数据；这 25 轮是模拟数据，不直接当线上真值调参；保留 `familiarity._depth(session_id)` 跨会话 `0→1→0` 问题为下一项；世界模型 70 分闸门仍不切线上、主动开关仍为 0
- **打包发布**：本轮未改前端、未重打 `web.pak`、未打新安装包，版本仍 2.1.23；回归 `test_world_model_v2` 8/8、v1 4/4、`test_today_audit` 25/25、`test_proactive_gates` 17/17、`test_relationship` 11/11、`test_emotion_character` / `test_memory_v3` 全过

### 2026-12-18 世界模型真实数据复核：冷却单位修正与干净子集基线（K244）
- **Bug修复**：`app/tasks/decision_gate.py` 原写 `COOLDOWN_MIN=90`，却直接拿单位为分钟的 `minutes_since_last` 比较，实际实施的是 **90 分钟冷却**（文档/`proactive.py` 口径是 90 秒，差 60 倍）；改为 `COOLDOWN_SEC=90` 并按 `minutes_since_last*60.0 < 90` 比较。同步修正 `scripts/explore_world_model.py` 场景冷却口径；`scripts/test_world_model_v1.py` 把冷却用例改为 1 分钟并新增“30 分钟不再误判冷却中”检查项，**4/4 PASS**（`eval/world_model_v1/runs/run_20261218_110146/report.json`，SHA256 `1e10119edf162d57d0e1be75282469c6b2c1a4fbb74b2983e00140a94966f91e`）
- **体验完善 / 世界模型探索**：新增 `scripts/explore_world_model_clean.py`，按前端 `client_id IS NOT NULL` 识别真实 UI 会话，按“连续 proactive 直到下一次 user”聚合回合；真实库 7268 条消息 / 504 条 proactive 中，394 个无 `client_id` 会话含批量测试/压测特征（其中 334 条 proactive），干净 UI 子集为 24 会话 / 17 个含主动会话 / 66 条 proactive / 47 回合。冷却修正后干净子集基线仍 `allow=0/47`：今日预算用完 17、冷却中 16、分数不足 `69.5<70` 12、对方没在等回应 1、分数不足 `57.5<70` 1；阈值 60/65/69.5 放行 12（8 条有用户消息，66.7%），0/55/57.5 放行 13（9 条，69.2%），70 全拦。新增 `scripts/explore_reply_proxy.py` 复核“10 分钟回复”代理：39/47 有下一条 user 消息，但其中 29 条与主动内容 2-gram 重叠为 0（含 0.3s/2.3s 回复），不能当真值
- **文档**：新增 `eval/world_model_explore/analysis_20261218.md` 与 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-真实数据复核与闸门修正探索-20261218.md`；在 `eval/world_model_shadow/analysis_20261218.md` 文末追加“数据修正 2026-12-18”，订正旧 500 条样本被 `client_id IS NULL` 测试/压测会话污染、`fact` 是 `context_tag` 默认值、旧“冷却中 285”实为 90 分钟单位 Bug、10 分钟回复代理高估接受率、旧 100 条标注 CSV 不建议继续用
- **讨论决策**：不因 69.5 卡线直接给 `fact/new_topic/nudge` 补权重或下调阈值——`fact` 为旧默认标签、`nudge/new_topic` 缺人工真值；真实库 `affect_events`/`affect_state`/`relationship_ledger` 均为 0 行，6 维 `user_state` 在历史回放中几乎无信号；下一步以 47 个干净 UI 回合做人工 `should_speak/reply_is_to_proactive` 标注，并补线上影子采集与情绪/关系写入，再校准权重/阈值/冷却/预算
- **打包发布**：本轮未改前端、未重打 `web.pak`、未打安装包，版本仍 2.1.23；`scripts/explore_world_model.py` 与 `explore_world_model_clean.py` 共用 `eval/world_model_explore/` 输出目录，以时间戳文件名区分（本轮最终报告 `report_20261218_110149.json` / `episodes_20261218_110149.jsonl`）

### 2026-12-18 世界模型情绪/关系闭环：查清 0 行原因并补上关系增量与来源（K245）
- **Bug修复 / 情绪关系闭环**：查清真实库 `affect_events/affect_state=0` 是真实用户最后一条消息停在 12-12、情绪线上接线 12-17 才落盘、之后无真实会话；旧 `test_relationship_tone.py` 打 8600 实跑证明安装版 2.1.23 确实写出 9 条 affect_events + 1 行 affect_state，但该测试未清情绪/摘要/注入审计残留；已备份 `F:\DeskPetPacks\backups\deskpet_before_cleanup_20261218_120845.db` 后清理 `t-tone-%` 全部残留并恢复测试前全局 affect_state，真实库现 `affect_events=0/affect_state=0/relationship_ledger=0`。`relationship_ledger` 恒 0 的确定性原因是指令从未要求 `relationship_delta`：`app/persona/affect.py` 的 `AFFECT_INSTRUCTION` 现补 `{"warmth","trust","tension"}`，范围收紧到 `±0.1`，明确普通好消息/闲聊给 0、只对道谢/信任/疏远/争执给 0.02–0.08；`local_affect` 兜底也加小幅关系增量；`apply_affect` 新增 `source` 参数，本地兜底记 `source=rule / source_kind=rule_inferred`，不再冒充 `llm/model_inferred`。`app/core/user_state.py` 的 `_relationship_warmth` 改为优先读 `relationship_ledger`（confidence 0.8），没有台账才退回熟悉度档位且按 6 档 `/5.0` 归一并把 confidence 降到 0.5
- **体验完善 / 机器验收**：`scripts/test_world_model_v2.py` S1 固定 20:00 修掉上午跑必挂的时间断言，新增 **S8** 锁模型 relationship_delta 建台账、本地兜底来源、六维优先读台账；**v2 7/7 PASS**（`eval/world_model_v2/runs/run_20261218_120923/report.json`，SHA256 `33B3DF76AD9962FC5AEC33DE234C83BA806DF07785E2CA8C3628D6A01D40C659`）、**v1 4/4 PASS**（`run_20261218_120922`，SHA256 `B0177D05CCB0BCEA5CB4706BF1272919934573BE74A0C3BBAE3DE76A7BEDE69B`）、`test_today_audit` 25/25、`test_proactive_gates` 17/17、`test_relationship` 11/11（改隔离临时库）、`test_emotion_character` / `test_memory_v3` 全过。新增 `scripts/eval_affect_online.py` 用隔离真实库副本跑当前 Ark `doubao-seed-character-260628` 三轮：**7/7 PASS**，`affect_events=3`（low/joy/warm 均 llm/model_inferred）、`affect_state=1`、`relationship_ledger=1`（warmth 0.56 / trust 0.56）、`fsm_state=joy 0.7`、六维 `recent_3_tone={'label':'happy','base_state':'joy'}, conf 0.8`、`relationship_warmth=0.56, conf 0.8`；报告 `eval/emotion_closure/runs/run_20261218_120951/report.json`，SHA256 `1916547115AEFB19FD420BA660FBF21D59A178BD02F031104B03F11E1E54BD59`
- **文档**：新增 `eval/world_model_explore/analysis_emotion_closure_20261218.md` 与 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-情绪与关系闭环排查与修复-20261218.md`；外部资料对照 FAtiMA Toolkit（ACM TiiS 2022，`https://dl.acm.org/doi/10.1145/3510822`）：情绪状态是多条带 type/intensity/cause/target 的活动情绪并随时间衰减，评估读取 RapportLevel，记忆/情绪/决策统一在角色内部闭环；本轮据此只做最小闭环，不引入 22 类 OCC 大改
- **讨论决策**：`familiarity._depth(session_id)` 只数当前会话、档位却是用户-宠物全局，历史上因此出现跨会话 `0→1→0` 回落（真实库最新熟悉度为 0）；本轮未动其语义，避免扩大改动，列为下一项；关系增量需后续 20+ 轮真实聊天抽查是否漂移；世界模型 70 分闸门仍不切线上
- **打包发布**：本轮未改前端/未重打 `web.pak`/未打新安装包，新修复待下个安装包进用户端；版本仍 2.1.23

### 2026-12-18 收尾交付：2.1.23 定版安装 + 迷你窗镜像补丁 + 视频遗留补齐（K243）
- **Bug修复**：`web/mini.html` 的 `showVid()` 在 `petVid.play()` 被后台标签页/自动播放策略拒绝时，原逻辑会执行 `packVideo = ""; showImg(packCover || builtinPath(curExpr));`，把当前形象包 idle 视频基线清空，导致迷你窗退回静态封面/头像；改为 catch 保留当前素材，新增 `resumeLiveVideo()` 在 focus / visibilitychange 时续播当前镜像视频。新增真实无头 Edge 双页面验收 `scripts/test_mini_mirror_ui.py`：同一 profile 打开 `shell.html?test=1` 与 `mini.html`，断言动作/状态镜像的 URL、`vidOn/imgOff/vidLoop` 一致，且迷你窗切前台后 `currentTime` 正常前进，**2/2 PASS**
- **Bug修复**：2.1.23 覆盖安装 `D:\DeskPet` 后仍残留旧版 Electron 55 个语言包与 `debug.log`（现象实拍：首轮安装后 `locales=55, debuglog=True`）；`packaging/installer.iss` 的 `[InstallDelete]` 增加 `{app}\electron\locales`、`{app}\electron\app`、`{app}\electron\debug.log`，重编安装包并再次覆盖安装后复查 `locales=2, debuglog=False`
- **体验完善 / 验证**：`scripts/test_action_lock_ui.py` 补桌面视口 `1280×900` 与 `Page.bringToFront`，修复无头默认视口过小导致 `startRoam()` 误返回 false 的环境问题；隔离安装版（8612）实跑迷你窗镜像 2/2、动作锁 3/3 PASS；最终覆盖安装后启动线上实例，`GET http://127.0.0.1:8600/api/health` 返回 `status=ok, version=2.1.23, build=20261217-2252, db=ok, messages=7268, llm=ark`，`/mini.html` 返回含 `resumeLiveVideo`
- **打包发布**：最终 `F:\DeskPetPacks\DeskPet-Setup-2.1.23.exe`（158,199,250 B / SHA256 `AB849458A91DBDB130A16F9671615A05E0F7E4DCE6FC7C125A90508989696092`），仓库 `dist\installer\` 同哈希；`web.pak` SHA256 `C7E09A6F80E1483E5747E92168471BDDD5632166E6870F9A7145B6FB254E49A7`（仓库根、`dist\DeskPet\_internal`、`D:\DeskPet\_internal` 三处一致）；已按偏好删除旧 `DeskPet-Setup-2.1.22.exe`、`F:\DeskPetPacks\_install_test`、仓库旧 `build`/`build_2.1.21` 与旧构建日志，F 盘只保留最新一个安装包
- **体验完善 / 世界模型影子审计**：真实库只读副本（7268 条消息、504 条主动，取 500 条回放）结果 `gate_allow=0/500`；拦截原因：冷却中 285、分数不足 110、连续没被接住降频 57、对方没在等回应 21、场域 sleep 17、今日预算 6、用户说过别提 4；10 分钟回复代理 45/500=9.0%；阈值 60 放行 41（3 条回复，7.3%），60/65 放行的回复率不高于被拦（9.1%）。根因：分数集中在 57.5–69.5 从未达 70；历史同会话间隔中位 76.7s（232 条 <90s）与新 90s 冷却冲突；`nudge` 回复率 34.5% 远高于 `fact` 7.8%。已归档仓库 `eval\world_model_shadow\`（报告/500 条 cases/分析/100 条人工标注抽样 CSV）；**代理不是人工真值、不得当准确率证据，70 分闸门暂不切线上硬拦截**
- **文档 / 宣传视频遗留**：新增第二期竖版封面 `F:\DeskPetPacks\宣传视频\第二期_声音\成片\封面_第二期_1080x1440.png`（49,551 B / SHA256 `616DD0A79B655A4637BD774942DDB8F347CE64F5BB1107F53E8DEE7AFB1BE540`）与 `work\make_cover.py`；新增第四期 15 秒短版 `F:\DeskPetPacks\宣传视频\第四期_形象\成片\小桌_第四期_形象_15s短版_1080x1920_v1.mp4`（1,763,135 B / 457 帧 / 15.233s / 1080×1920 / 30fps / H.264 High L5.0 / AAC 48k 单声道 / SHA256 `C38104D13AF6F19DF71C43B2EA0D5F480271B4960E430EDD691D852BB23837F7`），取原片第 1、3、5 句三段（15.23s），`ebur128` 实测约 −16.4 LUFS / 真峰值 −1.4 dBFS，`check_bind_short.py` **3/3 PASS**（短版切镜帧 0/138/320；源片句首 18/347/782 与 `lines.json` 偏差均 0 帧）
- **讨论决策**：`auto_outcome_replied_10m` 仅作行为代理，人工标注样本 `annotation_sample_100_20261218.csv` 尚未填写，校准前不宣称闸门有效；2.1.23 为本地定版安装，GitHub Release 上传仍需 classic token，当前只完成源码提交与本地包交付

### 2026-12-17 宣传视频第四期交付（K242）
- **文档**：新增第四期《形象和动作自己换》策划与脚本、多平台简介、抖音发布稿；成片 `F:\DeskPetPacks\宣传视频\第四期_形象\成片\小桌_第四期_形象_1080x1920_v1.mp4`（4,736,359 B / 44.500s / 1335 帧 / 1080×1920 / SHA256 `3ED97D6D0376D9BFA2C80A11F2F298D48D8A3C63B4531D9D5ACD3C6ED9F7ED49`）；封面 `封面_第四期_1080x1440.png`（51,325 B / SHA256 `B5D09D90EF3F42A6DDF80776D70A2E341A3DB4FF60F8FE83A425D46F2320EB65`）。策划 `947708ECD7CBB6E1A6C97DC80016EF1B4B1E14107F226FDD574EF41C5D71A83D`、多平台简介 `57DAF3F8B6876154CD4DE659ABF08936E89ECE60900EFF3542EFB19463C731FA`、抖音发布稿 `1811864404DC9313200C79325EBAD56866D4D464708C000A174E1F35F87C5E22`
- **体验完善 / 验证**：逐句口播 7 句 / 200 字（火宝女孩 `ICL_uranus_zh_female_huoponvhai_tob` +8），响度归一后成片 **−16.6 LUFS / 真峰值 −1.4 dBFS**，基频中位 292.7 Hz；`check_bind.py` 机器卡点 **7/7 PASS**（段首帧 `[18,165,347,539,782,929,1144]`，与句首偏差均 0 帧、≤±2 帧口径）；制作中修掉 4 处错误：PIL 浮点 alpha、首段 pre-roll 非暗场、桌宠动画只按首帧裁剪、字幕拆词（`png` 被拆成 `p/ng`）
- **文档 / 总总结**：`F:\deepseek哈尼斯  桌宠开发\小桌DeskPet_项目总结_20261215.md` 末尾新增「十二、2026-12-17 补记：今日工作总览（收尾 + 第四期）」（SHA256 `3E68AFCC43DC8F2E3971E9357E956F81E282DACD19BCAA7BE7C059485274C0F5`）；`F:\DeskPetPacks\宣传视频\宣传视频_总总结_20261215.md` 新增「十一、2026-12-17 补记：第四期《形象和动作自己换》」（SHA256 `78A754B6EE054ECED86A0236DDE945B2CDE9319C3147ABEBCCC24A66CFCB7729`）
- **讨论决策**：第 5 句「点一下立刻播且完整播完」限定为 K241 动作锁真实行为与无头 Edge 3/3 机器验收，真实手感待用户确认；不讲「90 套动画」「四槽点击绑定」「拖拽上传」「云端同步」；未做真机录屏与 15 秒短版切片；未打安装包，版本仍 2.1.23（视频物料独立于桌宠发版）

### 2026-12-17 收尾 · 迷你窗真刷新 + 动作锁 + 真实模型 A/B（K241）
- **Bug修复**：迷你窗热更新不生效的根因——发布版只要 `_internal/web.pak` 存在就永远走旧 pak，`tools_release.py hot` 拷到 `%APPDATA%\DeskPet\web` 的新 `mini.html` 根本没被服务端读取；`app/main.py` 新增「外部热更新目录比 `web.pak` 新则优先用外部目录」，并把最新前端同步到运行目录 `Local\DeskPet\runtime\web`、`Roaming\DeskPet\web` 和 `D:\DeskPet\_internal\web.pak`，重启后 8600 实际返回新版 `mini.html`
- **Bug修复**：动作反复被切——`playPackState(state, force)` 的 `force=true` 会绕过 `packVideoBusy` 直接 `stopFrames`；`playPackClip`/`playPackAction` 无动作锁直接顶掉当前动作；`pickEmotion` 无条件 `stopFrames`；巡游时任意键鼠/点击立即 `endRoam` 硬切当前姿势、位移按固定时长切走路循环。现在新增统一动作锁 `packActionBusy()`，忙时新状态只排队、播完（`onended`/兜底）再接；互动/后台小动作忙时直接让位；巡游改为软收回 `endRoamSoft()` 等当前动作播完，位移按走路视频整数圈对齐，不再半圈硬切
- **Bug修复**：`playPackAction` 播完不消费 `PACK_PENDING_STATE` 导致排队状态丢失，已补上；`finishPackOneShot` 也优先接排队状态
- **体验完善 / 真实模型验证**：`reply.py` 的 `bracket` 改用演出后方向，且 affect 校验失败时也总是剥离 JSON 块；`test_world_model_v2.py` 新增 S7 并 6/6 PASS；真实豆包 `ark:doubao-seed-character-260628` 与 DeepSeek `deepseek:deepseek-flash` 复跑 A/B，ON 第 2 轮均为 `emotion=angry 0.75`、`bracket=「（有点生气）」`，OFF 为 `happy 0.3`、无 affect JSON 泄漏
- **验证**：无头 Edge 真页面动作锁 3/3 PASS（状态动作强制切不中断、后台动作播完再接排队状态、巡游软收回不立即掐断）；迷你窗 CDP 真加载 `petVid.on=true`、`img.off=true`、播放形象包 idle 视频；全套回归全绿；新增 `scripts/test_action_lock_ui.py` 与 `eval/action_lock_ui_report.json`
- **文档**：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠迷你窗热更新根因与动作锁修复-20261217.md`
- **打包发布**：重打 `web.pak`（898 文件，SHA256 `59D01B74EA756BCFC82D4019C4E7A360D0594166FD3BC4BFE75AEF4FD34517B2`）并热同步安装目录；未打新安装包，版本仍 2.1.23（安装版后端仍是 12-15 的 Python，前端已生效）
- **讨论决策**：已安装版的后端（世界模型/演出层）需要下次打包才进安装目录；本轮先用仓库开发服务 + 真实模型验证，不把开发服务结果冒充安装版后端结果

### 功能新增
- **演出层驱动桌面动作（K240，2026-12-17）**：`performance.py` 玩笑反转优先给「有点恼/好笑」方向（irritated→excited→joy…，不反成 hurt）；`reply.generate_reply()` 强表演时把输出 `emotion/emotion_intensity` 映射为受控旧标签（irritated→angry 等，强度 ≥0.75）并返回 `performance`；`app/api/message.py` 与 `app/ws.py` 改用演出后的情绪与强度并随消息下发 `performance`
- **世界模型 v0.5 第三步 · 6 维状态快照与演出层接主链路（K239，2026-12-17）**：`app/core/user_state.py` 新增 `prompt_block()` 把六维压成「状态参考/关系/边界」自然语言；`app/core/context.py` 的 `build_messages()` 注入主模型 system prompt；`app/persona/performance.py` 新增按会话状态 `decide_for_session()`，并把连续强反转上限收窄为只压非反转（真正的玩笑/真相反转可在上一轮强情绪后立刻翻一次，同话题仍只翻一次）；`app/llm/reply.py` 在调用主模型前读上一轮 affect 状态、结合本轮检测判定 `joke/reveal/acute/normal` 调演出层，把方向提示写进 system prompt，并在返回值新增 `performance` 元数据（不改正文、不绕安全）
- **世界模型 v0.5 第二步 · 统一 6 维用户状态快照 + 情绪演出层 v0（K238，2026-12-17）**：新增只读 `app/core/user_state.py`，统一产出 `time / recent_3_tone / character_base / scene / relationship_warmth / boundaries` 六维（每维带 confidence/evidence_ids，无数据返回 None/0 不编造）；新增 `app/persona/performance.py`（`ActionBag` 最近 10 次未用优先、无选择时选最久未用；`decide()` 高反差触发、反转优先更有戏方向、同话题只翻一次、不连续两轮强反转、强表演后 45s/90s 回落窗口）；`app/tasks/decision_gate.py` 的 `features_from_db()` 写入 `user_state` 并接入边界拦截，影子审计 `features_json` 带六维快照
- **世界模型 v0.5 · 记忆 3+2 夜间整理（K237，2026-12-17）**：`app/memory/schema_v3.py` 新增 `memory_schemas`（稳定规律）、`memory_intents`（带到期时间的打算/承诺）、`memory_evolve_runs`（按日幂等游标）、`proactive_decision_audit`（主动开口审计）4 张表与索引；新增 `app/memory/evolve.py`（只读 active episodes/commitments：显式习惯词 1 条证据、隐式规律 ≥2 条证据否则进候选等待室；中文相对时间解析成 intent；过期 intent 自动降级成「曾计划：…」episode 并留 lineage；`correct_schema` 显式纠正 1 次即改并保留 `supersedes` 链，隐式冲突需 2 条独立证据；同日重跑幂等、所有写入进哈希账本）；`app/memory/policy.py` 把 active 且带证据的 schema/intent 注入 `<memory_data>`（标签「长期规律 / 近期打算」，过期/未决冲突/无证据自动过滤）；`app/memory/deletion.py` 删消息/节点时同步清派生证据指针，证据清空自动 expired；`app/main.py` lifespan 启动每日 03:00 后幂等调度 `evolve.start_scheduler()`
- **在场状态机（I-2）**：新增 `app/tasks/presence_state.py` + `GET /api/presence/state`。用 Windows `GetLastInputInfo` 读系统空闲秒数（只知道有无键鼠输入，不读屏、不读窗口标题、不读按键内容、不落库），叠加 专注陪伴 / 别打扰 / 全屏 / 深夜 四个闸门，输出 `active / idle / away / back / focus / quiet / sleep` 七态：离开 ≥10 分钟 → `away`（shell 切它打盹的 `sleep` 动作并显示「你离开了 · 它打个盹」）；回来 → `back` 亮 25 秒、30 分钟冷却内只问候一次（气泡短句优先于内心嘀咕，`wave` 或 `bounce` 动作）；手停 ≥2 分钟 → `idle`；非 Windows 或拿不到空闲时间一律 `active`（绝不误判离开）。shell 每 15 秒轮询一次
- **日记本「撕掉这一页」（删除权第 4 处入口，K204）**：`web/diary.html` 页脚新增「撕掉」按钮（只在真有一篇写好的日记时出现；空白页/已删页/未来日/待写日不露）。点开弹出确认卡：先调 `POST /api/memory/node/preview` 列出这篇写到的原话，默认**只撕这一页**——`POST /api/memory/diary/tear`（本机限定）立墓碑 `diary_suppress` + 删 `diaries` 行 + 清掉当天 `diary_marks` 批注和 `diary_archive` 归档，这一天不再重写、聊天记录原样保留；勾选「原话也一起删」才走 `delete_by_node` 把写进这页的原话（含语音录音）一起清。`diary.build()` 的返回值补 `session_id`；顺修墓碑判定顺序：`_suppressed` 提到「早于第一句话」之前，连最早一天的原话一起删后仍显示「这篇你删过」，不再被「那时候还没开始记」盖住
- **主聊天窗「删掉这一条」（删除权收尾，K206）**：`web/app.js`：每条已落库消息（含分段回复的每一段、语音消息）挂一个很小的「⋯」→ 菜单「复制这段 / 删掉这一条…」，桌面右键消息也开同一张菜单（点在链接上保留系统菜单），原长按气泡直接复制的手感不动。确认弹层复用 `.cm-box`（带语音的多一句「这条的语音也会一起删掉，不只是列表里看不见」）→ `POST /api/memory/delete/confirm` `{hard:true}`（本机限定）；只有 `deleted>0` 才把同 `data-mid` 的所有分段行摘掉并收掉空了的日子条，返回 0 时不动 DOM、提示「库里已经找不到」。配套：`appendSegment` 写 `data-mid/data-sess/data-audio`；`resolveAck` 拿到 `message_id` 后给刚发出的消息补入口；WS `message` 的 `message_id` 映射成 `id`；`/api/message` 渲染时带 `id: data.reply.message_id`；`app.css` 加 `.msg-act/.msg-more/.msgmenu`；`index.html` 里 `app.css/app.js` 缓存版本号 `20261213a → 20261216a`。另核实：`sweep_orphan_voices()` 已在夜间维护每日跑（`maintenance.py` 第 155–160 行），无主语音本就每天自动清，不用另做入口

- **作息 / 节日小习惯（J2）**：`web/shell.html` 每 60 秒看一眼钟，在固定时段用形象包已有动作演一段——早上 07:05–07:25 `stretch/greet`（伸个懒腰/早上好）、早餐 07:30–08:40 `eat/food`（吃早饭）、午餐 11:40–12:50 `eat/food`（吃午饭）、午休 13:00–14:00 `sleep/tired`（午休打个盹）、晚餐 17:40–18:50 `eat/food`（吃晚饭）；另接离线日历 `GET /api/pet/occasion`（`calendar.of()`，阳历固定节日/生日，农历表为空时不瞎猜），节日当天 09:00–21:00 有 `festival` 动作才放一次、`#faceTag` 显示节日名。每项每天最多一次（`localStorage: deskpet.habit.v1`）；离开/安静/专注/睡眠/巡游/正在播动作/页面隐藏时都不打扰，循环类展示 12 秒后回常驻状态；包里没对应素材就安静跳过。不攒聊天消息、不写库
- **互动记账（J3）**：新建 `app/core/interaction_notes.py`——摸头/戳了一下/点了点脚/拎起来/甩出去/双击逗了一下六类，只记种类与次数（夹到 1–5/次、单类上限 30），30 分钟没说话自动过期，文件 `data/pet_interactions.json` 可随时删；`app/core/context.py` 的 `build_messages()` 下次聊天时取走并拼一句【刚才的互动】提示（「只说一次、别展开、说正事或情绪重时不提、别编造」），取走即清空；`app/api/features.py` 新增 `POST /api/pet/interaction`（本机接口）与 `GET /api/pet/occasion`；`web/shell.html` 在摸头飘心、热区单击（head→摸头/body→戳/tail→点脚）、双击、拖拽拎起、甩出时上报
- **心情日历（J6）**：新建 `app/memory/mood_calendar.py` + `GET /api/memory/mood/calendar?month=YYYY-MM`。只读本机 `messages`（role='user'、status='normal'）用现有规则情绪识别 `persona/emotion.detect_emotion` 按东八区逐日汇总命中最多的一类（happy/calm/low/anxious/angry；全中性 calm 0.0 的天不涂色），同时返回本月写过日记的日期与标题；不调模型、不联网、不写库。`web/diary.html` 目录弹层新增第三个标签「月 历」：周一开头的月历格（`showMood/paintMood`，可翻上/下月、今天以后的格子不可点），有情绪的天按颜色涂格子并写情绪词，有日记的天写「有日记」+小圆点；点有颜色的日子直接翻到那一天日记；下方图例 + 说明「颜色只是按当天聊天里的情绪词猜的，供参考，不是诊断」。`setTab` 顺带在批注/月历页隐藏目录的「按月/按周」切换条
- **往年今天卡片（J7）**：新建 `app/memory/then_day.py` + `GET /api/memory/then?day=YYYY-MM-DD`。只读 local：按往年同月同日汇总 `episodes`（status='active'，每年最多 3 条）/ `diaries`（每年 1 篇标题+140 字摘录）/ `messages`（role='user'、status='normal'，每年最多 2 句原话；静音/已删不出现），按年份倒序返回；只在用户点开时读，不主动提醒、不写库。`web/diary.html` 页脚新增「往年」按钮 + `#thenBox` 弹层：一年一页（`thenPrev/thenNext` 翻页），分「那天的事 / 那天的原话 / 那天的日记」三段，点日记可跳到当天那一页；ESC/点背景/合上关闭；没有记录时显示「往年的这一天还没有留下记录」
- **今日小签（J8）**：新建 `app/core/daily_note.py` + `GET /api/pet/daily-note?day=YYYY-MM-DD`（缺省东八区今天）。纯本地确定性从 72 条短句池（48 条通用 + 春/夏/秋/冬各 6 条）按日期 SHA-256 选一张「一句它写的话 + 一个只读小问题」，不调模型、不联网、不写库，同一天永远同一张。`web/shell.html` 顶栏加纸页图标 `#navNote` + `#notePanel` 暖色纸条弹层（日期/星期、它写的话、灰框小问题「想一想（不用回我）」「一天就这一张 · 不打卡 · 不用回我」），点外面/ESC/× 关闭，与专注面板互斥；只在点开时读取，不主动弹
- **听歌陪伴（J4）**：新建 `app/core/music_listen.py` + `GET /api/music/now`；用 `winrt-Windows.Media.Control` 只读本机 Windows SMTC 当前会话的标题 / 歌手 / 播放状态 / 来源应用 id（不读音频、不联网、不写库、不保存历史；无会话、非 Windows、缺依赖安静返回空；2.5 秒缓存）。`requirements.txt` 补 `winrt-runtime` / `winrt-Windows.Foundation` / `winrt-Windows.Foundation.Collections` / `winrt-Windows.Media.Control` / `winrt-Windows.Storage.Streams`（仅 win32），`packaging/deskpet.spec` 显式列 winrt hiddenimports（自带 hook 收 `_table.pywinrt` 与组件 dll）。`web/shell.html`：`#musicPill` 侧栏歌名胶囊（♪ + 歌名 + 歌手；暂停时「已暂停 ·」半透明；× 收起这一首，切下一首再出现；`#faceMenu` 加「听歌陪伴（只读本机歌名，不联网）」总开关 `localStorage: deskpet.music.v1` 默认开），每 15 秒轮询（页面隐藏不轮询、回前台立刻刷）；切到新歌或由停转播且未在拖拽/巡游/专注/离开/安静/睡眠/一次性动作/心情或习惯动画中、包里有 `music` 素材时，用 `playPackState('music')` 播一次动作
- **周报（I-6）**：新建 `app/core/report.py` + `GET /api/pet/report?period=week|month|year&offset=0`（默认 `week`），替代最初的 `letter.py` / `GET /api/pet/letter` 方案。只读本地 `messages`（排除 `origin='peer'` 与已删）、`episodes`（active，按 `when_time`/`created_at`）、`diaries`（按 `day`，只取最近一篇标题截 28 字 + …）、`postcards`、`data/focus_log.jsonl` 完成记录，聚合「聊天天数 / 说过的话 / 新记住的事 / 写下的日记 / 寄出的明信片 / 专注陪伴 / 主动开口（含 10 分钟内接话次数）/ 深夜天数」；按东八区生成周（最近 7 天滚动）/ 自然月 / 自然年小结，offset 可往前翻 200 期；模板 + 种子 SHA-256 确定性选句，空档期也有温和文案；**不调模型、不联网、不写库、不摘录任何聊天原文**。`web/report.html` 暖色纸卡页：默认周、周/月/年切换、前后翻页、段落与数字卡片、复制全文「复制这份周报」、打印 / 存 PDF，390px 手机宽度可用。**入口只在设置**：`web/index.html` 设置面板新增「周报」字段和 `#openReportBtn`「打开周报」，`web/app.js` 私密入口 pairs 增加 `['openReportBtn','/report.html','deskpet-report','width=960,height=980']`，点开独立窗口；`web/shell.html` 顶栏不加信封图标、不加页面入口（与明信片信封 `#btnMail` 区分，主界面不出现）。重打 `web.pak`（I-6 单独重打）：896 文件 / 32,149,598 B（压缩后 30.66 MB）/ SHA256 `bce358594eda1543acb61be5fb832740c870088272017482d747b3da0c6103a8`；其后又并入本批 I-1/I-7/I-8/R3/通话态，最终包哈希见「打包发布」
- **透明桌宠窗（I-1，可选模式默认关）**：用户此前说过「窗口隐藏、只留桌宠」，本轮落地为独立透明置顶窗，不改「窗口内巡游不跨桌面」旧口径。新增 `web/overlay.html`（280×340 透明页，无背景、无边框；有 `idle` 形象包素材就直接播 alpha 视频，没有就退回头像/静态图；顶部气泡显示新回复并随情绪播 `talk_*`/`happy`/`bounce` 等状态，点一下摸头并记入 J3 互动记账，右键菜单「回到主窗口 / 摸摸头 / 收进托盘」，双击回主窗，按住形象拖动并用原子写记住位置）。`electron/app/main.js` 新增 `overlayWin`：`transparent/frame:false/skipTaskbar/alwaysOnTop/hasShadow:false`，默认 `setIgnoreMouseEvents(true,{forward:true})` 点击穿透，鼠标移到形象热区由页面 IPC 切回接收点击；`enterOverlay()` 先隐藏主窗与迷你窗，`overlay:show-room` 回来时恢复主窗；托盘菜单加「只留桌宠（透明置顶）」，shell 形象菜单里 Electron 下也露「透明桌宠 · 只留形象」入口，`preload.js` 暴露对应 IPC。不读屏、不联网、不写业务库
- **事件到期提醒（I-7）**：新增 `app/core/due_date.py` 谨慎识别中文短句里的将来日期（`2026年12月20日`、`12月20日`、`明天/后天/大后天`；刚过去的日期与非法日期宁可不认，只收未来 400 天内；月日跨年只在 120 天内），`app/memory/episode.py` 写事件时把 `due` 存进 `facets`（老数据无 facets 时 `proactive._due_event` 用事件发生时间回退再认一次）；`app/tasks/proactive.py` 新增模板 `event_due`「你之前说「{what}」，明天就是了。我替你记着呢。」，复用 `anniversary_reminder`（「纪念日 / 约定提醒」）开关与 12 小时频率闸门，前一天提一次并 `marks.set_once(eventdue:<id>:<due>)` 去重；不调模型、不新增页面
- **声音方位（I-8）**：新增 `web/sound_pan.js`（`DeskPetPan.panFor` / `play`）：按窗口中心相对当前屏幕中心的偏移算 ±0.55 声像（窗口在左偏左声道、在右偏右声道、居中不偏），用 Web Audio `StereoPannerNode` 平滑移动，失败静默退回原播放；`web/index.html`、`web/shell.html`、`web/mini.html` 引入，`app.js` 全部 TTS `audioEl.play()` 走 `DeskPetPan.play`，通话 `CALL.ctx` 复用同一图，shell 专注到点语音与迷你窗播放也接入；不改音量、不读内容
- **情绪说话 R3（代码叠层 + 素材自动升级）**：`web/app.js` 在 `audioEl` play/pause/ended 与 `speakBySystem` 前后通过 `postMessage({shellTalk:{on,emotion}})` 把「正在说 / 说完了 + 当前情绪」发给 shell；`web/shell.html` 收到后给 `#facebox` 加 `.talking`、显示 `#talkFx` 两帧嘴型节拍（200ms 三根音柱）与情绪粒子（开心✨ / 生气💢 / 低落💧 / 好奇❔ / 惊讶❕，`prefers-reduced-motion` 关闭动画）；若形象包有 `talk_happy/talk_angry/talk_sad/talk_curious/talk_calm` 之一就播对应状态，没有素材就保留当前底图并叠嘴型，不空等；TTS 结束/暂停自动收起并恢复常驻；`web/mini.html` 同步加 `.talking` 迷你音柱
- **手机通话态 · 电脑端（不依赖安卓壳）**：`app/api/features.py` 新增 `GET/POST /api/call/state`（`action=start|heartbeat|end`，只在本进程内存记 `active/started_at/last_seen/session_id`，15 秒无心跳自动过期，不落库、不保存录音）；`web/app.js` 通话开始上报 `start`、每 5 秒 `heartbeat`、挂断/关机器人 `end`；`web/shell.html` 每 3 秒轮询（页面隐藏不轮询），侧栏显示绿色小胶囊「☎ 手机通话中 mm:ss」并计时，结束轻轻飘一句「手机通话结束了。」；不弹窗、不切页、不改聊天区，桌宠照常按 `shellMood/shellTalk` 回应
- **记忆/情绪 3.0 工程验证原型（K220，默认未接线上主链路）**：新增 `app/memory/schema_v3.py`（10 张增量表 + episodes/deletion_audit 补列，老库首次迁移归一 `episodes.confidence`）、`app/memory/annotator.py`（标注 JSON 校验/来源信任/外部隔离/控制流隔离/boundary 仅限明说/承诺显式性）、`candidates.py`、`commitments.py`、`policy.py`（策略先于排序 + `<memory_data>` + `injection_audit`）、`forgetting.py`（血缘删除 + residual_count）、`ledger.py`（血缘 + 哈希链）、`app/persona/affect.py`（尾部 affect JSON 提取/校验/持久化/`emotion_guide` 滚动）、`scripts/test_memory_v3.py`；`context.py` 有 guide 才注入；`ladder.py` 权重升级为 `hits` + 状态机 + Pin/边界不衰减。**只验证工程链路，尚未接 reply.py 主回复、pipeline 异步标注、retrieve/context 主检索路径、Pin 维护保护位与 120 条三基线评测**
- **对话情绪状态机（K221，3.0 affect 链路，默认未接线上 reply.py）**：新增 `app/persona/emotion_fsm.py`（8 态：calm/joy/warm/excited/low/anxious/hurt/irritated；`crisis` 为保护态）：大模型只标注情绪，本地状态机负责迟滞（≤0.45 弱信号忽略、从 calm ≥0.60 直切、中等强度连续两次确认、跨正负极性 ≥0.80 才直切）、同态强化、`calm` 逐步恢复（两次或强度≤0.20）、3h 半衰期 18h 内回落、候选 15 分钟过期、危机 30 分钟保护期短路；`affect_state` 增 10 个 `fsm_*` 持久化列，新增 `emotion_transitions` 审计表；`affect.prompt_fragment()` 追加“情绪状态机·当前基调”自然语言提示（不含原始数值）；`scripts/test_emotion_character.py` 的 F01 纯函数/F02 落库/F03 老库副本迁移 3 项硬闸门 PASS
- **对话情绪状态机 · 曲线递进 + 时间惯性 + 角色底色（K222，升级 K221，仍只在 3.0 affect 链路）**：`app/persona/emotion_fsm.py` 改为闭环八态 `calm→warm→joy→excited→anxious→irritated→hurt→low→calm`，任意两态走闭环最短路（最多 4 步），Catmull-Rom 样条输出连续 `valence/arousal` 曲线，状态越锚点中点才切换；下一句的 emotion/intensity 与当前比较得出 `direction=rising/falling/shifting/steady` 并写入语气提示。反神经质：移动按真实秒数累计（每秒 0.006~0.016 锚点 × 角色速度），单轮最多前进 0.45 个锚点；非底色状态最短停留 25 秒 × settle（胆小 35 秒、活泼 22.5 秒），期间不切状态；3h 半衰期 × settle 回角色底色。角色底色新增 `TEMPERAMENTS`：balanced 平稳(calm)、lively 活泼(warm/0.16、正向敏、不记仇)、cautious 谨慎(calm、慢热、负面更当真)、timid 胆小(calm、易惊、退得慢)、witty 机灵(warm/0.12)、silly 呆萌(warm/0.16)、spicy 有脾气(calm/0.05)；`affect.py` 读 `persona.style_mode` 自动映射（balanced/witty/silly/spicy），`get_state`/`prompt_fragment`/`apply_affect` 传递底色，提示词写「角色情绪底色：活泼/谨慎/胆小…」。`schema_v3` 的 `affect_state` 追加 6 个曲线列（`fsm_target/fsm_route/fsm_route_pos/fsm_direction/fsm_valence/fsm_arousal`），共 16 个 FSM 列，幂等迁移在真实库只读副本上验证。验证：`scripts/test_emotion_character.py` 6/6 PASS（F01 闭环/时间/曲线/方向/最短停留/弱信号/半衰期/危机；F02 落库/提示/恢复/审计；F03 迁移；F04 角色底色敏感度/沉降/归处/映射；C01/C02 沿用）；证据 `eval/emotion_character/runs/run_20261217_local-e2b9a4e7/` report SHA256 `BF777A6A7EB89C9AF03AAE649D5317F94040FBA19BCBF9BDD5B7A6876192F11A`；报告 `F:\deepseek哈尼斯  桌宠开发\待完善\小桌情绪曲线与角色底色-20261217.md`。**未接线上 reply.py、未跑真实模型盲评、未打包；真实库未主动写入迁移，下次启动自动补列**
- **对话情绪状态机 · 急性冲击与玩笑/真相反转快车道（K223，升级 K222，仍只在 3.0 affect 链路）**：日常话语继续走曲线时间惯性，只有“有明确触发、能定位原话”才允许快速转场。① 急性事件：`intensity≥0.85` 且 `confidence≥0.80` 且 `cause_span` 非空且目标态不同，沿闭环最短路直接到目标，`reason=acute`、`direction=shock`，进 90 秒缓冲（缓冲期内再翻面需 ≥0.92 / ≥0.85），期间普通安抚不能马上拉回，缓冲结束后按曲线回落；② 玩笑/真相反转：`affect` 新增可选 `shift=joke/reveal`（也认 `affect.event_kind` 及别名；模型没标时本地仅对“开玩笑/玩笑/逗你/骗你的/不是真的”明确短句兜底为 joke），走反转快车道 `reason=reappraisal`、45 秒缓冲，仍记录闭环 route（伤心→窝火 `low→hurt→irritated`；窝火→开心 `irritated→anxious→excited→joy`），缓冲期内普通话语不能拉回，但再次明确反转可再次快车道；③ 提示词新增「情绪状态机 · 急性冲击后缓冲」，`schema_v3` 的 `affect_state` 追加 `fsm_acute_until`（FSM 列共 17 个）。验证：`scripts/test_emotion_character.py` 7/7 PASS（F01 无原因/低置信不瞬跳、急性 joy→low route、90 秒缓冲保持、缓冲后 `low→low→low→calm` 回落、玩笑 low→irritated→joy 两条 reappraisal；F05 真实 `apply_reply` 链路验证“哎呀，这是个玩笑”无 shift 字段触发关键词兜底、落库 `fsm_acute_until`、5 秒普通安抚保持 irritated、再 `shift=reveal` 到 joy）；证据 `eval/emotion_character/runs/run_20261217_local-aca07bea/` report SHA256 `5DE2DE9A98F81F88620E8F940B0D762BA3522E2C92A63F76A09AFEC37C6949D8`；报告 `F:\deepseek哈尼斯  桌宠开发\待完善\小桌情绪大起大落与玩笑反转-20261217.md`。**未接线上 reply.py、未跑真实模型盲评、未打包；真实库未写入迁移，下次启动自动补 17 列**
### 体验完善
- **迷你窗形象与主窗口同步（K239）**：`web/mini.html` 渲染优先级改为「当前形象包 idle 视频/图片/封面 → 无包时才用自定义头像 → 系统形象」；新增 `loadPack()` 在启动/focus/visibilitychange/storage/每 12 秒刷新 `/api/petpack`；`web/shell.html` 切形象成功后写 `deskpet.pack.changed` 通知迷你窗；重打 `web.pak`（898 文件，SHA256 `8FD86F35FC7EA34527A970C40F225905F9B98129DE5CB5671E27971AF41C4CA2`）并同步热更新目录
- **统一快照接入主动闸门影子审计（K238）**：每个主动时刻的影子审计记录现在包含 6 维用户状态快照（时间/近三句基调/角色底色/场景/关系温度/边界），便于回放时按状态归因；演出层纯模块已离线验收，尚未接线上回复与动作播放
- **主动开口薄闸门影子审计与回放（K237）**：新增 `app/tasks/decision_gate.py`——按报告顺序实现安全回访（尊重安静/专注/离开/睡眠硬场域）→场域/深夜/全屏→用户边界→到期窗口/接话 receptive/同话题重复→冷却 90s→日预算 3→忽略降频→70 分门槛，5+1 姿态卡确定性映射，`record_decision()` 无论放行/沉默都写 `proactive_decision_audit`（features+score+reasons+posture_card）；`proactive._fire()` 在文本清洗后、真实去重放行前调用 `log_shadow_fire()` 只记影子审计不改变发送；新增 `scripts/eval_world_model_shadow.py` 复制真实库到临时目录回放历史主动时刻并导出 `cases_*.jsonl`（`should_speak` 留空待人工标注）
- **角色性格放大（K221，俏皮/呆萌/有态度）**：新增 `app/persona/character.py`，给三个非平衡角色各写 598–629 字「角色内核」：一句话人设 + 3 条行为硬规则 + 点名禁用平衡版套话 + 2 组「普通版 vs 你这版」对比例子；`app/llm/prompt.py` 把内核放 system prompt 最前、自检放尾段（用户自定义 speaking_rules 仍在其后、安全底线最高）；`app/core/context.py` 的聊天临时换风格（俏皮点/呆萌点）也注入内核+自检；平衡模式不加内核，默认体验不变。提示词长度 7986–8124 字（≤10000）。**未跑真实模型盲评（本机无 API Key），不宣称“已经变化很大”**
- **鼠标逗它（J5）**：`web/shell.html` 在 I-4 互动块里加 `PET_TEASE` + `petTeaseTick`（每 500ms 查一次）：光标在形象卡 ±26px 内停稳约 0.95 秒、32 秒冷却之后，从 `poke / surprised / laugh / happy` 里轮着挑形象包有素材的动作播一次（没有素材就跳过），播完由 `playPackClip` 回常驻；拖拽/巡游/专注/离开/安静/深夜/一次性动作/心情或习惯动画/页面隐藏时都不打扰；`prefers-reduced-motion` 关闭；光标离开窗口或移动 >4px 才会重新武装。只在窗口内，不跨桌面；跟 J1 物理手感/J2 小习惯共用「别打扰」闸门
- **物理手感升级（J1）**：`web/shell.html` 形象卡拖拽改为弹簧跟手（rAF 弹簧 k=420/c=34，仍限 ±280/±200px），记录指针速度——慢放松手走「下落压扁 → 弹起 → 回原位」CSS 过渡；松手速度 >0.38px/ms 则甩出去（初速=速度×850 上限 ±1500px/s、重力 1500px/s²、撞边界反弹 ×0.55/0.5、落地/撞壁压扁回弹），最长约 1.6 秒后软弹簧滚回原位；拖拽/甩飞/回位期间 6 秒轮询不切动作。`#faceMenu` 加「物理手感（拖拽弹簧、甩出）」开关（`localStorage: deskpet.physics.v1`，默认开；系统 prefers-reduced-motion 时自动禁用并保持旧不启用行为），关掉后退回老的拖拽/回位手感
- **专注陪伴（I-3）**：`api/features.py` 新增 `GET/POST /api/focus/session`、`POST /api/focus/session/ack`；顶栏加时钟图标与 25/45/60 分钟面板。开始后走原「别打扰」闸门（`focus_until()` = 手动别打扰与专注时段取较晚；`frequency.can_fire` 自动不主动开口），`/api/pet/action` 在专注期间返回 `focus「陪你专注中 · 还剩 N 分钟」`；到点置一次 `done_pending`（不重复响），shell 弹「专注结束」提示卡 + 调 `/api/voice/tts` 说「到点了，起来走走吧。」（无语音 Key 退回 `speechSynthesis`）；完成一次记一行 `data/focus_log.jsonl`（只记时长与时间）
- **窗内互动升级（I-4）**：shell 形象卡里鼠标按住拖拽 → 形象被拎起（轻微倾斜、`faceTag` 显示「被拎起来了」）→ 松手先下坠再弹回原位，并播 `fear`（没有则 `bounce`）落地动作；拖拽移动超过 7px 才接管、松手后 420ms 抑制点击，不误触「点一下挥手」。鼠标在窗口里移动时形象做 2.5D 视差轻偏（±5px、±1.3°，只动 `#face/#frames/#petHits`）；摸头（点击头部热区或形象卡上 36% 区域）飘 5–6 颗代码画的爱心。`prefers-reduced-motion` 下整体不启用
- **无 Key 导览页（I-5）**：shell 新增只读导览弹层（记忆星图 / 日记本 / 明信片 / 事件树 四个标签，全部示例数据并标明「示例」，不写库）；`/api/onboarding/state` 的 `needs_key=true` 且本机没看过（`localStorage: deskpet.tour.v1`）时首启自动弹一次；顶栏加 `?` 按钮可随时重看
- **巡游动作整段播完再走（主诉：90 多个动作放不完、老被切）**：`web/shell.html` 的 `playRoamAnim` 改为返回 Promise：落点抽中的动作按原速（去掉 1.3 倍速与 1.3–1.7 秒硬切 `hold`）等到视频 `ended` 才走下一步，并带「时长 + 1.2 秒」超时兜底（读到 `duration` 后重设，最长 16 秒）；位移动作 `loop:true` 跟走路/漂浮循环同步。路线从 7 个 pose 压成「出门伸懒腰 → 落点 A → 落点 B → 回家」（大肥鱼一段 10.04 秒，一圈约 40 秒），回卡片后歇 18–36 秒再出门。另：`startRoam` 增加 `packVideoBusy()`/回程过渡期防重入，`endRoam.finish` 用 `ROAM !== R` 防旧回调踩新巡游，每步带 `ROAM_SEQ` 序号让旧视频 `ended` 作废
- **心情括号 → 形象动作自动绑定**：聊天回复带情绪时（`web/app.js` 在 `renderMessage` 新消息路径 `postMessage({shellMood})`，历史/补发不发），`web/shell.html` 收到后按 `MOOD_PACK_STATE` 映射播对应动作：开心/兴奋→`happy`（开心跃动）、有点生气→`angry`（傲娇生气）、有点低落→`low`（原地小憩）、有点累→`tired`（原地小憩）、想了想/好奇→`think`（深度思考）、有点惊讶→`surprised`（害羞惊讶）；`calm`（与待机同一段）或包里没配素材则不碰画面。一次性动作整段播完自动回常驻；循环类给 10 秒展示窗口（期间 6 秒轮询只更新右栏不切走）；`#faceTag` 同步显示情绪名。迷你窗 `web/mini.html` 同步接上（`setPet(expr)` 播情绪动作，播完/16 秒兜底回 idle 循环）

### Bug修复
- **迷你窗一直显示头像/旧形象（K239，用户反馈）**：`web/mini.html` 的 `setPet()` 把 `customAvatar` 放在形象包前面，且只在开窗时拉一次 `/api/petpack`，主窗口切换形象后迷你窗仍停在旧头像/旧包；已改为形象包优先、头像仅无包时兜底，并在 focus/可见性/storage/定时刷新包状态，主窗口切换时广播 `deskpet.pack.changed`；已重打 `web.pak` 并同步热更新目录，TestClient 实测 `/mini.html` 返回新版
- **`banned_word` 被当成「别提」导致主动开口被一刀切拦死（K238，真实库影子回放抓出）**：开发库存在 active 约束 `raw="不要说了", kind="banned_word"`，`user_state._boundaries` 把整个 `banned_word` 类都算 `dont_mention`，接线后影子回放 4 条历史主动全从「分数不足 57.5<70」变成「用户说过别提」；修复为只把 `topic/no_mention/dont_mention` 或原文含「别提/不要提/别再提/别聊/不许提」算边界，`banned_word` 只是用词替换不再拦主动开口；新增 S5 回归，影子回放恢复 4 条「分数不足 57.5<70」。另修初版 `build_snapshot` 不传文本时漏判最近用户「别说了」叫停，改为默认取最近用户原话
- **影子回放把当前主动消息算进“上一次主动/今日次数/忽略连击”（K237，验收阶段修掉）**：历史回放时 `decision_gate.features_from_db()` 查询未加时间上界，把当前这条 proactive 自己算进冷却/预算/ignored_streak，导致 4 条历史样本全被误判「冷却中」；已改为 `last_pro < now`、`last_user <= now`、`today_count <= now`、`ignored_streak < now`，修复后重跑结果变为「分数不足 57.5<70」4 条（样本仅 4 条，非线上准确率证据）
- **刚聊完关窗丢失最后一条消息的记忆标注（K235，2026-12-17）**：`annotator_runner` 把消息放在 20 秒合并窗口里，但桌面端正常退出走 `lifecycle.exit_now()` → `os._exit(0)`，跳过 lifespan；lifespan 停机段也没调 `flush_all()`，导致 `_PENDING` 队列随进程退出直接丢失（`flush_all` 全仓库 0 调用）。修复：新增 `lifecycle.flush_pending_annotations(timeout=6.0)`（守护线程限时冲刷，超时不卡关窗），`exit_now()` 在 `mark_clean/os._exit` 前调用，`app/main.py` lifespan 停机在 `db.close_conn()` 前调用。验证：子进程真实 `exit_now` 探针确认退出前处理了待标注队列；`test_today_audit.py` 新增 M3h 后 **25/25 PASS**（`eval/today_audit/runs/run_20261217_191757/report.json`，SHA256 `857F8DDB5D30F2FFDF726C3CE9735F3D01652D49A3C67938B4DCBCA8F317854A`）；`test_memory_v3.py` 8/8 PASS（report SHA256 `754656538ED92A194779785303691E6A5CCD1A5A7446E577ED15080BF89503E8`）。未打安装包、版本仍 2.1.23；未改前端/未重打 web.pak
- **候选记忆「确认」不生效（K234，2026-12-17）**：记忆页点「确认」时，模型给出的 `category/facet/value` 原被埋在候选 `payload.raw` 里，`resolve_candidate` 只读顶层字段，导致低置信画像候选和无/有 facet 的旧候选全部报 `profile_needs_facet`，永远停在 pending；另外 `event/pending/insight/commitment` 候选确认后只改状态没有真正写入记忆。修复：标注器在写候选时把 `category/facet/value` 提升到 payload 顶层；`candidates.profile_fields_from_payload()` 兼容旧嵌套 `raw/raw.payload`；`resolve_candidate(..., facet/category/value=...)` 支持确认时补填标签并真正物化（画像→`user_profile`、事件/洞察→`episodes`、承诺→`episodes(state=promise)`+`commitments(open)`）；API 返回 `needs_facet` 并接受补填字段，错误改中文提示；`web/memory.html` 给缺 facet 候选项加标签输入框。验证：新增 M3g 后 `test_today_audit.py` **24/24 PASS**（`eval/today_audit/runs/run_20261217_190833/report.json`，SHA256 `5B987D2A4CC188E5F6AA0B3E273358A9B5B7567A6AD227A042404CAEF6074829`）；`test_memory_v3.py` 8/8 PASS；`test_emotion_character.py` 7/7 PASS；重打 `web.pak`（898 文件，SHA256 `9CB876E11B169C395B60F70F51B0BB52C9B36F4826EAB29FB9EBA0F7F0D45755`）。未打安装包、版本仍 2.1.23；界面未真机点选，逻辑有隔离测试覆盖
- **情绪 2.0 / 状态机 / 急性反转线上完全没生效（K225，本轮审计抓到的最大根因）**：修复前 `app/llm/reply.py` 的 `generate_reply()` 只走旧的 `emotion.detect_emotion` + `emotion_state.update_emotion`，全仓库没有任何线上调用 `affect.apply_reply/apply_affect`；同时主模型也从未被要求输出 affect JSON，导致 `context.py` 注入的 `prompt_fragment()` 在真实聊天里永远是空串。现在 `reply.py` 在 system 尾部追加隐藏标注指令（`affect.AFFECT_INSTRUCTION`），回复后用 `apply_reply` 剥离受控 ```json affect 块并写状态机；主模型不按格式输出时用 `affect.apply_local_text` 本地兜底（含“开玩笑/骗你的”等纯玩笑短语 → `shift=joke` 走 `reappraisal` 快车道）。`apply_local_text` 初版变量名 `_aff_mod` 拼错被新审计测试抓出并已修正。证据：`scripts/test_today_audit.py` A01/A02/A03 全 PASS，`eval/today_audit/runs/run_20261217_103345/report.json`（17/17 PASS）
- **记忆 3.0 标注器仍未接线上（K225，如实记录不虚报）**：`annotator.ingest_annotation` 在 `app/` 内 0 个调用方，隔离验证通过不等于线上生效；本轮不盲目硬接，留待“主模型/独立标注 JSON + message_id 归属 + 失败补偿”设计完成后接主链路
- **心情日历语义上限**：仍按旧 `emotion.detect_emotion` 关键词识别，隐含情绪（如“我考上了”）不涂色；属当时“纯本地不调模型”的保守设计，非接线 Bug，后续可优先读 `affect_events` 的大模型标注
- **角色分卡里有条款互相打架（K221）**：`app/persona/witty.md` / `silly.md` 第 111–115 行仍保留默认卡的「你是哪种人（优先级高于前面所有风格条款）：健谈、开朗、话多…」，把呆萌迟钝压回健谈伶俐、把俏皮拉回默认小桌。已把该段落改成只补充底色、明确「与角色卡/角色内核冲突时以角色卡为准」，`silly.md` 的「健谈开朗/话多但不压人」改为「心热主动、节奏按角色卡慢半拍」；`C01-character-prompt` 断言旧冲突句已消失
- **退出必抛 NameError + 换数据目录旧连接不重开**：`app/db.py` 的 `close_conn()` 一直引用不存在的全局 `_conn`，应用退出（TestClient 退出/关服务）必抛 `NameError: name '_conn' is not defined`（此前测试都要带着这条报错收尾）。现在按线程连接表 `_all_conns` + 代数 `_gen` 管理：`close_conn()` 关掉本进程打开过的全部连接、`_gen += 1`、`_inited = False`；别的线程下次 `get_conn()` 发现代数变了自动重开，重开后在新库上重跑幂等建表/迁移（设置页「搬家换数据目录」也受益）。`app/api/settings.py` 换路径逻辑不用改
- **版本号单一真相源不一致**：`app/version.py` 停在 2.1.21，而 `packaging/installer.iss` 已是 2.1.22，导致已发布的 2.1.22 安装包在 `GET /api/health` 里自报 2.1.21。两处已同步到 **2.1.23**，下次打包生效；按决定不重打已发的 2.1.22
- **httptools 日志噪音（K205）**：打包环境没装 httptools，uvicorn 默认 `http="auto"` 会先试 httptools、失败后每条新连接往 app.log 打一行 AttributeError。`run.py` 启动参数显式 `"http": "h11"`（`uvicorn.Config(..., http="h11").http == "h11"` 已验证），不再刷日志
- **切换数据目录/新库后 `messages` 缺音频列（K220 工程验证发现）**：`app/memory/store.py` 的 `_ensure_audio_cols` 原来用进程级 `_audio_cols_ready` 只补一次；`close_conn()` 换库后新库若没补过列，`save_message` 会报 `table messages has no column named audio`。改为每次按连接 `PRAGMA table_info(messages)` 实际列集合幂等补列（测试切临时库复现并验证通过）
- **画像既有回归 2 条（K220 工程验证发现）**：`app/memory/user_profile.py` 的 `_ONE_CHAR_OK` 把宠物键写成 `("B1","宠物")` 导致“我养了一只猫”被单字闸拦掉，补 `("B5","宠物")`；常驻地规则补“我现在在合肥”这类 `我现在在+地名(句末)`，`test_profile_gate.py` 回到 12/12

### 文档
- **演出层驱动桌面动作 + 真实模型可用性核查报告（K240，2026-12-17）**：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠演出层驱动桌面动作与真实模型可用性核查-20261217.md`（SHA256 `B1E087E89D394069EE8375A92B1565FF24FFFE1D11863187080C80AC760E8D76`）；v2 验收 5/5 PASS（S6 新增动作情绪断言）、回归全绿；核查发现当前激活 deepseek key 为占位 `sk-fake-for-test`、probe=False，qwen 配置端点不匹配也 probe=False，真实联网 A/B 做不了，待填可用 Key；未打安装包、版本仍 2.1.23
- **迷你窗形象同步修复 + 演出层线上接线报告（K239，2026-12-17）**：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠迷你窗形象同步与情绪演出层线上接线-20261217.md`（SHA256 `57EEF45365E32EF4BCA2C6EC44C805AF4C468B4831602203686567E52C0A8D44`）；v2 验收 5/5 PASS（含 S6 主线接线）、回归全绿、真实模型 A/B 与真机点选边界见报告；未打安装包，版本仍 2.1.23
- **桌宠世界模型 v0.5 第二步验收报告（K238，2026-12-17）**：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-v0.5第二步验收报告-20261217.md`（SHA256 `B6FF7B7031E8DB02A7642F57625AF4DFB072AE936DFA5AE59A10D39863B9BA6B`）；隔离验收 4/4 PASS、回归全绿、影子回放局限与下一步见报告；本轮未改前端、未重打 `web.pak`、未打安装包，版本仍 2.1.23
- **桌宠世界模型 v0.5 落地验收报告（K237，2026-12-17）**：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-v0.5落地验收报告-20261217.md`（SHA256 `57F74F326059DF15FCCDE3593AB6692273E2FED61454526A66F91FB0A6B6F678`）；新增/修改文件哈希、验证与影子回放局限见报告；本轮未改前端、未重打 `web.pak`、未打安装包
- 今日完善项逐项验收与根因报告（K225，2026-12-17）：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌今日完善项逐项验收与根因报告-20261217.md`；审计脚本 `scripts/test_today_audit.py`；机器证据 `eval/today_audit/runs/run_20261217_103345/report.json`（17/17 PASS，SHA256 `9435E8F1CFA5BA12CDDC328EBCCCFB0E83EE54CD4BD01374E95CCC5B5E8D1799`）；原有 `test_emotion_character.py` 回归 7/7 PASS（`run_20261217_local-5534af06`）；未打包、未发版
- 新增本 CHANGELOG；README 补更新记录入口；`docs/Git-仓库使用说明.md` 补发版节奏与发布流程
- README 版本段对齐 2.1.23（标注未发布），下载与说明书链接改指 `releases/latest`，删掉写死的 2.1.21 SHA256 改为「以 Release digest 为准」，打包示例目录改 `dist_2.1.23`，「私有仓库」更正为已公开（MIT）
- 外部桌宠调研对比与改进候选（2026-12-16，只调研未改码）：`F:\deepseek哈尼斯  桌宠开发\待完善\外部桌宠调研对比与改进候选-20261216.md`；变更总账 K196
- 隐窗桌宠 / 小米语音遥控器 / 情绪说话动画 调研（2026-12-16，只调研未改码）：`F:\deepseek哈尼斯  桌宠开发\待完善\隐窗桌宠_语音遥控器_情绪说话_调研-20261216.md`；变更总账 K200
- 手机通话态（悬浮胶囊 + 电脑端桌宠通话态）/ ESP32 实体小组件（小智 xiaozhi-esp32 生态）调研（2026-12-16，只调研未改码）：`F:\deepseek哈尼斯  桌宠开发\待完善\手机通话态与ESP32实体小组件_调研-20261216.md`；变更总账 K203
- 桌宠与情感陪伴补充调研（大肥鱼 DSH 生态新功能 + Coopanion/OpenPets/BigBlueFish/DoroPet/QQ宠物/LOVOT 等 + GitHub 有趣项目，2026-12-16，只调研未改码）：`F:\deepseek哈尼斯  桌宠开发\待完善\桌宠与情感陪伴补充调研-GitHub与大肥鱼生态-20261216.md`；变更总账 K207
- 记忆/情绪系统 3.0 改良设计 v2（2026-12-17，只改设计未改码；二次全网检索验证后补 VMG 五原语、来源信任/外部隔离、验证遗忘、三组基线评测、情绪四步判断、用户 Pin、承诺不空口，追加第 16 节验证逻辑闭环，并按用户定调把情绪链改为主模型逐句理解并自动补进情绪提示词）：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆系统3.0改良设计-20261217.md`；变更总账 K217、K218、K219
- 记忆/情绪 3.0 工程验证报告（2026-12-17，P0 垂直切片 8/8 硬闸门通过、verdict=warn 未做发布评测）：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆系统3.0工程验证报告-20261217.md`；机器证据 `eval/memory_v3/runs/run_20261217_0f0d12906936/report.json`（SHA256 `52852FB3B80FC1AEB1056BB1E06D1B315AB7BE5F936415C9F9867915B3E260F2`）；变更总账 K220
- 情绪状态机与角色放大方案验证报告（2026-12-17，5/5 硬闸门通过；角色提示词层验证通过、真实模型盲评未测）：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌情绪状态机与角色放大方案-20261217.md`（SHA256 `D358AD69BAD1F308BAE59F973D7D4F1F92FACBAEDDF1D25B88440A10C8AC5DAA`）；机器证据 `eval/emotion_character/runs/run_20261217_local-1bf8b562/report.json`（SHA256 `82E9FFDE5DBC08583EB4DD042AA9DE80BF33157433D42CA89C4A1EA42BA3A1E4`）；变更总账 K221
- 桌宠「世界模型」外部资料调研与落地路线报告（K224，2026-12-17，只调研未改码）：对照 Hy-Memory 2.0/DCPM 双系统分层记忆、Hermes Agent 技能自修订、Generative Agents 三因子检索与反思溯源、Pet Mochi 显著度闸门、CTEM/Auri 21 天情绪闭环、DiscussLLM/Chime In 主动时机、H2HTalk 陪伴评测等公开资料，提出「3+2 层记忆 + 5+1 张姿态卡 + 薄闸门离线回放 + 夜间整理 + 反馈校准」四阶段路线图与验收指标；报告 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-外部资料调研与落地路线-20261217.md`（SHA256 `1456124A6C55C57288F7C04C40B0319CA3288BE61B724F91684875FF046F6308`）；未改业务代码、未打包
- **桌宠世界模型深度研究探索报告（K236，2026-12-17，只调研/离线实验，未改业务代码）**：复核原报告来源（Hy-Memory L0–L7 与 `evolve()` 只在 ultra、Pet Mochi 0.4/0.3/0.3 权重与 70/90s、Generative Agents 权重为手调启发式、PITCH 46.4% 过早且 93% 理由只谈 relevance、Hermes 精确触发阈值未在官方文档核实），补搜 ReFind/PGMem/TencentDB Agent Memory/PAIR/openreverie 五个新方向；对照现有 `deskpet-server`（已有 messages/episodes/user_profile/summaries/candidates/commitments/affect/emotion_fsm/proactive 规则与审计，缺 SCHEMA/INTENT 夜间整理、统一 6 维状态快照、5+1 姿态卡、薄闸门审计、演出层）给 v0.5 设计与三步路线；新增隔离探索脚本 `scripts/explore_world_model.py`（41 条契约场景 + 消融 + 洗牌袋模拟，脚本 SHA256 `F7101E23A32A4791984EA83DB12A8A9D418AFE8AD8C48D6767CBB13795CA0439`，证据 `eval/world_model_explore/report_20261217_192822.json` SHA256 `D9E7C91065FDA8619E1BCEBAE23244A995DE8AF611D4E8F1935D2CF808DE828D`；契约集 41/41 仅证机制自洽，非线上准确率；动作选择「最近10次未用优先」最近10次重复率 0% vs 真随机 55.33%）。报告 `F:\deepseek哈尼斯  桌宠开发\待完善\桌宠世界模型-深度研究探索报告-20261217.md`（SHA256 `A7F25FABAAB928092DB74B5DA847CF176C37E75A75FF57FEEFA3BA02D9E4A3AB`）；未打包、版本仍 2.1.23

- **心情日历接入大模型情绪标注（K227）**：`app/memory/mood_calendar.py` 优先读取本机 `affect_events` 里主模型给出的情绪事件（source='llm'、confidence>=0.55、非危机），joy/warm/excited→happy、low/hurt→low、anxious→anxious、irritated→angry；`calm` 不涂色；某天无模型标注才退回关键词规则；每日条目新增 `source: llm|rule`。`web/diary.html` 月历说明同步改为模型理解优先；重打 `web.pak`（898 文件 / SHA256 `D2B39B8C81111D877A145028252002476EDB6BA3922106D5E4169FE907959F06`）。审计新增 J6b，总 18/18 PASS；真实模型 qwen-plus 用“我考上了”→joy 0.75→日历 happy/llm 端到端通过。仍只读、不调模型；未打包安装包、版本仍 2.1.23
### 文档
- **真实大模型验证情绪链路与角色放大（K226，含加固复测）**：新增 `scripts/eval_real_model.py`（真实 `generate_reply` + 隔离临时库 + 进程内切换模型，不改用户设置）：① 情绪链路 5/5 PASS（被骂→low acute、考上→joy、紧张→anxious、吃面→calm 不误触、分手再反转→模型自己标 `shift=reveal` 走 `low→joy reappraisal`）；② 角色四选一盲评生成 qwen-plus、裁判 qwen3.7-max，**22/24（91.7%）**，对照 25% 随机基线，四角色在真实模型下已明显拉开；仅“嗯，还行吧”中性短句 spicy 输出偏温和被裁判与 balanced 互换，暴露 spicy 内核在低信息输入下约束不够硬；Kimi kimi-k3 因禁 temperature 400/429/空 content 未用作裁判。报告已补第 5 节，证据：`eval/real_model/runs/run_20261217_115244/report.json` SHA256 `CF5828A75781A9CCC79E75E48B3EA574B1CA6455A7A5E1A01E8AEEBCD7BEB069`；`eval/real_model/runs/run_20261217_115756/report.json` SHA256 `4369645DC4C4A1F9E18F4C88FCCD07D1BFF50D6734D19901814EAD803E21DEBC`；脚本 SHA256 `33CF3D1F62E64BBD1D8221B2C9A18AE586DE5D9C5556CF746F2CFC5A2A2FE40B`；报告 SHA256 见总账。按首轮发现的边界加固 `app/persona/character.py` spicy 内核（敷衍/中性短句硬规则+示例），17/17 与 7/7 回归通过，复测盲评 **24/24**（`run_20261217_120158/report.json` SHA256 `74154E299EAA1A32868EA6B01AA56633BAD6EA27C6152EE32D83DD342675ED98`）；spicy 复测沿用了新示例句式，泛化仍需更多探针。**未打包、未升版本（仍 2.1.23）**

### 打包发布
- **K239（2026-12-17）**：未打安装包、未升版本（仍 2.1.23）；因改前端重打 `web.pak`（898 文件，SHA256 `8FD86F35FC7EA34527A970C40F225905F9B98129DE5CB5671E27971AF41C4CA2`）并同步热更新目录
- **K237（2026-12-17）**：未打安装包、未升版本（仍 2.1.23）、未重打 `web.pak`（无前端改动）；待攒批发版
- （安装包仍按新节奏攒一波再打包上传；下一个包即 2.1.23）
- 开发静态包 `web.pak` 已按最终源码重打：898 文件（新增 `overlay.html`、`sound_pan.js`，移除 `letter.html`）/ 32,158,603 B / SHA256 `6c0031feed36e2bb9581b06e39eac73f187f29b40a688d11dfb655659960fe5d`；2.1.23 安装包未打、未发版

### 讨论决策
- **2026-12-17 K237 落地口径**：记忆 3+2 先用确定性规则 v0 上线夜间整理（不调 LLM，避免自强化错误），夜间 LLM 归纳留待后续；真实库影子回放当前仅 4 条历史主动样本且 `should_speak` 未标注，**不得当准确率证据**，下一步从更多日志抽 60–100 条人工标注后再调阈值；姿态卡/情绪演出层（最近未用动作袋、同话题只翻一次）尚未做
- 不再「改一次传一次」GitHub；改为攒几天批量发版
- 已发布的 2.1.22 包内版本号错误不重打包，随 2.1.23 一起修
- 2026-12-16 用户拍板：调研里的 **I-2 在场状态机 / I-3 专注陪伴 / I-4 窗内互动 / I-5 无 Key 导览** 四项全做，进 2.1.23；**I-1 透明桌宠窗、小米语音遥控器绑定、情绪说话动画** 先做调研与探路，不直接动窗口层
- 2026-12-16 用户新方向：**手机「通话态」**（像打电话一样、切出去只飘一个通话胶囊、电脑端桌宠保持正常用通话代替聊天）与 **ESP32 实体小组件**（带屏带喇叭带麦克风、后期接身体）都要做，但先调研方案；**巡游动作整段播完**与**回复心情括号→窗内播对应动作**当场批准、直接进 2.1.23

- 2026-12-17 继续完善：先做纯前端 / 纯本地的 **J5 鼠标逗它、J6 心情日历、J7 往年今天卡片**，顺手修 `db.close_conn` 旧账；**J4 听歌陪伴**要读 Windows SMTC（build venv 里没有 `winsdk/winrt`，需先装依赖做半天 spike，本轮未动）、**J8 今日小签**仍备选；2.1.23 继续攒批，未打包
- 2026-12-17 继续往下做：补完 **J8 今日小签、J4 听歌陪伴**（SMTC 已用本机媒体会话实测通过），J 候选表 8 项全部落地；2.1.23 继续攒批，未打包、未发版；下一候选 I-6 周报（2.1.24 首选）
- 2026-12-17 继续：落地 **I-6 周报**（合并旧账 A1 本地周报与第 29 条一封信的初版）；随后按用户纠偏——明信片已有信封入口，去掉「一封信」叫法和主窗口 `#navLetter` 信封图标，改名「周报」并只放到设置面板里（独立窗口）。模板生成、不调模型、不联网、不写库、不摘录聊天原文，进 2.1.23 未发布批次；2.1.23 继续攒批，未打包、未发版
- 2026-12-17 用户追加：本轮调研出来、能做出来的功能全部落地，不遗留、不中途再问；硬件/原生壳等本机无法真机验证的边界需如实说明
- 2026-12-17 追加落地结果：外部调研剩余 **I-1 透明桌宠窗、I-7 事件到期提醒、I-8 声音方位**，隐窗调研 **R3 情绪说话**，手机调研里不依赖安卓壳的 **电脑端通话态胶囊** 全部实现并验收；**小米蓝牙遥控器原生 BLE 绑定 / Android 原生壳（切后台锁屏常驻麦克风 + 系统悬浮胶囊）/ ESP32 小智实体板** 需要对应硬件或安卓工程，当前环境无法真机验证，未伪造完成，留待硬件到货后接续。I-1 作为托盘/形象菜单里的可选模式，默认不启用，不推翻「窗口内巡游不跨桌面」旧口径


---


### 功能新增（K228 记忆 3.0 线上接入与自更新，2026-12-17）
- **记忆 3.0 标注器接入线上流水线**：`app/memory/pipeline.process_user_message()` 在规则抽取前调用 `annotator_runner.schedule()`；同一会话 20 秒内的消息合并后调 `client.audit_chat(prompt, max_tokens=600)` 让大模型输出结构化记忆 JSON，经 `annotator.ingest_annotation` 的原话定位/来源信任/转述降级/外部隔离/控制流隔离后写入 `episodes/user_profile/memory_candidates/commitments`。无 Key、超时、坏 JSON 全部 fail-open，不阻塞主聊天与规则路径；`settings.memory.annotator.enabled=0` 可关。
- **自维护：候选记忆中 30 天自动过期**：`candidates.expire_stale_candidates()` 把超过 30 天的 `pending` 候选改为 `expired` 并逐条记 hash-chain 账本；`maintenance.decay_and_archive()` 夜间维护调用。隔离区 `quarantined` 保留不删，参考 PreCoMem 的 PROFILE 等待室思路。

### Bug修复（K228）
- **模型 JSON 被默认 64 tokens 截断**：真实 qwen-plus 首跑 `bad_json`，根因 `audit_chat` 默认 `max_tokens=64`；`audit_chat` 增加 `max_tokens` 参数，标注器传 600。
- **新标注画像与既有画像重复**：新增 `_covered_by_active_profile()` 归一“我叫/我住在”等前缀后去重；无 `payload.facet` 的 profile 只进待确认候选（`profile_needs_facet`），不直接写生效画像。
- **同消息普通事件重复**：`_episode_exists` 对普通事件按同 `source_ids` 判重；`boundary/promise` 不走該去重，边界/承诺保留。
- **过时测试修正（非产品 Bug）**：`test_memory_v3.py` E01 适配真实库已幂等迁移，允许 `first_v3=False`。

### 体验完善（K228）
- `scripts/test_today_audit.py` 新增 M3b（线上标注器 20 秒合并/落库/去重/fail-open）与 M3c（候选 30 天过期不误伤新候选与隔离区），全量 **20/20 PASS**；`test_memory_v3.py` 8/8 PASS；`test_emotion_character.py` 7/7 PASS；真实 qwen-plus 端到端成功（5.07s，画像不重复，事件+边界落库，候选为空）。

### 文档（K228）
- 新增调研与验收报告：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆3.0线上接入与自更新调研-20261217.md`（含 PreCoMem/Reglos/Pet Mochi/Mellow/xiaokeai/N.E.K.O./Coopanion 对比，ESP-VoCat-S31/StackChan/Shanmao Bot/OLAF/旧手机硬件路线建议，未真机如实标注）。

### 打包发布（K228）
- **未打包安装包、版本仍 2.1.23**；本轮未改前端、未重打 web.pak；真实模型验证全部用临时库，未污染用户库。



### 功能新增 / 体验完善（K229 记忆 3.0 注入主路径 + 候选确认闭环，2026-12-17）
- **检索策略层接主聊天上下文**：`app/core/context.py` 的 `build_messages()` 默认使用 `policy.build_injection()`（策略先于排序、模型推断/外部/未决冲突隔离、`<memory_data>` 数据块、写 `injection_audit`），`meta["memory_v3_audit_id"]` 回传审计 ID；`settings.memory.v3_inject=0` 可回退旧 `_build_memory_block`；策略异常也回退旧块；策略成功但无相关记忆时保持空，不回落旧块。
- **候选记忆确认/拒绝闭环**：`candidates.resolve_candidate()` 支持确认/拒绝；确认 profile/preference 必须带 facet，生效写入 `user_profile` 并顶替旧值、记哈希链账本；新增 `GET /api/memory/candidates` 与 `POST /api/memory/candidates/resolve`（本机限定）；`web/memory.html` 新增「等你确认的」区块（含原话、确认/不对按钮）。
- **回归与证据**：`test_today_audit.py` 新增 M3d（策略注入进入上下文、模型推断不绕过、审计落库）与 M3e（候选确认/拒绝闭环），总 **22/22 PASS**；`test_memory_v3.py` 8/8 PASS。重打 `web.pak`（898 文件 / SHA256 `E3B6EC98D000CD778030D8A203B596875AE8750B0EB0C0F9796C86931684A989`）。**未打包安装包、版本仍 2.1.23**；界面未真机视觉验收。



### 体验完善 / 功能新增（K230 记忆 3.0 注入 A/B 实测 + 情绪×记忆联动，2026-12-17）
- **真实模型 A/B 实测**：同一人格、同一数据库、`qwen-plus` 回答 + `qwen3.7-max` 盲评，只切 `memory.v3_inject=0/1`：旧注入 5/9 通过、静态块泄漏 4 题、回答真实泄漏 3 题；新注入 9/9 通过、静态块泄漏 0、真实泄漏 0；system 平均 8372→8401 字，成本几乎不变。根因：旧检索不看 principal/source_kind/state（把 model_inferred/peer/archived 塞进提示词），且表层只选 1 条导致 C1 漏召回；新策略层全部拦下并召回“团子”。脚本 `scripts/eval_memory_ab.py`，结果 `eval/real_model/runs/run_20261217_174415_memory_ab/memory_ab.json` SHA256 `F1D8724F3E9FA0D028BAA95B55FE21FCD59723014E5A65258E00A32643B40193`。
- **情绪×记忆联动**：`annotator_runner._affect_hint_for_message()` 只读取该消息最新 `affect_events` 情绪快照；`annotator.ingest_annotation(..., affect_hint=...)` 写入 `episodes.emotion/intensity/valence/arousal/cause_span`（不重复应用情绪状态机）；规则路径先建的 `emotion` 为空事件也会被补齐；策略检索按当前 `affect_state` 同频情绪给 0.10 权重，避免情绪劫持相关性。
- **验证**：`test_today_audit.py` 新增 M3f 后 **23/23 PASS**（`run_20261217_174939/report.json` SHA256 `85DAACCF998427B51C0C9F306D78FE2F8C82440810E604D03A56BBECC384761A`）；`test_memory_v3.py` 8/8 PASS。报告：`F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆3.0注入A/B实测与情绪联动报告-20261217.md` SHA256 `31545B3F549D372DA4D6337A6C70064932E407F698C7F770DD3BFEA0B852537E`。
- **未打包安装包、版本仍 2.1.23**；A/B 用临时库；C3 的“提过好几次”属回复层幻觉不影响隔离结论。


### Bug修复 / 体验完善 / 功能新增（K231 超长对话压力测试与迭代修复，2026-12-17）
- **压力测试脚本**：新增 `scripts/stress_long_dialogue.py`，180 轮用户/360 条消息长对话（画像/边界/承诺/搬家/换工作/情绪起伏/日常噪音/隔离陷阱），5 个注入检查点 + 10 道长距离真实模型追问（qwen-plus 回答、qwen3.7-max 裁判）。
- **Bug修复**：
  - `annotator._upsert_profile` 优先采用标注器归一值 `payload.value`（不再把“我喜欢吃芋泥蛋糕”整句当口味值）；原话含搬家/搬到/换工作/换到/改成等明确状态变更时直接顶替旧画像，普通高置信矛盾仍 fail-closed 进候选（E04 保持通过）。
  - `commitments.is_explicit_commitment` 正则补 `答应/说好/保证/约好/周末/月底/年底/月初`，修复“我答应周末之前把体检报告整理好”误进 pending。
  - `user_profile.memory_block` 过滤未决冲突里的旧画像，避免“现在住南京”后旧“合肥”继续注入；`context` 的考记忆提示词移除具体城市负例污染，改为“明确较新的自述优先，旧地址只当以前”。
- **体验完善**：`policy.build_memory_data_block` 为多条往事按 `created_at` 标注“第N/M条，数字越大越新”，修复“第一只猫/第二只猫”顺序颠倒（答成芝麻第一）。
- **验证**：真实压力测试核心事实 **10/10**、静态泄漏 **0**、陷阱泄漏 **0**、运行错误 **0**；最终库 messages=360、episodes_with_emotion=3、常驻地南京 active/合肥 superseded、pending=0、quarantined=0、injection_audit=5；system 8183→8792 字、build 7–47ms。剩余 5 题仅回答层修饰性编造（核心仍全对），已记录待后续人设约束收口。
- **回归**：`test_memory_v3.py` 8/8 PASS；`test_today_audit.py` 23/23 PASS；`test_emotion_character.py` 7/7 PASS。
- **证据**：压力报告 `eval/stress/runs/run_20261217_183710_long_dialogue/report.json` SHA256 `FD9D788AF2785FFD3134F4472D6939F19489D515C3CC5EBE2C218834726625EC`；交付报告 `F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆3.0超长对话压力测试与修复报告-20261217.md` SHA256 `22D62959A52F0D2683791FA83A93566720A1090A548E1F5F98694AED7C75CB4B`。
- **打包发布**：**未打安装包、版本仍 2.1.23**；本轮未改前端、未重打 `web.pak`；压力测试全部临时库，未触碰用户真实库。

### 体验完善 / 功能新增（K232 超长对话压力测试第二轮，2026-12-17）
- **压力测试扩展**：`scripts/stress_long_dialogue.py` 的 10 道长距离追问扩到 **13 道**，新增“以前住过哪些城市”“一共有几只猫分别叫什么”“最近睡眠怎么样”。
- **回答层事实自检**：`app/core/context.py` 在系统提示末尾追加短句【回答前事实自检】：用户事实只按记忆和原话写，不补次数、外貌、穿着、口感、日期，旧地址旧职业不当现在。
- **对照结果**：基线 run_20261217_184744 核心 10/10、judge leak 4；改动后 run_20261217_184950 核心 **13/13**、静态泄漏 0、陷阱泄漏 0、judge leak **1**（仅 L4 蛋糕题仍补“提过好几次/口感/上次你说某店”）；system 8278→8887 字、build 10–45ms；库 messages=360、emotion 3/3、常驻地南京 active/合肥 superseded、pending=0、quarantined=0。
- **反向实验**：run_20261217_185140 把自检句加长并带负面引号示例后 judge leak 反弹到 4，已回退到短版，不保留长负例。
- **回归**：`test_memory_v3.py` 8/8 PASS；`test_today_audit.py` 23/23 PASS；`test_emotion_character.py` 7/7 PASS。
- **证据**：压力报告 `eval/stress/runs/run_20261217_184950_long_dialogue/report.json` SHA256 `70151150E0E77CCBAA7D7DBA76ED4BFA85CD0162988E88F8F065E70A7F99ABC5`；交付报告 `F:\deepseek哈尼斯  桌宠开发\待完善\小桌记忆3.0超长对话压力测试第二轮-20261217.md` SHA256 `1DE719CB504B821242A707F770B3D298B17BCB40A400F8064B8AEE14D4B94227`。
- **打包发布**：**未打安装包、版本仍 2.1.23**；未改前端、未重打 `web.pak`；全程临时库。

## v2.1.22 — 2026-12-15

### 功能新增
- **内置形象包**：新装用户第一次打开就有形象，不再是空房间。`app/data/builtin_pets/pack_5346296f/` 随包分发（`cover.png` + 4 条动画 idle/bounce/fear/sleep + 头像，共 4.13 MB，只带 states 真正引用的 4 条，不是完整 33 条 29.84 MB）；`petpack.seed_builtin()` 在启动时只补缺、不覆盖，铺完若没有激活形象就激活它；已有激活形象（如大肥鱼）不被抢

### Bug修复
- **房间窗桌宠动作被打断**：`walkTo()` 原来直接覆盖 `pet.path` 和 `pet.pending`，走到一半再点一下，当前这段路连同它的落地回调（坐下/躺下/挥手）一起被抹掉。改为：正在走就只记最新目标，当前这段演完再起步，落地动作留 260ms 再走（只留最后一个目标，不攒历史）。改的是 `web/pixel-room-engine.html`，重打 `web.pak`
- **episode 预览恒为空**（`kind="episode"` 永远 count=0 / missing=全部）：`episodes.source_ids` 存的是 JSON 数组字符串 `["a","b"]`，而 `deletion.resolve_node()` 一律按逗号切 → 切出 `["a"` 这类残渣，查 messages 全落空。新增 `_split_source_ids()`（认 JSON 数组 / 逗号拼接 / 单条裸 id）、`_norm_message_token()` 剥引号方括号、`_find_message_by_prefix()` 支持 8–31 位纯 hex 前缀唯一匹配（歧义宁可算 missing）；`_find_derived()` 与软删依赖追踪两处一并改。对照组：旧写法 12 个 token 命中 0，新写法命中 12

### 打包发布
- `DeskPet-Setup-2.1.22.exe`（157,749,534 字节 / **150.44 MB**，SHA256 `FAF38850CC5072C55B6FEEC99E65F0EEC4D86FB0F8C7D33E2BEDFCE2BC23B65F`）
- 体积构成：语言包裁掉 −6.22 MB，内置形象包 +4.13 MB，净比 2.1.21 的 152.56 MB 少 **2.12 MB**；载荷 406.8 → 372.5 MB
- Electron 语言包 55 个裁到 2 个（只留 `zh-CN.pak` / `en-US.pak`）
- **打包卫生**：`debug.log`（Chromium 的 TransactNamedPipe 噪声日志，开发机跑过就留）此前连日志一起打进包，已从 `electron\runtime` 与 `dist` 删除，并写进 `build.bat` 第 4 步自动清理；persona 三份（`default.md` / `silly.md` / `witty.md`）里的「在合肥开牛肉面」示例改为「开店的老陈」，不再带地域暗示
- `build.bat` 补「合并 Electron 外壳 + 裁语言包」步骤：此前外壳靠手工拷进 dist，漏拷一次就出残包
- `installer.iss`：`MyAppVersion` → 2.1.22，`Source` 收回 `dist\DeskPet`（不再依赖带版本号的快照目录）
- 清理旧产物：`DeskPet-Setup-2.1.21.exe`、`dist_2.1.21`、`dist_r12130130`、`dist_2.1.22` 已删，只留最新一版
- **GitHub Release v2.1.22 已发布**，Latest 从 v2.1.21 切到 v2.1.22，附件 1 个：`DeskPet-Setup-2.1.22.exe`（157,749,534 B，GitHub digest `sha256:faf38850…b65f` 与本地一致），匿名 HEAD 返回 200；README 下载段同步指向 v2.1.22（commit `9edb72d`）。网页端直传 157 MB 会留下 `state=starter`、digest 为空的占位附件并报错，改用 REST `POST /releases/{id}/assets` 一次性传完（170.5 s）才对

### 讨论决策
- 减负口径纠正：语言包 raw 减 38.4 MB 只兑出 6.22 MB 安装包，**减负不能当蓝奏云的解法**
- 蓝奏云免费版单文件上限 100 MB，全做完极限只到 120–125 MB，故走会员 9 元/月
- 唯一能进 100 MB 的路是换壳（pywebview / Tauri），但等于推翻窗口层，**排 v2.2，发片前后不许动**
- jieba / web 未引用素材 / numpy / PIL / swiftshader 等六项全部挂账不动，见 `F:\deepseek哈尼斯  桌宠开发\待完善\包体优化-20261215.md`

---

## v2.1.21 — 2026-12-13

### 功能新增
- 信箱改成大窗口双页签：明信片 / 集邮册，集邮册不再横排；两页签入口都在信箱上方
- 集邮区按「每枚票」收集：每枚票独立命名（`地点·意境词`，截 18 字，重名自动 `·2`/`·3`）、独立画风（10 种画法·主色随机），不再同一张票反复进
- 邮票新增 `stamp_name` / `stamp_style` 两列（建表自动 ALTER），列表接口一并返回
- 新增 `GET /api/postcards/media-health` 缺图体检、`POST /api/postcards/{id}/repair` 按张补画（补完写回票名/画风）
- 设置页新增四行实际路径（总目录 / 记忆库 / 明信片·邮票 / 备份）与「缺图 N 张」徽标

### 体验完善
- 明信片/邮票存储统一到记忆数据目录 `%APPDATA%\DeskPet\data\postcards`，旧目录自动归并搬移
- 缺文件不再返回 404 URL，缺自定义票按地点回退内置票
- 桌宠热区「点尾巴」改名「点脚部」，底部 6%/70%/88%/30% 整片可触发，角色用脚或尾巴都能正常点

### Bug修复
- 修复同一张内置票按日期反复出现在集邮册的问题（去重键从「地点|票|日期」改为「票名+图片文件」）

### 文档
- `docs/小桌使用说明书.html` 与 `web/manual.html` 同步改 9.3 集邮区口径、9.5 排障行、一句话速查、页脚版本号

### 打包发布
- `DeskPet-Setup-2.1.21.exe`（159,965,688 字节，SHA256 `C604BD8005D55A3F1C4402B8A261C59031226583E3D1BE7A7976068140E45DF9`）
- 隔离安装 + 真实库升级验证通过（messages=7268 不变、postcards=11、新列已加）
- GitHub 公开仓库 + Release v2.1.21（安装包与说明书附件，API 回传 digest 与本机哈希一致）

### 讨论决策
- K49 系列邮票/成套盲盒放待开发（无服务端做不了真限量）
- K50 旧卡缺图不自动批量补画，等主人确认
- K51 仓公开 + Release 附件 + MIT
