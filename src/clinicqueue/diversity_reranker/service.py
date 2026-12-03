import json
import sqlite3
from typing import Any, Dict, Optional, Sequence

from clinicqueue.experiment_lab.contracts import (
    CLN_STRATEGY_BASELINE,
    CLN_STRATEGY_DIVERSITY,
    RehabRoutingDecision,
)
from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.slot_recall.contracts import RehabSlotRecallResult
from clinicqueue.attendance_signals.contracts import RehabSlotSignalBundle
from clinicqueue.diversity_reranker.contracts import RehabSlotRankingPlan
from clinicqueue.diversity_reranker.mmr_scheduler import cln_select_entries


class RehabSlotRankerService:
    def __init__(self, cln_conn: Optional[sqlite3.Connection] = None) -> None:
        self._cln_conn = cln_conn

    def is_cln_breaker_tripped(self) -> bool:
        if self._cln_conn is None:
            return False
        cln_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            ("cln_experiment_breaker",),
        ).fetchone()
        return bool(json.loads(cln_row[0]).get("tripped", False)) if cln_row else False

    def trip_cln_breaker(self, cln_rsn: str, cln_at: str) -> Dict[str, Any]:
        if self._cln_conn is None:
            return {"tripped": True, "reason": cln_rsn}
        cln_doc = json.dumps({"tripped": True, "reason": cln_rsn}, ensure_ascii=False)
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                ("cln_experiment_breaker", cln_doc, cln_at),
            )
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = cln_generation + 1, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_at, "restriction"),
            )
        return {"tripped": True, "reason": cln_rsn}

    def reset_cln_breaker(self, cln_at: str) -> Dict[str, Any]:
        if self._cln_conn is None:
            return {"tripped": False}
        cln_doc = json.dumps({"tripped": False, "reason": ""}, ensure_ascii=False)
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                ("cln_experiment_breaker", cln_doc, cln_at),
            )
        return {"tripped": False}

    def rank_cln_candidates(
        self,
        cln_rec: RehabSlotRecallResult,
        clinic_slots: Sequence[RehabSlotCatalogItem],
        cln_bundle: RehabSlotSignalBundle,
        cln_limit: int = 5,
        cln_subj: str = "",
        cln_layer: str = "",
        cln_at: str = "2026-12-02T10:00:00Z",
        cln_routing: Optional[RehabRoutingDecision] = None,
    ) -> RehabSlotRankingPlan:
        if not cln_rec.cln_hits:
            cln_ref = "CLN_REFUSED_NO_AUTHORIZED_EVIDENCE" if "diversity" == "dialog_rag" else ""
            return RehabSlotRankingPlan(cln_outcome_code=cln_rec.cln_status, cln_entries=(), cln_answer=cln_ref)
        cln_imap = {it.slot_id: it for it in clinic_slots}
        if cln_routing is not None:
            cln_ents, cln_qts = cln_select_entries(
                cln_rec.cln_hits,
                cln_imap,
                cln_bundle.cln_signals,
                cln_limit=cln_limit,
                cln_group_strategy=dict(cln_routing.cln_group_strategy),
                cln_request_arm=cln_routing.cln_assigned_arm,
                cln_default_strategy=cln_routing.cln_served_strategy
                if cln_routing.cln_served_strategy in (CLN_STRATEGY_BASELINE, CLN_STRATEGY_DIVERSITY)
                else CLN_STRATEGY_DIVERSITY,
            )
            cln_plan_strategy = (
                cln_routing.cln_served_strategy
                if cln_routing.cln_served_strategy in (CLN_STRATEGY_BASELINE, CLN_STRATEGY_DIVERSITY)
                else CLN_STRATEGY_DIVERSITY
            )
            return RehabSlotRankingPlan(
                cln_outcome_code=cln_rec.cln_status,
                cln_entries=tuple(cln_ents),
                cln_quotas=cln_qts,
                cln_exp_arm=cln_routing.cln_served_arm,
                cln_tripped=cln_routing.cln_breaker_tripped,
                cln_trip_msg=cln_routing.cln_trip_reason,
                cln_strategy=cln_plan_strategy,
                cln_experiment=cln_routing.serialize_cln_routing(),
            )
        # 直接调用（单元测试/旧编排）保持 M6 多样性重排的原始行为，
        # 并在计划上绑定最小实验上下文，供回执记录排序策略。
        cln_ents, cln_qts = cln_select_entries(
            cln_rec.cln_hits,
            cln_imap,
            cln_bundle.cln_signals,
            cln_limit=cln_limit,
            cln_default_strategy=CLN_STRATEGY_DIVERSITY,
        )
        return RehabSlotRankingPlan(
            cln_outcome_code=cln_rec.cln_status,
            cln_entries=tuple(cln_ents),
            cln_quotas=cln_qts,
            cln_strategy=CLN_STRATEGY_DIVERSITY,
            cln_experiment={
                "layer": cln_layer or "",
                "subject_id": cln_subj or "",
                "assigned_arm": "",
                "served_arm": "",
                "served_strategy": CLN_STRATEGY_DIVERSITY,
                "fallback_to_baseline": False,
                "breaker_tripped": False,
                "group_strategy": {},
                "affected_scopes": [],
            },
        )
