from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class RehabSlotCatalogItem:
    slot_id: str
    session_title: str
    therapist_group: str
    session_code: str
    cln_tags: Tuple[str, ...]
    completion_rate: float
    cln_base_score: float
    session_exp_pos: int
    session_is_new: bool
    cln_win_start: str
    cln_win_end: str
    cln_meta: Dict[str, Any] = field(default_factory=dict)

    def serialize_cln_item(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "title": self.session_title,
            "therapist_group": self.therapist_group,
            "spec_code": self.session_code,
            "tags": list(self.cln_tags),
            "completion_rate": self.completion_rate,
            "cln_base_score": self.cln_base_score,
            "exposure_pos": self.session_exp_pos,
            "is_new": self.session_is_new,
            "window_start": self.cln_win_start,
            "window_end": self.cln_win_end,
            "extra_meta": dict(self.cln_meta),
        }


@dataclass(frozen=True)
class RehabSlotRejectedRow:
    cln_row_idx: int
    cln_cand_id: str
    cln_block_reason: str
    cln_detail: str

    def serialize_cln_rejected(self) -> Dict[str, Any]:
        return {
            "row_index": self.cln_row_idx,
            "candidate_id": self.cln_cand_id,
            "reason_code": self.cln_block_reason,
            "detail": self.cln_detail,
        }


@dataclass(frozen=True)
class RehabSlotStageSummary:
    cln_batch_id: str
    cln_accepted_n: int
    cln_rejected_rows: Tuple[RehabSlotRejectedRow, ...]

    def serialize_cln_stage(self) -> Dict[str, Any]:
        return {
            "batch_id": self.cln_batch_id,
            "accepted_count": self.cln_accepted_n,
            "rejected": [r.serialize_cln_rejected() for r in self.cln_rejected_rows],
        }


@dataclass(frozen=True)
class RehabSlotEditionRecord:
    cln_generation: int
    cln_item_n: int
    cln_source_action: str
    cln_pub_at: str

    def serialize_cln_edition(self) -> Dict[str, Any]:
        return {
            "generation": self.cln_generation,
            "item_count": self.cln_item_n,
            "source_action": self.cln_source_action,
            "published_at": self.cln_pub_at,
        }
