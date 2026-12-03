"""实验分流与分层熔断的持久化服务：配置、熔断范围台账、路由与回执策略判定。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

from clinicqueue.experiment_lab.contracts import (
    CLN_BREAKER_STATE_KEY,
    CLN_CONFIG_STATE_KEY,
    CLN_RECEIPT_STRATEGY_DISABLED,
    CLN_STRATEGY_BASELINE,
    CLN_STRATEGY_DIVERSITY,
    CLN_STRATEGY_ROLLBACK_KEY,
    CLN_SCOPE_TRIPPED,
    RehabBreakerScopeState,
    RehabBreakerState,
    RehabExperimentConfig,
    RehabRoutingDecision,
    RehabScopeReport,
    cln_scope_key,
)
from clinicqueue.experiment_lab.guardrail import cln_aggregate_scope_report, cln_arrived_by
from clinicqueue.experiment_lab.splitter import cln_assign_arm, cln_anonymous_subject


class RehabExperimentService:
    """实验层分流、技师组粒度熔断状态机与回执停用策略核验。"""

    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    # ------------------------------------------------------------------ config
    def load_cln_config(self) -> RehabExperimentConfig:
        cln_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            (CLN_CONFIG_STATE_KEY,),
        ).fetchone()
        if cln_row is None:
            return RehabExperimentConfig()
        try:
            return RehabExperimentConfig.cln_from_dict(json.loads(cln_row[0]))
        except (ValueError, TypeError, json.JSONDecodeError):
            return RehabExperimentConfig()

    def save_cln_config(self, cln_payload: Dict[str, Any], cln_at: str) -> RehabExperimentConfig:
        cln_current = self.load_cln_config().serialize_cln_config()
        cln_merged: Dict[str, Any] = dict(cln_current)
        # 同时接受契约序列化键与请求体常见的下划线/简写键。
        cln_alias = {
            "default_layer": "default_layer",
            "layer": "default_layer",
            "traffic_pct": "traffic_pct",
            "traffic_ratio": "traffic_pct",
            "treatment_pct": "traffic_pct",
            "failure_rate_limit": "failure_rate_limit",
            "failure_threshold": "failure_rate_limit",
            "failure_rate_threshold": "failure_rate_limit",
            "min_exposures": "min_exposures",
            "min_samples": "min_exposures",
            "min_sample_size": "min_exposures",
            "srm_chi2_limit": "srm_chi2_limit",
            "sparse_hard_trip": "sparse_hard_trip",
            "sparse_min_failures": "sparse_min_failures",
            "exclude_late_arrivals": "exclude_late_arrivals",
            "treatment_arms": "treatment_arms",
            "control_arms": "control_arms",
        }
        for cln_raw_key, cln_val in cln_payload.items():
            if cln_raw_key in ("at",):
                continue
            cln_target = cln_alias.get(str(cln_raw_key))
            if cln_target is not None:
                cln_merged[cln_target] = cln_val
        cln_config = RehabExperimentConfig.cln_from_dict(cln_merged)
        cln_doc = json.dumps(cln_config.serialize_cln_config(), ensure_ascii=False)
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (CLN_CONFIG_STATE_KEY, cln_doc, cln_at),
            )
        return cln_config

    # ----------------------------------------------------------------- breaker
    def load_cln_breaker_state(self) -> RehabBreakerState:
        cln_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            (CLN_BREAKER_STATE_KEY,),
        ).fetchone()
        cln_scopes: Dict[str, RehabBreakerScopeState] = {}
        cln_updated_at = ""
        if cln_row is not None:
            try:
                cln_doc = json.loads(cln_row[0])
                cln_updated_at = str(cln_doc.get("updated_at", ""))
                for cln_key, cln_scope_doc in (cln_doc.get("scopes", {}) or {}).items():
                    cln_scopes[str(cln_key)] = RehabBreakerScopeState.cln_from_dict(str(cln_key), cln_scope_doc)
            except (ValueError, TypeError, json.JSONDecodeError):
                cln_scopes = {}
        cln_rb_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            (CLN_STRATEGY_ROLLBACK_KEY,),
        ).fetchone()
        disabled: Tuple[str, ...] = ()
        reason = ""
        if cln_rb_row is not None:
            try:
                cln_rb = json.loads(cln_rb_row[0])
                disabled = tuple(str(s) for s in (cln_rb.get("disabled_strategies", []) or []))
                reason = str(cln_rb.get("reason", ""))
            except (ValueError, TypeError, json.JSONDecodeError):
                disabled = ()
        return RehabBreakerState(
            cln_updated_at=cln_updated_at,
            cln_scopes=cln_scopes,
            cln_disabled_strategies=disabled,
            cln_rollback_reason=reason,
        )

    def _save_cln_breaker_state(self, cln_state: RehabBreakerState, cln_at: str) -> None:
        cln_doc = {
            "version": 1,
            "updated_at": cln_at or cln_state.cln_updated_at,
            "scopes": {k: s.serialize_cln_state() for k, s in sorted(cln_state.cln_scopes.items())},
        }
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (CLN_BREAKER_STATE_KEY, json.dumps(cln_doc, ensure_ascii=False), cln_at),
            )

    def reconcile_cln_report(self, cln_report: RehabScopeReport, cln_at: str) -> RehabBreakerState:
        """把报告中新判定熔断的范围合并进持久化台账（熔断保持粘性，直到显式复位）。"""
        cln_state = self.load_cln_breaker_state()
        cln_scopes = dict(cln_state.cln_scopes)
        for cln_scope in cln_report.cln_tripped_scopes:
            cln_existing = cln_scopes.get(cln_scope.cln_scope_key)
            cln_tripped_at = (cln_existing.cln_tripped_at if cln_existing is not None and cln_existing.cln_status == CLN_SCOPE_TRIPPED else cln_at)
            cln_scopes[cln_scope.cln_scope_key] = RehabBreakerScopeState(
                cln_scope_key=cln_scope.cln_scope_key,
                cln_layer=cln_scope.cln_layer,
                cln_therapist_group=cln_scope.cln_therapist_group,
                cln_status=CLN_SCOPE_TRIPPED,
                cln_reason=cln_scope.cln_reason,
                cln_disabled_strategy=CLN_STRATEGY_DIVERSITY,
                cln_exposures=cln_scope.cln_treatment_exposures or cln_scope.cln_exposures,
                cln_failures=cln_scope.cln_treatment_failures or cln_scope.cln_failures,
                cln_failure_rate=cln_scope.cln_failure_rate,
                cln_tripped_at=cln_tripped_at,
                cln_updated_at=cln_at,
            )
        cln_new_state = RehabBreakerState(
            cln_updated_at=cln_at,
            cln_scopes=cln_scopes,
            cln_disabled_strategies=cln_state.cln_disabled_strategies,
            cln_rollback_reason=cln_state.cln_rollback_reason,
        )
        self._save_cln_breaker_state(cln_new_state, cln_at)
        return cln_new_state

    def trip_cln_scope(
        self,
        layer: str,
        therapist_group: str,
        reason: str,
        at: str,
        *,
        exposures: int = 0,
        failures: int = 0,
        failure_rate: float = 0.0,
    ) -> Dict[str, Any]:
        cln_layer = (layer or "").strip() or self.load_cln_config().cln_default_layer
        cln_group = (therapist_group or "").strip()
        if not cln_group:
            raise ValueError("CLN_MISSING_THERAPIST_GROUP")
        cln_key = cln_scope_key(cln_layer, cln_group)
        cln_state = self.load_cln_breaker_state()
        cln_scopes = dict(cln_state.cln_scopes)
        cln_scopes[cln_key] = RehabBreakerScopeState(
            cln_scope_key=cln_key,
            cln_layer=cln_layer,
            cln_therapist_group=cln_group,
            cln_status=CLN_SCOPE_TRIPPED,
            cln_reason=str(reason or "CLN_MANUAL_SCOPE_TRIP"),
            cln_disabled_strategy=CLN_STRATEGY_DIVERSITY,
            cln_exposures=int(exposures),
            cln_failures=int(failures),
            cln_failure_rate=float(failure_rate),
            cln_tripped_at=at,
            cln_updated_at=at,
        )
        cln_new = RehabBreakerState(
            cln_updated_at=at,
            cln_scopes=cln_scopes,
            cln_disabled_strategies=cln_state.cln_disabled_strategies,
            cln_rollback_reason=cln_state.cln_rollback_reason,
        )
        self._save_cln_breaker_state(cln_new, at)
        return cln_scopes[cln_key].serialize_cln_state()

    def reset_cln_scopes(self, at: str, layer: str = "", therapist_group: str = "") -> Dict[str, Any]:
        cln_state = self.load_cln_breaker_state()
        cln_scopes = dict(cln_state.cln_scopes)
        cln_layer = (layer or "").strip()
        cln_group = (therapist_group or "").strip()
        if cln_layer and cln_group:
            cln_scopes.pop(cln_scope_key(cln_layer, cln_group), None)
        elif cln_layer:
            cln_scopes = {k: s for k, s in cln_scopes.items() if s.cln_layer != cln_layer}
        else:
            cln_scopes = {}
        cln_new = RehabBreakerState(
            cln_updated_at=at,
            cln_scopes=cln_scopes,
            cln_disabled_strategies=cln_state.cln_disabled_strategies,
            cln_rollback_reason=cln_state.cln_rollback_reason,
        )
        self._save_cln_breaker_state(cln_new, at)
        return {"reset": True, "remaining_tripped": sum(1 for s in cln_scopes.values() if s.cln_status == CLN_SCOPE_TRIPPED)}

    def rollback_cln_strategy(self, strategy: str, reason: str, at: str) -> Dict[str, Any]:
        cln_strategy = str(strategy or CLN_STRATEGY_DIVERSITY).strip()
        cln_state = self.load_cln_breaker_state()
        cln_disabled = tuple(dict.fromkeys((*cln_state.cln_disabled_strategies, cln_strategy)))
        cln_doc = {"disabled_strategies": list(cln_disabled), "reason": str(reason or "CLN_MANUAL_STRATEGY_ROLLBACK"), "at": at}
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (CLN_STRATEGY_ROLLBACK_KEY, json.dumps(cln_doc, ensure_ascii=False), at),
            )
        return {"rolled_back_strategy": cln_strategy, "disabled_strategies": list(cln_disabled)}

    def restore_cln_strategy(self, strategy: str, at: str) -> Dict[str, Any]:
        cln_strategy = str(strategy or CLN_STRATEGY_DIVERSITY).strip()
        cln_state = self.load_cln_breaker_state()
        cln_disabled = tuple(s for s in cln_state.cln_disabled_strategies if s != cln_strategy)
        cln_doc = {"disabled_strategies": list(cln_disabled), "reason": "", "at": at}
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (CLN_STRATEGY_ROLLBACK_KEY, json.dumps(cln_doc, ensure_ascii=False), at),
            )
        return {"restored_strategy": cln_strategy, "disabled_strategies": list(cln_disabled)}

    # ------------------------------------------------------------- evaluation
    def evaluate_cln_report(
        self,
        at: str,
        layer: str = "",
        readings: Optional[Sequence[Any]] = None,
        clinic_slots: Optional[Sequence[Any]] = None,
        *,
        persist: bool = True,
    ) -> RehabScopeReport:
        cln_config = self.load_cln_config()
        if readings is None or clinic_slots is None:
            from clinicqueue.attendance_signals.service import RehabSlotTelemetryService
            from clinicqueue.session_catalog.service import RehabSlotCatalogService

            if readings is None:
                readings = RehabSlotTelemetryService(self._cln_conn).list_cln_points()
            if clinic_slots is None:
                clinic_slots = RehabSlotCatalogService(self._cln_conn).list_cln_items()
        cln_report = cln_aggregate_scope_report(readings, clinic_slots, at, cln_config, layer)
        if persist:
            self.reconcile_cln_report(cln_report, at)
        return cln_report

    def build_cln_routing(
        self,
        *,
        at: str,
        layer: str = "",
        subject_id: str = "",
        user_id: Optional[str] = None,
        query_text: str = "",
        readings: Sequence[Any],
        clinic_slots: Sequence[Any],
        candidate_groups: Optional[Sequence[str]] = None,
        persist: bool = True,
    ) -> RehabRoutingDecision:
        """计算分流臂与每个技师组的生效排序策略，并合并熔断台账。"""
        cln_config = self.load_cln_config()
        cln_layer = cln_config.cln_effective_layer(layer)
        cln_subject = (subject_id or "").strip() or cln_anonymous_subject(query_text, user_id or "")
        cln_assigned_arm, cln_bucket = cln_assign_arm(cln_layer, cln_subject, cln_config.cln_traffic_pct)
        cln_assigned_strategy = (
            CLN_STRATEGY_DIVERSITY if cln_assigned_arm == "treatment" else CLN_STRATEGY_BASELINE
        )

        cln_report = cln_aggregate_scope_report(readings, clinic_slots, at, cln_config, cln_layer)
        if persist:
            self.reconcile_cln_report(cln_report, at)
        cln_persisted = self.load_cln_breaker_state()

        cln_group_set = {g for g in (candidate_groups or []) if g}
        if not cln_group_set:
            cln_group_set = {str(getattr(it, "therapist_group", "") or "") for it in clinic_slots}
            cln_group_set.discard("")

        cln_tripped_map = cln_report.cln_scope_map()
        cln_affected: List[str] = []
        cln_group_strategy: Dict[str, str] = {}
        for cln_group in sorted(cln_group_set):
            cln_key = cln_scope_key(cln_layer, cln_group)
            cln_scope = cln_tripped_map.get(cln_key)
            # 以持久化台账为准（手工熔断/先前查询已确认的范围同样生效）；
            # 但熔断确认时刻晚于本次查询时刻时不影响该查询（迟到数据不穿越）。
            cln_persisted_scope = cln_persisted.cln_scopes.get(cln_key)
            cln_persisted_active = bool(
                cln_persisted_scope is not None
                and cln_persisted_scope.cln_status == CLN_SCOPE_TRIPPED
                and (not cln_persisted_scope.cln_tripped_at or cln_arrived_by(cln_persisted_scope.cln_tripped_at, at))
            )
            if (cln_scope is not None and cln_scope.cln_status == CLN_SCOPE_TRIPPED) or cln_persisted_active:
                cln_group_strategy[cln_group] = CLN_STRATEGY_BASELINE
                cln_affected.append(cln_key)
            elif cln_assigned_arm == "control":
                cln_group_strategy[cln_group] = CLN_STRATEGY_BASELINE
            else:
                cln_group_strategy[cln_group] = CLN_STRATEGY_DIVERSITY

        cln_fallback = cln_assigned_arm == "treatment" and bool(cln_affected)
        cln_breaker_tripped = bool(cln_affected)
        cln_reason = "CLN_SCOPE_BREAKER:" + ",".join(cln_affected[:5]) if cln_affected else ""
        # 默认按分流臂服务：control -> 基线，treatment -> 多样性新排序。
        cln_served_strategy = cln_assigned_strategy
        cln_served_arm = cln_assigned_arm

        # 全局策略回退开关：被整体停用的新策略对所有技师组生效，新排班一律基线重排。
        cln_global_rollback = cln_persisted.cln_disabled_strategies
        if CLN_STRATEGY_DIVERSITY in cln_global_rollback:
            cln_group_strategy = {g: CLN_STRATEGY_BASELINE for g in cln_group_strategy}
            cln_affected = list(dict.fromkeys([*cln_affected, "global:" + CLN_STRATEGY_DIVERSITY]))
            cln_fallback = True
            cln_breaker_tripped = True
            cln_served_strategy = CLN_STRATEGY_BASELINE
            cln_served_arm = "control"
            cln_reason = "CLN_GLOBAL_STRATEGY_ROLLBACK:" + CLN_STRATEGY_DIVERSITY
        elif cln_fallback:
            if all(cln_group_strategy.get(g) == CLN_STRATEGY_BASELINE for g in cln_group_set):
                # 查询的全部目标组都在熔断范围（如 zone 命中单个异常组）：整体回退基线。
                cln_served_strategy = CLN_STRATEGY_BASELINE
                cln_served_arm = "control"
            else:
                # 多技师组查询：熔断范围内的组回退基线，其余组仍跑新排序以保留对照流量。
                cln_served_strategy = CLN_STRATEGY_DIVERSITY
                cln_served_arm = cln_assigned_arm

        return RehabRoutingDecision(
            cln_layer=cln_layer,
            cln_subject_id=cln_subject,
            cln_bucket=cln_bucket,
            cln_assigned_arm=cln_assigned_arm,
            cln_assigned_strategy=cln_assigned_strategy,
            cln_served_strategy=cln_served_strategy,
            cln_served_arm=cln_served_arm,
            cln_fallback=cln_fallback,
            cln_breaker_tripped=cln_breaker_tripped,
            cln_trip_reason=cln_reason,
            cln_group_strategy=cln_group_strategy,
            cln_affected_scopes=tuple(cln_affected),
            cln_report=cln_report,
        )

    # ------------------------------------------------------- receipt auditing
    def cln_receipt_item_groups(self, item_ids: Sequence[str]) -> Dict[str, str]:
        if not item_ids:
            return {}
        cln_placeholders = ",".join("?" for _ in item_ids)
        cln_rows = self._cln_conn.execute(
            f"SELECT slot_id, therapist_group FROM cln_active_sessions WHERE slot_id IN ({cln_placeholders})",
            tuple(item_ids),
        ).fetchall()
        return {str(r[0]): str(r[1] or "") for r in cln_rows}

    def check_cln_receipt_strategy(self, slip: Any) -> Tuple[bool, str, Dict[str, Any]]:
        """核验回执绑定的排序策略当前是否已被停用。

        返回 ``(blocked, reason_code, detail)``。仅当回执使用了已停用的新排序
        策略（全局回退或其排班所属技师组范围已熔断且当时走的是新策略）时拦截；
        基线（control）回执与仍健康范围的新策略回执保持有效。
        """
        cln_exp = dict(getattr(slip, "cln_experiment", {}) or {})
        # 特性上线前签发的旧回执没有策略标记；在线排序历来是新多样性策略，按此归属。
        cln_receipt_strategy = str(cln_exp.get("ranking_strategy", "") or CLN_STRATEGY_DIVERSITY)
        if not cln_receipt_strategy:
            cln_receipt_strategy = CLN_STRATEGY_DIVERSITY
        cln_layer = str(cln_exp.get("layer", "") or "")
        cln_group_strategy = cln_exp.get("group_strategy", {}) or {}
        if not isinstance(cln_group_strategy, dict):
            cln_group_strategy = {}
        cln_state = self.load_cln_breaker_state()

        if cln_state.cln_is_strategy_disabled(cln_receipt_strategy):
            return True, CLN_RECEIPT_STRATEGY_DISABLED, {
                "level": "strategy",
                "receipt_strategy": cln_receipt_strategy,
                "disabled_strategies": list(cln_state.cln_disabled_strategies),
                "rollback_reason": cln_state.cln_rollback_reason,
            }

        cln_group_map = self.cln_receipt_item_groups(tuple(getattr(slip, "cln_item_ids", ()) or ()))
        for cln_item_id in getattr(slip, "cln_item_ids", ()) or ():
            cln_group = cln_group_map.get(str(cln_item_id), "")
            if not cln_group:
                continue
            cln_key = cln_scope_key(cln_layer, cln_group)
            cln_scope_state = cln_state.cln_scopes.get(cln_key)
            if cln_scope_state is None or cln_scope_state.cln_status != CLN_SCOPE_TRIPPED:
                continue
            cln_recorded = str(cln_group_strategy.get(cln_group, cln_receipt_strategy))
            if cln_recorded == CLN_STRATEGY_BASELINE:
                # 该回执在签发时已对熔断范围使用基线重排，属于回退后的有效回执。
                continue
            return True, CLN_RECEIPT_STRATEGY_DISABLED, {
                "level": "scope",
                "scope_key": cln_key,
                "layer": cln_layer,
                "therapist_group": cln_group,
                "receipt_strategy": cln_receipt_strategy,
                "recorded_group_strategy": cln_recorded,
                "breaker_reason": cln_scope_state.cln_reason,
                "tripped_at": cln_scope_state.cln_tripped_at,
            }
        return False, "", {}

    def serialize_cln_status(self) -> Dict[str, Any]:
        cln_config = self.load_cln_config()
        cln_state = self.load_cln_breaker_state()
        return {
            "config": cln_config.serialize_cln_config(),
            "breaker": cln_state.serialize_cln_breaker(),
        }
