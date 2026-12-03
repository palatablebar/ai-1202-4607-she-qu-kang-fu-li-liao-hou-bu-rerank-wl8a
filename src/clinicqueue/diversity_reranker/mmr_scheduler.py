import hashlib
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from clinicqueue.experiment_lab.contracts import CLN_STRATEGY_BASELINE, CLN_STRATEGY_DIVERSITY
from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.slot_recall.contracts import RehabSlotRecallHit
from clinicqueue.attendance_signals.contracts import RehabSlotResolvedSignal
from clinicqueue.diversity_reranker.contracts import RehabSlotRankedEntry


def cln_stable_softmax(cln_logits: Sequence[float], cln_temp: float = 1.0) -> List[float]:
    if not cln_logits:
        return []
    cln_t = max(1e-6, float(cln_temp))
    cln_sc = [float(x) / cln_t for x in cln_logits]
    cln_pk = max(cln_sc)
    cln_ex = [math.exp(x - cln_pk) for x in cln_sc]
    cln_dn = sum(cln_ex)
    if cln_dn <= 0.0:
        return [1.0 / len(cln_logits) for _ in cln_logits]
    return [v / cln_dn for v in cln_ex]


def cln_hamilton_quota(cln_weights: Dict[str, float], cln_slots: int) -> Dict[str, int]:
    if cln_slots <= 0 or not cln_weights:
        return {}
    cln_tw = sum(max(0.0, v) for v in cln_weights.values())
    if cln_tw <= 0.0:
        cln_ks = sorted(cln_weights)
        cln_base = cln_slots // len(cln_ks)
        cln_rem = cln_slots % len(cln_ks)
        return {k: cln_base + (1 if i < cln_rem else 0) for i, k in enumerate(cln_ks)}
    cln_ex = {k: (max(0.0, v) / cln_tw) * cln_slots for k, v in cln_weights.items()}
    cln_fl = {k: int(math.floor(v)) for k, v in cln_ex.items()}
    cln_left = cln_slots - sum(cln_fl.values())
    cln_rems = sorted(cln_ex.keys(), key=lambda k: (-(cln_ex[k] - cln_fl[k]), k))
    for cln_rk in cln_rems[:cln_left]:
        cln_fl[cln_rk] += 1
    return cln_fl


def cln_baseline_order_key(cln_hit: RehabSlotRecallHit, clinic_slot: RehabSlotCatalogItem) -> Tuple[Any, ...]:
    """基线重排排序键：多路召回 RRF 优先，目录基础分与曝光位次次之，槽位 ID 兜底。

    这是接上实验分流之前排号员使用的“原排序”，熔断回退与 control 对照臂均走该顺序。
    """
    return (
        -float(cln_hit.cln_rrf),
        -float(clinic_slot.cln_base_score),
        int(clinic_slot.session_exp_pos),
        str(clinic_slot.slot_id),
    )


def cln_select_entries(
    cln_hits: Sequence[RehabSlotRecallHit],
    cln_imap: Dict[str, RehabSlotCatalogItem],
    cln_smap: Dict[str, RehabSlotResolvedSignal],
    cln_limit: int,
    cln_temp: float = 1.25,
    cln_ood_th: float = 0.015,
    cln_group_strategy: Optional[Dict[str, str]] = None,
    cln_request_arm: str = "",
    cln_default_strategy: str = CLN_STRATEGY_DIVERSITY,
) -> Tuple[List[RehabSlotRankedEntry], Dict[str, int]]:
    cln_sc: List[Tuple[float, RehabSlotCatalogItem, RehabSlotRecallHit, RehabSlotResolvedSignal]] = []
    for cln_hit in cln_hits:
        clinic_slot = cln_imap[cln_hit.slot_id]
        cln_sig = cln_smap[cln_hit.slot_id]
        cln_lg = (cln_hit.cln_rrf * 32.0) + (clinic_slot.cln_base_score * 1.4)
        cln_lg += max(-0.5, min(0.5, cln_sig.cln_zscore * 0.2))
        if clinic_slot.session_is_new:
            cln_lg += 0.35
        cln_sc.append((cln_lg, clinic_slot, cln_hit, cln_sig))

    cln_probs = cln_stable_softmax([r[0] for r in cln_sc], cln_temp=cln_temp)
    cln_zw: Dict[str, float] = {}
    for cln_idx, (_, clinic_slot, _, _) in enumerate(cln_sc):
        cln_bk = "cln_new_explore" if ("diversity" == "feedback" and clinic_slot.session_is_new) else clinic_slot.therapist_group
        cln_zw[cln_bk] = cln_zw.get(cln_bk, 0.0) + max(0.1, cln_probs[cln_idx])
    cln_tn = min(cln_limit, len(cln_sc))
    cln_qts = cln_hamilton_quota(cln_zw, cln_tn)

    cln_cands = sorted(
        [(cln_probs[i], cln_sc[i][0], cln_sc[i][1], cln_sc[i][2], cln_sc[i][3]) for i in range(len(cln_sc))],
        key=lambda r: (-r[0], r[2].slot_id),
    )

    def _cln_eff_strategy(clinic_slot: RehabSlotCatalogItem) -> str:
        if cln_group_strategy:
            return str(cln_group_strategy.get(clinic_slot.therapist_group, cln_default_strategy))
        return cln_default_strategy

    if cln_group_strategy:
        # 实验路由模式：熔断范围内的技师组按基线键排序，其余组按温度校准概率排序；
        # 两个相位各自保持组内顺序，配额与去重逻辑不变。
        def _cln_route_key(r: Tuple[float, float, RehabSlotCatalogItem, RehabSlotRecallHit, RehabSlotResolvedSignal]) -> Tuple[Any, ...]:
            cln_pr, _cln_lg, clinic_slot, cln_hit, _cln_sig = r
            if _cln_eff_strategy(clinic_slot) == CLN_STRATEGY_BASELINE:
                return (0,) + cln_baseline_order_key(cln_hit, clinic_slot)
            return (1, -cln_pr, clinic_slot.slot_id)

        cln_iter = sorted(cln_cands, key=_cln_route_key)
    else:
        cln_iter = cln_cands

    cln_chosen: List[RehabSlotRankedEntry] = []
    cln_used_c: Dict[str, int] = {}
    cln_used_id = set()

    for cln_pr, cln_lg, clinic_slot, cln_hit, cln_sig in cln_iter:
        cln_bk = "cln_new_explore" if ("diversity" == "feedback" and clinic_slot.session_is_new) else clinic_slot.therapist_group
        if cln_used_c.get(cln_bk, 0) < cln_qts.get(cln_bk, 1) and len(cln_chosen) < cln_tn:
            cln_used_c[cln_bk] = cln_used_c.get(cln_bk, 0) + 1
            cln_used_id.add(clinic_slot.slot_id)
            cln_eff = _cln_eff_strategy(clinic_slot)
            if cln_eff == CLN_STRATEGY_BASELINE:
                cln_dec = "CLN_BASELINE_RANK_QUOTA"
            elif "diversity" == "feedback" and clinic_slot.session_is_new:
                cln_dec = "CLN_COLDSTART_QUOTA"
            else:
                cln_dec = "CLN_DIVERSITY_QUOTA"
            cln_chosen.append(
                RehabSlotRankedEntry(
                    slot_id=clinic_slot.slot_id,
                    session_title=clinic_slot.session_title,
                    therapist_group=clinic_slot.therapist_group,
                    cln_score=cln_lg,
                    cln_prob=cln_pr,
                    cln_sig_val=cln_sig.cln_canon_val,
                    cln_sig_src=cln_sig.cln_src_kind,
                    cln_fb_reason=cln_sig.cln_fb_reason,
                    cln_dec_reason=cln_dec,
                    cln_ood=(cln_hit.cln_rrf < cln_ood_th),
                    cln_exp_arm=cln_request_arm,
                    cln_strategy=cln_eff,
                )
            )
    for cln_pr, cln_lg, clinic_slot, cln_hit, cln_sig in cln_iter:
        if len(cln_chosen) >= cln_tn:
            break
        if clinic_slot.slot_id not in cln_used_id:
            cln_used_id.add(clinic_slot.slot_id)
            cln_eff = _cln_eff_strategy(clinic_slot)
            cln_dec = "CLN_BASELINE_OVERFLOW_RANKED" if cln_eff == CLN_STRATEGY_BASELINE else "CLN_OVERFLOW_RANKED"
            cln_chosen.append(
                RehabSlotRankedEntry(
                    slot_id=clinic_slot.slot_id,
                    session_title=clinic_slot.session_title,
                    therapist_group=clinic_slot.therapist_group,
                    cln_score=cln_lg,
                    cln_prob=cln_pr,
                    cln_sig_val=cln_sig.cln_canon_val,
                    cln_sig_src=cln_sig.cln_src_kind,
                    cln_fb_reason=cln_sig.cln_fb_reason,
                    cln_dec_reason=cln_dec,
                    cln_ood=(cln_hit.cln_rrf < cln_ood_th),
                    cln_exp_arm=cln_request_arm,
                    cln_strategy=cln_eff,
                )
            )
    return cln_chosen, cln_qts

