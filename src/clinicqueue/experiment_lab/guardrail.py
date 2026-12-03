"""实验分层熔断的纯函数评估：双时点到达过滤 + 技师组粒度失败率/样本量判定。

核心业务约定（来自任务契约）：
1. 熔断范围粒度为 ``(实验层 layer, 技师组 therapist_group)``：
   过窄（只停单个槽位/单个异常点）会漏掉同组异常排班，
   过宽（整层停试）会切断仍可比较新旧排序的对照流量；
2. 晚于查询时刻 ``at`` **到达**（``cln_arrived_at`` / ingested_at）的记录不触发熔断；
3. 样本量不足的技师组不得按失败率直接熔断，标记为 ``insufficient_sample`` 继续观测，
   但其统计仍在报告中全量可见，避免“看不见即漏判”。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence, Tuple

from clinicqueue.experiment_lab.contracts import (
    CLN_ARM_CONTROL,
    CLN_ARM_TREATMENT,
    CLN_SCOPE_HEALTHY,
    CLN_SCOPE_INSUFFICIENT,
    CLN_SCOPE_TRIPPED,
    RehabExperimentConfig,
    RehabScopeStat,
    RehabScopeReport,
    cln_scope_key,
)

_CLN_REASON_HEALTHY = "CLN_SCOPE_HEALTHY"
_CLN_REASON_NO_SAMPLE = "CLN_SCOPE_NO_SAMPLE"
_CLN_REASON_INSUFFICIENT = "CLN_SCOPE_INSUFFICIENT_SAMPLE"
_CLN_REASON_FAILURE_BREACH = "CLN_FAILURE_RATE_LIMIT_BREACH"
_CLN_REASON_SPARSE_BREACH = "CLN_SPARSE_HIGH_FAILURE_BREACH"


def cln_parse_iso_ts(cln_value: Any) -> Optional[datetime]:
    """宽松解析 ISO-8601 时间戳；无法解析返回 ``None``（调用方回退字符串比较）。"""
    cln_text = str(cln_value or "").strip()
    if not cln_text:
        return None
    try:
        cln_dt = datetime.fromisoformat(cln_text.replace("Z", "+00:00"))
    except ValueError:
        try:
            cln_dt = datetime.fromisoformat(cln_text)
        except ValueError:
            return None
    if cln_dt.tzinfo is None:
        cln_dt = cln_dt.replace(tzinfo=timezone.utc)
    return cln_dt


def cln_arrived_by(cln_arrived_at: str, cln_at: str) -> bool:
    """判断记录是否在查询时刻之前（含边界）到达；解析失败时回退字典序比较。"""
    cln_arr = cln_parse_iso_ts(cln_arrived_at)
    cln_qry = cln_parse_iso_ts(cln_at)
    if cln_arr is not None and cln_qry is not None:
        return cln_arr <= cln_qry
    return str(cln_arrived_at or "") <= str(cln_at or "")


def cln_classify_arm(cln_arm: str, cln_config: Optional[RehabExperimentConfig] = None) -> str:
    """把遥测臂标签归一化为 ``treatment`` / ``control`` / ``""``。

    支持 ``layer/treatment``、``layer:treatment``、``layer|treatment`` 这类
    “层前缀 + 臂名”的复合标签。
    """
    cln_cfg = cln_config or RehabExperimentConfig()
    cln_raw = str(cln_arm or "").strip().lower()
    if not cln_raw:
        return ""
    cln_treat = {str(a).strip().lower() for a in cln_cfg.cln_treatment_arms}
    cln_ctrl = {str(a).strip().lower() for a in cln_cfg.cln_control_arms}
    if cln_raw in cln_treat:
        return CLN_ARM_TREATMENT
    if cln_raw in cln_ctrl:
        return CLN_ARM_CONTROL
    for cln_sep in ("/", ":", "|"):
        if cln_sep in cln_raw:
            cln_tail = cln_raw.split(cln_sep, 1)[1].strip()
            if cln_tail in cln_treat:
                return CLN_ARM_TREATMENT
            if cln_tail in cln_ctrl:
                return CLN_ARM_CONTROL
    return ""


def cln_resolve_point_layer(cln_point: Any) -> str:
    """读取遥测记录显式层名；无显式字段时尝试从复合臂标签解析层前缀。"""
    cln_layer = str(getattr(cln_point, "cln_layer", "") or "").strip()
    if cln_layer:
        return cln_layer
    cln_arm = str(getattr(cln_point, "cln_exp_arm", "") or "").strip()
    for cln_sep in ("/", ":", "|"):
        if cln_sep in cln_arm:
            cln_head = cln_arm.split(cln_sep, 1)[0].strip()
            if cln_head and cln_classify_arm(cln_arm) == "":
                return cln_head
    return ""


def cln_compute_srm_chi2(
    cln_treat_n: int,
    cln_ctrl_n: int,
    cln_treatment_share: float = 0.5,
) -> Tuple[float, bool]:
    """按配置流量比例做两组曝光的 SRM 卡方检验（df=1）。"""
    cln_total = int(cln_treat_n) + int(cln_ctrl_n)
    if cln_total <= 0:
        return 0.0, False
    cln_share = max(1e-6, min(1.0 - 1e-6, float(cln_treatment_share)))
    cln_exp_t = cln_total * cln_share
    cln_exp_c = cln_total * (1.0 - cln_share)
    cln_chi2 = 0.0
    if cln_exp_t > 0:
        cln_chi2 += (int(cln_treat_n) - cln_exp_t) ** 2 / cln_exp_t
    if cln_exp_c > 0:
        cln_chi2 += (int(cln_ctrl_n) - cln_exp_c) ** 2 / cln_exp_c
    return cln_chi2, cln_chi2 >= 3.841458820694124


def _cln_decide_scope(
    cln_layer: str,
    cln_group: str,
    *,
    cln_obs: int,
    cln_exp: int,
    cln_fail: int,
    cln_t_exp: int,
    cln_t_fail: int,
    cln_c_exp: int,
    cln_c_fail: int,
    cln_late: int,
    cln_config: RehabExperimentConfig,
) -> RehabScopeStat:
    # 有明确 treatment 臂计数时以新排序臂为熔断对象；否则退回全量计数，
    # 兼容只上报 exposures/failures 而不写 arm 的实验指标。
    if cln_t_exp > 0 or cln_t_fail > 0:
        decision_exp, decision_fail = cln_t_exp, cln_t_fail
    else:
        decision_exp, decision_fail = cln_exp, cln_fail
    cln_rate = (decision_fail / decision_exp) if decision_exp > 0 else 0.0

    cln_status = CLN_SCOPE_HEALTHY
    cln_reason = _CLN_REASON_HEALTHY
    if decision_exp <= 0:
        cln_status = CLN_SCOPE_INSUFFICIENT
        cln_reason = _CLN_REASON_NO_SAMPLE if cln_obs == 0 else _CLN_REASON_INSUFFICIENT
    elif decision_exp < int(cln_config.cln_min_exposures):
        cln_status = CLN_SCOPE_INSUFFICIENT
        cln_reason = _CLN_REASON_INSUFFICIENT
        if (
            cln_config.cln_sparse_hard_trip
            and decision_fail >= int(cln_config.cln_sparse_min_failures)
            and cln_rate > float(cln_config.cln_failure_rate_limit)
        ):
            cln_status = CLN_SCOPE_TRIPPED
            cln_reason = _CLN_REASON_SPARSE_BREACH
    elif cln_rate > float(cln_config.cln_failure_rate_limit):
        cln_status = CLN_SCOPE_TRIPPED
        cln_reason = _CLN_REASON_FAILURE_BREACH

    return RehabScopeStat(
        cln_layer=cln_layer,
        cln_therapist_group=cln_group,
        cln_exposures=int(cln_exp),
        cln_failures=int(cln_fail),
        cln_failure_rate=cln_rate,
        cln_control_exposures=int(cln_c_exp),
        cln_control_failures=int(cln_c_fail),
        cln_treatment_exposures=int(cln_t_exp),
        cln_treatment_failures=int(cln_t_fail),
        cln_observations=int(cln_obs),
        cln_late_excluded=int(cln_late),
        cln_status=cln_status,
        cln_reason=cln_reason,
        cln_scope_key=cln_scope_key(cln_layer, cln_group),
    )


def cln_aggregate_scope_report(
    cln_readings: Sequence[Any],
    clinic_slots: Sequence[Any],
    cln_at: str,
    cln_config: Optional[RehabExperimentConfig] = None,
    cln_layer: str = "",
) -> RehabScopeReport:
    """聚合截至 ``cln_at`` 已到达的实验记录，产出层内全部技师组的范围报告。"""
    cln_cfg = cln_config or RehabExperimentConfig()
    cln_layer_eff = cln_cfg.cln_effective_layer(cln_layer)
    cln_group_map: Dict[str, str] = {
        str(getattr(it, "slot_id", "")): str(getattr(it, "therapist_group", "") or "")
        for it in clinic_slots
        if getattr(it, "slot_id", None)
    }
    # 层内全量技师组（即使零样本也建范围行，保证异常组可观测、不漏评估）。
    cln_all_groups = sorted({g for g in cln_group_map.values() if g})

    cln_acc: Dict[str, Dict[str, int]] = {
        g: {"obs": 0, "exp": 0, "fail": 0, "t_exp": 0, "t_fail": 0, "c_exp": 0, "c_fail": 0, "late": 0}
        for g in cln_all_groups
    }
    cln_late_total = 0
    cln_layer_seen_groups = set(cln_all_groups)

    for cln_point in cln_readings:
        cln_slot = str(getattr(cln_point, "slot_id", "") or "")
        cln_group = cln_group_map.get(cln_slot, "")
        # 到达时点过滤：晚于查询时刻到达的记录不参与熔断。
        if cln_cfg.cln_exclude_late_arrivals and not cln_arrived_by(
            getattr(cln_point, "cln_arrived_at", ""), cln_at
        ):
            cln_late_total += 1
            if cln_group:
                cln_acc.setdefault(cln_group, {"obs": 0, "exp": 0, "fail": 0, "t_exp": 0, "t_fail": 0, "c_exp": 0, "c_fail": 0, "late": 0})
                cln_acc[cln_group]["late"] += 1
            continue

        cln_point_layer = cln_resolve_point_layer(cln_point)
        if cln_point_layer and cln_point_layer != cln_layer_eff:
            # 显式属于其它实验层的记录不进入本层评估。
            continue

        if not cln_group:
            # 指标引用了目录中不存在的槽位，无法归属技师组范围。
            continue
        cln_bucket = cln_acc.setdefault(
            cln_group,
            {"obs": 0, "exp": 0, "fail": 0, "t_exp": 0, "t_fail": 0, "c_exp": 0, "c_fail": 0, "late": 0},
        )
        cln_layer_seen_groups.add(cln_group)
        cln_impr = max(0, int(getattr(cln_point, "cln_arm_impr", 0) or 0))
        cln_fl = max(0, int(getattr(cln_point, "cln_arm_fail", 0) or 0))
        cln_arm_cls = cln_classify_arm(getattr(cln_point, "cln_exp_arm", ""), cln_cfg)
        cln_bucket["obs"] += 1
        cln_bucket["exp"] += cln_impr
        cln_bucket["fail"] += cln_fl
        if cln_arm_cls == CLN_ARM_TREATMENT:
            cln_bucket["t_exp"] += cln_impr
            cln_bucket["t_fail"] += cln_fl
        elif cln_arm_cls == CLN_ARM_CONTROL:
            cln_bucket["c_exp"] += cln_impr
            cln_bucket["c_fail"] += cln_fl

    cln_scopes = [
        _cln_decide_scope(
            cln_layer_eff,
            g,
            cln_obs=cln_acc[g]["obs"],
            cln_exp=cln_acc[g]["exp"],
            cln_fail=cln_acc[g]["fail"],
            cln_t_exp=cln_acc[g]["t_exp"],
            cln_t_fail=cln_acc[g]["t_fail"],
            cln_c_exp=cln_acc[g]["c_exp"],
            cln_c_fail=cln_acc[g]["c_fail"],
            cln_late=cln_acc[g]["late"],
            cln_config=cln_cfg,
        )
        for g in sorted(cln_layer_seen_groups)
    ]

    # 层级汇总（以新排序臂计数为准，缺失时退回全量），用于 SRM 与总体失败率观测。
    cln_pool_t_exp = sum(s.cln_treatment_exposures for s in cln_scopes)
    cln_pool_t_fail = sum(s.cln_treatment_failures for s in cln_scopes)
    cln_pool_c_exp = sum(s.cln_control_exposures for s in cln_scopes)
    cln_pool_c_fail = sum(s.cln_control_failures for s in cln_scopes)
    if cln_pool_t_exp > 0:
        cln_pool_exp, cln_pool_fail = cln_pool_t_exp, cln_pool_t_fail
    else:
        cln_pool_exp = sum(s.cln_exposures for s in cln_scopes)
        cln_pool_fail = sum(s.cln_failures for s in cln_scopes)
    cln_pool_rate = (cln_pool_fail / cln_pool_exp) if cln_pool_exp > 0 else 0.0
    cln_chi2, cln_srm_breached = cln_compute_srm_chi2(
        cln_pool_t_exp, cln_pool_c_exp, cln_cfg.cln_traffic_pct / 100.0
    )
    cln_srm_reason = "CLN_SRM_TRAFFIC_SKEW" if cln_srm_breached else ""
    # 层级失败率兜底观测：仅在达到最小样本量且超限时给出层级护栏标记，
    # 但不自动整层停试（整层停试会切断新旧排序比较流量）。
    if (
        not cln_srm_breached
        and cln_pool_exp >= int(cln_cfg.cln_min_exposures)
        and cln_pool_rate > float(cln_cfg.cln_failure_rate_limit)
    ):
        cln_srm_breached = True
        cln_srm_reason = "CLN_LAYER_FAILURE_RATE_BREACH"

    return RehabScopeReport(
        cln_at=str(cln_at),
        cln_layer=cln_layer_eff,
        cln_scopes=tuple(cln_scopes),
        cln_late_records_excluded=cln_late_total,
        cln_srm_chi2=cln_chi2,
        cln_srm_breached=cln_srm_breached,
        cln_srm_reason=cln_srm_reason,
        cln_pooled_exposures=cln_pool_exp,
        cln_pooled_failures=cln_pool_fail,
        cln_pooled_failure_rate=cln_pool_rate,
    )
