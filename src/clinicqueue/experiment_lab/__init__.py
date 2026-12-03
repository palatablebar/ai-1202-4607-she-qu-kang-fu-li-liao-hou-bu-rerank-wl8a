"""理疗候补重排实验分流与分层熔断域（M8）。

职责：
- 在互斥实验层（``layer``）内按分流主体（``subject_id``）做确定性哈希分桶；
- 按 ``(layer, therapist_group)`` 粒度聚合“到达时刻不晚于查询时刻”的实验指标，
  以最小样本量门槛 + 失败率阈值判定技师组熔断范围；
- 熔断范围内的新排序（treatment / 多样性 MMR）回退为基线重排（control / baseline）；
- 向回执核验提供“停用策略”判定：仅绑定已停用排序策略的旧回执失效，基线回执保持有效。
"""

from clinicqueue.experiment_lab.contracts import (
    CLN_ARM_CONTROL,
    CLN_ARM_TREATMENT,
    CLN_STRATEGY_BASELINE,
    CLN_STRATEGY_DIVERSITY,
    RehabBreakerScopeState,
    RehabBreakerState,
    RehabExperimentConfig,
    RehabRoutingDecision,
    RehabScopeStat,
    RehabScopeReport,
)
from clinicqueue.experiment_lab.splitter import cln_assign_arm, cln_bucket_subject
from clinicqueue.experiment_lab.guardrail import (
    cln_aggregate_scope_report,
    cln_classify_arm,
    cln_resolve_point_layer,
    cln_parse_iso_ts,
)
from clinicqueue.experiment_lab.service import RehabExperimentService

__all__ = [
    "CLN_ARM_CONTROL",
    "CLN_ARM_TREATMENT",
    "CLN_STRATEGY_BASELINE",
    "CLN_STRATEGY_DIVERSITY",
    "RehabBreakerScopeState",
    "RehabBreakerState",
    "RehabExperimentConfig",
    "RehabRoutingDecision",
    "RehabScopeStat",
    "RehabScopeReport",
    "RehabExperimentService",
    "cln_assign_arm",
    "cln_bucket_subject",
    "cln_aggregate_scope_report",
    "cln_classify_arm",
    "cln_resolve_point_layer",
    "cln_parse_iso_ts",
]
