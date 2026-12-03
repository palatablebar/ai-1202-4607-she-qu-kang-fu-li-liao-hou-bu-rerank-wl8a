# 社区康复理疗候补重排架构与工程深度登记

- **所属领域**：AI/ML — 搜索与推荐（精排重排与多样性-时效约束）
- **服务角色**：面向社区康复中心排号员，承接理疗项目临期空档候补队列并输出满足技师分散度与开诊截止时效的推荐排班表
- **运行依赖**：Python 3.11 纯标准库（零第三方依赖），持久化基于 SQLite WAL 与原子 JSON 导出
- **跨模块版本传播**：词典（lexicon）、目录（catalog）、限制/授权（restriction）、遥测（telemetry）四维世代号经 SQLite 台账单调推进，并在回执核验与反馈提交时严格校对

## 功能模块

| 编号 | 模块名称 | 职责摘要 | 核心文件 | 验证测试 |
| --- | --- | --- | --- | --- |
| M1 | 理疗项目意图解析 | 解析康复项目俗称与部位需求并维持原文偏移。 | `src/clinicqueue/therapy_intent/contracts.py`, `src/clinicqueue/therapy_intent/rehab_parser.py`, `src/clinicqueue/therapy_intent/service.py` | `tests/test_therapy_intent.py` |
| M2 | 理疗空档增量目录 | 管理临期释出空档的暂存校验、乐观锁发布与回滚。 | `src/clinicqueue/session_catalog/contracts.py`, `src/clinicqueue/session_catalog/slot_editions.py`, `src/clinicqueue/session_catalog/service.py` | `tests/test_session_catalog.py` |
| M3 | 禁忌证与开诊截止拦截 | 按半开开诊截止窗与禁忌项过滤不可排班空档。 | `src/clinicqueue/contraindication_gate/contracts.py`, `src/clinicqueue/contraindication_gate/clinical_guard.py`, `src/clinicqueue/contraindication_gate/service.py` | `tests/test_contraindication_gate.py` |
| M4 | 项目与时段多路召回 | 融合项目语义倒排与临近开诊通道得分，抗尺度漂移。 | `src/clinicqueue/slot_recall/contracts.py`, `src/clinicqueue/slot_recall/therapy_recall.py`, `src/clinicqueue/slot_recall/service.py` | `tests/test_slot_recall.py` |
| M5 | 爽约率双时点特征 | 读取请求前已达的时段履约率，防止未来就诊记录穿越。 | `src/clinicqueue/attendance_signals/contracts.py`, `src/clinicqueue/attendance_signals/noshow_feed.py`, `src/clinicqueue/attendance_signals/service.py` | `tests/test_attendance_signals.py` |
| M6 | 温度校准与多样性重排 | 执行防溢出温度校准、MMR 技师打散与时效衰减重排。 | `src/clinicqueue/diversity_reranker/contracts.py`, `src/clinicqueue/diversity_reranker/mmr_scheduler.py`, `src/clinicqueue/diversity_reranker/service.py` | `tests/test_diversity_reranker.py` |
| M7 | 候补排号回执核验 | 保存排号凭据与上游世代，空档或禁忌变化后拒绝旧回执。 | `src/clinicqueue/booking_voucher/contracts.py`, `src/clinicqueue/booking_voucher/queue_audit.py`, `src/clinicqueue/booking_voucher/service.py` | `tests/test_booking_voucher.py` |

## 深度陷阱登记表

| 陷阱编号 | 业务边界与故障场景 | 处理位置 | 验证测试 |
| --- | --- | --- | --- |
| TRAP-19 | 禁售与授权有效窗口严格按左闭右开 [start, end) 判定，起止边界不误放也不误杀 | `src/clinicqueue/contraindication_gate/clinical_guard.py` | `tests/test_contraindication_gate.py::TestRehabSlotRestriction::test_half_open_window_boundary` |
| TRAP-23 | 目录发布与回滚校验预期世代号（乐观锁），冲突返回冲突异常，回滚时世代继续单调递增 | `src/clinicqueue/session_catalog/service.py` | `tests/test_session_catalog.py::TestRehabSlotCatalog::test_optimistic_lock_and_monotonic_restore` |
| TRAP-24 | 重排阶段按区域份额与新品保底规则平衡排序，避免单一来源垄断前排曝光 | `src/clinicqueue/diversity_reranker/mmr_scheduler.py` | `tests/test_diversity_reranker.py::TestRehabSlotRanker::test_quota_and_diversity_allocation` |
| TRAP-26 | 回执与审计快照经临时文件刷盘后原子替换写入，服务重启后可完整回读状态 | `src/clinicqueue/booking_voucher/queue_audit.py` | `tests/test_booking_voucher.py::TestRehabSlotAudit::test_atomic_receipt_export_and_reload` |
| TRAP-31 | 排序重排强制执行同区域上限约束，超出配额的候选项延后顺延或让位其他分区 | `src/clinicqueue/diversity_reranker/mmr_scheduler.py` | `tests/test_diversity_reranker.py::TestRehabSlotRanker::test_diversity_zone_cap_enforced` |
| TRAP-35 | 回执绑定词典/目录/限制/遥测四维世代摘要，任一上游变更后沿用旧回执立即拦截 | `src/clinicqueue/booking_voucher/service.py` | `tests/test_booking_voucher.py::TestRehabSlotAudit::test_stale_receipt_rejected_after_mutation` |
| TRAP-42 | 结合词条倒排与代码编码双路召回并采用倒数秩融合（RRF）生成稳定候选集 | `src/clinicqueue/slot_recall/therapy_recall.py` | `tests/test_slot_recall.py::TestRehabSlotRecall::test_dual_channel_rrf_fusion` |
| TRAP-43 | 禁售/停权规则独立于目录快照持久化，目录回滚至旧世代后不会复活已禁售项 | `src/clinicqueue/contraindication_gate/service.py` | `tests/test_contraindication_gate.py::TestRehabSlotRestriction::test_restriction_survives_catalog_restore` |
| TRAP-44 | 基于历史展示位次应用逆倾向加权（IPS）消除高位偏置，并对新入库项施加冷启扶植 | `src/clinicqueue/slot_recall/therapy_recall.py` | `tests/test_slot_recall.py::TestRehabSlotRecall::test_ips_debias_and_new_item_boost` |
| TRAP-50 | 监测实验分组流量配比偏斜（SRM）及异常失败率，超阈值立即触发护栏告警与熔断 | `src/clinicqueue/attendance_signals/noshow_feed.py` | `tests/test_attendance_signals.py::TestRehabSlotTelemetry::test_srm_guardrail_breach_detection` |
| TRAP-53 | 上游词典、目录、禁售或遥测任一变更均推进对应世代位并向回执与审计模块实时传播 | `src/clinicqueue/booking_voucher/service.py` | `tests/test_booking_voucher.py::TestRehabSlotAudit::test_edition_vector_propagation` |
| TRAP-54 | 脏查询、空白字符或过期凭据进入请求链时优雅退化并返回清晰可观测状态，不崩溃 | `src/clinicqueue/therapy_intent/service.py` | `tests/test_therapy_intent.py::TestRehabSlotLexicon::test_dirty_query_graceful_degradation` |
