from datetime import datetime, timezone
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

#: TRAP-50 护栏默认阈值：实验组最小曝光样本、失败率上限与 SRM 卡方临界值（df=1, p≈0.05）。
_CLN_GUARD_MIN_EXPOSURES = 10
_CLN_GUARD_FAILURE_LIMIT = 0.10
_CLN_GUARD_CHI2_LIMIT = 3.841458820694124
_CLN_TREATMENT_ARMS = frozenset(
    {"treatment", "experiment", "exp", "new", "diversity", "treatment_arm"}
)
_CLN_CONTROL_ARMS = frozenset({"control", "baseline", "ctrl", "control_arm", "legacy", "old"})


def cln_ts_le(cln_left: str, cln_right: str) -> bool:
    """ISO 时间戳半序比较；无法解析时回退字符串比较（样例数据均为同构 UTC Z）。"""
    try:
        cln_l = datetime.fromisoformat(str(cln_left).replace("Z", "+00:00"))
        cln_r = datetime.fromisoformat(str(cln_right).replace("Z", "+00:00"))
        if cln_l.tzinfo is None:
            cln_l = cln_l.replace(tzinfo=timezone.utc)
        if cln_r.tzinfo is None:
            cln_r = cln_r.replace(tzinfo=timezone.utc)
        return cln_l <= cln_r
    except (ValueError, TypeError):
        return str(cln_left or "") <= str(cln_right or "")


def cln_classify_guard_arm(cln_arm: str) -> str:
    """归一化实验臂标签，兼容 ``layer/treatment`` 等复合写法。"""
    cln_raw = str(cln_arm or "").strip().lower()
    if not cln_raw:
        return ""
    if cln_raw in _CLN_TREATMENT_ARMS:
        return "treatment"
    if cln_raw in _CLN_CONTROL_ARMS:
        return "control"
    for cln_sep in ("/", ":", "|"):
        if cln_sep in cln_raw:
            cln_tail = cln_raw.split(cln_sep, 1)[1].strip()
            if cln_tail in _CLN_TREATMENT_ARMS:
                return "treatment"
            if cln_tail in _CLN_CONTROL_ARMS:
                return "control"
    return ""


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
    cln_min_exposures: int = _CLN_GUARD_MIN_EXPOSURES,
    cln_failure_limit: float = _CLN_GUARD_FAILURE_LIMIT,
    cln_chi2_limit: float = _CLN_GUARD_CHI2_LIMIT,
) -> RehabSlotGuardrailSummary:
    """TRAP-50：聚合截至查询时刻**已到达**的实验计数，检测 SRM 流量偏斜与高失败率。

    晚于 ``cln_at`` 到达的记录（数据延迟）不参与护栏计算，避免未来/迟到记录误熔断。
    未标注臂但携带曝光计数的记录归入实验组，兼容只上报聚合指标的埋点。
    """
    cln_ctrl_n = 0
    cln_ctrl_fail = 0
    cln_trt_n = 0
    cln_trt_fail = 0
    for cln_obs in cln_readings:
        if not cln_ts_le(cln_obs.cln_arrived_at, cln_at):
            continue
        cln_impr = max(0, int(cln_obs.cln_arm_impr or 0))
        cln_fl = max(0, int(cln_obs.cln_arm_fail or 0))
        cln_arm_cls = cln_classify_guard_arm(cln_obs.cln_exp_arm)
        if cln_arm_cls == "control":
            cln_ctrl_n += cln_impr
            cln_ctrl_fail += cln_fl
        else:
            # treatment，以及臂标签缺失但确有计数的实验指标。
            cln_trt_n += cln_impr
            cln_trt_fail += cln_fl

    cln_fail_rate = (cln_trt_fail / cln_trt_n) if cln_trt_n > 0 else 0.0
    cln_total = cln_ctrl_n + cln_trt_n
    cln_chi2 = 0.0
    if cln_total > 0:
        cln_exp_t = cln_total * 0.5
        cln_exp_c = cln_total * 0.5
        if cln_exp_t > 0:
            cln_chi2 += (cln_trt_n - cln_exp_t) ** 2 / cln_exp_t
        if cln_exp_c > 0:
            cln_chi2 += (cln_ctrl_n - cln_exp_c) ** 2 / cln_exp_c

    cln_messages: List[str] = []
    if cln_trt_n >= cln_min_exposures and cln_fail_rate > cln_failure_limit:
        cln_messages.append(f"CLN_TREATMENT_FAILURE_RATE_BREACH rate={cln_fail_rate:.4f}")
    if cln_total >= cln_min_exposures and cln_chi2 >= cln_chi2_limit:
        cln_messages.append(f"CLN_SRM_TRAFFIC_SKEW chi2={cln_chi2:.3f}")
    cln_breached = bool(cln_messages)
    return RehabSlotGuardrailSummary(
        cln_ctrl_n=cln_ctrl_n,
        cln_trt_n=cln_trt_n,
        cln_trt_fail=cln_trt_fail,
        cln_chi2=cln_chi2,
        cln_fail_rate=cln_fail_rate,
        cln_breached=cln_breached,
        cln_breach_msg=";".join(cln_messages),
    )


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
