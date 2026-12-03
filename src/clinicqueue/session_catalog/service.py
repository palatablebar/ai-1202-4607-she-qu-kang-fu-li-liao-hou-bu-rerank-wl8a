import json
import sqlite3
from typing import Any, Dict, List, Sequence

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem, RehabSlotEditionRecord, RehabSlotStageSummary
from clinicqueue.session_catalog.slot_editions import (
    cln_deserialize_catalog,
    cln_serialize_catalog,
    cln_validate_stage_rows,
)


class RehabSlotCatalogConflictError(RuntimeError):
    pass


class RehabSlotCatalogService:
    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    def current_cln_cat_gen(self) -> int:
        cln_row = self._cln_conn.execute(
            "SELECT cln_generation FROM cln_edition_ledger WHERE cln_domain_slot = ?",
            ("catalog",),
        ).fetchone()
        return int(cln_row[0]) if cln_row else 1

    def list_cln_items(self) -> List[RehabSlotCatalogItem]:
        cln_rows = self._cln_conn.execute(
            "SELECT slot_id, session_title, therapist_group, session_code, session_tags_json, completion_rate, "
            "cln_base_score, session_exp_pos, session_is_new, cln_win_start, cln_win_end, session_meta_json "
            "FROM cln_active_sessions ORDER BY slot_id ASC"
        ).fetchall()
        return [
            RehabSlotCatalogItem(
                slot_id=r[0],
                session_title=r[1],
                therapist_group=r[2],
                session_code=r[3],
                cln_tags=tuple(json.loads(r[4])),
                completion_rate=float(r[5]),
                cln_base_score=float(r[6]),
                session_exp_pos=int(r[7]),
                session_is_new=bool(r[8]),
                cln_win_start=r[9],
                cln_win_end=r[10],
                cln_meta=json.loads(r[11]),
            )
            for r in cln_rows
        ]

    def stage_cln_batch(self, cln_batch_id: str, cln_rows: Sequence[Dict[str, Any]], cln_at: str) -> RehabSlotStageSummary:
        cln_bid = cln_batch_id.strip()
        if not cln_bid:
            raise ValueError("CLN_EMPTY_BATCH_ID")
        cln_ok, cln_bad = cln_validate_stage_rows(cln_rows)
        with self._cln_conn:
            self._cln_conn.execute("DELETE FROM cln_staged_sessions WHERE cln_batch_id = ?", (cln_bid,))
            for clinic_slot in cln_ok:
                self._cln_conn.execute(
                    "INSERT INTO cln_staged_sessions (cln_batch_id, slot_id, cln_snapshot_json, cln_updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (cln_bid, clinic_slot.slot_id, json.dumps(clinic_slot.serialize_cln_item(), ensure_ascii=False), cln_at),
                )
        return RehabSlotStageSummary(cln_batch_id=cln_bid, cln_accepted_n=len(cln_ok), cln_rejected_rows=tuple(cln_bad))

    def _save_cln_snapshot(self, cln_gen: int, cln_act: str, cln_at: str) -> RehabSlotEditionRecord:
        cln_cur = self.list_cln_items()
        cln_blob = cln_serialize_catalog(cln_cur)
        self._cln_conn.execute(
            "INSERT OR REPLACE INTO cln_catalog_snapshots (cln_generation, cln_source_action, cln_updated_at, cln_snapshot_json) "
            "VALUES (?, ?, ?, ?)",
            (cln_gen, cln_act, cln_at, cln_blob),
        )
        return RehabSlotEditionRecord(cln_generation=cln_gen, cln_item_n=len(cln_cur), cln_source_action=cln_act, cln_pub_at=cln_at)

    def _upsert_cln_row(self, clinic_slot: RehabSlotCatalogItem) -> None:
        self._cln_conn.execute(
            "INSERT INTO cln_active_sessions "
            "(slot_id, session_title, therapist_group, session_code, session_tags_json, completion_rate, "
            "cln_base_score, session_exp_pos, session_is_new, cln_win_start, cln_win_end, session_meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(slot_id) DO UPDATE SET "
            "session_title=excluded.session_title, therapist_group=excluded.therapist_group, session_code=excluded.session_code, "
            "session_tags_json=excluded.session_tags_json, completion_rate=excluded.completion_rate, "
            "cln_base_score=excluded.cln_base_score, session_exp_pos=excluded.session_exp_pos, "
            "session_is_new=excluded.session_is_new, cln_win_start=excluded.cln_win_start, "
            "cln_win_end=excluded.cln_win_end, session_meta_json=excluded.session_meta_json",
            (
                clinic_slot.slot_id,
                clinic_slot.session_title,
                clinic_slot.therapist_group,
                clinic_slot.session_code,
                json.dumps(list(clinic_slot.cln_tags), ensure_ascii=False),
                clinic_slot.completion_rate,
                clinic_slot.cln_base_score,
                clinic_slot.session_exp_pos,
                1 if clinic_slot.session_is_new else 0,
                clinic_slot.cln_win_start,
                clinic_slot.cln_win_end,
                json.dumps(clinic_slot.cln_meta, ensure_ascii=False),
            ),
        )

    def publish_cln_batch(self, cln_batch_id: str, cln_exp_gen: int, cln_at: str) -> RehabSlotEditionRecord:
        cln_live = self.current_cln_cat_gen()
        if int(cln_exp_gen) != cln_live:
            raise RehabSlotCatalogConflictError(f"CLN_STALE_GENERATION: expected={cln_exp_gen} live={cln_live}")
        cln_staged = self._cln_conn.execute(
            "SELECT cln_snapshot_json FROM cln_staged_sessions WHERE cln_batch_id = ? ORDER BY slot_id ASC",
            (cln_batch_id,),
        ).fetchall()
        if not cln_staged:
            raise ValueError(f"CLN_EMPTY_STAGE_BATCH: {cln_batch_id}")
        with self._cln_conn:
            cln_has = self._cln_conn.execute("SELECT 1 FROM cln_catalog_snapshots WHERE cln_generation = ?", (cln_live,)).fetchone()
            if cln_has is None:
                self._save_cln_snapshot(cln_live, "baseline", cln_at)
            for (cln_pstr,) in cln_staged:
                clinic_slot = cln_deserialize_catalog("[" + cln_pstr + "]")[0]
                self._upsert_cln_row(clinic_slot)
            self._cln_conn.execute("DELETE FROM cln_staged_sessions WHERE cln_batch_id = ?", (cln_batch_id,))
            cln_next = cln_live + 1
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = ?, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_next, cln_at, "catalog"),
            )
            return self._save_cln_snapshot(cln_next, f"publish:{cln_batch_id}", cln_at)

    def restore_cln_generation(self, cln_target_gen: int, cln_exp_gen: int, cln_at: str) -> RehabSlotEditionRecord:
        cln_live = self.current_cln_cat_gen()
        if int(cln_exp_gen) != cln_live:
            raise RehabSlotCatalogConflictError(f"CLN_STALE_GENERATION: expected={cln_exp_gen} live={cln_live}")
        cln_snap = self._cln_conn.execute(
            "SELECT cln_snapshot_json FROM cln_catalog_snapshots WHERE cln_generation = ?",
            (int(cln_target_gen),),
        ).fetchone()
        if cln_snap is None:
            raise ValueError(f"CLN_UNKNOWN_SNAPSHOT: {cln_target_gen}")
        clinic_slots = cln_deserialize_catalog(cln_snap[0])
        with self._cln_conn:
            self._cln_conn.execute("DELETE FROM cln_active_sessions")
            for clinic_slot in clinic_slots:
                self._upsert_cln_row(clinic_slot)
            cln_next = cln_live + 1
            self._cln_conn.execute(
                "UPDATE cln_edition_ledger SET cln_generation = ?, cln_updated_at = ? WHERE cln_domain_slot = ?",
                (cln_next, cln_at, "catalog"),
            )
            return self._save_cln_snapshot(cln_next, f"restore:{cln_target_gen}", cln_at)
