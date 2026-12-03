"""实验分流与分层熔断的契约数据结构与默认阈值。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

#: 对照组臂：沿用原入口的基线重排（不经过新多样性排序）。
CLN_ARM_CONTROL = "control"
#: 实验组臂：使用新的温度校准 + MMR 多样性重排。
CLN_ARM_TREATMENT = "treatment"

#: 基线排序策略标识（原排序：RRF/目录基础分/曝光位次确定性排序）。
CLN_STRATEGY_BASELINE = "cln_baseline_rank"
#: 新多样性排序策略标识（M6 温度校准 + 技师打散 MMR）。
CLN_STRATEGY_DIVERSITY = "cln_diversity_mmr_v1"

#: 技师组熔断状态。
CLN_SCOPE_HEALTHY = "healthy"
CLN_SCOPE_INSUFFICIENT = "insufficient_sample"
CLN_SCOPE_TRIPPED = "tripped"

#: 回执因排序策略被停用而失效的原因码（区别于四维世代漂移）。
CLN_RECEIPT_STRATEGY_DISABLED = "CLN_STRATEGY_DISABLED"

#: 运行态键。
CLN_CONFIG_STATE_KEY = "cln_experiment_config"
CLN_BREAKER_STATE_KEY = "cln_breaker_scopes"
CLN_STRATEGY_ROLLBACK_KEY = "cln_strategy_rollback"

#: 默认可接受的实验层名（请求未显式传 layer 时归入该层）。
CLN_DEFAULT_LAYER = "clinic_rehab_layer"

#: 臂名别名归一化。
CLN_TREATMENT_ARM_ALIASES: Tuple[str, ...] = (
    CLN_ARM_TREATMENT,
    "experiment",
    "exp",
    "new",
    "diversity",
    "treatment_arm",
)
CLN_CONTROL_ARM_ALIASES: Tuple[str, ...] = (
    CLN_ARM_CONTROL,
    "baseline",
    "ctrl",
    "control_arm",
    "legacy",
    "old",
)


def cln_scope_key(layer: str, therapist_group: str) -> str:
    """熔断范围主键：实验层 + 技师组（\\x1f 分隔，避免名称拼接碰撞）。"""
    return f"{(layer or '').strip()}\x1f{(therapist_group or '').strip()}"


@dataclass(frozen=True)
class RehabExperimentConfig:
    """实验分流与熔断阈值配置（持久化于 ``cln_runtime_state``）。"""

    cln_default_layer: str = CLN_DEFAULT_LAYER
    #: 实验组（新排序）流量百分比 [0, 100]；其余进入对照基线。
    cln_traffic_pct: float = 50.0
    #: 实验组失败率严格大于该阈值才判定超限。
    cln_failure_rate_limit: float = 0.10
    #: 判定熔断所需的最小累计曝光样本数；少于该值只标记样本不足。
    cln_min_exposures: int = 10
    #: SRM 卡方阈值（df=1，p≈0.05 对应 3.841）。
    cln_srm_chi2_limit: float = 3.841458820694124
    #: 是否允许“样本不足但失败占比极高”的技师组按保守策略直接熔断。
    cln_sparse_hard_trip: bool = False
    #: 稀疏组保守熔断所需的最少失败数（配合 cln_sparse_hard_trip）。
    cln_sparse_min_failures: int = 3
    #: 晚于查询时刻到达的记录是否一律不参与熔断（需求硬性约定，保留开关便于审计）。
    cln_exclude_late_arrivals: bool = True
    cln_treatment_arms: Tuple[str, ...] = CLN_TREATMENT_ARM_ALIASES
    cln_control_arms: Tuple[str, ...] = CLN_CONTROL_ARM_ALIASES

    def cln_effective_layer(self, requested_layer: str = "") -> str:
        layer = (requested_layer or "").strip()
        return layer or self.cln_default_layer

    def serialize_cln_config(self) -> Dict[str, Any]:
        return {
            "default_layer": self.cln_default_layer,
            "traffic_pct": self.cln_traffic_pct,
            "failure_rate_limit": self.cln_failure_rate_limit,
            "min_exposures": self.cln_min_exposures,
            "srm_chi2_limit": self.cln_srm_chi2_limit,
            "sparse_hard_trip": self.cln_sparse_hard_trip,
            "sparse_min_failures": self.cln_sparse_min_failures,
            "exclude_late_arrivals": self.cln_exclude_late_arrivals,
            "treatment_arms": list(self.cln_treatment_arms),
            "control_arms": list(self.cln_control_arms),
            "baseline_strategy": CLN_STRATEGY_BASELINE,
            "diversity_strategy": CLN_STRATEGY_DIVERSITY,
        }

    @classmethod
    def cln_from_dict(cls, payload: Optional[Dict[str, Any]]) -> "RehabExperimentConfig":
        if not isinstance(payload, dict) or not payload:
            return cls()
        treatment = payload.get("treatment_arms")
        control = payload.get("control_arms")
        return cls(
            cln_default_layer=str(payload.get("default_layer", CLN_DEFAULT_LAYER) or CLN_DEFAULT_LAYER),
            cln_traffic_pct=float(payload.get("traffic_pct", 50.0)),
            cln_failure_rate_limit=float(payload.get("failure_rate_limit", 0.10)),
            cln_min_exposures=int(payload.get("min_exposures", 10)),
            cln_srm_chi2_limit=float(payload.get("srm_chi2_limit", 3.841458820694124)),
            cln_sparse_hard_trip=bool(payload.get("sparse_hard_trip", False)),
            cln_sparse_min_failures=int(payload.get("sparse_min_failures", 3)),
            cln_exclude_late_arrivals=bool(payload.get("exclude_late_arrivals", True)),
            cln_treatment_arms=tuple(str(a) for a in treatment) if isinstance(treatment, list) and treatment else CLN_TREATMENT_ARM_ALIASES,
            cln_control_arms=tuple(str(a) for a in control) if isinstance(control, list) and control else CLN_CONTROL_ARM_ALIASES,
        )


@dataclass(frozen=True)
class RehabScopeStat:
    """单个 ``(layer, therapist_group)`` 熔断范围在查询时点的聚合统计。"""

    cln_layer: str
    cln_therapist_group: str
    cln_exposures: int = 0
    cln_failures: int = 0
    cln_failure_rate: float = 0.0
    cln_control_exposures: int = 0
    cln_control_failures: int = 0
    cln_treatment_exposures: int = 0
    cln_treatment_failures: int = 0
    cln_observations: int = 0
    cln_late_excluded: int = 0
    cln_status: str = CLN_SCOPE_HEALTHY
    cln_reason: str = ""
    cln_scope_key: str = ""

    def __post_init__(self) -> None:
        if not self.cln_scope_key:
            object.__setattr__(self, "cln_scope_key", cln_scope_key(self.cln_layer, self.cln_therapist_group))

    def serialize_cln_scope(self) -> Dict[str, Any]:
        return {
            "scope_key": self.cln_scope_key,
            "layer": self.cln_layer,
            "therapist_group": self.cln_therapist_group,
            "exposures": self.cln_exposures,
            "failures": self.cln_failures,
            "failure_rate": round(self.cln_failure_rate, 6),
            "control_exposures": self.cln_control_exposures,
            "control_failures": self.cln_control_failures,
            "treatment_exposures": self.cln_treatment_exposures,
            "treatment_failures": self.cln_treatment_failures,
            "observations": self.cln_observations,
            "late_records_excluded": self.cln_late_excluded,
            "status": self.cln_status,
            "reason_code": self.cln_reason,
            "disabled_strategy": CLN_STRATEGY_DIVERSITY if self.cln_status == CLN_SCOPE_TRIPPED else "",
        }


@dataclass(frozen=True)
class RehabScopeReport:
    """一次查询时点的全量技师组熔断评估报告。"""

    cln_at: str
    cln_layer: str
    cln_scopes: Tuple[RehabScopeStat, ...] = field(default_factory=tuple)
    cln_late_records_excluded: int = 0
    cln_srm_chi2: float = 0.0
    cln_srm_breached: bool = False
    cln_srm_reason: str = ""
    cln_pooled_exposures: int = 0
    cln_pooled_failures: int = 0
    cln_pooled_failure_rate: float = 0.0

    @property
    def cln_tripped_scopes(self) -> Tuple[RehabScopeStat, ...]:
        return tuple(s for s in self.cln_scopes if s.cln_status == CLN_SCOPE_TRIPPED)

    @property
    def cln_insufficient_scopes(self) -> Tuple[RehabScopeStat, ...]:
        return tuple(s for s in self.cln_scopes if s.cln_status == CLN_SCOPE_INSUFFICIENT)

    def cln_scope_map(self) -> Dict[str, RehabScopeStat]:
        return {s.cln_scope_key: s for s in self.cln_scopes}

    def serialize_cln_report(self) -> Dict[str, Any]:
        return {
            "evaluated_at": self.cln_at,
            "layer": self.cln_layer,
            "late_records_excluded": self.cln_late_records_excluded,
            "pooled_exposures": self.cln_pooled_exposures,
            "pooled_failures": self.cln_pooled_failures,
            "pooled_failure_rate": round(self.cln_pooled_failure_rate, 6),
            "srm_chi2": round(self.cln_srm_chi2, 6),
            "srm_breached": self.cln_srm_breached,
            "srm_reason": self.cln_srm_reason,
            "scopes": [s.serialize_cln_scope() for s in self.cln_scopes],
            "tripped_scopes": [s.cln_scope_key for s in self.cln_tripped_scopes],
            "insufficient_scopes": [s.cln_scope_key for s in self.cln_insufficient_scopes],
        }


@dataclass(frozen=True)
class RehabBreakerScopeState:
    """持久化的单个熔断范围状态（重启后仍可用于回执核验）。"""

    cln_scope_key: str
    cln_layer: str
    cln_therapist_group: str
    cln_status: str = CLN_SCOPE_TRIPPED
    cln_reason: str = ""
    cln_disabled_strategy: str = CLN_STRATEGY_DIVERSITY
    cln_exposures: int = 0
    cln_failures: int = 0
    cln_failure_rate: float = 0.0
    cln_tripped_at: str = ""
    cln_updated_at: str = ""

    def serialize_cln_state(self) -> Dict[str, Any]:
        return {
            "scope_key": self.cln_scope_key,
            "layer": self.cln_layer,
            "therapist_group": self.cln_therapist_group,
            "status": self.cln_status,
            "reason_code": self.cln_reason,
            "disabled_strategy": self.cln_disabled_strategy,
            "exposures": self.cln_exposures,
            "failures": self.cln_failures,
            "failure_rate": round(self.cln_failure_rate, 6),
            "tripped_at": self.cln_tripped_at,
            "updated_at": self.cln_updated_at,
        }

    @classmethod
    def cln_from_dict(cls, key: str, doc: Dict[str, Any]) -> "RehabBreakerScopeState":
        layer, _, group = key.partition("\x1f")
        return cls(
            cln_scope_key=key,
            cln_layer=str(doc.get("layer", layer)),
            cln_therapist_group=str(doc.get("therapist_group", group)),
            cln_status=str(doc.get("status", CLN_SCOPE_TRIPPED)),
            cln_reason=str(doc.get("reason_code", doc.get("reason", ""))),
            cln_disabled_strategy=str(doc.get("disabled_strategy", CLN_STRATEGY_DIVERSITY)),
            cln_exposures=int(doc.get("exposures", 0)),
            cln_failures=int(doc.get("failures", 0)),
            cln_failure_rate=float(doc.get("failure_rate", 0.0)),
            cln_tripped_at=str(doc.get("tripped_at", "")),
            cln_updated_at=str(doc.get("updated_at", "")),
        )


@dataclass(frozen=True)
class RehabBreakerState:
    """``cln_breaker_scopes`` 运行态文档的内存模型。"""

    cln_updated_at: str = ""
    cln_scopes: Dict[str, RehabBreakerScopeState] = field(default_factory=dict)
    #: 全局策略回退开关：被整体停用的排序策略标识集合（如整层紧急回退）。
    cln_disabled_strategies: Tuple[str, ...] = ()
    cln_rollback_reason: str = ""

    def cln_is_scope_tripped(self, layer: str, therapist_group: str) -> bool:
        state = self.cln_scopes.get(cln_scope_key(layer, therapist_group))
        return bool(state is not None and state.cln_status == CLN_SCOPE_TRIPPED)

    def cln_is_strategy_disabled(self, strategy: str) -> bool:
        return bool(strategy and strategy in self.cln_disabled_strategies)

    def serialize_cln_breaker(self) -> Dict[str, Any]:
        return {
            "updated_at": self.cln_updated_at,
            "tripped_count": sum(1 for s in self.cln_scopes.values() if s.cln_status == CLN_SCOPE_TRIPPED),
            "scopes": {k: s.serialize_cln_state() for k, s in sorted(self.cln_scopes.items())},
            "disabled_strategies": list(self.cln_disabled_strategies),
            "rollback_reason": self.cln_rollback_reason,
        }


@dataclass(frozen=True)
class RehabRoutingDecision:
    """一次排号查询的实验分流与排序策略路由结论。"""

    cln_layer: str
    cln_subject_id: str
    cln_bucket: int
    cln_assigned_arm: str
    cln_assigned_strategy: str
    cln_served_strategy: str
    cln_served_arm: str
    cln_fallback: bool
    cln_breaker_tripped: bool
    cln_trip_reason: str
    cln_group_strategy: Dict[str, str] = field(default_factory=dict)
    cln_affected_scopes: Tuple[str, ...] = ()
    cln_report: Optional[RehabScopeReport] = None

    def serialize_cln_routing(self) -> Dict[str, Any]:
        report = self.cln_report.serialize_cln_report() if self.cln_report is not None else {}
        return {
            "layer": self.cln_layer,
            "subject_id": self.cln_subject_id,
            "bucket": self.cln_bucket,
            "assigned_arm": self.cln_assigned_arm,
            "assigned_strategy": self.cln_assigned_strategy,
            "served_arm": self.cln_served_arm,
            "served_strategy": self.cln_served_strategy,
            "fallback_to_baseline": self.cln_fallback,
            "breaker_tripped": self.cln_breaker_tripped,
            "breaker_reason": self.cln_trip_reason,
            "group_strategy": dict(self.cln_group_strategy),
            "affected_scopes": list(self.cln_affected_scopes),
            "scope_report": report,
        }
