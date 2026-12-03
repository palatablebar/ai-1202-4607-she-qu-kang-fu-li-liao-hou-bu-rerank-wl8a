from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class RehabSlotRestrictionRule:
    slot_id: str
    cln_block_reason: str
    cln_win_start: str
    cln_win_end: str
    cln_is_blocked: bool

    def serialize_cln_restriction(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "reason_code": self.cln_block_reason,
            "win_start": self.cln_win_start,
            "win_end": self.cln_win_end,
            "suspended": self.cln_is_blocked,
        }


@dataclass(frozen=True)
class RehabSlotAccessGrant:
    cln_user_id: str
    cln_tenant: str
    cln_role: str
    cln_win_start: str
    cln_win_end: str
    cln_revoked: bool

    def serialize_cln_grant(self) -> Dict[str, Any]:
        return {
            "user_id": self.cln_user_id,
            "tenant": self.cln_tenant,
            "role": self.cln_role,
            "win_start": self.cln_win_start,
            "win_end": self.cln_win_end,
            "revoked": self.cln_revoked,
        }


@dataclass(frozen=True)
class RehabSlotGateDecision:
    slot_id: str
    cln_allowed: bool
    cln_block_reason: str

    def serialize_cln_decision(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "allowed": self.cln_allowed,
            "reason_code": self.cln_block_reason,
        }


@dataclass(frozen=True)
class RehabSlotVisibilitySnapshot:
    cln_rest_gen: int
    cln_visible_ids: Tuple[str, ...] = field(default_factory=tuple)
    cln_blocked: Tuple[RehabSlotGateDecision, ...] = field(default_factory=tuple)
    cln_all_masked: bool = False
    cln_mask_reason: str = ""

    def serialize_cln_visibility(self) -> Dict[str, Any]:
        return {
            "restriction_generation": self.cln_rest_gen,
            "visible_ids": list(self.cln_visible_ids),
            "blocked": [b.serialize_cln_decision() for b in self.cln_blocked],
            "all_masked": self.cln_all_masked,
            "mask_reason": self.cln_mask_reason,
        }
