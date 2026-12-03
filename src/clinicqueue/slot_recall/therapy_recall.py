import math
import re
from typing import Dict, List, Sequence, Tuple

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.slot_recall.contracts import RehabSlotRecallHit, RehabSlotRecallResult

_CLN_DOC_TOK_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff]+")


def cln_doc_tokens(clinic_slot: RehabSlotCatalogItem) -> List[str]:
    cln_pass = str(clinic_slot.cln_meta.get("passage", ""))
    cln_comb = f"{clinic_slot.session_title} {clinic_slot.session_code} {' '.join(clinic_slot.cln_tags)} {cln_pass}".lower()
    cln_base = _CLN_DOC_TOK_RE.findall(cln_comb)
    cln_pcs = list(cln_base)
    for cln_tk in cln_base:
        if any("\u4e00" <= ch <= "\u9fff" for ch in cln_tk) and len(cln_tk) >= 2:
            for cln_bi in range(len(cln_tk) - 1):
                cln_pcs.append(cln_tk[cln_bi:cln_bi + 2])
    return cln_pcs


def cln_query_subterms(cln_terms: Sequence[str]) -> List[str]:
    cln_out: List[str] = []
    cln_seen = set()
    for cln_tm in cln_terms:
        cln_cl = cln_tm.lower().strip()
        if cln_cl and cln_cl not in cln_seen:
            cln_seen.add(cln_cl)
            cln_out.append(cln_cl)
        if any("\u4e00" <= ch <= "\u9fff" for ch in cln_cl) and len(cln_cl) >= 2:
            for cln_bi in range(len(cln_cl) - 1):
                cln_bg = cln_cl[cln_bi:cln_bi + 2]
                if cln_bg not in cln_seen:
                    cln_seen.add(cln_bg)
                    cln_out.append(cln_bg)
    return cln_out


def cln_bm25_scores(
    clinic_slots: Sequence[RehabSlotCatalogItem],
    cln_qterms: Sequence[str],
    cln_bscale: float = 1.0,
) -> Tuple[Dict[str, float], Dict[str, Tuple[str, ...]]]:
    cln_ndocs = len(clinic_slots)
    if cln_ndocs == 0:
        return {}, {}
    cln_exp_q = cln_query_subterms(cln_qterms)
    cln_tok_map = {it.slot_id: cln_doc_tokens(it) for it in clinic_slots}
    cln_avg = sum(len(t) for t in cln_tok_map.values()) / float(cln_ndocs)
    if cln_avg <= 0.0:
        return {}, {}
    cln_df: Dict[str, int] = {}
    for cln_tlist in cln_tok_map.values():
        for cln_ut in set(cln_tlist):
            cln_df[cln_ut] = cln_df.get(cln_ut, 0) + 1

    cln_scores: Dict[str, float] = {}
    cln_m_map: Dict[str, Tuple[str, ...]] = {}
    for clinic_slot in clinic_slots:
        cln_dtoks = cln_tok_map[clinic_slot.slot_id]
        cln_dlen = len(cln_dtoks)
        cln_tf: Dict[str, int] = {}
        for cln_t in cln_dtoks:
            cln_tf[cln_t] = cln_tf.get(cln_t, 0) + 1
        cln_tot = 0.0
        cln_matched: List[str] = []
        cln_blob = f"{clinic_slot.session_title} {clinic_slot.session_code} {' '.join(clinic_slot.cln_tags)} {clinic_slot.cln_meta.get('passage', '')}".lower()
        for cln_qt in cln_exp_q:
            cln_fr = cln_tf.get(cln_qt, 0)
            if cln_fr == 0 and cln_qt in cln_blob:
                cln_fr = 1
            if cln_fr > 0:
                cln_matched.append(cln_qt)
                cln_dfv = cln_df.get(cln_qt, 1)
                cln_idf = math.log(1.0 + (cln_ndocs - cln_dfv + 0.5) / (cln_dfv + 0.5))
                cln_den = cln_fr + 1.5 * (0.25 + 0.75 * (cln_dlen / cln_avg))
                cln_tot += cln_idf * (cln_fr * 2.5) / cln_den
        if cln_tot > 0.0:
            cln_scores[clinic_slot.slot_id] = cln_tot * cln_bscale
            cln_m_map[clinic_slot.slot_id] = tuple(sorted(set(cln_matched)))
    return cln_scores, cln_m_map


def cln_secondary_channel_score(
    clinic_slot: RehabSlotCatalogItem,
    cln_qterms: Sequence[str],
    cln_tzone: str,
    cln_sscale: float = 1.0,
) -> Tuple[float, str]:
    cln_cl = clinic_slot.session_code.lower()
    cln_tt = " ".join(clinic_slot.cln_tags).lower()
    cln_ph = 0.50 if any(t and (t in cln_cl or cln_cl.startswith(t)) for t in cln_qterms) else 0.0
    cln_th = sum(1 for t in cln_qterms if t and t in cln_tt)
    cln_co = cln_th / float(max(1, len(cln_qterms)))
    cln_zb = 0.35 if (cln_tzone and clinic_slot.therapist_group == cln_tzone) else 0.0
    return (cln_ph + 0.5 * cln_co + cln_zb) * cln_sscale, "cln_diversity_channel"


def cln_ips_weight(cln_exp_pos: int) -> float:
    cln_p = max(1, int(cln_exp_pos))
    cln_prop = 1.0 / math.log2(cln_p + 1.0)
    return min(2.0, 1.0 / cln_prop)


def _cln_dual_pass(
    cln_vis_items: Sequence[RehabSlotCatalogItem],
    cln_qterms: Sequence[str],
    cln_tzone: str,
    cln_bscale: float,
    cln_sscale: float,
    cln_tier: int,
) -> List[RehabSlotRecallHit]:
    cln_pool = [it for it in cln_vis_items if not cln_tzone or it.therapist_group == cln_tzone]
    if not cln_pool:
        return []
    cln_bmap, cln_mmap = cln_bm25_scores(cln_pool, cln_qterms, cln_bscale=cln_bscale)
    if not cln_bmap:
        return []
    cln_smap: Dict[str, float] = {}
    cln_nmap: Dict[str, str] = {}
    for clinic_slot in cln_pool:
        if clinic_slot.slot_id in cln_bmap:
            cln_sv, cln_nt = cln_secondary_channel_score(clinic_slot, cln_qterms, cln_tzone, cln_sscale=cln_sscale)
            cln_smap[clinic_slot.slot_id] = cln_sv
            cln_nmap[clinic_slot.slot_id] = cln_nt

    cln_bord = sorted(cln_bmap, key=lambda iid: (-cln_bmap[iid], iid))
    cln_sord = sorted(cln_smap, key=lambda iid: (-cln_smap[iid], iid))
    cln_brk = {iid: idx + 1 for idx, iid in enumerate(cln_bord)}
    cln_srk = {iid: idx + 1 for idx, iid in enumerate(cln_sord)}
    cln_imap = {it.slot_id: it for it in cln_pool}

    cln_out: List[RehabSlotRecallHit] = []
    for cln_iid in cln_bord:
        cln_ra = cln_brk[cln_iid]
        cln_rb = cln_srk.get(cln_iid, len(cln_sord) + 1)
        cln_rrf = (1.0 / (60.0 + cln_ra)) + (1.0 / (60.0 + cln_rb))
        cln_iw = cln_ips_weight(cln_imap[cln_iid].session_exp_pos)
        cln_out.append(
            RehabSlotRecallHit(
                slot_id=cln_iid,
                cln_bm25=cln_bmap[cln_iid],
                cln_sec_raw=cln_smap.get(cln_iid, 0.0),
                cln_rrf=cln_rrf * (0.85 + 0.15 * cln_iw),
                cln_ips=cln_iw,
                cln_matched=cln_mmap.get(cln_iid, ()),
                cln_ch_note=cln_nmap.get(cln_iid, "cln_rrf"),
                cln_tier=cln_tier,
            )
        )
    cln_out.sort(key=lambda h: (-h.cln_rrf, h.slot_id))
    return cln_out


def cln_execute_recall(
    cln_vis_items: Sequence[RehabSlotCatalogItem],
    cln_qterms: Sequence[str],
    cln_tzone: str = "",
    cln_all_masked: bool = False,
    cln_mreason: str = "",
    cln_bscale: float = 1.0,
    cln_sscale: float = 1.0,
) -> RehabSlotRecallResult:
    if cln_all_masked:
        return RehabSlotRecallResult(
            cln_status=cln_mreason or "CLN_ALL_MASKED",
            cln_tier_used=0,
            cln_trace=("cln:all_candidates_masked",),
            cln_hits=(),
        )
    if not cln_vis_items:
        return RehabSlotRecallResult(
            cln_status="CLN_CORPUS_EMPTY",
            cln_tier_used=0,
            cln_trace=("cln:visible_corpus_empty",),
            cln_hits=(),
        )
    cln_trc: List[str] = ["cln:tier0_strict_visible_recall"]
    cln_rhits = _cln_dual_pass(cln_vis_items, cln_qterms, cln_tzone, cln_bscale, cln_sscale, cln_tier=0)

    if not cln_rhits and cln_tzone:
        cln_rhits = _cln_dual_pass(cln_vis_items, cln_qterms, "", cln_bscale, cln_sscale, cln_tier=0)

    if not cln_rhits:
        cln_trc.append("cln:zero_relevant_hits")
        return RehabSlotRecallResult(
            cln_status="CLN_ZERO_RELEVANT_HITS",
            cln_tier_used=0,
            cln_trace=tuple(cln_trc),
            cln_hits=(),
        )
    cln_tu = cln_rhits[0].cln_tier
    cln_code = "CLN_RELAXED_OK" if cln_tu > 0 else "CLN_OK"
    return RehabSlotRecallResult(
        cln_status=cln_code,
        cln_tier_used=cln_tu,
        cln_trace=tuple(cln_trc),
        cln_hits=tuple(cln_rhits),
    )
