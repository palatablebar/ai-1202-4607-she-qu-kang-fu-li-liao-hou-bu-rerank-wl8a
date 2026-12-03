"""M2 理疗空档增量目录单元测试（覆盖 TRAP-05 / TRAP-23）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.session_catalog.service import RehabSlotCatalogConflictError, RehabSlotCatalogService


class TestRehabSlotCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ClinicWalLedger(Path(self._tmp.name) / "clinicqueue.sqlite3")
        load_cln_baseline_seed(self.store.connection)
        self.svc = RehabSlotCatalogService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_stage_isolates_dirty_rows(self) -> None:
        """TRAP-05: 暂存批次自动隔离缺编号或非法坏行，同时保留合法行且不改在线目录。"""
        before_ids = {it.slot_id for it in self.svc.list_cln_items()}
        rows = [{'item_id': 'CLN-707', 'title': '15:00 肩关节粘连手法松解 孙技师组', 'zone': '孙技师组', 'code': 'SHD-1500-E', 'tags': ['肩关节粘连手法松解', '下午', '康复', '手法'], 'base_metric': 0.92, 'base_score': 0.89, 'exposure_pos': 3, 'is_new': True, 'window_start': '2026-12-01T00:00:00Z', 'window_end': '2026-12-02T20:00:00Z'}, {'item_id': 'CLN-BAD', 'title': '超界完诊率脏记录', 'zone': '张技师组', 'code': '', 'tags': [], 'base_metric': -0.5, 'base_score': 1.9}]
        summary = self.svc.stage_cln_batch("batch-dirty-01", rows, "2026-12-02T11:00:00Z")
        self.assertEqual(summary.cln_accepted_n, 1)
        self.assertEqual(len(summary.cln_rejected_rows), 1)
        after_ids = {it.slot_id for it in self.svc.list_cln_items()}
        self.assertEqual(before_ids, after_ids)

    def test_optimistic_lock_and_monotonic_restore(self) -> None:
        """TRAP-23: 发布与回滚强制校验预期世代，回滚后目录世代继续单调递增。"""
        valid_rows = [{'item_id': 'CLN-707', 'title': '15:00 肩关节粘连手法松解 孙技师组', 'zone': '孙技师组', 'code': 'SHD-1500-E', 'tags': ['肩关节粘连手法松解', '下午', '康复', '手法'], 'base_metric': 0.92, 'base_score': 0.89, 'exposure_pos': 3, 'is_new': True, 'window_start': '2026-12-01T00:00:00Z', 'window_end': '2026-12-02T20:00:00Z'}]
        self.svc.stage_cln_batch("batch-v2", valid_rows, "2026-12-02T11:00:00Z")
        with self.assertRaises(RehabSlotCatalogConflictError):
            self.svc.publish_cln_batch("batch-v2", expected_gen := 99, "2026-12-02T11:01:00Z")
        pub = self.svc.publish_cln_batch("batch-v2", 1, "2026-12-02T11:02:00Z")
        self.assertEqual(pub.cln_generation, 2)
        with self.assertRaises(RehabSlotCatalogConflictError):
            self.svc.restore_cln_generation(1, 1, "2026-12-02T11:03:00Z")
        rest = self.svc.restore_cln_generation(1, 2, "2026-12-02T11:04:00Z")
        self.assertEqual(rest.cln_generation, 3)
        self.assertEqual(self.svc.current_cln_cat_gen(), 3)

    def test_publish_updates_active_catalog_and_snapshot(self) -> None:
        valid_rows = [{'item_id': 'CLN-707', 'title': '15:00 肩关节粘连手法松解 孙技师组', 'zone': '孙技师组', 'code': 'SHD-1500-E', 'tags': ['肩关节粘连手法松解', '下午', '康复', '手法'], 'base_metric': 0.92, 'base_score': 0.89, 'exposure_pos': 3, 'is_new': True, 'window_start': '2026-12-01T00:00:00Z', 'window_end': '2026-12-02T20:00:00Z'}]
        new_id = valid_rows[0]["item_id"]
        self.svc.stage_cln_batch("batch-live", valid_rows, "2026-12-02T11:00:00Z")
        ed = self.svc.publish_cln_batch("batch-live", 1, "2026-12-02T11:05:00Z")
        self.assertEqual(ed.cln_generation, 2)
        ids = {it.slot_id for it in self.svc.list_cln_items()}
        self.assertIn(new_id, ids)

    def test_publish_empty_batch_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.publish_cln_batch("non-existent-batch", 1, "2026-12-02T11:05:00Z")

    def test_restore_missing_generation_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.restore_cln_generation(999, 1, "2026-12-02T11:05:00Z")

    def test_stage_empty_batch_id_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.stage_cln_batch("   ", [], "2026-12-02T11:05:00Z")


if __name__ == "__main__":
    unittest.main()
