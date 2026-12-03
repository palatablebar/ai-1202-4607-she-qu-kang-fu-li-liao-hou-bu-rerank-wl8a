import re
import unicodedata
from typing import Dict, List, Sequence, Tuple

from clinicqueue.therapy_intent.contracts import (
    RehabSlotOverlapWarning,
    RehabSlotTermRule,
    RehabSlotTokenSpan,
)

_CLN_TOKEN_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff][0-9a-zA-Z\u4e00-\u9fff._/-]*")


def cln_project_nfkc_offsets(session_query: str) -> Tuple[List[Tuple[int, int]], str, List[str]]:
    cln_spans: List[Tuple[int, int]] = []
    cln_chars: List[str] = []
    cln_pos = 0
    cln_len = len(session_query)
    while cln_pos < cln_len:
        cln_end = cln_pos + 1
        while cln_end < cln_len and unicodedata.combining(session_query[cln_end]):
            cln_end += 1
        cln_cluster = session_query[cln_pos:cln_end]
        cln_nfkc = unicodedata.normalize("NFKC", cln_cluster)
        cln_bare = "".join(ch for ch in cln_nfkc if not unicodedata.combining(ch))
        cln_low = cln_bare.lower()
        for cln_ch in cln_low:
            cln_chars.append(cln_ch)
            cln_spans.append((cln_pos, cln_end))
        cln_pos = cln_end
    return cln_spans, "".join(cln_chars), cln_chars


def cln_detect_rule_overlaps(cln_rules: Sequence[RehabSlotTermRule]) -> List[RehabSlotOverlapWarning]:
    cln_grouped: Dict[str, List[RehabSlotTermRule]] = {}
    for cln_rule in cln_rules:
        _, cln_k, _ = cln_project_nfkc_offsets(cln_rule.cln_alias_src)
        cln_grouped.setdefault(cln_k.strip(), []).append(cln_rule)
    cln_warns: List[RehabSlotOverlapWarning] = []
    for cln_src in sorted(cln_grouped):
        cln_ord = sorted(cln_grouped[cln_src], key=lambda r: (r.cln_eff_start, r.cln_eff_end, r.cln_rule_id))
        for cln_i in range(len(cln_ord)):
            cln_l = cln_ord[cln_i]
            for cln_j in range(cln_i + 1, len(cln_ord)):
                cln_r = cln_ord[cln_j]
                if cln_r.cln_eff_start < cln_l.cln_eff_end and cln_l.cln_eff_start < cln_r.cln_eff_end:
                    if cln_l.cln_canon_dst != cln_r.cln_canon_dst:
                        cln_warns.append(
                            RehabSlotOverlapWarning(
                                cln_alias_src=cln_src,
                                cln_first_rule=cln_l.cln_rule_id,
                                cln_second_rule=cln_r.cln_rule_id,
                                cln_ov_start=max(cln_l.cln_eff_start, cln_r.cln_eff_start),
                                cln_ov_end=min(cln_l.cln_eff_end, cln_r.cln_eff_end),
                            )
                        )
    return cln_warns


def cln_build_equivalence_classes(cln_rules: Sequence[RehabSlotTermRule]) -> Dict[str, Tuple[str, ...]]:
    cln_parent: Dict[str, str] = {}

    def cln_find(cln_node: str) -> str:
        while cln_parent[cln_node] != cln_node:
            cln_parent[cln_node] = cln_parent[cln_parent[cln_node]]
            cln_node = cln_parent[cln_node]
        return cln_node

    def cln_unite(cln_a: str, cln_b: str) -> None:
        cln_parent.setdefault(cln_a, cln_a)
        cln_parent.setdefault(cln_b, cln_b)
        cln_ra, cln_rb = cln_find(cln_a), cln_find(cln_b)
        if cln_ra != cln_rb:
            if cln_ra < cln_rb:
                cln_parent[cln_rb] = cln_ra
            else:
                cln_parent[cln_ra] = cln_rb

    for cln_rule in sorted(cln_rules, key=lambda r: r.cln_rule_id):
        _, cln_sn, _ = cln_project_nfkc_offsets(cln_rule.cln_alias_src)
        _, cln_cn, _ = cln_project_nfkc_offsets(cln_rule.cln_canon_dst)
        cln_sc, cln_cc = cln_sn.strip(), cln_cn.strip()
        if cln_sc and cln_cc:
            cln_unite(cln_sc, cln_cc)
            if cln_rule.cln_equiv_grp:
                cln_unite(cln_rule.cln_equiv_grp.lower(), cln_cc)

    cln_buckets: Dict[str, List[str]] = {}
    for cln_node in sorted(cln_parent):
        cln_buckets.setdefault(cln_find(cln_node), []).append(cln_node)
    cln_classes: Dict[str, Tuple[str, ...]] = {}
    for cln_members in cln_buckets.values():
        cln_sorted_m = tuple(sorted(set(cln_members)))
        cln_classes[cln_sorted_m[0]] = cln_sorted_m
    return cln_classes


def cln_select_best_rules(cln_rules: Sequence[RehabSlotTermRule], cln_at: str) -> Dict[str, RehabSlotTermRule]:
    cln_active: Dict[str, List[RehabSlotTermRule]] = {}
    for cln_rule in cln_rules:
        if cln_rule.cln_eff_start <= cln_at < cln_rule.cln_eff_end:
            _, cln_ns, _ = cln_project_nfkc_offsets(cln_rule.cln_alias_src)
            cln_key = cln_ns.strip()
            if cln_key:
                cln_active.setdefault(cln_key, []).append(cln_rule)
    cln_chosen: Dict[str, RehabSlotTermRule] = {}
    for cln_key, cln_cands in cln_active.items():
        cln_ranked = sorted(cln_cands, key=lambda r: (-r.cln_rule_prio, r.cln_rule_id))
        cln_chosen[cln_key] = cln_ranked[0]
    return cln_chosen


def cln_rewrite_with_spans(
    session_query: str,
    cln_active_map: Dict[str, RehabSlotTermRule],
) -> Tuple[str, str, List[RehabSlotTokenSpan], List[str]]:
    cln_cspans, cln_norm_txt, _ = cln_project_nfkc_offsets(session_query)
    cln_tok_spans: List[RehabSlotTokenSpan] = []
    cln_parts: List[str] = []
    cln_exp: List[str] = []
    cln_seen = set()

    for cln_m in _CLN_TOKEN_RE.finditer(cln_norm_txt):
        cln_ns, cln_ne = cln_m.start(), cln_m.end()
        if cln_ns >= len(cln_cspans) or cln_ne - 1 >= len(cln_cspans):
            continue
        cln_os = cln_cspans[cln_ns][0]
        cln_oe = cln_cspans[cln_ne - 1][1]
        cln_surf = session_query[cln_os:cln_oe]
        cln_tn = cln_m.group(0)
        cln_hit_rule = cln_active_map.get(cln_tn)
        if cln_hit_rule is None:
            for cln_sk in sorted(cln_active_map, key=lambda k: (-len(k), k)):
                if cln_sk in cln_tn:
                    cln_hit_rule = cln_active_map[cln_sk]
                    break
        if cln_hit_rule is not None:
            _, cln_cn, _ = cln_project_nfkc_offsets(cln_hit_rule.cln_canon_dst)
            cln_rw = cln_cn.strip()
            cln_rid = cln_hit_rule.cln_rule_id
        else:
            cln_rw = cln_tn
            cln_rid = ""
        cln_tok_spans.append(
            RehabSlotTokenSpan(
                cln_surface=cln_surf,
                cln_normalized=cln_tn,
                cln_orig_start=cln_os,
                cln_orig_end=cln_oe,
                cln_rewritten=cln_rw,
                cln_rule_id=cln_rid,
            )
        )
        cln_parts.append(cln_rw)
        for cln_w in cln_rw.split():
            if cln_w and cln_w not in cln_seen:
                cln_seen.add(cln_w)
                cln_exp.append(cln_w)
        if cln_tn and cln_tn not in cln_seen:
            cln_seen.add(cln_tn)
            cln_exp.append(cln_tn)

    return cln_norm_txt, " ".join(cln_parts), cln_tok_spans, cln_exp


def cln_merge_dialog_context(cln_cur_terms: List[str], cln_history: List[str]) -> Tuple[str, ...]:
    cln_extra: List[str] = []
    for cln_hint in cln_history[:2]:
        cln_clean = cln_hint.strip()
        if cln_clean and cln_clean not in cln_cur_terms:
            cln_extra.append(cln_clean)
    return tuple(cln_extra)

