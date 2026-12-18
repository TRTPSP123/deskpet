# 桌宠世界模型：情绪 / 关系闭环排查与修复（2026-12-18）

> 结论先行：真实库里 `affect_events / affect_state = 0` 不是情绪链路坏了，而是**真实用户最后一次聊天停在 12-12，情绪接线 12-17 才落盘，之后没有真实会话触发**；另确认了 `relationship_ledger` 恒为 0 的确定性原因——情绪标注指令从未要求模型输出 `relationship_delta`。本轮已补上关系增量标注、本地兜底来源标记与六维关系温度取值，并用真实 Ark 模型在隔离副本库跑通闭环。

## 1. 先查资料：外部模型怎么处理“情绪 × 关系 × 记忆”

- **FAtiMA Toolkit（ACM TiiS 2022）** 把 Beliefs / Autobiographical Memory / Emotional State 放在同一个 Role Play Character 里统一管理；Emotional State 不是单个变量，而是**多条带类型/强度/原因/对象的活动情绪**，强度随时间衰减到 0 后移除；情绪评估（Appraisal）会读取关系维度（如 `RapportLevel`）来影响新情绪强度，记忆、情绪、决策是同一条闭环。来源：<https://dl.acm.org/doi/10.1145/3510822>、<https://arxiv.org/html/2103.03020v1>。
- 对桌宠的直接映射：情绪事件必须带 `cause_span` 和可持续衰减的状态；关系不能只靠熟悉度档位，应该有独立台账并反向影响后续回应；否则世界模型读到的“情绪/关系”只是摆设。
- 本轮据此只做最小闭环：**模型标注情绪时同时判断这句话有没有直接关系信号 → 写 `relationship_ledger` → 六维快照优先读台账**；普通好消息（如考上研究生）不允许顺手加关系分。

## 2. 本地查原因（按证据链）

### 原因 A：真实库为什么是 0 行——时间差，不是故障

- 真实库真实用户消息最新停在 **2026-12-12 09:08:55**；情绪线上接线（`reply.py` 调 `affect.apply_reply`）是 **12-17** 才落盘，2.1.23 安装包 12-17 22:52 才安装，之后没有真实聊天。
- 反而有一条反证：12-18 12:06 跑旧的 `test_relationship_tone.py` 时，它直接打运行中的 8600 `/api/message`，真实安装了 2.1.23 的服务端确实写出了 **9 条 `affect_events` + 1 行 `affect_state`**，说明线上主链路已通。
- 但该测试只清 `messages/sessions`，没清 `affect_events / affect_state / summaries / injection_audit / message_seq / activity_log`，把测试记录留在真实库。已先备份到 `F:\DeskPetPacks\backups\deskpet_before_cleanup_20261218_120845.db`，再按 `session_id LIKE 't-tone-%'` 清理并恢复测试前的 `affect_state`（原来不存在则删除）；清理后真实库 `affect_events=0 / affect_state=0 / relationship_ledger=0 / emotion_transitions=0`，无 `t-tone-%` 残留。测试脚本的清理逻辑已补全，并会保存/恢复全局 `affect_state`。
- 所以历史 47 个 UI 回合回放里 `recent_3_tone` 全空，是因为那些消息早于情绪接线，没有历史 `affect_events` 可读；不可能靠回放凭空补出情绪。

### 原因 B：`relationship_ledger` 为什么恒为 0——指令没要 `relationship_delta`

- `app/persona/affect.py` 的 `AFFECT_INSTRUCTION` 原来只要求 `emotion/intensity/confidence/cause_span/valence/arousal/dominance/shift/crisis`，**没有 `relationship_delta`**。
- `validate_affect` 虽然支持 `relationship_delta` 并会夹紧，但模型从不输出这个字段 → `rdelta` 为空 → `apply_affect` 里 `if rdelta:` 永远不成立 → `relationship_ledger` 永远 0 行。
- 真实复测（修改前）：3 轮“被骂难受 / 考上研究生 / 谢谢你真的很信任你”，模型给出合法 `affect` JSON，`affect_events=3`、`affect_state=1`，但 `relationship_ledger=0`——用户明确说“信任你”也没有关系落账。

**修复**：
1. `AFFECT_INSTRUCTION` 增加 `relationship_delta:{warmth,trust,tension}`，范围 `-0.1..0.1`；明确“只有直接关系信号（道谢/信任/疏远/争执）才给 0.02~0.08；普通闲聊、普通好消息全部给 0”。
2. `validate_affect` 把单项夹紧从 `±0.2` 收到 `±0.1`，防止一句话把关系拉满。
3. `local_affect`（模型输出不可用时的本地兜底）给 warm/joy/excited/hurt/irritated 小幅关系增量，幅度 0.01~0.04；calm/low/anxious 不硬凑。
4. 真实模型复测（修改后）：普通好消息 `warmth=0/trust=0/tension=0`；信任表达 `warmth=0.05/trust=0.05`；隔离库 `relationship_ledger=1`，`warmth=0.56 / trust=0.56 / tension=0`，六维 `relationship_warmth` 读到 `0.56, confidence=0.8`。

### 原因 C：本地兜底冒充模型标注

- 之前 `apply_local_text` 也走 `apply_affect`，而 `_log_event` 把 `source` 写死成 `"llm"`、`source_kind="model_inferred"`；模型输出格式坏掉时的兜底事件会污染 `source='llm'` 的统计（`mood_calendar` 等只信 `llm`）。
- 已改：`apply_affect(..., source="llm")` 可由调用方指定；`apply_local_text` 传 `source="rule"`，`source_kind="rule_inferred"`；真实模型路径仍 `llm/model_inferred`。S8 回归已锁死。

### 原因 D：六维关系温度取值失真

- 原 `_relationship_warmth` 把 `relationship_ledger.warmth` 与 `familiarity_log.to_level / 4.0` 求平均；实际熟悉度是 **6 档 0..5**，除数 4 是错的；而且真实库 `familiarity_log` 最新一条是 12-07 的 `1→0` 回落，导致台账未接时关系温度直接 0.0。
- 已改：**有 `relationship_ledger` 就优先用台账值（confidence 0.8）**；没有台账才退回熟悉度档位，按 6 档 `/5.0` 归一（confidence 0.5）。
- 遗留（本轮未动，避免扩大改动）：`familiarity._depth(session_id)` 只数当前会话消息，但档位是用户-宠物全局；真实库历史上因此出现多次 `0→1→0` 跨会话回落。下一步可改成按用户-宠物统计共享厚度，再单独回测熟悉度。

## 3. 机器验收

| 项目 | 结果 | 证据 |
|---|---|---|
| 世界模型契约 v1 | 4/4 PASS | `eval/world_model_v1/runs/run_20261218_120922/report.json`，SHA256 `B0177D05CCB0BCEA5CB4706BF1272919934573BE74A0C3BBAE3DE76A7BEDE69B` |
| 世界模型契约 v2（含新增 S8 关系台账/来源/优先读台账；S1 固定 20:00 避免上午误报） | **7/7 PASS** | `eval/world_model_v2/runs/run_20261218_120923/report.json`，SHA256 `33B3DF76AD9962FC5AEC33DE234C83BA806DF07785E2CA8C3628D6A01D40C659` |
| 情绪角色/反转/角色盘 | PASS | `test_emotion_character.py` 全过 |
| 今日功能审计 | 25/25 PASS | `eval/today_audit/runs/run_20261218_120904/report.json` |
| 记忆 3.0 | PASS | `test_memory_v3.py` 全过 |
| 主动闸门 | 17/17 PASS | `test_proactive_gates.py` |
| 熟悉度/关系 | 11/11 PASS（已改隔离临时库，不再读写真实库） | `test_relationship.py` |
| **真实模型情绪/关系闭环（Ark doubao-seed-character-260628）** | **7/7 PASS** | `eval/emotion_closure/runs/run_20261218_120951/report.json`，SHA256 `1916547115aefb19fd420ba660fbf21d59a178bd02f031104b03f11e1e54bd59` |

真实模型闭环报告关键值：`affect_events=3`（low / joy / warm，均 `source=llm, source_kind=model_inferred`）、`affect_state=1`、`relationship_ledger=1`（warmth 0.56 / trust 0.56）、`fsm_state=joy 0.7`、六维 `recent_3_tone={'label':'happy','base_state':'joy'}, confidence=0.8`、`relationship_warmth=0.56, confidence=0.8`。

## 4. 本轮改动文件

- `app/persona/affect.py`：关系增量指令、±0.1 夹紧、本地兜底关系增量、`source` 参数与 `rule_inferred`。
- `app/core/user_state.py`：关系温度优先读台账；熟悉度兜底按 6 档 `/5`。
- `scripts/test_world_model_v2.py`：S1 固定晚间时间；新增 S8 锁关系台账、来源、快照取值；报告加 affect.py 哈希。
- `scripts/test_relationship.py`：改隔离临时库，避免真实库残留干扰。
- `scripts/test_relationship_tone.py`：补全清理（所有含 session_id 的测试表）并恢复全局 `affect_state`。
- `scripts/eval_affect_online.py`：新增真实模型闭环验收脚本（只读复制真实库，不打印 key）。
- `CHANGELOG.md`、`F:\deepseek哈尼斯  桌宠开发\变更总账-功能与修复分类记录-20261207.md`：K245 登记。

**边界**：本轮未改前端、未重打 `web.pak`、未打新安装包；新修复要等下个安装包才进用户端。真实模型只验了 3 句话的闭环，关系增量长期漂移还需要后续 20+ 轮真实聊天抽查；`familiarity` 跨会话回落问题保留为下一项。