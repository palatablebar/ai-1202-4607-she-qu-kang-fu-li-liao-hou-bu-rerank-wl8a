from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class RehabSlotEditionVector:
    cln_lex_g: int
    cln_cat_g: int
    cln_res_g: int
    cln_tel_g: int

    def serialize_cln_editions(self) -> Dict[str, int]:
        return {
            "lexicon": self.cln_lex_g,
            "catalog": self.cln_cat_g,
            "restriction": self.cln_res_g,
            "telemetry": self.cln_tel_g,
        }


@dataclass(frozen=True)
class BookingVoucher:
    cln_receipt_id: str
    cln_issued_at: str
    cln_query_text: str
    cln_outcome_code: str
    cln_editions: RehabSlotEditionVector
    cln_edition_digest: str
    cln_item_ids: Tuple[str, ...] = field(default_factory=tuple)
    cln_feedback_cnt: int = 0
    cln_experiment: Dict[str, Any] = field(default_factory=dict)

    def serialize_cln_receipt(self) -> Dict[str, Any]:
        cln_experiment = dict(self.cln_experiment or {})
        return {
            "receipt_id": self.cln_receipt_id,
            "issued_at": self.cln_issued_at,
            "query_text": self.cln_query_text,
            "outcome_code": self.cln_outcome_code,
            "editions": self.cln_editions.serialize_cln_editions(),
            "edition_digest": self.cln_edition_digest,
            "item_ids": list(self.cln_item_ids),
            "feedback_count": self.cln_feedback_cnt,
            "ranking_strategy": str(cln_experiment.get("ranking_strategy", "") or cln_experiment.get("served_strategy", "")),
            "experiment": cln_experiment,
        }


@dataclass(frozen=True)
class RehabSlotReceiptCheck:
    cln_receipt_id: str
    cln_valid: bool
    cln_block_reason: str
    cln_mismatched: Tuple[str, ...] = field(default_factory=tuple)
    cln_bound_ed: Dict[str, int] = field(default_factory=dict)
    cln_live_ed: Dict[str, int] = field(default_factory=dict)
    cln_detail: Dict[str, Any] = field(default_factory=dict)

    def serialize_cln_check(self) -> Dict[str, Any]:
        return {
            "receipt_id": self.cln_receipt_id,
            "valid": self.cln_valid,
            "reason_code": self.cln_block_reason,
            "mismatched_slots": list(self.cln_mismatched),
            "bound_editions": dict(self.cln_bound_ed),
            "live_editions": dict(self.cln_live_ed),
            "detail": dict(self.cln_detail),
        }
