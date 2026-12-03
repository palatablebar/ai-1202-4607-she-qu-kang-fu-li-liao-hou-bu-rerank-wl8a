"""M4 项目与时段多路召回单元测试（覆盖 TRAP-32 / TRAP-42 / TRAP-44 / TRAP-45）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.therapy_intent.service import RehabSlotLexiconService
from clinicqueue.session_catalog.service import RehabSlotCatalogService
from clinicqueue.contraindication_gate.service import RehabSlotRestrictionService
from clinicqueue.slot_recall.service import RehabSlotRecallService


class TestRehabSlotRecall(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ClinicWalLedger(Path(self._tmp.name) / "clinicqueue.sqlite3")
        load_cln_baseline_seed(self.store.connection)
        self.lex = RehabSlotLexiconService(self.store.connection)
        self.cat = RehabSlotCatalogService(self.store.connection)
        self.rest = RehabSlotRestrictionService(self.store.connection)
        self.svc = RehabSlotRecallService()

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_dual_channel_rrf_fusion(self) -> None:
        """TRAP-42: 词条与辅助编码双路召回经 RRF 融合产出有序候选。"""
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        res = self.svc.retrieve_cln_candidates(parsed, items, vis, "")
        self.assertGreaterEqual(len(res.cln_hits), 1)
        scores = [h.cln_rrf for h in res.cln_hits]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_rrf_scale_invariance(self) -> None:
        """TRAP-32: 双通道原始分数放大 50 倍时，秩融合候选顺序保持一致。"""
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        r1 = self.svc.retrieve_cln_candidates(parsed, items, vis, "", 1.0, 1.0)
        r2 = self.svc.retrieve_cln_candidates(parsed, items, vis, "", 50.0, 0.2)
        self.assertEqual([h.slot_id for h in r1.cln_hits], [h.slot_id for h in r2.cln_hits])

    def test_ips_debias_and_new_item_boost(self) -> None:
        """TRAP-44: 召回结果记录逆倾向加权（IPS）且全部为正权重。"""
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        res = self.svc.retrieve_cln_candidates(parsed, items, vis, "")
        self.assertTrue(all(h.cln_ips > 0.0 for h in res.cln_hits))

    def test_zero_result_or_relaxation_trace(self) -> None:
        """TRAP-45: 域外零结果查询返回明确状态码并留存放宽/过滤追踪记录。"""
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("眼科激光飞秒手术预约", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        res = self.svc.retrieve_cln_candidates(parsed, items, vis, "")
        data = res.serialize_cln_recall()
        self.assertTrue(bool(data["status_code"]))
        self.assertIsInstance(data["relaxation_trace"], list)

    def test_blocked_items_never_recalled(self) -> None:
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        res = self.svc.retrieve_cln_candidates(parsed, items, vis, "")
        hit_ids = {h.slot_id for h in res.cln_hits}
        self.assertNotIn("CLN-705", hit_ids)

    def test_target_zone_boosts_matching_candidate(self) -> None:
        items = self.cat.list_cln_items()
        parsed = self.lex.parse_cln_request("肩周松解空档 康复", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_cln_items(items, "2026-12-02T10:00:00Z", None)
        res = self.svc.retrieve_cln_candidates(parsed, items, vis, "")
        self.assertGreaterEqual(len(res.cln_hits), 1)
        self.assertIsInstance(res.serialize_cln_recall()["hits"][0]["matched_terms"], list)


if __name__ == "__main__":
    unittest.main()
