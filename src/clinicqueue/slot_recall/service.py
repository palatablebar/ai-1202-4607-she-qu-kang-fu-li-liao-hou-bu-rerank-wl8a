from typing import Sequence

from clinicqueue.therapy_intent.contracts import RehabSlotParsedQuery
from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.contraindication_gate.contracts import RehabSlotVisibilitySnapshot
from clinicqueue.slot_recall.contracts import RehabSlotRecallResult
from clinicqueue.slot_recall.therapy_recall import cln_execute_recall


class RehabSlotRecallService:
    def retrieve_cln_candidates(
        self,
        cln_parsed: RehabSlotParsedQuery,
        clinic_slots: Sequence[RehabSlotCatalogItem],
        cln_vis: RehabSlotVisibilitySnapshot,
        cln_tzone: str = "",
        cln_bscale: float = 1.0,
        cln_sscale: float = 1.0,
    ) -> RehabSlotRecallResult:
        cln_vset = set(cln_vis.cln_visible_ids)
        cln_vitems = [it for it in clinic_slots if it.slot_id in cln_vset]
        return cln_execute_recall(
            cln_vis_items=cln_vitems,
            cln_qterms=cln_parsed.cln_terms,
            cln_tzone=cln_tzone,
            cln_all_masked=cln_vis.cln_all_masked,
            cln_mreason=cln_vis.cln_mask_reason,
            cln_bscale=cln_bscale,
            cln_sscale=cln_sscale,
        )
