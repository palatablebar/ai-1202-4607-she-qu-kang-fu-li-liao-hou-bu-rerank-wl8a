from dataclasses import dataclass, field
from typing import Any, Dict


@dataclass(frozen=True)
class RehabSlotTelemetryPoint:
    slot_id: str
    cln_obs_val: float
    cln_obs_unit: str
    cln_schema_ver: str
    cln_sampled_at: str
    cln_arrived_at: str
    cln_exp_arm: str = ""
    cln_arm_impr: int = 0
    cln_arm_fail: int = 0
    cln_layer: str = ""

    def serialize_cln_point(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "raw_value": self.cln_obs_val,
            "unit": self.cln_obs_unit,
            "schema_ver": self.cln_schema_ver,
            "sampled_at": self.cln_sampled_at,
            "ingested_at": self.cln_arrived_at,
            "arm": self.cln_exp_arm,
            "layer": self.cln_layer,
            "exposures": self.cln_arm_impr,
            "failures": self.cln_arm_fail,
        }


@dataclass(frozen=True)
class RehabSlotResolvedSignal:
    slot_id: str
    cln_canon_val: float
    cln_obs_unit: str
    cln_zscore: float
    cln_src_kind: str
    cln_schema_ver: str
    cln_fb_reason: str = ""
    cln_decay: float = 1.0

    def serialize_cln_signal(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "canonical_value": round(self.cln_canon_val, 6),
            "unit": self.cln_obs_unit,
            "z_score": round(self.cln_zscore, 6),
            "source_kind": self.cln_src_kind,
            "schema_ver": self.cln_schema_ver,
            "fallback_reason": self.cln_fb_reason,
            "decay_factor": round(self.cln_decay, 6),
        }


@dataclass(frozen=True)
class RehabSlotGuardrailSummary:
    cln_ctrl_n: int = 0
    cln_trt_n: int = 0
    cln_trt_fail: int = 0
    cln_chi2: float = 0.0
    cln_fail_rate: float = 0.0
    cln_breached: bool = False
    cln_breach_msg: str = ""

    def serialize_cln_guardrail(self) -> Dict[str, Any]:
        return {
            "control_exposures": self.cln_ctrl_n,
            "treatment_exposures": self.cln_trt_n,
            "treatment_failures": self.cln_trt_fail,
            "srm_chi2": round(self.cln_chi2, 6),
            "failure_rate": round(self.cln_fail_rate, 6),
            "breached": self.cln_breached,
            "breach_reason": self.cln_breach_msg,
        }


@dataclass(frozen=True)
class RehabSlotSignalBundle:
    cln_tel_gen: int
    cln_active_schema: str
    cln_signals: Dict[str, RehabSlotResolvedSignal] = field(default_factory=dict)
    cln_guardrail: RehabSlotGuardrailSummary = field(default_factory=RehabSlotGuardrailSummary)

    def serialize_cln_bundle(self) -> Dict[str, Any]:
        return {
            "telemetry_generation": self.cln_tel_gen,
            "active_schema": self.cln_active_schema,
            "signals": {k: v.serialize_cln_signal() for k, v in sorted(self.cln_signals.items())},
            "guardrail": self.cln_guardrail.serialize_cln_guardrail(),
        }
