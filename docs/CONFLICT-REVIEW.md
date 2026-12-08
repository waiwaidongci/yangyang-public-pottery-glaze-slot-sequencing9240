# 完工冲突复核操作说明

窑前设备回执与现场签认补录对同一只陶坯给出不同完工时刻，而取件交接已经按现场签认时刻批准。`review-completion-conflict` 让运营从**已批交接**发起一次核对，系统一次性给出：

1. **采用哪份记录**——已批选项钉住的现场签认始终是该交接的批准依据；
2. **取件是否照常**——按回执时刻重算原台架组合，时间线不变即 `proceed`；
3. **必须改期时的最早取件结果**——否则 `reschedule_required`，并返回回执时刻下当前产能中的最早候选。

两份记录都永久保留；重试同一冲突只得到同一份处置；其他陶坯的交接与占用不受影响。

## 一键回放演示

```sh
python3 -m service --db state/conflict.sqlite3 demo --scenario fixtures/conflict.json
```

场景共 17 步，使用 2026-12-08 早晨的固定时刻，关键时间线（UTC+8）：

| 时刻 | 事件 |
| --- | --- |
| 04:46:40 | 现场补录 `field-signoff-C19`：`bowl-C19` 完工 `ready_at=1796676400`（事件 1） |
| 05:47:32 | 交接 `handoff-C19`（`bench-A+rack-East`）经 `op-mira` 批准，钉住事实事件 1；原最早取件 06:09:20（`1796681360`） |
| 04:48:20 / 06:36:00 | 另一只陶坯 `bowl-E07` 在 north 房独立排程并批准 `handoff-E07`（`bench-N1+rack-N1`） |
| 06:15:00 | 晚到窑前回执 `kiln-receipt-C19`（事件 3）录入，报告完工 06:13:20（`ready_at=1796681600`） |
| 06:20:00 | 运营 `ops-zhou` 发起冲突复核 `cc-C19-001` |

回执时刻晚于原 `bench-A` 清理缓冲允许的最晚开工，原组合时间线无解；重算排除 `handoff-C19` 自身旧占用后（`handoff-E07` 的 north 占用仍在），最早可行结果为 `bench-B+rack-West`：06:30:50 上台、06:36:40 入架、**最早取件 06:42:40（`1796683360`）**。

## 手工调用

```sh
# 发起复核（回执也可用 receipt_fact_id，或两者都省略由系统取该陶坯最新异时事实）
python3 -m service --db state/conflict.sqlite3 review-completion-conflict \
  --json '{"conflict_id":"cc-C19-001","handoff":"handoff-C19","actor":"ops-zhou",
           "at":1796682000,"receipt_event":3,"note":"窑前回执晚到，发起复核"}'

# 同一冲突重试：返回同一结论，replayed 业务标记 retry=true，不新增案件
python3 -m service --db state/conflict.sqlite3 review-completion-conflict \
  --json '{"conflict_id":"cc-C19-001","handoff":"handoff-C19","actor":"ops-zhou",
           "at":1796682005,"receipt_event":3}'

# 按案件号或交接回看
python3 -m service --db state/conflict.sqlite3 inspect-completion-conflict \
  --json '{"conflict_id":"cc-C19-001"}'
python3 -m service --db state/conflict.sqlite3 inspect-completion-conflict \
  --json '{"handoff":"handoff-C19"}'

# 列表与过滤
python3 -m service --db state/conflict.sqlite3 list-completion-conflicts --json '{}'
python3 -m service --db state/conflict.sqlite3 list-completion-conflicts \
  --json '{"verdict":"reschedule_required"}'
```

HTTP 形态见 [`examples/conflict-review.http`](../examples/conflict-review.http)，服务启动：`python3 -m service --db state/conflict.sqlite3 serve`（默认 127.0.0.1:8080，容器内端口 19810）。

## 响应怎么读

- `verdict` / `pickup_as_usual`：
  - `proceed`（`pickup_as_usual=true`）：回执时刻下原批准台架组合的六个时间线字段与批准证据完全一致，取件按原时刻照常；`reschedule` 为 `null`。
  - `reschedule_required`（`pickup_as_usual=false`）：原安排在回执时刻下不可行或时间线发生变化；`reschedule.earliest_collect` 是最早改期取件秒，`reschedule.option` 是完整候选（`claims` 为台、架、陶坯三段区间，`evidence` 为时间线，`facts` 指向回执事件）。`reschedule.available=false` 表示当前冻结来源与占用下没有可行候选，`omissions` 给出每个资源的排除原因，需要扩窗或换来源后重排。
  - `records_agree`：两份记录 `ready_at` 相同，不存在时间冲突，实时返回且不落案件。
- `adopted` / `adopted_event`：被采用记录，恒为已批选项钉住的现场签认事实；`records` 同时返回签认（`role=field_signoff`、`channel=onsite_signoff`）与回执（`role=kiln_receipt`、`channel=kiln_device`）。
- `comparison.ready_delta_seconds`：回执完工时刻减现场签认完工时刻（正为回执更晚）。
- `device_assessment`：仅针对原批准 `option_id` 的重算，`timeline=null` 表示原组合在回执时刻无解，`conflicts` 为与其他在簿占用的重叠主体。
- `approved_pickup`：原批准取件时刻、区间与钉住证据，供核对。

## 处置边界与后续动作

- 复核是**只读分析 + 一次落案**：不修改 `work_handoffs` 状态、不写入 `work_claims`、不改动 `operation_facts` 与计划；已批交接继续有效，现场签认不会被晚到回执覆盖。
- 案件表 `completion_conflicts` 以 `(handoff, field_event, receipt_event)` 唯一约束；同一冲突更换 `conflict_id`、不传标识或并发重试都返回首份处置（`retry=true`）。`conflict_id` 复用于另一对记录会得到 409 `conflict_id_conflict`。
- 复核范围仅限该交接计划窗口与该陶坯；重算时通过 `occupied(..., except_id=handoff)` 排除本交接自身旧占用，其余 `approved`/`completed` 交接（含 `bowl-E07`）的占用全部保留，因此另一只陶坯不会被改期或挤掉。
- 若裁决为 `reschedule_required` 且运营决定改期，按既有流程办理新窗口：用包含回执的最新事实（或显式以回执时刻）调用 `recommend-glaze-turnover` 生成新 `plan_id` → `open-glaze-turnover` → 另一操作人 `review-glaze-turnover` 批准；旧交接按业务需要 `cancel` 释放或保留为实际记录。复核返回的 `reschedule.option` 与该次推荐的最早候选一致（同一套 `pottery_turnover` 规则与当前占用）。

## 错误码

| 状态 | code | 触发 |
| --- | --- | --- |
| 404 | `handoff_unknown` / `conflict_unknown` / `fact_unknown` | 交接、案件或记录不存在 |
| 409 | `handoff_not_approved` | 交接不是 `approved`（如仍在 review、已取消/完结） |
| 409 | `conflict_record_mismatch` | 传入 `field_event` 与交接钉住的签认事件不一致 |
| 409 | `conflict_pair_invalid` | 回执与签认是同一事件 |
| 409 | `conflict_id_conflict` | 同一 `conflict_id` 被用于不同冲突对 |
| 422 | `conflict_subject_mismatch` / `conflict_record_not_piece` | 两份记录不属于同一陶坯或不是陶坯完工报告 |
| 404 | `conflict_receipt_unknown` | 未显式指定回执且该陶坯没有第二份事实 |
