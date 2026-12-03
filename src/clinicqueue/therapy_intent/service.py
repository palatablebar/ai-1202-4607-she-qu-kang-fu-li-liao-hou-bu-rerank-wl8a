import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from clinicqueue.therapy_intent.contracts import RehabSlotParsedQuery, RehabSlotTermRule
from clinicqueue.therapy_intent.rehab_parser import (
    cln_build_equivalence_classes,
    cln_detect_rule_overlaps,
    cln_merge_dialog_context,
    cln_rewrite_with_spans,
    cln_select_best_rules,
)


class RehabSlotLexiconService:
    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    def current_cln_lex_gen(self) -> int:
        cln_row = self._cln_conn.execute(
            "SELECT cln_generation FROM cln_edition_ledger WHERE cln_domain_slot = ?",
            ("lexicon",),
        ).fetchone()
        return int(cln_row[0]) if cln_row else 1

    def list_cln_rules(self) -> List[RehabSlotTermRule]:
        cln_rows = self._cln_conn.execute(
            "SELECT cln_rule_id, cln_alias_src, cln_canon_dst, cln_rule_prio, cln_equiv_grp, cln_eff_start, cln_eff_end "
            "FROM cln_lexicon_rules ORDER BY cln_rule_prio DESC, cln_rule_id ASC"
        ).fetchall()
        return [
            RehabSlotTermRule(
                cln_rule_id=r[0],
                cln_alias_src=r[1],
                cln_canon_dst=r[2],
                cln_rule_prio=int(r[3]),
                cln_equiv_grp=r[4],
                cln_eff_start=r[5],
                cln_eff_end=r[6],
            )
            for r in cln_rows
        ]

    def upsert_cln_rule(self, cln_payload: Dict[str, Any], cln_at: str) -> Dict[str, Any]:
        cln_rid = str(cln_payload.get("rule_id", "")).strip()
        cln_src = str(cln_payload.get("source", cln_payload.get("source_phrase", ""))).strip()
        cln_dst = str(cln_payload.get("canonical", cln_payload.get("canonical_phrase", ""))).strip()
        if not cln_rid or not cln_src or not cln_dst:
            raise ValueError("CLN_INVALID_LEXICON_RULE")
        cln_prio = int(cln_payload.get("priority", 10))
        cln_grp = str(cln_payload.get("equiv_group", "")).strip()
        cln_es = str(cln_payload.get("eff_start", "2026-01-01T00:00:00Z")).strip()
        cln_ee = str(cln_payload.get("eff_end", "2027-01-01T00:00:00Z")).strip()
        if cln_ee <= cln_es:
            raise ValueError("CLN_INVALID_EFFECTIVE_WINDOW")
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_lexicon_rules "
                "(cln_rule_id, cln_alias_src, cln_canon_dst, cln_rule_prio, cln_equiv_grp, cln_eff_start, cln_eff_end) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cln_rule_id) DO UPDATE SET "
                "cln_alias_src=excluded.cln_alias_src, cln_canon_dst=excluded.cln_canon_dst, "
                "cln_rule_prio=excluded.cln_rule_prio, cln_equiv_grp=excluded.cln_equiv_grp, "
                "cln_eff_start=excluded.cln_eff_start, cln_eff_end=excluded.cln_eff_end",
                (cln_rid, cln_src, cln_dst, cln_prio, cln_grp, cln_es, cln_ee),
            )
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = cln_generation + 1, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_at, "lexicon"),
            )
        cln_gen = self.current_cln_lex_gen()
        cln_ovs = cln_detect_rule_overlaps(self.list_cln_rules())
        return {
            "rule_id": cln_rid,
            "lexicon_generation": cln_gen,
            "overlap_count": len(cln_ovs),
            "overlaps": [o.serialize_cln_overlap() for o in cln_ovs],
        }

    def parse_cln_request(
        self,
        session_query: str,
        cln_at: str,
        cln_history: Optional[Sequence[str]] = None,
    ) -> RehabSlotParsedQuery:
        cln_rules = self.list_cln_rules()
        cln_amap = cln_select_best_rules(cln_rules, cln_at)
        cln_ntxt, cln_rtxt, cln_sp, cln_exp = cln_rewrite_with_spans(session_query, cln_amap)
        cln_carry = cln_merge_dialog_context(cln_exp, list(cln_history or ()))
        for cln_ct in cln_carry:
            if cln_ct not in cln_exp:
                cln_exp.append(cln_ct)
        cln_eq = cln_build_equivalence_classes(cln_rules)
        cln_ovs = cln_detect_rule_overlaps(cln_rules)
        return RehabSlotParsedQuery(
            session_query=session_query,
            cln_norm_query=cln_ntxt,
            cln_rewritten_query=cln_rtxt,
            cln_lex_gen=self.current_cln_lex_gen(),
            cln_spans=tuple(cln_sp),
            cln_terms=tuple(cln_exp),
            cln_equiv_map=cln_eq,
            cln_overlaps=tuple(cln_ovs),
            cln_carryover=cln_carry,
        )
