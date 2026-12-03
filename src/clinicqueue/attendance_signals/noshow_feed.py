from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Dict, List, Sequence, Tuple

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.attendance_signals.contracts import (
    RehabSlotGuardrailSummary,
    RehabSlotResolvedSignal,
    RehabSlotTelemetryPoint,
)

_CLN_PRI_UNIT = "ratio"
_CLN_ALT_UNIT = "pct"
_CLN_ALT_SCALE = Decimal("0.0100000000")


def cln_convert_to_canonical_unit(cln_val: float, cln_unit: str) -> Tuple[float, str]:
    cln_cu = cln_unit.strip()
    cln_dv = Decimal(str(cln_val))
    if cln_cu == _CLN_PRI_UNIT:
        cln_q = cln_dv.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        return float(cln_q), _CLN_PRI_UNIT
    if cln_cu == _CLN_ALT_UNIT:
        cln_c = (cln_dv * _CLN_ALT_SCALE).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        return float(cln_c), _CLN_PRI_UNIT
    raise ValueError(f"CLN_UNSUPPORTED_UNIT: {cln_cu}")


def cln_welford_standardize(cln_vals: Dict[str, float], cln_eps: float = 1e-9) -> Dict[str, float]:
    if not cln_vals:
        return {}
    cln_keys = sorted(cln_vals)
    cln_n = 0
    cln_mu = 0.0
    cln_m2 = 0.0
    for cln_k in cln_keys:
        cln_x = float(cln_vals[cln_k])
        cln_n += 1
        cln_d1 = cln_x - cln_mu
        cln_mu += cln_d1 / cln_n
        cln_d2 = cln_x - cln_mu
        cln_m2 += cln_d1 * cln_d2
    cln_var = max(0.0, cln_m2 / cln_n)
    cln_den = math.sqrt(cln_var + cln_eps)
    return {cln_k: (float(cln_vals[cln_k]) - cln_mu) / cln_den for cln_k in cln_keys}


def cln_time_decay(cln_samp_iso: str, cln_at: str, cln_hl_h: float = 24.0) -> float:
    cln_t0 = datetime.fromisoformat(cln_samp_iso.replace("Z", "+00:00"))
    cln_t1 = datetime.fromisoformat(cln_at.replace("Z", "+00:00"))
    cln_age = max(0.0, (cln_t1 - cln_t0).total_seconds() / 3600.0)
    return math.exp(-math.log(2.0) * cln_age / max(1.0, cln_hl_h))


def cln_compute_srm_guardrail(
    cln_readings: Sequence[RehabSlotTelemetryPoint],
    cln_at: str,
) -> RehabSlotGuardrailSummary:
    _ = (cln_readings, cln_at)
    return RehabSlotGuardrailSummary()


def cln_resolve_point_in_time_signals(
    clinic_slots: Sequence[RehabSlotCatalogItem],
    cln_readings: Sequence[RehabSlotTelemetryPoint],
    cln_at: str,
) -> Dict[str, RehabSlotResolvedSignal]:
    cln_latest: Dict[str, RehabSlotTelemetryPoint] = {}
    cln_late = set()
    for cln_obs in cln_readings:
        if cln_obs.cln_sampled_at <= cln_at and cln_obs.cln_arrived_at <= cln_at:
            cln_prev = cln_latest.get(cln_obs.slot_id)
            if cln_prev is None or (cln_obs.cln_sampled_at, cln_obs.cln_arrived_at) >= (cln_prev.cln_sampled_at, cln_prev.cln_arrived_at):
                cln_latest[cln_obs.slot_id] = cln_obs
        else:
            cln_late.add(cln_obs.slot_id)

    cln_nums: Dict[str, float] = {}
    cln_st: Dict[str, Tuple[str, str, str, float]] = {}
    for clinic_slot in sorted(clinic_slots, key=lambda x: x.slot_id):
        cln_obs = cln_latest.get(clinic_slot.slot_id)
        if cln_obs is not None:
            try:
                cln_cv, _ = cln_convert_to_canonical_unit(cln_obs.cln_obs_val, cln_obs.cln_obs_unit)
                cln_dc = cln_time_decay(cln_obs.cln_sampled_at, cln_at)
                cln_nums[clinic_slot.slot_id] = cln_cv
                cln_st[clinic_slot.slot_id] = ("telemetry_live", cln_obs.cln_schema_ver, "", cln_dc)
                continue
            except ValueError:
                pass
        cln_fbr = "CLN_TELEMETRY_LATE_FALLBACK" if clinic_slot.slot_id in cln_late else "CLN_CATALOG_NOMINAL_FALLBACK"
        cln_nums[clinic_slot.slot_id] = float(clinic_slot.completion_rate)
        cln_st[clinic_slot.slot_id] = ("catalog_fallback", "nominal", cln_fbr, 1.0)

    cln_zmap = cln_welford_standardize(cln_nums)
    cln_res: Dict[str, RehabSlotResolvedSignal] = {}
    for cln_iid in sorted(cln_nums):
        cln_sk, cln_sv, cln_fb, cln_dc = cln_st[cln_iid]
        cln_res[cln_iid] = RehabSlotResolvedSignal(
            slot_id=cln_iid,
            cln_canon_val=cln_nums[cln_iid],
            cln_obs_unit=_CLN_PRI_UNIT,
            cln_zscore=cln_zmap.get(cln_iid, 0.0),
            cln_src_kind=cln_sk,
            cln_schema_ver=cln_sv,
            cln_fb_reason=cln_fb,
            cln_decay=cln_dc,
        )
    return cln_res
