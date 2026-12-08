# 共享陶艺工作室釉料干燥交接槽的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`recommend-glaze-turnover` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-glaze-room-calendar` | `accepted` |
| 2 | `publish-glaze-room-calendar` | `version` |
| 3 | `record-clay-piece-progress` | `event` |
| 4 | `recommend-glaze-turnover` | `status`、`version` |
| 5 | `open-glaze-turnover` | `state`、`sequence` |
| 6 | `record-clay-piece-progress` | `event` |
| 7 | `recheck-proposal` | `validity` |
| 8 | `review-glaze-turnover` | HTTP 409 |
| 9 | `recommend-glaze-turnover` | `status` |
| 10 | `record-clay-piece-progress` | `event` |
| 11 | `recommend-glaze-turnover` | `status` |
| 12 | `open-glaze-turnover` | `state` |
| 13 | `review-glaze-turnover` | `state`、`sequence` |
| 14 | `review-glaze-turnover` | `state`、`sequence` |

## 完工冲突复核演示

`fixtures/conflict.json` 是另一份 17 步端到端脚本，复演窑前回执与现场补录完工时刻不一致、取件已按现场时刻批准后的冲突复核：

```sh
python3 -m service --db state/conflict.sqlite3 demo --scenario fixtures/conflict.json
```

关键核对：第 12 步 `review-completion-conflict` 返回 `verdict=reschedule_required`、`pickup_as_usual=false`、`adopted_event=1`（现场签认）、`reschedule.earliest_collect=1796683360`；第 13 步重试返回 `retry=true` 且不新增案件；第 15 步另一只陶坯 `handoff-E07` 仍为 `approved`。字段含义与手工调用见[完工冲突复核操作说明](CONFLICT-REVIEW.md)。
