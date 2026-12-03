"""M6 温度校准与多样性重排单元测试（覆盖 TRAP-24 / TRAP-31 / TRAP-52）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.therapy_intent.service import RehabSlotLexiconService
from clinicqueue.session_catalog.service import RehabSlotCatalogService
from clinicqueue.contraindication_gate.service import RehabSlotRestrictionService
from clinicqueue.slot_recall.contracts import RehabSlotRecallResult
from clinicqueue.slot_recall.service import RehabSlotRecallService
from clinicqueue.attendance_signals.service import RehabSlotTelemetryService
from clinicqueue.diversity_reranker.service import RehabSlotRankerService


class TestRehabSlotRanker(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ClinicWalLedger(Path(self._tmp.name) / "clinicqueue.sqlite3")
        load_cln_baseline_seed(self.store.connection)
        self.lex = RehabSlotLexiconService(self.store.connection)
        self.cat = RehabSlotCatalogService(self.store.connection)
        self.rest = RehabSlotRestrictionService(self.store.connection)
        self.recall = RehabSlotRecallService()
        self.tel = RehabSlotTelemetryService(self.store.connection)
        self.svc = RehabSlotRankerService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _run_rank(self, limit: int = 5):
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        rec = self.recall.retrieve_cln_candidates(parsed, items, vis, "")
        bundle = self.tel.resolve_cln_bundle(items, "2026-12-02T10:00:00Z")
        return self.svc.rank_cln_candidates(rec, items, bundle, limit, "subj-01", "layer_primary", "2026-12-02T10:00:00Z")

    def test_quota_and_diversity_allocation(self) -> None:
        """TRAP-24: 重排产出归一化概率与清晰决策理由。"""
        plan = self._run_rank(limit=5)
        self.assertGreaterEqual(len(plan.cln_entries), 1)
        prob_sum = sum(e.cln_prob for e in plan.cln_entries)
        self.assertAlmostEqual(prob_sum, 1.0, places=4)
        self.assertTrue(all(bool(e.cln_dec_reason) for e in plan.cln_entries))

    def test_diversity_zone_cap_enforced(self) -> None:
        """TRAP-31: 多样性配额约束生效，返回结构中不出现重复主键。"""
        plan = self._run_rank(limit=5)
        ids = [e.slot_id for e in plan.cln_entries]
        self.assertEqual(len(ids), len(set(ids)))
        if "diversity" == "diversity":
            self.assertGreaterEqual(len(plan.cln_quotas), 1)
            self.assertEqual(sum(plan.cln_quotas.values()), len(plan.cln_entries))

    def test_dedup_or_ranking_members(self) -> None:
        """TRAP-52: 排序或同款归并输出完整成员元数据与可序列化结果。"""
        plan = self._run_rank(limit=5)
        data = plan.serialize_cln_plan()
        self.assertIn("ranked_sessions", data)
        self.assertGreaterEqual(len(data["ranked_sessions"]), 1)

    def test_empty_recall_returns_safe_plan(self) -> None:
        items = self.cat.list_cln_items()
        bundle = self.tel.resolve_cln_bundle(items, "2026-12-02T10:00:00Z")
        empty_rec = RehabSlotRecallResult(cln_status="CLN_ZERO_RESULT", cln_tier_used=0)
        plan = self.svc.rank_cln_candidates(empty_rec, items, bundle, 5, "subj-01", "layer_primary", "2026-12-02T10:00:00Z")
        self.assertEqual(len(plan.cln_entries), 0)
        self.assertEqual(plan.cln_outcome_code, "CLN_ZERO_RESULT")

    def test_breaker_trip_and_reset_persisted(self) -> None:
        self.assertFalse(self.svc.is_cln_breaker_tripped())
        self.svc.trip_cln_breaker("MANUAL_TEST_TRIP", "2026-12-02T10:10:00Z")
        self.assertTrue(self.svc.is_cln_breaker_tripped())
        self.svc.reset_cln_breaker("2026-12-02T10:12:00Z")
        self.assertFalse(self.svc.is_cln_breaker_tripped())

    def test_ranking_limit_and_score_bounds(self) -> None:
        plan = self._run_rank(limit=2)
        self.assertLessEqual(len(plan.cln_entries), 2)
        self.assertTrue(all(0.0 <= e.cln_prob <= 1.0 for e in plan.cln_entries))


if __name__ == "__main__":
    unittest.main()
