# P5：小浣熊 Web 桥接外置 Playwright 运行时与打包就绪验证报告（K309）

- 日期：2026-12-19（Asia/Shanghai）
- 范围：解决 P4 遗留的“打包后的 DeskPet 运行时不含 playwright、无法执行小浣熊 Web 桥接”问题；同时修正总管提示词中“小浣熊当前不可用”的过期约束；不包含正式打包/发版、小浣熊文件上传。
- 基线：分支 `main`，上一提交 K308 `57aa39a`。

## 1. 本轮落地内容

### 1.1 外置 Playwright 运行时（`F:\AITools\playwright-runtime`）

- 用 uv 新建独立 venv：`Python 3.13.15` + `playwright 1.66.0` + `greenlet 3.5.6`，体积约 113.4 MB；不下载额外浏览器，继续使用本机 `msedge` channel，专用 profile 仍在 `F:\AITools\playwright-profiles\xiaohuanxiong`，全部在 F 盘，不占 C 盘。
- 验证：`F:\AITools\playwright-runtime\Scripts\python.exe scripts\xiaohuanxiong_web_bridge.py --check` 返回 `ok=true`。

### 1.2 桥接外置解释器与子进程模式（`scripts/xiaohuanxiong_web_bridge.py`）

- 新增 `bridge_python()`：优先 `WORKBENCH_HUB_XHX_PYTHON`，否则回落默认 `F:\AITools\playwright-runtime\Scripts\python.exe`（存在才返回）。
- 新增 `use_subprocess()`：配置了外置 Python 且满足以下任一条件时走子进程——`WORKBENCH_HUB_XHX_USE_SUBPROCESS=1` 强制、`sys.frozen`（PyInstaller 打包态）、或本进程 `find_spec("playwright")` 失败。开发态且本进程有 playwright 时保持进程内执行，不改变既有行为。
- 新增 `check_external_available(py)`：用外置 Python 调 `--check` 验证其 playwright、Edge、profile 可写，返回 `via=subprocess`、`python` 与说明。
- `check_available()` 在打包态缺 playwright 时给出明确提示：设置 `WORKBENCH_HUB_XHX_PYTHON` 指向带 playwright 的 Python。
- 文档字符串修正为“输入并点击发送按钮”。

### 1.3 Hub 子进程执行与取消（`scripts/workbench_hub_mcp.py`）

- `_platform_available("xiaohuanxiong")`：若 `use_subprocess()` 为真，调 `check_external_available()` 判定在线并返回“外部 Python 子进程”备注；若进程内检查失败但配置了外置 Python，也尝试外置检查；两者都不行时合并缺失原因。
- 新增 `_run_xhx_web_subprocess()`：以 `bridge_python()` 启动 `xiaohuanxiong_web_bridge.py --prompt <prompt> --timeout <TASK_TIMEOUT_S> [--resume <remote_id>]`，捕获 stdout JSON（含末尾 JSON 鲁棒提取），登记到 `RUNNING[task_id]`，超时杀进程树并返回 `timed_out`；`cancel_task` 继续通过 `_kill_proc_tree` 杀整棵子进程树，事件链仍落 `task.cancelled:cancelled_by_hub` 与 `worker_stopped_after_cancel`。
- `_run_xhx_web_task()` 按 `use_subprocess()` 分流：子进程模式走上述逻辑；进程内模式保持原 `cancel_event` 路径。回写结果字段 `bridge=web`、`chat_url`、`remote_session_id`、`login_required` 不变。

### 1.4 总管提示词与打包配置

- `app/assistant/lead.py` 的 `ORCHESTRATOR_PROMPT`：
  - 平台名更新为 `workbuddy / qoder_cn / doubao / xiaohuanxiong`，删除过期的“小浣熊当前不可用”；
  - 增加路由规则：用户点名优先；未点名时按任务性质选——代码/仓库/改文件→`qoder_cn`，办公文档/中文调研/综合整理→`doubao` 或 `workbuddy`，表格/数据分析/PPT→`xiaohuanxiong`；若 `list_workbenches` 显示 `available=false` 要如实告知原因，不得假装已派；
  - 保留“高风险走 waiting_approval、不能替用户批准、无 approve_task 工具”等约束。
- `packaging/deskpet.spec`：`datas` 新增 `scripts/workbench_hub_mcp.py` 与 `scripts/xiaohuanxiong_web_bridge.py` 到包内 `scripts/`（此前 spec 未带这两个脚本，打包后 `lead.hub_script_path()` 会找不到 Hub 脚本）；注释说明 playwright 不打进 exe，打包态走外置 Python 子进程；顺手修掉 spec 顶部 docstring 的无效转义警告。

## 2. 验证结果

### 2.1 P5 子进程桥接验证（本地桩页面 + 强制外置 Python 子进程 + 真实 Hub）

- 脚本：`scripts/test_assistant_p5.py --tag 20261219`
- 结果：**10/10 PASS**
  - P5_1：默认外置运行时 `F:\AITools\playwright-runtime\Scripts\python.exe` 存在；当前 `WORKBENCH_HUB_XHX_PYTHON` 指向测试解释器且 `use_subprocess=true`。
  - P5_2：`WORKBENCH_HUB_XHX_USE_SUBPROCESS=1` 强制子进程生效。
  - P5_3：去掉强制开关后，开发态本进程有 playwright 时回到进程内模式（可用性 note 不含“外部 Python 子进程”）。
  - P5_4：`list_workbenches` 小浣熊 `available=true`、`executor=real`、note 含“外部 Python 子进程”。
  - P5_5：子进程派发低风险桩任务 → `done`，`reply="STUB_REPLY:SUB_ONE"`、`bridge="web"`、UUID `abcdef00-1111-2222-3333-444444444444`、chat_url 正常。
  - P5_6：子进程 `resume_task` → `done`，`reply="STUB_REPLY2:SUB_TWO"`、同 UUID、`resumed_remote_session=true`。
  - P5_7：子进程 `FORCE_HANG` 任务在运行中（`RUNNING` 有进程）被 `cancel_task` 取消：状态 `cancelled`，事件含 `cancelled_by_hub` 与 `worker_stopped_after_cancel`，`RUNNING`/`RUNNING_CANCEL` 均清空。
  - P5_8：不存在的解释器路径返回 `ok=false` 与清晰缺失原因，不抛未捕获异常。
  - P5_9：`ORCHESTRATOR_PROMPT` 含 `xiaohuanxiong`、路由规则与“不能替用户批准”，不含“小浣熊当前不可用”和 `approve_task`。
  - P5_10：`packaging/deskpet.spec` 已包含两个脚本的 `scripts` 数据项。
- 机器证据：`eval/assistant_hub/p5_verification_20261219.json`（4,674 B / SHA256 `74E7013C1292ADC18DCB771AEAA6AC0506D32A05A38D13B33F16BF3B1AF2BAEF`）。

### 2.2 外置运行时真实站点冒烟

- 用 `F:\AITools\playwright-runtime\Scripts\python.exe` 直接执行桥接：`--prompt "请只回复这一行，不要解释：XHX_RUNTIME_OK" --timeout 90`。
- 结果：`ok=true`、`reply="XHX_RUNTIME_OK"`、UUID `63f81c9a-d22b-42ea-b6c5-18006d04188e`、`elapsed_s=25.0`、`profile=F:\AITools\playwright-profiles\xiaohuanxiong`；证明外置运行时 + 本机 Edge + 已登录专用 profile 可用。
- 机器证据：`eval/assistant_hub/p5_external_runtime_real_20261219.json`（416 B / SHA256 `D81A6639794205E22C81A3DB311C0B2C737516034ACB8FBC8D28C3476EFD628C`）。

### 2.3 回归测试（P5 改动后重跑）

- `scripts/test_assistant_p2.py --tag 20261219`：**35/35 PASS**；`eval/assistant_hub/p2_verification_20261219.json`（7,244 B / SHA256 `4F4485E708BC101A1AF4DEB23FCE3C21A3C73A3DE6BF6B44C7163EE767109F42`）。
- `scripts/test_assistant_p3.py`：单测 **18/18 PASS**；`eval/assistant_hub/p3_unit_20261219.json`（5,605 B / SHA256 `ED8000A4A064D85C103E3F33B280196F2058AD88777E450515551CF367D60DAE`）。
- `scripts/test_assistant_p3_robust.py --tag 20261219`：**16/16 PASS**；`eval/assistant_hub/p3_robustness_20261219.json`（4,310 B / SHA256 `963128F5C5DD02169543225C172C09BA783B244739ADB4DB0F75E4D9F3E54B24`）。
- `scripts/test_assistant_frontend_pw.py --tag 20261219`：**11/11 PASS**；`eval/assistant_hub/frontend_pw_20261219.json`（2,901 B / SHA256 `D4D70A0B1979E7C2251EF55F703BE9D7770FF4532A82658C6232591A35EC0D33`）。
- `scripts/test_assistant_p4.py --tag 20261219`：**18/18 PASS**；`eval/assistant_hub/p4_verification_20261219.json`（5,929 B / SHA256 `758673ACA924A3A8D71BAD0D2EDED738A41F406B5115C1BDB8FB9B48AFE7A2D7`）。
- `packaging/deskpet.spec` 通过 `py_compile` 语法检查；`scripts/test_assistant_p4_real.py` 的 K308 真实证据保留（`p4_real_e2e_20261219.json` 6,297 B / SHA256 `29C22F0ABE36762A3465FFE695C5DCDED77321F5B7941827BDF62B5EA1EF3AE8`），本轮未重跑（代码改动只新增子进程分支，进程内路径回归由 P4 18/18 覆盖）。
- `scripts/test_assistant_p2_real.py` 仍受 WorkBuddy 上游 429 限流阻塞，未重跑。

## 3. 当前能力与边界

- 已可用：打包态/缺 playwright 环境自动改用外置 Python 运行时（默认 `F:\AITools\playwright-runtime`，或 `WORKBENCH_HUB_XHX_PYTHON` 覆盖）执行小浣熊 Web 桥接，支持派发、续写、取消、高风险审批；总管提示词已把 `xiaohuanxiong` 纳入平台选择与路由；打包 spec 已把 Hub 与 Web 桥接脚本纳入包内 `scripts/`。
- 尚未完成 / 边界：
  - 本轮未实际重打 `DeskPet.exe`/安装包（按“攒一波再发版”偏好，运行版本仍 2.1.29）；首次重打包后需在打包态验证 `RES_DIR/scripts/*` 与 `sys.frozen` 子进程分支。
  - 若目标机器既没有 `F:\AITools\playwright-runtime` 也未设置 `WORKBENCH_HUB_XHX_PYTHON`，小浣熊会标记不可用并提示缺 playwright；需要随安装包文档说明或提供运行时安装脚本。
  - 小浣熊文件上传型任务仍暂不支持；`WORKBENCH_HUB_XHX_USE_SUBPROCESS=1` 仅用于测试/排障强制开关。
  - 真实 WorkBuddy 总管端到端回归待 2026-12-20 16:47:53 UTC+8 限流重置后重跑。
- 所有测试均使用隔离临时 Hub DB/工作区/桩页面；真实站点冒烟只使用专用 profile，不触碰生产 `hub.sqlite3`、`workbench-hub.mcp.json` 与桌面版小浣熊登录态。