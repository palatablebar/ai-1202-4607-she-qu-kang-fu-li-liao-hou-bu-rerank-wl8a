import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from clinicqueue.experiment_lab.contracts import CLN_RECEIPT_STRATEGY_DISABLED
from clinicqueue.experiment_lab.service import RehabExperimentService
from clinicqueue.therapy_intent.contracts import RehabSlotParsedQuery
from clinicqueue.contraindication_gate.contracts import RehabSlotVisibilitySnapshot
from clinicqueue.diversity_reranker.contracts import RehabSlotRankingPlan
from clinicqueue.booking_voucher.contracts import RehabSlotEditionVector, RehabSlotReceiptCheck, BookingVoucher
from clinicqueue.booking_voucher.queue_audit import (
    cln_atomic_write_json,
    cln_build_receipt_id,
    cln_compare_editions,
    cln_compute_edition_digest,
)


class RehabSlotStaleReceiptError(RuntimeError):
    def __init__(self, cln_chk: RehabSlotReceiptCheck) -> None:
        super().__init__(cln_chk.cln_block_reason)
        self.cln_check = cln_chk


class RehabSlotAuditService:
    def __init__(self, cln_conn: sqlite3.Connection) -> None:
        self._cln_conn = cln_conn

    def read_cln_editions(self) -> RehabSlotEditionVector:
        cln_rows = self._cln_conn.execute("SELECT cln_domain_slot, cln_generation FROM cln_edition_ledger").fetchall()
        cln_vals = {str(sl): int(gn) for sl, gn in cln_rows}
        return RehabSlotEditionVector(
            cln_lex_g=cln_vals.get("lexicon", 1),
            cln_cat_g=cln_vals.get("catalog", 1),
            cln_res_g=cln_vals.get("restriction", 1),
            cln_tel_g=cln_vals.get("telemetry", 1),
        )

    def issue_cln_receipt(
        self,
        cln_parsed: RehabSlotParsedQuery,
        cln_vis: RehabSlotVisibilitySnapshot,
        cln_plan: RehabSlotRankingPlan,
        cln_cat_gen: int,
        cln_tel_gen: int,
        cln_at: str,
        cln_export: Optional[Path] = None,
        cln_experiment: Optional[Dict[str, Any]] = None,
    ) -> BookingVoucher:
        cln_editions = RehabSlotEditionVector(
            cln_lex_g=cln_parsed.cln_lex_gen,
            cln_cat_g=cln_cat_gen,
            cln_res_g=cln_vis.cln_rest_gen,
            cln_tel_g=cln_tel_gen,
        )
        cln_iids = tuple(e.slot_id for e in cln_plan.cln_entries)
        cln_exp_doc: Dict[str, Any] = dict(cln_experiment or cln_plan.cln_experiment or {})
        cln_exp_doc.setdefault("ranking_strategy", cln_plan.cln_strategy or "")
        cln_exp_doc.setdefault("served_strategy", cln_plan.cln_strategy or "")
        # 排序策略进入摘要：同一排班集合在不同策略下签发不同回执，避免后签回执覆盖
        # 旧回执的策略绑定（回执核验需按策略判定停用范围）。
        cln_strategy_tag = str(cln_exp_doc.get("ranking_strategy", "") or cln_plan.cln_strategy or "")
        cln_dig = cln_compute_edition_digest(
            cln_editions, cln_iids, cln_plan.cln_outcome_code, cln_strategy_tag
        )
        cln_rid = cln_build_receipt_id(cln_at, cln_parsed.session_query, cln_dig)
        cln_exp_json = json.dumps(cln_exp_doc, ensure_ascii=False, sort_keys=True)
        with self._cln_conn:
            self._cln_conn.execute(
                "INSERT OR REPLACE INTO cln_issued_receipts "
                "(cln_receipt_id, cln_issued_at, cln_query_text, cln_outcome_code, cln_editions_json, cln_edition_digest, cln_result_ids_json, cln_feedback_cnt, cln_experiment_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT cln_feedback_cnt FROM cln_issued_receipts WHERE cln_receipt_id = ?), 0), ?)",
                (
                    cln_rid,
                    cln_at,
                    cln_parsed.session_query,
                    cln_plan.cln_outcome_code,
                    json.dumps(cln_editions.serialize_cln_editions(), sort_keys=True),
                    cln_dig,
                    json.dumps(list(cln_iids), ensure_ascii=False),
                    cln_rid,
                    cln_exp_json,
                ),
            )
        cln_slip = BookingVoucher(
            cln_receipt_id=cln_rid,
            cln_issued_at=cln_at,
            cln_query_text=cln_parsed.session_query,
            cln_outcome_code=cln_plan.cln_outcome_code,
            cln_editions=cln_editions,
            cln_edition_digest=cln_dig,
            cln_item_ids=cln_iids,
            cln_feedback_cnt=0,
            cln_experiment=cln_exp_doc,
        )
        if cln_export is not None:
            cln_atomic_write_json(cln_export, cln_slip.serialize_cln_receipt())
        return cln_slip

    def load_cln_receipt(self, cln_receipt_id: str) -> Optional[BookingVoucher]:
        cln_row = self._cln_conn.execute(
            "SELECT cln_receipt_id, cln_issued_at, cln_query_text, cln_outcome_code, cln_editions_json, cln_edition_digest, cln_result_ids_json, cln_feedback_cnt, cln_experiment_json "
            "FROM cln_issued_receipts WHERE cln_receipt_id = ?",
            (cln_receipt_id,),
        ).fetchone()
        if cln_row is None:
            return None
        cln_ed = json.loads(cln_row[4])
        try:
            cln_exp = json.loads(cln_row[8] or "{}")
        except (ValueError, TypeError):
            cln_exp = {}
        return BookingVoucher(
            cln_receipt_id=cln_row[0],
            cln_issued_at=cln_row[1],
            cln_query_text=cln_row[2],
            cln_outcome_code=cln_row[3],
            cln_editions=RehabSlotEditionVector(
                cln_lex_g=int(cln_ed["lexicon"]),
                cln_cat_g=int(cln_ed["catalog"]),
                cln_res_g=int(cln_ed["restriction"]),
                cln_tel_g=int(cln_ed["telemetry"]),
            ),
            cln_edition_digest=cln_row[5],
            cln_item_ids=tuple(json.loads(cln_row[6])),
            cln_feedback_cnt=int(cln_row[7]),
            cln_experiment=cln_exp if isinstance(cln_exp, dict) else {},
        )

    def verify_cln_receipt(self, cln_receipt_id: str) -> RehabSlotReceiptCheck:
        cln_slip = self.load_cln_receipt(cln_receipt_id)
        if cln_slip is None:
            return RehabSlotReceiptCheck(cln_receipt_id=cln_receipt_id, cln_valid=False, cln_block_reason="CLN_RECEIPT_NOT_FOUND")
        cln_live = self.read_cln_editions()
        cln_check = cln_compare_editions(cln_receipt_id, cln_slip.cln_editions, cln_live)
        if not cln_check.cln_valid:
            return cln_check
        # 四维世代一致后，再校验排序策略是否已被实验熔断/回退停用：
        # 只判绑定停用策略（新多样性排序）的旧回执失效，基线回执与健康范围回执仍有效。
        cln_blocked, cln_reason, cln_detail = RehabExperimentService(self._cln_conn).check_cln_receipt_strategy(cln_slip)
        if cln_blocked:
            return RehabSlotReceiptCheck(
                cln_receipt_id=cln_receipt_id,
                cln_valid=False,
                cln_block_reason=cln_reason or CLN_RECEIPT_STRATEGY_DISABLED,
                cln_mismatched=("experiment_strategy",),
                cln_bound_ed=cln_check.cln_bound_ed,
                cln_live_ed=cln_check.cln_live_ed,
                cln_detail=cln_detail,
            )
        return cln_check

    def submit_cln_feedback(self, cln_receipt_id: str, cln_note: str, cln_at: str) -> Dict[str, Any]:
        cln_chk = self.verify_cln_receipt(cln_receipt_id)
        if not cln_chk.cln_valid:
            raise RehabSlotStaleReceiptError(cln_chk)
        with self._cln_conn:
            self._cln_conn.execute(
                "UPDATE cln_issued_receipts SET cln_feedback_cnt = cln_feedback_cnt + 1 WHERE cln_receipt_id = ?",
                (cln_receipt_id,),
            )
            self._cln_conn.execute(
                "INSERT INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cln_state_key) DO UPDATE SET cln_state_json=excluded.cln_state_json, cln_updated_at=excluded.cln_updated_at",
                (f"cln_fb:{cln_receipt_id}", json.dumps({"note": cln_note, "at": cln_at}, ensure_ascii=False), cln_at),
            )
        cln_upd = self.load_cln_receipt(cln_receipt_id)
        return {
            "receipt_id": cln_receipt_id,
            "accepted": True,
            "feedback_count": cln_upd.cln_feedback_cnt if cln_upd else 1,
            "live_editions": cln_chk.cln_live_ed,
        }
