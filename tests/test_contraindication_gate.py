"""M3 禁忌证与开诊截止拦截单元测试（覆盖 TRAP-19 / TRAP-43）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.session_catalog.service import RehabSlotCatalogService
from clinicqueue.contraindication_gate.service import RehabSlotRestrictionService


class TestRehabSlotRestriction(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ClinicWalLedger(Path(self._tmp.name) / "clinicqueue.sqlite3")
        load_cln_baseline_seed(self.store.connection)
        self.cat = RehabSlotCatalogService(self.store.connection)
        self.svc = RehabSlotRestrictionService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_half_open_window_boundary(self) -> None:
        """TRAP-19: 左闭右开有效窗 [start, end) 在起点生效、终点精确释放。"""
        self.svc.set_cln_restriction(
            {
                "item_id": "CLN-701",
                "reason": "CLN_WINDOW_TEST",
                "win_start": "2026-12-02T11:00:00Z",
                "win_end": "2026-12-02T12:00:00Z",
                "suspended": True,
            },
            "2026-12-02T11:50:00Z",
        )
        items = self.cat.list_cln_items()
        vis_start = self.svc.evaluate_cln_items(items, "2026-12-02T11:00:00Z", None)
        vis_end = self.svc.evaluate_cln_items(items, "2026-12-02T12:00:00Z", None)
        self.assertNotIn("CLN-701", vis_start.cln_visible_ids)
        self.assertIn("CLN-701", vis_end.cln_visible_ids)

    def test_restriction_survives_catalog_restore(self) -> None:
        """TRAP-43: 独立禁售约束不随目录回滚至旧世代而复活已禁售项。"""
        valid_rows = [{'item_id': 'CLN-707', 'title': '15:00 肩关节粘连手法松解 孙技师组', 'zone': '孙技师组', 'code': 'SHD-1500-E', 'tags': ['肩关节粘连手法松解', '下午', '康复', '手法'], 'base_metric': 0.92, 'base_score': 0.89, 'exposure_pos': 3, 'is_new': True, 'window_start': '2026-12-01T00:00:00Z', 'window_end': '2026-12-02T20:00:00Z'}]
        self.cat.stage_cln_batch("b-r1", valid_rows, "2026-12-02T11:00:00Z")
        self.cat.publish_cln_batch("b-r1", 1, "2026-12-02T11:05:00Z")
        self.svc.set_cln_restriction(
            {
                "item_id": "CLN-701",
                "reason": "CLN_PERSISTENT_HOLD",
                "win_start": "2026-01-01T00:00:00Z",
                "win_end": "2027-01-01T00:00:00Z",
                "suspended": True,
            },
            "2026-12-02T11:06:00Z",
        )
        self.cat.restore_cln_generation(1, 2, "2026-12-02T11:07:00Z")
        vis = self.svc.evaluate_cln_items(self.cat.list_cln_items(), "2026-12-02T11:08:00Z", None)
        self.assertNotIn("CLN-701", vis.cln_visible_ids)
        self.assertNotIn("CLN-705", vis.cln_visible_ids)

    def test_set_restriction_increments_generation(self) -> None:
        g0 = self.svc.current_cln_rest_gen()
        res = self.svc.set_cln_restriction(
            {
                "item_id": "CLN-701",
                "reason": "CLN_TEMP_BLOCK",
                "win_start": "2026-02-01T00:00:00Z",
                "win_end": "2026-12-31T00:00:00Z",
                "suspended": True,
            },
            "2026-12-02T10:00:00Z",
        )
        self.assertEqual(res["restriction_generation"], g0 + 1)

    def test_release_restriction_restores_visibility(self) -> None:
        self.svc.set_cln_restriction(
            {
                "item_id": "CLN-705",
                "reason": "CLN_RELEASED",
                "win_start": "2026-01-01T00:00:00Z",
                "win_end": "2027-01-01T00:00:00Z",
                "suspended": False,
            },
            "2026-12-02T10:00:00Z",
        )
        vis = self.svc.evaluate_cln_items(self.cat.list_cln_items(), "2026-12-02T10:10:00Z", None)
        self.assertIn("CLN-705", vis.cln_visible_ids)

    def test_grant_expiry_and_revocation(self) -> None:
        self.svc.upsert_cln_grant(
            {
                "user_id": "auditor-temp",
                "tenant": "default",
                "role": "reviewer",
                "win_start": "2026-01-01T00:00:00Z",
                "win_end": "2026-12-31T00:00:00Z",
                "revoked": True,
            },
            "2026-12-02T10:00:00Z",
        )
        grant = self.svc.get_cln_grant("auditor-temp")
        self.assertIsNotNone(grant)
        vis = self.svc.evaluate_cln_items(self.cat.list_cln_items(), "2026-12-02T10:05:00Z", "auditor-temp")
        self.assertTrue(vis.cln_all_masked)
        self.assertEqual(len(vis.cln_visible_ids), 0)

    def test_invalid_restriction_window_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.set_cln_restriction(
                {
                    "item_id": "CLN-701",
                    "win_start": "2026-12-10T00:00:00Z",
                    "win_end": "2026-12-01T00:00:00Z",
                },
                "2026-12-02T10:00:00Z",
            )


if __name__ == "__main__":
    unittest.main()
