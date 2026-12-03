import sqlite3
from typing import Any, Dict, List, Sequence

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.attendance_signals.contracts import RehabSlotSignalBundle, RehabSlotTelemetryPoint
from clinicqueue.attendance_signals.noshow_feed import (
    cln_compute_srm_guardrail,
    cln_convert_to_canonical_unit,
    cln_resolve_point_in_time_signals,
)


class RehabSlotTelemetryService:
    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    def current_cln_tel_gen(self) -> int:
        cln_row = self._cln_conn.execute(
            "SELECT cln_generation FROM cln_edition_ledger WHERE cln_domain_slot = ?",
            ("telemetry",),
        ).fetchone()
        return int(cln_row[0]) if cln_row else 1

    def active_cln_schema(self) -> str:
        cln_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            ("cln_telemetry_schema",),
        ).fetchone()
        return str(cln_row[0]) if cln_row else "v2"

    def list_cln_points(self) -> List[RehabSlotTelemetryPoint]:
        cln_rows = self._cln_conn.execute(
            "SELECT slot_id, cln_obs_val, cln_obs_unit, cln_schema_ver, cln_sampled_at, cln_arrived_at, cln_exp_arm, cln_arm_impr, cln_arm_fail, cln_layer "
            "FROM cln_telemetry_feed ORDER BY cln_sampled_at ASC, cln_arrived_at ASC"
        ).fetchall()
        return [
            RehabSlotTelemetryPoint(
                slot_id=r[0],
                cln_obs_val=float(r[1]),
                cln_obs_unit=r[2],
                cln_schema_ver=r[3],
                cln_sampled_at=r[4],
                cln_arrived_at=r[5],
                cln_exp_arm=r[6],
                cln_arm_impr=int(r[7]),
                cln_arm_fail=int(r[8]),
                cln_layer=str(r[9] or ""),
            )
            for r in cln_rows
        ]

    def ingest_cln_point(self, cln_payload: Dict[str, Any], cln_at: str) -> Dict[str, Any]:
        cln_tid = str(cln_payload.get("slot_id", cln_payload.get("item_id", ""))).strip()
        cln_u = str(cln_payload.get("unit", "ratio")).strip()
        cln_sv = str(cln_payload.get("schema_ver", "v2")).strip()
        cln_sa = str(cln_payload.get("sampled_at", cln_at)).strip()
        cln_ia = str(cln_payload.get("ingested_at", cln_at)).strip()
        cln_rv = float(cln_payload.get("value", cln_payload.get("raw_value", 0.0)))
        cln_cv, cln_cu = cln_convert_to_canonical_unit(cln_rv, cln_u)
        cln_arm = str(cln_payload.get("arm", "")).strip()
        cln_layer = str(cln_payload.get("layer", cln_payload.get("experiment_layer", ""))).strip()
        cln_exp = int(cln_payload.get("exposures", 0))
        cln_fl = int(cln_payload.get("failures", 0))
        if not cln_tid:
            raise ValueError("CLN_MISSING_TELEMETRY_ID")
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_telemetry_feed "
                "(slot_id, cln_obs_val, cln_obs_unit, cln_schema_ver, cln_sampled_at, cln_arrived_at, cln_exp_arm, cln_arm_impr, cln_arm_fail, cln_layer) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cln_tid, cln_rv, cln_u, cln_sv, cln_sa, cln_ia, cln_arm, cln_exp, cln_fl, cln_layer),
            )
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                ("cln_telemetry_schema", cln_sv, cln_at),
            )
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = cln_generation + 1, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_at, "telemetry"),
            )
        return {
            "slot_id": cln_tid,
            "canonical_value": cln_cv,
            "canonical_unit": cln_cu,
            "schema_ver": cln_sv,
            "telemetry_generation": self.current_cln_tel_gen(),
        }

    def resolve_cln_bundle(self, clinic_slots: Sequence[RehabSlotCatalogItem], cln_at: str) -> RehabSlotSignalBundle:
        cln_readings = self.list_cln_points()
        cln_res = cln_resolve_point_in_time_signals(clinic_slots, cln_readings, cln_at)
        cln_grd = cln_compute_srm_guardrail(cln_readings, cln_at)
        return RehabSlotSignalBundle(
            cln_tel_gen=self.current_cln_tel_gen(),
            cln_active_schema=self.active_cln_schema(),
            cln_signals=cln_res,
            cln_guardrail=cln_grd,
        )
