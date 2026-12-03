"""社区康复理疗候补重排主业务编排管道：串联 7 个独立子包并维护四维版本同步。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.therapy_intent.service import RehabSlotLexiconService
from clinicqueue.session_catalog.service import RehabSlotCatalogConflictError, RehabSlotCatalogService
from clinicqueue.contraindication_gate.service import RehabSlotRestrictionService
from clinicqueue.slot_recall.service import RehabSlotRecallService
from clinicqueue.attendance_signals.service import RehabSlotTelemetryService
from clinicqueue.diversity_reranker.service import RehabSlotRankerService
from clinicqueue.booking_voucher.service import RehabSlotAuditService, RehabSlotStaleReceiptError


class TherapyQueuePipeline:
    """负责社区康复理疗候补重排的在线检索、暂存发布、回滚、禁售更新与回执核验。"""

    def __init__(self, store: ClinicWalLedger) -> None:
        self.cln_store = store
        self.cln_lock = threading.RLock()
        conn = store.connection
        self.cln_lexicon = RehabSlotLexiconService(conn)
        self.cln_catalog = RehabSlotCatalogService(conn)
        self.cln_restriction = RehabSlotRestrictionService(conn)
        self.cln_recall = RehabSlotRecallService()
        self.cln_telemetry = RehabSlotTelemetryService(conn)
        self.cln_ranker = RehabSlotRankerService(conn)
        self.cln_audit = RehabSlotAuditService(conn)

    def read_cln_status(self) -> Dict[str, Any]:
        """汇总数据库模式、表记录数、四维世代与熔断状态。"""
        with self.cln_lock:
            editions = self.cln_audit.read_cln_editions()
            return {
                "service": "clinicqueue",
                "title": "社区康复理疗候补重排",
                "mode": "diversity",
                "db_path": str(self.cln_store.cln_db_path),
                "journal_mode": self.cln_store.read_cln_journal_mode(),
                "editions": editions.serialize_cln_editions(),
                "active_schema": self.cln_telemetry.active_cln_schema(),
                "breaker_tripped": self.cln_ranker.is_cln_breaker_tripped(),
                "counts": self.cln_store.fetch_cln_counts(),
            }

    def execute_cln_query(
        self,
        query_text: str,
        at: str = "2026-12-02T10:00:00Z",
        zone: str = "",
        limit: int = 5,
        user_id: Optional[str] = None,
        subject_id: str = "",
        layer: str = "",
        history: Optional[Sequence[str]] = None,
        export_receipt_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """执行从词典解析、禁售过滤、双路召回、双时点遥测到重排与回执签发的完整链路。"""
        with self.cln_lock:
            parsed = self.cln_lexicon.parse_cln_request(
                query_text,
                at,
                history,
            )
            items = self.cln_catalog.list_cln_items()
            cat_gen = self.cln_catalog.current_cln_cat_gen()
            visibility = self.cln_restriction.evaluate_cln_items(
                items,
                at,
                user_id,
            )
            recall_res = self.cln_recall.retrieve_cln_candidates(
                parsed,
                items,
                visibility,
                zone,
            )
            bundle = self.cln_telemetry.resolve_cln_bundle(items, at)
            plan = self.cln_ranker.rank_cln_candidates(
                recall_res,
                items,
                bundle,
                limit,
                subject_id,
                layer,
                at,
            )
            slip = self.cln_audit.issue_cln_receipt(
                parsed,
                visibility,
                plan,
                cat_gen,
                bundle.cln_tel_gen,
                at,
                export_receipt_path,
            )
            plan_data = plan.serialize_cln_plan()
            return {
                "service": "clinicqueue",
                "evaluated_at": at,
                "outcome_code": plan_data["outcome_code"],
                "ranked_sessions": plan_data["ranked_sessions"],
                "quota_allocation": plan_data["quota_allocation"],
                "experiment_arm": plan_data["experiment_arm"],
                "breaker_tripped": plan_data["breaker_tripped"],
                "breaker_reason": plan_data["breaker_reason"],
                "grounded_answer": plan_data["grounded_answer"],
                "query_analysis": parsed.serialize_cln_query(),
                "visibility": visibility.serialize_cln_visibility(),
                "recall": recall_res.serialize_cln_recall(),
                "telemetry": bundle.serialize_cln_bundle(),
                "receipt": slip.serialize_cln_receipt(),
            }

    def upsert_cln_lexicon_rule(self, payload: Dict[str, Any], at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_lexicon.upsert_cln_rule(payload, at)

    def list_cln_lexicon_rules(self) -> List[Dict[str, Any]]:
        with self.cln_lock:
            return [r.serialize_cln_rule() for r in self.cln_lexicon.list_cln_rules()]

    def stage_cln_catalog_batch(
        self,
        batch_id: str,
        rows: Sequence[Dict[str, Any]],
        at: str,
    ) -> Dict[str, Any]:
        with self.cln_lock:
            summary = self.cln_catalog.stage_cln_batch(batch_id, rows, at)
            return summary.serialize_cln_stage()

    def publish_cln_catalog_batch(
        self,
        batch_id: str,
        expected_generation: int,
        at: str,
    ) -> Dict[str, Any]:
        with self.cln_lock:
            edition = self.cln_catalog.publish_cln_batch(batch_id, expected_generation, at)
            return edition.serialize_cln_edition()

    def restore_cln_catalog_generation(
        self,
        target_generation: int,
        expected_generation: int,
        at: str,
    ) -> Dict[str, Any]:
        with self.cln_lock:
            edition = self.cln_catalog.restore_cln_generation(target_generation, expected_generation, at)
            return edition.serialize_cln_edition()

    def list_cln_catalog_items(self) -> List[Dict[str, Any]]:
        with self.cln_lock:
            return [it.serialize_cln_item() for it in self.cln_catalog.list_cln_items()]

    def set_cln_restriction(self, payload: Dict[str, Any], at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_restriction.set_cln_restriction(payload, at)

    def upsert_cln_grant(self, payload: Dict[str, Any], at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_restriction.upsert_cln_grant(payload, at)

    def ingest_cln_telemetry(self, payload: Dict[str, Any], at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_telemetry.ingest_cln_point(payload, at)

    def trip_cln_breaker(self, reason: str, at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_ranker.trip_cln_breaker(reason, at)

    def reset_cln_breaker(self, at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_ranker.reset_cln_breaker(at)

    def verify_cln_receipt(self, receipt_id: str) -> Dict[str, Any]:
        with self.cln_lock:
            chk = self.cln_audit.verify_cln_receipt(receipt_id)
            return chk.serialize_cln_check()

    def submit_cln_feedback(self, receipt_id: str, note: str, at: str) -> Dict[str, Any]:
        with self.cln_lock:
            return self.cln_audit.submit_cln_feedback(receipt_id, note, at)


RehabSlotPipelineConflictError = RehabSlotCatalogConflictError
RehabSlotPipelineStaleReceiptError = RehabSlotStaleReceiptError
