from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class RehabSlotTermRule:
    cln_rule_id: str
    cln_alias_src: str
    cln_canon_dst: str
    cln_rule_prio: int
    cln_equiv_grp: str
    cln_eff_start: str
    cln_eff_end: str

    def serialize_cln_rule(self) -> Dict[str, Any]:
        return {
            "rule_id": self.cln_rule_id,
            "source_phrase": self.cln_alias_src,
            "canonical_phrase": self.cln_canon_dst,
            "priority": self.cln_rule_prio,
            "equiv_group": self.cln_equiv_grp,
            "eff_start": self.cln_eff_start,
            "eff_end": self.cln_eff_end,
        }


@dataclass(frozen=True)
class RehabSlotTokenSpan:
    cln_surface: str
    cln_normalized: str
    cln_orig_start: int
    cln_orig_end: int
    cln_rewritten: str
    cln_rule_id: str = ""

    def serialize_cln_span(self) -> Dict[str, Any]:
        return {
            "surface": self.cln_surface,
            "normalized": self.cln_normalized,
            "orig_start": self.cln_orig_start,
            "orig_end": self.cln_orig_end,
            "rewritten": self.cln_rewritten,
            "rule_id": self.cln_rule_id,
        }


@dataclass(frozen=True)
class RehabSlotOverlapWarning:
    cln_alias_src: str
    cln_first_rule: str
    cln_second_rule: str
    cln_ov_start: str
    cln_ov_end: str

    def serialize_cln_overlap(self) -> Dict[str, Any]:
        return {
            "source_phrase": self.cln_alias_src,
            "first_rule_id": self.cln_first_rule,
            "second_rule_id": self.cln_second_rule,
            "overlap_start": self.cln_ov_start,
            "overlap_end": self.cln_ov_end,
        }


@dataclass(frozen=True)
class RehabSlotParsedQuery:
    session_query: str
    cln_norm_query: str
    cln_rewritten_query: str
    cln_lex_gen: int
    cln_spans: Tuple[RehabSlotTokenSpan, ...] = field(default_factory=tuple)
    cln_terms: Tuple[str, ...] = field(default_factory=tuple)
    cln_equiv_map: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    cln_overlaps: Tuple[RehabSlotOverlapWarning, ...] = field(default_factory=tuple)
    cln_carryover: Tuple[str, ...] = field(default_factory=tuple)

    def serialize_cln_query(self) -> Dict[str, Any]:
        return {
            "raw_text": self.session_query,
            "normalized_text": self.cln_norm_query,
            "rewritten_text": self.cln_rewritten_query,
            "lexicon_generation": self.cln_lex_gen,
            "spans": [sp.serialize_cln_span() for sp in self.cln_spans],
            "expanded_terms": list(self.cln_terms),
            "equivalence_classes": {k: list(v) for k, v in self.cln_equiv_map.items()},
            "overlaps": [ow.serialize_cln_overlap() for ow in self.cln_overlaps],
            "context_carryover": list(self.cln_carryover),
        }
