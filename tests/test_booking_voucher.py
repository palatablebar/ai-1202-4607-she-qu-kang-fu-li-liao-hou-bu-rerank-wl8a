"""M7 候补排号回执核验单元测试（覆盖 TRAP-26 / TRAP-35 / TRAP-53）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.therapy_intent.service import RehabSlotLexiconService
from clinicqueue.session_catalog.service import RehabSlotCatalogService
from clinicqueue.contraindication_gate.service import RehabSlotRestrictionService
from clinicqueue.slot_recall.service import RehabSlotRecallService
from clinicqueue.attendance_signals.service import RehabSlotTelemetryService
from clinicqueue.diversity_reranker.service import RehabSlotRankerService
from clinicqueue.booking_voucher.service import RehabSlotAuditService, RehabSlotStaleReceiptError


class TestRehabSlotAudit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "clinicqueue.sqlite3"
        self.store = ClinicWalLedger(self.db_path)
        load_cln_baseline_seed(self.store.connection)
        self.lex = RehabSlotLexiconService(self.store.connection)
        self.cat = RehabSlotCatalogService(self.store.connection)
        self.rest = RehabSlotRestrictionService(self.store.connection)
        self.recall = RehabSlotRecallService()
        self.tel = RehabSlotTelemetryService(self.store.connection)
        self.ranker = RehabSlotRankerService(self.store.connection)
        self.svc = RehabSlotAuditService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _issue_sample(self, export_path: Path | None = None):
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        rec = self.recall.retrieve_cln_candidates(parsed, items, vis, "")
        bundle = self.tel.resolve_cln_bundle(items, "2026-12-02T10:00:00Z")
        plan = self.ranker.rank_cln_candidates(rec, items, bundle, 5, "subj-audit", "layer_a", "2026-12-02T10:00:00Z")
        return self.svc.issue_cln_receipt(
            parsed, vis, plan, self.cat.current_cln_cat_gen(), bundle.cln_tel_gen, "2026-12-02T10:00:00Z", export_path
        )

    def test_atomic_receipt_export_and_reload(self) -> None:
        """TRAP-26: 原子 JSON 导出回执且重建数据库连接后可完整回读。"""
        out_file = Path(self._tmp.name) / "receipt_export.json"
        slip = self._issue_sample(export_path=out_file)
        self.assertTrue(out_file.is_file())
        exported = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(exported["receipt_id"], slip.cln_receipt_id)
        reopened = ClinicWalLedger(self.db_path)
        try:
            reloaded = RehabSlotAuditService(reopened.connection).load_cln_receipt(slip.cln_receipt_id)
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded.cln_edition_digest, slip.cln_edition_digest)
        finally:
            reopened.close()

    def test_stale_receipt_rejected_after_mutation(self) -> None:
        """TRAP-35: 上游词典变更推进世代后，沿用旧回执提交反馈立即触发陈旧异常。"""
        slip = self._issue_sample()
        self.lex.upsert_cln_rule(
            {
                "rule_id": "L-MUT-01",
                "source": "变更验证词",
                "canonical": "新版标准词",
                "priority": 12,
                "equiv_group": "grp-mut",
                "eff_start": "2026-01-01T00:00:00Z",
                "eff_end": "2027-01-01T00:00:00Z",
            },
            "2026-12-02T10:30:00Z",
        )
        chk = self.svc.verify_cln_receipt(slip.cln_receipt_id)
        self.assertFalse(chk.cln_valid)
        self.assertIn("lexicon", chk.cln_mismatched)
        with self.assertRaises(RehabSlotStaleReceiptError):
            self.svc.submit_cln_feedback(slip.cln_receipt_id, "stale-note", "2026-12-02T10:35:00Z")

    def test_edition_vector_propagation(self) -> None:
        """TRAP-53: 限制项更新推进 restriction 世代并反映在四维版本向量中。"""
        ed0 = self.svc.read_cln_editions()
        self.rest.set_cln_restriction(
            {
                "item_id": "CLN-701",
                "reason": "CLN_PROP_TEST",
                "win_start": "2026-05-01T00:00:00Z",
                "win_end": "2026-12-31T00:00:00Z",
                "suspended": True,
            },
            "2026-12-02T10:20:00Z",
        )
        ed1 = self.svc.read_cln_editions()
        self.assertEqual(ed1.cln_res_g, ed0.cln_res_g + 1)

    def test_feedback_accepted_on_live_receipt(self) -> None:
        slip = self._issue_sample()
        res = self.svc.submit_cln_feedback(slip.cln_receipt_id, "confirm_ok", "2026-12-02T10:05:00Z")
        self.assertTrue(res["accepted"])
        self.assertEqual(res["feedback_count"], 1)

    def test_missing_receipt_returns_not_found(self) -> None:
        chk = self.svc.verify_cln_receipt("BKG-MISSING-000")
        self.assertFalse(chk.cln_valid)
        self.assertEqual(chk.cln_block_reason, "CLN_RECEIPT_NOT_FOUND")

    def test_receipt_digest_deterministic(self) -> None:
        s1 = self._issue_sample()
        s2 = self._issue_sample()
        self.assertEqual(s1.cln_edition_digest, s2.cln_edition_digest)
        self.assertEqual(s1.cln_receipt_id, s2.cln_receipt_id)


if __name__ == "__main__":
    unittest.main()
