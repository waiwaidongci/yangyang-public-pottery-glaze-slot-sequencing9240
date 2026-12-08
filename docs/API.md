# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 完工冲突复核

以下动作同样走 `POST /v1/actions/{action}`，请求体为 JSON 对象：

| 动作 | 作用 |
| --- | --- |
| `review-completion-conflict` | 从已批交接发起/重试完工冲突复核并落一份裁决 |
| `inspect-completion-conflict` | 按 `conflict_id` 或 `handoff` 读取已留存复核 |
| `list-completion-conflicts` | 列出复核，可带 `handoff`、`verdict`（`proceed`/`reschedule_required`）、`limit` |

`review-completion-conflict` 的输入：

```json
{
  "conflict_id": "cc-C19-001",
  "handoff": "handoff-C19",
  "actor": "ops-zhou",
  "at": 1796682000,
  "receipt_event": 3,
  "note": "可选备注"
}
```

- `handoff` 必填且必须处于 `approved`，否则 409 `handoff_not_approved`；交接不存在为 404 `handoff_unknown`。
- 现场签认记录由已批选项钉住的事实事件决定（`option.facts[piece]`）；`field_event` 若提供必须与之相同，否则 409 `conflict_record_mismatch`。
- 晚到窑前回执可用 `receipt_event` 或 `receipt_fact_id` 指定，也可省略以自动取该陶坯除签认外最新的事实。回执必须属于同一陶坯（否则 422 `conflict_subject_mismatch`）且是不同记录（否则 409 `conflict_pair_invalid`）；事件不存在为 404 `fact_unknown`。
- 同一 `(handoff, field_event, receipt_event)` 冲突只处置一次：重复调用（含更换 `conflict_id`、并发重试）返回同一持久化结论，响应内 `"retry": true`；首次为 `false`。`conflict_id` 若已用于另一对记录返回 409 `conflict_id_conflict`。
- 同义动作名：`open-completion-conflict`、`check-completion-conflict`、`resolve-completion-conflict`、`start-completion-conflict-review` 都映射到同一处理。

响应关键字段：`verdict`（`proceed` 取件照常 / `reschedule_required` 必须改期 / `records_agree` 两时刻一致且不落案）、`pickup_as_usual`、`adopted_event` 与 `adopted`（始终是现场签认记录）、`records`（两份记录全文）、`comparison.ready_delta_seconds`、`approved_pickup`（原批准取件与区间）、`device_assessment`（回执时刻下原台架组合是否可行）、`reschedule`（改期时的 `earliest_collect` 与最早 `option`；无候选时 `available=false`）。完整走查见[完工冲突复核操作说明](CONFLICT-REVIEW.md)。
