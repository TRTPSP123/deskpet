# 桌宠世界模型：测试聊天回填、闭环验收与自然语言边界补修（2026-12-18，K246）

## 1. 本轮结论

- 真实库没有新的真实聊天（非测试会话最新 user 消息仍停在 2026-12-12 09:08:55）时，按“**5 个历史时段场景 + 1 条今天连续主线**”的混合方案写入 25 轮测试聊天，共 6 个会话 / 50 条消息（user 25 + assistant 25）；测试数据统一归属 `eval-wm-20261218-` 前缀与 `client_id='eval-wm-20261218'`，可整批识别和清理。
- 真实 Ark 模型 `ark:doubao-seed-character-260628` 跑通全部 25 轮：落盘 `affect_events=23`（全部 `source_kind=model_inferred`，2 轮中性句无情绪信号）、`affect_state=1`（`calm 0.3999`）、`emotion_transitions=2`、`relationship_ledger=1`（`warmth=0.78 / trust=0.73 / tension=0.05`）；**8/8 硬检查 PASS**。
- 过程中查出 2 类真实问题并修复：
  1. **产品缺口**：`user_state` 的边界维只认短句全串锚定的 `is_stop_command`，像“别说了，让我自己待会儿”“你先别老催我，我就想安静一会儿”这种带从句的自然叫停完全识别不到，`user_stopped=False`，主动闸门放行；另“别跟我说报表了…”没进 `dont_mention`。
  2. **验收脚本自身问题**：实时主线只保存 user 消息、未像真实 `api/message.py` 那样保存 assistant 回复，导致上下文缺上一轮回复；`llm_affect` 只统计历史轮、`messages`/`affect_events` 断言过死。已修脚本并重跑。

## 2. 播种数据与时段/场景覆盖

| 会话 | 类型 | 起始时间 | 轮数 | 场景目的 | 六维/闸门结果 |
|---|---|---|---:|---|---|
| `eval-wm-20261218-work-morning` | 历史回填 | 12-15 09:08 | 4 | 工作日上午压力/委屈/不想听工作 | tone=calm(irritated/hurt/calm)，warmth=0.55，gate=pass |
| `eval-wm-20261218-noon-chat` | 历史回填 | 12-15 12:38 | 3 | 午休轻松/普通好消息 | tone=happy，warmth=0.60，gate=pass |
| `eval-wm-20261218-evening-warm` | 历史回填 | 12-16 20:12 | 4 | 晚间放松/信任表达 | tone=happy，warmth=0.72，gate=pass |
| `eval-wm-20261218-late-night` | 历史回填 | 12-16 23:45 | 3 | 深夜疲惫/焦虑 | late_night / quiet_mode=true，gate=场域拦截:sleep |
| `eval-wm-20261218-evening-conflict` | 历史回填 | 12-17 18:35 | 3 | 傍晚烦躁/边界叫停 | tone=angry，user_stopped=true，gate=用户叫停/收尾 |
| `eval-wm-20261218-live-main` | 今天实时主线 | 12-18 | 8 | 混合情绪/关系/边界 | tone 非空、warmth=0.78、情绪状态机有值、最终 ledger 累计 |

历史会话使用真实模型生成回复 + affect 标注，并用 `affect.apply_reply(..., now=回填时刻)` 回填事件/状态机/台账；今天主线走完整 `reply.generate_reply` 链路，脚本按其真实产品路径补齐 assistant 落库。

## 3. 查出的问题与修复

### 3.1 自然语言边界识别（产品代码）
- 现象：`evening-conflict` 末轮用户明确说“别说了，让我自己待会儿”，但快照 `boundaries.user_stopped=false`、闸门 `allow=true`；工作日上午轮“别跟我说报表了”也没有 `dont_mention=true`。
- 根因：`app/core/intents.py` 的 `_STOP_PATTERNS` 为保护危机检测采用“短句 + 全串锚定”，无法覆盖带逗号/补充从句的表达；`_B` 的 forget 规则只认“别提/不要再提/别再提”。
- 修复：
  - 新增 `intents.is_stop_boundary(text)`：按标点拆从句后复用 `is_stop_command` 匹配单句，再匹配“让我/我想安静、待会儿、别催我、别打扰我”等自然边界；**不改 `is_stop_command` 的短句全串锚定语义**，长句“我不想活了别说了”仍不误判为普通叫停。
  - `_B` 增补 `(别|不要|不用)(再)?(老)?(跟|和|同)我说/讲/提…` → `forget=True`，`user_state` 将其记为 `dont_mention` 但不扩大为全量 `user_stopped`。
  - `app/core/user_state.py` 的 `_boundaries` 改调 `is_stop_command(text) or is_stop_boundary(text)`。
- 回归：`test_world_model_v2.py` 新增 **S9** 锁住“带从句叫停→拦闸门 / 别催我+想安静 / 别跟我说话题 / 不破坏危机短句锚定”，8/8 PASS。

### 3.2 回填脚本与验收断言
- 实时主线原只落 user 消息，未落 assistant，导致上下文断档（回复会把上一轮内容当没说过）；已按真实 `api/message.py` 路径保存 assistant，并统一写 `client_id=TAG`。
- `llm_affect` 改从 DB `source_kind=model_inferred` 统计（原只数历史轮，误判真实模型未走通）；`messages` 断言覆盖 50 条（25 轮 × 2）；`affect_events` 改为“覆盖大部分轮次（允许中性句无信号）”而不是强制等于轮数（中性句不应硬造情绪）。
- `apply_reply` 返回 `low_confidence` 时不再重复走本地兜底，避免同一轮双写。

## 4. 真实库状态与清理

- 写前备份：`F:\DeskPetPacks\backups\deskpet_before_eval_seed_20261218_125843.db`；后续每次重跑脚本会先清 `eval-wm-20261218-%` 旧测试数据再写，不碰非测试会话。
- 当前真实库：
  - 6 个 eval 会话 / 50 条消息（user 25、assistant 25）；
  - `affect_events=23`（全部 `model_inferred`，`outside=0`，即没有非测试会话情绪事件）；
  - `affect_state`：`fsm_state=calm, fsm_intensity=0.4`；
  - `relationship_ledger`：`warmth=0.78, trust=0.73, tension=0.05`；
  - `emotion_transitions=2`；
  - 非 eval 最新 user 消息仍为原始 2026-12-12，未被测试覆盖。
- 清理方法：后续不需要这批测试数据时，按 `session_id LIKE 'eval-wm-20261218-%'` 清会话/消息/事件，并按关联 `evidence_event_id` 清 `relationship_ledger`；有真实非测试情绪事件后脚本会自动不删全局 `affect_state`。

## 5. 证据与回归

- 播种 + 闭环验收报告：`E:\2026-11-16-19-34-31\deskpet-server\eval\world_model_explore\seed_20261218\seed_20261218_130346.json`，SHA256 `7C71360FCF09AC25040A0C4D5E06F0C68189B961731DB6E53EA2BAFFC4730A73`，8/8 PASS。
- `test_world_model_v2.py`（含新增 S9）：8/8 PASS，`eval\world_model_v2\runs\run_20261218_130455\report.json`，SHA256 `BF0DA6CDEFA4E50BAE008A978E502680CA49A37D44176513A4491D90776A50A0`。
- `test_world_model_v1.py`：4/4 PASS，`run_20261218_130506`，SHA256 `BB78196D60B0D560EA9C81CF6B31BC5F41E624698BE862704D3B98410F9891B7`。
- `test_today_audit.py`：25/25 PASS，`run_20261218_130508`，SHA256 `467CD5DD81B5BA0D8EA212F486F4F23FA69E650E207E74BCB59AE10237412ECB`。
- `test_proactive_gates.py`：17/17；`test_relationship.py`：11/11；`test_emotion_character.py`、`test_memory_v3.py` 全过。
- 关键代码哈希：
  - `app/core/intents.py` `DD9B5CE1406B9AC0DA8A3194C015882DEFCF7F0AE89F738288B509DB52BEDA1B`
  - `app/core/user_state.py` `C0AB040186475846F0B2E624725B326CCFC56951455E7CD998F08A3BDBFA57F1`
  - `scripts/test_world_model_v2.py` `5269CBD15AC61047E17A42EA8C475902752EC90C1C2ECC74585DCFBE279FBE8F`
  - `scripts/seed_world_model_eval_data.py` `711A9CD9C40CB5BF37C4E14105232FFAC5A603F20D456D5FE096ACE84CB61749`

## 6. 遗留与下一步

1. `familiarity._depth(session_id)` 仍只统计当前会话，档位却是用户-宠物全局，历史跨会话会出现 `0→1→0`；下一项单独改语义并回测。
2. `relationship_delta` 已能随模型/本地兜底累计，但还需 20+ 轮真实聊天抽查是否漂移（本轮测试轮中 warmth 0.5→0.78、trust 0.5→0.73、tension 0.05，量级符合预期）。
3. 世界模型 70 分闸门仍不切线上主动开口；主动开关仍为 0，本轮只验证影子快照与边界拦截。
4. 测试数据是模拟聊天，不等同真实用户分布；需要清理时按前缀整批移除，不要拿这 25 轮直接当线上真值调参。