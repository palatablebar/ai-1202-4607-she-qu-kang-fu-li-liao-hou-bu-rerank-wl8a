> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 社区康复理疗候补重排（`clinicqueue`）

面向**社区康复中心排号员**的纯 Python 3.11 标准库后端服务，围绕**理疗项目临期空档候补队列**提供在线检索、目录暂存发布与回滚、禁售与窗口校验、双时点遥测兼容及回执审计能力，最终输出**满足技师分散度与开诊截止时效的推荐排班表**。

## 核心特性

- **零第三方依赖**：全程仅使用 Python 3.11 标准库（`sqlite3`、`http.server.ThreadingHTTPServer`、`dataclasses`、`argparse`、`unittest`），无需联网装包。
- **持久化状态与版本传播**：内置 SQLite WAL 账本与原子 JSON 回执导出，维护 `lexicon`、`catalog`、`restriction`、`telemetry` 四维世代号。
- **双形态交互**：提供结构化 CLI 子命令与 JSON HTTP API，内置 `sample_data/baseline_seed.json` 与 `sample_data/dirty_scenario.json`。

## 模块结构

- **M1 `therapy_intent`（理疗项目意图解析）**：解析康复项目俗称与部位需求并维持原文偏移。
- **M2 `session_catalog`（理疗空档增量目录）**：管理临期释出空档的暂存校验、乐观锁发布与回滚。
- **M3 `contraindication_gate`（禁忌证与开诊截止拦截）**：按半开开诊截止窗与禁忌项过滤不可排班空档。
- **M4 `slot_recall`（项目与时段多路召回）**：融合项目语义倒排与临近开诊通道得分，抗尺度漂移。
- **M5 `attendance_signals`（爽约率双时点特征）**：读取请求前已达的时段履约率，防止未来就诊记录穿越。
- **M6 `diversity_reranker`（温度校准与多样性重排）**：执行防溢出温度校准、MMR 技师打散与时效衰减重排。
- **M7 `booking_voucher`（候补排号回执核验）**：保存排号凭据与上游世代，空档或禁忌变化后拒绝旧回执。
- **M8 `experiment_lab`（实验分流与分层熔断）**：实验层内按分流主体确定性哈希分桶（control 基线重排 / treatment 多样性 MMR）；按 `(layer, therapist_group)` 聚合到达时点前的失败率与样本量，超限范围熔断并把范围内新排班回退基线；晚于查询时刻到达的记录不触发熔断；回执绑定排序策略，回退时仅停用策略的旧回执失效。排号员仍从 `/api/v1/sessions` 原入口取排班、经 `/api/v1/receipts/<id>` 核验回执。

## 快速开始

```bash
# 1. 初始化数据并检查状态
PYTHONPATH=src python3 -m clinicqueue init-db
PYTHONPATH=src python3 -m clinicqueue status

# 2. 执行常规查询与脏数据退化演示
PYTHONPATH=src python3 -m clinicqueue rerank-sessions --query "肩周松解空档 康复" --at "2026-12-02T10:00:00Z"
PYTHONPATH=src python3 -m clinicqueue demo-dirty

# 2b. 实验分流 + 技师组粒度熔断（原入口取排班，迟到记录不触发）
PYTHONPATH=src python3 -m clinicqueue rerank-sessions --query "肩周松解空档 康复" --at "2026-12-02T10:00:00Z" --zone "张技师组" --layer rehab_exp --subject-id clerk-subj-1
PYTHONPATH=src python3 -m clinicqueue experiment-evaluate --at "2026-12-02T11:00:00Z" --layer rehab_exp
PYTHONPATH=src python3 -m clinicqueue experiment-status

# 3. 启动 HTTP 服务（默认端口 18246）
PYTHONPATH=src python3 -m clinicqueue serve --host 0.0.0.0 --port 18246
```

## 运行测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
pytest -q
```

## Docker Compose 部署

```bash
docker compose up -d --build
curl -s http://127.0.0.1:18246/healthz
```

更多契约与运维细节请参阅 `docs/SPEC.md`、`docs/DEPTH.md` 与 `docs/RUNBOOK.md`。
