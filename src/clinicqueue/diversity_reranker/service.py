import json
import sqlite3
from typing import Any, Dict, Optional, Sequence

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
    ) -> RehabSlotRankingPlan:
        if not cln_rec.cln_hits:
            cln_ref = "CLN_REFUSED_NO_AUTHORIZED_EVIDENCE" if "diversity" == "dialog_rag" else ""
            return RehabSlotRankingPlan(cln_outcome_code=cln_rec.cln_status, cln_entries=(), cln_answer=cln_ref)
        cln_imap = {it.slot_id: it for it in clinic_slots}
        cln_ents, cln_qts = cln_select_entries(cln_rec.cln_hits, cln_imap, cln_bundle.cln_signals, cln_limit=cln_limit)
        return RehabSlotRankingPlan(cln_outcome_code=cln_rec.cln_status, cln_entries=tuple(cln_ents), cln_quotas=cln_qts)
