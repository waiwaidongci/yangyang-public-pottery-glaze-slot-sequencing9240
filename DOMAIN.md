# 南巷陶艺工坊上釉工位与干燥架周转

## 业务流程

南巷公共陶艺工坊由轮值台面管理员核实前道工序，再为器物排上釉操作台和干燥架。以前两张独立日历无法表达连续搬运时间，学员交接看到的可用架位也常仍被上一个预约暂占。系统只排工位与交接，时长由工坊确认。

先等待器物前序实际完成回报，再为同一房间中可用台面和独立架位计算连贯的上釉、缓冲、入架和领取窗口，按最早领取时间和可接受缓冲排序。批准后同时占用台、架和器物本身，回报修正时要求重算。

## 操作与状态

| 动作 | 办理人 | 作用 |
| --- | --- | --- |
| `stage-glaze-room-calendar` | 来源表管理员 | 暂存来源快照并隔离坏行，使用同一标识和同一内容可重复导入 |
| `publish-glaze-room-calendar` | 运营主管 | 用上一个 `expected_version` 条件发布来源，回切也生成新的线上版本 |
| `record-clay-piece-progress` | 现场人员 | 带 `expected_event`、实际生效时间 `effective_at` 和录入时间 `recorded_at` 提交事实 |
| `recommend-glaze-turnover` | 调度员 | 按已知信息出具带入选证据和排除原因的计划，并保存来源及事实版本 |
| `open-glaze-turnover` | 调度员 | 从原始计划选中一项进入审查 |
| `review-glaze-turnover` | 复核员 | 审批实时重算候选，写入资源区间和事件，后续可取消或完结 |
| `review-completion-conflict` | 运营 | 从已批交接发起完工冲突核对，留存两份记录并给出采用记录、取件是否照常与最早改期取件 |
| `inspect-completion-conflict` | 运营/复核员 | 按 `conflict_id` 或 `handoff` 回看已留存的冲突复核结论 |
| `list-completion-conflicts` | 运营主管 | 按交接或裁决（`proceed`/`reschedule_required`）列出冲突复核 |

`recheck-proposal` 可查保存计划与当前资源证据的差异。`inspect-handoff` 提供全轨迹。原计划可以回看，原始内容不会被后来的更改覆盖。已审批资源的占用在取消时释放，完结时保留为实际使用记录。审批和资源写入同一事务。录入人和审批人使用不同操作标识。计划的 `known_at` 是运营方选择的 UTC Unix 秒，现场事实按所选窗口起点和录入截止双时态读取。区间含起点、不含终点。演示使用新数据库复演一次版本变更与补录。

## 完工冲突复核

窑前设备回执与现场签认补录可能对同一只陶坯给出不同完工时刻，而取件交接已按现场签认时刻批准。`review-completion-conflict` 以已批交接为锚点做一次性复核（另有 `open-completion-conflict`、`check-completion-conflict`、`resolve-completion-conflict` 等同义动作名）：

- **两份记录都保留**：现场签认与晚到窑前回执都是 `operation_facts` 中的独立事实，复核只读引用，不更新、不覆盖、不删除；响应 `records` 按 `field_signoff`、`kiln_receipt` 给出完整记录（事件号、`fact_id`、录入/生效时间与 `ready_at`）。
- **采用哪份记录**：已批选项在 `option.facts` 中钉住的陶坯事实就是批准依据（现场签认），响应 `adopted`/`adopted_event` 始终指向它；晚到回执只作为冲突证据参与重算，不能把签认抹掉。
- **取件是否照常**：用计划冻结的来源版本、请求参数与当前台/架状态，把完工时刻替换为回执时刻重算。若原批准台架组合的时间线逐字段不变，裁决为 `proceed`、`pickup_as_usual=true`，`reschedule` 为空，取件按原时刻照常。
- **必须改期时的最早取件**：否则裁决为 `reschedule_required`、`pickup_as_usual=false`，`reschedule.earliest_collect` 与 `reschedule.option` 给出回执时刻下、排除被复核交接自身占用后（其余已批/已完交接仍占用）的最早可行候选及其区间与证据；无可行候选时 `available=false` 并附排除原因。
- **重试不重复处置**：冲突身份为 `(handoff, 现场事件, 回执事件)`，`completion_conflicts` 对该三元组唯一；同一冲突无论用相同 `conflict_id`、换用新标识、不传标识还是并发重试，都只生成一份处置，重试返回原结论并标记 `retry=true`。
- **互不牵连**：复核只读取并计算该交接对应陶坯与计划窗口，不修改已批交接、不写 `work_claims`；其他陶坯的交接、占用与事实不受影响。真正改期仍由运营按既有 `recommend-glaze-turnover` → `open-glaze-turnover` → `review-glaze-turnover` 流程在新窗口办理，复核产物中的最早候选可直接作为新计划的目标。

`fixtures/conflict.json` 用 17 步复演“现场签认批准 → 另一只陶坯独立批准 → 晚到窑前回执 → 冲突复核裁决改期（最早取件 1796683360）→ 重试同结论 → 另一只交接保持 approved”的完整过程，可用 `python3 -m service --db state/conflict.sqlite3 demo --scenario fixtures/conflict.json` 回放。

## 边界与退化

- 没有实际前道完工回报时给出明确退化状态。
- 完工时间来自未来的回报不可签发。
- 前序复核撤回会使待审路线失效。
- 釉面不匹配或尺寸超限必须排除。
- 台面周转留足本地清理与搬运缓冲。
- 干燥最短时间必须落在架位及全局交接窗内。
- 架位只占相应的干燥及领取窗口，而非新班次一整天。
