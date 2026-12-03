from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class RehabSlotRecallHit:
    slot_id: str
    cln_bm25: float
    cln_sec_raw: float
    cln_rrf: float
    cln_ips: float
    cln_matched: Tuple[str, ...]
    cln_ch_note: str
    cln_tier: int = 0

    def serialize_cln_hit(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "bm25_raw": round(self.cln_bm25, 6),
            "secondary_raw": round(self.cln_sec_raw, 6),
            "rrf_score": round(self.cln_rrf, 6),
            "ips_weight": round(self.cln_ips, 6),
            "matched_terms": list(self.cln_matched),
            "channel_note": self.cln_ch_note,
            "relaxation_tier": self.cln_tier,
        }


@dataclass(frozen=True)
class RehabSlotRecallResult:
    cln_status: str
    cln_tier_used: int
    cln_trace: Tuple[str, ...] = field(default_factory=tuple)
    cln_hits: Tuple[RehabSlotRecallHit, ...] = field(default_factory=tuple)

    def serialize_cln_recall(self) -> Dict[str, Any]:
        return {
            "status_code": self.cln_status,
            "relaxation_tier": self.cln_tier_used,
            "relaxation_trace": list(self.cln_trace),
            "hits": [h.serialize_cln_hit() for h in self.cln_hits],
        }
