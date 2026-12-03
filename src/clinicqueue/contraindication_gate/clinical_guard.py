from typing import Dict, List, Optional, Sequence, Tuple

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.contraindication_gate.contracts import (
    RehabSlotAccessGrant,
    RehabSlotGateDecision,
    RehabSlotRestrictionRule,
)


def cln_in_half_open(cln_at: str, cln_start: str, cln_end: str) -> bool:
    return cln_start <= cln_at < cln_end


def cln_verify_user_acl(
    clinic_slot: RehabSlotCatalogItem,
    cln_grant: Optional[RehabSlotAccessGrant],
    cln_at: str,
) -> Optional[str]:
    if cln_grant is not None and cln_grant.cln_revoked:
        return "CLN_OPERATOR_SUSPENDED"
    return None


def cln_evaluate_visibility(
    clinic_slots: Sequence[RehabSlotCatalogItem],
    cln_rules: Sequence[RehabSlotRestrictionRule],
    cln_at: str,
    cln_grant: Optional[RehabSlotAccessGrant] = None,
) -> Tuple[List[str], List[RehabSlotGateDecision], bool, str]:
    cln_by_id: Dict[str, List[RehabSlotRestrictionRule]] = {}
    for cln_rule in cln_rules:
        cln_by_id.setdefault(cln_rule.slot_id, []).append(cln_rule)

    cln_vis: List[str] = []
    cln_blk: List[RehabSlotGateDecision] = []

    for clinic_slot in sorted(clinic_slots, key=lambda x: x.slot_id):
        cln_irules = sorted(cln_by_id.get(clinic_slot.slot_id, []), key=lambda r: (r.cln_win_start, r.cln_block_reason))
        cln_hit_reason: Optional[str] = None
        for cln_rule in cln_irules:
            if cln_rule.cln_is_blocked and cln_in_half_open(cln_at, cln_rule.cln_win_start, cln_rule.cln_win_end):
                cln_hit_reason = cln_rule.cln_block_reason
                break
        if cln_hit_reason is not None:
            cln_blk.append(RehabSlotGateDecision(clinic_slot.slot_id, False, cln_hit_reason))
            continue

        if not cln_in_half_open(cln_at, clinic_slot.cln_win_start, clinic_slot.cln_win_end):
            cln_blk.append(RehabSlotGateDecision(clinic_slot.slot_id, False, "CLN_OUTSIDE_EFFECTIVE_WINDOW"))
            continue

        cln_acl_err = cln_verify_user_acl(clinic_slot, cln_grant, cln_at)
        if cln_acl_err is not None:
            cln_blk.append(RehabSlotGateDecision(clinic_slot.slot_id, False, cln_acl_err))
            continue

        cln_vis.append(clinic_slot.slot_id)

    if not clinic_slots:
        return [], cln_blk, False, "CLN_CORPUS_EMPTY"
    if not cln_vis:
        cln_top = cln_blk[0].cln_block_reason if cln_blk else "CLN_ALL_MASKED"
        return [], cln_blk, True, cln_top
    return cln_vis, cln_blk, False, ""
