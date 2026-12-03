import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem
from clinicqueue.contraindication_gate.contracts import (
    RehabSlotAccessGrant,
    RehabSlotRestrictionRule,
    RehabSlotVisibilitySnapshot,
)
from clinicqueue.contraindication_gate.clinical_guard import cln_evaluate_visibility


class RehabSlotRestrictionService:
    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    def current_cln_rest_gen(self) -> int:
        cln_row = self._cln_conn.execute(
            "SELECT cln_generation FROM cln_edition_ledger WHERE cln_domain_slot = ?",
            ("restriction",),
        ).fetchone()
        return int(cln_row[0]) if cln_row else 1

    def list_cln_restrictions(self) -> List[RehabSlotRestrictionRule]:
        cln_rows = self._cln_conn.execute(
            "SELECT slot_id, cln_block_reason, cln_win_start, cln_win_end, cln_is_blocked "
            "FROM cln_restriction_rules ORDER BY slot_id ASC, cln_win_start ASC"
        ).fetchall()
        return [
            RehabSlotRestrictionRule(
                slot_id=r[0],
                cln_block_reason=r[1],
                cln_win_start=r[2],
                cln_win_end=r[3],
                cln_is_blocked=bool(r[4]),
            )
            for r in cln_rows
        ]

    def set_cln_restriction(self, cln_payload: Dict[str, Any], cln_at: str) -> Dict[str, Any]:
        cln_tid = str(cln_payload.get("slot_id", cln_payload.get("item_id", ""))).strip()
        cln_rc = str(cln_payload.get("reason", cln_payload.get("reason_code", "CLN_MANUAL_HOLD"))).strip()
        cln_ws = str(cln_payload.get("win_start", "2026-01-01T00:00:00Z")).strip()
        cln_we = str(cln_payload.get("win_end", "2027-01-01T00:00:00Z")).strip()
        cln_sp = bool(cln_payload.get("suspended", True))
        if not cln_tid or cln_we <= cln_ws:
            raise ValueError("CLN_INVALID_RESTRICTION")
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_restriction_rules (slot_id, cln_block_reason, cln_win_start, cln_win_end, cln_is_blocked) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(slot_id, cln_win_start) DO UPDATE SET "
                "cln_block_reason=excluded.cln_block_reason, cln_win_end=excluded.cln_win_end, cln_is_blocked=excluded.cln_is_blocked",
                (cln_tid, cln_rc, cln_ws, cln_we, 1 if cln_sp else 0),
            )
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = cln_generation + 1, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_at, "restriction"),
            )
        return {"slot_id": cln_tid, "suspended": cln_sp, "restriction_generation": self.current_cln_rest_gen()}

    def upsert_cln_grant(self, cln_payload: Dict[str, Any], cln_at: str) -> Dict[str, Any]:
        cln_uid = str(cln_payload.get("user_id", "")).strip()
        cln_ten = str(cln_payload.get("tenant", "")).strip()
        cln_rol = str(cln_payload.get("role", "")).strip()
        cln_ws = str(cln_payload.get("win_start", "2026-01-01T00:00:00Z")).strip()
        cln_we = str(cln_payload.get("win_end", "2027-01-01T00:00:00Z")).strip()
        cln_rev = bool(cln_payload.get("revoked", False))
        if not cln_uid or cln_we <= cln_ws:
            raise ValueError("CLN_INVALID_GRANT")
        cln_k = f"cln_grant:{cln_uid}"
        cln_doc = json.dumps(
            {"user_id": cln_uid, "tenant": cln_ten, "role": cln_rol, "win_start": cln_ws, "win_end": cln_we, "revoked": cln_rev},
            ensure_ascii=False,
        )
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (cln_k, cln_doc, cln_at),
            )
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = cln_generation + 1, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_at, "restriction"),
            )
        return {"user_id": cln_uid, "revoked": cln_rev, "restriction_generation": self.current_cln_rest_gen()}

    def get_cln_grant(self, cln_uid: Optional[str]) -> Optional[RehabSlotAccessGrant]:
        if not cln_uid:
            return None
        cln_row = self._cln_conn.execute(
            "SELECT cln_state_json FROM cln_runtime_state WHERE cln_state_key = ?",
            (f"cln_grant:{cln_uid}",),
        ).fetchone()
        if cln_row is None:
            return None
        cln_d = json.loads(cln_row[0])
        return RehabSlotAccessGrant(
            cln_user_id=str(cln_d["user_id"]),
            cln_tenant=str(cln_d["tenant"]),
            cln_role=str(cln_d["role"]),
            cln_win_start=str(cln_d["win_start"]),
            cln_win_end=str(cln_d["win_end"]),
            cln_revoked=bool(cln_d["revoked"]),
        )

    def evaluate_cln_items(
        self,
        clinic_slots: Sequence[RehabSlotCatalogItem],
        cln_at: str,
        cln_uid: Optional[str] = None,
    ) -> RehabSlotVisibilitySnapshot:
        cln_gr = self.get_cln_grant(cln_uid)
        cln_vids, cln_blk, cln_am, cln_mr = cln_evaluate_visibility(
            clinic_slots, self.list_cln_restrictions(), cln_at, cln_grant=cln_gr
        )
        return RehabSlotVisibilitySnapshot(
            cln_rest_gen=self.current_cln_rest_gen(),
            cln_visible_ids=tuple(cln_vids),
            cln_blocked=tuple(cln_blk),
            cln_all_masked=cln_am,
            cln_mask_reason=cln_mr,
        )
