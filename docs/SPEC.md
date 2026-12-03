# 社区康复理疗候补重排接口与数据契约规范

## 1. 服务定位

- **包名**：`clinicqueue`
- **使用角色**：社区康复中心排号员
- **主业务对象**：理疗项目临期空档候补队列
- **主业务结果**：满足技师分散度与开诊截止时效的推荐排班表
- **核心指标字段**：`completion_rate`（标准单位 `ratio`，兼容辅助单位 `pct`，换算倍率 `0.01`）
- **业务分区字段**：`therapist_group`

## 2. SQLite WAL 数据表清单

| 表名 | 角色 | 主键 / 唯一约束 |
| --- | --- | --- |
| `cln_edition_ledger` | 四维世代台账（lexicon/catalog/restriction/telemetry） | `PRIMARY KEY (cln_domain_slot)` |
| `cln_lexicon_rules` | 词典映射与生效时间窗规则 | `PRIMARY KEY (cln_rule_id)` |
| `cln_active_sessions` | 在线主目录记录 | `PRIMARY KEY (slot_id)` |
| `cln_staged_sessions` | 暂存待发布批次（坏行已隔离） | `PRIMARY KEY (cln_batch_id, slot_id)` |
| `cln_catalog_snapshots` | 历史目录世代全量快照 | `PRIMARY KEY (cln_generation)` |
| `cln_restriction_rules` | 禁售/停权独立约束表（不随目录回滚覆盖） | `PRIMARY KEY (slot_id, cln_win_start)` |
| `cln_telemetry_feed` | 双时点（采样/到达）遥测与实验观测流水 | 索引 `(slot_id, cln_sampled_at)`；含 `cln_exp_arm`、`cln_arm_impr`、`cln_arm_fail`、`cln_layer` |
| `cln_issued_receipts` | 已签发回执与四维世代摘要台账 | `PRIMARY KEY (cln_receipt_id)`；含 `cln_experiment_json`（层/臂/排序策略/分组策略） |
| `cln_runtime_state` | 授权凭据、Schema 版本、熔断开关与实验配置/范围台账 | `PRIMARY KEY (cln_state_key)`；键 `cln_experiment_config`、`cln_breaker_scopes`、`cln_strategy_rollback` |

## 3. HTTP API 端点与状态码

- `GET /healthz` → `200 OK`：返回 WAL 模式、各表计数、四维世代与熔断状态。
- `GET /routes` → `200 OK`：返回全部已注册路由清单。
- `GET /api/v1/editions` → `200 OK`：返回当前四维世代号与有效 Schema。
- `GET|POST /api/v1/sessions` → `200 OK`：执行主查询，返回 `ranked_sessions`、词典解析、可见性决策、召回轨迹、遥测摘要及绑定世代的 `receipt`。
- `POST /api/v1/lexicon` → `200 OK` / `400 Bad Request`：写入或更新词典规则并递增 `lexicon` 世代。
- `POST /api/v1/catalog/stage` → `200 OK`：校验待发布批次，合法行写入暂存表，非法行原样返回至 `rejected`。
- `POST /api/v1/catalog/publish` → `200 OK` / `409 Conflict`：校验 `expected_generation` 乐观锁后签发新世代。
- `POST /api/v1/catalog/restore` → `200 OK` / `409 Conflict`：按历史快照恢复主目录并继续递增目录世代号，保留独立禁售约束。
- `POST /api/v1/restrictions` / `POST /api/v1/grants` / `POST /api/v1/telemetry` → `200 OK`：分别推进 `restriction` / `telemetry` 世代；遥测载荷支持 `layer`、`arm`（`control`/`treatment` 或 `baseline`/`experiment`，兼容 `层/臂` 复合标签）、`exposures`、`failures`、`sampled_at`、`ingested_at`。
- `GET /api/v1/experiment` → `200 OK`：返回实验分流配置（流量比例、失败率阈值、最小样本量）与 `(layer, therapist_group)` 熔断范围台账。
- `POST /api/v1/experiment/config` → `200 OK`：更新分流比例与熔断阈值（`traffic_pct`、`failure_rate_limit`、`min_exposures` 等）。
- `POST /api/v1/experiment/evaluate` → `200 OK`：按 `at` 重算分层技师组熔断报告；**晚于 `at` 到达（`ingested_at`）的记录不参与熔断**，结果合并持久化。
- `POST /api/v1/experiment/rollback` / `POST /api/v1/experiment/restore` → `200 OK`：全局停用/恢复指定排序策略（默认 `cln_diversity_mmr_v1`）。
- `POST /api/v1/breaker/scopes/trip` / `POST /api/v1/breaker/scopes/reset` → `200 OK`：手工熔断/复位 `layer + therapist_group` 粒度范围。
- `GET /api/v1/receipts/<receipt_id>` → `200 OK`（有效） / `409 Conflict`（世代已漂移 `CLN_STALE_EDITION_MISMATCH`，或绑定策略已停用 `CLN_STRATEGY_DISABLED`） / `404 Not Found`。
- `POST /api/v1/receipts/<receipt_id>/feedback` → `200 OK` / `409 Conflict`（陈旧或策略停用回执拦截）。

### 3.1 实验分流与分层熔断契约

- 分流：`execute_cln_query(..., layer=<实验层>, subject_id=<分流主体>)` 在同一层内对 `sha256(salt|layer|subject) % 100` 做确定性分桶；桶号 `< traffic_pct` 进入 `treatment`（新多样性重排 `cln_diversity_mmr_v1`），其余进入 `control`（基线重排 `cln_baseline_rank`，按召回 RRF、目录基础分、曝光位次排序）。
- 熔断范围：粒度为 `(layer, therapist_group)`。范围内聚合到的实验组计数满足 `exposures >= min_exposures` 且 `failures/exposures > failure_rate_limit` 时状态为 `tripped`；样本不足为 `insufficient_sample`（不熔断但全量可见）；零样本为 `insufficient_sample`。
- 回退：熔断范围内技师组的新排班改用基线重排（条目带 `ranking_strategy=cln_baseline_rank` 与 `CLN_BASELINE_*` 决策原因）；同层健康/样本不足技师组仍走新排序，保留新旧对比流量；不做自动整层停试。
- 回执：回执保存 `experiment={layer, assigned_arm, served_strategy, ranking_strategy, group_strategy, affected_scopes}`，摘要纳入策略标识。核验先校四维世代，再校策略：仅当回执使用的新策略被全局停用、或其排班所属技师组范围已熔断且签发时该组走的是新策略时，判 `CLN_STRATEGY_DISABLED`；基线回执与仍健康范围的新策略回执保持有效。

## 4. CLI 子命令约定

- `python3 -m clinicqueue init-db [--force]`：建表并幂等装载 `sample_data/baseline_seed.json`。
- `python3 -m clinicqueue status`：打印当前数据库状态与四维世代。
- `python3 -m clinicqueue rerank-sessions --query "..." [--at ...] [--zone ...] [--layer ...] [--subject-id ...]`：执行单次查询并输出结构化 JSON（含 `experiment_arm`、`ranking_strategy`、`breaker_tripped` 与 `experiment.scope_report`）。排号员始终从该原入口取排班。
- `python3 -m clinicqueue experiment-status`：查看实验配置与技师组熔断范围台账。
- `python3 -m clinicqueue experiment-evaluate --at ... [--layer ...] [--no-persist]`：按查询时点重算分层熔断报告（迟到记录不触发）。
- `python3 -m clinicqueue demo-dirty`：一键演示脏查询退化、零结果轨迹与坏行隔离。
- `python3 -m clinicqueue stage / publish / restore / verify-receipt / feedback`：直接从终端验证目录发布、回滚与回执防漂移（含 `CLN_STRATEGY_DISABLED` 策略停用判定，停用策略旧回执退出码为 2）。
